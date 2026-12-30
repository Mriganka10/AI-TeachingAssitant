"""Deep Research: the framework's flow from questions to the final export, and its code checks."""

import io
import json
import uuid

import pytest
from docx import Document
from fastapi.testclient import TestClient

from app.agents.deep_research import checks, claude_api, examples, export, pipeline
from app.core.config import settings
from app.main import app


@pytest.fixture(autouse=True)
def _earlier_engine(monkeypatch):
    """These tests cover the earlier engine, which still runs the projects that started on it."""
    from app.core.config import settings as _settings

    monkeypatch.setattr(_settings, "deep_research_engine", "legacy")


PROJECT = {
    "problem_statement": "How can Axis Bank reimagine NRI banking and design new products for global Indians?",
    "expected_outcome": "1. Identify unmet needs 2. Design solutions 3. Assess feasibility",
    "organisation": "Axis Bank", "sector": "Finance", "level": "MBA", "institute": "Example Institute",
    "team_name": "Group 19",
}


def login(client: TestClient, email: str, portal: str = "student") -> None:
    code = client.post("/api/auth/request-otp", json={"email": email, "portal": portal}).json()["dev_otp"]
    assert client.post("/api/auth/verify", json={"email": email, "otp": code, "portal": portal}).status_code == 200


def unique(name: str, domain: str = "gmail.com") -> str:
    return f"{name}.{uuid.uuid4().hex[:8]}@{domain}"


def start_to_review(client: TestClient) -> dict:
    project = client.post("/api/deep-research", json=PROJECT).json()
    pid = project["id"]
    project = client.get(f"/api/deep-research/{pid}").json()
    assert project["stage"] == "questions"
    assert [q["id"] for q in project["plan"]["questions"]] == ["Q1", "Q2", "Q3", "Q4", "Q5"]
    assert client.post(f"/api/deep-research/{pid}/answers", json={"answers": [
        {"id": "Q1", "answer": "", "skipped": True},
        {"id": "Q4", "answer": "Yes, with an AI statement; standard layout, 3000 words, APA 7"}]}).status_code == 200
    project = client.get(f"/api/deep-research/{pid}").json()
    assert project["stage"] == "brief" and project["plan"]["main_question"]
    assert any("suggested" in a for a in project["plan"]["assumptions"])
    client.post(f"/api/deep-research/{pid}/brief/confirm")
    return client.get(f"/api/deep-research/{pid}").json()


