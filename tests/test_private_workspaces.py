"""Every account sees only its own work, and is greeted by the name it gave."""

from __future__ import annotations

import io
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.auth import tenant_for_email, tenant_for_user
from app.core.config import settings
from app.core.database import SessionLocal
from app.core.models import AgentJob, Quiz, SourceDocument, User
from app.main import app
from tests.test_student import login

RUN = uuid.uuid4().hex[:8]


def upload_note(client, name: str, collection: str = "previous_notes") -> dict:
    files = {"file": (f"{name}.txt", io.BytesIO((f"Notes about {name}. " * 40).encode()), "text/plain")}
    response = client.post("/api/documents", files=files, data={"collection": collection})
    assert response.status_code == 200, response.text
    return response.json()


def ids(client, url: str) -> set[str]:
    """Ids in a list endpoint; an endpoint this kind of account cannot use counts as empty."""
    response = client.get(url)
    return {item["id"] for item in response.json()} if response.status_code == 200 else set()


def everything(client) -> dict:
    return {
        "documents": ids(client, "/api/documents"),
        "jobs": ids(client, "/api/jobs"),
        "quizzes": ids(client, "/api/quizzes"),
        "classes": ids(client, "/api/classes"),
    }


def test_two_teachers_at_the_same_college_see_only_their_own_work() -> None:
    with TestClient(app) as first, TestClient(app) as second:
        login(first, f"anita{RUN}@samecollege.edu", "teacher")
        login(second, f"bikash{RUN}@samecollege.edu", "teacher")
        note = upload_note(first, "anita")
        quiz = first.post("/api/quizzes", json={"source": "topic", "topic": "Cells", "count": 2}).json()
        classroom = first.post("/api/classes", json={"name": "Biology 9A"}).json()

        theirs = everything(second)
        assert note["id"] not in theirs["documents"]
        assert quiz["id"] not in theirs["quizzes"] and classroom["id"] not in theirs["classes"]
        assert second.delete(f"/api/documents/{note['id']}").status_code == 404  # nor delete it
        assert second.get(f"/api/quizzes/{quiz['id']}").status_code == 404

        mine = everything(first)
        assert note["id"] in mine["documents"] and quiz["id"] in mine["quizzes"]
        assert classroom["id"] in mine["classes"]
        assert first.get("/api/auth/me").json()["tenant_id"] != second.get("/api/auth/me").json()["tenant_id"]


def test_two_gmail_researchers_do_not_share_a_workspace() -> None:
    with TestClient(app) as first, TestClient(app) as second:
        login(first, f"researcher.one{RUN}@gmail.com", "researcher")
        login(second, f"researcher.two{RUN}@gmail.com", "researcher")
        paper = upload_note(first, "manuscript", "research_papers")
        assert paper["id"] not in everything(second)["documents"]


def test_content_from_the_old_shared_workspace_moves_with_its_owner() -> None:
    owner, colleague = f"owner{RUN}@oldshared.edu", f"colleague{RUN}@oldshared.edu"
    shared = tenant_for_email(owner)
    with SessionLocal() as db:
        db.add_all([
            User(email=owner, role="professor", tenant_id=shared),
            User(email=colleague, role="professor", tenant_id=shared),
        ])
        mine = AgentJob(tenant_id=shared, created_by=owner, agent_type="teaching", request_payload={"topic": "Mine"})
        theirs = AgentJob(tenant_id=shared, created_by=colleague, agent_type="teaching", request_payload={"topic": "Theirs"})
        note = SourceDocument(tenant_id=shared, uploaded_by=colleague, collection="previous_notes",
                              filename="theirs.txt", content_type="text/plain", size_bytes=1,
                              storage_uri="local://x", status="ready", checksum_sha256="0" * 64)
        db.add_all([mine, theirs, note])
        db.commit()
        mine_id, theirs_id, note_id = mine.id, theirs.id, note.id
    with TestClient(app) as client:
        login(client, owner, "teacher")
        listing = everything(client)
        assert mine_id in listing["jobs"]  # moved with its owner
        assert theirs_id not in listing["jobs"] and note_id not in listing["documents"]
    with SessionLocal() as db:
        assert db.get(AgentJob, mine_id).tenant_id == tenant_for_user(owner, "professor")
        assert db.get(AgentJob, theirs_id).tenant_id == shared  # the colleague's stays until they sign in
    with TestClient(app) as client:
        login(client, colleague, "teacher")
        assert theirs_id in everything(client)["jobs"] and note_id in everything(client)["documents"]


