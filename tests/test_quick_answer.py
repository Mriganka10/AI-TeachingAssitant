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
    monkeypatch.setattr(settings, "quick_answer_verify", False)   # the check is tested below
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


def _scripted(monkeypatch, replies):
    """A fake OpenAI client that returns the replies in order and records each request."""
    sent = []

    class Client:
        class responses:
            @staticmethod
            def create(**kwargs):
                sent.append(kwargs)
                text, notes = replies[len(sent) - 1]
                return SimpleNamespace(status="completed", output_text=json.dumps(text), output=[
                    SimpleNamespace(content=[SimpleNamespace(annotations=notes)])])

    monkeypatch.setattr(settings, "llm_service_mode", "live")
    monkeypatch.setattr(settings, "openai_api_key", "sk-test")
    monkeypatch.setattr(settings, "quick_answer_verify", True)
    monkeypatch.setattr("app.agents.llm.create_openai_client", lambda **kwargs: Client())
    return sent


def _answer(text: str) -> dict:
    return {"title": "Growing an NBFC", "follow_ups": [], "files_used": [], "blocks": [
        {"kind": "paragraph", "text": text, "items": [], "latex": "", "rows": []}]}


def _note(url: str):
    return SimpleNamespace(type="url_citation", url=url, title=url)


def test_an_incomplete_answer_is_completed_and_a_wrong_fact_corrected_before_it_is_shown(monkeypatch) -> None:
    check = {"expected": [
        {"item": "Current position with figures", "covered": True, "gap": ""},
        {"item": "Competitor analysis", "covered": False, "gap": "No comparison with Bajaj Finance or Shriram Finance"},
        {"item": "Strategic plan with phases", "covered": True, "gap": ""},
        {"item": "Risks", "covered": False, "gap": "No credit-risk discussion"}],
        "wrong_facts": [{"claim": "AUM of 50,000 crore", "correction": "AUM of 1,19,000 crore (FY26)",
                         "source_url": "https://example.org/results"}]}
    sent = _scripted(monkeypatch, [
        (_answer("Mahindra Finance can grow rural lending. Its AUM is 50,000 crore."), [_note("https://a.example/1")]),
        (check, []),
        (_answer("Mahindra Finance can grow rural lending. Its AUM is 1,19,000 crore (FY26). Bajaj Finance and "
                 "Shriram Finance compete on speed and reach. Credit risk rises in a weak monsoon."),
         [_note("https://b.example/2")]),
    ])
    answer, _ = quick_answer.answer_question("How can Mahindra Finance grow its business in 3-5 years?",
                                             role="student", history=[], use_web_search=True)
    assert "1,19,000 crore" in answer["blocks"][0]["text"] and "Bajaj Finance" in answer["blocks"][0]["text"]
    assert answer["quality"] == {"coverage": 50, "expected": check["expected"], "wrong_facts": check["wrong_facts"],
                                 "revised": True}
    assert [s["url"] for s in answer["sources"]] == ["https://a.example/1", "https://b.example/2"]
    assert len(sent) == 3
    assert sent[1]["text"]["format"]["name"] == "answer_check" and sent[1]["tools"] == [{"type": "web_search"}]
    revision = json.loads(sent[2]["input"][0]["content"][0]["text"])
    assert revision["add_missing"] == ["No comparison with Bajaj Finance or Shriram Finance", "No credit-risk discussion"]
    assert revision["fix_facts"][0]["correct"] == "AUM of 1,19,000 crore (FY26)"


def test_a_complete_answer_goes_out_after_one_check(monkeypatch) -> None:
    check = {"expected": [{"item": "Definition", "covered": True, "gap": ""},
                          {"item": "Example", "covered": True, "gap": ""}], "wrong_facts": []}
    sent = _scripted(monkeypatch, [(_answer("The mean is the sum divided by the count, as in 2, 4, 6."), []), (check, [])])
    answer, _ = quick_answer.answer_question("What is the mean?", role="student", history=[], use_web_search=False)
    assert answer["quality"]["coverage"] == 100 and answer["quality"]["revised"] is False
    assert len(sent) == 2 and "tools" not in sent[1]


def test_a_failed_check_never_blocks_the_answer(monkeypatch) -> None:
    sent = _scripted(monkeypatch, [(_answer("The mean is the average."), []), ("not json at all", [])])
    answer, _ = quick_answer.answer_question("What is the mean?", role="student", history=[], use_web_search=False)
    assert answer["blocks"][0]["text"] == "The mean is the average." and "quality" not in answer
    assert len(sent) == 2


def test_the_check_stays_on_the_server(monkeypatch) -> None:
    check = {"expected": [{"item": "Definition", "covered": True, "gap": ""}], "wrong_facts": []}
    _scripted(monkeypatch, [(_answer("The mean is the sum divided by the count."), []), (check, [])])
    from app.agents import structured

    monkeypatch.setattr(structured, "is_mock", lambda: False)
    with TestClient(app) as client:
        login(client, unique("quick.quality"))
        thread = client.post("/api/answers", json={"question": "What is the mean?", "use_web_search": False}).json()
        shown = client.get(f"/api/answers/{thread['id']}").json()
    assert shown["turns"][0]["status"] == "done", shown
    assert "quality" not in shown["turns"][0] and "quality" not in shown["turns"][0]["answer"]
    from app.core.database import SessionLocal
    from app.core.models import AgentJob

    with SessionLocal() as db:
        stored = db.get(AgentJob, thread["id"]).result_payload["turns"][0]
    assert stored["quality"]["coverage"] == 100
