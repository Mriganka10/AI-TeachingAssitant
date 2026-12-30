"""Deep Research projects on the research framework 1.0, behind the existing /api/deep-research API.

A framework project is an AgentJob like the earlier engine's, with project["engine"] == "framework"
and the framework's own state in project["fw"]. The page sees the same fields as before (stage,
plan, review, pending_change, suggestions, set_b ...), so the questions, brief and change screens
work unchanged; the report itself is the framework's rendering (render.to_markdown), shown as HTML.
"""

from __future__ import annotations

import copy
import html
import json
import re
from collections import Counter
from datetime import UTC, datetime

from app.core.config import settings

from . import checks
from .checks import CONFIG
from .pipeline import NeedsPerson
from .project import AppProject, usage_by_agent
from .render import PARTS, to_markdown
from .services import ServiceError, Web, make_services

ENGINE = "framework"
# Tests and the offline runs put a scripted model and web here: (call_model, Web) or None.
FAKE_SERVICES = None

STAGE = {"new": "planning", "needs_input": "needs_input", "needs_answers": "questions", "stopped": "stopped",
         "confirm_brief": "brief", "confirmed": "brief", "with_student": "review", "with_person": "held",
         "change_shown": "review", "needs_new_brief": "brief", "final": "final"}
CHECK_NAMES = {
    "A1": "Is every expected outcome covered?",
    "A2": "Does the first paragraph answer the main question?",
    "A3": "Does every figure have a reference and match its source?",
    "A4": "Does each cited source support the claim, and does every link open?",
    "A5": "Is every claim about a law or rule supported by the regulator's own current text?",
    "A6": "Where sources disagree, does the report say so and explain which one it followed?",
    "A7": "Is every survey, interview or test claim backed by data?",
    "A8": "Is every calculation correct?",
    "A9": "Is every estimate, score and assumption labelled as judgement?",
    "A10": "Does each recommendation follow from a finding, and could it lawfully start today?",
    "A11": "Is the strongest argument against the main recommendation included?",
    "A12": "Would the text stop making sense under another organisation's name?",
    "A13": "Is the report fair to the people it describes and free of private details?",
    "A14": "Are the limitations and missing data complete and honest?",
    "A15": "Does each finding's confidence match the grade of its sources?",
    "A16": "Is the expert voice recognisable?",
    "A17": "Were only safe edits made (no figure, reference or name changed)?",
    "A18": "Is the text original (not copied from the sources)?",
}
FIELD_NAMES = {"executive_summary": "Executive summary", "problem": "Problem and questions", "context": "Context",
               "stakeholders": "Stakeholders", "priority_group": "Priority group", "competitors": "Competitors",
               "own_position": "Own position", "findings": "Findings", "discussion": "Discussion",
               "source_disagreements": "Source disagreements", "counter_argument": "Counter-argument",
               "recommendations": "Recommendations", "rejected_option": "Rejected option", "roadmap": "Roadmap",
               "funding": "Funding", "risks": "Risks", "limitations": "Limitations", "not_found": "Not found",
               "ethics": "Ethics", "further_research": "Further research", "literature_review": "Literature review",
               "method": "Method", "title": "Title", "keywords": "Keywords"}


def is_framework(project: dict) -> bool:
    return project.get("engine") == ENGINE


def new_engine() -> str:
    return ENGINE if (settings.deep_research_engine or ENGINE).lower() == ENGINE else "legacy"


def _now() -> str:
    return datetime.now(UTC).isoformat()


# ---------------------------------------------------------------------------
# Building the framework project
# ---------------------------------------------------------------------------

# A direct run asks nobody anything: these stand in for the five planning questions. The planner
# sets the outcomes itself when none is given, and no word limit applies (word_limit 0).
DIRECT_ANSWERS = {
    "Q1": "Direct run: no questions were asked. Readers: the person who asked, and the organisation's "
          "leadership or the field's specialists, deciding what to do next.",
    "Q2": "The outcomes in the order the problem statement implies.",
    "Q3": "Public sources only, plus any files the person attached.",
    "Q4": "AI-assisted work is allowed with an AI use statement; standard layout; no word limit; APA 7.",
    "Q5": "No option has been favoured or ruled out: compare them on the same criteria.",
}
NOT_GIVEN = "Not given: set the outcomes yourself from the problem statement."
READ_REASONABLY = ("Direct run, second try: do not return needs_input unless the problem statement has nothing "
                   "to research. Take the most reasonable reading of it, and state that reading as an assumption.")


def is_direct(project: dict) -> bool:
    """Projects started from the one-box form: no expected outcome, no questions, no word limit."""
    return bool(project.get("direct"))


