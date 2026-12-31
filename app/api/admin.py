"""Admin pages (admin sign-in only; see ADMIN_EMAILS).

    GET  /api/admin/users              every account: details, kind, sign-ins, activity, status
    GET  /api/admin/users/{id}         one account: details, this month's use, Deep Search today,
                                       and their latest work with its status
    POST /api/admin/users/{id}/active  switch an account off or on again (not admin accounts)
    POST /api/admin/users/{id}/access  approve, reject, or put an account back to pending
    GET  /api/admin/access             how many accounts are pending, approved and rejected

The service overview stays at GET /api/admin/overview (app/api/account.py).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import access as signin_access
from app.core import profile as profile_rules
from app.core.audit import audit
from app.core.auth import CurrentUser, admin_emails, auth_service, current_user, is_student
from app.core.config import settings
from app.core.database import get_db
from app.core.models import AgentJob, AuthSession, User
from app.core.usage import summary

router = APIRouter()

KINDS = {"student": "Student", "staff": "Teacher and researcher"}
WORK = {"deep_research": "Deep Search", "answer": "Quick Search", "teaching": "Lesson", "image_explainer": "Picture",
        "equation": "Maths", "grading": "Grading", "research": "Paper review"}


def admin_user(user: CurrentUser = Depends(current_user)) -> CurrentUser:
    if not user.admin:
        raise HTTPException(status_code=403, detail="Sign in through the admin sign-in to open this page.")
    return user


def _kind(role: str) -> str:
    return "student" if is_student(role) else "staff"


def _when(value: datetime | None) -> str | None:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).isoformat(timespec="seconds")


def _subject(job: AgentJob) -> str:
    """What the work was about, for the list: a title, question or problem statement."""
    for payload in (job.result_payload or {}, job.request_payload or {}):
        for key in ("title", "question", "topic", "problem_statement"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:160]
        inputs = payload.get("inputs") if isinstance(payload.get("inputs"), dict) else {}
        if inputs.get("problem_statement"):
            return str(inputs["problem_statement"])[:160]
        turns = payload.get("turns")
        if isinstance(turns, list) and turns and isinstance(turns[0], dict) and turns[0].get("question"):
            return str(turns[0]["question"])[:160]
    return ""


def _row(user: User, activity: dict, admins: set[str]) -> dict:
    # Admin accounts (the Kairoz team) only give their name.
    gaps = profile_rules.missing(user.role, user.full_name, user.profile, admin=user.email.lower() in admins)
    return {
        "id": user.id, "name": user.full_name or "", "email": user.email, "kind": _kind(user.role),
        "kind_label": KINDS[_kind(user.role)], "profile": profile_rules.public(user.role, user.profile),
        "details_complete": not gaps, "missing_details": gaps, "is_active": bool(user.is_active),
        "access": signin_access.status_of(user),
        # Pre-approved by PREAPPROVED_EMAILS (Student and Research workspaces), not by an admin.
        "preapproved": signin_access.is_preapproved(user.email) and signin_access.stored_status(user) == "pending",
        "is_admin": user.email.lower() in admins, "joined_at": _when(user.created_at),
        "last_sign_in_at": _when(user.last_login_at), **activity,
    }


def _activity(db: Session) -> dict[str, dict]:
    """Per email: work done by kind, last activity, work running now and work that failed."""
    out: dict[str, dict] = defaultdict(lambda: {"work": {}, "running": 0, "failed": 0, "last_active_at": None})
    rows = db.execute(select(AgentJob.created_by, AgentJob.agent_type, AgentJob.status, func.count(),
                             func.max(AgentJob.started_at)).group_by(AgentJob.created_by, AgentJob.agent_type,
                                                                     AgentJob.status)).all()
    for email, kind, status, count, last in rows:
        item = out[(email or "").lower()]
        label = WORK.get(kind, kind)
        item["work"][label] = item["work"].get(label, 0) + int(count)
        if status == "running":
            item["running"] += int(count)
        if status in ("failed", "artifact_failed"):
            item["failed"] += int(count)
        last_text = _when(last)
        if last_text and (item["last_active_at"] is None or last_text > item["last_active_at"]):
            item["last_active_at"] = last_text
    return out


@router.get("/api/admin/users")
def list_users(user: CurrentUser = Depends(admin_user), db: Session = Depends(get_db)):
    activity, admins = _activity(db), admin_emails()
    users = db.scalars(select(User).order_by(User.created_at.desc())).all()
    rows = [_row(u, dict(activity.get(u.email.lower(), {"work": {}, "running": 0, "failed": 0,
                                                         "last_active_at": None})), admins) for u in users]
    return {"users": rows, "totals": {"users": len(rows), "students": sum(r["kind"] == "student" for r in rows),
                                      "staff": sum(r["kind"] == "staff" for r in rows),
                                      **{status: sum(r["access"] == status for r in rows)
                                         for status in signin_access.STATUSES},
                                      "switched_off": sum(not r["is_active"] for r in rows)}}


@router.get("/api/admin/users/{user_id}")
def user_detail(user_id: str, user: CurrentUser = Depends(admin_user), db: Session = Depends(get_db)):
    from app.agents.research_framework import allowance

    row = db.get(User, user_id)
    if row is None:
        raise HTTPException(status_code=404, detail="No such account.")
    activity = _activity(db).get(row.email.lower(), {"work": {}, "running": 0, "failed": 0, "last_active_at": None})
    jobs = db.scalars(select(AgentJob).where(AgentJob.created_by == row.email)
                      .order_by(AgentJob.started_at.desc()).limit(50)).all()
    sessions = db.scalar(select(func.count()).select_from(AuthSession).where(
        AuthSession.user_id == row.id, AuthSession.revoked_at.is_(None), AuthSession.expires_at > datetime.now(UTC)))
    return {
        **_row(row, dict(activity), admin_emails()),
        "signed_in_sessions": int(sessions or 0),
        "usage_this_month": summary(db, row.tenant_id),
        "deep_search_today": allowance.status(db, tenant_id=row.tenant_id, email=row.email),
        "recent_work": [{
            "id": job.id, "kind": WORK.get(job.agent_type, job.agent_type), "status": job.status,
            "stage": (job.result_payload or {}).get("stage", ""), "subject": _subject(job),
            "started_at": _when(job.started_at), "completed_at": _when(job.completed_at),
            "error": (job.error_message or (job.result_payload or {}).get("error") or "")[:300],
        } for job in jobs],
    }


class ActiveUpdate(BaseModel):
    active: bool


@router.post("/api/admin/users/{user_id}/active")
def set_active(user_id: str, body: ActiveUpdate, request: Request, user: CurrentUser = Depends(admin_user),
               db: Session = Depends(get_db)):
    row = db.get(User, user_id)
    if row is None:
        raise HTTPException(status_code=404, detail="No such account.")
    if row.email.lower() in admin_emails():
        raise HTTPException(status_code=409, detail="Admin accounts are changed in ADMIN_EMAILS, not here.")
    row.is_active = body.active
    db.commit()
    audit(db, tenant_id=user.tenant_id, actor_email=user.email, event_type="admin.account_active",
          status="success", request=request, details={"user": row.email, "active": body.active})
    return {"id": row.id, "is_active": row.is_active}


class AccessDecision(BaseModel):
    decision: str   # "approve", "reject" or "pending"


DECISIONS = {"approve": "approved", "reject": "rejected", "decline": "rejected", "pending": "pending"}


@router.post("/api/admin/users/{user_id}/access")
def decide_access(user_id: str, body: AccessDecision, request: Request, background_tasks: BackgroundTasks,
                  user: CurrentUser = Depends(admin_user), db: Session = Depends(get_db)):
    """Approve an account (it can use the tool at once), reject it (it cannot sign in, and is signed
    out at its next request), or put it back to pending. Approved and rejected users get an email."""
    status = DECISIONS.get(body.decision)
    if status is None:
        raise HTTPException(status_code=422, detail="Choose approve, reject or pending.")
    row = db.get(User, user_id)
    if row is None:
        raise HTTPException(status_code=404, detail="No such account.")
    if row.email.lower() in admin_emails():
        raise HTTPException(status_code=409, detail="Kairoz admin accounts are set in ADMIN_EMAILS, not here.")
    changed = signin_access.stored_status(row) != status
    row.access = status
    row.access_decided_by = user.email
    db.commit()
    audit(db, tenant_id=user.tenant_id, actor_email=user.email, event_type="admin.account_access",
          status="success", request=request, details={"user": row.email, "access": status})
    email = "none"
    notice = signin_access.decision_email(status, row.full_name or "", _sign_in_url(request)) if changed else None
    if notice:
        # Sent after the reply, so the admin is not kept waiting for the email service.
        background_tasks.add_task(auth_service.send_notice, row.email, *notice)
        email = "sent" if auth_service.email_configured() else "not_set_up"
    return {"id": row.id, "access": status, "email": email}


def _sign_in_url(request: Request) -> str:
    base = (settings.public_app_url or str(request.base_url)).rstrip("/")
    return f"{base}/login"


@router.get("/api/admin/access")
def access_counts(user: CurrentUser = Depends(admin_user), db: Session = Depends(get_db)):
    users = db.scalars(select(User)).all()
    counts = {status: 0 for status in signin_access.STATUSES}
    for row in users:
        counts[signin_access.status_of(row)] += 1
    return {"counts": counts, "approval_required": signin_access.approval_required()}
