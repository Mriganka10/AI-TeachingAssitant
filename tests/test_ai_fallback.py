"""Deep Research and paper reviews work with or without the Anthropic key.

Claude is used when ANTHROPIC_API_KEY is set; otherwise (or when Claude cannot be reached) the
same steps run on the OpenAI key.
"""

import json
from types import SimpleNamespace as NS

import pytest

from app.agents import claude as review_judge
from app.agents.deep_research import claude_api, openai_api, pipeline
from app.core.config import settings


class FakeOpenAI:
    """Records each Responses call and answers from a list."""

    def __init__(self, replies):
        self.replies, self.calls = list(replies), []
        self.responses = self

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.replies.pop(0)


def keys(monkeypatch, *, anthropic: str, openai: str) -> None:
    monkeypatch.setattr(settings, "anthropic_api_key", anthropic)
    monkeypatch.setattr(settings, "openai_api_key", openai)
    monkeypatch.setattr(settings, "deep_research_provider", "auto")


def test_claude_is_used_when_its_key_is_set_and_openai_otherwise(monkeypatch) -> None:
    keys(monkeypatch, anthropic="sk-ant", openai="sk-openai")
    assert claude_api.provider() == "claude"
    keys(monkeypatch, anthropic="", openai="sk-openai")
    assert claude_api.provider() == "openai"
    keys(monkeypatch, anthropic="sk-ant", openai="sk-openai")
    monkeypatch.setattr(settings, "deep_research_provider", "openai")
    assert claude_api.provider() == "openai"


def test_a_stage_runs_on_openai_without_the_anthropic_key(monkeypatch) -> None:
    keys(monkeypatch, anthropic="", openai="sk-openai")
    fake = FakeOpenAI([NS(status="completed", output_text=json.dumps({"status": "needs_answers"}), output=[], usage=None)])
    monkeypatch.setattr(openai_api, "_client", lambda: fake)
    monkeypatch.setattr(claude_api, "_post", lambda body: pytest.fail("Claude must not be called"))
    result = claude_api.run_stage(name="record_plan", schema={"type": "object"}, system="plan", task={"q": 1})
    assert result.answer == {"status": "needs_answers"} and result.engine == "openai"
    assert fake.calls[0]["text"]["format"]["type"] == "json_schema" and "tools" not in fake.calls[0]


def test_when_claude_fails_the_step_moves_to_openai(monkeypatch) -> None:
    keys(monkeypatch, anthropic="sk-ant", openai="sk-openai")

    def down(body):
        raise claude_api.DeepResearchError("Deep Research is busy or unreachable just now.")

    monkeypatch.setattr(claude_api, "_post", down)
    fake = FakeOpenAI([NS(status="completed", output_text=json.dumps({"answers": []}), output=[], usage=None)])
    monkeypatch.setattr(openai_api, "_client", lambda: fake)
    result = claude_api.run_stage(name="record_review", schema={"type": "object"}, system="review", task={})
    assert result.engine == "openai" and len(fake.calls) == 1


def test_openai_research_keeps_only_pages_the_search_returned(monkeypatch) -> None:
    keys(monkeypatch, anthropic="", openai="sk-openai")
    notes = 'Deposits reached $286.48 billion: "deposits of $286.48 billion" (RBI, 2026).'
    first = NS(status="completed", output_text=notes, usage=None, output=[
        NS(type="web_search_call", action=NS(sources=[NS(url="https://rbi.org.in/bulletin")])),
        NS(type="message", content=[NS(text=notes, annotations=[NS(type="url_citation", url="https://rbi.org.in/bulletin",
                                                                    title="RBI Bulletin", start_index=0, end_index=len(notes))])]),
    ])
    evidence = {"evidence": [
        {"claim": "Deposits reached $286.48 billion", "source_text": "deposits of $286.48 billion", "author": "RBI",
         "date": "2026", "title": "Bulletin", "publisher": "RBI", "url": "https://rbi.org.in/bulletin", "grade": "A",
         "is_rule": False, "regulator_text": False},
        {"claim": "Made up", "source_text": "x", "url": "https://not-searched.example/page", "grade": "C"}],
        "not_found": [], "conflicts": []}
    second = NS(status="completed", output_text=json.dumps(evidence), output=[], usage=None)
    empty_search = NS(status="completed", output_text="", output=[], usage=None)
    fake = FakeOpenAI([first, empty_search, second])
    monkeypatch.setattr(openai_api, "_client", lambda: fake)
    monkeypatch.setattr(pipeline, "is_mock", lambda: False)
    project = {"inputs": {"problem_statement": "NRI banking", "expected_outcome": "Needs"}, "plan": {}}
    found = pipeline.research(project, focus="all", files={}, max_searches=5)
    assert [item["url"] for item in found["evidence"]] == ["https://rbi.org.in/bulletin"]
    assert found["evidence"][0]["id"] == "E1" and found["evidence"][0]["quote_verified"] is False
    assert [item["url"] for item in found["dropped"]] == ["https://not-searched.example/page"]
    assert fake.calls[0]["tools"] == [{"type": "web_search", "search_context_size": "low"}]
    assert fake.calls[0]["include"] == ["web_search_call.action.sources"]
    assert "the context" in fake.calls[0]["instructions"] and "competitors" in fake.calls[1]["instructions"]
    assert "tools" not in fake.calls[2] and "pages_found" in fake.calls[2]["input"]


