"""The framework's live services with recorded replies instead of the network: Claude usage and cost,
DeepSeek / Brave search, the page reader, the link and copy checks, and the token budget."""

import io

import pytest

from app.agents.research_framework import services
from app.agents.research_framework.project import FIX_ROUND_TOKENS, AppProject, usage_by_agent
from app.agents.research_framework.services import ServiceError, Web, cost, make_call_model
from app.core.config import settings


def test_claude_usage_is_recorded_with_its_cost(monkeypatch) -> None:
    monkeypatch.setattr(settings, "anthropic_api_key", "test-key")
    sent = []
    reply = {"stop_reason": "end_turn", "content": [{"type": "text", "text": '{"status": "needs_answers"}'}],
             "usage": {"input_tokens": 1000, "output_tokens": 500, "cache_creation_input_tokens": 2000,
                       "cache_read_input_tokens": 0}}
    call = make_call_model(post=lambda body: sent.append(body) or reply)
    text, usage = call("claude-sonnet-5-6", "SYSTEM", "USER")
    assert text == '{"status": "needs_answers"}'
    assert usage == {"input": 1000, "output": 500, "cache_write": 2000, "cache_read": 0, "tokens": 3500,
                     "cost_usd": cost("claude-sonnet-5-6", usage)}
    # Sonnet 5.6: $2 input, $2.50 cache write, $10 output per million tokens
    assert usage["cost_usd"] == pytest.approx((1000 * 2 + 2000 * 2.5 + 500 * 10) / 1e6)
    assert sent[0]["system"][0]["cache_control"] == {"type": "ephemeral"}
    with pytest.raises(services.TooLong) as caught:  # plain words; the model name goes to the log
        make_call_model(post=lambda body: {**reply, "stop_reason": "max_tokens"})("claude-haiku-5-5", "S", "U")
    assert str(caught.value) == "This step could not finish. Please try again."
    assert "claude-haiku-5-5" in caught.value.detail and caught.value.usage["tokens"] == 3500


def test_a_cut_off_reply_is_tried_once_more_with_twice_the_room(monkeypatch) -> None:
    from app.agents.research_framework.simulate import SimModel, SimWeb

    monkeypatch.setattr(settings, "anthropic_api_key", "test-key")
    model = SimModel()
    limits = []

    def post(body):
        limits.append(body["max_tokens"])
        system = body["system"][0]["text"]
        if "You extract evidence" in system[:300] and not post.cut:   # the first researcher reply is cut off
            post.cut = True
            return {"stop_reason": "max_tokens", "content": [{"type": "text", "text": '{"evidence": ['}],
                    "usage": {"input_tokens": 9000, "output_tokens": 16000}}
        text, usage = model(body["model"], system, body["messages"][0]["content"])
        return {"stop_reason": "end_turn", "content": [{"type": "text", "text": text}],
                "usage": {"input_tokens": usage["input"], "output_tokens": usage["output"]}}

    post.cut = False
    call_model = make_call_model(post=post)
    svc, web = services.make_services(SimWeb(), call_model=call_model)
    inputs = {"problem_statement": "How may a legacy NBFC grow its business in the next five years?",
              "expected_outcome": "1. Competitor analysis of the NBFC 2. Strategic plan to grow the business",
              "organisation": "Mahindra Finance", "sector": "NBFC", "level": "MBA", "voice_samples": ""}
    p = AppProject(svc, inputs, web=web)
    p.start()
    p.answer({"Q4": "Allowed with a statement", "ai_allowed": True})
    p.confirm_brief()
    assert p.run()["status"] in ("with_student", "with_person")
    cut = [r for r in p.state["runs"] if r.get("cut_off")]
    assert len(cut) == 1 and cut[0]["agent"] == "researcher" and cut[0]["output"] == 16000
    assert 32_000 in limits and call_model.max_tokens == 16_000      # back to normal after the retry
    assert p.tokens() == 25_000 + sum(r["tokens"] for r in p.state["runs"] if not r.get("cut_off"))
    assert usage_by_agent(p.state)["agents"]["researcher"]["output"] >= 16_000


