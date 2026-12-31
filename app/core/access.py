"""Who may use the tool: each account is approved, pending or rejected by a Kairoz admin.

    pending   a new account. It can sign in only to give its details and see that it is waiting;
              every tool is closed to it until an admin approves it.
    approved  can use the tool.
    rejected  cannot sign in (no sign-in code is sent).

The Kairoz team (emails in ADMIN_EMAILS) is always approved. Accounts that existed before approval
was added are approved. Admins change an account's status on the Admin page (Users).

Emails in PREAPPROVED_EMAILS do not wait either, but only in the Student and Research workspaces:
they sign in there and use the tools at once, with no admin rights. In the Teaching workspace they
wait for an admin like everyone else. An admin who rejects such an account still shuts it out.

SIGNIN_APPROVAL_REQUIRED=false approves new accounts at once (for local testing only).
"""

from __future__ import annotations

from fastapi import HTTPException

from app.core.config import settings

STATUSES = ("pending", "approved", "rejected")
LABELS = {"pending": "Pending", "approved": "Approved", "rejected": "Rejected"}

WAITING = "Your request to use the tool is waiting for a Kairoz admin to approve it."
REJECTED = "Your request to use the tool was not approved. Please contact Kairoz if you think this is a mistake."
SWITCHED_OFF = "This account is switched off. Please contact Kairoz."


def approval_required() -> bool:
    return bool(settings.signin_approval_required)


def is_team(email: str) -> bool:
    from app.core.auth import admin_emails

    return (email or "").strip().lower() in admin_emails()


# The workspaces PREAPPROVED_EMAILS can use without waiting for an admin.
PREAPPROVED_PORTALS = ("student", "researcher")


def preapproved_emails() -> set[str]:
    """PREAPPROVED_EMAILS: comma-separated, set by the developers in .env (restart after a change)."""
    return {email.strip().lower() for email in (settings.preapproved_emails or "").split(",") if email.strip()}


def is_preapproved(email: str) -> bool:
    return (email or "").strip().lower() in preapproved_emails()


def stored_status(user) -> str:
    """What an admin decided (or "pending" for a new account); "declined" counts as rejected."""
    status = (getattr(user, "access", "") or "approved").lower()
    return "rejected" if status == "declined" else status if status in STATUSES else "approved"


def status_of(user, portal: str | None = None) -> str:
    """approved, pending or rejected, in this workspace (portal). Without a portal (the Admin page),
    a pre-approved email counts as approved."""
    if is_team(user.email):
        return "approved"
    status = stored_status(user)
    if status == "pending" and is_preapproved(user.email) and (portal is None or portal in PREAPPROVED_PORTALS):
        return "approved"
    return status


def new_account_status(email: str) -> str:
    return "approved" if is_team(email) or not approval_required() else "pending"


def check_can_sign_in(user) -> None:
    """Before a sign-in code: rejected and switched-off accounts get none. Pending ones do, so they
    can give their details and see that they are waiting."""
    if is_team(user.email):
        return
    if not user.is_active:
        raise HTTPException(status_code=403, detail=SWITCHED_OFF)
    if status_of(user) == "rejected":
        raise HTTPException(status_code=403, detail=REJECTED)


TEACHING_WAITS = ("This email can use the Student and Research workspaces. The Teaching workspace needs a "
                  "Kairoz admin to approve it.")


def check(user, portal: str | None = None) -> None:
    """Every request to a tool: only approved, switched-on accounts pass (and the Kairoz team);
    pre-approved emails pass in the Student and Research workspaces."""
    check_can_sign_in(user)
    if not is_team(user.email) and status_of(user, portal) == "pending":
        if not approval_required():
            user.access = "approved"
            return
        raise HTTPException(status_code=403, detail=WAITING)


def decision_email(status: str, name: str, sign_in_url: str) -> tuple[str, str] | None:
    """(subject, body) of the email a user gets when an admin approves or rejects them."""
    hello = f"Hello {name.split()[0]}," if (name or "").strip() else "Hello,"
    if status == "approved":
        body = (f"{hello}\n\nA Kairoz admin has approved your request. You can now sign in and use "
                f"Kairoz Scholar Studio:\n\n{sign_in_url}\n\nSign in with this email address; we will send you a "
                "one-time code.\n\nKairoz Corporation")
        return "Your Kairoz Scholar Studio access is approved", body
    if status == "rejected":
        body = (f"{hello}\n\nA Kairoz admin has looked at your request to use Kairoz Scholar Studio and "
                "has not approved it, so you cannot sign in for now.\n\nIf you think this is a mistake, "
                "please contact the Kairoz team.\n\nKairoz Corporation")
        return "Your Kairoz Scholar Studio request", body
    return None