def test_the_ai_use_statement_names_the_service_that_was_used() -> None:
    assert pipeline.ai_tool({"usage": {"engines": ["openai"]}}) == "GPT (OpenAI)"
    assert pipeline.ai_tool({"usage": {"engines": ["claude"]}}) == "Claude (Anthropic)"
    assert pipeline.ai_tool({"usage": {"engines": ["claude", "openai"]}}) == "Claude (Anthropic) and GPT (OpenAI)"


def test_paper_reviews_use_openai_without_the_anthropic_key(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr("app.agents.structured.structured_call",
                        lambda **kwargs: calls.append(kwargs["name"]) or ({"verdicts": []}, "gpt-test"))
    monkeypatch.setattr(settings, "anthropic_api_key", "")
    monkeypatch.setattr(settings, "research_judge_provider", "auto")
    assert review_judge.claude_available() is False
    _answer, model = review_judge.structured(name="claim_verdicts", schema={}, instructions="", task={})
    assert model == "gpt-test" and calls == ["claim_verdicts"]

    # With a key, Claude is tried first; if it fails, the review still finishes on OpenAI.
    monkeypatch.setattr(settings, "anthropic_api_key", "sk-ant")

    def refused(**kwargs):
        raise review_judge.ClaudeError("HTTP 401")

    monkeypatch.setattr(review_judge, "claude_structured", refused)
    _answer, model = review_judge.structured(name="claim_verdicts", schema={}, instructions="", task={})
    assert model == "gpt-test" and len(calls) == 2


class ApiError(Exception):
    def __init__(self, message: str, status_code: int):
        super().__init__(message)
        self.status_code = status_code


class Flaky(FakeOpenAI):
    """Raises the given errors first, then answers."""

    def __init__(self, errors, replies):
        super().__init__(replies)
        self.errors = list(errors)

    def create(self, **kwargs):
        self.calls.append(dict(kwargs))
        if self.errors:
            raise self.errors.pop(0)
        return self.replies.pop(0)


def plan_reply():
    return NS(status="completed", output_text=json.dumps({"status": "needs_answers"}), output=[], usage=None)


def test_an_unsupported_option_or_a_timeout_is_retried(monkeypatch) -> None:
    keys(monkeypatch, anthropic="", openai="sk-openai")
    fake = Flaky([ApiError("Unknown parameter: include", 400)], [plan_reply()])
    monkeypatch.setattr(openai_api, "_client", lambda: fake)
    openai_api._create(input="x", include=["web_search_call.action.sources"])
    assert "include" in fake.calls[0] and "include" not in fake.calls[1]

    fake = Flaky([TimeoutError("Request timed out")], [plan_reply()])
    monkeypatch.setattr(openai_api, "_client", lambda: fake)
    monkeypatch.setattr(settings, "deep_research_openai_model", "gpt-5.5")
    openai_api._create(input="x")
    assert fake.calls[1]["reasoning"] == {"effort": "low"}


def test_failures_say_what_went_wrong(monkeypatch) -> None:
    keys(monkeypatch, anthropic="", openai="sk-openai")
    monkeypatch.setattr(openai_api.time, "sleep", lambda seconds: None)
    for error, words in ((ApiError("Rate limit reached", 429), "rate limit"), (ApiError("bad key", 401), "OPENAI_API_KEY"),
                         (ApiError("You exceeded your current quota (insufficient_quota)", 429), "no credit"),
                         (ApiError("web_search is not supported", 400), "web search")):
        monkeypatch.setattr(openai_api, "_client", lambda error=error: Flaky([error] * 6, []))
        with pytest.raises(claude_api.DeepResearchError, match=words):
            openai_api._create(input="x")


def test_the_rest_client_used_on_windows_is_understood(monkeypatch) -> None:
    """app/core/openai_client.py's REST fallback returns the JSON in `raw`, with no `output`."""
    keys(monkeypatch, anthropic="", openai="sk-openai")
    notes = 'Deposits reached $286.48 billion: "deposits of $286.48 billion" (RBI).'
    first = NS(status="completed", output_text=notes, raw={
        "output": [{"type": "web_search_call", "action": {"sources": [{"type": "url", "url": "https://rbi.org.in/b"}]}},
                   {"type": "message", "content": [{"type": "output_text", "text": notes, "annotations": [
                       {"type": "url_citation", "url": "https://rbi.org.in/b", "title": "RBI", "start_index": 0,
                        "end_index": len(notes)}]}]}],
        "usage": {"input_tokens": 100, "output_tokens": 50}})
    second = NS(status="completed", output_text=json.dumps({"evidence": [], "not_found": [], "conflicts": []}), raw={})
    fake = FakeOpenAI([first, NS(status="completed", output_text="", raw={"output": []}), second])
    monkeypatch.setattr(openai_api, "_client", lambda: fake)
    result = openai_api.run_stage(name="record_evidence", schema={}, system="s", task={}, web_search=True)
    assert "https://rbi.org.in/b" in result.pages and result.searches == 1
    assert result.usage["input_tokens"] == 100


def test_a_rate_limit_waits_and_retries_but_no_credit_does_not(monkeypatch) -> None:
    keys(monkeypatch, anthropic="", openai="sk-openai")
    waits = []
    monkeypatch.setattr(openai_api.time, "sleep", waits.append)
    fake = Flaky([ApiError("Rate limit reached for gpt-5.5. Please try again in 1.5s.", 429)], [plan_reply()])
    monkeypatch.setattr(openai_api, "_client", lambda: fake)
    openai_api._create(input="x")
    assert waits == [1.5] and len(fake.calls) == 2

    waits.clear()
    fake = Flaky([ApiError("insufficient_quota", 429)], [plan_reply()])
    monkeypatch.setattr(openai_api, "_client", lambda: fake)
    with pytest.raises(claude_api.DeepResearchError, match="no credit"):
        openai_api._create(input="x")
    assert waits == [] and len(fake.calls) == 1


def test_openai_research_is_split_into_small_searches() -> None:
    pieces = openai_api._research_pieces({"focus": "all", "brief": {"research_questions": [
        {"id": "RQ1", "text": "What do NRIs need?"}, {"id": "RQ2", "text": "Where do rivals leave gaps?"}]}})
    assert len(pieces) == 4 and pieces[1].startswith("RQ1") and "competitors" in pieces[-1]
    assert openai_api._research_pieces({"focus": "Add HDFC Bank"}) == ["Add HDFC Bank"]


# ---------------------------------------------------------------------------
# Gemini, the third choice
# ---------------------------------------------------------------------------

from app.agents.deep_research import gemini_api


@pytest.fixture(autouse=True)
def _earlier_engine(monkeypatch):
    """These tests cover the earlier engine, which still runs the projects that started on it."""
    from app.core.config import settings as _settings

    monkeypatch.setattr(_settings, "deep_research_engine", "legacy")



def test_the_order_is_claude_then_openai_then_gemini(monkeypatch) -> None:
    monkeypatch.setattr(settings, "deep_research_provider", "auto")
    monkeypatch.setattr(settings, "anthropic_api_key", "")
    monkeypatch.setattr(settings, "openai_api_key", "sk-openai")
    monkeypatch.setattr(settings, "gemini_api_key", "g-key")
    assert claude_api.engines() == ["openai", "gemini"]
    monkeypatch.setattr(settings, "openai_api_key", "")
    assert claude_api.engines() == ["gemini"]
    monkeypatch.setattr(settings, "deep_research_provider", "gemini")
    monkeypatch.setattr(settings, "openai_api_key", "sk-openai")
    assert claude_api.engines() == ["gemini"]


def test_a_rate_limit_message_that_links_to_billing_is_not_no_credit() -> None:
    limit = ApiError("Rate limit reached for gpt-5.5 on tokens per min. Increase it by adding a payment method at "
                     "https://platform.openai.com/account/billing", 429)
    assert openai_api._no_credit(limit) is False
    assert openai_api._no_credit(ApiError("You exceeded your current quota", 429)) is True


def test_openai_without_credit_moves_to_gemini(monkeypatch) -> None:
    monkeypatch.setattr(settings, "deep_research_provider", "auto")
    monkeypatch.setattr(settings, "anthropic_api_key", "")
    monkeypatch.setattr(settings, "openai_api_key", "sk-openai")
    monkeypatch.setattr(settings, "gemini_api_key", "g-key")
    monkeypatch.setattr(openai_api, "_client", lambda: Flaky([ApiError("insufficient_quota", 429)], []))
    sent = []
    monkeypatch.setattr(gemini_api, "_post", lambda body: sent.append(body) or {
        "candidates": [{"content": {"parts": [{"text": json.dumps({"status": "needs_answers"})}]}}]})
    result = claude_api.run_stage(name="record_plan", schema={"type": "object"}, system="plan", task={})
    assert result.engine == "gemini" and result.answer == {"status": "needs_answers"}
    assert sent[0]["generationConfig"]["responseMimeType"] == "application/json"


def test_gemini_research_marks_sources_and_uses_real_page_addresses(monkeypatch) -> None:
    monkeypatch.setattr(settings, "gemini_api_key", "g-key")
    text = "Deposits reached $286.48 billion in 2026. Rivals compete on fees."
    first_sentence = "Deposits reached $286.48 billion in 2026."
    redirect = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/abc"
    search_reply = {"candidates": [{"content": {"parts": [{"text": text}]}, "groundingMetadata": {
        "webSearchQueries": ["nri deposits 2026"],
        "groundingChunks": [{"web": {"uri": redirect, "title": "rbi.org.in"}}],
        "groundingSupports": [{"segment": {"startIndex": 0, "endIndex": len(first_sentence.encode()), "text": first_sentence},
                               "groundingChunkIndices": [0]}]}}]}
    empty_reply = {"candidates": [{"content": {"parts": [{"text": "Nothing more."}]}}]}
    evidence = {"evidence": [{"claim": "Deposits reached $286.48 billion", "source_text": "$286.48 billion", "url": "https://rbi.org.in/b",
                              "grade": "A"}], "not_found": [], "conflicts": []}
    replies = [search_reply, empty_reply, {"candidates": [{"content": {"parts": [{"text": json.dumps(evidence)}]}}]}]
    sent = []
    monkeypatch.setattr(gemini_api, "_post", lambda body: sent.append(body) or replies.pop(0))
    monkeypatch.setattr(gemini_api, "_real_url", lambda url: "https://rbi.org.in/b" if "vertexaisearch" in url else url)
    result = gemini_api.run_stage(name="record_evidence", schema={}, system="s", task={"focus": "all", "brief": {}},
                                  web_search=True)
    assert "https://rbi.org.in/b" in result.pages and result.searches == 1
    assert f"{first_sentence} [S1]" in result.notes
    assert sent[0]["tools"] == [{"google_search": {}}] and "tools" not in sent[2]
    pages = json.loads(sent[2]["contents"][0]["parts"][0]["text"])["pages_found"]
    assert pages == [{"id": "S1", "url": "https://rbi.org.in/b", "title": "rbi.org.in"}]
    assert result.answer["evidence"][0]["url"] == "https://rbi.org.in/b"


def test_the_ai_use_statement_names_gemini() -> None:
    assert pipeline.ai_tool({"usage": {"engines": ["openai", "gemini"]}}) == "GPT (OpenAI) and Gemini (Google)"


def test_an_answer_cut_off_at_the_length_limit_is_retried_with_more_room(monkeypatch) -> None:
    keys(monkeypatch, anthropic="", openai="sk-openai")
    monkeypatch.setattr(settings, "deep_research_openai_model", "gpt-5.5")
    cut = NS(status="incomplete", incomplete_details=NS(reason="max_output_tokens"), output_text='{"title": "Ax', output=[], usage=None)
    done = NS(status="completed", output_text=json.dumps({"title": "Axis Bank"}), output=[], usage=None)
    fake = FakeOpenAI([cut, done])
    monkeypatch.setattr(openai_api, "_client", lambda: fake)
    result = openai_api.run_stage(name="record_report", schema={}, system="write", task={}, max_tokens=32_000)
    assert result.answer == {"title": "Axis Bank"}
    assert fake.calls[0]["max_output_tokens"] == 16_000
    assert fake.calls[1]["max_output_tokens"] == 32_000 and fake.calls[1]["reasoning"] == {"effort": "low"}

    fake = FakeOpenAI([cut, cut, cut])
    monkeypatch.setattr(openai_api, "_client", lambda: fake)
    with pytest.raises(claude_api.DeepResearchError, match="too long"):
        openai_api.run_stage(name="record_report", schema={}, system="write", task={})
    assert [c["max_output_tokens"] for c in fake.calls] == [16_000, 32_000, 64_000]


def test_gemini_retries_an_answer_cut_off_at_the_length_limit(monkeypatch) -> None:
    monkeypatch.setattr(settings, "gemini_api_key", "g-key")
    limits = []
    replies = [{"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": '{"ti'}]}}]},
               {"candidates": [{"content": {"parts": [{"text": json.dumps({"title": "Axis Bank"})}]}}]}]

    def post(body):
        limits.append(body["generationConfig"]["maxOutputTokens"])
        return replies.pop(0)

    monkeypatch.setattr(gemini_api, "_post", post)
    result = gemini_api.run_stage(name="record_report", schema={}, system="write", task={}, max_tokens=16_000)
    assert result.answer == {"title": "Axis Bank"} and limits == [16_000, 32_000]