def test_deepseek_search_is_used_first_and_its_page_text_is_kept(monkeypatch) -> None:
    monkeypatch.setattr(settings, "deepseek_api_key", "ds-key")
    monkeypatch.setattr(settings, "brave_search_api_key", "brave-key")
    calls = []

    def post(url, payload, headers):
        calls.append((url, payload, headers))
        return {"results": [
            {"url": "https://www.rbi.org.in/faq/nre", "title": "NRE accounts", "site_name": "Reserve Bank of India",
             "date": "2026-07-01T10:00:00+08:00", "rerank_score": 2.1, "content": "NRE accounts are rupee accounts. " * 30},
            {"url": "https://spam.example/x", "title": "Off topic", "rerank_score": 0.1, "content": "nothing"}]}

    web = Web(http_post=post)
    assert web.search("NRE account rules") == ["https://www.rbi.org.in/faq/nre"]   # low-scored result dropped
    assert calls[0][0].endswith("/v1/tools/search") and calls[0][1]["need_content"] is True
    assert calls[0][2]["Authorization"] == "Bearer ds-key"
    page = web.read_page("https://www.rbi.org.in/faq/nre")
    assert page["publisher"] == "Reserve Bank of India" and page["date"] == "2026-07-01"
    assert page["text"].startswith("NRE accounts are rupee accounts.")
    assert web.searches == {"deepseek": 1} and web.search_cost() == pytest.approx(0.00075)
    assert web.link_ok("https://www.rbi.org.in/faq/nre")  # read for this report, so it opens


def test_brave_is_the_backup_when_deepseek_fails(monkeypatch) -> None:
    monkeypatch.setattr(settings, "deepseek_api_key", "ds-key")
    monkeypatch.setattr(settings, "brave_search_api_key", "brave-key")

    def post(url, payload, headers):
        raise OSError("down")

    def get(url, headers=None):
        assert headers["X-Subscription-Token"] == "brave-key"
        return (b'{"web": {"results": [{"url": "https://example.org/a", "title": "A", "page_age": "2026-03-04T00:00:00"}]}}', "")

    web = Web(http_post=post, http_get=get)
    assert web.search("anything") == ["https://example.org/a"]
    assert web.searches == {"brave": 1}


def test_without_any_key_the_page_gets_a_plain_message_and_the_log_the_keys(monkeypatch) -> None:
    for key in ("deepseek_api_key", "brave_search_api_key", "tavily_api_key", "anthropic_api_key"):
        monkeypatch.setattr(settings, key, "")
    with pytest.raises(ServiceError) as caught:
        Web().search("x")
    assert str(caught.value) == services.NOT_SET_UP
    assert "_API_KEY" not in str(caught.value) and "DEEPSEEK_API_KEY" in caught.value.detail


def test_without_a_search_key_claude_web_search_is_used(monkeypatch) -> None:
    for key in ("deepseek_api_key", "brave_search_api_key", "tavily_api_key"):
        monkeypatch.setattr(settings, key, "")
    monkeypatch.setattr(settings, "anthropic_api_key", "sk-ant-test")
    monkeypatch.setattr(settings, "deep_research_search_country", "IN")
    sent = []
    reply = {"stop_reason": "end_turn", "usage": {"input_tokens": 4200, "output_tokens": 12},
             "content": [
                 {"type": "server_tool_use", "id": "s1", "name": "web_search", "input": {"query": "NBFC growth"}},
                 {"type": "web_search_tool_result", "tool_use_id": "s1", "content": [
                     {"type": "web_search_result", "url": "https://www.rbi.org.in/report", "title": "Report on Trend",
                      "page_age": "December 27, 2025", "encrypted_content": "x"},
                     {"type": "web_search_result", "url": "https://www.mahindrafinance.com/investors", "title": "Investors",
                      "encrypted_content": "y"}]},
                 {"type": "text", "text": "done"}]}
    web = Web(claude_post=lambda body: sent.append(body) or reply)
    assert web.providers() == ["claude"]
    assert web.search("NBFC growth India") == ["https://www.rbi.org.in/report", "https://www.mahindrafinance.com/investors"]
    body = sent[0]
    assert body["model"] == "claude-haiku-5-5" and body["max_tokens"] == 64
    assert body["tools"][0] == {"type": "web_search_20250305", "name": "web_search", "max_uses": 1,
                                "user_location": {"type": "approximate", "country": "IN"}}
    assert web.found["https://www.rbi.org.in/report"].date == "2025-12-27"
    assert web.searches == {"claude": 1} and web.search_usage["tokens"] == 4212
    # $10 per 1,000 searches, plus the result tokens at Haiku 5.5 prices
    assert web.search_cost() == pytest.approx(0.01 + (4200 * 0.10 + 12 * 0.50) / 1e6)

    def failing(body):
        return {"content": [{"type": "web_search_tool_result", "tool_use_id": "s1",
                             "content": {"type": "web_search_tool_result_error", "error_code": "max_uses_exceeded"}}]}

    with pytest.raises(ServiceError) as caught:
        Web(claude_post=failing).search("x")
    assert str(caught.value) == services.SEARCH_BUSY


