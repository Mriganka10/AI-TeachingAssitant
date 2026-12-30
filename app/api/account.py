"""Account, privacy and operations (Phase 7: launch readiness).

Account and privacy (India's DPDP Act 2023 and GDPR-style rights):
    GET  /api/account                 this month's usage, consents
    POST /api/account/consent         accept the privacy notice; a learner's age / guardian consent
    GET  /api/account/export          download everything stored about you (ZIP)
    POST /api/account/delete          erase your account and your files (type DELETE to confirm)

Operations:
    GET  /health/ready                database reachable
    GET  /metrics                     Prometheus text (needs METRICS_TOKEN)
    GET  /api/admin/overview          for ADMIN_EMAILS: users, jobs, failures, usage
"""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import logging
import re
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import PlainTextResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.orm import Session

from app.core import profile as profile_rules
from app.core.audit import audit
from app.core.auth import CurrentUser, current_user, is_student, signed_in_user
from app.core.config import settings
from app.core.database import get_db
from app.core.models import (
    AgentJob,
    Artifact,
    AuditEvent,
    AuthSession,
    ClassMember,
    Consent,
    QuizResponse,
    SourceDocument,
    Submission,
    UsageEvent,
    User,
)
from app.core.storage import storage
from app.core.usage import summary
from app.schemas import NameUpdate, ProfileUpdate

logger = logging.getLogger(__name__)
router = APIRouter()

# ---------------------------------------------------------------------------
# Account and consent
# ---------------------------------------------------------------------------


def _consents(db: Session, email: str) -> list[Consent]:
    return list(db.scalars(select(Consent).where(Consent.user_email == email, Consent.withdrawn_at.is_(None))
                           .order_by(Consent.given_at.desc())))


def consent_status(db: Session, user: CurrentUser) -> dict:
    """What the person still has to agree to before using the app."""
    given = _consents(db, user.email)
    privacy = any(c.kind == "privacy_notice" and c.version == settings.privacy_notice_version for c in given)
    age = next((c for c in given if c.kind == "age_declaration"), None)
    return {
        "privacy_version": settings.privacy_notice_version,
        "privacy_accepted": privacy,
        "needs_age_check": is_student(user.role) and age is None and not user.admin,
        "minor_with_guardian": bool(age and age.details.get("under_18")),
    }


@router.get("/api/account")
def account(user: CurrentUser = Depends(signed_in_user), db: Session = Depends(get_db)):
    row = db.get(User, user.id)
    return {
        "email": user.email,
        "role": user.role,
        "name": user.name,
        "profile": profile_rules.public(user.role, row.profile if row else {}, admin=user.admin),
        "needs_profile": bool(user.missing_details),
        "missing_details": list(user.missing_details),
        "usage": summary(db, user.tenant_id),
        "consent": consent_status(db, user),
        "is_admin": is_admin(user),
        "privacy_contact": settings.privacy_contact_email,
    }


# Titles people often type before their name; the app adds "Professor" itself in greetings.
_TITLES = re.compile(r"^(prof(essor)?|dr|mr|mrs|ms|miss|sir|smt|shri)\.?\s+", re.IGNORECASE)
_NOT_IN_NAMES = re.compile(r"[0-9@/\\<>:;{}\[\]|_=+*#$%^&~`\"]")


def clean_name(raw: str) -> str:
    """A person's name as they typed it, tidied: any script (Bengali, Hindi, Latin...), no digits,
    links or symbols, one space between words, no leading Prof./Dr."""
    name = " ".join(str(raw).split())
    for _ in range(2):
        name = _TITLES.sub("", name).strip()
    if not 2 <= len(name) <= 80 or _NOT_IN_NAMES.search(name) or not any(ch.isalpha() for ch in name):
        raise HTTPException(status_code=422, detail="Type your name using letters, e.g. Sameer Sharma.")
    return name


