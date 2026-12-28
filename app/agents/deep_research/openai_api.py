"""OpenAI for Deep Research when no Anthropic key is set (or Claude cannot be reached).

Same stages, prompts and JSON schemas as Claude. A stage without web search is one Responses API
call with a JSON schema. A stage with web search (the researcher) takes two calls, because the
search's citations are often missing when the answer is forced into JSON:
  1. search and write the facts as text, each with its citation (sources and citations collected);
  2. turn those notes into the stage's JSON, using only the pages the search really returned.
OpenAI does not return the text of the pages it read, so evidence found this way is marked
"quote not checked against the page"; the code checks still require every cited page to be one
the search returned.
"""

from __future__ import annotations

import json
import logging
import re
import time

from app.agents.deep_research.claude_api import DeepResearchError, StageResult, engines
from app.core.config import settings

logger = logging.getLogger(__name__)


def available() -> bool:
    return bool(settings.openai_api_key)


def _client():
    from app.agents.llm import create_openai_client

    return create_openai_client(api_key=settings.openai_api_key)


def _status(exc: Exception) -> int:
    code = getattr(exc, "status_code", None)
    if isinstance(code, int):
        return code
    match = re.search(r"\((\d{3})\)", str(exc))  # the REST client: "OpenAI request failed (400): ..."
    return int(match.group(1)) if match else 0


def _no_credit(exc: Exception) -> bool:
    """OpenAI's own error code for an account with no credit or a reached budget. (Rate-limit
    messages often mention the billing page too, so the word "billing" alone means nothing.)"""
    code = getattr(exc, "code", None)
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        code = code or (body.get("error") or body).get("code")
    text = str(exc).lower()
    return code == "insufficient_quota" or "insufficient_quota" in text or "exceeded your current quota" in text


def _retry_after(exc: Exception, *, default: float) -> float:
    """Seconds to wait before retrying a 429, from the response headers or the message."""
    headers = getattr(getattr(exc, "response", None), "headers", None) or {}
    try:
        value = float(headers.get("retry-after") or 0)
    except (TypeError, ValueError, AttributeError):
        value = 0
    if not value:
        match = re.search(r"try again in ([\d.]+)\s*(ms|s)", str(exc).lower())
        if match:
            value = float(match.group(1)) / (1000 if match.group(2) == "ms" else 1)
    return min(max(value or default, 1.0), settings.deep_research_openai_max_wait_seconds)


def _explain(exc: Exception) -> str:
    """A message the person can act on (the full error is in the server log)."""
    text = str(exc).lower()
    code = _status(exc)
    if "timed out" in text or "timeout" in type(exc).__name__.lower():
        return "The research took longer than the AI service allows. Please try again; it usually works the second time."
    if code == 401:
        return "The OpenAI key on the server was refused. Please ask your administrator to check OPENAI_API_KEY."
    if code == 429 and _no_credit(exc):
        return ("The OpenAI account has no credit left (or has reached its monthly budget). Ask your administrator to "
                "add credit or raise the budget under Billing at platform.openai.com, then try again.")
    if code == 429:
        return ("The OpenAI account's rate limit was reached, even after waiting. Try again in a few minutes. If it keeps "
                "happening, the account's usage tier is low: adding credit at platform.openai.com raises the limit.")
    if code == 400 and "web_search" in text:
        return "OpenAI web search is not available for this model or account. Ask your administrator to check OPENAI_MODEL."
    if code == 400:
        return "The AI service did not accept this step. Please try again; if it keeps failing, tell your administrator."
    return "Deep Research could not reach the AI service just now. Please try again."


