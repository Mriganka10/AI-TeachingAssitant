"""Deep Research on the research framework 1.0, through the API, with the scripted stand-in for
Claude and the web (app/agents/research_framework/simulate.py). The framework's own workflow is
tested in test_research_framework.py; the live services in test_research_framework_services.py."""

import io
import json
import uuid
from pathlib import Path

import pytest
from docx import Document
from fastapi.testclient import TestClient

from app.agents.research_framework import app_engine
from app.core.config import settings
from app.main import app


@pytest.fixture(autouse=True)
def _questions_and_brief(monkeypatch):
    # These tests cover the flow with questions and a brief (DEEP_RESEARCH_DIRECT=false); the one-step
    # flow is tested in test_research_framework_direct.py.
    monkeypatch.setattr(settings, "deep_research_direct", False)


EXAMPLES = json.loads(Path("app/agents/deep_research/examples.json").read_text(encoding="utf-8"))["projects"]


def login(client: TestClient, email: str, portal: str = "student") -> None:
    code = client.post("/api/auth/request-otp", json={"email": email, "portal": portal}).json()["dev_otp"]
    assert client.post("/api/auth/verify", json={"email": email, "otp": code, "portal": portal}).status_code == 200


def unique(name: str, domain: str = "gmail.com") -> str:
    return f"{name}.{uuid.uuid4().hex[:8]}@{domain}"


def project_from(example: dict) -> dict:
    return {"problem_statement": example["problem_statement"], "expected_outcome": example["expected_outcome"],
            "organisation": example["organisation"], "sector": example["sector"], "level": "MBA",
            "institute": "Example Institute", "team_name": f"Group {example['group']}"}


def to_review(client: TestClient, example: dict) -> dict:
    pid = client.post("/api/deep-research", json=project_from(example)).json()["id"]
    project = client.get(f"/api/deep-research/{pid}").json()
    assert project["engine_version"] == "framework" and project["stage"] == "questions", project["error"]
    assert [q["id"] for q in project["plan"]["questions"]] == ["Q1", "Q2", "Q3", "Q4", "Q5"]
    answers = [{"id": "Q1", "answer": "", "skipped": True},
               {"id": "Q4", "answer": "Allowed with a statement; standard layout; APA 7"}]
    # The yes or no part of Q4 comes from a button, never from a model reading the text.
    assert client.post(f"/api/deep-research/{pid}/answers", json={"answers": answers}).status_code == 422
    client.post(f"/api/deep-research/{pid}/answers", json={"answers": answers, "ai_allowed": True})
    project = client.get(f"/api/deep-research/{pid}").json()
    assert project["stage"] == "brief" and project["plan"]["main_question"] and project["plan"]["must_have"]
    client.post(f"/api/deep-research/{pid}/brief/confirm")
    return client.get(f"/api/deep-research/{pid}").json()