def test_institution_mode_keeps_the_old_shared_workspace(monkeypatch) -> None:
    monkeypatch.setattr(settings, "staff_workspace", "institution")
    assert tenant_for_user("a@school.in", "professor") == tenant_for_user("b@school.in", "professor")
    assert tenant_for_user("a@school.in", "student") != tenant_for_user("b@school.in", "student")
    monkeypatch.setattr(settings, "staff_workspace", "personal")
    assert tenant_for_user("a@school.in", "professor") != tenant_for_user("b@school.in", "professor")


def test_account_data_is_never_cached_by_the_browser() -> None:
    with TestClient(app) as client:
        login(client, f"cache{RUN}@college.edu", "teacher")
        response = client.get("/api/auth/me")
        assert response.headers["cache-control"] == "no-store"
        assert "Cookie" in response.headers.get("vary", "")


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------


def test_name_is_asked_once_then_used(monkeypatch) -> None:
    email = f"sameer{RUN}@kairoz.example"
    with TestClient(app) as client:
        login(client, email, "teacher")
        me = client.get("/api/auth/me").json()
        assert me["needs_name"] is True and me["name"] == ""
        for bad in ["", "1234", "sameer@x.com", "<b>Sam</b>", "a"]:
            assert client.post("/api/account/name", json={"name": bad}).status_code == 422, bad
        saved = client.post("/api/account/name", json={"name": "  Prof.  Sameer   Sharma "}).json()
        assert saved == {"name": "Sameer Sharma", "needs_name": False}
        me = client.get("/api/auth/me").json()
        assert me["name"] == "Sameer Sharma" and me["needs_name"] is False
        assert client.get("/api/account").json()["name"] == "Sameer Sharma"
        assert client.post("/api/account/name", json={"name": "সমীর শর্মা"}).json()["name"] == "সমীর শর্মা"
        assert client.post("/api/account/name", json={"name": "Dr. Ananya O'Brien-Roy"}).json()["name"] == "Ananya O'Brien-Roy"
    with SessionLocal() as db:
        assert db.scalar(select(User).where(User.email == email)).full_name == "Ananya O'Brien-Roy"


def test_a_students_name_is_used_for_classes_and_quizzes() -> None:
    with TestClient(app) as teacher:
        login(teacher, f"classteacher{RUN}@school.in", "teacher")
        classroom = teacher.post("/api/classes", json={"name": "Physics 11A"}).json()
        code = teacher.get(f"/api/classes/{classroom['id']}").json()["join_code"]
        quiz = teacher.post("/api/quizzes", json={"source": "topic", "topic": "Force", "count": 1}).json()
        teacher.post(f"/api/quizzes/{quiz['id']}/open")
        with TestClient(app) as student:
            login(student, f"riya{RUN}@gmail.com", "student")
            assert student.get("/api/auth/me").json()["needs_name"] is True
            student.post("/api/account/name", json={"name": "Riya Das"})
            student.post("/api/classes/join", json={"code": code})
            members = teacher.get(f"/api/classes/{classroom['id']}").json()["member_list"]
            assert [m["name"] for m in members] == ["Riya Das"]
            assert student.get(f"/api/play/{quiz['code']}").json()["signed_in_name"] == "Riya Das"


def test_the_page_asks_for_the_name_and_clears_the_last_account() -> None:
    from pathlib import Path

    page = Path("app/static/index.html").read_text(encoding="utf-8")
    script = Path("app/static/app.js").read_text(encoding="utf-8")
    # The name is now asked with the other sign-up details (tests/test_profiles_and_admin.py).
    assert 'id="name-dialog"' in page and 'id="account-profile-form"' in page and 'id="student-welcome"' in page
    assert "function askForProfile" in script and "/api/account/profile" in script
    assert "function forgetOtherAccount" in script and "location.reload()" in script
    assert "Private to your institution" not in script and "Private to your institution" not in page
    assert Quiz  # imported for the listing helper
