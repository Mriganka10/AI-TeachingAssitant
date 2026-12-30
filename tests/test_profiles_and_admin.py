"""Sign-up details, the separate admin sign-in and admin pages, and results that always arrive
(Deep Search with the scripted stand-in for Claude and the web; Quick Search with Claude as backup)."""

import json
import uuid

import pytest
from fastapi.testclient import TestClient

from app.agents.research_framework import services, simulate
from app.agents.research_framework.simulate import SimModel, SimWeb
from app.core.config import settings
from app.main import app

MAHINDRA = {"problem_statement": "How may a legacy NBFC strategize to grow its business in the next 3-5 years",
            "organisation": "Mahindra Finance", "sector": "PFSI", "level": "MBA"}


def login(client: TestClient, email: str, portal: str = "student") -> dict:
    sent = client.post("/api/auth/request-otp", json={"email": email, "portal": portal})
    assert sent.status_code == 200, sent.text
    verified = client.post("/api/auth/verify", json={"email": email, "otp": sent.json()["dev_otp"], "portal": portal})
    assert verified.status_code == 200, verified.text
    return verified.json()


def unique(name: str, domain: str = "gmail.com") -> str:
    return f"{name}.{uuid.uuid4().hex[:8]}@{domain}"


# ---------------------------------------------------------------------------
# Sign-up details
# ---------------------------------------------------------------------------

def test_teachers_and_researchers_give_department_mobile_and_experience() -> None:
    with TestClient(app) as client:
        me = login(client, unique("profile.teacher", "college.edu"), "teacher")
        assert me["needs_profile"] and me["missing_details"] == ["Name", "Department", "Mobile number",
                                                                 "Years of experience", "Your experience"]
        details = {"name": "Prof. Sameer Sharma", "department": "Commerce", "mobile": "98765 43210", "experience": "7",
                   "experience_details": "7 years teaching corporate finance; 3 years in banking"}
        no_words = client.post("/api/account/profile", json={**details, "experience_details": " "})
        assert no_words.status_code == 422 and "Your experience is required" in no_words.json()["detail"]
        bad_mobile = client.post("/api/account/profile", json={**details, "mobile": "12345"})
        assert bad_mobile.status_code == 422 and "10-digit" in bad_mobile.json()["detail"]
        too_long = client.post("/api/account/profile", json={**details, "experience": "75"})
        assert too_long.status_code == 422 and "between 0 and 60" in too_long.json()["detail"]
        saved = client.post("/api/account/profile", json=details)
        assert saved.status_code == 200, saved.text
        assert saved.json()["needs_profile"] is False and saved.json()["name"] == "Sameer Sharma"
        assert saved.json()["profile"] == {"department": "Commerce", "mobile": "+919876543210", "experience": "7",
                                           "experience_details": "7 years teaching corporate finance; 3 years in banking"}
        account = client.get("/api/account").json()
        assert account["profile"]["department"] == "Commerce" and account["needs_profile"] is False
        assert client.get("/api/auth/me").json()["needs_profile"] is False
        # The researcher workspace of the same account asks nothing more.
        assert client.post("/api/auth/portal", json={"portal": "researcher"}).json()["needs_profile"] is False


def test_students_give_course_batch_specialisation_or_cgpa_and_mobile() -> None:
    with TestClient(app) as client:
        me = login(client, unique("profile.student"))
        assert me["missing_details"] == ["Name", "Course", "Batch", "Mobile number", "Specialisation or CGPA"]
        details = {"name": "Riya Das", "course": "MBA", "batch": "2025 to 2027", "mobile": "+91 91234-56789"}
        neither = client.post("/api/account/profile", json=details)
        assert neither.status_code == 422 and "specialisation or your CGPA" in neither.json()["detail"]
        assert client.post("/api/account/profile", json={**details, "cgpa": "11"}).status_code == 422
        saved = client.post("/api/account/profile", json={**details, "cgpa": "8.20"}).json()
        assert saved["needs_profile"] is False
        assert saved["profile"] == {"course": "MBA", "batch": "2025 to 2027", "specialisation": "", "cgpa": "8.2",
                                    "mobile": "+919123456789"}
        # Staff fields sent by a student are ignored.
        again = client.post("/api/account/profile", json={**details, "specialisation": "Finance", "department": "X"}).json()
        assert "department" not in again["profile"] and again["profile"]["specialisation"] == "Finance"


# ---------------------------------------------------------------------------
# Admin sign-in and pages
# ---------------------------------------------------------------------------

