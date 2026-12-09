"""Teacher and Researcher sign-ins open separate workspaces for the same staff account."""

import uuid

from fastapi.testclient import TestClient

from app.main import app
from tests.test_student import login


def staff(portal: str) -> tuple[TestClient, str]:
    client = TestClient(app)
    email = f"ws-{uuid.uuid4().hex[:8]}@workspace-{uuid.uuid4().hex[:6]}.edu"
    assert login(client, email, portal).status_code == 200
    return client, email


def upload(client: TestClient, collection: str, name: str = "notes.txt"):
    return client.post(
        "/api/documents",
        data={"collection": collection},
        files={"file": (name, b"Some readable course text about markets and prices.", "text/plain")},
    )


def test_teaching_workspace_has_only_teaching_tools():
    client, _ = staff("teacher")
    assert client.get("/api/auth/me").json()["portal"] == "teacher"
    assert upload(client, "previous_notes").status_code == 200
    blocked = upload(client, "research_papers")
    assert blocked.status_code == 403 and "Research workspace" in blocked.json()["detail"]
    assert client.post("/api/agents/research", json={"manuscript_document_id": "x"}).status_code == 403
    assert client.get("/api/classes").status_code == 200
    assert client.get("/api/quizzes").status_code == 200
    assert {doc["collection"] for doc in client.get("/api/documents").json()} == {"previous_notes"}


def test_research_workspace_has_only_research_tools():
    client, _ = staff("researcher")
    assert client.get("/api/auth/me").json()["portal"] == "researcher"
    assert upload(client, "manuscripts", "paper.txt").status_code == 200
    assert upload(client, "books").status_code == 403
    assert client.post("/api/agents/teaching", json={"topic": "Supply and demand"}).status_code == 403
    assert client.get("/api/classes").status_code == 403
    assert client.get("/api/quizzes").status_code == 403
    assert client.post("/api/quizzes", json={"topic": "x"}).status_code == 403
    assert client.post("/api/agents/grading", data={"question": "q"}, files=[("files", ("a.txt", b"x", "text/plain"))]).status_code == 403


def test_switching_workspace_keeps_each_ones_work_apart():
    client, _ = staff("teacher")
    upload(client, "books")
    lesson = client.post("/api/agents/teaching", json={"topic": "Elasticity"}).json()
    assert [job["agent_type"] for job in client.get("/api/jobs").json()] == ["teaching"]

    switched = client.post("/api/auth/portal", json={"portal": "researcher"})
    assert switched.status_code == 200 and switched.json()["portal"] == "researcher"
    assert client.get("/api/auth/me").json()["portal"] == "researcher"
    assert client.get("/api/jobs").json() == []
    assert client.get("/api/documents").json() == []
    other = client.get(f"/api/jobs/{lesson['job_id']}")
    assert other.status_code == 403 and "Teaching workspace" in other.json()["detail"]

    client.post("/api/auth/portal", json={"portal": "teacher"})
    assert client.get(f"/api/jobs/{lesson['job_id']}").status_code == 200
    assert {doc["collection"] for doc in client.get("/api/documents").json()} == {"books"}


def test_students_cannot_switch_workspace():
    client = TestClient(app)
    assert login(client, f"st-{uuid.uuid4().hex[:8]}@gmail.com", "student").status_code == 200
    assert client.get("/api/auth/me").json()["portal"] == "student"
    assert client.post("/api/auth/portal", json={"portal": "teacher"}).status_code == 403


def test_signing_out_forgets_the_workspace():
    client, _ = staff("researcher")
    client.post("/api/auth/logout")
    assert client.get("/api/auth/me").status_code == 401
