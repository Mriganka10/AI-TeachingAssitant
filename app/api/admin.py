"""Admin pages (admin sign-in only; see ADMIN_EMAILS).

    GET  /api/admin/users              every account: details, kind, sign-ins, activity, status
    GET  /api/admin/users/{id}         one account: details, this month's use, Deep Search today,
                                       and their latest work with its status
    POST /api/admin/users/{id}/active  switch an account off or on again (not admin accounts)
    POST /api/admin/users/{id}/access  approve or decline an account that asked to join
    GET  /api/admin/access             who may sign in: open, approval or closed, per kind of user
    POST /api/admin/access             change it, per kind or for all ({"all": "closed"})

The service overview stays at GET /api/admin/overview (app/api/account.py).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import access as signin_access
from app.core import profile as profile_rules
from app.core.audit import audit
from app.core.auth import CurrentUser, admin_emails, current_user, is_student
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
        "access": "approved" if user.email.lower() in admins else (user.access or "approved"),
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
                                      "waiting": sum(r["access"] == "pending" for r in rows),
                                      "switched_off": sum(not r["is_active"] for r in rows)},
            "signin": signin_access.modes(db)}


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
    decision: str   # "approve" or "decline"


@router.post("/api/admin/users/{user_id}/access")
def decide_access(user_id: str, body: AccessDecision, request: Request, user: CurrentUser = Depends(admin_user),
                  db: Session = Depends(get_db)):
    """Approve an account that asked to join (it can sign in at once), or decline it."""
    if body.decision not in ("approve", "decline"):
        raise HTTPException(status_code=422, detail="Choose approve or decline.")
    row = db.get(User, user_id)
    if row is None:
        raise HTTPException(status_code=404, detail="No such account.")
    if row.email.lower() in admin_emails():
        raise HTTPException(status_code=409, detail="Admin accounts are changed in ADMIN_EMAILS, not here.")
    row.access = "approved" if body.decision == "approve" else "declined"
    row.access_decided_by = user.email
    db.commit()
    audit(db, tenant_id=user.tenant_id, actor_email=user.email, event_type="admin.account_access",
          status="success", request=request, details={"user": row.email, "access": row.access})
    return {"id": row.id, "access": row.access}


@router.get("/api/admin/access")
def get_signin_access(user: CurrentUser = Depends(admin_user), db: Session = Depends(get_db)):
    waiting = db.scalar(select(func.count()).select_from(User).where(User.access == "pending")) or 0
    return {"modes": signin_access.modes(db), "default": signin_access.default_mode(), "waiting": int(waiting)}


class AccessModes(BaseModel):
    student: str | None = None
    teacher: str | None = None
    researcher: str | None = None
    all: str | None = None   # the same mode for every kind


@router.post("/api/admin/access")
def set_signin_access(body: AccessModes, request: Request, user: CurrentUser = Depends(admin_user),
                      db: Session = Depends(get_db)):
    """Open, approval or closed, per kind of user. Closing a kind also stops its signed-in sessions
    at their next request. The Kairoz team (ADMIN_EMAILS) can always sign in."""
    changes = {kind: body.all for kind in signin_access.KINDS} if body.all else {
        kind: mode for kind, mode in (("student", body.student), ("teacher", body.teacher),
                                      ("researcher", body.researcher)) if mode}
    if not changes:
        raise HTTPException(status_code=422, detail="Choose a mode for at least one kind of user.")
    modes = signin_access.set_modes(db, changes, by=user.email)
    audit(db, tenant_id=user.tenant_id, actor_email=user.email, event_type="admin.signin_access",
          status="success", request=request, details=modes)
    return {"modes": modes}