def test_only_listed_emails_can_use_the_admin_sign_in(monkeypatch) -> None:
    admin = unique("kairoz.admin", "kairoz.test")
    monkeypatch.setattr(settings, "admin_emails", f"someone@kairoz.test, {admin.upper()}")
    with TestClient(app) as client:
        refused = client.post("/api/auth/request-otp", json={"email": unique("not.admin"), "portal": "admin"})
        assert refused.status_code == 403 and "admin list" in refused.json()["detail"]
        me = login(client, admin, "admin")
        assert me["admin"] is True and me["portal"] == "teacher"
        assert me["missing_details"] == ["Name"]                       # admins give their name only
        assert client.post("/api/account/profile", json={"name": "Kairoz Admin"}).json()["needs_profile"] is False
        assert client.get("/api/account").json()["is_admin"] is True
        # Every tool: both staff workspaces, and Deep Search in the research one.
        assert client.post("/api/auth/portal", json={"portal": "researcher"}).status_code == 200
        assert client.post("/api/deep-research", json=MAHINDRA).status_code == 200
        # Taken off the list: the rights go at the next request.
        monkeypatch.setattr(settings, "admin_emails", "someone@kairoz.test")
        assert client.get("/api/admin/users").status_code == 403
        assert client.get("/api/auth/me").json()["admin"] is False


def test_an_admin_sees_every_account_with_details_and_work(monkeypatch) -> None:
    admin = unique("kairoz.viewer", "kairoz.test")
    monkeypatch.setattr(settings, "admin_emails", admin)
    student_email = unique("admin.seen")
    with TestClient(app) as student:
        login(student, student_email)
        student.post("/api/account/profile", json={"name": "Aman Roy", "course": "BBA", "batch": "2024 to 2027",
                                                    "specialisation": "Marketing", "mobile": "9876501234"})
        student.post("/api/deep-research", json=MAHINDRA)
    with TestClient(app) as client:
        login(client, admin, "teacher")                                 # listed, but not the admin sign-in
        assert client.get("/api/admin/users").status_code == 403
        login(client, admin, "admin")
        listing = client.get("/api/admin/users").json()
        row = next(u for u in listing["users"] if u["email"] == student_email)
        assert row["name"] == "Aman Roy" and row["kind"] == "student" and row["details_complete"]
        assert row["profile"]["mobile"] == "+919876501234" and row["work"] == {"Deep Search": 1}
        assert listing["totals"]["users"] >= 2
        detail = client.get(f"/api/admin/users/{row['id']}").json()
        work = detail["recent_work"][0]
        assert work["kind"] == "Deep Search" and work["stage"] == "review" and "NBFC" in work["subject"]
        assert detail["deep_search_today"]["used"] > 0
        # Switch the account off: the student is refused; admin accounts cannot be switched off here.
        assert client.post(f"/api/admin/users/{row['id']}/active", json={"active": False}).json()["is_active"] is False
        admin_row = next(u for u in client.get("/api/admin/users").json()["users"] if u["email"] == admin)
        assert client.post(f"/api/admin/users/{admin_row['id']}/active", json={"active": False}).status_code == 409
    with TestClient(app) as student:   # no sign-in code for a switched-off account
        refused = student.post("/api/auth/request-otp", json={"email": student_email, "portal": "student"})
        assert refused.status_code == 403 and "switched off" in refused.json()["detail"]


def test_the_admin_sign_in_page_is_served() -> None:
    with TestClient(app) as client:
        page = client.get("/admin-login")
        assert page.status_code == 200 and 'id="admin-signin-link"' in page.text


# ---------------------------------------------------------------------------
# Deep Search: a result arrives whatever happens along the way
# ---------------------------------------------------------------------------

def run_report(client: TestClient, email: str) -> dict:
    login(client, email)
    pid = client.post("/api/deep-research", json=MAHINDRA).json()["id"]
    return client.get(f"/api/deep-research/{pid}").json()


def test_a_review_that_cannot_run_still_gives_the_report(monkeypatch) -> None:
    monkeypatch.setattr(SimModel, "reviewer", lambda self, user: {"not": "a review"})   # unusable, twice
    with TestClient(app) as client:
        project = run_report(client, unique("serve.noreview"))
    assert project["stage"] == "review" and project["artifacts"], project["error"]
    assert project["open_checks"] and all("could not check" in c["problem"] for c in project["open_checks"]
                                          if c["problem"])
    assert any("reviewer step could not run" in note for note in project["budget_notes"])


def test_editing_that_cannot_run_still_gives_the_report(monkeypatch) -> None:
    monkeypatch.setattr(SimModel, "editor", lambda self, user: {"wrong": True})
    with TestClient(app) as client:
        project = run_report(client, unique("serve.noedit"))
    assert project["stage"] == "review" and project["report_html"], project["error"]


