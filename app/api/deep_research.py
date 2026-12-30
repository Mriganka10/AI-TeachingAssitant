"""Deep Research for students and researchers (the Kairoz business research framework).

A project is one AgentJob of type "deep_research"; its result holds the whole project: inputs,
the planner's questions and brief, the evidence log, the analysis, every version of the report,
the quality review, suggestions, the change in progress, the change log and the student's Set B
answers. Every Claude step runs in the background (the worker in production); the page polls
GET /api/deep-research/{id} and shows the step in progress.

Stages: planning -> needs_input | questions -> brief -> researching -> review (or held) ->
changing ... -> finalising -> final. "stopped" when the institute does not allow AI-assisted work.
"""

from __future__ import annotations

import copy
import logging
import re
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.deep_research import pipeline, prompts
from app.agents.deep_research.claude_api import DeepResearchError
from app.agents.research_framework import allowance, app_engine
from app.agents.research_framework.pipeline import NeedsPerson
from app.agents.research_framework.services import BUSY, SEARCH_BUSY, ServiceError
from app.core.audit import audit
from app.core.auth import CurrentUser, current_user, is_student
from app.core.config import settings
from app.core.database import get_db
from app.core.models import AgentJob, Artifact, SourceDocument
from app.core.usage import record_usage

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/deep-research", tags=["deep research"])
AGENT_TYPE = "deep_research"
BUSY_STAGES = {"planning", "researching", "changing", "finalising"}
MAX_FILES = 5
FILE_CHARS = 12_000


# ---------------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------------

class StartProject(BaseModel):
    problem_statement: str = Field(min_length=10, max_length=3000)
    # Not asked on the framework's one-box form: the planner sets the outcomes from the problem.
    expected_outcome: str = Field(default="", max_length=4000)
    organisation: str = Field(default="", max_length=200)
    sector: str = Field(default="", max_length=200)
    level: str = Field(default="MBA", max_length=40)
    institute: str = Field(default="", max_length=200)
    team_name: str = Field(default="", max_length=200)
    voice_choice: str = Field(default="auto", max_length=40)
    file_ids: list[str] = Field(default_factory=list, max_length=MAX_FILES)


class Answer(BaseModel):
    id: str = Field(max_length=10)
    answer: str = Field(default="", max_length=2000)
    skipped: bool = False


class Answers(BaseModel):
    answers: list[Answer] = Field(max_length=8)
    voice_choice: str | None = Field(default=None, max_length=40)
    # The yes or no part of question 4, from a button (framework projects): never left to a model.
    ai_allowed: bool | None = None


class Correction(BaseModel):
    correction: str = Field(min_length=3, max_length=2000)


class ChangeRequest(BaseModel):
    request: str = Field(min_length=3, max_length=2000)
    selection: str = Field(default="", max_length=3000)
    suggestion_id: str = Field(default="", max_length=10)


class SetB(BaseModel):
    answers: dict[str, str] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Access
# ---------------------------------------------------------------------------

def research_user(user: CurrentUser = Depends(current_user)) -> CurrentUser:
    """Students, and staff in the Research workspace."""
    if not settings.deep_research_enabled:
        raise HTTPException(status_code=503, detail="Deep Research is switched off.")
    if not is_student(user.role) and user.portal != "researcher":
        raise HTTPException(status_code=403, detail='Deep Research is in the Research workspace. Use "Switch to '
                                                    'Research" in the sidebar to open it.')
    return user


def library_collections(user: CurrentUser) -> tuple[str, ...]:
    """The files a project may use as the student's data: the knowledge base or research files."""
    return ("knowledge_base",) if is_student(user.role) else ("research_papers", "manuscripts")


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _project_job(db: Session, project_id: str, user: CurrentUser) -> AgentJob:
    job = db.scalar(select(AgentJob).where(AgentJob.id == project_id, AgentJob.tenant_id == user.tenant_id,
                                           AgentJob.agent_type == AGENT_TYPE))
    if not job:
        raise HTTPException(status_code=404, detail="That research project was not found.")
    return job


def _state(job: AgentJob) -> dict:
    return copy.deepcopy(job.result_payload or {})


def _save(job: AgentJob, project: dict) -> None:
    job.result_payload = copy.deepcopy(project)


def _require_stage(project: dict, *stages: str) -> None:
    if project.get("stage") in BUSY_STAGES:
        raise HTTPException(status_code=409, detail="Wait for the current step to finish.")
    if stages and project.get("stage") not in stages:
        raise HTTPException(status_code=409, detail="That is not possible at this stage of the project.")


BUSY_MESSAGES = (BUSY, SEARCH_BUSY)

# Steps that call a model (export does not).
SPENDING = {"plan", "research", "direct", "plan_change", "apply_change", "suggest", "finalise"}


def _queue(db: Session, job: AgentJob, project: dict, *, action: dict, stage: str,
           background_tasks: BackgroundTasks) -> None:
    if (app_engine.is_framework(project) and action.get("kind") in SPENDING and allowance.limit()
            and allowance.used_today(db, tenant_id=job.tenant_id, email=job.created_by) >= allowance.limit()):
        raise HTTPException(status_code=429, detail=allowance.message())
    project["action"] = action
    project["last_action"] = action
    project["stage_before"] = project.get("stage")
    project["stage"] = stage
    project["error"] = ""
    project["progress"] = []
    _save(job, project)
    job.status = "running"
    job.error_message = None
    db.commit()
    from app.api.routes import run_agent_job
    from app.core.job_queue import enqueue_agent_job

    if settings.uses_sqs_agent_queue:
        try:
            enqueue_agent_job(job.id)
        except Exception as exc:
            project["stage"] = project.get("stage_before") or "failed"
            project["error"] = "The research queue is temporarily unavailable. Please try again."
            _save(job, project)
            job.status = "completed"
            db.commit()
            raise HTTPException(status_code=503, detail=project["error"]) from exc
    else:
        background_tasks.add_task(run_agent_job, job.id)