def _create(*, allow_long: bool = False, **kwargs):
    model = settings.deep_research_openai_model or settings.openai_model
    kwargs["model"] = model
    kwargs["store"] = False
    # OpenAI counts the requested answer length against the tokens-per-minute limit, so keep it
    # modest; only a retry after a cut-off answer (allow_long) asks for more.
    if kwargs.get("max_output_tokens") and not allow_long:
        kwargs["max_output_tokens"] = min(kwargs["max_output_tokens"], settings.deep_research_openai_max_output_tokens)
    if model.startswith(("gpt-5", "o")):
        kwargs.setdefault("reasoning", {"effort": settings.deep_research_openai_reasoning_effort})
    for attempt in range(5):
        try:
            return _client().responses.create(**kwargs), model
        except Exception as exc:
            logger.warning("OpenAI Deep Research call failed (attempt %d): %s: %s", attempt + 1, type(exc).__name__,
                           str(exc)[:500])
            text, code = str(exc).lower(), _status(exc)
            no_credit = _no_credit(exc)
            # With another service to move to, wait once; otherwise wait up to four times.
            patient = 4 if len(engines()) <= 1 else 1
            if code == 429 and not no_credit and attempt < patient:
                # Too many tokens this minute: wait as long as OpenAI asks (or 20 s, 40 s, 60 s), then retry.
                time.sleep(_retry_after(exc, default=20 * (attempt + 1)))
                continue
            if code == 400 and "search_context_size" in text:
                for tool in kwargs.get("tools") or []:
                    tool.pop("search_context_size", None)
                continue
            if code == 400 and "include" in text and "include" in kwargs:
                kwargs.pop("include")  # an older API version: search without the source list
                continue
            if ("timed out" in text or "timeout" in type(exc).__name__.lower()) and attempt == 0:
                kwargs["reasoning"] = {"effort": "low"}  # a lighter second try
                continue
            if code in (500, 502, 503, 504) and attempt == 0:
                continue
            raise DeepResearchError(_explain(exc)) from exc
    raise DeepResearchError("Deep Research could not reach the AI service just now. Please try again.")


def _get(obj, key: str, default=None):
    """Read a field from an SDK object, a dict (the REST client's raw JSON) or a namespace."""
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _output(response) -> list:
    raw = getattr(response, "raw", None)  # app/core/openai_client.py's REST fallback keeps the JSON here
    if isinstance(raw, dict):
        return raw.get("output") or []
    return _get(response, "output") or []


def _cut_off(response) -> bool:
    """True when OpenAI stopped the answer at the length limit (reasoning counts towards it)."""
    if _get(response, "status") != "incomplete":
        return False
    details = _get(response, "incomplete_details") or {}
    return (_get(details, "reason") or "max_output_tokens") == "max_output_tokens"


def _json_answer(*, max_output_tokens: int, **kwargs):
    """A JSON call that, when the answer is cut off at the length limit, tries again with a larger
    limit and lighter reasoning (twice at most)."""
    limit = min(max_output_tokens, settings.deep_research_openai_max_output_tokens)
    response, model = _create(max_output_tokens=limit, **kwargs)
    for _attempt in range(2):
        if not _cut_off(response):
            break
        limit = min(limit * 2, settings.deep_research_openai_retry_max_output_tokens)
        logger.info("OpenAI answer cut off at the length limit; trying again with %d tokens and low reasoning", limit)
        response, model = _create(max_output_tokens=limit, allow_long=True, reasoning={"effort": "low"}, **kwargs)
    return response, model


def _parse(response) -> dict:
    if getattr(response, "status", None) == "incomplete":
        raise DeepResearchError("This step was still too long for the AI service after two retries. Try a lower "
                                "word limit (change the brief), then try again.")
    try:
        value = json.loads(response.output_text)
    except (TypeError, json.JSONDecodeError) as exc:
        raise DeepResearchError("Deep Research returned an unreadable answer for this step. Please try again.") from exc
    if not isinstance(value, dict):
        raise DeepResearchError("Deep Research returned an unreadable answer for this step. Please try again.")
    return value


def _usage(result: StageResult, response) -> None:
    raw = getattr(response, "raw", None)
    usage = raw.get("usage") if isinstance(raw, dict) else _get(response, "usage")
    if not usage:
        return
    for key in ("input_tokens", "output_tokens"):
        result.usage[key] = result.usage.get(key, 0) + int(_get(usage, key, 0) or 0)


def _json_format(name: str, schema: dict) -> dict:
    # Not "strict": the stage schemas leave some fields optional, as the Claude tools do.
    return {"format": {"type": "json_schema", "name": name, "schema": schema, "strict": False}}