def _inputs(project: dict) -> dict:
    i = project.get("inputs") or {}
    outcome = i.get("expected_outcome", "") or (NOT_GIVEN if is_direct(project) else "")
    return {"problem_statement": i.get("problem_statement", ""), "expected_outcome": outcome,
            "organisation": i.get("organisation", ""), "sector": i.get("sector", ""), "level": i.get("level", "MBA"),
            "voice_samples": ""}


def build(project: dict, *, student_text: str = "", progress=None, allowance_left: int | None = None) -> AppProject:
    if FAKE_SERVICES:
        call_model, web = FAKE_SERVICES()
    elif settings.llm_service_mode == "mock":
        from .simulate import SimModel, SimWeb

        call_model, web = SimModel(), SimWeb()
    else:
        call_model, web = None, Web()
    fw = project.get("fw")
    if fw:  # pages read earlier count as read (link check) and as sources (copy check)
        web.texts = {p["url"]: p.get("text", "") for p in fw.get("pages", {}).values()}
        web.read_ok = set(web.texts)
        # Searches of earlier steps keep counting (each step builds a new Web).
        web.searches = dict(fw.get("search_use") or {})
        web.search_usage = dict(fw.get("search_tokens") or {})
    services, web = make_services(web, call_model=call_model)
    proj = AppProject(services, _inputs(project), student_text=student_text or (fw or {}).get("student_text", ""),
                      state=fw, progress=progress, web=web, allowance_left=allowance_left,
                      serve_anyway=is_direct(project))
    project["fw"] = proj.state
    return proj


# ---------------------------------------------------------------------------
# Background steps
# ---------------------------------------------------------------------------

def run_action(project: dict, kind: str, *, student_text: str, progress, allowance_left: int | None = None) -> None:
    """Run one queued step. Raises ServiceError or NeedsPerson with a message fit to show.
    allowance_left: tokens the user may still spend today (None: no daily limit)."""
    proj = build(project, student_text=student_text, progress=progress, allowance_left=allowance_left)
    st = proj.state
    if kind == "direct":
        _direct(proj, project)
    elif kind == "plan":
        if project.get("brief_correction") and st["status"] == "confirm_brief":
            out = proj.correct_brief(project.pop("brief_correction"))
        elif project.get("answers") is not None and st["status"] in ("needs_answers", "stopped"):
            given = {a["id"]: a["answer"] for a in project["answers"] if a.get("source") == "student" and a.get("answer")}
            out = proj.answer({**given, "ai_allowed": project.get("ai_allowed")})
        else:
            out = proj.start()
        _choose_voice(project, st)
        project["plan"] = plan_view(out, st)
    elif kind == "research":
        if st["status"] == "confirm_brief":
            proj.confirm_brief()
        _choose_voice(project, st)
        proj.run()
        _version(project, "First report")
        if st["status"] == "with_student":
            _suggest(proj, project)
    elif kind == "plan_change":
        pending = project.get("pending_change") or {}
        out = proj.request_change(pending.get("request", ""), selection=pending.get("selection") or "", fields=())
        _pending_from(project, out)
    elif kind == "apply_change":
        out = proj.confirm_change()
        if out.get("status") == "needs_new_brief":
            project["pending_change"] = None
            project["plan"] = plan_view({"status": "confirm_brief"}, st)
            st["status"] = "confirm_brief"
            project["error"] = "This change asks a different main question: correct the brief, then run the research again."
        elif out.get("status") == "limit_reached":
            project["pending_change"] = {**(project.get("pending_change") or {}), "status": "declined",
                                         "message": "This report has used all its new-evidence changes. You can still "
                                                    "change wording, emphasis and assumptions."}
        else:
            _pending_from(project, out)
    elif kind == "suggest":
        _suggest(proj, project)
    elif kind == "finalise":
        answers = project.get("set_b") or {}
        b3 = bool(re.match(r"\s*(yes|y|i have|done)\b", answers.get("B3", ""), re.IGNORECASE))
        out = proj.finalise({**{k: v for k, v in answers.items() if k != "B3"}, "B3": b3})
        if out.get("status") == "blocked":
            project["error"] = out.get("reason", "")
        elif out.get("status") == "with_person":
            project["error"] = "The final checks found problems, so a person must look at the report before it is final."
    project["stage"] = STAGE.get(st["status"], "failed")
    if st.get("status") == "change_shown" or (project.get("pending_change") or {}).get("status") in ("awaiting_confirm", "needs_answer", "declined"):
        project["stage"] = "review"
    serve(project)