# ---------------------------------------------------------------------------
# What the page sees
# ---------------------------------------------------------------------------

def _key_sources(project: dict) -> list[dict]:
    from app.agents.deep_research.checks import report_cited_ids

    report = pipeline.current_report(project)
    cited = report_cited_ids(report)
    used = [item for item in project.get("evidence_log") or [] if item.get("id") in cited]
    used.sort(key=lambda item: ({"A": 0, "B": 1, "C": 2}.get(item.get("grade"), 3), int(item["id"][1:])))
    return [{k: item.get(k) for k in ("id", "title", "publisher", "url", "grade", "date")} for item in used[:5]]


def _assumptions(project: dict) -> list[str]:
    report = pipeline.current_report(project)
    found = list((project.get("plan") or {}).get("assumptions") or [])
    for rec in report.get("recommendations") or []:
        found += [f"{rec.get('idea')}: {a}" for a in (rec.get("business_case") or {}).get("assumptions") or []]
    return found[:20]


def _set_b(project: dict) -> list[tuple[str, str]]:
    return prompts.SET_B_RESEARCHER if pipeline.audience(project) == "researcher" else prompts.SET_B


def serialize(db: Session, job: AgentJob) -> dict:
    project = job.result_payload or {}
    if app_engine.is_framework(project):
        return app_engine.serialize(job, project, artifacts=_latest_artifacts(db, job), set_b=_set_b(project))
    stage = project.get("stage", "planning")
    plan_ = project.get("plan") or {}
    review = project.get("review") or {}
    held = stage == "held"
    artifacts = db.scalars(select(Artifact).where(Artifact.job_id == job.id, Artifact.tenant_id == job.tenant_id)
                           .order_by(Artifact.created_at.desc())).all()
    latest = {}
    for artifact in artifacts:
        latest.setdefault(artifact.artifact_type, {"id": artifact.id, "type": artifact.artifact_type,
                                                   "filename": artifact.filename, "created_at": artifact.created_at})
    return {
        "id": job.id,
        "title": (pipeline.current_report(project) or {}).get("title") or plan_.get("main_question")
        or project.get("inputs", {}).get("problem_statement", "")[:120],
        "stage": stage,
        "busy": job.status == "running",
        "progress": project.get("progress") or [],
        "error": project.get("error") or "",
        "inputs": project.get("inputs") or {},
        "files": project.get("files") or [],
        "plan": {k: plan_.get(k) for k in ("status", "questions", "input_issues", "stop_reason", "outcomes",
                                           "project_type", "second_type", "subject", "main_question",
                                           "research_questions", "outcome_order", "scope", "framework",
                                           "outcome_map", "reader", "expert_voice", "layout", "word_limit",
                                           "referencing_style", "assumptions", "data_to_collect")},
        "answers": project.get("answers") or [],
        "voices": prompts.VOICES,
        "report": None if held else (pipeline.current_report(project) or None),
        "current_version": project.get("current_version") or 0,
        "versions": [{k: v.get(k) for k in ("version", "created_at", "note")} for v in project.get("versions") or []],
        "evidence_log": [{k: item.get(k) for k in ("id", "claim", "title", "publisher", "author", "date", "url",
                                                   "grade", "quote_verified", "source")}
                         for item in project.get("evidence_log") or []],
        "review": {"decision": review.get("decision"), "failing": review.get("failing") or [],
                   "checked_at": review.get("checked_at"),
                   "answers": [{**a, "question": prompts.CHECK_QUESTIONS.get(a.get("id"), "")}
                               for a in review.get("answers") or []]},
        "held_reason": "A quality check did not pass after two fixes, so the report is waiting for a person to "
                       "review it. You will be able to open it once it is released." if held else "",
        "suggestions": project.get("suggestions") or [],
        "pending_change": project.get("pending_change"),
        "change_log": project.get("change_log") or [],
        "audience": pipeline.audience(project),
        "set_b": {"questions": [{"id": i, "text": t} for i, t in _set_b(project)], "answers": project.get("set_b") or {}},
        "key_sources": _key_sources(project) if not held else [],
        "assumptions": _assumptions(project) if not held else [],
        "new_evidence_left": max(0, settings.deep_research_new_evidence_changes - int(project.get("new_evidence_used") or 0)),
        "parts": prompts.PARTS,
        "artifacts": list(latest.values()) if stage == "final" else [],
        "started_at": job.started_at,
        # Which AI wrote it: Claude when its key is set, otherwise OpenAI.
        "engine": pipeline.ai_tool(project) if (project.get("usage") or {}).get("engines") else "",
    }


