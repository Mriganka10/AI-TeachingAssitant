"""The framework's Project, with what the app adds: progress messages, a token budget, and token and
cost figures per agent.

Budget: a complete run (search to reviewed report) aims to stay under DEEP_RESEARCH_TOKEN_BUDGET
(100,000 by default). The framework already stops follow-up searches near its soft limit; here,
reading pages in full is skipped once 60% of the budget is used, and an automatic fix round is
skipped when the tokens left could not pay for it. A skipped fix leaves its check open, so the
report goes to a person, as the framework does after two rounds.
"""

from __future__ import annotations

import copy
import logging
from collections import defaultdict

from app.core.config import settings

from . import allowance, checks
from .checks import CONFIG
from .pipeline import NeedsPerson, Project
from .services import LONG_REPLY_TOKENS, ServiceError, TooLong

logger = logging.getLogger(__name__)

STEPS = {
    "planner": "Reading your question",
    "researcher": "Reading the sources",
    "analyst": "Analysing the evidence",
    "toolmaker": "Preparing the working tools",
    "writer": "Writing the report",
    "editor": "Editing",
    "reviewer": "Checking quality",
    "reviser": "Planning your change",
}
# Tokens a fix round needs: a partial rewrite and a second review (measured on the scripted runs and
# the prompt sizes; the live pilot reports the real figure).
FIX_ROUND_TOKENS = 22_000