def test_a_student_goes_from_questions_to_a_final_report() -> None:
    with TestClient(app) as client:
        login(client, unique("deep.student"))
        project = start_to_review(client)
        pid = project["id"]
        assert project["stage"] == "review", project["error"]
        assert project["review"]["decision"] == "release_to_student_check"
        assert [a["id"] for a in project["review"]["answers"]] == [f"A{n}" for n in range(1, 19)]
        assert next(a for a in project["review"]["answers"] if a["id"] == "A18")["answer"] == "not_run"
        assert 3 <= len(project["suggestions"]) <= 5
        assert project["report"]["executive_summary"] and project["key_sources"]

        # A wording change happens at once, shows before and after, and becomes version 2 when kept.
        client.post(f"/api/deep-research/{pid}/changes", json={"request": "Make part 1 simpler"})
        project = client.get(f"/api/deep-research/{pid}").json()
        assert project["pending_change"]["status"] == "proposed"
        assert [c["part"] for c in project["pending_change"]["compare"]] == [1]
        client.post(f"/api/deep-research/{pid}/changes/keep")
        project = client.get(f"/api/deep-research/{pid}").json()
        assert project["current_version"] == 2 and project["change_log"][-1]["status"] == "kept"

        # Any other change waits for confirmation; undo leaves the current version alone.
        client.post(f"/api/deep-research/{pid}/changes", json={"request": "Use 15% growth, not 12%"})
        project = client.get(f"/api/deep-research/{pid}").json()
        assert project["pending_change"]["status"] == "awaiting_confirm"
        assert client.post(f"/api/deep-research/{pid}/finalise").status_code == 409  # open change first
        client.post(f"/api/deep-research/{pid}/changes/confirm")
        project = client.get(f"/api/deep-research/{pid}").json()
        assert project["pending_change"]["status"] == "proposed"
        client.post(f"/api/deep-research/{pid}/changes/undo")
        project = client.get(f"/api/deep-research/{pid}").json()
        assert project["current_version"] == 2 and project["pending_change"] is None

        # Requests the tool declines.
        client.post(f"/api/deep-research/{pid}/changes", json={"request": "Invent survey answers from 50 NRIs"})
        project = client.get(f"/api/deep-research/{pid}").json()
        assert project["pending_change"]["status"] == "declined"
        client.post(f"/api/deep-research/{pid}/changes/cancel")

        # The final version needs question B3 answered "yes".
        assert client.post(f"/api/deep-research/{pid}/finalise").status_code == 422
        client.post(f"/api/deep-research/{pid}/set-b", json={"answers": {"B3": "Yes, I opened all five"}})
        assert client.post(f"/api/deep-research/{pid}/finalise").status_code == 200
        project = client.get(f"/api/deep-research/{pid}").json()
        assert project["stage"] == "final", project["error"]
        assert {a["type"] for a in project["artifacts"]} == {"docx", "pdf"}
        docx = next(a for a in project["artifacts"] if a["type"] == "docx")
        text = "\n".join(p.text for p in Document(io.BytesIO(client.get(f"/api/artifacts/{docx['id']}").content)).paragraphs)
        assert "1. Executive summary" in text and "12. References and AI use statement" in text
        assert "(Example Regulator, 2026)" in text and "[E" not in text
        assert "Group 19" in text and "AI use statement:" in text

        # Earlier versions can be restored, and the project is private.
        assert client.post(f"/api/deep-research/{pid}/versions/1/restore").json()["current_version"] == 1
        client.post("/api/auth/logout")
        login(client, unique("deep.other"))
        assert client.get(f"/api/deep-research/{pid}").status_code == 404


def test_who_may_use_deep_research_and_the_ai_permission_question() -> None:
    with TestClient(app) as client:
        login(client, unique("deep.prof", "college.edu"), "teacher")
        assert client.post("/api/deep-research", json=PROJECT).status_code == 403  # Teaching workspace
        client.post("/api/auth/portal", json={"portal": "researcher"})
        project = client.post("/api/deep-research", json=PROJECT).json()
        pid = project["id"]
        # Q4 cannot be skipped; "no" stops before any research.
        refused = client.post(f"/api/deep-research/{pid}/answers", json={"answers": [{"id": "Q4", "answer": "", "skipped": True}]})
        assert refused.status_code == 422
        client.post(f"/api/deep-research/{pid}/answers", json={"answers": [{"id": "Q4", "answer": "No, it does not allow AI"}]})
        project = client.get(f"/api/deep-research/{pid}").json()
        assert project["stage"] == "stopped" and project["report"] is None
        assert client.post(f"/api/deep-research/{pid}/brief/confirm").status_code == 409


def test_a_report_that_fails_checks_is_held_for_an_admin(monkeypatch) -> None:
    def strict(project, report, *, checks_to_run, code_results, change_log):
        return [{"id": c, "answer": "no" if c == "A5" else "yes", "proof": "", "problem": "Rule not confirmed",
                 "fix_step": "writer"} for c in checks_to_run if c != "A18"]

    monkeypatch.setattr(pipeline, "review", strict)
    admin = unique("deep.admin", "kairoz.test")
    monkeypatch.setattr(settings, "admin_emails", admin)
    with TestClient(app) as client:
        login(client, unique("deep.held"))
        project = start_to_review(client)
        assert project["stage"] == "held" and project["report"] is None and "A5" in project["review"]["failing"]
        client.post("/api/auth/logout")
        login(client, admin, "admin")   # admin pages need the admin sign-in
        held = client.get("/api/deep-research/admin/held").json()
        assert project["id"] in [item["id"] for item in held]
        assert client.post(f"/api/deep-research/admin/{project['id']}/release").status_code == 200


