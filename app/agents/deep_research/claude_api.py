"""Claude (Anthropic Messages API) for Deep Research: one stage = one tool call, optionally after
web searches.

With web search, Claude searches on Anthropic's side (tool `web_search_20250305`), writes the
facts it keeps with citations, then calls the stage's tool with its answer. Long turns can stop
with "pause_turn"; the response is sent back as is and Claude carries on. Every page the search
returned and every passage Claude cited is collected, so code can check that each evidence item
points at a page that was really found and quotes text that was really on it.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from app.core.config import settings

logger = logging.getLogger(__name__)

MESSAGES_URL = "https://api.anthropic.com/v1/messages"
API_VERSION = "2023-06-01"
RETRY_STATUS = (429, 500, 502, 503, 504, 529)


class DeepResearchError(RuntimeError):
    """A stage could not finish. The message is safe to show the student.

    `fallback` is True when another AI service could do the step instead (Claude unreachable,
    key refused, overloaded); False when the step itself was the problem (answer too long)."""

    def __init__(self, message: str, *, fallback: bool = True):
        super().__init__(message)
        self.fallback = fallback


@dataclass
class StageResult:
    answer: dict
    model: str
    searches: int = 0
    pages: dict[str, dict] = field(default_factory=dict)  # url -> {title, page_age}
    cited: dict[str, list[str]] = field(default_factory=dict)  # url -> passages Claude cited
    notes: str = ""  # the text Claude wrote before answering (with the cited facts)
    usage: dict = field(default_factory=dict)
    engine: str = "claude"  # "claude" or "openai"


def _post(body: dict) -> dict:
    data = json.dumps(body).encode("utf-8")
    last: Exception | None = None
    for attempt in range(3):
        request = urllib.request.Request(MESSAGES_URL, data=data, method="POST", headers={
            "x-api-key": settings.anthropic_api_key,
            "anthropic-version": API_VERSION,
            "content-type": "application/json",
        })
        try:
            with urllib.request.urlopen(request, timeout=settings.deep_research_timeout_seconds) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            last = exc
            try:
                detail = exc.read().decode("utf-8", "replace")[:300]
            except OSError:
                detail = ""
            logger.warning("Claude HTTP %s: %s", exc.code, detail)
            if exc.code not in RETRY_STATUS:
                break
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            last = exc
        time.sleep(4 * (attempt + 1))
    if isinstance(last, urllib.error.HTTPError) and last.code in (401, 403):
        raise DeepResearchError("Deep Research is not set up correctly on the server (Anthropic key refused).")
    if isinstance(last, urllib.error.HTTPError) and last.code == 400:
        raise DeepResearchError("Deep Research could not run this step. Please try again.")
    raise DeepResearchError("Deep Research is busy or unreachable just now. Please try again in a few minutes.")


ENGINES = ("claude", "openai", "gemini")


def engines() -> list[str]:
    """The AI services Deep Research may use, in the order it tries them.

    DEEP_RESEARCH_PROVIDER=auto (default): Claude (ANTHROPIC_API_KEY), then OpenAI
    (OPENAI_API_KEY), then Gemini (GEMINI_API_KEY), whichever keys are set; a step that one
    cannot do (no credit, rate limit, unreachable) moves to the next. "anthropic", "openai" or
    "gemini" use only that one."""
    keys = {"claude": settings.anthropic_api_key, "openai": settings.openai_api_key, "gemini": settings.gemini_api_key}
    choice = (settings.deep_research_provider or "auto").strip().lower()
    choice = {"anthropic": "claude", "gpt": "openai", "google": "gemini"}.get(choice, choice)
    if choice in ENGINES:
        return [choice] if keys[choice] else []
    return [engine for engine in ENGINES if keys[engine]]


def provider() -> str:
    """The service Deep Research tries first ("" when no key is set)."""
    found = engines()
    return found[0] if found else ""


def run_stage(*, name: str, schema: dict, system: str, task: dict, web_search: bool = False,
              max_searches: int = 0, max_tokens: int = 16_000) -> StageResult:
    """Run one stage on the first service that can do it."""
    from app.agents.deep_research import gemini_api, openai_api

    order = engines()
    if not order:
        raise DeepResearchError("Deep Research needs an AI key on the server (Anthropic, OpenAI or Gemini). "
                                "Please ask your administrator.", fallback=False)
    kwargs = {"name": name, "schema": schema, "system": system, "task": task, "web_search": web_search,
              "max_searches": max_searches, "max_tokens": max_tokens}
    runners = {"claude": _run_claude, "openai": openai_api.run_stage, "gemini": gemini_api.run_stage}
    last: DeepResearchError | None = None
    for position, engine in enumerate(order):
        try:
            return runners[engine](**kwargs)
        except DeepResearchError as exc:
            last = exc
            if not exc.fallback or position == len(order) - 1:
                raise
            logger.warning("%s could not run %s (%s); trying %s.", engine, name, exc, order[position + 1])
    raise last or DeepResearchError("Deep Research could not run this step. Please try again.")


def _run_claude(*, name: str, schema: dict, system: str, task: dict, web_search: bool = False,
                max_searches: int = 0, max_tokens: int = 16_000) -> StageResult:
    """Run one stage on Claude and return the input it gave its tool."""
    if not settings.anthropic_api_key:
        raise DeepResearchError("Deep Research needs an Anthropic API key on the server.")
    model = settings.deep_research_model or settings.anthropic_model
    tools: list[dict] = [{
        "name": name,
        "description": "Return the complete answer of this step through this tool, filling every field.",
        "input_schema": schema,
    }]
    if web_search:
        tools.insert(0, {"type": "web_search_20250305", "name": "web_search", "max_uses": max(1, max_searches)})
    messages: list[dict] = [{"role": "user", "content": json.dumps(task, ensure_ascii=False)}]
    result = StageResult(answer={}, model=model)
    forced = not web_search
    nudges = 0
    for _turn in range(12):
        body = {"model": model, "max_tokens": max_tokens, "system": system, "messages": messages, "tools": tools,
                "tool_choice": {"type": "tool", "name": name} if forced else {"type": "auto"}}
        payload = _post(body)
        _collect(payload, result)
        content = payload.get("content") or []
        for block in content:
            if block.get("type") == "tool_use" and block.get("name") == name and isinstance(block.get("input"), dict):
                result.answer = block["input"]
                return result
        stop = payload.get("stop_reason")
        if stop == "max_tokens":
            raise DeepResearchError("This step ran out of room. Try a narrower question or a lower word limit.",
                                    fallback=False)
        messages.append({"role": "assistant", "content": content})
        if stop == "pause_turn":
            continue  # the search loop paused; send the turn back so Claude carries on
        nudges += 1
        if nudges > 2:
            break
        messages.append({"role": "user", "content": f"Now call the {name} tool with the complete answer."})
        forced = True
    raise DeepResearchError("Deep Research did not return an answer for this step. Please try again.")


def _collect(payload: dict, result: StageResult) -> None:
    usage = payload.get("usage") or {}
    for key in ("input_tokens", "output_tokens"):
        result.usage[key] = result.usage.get(key, 0) + int(usage.get(key) or 0)
    result.searches += int((usage.get("server_tool_use") or {}).get("web_search_requests") or 0)
    for block in payload.get("content") or []:
        kind = block.get("type")
        if kind == "web_search_tool_result":
            items = block.get("content")
            if isinstance(items, dict):  # an error such as max_uses_exceeded, inside a 200 response
                logger.info("Web search returned %s", items.get("error_code"))
                continue
            for item in items or []:
                url = str(item.get("url") or "")
                if url:
                    result.pages.setdefault(url, {"title": item.get("title") or url, "page_age": item.get("page_age") or ""})
        elif kind == "text":
            result.notes += (block.get("text") or "")
            for citation in block.get("citations") or []:
                url = str(citation.get("url") or "")
                passage = str(citation.get("cited_text") or "")
                if url and passage:
                    result.cited.setdefault(url, []).append(passage)
                    result.pages.setdefault(url, {"title": citation.get("title") or url, "page_age": ""})