@router.post("/api/account/name")
def set_name(body: NameUpdate, request: Request, user: CurrentUser = Depends(current_user),
             db: Session = Depends(get_db)):
    """Save what the person wants to be called; shown in greetings and on their classes."""
    name = clean_name(body.name)
    row = db.get(User, user.id)
    if row is None:  # local mode without sign-in
        raise HTTPException(status_code=409, detail="Sign in to save your name.")
    row.full_name = name
    db.commit()
    audit(db, tenant_id=user.tenant_id, actor_email=user.email, event_type="account.name_set",
          status="success", request=request)
    return {"name": name, "needs_name": False}


@router.post("/api/account/profile")
def set_profile(body: ProfileUpdate, request: Request, user: CurrentUser = Depends(signed_in_user),
                db: Session = Depends(get_db)):
    """Save the name and sign-up details. Teachers and researchers: department, mobile, experience.
    Students: course, batch, specialisation or CGPA, mobile. Admin sessions: the name only."""
    name = clean_name(body.name)
    details = profile_rules.clean(user.role, body.model_dump(), admin=user.admin)
    row = db.get(User, user.id)
    if row is None:  # local mode without sign-in
        raise HTTPException(status_code=409, detail="Sign in to save your details.")
    row.full_name = name
    # Keep details of the other kind of account (an admin who also teaches keeps their department).
    row.profile = {**(row.profile or {}), **details}
    db.commit()
    audit(db, tenant_id=user.tenant_id, actor_email=user.email, event_type="account.profile_set",
          status="success", request=request, details={"fields": sorted(k for k, v in details.items() if v)})
    still = profile_rules.missing(row.role, name, row.profile, admin=user.admin)
    return {"name": name, "profile": profile_rules.public(row.role, row.profile, admin=user.admin),
            "needs_name": False, "needs_profile": bool(still), "missing_details": still}


class ConsentRequest(BaseModel):
    privacy_notice: bool = False
    # Learners: are they 18 or older? If not, a parent or guardian must agree.
    is_adult: bool | None = None
    guardian_name: str = Field(default="", max_length=120)
    guardian_email: str = Field(default="", max_length=254, pattern=r"^$|^[^@\s]+@[^@\s]+\.[^@\s]+$")
    guardian_agrees: bool = False


@router.post("/api/account/consent")
def give_consent(body: ConsentRequest, request: Request, user: CurrentUser = Depends(current_user),
                 db: Session = Depends(get_db)):
    if not body.privacy_notice:
        raise HTTPException(status_code=422, detail="Please read and accept the privacy notice to continue.")
    db.add(Consent(user_email=user.email, tenant_id=user.tenant_id, kind="privacy_notice",
                   version=settings.privacy_notice_version, details={}))
    if is_student(user.role) and body.is_adult is not None:
        if body.is_adult is False and not (body.guardian_agrees and body.guardian_email.strip()
                                           and body.guardian_name.strip()):
            raise HTTPException(status_code=422, detail=(
                "Learners under 18 need a parent or guardian to agree. Enter their name and email, "
                "and tick that they agree."))
        db.add(Consent(user_email=user.email, tenant_id=user.tenant_id, kind="age_declaration",
                       version=settings.privacy_notice_version, details={
                           "under_18": body.is_adult is False,
                           "guardian_name": body.guardian_name.strip() if body.is_adult is False else "",
                           "guardian_email": body.guardian_email.strip() if body.is_adult is False else "",
                       }))
    db.commit()
    audit(db, tenant_id=user.tenant_id, actor_email=user.email, event_type="account.consent", status="success",
          request=request, entity_type="user", entity_id=user.id, details={"version": settings.privacy_notice_version})
    return consent_status(db, user)


def _safe_json(value) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False, default=str)


