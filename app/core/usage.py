"""Usage counting per institution.

Every lesson, video, review, picture video, maths check, grading run and 3D request is
recorded as a UsageEvent. Nothing is limited or charged: the counts are only shown on the
Account page and to administrators (Admin page, /metrics), so you can see what is being
used and what the AI services cost.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.models import UsageEvent

KIND_LABELS = {
    "lesson": "Lessons",
    "video": "Lesson videos",
    "review": "Paper reviews",
    "picture_video": "Picture videos",
    "maths": "Maths checks",
    "answer": "Quick answers",
    "deep_research": "Deep research reports",
    "grading": "Graded answer sets",
    "model_ask": "3D part explanations",
    "photo_to_3d": "3D models from photos",
}

# What each queued job type counts as.
JOB_KINDS = {"teaching": "lesson", "research": "review", "image_explainer": "picture_video",
             "equation": "maths", "grading": "grading",
             "answer": "answer", "deep_research": "deep_research"}


def period_start(now: datetime | None = None) -> datetime:
    now = now or datetime.now(UTC)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def used(db: Session, tenant_id: str, kind: str, since: datetime | None = None) -> int:
    return int(db.scalar(select(func.coalesce(func.sum(UsageEvent.units), 0)).where(
        UsageEvent.tenant_id == tenant_id,
        UsageEvent.kind == kind,
        UsageEvent.created_at >= (since or period_start()),
    )) or 0)


def record_usage(db: Session, user, kind: str, units: int = 1) -> None:
    db.add(UsageEvent(tenant_id=user.tenant_id, user_email=user.email, kind=kind, units=units))
    db.commit()


def summary(db: Session, tenant_id: str) -> dict:
    """This month's counts for the institution."""
    start = period_start()
    rows = db.execute(select(UsageEvent.kind, func.sum(UsageEvent.units)).where(
        UsageEvent.tenant_id == tenant_id, UsageEvent.created_at >= start,
    ).group_by(UsageEvent.kind)).all()
    counts = {kind: int(total or 0) for kind, total in rows}
    return {
        "period_start": start,
        "period_end": (start + timedelta(days=32)).replace(day=1),
        "items": [{"kind": kind, "label": label, "used": counts.get(kind, 0)} for kind, label in KIND_LABELS.items()],
    }
