"""Who may sign in (app/core/access.py): open, approval or closed per kind of user, approving and
declining people who ask to join, and admins in all three workspaces, the Student one included."""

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
    """A Kairoz admin, signed in through the admin sign-in, with sign-in set to approval for all."""
    email = unique("kairoz.access", "kairoz.test")
    monkeypatch.setattr(settings, "admin_emails", email)
    client = TestClient(app)
    client.__enter__()
    assert sign_in(client, email, "admin").status_code == 200
    assert client.post("/api/admin/access", json={"all": "approval"}).json()["modes"] == {
        "student": "approval", "teacher": "approval", "researcher": "approval"}
    yield client, email
    client.post("/api/admin/access", json={"all": "open"})   # as the other tests expect
    client.__exit__(None, None, None)


def find(client: TestClient, email: str) -> dict:
    return next(u for u in client.get("/api/admin/users").json()["users"] if u["email"] == email)


def test_a_new_person_waits_until_an_admin_approves_them(team) -> None:
    admin, _ = team
    email = unique("access.new")
    with TestClient(app) as person:
        first = sign_in(person, email, "student")
        assert first.status_code == 403 and "request to join has been sent" in first.json()["detail"]
        again = request_code(person, email, "student")          # no code while waiting
        assert again.status_code == 403 and "approves it" in again.json()["detail"]
        row = find(admin, email)
        assert row["access"] == "pending" and admin.get("/api/admin/access").json()["waiting"] >= 1
        assert admin.post(f"/api/admin/users/{row['id']}/access", json={"decision": "approve"}).json()["access"] == "approved"
        assert sign_in(person, email, "student").status_code == 200
        assert person.get("/api/auth/me").status_code == 200


def test_a_declined_person_cannot_sign_in(team) -> None:
    admin, _ = team
    email = unique("access.declined", "college.edu")
    with TestClient(app) as person:
        assert sign_in(person, email, "teacher").status_code == 403
        row = find(admin, email)
        admin.post(f"/api/admin/users/{row['id']}/access", json={"decision": "decline"})
        refused = request_code(person, email, "teacher")
        assert refused.status_code == 403 and "not approved" in refused.json()["detail"]


def test_accounts_that_already_had_access_keep_it_in_approval_mode(team, monkeypatch) -> None:
    admin, _ = team
    email = unique("access.existing")
    admin.post("/api/admin/access", json={"student": "open"})
    with TestClient(app) as person:
        assert sign_in(person, email, "student").status_code == 200   # joined while open
        admin.post("/api/admin/access", json={"student": "approval"})
        assert person.get("/api/auth/me").status_code == 200
        assert sign_in(person, email, "student").status_code == 200


def test_closing_a_kind_stops_new_and_signed_in_people_but_not_the_team(team) -> None:
    admin, admin_email = team
    email = unique("access.closed", "college.edu")
    admin.post("/api/admin/access", json={"teacher": "open", "researcher": "open"})
    with TestClient(app) as person:
        assert sign_in(person, email, "teacher").status_code == 200
        admin.post("/api/admin/access", json={"teacher": "closed"})
        stopped = person.get("/api/auth/me")
        assert stopped.status_code == 403 and "Sign-in for teachers is closed" in stopped.json()["detail"]
        assert request_code(person, email, "teacher").status_code == 403
        # The same account can still use the Research workspace, which is open.
        assert sign_in(person, email, "researcher").status_code == 200
        admin.post("/api/admin/access", json={"all": "closed"})
        assert person.get("/api/auth/me").status_code == 403
        assert admin.get("/api/admin/users").status_code == 200           # the team is never locked out
        with TestClient(app) as again:
            assert sign_in(again, admin_email, "teacher").status_code == 200


def test_the_choice_must_be_open_approval_or_closed(team) -> None:
    admin, _ = team
    assert admin.post("/api/admin/access", json={"student": "maybe"}).status_code == 422
    assert admin.post("/api/admin/access", json={}).status_code == 422
    with TestClient(app) as person:
        sign_in(person, unique("access.notadmin"), "student")
        assert person.post("/api/admin/access", json={"all": "open"}).status_code in (401, 403)


def test_until_an_admin_chooses_the_default_applies(monkeypatch) -> None:
    from app.core import access

    monkeypatch.setattr(settings, "signin_access_default", "approval")
    assert access.default_mode() == "approval"
    monkeypatch.setattr(settings, "signin_access_default", "nonsense")
    assert access.default_mode() == "approval"


def test_admins_can_open_the_student_workspace(team) -> None:
    admin, _ = team
    me = admin.post("/api/auth/portal", json={"portal": "student"}).json()
    assert me["portal"] == "student" and me["role"] == "student" and me["admin"] is True
    assert admin.get("/api/auth/me").json()["role"] == "student"
    account = admin.get("/api/account").json()
    assert account["consent"]["needs_age_check"] is False and account["is_admin"] is True
    # Student tools work, and the admin pages still open.
    assert admin.get("/api/classes").json() == []                       # the classes they joined as a student
    assert admin.get("/api/deep-research").status_code == 200           # Deep Search, student side
    assert admin.get("/api/admin/users").status_code == 200
    assert admin.post("/api/auth/portal", json={"portal": "teacher"}).json()["role"] == "professor"


def test_others_cannot_switch_to_the_student_workspace() -> None:
    with TestClient(app) as person:
        sign_in(person, unique("access.staff", "college.edu"), "teacher")
        assert person.post("/api/auth/portal", json={"portal": "student"}).status_code == 403
