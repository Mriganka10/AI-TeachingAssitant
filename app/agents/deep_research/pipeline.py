"""Deep Research stages (framework, "Running it in the Agentic AI tool").

planner -> (student answers, confirms the brief) -> researcher -> analyst -> toolmaker ->
writer -> editor -> code checks + reviewer (at most two fixes) -> reviser (suggestions).
After that, each change request goes reviser -> the right steps -> checks again.

Each function takes the project state (a dict kept in the job's result) and returns what it
produced; app/api/deep_research.py saves it. With LLM_SERVICE_MODE=mock every stage returns a
small, consistent sample so the whole flow can be tested offline.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime

from app.agents.deep_research import checks, examples, prompts, schemas
from app.agents.deep_research.claude_api import DeepResearchError, StageResult, run_stage
from app.core.config import settings

logger = logging.getLogger(__name__)
Progress = Callable[[str], None]


def is_mock() -> bool:
    from app.agents.structured import is_mock as structured_mock

    return structured_mock()


def today() -> str:
    return datetime.now(UTC).strftime("%d %B %Y").lstrip("0")


def _stage(name: str, schema: dict, system: str, task: dict, **kwargs) -> StageResult:
    return run_stage(name=name, schema=schema, system=system, task=task, **kwargs)


def ai_tool(project: dict) -> str:
    """How the AI use statement names the tool, from the services that ran this project."""
    engines = set((project.get("usage") or {}).get("engines") or [])
    if not engines:
        from app.agents.deep_research.claude_api import provider

        engines = {provider() or "claude"}
    names = {"claude": "Claude (Anthropic)", "gemini": "Gemini (Google)", "openai": "GPT (OpenAI)"}
    order = [e for e in ("claude", "openai", "gemini") if e in engines]
    return " and ".join(names[e] for e in order) or "an AI assistant"


def _usage(project: dict, result: StageResult) -> None:
    usage = project.setdefault("usage", {"input_tokens": 0, "output_tokens": 0, "searches": 0, "calls": 0})
    usage["engines"] = sorted(set(usage.get("engines") or []) | {result.engine})
    usage["models"] = sorted(set(usage.get("models") or []) | {result.model})
    usage["input_tokens"] += result.usage.get("input_tokens", 0)
    usage["output_tokens"] += result.usage.get("output_tokens", 0)
    usage["searches"] += result.searches
    usage["calls"] += 1
    run = int(project.get("usage_run") or 0) + result.usage.get("input_tokens", 0) + result.usage.get("output_tokens", 0)
    project["usage_run"] = run
    cap = settings.deep_research_max_tokens_per_run
    if cap and run > cap:
        logger.warning("Deep Research run stopped at %d tokens (limit %d).", run, cap)
        raise DeepResearchError("This step was stopped because it reached the server's spending limit for one run. "
                                "The finished steps are saved; please ask your administrator before trying again.",
                                fallback=False)


def audience(project: dict) -> str:
    """"researcher" for staff in the Research workspace, otherwise "student"."""
    return "researcher" if project.get("audience") == "researcher" else "student"


def apply_defaults(project: dict, plan_: dict) -> dict:
    """Researcher defaults the planner should already have set (thesis layout, academic voice)."""
    if audience(project) != "researcher" or plan_.get("status") != "confirm_brief":
        return plan_
    plan_ = dict(plan_)
    plan_["layout"] = plan_.get("layout") or "thesis"
    if not plan_.get("expert_voice") and (project["inputs"].get("voice_choice") or "auto") == "auto":
        plan_["expert_voice"] = "academician"
    plan_["word_limit"] = plan_.get("word_limit") or 6000
    return plan_


def brief_of(project: dict) -> dict:
    plan = project.get("plan") or {}
    keys = ("main_question", "research_questions", "outcomes", "outcome_order", "scope", "framework",
            "outcome_map", "reader", "expert_voice", "layout", "word_limit", "referencing_style",
            "assumptions", "data_to_collect", "project_type", "second_type", "subject")
    return {key: plan.get(key) for key in keys} | {"answers": project.get("answers") or [],
                                                   "audience": audience(project)}


# ---------------------------------------------------------------------------
# Planner
# ---------------------------------------------------------------------------

def plan(project: dict) -> dict:
    inputs = project["inputs"]
    answers = project.get("answers")
    task = {
        "audience": audience(project),
        "problem_statement": inputs["problem_statement"],
        "expected_outcome": inputs["expected_outcome"],
        "organisation": inputs.get("organisation", ""),
        "sector": inputs.get("sector", ""),
        "level": inputs.get("level", "MBA"),
        "uploaded_data": [f["filename"] for f in project.get("files") or []] or "none",
        "student_answers": answers or "none",
        "brief_correction": project.get("brief_correction") or "none",
        "voice_choice": inputs.get("voice_choice") or "auto",
        "examples": examples.for_prompt(project.get("exclude_example_group")),
        "previous_brief": brief_of(project) if project.get("plan", {}).get("status") == "confirm_brief" else "none",
    }
    if is_mock():
        return apply_defaults(project, _mock_plan(project))
    result = _stage("record_plan", schemas.PLANNER, prompts.PLANNER, task, max_tokens=6_000)
    _usage(project, result)
    return apply_defaults(project, result.answer)


# ---------------------------------------------------------------------------
# Researcher, analyst, toolmaker, writer, editor, reviewer, reviser
# ---------------------------------------------------------------------------

def research(project: dict, *, focus: str, files: dict[str, str], max_searches: int,
             keep_raw: dict | None = None) -> dict:
    """New evidence (verified against what the search returned), not found and conflicts.

    keep_raw: a dict that receives "research_raw" (what the search returned) when the evidence
    check then fails, so a retry can check it again without searching again."""
    existing = project.get("evidence_log") or []
    next_id = 1 + max((int(item["id"][1:]) for item in existing if re.fullmatch(r"E\d+", item.get("id", ""))),
                      default=0)
    task = {"brief": brief_of(project), "focus": focus, "next_id": next_id, "today": today(),
            "existing_evidence": [{k: item.get(k) for k in ("id", "claim", "url")} for item in existing],
            "student_files": [{"id": key, "text": text[:6000]} for key, text in files.items()] or "none"}
    if is_mock():
        found = _mock_evidence(project, next_id)
        kept, dropped = checks.verify_evidence(found["evidence"], pages=found["pages"], cited=found["cited"],
                                               files=files)
        return {"evidence": kept, "dropped": dropped, "not_found": found["not_found"], "conflicts": []}
    result = _stage("record_evidence", schemas.RESEARCHER, prompts.RESEARCHER, task, web_search=True,
                    max_searches=max_searches, max_tokens=24_000)
    _usage(project, result)
    items = result.answer.get("evidence") or []
    for offset, item in enumerate(items):
        item["id"] = f"E{next_id + offset}"  # numbered by the app, so ids never clash
        item.setdefault("accessed", today())
    # OpenAI does not return the text of the pages it read, so its quotes cannot be checked.
    cited = result.cited if result.engine == "claude" else {}
    raw = {"items": items, "pages": result.pages, "cited": cited, "engine": result.engine,
           "not_found": result.answer.get("not_found") or [], "conflicts": result.answer.get("conflicts") or []}
    try:
        return verified(project, raw, files=files, focus=focus)
    except DeepResearchError:
        if keep_raw is not None and raw["items"]:
            keep_raw["research_raw"] = raw
        raise


def verified(project: dict, raw: dict, *, files: dict[str, str], focus: str = "all") -> dict:
    """Check found evidence against the pages the search returned (see checks.verify_evidence)."""
    items = raw.get("items") or []
    if isinstance(items, str):
        try:
            items = json.loads(items)
        except ValueError:
            items = []
    items = [item for item in items if isinstance(item, dict)]
    kept, dropped = checks.verify_evidence(items, pages=raw.get("pages") or {}, cited=raw.get("cited") or {},
                                           files=files)
    reasons: dict[str, int] = {}
    for item in dropped:
        reasons[item.get("drop_reason", "")] = reasons.get(item.get("drop_reason", ""), 0) + 1
    project["research_check"] = {"focus": focus[:80], "engine": raw.get("engine"), "pages": len(raw.get("pages") or {}),
                                 "facts": len(items), "kept": len(kept), "dropped": reasons,
                                 "quotes_matched": sum(1 for item in kept if item.get("quote_verified"))}
    logger.info("Deep Research evidence check: %s", project["research_check"])
    if dropped:
        logger.warning("Deep Research dropped %d of %d facts (%s); first dropped address: %s", len(dropped), len(items),
                       reasons, dropped[0].get("url"))
    if not kept and not (project.get("evidence_log") or []):
        if not items:
            message = ("The search found pages but no facts that answer this brief. Try making the main question "
                       "narrower, or correct the brief.")
        else:
            message = "The research found no usable sources for this question. Try wording it differently."
        raise DeepResearchError(message)
    return {"evidence": kept, "dropped": dropped, "not_found": raw.get("not_found") or [],
            "conflicts": raw.get("conflicts") or []}


def _evidence_for_prompt(project: dict) -> list[dict]:
    return [{k: item.get(k) for k in ("id", "claim", "source_text", "author", "date", "title", "publisher",
                                      "url", "grade", "is_rule", "regulator_text")}
            for item in project.get("evidence_log") or []]


def analyse(project: dict, *, instruction: str = "none", problems: str = "none") -> dict:
    task = {"brief": brief_of(project), "evidence_log": _evidence_for_prompt(project),
            "student_data": project.get("student_data") or "none", "instruction": instruction,
            "current_analysis": project.get("analysis") or "none", "problems": problems,
            "conflicts": project.get("conflicts") or []}
    if is_mock():
        return _mock_analysis(project, instruction)
    result = _stage("record_analysis", schemas.ANALYSIS, prompts.ANALYST, task, max_tokens=12_000)
    _usage(project, result)
    return result.answer


def make_appendix(project: dict) -> dict | None:
    kind = (project.get("plan") or {}).get("project_type")
    if kind not in ("field_research", "company_data", "build"):
        return None  # desk research skips the toolmaker
    task = {"brief": brief_of(project), "project_type": kind, "analysis": project.get("analysis"),
            "evidence_log": [{k: item.get(k) for k in ("id", "claim")} for item in project.get("evidence_log") or []]}
    if is_mock():
        return {"type": kind, "items": [{"name": "Questionnaire" if kind == "field_research" else "Data request list",
                                         "content": "1. Sample item written for this project."}]}
    result = _stage("record_appendix", schemas.APPENDIX, prompts.TOOLMAKER, task, max_tokens=8_000)
    _usage(project, result)
    return result.answer


def _voice(project: dict) -> tuple[str, str]:
    voice = (project.get("plan") or {}).get("expert_voice") or "general_researcher"
    return voice, prompts.VOICES.get(voice, prompts.VOICES["general_researcher"])


def write(project: dict, *, instruction: str = "none", current: dict | None = None, problems: str = "none") -> dict:
    voice, description = _voice(project)
    plan_ = project.get("plan") or {}
    inputs = project["inputs"]
    task = {
        "audience": audience(project),
        "problem_statement": inputs["problem_statement"], "outcomes": plan_.get("outcomes") or [],
        "level": inputs.get("level", "MBA"), "word_limit": plan_.get("word_limit") or 3500,
        "expert_voice": voice, "voice_description": description, "brief": brief_of(project),
        "organisation": inputs.get("organisation", ""), "evidence_log": _evidence_for_prompt(project),
        "not_found_in_research": project.get("research_not_found") or [],
        "student_data": project.get("student_data") or "none", "analysis": project.get("analysis"),
        "appendix": project.get("appendix") or "none", "instruction": instruction,
        "current_report": current or "none", "problems": problems, "today": today(),
        "ai_tool": ai_tool(project),
    }
    if is_mock():
        return _mock_report(project, instruction, current)
    result = _stage("record_report", schemas.REPORT, prompts.WRITER, task, max_tokens=32_000)
    _usage(project, result)
    return result.answer


def edit(project: dict, report: dict, *, instruction: str = "none", problems: str = "none") -> dict:
    voice, description = _voice(project)
    task = {"draft": report, "expert_voice": voice, "voice_description": description,
            "instruction": instruction, "problems": problems}
    if is_mock():
        edited = copy.deepcopy(report)
        if instruction != "none" and edited.get("executive_summary"):
            edited["executive_summary"] = edited["executive_summary"].replace("should", "ought to", 1)
        return edited
    result = _stage("record_report", schemas.REPORT, prompts.EDITOR, task, max_tokens=32_000, light=True)
    _usage(project, result)
    return result.answer


def review(project: dict, report: dict, *, checks_to_run: list[str], code_results: dict, change_log: list) -> list:
    asked = [c for c in checks_to_run if c != "A18"]
    task = {"draft": report, "outcomes": (project.get("plan") or {}).get("outcomes") or [],
            "evidence_log": _evidence_for_prompt(project), "student_data": project.get("student_data") or "none",
            "checks_to_run": asked, "change_log": change_log or "none",
            "code_checks": {k: v for k, v in code_results.items() if k in asked}}
    if is_mock():
        return [{"id": c, "answer": "yes", "proof": "Sample review (offline mode)", "problem": "", "fix_step": "none"}
                for c in asked]
    result = _stage("record_review", schemas.REVIEW, prompts.REVIEWER, task, max_tokens=8_000, light=True)
    _usage(project, result)
    return result.answer.get("answers") or []


def revise(project: dict, *, mode: str, request: str = "none", selection: str = "none") -> dict:
    left = max(0, settings.deep_research_new_evidence_changes - int(project.get("new_evidence_used") or 0))
    task = {"mode": mode, "report": current_report(project), "brief": brief_of(project),
            "evidence_log": [{k: item.get(k) for k in ("id", "claim", "grade")} for item in project.get("evidence_log") or []],
            "quality_review": project.get("review") or "none", "request": request, "selection": selection,
            "change_log": project.get("change_log") or [], "new_evidence_left": left}
    if is_mock():
        return _mock_revise(mode, request, left)
    result = _stage("record_revision_plan", schemas.REVISER, prompts.REVISER, task, max_tokens=6_000, light=True)
    _usage(project, result)
    return result.answer


# ---------------------------------------------------------------------------
# Quality: code checks + reviewer, with at most two fixes
# ---------------------------------------------------------------------------

def current_report(project: dict) -> dict:
    versions = project.get("versions") or []
    number = project.get("current_version") or (versions[-1]["version"] if versions else 0)
    for version in versions:
        if version["version"] == number:
            return version["report"]
    return {}


def decide(answers: dict[str, dict], checks_to_run: list[str]) -> tuple[str, list[str]]:
    failing = [c for c in checks_to_run if c != "A18" and (answers.get(c) or {}).get("answer") != "yes"]
    if not failing:
        return "release_to_student_check", []
    if any(c in prompts.STOP_CHECKS for c in failing):
        return "stop", failing
    return "return", failing


def quality(project: dict, report: dict, *, checks_to_run: list[str], before: dict | None, allowed_parts=(),
            progress: Progress, fix_loops: int | None = None, redraft_resets_before: bool = False) -> tuple[dict, dict]:
    """(report after any fixes, review {decision, answers, failing}).

    `before` is what A17 compares with. For a first report it is the writer's draft (the editor
    may not change facts); after a redraft the new draft becomes `before` when
    redraft_resets_before is set. For a student's change it stays the previous version."""
    plan_ = project.get("plan") or {}
    limit = max(0, min(2, settings.deep_research_fix_loops))
    fix_loops = limit if fix_loops is None else min(fix_loops, limit)
    for attempt in range(fix_loops + 1):
        progress("Checking the report")
        code = checks.run(report, evidence_log=project.get("evidence_log") or [], outcomes=plan_.get("outcomes") or [],
                          project_type=plan_.get("project_type", ""), student_data=bool(project.get("student_data")),
                          voice=plan_.get("expert_voice", ""), before=before, allowed_parts=allowed_parts)
        reviewer = {a.get("id"): a for a in review(project, report, checks_to_run=checks_to_run, code_results=code,
                                                   change_log=project.get("change_log") or [])}
        answers: dict[str, dict] = {}
        for check in checks_to_run:
            mine = code.get(check)
            theirs = reviewer.get(check)
            if mine and mine["answer"] in ("no", "not_run"):
                answers[check] = {**mine, "by": "code", "fix_step": (theirs or {}).get("fix_step") or "writer"}
            elif theirs:
                answers[check] = {**theirs, "by": "code and reviewer" if mine else "reviewer"}
                if mine and mine.get("problem") and not theirs.get("problem"):
                    answers[check]["problem"] = mine["problem"]
            elif mine:
                answers[check] = {**mine, "by": "code"}
            else:
                answers[check] = {"answer": "cannot_tell", "proof": "", "problem": "Not answered", "by": "reviewer",
                                  "fix_step": "writer"}
        decision, failing = decide(answers, checks_to_run)
        review_ = {"decision": decision, "answers": [{"id": c, **answers[c]} for c in checks_to_run],
                   "failing": failing, "attempt": attempt + 1, "checked_at": datetime.now(UTC).isoformat()}
        if decision == "release_to_student_check" or attempt == fix_loops:
            return report, review_
        problems = "\n".join(f"{c}: {answers[c].get('problem') or 'answer was ' + answers[c].get('answer', '')}"
                             for c in failing)
        steps = {answers[c].get("fix_step") for c in failing}
        if "analyst" in steps:
            progress("Fixing the analysis")
            project["analysis"] = analyse(project, problems=problems)
        needs_writer = bool(steps & {"analyst", "writer"}) or not (steps - {"none", None})
        fixed = report
        if needs_writer:
            progress("Fixing the draft")
            fixed = write(project, current=report, problems=problems)
            if redraft_resets_before:
                before = fixed
        if "editor" in steps:
            progress("Editing again")
            fixed = edit(project, fixed, problems=problems)
        report = fixed
    return report, review_  # pragma: no cover