def test_claude_errors_reach_the_page_in_plain_words(monkeypatch) -> None:
    import urllib.error

    monkeypatch.setattr(settings, "anthropic_api_key", "sk-ant-test")

    def refuse(*args, **kwargs):
        raise urllib.error.HTTPError("https://api.anthropic.com/v1/messages", 401, "Unauthorized", {}, io.BytesIO(b"{}"))

    monkeypatch.setattr(services.urllib.request, "urlopen", refuse)
    with pytest.raises(ServiceError) as caught:
        make_call_model()("claude-sonnet-5-6", "S", "U")
    assert str(caught.value) == services.UNAVAILABLE and "401" in caught.value.detail
    for message in (services.NOT_SET_UP, services.UNAVAILABLE, services.BUSY, services.SEARCH_BUSY):
        assert not any(word in message for word in ("Claude", "Anthropic", "API", "_KEY", "model"))


def test_the_page_reader_keeps_tables_and_reads_authors_and_dates(monkeypatch) -> None:
    monkeypatch.setattr(services, "_safe_url", lambda url: None)
    page_html = b"""<html><head><title>Results</title><meta name="citation_author" content="Asha Rao">
    <meta name="citation_author" content="Sen, Bimal"><meta name="citation_publication_date" content="2025-11-02">
    <meta property="og:site_name" content="Journal of Lending"></head><body><nav>Menu</nav><article>
    <p>Loans grew in the year to September 2026, and the paragraph says so at length for the reader.</p>
    <table><tr><th>Lender</th><th>Growth</th></tr><tr><td>Alpha</td><td>15%</td></tr></table>
    <p>""" + b"More text about the market and its rules. " * 10 + b"""</p></article><footer>Copyright</footer></body></html>"""
    web = Web(http_get=lambda url, headers=None: (page_html, "text/html; charset=utf-8"))
    page = web.read_page("https://journal.example/paper")
    assert page["authors"] == ["Rao, A.", "Sen, B."] and page["date"] == "2025-11-02"
    assert page["publisher"] == "Journal of Lending" and page["title"] == "Results"
    assert "Alpha | 15%" in page["text"] and "Menu" not in page["text"] and "Copyright" not in page["text"]


def test_the_page_reader_reads_pdfs(monkeypatch) -> None:
    import fitz

    document = fitz.open()
    document.new_page().insert_text((72, 72), "Annual report 2026. Revenue rose 12% to 4,500 crore. " * 3)
    for _ in range(3):
        document.new_page().insert_text((72, 72), "The board approved a dividend and the plan for next year. " * 2)
    body = document.tobytes()
    monkeypatch.setattr(services, "_safe_url", lambda url: None)
    web = Web(http_get=lambda url, headers=None: (body, "application/pdf"))
    page = web.read_page("https://company.example/annual-report.pdf")
    assert "Revenue rose 12% to 4,500 crore" in page["text"]


def test_private_addresses_are_never_read() -> None:
    with pytest.raises(ServiceError):
        services._safe_url("http://127.0.0.1/admin")
    with pytest.raises(ServiceError):
        services._safe_url("file:///etc/passwd")


