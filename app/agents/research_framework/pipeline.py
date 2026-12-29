"""The workflow. Connect your own model, search and page reader to Services."""
import copy
import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date
from typing import Callable, Optional


from . import checks
from .schema_check import iter_errors as schema_errors
from .checks import CONFIG, ROOT
from .render import to_markdown


@dataclass
class Services:
    call_model: Callable     # (model, system, user) -> (text, tokens_used)
    search: Callable         # (query) -> [url, ...]
    read_page: Callable      # (url) -> {title, authors, publisher, date, text, journal?} or None
    similarity: Optional[Callable] = None   # (text) -> percent
    link_ok: Optional[Callable] = None      # (url) -> bool


class NeedsPerson(Exception):
    """The work must stop until a person looks at it."""


def _load(name):
    system, user = (ROOT / "prompts" / f"{name}.md").read_text(encoding="utf-8").split("=== USER ===")
    schema = json.loads((ROOT / "schemas" / f"{'report' if name == 'writer' else name}.json").read_text(encoding="utf-8"))
    shape = json.dumps({k: v for k, v in schema.items() if k not in ("$schema", "title", "allOf")}, separators=(",", ":"))
    system = system.replace("=== SYSTEM ===", "").strip() + "\n\nJSON SCHEMA FOR YOUR REPLY\n" + shape
    return system, user.strip(), schema


def fill(template, values):
    def put(match):
        if match.group(1) not in values:
            raise KeyError(f"no value for {{{{{match.group(1)}}}}}")
        value = values[match.group(1)]
        if value in (None, "", [], {}):
            return "none"
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return re.sub(r"\{\{(\w+)\}\}", put, template)


def pick_passages(text, query, max_tokens):
    """Keep the sentences that best match the query, in their own order."""
    parts = [s for block in re.split(r"\n+", text) for s in checks.sentences(block) if s.strip()]
    words = lambda s: re.findall(r"[a-z0-9]+", s.lower())
    docs = [Counter(words(s)) for s in parts]
    seen = Counter(w for d in docs for w in d)
    terms = {w for w in words(query) if len(w) > 2}
    score = []
    for d in docs:
        size = sum(d.values()) or 1
        s = sum(math.log(1 + len(docs) / seen[w]) * d[w] / (d[w] + 0.5 + size / 25) for w in terms if w in d)
        score.append(s * (1.3 if any(re.search(r"\d", w) for w in d) else 1))
    near = [score[i] + 0.3 * ((score[i - 1] if i else 0) + (score[i + 1] if i + 1 < len(score) else 0))
            for i in range(len(score))]
    keep, used = set(), 0
    for i in sorted(range(len(parts)), key=lambda i: -near[i]):
        cost = len(parts[i]) // 4 + 4
        if used + cost <= max_tokens:
            keep.add(i)
            used += cost
    return [(i, parts[i]) for i in sorted(keep)]