def _direct(proj: AppProject, project: dict) -> None:
    """Problem statement to report in one go: plan with the stand-in answers, confirm, research.
    A step that already finished (on "Try again") is not run again."""
    st = proj.state
    if st["status"] in ("new", "needs_input", "needs_answers", "stopped"):
        st["answers"] = dict(DIRECT_ANSWERS)
        out = proj._plan()
        if out["status"] == "needs_answers":   # the planner asked anyway: once more, with the same answers
            out = proj._plan()
        if out["status"] == "needs_input":
            # Unclear problem statement: proceed on the most reasonable reading, stated as an
            # assumption in the report. Only a statement with nothing to research is sent back.
            st["answers"] = {**DIRECT_ANSWERS, "Q0": READ_REASONABLY}
            out = proj._plan()
        if out["status"] == "needs_answers":
            raise NeedsPerson("the planner asked questions in a direct run twice")
        project["plan"] = plan_view(out, st)
        if out["status"] != "confirm_brief":
            return
    if st["status"] == "confirm_brief":
        st["brief"]["word_limit"] = 0
        proj.confirm_brief()
    if st["status"] == "confirmed":
        proj.run()
        _version(project, "First report")


def serve(project: dict) -> bool:
    """One-step projects are never held for a person: a report whose checks are still open goes to
    the user with those checks listed at the top (page, Word and PDF). True if it changed anything."""
    st = project.get("fw") or {}
    if not is_direct(project) or not st.get("report"):
        return False
    changed = False
    if st.get("status") == "with_person":
        st["status"] = "with_student"   # change requests stay possible
        changed = True
    if project.get("stage") == "held":
        project["stage"] = "review"
        changed = True
    return changed


def open_checks(st: dict) -> list[dict]:
    """Checks the review could not pass and nobody accepted, with the reviewer's reason."""
    waived = st.get("waived") or {}
    return [{"id": q, "question": CHECK_NAMES.get(q, q), "problem": (a.get("problem") or "").strip()}
            for q, a in sorted((st.get("answers_qa") or {}).items(), key=lambda x: int(x[0][1:]))
            if a.get("answer") not in ("yes", "not_run") and q not in waived]


def report_markdown(project: dict) -> str:
    """The report as Markdown. One-step projects: no draft mark, and any open checks listed first."""
    st = project.get("fw") or {}
    if not is_direct(project):
        return to_markdown(st)
    text = to_markdown(st, draft=False)
    checks = open_checks(st)
    if not checks:
        return text
    lines = [("> **Points to check before you use this report.** The final review could not confirm these, "
              "so check them against the sources in the reference list:"), ">"]
    lines += [f"> - {c['question']}" + (f" {c['problem']}" if c["problem"] else "") for c in checks]
    title, _, rest = text.partition("\n")
    return f"{title}\n\n" + "\n".join(lines) + "\n\n" + rest.lstrip("\n")


def needs_export(project: dict) -> bool:
    """A finished report whose current version has no Word and PDF files yet."""
    st = project.get("fw") or {}
    return (is_direct(project) and bool(st.get("report")) and project.get("stage") == "review"
            and project.get("export_version") != len(project.get("fw_versions") or []))


def _choose_voice(project: dict, st: dict) -> None:
    voice = (project.get("inputs") or {}).get("voice_choice") or "auto"
    if st.get("brief") and voice != "auto":
        st["brief"]["expert_voice"] = voice


def _suggest(proj: AppProject, project: dict) -> None:
    try:
        suggestions = proj.suggest()
    except (ServiceError, NeedsPerson, ValueError):
        suggestions = []
    project["suggestions"] = [{"id": f"S{i}", "change": s["change"], "reason": s["reason"], "type": s["type"],
                               "parts": [FIELD_NAMES.get(f, f) for f in s.get("fields") or []]}
                              for i, s in enumerate(suggestions[-5:], start=1)]


def _version(project: dict, note: str) -> None:
    versions = project.setdefault("fw_versions", [])
    versions.append({"version": len(versions) + 1, "note": note[:120], "created_at": _now()})


def _pending_from(project: dict, out: dict) -> None:
    pending = project.get("pending_change") or {}
    status = out.get("status")
    changes = [{**c, "parts": [FIELD_NAMES.get(f, f) for f in c.get("fields") or []]} for c in out.get("changes") or []]
    if status == "change_shown":
        st = project["fw"]
        diff = (st.get("candidate") or {}).get("diff") or []
        failing = sorted(out.get("open_checks") or {})
        pending.update({"status": "proposed", "compare": [_compare(d) for d in diff],
                        "review": {"decision": "release", "failing": failing}, "applied_at": _now()})
    else:
        pending.update({"status": {"confirm": "awaiting_confirm", "needs_answer": "needs_answer",
                                   "declined": "declined"}.get(status, "awaiting_confirm"),
                        "plan": {"changes": changes or (pending.get("plan") or {}).get("changes") or []},
                        "message": out.get("message_to_student", ""), "question": out.get("question", "")})
    project["pending_change"] = pending


