"""Approval by a Kairoz admin (app/core/access.py): every new account is pending until an admin
approves it; pending accounts only give their details and wait; rejected ones cannot sign in. Also
admins in all three workspaces, the Student one included."""

import uuid

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app


def request_code(client: TestClient, email: str, portal: str):
    return client.post("/api/auth/request-otp", json={"email": email, "portal": portal})


def sign_in(client: TestClient, email: str, portal: str):
    sent = request_code(client, email, portal)
    if sent.status_code != 200:
        return sent
    return client.post("/api/auth/verify", json={"email": email, "otp": sent.json()["dev_otp"], "portal": portal})


def unique(name: str, domain: str = "gmail.com") -> str:
    return f"{name}.{uuid.uuid4().hex[:8]}@{domain}"


@pytest.fixture
def team(monkeypatch):
    """A Kairoz admin signed in through the admin sign-in, with approval required (as in production)."""
    email = unique("kairoz.access", "kairoz.test")
    monkeypatch.setattr(settings, "admin_emails", email)
    monkeypatch.setattr(settings, "signin_approval_required", True)
    with TestClient(app) as client:
        assert sign_in(client, email, "admin").json()["access"] == "approved"
        yield client, email


def find(client: TestClient, email: str) -> dict:
    return next(u for u in client.get("/api/admin/users").json()["users"] if u["email"] == email)


def test_a_new_user_gives_details_then_waits_until_an_admin_approves(team) -> None:
    admin, _ = team
    email = unique("access.new")
    with TestClient(app) as person:
        me = sign_in(person, email, "student").json()
        assert me["access"] == "pending" and me["needs_profile"]
        # Only their details and who-am-I; every tool is closed.
        saved = person.post("/api/account/profile", json={"name": "Riya Das", "course": "MBA", "batch": "2025 to 2027",
                                                          "specialisation": "Finance", "mobile": "9876543210"})
        assert saved.status_code == 200, saved.text
        assert person.get("/api/auth/me").json()["access"] == "pending"
        closed = person.get("/api/deep-research")
        assert closed.status_code == 403 and "waiting for a Kairoz admin" in closed.json()["detail"]
        # The admin sees them as pending, with their details.
        row = find(admin, email)
        assert row["access"] == "pending" and row["name"] == "Riya Das" and row["profile"]["course"] == "MBA"
        counts = admin.get("/api/admin/access").json()["counts"]
        assert counts["pending"] >= 1 and set(counts) == {"pending", "approved", "rejected"}
        assert admin.post(f"/api/admin/users/{row['id']}/access", json={"decision": "approve"}).json()["access"] == "approved"
        # The same session now works.
        assert person.get("/api/auth/me").json()["access"] == "approved"
        assert person.get("/api/deep-research").status_code == 200


def test_a_rejected_user_is_signed_out_and_gets_no_code(team) -> None:
    admin, _ = team
    email = unique("access.rejected", "college.edu")
    with TestClient(app) as person:
        sign_in(person, email, "teacher")
        row = find(admin, email)
        admin.post(f"/api/admin/users/{row['id']}/access", json={"decision": "approve"})
        assert person.get("/api/auth/me").status_code == 200
        assert admin.post(f"/api/admin/users/{row['id']}/access", json={"decision": "reject"}).json()["access"] == "rejected"
        assert find(admin, email)["access"] == "rejected"
        assert person.get("/api/auth/me").status_code == 403                  # signed out at the next request
        refused = request_code(person, email, "teacher")
        assert refused.status_code == 403 and "not approved" in refused.json()["detail"]
        # Approved again: back in.
        admin.post(f"/api/admin/users/{row['id']}/access", json={"decision": "approve"})
        assert sign_in(person, email, "teacher").status_code == 200


def test_an_account_can_be_put_back_to_pending(team) -> None:
    admin, _ = team
    email = unique("access.back")
    with TestClient(app) as person:
        sign_in(person, email, "student")
        row = find(admin, email)
        admin.post(f"/api/admin/users/{row['id']}/access", json={"decision": "approve"})
        admin.post(f"/api/admin/users/{row['id']}/access", json={"decision": "pending"})
        assert person.get("/api/deep-research").status_code == 403
        assert person.get("/api/auth/me").json()["access"] == "pending"


def test_the_kairoz_team_is_always_approved_and_cannot_be_changed_here(team) -> None:
    admin, admin_email = team
    row = find(admin, admin_email)
    assert row["access"] == "approved" and row["is_admin"]
    assert admin.post(f"/api/admin/users/{row['id']}/access", json={"decision": "reject"}).status_code == 409
    with TestClient(app) as again:                                            # any workspace, no approval needed
        assert sign_in(again, admin_email, "teacher").json()["access"] == "approved"


