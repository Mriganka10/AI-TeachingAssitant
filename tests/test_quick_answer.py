"""Quick Response: direct answers to questions, with follow-ups, for teachers and students."""

import json
import uuid
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.agents import quick_answer
from app.core.config import settings
from app.main import app


def login(client: TestClient, email: str, portal: str = "student") -> None:
    code = client.post("/api/auth/request-otp", json={"email": email, "portal": portal}).json()["dev_otp"]
    assert client.post("/api/auth/verify", json={"email": email, "otp": code, "portal": portal}).status_code == 200


def unique(name: str) -> str:
    return f"{name}.{uuid.uuid4().hex[:8]}@gmail.com"


def test_a_student_asks_and_follows_up() -> None:
    with TestClient(app) as client:
        login(client, unique("quick.student"))
        started = client.post("/api/answers", json={"question": "What is the time value of money?"})
        assert started.status_code == 200, started.text
        thread = client.get(f"/api/answers/{started.json()['id']}").json()
        assert thread["status"] == "completed"
        first = thread["turns"][0]
        assert first["status"] == "done" and first["text"]
        kinds = [block["kind"] for block in first["answer"]["blocks"]]
        assert "paragraph" in kinds and "formula" in kinds
        formula = next(block for block in first["answer"]["blocks"] if block["kind"] == "formula")
        assert formula["mathml"].startswith("<math")
        assert len(first["answer"]["follow_ups"]) == 3

        more = client.post(f"/api/answers/{thread['id']}/ask", json={"question": "Give me an example"})
        assert more.status_code == 200
        thread = client.get(f"/api/answers/{thread['id']}").json()
        assert [turn["status"] for turn in thread["turns"]] == ["done", "done"]
        listed = client.get("/api/answers").json()
        assert listed[0]["id"] == thread["id"] and listed[0]["questions"] == 2

        # Private to the person who asked.
        client.post("/api/auth/logout")
        login(client, unique("other.student"))
        assert client.get(f"/api/answers/{thread['id']}").status_code == 404
        assert client.get("/api/answers").json() == []


def test_teachers_and_researchers_can_ask() -> None:
    with TestClient(app) as client:
        login(client, f"quick.{uuid.uuid4().hex[:6]}@college.edu", "teacher")
        started = client.post("/api/answers", json={"question": "How do I explain opportunity cost?"})
        assert started.status_code == 200
        thread_id = started.json()["id"]
        assert client.delete(f"/api/answers/{thread_id}").status_code == 200
        assert client.get(f"/api/answers/{thread_id}").status_code == 404
        # Researchers have Quick Search too, as their own conversations.
        client.post("/api/auth/portal", json={"portal": "researcher"})
        assert client.post("/api/answers", json={"question": "What is a panel regression?"}).status_code == 200


def test_a_failed_answer_keeps_the_thread_and_can_be_retried(monkeypatch) -> None:
    calls = {"n": 0}
    real = quick_answer.answer_question

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise quick_answer.QuickAnswerError("The answer could not be made just now. Please try again.")
        return real(*args, **kwargs)

    monkeypatch.setattr(quick_answer, "answer_question", flaky)
    with TestClient(app) as client:
        login(client, unique("retry.student"))
        thread = client.post("/api/answers", json={"question": "What is inflation?"}).json()
        thread = client.get(f"/api/answers/{thread['id']}").json()
        assert thread["turns"][0]["status"] == "failed" and "try again" in thread["turns"][0]["error"]
        assert client.post(f"/api/answers/{thread['id']}/retry").status_code == 200
        thread = client.get(f"/api/answers/{thread['id']}").json()
        assert thread["turns"][0]["status"] == "done"
        assert client.post(f"/api/answers/{thread['id']}/retry").status_code == 409


def test_quick_answers_can_be_switched_off(monkeypatch) -> None:
    with TestClient(app) as client:
        login(client, unique("off.student"))
        monkeypatch.setattr(settings, "quick_answer_enabled", False)
        assert client.post("/api/answers", json={"question": "What is GDP?"}).status_code == 503


def test_chatbot_habits_are_removed() -> None:
    cleaned = quick_answer._clean_answer({
        "title": "Opportunity cost",
        "blocks": [
            {"kind": "paragraph", "text": "Great question! As an AI, I think opportunity cost is the value of the "
                                          "next best choice — the one you give up.", "items": [], "latex": "", "rows": []},
            {"kind": "bullets", "text": "", "items": ["Time 🙂", ""], "latex": "", "rows": []},
            {"kind": "table", "text": "", "items": [], "latex": "", "rows": [["Only a header"]]},
            {"kind": "paragraph", "text": "It shapes every budget. I hope this helps!", "items": [], "latex": "", "rows": []},
        ],
        "follow_ups": ["Can you give an example?"],
    })
    first = cleaned["blocks"][0]["text"]
    assert first.startswith("I think opportunity cost") and "—" not in first and "As an AI" not in first
    assert cleaned["blocks"][1]["items"] == ["Time"]
    assert [block["kind"] for block in cleaned["blocks"]] == ["paragraph", "bullets", "paragraph"]
    assert cleaned["blocks"][-1]["text"] == "It shapes every budget."


def test_sources_are_only_the_pages_the_search_cited(monkeypatch) -> None:
    sent: dict = {}
    body = {"title": "Axis Bank NRI banking", "follow_ups": ["What about fees?"], "blocks": [
        {"kind": "paragraph", "text": "Axis Bank can grow by serving the full life of a global Indian.",
         "items": [], "latex": "", "rows": []}]}
    note = SimpleNamespace(type="url_citation", url="https://example.org/nri?utm_source=x", title="NRI report")
    response = SimpleNamespace(status="completed", output_text=json.dumps(body), output=[
        SimpleNamespace(content=[SimpleNamespace(annotations=[note, note])])])

    class Client:
        class responses:
            @staticmethod
            def create(**kwargs):
                sent.update(kwargs)
                return response

    monkeypatch.setattr(settings, "llm_service_mode", "live")
    monkeypatch.setattr(settings, "openai_api_key", "sk-test")
    monkeypatch.setattr("app.agents.llm.create_openai_client", lambda **kwargs: Client())
    answer, _ = quick_answer.answer_question(
        "How can Axis Bank grow NRI banking?", role="student", use_web_search=True,
        history=[{"question": "What is NRI banking?", "answer_text": "Banking for Indians abroad."}],
    )
    assert answer["sources"] == [{"title": "NRI report", "url": "https://example.org/nri"}]
    assert sent["tools"] == [{"type": "web_search"}]
    task = json.loads(sent["input"][0]["content"][0]["text"])
    assert task["asked_by"] == "student" and task["earlier_conversation"][0]["question"] == "What is NRI banking?"

    sent.clear()
    answer, _ = quick_answer.answer_question("What is NRI banking?", role="teacher", history=[], use_web_search=False)
    assert answer["sources"] == [] and "tools" not in sent


def test_the_page_offers_both_options() -> None:
    with TestClient(app) as client:
        page = client.get("/").text
        script = client.get("/static/app.js").text
    assert 'data-page="quick"' in page and "Full package" in page and "Quick answer" in page
    assert "/api/answers" in script and '"deep", "quick", "knowledge"' in script
