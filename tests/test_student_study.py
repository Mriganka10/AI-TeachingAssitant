"""Students ask about any topic and get a study pack: guide (DOCX, PDF), slides and video."""

import io
import uuid

from docx import Document
from fastapi.testclient import TestClient

from app.agents import prompts
from app.api import routes
from app.artifacts.generator import REFERENCE_NOTE
from app.artifacts.learner_labels import LEARNER_LABELS
from app.core.config import settings
from app.main import app

QUESTION = ("How can Axis Bank grow its NRI banking and design the next generation of products "
            "and services for global Indians?")


def login(client: TestClient, email: str, portal: str = "student") -> None:
    code = client.post("/api/auth/request-otp", json={"email": email, "portal": portal}).json()["dev_otp"]
    assert client.post("/api/auth/verify", json={"email": email, "otp": code, "portal": portal}).status_code == 200


def guide_text(client: TestClient, job: dict) -> str:
    docx = next(item for item in job["artifacts"] if item["type"] == "docx")
    document = Document(io.BytesIO(client.get(f"/api/artifacts/{docx['id']}").content))
    parts = [paragraph.text for paragraph in document.paragraphs]
    parts += [cell.text for table in document.tables for row in table.rows for cell in row.cells]
    parts += [paragraph.text for section in document.sections for paragraph in section.header.paragraphs]
    return "\n".join(parts)


def test_a_student_gets_a_study_pack_written_for_them(monkeypatch) -> None:
    systems: list[str] = []
    real_generate = routes.llm.generate

    def spy(**kwargs):
        systems.append(kwargs["system"])
        return real_generate(**kwargs)

    monkeypatch.setattr(routes.llm, "generate", spy)
    with TestClient(app) as client:
        login(client, f"mba.{uuid.uuid4().hex[:8]}@gmail.com")
        queued = client.post("/api/agents/teaching", json={
            "topic": QUESTION, "course": "MBA Marketing", "audience": "First-year MBA student",
            "use_web_search": False, "collections": ["previous_notes"],
        })
        assert queued.status_code == 200, queued.text
        job = client.get(f"/api/jobs/{queued.json()['job_id']}").json()
        assert job["status"] == "completed"
        assert {item["type"] for item in job["artifacts"]} >= {"docx", "pdf", "pptx"}
        assert job["request"]["learner"] is True and job["request"]["collections"] == []
        assert job["result"]["for_learner"] is True
        assert systems and prompts.LEARNER_ADDENDUM in systems[-1]

        text = guide_text(client, job)
        assert "Study guide" in text and "STUDY GUIDE - ANSWERS INCLUDED" in text
        assert "Teacher's copy" not in text and "Teacher's guide" not in text
        assert "TEACHER'S GUIDE" not in text

        # It is listed as theirs, and no other student can open it.
        assert [item["id"] for item in client.get("/api/jobs").json()] == [job["job_id"]]
        client.post("/api/auth/logout")
        login(client, f"other.{uuid.uuid4().hex[:8]}@gmail.com")
        assert client.get(f"/api/jobs/{job['job_id']}").status_code == 404
        assert client.get("/api/jobs").json() == []


def test_teachers_still_get_the_teachers_guide_and_cannot_set_the_learner_flag() -> None:
    with TestClient(app) as client:
        login(client, "lecturer.study@college.edu", "teacher")
        queued = client.post("/api/agents/teaching", json={
            "topic": "Customer lifetime value", "use_web_search": False, "learner": True,
        })
        assert queued.status_code == 200, queued.text
        job = client.get(f"/api/jobs/{queued.json()['job_id']}").json()
        assert job["request"]["learner"] is False and not job["result"].get("for_learner")
        text = guide_text(client, job)
        assert "Teacher's copy" in text and "Study guide" not in text

        # The Research workspace still has no lesson tool.
        client.post("/api/auth/portal", json={"portal": "researcher"})
        assert client.post("/api/agents/teaching", json={"topic": "Elasticity"}).status_code == 403


def test_study_packs_and_their_videos_can_be_switched_off(monkeypatch) -> None:
    with TestClient(app) as client:
        login(client, "switch.student@gmail.com")
        monkeypatch.setattr(settings, "student_video_enabled", False)
        refused = client.post("/api/agents/teaching", json={
            "topic": "Elasticity", "generate_video": True, "video_min_minutes": 2, "video_max_minutes": 4,
        })
        assert refused.status_code == 503
        monkeypatch.setattr(settings, "student_lessons_enabled", False)
        assert client.post("/api/agents/teaching", json={"topic": "Elasticity"}).status_code == 503


def test_every_learner_label_replaces_a_real_label() -> None:
    from pathlib import Path

    sources = "".join(Path(path).read_text(encoding="utf-8") for path in (
        "app/artifacts/generator.py", "app/artifacts/guide_html.py", "app/artifacts/slides.py"))
    assert REFERENCE_NOTE in LEARNER_LABELS
    missing = [key for key in LEARNER_LABELS if key != REFERENCE_NOTE and f'"{key}' not in sources]
    assert not missing, missing


def test_study_packs_are_off_the_student_pages() -> None:
    with TestClient(app) as client:
        script = client.get("/static/app.js").text
    # Study packs stay in the code (STUDENT_LESSONS_ENABLED) but are no longer on the student pages.
    assert "Create my study pack" in script
    assert '"create"' not in script.split("const STUDENT_PAGES = ")[1].split("\n")[0]