def _latest_artifacts(db: Session, job: AgentJob) -> list[dict]:
    latest = {}
    for artifact in db.scalars(select(Artifact).where(Artifact.job_id == job.id, Artifact.tenant_id == job.tenant_id)
                               .order_by(Artifact.created_at.desc())).all():
        latest.setdefault(artifact.artifact_type, {"id": artifact.id, "type": artifact.artifact_type,
                                                   "filename": artifact.filename, "created_at": artifact.created_at})
    return list(latest.values())


def _title(project: dict) -> str:
    if app_engine.is_framework(project):
        return app_engine.title(project)
    return ((pipeline.current_report(project) or {}).get("title") or (project.get("plan") or {}).get("main_question")
            or project.get("inputs", {}).get("problem_statement", "")[:120])


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.post("")
def start(body: StartProject, background_tasks: BackgroundTasks, request: Request,
          user: CurrentUser = Depends(research_user), db: Session = Depends(get_db)):
    files = []
    if body.file_ids:
        docs = db.scalars(select(SourceDocument).where(
            SourceDocument.id.in_(body.file_ids), SourceDocument.tenant_id == user.tenant_id,
            SourceDocument.collection.in_(library_collections(user)))).all()
        if len(docs) != len(set(body.file_ids)):
            raise HTTPException(status_code=422, detail="One of the chosen files was not found in your files.")
        files = [{"id": d.id, "filename": d.filename} for d in docs]
    engine = app_engine.new_engine()
    direct = engine == app_engine.ENGINE and settings.deep_research_direct
    if not direct and len(body.expected_outcome.strip()) < 5:
        raise HTTPException(status_code=422, detail="Write the expected outcome first.")
    voice = body.voice_choice if body.voice_choice in prompts.VOICES else "auto"
    inputs = {k: (v.strip() if isinstance(v, str) else v) for k, v in body.model_dump().items() if k != "file_ids"}
    inputs["voice_choice"] = voice
    job = AgentJob(tenant_id=user.tenant_id, created_by=user.email, agent_type=AGENT_TYPE, status="completed",
                   request_payload={"role": "student" if is_student(user.role) else "researcher"},
                   result_payload={"inputs": inputs, "files": files, "stage": "planning", "versions": [],
                                   # New projects run on the research framework unless DEEP_RESEARCH_ENGINE says
                                   # otherwise; a project keeps the engine it started with.
                                   "engine": engine,
                                   # Framework projects go from the problem statement to the report in one
                                   # step: no questions, no brief to confirm, no word limit.
                                   "direct": engine == app_engine.ENGINE and settings.deep_research_direct,
                                   "author": user.name or user.email.split("@")[0],
                                   # Researchers get the researcher version of the questions and defaults.
                                   "audience": "student" if is_student(user.role) else "researcher"})
    db.add(job)
    db.commit()
    record_usage(db, user, "deep_research")
    audit(db, tenant_id=user.tenant_id, actor_email=user.email, event_type="agent.deep_research.started",
          status="success", request=request, entity_type="job", entity_id=job.id, details={})
    project = _state(job)
    if project.get("direct"):
        _queue(db, job, project, action={"kind": "direct"}, stage="researching", background_tasks=background_tasks)
    else:
        _queue(db, job, project, action={"kind": "plan"}, stage="planning", background_tasks=background_tasks)
    return serialize(db, job)


@router.get("")
def list_projects(user: CurrentUser = Depends(research_user), db: Session = Depends(get_db)):
    jobs = db.scalars(select(AgentJob).where(AgentJob.tenant_id == user.tenant_id, AgentJob.agent_type == AGENT_TYPE)
                      .order_by(AgentJob.started_at.desc()).limit(50)).all()
    out = []
    for job in jobs:
        project = job.result_payload or {}
        version = len(project.get("fw_versions") or []) if app_engine.is_framework(project) else project.get("current_version") or 0
        out.append({"id": job.id, "stage": project.get("stage"), "busy": job.status == "running",
                    "title": _title(project), "organisation": project.get("inputs", {}).get("organisation", ""),
                    "version": version, "started_at": job.started_at})
    return out


@router.get("/allowance")
def daily_allowance(user: CurrentUser = Depends(research_user), db: Session = Depends(get_db)):
    """Deep Search tokens the user has used today, out of the daily allowance."""
    return allowance.status(db, tenant_id=user.tenant_id, email=user.email)


@router.get("/{project_id}")
def get_project(project_id: str, user: CurrentUser = Depends(research_user), db: Session = Depends(get_db)):
    job = _project_job(db, project_id, user)
    project = _state(job)
    # One-step reports held before they were served directly: open them now (Word and PDF on request).
    if job.status != "running" and app_engine.serve(project):
        _save(job, project)
        db.commit()
    return serialize(db, job)


@router.post("/{project_id}/inputs")
def update_inputs(project_id: str, body: StartProject, background_tasks: BackgroundTasks,
                  user: CurrentUser = Depends(research_user), db: Session = Depends(get_db)):
    """Fix the five fields after the planner found a problem with them."""
    job = _project_job(db, project_id, user)
    project = _state(job)
    _require_stage(project, "needs_input", "questions", "brief", "failed")
    keep_voice = body.voice_choice if body.voice_choice in prompts.VOICES else "auto"
    project["inputs"] = {**{k: (v.strip() if isinstance(v, str) else v) for k, v in body.model_dump().items()
                            if k != "file_ids"}, "voice_choice": keep_voice}
    project["answers"] = None
    project["plan"] = {}
    project["fw"] = None  # framework projects: start the planner again with the new details
    if project.get("direct"):
        _queue(db, job, project, action={"kind": "direct"}, stage="researching", background_tasks=background_tasks)
    else:
        _queue(db, job, project, action={"kind": "plan"}, stage="planning", background_tasks=background_tasks)
    return serialize(db, job)