def test_new_evidence_changes_are_limited(monkeypatch) -> None:
    monkeypatch.setattr(settings, "deep_research_new_evidence_changes", 0)
    with TestClient(app) as client:
        login(client, unique("deep.limit"))
        project = start_to_review(client)
        assert all(s["type"] != "new_evidence" for s in project["suggestions"])
        client.post(f"/api/deep-research/{project['id']}/changes", json={"request": "Add HDFC Bank to the competitors"})
        pending = client.get(f"/api/deep-research/{project['id']}").json()["pending_change"]
        assert pending["status"] == "declined" and "new-evidence" in pending["message"]


# ---------------------------------------------------------------------------
# Code checks, evidence, the Claude loop, examples and export
# ---------------------------------------------------------------------------

EVIDENCE = [
    {"id": "E1", "claim": "Deposits reached $286.48 billion in August 2026", "source_text": "deposits of $286.48 billion",
     "grade": "A", "source": "web", "quote_verified": True, "author": "RBI", "date": "2026", "title": "Bulletin", "url": "https://rbi.org.in/x"},
    {"id": "E2", "claim": "A comparison site ranks SBI first", "source_text": "SBI ranks first", "grade": "C",
     "source": "web", "quote_verified": True, "author": "NRI Globe", "date": "n.d.", "title": "Best banks", "url": "https://nriglobe.com/x"},
]


def base_report(**changes) -> dict:
    report = {
        "executive_summary": "Axis should build a family hub because deposits reached $286.48 billion [E1].",
        "problem": {"expected_outcomes": [{"id": "O1", "text": "Needs", "answered_in": [4], "status": "answered"}]},
        "context": "Deposits grew [E1].", "findings": [{"rq_id": "RQ1", "finding": "SBI leads", "confidence": "low",
                                                       "evidence_ids": ["E2"]}],
        "recommendations": [{"idea": "Hub", "scores": {"value": 5, "feasibility": 4, "return_or_impact": 3},
                             "business_case": {"assumptions": ["100000 × 20% × 1200 = 24000000"], "result": ""}}],
        "limitations": ["No interviews"], "people_affected": [{"group": "Gulf workers", "hypothesis": True}],
        "ai_use_statement": "Claude (Anthropic) searched for sources and drafted this report; the student checked it.",
    }
    report.update(changes)
    return report


def run_checks(report: dict, before: dict | None = None, allowed=()) -> dict:
    return checks.run(report, evidence_log=EVIDENCE, outcomes=[{"id": "O1"}], project_type="desk_research",
                      student_data=False, voice="business_analyst", before=before, allowed_parts=allowed)


def test_code_checks_pass_a_clean_report_and_catch_each_problem() -> None:
    clean = run_checks(base_report())
    assert all(clean[c]["answer"] == "yes" for c in ("A1", "A3", "A4", "A7", "A8", "A14", "A15", "A16")), clean
    bad = run_checks(base_report(
        executive_summary="Deposits reached $300 billion [E1]. Moreover, the market is a seamless opportunity [E9].",
        findings=[{"rq_id": "RQ1", "finding": "SBI leads", "confidence": "high", "evidence_ids": ["E2"]}],
        recommendations=[{"idea": "Hub", "scores": {"value": 7, "feasibility": 4, "return_or_impact": 3},
                          "business_case": {"assumptions": ["100000 × 20% × 1200 = 30000000"], "result": ""}}],
        ai_use_statement="", problem={"expected_outcomes": []}))
    assert bad["A1"]["answer"] == "no" and "O1" in bad["A1"]["problem"]
    assert bad["A3"]["answer"] == "no" and "300" in bad["A3"]["problem"]
    assert bad["A4"]["answer"] == "no" and "E9" in bad["A4"]["problem"]
    assert bad["A8"]["answer"] == "no" and "does not add up" in bad["A8"]["problem"]
    assert bad["A14"]["answer"] == "no" and bad["A15"]["answer"] == "no"
    assert bad["A16"]["answer"] == "no" and "moreover" in bad["A16"]["problem"]
    edited = run_checks(base_report(context="Deposits grew 40% [E1]."), before=base_report())
    assert edited["A17"]["answer"] == "no" and "Part 3" in edited["A17"]["problem"]
    assert run_checks(base_report(context="Deposits grew [E1] fast."), before=base_report(), allowed={3})["A17"]["answer"] == "yes"