@router.get("/api/account/export")
def export_my_data(request: Request, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    """A ZIP of everything stored about this person: profile, consents, uploads, jobs, files."""
    buffer = io.BytesIO()
    limit = settings.max_export_mb * 1024 * 1024
    written = 0
    skipped: list[str] = []
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        record = db.get(User, user.id)
        archive.writestr("profile.json", _safe_json({
            "email": user.email, "name": user.name, "role": user.role,
            "created_at": getattr(record, "created_at", None),
            "last_login_at": getattr(record, "last_login_at", None)}))
        archive.writestr("consents.json", _safe_json([
            {"kind": c.kind, "version": c.version, "details": c.details, "given_at": c.given_at}
            for c in _consents(db, user.email)]))
        documents = list(db.scalars(select(SourceDocument).where(
            SourceDocument.tenant_id == user.tenant_id, SourceDocument.uploaded_by == user.email)))
        archive.writestr("uploads.json", _safe_json([
            {"id": d.id, "filename": d.filename, "collection": d.collection, "size_bytes": d.size_bytes,
             "uploaded_at": d.created_at} for d in documents]))
        jobs = list(db.scalars(select(AgentJob).where(
            AgentJob.tenant_id == user.tenant_id, AgentJob.created_by == user.email)))
        archive.writestr("jobs.json", _safe_json([
            {"id": j.id, "type": j.agent_type, "status": j.status, "request": j.request_payload,
             "result": j.result_payload, "started_at": j.started_at, "completed_at": j.completed_at} for j in jobs]))
        files = [(f"uploads/{d.id}-{Path(d.filename).name}", d.storage_uri, d.size_bytes) for d in documents]
        for artifact in db.scalars(select(Artifact).where(Artifact.job_id.in_([j.id for j in jobs] or [""]))):
            files.append((f"files/{artifact.job_id}/{artifact.filename}", artifact.storage_uri, artifact.size_bytes))
        for name, uri, size in files:
            if written + (size or 0) > limit:
                skipped.append(name)
                continue
            try:
                archive.write(storage.materialize(uri), name)
                written += size or 0
            except Exception:  # noqa: BLE001 - a missing file is listed, not fatal
                skipped.append(name)
        if skipped:
            archive.writestr("not-included.txt", "These files were too large for one download or no longer "
                             "exist. Ask the institution's administrator for them:\n" + "\n".join(skipped))
    audit(db, tenant_id=user.tenant_id, actor_email=user.email, event_type="account.exported", status="success",
          request=request, entity_type="user", entity_id=user.id, details={"files": len(files) - len(skipped)})
    stamp = datetime.now(UTC).strftime("%Y%m%d")
    return Response(buffer.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="my-data-{stamp}.zip"'})


class DeleteRequest(BaseModel):
    confirm: str


@router.post("/api/account/delete")
def delete_my_account(body: DeleteRequest, request: Request, user: CurrentUser = Depends(current_user),
                      db: Session = Depends(get_db)):
    """Erase the person's uploads, jobs, generated files, consents, sessions and account.

    Kept: class records other people depend on (a teacher's classes are kept until they delete them,
    and are reassigned to no one), and the audit trail with the email replaced by a one-way hash,
    which institutions are required to keep for security."""
    if body.confirm.strip().upper() != "DELETE":
        raise HTTPException(status_code=422, detail="Type DELETE to confirm.")
    documents = list(db.scalars(select(SourceDocument).where(
        SourceDocument.tenant_id == user.tenant_id, SourceDocument.uploaded_by == user.email)))
    jobs = list(db.scalars(select(AgentJob).where(
        AgentJob.tenant_id == user.tenant_id, AgentJob.created_by == user.email)))
    artifacts = list(db.scalars(select(Artifact).where(Artifact.job_id.in_([j.id for j in jobs] or [""]))))
    for item in [*documents, *artifacts]:
        try:
            storage.delete(item.storage_uri)
        except Exception:  # noqa: BLE001 - the row is still removed; the file is logged for cleanup
            logger.warning("Could not delete stored file %s", item.storage_uri)
    # A learner's answers, quiz responses and class memberships are their personal data too.
    submissions = list(db.scalars(select(Submission).where(Submission.email == user.email)))
    for submission in submissions:
        for item in submission.files or []:
            try:
                storage.delete(str(item.get("uri") or ""))
            except Exception:  # noqa: BLE001
                logger.warning("Could not delete a submitted file")
        db.delete(submission)
    db.execute(delete(QuizResponse).where(QuizResponse.email == user.email))
    db.execute(delete(ClassMember).where(ClassMember.email == user.email))
    for artifact in artifacts:
        db.delete(artifact)
    for item in [*jobs, *documents]:
        db.delete(item)
    db.execute(delete(Consent).where(Consent.user_email == user.email))
    db.execute(delete(AuthSession).where(AuthSession.user_id == user.id))
    hashed = "deleted-" + hashlib.sha256(user.email.encode()).hexdigest()[:16]
    db.execute(update(AuditEvent).where(AuditEvent.actor_email == user.email).values(actor_email=hashed))
    db.execute(update(UsageEvent).where(UsageEvent.user_email == user.email).values(user_email=hashed))
    record = db.get(User, user.id)
    if record:
        db.delete(record)
    db.commit()
    audit(db, tenant_id=user.tenant_id, actor_email=hashed, event_type="account.deleted", status="success",
          request=request, entity_type="user", entity_id=user.id,
          details={"documents": len(documents), "jobs": len(jobs), "files": len(artifacts)})
    response = Response(status_code=204)
    for cookie in ("professor_ai_session", "professor_ai_session_portal"):
        response.delete_cookie(cookie)
    return response


# ---------------------------------------------------------------------------
# Operations: readiness, metrics, admin
# ---------------------------------------------------------------------------


def is_admin(user: CurrentUser) -> bool:
    """Signed in through the admin sign-in, with an email that is still on ADMIN_EMAILS."""
    return bool(user.admin)


@router.get("/health/ready")
def ready(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Database not reachable.") from exc
    return {"status": "ready"}


@router.get("/metrics")
def metrics(authorization: str = Header(default=""), db: Session = Depends(get_db)):
    if not settings.metrics_token or not hmac.compare_digest(authorization, f"Bearer {settings.metrics_token}"):
        raise HTTPException(status_code=404, detail="Not found.")
    lines = ["# HELP professor_ai_jobs Jobs by type and status.", "# TYPE professor_ai_jobs gauge"]
    for agent_type, status, count in db.execute(
            select(AgentJob.agent_type, AgentJob.status, func.count()).group_by(AgentJob.agent_type, AgentJob.status)):
        lines.append(f'professor_ai_jobs{{type="{agent_type}",status="{status}"}} {count}')
    lines += ["# HELP professor_ai_usage_today Actions today, by kind.", "# TYPE professor_ai_usage_today gauge"]
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    for kind, total in db.execute(select(UsageEvent.kind, func.sum(UsageEvent.units))
                                  .where(UsageEvent.created_at >= today).group_by(UsageEvent.kind)):
        lines.append(f'professor_ai_usage_today{{kind="{kind}"}} {int(total or 0)}')
    lines += ["# HELP professor_ai_users Registered users.", "# TYPE professor_ai_users gauge",
              f"professor_ai_users {db.scalar(select(func.count()).select_from(User)) or 0}"]
    return PlainTextResponse("\n".join(lines) + "\n")


@router.get("/api/admin/overview")
def admin_overview(user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="This page is for administrators.")
    since = datetime.now(UTC) - timedelta(days=7)
    jobs = db.execute(select(AgentJob.agent_type, AgentJob.status, func.count())
                      .where(AgentJob.started_at >= since).group_by(AgentJob.agent_type, AgentJob.status)).all()
    failures = db.scalars(select(AgentJob).where(AgentJob.status.in_(("failed", "artifact_failed")))
                          .order_by(AgentJob.started_at.desc()).limit(20))
    usage = db.execute(select(UsageEvent.kind, func.sum(UsageEvent.units))
                       .where(UsageEvent.created_at >= since).group_by(UsageEvent.kind)).all()
    return {
        "users": db.scalar(select(func.count()).select_from(User)) or 0,
        # Every account has its own workspace now, so institutions are counted by email domain.
        "institutions": len({email.split("@", 1)[-1].lower() for email in db.scalars(select(User.email))}),
        "jobs_7_days": [{"type": t, "status": s, "count": c} for t, s, c in jobs],
        "usage_7_days": [{"kind": k, "units": int(u or 0)} for k, u in usage],
        "recent_failures": [{"id": j.id, "type": j.agent_type, "tenant": j.tenant_id, "when": j.started_at,
                             "error": (j.error_message or "")[:300]} for j in failures],
    }
