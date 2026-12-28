"""Which workspace (tenant) an account works in, and moving an account's content into its own.

Every account has a private workspace: nobody else sees its lessons, files, reviews, quizzes,
classes, grading or models. Students always had one. Teachers and researchers used to share one
per email domain (everyone at college.edu, and every Gmail teacher, in one space). With
STAFF_WORKSPACE=personal (the default) each staff email gets its own, and the first time an
account is used after the change its own content moves there, so nothing is lost and nobody
keeps seeing anyone else's. STAFF_WORKSPACE=institution keeps the old shared-by-domain behaviour.

Content belongs to an account by its owner columns: a file's uploaded_by, a job's created_by (and
the job's artifacts), a class's, quiz's or assignment's owner_email, and the email on usage,
consent and audit records. Rows nobody owns stay where they are, reachable by no one.
"""

from __future__ import annotations

import hashlib
import logging

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.models import (
    AgentJob,
    Artifact,
    Assignment,
    AuditEvent,
    Classroom,
    Consent,
    Quiz,
    SourceDocument,
    UsageEvent,
    User,
)

logger = logging.getLogger(__name__)


def personal_tenant(prefix: str, email: str) -> str:
    return f"{prefix}-" + hashlib.sha256(email.encode("utf-8")).hexdigest()[:24]


def move_to_workspace(db: Session, user: User, tenant_id: str) -> None:
    """Move the account and everything it owns from its current workspace into tenant_id."""
    old, email = user.tenant_id, user.email
    if old == tenant_id:
        return
    job_ids = list(db.scalars(select(AgentJob.id).where(AgentJob.tenant_id == old, AgentJob.created_by == email)))
    moves = [
        (SourceDocument, SourceDocument.uploaded_by),
        (AgentJob, AgentJob.created_by),
        (Classroom, Classroom.owner_email),
        (Quiz, Quiz.owner_email),
        (Assignment, Assignment.owner_email),
        (UsageEvent, UsageEvent.user_email),
        (Consent, Consent.user_email),
        (AuditEvent, AuditEvent.actor_email),
    ]
    for model, owner in moves:
        db.execute(update(model).where(model.tenant_id == old, owner == email).values(tenant_id=tenant_id))
    for start in range(0, len(job_ids), 500):
        db.execute(update(Artifact).where(Artifact.tenant_id == old, Artifact.job_id.in_(job_ids[start:start + 500]))
                   .values(tenant_id=tenant_id))
    user.tenant_id = tenant_id
    db.commit()
    logger.info("Moved %s into a private workspace (%d jobs).", email, len(job_ids))


def ensure_own_workspace(db: Session, user: User) -> User:
    """Called on every signed-in request: an account still in an old shared workspace is moved
    into its own before anything is read, so no request ever sees someone else's content."""
    from app.core.auth import tenant_for_user

    wanted = tenant_for_user(user.email, user.role)
    if user.tenant_id != wanted:
        move_to_workspace(db, user, wanted)
    return user


def institution_of(email: str) -> str:
    """The email's domain: still used to count institutions for administrators."""
    return email.split("@", 1)[-1].lower()


def staff_workspace_mode() -> str:
    return "institution" if (settings.staff_workspace or "").strip().lower() == "institution" else "personal"