def test_evidence_must_come_from_a_page_the_search_returned() -> None:
    items = [{"id": "E1", "url": "https://rbi.org.in/a", "source_text": "Deposits rose to $286.48 billion"},
             {"id": "E2", "url": "https://made-up.example/b", "source_text": "Invented"},
             {"id": "E3", "url": "file:F1", "source_text": "fees are high"}]
    kept, dropped = checks.verify_evidence(items, pages={"https://rbi.org.in/a": {"title": "RBI"}},
                                           cited={"https://rbi.org.in/a": ["Deposits rose to $286.48 billion in August"]},
                                           files={"F1": "Survey: NRI fees are high"})
    assert [i["id"] for i in kept] == ["E1", "E3"] and [i["id"] for i in dropped] == ["E2"]
    assert all(i["quote_verified"] for i in kept)


def test_claude_research_runs_in_short_pieces_then_writes_evidence_from_the_cited_notes(monkeypatch) -> None:
    replies = [
        # piece 1 (context): paused after two searches, then the notes with a citation
        {"stop_reason": "pause_turn", "usage": {"input_tokens": 10, "output_tokens": 5,
                                                "server_tool_use": {"web_search_requests": 2}},
         "content": [{"type": "web_search_tool_result", "content": [{"url": "https://rbi.org.in/a", "title": "RBI"}]},
                     {"type": "web_search_tool_result", "content": {"type": "web_search_tool_result_error", "error_code": "max_uses_exceeded"}}]},
        {"stop_reason": "end_turn", "usage": {"input_tokens": 20, "output_tokens": 40},
         "content": [{"type": "text", "text": "Deposits rose.", "citations": [{"url": "https://rbi.org.in/a", "cited_text": "Deposits rose 12%"}]}]},
        # piece 2 (competitors): nothing new
        {"stop_reason": "end_turn", "usage": {"input_tokens": 5, "output_tokens": 5}, "content": [{"type": "text", "text": "Nothing more."}]},
        # evidence step: forced tool call, no web search
        {"stop_reason": "tool_use", "usage": {"input_tokens": 30, "output_tokens": 50},
         "content": [{"type": "tool_use", "name": "record_evidence", "input": {"evidence": [], "not_found": [], "conflicts": []}}]},
    ]
    sent = []
    monkeypatch.setattr(settings, "anthropic_api_key", "test-key")
    monkeypatch.setattr(settings, "deep_research_light_model", "claude-light")
    monkeypatch.setattr(settings, "deep_research_search_country", "IN")
    monkeypatch.setattr(claude_api, "_post", lambda body: sent.append(json.loads(json.dumps(body))) or replies[len(sent) - 1])
    result = claude_api.run_stage(name="record_evidence", schema={"type": "object"}, system="s", task={}, web_search=True,
                                  max_searches=5)
    assert result.answer == {"evidence": [], "not_found": [], "conflicts": []}
    assert result.searches == 2 and "https://rbi.org.in/a" in result.pages
    assert result.cited["https://rbi.org.in/a"] == ["Deposits rose 12%"]
    assert len(sent) == 4 and {body["model"] for body in sent} == {"claude-light"}
    assert sent[0]["tools"] == [{"type": "web_search_20250305", "name": "web_search", "max_uses": 2,
                                 "user_location": {"type": "approximate", "country": "IN"}}]
    assert sent[1]["messages"][-1]["role"] == "assistant"  # the paused turn was sent back as it was
    assert len(sent[2]["messages"]) == 1  # each piece is a fresh, short conversation
    final = sent[3]
    assert final["tool_choice"] == {"type": "tool", "name": "record_evidence"}
    assert all(tool.get("type") != "web_search_20250305" for tool in final["tools"])
    second = json.loads(final["messages"][0]["content"])
    assert second["pages_found"][0]["url"] == "https://rbi.org.in/a"
    assert 'quote: "Deposits rose 12%"' in second["research_notes"]