# ---------------------------------------------------------------------------
# The first report
# ---------------------------------------------------------------------------

def _resume_key(project: dict, files: dict[str, str]) -> str:
    """Changes when the brief or the student's files change, so saved steps are not reused then."""
    text = json.dumps({"brief": brief_of(project), "files": sorted(files)}, sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def first_report(project: dict, *, files: dict[str, str], progress: Progress) -> dict:
    """Run research to review. Returns the fields to save.

    Each finished step is kept in project["resume"] (the job saves the project at every progress
    step), so "Try again" after a failure continues from the step that failed instead of paying
    for the web search and the drafts again. A changed brief or file list starts afresh."""
    key = _resume_key(project, files)
    resume = project.get("resume") if (project.get("resume") or {}).get("key") == key else None
    resume = resume or {"key": key}
    project["resume"] = resume
    found = None
    if resume.get("research"):
        progress("Using the sources already found")
        found = resume["research"]
    elif resume.get("research_raw"):
        # A retry after the evidence check failed: check the saved search again before paying for a new one.
        progress("Checking the sources already found")
        raw = resume.pop("research_raw")
        try:
            found = verified(project, raw, files=files)
        except DeepResearchError:
            found = None
    if found is None:
        progress("Searching for sources")
        found = research(project, focus="all", files=files, max_searches=settings.deep_research_max_searches,
                         keep_raw=resume)
    resume["research"] = {k: found[k] for k in ("evidence", "not_found", "conflicts")} | {"dropped": found["dropped"][:60]}
    project["evidence_log"] = found["evidence"]
    project["research_not_found"] = found["not_found"]
    project["conflicts"] = found["conflicts"]
    if not resume.get("analysis"):
        progress("Analysing the evidence")
        resume["analysis"] = analyse(project)
    project["analysis"] = resume["analysis"]
    if "appendix" not in resume:
        if (project.get("plan") or {}).get("project_type") in ("field_research", "company_data", "build"):
            progress("Preparing the appendix")
        resume["appendix"] = make_appendix(project)
    project["appendix"] = resume["appendix"]
    if not resume.get("draft"):
        progress("Writing the report")
        resume["draft"] = write(project)
    draft = resume["draft"]
    if not resume.get("edited"):
        progress("Editing")
        resume["edited"] = edit(project, draft)
    report, review_ = quality(project, resume["edited"], checks_to_run=prompts.ALL_CHECKS, before=draft,
                              progress=progress, redraft_resets_before=True)
    project.pop("resume", None)
    return {"report": report, "review": review_, "dropped_evidence": len(found["dropped"])}


def apply_change(project: dict, change: dict, *, files: dict[str, str], progress: Progress) -> dict:
    """Make one confirmed change. Returns {report, review, notes}."""
    kind = change["type"]
    instruction = change.get("instruction") or "none"
    before = current_report(project)
    notes: list[str] = []
    if kind == "new_evidence":
        progress("Searching for new sources")
        found = research(project, focus=instruction, files=files, max_searches=settings.deep_research_change_searches)
        project["evidence_log"] = (project.get("evidence_log") or []) + found["evidence"]
        project["research_not_found"] = list(dict.fromkeys((project.get("research_not_found") or []) + found["not_found"]))
        project["new_evidence_used"] = int(project.get("new_evidence_used") or 0) + 1
        notes.append(f"{len(found['evidence'])} new sources added")
    if kind in ("assumption", "new_evidence"):
        progress("Recalculating the analysis")
        project["analysis"] = analyse(project, instruction=instruction)
        notes += project["analysis"].get("change_notes") or []
    if kind == "wording":
        progress("Rewording")
        report = edit(project, before, instruction=f"{instruction} (parts {change.get('parts')})")
    else:
        progress("Updating the report")
        report = write(project, instruction=instruction, current=before)
    allowed = set(change.get("parts") or [])
    if kind != "wording":
        allowed |= {1, 2, 9, 12}  # summary, outcome table, limitations and AI use follow every change
    if kind in ("assumption", "new_evidence"):
        allowed = set(range(1, 13))
    checks_to_run = prompts.CHECKS_FOR_CHANGE.get(kind, prompts.ALL_CHECKS)
    report, review_ = quality(project, report, checks_to_run=checks_to_run, before=before, allowed_parts=allowed,
                              progress=progress, fix_loops=1)
    return {"report": report, "review": review_, "notes": notes}


def compare(before: dict, after: dict) -> list[dict]:
    """The parts that changed, old and new text side by side."""
    old, new = checks.part_texts(before), checks.part_texts(after)
    return [{"part": part, "name": prompts.PARTS[part], "before": old[part], "after": new[part]}
            for part in range(1, 13) if old[part].strip() != new[part].strip()]


# ---------------------------------------------------------------------------
# Offline samples (LLM_SERVICE_MODE=mock)
# ---------------------------------------------------------------------------

def _org(project: dict) -> str:
    inputs = project["inputs"]
    return inputs.get("organisation") or inputs.get("sector") or "the organisation"


def _mock_plan(project: dict) -> dict:
    inputs = project["inputs"]
    org = _org(project)
    pieces = [text.strip() for text in re.split(r"[;\n]|\d\.\s", inputs["expected_outcome"]) if text.strip()]
    outcomes = [{"id": f"O{n}", "text": text} for n, text in enumerate(pieces[:3], start=1)] or \
        [{"id": "O1", "text": inputs["expected_outcome"]}]
    researcher = audience(project) == "researcher"
    if not project.get("answers"):
        return {"status": "needs_answers", "outcomes": outcomes, "project_type": "desk_research",
                "subject": "one_company", "questions": [
                    {"id": "Q1", "text": (f"Who will read this work on {org}, and which journal or outlet is it for?" if researcher
                                          else f"Who will read this report on {org}, and what should they decide?"),
                     "suggested_answer": "Reviewers of the target journal" if researcher else "The company mentor, choosing which ideas to pilot",
                     "what_it_changes": "Voice and detail", "choices": []},
                    {"id": "Q2", "text": "Which expected outcome matters most?", "suggested_answer": outcomes[0]["id"],
                     "what_it_changes": "Which parts get the most space", "choices": [o["id"] for o in outcomes]},
                    {"id": "Q3", "text": ("What do you already have: data, pilot results, interviews, ethics approval or earlier papers?" if researcher
                                          else "What do you already have: survey results, interviews, company data or mentor notes?"),
                     "suggested_answer": "Nothing yet", "what_it_changes": "Evidence and project type", "choices": []},
                    {"id": "Q4", "text": ("Does the target journal, funder or employer allow AI-assisted work, and what layout, length and referencing style does it want?" if researcher
                                          else "Does your institute allow AI-assisted work, and what layout, length and referencing style does it want?"),
                     "suggested_answer": "", "what_it_changes": "Whether to go ahead, layout, word limit", "choices": []},
                    {"id": "Q5", "text": ("Have co-authors or reviewers favoured or ruled out an approach?" if researcher
                                          else "Has your mentor already favoured or ruled out any option?"),
                     "suggested_answer": "No option favoured or ruled out", "what_it_changes": "Scope and plan", "choices": []},
                ]}
    q4 = next((a for a in project["answers"] if a.get("id") == "Q4"), {})
    if re.search(r"\bno\b|not allowed|doesn't allow|does not allow", str(q4.get("answer", "")).lower()):
        who = "The target journal or funder" if researcher else "Your institute"
        return {"status": "stopped", "stop_reason": f"{who} does not allow AI-assisted work, so the research was not started."}
    return {
        "status": "confirm_brief", "outcomes": outcomes, "project_type": "desk_research", "second_type": "",
        "subject": "one_company", "main_question": f"What should {org} do about: {inputs['problem_statement'][:120]}?",
        "research_questions": [{"id": "RQ1", "text": "What do the main customer groups need?"},
                               {"id": "RQ2", "text": "Where do competitors leave a gap?"},
                               {"id": "RQ3", "text": f"Which ideas can {org} build on what it has?"}],
        "outcome_order": [o["id"] for o in outcomes], "scope": {"covers": "Retail customers in India, 2024 to 2026", "excludes": "Corporate business"},
        "framework": {"name": "Jobs to be done", "why_it_fits": "The outcomes ask for unmet needs and new products"},
        "outcome_map": [{"outcome_id": o["id"], "part": 7, "status": "now"} for o in outcomes],
        "reader": "Reviewers of the target journal" if researcher else "The company mentor",
        "expert_voice": (project["inputs"].get("voice_choice") or "auto").replace("auto", "" if researcher else "business_analyst"),
        "layout": "" if researcher else "standard", "word_limit": 0 if researcher else 3000, "referencing_style": "APA 7",
        "assumptions": ["The reader is the company mentor (suggested answer)"] if any(a.get("source") == "suggested" for a in project["answers"]) else [],
        "data_to_collect": ["Customer interviews"],
    }


def _mock_evidence(project: dict, next_id: int) -> dict:
    org = _org(project)
    url = "https://example.org/market-report-2026"
    rows = [
        (f"The market served by {org} grew 12.5% in 2025.", "The market grew 12.5% in 2025, the regulator reported.", "A"),
        ("Customers name fees as their main complaint.", "Fees were the main complaint for 41% of customers surveyed.", "B"),
        ("A comparison site rates the rival app highest.", "Rival Bank's app scored 4.6 out of 5 in our 2026 comparison.", "C"),
    ]
    evidence = [{"id": f"E{next_id + i}", "claim": claim, "source_text": text, "author": "Example Regulator",
                 "date": "2026", "title": "Market report 2026", "publisher": "Example Regulator", "url": url,
                 "accessed": today(), "grade": grade, "is_rule": False, "regulator_text": False}
                for i, (claim, text, grade) in enumerate(rows)]
    return {"evidence": evidence, "pages": {url: {"title": "Market report 2026"}},
            "cited": {url: [text for _c, text, _g in rows]}, "not_found": [f"{org}'s own customer numbers"]}


def _ids(project: dict) -> list[str]:
    return [item["id"] for item in project.get("evidence_log") or []] or ["E1"]


def _mock_analysis(project: dict, instruction: str) -> dict:
    ids = _ids(project)
    growth = "15%" if "15" in instruction else "12%"
    return {
        "people_affected": [{"group": "Young professionals", "goal": "Send money home cheaply", "problem": "Fees",
                             "evidence_ids": [ids[min(1, len(ids) - 1)]], "hypothesis": False},
                            {"group": "Parents in India", "goal": "Pay bills easily", "problem": "Paperwork",
                             "evidence_ids": [], "hypothesis": True}],
        "priority_group": {"group": "Young professionals", "reason": "Largest group with a clear need"},
        "existing_solutions": [{"player": "Rival Bank", "strength": "Well-rated app", "weakness": "High fees",
                                "evidence_ids": [ids[-1]]}],
        "findings": [{"rq_id": "RQ1", "finding": "Fees are the main complaint", "confidence": "medium",
                      "confidence_reason": "One grade B source", "evidence_ids": [ids[min(1, len(ids) - 1)]]},
                     {"rq_id": "RQ2", "finding": "Rivals compete on app ratings", "confidence": "low",
                      "confidence_reason": "Grade C only", "evidence_ids": [ids[-1]]},
                     {"rq_id": "RQ3", "finding": "Existing services give a base", "confidence": "low",
                      "confidence_reason": "Untested", "evidence_ids": []}],
        "recommendations": [{"idea": "Family hub", "group": "Young professionals", "delivers": ["O1"], "answers_rq": ["RQ1"],
                             "how_it_works": "One view to pay family bills.",
                             "business_case": {"assumptions": [f"Growth of {growth} a year (judgement)",
                                                               "100000 × 20% × 1200 = 24000000"],
                                               "result": "Income of 24000000 a year before costs (judgement)"},
                             "feasibility": {"technology": "Builds on the app", "regulation": "Allowed today",
                                             "operations": "Needs partners"},
                             "scores": {"value": 5, "feasibility": 4, "return_or_impact": 3, "reasons": "Judgement"},
                             "evidence_ids": [ids[0]]}],
        "rejected_option": {"idea": "Lowest fees", "reason": "Rivals can copy a price cut"},
        "counter_argument": "Customers may not want family features from a bank.",
        "roadmap": [{"phase": "Months 0-6", "work": "Pilot", "owner": "Product team", "measure": "Weekly users",
                     "condition": "Compliance approval"}],
        "risks": [{"risk": "Rules differ by country", "likelihood": "H", "impact": "H", "action": "Clear each product locally"}],
        "data_to_collect": ["Interviews with 8 to 10 customers per group"],
        "change_notes": [f"Growth assumption set to {growth}"] if instruction != "none" else [],
    }


def _mock_report(project: dict, instruction: str, current: dict | None) -> dict:
    org = _org(project)
    plan_ = project.get("plan") or {}
    analysis = project.get("analysis") or _mock_analysis(project, "none")
    ids = _ids(project)
    outcomes = plan_.get("outcomes") or [{"id": "O1", "text": "Outcome"}]
    report = {
        "title": f"{org}: a family-first service for customers abroad",
        "keywords": ["strategy", org, "customers", "competition", "growth"],
        "executive_summary": f"{org} should build a family hub because fees are the main complaint for 41% of customers [{ids[min(1, len(ids) - 1)]}]. "
                             "The report used three published sources. The first move is a pilot. The biggest risk is regulation. "
                             "Overall confidence: medium.",
        "overall_confidence": "medium",
        "problem": {"statement": project["inputs"]["problem_statement"], "main_question": plan_.get("main_question", ""),
                    "research_questions": plan_.get("research_questions") or [], "scope": "Retail customers in India",
                    "framework": plan_.get("framework") or {"name": "Jobs to be done", "why_it_fits": "Needs-led"},
                    "evidence_base": "Three published sources, graded A to C.",
                    "expected_outcomes": [{"id": o["id"], "text": o["text"], "answered_in": [7], "status": "answered"} for o in outcomes]},
        "context": f"The market served by {org} grew 12.5% in 2025 [{ids[0]}].",
        "needs_text": "Two groups matter most; the second group's needs are hypotheses.",
        "people_affected": analysis["people_affected"], "priority_group": analysis["priority_group"],
        "competitors_text": "One rival was reviewed, from a grade C source.",
        "existing_solutions": analysis["existing_solutions"], "findings": analysis["findings"],
        "discussion": "The findings rest on few sources, so confidence is medium at best.",
        "recommendations_text": "One idea is scored below; scores are judgement.",
        "recommendations": analysis["recommendations"], "rejected_option": analysis["rejected_option"],
        "counter_argument": analysis["counter_argument"],
        "roadmap_text": "The roadmap starts with a pilot.", "roadmap": analysis["roadmap"], "risks": analysis["risks"],
        "limitations": ["No customers were interviewed."], "not_found": project.get("research_not_found") or [],
        "ethics": "A family hub holds parents' details, so it needs their consent.",
        "further_research": ["Interview customers in each group."],
        "literature_review": {"review": "Few studies cover this market.", "gap": "No study tests family services.", "studies": []},
        "method": {"design": "Desk research", "search": f"Open web, {today()}", "selection": "Latest figures",
                   "analysis": "Comparison tables and judgement-based scoring"},
        "ai_use_statement": f"Claude (Anthropic) searched for sources, summarised them and drafted all parts of this report on {today()}. "
                            "The student must check it against the original sources.",
        "data_to_collect": analysis.get("data_to_collect") or [],
    }
    if current and instruction != "none":
        report = copy.deepcopy(current)
        report["recommendations"] = analysis["recommendations"]
        report["executive_summary"] = current.get("executive_summary", "") + " (Updated as asked.)"
    return report


def _mock_revise(mode: str, request: str, left: int) -> dict:
    if mode == "suggest":
        suggestions = [
            {"id": "S1", "change": "Add a second competitor to the table in part 5", "reason": "Part 5 covers one rival from a grade C source",
             "parts": [5, 6], "type": "new_evidence"},
            {"id": "S2", "change": "Recalculate the family hub case with 15% growth", "reason": "The main recommendation rests on the growth assumption",
             "parts": [7], "type": "assumption"},
            {"id": "S3", "change": "Make part 6 simpler", "reason": "Part 6 is the hardest to explain", "parts": [6], "type": "wording"},
        ]
        return {"status": "suggestions", "suggestions": [s for s in suggestions if s["type"] != "new_evidence" or left],
                "changes": [], "question": "", "message_to_student": "Here are suggestions for this report."}
    text = request.lower()
    if "invent" in text or "make up" in text:
        return {"status": "declined", "suggestions": [], "changes": [], "question": "",
                "message_to_student": "The tool will not invent survey answers. It can write a questionnaire to collect them instead."}
    if "simpler" in text or "reword" in text or "shorter" in text:
        return {"status": "ready", "suggestions": [], "changes": [{"type": "wording", "instruction": request, "parts": [1],
                                                                    "may_change_recommendation": False}],
                "question": "", "message_to_student": "This is a wording change, so it is made straight away."}
    if "add" in text and not left:
        return {"status": "declined", "suggestions": [], "changes": [], "question": "",
                "message_to_student": "This report has used all its new-evidence changes. You can still change "
                                      "wording, emphasis and assumptions."}
    kind = "new_evidence" if "add" in text else "assumption"
    return {"status": "confirm", "suggestions": [], "changes": [{"type": kind, "instruction": request, "parts": [7],
                                                                  "may_change_recommendation": True}],
            "question": "", "message_to_student": "This changes the analysis in part 7 and may move the recommendation. Confirm to go ahead."}