class AppProject(Project):
    def __init__(self, services, inputs, student_text="", state=None, *, progress=None, web=None,
                 allowance_left: int | None = None, serve_anyway: bool = False):
        super().__init__(services, inputs, student_text=student_text, state=state)
        self.progress = progress or (lambda step: None)
        self.web = web
        self._last_step = ""
        self.state.setdefault("budget_notes", [])
        # Tokens this user may still spend today (None: no daily limit); counted from this step's start.
        self.allowance_left = allowance_left
        # One-step projects: a run that has started always ends with a report for the user. A step
        # that fails twice (review, editing) is skipped and its points listed as open.
        self.serve_anyway = serve_anyway
        self._spent_before = self._spent()
        self._search_logged = int((self.state.get("search_tokens") or {}).get("tokens") or 0)

    @staticmethod
    def _fallback(agent: str, values: dict):
        """What a skipped step returns: no review answers (every point stays open, nothing is
        fixed), or no edits."""
        if agent == "reviewer":
            return {"answers": [{"id": q, "answer": "cannot_tell", "proof": "", "fields": [], "fix_step": "",
                                 "problem": "The final review could not check this point."}
                                for q in values.get("questions") or []], "outcome_match": []}
        if agent == "editor":
            return {"edits": []}
        return None

    def _research(self, queries, limit=None):
        """The framework's research; when nothing usable is found, one broader search follows."""
        super()._research(queries, limit)
        if self.state["evidence"] or not self.serve_anyway:
            return
        brief, inputs = self.state["brief"], self.state["inputs"]
        org, sector = inputs.get("organisation", ""), inputs.get("sector", "")
        broader = [q for q in dict.fromkeys([
            brief.get("main_question", ""), f"{org} {sector} annual report".strip(),
            f"{org} latest results news".strip(), f"{sector} industry India outlook".strip(),
            inputs.get("problem_statement", "")[:200]]) if len(q.split()) >= 2]
        logger.info("No usable evidence; searching more broadly (%s searches)", len(broader))
        self._note("The first searches found nothing usable, so broader searches were made.")
        super()._research(broader[:CONFIG["max_follow_up_searches"] + 2], limit)

    def _spent(self) -> int:
        return self.tokens() + sum(int(i.get("tokens") or 0) for i in self.state.get("search_log") or [])

    def _check_allowance(self) -> None:
        # One-step projects are checked before they start, and a started run always finishes.
        if self.serve_anyway:
            return
        if self.allowance_left is not None and self._spent() - self._spent_before >= self.allowance_left:
            raise ServiceError(allowance.message(), "daily Deep Search allowance used up during a run")

    def _stamp_runs(self, first: int) -> None:
        """Stamp the calls made in this step with the time (older records are left as they are)."""
        now = allowance.stamp()
        for run in self.state["runs"][first:]:
            run.setdefault("at", now)

    # ---- progress ----

    def ask(self, agent, partial=False, **values):
        step = STEPS.get(agent, "Working")
        if step != self._last_step:
            self._last_step = step
            self.progress(step)
        self._check_allowance()
        first = len(self.state["runs"])
        try:
            return self._ask_with_room(agent, partial, values)
        except (NeedsPerson, ServiceError) as exc:
            # One-step projects: a review or editing step that cannot run is skipped (its points
            # stay open on the report). Planning, research and writing still need to succeed.
            fallback = self._fallback(agent, values) if self.serve_anyway else None
            if fallback is None or (isinstance(exc, ServiceError) and "allowance" in str(exc)):
                raise
            logger.warning("%s failed (%s); the report is served without this step", agent, exc)
            self._note(f"The {agent} step could not run; its points are listed as open.")
            return fallback
        finally:
            self._stamp_runs(first)

    def _ask_with_room(self, agent, partial, values):
        try:
            return super().ask(agent, partial=partial, **values)
        except TooLong as exc:
            # The reply was cut off. Count what it cost, then try once with twice the room.
            self.state["runs"].append({"agent": agent, "model": CONFIG["models"][agent], "cut_off": True, **exc.usage})
            call_model = self.s.call_model
            if not hasattr(call_model, "max_tokens") or call_model.max_tokens >= LONG_REPLY_TOKENS:
                raise
            logger.info("%s reply was cut off at %s tokens; trying once with %s", agent, call_model.max_tokens,
                        LONG_REPLY_TOKENS)
            normal, call_model.max_tokens = call_model.max_tokens, LONG_REPLY_TOKENS
            try:
                return super().ask(agent, partial=partial, **values)
            finally:
                call_model.max_tokens = normal

    def _collect(self, queries, limit=None):
        if queries:
            self._last_step = "Searching the web"
            self.progress("Searching the web")
        found = super()._collect(queries, limit)
        if self.web:
            self.state["search_use"] = dict(self.web.searches)
            if getattr(self.web, "search_usage", None):
                self.state["search_tokens"] = dict(self.web.search_usage)
                total = int(self.web.search_usage.get("tokens") or 0)
                if total > self._search_logged:   # dated, for the daily allowance
                    self.state.setdefault("search_log", []).append({"at": allowance.stamp(),
                                                                    "tokens": total - self._search_logged})
                    self._search_logged = total
        return found

    # ---- budget ----

    @property
    def budget(self) -> int:
        return int(settings.deep_research_token_budget or 0) or 10**9

    def run_tokens(self) -> int:
        """Tokens of the current run (the first report, or one change)."""
        return self.tokens() - int(self.state.get("run_started_at_tokens") or 0)

    @property
    def mode(self):
        mode = dict(CONFIG["modes"][self.state["brief"]["mode"]])
        if self.state["brief"]["mode"] == "standard":
            mode["soft_token_limit"] = min(mode["soft_token_limit"], self.budget)
        if self.run_tokens() > 0.6 * self.budget and mode["full_sections"]:
            mode["full_sections"] = 0
            self._note("Pages were not read in full, to stay within the token budget.")
        return mode

    def _note(self, text: str) -> None:
        if text not in self.state["budget_notes"]:
            self.state["budget_notes"].append(text)

    def run(self):
        self.state["run_started_at_tokens"] = self.tokens()
        return super().run()

    def confirm_change(self):
        self.state["run_started_at_tokens"] = self.tokens()
        return super().confirm_change()

    def _settle(self, questions, fields=None):
        """The framework's review-and-fix loop, with one addition: a fix round runs only if the
        budget can pay for it."""
        st = self.state
        self._review(questions, fields)
        # DEEP_RESEARCH_FIX_ROUNDS (1): automatic fix rounds before the report goes out.
        rounds = min(CONFIG["max_fix_rounds"], max(0, settings.deep_research_fix_rounds))
        for round_no in range(CONFIG["max_fix_rounds"] + 1):
            decision, failed = checks.decide(st["answers_qa"], round_no, st["waived"])
            if decision == "fix" and round_no >= rounds:
                decision = "send_to_person"
            if decision != "fix":
                break
            if self.run_tokens() + FIX_ROUND_TOKENS > self.budget:
                self._note("An automatic fix was skipped to stay within the token budget.")
                decision = "send_to_person"
                break
            todo = {q: st["answers_qa"][q] for q in failed if st["answers_qa"][q]["fix_step"]}
            steps = {a["fix_step"] for a in todo.values()}
            notes = [{"question": q, "problem": a["problem"], "fields": a["fields"]} for q, a in todo.items()]
            touched = sorted({f for a in todo.values() for f in a["fields"] if f in st["report"]})
            if "researcher" in steps:
                needs = [m["missing"] or m["item"] for m in st["missing_items"] if not m["private_data"]] \
                    or [n["problem"] for n in notes]
                self._extract(self._collect(needs[:CONFIG["max_follow_up_searches"]], self.mode["pages_per_batch"]),
                              needs[:15])
            if steps & {"researcher", "analyst"}:
                st["calc_problems"] = []
                self._analyse(notes)
            if steps & {"researcher", "analyst", "writer"}:
                self._write(notes, touched if steps == {"writer"} else ())
                if steps != {"writer"}:
                    touched = list(st["report"])
            if "editor" in steps:
                self._edit("; ".join(n["problem"] for n in notes), touched or list(st["report"]))
            self._review([q for q in failed if q in CONFIG["reviewer_questions"]], touched or None)
        st["status"] = "with_student" if decision == "release_to_student" else "with_person"
        return {"status": st["status"], "open_checks": {q: st["answers_qa"][q]["problem"] for q in failed}}