@router.post("/{project_id}/answers")
def answer_questions(project_id: str, body: Answers, background_tasks: BackgroundTasks,
                     user: CurrentUser = Depends(research_user), db: Session = Depends(get_db)):
    job = _project_job(db, project_id, user)
    project = _state(job)
    _require_stage(project, "questions")
    questions = {q.get("id"): q for q in (project.get("plan") or {}).get("questions") or []}
    given = {a.id: a for a in body.answers}
    answers = []
    for qid, question in questions.items():
        item = given.get(qid)
        text = (item.answer.strip() if item else "")
        if qid == "Q4" and (not text or (item and item.skipped)):
            raise HTTPException(status_code=422, detail="Please answer question 4: whether your institute allows "
                                                        "AI-assisted work, and its layout, length and referencing style.")
        if not text or (item and item.skipped):
            answers.append({"id": qid, "question": question.get("text"), "answer": question.get("suggested_answer") or "",
                            "source": "suggested"})
        else:
            answers.append({"id": qid, "question": question.get("text"), "answer": text, "source": "student"})
    project["answers"] = answers
    if app_engine.is_framework(project):
        if body.ai_allowed is None:
            raise HTTPException(status_code=422, detail="Please say whether your institute allows AI-assisted work "
                                                        "(question 4).")
        project["ai_allowed"] = body.ai_allowed
    if body.voice_choice and body.voice_choice in (*prompts.VOICES, "auto"):
        project["inputs"]["voice_choice"] = body.voice_choice
    _queue(db, job, project, action={"kind": "plan"}, stage="planning", background_tasks=background_tasks)
    return serialize(db, job)


@router.post("/{project_id}/brief/correct")
def correct_brief(project_id: str, body: Correction, background_tasks: BackgroundTasks,
                  user: CurrentUser = Depends(research_user), db: Session = Depends(get_db)):
    job = _project_job(db, project_id, user)
    project = _state(job)
    _require_stage(project, "brief")
    project["brief_correction"] = body.correction.strip()
    _queue(db, job, project, action={"kind": "plan"}, stage="planning", background_tasks=background_tasks)
    return serialize(db, job)


@router.post("/{project_id}/brief/confirm")
def confirm_brief(project_id: str, background_tasks: BackgroundTasks, request: Request,
                  user: CurrentUser = Depends(research_user), db: Session = Depends(get_db)):
    job = _project_job(db, project_id, user)
    project = _state(job)
    _require_stage(project, "brief")
    project["brief_confirmed_at"] = _now()
    project["brief_correction"] = ""
    audit(db, tenant_id=user.tenant_id, actor_email=user.email, event_type="agent.deep_research.brief_confirmed",
          status="success", request=request, entity_type="job", entity_id=job.id, details={})
    _queue(db, job, project, action={"kind": "research"}, stage="researching", background_tasks=background_tasks)
    return serialize(db, job)


@router.post("/{project_id}/changes")
def request_change(project_id: str, body: ChangeRequest, background_tasks: BackgroundTasks,
                   user: CurrentUser = Depends(research_user), db: Session = Depends(get_db)):
    job = _project_job(db, project_id, user)
    project = _state(job)
    _require_stage(project, "review")
    pending = project.get("pending_change") or {}
    if pending.get("status") in ("awaiting_confirm", "proposed"):
        raise HTTPException(status_code=409, detail="Keep, undo or cancel the change you already asked for first.")
    project["pending_change"] = {"request": body.request.strip(), "selection": body.selection.strip(),
                                 "suggestion_id": body.suggestion_id, "status": "planning", "asked_at": _now()}
    _queue(db, job, project, action={"kind": "plan_change"}, stage="changing", background_tasks=background_tasks)
    return serialize(db, job)


@router.post("/{project_id}/changes/confirm")
def confirm_change(project_id: str, background_tasks: BackgroundTasks, user: CurrentUser = Depends(research_user),
                   db: Session = Depends(get_db)):
    job = _project_job(db, project_id, user)
    project = _state(job)
    _require_stage(project, "review")
    pending = project.get("pending_change") or {}
    if pending.get("status") != "awaiting_confirm":
        raise HTTPException(status_code=409, detail="There is no change waiting for your confirmation.")
    changes = (pending.get("plan") or {}).get("changes") or []
    if not app_engine.is_framework(project) and any(c.get("type") == "new_question" for c in changes):
        # A new question goes back to the brief for the student to confirm.
        project["brief_correction"] = "; ".join(c.get("instruction", "") for c in changes)
        project["pending_change"] = None
        _queue(db, job, project, action={"kind": "plan"}, stage="planning", background_tasks=background_tasks)
        return serialize(db, job)
    _queue(db, job, project, action={"kind": "apply_change"}, stage="changing", background_tasks=background_tasks)
    return serialize(db, job)


@router.post("/{project_id}/changes/cancel")
def cancel_change(project_id: str, user: CurrentUser = Depends(research_user), db: Session = Depends(get_db)):
    job = _project_job(db, project_id, user)
    project = _state(job)
    _require_stage(project, "review")
    pending = project.get("pending_change") or {}
    if app_engine.is_framework(project):
        app_engine.cancel(project)
    elif pending:
        project.setdefault("change_log", []).append({"request": pending.get("request"), "status": "cancelled",
                                                     "at": _now(), "suggestion_id": pending.get("suggestion_id")})
    project["pending_change"] = None
    _save(job, project)
    db.commit()
    return serialize(db, job)


