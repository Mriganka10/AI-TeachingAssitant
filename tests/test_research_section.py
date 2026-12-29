import pytest

"""The student and researcher sidebars, the knowledge base, and what each account may open."""

import json
import re
import uuid
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.agents import quick_answer
from app.core.config import Settings, settings
from app.main import app


@pytest.fixture(autouse=True)
def _earlier_engine(monkeypatch):
    """These tests cover the earlier engine, which still runs the projects that started on it."""
    from app.core.config import settings as _settings

    monkeypatch.setattr(_settings, "deep_research_engine", "legacy")



def login(client: TestClient, email: str, portal: str = "student") -> None:
    code = client.post("/api/auth/request-otp", json={"email": email, "portal": portal}).json()["dev_otp"]
    assert client.post("/api/auth/verify", json={"email": email, "otp": code, "portal": portal}).status_code == 200


def unique(name: str, domain: str = "gmail.com") -> str:
    return f"{name}.{uuid.uuid4().hex[:8]}@{domain}"


def nav(page: str, role: str) -> list[str]:
    block = page.split(f'<nav class="{role}"')[1].split("</nav>")[0]
    items = []
    for button in re.findall(r"<button[^>]*>.*?</button>", block, re.DOTALL):
        go = re.search(r'data-go="([^"]+)"', button)
        label = re.sub(r"[^\w ]", "", re.sub(r"<[^>]+>", "", button)).strip()  # the button's visible text
        items.append(go.group(1) if go else f"disabled:{label}")
    return items


def test_the_sidebars_match_the_brief() -> None:
    with TestClient(app) as client:
        page = client.get("/").text
    assert nav(page, "student-only") == ["start", "classes", "deep", "quick", "knowledge",
                                         "disabled:Explain a picture", "disabled:My videos", "maths", "models", "account"]
    assert nav(page, "research-only") == ["home", "reviews", "materials", "deep", "quick", "account", "admin"]
    teacher = nav(page, "teacher-only")
    assert teacher[:3] == ["home", "quick", "lessons"] and "models" in teacher and "deep" not in teacher
    student_nav = page.split('<nav class="student-only"')[1].split("</nav>")[0]
    assert "study pack" not in student_nav.lower() and "Full package" not in student_nav
    assert "premium" not in page.lower()  # nothing about why the picture tools are off


def test_new_switches_default_off_for_students() -> None:
    assert Settings.model_fields["student_picture_tools_enabled"].default is False
    assert Settings.model_fields["student_lessons_enabled"].default is False


def test_students_cannot_use_the_picture_tools_while_they_are_off(monkeypatch) -> None:
    monkeypatch.setattr(settings, "student_picture_tools_enabled", False)
    monkeypatch.setattr(settings, "student_lessons_enabled", False)
    with TestClient(app) as client:
        login(client, unique("pic.student"))
        assert client.post("/api/pictures/search", json={"topic": "the human heart"}).status_code == 403
        refused = client.post("/api/agents/image-explainer", data={"picture_id": "x" * 12, "prompt": "Explain"})
        assert refused.status_code == 403 and "not available" in refused.json()["detail"]
        assert client.post("/api/agents/teaching", json={"topic": "Elasticity"}).status_code in (403, 503)


def test_researchers_have_no_3d_models_but_teachers_do() -> None:
    with TestClient(app) as client:
        login(client, unique("models.prof", "college.edu"), "teacher")
        assert client.get("/api/models/capabilities").status_code == 200
        client.post("/api/auth/portal", json={"portal": "researcher"})
        assert client.get("/api/models/capabilities").status_code == 403
        assert client.get("/api/models").status_code == 403


def test_a_student_keeps_a_private_knowledge_base() -> None:
    with TestClient(app) as client:
        login(client, unique("kb.student"))
        upload = client.post("/api/documents", data={"collection": "knowledge_base"},
                             files={"file": ("survey.csv", b"group,answer\nNRI,fees are high\n", "text/csv")})
        assert upload.status_code == 200, upload.text
        file_id = upload.json()["id"]
        assert [f["id"] for f in client.get("/api/documents").json()] == [file_id]
        client.post("/api/auth/logout")
        login(client, unique("kb.other"))
        assert client.get("/api/documents").json() == []
        assert client.delete(f"/api/documents/{file_id}").status_code == 404
        client.post("/api/auth/logout")


def test_quick_search_uses_the_persons_own_files(monkeypatch) -> None:
    sent: dict = {}
    body = {"title": "Fees", "follow_ups": [], "files_used": ["survey.csv"], "blocks": [
        {"kind": "paragraph", "text": "Your survey says fees are the main complaint.", "items": [], "latex": "", "rows": []}]}
    response = SimpleNamespace(status="completed", output_text=json.dumps(body), output=[])

    class Client:
        class responses:
            @staticmethod
            def create(**kwargs):
                sent.update(kwargs)
                return response

    monkeypatch.setattr(settings, "llm_service_mode", "live")
    monkeypatch.setattr(settings, "openai_api_key", "sk-test")
    monkeypatch.setattr(settings, "quick_answer_verify", False)   # the check is tested in test_quick_answer.py
    monkeypatch.setattr("app.agents.llm.create_openai_client", lambda **kwargs: Client())
    answer, _ = quick_answer.answer_question("What do NRIs complain about?", history=[], role="student",
                                             use_web_search=False,
                                             files=[{"name": "survey.csv", "text": "NRI,fees are high"}])
    task = json.loads(sent["input"][0]["content"][0]["text"])
    assert task["your_files"][0]["name"] == "survey.csv"
    assert answer["sources"] == [{"title": "Your file: survey.csv", "url": ""}]