def test_a_cheaper_model_the_account_lacks_falls_back_to_the_main_model(monkeypatch) -> None:
    sent = []

    def post(body):
        sent.append(body["model"])
        if body["model"] == "claude-light":
            raise claude_api.ModelUnavailable("not available")
        return {"stop_reason": "tool_use", "content": [{"type": "tool_use", "name": "record_review", "input": {"answers": []}}]}

    monkeypatch.setattr(settings, "anthropic_api_key", "test-key")
    monkeypatch.setattr(settings, "anthropic_model", "claude-main")
    monkeypatch.setattr(settings, "deep_research_model", "")
    monkeypatch.setattr(settings, "deep_research_light_model", "claude-light")
    monkeypatch.setattr(settings, "deep_research_provider", "anthropic")
    monkeypatch.setattr(claude_api, "_post", post)
    result = claude_api.run_stage(name="record_review", schema={}, system="", task={}, light=True)
    assert sent == ["claude-light", "claude-main"] and result.model == "claude-main"


def test_the_writer_uses_the_main_model_and_lists_sent_as_text_are_read(monkeypatch) -> None:
    sent = []
    monkeypatch.setattr(settings, "anthropic_api_key", "test-key")
    monkeypatch.setattr(settings, "anthropic_model", "claude-main")
    monkeypatch.setattr(settings, "deep_research_model", "")
    monkeypatch.setattr(settings, "deep_research_provider", "anthropic")
    monkeypatch.setattr(claude_api, "_post", lambda body: sent.append(body["model"]) or {
        "stop_reason": "tool_use",
        "content": [{"type": "tool_use", "name": "record_evidence", "input": {"evidence": '[{"claim": "x"}]'}}]})
    result = claude_api.run_stage(name="record_evidence", schema={}, system="", task={})
    assert sent == ["claude-main"] and result.answer["evidence"] == [{"claim": "x"}]


def test_evidence_is_kept_when_its_address_differs_slightly_or_its_quote_was_cited() -> None:
    pages = {"https://www.rbi.org.in/Scripts/FAQView.aspx?Id=59": {"title": "RBI FAQ"},
             "https://economictimes.com/news/nri": {"title": "ET"}}
    cited = {"https://www.rbi.org.in/Scripts/FAQView.aspx?Id=59": ["NRE accounts can be opened by NRIs and PIOs"]}
    items = [
        {"url": "http://rbi.org.in/Scripts/FAQView.aspx?Id=59#top", "source_text": "NRE accounts can be opened by NRIs and PIOs"},
        {"url": "https://economictimes.com/news/nri/?utm_source=x", "source_text": "a figure"},
        {"url": "https://wrong-address.com/page", "source_text": "NRE accounts can be opened by NRIs and PIOs"},
        {"url": "https://economictimes.com/another-article", "source_text": "other"},
        {"url": "https://invented.example/x", "source_text": "made up"},
    ]
    kept, dropped = checks.verify_evidence(items, pages=pages, cited=cited, files={})
    assert [item["url"] for item in kept] == ["https://www.rbi.org.in/Scripts/FAQView.aspx?Id=59",
                                              "https://economictimes.com/news/nri",
                                              "https://www.rbi.org.in/Scripts/FAQView.aspx?Id=59"]
    assert [item["quote_verified"] for item in kept] == [True, False, True]
    # another article on the same site is not the page that was read, so it is not credited to it
    assert [item["url"] for item in dropped] == ["https://economictimes.com/another-article", "https://invented.example/x"]


