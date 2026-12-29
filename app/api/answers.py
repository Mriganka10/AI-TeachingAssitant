"""Quick Response: ask a question, get a direct answer, ask follow-ups in the same thread.

For teachers (Teaching workspace) and students. A thread is one AgentJob of type "answer": its
result holds the turns, each {id, question, status pending|done|failed, answer, text}. Answers
are made in the background like every other job (the worker in production), so a slow answer
with web search never hits a request time limit; the page polls GET /api/answers/{id}.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import audit
from app.core.auth import CurrentUser, current_user, is_student
from app.core.config import settings
from app.core.database import get_db
from app.core.models import AgentJob
from app.core.usage import record_usage

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/answers", tags=["quick answers"])
AGENT_TYPE = "answer"


class QuickQuestion(BaseModel):
    question: str = Field(min_length=2, max_length=4000)
    use_web_search: bool = True
    # Empty: answer in the language the question is written in.
    language: str = Field(default="", max_length=40)


class FollowUp(BaseModel):
    question: str = Field(min_length=2, max_length=4000)


def quick_user(user: CurrentUser = Depends(current_user)) -> CurrentUser:
    """Teachers, researchers and students (each in their own workspace)."""
    if not settings.quick_answer_enabled:
        raise HTTPException(status_code=503, detail="Quick answers are switched off.")
    return user


def _collections(user: CurrentUser) -> tuple[str, ...]:
    """The person's own files a quick answer may draw on."""
    from app.api.routes import collections_for

    return collections_for(user)


def _files_for(db: Session, job: AgentJob, question: str) -> list[dict]:
    from app.agents.retrieval import retrieve_context

    collections = list((job.request_payload or {}).get("collections") or [])
    if not collections:
        return []
    try:
        chunks = retrieve_context(db, tenant_id=job.tenant_id, query=question, collections=collections, limit=4,
                                  max_chars=6_000)
    except Exception:  # noqa: BLE001 - the answer still works without the files
        logger.warning("Could not read the person's files for a quick answer")
        return []
    # Only excerpts that share words with the question (a score of 0 means nothing matched).
    return [{"name": chunk.get("filename") or "file", "text": chunk.get("text") or ""}
            for chunk in chunks if float(chunk.get("relevance_score") or 0) > 0]


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _thread(db: Session, thread_id: str, user: CurrentUser) -> AgentJob:
    job = db.scalar(select(AgentJob).where(
        AgentJob.id == thread_id, AgentJob.tenant_id == user.tenant_id, AgentJob.agent_type == AGENT_TYPE,
    ))
    if not job:
        raise HTTPException(status_code=404, detail="That conversation was not found.")
    return job


def serialize(job: AgentJob) -> dict:
    result = job.result_payload or {}
    turns = result.get("turns") or []
    return {
        "id": job.id,
        "title": result.get("title") or (turns[0]["question"][:80] if turns else "Question"),
        "status": job.status,
        "use_web_search": bool((job.request_payload or {}).get("use_web_search", True)),
        "turns": [
            {key: turn.get(key) for key in ("id", "question", "status", "answer", "text", "error",
                                            "asked_at", "answered_at")}
            for turn in turns
        ],
        "started_at": job.started_at,
        "updated_at": turns[-1].get("asked_at") if turns else None,
    }


def _dispatch(job: AgentJob, background_tasks: BackgroundTasks, db: Session) -> None:
    from app.api.routes import run_agent_job
    from app.core.job_queue import enqueue_agent_job

    if settings.uses_sqs_agent_queue:
        try:
            enqueue_agent_job(job.id)
        except Exception as exc:
            _fail_pending(job, "The answer queue is temporarily unavailable. Please try again.")
            db.commit()
            raise HTTPException(status_code=503, detail="The answer queue is temporarily unavailable.") from exc
    else:
        background_tasks.add_task(run_agent_job, job.id)


def _fail_pending(job: AgentJob, message: str) -> None:
    result = dict(job.result_payload or {})
    result["turns"] = [
        {**turn, "status": "failed", "error": message} if turn.get("status") == "pending" else turn
        for turn in result.get("turns") or []
    ]
    job.result_payload = result
    job.status = "completed"
    job.completed_at = datetime.now(UTC)


def _add_turn(job: AgentJob, question: str) -> None:
    result = dict(job.result_payload or {})
    turns = list(result.get("turns") or [])
    if any(turn.get("status") == "pending" for turn in turns):
        raise HTTPException(status_code=409, detail="Wait for the answer to the last question first.")
    if len(turns) >= settings.quick_answer_max_turns:
        raise HTTPException(status_code=429, detail="This conversation is full. Start a new question.")
    turns.append({"id": uuid.uuid4().hex[:12], "question": " ".join(question.split()), "status": "pending",
                  "asked_at": _now()})
    result["turns"] = turns
    job.result_payload = result
    job.status = "running"
    job.error_message = None
    job.completed_at = None