@router.post("/{project_id}/changes/keep")
def keep_change(project_id: str, background_tasks: BackgroundTasks, user: CurrentUser = Depends(research_user),
                db: Session = Depends(get_db)):
    job = _project_job(db, project_id, user)
    project = _state(job)
    _require_stage(project, "review")
    pending = project.get("pending_change") or {}
    if pending.get("status") != "proposed":
        raise HTTPException(status_code=409, detail="There is no change to keep.")
    if app_engine.is_framework(project):
        app_engine.keep(project)
        if project["stage"] != "review":
            _save(job, project)
            db.commit()
            return serialize(db, job)
        # One-step projects get the new version's Word and PDF; no suggestions (they cost tokens).
        kind = "export" if project.get("direct") else "suggest"
        _queue(db, job, project, action={"kind": kind}, stage="review" if kind == "export" else "changing",
               background_tasks=background_tasks)
        return serialize(db, job)
    if (pending.get("review") or {}).get("decision") == "stop":
        raise HTTPException(status_code=409, detail="This change failed a quality check, so it cannot be kept. Undo it.")
    number = _add_version(project, pending["proposed_report"], note=pending.get("request", "")[:120])
    project["review"] = pending.get("review") or project.get("review")
    project.setdefault("change_log", []).append({
        "version": number, "request": pending.get("request"), "types": [c.get("type") for c in (pending.get("plan") or {}).get("changes") or []],
        "parts": sorted({p for c in (pending.get("plan") or {}).get("changes") or [] for p in c.get("parts") or []}),
        "compare": pending.get("compare"), "checks_run": [a.get("id") for a in (pending.get("review") or {}).get("answers") or []],
        "status": "kept", "at": _now(), "suggestion_id": pending.get("suggestion_id"),
    })
    project["pending_change"] = None
    project["snapshot"] = None
    _queue(db, job, project, action={"kind": "suggest"}, stage="changing", background_tasks=background_tasks)
    return serialize(db, job)


@router.post("/{project_id}/changes/undo")
def undo_change(project_id: str, user: CurrentUser = Depends(research_user), db: Session = Depends(get_db)):
    job = _project_job(db, project_id, user)
    project = _state(job)
    _require_stage(project, "review")
    pending = project.get("pending_change") or {}
    if pending.get("status") not in ("proposed", "error"):
        raise HTTPException(status_code=409, detail="There is no change to undo.")
    if app_engine.is_framework(project):
        app_engine.undo(project)
        _save(job, project)
        db.commit()
        return serialize(db, job)
    snapshot = project.get("snapshot") or {}
    for key in ("analysis", "evidence_log", "research_not_found"):
        if key in snapshot:
            project[key] = snapshot[key]
    project.setdefault("change_log", []).append({"request": pending.get("request"), "status": "undone", "at": _now(),
                                                 "suggestion_id": pending.get("suggestion_id")})
    project["pending_change"] = None
    project["snapshot"] = None
    _save(job, project)
    db.commit()
    return serialize(db, job)


@router.post("/{project_id}/versions/{number}/restore")
def restore_version(project_id: str, number: int, user: CurrentUser = Depends(research_user),
                    db: Session = Depends(get_db)):
    job = _project_job(db, project_id, user)
    project = _state(job)
    _require_stage(project, "review", "final")
    if app_engine.is_framework(project):
        if not app_engine.restore(project, number):
            raise HTTPException(status_code=404, detail="That version was not found.")
        _save(job, project)
        db.commit()
        return serialize(db, job)
    if not any(v["version"] == number for v in project.get("versions") or []):
        raise HTTPException(status_code=404, detail="That version was not found.")
    project["current_version"] = number
    project["stage"] = "review"
    project.setdefault("change_log", []).append({"request": f"Restored version {number}", "status": "restored",
                                                 "version": number, "at": _now()})
    _save(job, project)
    db.commit()
    return serialize(db, job)


@router.post("/{project_id}/set-b")
def save_set_b(project_id: str, body: SetB, user: CurrentUser = Depends(research_user), db: Session = Depends(get_db)):
    job = _project_job(db, project_id, user)
    project = _state(job)
    _require_stage(project, "review", "final")
    known = {i for i, _ in _set_b(project)}
    project["set_b"] = {k: v.strip()[:2000] for k, v in body.answers.items() if k in known}
    _save(job, project)
    db.commit()
    return serialize(db, job)


@router.post("/{project_id}/finalise")
def finalise(project_id: str, background_tasks: BackgroundTasks, request: Request,
             user: CurrentUser = Depends(research_user), db: Session = Depends(get_db)):
    job = _project_job(db, project_id, user)
    project = _state(job)
    _require_stage(project, "review", "final")
    if (project.get("pending_change") or {}).get("status") in ("awaiting_confirm", "proposed"):
        raise HTTPException(status_code=409, detail="Keep, undo or cancel the open change first.")
    b3 = (project.get("set_b") or {}).get("B3", "")
    if not re.match(r"\s*(yes|y|i have|done)\b", b3, re.IGNORECASE):
        raise HTTPException(status_code=422, detail='Answer question 3 with "yes" first: open the five most important '
                                                    "sources yourself before you finalise.")
    audit(db, tenant_id=user.tenant_id, actor_email=user.email, event_type="agent.deep_research.finalise",
          status="success", request=request, entity_type="job", entity_id=job.id, details={})
    _queue(db, job, project, action={"kind": "finalise"}, stage="finalising", background_tasks=background_tasks)
    return serialize(db, job)