class Project:
    def __init__(self, services, inputs, student_text="", state=None):
        self.s = services
        self.state = state or {
            "status": "new", "inputs": inputs, "student_text": student_text, "answers": None, "brief": None,
            "pages": {}, "evidence": [], "still_missing": [], "searches_run": [], "analysis": None, "results": {},
            "tables": [], "tools": None, "report": None, "answers_qa": {}, "outcome_scores": {}, "missing_items": [],
            "versions": [], "suggestions": [], "change_log": [], "pending": None, "candidate": None, "waived": {},
            "person_checks": [], "set_b": {}, "runs": [], "started": date.today().isoformat(),
            "new_evidence_changes": 0, "edit_refused": []}

    # ----- model calls -----

    def ask(self, agent, partial=False, **values):
        system, user, schema = _load(agent)
        if agent == "writer":
            system = fill(system, {"banned_phrases": ", ".join(CONFIG["banned_phrases"])})
            if partial:
                schema = {**schema, "required": []}
        prompt, error = fill(user, values), ""
        for _ in range(2):
            text, tokens = self.s.call_model(CONFIG["models"][agent], system, prompt + error)
            # call_model may return a usage record ({"tokens", "input", "output", "cache_read", ...}).
            usage = tokens if isinstance(tokens, dict) else {"tokens": tokens}
            self.state["runs"].append({"agent": agent, "model": CONFIG["models"][agent], **usage})
            try:
                data = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip()))
            except json.JSONDecodeError as err:
                error = f"\n\nYour last reply was not valid JSON ({err}). Return the full JSON again."
                continue
            errors = [f"{'/'.join(map(str, e.path)) or 'top level'}: {e.message[:120]}"
                      for e in schema_errors(schema, data)]
            if not errors:
                return data
            error = "\n\nYour last reply did not fit the schema. Fix these and return the full JSON: " + "; ".join(errors[:6])
        raise NeedsPerson(f"{agent} returned an unusable reply twice{error}")

    @property
    def mode(self):
        return CONFIG["modes"][self.state["brief"]["mode"]]

    def tokens(self):
        return sum(r["tokens"] for r in self.state["runs"])

    # ----- stages 1 to 3: questions and brief -----

    def _plan(self, correction=""):
        st = self.state
        out = self.ask("planner", **st["inputs"], file_list="student data uploaded" if st["student_text"] else "",
                       student_answers=st["answers"], brief_correction=(
                           {"current_brief": st["brief"], "correction": correction} if correction else ""))
        if out["status"] == "confirm_brief":
            allowed = (st["answers"] or {}).get("Q4")
            if not allowed:
                raise NeedsPerson("the brief was prepared before Q4 (AI permission) was answered")
            st["brief"] = out
        st["status"] = out["status"]
        return out

    def start(self):
        return self._plan()

    def answer(self, answers):
        """answers: {"Q1": "...", "Q4": "..."}. If Q4 says AI is not allowed, pass ai_allowed=False."""
        self.state["answers"] = {**(self.state["answers"] or {}), **{k: v for k, v in answers.items() if v}}
        if answers.get("ai_allowed") is False:
            self.state["status"] = "stopped"
            return {"status": "stopped", "reason": "The institute does not allow AI-assisted work."}
        return self._plan()

    def correct_brief(self, correction):
        return self._plan(correction)

    def confirm_brief(self):
        if self.state["status"] != "confirm_brief":
            raise ValueError("there is no brief to confirm")
        self.state["status"] = "confirmed"

    # ----- stage 4: research and writing -----

    def _collect(self, queries, limit=None):
        """Search, read and save pages. Returns the ids of new pages."""
        st, found = self.state, []
        known = {p["url"] for p in st["pages"].values()}
        lists = []
        for query in queries:
            st["searches_run"].append(query)
            lists.append(list(self.s.search(query)))
        ranked = [u for tier in range(max(map(len, lists), default=0)) for l in lists if tier < len(l) for u in [l[tier]]]
        for url in dict.fromkeys(ranked):
            if len(found) >= (limit or CONFIG["max_pages"]):
                break
            if url in known:
                continue
            page = self.s.read_page(url)
            if page and page.get("text", "").strip():
                pid = f"P{len(st['pages']) + 1}"
                st["pages"][pid] = {**page, "url": url}
                known.add(url)
                found.append(pid)
        return found

    def _extract(self, page_ids, must_have, tokens=None):
        st, brief = self.state, self.state["brief"]
        aims = {"questions": brief["research_questions"], "outcomes": brief["outcomes"]}
        query = " ".join([q["text"] for q in brief["research_questions"]] + [o["text"] for o in brief["outcomes"]] + must_have)
        size, missing, full = self.mode["pages_per_batch"], [], []
        for start in range(0, len(page_ids), size):
            batch, lookup, blocks = page_ids[start:start + size], {}, []
            for pid in batch:
                page = st["pages"][pid]
                chosen = pick_passages(page["text"], query, tokens or self.mode["tokens_per_page"])
                lookup.update({f"{pid}.{i}": s for i, s in chosen})
                blocks.append(f"[{pid}] {page['title']} | {page['publisher']} | {page.get('date') or 'no date'}\n"
                              + "\n".join(f"{pid}.{i} {s}" for i, s in chosen))
            out = self.ask("researcher", rqs_and_outcomes=aims, must_have=must_have,
                           saved_claims=[e["claim"] for e in st["evidence"]], passages="\n\n".join(blocks))
            for item in out["evidence"]:
                labels = item["source_sentences"]
                if not all(l in lookup for l in labels) or len({l.split(".")[0] for l in labels}) != 1:
                    continue   # the model named a sentence that was not supplied
                page = st["pages"][labels[0].split(".")[0]]
                st["evidence"].append({
                    "id": f"E{len(st['evidence']) + 1}", "claim": item["claim"],
                    "source_text": " ".join(lookup[l] for l in labels), "authors": page.get("authors") or [],
                    "date": page.get("date") or "", "title": page["title"], "publisher": page["publisher"],
                    "journal": page.get("journal", ""), "url": page["url"], "accessed": date.today().isoformat(),
                    "grade": item["grade"], "must_have": item["must_have"], "is_rule": item["is_rule"],
                    "regulator_text": checks.is_regulator(page["url"])})
            missing += out["still_missing"]
            full += [f["page_id"] for f in out["open_in_full"] if f["page_id"] in batch]
        return missing, list(dict.fromkeys(full))

    def _research(self, queries, limit=None):
        st = self.state
        must_have = st["brief"]["must_have"]
        missing, full = self._extract(self._collect(queries, limit), must_have)
        have = lambda: {e["must_have"] for e in st["evidence"] if e["must_have"]}
        for pid in full[:self.mode["full_sections"]]:
            self._extract([pid], must_have, self.mode["full_section_tokens"])
        gaps = [m for m in must_have if m not in have()]
        searches = {m["item"]: m["search"] for m in missing}
        if gaps and self.tokens() < 0.9 * self.mode["soft_token_limit"]:
            queries = [searches.get(g) or g for g in gaps][:CONFIG["max_follow_up_searches"]]
            # Look again at pages already read, for the missing items only, then search.
            pages = self._collect(queries, limit=self.mode["pages_per_batch"])
            best = sorted(st["pages"], key=lambda p: -len(set(re.findall(r"\w+", " ".join(gaps).lower()))
                                                          & set(re.findall(r"\w+", st["pages"][p]["text"].lower()))))
            again = [p for p in best if p not in pages][:max(1, self.mode["pages_per_batch"] - len(pages))]
            self._extract(pages + again, gaps, self.mode["tokens_per_page"] // 2)
        st["still_missing"] = [m for m in must_have if m not in have()]

    @staticmethod
    def _line(e, with_source=False):
        """One evidence item on one line, which costs far fewer tokens than JSON."""
        rule = "" if not e["is_rule"] else (" | RULE, regulator text" if e["regulator_text"] else " | RULE, NOT regulator text")
        source = f' | SOURCE: "{e["source_text"]}"' if with_source else ""
        return f'{e["id"]} | {e["grade"]} | {(e["authors"] or [e["publisher"]])[0]}, {e["date"][:7] or "n.d."}{rule} | {e["claim"]}{source}'

    def _slim(self):
        return "\n".join(self._line(e) for e in self.state["evidence"])

    def _analyse(self, problems=""):
        st = self.state
        for _ in range(2):
            out = self.ask("analyst", brief=self._brief(), evidence=self._slim(), student_data=st["student_text"],
                           previous_analysis=st["analysis"] if problems else "", problems=problems)
            results, bad = checks.calculate(out, st["evidence"], st["student_text"])
            tables, more = checks.fill_tables(out, results)
            st.update(analysis=out, results=results, tables=tables)
            if not bad + more:
                return
            problems = bad + more
        self.state["calc_problems"] = problems

    def _brief(self):
        hide = {"status", "questions", "searches", "must_have", "reason"}
        return {k: v for k, v in self.state["brief"].items() if k not in hide}

    def _write(self, fix=None, fields=()):
        st, brief = self.state, self.state["brief"]
        analysis = {**{k: v for k, v in st["analysis"].items() if k not in ("tables", "calculations")},
                    "tables": st["tables"],
                    "calculations": {k: {"label": r["label"], "result": checks.indian_format(r["value"], r["decimals"]),
                                         "unit": r["unit"]} for k, r in st["results"].items()},
                    "not_found": st["still_missing"]}
        current = {f: st["report"][f] for f in fields if f in st["report"]} if fix else ""
        out = self.ask("writer", partial=bool(fix), expert_voice=brief["expert_voice"],
                       voice_samples=st["inputs"].get("voice_samples", ""), word_limit=str(brief["word_limit"]) if brief.get("word_limit") else
                       "No word limit: use the length the evidence and outcomes need, no padding",
                       brief=self._brief(), evidence=self._slim(), student_data=st["student_text"],
                       analysis=analysis, current_parts=current, parts_to_fix=fix or "")
        if fix and fields:
            out = {k: v for k, v in out.items() if k in fields}
        st["report"] = {**(st["report"] or {}), **out}

    def _edit(self, request="", fields=()):
        st = self.state
        if request:
            text = [{"field": p, "text": t} for p, t in checks.walk({f: st["report"][f] for f in fields if f in st["report"]})]
        elif st["brief"]["mode"] == "detailed":
            text = [{"field": p, "text": t} for p, t in checks.walk(st["report"])]
        else:
            text = checks.flag_sentences(st["report"])
        if not text:
            return
        out = self.ask("editor", expert_voice=st["brief"]["expert_voice"],
                       voice_samples=st["inputs"].get("voice_samples", ""), request=request, text=text)
        st["report"], refused = checks.apply_edits(st["report"], out["edits"])
        st["edit_refused"] += refused

    def _code_checks(self):
        st, r = self.state, self.state["report"]
        ev, stu = st["evidence"], st["student_text"]
        percent = self.s.similarity(to_markdown(st)) if self.s.similarity else None
        bad_sums = st.get("calc_problems") or []
        return {"A3": checks.check_numbers(r, st["tables"], ev, st["results"], stu),
                "A4": checks.check_references(r, st["tables"], ev, st["results"], self.s.link_ok),
                "A5": checks.check_rules(r, ev), "A7": checks.check_data_claims(r),
                "A8": checks.answer(not bad_sums, f"{len(st['results'])} calculations run", "; ".join(bad_sums), [], "analyst"),
                "A14": checks.check_complete(r, st["brief"]), "A15": checks.check_confidence(r, ev),
                "A17": checks.answer(True, f"{len(st['edit_refused'])} unsafe edits were refused"),
                "A18": checks.check_similarity(percent)}

    def _review(self, questions, fields=None):
        st, brief, r = self.state, self.state["brief"], self.state["report"]
        code = self._code_checks()
        shown = r if fields is None else {k: v for k, v in r.items() if k in {*fields, "executive_summary"}}
        cited = set(re.findall(r"E\d+", json.dumps([shown, st["tables"]])))
        # A second review sees only the evidence behind the changed parts.
        proof = "\n".join(self._line(e, e["id"] in cited) for e in st["evidence"] if fields is None or e["id"] in cited)
        if questions:
            out = self.ask("reviewer", questions=questions, checklists=brief["outcome_checklists"],
                           main_question=brief["main_question"], expert_voice=brief["expert_voice"], report=shown,
                           tables=st["tables"], evidence=proof, student_data=st["student_text"], code_checks=code,
                           change_log=[{k: c[k] for k in ("type", "request")} for c in st["change_log"]][-5:])
            given = {a["id"]: a for a in out["answers"]}
            for q in questions:
                a = given.get(q) or {"answer": "cannot_tell", "proof": "", "problem": "not answered", "fields": [], "fix_step": ""}
                if a["answer"] == "yes" and not a["proof"].strip() and q != "A1":
                    a = {**a, "answer": "cannot_tell", "problem": "no proof given", "fix_step": a["fix_step"] or "writer"}
                st["answers_qa"][q] = {k: v for k, v in a.items() if k != "id"}
            if "A1" in questions:
                scores, missing = checks.score_outcomes(out["outcome_match"], brief["outcome_checklists"])
                st["outcome_scores"], st["missing_items"] = scores, missing
                ok = bool(scores) and all(s >= CONFIG["outcome_pass_percent"] for s in scores.values())
                public = [m for m in missing if not m["private_data"]]
                a = st["answers_qa"]["A1"]
                st["answers_qa"]["A1"] = checks.answer(
                    ok, str(scores), "; ".join(f"{m['outcome_id']}: {m['missing'] or m['item']}" for m in missing),
                    a["fields"], (a["fix_step"] or "writer") if public else "")
        for q, result in code.items():   # a failed code check always wins
            if q not in CONFIG["reviewer_questions"] or result["answer"] != "yes":
                st["answers_qa"][q] = result

    def _settle(self, questions, fields=None):
        """Review, then fix and review again, at most twice."""
        st = self.state
        self._review(questions, fields)
        for round_no in range(CONFIG["max_fix_rounds"] + 1):
            decision, failed = checks.decide(st["answers_qa"], round_no, st["waived"])
            if decision != "fix":
                break
            todo = {q: st["answers_qa"][q] for q in failed if st["answers_qa"][q]["fix_step"]}
            steps = {a["fix_step"] for a in todo.values()}
            notes = [{"question": q, "problem": a["problem"], "fields": a["fields"]} for q, a in todo.items()]
            touched = sorted({f for a in todo.values() for f in a["fields"] if f in st["report"]})
            if "researcher" in steps:
                needs = [m["missing"] or m["item"] for m in st["missing_items"] if not m["private_data"]] \
                    or [n["problem"] for n in notes]
                self._extract(self._collect(needs[:CONFIG["max_follow_up_searches"]], self.mode["pages_per_batch"]), needs[:15])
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

    def run(self):
        st = self.state
        if st["status"] != "confirmed":
            raise ValueError("the student has not confirmed the brief")
        self._research(st["brief"]["searches"][:CONFIG["max_searches"]])
        if not st["evidence"]:
            raise NeedsPerson("no usable evidence was found")
        self._analyse()
        kinds = {st["brief"]["project_type"], st["brief"].get("second_type")} - {"desk_research", None}
        if kinds:
            st["tools"] = self.ask("toolmaker", brief=self._brief(), evidence=self._slim())
        self._write()
        self._edit()
        result = self._settle(CONFIG["reviewer_questions"])
        self._save_version()
        return result

    def person_decision(self, question, name, reason):
        """A named person accepts a check that is still open."""
        if question in CONFIG["never_waived"]:
            raise ValueError(f"{question} must be fixed; it cannot be waived")
        if not name.strip() or not reason.strip():
            raise ValueError("a name and a reason are required")
        st = self.state
        st["waived"][question] = {"name": name, "reason": reason}
        st["person_checks"].append({"name": name, "what": f"{question}: {reason}", "date": date.today().isoformat()})
        if checks.decide(st["answers_qa"], 0, st["waived"])[0] == "release_to_student":
            st["status"] = "with_student"
        return st["status"]

    # ----- stages 5 and 6: suggestions and changes -----

    KEEP = ("report", "analysis", "results", "tables", "evidence", "brief", "answers_qa", "outcome_scores",
            "missing_items", "still_missing", "waived")

    def _snapshot(self):
        return copy.deepcopy({k: self.state[k] for k in self.KEEP})

    def _save_version(self):
        self.state["versions"].append(self._snapshot())

    def _outline(self):
        r = self.state["report"]
        return {k: r[k] for k in ("title", "executive_summary", "findings", "not_found", "limitations")} | {
            "calculations": self.state["analysis"]["calculations"], "ideas": [x["idea"] for x in r["recommendations"]]}

    def _revise(self, mode, request="", selection="", fields=()):
        st = self.state
        return self.ask("reviser", mode=mode, brief=self._brief(), report_outline=self._outline(),
                        selected_parts={f: st["report"][f] for f in fields if f in st["report"]},
                        quality_review={"scores": st["outcome_scores"], "missing": st["missing_items"]},
                        request=request, selection=selection,
                        change_log=[{k: c[k] for k in ("type", "request", "decision")} for c in st["change_log"]] + st["suggestions"])

    def suggest(self):
        self._ready()
        out = self._revise("suggest")
        self.state["suggestions"] += out.get("suggestions", [])
        return out.get("suggestions", [])

    def _ready(self):
        if self.state["status"] != "with_student":
            raise ValueError(f"not possible while the report is '{self.state['status']}'")

    def request_change(self, request, selection="", fields=()):
        self._ready()
        out = self._revise("change", request, selection, fields)
        if out["status"] in ("ready", "confirm"):
            if not out.get("changes"):
                raise NeedsPerson("the reviser accepted a request without listing a change")
            self.state["pending"] = {"request": request, "changes": out["changes"]}
            if all(c["type"] == "wording" for c in out["changes"]):
                return self.confirm_change()
            out["status"] = "confirm"
        return out

    def confirm_change(self):
        """Make the pending change and show it. Nothing is final until keep()."""
        self._ready()
        st, pending = self.state, self.state["pending"]
        if not pending:
            raise ValueError("there is no change to confirm")
        kinds = [c["type"] for c in pending["changes"]]
        if "new_question" in kinds:
            st["pending"], st["status"] = None, "needs_new_brief"
            return {"status": "needs_new_brief", "message": "Use correct_brief(), then confirm and run again."}
        if "new_evidence" in kinds:
            if st["new_evidence_changes"] >= CONFIG["max_new_evidence_changes"]:
                st["pending"] = None
                return {"status": "limit_reached"}
            st["new_evidence_changes"] += 1
        before, before_status = self._snapshot(), st["status"]
        fields = sorted({f for c in pending["changes"] for f in c["fields"] if f in st["report"]})
        notes = [{"student_request": pending["request"], "instruction": c["instruction"]} for c in pending["changes"]]
        try:
            for change in pending["changes"]:
                if change["type"] == "new_evidence":
                    self._extract(self._collect(change["searches"], self.mode["pages_per_batch"]), [change["instruction"]])
            if set(kinds) & {"new_evidence", "assumption"}:
                st["calc_problems"] = []
                self._analyse(notes)
            if set(kinds) - {"wording"}:
                self._write(notes, fields)
            if "wording" in kinds:
                self._edit(pending["request"], fields)
            questions = [q for q in CONFIG["reviewer_questions"]
                         if any(q in CONFIG["checks_by_change"][k] for k in kinds)]
            st["waived"] = {q: w for q, w in st["waived"].items() if q == "A18" and kinds == ["wording"]}
            result = self._settle(questions, fields)
        except Exception:
            st.update(before, status=before_status, pending=None)
            raise
        diff = [{"field": f, "before": before["report"][f], "after": st["report"][f]}
                for f in st["report"] if before["report"].get(f) != st["report"][f]]
        st["candidate"] = {"before": before, "request": pending["request"], "type": "+".join(dict.fromkeys(kinds)), "diff": diff}
        st["pending"], st["status"] = None, "change_shown"
        return {"status": "change_shown", "diff": diff, "open_checks": result["open_checks"]}

    def _close_change(self, kept):
        st, c = self.state, self.state["candidate"]
        if not c:
            raise ValueError("there is no change to keep or undo")
        st["change_log"].append({"request": c["request"], "type": c["type"], "decision": "kept" if kept else "undone",
                                 "fields": [d["field"] for d in c["diff"]], "date": date.today().isoformat()})
        st["candidate"] = None

    def keep(self):
        self._close_change(True)
        self._save_version()
        ok = checks.decide(self.state["answers_qa"], 0, self.state["waived"])[0] == "release_to_student"
        self.state["status"] = "with_student" if ok else "with_person"
        return self.state["status"]

    def undo(self):
        before = self.state["candidate"]["before"] if self.state["candidate"] else None
        self._close_change(False)
        self.state.update(before, status="with_student")
        return "with_student"

    # ----- stage 7: final -----

    def finalise(self, set_b):
        """set_b: {"B1": text, ..., "B3": True}. B3 means the five key sources were opened."""
        self._ready()
        self.state["set_b"] = set_b
        if set_b.get("B3") is not True:
            return {"status": "blocked", "reason": "The student has not opened the five key sources."}
        self.state["answers_qa"].update({q: a for q, a in self._code_checks().items()
                                         if q not in CONFIG["reviewer_questions"] or a["answer"] != "yes"})
        decision, failed = checks.decide(self.state["answers_qa"], CONFIG["max_fix_rounds"], self.state["waived"])
        if failed:
            self.state["status"] = "with_person"
            return {"status": "with_person", "open_checks": failed}
        self.state["status"] = "final"
        return {"status": "final", "markdown": to_markdown(self.state)}

    def key_sources(self, count=5):
        text = json.dumps([self.state["report"], self.state["tables"]])
        uses = Counter()
        for e in self.state["evidence"]:
            uses[(e["title"], e["url"])] += len(re.findall(rf"\b{e['id']}\b", text))
        return [{"title": t, "url": u} for (t, u), n in uses.most_common(count) if n]
