"""Phase 7: usage counts, consent, data export, account deletion and operations."""

from __future__ import annotations

import base64
import io
import json
import uuid
import zipfile

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.models import AuditEvent, User
from app.main import app
from tests.test_models3d import tiny_glb, upload
from tests.test_student import login, picture_bytes

RUN = uuid.uuid4().hex[:8]  # the test database is kept between runs


def test_account_counts_use_without_limits() -> None:
    with TestClient(app) as client:
        login(client, f"counts{RUN}@counts-college.edu", "teacher")
        before = {i["kind"]: i["used"] for i in client.get("/api/account").json()["usage"]["items"]}
        model = upload(client, "a.glb", tiny_glb()).json()
        picture = "data:image/png;base64," + base64.b64encode(picture_bytes()).decode()
        for _ in range(3):
            assert client.post(f"/api/models/{model['id']}/ask", json={"image": picture}).status_code == 200
        info = client.get("/api/account").json()
        after = {i["kind"]: i["used"] for i in info["usage"]["items"]}
        assert after["model_ask"] == before["model_ask"] + 3
        assert "billing" not in info and all("limit" not in i for i in info["usage"]["items"])
        assert client.post("/api/billing/order", json={"plan": "pro"}).status_code in (404, 405)


def test_learner_under_18_needs_a_guardian() -> None:
    with TestClient(app) as client:
        login(client, f"young.learner{RUN}@school.in", "student")
        status = client.get("/api/account").json()["consent"]
        assert status["needs_age_check"] is True
        assert client.post("/api/account/consent", json={"privacy_notice": False}).status_code == 422
        missing = client.post("/api/account/consent", json={"privacy_notice": True, "is_adult": False})
        assert missing.status_code == 422
        bad_email = client.post("/api/account/consent", json={
            "privacy_notice": True, "is_adult": False, "guardian_name": "Mrs Das",
            "guardian_email": "not-an-email", "guardian_agrees": True})
        assert bad_email.status_code == 422
        ok = client.post("/api/account/consent", json={
            "privacy_notice": True, "is_adult": False, "guardian_name": "Mrs Das",
            "guardian_email": "das@example.com", "guardian_agrees": True})
        assert ok.status_code == 200, ok.text
        status = client.get("/api/account").json()["consent"]
        assert status["privacy_accepted"] and not status["needs_age_check"] and status["minor_with_guardian"]

    with TestClient(app) as teacher:
        login(teacher, f"adult.teacher{RUN}@school.in", "teacher")
        assert teacher.get("/api/account").json()["consent"]["needs_age_check"] is False
        assert teacher.post("/api/account/consent", json={"privacy_notice": True}).status_code == 200


def test_export_contains_my_data_and_delete_erases_it() -> None:
    email = "leaving.teacher@leaving.edu"
    with TestClient(app) as client:
        login(client, email, "teacher")
        client.post("/api/account/consent", json={"privacy_notice": True})
        model = upload(client, "keep.glb", tiny_glb()).json()
        exported = client.get("/api/account/export")
        assert exported.status_code == 200
        archive = zipfile.ZipFile(io.BytesIO(exported.content))
        names = archive.namelist()
        assert "profile.json" in names and "consents.json" in names
        assert any(name.endswith("keep.glb") for name in names)
        assert json.loads(archive.read("profile.json"))["email"] == email

        assert client.post("/api/account/delete", json={"confirm": "yes"}).status_code == 422
        gone = client.post("/api/account/delete", json={"confirm": "DELETE"})
        assert gone.status_code == 204
        assert client.get("/api/account").status_code == 401

    with SessionLocal() as db:
        assert db.scalar(select(User).where(User.email == email)) is None
        assert db.scalar(select(AuditEvent).where(AuditEvent.actor_email == email)) is None
    with TestClient(app) as again:
        login(again, email, "teacher")
        assert all(item["id"] != model["id"] for item in again.get("/api/models").json())


def test_health_metrics_and_admin(monkeypatch) -> None:
    with TestClient(app) as client:
        assert client.get("/health/ready").json()["status"] == "ready"
        monkeypatch.setattr(settings, "metrics_token", "")
        assert client.get("/metrics").status_code == 404
        monkeypatch.setattr(settings, "metrics_token", "tok")
        assert client.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 404
        metrics = client.get("/metrics", headers={"Authorization": "Bearer tok"})
        assert metrics.status_code == 200 and "professor_ai_users" in metrics.text

        login(client, "plain.teacher@admin-test.edu", "teacher")
        assert client.get("/api/admin/overview").status_code == 403
        monkeypatch.setattr(settings, "admin_emails", "plain.teacher@admin-test.edu")
        # On the list but signed in as a teacher: still no admin rights; the admin sign-in gives them.
        assert client.get("/api/admin/overview").status_code == 403
        login(client, "plain.teacher@admin-test.edu", "admin")
        overview = client.get("/api/admin/overview")
        assert overview.status_code == 200 and overview.json()["users"] >= 1
        assert client.get("/api/account").json()["is_admin"] is True


def test_privacy_page_uses_the_settings(monkeypatch) -> None:
    monkeypatch.setattr(settings, "company_name", "Kairoz <Labs>")
    monkeypatch.setattr(settings, "privacy_contact_email", "privacy@kairoz.in")
    with TestClient(app) as client:
        page = client.get("/privacy")
        assert page.status_code == 200
        assert "Kairoz &lt;Labs&gt;" in page.text and "privacy@kairoz.in" in page.text and "{{" not in page.text