@router.post("/{project_id}/export")
def export_report(project_id: str, background_tasks: BackgroundTasks, user: CurrentUser = Depends(research_user),
                  db: Session = Depends(get_db)):
    """Word and PDF of the current version (one-step projects). Uses no tokens."""
    job = _project_job(db, project_id, user)
    project = _state(job)
    _require_stage(project, "review")
    if not app_engine.needs_export(project):
        raise HTTPException(status_code=409, detail="The Word and PDF files of this version are ready.")
    _queue(db, job, project, action={"kind": "export"}, stage="review", background_tasks=background_tasks)
    return serialize(db, job)


@router.post("/{project_id}/retry")
def retry(project_id: str, background_tasks: BackgroundTasks, user: CurrentUser = Depends(research_user),
          db: Session = Depends(get_db)):
    job = _project_job(db, project_id, user)
    project = _state(job)
    if job.status == "running":
        raise HTTPException(status_code=409, detail="Wait for the current step to finish.")
    action = project.get("last_action")
    if not project.get("error") or not action:
        raise HTTPException(status_code=409, detail="There is nothing to try again.")
    stage = {"plan": "planning", "research": "researching", "direct": "researching", "finalise": "finalising",
             "export": "review"}.get(action["kind"], "changing")
    if action["kind"] in ("plan_change", "apply_change") and project.get("pending_change"):
        project["pending_change"]["status"] = "planning" if action["kind"] == "plan_change" else "awaiting_confirm"
    _queue(db, job, project, action=action, stage=stage, background_tasks=background_tasks)
    return serialize(db, job)


@router.delete("/{project_id}")
def delete_project(project_id: str, request: Request, user: CurrentUser = Depends(research_user),
                   db: Session = Depends(get_db)):
    job = _project_job(db, project_id, user)
    if job.status == "running":
        raise HTTPException(status_code=409, detail="Wait for the current step to finish.")
    for artifact in db.scalars(select(Artifact).where(Artifact.job_id == job.id)).all():
        db.delete(artifact)
    db.delete(job)
    db.commit()
    audit(db, tenant_id=user.tenant_id, actor_email=user.email, event_type="agent.deep_research.deleted",
          status="success", request=request, entity_type="job", entity_id=project_id, details={})
    return {"deleted": project_id}


# ---------------------------------------------------------------------------
# Held reports: a person (an admin) reviews them
# ---------------------------------------------------------------------------

def admin_user(user: CurrentUser = Depends(current_user)) -> CurrentUser:
    from app.api.account import is_admin

    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Only administrators can do this.")
    return user


@router.get("/admin/held")
def held_reports(user: CurrentUser = Depends(admin_user), db: Session = Depends(get_db)):
    jobs = db.scalars(select(AgentJob).where(AgentJob.agent_type == AGENT_TYPE).order_by(AgentJob.started_at.desc())
                      .limit(300)).all()
    out = []
    for job in jobs:
        project = job.result_payload or {}
        if project.get("stage") != "held":
            continue
        review = project.get("review") or {}
        failing = app_engine.held_failing(project) if app_engine.is_framework(project) else [
            {"id": a.get("id"), "problem": a.get("problem"), "question": prompts.CHECK_QUESTIONS.get(a.get("id"))}
            for a in review.get("answers") or [] if a.get("id") in (review.get("failing") or [])]
        out.append({"id": job.id, "owner": job.created_by, "title": _title(project), "failing": failing,
                    "started_at": job.started_at})
    return out


@router.post("/admin/{project_id}/release")
def release_report(project_id: str, request: Request, user: CurrentUser = Depends(admin_user),
                   db: Session = Depends(get_db)):
    job = db.scalar(select(AgentJob).where(AgentJob.id == project_id, AgentJob.agent_type == AGENT_TYPE))
    if not job or (job.result_payload or {}).get("stage") != "held":
        raise HTTPException(status_code=404, detail="That held report was not found.")
    project = _state(job)
    if app_engine.is_framework(project):
        # The framework records who accepted each open check, and why; A3, A7, A8 and A17 can never be waived.
        blocked = app_engine.release(project, name=user.email, reason="Released after review by an administrator")
        if blocked:
            raise HTTPException(status_code=409, detail=f"These checks must be fixed, not waived: {', '.join(blocked)}. "
                                                        "Ask the student to change the report, or delete it.")
    project["stage"] = "review"
    project.setdefault("review", {})["released_by"] = user.email
    project["review"]["released_at"] = _now()
    _save(job, project)
    db.commit()
    audit(db, tenant_id=job.tenant_id, actor_email=user.email, event_type="agent.deep_research.released",
          status="success", request=request, entity_type="job", entity_id=job.id, details={})
    return {"released": job.id}


# ---------------------------------------------------------------------------
# The background runner (called by run_agent_job for agent_type "deep_research")
# ---------------------------------------------------------------------------