def test_the_copy_check_finds_text_taken_from_a_source() -> None:
    web = Web()
    source = ("The Reserve Bank of India allows non-resident Indians to open rupee accounts that can be repatriated "
              "freely, subject to the rules of the Foreign Exchange Management Act.")
    web.texts["https://www.rbi.org.in/faq"] = source
    original = "Axis Bank should simplify onboarding for non-resident customers and measure the change each quarter."
    assert web.similarity(original) == 0.0
    copied = web.similarity(source + " " + original)
    assert copied > 40
    # The reference list names the sources on purpose and is not counted.
    assert web.similarity(original + "\nReserve Bank of India. (2026). " + source[:60] + " https://www.rbi.org.in/faq") == 0.0


def test_a_fix_round_is_skipped_when_the_budget_cannot_pay_for_it(monkeypatch) -> None:
    from app.agents.research_framework.simulate import SimModel, SimWeb

    original = SimModel.reviewer

    def picky(self, user):
        out = original(self, user)
        for answer in out["answers"]:
            if answer["id"] == "A2":
                answer.update(answer="no", proof="", problem="Opening does not answer", fields=["executive_summary"],
                              fix_step="writer")
        return out

    monkeypatch.setattr(SimModel, "reviewer", picky)
    model, web = SimModel(), SimWeb()
    svc, web = services.make_services(web, call_model=model)
    inputs = {"problem_statement": "How may a legacy NBFC grow its business in the next five years?",
              "expected_outcome": "1. Competitor analysis of the NBFC 2. Strategic plan to grow the business",
              "organisation": "Mahindra Finance", "sector": "NBFC", "level": "MBA", "voice_samples": ""}

    def run(budget):
        monkeypatch.setattr(settings, "deep_research_token_budget", budget)
        p = AppProject(svc, inputs, web=web)
        p.start()
        p.answer({"Q4": "Allowed with a statement", "ai_allowed": True})
        p.confirm_brief()
        return p, p.run()

    p, result = run(1_000_000)          # plenty: the fix rounds run, then a person decides
    # One review, then DEEP_RESEARCH_FIX_ROUNDS (1) fix round with its review; then a person decides.
    assert model.calls.count("reviewer") == 1 + settings.deep_research_fix_rounds and result["status"] == "with_person"
    tokens_with_fixes = p.tokens()
    model.calls.clear()
    p, result = run(tokens_with_fixes - FIX_ROUND_TOKENS)   # too little for a fix round
    assert model.calls.count("reviewer") == 1 and result["status"] == "with_person"
    assert "An automatic fix was skipped to stay within the token budget." in p.state["budget_notes"]
    usage = usage_by_agent(p.state)
    assert usage["total"]["tokens"] == p.tokens() and usage["agents"]["researcher"]["model"] == "claude-haiku-5-5"
    assert usage["agents"]["reviewer"]["model"] == "claude-opus-5-6"
    assert usage["agents"]["writer"]["model"] == "claude-sonnet-5-6"


def test_the_framework_models_match_the_table() -> None:
    from app.agents.research_framework.checks import CONFIG

    assert CONFIG["models"]["researcher"] == "claude-haiku-5-5"
    assert {CONFIG["models"][a] for a in ("planner", "analyst", "toolmaker", "writer", "editor", "reviser")} == {"claude-sonnet-5-6"}
    assert CONFIG["models"]["reviewer"] == "claude-opus-5-6"
    assert io  # (io is used by the PDF test's library)


def test_the_schema_check_needs_no_compiled_library() -> None:
    import json
    import sys
    from pathlib import Path

    from app.agents.research_framework import pipeline
    from app.agents.research_framework.schema_check import check_schemas_supported, iter_errors

    assert "jsonschema" not in sys.modules or not hasattr(pipeline, "Draft202012Validator")
    folder = Path("app/agents/research_framework/schemas")
    for path in folder.glob("*.json"):
        check_schemas_supported(json.loads(path.read_text(encoding="utf-8")))
    planner = json.loads((folder / "planner.json").read_text(encoding="utf-8"))
    errors = list(iter_errors(planner, {"status": "confirm_brief"}))
    assert errors and all(isinstance(e.message, str) for e in errors)
    reviewer = json.loads((folder / "reviewer.json").read_text(encoding="utf-8"))
    assert any("additional properties" in e.message or "required" in e.message
               for e in iter_errors(reviewer, {"answers": [], "surprise": 1}))