def test_a_student_goes_from_questions_to_a_final_report_on_the_framework() -> None:
    with TestClient(app) as client:
        login(client, unique("fw.student"))
        project = to_review(client, EXAMPLES[4])   # Mahindra Finance
        pid = project["id"]
        assert project["stage"] == "review", project["error"]
        assert "## 1. Executive summary" not in project["report_html"] and "<h2>1. Executive summary</h2>" in project["report_html"]
        assert "[E" not in project["report_html"]           # references become (Author, year)
        assert {o["id"] for o in project["outcome_scores"]} == {"O1", "O2"}
        assert all(o["percent"] >= 90 for o in project["outcome_scores"])
        assert {a["id"] for a in project["review"]["answers"]} >= {"A1", "A3", "A4", "A8", "A17", "A18"}
        usage = project["usage"]["total"]
        assert 0 < usage["tokens"] < settings.deep_research_token_budget
        assert set(project["usage"]["agents"]) >= {"planner", "researcher", "analyst", "writer", "reviewer"}
        assert usage["searches"] >= 10 and usage["cost_usd"] > 0
        assert project["suggestions"] and project["key_sources"]

        # A wording change happens at once and shows before and after; keep makes version 2.
        client.post(f"/api/deep-research/{pid}/changes", json={"request": "Make the context shorter"})
        project = client.get(f"/api/deep-research/{pid}").json()
        assert project["pending_change"]["status"] == "proposed", project["error"]
        client.post(f"/api/deep-research/{pid}/changes/keep")
        project = client.get(f"/api/deep-research/{pid}").json()
        assert project["current_version"] == 2 and project["change_log"][-1]["status"] == "kept"

        # Another change waits for confirmation; undo leaves the report as it was.
        client.post(f"/api/deep-research/{pid}/changes", json={"request": "Give more space to competitors"})
        project = client.get(f"/api/deep-research/{pid}").json()
        assert project["pending_change"]["status"] == "awaiting_confirm"
        client.post(f"/api/deep-research/{pid}/changes/confirm")
        assert client.get(f"/api/deep-research/{pid}").json()["pending_change"]["status"] == "proposed"
        client.post(f"/api/deep-research/{pid}/changes/undo")
        project = client.get(f"/api/deep-research/{pid}").json()
        assert project["current_version"] == 2 and project["pending_change"] is None

        # Final: B3 must be yes; Word and PDF come from the framework's rendering.
        assert client.post(f"/api/deep-research/{pid}/finalise").status_code == 422
        client.post(f"/api/deep-research/{pid}/set-b", json={"answers": {"B3": "Yes, I opened all five"}})
        assert client.post(f"/api/deep-research/{pid}/finalise").status_code == 200
        project = client.get(f"/api/deep-research/{pid}").json()
        assert project["stage"] == "final", project["error"]
        assert {a["type"] for a in project["artifacts"]} == {"docx", "pdf"}
        docx = next(a for a in project["artifacts"] if a["type"] == "docx")
        text = "\n".join(p.text for p in Document(io.BytesIO(client.get(f"/api/artifacts/{docx['id']}").content)).paragraphs)
        assert "Executive summary" in text and "References and AI use statement" in text and "[E" not in text


def test_no_ai_permission_stops_the_project() -> None:
    with TestClient(app) as client:
        login(client, unique("fw.stop"))
        pid = client.post("/api/deep-research", json=project_from(EXAMPLES[18])).json()["id"]
        client.post(f"/api/deep-research/{pid}/answers", json={"answers": [{"id": "Q4", "answer": "Not allowed"}],
                                                               "ai_allowed": False})
        project = client.get(f"/api/deep-research/{pid}").json()
        assert project["stage"] == "stopped"


def test_a_held_report_is_released_by_an_admin_except_never_waived_checks(monkeypatch) -> None:
    from app.agents.research_framework import simulate

    original = simulate.SimModel.reviewer

    def failing_review(self, user):
        out = original(self, user)
        for answer in out["answers"]:
            if answer["id"] == "A12":
                answer.update(answer="no", proof="", problem="Fits any bank", fields=["context"], fix_step="")
        return out

    monkeypatch.setattr(simulate.SimModel, "reviewer", failing_review)
    with TestClient(app) as client:
        login(client, unique("fw.held"))
        project = to_review(client, EXAMPLES[4])
        pid = project["id"]
        assert project["stage"] == "held" and project["report_html"] == ""
        monkeypatch.setattr(settings, "admin_emails", "")
        from app.api import account

        monkeypatch.setattr(account, "is_admin", lambda user: True)
        held = client.get("/api/deep-research/admin/held").json()
        item = next(h for h in held if h["id"] == pid)
        assert [f["id"] for f in item["failing"]] == ["A12"] and item["failing"][0]["can_waive"]
        assert client.post(f"/api/deep-research/admin/{pid}/release").status_code == 200
        project = client.get(f"/api/deep-research/{pid}").json()
        assert project["stage"] == "review" and project["report_html"]


def test_projects_started_on_the_earlier_engine_keep_it(monkeypatch) -> None:
    monkeypatch.setattr(settings, "deep_research_engine", "legacy")
    assert app_engine.new_engine() == "legacy"
    with TestClient(app) as client:
        login(client, unique("fw.legacy"))
        project = client.post("/api/deep-research", json=project_from(EXAMPLES[4])).json()
        assert "engine_version" not in project