def test_only_approve_reject_or_pending_and_only_for_admins(team) -> None:
    admin, _ = team
    email = unique("access.choice")
    with TestClient(app) as person:
        sign_in(person, email, "student")
        row = find(admin, email)
        assert admin.post(f"/api/admin/users/{row['id']}/access", json={"decision": "maybe"}).status_code == 422
        assert person.post(f"/api/admin/users/{row['id']}/access", json={"decision": "approve"}).status_code in (401, 403)
        assert person.get("/api/admin/users").status_code in (401, 403)


def test_accounts_from_before_approval_keep_their_access(team) -> None:
    from app.core.database import SessionLocal
    from app.core.models import User

    admin, _ = team
    email = unique("access.old")
    with SessionLocal() as db:   # an account as it was saved before approval existed
        from app.core.auth import tenant_for_user

        db.add(User(email=email, role="student", tenant_id=tenant_for_user(email, "student")))
        db.commit()
    with TestClient(app) as person:
        assert sign_in(person, email, "student").json()["access"] == "approved"
    assert find(admin, email)["access"] == "approved"


def test_declined_from_the_earlier_version_counts_as_rejected() -> None:
    from types import SimpleNamespace

    from app.core import access

    assert access.status_of(SimpleNamespace(email="x@gmail.com", access="declined")) == "rejected"
    assert access.status_of(SimpleNamespace(email="x@gmail.com", access="")) == "approved"


def test_admins_can_open_the_student_workspace(team) -> None:
    admin, _ = team
    me = admin.post("/api/auth/portal", json={"portal": "student"}).json()
    assert me["portal"] == "student" and me["role"] == "student" and me["admin"] is True
    account = admin.get("/api/account").json()
    assert account["consent"]["needs_age_check"] is False and account["is_admin"] is True
    assert admin.get("/api/classes").json() == []                       # the classes they joined as a student
    assert admin.get("/api/deep-research").status_code == 200           # Deep Search, student side
    assert admin.get("/api/admin/users").status_code == 200
    assert admin.post("/api/auth/portal", json={"portal": "teacher"}).json()["role"] == "professor"


def test_others_cannot_switch_to_the_student_workspace() -> None:
    with TestClient(app) as person:
        sign_in(person, unique("access.staff", "college.edu"), "teacher")
        assert person.post("/api/auth/portal", json={"portal": "student"}).status_code == 403


@pytest.fixture
def outbox(monkeypatch):
    """Emails the app sends, instead of sending them."""
    from app.core.auth import auth_service

    sent = []
    monkeypatch.setattr(auth_service, "send_notice", lambda email, subject, body: sent.append((email, subject, body)) or True)
    monkeypatch.setattr(auth_service, "email_configured", lambda: True)
    monkeypatch.setattr(settings, "public_app_url", "https://research.kairoz.example")
    return sent


def test_approved_and_rejected_users_get_an_email(team, outbox) -> None:
    admin, _ = team
    email = unique("access.mail")
    with TestClient(app) as person:
        sign_in(person, email, "student")
        person.post("/api/account/profile", json={"name": "Riya Das", "course": "MBA", "batch": "2025 to 2027",
                                                  "cgpa": "8", "mobile": "9876543210"})
    row = find(admin, email)
    approved = admin.post(f"/api/admin/users/{row['id']}/access", json={"decision": "approve"}).json()
    assert approved["email"] == "sent"
    to, subject, body = outbox[-1]
    assert to == email and subject == "Your Kairoz Scholar Studio access is approved"
    assert body.startswith("Hello Riya,") and "https://research.kairoz.example/login" in body
    # The same decision twice sends nothing more.
    assert admin.post(f"/api/admin/users/{row['id']}/access", json={"decision": "approve"}).json()["email"] == "none"
    assert len(outbox) == 1
    rejected = admin.post(f"/api/admin/users/{row['id']}/access", json={"decision": "reject"}).json()
    assert rejected["email"] == "sent" and "has not approved it" in outbox[-1][2]
    # Back to pending: no email.
    assert admin.post(f"/api/admin/users/{row['id']}/access", json={"decision": "pending"}).json()["email"] == "none"
    assert len(outbox) == 2


def test_without_an_email_service_the_admin_is_told_to_let_them_know(team, monkeypatch, capsys) -> None:
    admin, _ = team
    monkeypatch.setattr(settings, "smtp_host", None)
    monkeypatch.setattr(settings, "email_provider", "smtp")
    email = unique("access.nomail")
    with TestClient(app) as person:
        sign_in(person, email, "student")
    row = find(admin, email)
    result = admin.post(f"/api/admin/users/{row['id']}/access", json={"decision": "approve"}).json()
    assert result["access"] == "approved" and result["email"] == "not_set_up"
    assert "Your Kairoz Scholar Studio access is approved" in capsys.readouterr().out   # printed to the log instead


