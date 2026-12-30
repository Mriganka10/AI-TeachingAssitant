"""Deep Search in one step (DEEP_RESEARCH_DIRECT, the default): the problem statement goes straight to a
report with its Word and PDF files: no expected outcome, no questions, no brief to confirm, no word
limit. Also the daily allowance of Deep Search tokens per user. Uses the scripted stand-in for Claude
and the web (app/agents/research_framework/simulate.py)."""

import uuid
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from app.agents.research_framework import allowance, app_engine
from app.agents.research_framework.simulate import SimModel
from app.core.config import settings
from app.main import app

MAHINDRA = {"problem_statement": "How may a legacy NBFC strategize to grow its business in the next 3-5 years",
            "organisation": "Mahindra Finance", "sector": "PFSI", "level": "MBA"}


def login(client: TestClient, email: str, portal: str = "student") -> None:
    code = client.post("/api/auth/request-otp", json={"email": email, "portal": portal}).json()["dev_otp"]
    assert client.post("/api/auth/verify", json={"email": email, "otp": code, "portal": portal}).status_code == 200


def unique(name: str) -> str:
    return f"{name}.{uuid.uuid4().hex[:8]}@gmail.com"


def test_the_problem_statement_alone_gives_a_report_with_word_and_pdf() -> None:
    with TestClient(app) as client:
        login(client, unique("direct.student"))
        start = client.post("/api/deep-research", json=MAHINDRA)
        assert start.status_code == 200, start.text
        project = client.get(f"/api/deep-research/{start.json()['id']}").json()
        assert project["direct"] is True and project["stage"] == "review", project["error"]
        assert not project["plan"].get("questions")                       # nothing was asked
        assert "<h2>1. Executive summary</h2>" in project["report_html"]
        assert "Draft. Not released." not in project["report_html"]   # the report is the result
        assert {a["type"] for a in project["artifacts"]} == {"docx", "pdf"}   # files come with the report
        assert {o["id"] for o in project["outcome_scores"]} == {"O1", "O2"}  # outcomes set by the planner
        assert "Competitor analysis" in project["outcome_scores"][0]["text"]
        assert project["suggestions"] == []                               # no extra tokens on suggestions
        assert project["usage"]["total"]["tokens"] < settings.deep_research_token_budget
        agents = project["usage"]["agents"]
        assert agents["planner"]["calls"] == 1                            # one planning call, not two
        steps = [s["step"] for s in project["progress"]]
        assert steps[-1] == "Making the Word and PDF files"


def test_no_word_limit_reaches_the_writer() -> None:
    seen = {}
    original = SimModel.writer

    def writer(self, user):
        seen["limit"] = next((line for line in user.splitlines() if line.startswith("Word limit:")), "")
        return original(self, user)

    SimModel.writer = writer
    try:
        with TestClient(app) as client:
            login(client, unique("direct.limit"))
            client.post("/api/deep-research", json=MAHINDRA)
    finally:
        SimModel.writer = original
    assert seen["limit"].startswith("Word limit: No word limit")


def test_an_unclear_problem_is_researched_on_its_most_reasonable_reading() -> None:
    with TestClient(app) as client:
        login(client, unique("direct.unclear"))
        pid = client.post("/api/deep-research", json={**MAHINDRA, "problem_statement": "Grow the business"}).json()["id"]
        project = client.get(f"/api/deep-research/{pid}").json()
        assert project["stage"] == "review" and project["report_html"]
        assert project["usage"]["agents"]["planner"]["calls"] == 2      # asked once more, then went ahead


def test_a_statement_with_nothing_to_research_asks_to_fix_it_then_runs() -> None:
    with TestClient(app) as client:
        login(client, unique("direct.empty"))
        pid = client.post("/api/deep-research", json={**MAHINDRA, "problem_statement": "1234 5678 9012 3456 ????"}).json()["id"]
        project = client.get(f"/api/deep-research/{pid}").json()
        assert project["stage"] == "needs_input" and project["plan"]["input_issues"]
        fixed = client.post(f"/api/deep-research/{pid}/inputs", json={**MAHINDRA, "file_ids": []})
        assert fixed.status_code == 200, fixed.text
        assert client.get(f"/api/deep-research/{pid}").json()["stage"] == "review"


def test_a_kept_change_gets_new_word_and_pdf_files() -> None:
    with TestClient(app) as client:
        login(client, unique("direct.change"))
        pid = client.post("/api/deep-research", json=MAHINDRA).json()["id"]
        before = {a["id"] for a in client.get(f"/api/deep-research/{pid}").json()["artifacts"]}
        client.post(f"/api/deep-research/{pid}/changes", json={"request": "Shorten the context part."})
        project = client.get(f"/api/deep-research/{pid}").json()
        if project["pending_change"]["status"] == "awaiting_confirm":
            client.post(f"/api/deep-research/{pid}/changes/confirm")
        assert client.get(f"/api/deep-research/{pid}").json()["pending_change"]["status"] == "proposed"
        client.post(f"/api/deep-research/{pid}/changes/keep")
        project = client.get(f"/api/deep-research/{pid}").json()
        assert project["current_version"] == 2 and project["stage"] == "review"
        after = {a["id"] for a in project["artifacts"]}
        assert len(after) == 2 and not after & before