def test_when_the_first_searches_find_nothing_broader_ones_are_made(monkeypatch) -> None:
    original = SimWeb.search

    def picky(self, query):
        return original(self, query) if "latest results news" in query else []

    monkeypatch.setattr(SimWeb, "search", picky)
    with TestClient(app) as client:
        project = run_report(client, unique("serve.broader"))
    assert project["stage"] == "review" and project["report_html"], project["error"]
    assert any("broader searches" in note for note in project["budget_notes"])


def test_a_busy_service_is_tried_again(monkeypatch) -> None:
    monkeypatch.setattr(settings, "deep_research_busy_retry_seconds", 0)
    original, calls = SimModel.writer, []

    def busy_once(self, user):
        calls.append(1)
        if len(calls) == 1:
            raise services.ServiceError(services.BUSY, "test: busy")
        return original(self, user)

    monkeypatch.setattr(SimModel, "writer", busy_once)
    with TestClient(app) as client:
        project = run_report(client, unique("serve.busy"))
    assert project["stage"] == "review" and project["report_html"], project["error"]
    assert any("busy" in step["step"] for step in project["progress"])


def test_one_fix_round_at_most(monkeypatch) -> None:
    original = SimModel.reviewer

    def picky(self, user):
        out = original(self, user)
        for answer in out["answers"]:
            if answer["id"] == "A12":
                answer.update(answer="no", proof="", problem="Repeats part 6.", fields=["recommendations"],
                              fix_step="writer")
        return out

    monkeypatch.setattr(SimModel, "reviewer", picky)
    with TestClient(app) as client:
        project = run_report(client, unique("serve.onefix"))
    assert project["usage"]["agents"]["reviewer"]["calls"] == 2         # the review, and one fix round's review
    assert [c["id"] for c in project["open_checks"]] == ["A12"]
    assert simulate  # the stand-in module


# ---------------------------------------------------------------------------
# Quick Search: Claude answers when OpenAI is not set up or fails
# ---------------------------------------------------------------------------

CLAUDE_REPLY = {"stop_reason": "end_turn", "content": [
    {"type": "server_tool_use", "id": "s1", "name": "web_search", "input": {"query": "Mahindra Finance growth"}},
    {"type": "web_search_tool_result", "tool_use_id": "s1", "content": [
        {"type": "web_search_result", "url": "https://www.mahindrafinance.com/investors?utm_source=x", "title": "Investors"}]},
    {"type": "text", "text": "Here is the answer:\n" + json.dumps({
        "title": "Growing Mahindra Finance", "follow_ups": ["What are the risks?"], "files_used": [],
        "blocks": [{"kind": "paragraph", "text": "Grow rural and SME lending with tighter collections.",
                    "items": [], "latex": "", "rows": []}]})}],
    "usage": {"input_tokens": 3000, "output_tokens": 400}}


@pytest.fixture
def live_quick(monkeypatch):
    from app.agents import quick_answer

    monkeypatch.setattr(settings, "llm_service_mode", "live")
    monkeypatch.setattr(settings, "anthropic_api_key", "sk-ant-test")
    sent = []
    monkeypatch.setattr(services, "_post_claude", lambda body: sent.append(body) or CLAUDE_REPLY)
    return quick_answer, sent


def test_quick_search_answers_with_claude_when_openai_is_not_set_up(monkeypatch, live_quick) -> None:
    quick_answer, sent = live_quick
    monkeypatch.setattr(settings, "openai_api_key", "")
    answer, model = quick_answer.answer_question("How can Mahindra Finance grow?", history=[], role="student")
    assert model == settings.quick_answer_claude_model
    assert answer["blocks"][0]["text"].startswith("Grow rural")
    assert answer["sources"] == [{"title": "Investors", "url": "https://www.mahindrafinance.com/investors"}]
    assert sent[0]["tools"][0]["type"] == "web_search_20250305"


def test_quick_search_falls_back_to_claude_when_openai_fails(monkeypatch, live_quick) -> None:
    quick_answer, sent = live_quick
    monkeypatch.setattr(settings, "openai_api_key", "sk-test")

    class Broken:
        class responses:
            @staticmethod
            def create(**kwargs):
                raise RuntimeError("OpenAI is down")

    monkeypatch.setattr("app.agents.llm.create_openai_client", lambda **kwargs: Broken())
    answer, model = quick_answer.answer_question("How can Mahindra Finance grow?", history=[], role="student")
    assert model == settings.quick_answer_claude_model and len(sent) == 1
    assert answer["follow_ups"] == ["What are the risks?"]
