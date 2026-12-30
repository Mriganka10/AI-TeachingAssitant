"""Who may sign in: set by admins on the Admin page, per kind of user.

Each of students, teachers and researchers has a mode:
    open      anyone can sign in (a new account is approved at its first sign-in)
    approval  accounts an admin approved can sign in; a new account waits until an admin approves it
    closed    nobody of this kind can sign in (signed-in sessions stop at their next request)
Until an admin chooses, every kind uses SIGNIN_ACCESS_DEFAULT ("approval").

The Kairoz team (emails in ADMIN_EMAILS) can always sign in, in every workspace.

Each account has users.access: "approved", "pending" (waiting for an admin) or "declined". Accounts
that existed before this setting are "approved". Switching one account off is users.is_active.
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.config import settings

KINDS = ("student", "teacher", "researcher")
MODES = ("open", "approval", "closed")
KEY = "signin_access"
LABELS = {"student": "students", "teacher": "teachers", "researcher": "researchers"}


def default_mode() -> str:
    mode = (settings.signin_access_default or "approval").strip().lower()
    return mode if mode in MODES else "approval"


def modes(db: Session) -> dict[str, str]:
    from app.core.models import AppSetting

    row = db.get(AppSetting, KEY)
    saved = row.value if row and isinstance(row.value, dict) else {}
    return {kind: saved.get(kind) if saved.get(kind) in MODES else default_mode() for kind in KINDS}


def set_modes(db: Session, changes: dict[str, str], *, by: str) -> dict[str, str]:
    from app.core.models import AppSetting

    current = modes(db)
    for kind, mode in changes.items():
        if kind not in KINDS or mode not in MODES:
            raise HTTPException(status_code=422, detail="Choose open, approval or closed for students, teachers "
                                                        "or researchers.")
        current[kind] = mode
    row = db.get(AppSetting, KEY)
    if row is None:
        row = AppSetting(key=KEY, value=current, updated_by=by)
        db.add(row)
    else:
        row.value, row.updated_by, row.updated_at = dict(current), by, datetime.now(UTC)
    db.commit()
    return current


def kind_of(role: str, portal: str) -> str:
    from app.core.auth import is_student

    if is_student(role):
        return "student"
    return "researcher" if portal == "researcher" else "teacher"


def is_team(email: str) -> bool:
    from app.core.auth import admin_emails

    return (email or "").strip().lower() in admin_emails()


def closed_message(kind: str) -> str:
    return f"Sign-in for {LABELS[kind]} is closed for now. Please try again later or contact Kairoz."


WAITING = "Your request to join has been sent. You can sign in once a Kairoz admin approves it."
DECLINED = "Your request to join was not approved. Please contact Kairoz if you think this is a mistake."
SWITCHED_OFF = "This account is switched off. Please contact Kairoz."


def check(db: Session, user, *, kind: str, signing_in: bool = False) -> None:
    """Raise 403 with a plain message if this account may not use this kind of workspace now.
    On a sign-in in "open" mode, a waiting account is approved."""
    if is_team(user.email):
        return
    mode = modes(db)[kind]
    if mode == "closed":
        raise HTTPException(status_code=403, detail=closed_message(kind))
    if not user.is_active:
        raise HTTPException(status_code=403, detail=SWITCHED_OFF)
    status = getattr(user, "access", "approved") or "approved"
    if status == "declined":
        raise HTTPException(status_code=403, detail=DECLINED)
    if status == "pending":
        if mode == "open" and signing_in:
            user.access = "approved"
            return
        raise HTTPException(status_code=403, detail=WAITING)