def usage_by_agent(state: dict) -> dict:
    """Tokens and cost per agent, and the totals, from the record of every model call."""
    rows: dict[str, dict] = defaultdict(lambda: {"calls": 0, "input": 0, "cache_write": 0, "cache_read": 0,
                                                  "output": 0, "tokens": 0, "cost_usd": 0.0, "model": ""})
    for run in state.get("runs") or []:
        row = rows[run["agent"]]
        row["calls"] += 1
        row["model"] = run.get("model", "")
        for key in ("input", "cache_write", "cache_read", "output", "tokens"):
            row[key] += int(run.get(key) or 0)
        row["cost_usd"] = round(row["cost_usd"] + float(run.get("cost_usd") or 0), 6)
    order = list(STEPS)
    agents = {name: rows[name] for name in sorted(rows, key=lambda n: order.index(n) if n in order else 99)}
    from .services import SEARCH_PRICES

    searches = state.get("search_use") or {}
    # Claude's web search (used when no search key is set) also bills the tokens of the results it reads.
    search_tokens = state.get("search_tokens") or {}
    search_cost = round(sum(SEARCH_PRICES.get(n, 0) * c for n, c in searches.items())
                        + float(search_tokens.get("cost_usd") or 0), 6)
    total = {k: sum(r[k] for r in agents.values()) for k in ("calls", "input", "cache_write", "cache_read", "output", "tokens")}
    total["model_cost_usd"] = round(sum(r["cost_usd"] for r in agents.values()), 6)
    total["searches"] = sum(searches.values())
    total["search_cost_usd"] = search_cost
    total["search_tokens"] = int(search_tokens.get("tokens") or 0)
    total["search_providers"] = sorted(searches)
    total["cost_usd"] = round(total["model_cost_usd"] + search_cost, 6)
    return {"agents": copy.deepcopy(agents), "total": total}