def test_an_email_that_fails_never_undoes_the_decision(team, monkeypatch) -> None:
    import smtplib

    admin, _ = team
    email = unique("access.mailfail")

    def broken(*args, **kwargs):
        raise smtplib.SMTPException("down")

    with TestClient(app) as person:
        sign_in(person, email, "student")
        row = find(admin, email)
        # The email service breaks after they signed in.
        monkeypatch.setattr(settings, "smtp_host", "smtp.invalid.example")
        monkeypatch.setattr(settings, "email_provider", "smtp")
        monkeypatch.setattr(smtplib, "SMTP", broken)
        assert admin.post(f"/api/admin/users/{row['id']}/access", json={"decision": "approve"}).json()["access"] == "approved"
        assert person.get("/api/auth/me").json()["access"] == "approved"


# ---------------------------------------------------------------------------
# PREAPPROVED_EMAILS: Student and Research without waiting for an admin
# ---------------------------------------------------------------------------

def test_a_preapproved_student_goes_straight_in_without_admin_rights(team, monkeypatch) -> None:
    admin, _ = team
    email = unique("pre.student")
    monkeypatch.setattr(settings, "preapproved_emails", f"other@gmail.com, {email.upper()}")
    with TestClient(app) as person:
        me = sign_in(person, email, "student").json()
        assert me["access"] == "approved" and me["admin"] is False
        assert person.get("/api/deep-research").status_code == 200       # the tools work at once
        assert person.get("/api/admin/users").status_code == 403         # no admin pages
    row = find(admin, email)
    assert row["access"] == "approved" and row["preapproved"] is True
    assert admin.get("/api/admin/access").json()["counts"]["pending"] == sum(
        u["access"] == "pending" for u in admin.get("/api/admin/users").json()["users"])


def test_a_preapproved_researcher_cannot_open_teaching_until_an_admin_approves(team, monkeypatch) -> None:
    admin, _ = team
    email = unique("pre.researcher", "college.edu")
    monkeypatch.setattr(settings, "preapproved_emails", email)
    with TestClient(app) as person:
        me = sign_in(person, email, "researcher").json()
        assert me["access"] == "approved" and me["teaching_allowed"] is False
        assert person.post("/api/deep-research", json={"problem_statement": "How may a legacy NBFC grow its business "
                                                       "in the next five years?", "organisation": "Mahindra Finance",
                                                       "sector": "PFSI", "level": "Faculty or researcher"}).status_code == 200
        refused = person.post("/api/auth/portal", json={"portal": "teacher"})
        assert refused.status_code == 403 and "Teaching workspace needs" in refused.json()["detail"]
        # An admin approves them: Teaching opens too.
        row = find(admin, email)
        assert admin.post(f"/api/admin/users/{row['id']}/access", json={"decision": "approve"}).json()["access"] == "approved"
        assert person.post("/api/auth/portal", json={"portal": "teacher"}).json()["teaching_allowed"] is True
        assert person.get("/api/auth/me").json()["access"] == "approved"


def test_a_preapproved_email_waits_at_the_teacher_sign_in(team, monkeypatch) -> None:
    email = unique("pre.teacher", "college.edu")
    monkeypatch.setattr(settings, "preapproved_emails", email)
    with TestClient(app) as person:
        me = sign_in(person, email, "teacher").json()
        assert me["access"] == "pending"
        assert person.get("/api/deep-research").status_code == 403
        # The same account through the Research sign-in goes straight in.
        assert sign_in(person, email, "researcher").json()["access"] == "approved"


def test_an_admin_rejection_beats_the_preapproved_list(team, monkeypatch) -> None:
    admin, _ = team
    email = unique("pre.rejected")
    monkeypatch.setattr(settings, "preapproved_emails", email)
    with TestClient(app) as person:
        sign_in(person, email, "student")
        row = find(admin, email)
        admin.post(f"/api/admin/users/{row['id']}/access", json={"decision": "reject"})
        assert person.get("/api/auth/me").status_code == 403
        assert request_code(person, email, "student").status_code == 403


def test_off_the_list_a_preapproved_account_waits_again(team, monkeypatch) -> None:
    email = unique("pre.removed")
    monkeypatch.setattr(settings, "preapproved_emails", email)
    with TestClient(app) as person:
        sign_in(person, email, "student")
        assert person.get("/api/deep-research").status_code == 200
        monkeypatch.setattr(settings, "preapproved_emails", "")
        assert person.get("/api/deep-research").status_code == 403
        assert person.get("/api/auth/me").json()["access"] == "pending"