def test_the_legacy_form_still_needs_an_expected_outcome(monkeypatch) -> None:
    monkeypatch.setattr(settings, "deep_research_engine", "legacy")
    with TestClient(app) as client:
        login(client, unique("direct.legacy"))
        assert client.post("/api/deep-research", json=MAHINDRA).status_code == 422


def test_the_daily_allowance_stops_new_work_and_resets_at_midnight_india_time(monkeypatch) -> None:
    with TestClient(app) as client:
        login(client, unique("direct.allowance"))
        first = client.post("/api/deep-research", json=MAHINDRA).json()
        used = first and client.get("/api/deep-research/allowance").json()
        assert used["limit"] == 1_000_000 and used["used"] > 0 and used["left"] == 1_000_000 - used["used"]
        # A limit below what was used today: new work is refused with a plain message.
        monkeypatch.setattr(settings, "deep_research_daily_tokens_per_user", used["used"])
        refused = client.post("/api/deep-research", json=MAHINDRA)
        assert refused.status_code == 429 and "today's Deep Search allowance" in refused.json()["detail"]
        assert "midnight" in refused.json()["detail"]
        change = client.post(f"/api/deep-research/{first['id']}/changes", json={"request": "Shorten the context part."})
        assert change.status_code == 429
        # A run that reaches the limit part-way still finishes: the user gets the report.
        other = TestClient(app)
        with other:
            login(other, unique("direct.allowance.two"))
            monkeypatch.setattr(settings, "deep_research_daily_tokens_per_user", 20_000)
            pid = other.post("/api/deep-research", json=MAHINDRA).json()["id"]
            finished = other.get(f"/api/deep-research/{pid}").json()
            assert finished["stage"] == "review" and finished["artifacts"], finished["error"]
            assert other.get("/api/deep-research/allowance").json()["left"] == 0
            assert other.post("/api/deep-research", json=MAHINDRA).status_code == 429   # then new work waits


def test_the_day_starts_at_midnight_india_time() -> None:
    # 18:29 UTC is 23:59 in India: still the same day; 18:31 UTC is the next day.
    late = datetime(2026, 12, 29, 18, 29, tzinfo=UTC)
    assert allowance.day_start(late) == datetime(2026, 12, 28, 18, 30, tzinfo=UTC)
    assert allowance.day_start(late + timedelta(minutes=2)) == datetime(2026, 12, 29, 18, 30, tzinfo=UTC)
    state = {"runs": [{"tokens": 500, "at": "2026-12-29T18:00:00+00:00"}, {"tokens": 900, "at": "2026-12-29T18:40:00+00:00"},
                      {"tokens": 7000}],   # calls from before the allowance existed have no time and are not counted
             "search_log": [{"tokens": 300, "at": "2026-12-29T19:00:00+00:00"}]}
    assert allowance.used_in(state, "2026-12-29T18:30:00+00:00") == 1200
    assert app_engine.is_direct({"direct": True})


def test_a_report_with_open_checks_goes_to_the_user_with_the_points_to_check_listed(monkeypatch) -> None:
    import io

    from docx import Document

    original = SimModel.reviewer

    def picky(self, user):
        out = original(self, user)
        for answer in out["answers"]:
            if answer["id"] == "A12":
                answer.update(answer="no", proof="", problem="Part 7 repeats part 6.", fields=["recommendations"],
                              fix_step="writer")
        return out

    monkeypatch.setattr(SimModel, "reviewer", picky)
    with TestClient(app) as client:
        login(client, unique("direct.open"))
        pid = client.post("/api/deep-research", json=MAHINDRA).json()["id"]
        project = client.get(f"/api/deep-research/{pid}").json()
        assert project["stage"] == "review", project["error"]           # served, not held
        assert [c["id"] for c in project["open_checks"]] == ["A12"]
        assert "Points to check before you use this report" in project["report_html"]
        assert "Part 7 repeats part 6." in project["report_html"]
        word = next(a for a in project["artifacts"] if a["type"] == "docx")
        text = "\n".join(p.text for p in Document(io.BytesIO(client.get(f"/api/artifacts/{word['id']}").content)).paragraphs)
        assert "Points to check before you use this report" in text
        assert "• Is the writing clear" in text or any(line.startswith("• ") for line in text.splitlines())
        assert ">" not in text.splitlines()
        # Change requests still work on such a report.
        assert client.post(f"/api/deep-research/{pid}/changes", json={"request": "Shorten the context part."}).status_code == 200


def test_a_report_held_before_this_change_opens_for_the_user() -> None:
    from app.core.database import SessionLocal
    from app.core.models import AgentJob

    with TestClient(app) as client:
        login(client, unique("direct.oldheld"))
        pid = client.post("/api/deep-research", json=MAHINDRA).json()["id"]
        with SessionLocal() as db:   # as it was saved by the earlier version: held for a person
            job = db.get(AgentJob, pid)
            payload = dict(job.result_payload)
            payload["stage"], payload["fw"] = "held", {**payload["fw"], "status": "with_person"}
            payload.pop("export_version", None)
            job.result_payload = payload
            db.commit()
        project = client.get(f"/api/deep-research/{pid}").json()
        assert project["stage"] == "review" and project["report_html"] and project["artifacts"] == []
        assert client.post(f"/api/deep-research/{pid}/export").status_code == 200   # "Make Word and PDF"
        assert {a["type"] for a in client.get(f"/api/deep-research/{pid}").json()["artifacts"]} == {"docx", "pdf"}