def _add_version(project: dict, report: dict, *, note: str) -> int:
    versions = project.setdefault("versions", [])
    number = 1 + max((v["version"] for v in versions), default=0)
    versions.append({"version": number, "report": report, "created_at": _now(), "note": note})
    if len(versions) > settings.deep_research_max_versions:
        keep_from = len(versions) - settings.deep_research_max_versions
        current = project.get("current_version")
        project["versions"] = [v for i, v in enumerate(versions) if i >= keep_from or v["version"] in (1, current)]
    project["current_version"] = number
    return number


def _files(db: Session, job: AgentJob, project: dict) -> tuple[dict[str, str], str]:
    """Student files as F1, F2... (for the researcher) and as one text (student data)."""
    ids = [f["id"] for f in project.get("files") or []]
    if not ids:
        return {}, ""
    docs = {d.id: d for d in db.scalars(select(SourceDocument).where(SourceDocument.id.in_(ids),
                                                                     SourceDocument.tenant_id == job.tenant_id)).all()}
    files, parts = {}, []
    for number, file_id in enumerate(ids, start=1):
        doc = docs.get(file_id)
        if not doc or not doc.extracted_text:
            continue
        text = doc.extracted_text[:FILE_CHARS]
        files[f"F{number}"] = text
        parts.append(f"F{number} ({doc.filename}):\n{text}")
    return files, "\n\n".join(parts)[:40_000]


def run_deep_research(db: Session, job: AgentJob) -> None:
    """Run the queued action of a project. Never raises: a failure is kept on the project."""
    project = _state(job)
    # The action stays saved until the step ends, so a restarted server runs it again.
    action = project.get("action") or {}
    kind = action.get("kind")

    def save() -> None:
        _save(job, project)
        db.commit()

    def progress(step: str) -> None:
        steps = project.setdefault("progress", [])
        for item in steps:
            if item["status"] == "running":
                item["status"] = "done"
        steps.append({"step": step, "status": "running", "at": _now()})
        save()

    project["usage_run"] = 0  # tokens used by this run (see DEEP_RESEARCH_MAX_TOKENS_PER_RUN)
    try:
        files, student_data = _files(db, job, project)
        project["student_data"] = student_data
        if app_engine.is_framework(project):
            left = None
            if allowance.limit():
                left = max(0, allowance.limit() - allowance.used_today(db, tenant_id=job.tenant_id, email=job.created_by))
            for attempt in (1, 2):
                try:
                    _run_framework(db, job, project, kind, student_data, progress, allowance_left=left)
                    break
                except ServiceError as exc:
                    # A busy service (already retried inside the call): one-step projects wait, then
                    # try the step once more, so the user still gets a report.
                    if attempt == 2 or not app_engine.is_direct(project) or str(exc) not in BUSY_MESSAGES:
                        raise
                    progress("The service is busy, trying again in a moment")
                    time.sleep(settings.deep_research_busy_retry_seconds)
        elif kind == "plan":
            progress("Reading your question")
            out = pipeline.plan(project)
            project["plan"] = out
            project["stage"] = {"needs_input": "needs_input", "needs_answers": "questions", "confirm_brief": "brief",
                                "stopped": "stopped"}.get(out.get("status"), "needs_input")
            if out.get("status") == "needs_answers" and project.get("answers"):
                project["answers"] = None  # the planner asked again (for example Q4 was unclear)
        elif kind == "research":
            result = pipeline.first_report(project, files=files, progress=progress)
            _add_version(project, result["report"], note="First report")
            project["review"] = result["review"]
            if result["review"]["decision"] == "release_to_student_check":
                progress("Preparing suggestions")
                project["suggestions"] = pipeline.revise(project, mode="suggest").get("suggestions") or []
                project["stage"] = "review"
            else:
                project["stage"] = "held"
        elif kind == "plan_change":
            pending = project.get("pending_change") or {}
            progress("Reading your request")
            out = pipeline.revise(project, mode="change", request=pending.get("request", ""),
                                  selection=pending.get("selection") or "none")
            changes = out.get("changes") or []
            if any(c.get("type") == "new_evidence" for c in changes) and not max(
                    0, settings.deep_research_new_evidence_changes - int(project.get("new_evidence_used") or 0)):
                out = {**out, "status": "declined",
                       "message_to_student": "This report has used all its new-evidence changes. You can still change "
                                             "wording, emphasis and assumptions."}
            pending.update({"plan": out, "message": out.get("message_to_student", ""), "question": out.get("question", "")})
            status = out.get("status")
            pending["status"] = {"confirm": "awaiting_confirm", "needs_answer": "needs_answer",
                                 "declined": "declined"}.get(status, "awaiting_confirm")
            project["pending_change"] = pending
            project["stage"] = "review"
            if status == "ready" and changes and all(c.get("type") == "wording" for c in changes):
                project["stage"] = "changing"
                _apply(project, pending, files, progress)
        elif kind == "apply_change":
            _apply(project, project.get("pending_change") or {}, files, progress)
        elif kind == "suggest":
            progress("Preparing fresh suggestions")
            project["suggestions"] = pipeline.revise(project, mode="suggest").get("suggestions") or []
            project["stage"] = "review"
        elif kind == "finalise":
            report = pipeline.current_report(project)
            fixed, review = pipeline.quality(project, report, checks_to_run=prompts.ALL_CHECKS, before=None,
                                             progress=progress, fix_loops=1)
            if fixed is not report:
                _add_version(project, fixed, note="Fixes from the final checks")
            project["review"] = review
            if review["decision"] != "release_to_student_check":
                project["stage"] = "review"
                project["error"] = "The final checks found problems (see the quality checks). Change the report, then finalise again."
            else:
                progress("Exporting Word and PDF")
                _export(db, job, project)
                project["stage"] = "final"
                project["finalised_at"] = _now()
        else:
            project["stage"] = project.get("stage_before") or "failed"
    except NeedsPerson as exc:
        # The framework's reason is technical ("planner returned an unusable reply twice"): log it.
        logger.warning("Deep Research step %s needs a person: %s", kind, exc)
        _failed(project, kind, "This step could not finish. Please try again.")
    except (DeepResearchError, ServiceError) as exc:
        _failed(project, kind, str(exc))
    except Exception:
        logger.exception("Deep Research step %s failed", kind)
        _failed(project, kind, "This step could not finish. Please try again.")
    finally:
        project.pop("action", None)
        for item in project.get("progress") or []:
            if item["status"] == "running":
                item["status"] = "done"
        job.status = "completed"
        job.completed_at = datetime.now(UTC)
        models = (project.get("usage") or {}).get("models") or []
        if app_engine.is_framework(project):
            models = sorted({run.get("model", "") for run in (project.get("fw") or {}).get("runs") or []} - {""})
        job.model = "mock" if pipeline.is_mock() else (", ".join(models)[:120] or job.model)
        save()