def _flat(value) -> str:
    if isinstance(value, str):
        return value
    return "\n".join(text for _, text in checks.walk(value))


def _compare(item: dict) -> dict:
    field = item["field"]
    return {"part": FIELD_NAMES.get(field, field), "name": FIELD_NAMES.get(field, field),
            "before": _flat(item.get("before")), "after": _flat(item.get("after"))}


# ---------------------------------------------------------------------------
# Steps without a model (called by the endpoints)
# ---------------------------------------------------------------------------

def keep(project: dict) -> None:
    proj = build(project)
    note = ((proj.state.get("candidate") or {}).get("request") or "Change")[:120]
    proj.keep()
    _version(project, note)
    project["pending_change"] = None
    project["stage"] = STAGE.get(proj.state["status"], "review")
    serve(project)


def undo(project: dict) -> None:
    proj = build(project)
    if proj.state.get("candidate"):
        proj.undo()
    proj.state["pending"] = None
    project["pending_change"] = None
    project["stage"] = "review"


def cancel(project: dict) -> None:
    st = project.get("fw") or {}
    if st.get("candidate"):
        undo(project)
        return
    st["pending"] = None
    project["pending_change"] = None


def restore(project: dict, number: int) -> bool:
    st = project.get("fw") or {}
    versions = st.get("versions") or []
    if not 1 <= number <= len(versions):
        return False
    st.update(copy.deepcopy(versions[number - 1]))
    st["status"] = "with_student"
    st["change_log"].append({"request": f"Restored version {number}", "type": "restore", "decision": "kept",
                             "fields": [], "date": _now()[:10]})
    _version(project, f"Restored version {number}")
    st["versions"].append(copy.deepcopy(versions[number - 1]))
    project["stage"] = "review"
    return True


def release(project: dict, *, name: str, reason: str) -> list[str]:
    """A named person accepts the open checks. Returns the checks that can never be waived and are
    still open (then the report stays held)."""
    proj = build(project)
    st = proj.state
    failed = [q for q, a in st["answers_qa"].items() if a["answer"] != "yes" and q not in st["waived"]]
    blocked = [q for q in failed if q in CONFIG["never_waived"]]
    if blocked:
        return blocked
    for question in failed:
        proj.person_decision(question, name, reason)
    st["status"] = "with_student"
    project["stage"] = "review"
    return []


# ---------------------------------------------------------------------------
# What the page sees
# ---------------------------------------------------------------------------

def plan_view(out: dict, st: dict) -> dict:
    status = out.get("status")
    view = {"status": status}
    if status == "needs_input":
        view["input_issues"] = [q.get("text", "") for q in out.get("questions") or []] or [out.get("reason", "")]
    elif status == "needs_answers":
        questions = []
        for q in out.get("questions") or []:
            questions.append({"id": q.get("id"), "text": q.get("text"), "suggested_answer": q.get("suggested_answer", ""),
                              "what_it_changes": q.get("what_it_changes", "")})
        view["questions"] = questions
    elif status == "stopped":
        view["stop_reason"] = out.get("reason") or "The institute does not allow AI-assisted work."
    brief = st.get("brief")
    if brief and status in ("confirm_brief", None):
        view.update({k: brief.get(k) for k in ("outcomes", "project_type", "second_type", "subject", "main_question",
                                               "research_questions", "framework", "outcome_map", "expert_voice",
                                               "mode", "layout", "word_limit", "referencing_style", "assumptions",
                                               "data_to_collect", "must_have", "outcome_checklists")})
        view["scope"] = {"covers": brief.get("scope", ""), "excludes": ""}
        view["status"] = "confirm_brief"
    return view


def report_html(project: dict) -> str:
    """The framework's rendering as safe HTML (model text is escaped; only the layout is HTML)."""
    import markdown

    text = html.escape(report_markdown(project), quote=False)
    body = markdown.markdown(text, extensions=["tables"])
    return re.sub(r'(?<!["=])(https?://[^\s<]+)', lambda m: f'<a href="{m.group(1)}" target="_blank" '
                  f'rel="noopener noreferrer">{m.group(1)}</a>', body)