def test_try_again_reuses_saved_steps_instead_of_searching_again(monkeypatch) -> None:
    from app.agents.deep_research import pipeline

    calls = []
    project = {"inputs": {"problem_statement": "p", "expected_outcome": "o"}, "plan": {"outcomes": [], "project_type": "desk_research"}}
    monkeypatch.setattr(pipeline, "research", lambda *a, **k: calls.append("research") or
                        {"evidence": [{"id": "E1"}], "dropped": [], "not_found": [], "conflicts": []})
    monkeypatch.setattr(pipeline, "analyse", lambda *a, **k: calls.append("analyse") or {"findings": []})
    monkeypatch.setattr(pipeline, "make_appendix", lambda *a, **k: None)
    monkeypatch.setattr(pipeline, "write", lambda *a, **k: calls.append("write") or {"title": "draft"})

    def edit_fails(*a, **k):
        calls.append("edit")
        raise pipeline.DeepResearchError("busy")

    monkeypatch.setattr(pipeline, "edit", edit_fails)
    with pytest.raises(pipeline.DeepResearchError):
        pipeline.first_report(project, files={}, progress=lambda step: None)
    assert calls == ["research", "analyse", "write", "edit"] and project["resume"]["draft"] == {"title": "draft"}

    calls.clear()
    monkeypatch.setattr(pipeline, "edit", lambda *a, **k: calls.append("edit") or {"title": "edited"})
    monkeypatch.setattr(pipeline, "quality", lambda project, report, **k: (report, {"decision": "release_to_student_check"}))
    result = pipeline.first_report(project, files={}, progress=lambda step: None)
    assert calls == ["edit"] and result["report"] == {"title": "edited"} and "resume" not in project

    # a corrected brief starts afresh
    project["resume"] = {"key": "old", "research": {"evidence": []}}
    calls.clear()
    pipeline.first_report(project, files={}, progress=lambda step: None)
    assert calls[0] == "research"


def test_a_failed_evidence_check_keeps_the_search_for_the_retry(monkeypatch) -> None:
    from app.agents.deep_research import pipeline
    from app.agents.deep_research.claude_api import StageResult

    searches = []
    found = StageResult(answer={"evidence": [{"claim": "c", "url": "https://elsewhere.com", "source_text": "q"}]},
                        model="m", pages={"https://rbi.org.in/a": {"title": "RBI"}})
    monkeypatch.setattr(pipeline, "is_mock", lambda: False)
    monkeypatch.setattr(pipeline, "_stage", lambda *a, **k: searches.append(1) or found)
    project = {"inputs": {"problem_statement": "p", "expected_outcome": "o"}, "plan": {}}
    resume: dict = {}
    with pytest.raises(pipeline.DeepResearchError):
        pipeline.research(project, focus="all", files={}, max_searches=5, keep_raw=resume)
    assert resume["research_raw"]["items"][0]["url"] == "https://elsewhere.com"
    assert project["research_check"]["dropped"] == {"page not among the search results": 1}


def test_without_any_key_deep_research_says_so(monkeypatch) -> None:
    monkeypatch.setattr(settings, "anthropic_api_key", "")
    monkeypatch.setattr(settings, "openai_api_key", "")
    monkeypatch.setattr(settings, "gemini_api_key", "")
    with pytest.raises(claude_api.DeepResearchError, match="Anthropic, OpenAI or Gemini"):
        claude_api.run_stage(name="x", schema={}, system="", task={})


def test_the_twenty_projects_are_examples_and_a_test_set() -> None:
    projects = examples.projects()
    assert len(projects) == 20 and {p["group"] for p in projects} == set(range(1, 21))
    by_type = {p["group"]: p["expected_type"] for p in projects}
    assert by_type[19] == "desk_research" and by_type[4] == "field_research"
    assert by_type[13] == "company_data" and by_type[14] == "build" and by_type[9] == "needs_input"
    assert len(examples.for_prompt(exclude_group=19)) == 19
    assert not any("Axis" in e["problem_statement"] for e in examples.for_prompt(exclude_group=19))


def test_export_uses_apa_citations_and_the_thesis_layout(tmp_path) -> None:
    report = base_report(title="Axis Bank: family banking", literature_review={"review": "Few studies [E2].", "gap": "", "studies": []},
                         method={"design": "Desk research"})
    model = export.build(report, evidence_log=EVIDENCE, brief={"layout": "thesis"}, meta={"author": "Group 19", "version": 3})
    headings = [s["heading"] for s in model["sections"]]
    assert headings[2] == "3. Literature review" and headings[3] == "4. Method"
    paths = export.export(report, evidence_log=EVIDENCE, brief={"layout": "standard"}, meta={"author": "Group 19"},
                          folder=tmp_path, stem="Axis Bank")
    text = "\n".join(p.text for p in Document(paths[0]).paragraphs)
    assert "(RBI, 2026)" in text and "RBI. (2026). Bulletin. https://rbi.org.in/x" in text
    assert "NRI Globe. (n.d.). Best banks. Retrieved" in text
    assert paths[1].read_bytes().startswith(b"%PDF")