@router.post("")
def ask(body: QuickQuestion, background_tasks: BackgroundTasks, request: Request,
        user: CurrentUser = Depends(quick_user), db: Session = Depends(get_db)):
    """Start a conversation with its first question."""
    job = AgentJob(
        tenant_id=user.tenant_id,
        created_by=user.email,
        agent_type=AGENT_TYPE,
        status="running",
        request_payload={"use_web_search": body.use_web_search, "language": body.language.strip(),
                         "role": "student" if is_student(user.role) else
                         ("researcher" if user.portal == "researcher" else "teacher"),
                         "collections": list(_collections(user))},
        result_payload={"title": "", "turns": []},
    )
    _add_turn(job, body.question)
    db.add(job)
    db.commit()
    record_usage(db, user, "answer")
    audit(db, tenant_id=user.tenant_id, actor_email=user.email, event_type="agent.answer.queued",
          status="success", request=request, entity_type="job", entity_id=job.id, details={})
    _dispatch(job, background_tasks, db)
    return serialize(job)


@router.post("/{thread_id}/ask")
def ask_follow_up(thread_id: str, body: FollowUp, background_tasks: BackgroundTasks,
                  user: CurrentUser = Depends(quick_user), db: Session = Depends(get_db)):
    job = _thread(db, thread_id, user)
    _add_turn(job, body.question)
    db.commit()
    record_usage(db, user, "answer")
    _dispatch(job, background_tasks, db)
    return serialize(job)


@router.post("/{thread_id}/retry")
def retry(thread_id: str, background_tasks: BackgroundTasks, user: CurrentUser = Depends(quick_user),
          db: Session = Depends(get_db)):
    """Ask the last question again after it failed."""
    job = _thread(db, thread_id, user)
    result = dict(job.result_payload or {})
    turns = list(result.get("turns") or [])
    if not turns or turns[-1].get("status") != "failed":
        raise HTTPException(status_code=409, detail="There is nothing to try again.")
    turns[-1] = {**turns[-1], "status": "pending", "error": None, "asked_at": _now()}
    job.result_payload = {**result, "turns": turns}
    job.status = "running"
    db.commit()
    _dispatch(job, background_tasks, db)
    return serialize(job)


@router.get("")
def list_threads(user: CurrentUser = Depends(quick_user), db: Session = Depends(get_db)):
    jobs = db.scalars(
        select(AgentJob)
        .where(AgentJob.tenant_id == user.tenant_id, AgentJob.agent_type == AGENT_TYPE)
        .order_by(AgentJob.started_at.desc())
        .limit(50)
    )
    threads = []
    for job in jobs:
        item = serialize(job)
        threads.append({key: item[key] for key in ("id", "title", "status", "started_at", "updated_at")}
                       | {"questions": len(item["turns"])})
    return threads


@router.get("/{thread_id}")
def get_thread(thread_id: str, user: CurrentUser = Depends(quick_user), db: Session = Depends(get_db)):
    return serialize(_thread(db, thread_id, user))


@router.delete("/{thread_id}")
def delete_thread(thread_id: str, request: Request, user: CurrentUser = Depends(quick_user),
                  db: Session = Depends(get_db)):
    job = _thread(db, thread_id, user)
    db.delete(job)
    db.commit()
    audit(db, tenant_id=user.tenant_id, actor_email=user.email, event_type="agent.answer.deleted",
          status="success", request=request, entity_type="job", entity_id=thread_id, details={})
    return {"deleted": thread_id}


def run_answer(db: Session, job: AgentJob) -> None:
    """Answer every pending question of the thread (normally the last one). Never raises: a
    failure is kept on the turn, so the rest of the conversation stays usable."""
    from app.agents.quick_answer import QuickAnswerError, answer_question, plain_text

    payload = job.request_payload or {}
    result = dict(job.result_payload or {})
    turns = list(result.get("turns") or [])
    for index, turn in enumerate(turns):
        if turn.get("status") != "pending":
            continue
        history = [item for item in turns[:index] if item.get("status") == "done"]
        try:
            answer, model = answer_question(
                turn["question"], history=history, role=payload.get("role", "teacher"),
                language=payload.get("language", ""), use_web_search=bool(payload.get("use_web_search", True)),
                files=_files_for(db, job, turn["question"]),
            )
        except QuickAnswerError as exc:
            turns[index] = {**turn, "status": "failed", "error": str(exc), "answered_at": _now()}
            continue
        except Exception:  # keep the thread usable whatever went wrong
            turns[index] = {**turn, "status": "failed", "error": "The answer could not be made. Please try again.",
                            "answered_at": _now()}
            logger.exception("Quick answer failed")
            continue
        # The check's result stays on the server (serialize leaves it out).
        quality = answer.pop("quality", None)
        turns[index] = {**turn, "status": "done", "answer": answer, "text": plain_text(answer),
                        "answered_at": _now(), **({"quality": quality} if quality else {})}
        job.model = model
        if not result.get("title"):
            result["title"] = answer.get("title") or turn["question"][:80]
    job.result_payload = {**result, "turns": turns}
    job.status = "completed"
    job.completed_at = datetime.now(UTC)
    db.commit()