def _run_framework(db: Session, job: AgentJob, project: dict, kind: str | None, student_data: str, progress,
                   allowance_left: int | None = None) -> None:
    if kind not in ("plan", "research", "direct", "plan_change", "apply_change", "suggest", "finalise", "export"):
        project["stage"] = project.get("stage_before") or "failed"
        return
    if kind == "export":
        project["stage"] = "review"
    else:
        app_engine.run_action(project, kind, student_text=student_data, progress=progress, allowance_left=allowance_left)
    if app_engine.needs_export(project):
        # One-step projects: the report comes with its Word and PDF files (no tokens used).
        progress("Making the Word and PDF files")
        _export_framework(db, job, project)
        project["export_version"] = len(project.get("fw_versions") or [])
        return
    if kind == "finalise" and project.get("stage") == "final":
        progress("Exporting Word and PDF")
        _export_framework(db, job, project)
        project["finalised_at"] = _now()


def _export_framework(db: Session, job: AgentJob, project: dict) -> None:
    from app.agents.research_framework.export import export
    from app.api.routes import _persist_artifact

    title = app_engine.title(project)
    with tempfile.TemporaryDirectory() as folder:
        for path in export(app_engine.report_markdown(project), folder=Path(folder), stem=title, title=title):
            _persist_artifact(db, path, tenant_id=job.tenant_id, job_id=job.id)
    db.flush()


def _apply(project: dict, pending: dict, files: dict, progress) -> None:
    project["snapshot"] = {key: copy.deepcopy(project.get(key)) for key in ("analysis", "evidence_log", "research_not_found")}
    before = pipeline.current_report(project)
    report, review, notes = before, project.get("review"), []
    working = copy.deepcopy(project)
    for change in (pending.get("plan") or {}).get("changes") or []:
        working["versions"] = (working.get("versions") or []) + [{"version": -1, "report": report}]
        working["current_version"] = -1
        result = pipeline.apply_change(working, change, files=files, progress=progress)
        report, review, notes = result["report"], result["review"], notes + result["notes"]
    for key in ("analysis", "evidence_log", "research_not_found", "new_evidence_used", "usage"):
        if key in working:
            project[key] = working[key]
    pending.update({"status": "proposed", "proposed_report": report, "review": review, "notes": notes,
                    "compare": pipeline.compare(before, report), "applied_at": _now()})
    project["pending_change"] = pending
    project["stage"] = "review"


def _failed(project: dict, kind: str | None, message: str) -> None:
    project["error"] = message
    if kind == "plan":
        project["stage"] = project.get("stage_before") if project.get("stage_before") not in (None, "planning") else "failed"
    elif kind == "research":
        project["stage"] = "brief"
    elif kind == "direct":
        # The planner may have found the problem statement unclear; otherwise "Try again" continues.
        project["stage"] = "needs_input" if (project.get("fw") or {}).get("status") == "needs_input" else "failed"
    elif kind in ("plan_change", "apply_change", "suggest", "finalise", "export"):
        project["stage"] = "review"
        if kind in ("plan_change", "apply_change") and project.get("pending_change"):
            project["pending_change"]["status"] = "error"
    else:
        project["stage"] = "failed"


def _export(db: Session, job: AgentJob, project: dict) -> None:
    from app.agents.deep_research.export import export
    from app.api.routes import _persist_artifact

    report = pipeline.current_report(project)
    inputs = project.get("inputs") or {}
    meta = {"author": inputs.get("team_name") or project.get("author", ""), "institute": inputs.get("institute", ""),
            "date": datetime.now(UTC).strftime("%d %B %Y").lstrip("0"), "version": project.get("current_version") or 1,
            "appendix": project.get("appendix")}
    with tempfile.TemporaryDirectory() as folder:
        paths = export(report, evidence_log=project.get("evidence_log") or [], brief=project.get("plan") or {},
                       meta=meta, folder=Path(folder), stem=report.get("title") or "research-report")
        for path in paths:
            _persist_artifact(db, path, tenant_id=job.tenant_id, job_id=job.id)
    db.flush()