def _collect(response, result: StageResult) -> None:
    """Pages the search returned (action.sources), and the sentences the citations support."""
    for item in _output(response):
        kind = _get(item, "type", "")
        if kind == "web_search_call":
            result.searches += 1
            for source in _get(_get(item, "action") or {}, "sources") or []:
                url = str(_get(source, "url", "") or "")
                if url:
                    result.pages.setdefault(url, {"title": url, "page_age": ""})
        elif kind == "message":
            for content in _get(item, "content") or []:
                text = _get(content, "text", "") or ""
                result.notes += text
                for note in _get(content, "annotations") or []:
                    if _get(note, "type", "") != "url_citation":
                        continue
                    url = str(_get(note, "url", "") or "")
                    if not url:
                        continue
                    result.pages[url] = {"title": _get(note, "title", "") or url, "page_age": ""}
                    start, end = _get(note, "start_index"), _get(note, "end_index")
                    if isinstance(start, int) and isinstance(end, int) and end > start:
                        sentence_start = text.rfind("\n", 0, start) + 1
                        result.cited.setdefault(url, []).append(text[sentence_start:end])
    if not result.notes:
        result.notes = getattr(response, "output_text", "") or ""


def _research_pieces(task: dict) -> list[str]:
    """What each small search covers: the change being made, or the brief's research questions."""
    focus = str(task.get("focus") or "all")
    if focus != "all":
        return [focus[:400]]
    brief = task.get("brief") or {}
    pieces = ["the context: the organisation, its market, recent figures and the rules that apply"]
    pieces += [f"{q.get('id', 'RQ')}: {q.get('text', '')}"[:300] for q in brief.get("research_questions") or [] if q.get("text")]
    pieces.append("competitors, substitutes and existing solutions, and published studies on this problem")
    return pieces[:6]


def run_stage(*, name: str, schema: dict, system: str, task: dict, web_search: bool = False,
              max_searches: int = 0, max_tokens: int = 16_000) -> StageResult:
    if not available():
        raise DeepResearchError("Deep Research needs an AI key on the server (Anthropic or OpenAI). "
                                "Please ask your administrator.")
    result = StageResult(answer={}, model="")
    body = json.dumps(task, ensure_ascii=False)
    if web_search:
        # Several small searches instead of one large one, so accounts with a low tokens-per-minute
        # limit still finish: one piece per research question, plus context and competitors.
        pieces = _research_pieces(task)
        per_piece = max(2, (max_searches or 12) // max(1, len(pieces)))
        for number, piece in enumerate(pieces, start=1):
            notes_prompt = (
                system + "\n\nFIRST PASS. Research only this part now, with web search: " + piece + ". Write every "
                "fact you keep as one line: the fact, the exact passage from the page in quotation marks (with its "
                f"number), the publisher, the date, and the citation. Use at most {per_piece} searches. Do not write JSON."
            )
            tool = {"type": "web_search", "search_context_size": settings.deep_research_openai_search_context}
            response, model = _create(instructions=notes_prompt, input=body, tools=[tool],
                                      include=["web_search_call.action.sources"],
                                      max_output_tokens=settings.deep_research_openai_piece_tokens)
            before = len(result.notes)
            _collect(response, result)
            result.notes = result.notes[:before] + f"\n\n## Part {number}: {piece}\n" + result.notes[before:]
            _usage(result, response)
        if not result.notes.strip() or not result.pages:
            raise DeepResearchError("The research found no usable sources for this question. Try wording it differently.",
                                    fallback=False)
        pages = [{"url": url, "title": page.get("title", "")} for url, page in result.pages.items()]
        second = {**task, "research_notes": result.notes[:40_000], "pages_found": pages[:80]}
        response, model = _json_answer(
            instructions=system + "\n\nSECOND PASS. Turn research_notes into the answer. Use only facts in the notes "
                                  "and only URLs listed in pages_found. Copy each quoted passage into source_text, "
                                  "keeping it under 300 characters. Keep at most "
                                  f"{settings.deep_research_max_evidence_items} facts: the ones the brief needs most.",
            input=json.dumps(second, ensure_ascii=False), text=_json_format(name, schema), max_output_tokens=max_tokens)
    else:
        response, model = _json_answer(instructions=system, input=body, text=_json_format(name, schema),
                                       max_output_tokens=max_tokens)
    _usage(result, response)
    result.answer = _parse(response)
    result.model = model
    result.engine = "openai"
    return result