def key_sources(st: dict, count: int = 5) -> list[dict]:
    text = json.dumps([st.get("report"), st.get("tables")])
    uses = Counter()
    by_url = {}
    for e in st.get("evidence") or []:
        uses[e["url"]] += len(re.findall(rf"\b{e['id']}\b", text))
        by_url.setdefault(e["url"], e)
    return [{"id": by_url[u]["id"], "title": by_url[u]["title"], "publisher": by_url[u]["publisher"], "url": u,
             "grade": by_url[u]["grade"], "date": by_url[u]["date"]} for u, n in uses.most_common(count) if n]


def serialize(job, project: dict, *, artifacts: list[dict], set_b: list[tuple[str, str]]) -> dict:
    st = project.get("fw") or {}
    stage = project.get("stage", "planning")
    held = stage == "held"
    report = st.get("report") or {}
    answers = st.get("answers_qa") or {}
    failing = [q for q, a in answers.items() if a["answer"] != "yes" and q not in (st.get("waived") or {})]
    outcomes = {o["id"]: o["text"] for o in (st.get("brief") or {}).get("outcomes") or []}
    used = st.get("new_evidence_changes") or 0
    fw_versions = project.get("fw_versions") or []
    return {
        "id": job.id,
        "engine_version": ENGINE,
        "title": report.get("title") or (st.get("brief") or {}).get("main_question")
        or (project.get("inputs") or {}).get("problem_statement", "")[:120],
        "stage": stage,
        "busy": job.status == "running",
        "progress": project.get("progress") or [],
        "error": project.get("error") or "",
        "inputs": project.get("inputs") or {},
        "files": project.get("files") or [],
        "plan": project.get("plan") or {},
        "answers": project.get("answers") or [],
        "report": {"title": report.get("title")} if report and not held else None,
        "report_html": report_html(project) if report and not held else "",
        "open_checks": open_checks(st) if is_direct(project) and report and not held else [],
        "current_version": len(fw_versions),
        "versions": fw_versions,
        "evidence_log": [{"id": e["id"], "claim": e["claim"], "title": e["title"], "publisher": e["publisher"],
                          "author": ", ".join(e.get("authors") or []), "date": e["date"], "url": e["url"],
                          "grade": e["grade"], "quote_verified": True, "source": "web"}
                         for e in st.get("evidence") or []] if not held else [],
        "review": {"decision": "release" if not failing else "stop", "failing": failing,
                   "answers": [{"id": q, "answer": a["answer"], "problem": a.get("problem", ""),
                                "question": CHECK_NAMES.get(q, q)} for q, a in sorted(answers.items(), key=lambda x: int(x[0][1:]))]},
        "outcome_scores": [{"id": o, "text": outcomes.get(o, ""), "percent": p} for o, p in (st.get("outcome_scores") or {}).items()],
        "missing_items": [m for m in st.get("missing_items") or []][:20],
        "still_missing": st.get("still_missing") or [],
        "held_reason": "A quality check is still open after the automatic fixes, so the report is waiting for a person "
                       "to review it. You will be able to open it once it is released." if held else "",
        "suggestions": project.get("suggestions") or [],
        "pending_change": project.get("pending_change"),
        "change_log": [{"status": c.get("decision"), "request": c.get("request"), "at": c.get("date")}
                       for c in st.get("change_log") or []],
        "audience": "researcher" if (project.get("audience") == "researcher") else "student",
        "set_b": {"questions": [{"id": i, "text": t} for i, t in set_b], "answers": project.get("set_b") or {}},
        "key_sources": key_sources(st) if not held else [],
        "assumptions": list((st.get("brief") or {}).get("assumptions") or [])[:20] if not held else [],
        "new_evidence_left": max(0, CONFIG["max_new_evidence_changes"] - used),
        "parts": PARTS,
        "artifacts": artifacts if stage == "final" or (is_direct(project) and not needs_export(project)) else [],
        "direct": is_direct(project),
        "exporting": is_direct(project) and needs_export(project) and job.status == "running",
        "started_at": job.started_at,
        "usage": usage_by_agent(st),
        "budget": settings.deep_research_token_budget,
        "budget_notes": st.get("budget_notes") or [],
        "engine": "",
    }


def title(project: dict) -> str:
    st = project.get("fw") or {}
    return ((st.get("report") or {}).get("title") or (st.get("brief") or {}).get("main_question")
            or (project.get("inputs") or {}).get("problem_statement", "")[:120])


def held_failing(project: dict) -> list[dict]:
    st = project.get("fw") or {}
    return [{"id": q, "problem": a.get("problem"), "question": CHECK_NAMES.get(q, q),
             "can_waive": q not in CONFIG["never_waived"]}
            for q, a in (st.get("answers_qa") or {}).items() if a["answer"] != "yes" and q not in (st.get("waived") or {})]