def test_researchers_get_their_own_questions_defaults_and_set_b() -> None:
    with TestClient(app) as client:
        login(client, unique("deep.researcher", "college.edu"), "teacher")
        client.post("/api/auth/portal", json={"portal": "researcher"})
        project = client.post("/api/deep-research", json={**PROJECT, "level": "Faculty or researcher"}).json()
        pid = project["id"]
        project = client.get(f"/api/deep-research/{pid}").json()
        assert project["audience"] == "researcher"
        questions = {q["id"]: q["text"] for q in project["plan"]["questions"]}
        assert "journal" in questions["Q1"] and "journal" in questions["Q4"] and "mentor" not in questions["Q5"]
        client.post(f"/api/deep-research/{pid}/answers", json={"answers": [
            {"id": "Q4", "answer": "Yes, if disclosed; APA 7"}]})
        project = client.get(f"/api/deep-research/{pid}").json()
        plan = project["plan"]
        assert plan["layout"] == "thesis" and plan["expert_voice"] == "academician" and plan["word_limit"] == 6000
        assert "journal" in plan["reader"]
        client.post(f"/api/deep-research/{pid}/brief/confirm")
        project = client.get(f"/api/deep-research/{pid}").json()
        assert project["stage"] == "review"
        assert "reviewer" in project["set_b"]["questions"][0]["text"]
        assert all("mentor" not in q["text"] for q in project["set_b"]["questions"])
        # The report follows the academic order: literature review and method straight after part 2.
        client.post(f"/api/deep-research/{pid}/set-b", json={"answers": {"B3": "Yes"}})
        client.post(f"/api/deep-research/{pid}/finalise")
        project = client.get(f"/api/deep-research/{pid}").json()
        docx = next(a for a in project["artifacts"] if a["type"] == "docx")
        text = "\n".join(p.text for p in Document(io.BytesIO(client.get(f"/api/artifacts/{docx['id']}").content)).paragraphs)
        assert text.index("3. Literature review") < text.index("5. Context")


def test_students_keep_the_student_version() -> None:
    with TestClient(app) as client:
        login(client, unique("deep.student2"))
        project = start_to_review(client)
        assert project["audience"] == "student" and project["plan"]["layout"] == "standard"
        assert "mentor" in project["set_b"]["questions"][0]["text"]


def test_every_stage_is_told_who_the_work_is_for(monkeypatch) -> None:
    seen = []
    monkeypatch.setattr(pipeline, "is_mock", lambda: False)
    monkeypatch.setattr(pipeline, "_stage", lambda name, schema, system, task, **kw: seen.append(task)
                        or claude_api.StageResult(answer={"status": "needs_answers"}, model="m"))
    project = {"inputs": {"problem_statement": "p", "expected_outcome": "o"}, "audience": "researcher", "plan": {}}
    pipeline.plan(project)
    assert seen[0]["audience"] == "researcher"
    assert pipeline.brief_of(project)["audience"] == "researcher"


def test_a_run_stops_at_the_spending_limit(monkeypatch) -> None:
    from app.agents.deep_research.claude_api import StageResult

    monkeypatch.setattr(settings, "deep_research_max_tokens_per_run", 1000)
    project = {"usage_run": 900}
    with pytest.raises(pipeline.DeepResearchError, match="spending limit"):
        pipeline._usage(project, StageResult(answer={}, model="m", usage={"input_tokens": 150, "output_tokens": 0}))
    monkeypatch.setattr(settings, "deep_research_max_tokens_per_run", 0)
    pipeline._usage(project, StageResult(answer={}, model="m", usage={"input_tokens": 10**7, "output_tokens": 0}))
