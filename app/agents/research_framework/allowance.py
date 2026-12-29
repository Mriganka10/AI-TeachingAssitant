"""Each user's daily Deep Search allowance (DEEP_RESEARCH_DAILY_TOKENS_PER_USER, 1,000,000 by default).

Every model call of a framework project is stamped with the time it ran (run["at"], UTC), and every
batch of Claude web searches with its tokens (state["search_log"]). A user's use today is the sum of
those stamped today, across all their projects; the day starts at midnight in
DEEP_RESEARCH_DAY_UTC_OFFSET_MINUTES (330, India time). A fixed offset is used so no time zone
database is needed (Windows has none by default).

New work is refused once the allowance is used; a run already going stops at its next step.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings

AGENT_TYPE = "deep_research"


def limit() -> int:
    return max(0, int(settings.deep_research_daily_tokens_per_user or 0))


def day_start(now: datetime | None = None) -> datetime:
    """The start of today in the allowance's time zone, in UTC."""
    offset = timedelta(minutes=settings.deep_research_day_utc_offset_minutes)
    local = (now or datetime.now(UTC)) + offset
    return local.replace(hour=0, minute=0, second=0, microsecond=0) - offset


def stamp() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def used_in(state: dict, since: str) -> int:
    """Tokens of one framework project stamped at or after `since` (an ISO time in UTC)."""
    total = sum(int(run.get("tokens") or 0) for run in state.get("runs") or [] if (run.get("at") or "") >= since)
    return total + sum(int(item.get("tokens") or 0) for item in state.get("search_log") or []
                       if (item.get("at") or "") >= since)


def used_today(db: Session, *, tenant_id: str, email: str, now: datetime | None = None) -> int:
    from app.core.models import AgentJob

    start = day_start(now)
    since = start.isoformat(timespec="seconds")
    jobs = db.scalars(select(AgentJob).where(AgentJob.agent_type == AGENT_TYPE, AgentJob.tenant_id == tenant_id,
                                             AgentJob.created_by == email)).all()
    total = 0
    for job in jobs:
        state = (job.result_payload or {}).get("fw") or {}
        if state:
            total += used_in(state, since)
    return total


def status(db: Session, *, tenant_id: str, email: str) -> dict:
    used, allowed = used_today(db, tenant_id=tenant_id, email=email), limit()
    resets = day_start() + timedelta(days=1)
    return {"used": used, "limit": allowed, "left": max(0, allowed - used) if allowed else None,
            "resets_at": resets.isoformat(timespec="seconds")}


def message() -> str:
    return (f"You have used today's Deep Search allowance ({limit():,} tokens). "
            "It starts again at midnight, India time.")
