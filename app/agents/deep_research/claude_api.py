"""Claude (Anthropic Messages API) for Deep Research: one stage = one forced tool call.

Research (web search, tool `web_search_20250305`) runs as several short conversations, one per
part of the brief, each with a few searches; Claude writes cited notes, and every page the search
returned and every passage Claude cited is collected. A last call, without web search, turns the
notes into evidence, copying each address from the list of pages found, so code can check that
each fact points at a page that was really found and quotes text that was really on it.

Short conversations keep cost down: search results are billed as input again at every later
step of the same conversation. Steps that do not write the report use the cheaper
DEEP_RESEARCH_LIGHT_MODEL. Long turns can stop with "pause_turn"; they are sent back as they are.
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


class ModelUnavailable(DeepResearchError):
    """The account cannot use the model asked for (HTTP 404)."""


def _post(body: dict) -> dict:
    data = json.dumps(body).encode("utf-8")
    last: Exception | None = None
    detail = ""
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
                detail = exc.read().decode("utf-8", "replace")[:500]
            except OSError:
                detail = ""
            logger.warning("Claude HTTP %s (%s): %s", exc.code, body.get("model"), detail)
            if exc.code not in RETRY_STATUS:
                break
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            last = exc
            logger.warning("Claude unreachable (%s): %s", body.get("model"), exc)
        time.sleep(4 * (attempt + 1))
    code = last.code if isinstance(last, urllib.error.HTTPError) else 0
    if code in (401, 403):
        raise DeepResearchError("Deep Research is not set up correctly on the server (Anthropic key refused).")
    if code == 404:
        raise ModelUnavailable(f"The Claude model {body.get('model')} is not available to this account.")
    if code == 400 and "credit" in detail.lower():
        raise DeepResearchError("The Anthropic account has no credit left.")
    if code == 400:
        raise DeepResearchError("Deep Research could not run this step. Please try again.")
    raise DeepResearchError("Deep Research is busy or unreachable just now. Please try again in a few minutes.")


def _send(body: dict) -> dict:
    """One request; a cheaper model the account cannot use is replaced by the main model."""
    try:
        return _post(body)
    except ModelUnavailable:
        main = settings.deep_research_model or settings.anthropic_model
        if body.get("model") == main:
            raise
        logger.warning("Claude model %s is not available; using %s instead.", body.get("model"), main)
        body["model"] = main
        return _post(body)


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
              max_searches: int = 0, max_tokens: int = 16_000, light: bool = False) -> StageResult:
    """Run one stage on the first service that can do it.

    light=True marks a step that does not write the report (searching, editing, checking,
    suggestions): on Claude it uses the cheaper DEEP_RESEARCH_LIGHT_MODEL."""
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
            if engine == "claude":
                return _run_claude(**kwargs, light=light or web_search)
            return runners[engine](**kwargs)
        except DeepResearchError as exc:
            last = exc
            if not exc.fallback or position == len(order) - 1:
                raise
            logger.warning("%s could not run %s (%s); trying %s.", engine, name, exc, order[position + 1])
    raise last or DeepResearchError("Deep Research could not run this step. Please try again.")


def model_for(light: bool) -> str:
    main = settings.deep_research_model or settings.anthropic_model
    return (settings.deep_research_light_model or main) if light else main


def _search_tool(max_uses: int) -> dict:
    tool = {"type": "web_search_20250305", "name": "web_search", "max_uses": max(1, max_uses)}
    country = (settings.deep_research_search_country or "").strip().upper()
    if len(country) == 2:
        tool["user_location"] = {"type": "approximate", "country": country}
    return tool


def _run_claude(*, name: str, schema: dict, system: str, task: dict, web_search: bool = False,
                max_searches: int = 0, max_tokens: int = 16_000, light: bool = False) -> StageResult:
    """Run one stage on Claude and return the input it gave its tool."""
    if not settings.anthropic_api_key:
        raise DeepResearchError("Deep Research needs an Anthropic API key on the server.")
    if web_search:
        return _research(name=name, schema=schema, system=system, task=task, max_searches=max_searches,
                         max_tokens=max_tokens)
    result = StageResult(answer={}, model=model_for(light))
    result.answer = _call_tool(result, name=name, schema=schema, system=system,
                               content=json.dumps(task, ensure_ascii=False), max_tokens=max_tokens)
    return result


def _call_tool(result: StageResult, *, name: str, schema: dict, system: str, content: str, max_tokens: int) -> dict:
    """One forced call of the stage's tool (no web search). Returns the tool's input."""
    body = {"model": result.model, "max_tokens": max_tokens, "system": system,
            "messages": [{"role": "user", "content": content}],
            "tools": [{"name": name, "description": "Return the complete answer of this step through this tool, "
                                                    "filling every field.", "input_schema": schema}],
            "tool_choice": {"type": "tool", "name": name}}
    payload = _send(body)
    result.model = body["model"]
    _collect(payload, result)
    for block in payload.get("content") or []:
        if block.get("type") == "tool_use" and block.get("name") == name:
            answer = block.get("input")
            if isinstance(answer, str):  # rarely the whole input arrives as JSON text
                try:
                    answer = json.loads(answer)
                except ValueError:
                    answer = None
            if isinstance(answer, dict):
                return _unstring(answer)
    if payload.get("stop_reason") == "max_tokens":
        raise DeepResearchError("This step ran out of room. Try a narrower question or a lower word limit.",
                                fallback=False)
    raise DeepResearchError("Deep Research did not return an answer for this step. Please try again.")


def _unstring(answer: dict) -> dict:
    """Lists or objects that came back as JSON text are turned back into lists and objects."""
    fixed = {}
    for key, value in answer.items():
        if isinstance(value, str) and value[:1] in "[{":
            try:
                value = json.loads(value)
            except ValueError:
                pass
        fixed[key] = value
    return fixed


def research_pieces(task: dict) -> list[str]:
    """What each small search covers: the change being made, or the context, each research
    question, and competitors and studies."""
    focus = str(task.get("focus") or "all")
    if focus != "all":
        return [focus[:400]]
    brief = task.get("brief") or {}
    pieces = [("the context: the organisation, its market, recent figures, and the laws and regulator rules that "
               "apply (from the regulator's own website)")]
    pieces += [f"{q.get('id', 'RQ')}: {q.get('text', '')}"[:300] for q in brief.get("research_questions") or []
               if isinstance(q, dict) and q.get("text")]
    pieces.append("competitors, substitutes and existing solutions, and published studies on this problem")
    return pieces[:settings.deep_research_research_pieces]


def _research(*, name: str, schema: dict, system: str, task: dict, max_searches: int, max_tokens: int) -> StageResult:
    """Search in several short conversations, then write the evidence from the notes.

    Each piece starts a fresh conversation with a few searches, so search results do not pile
    up in one long context (every search result is billed again at each later step of the same
    conversation). The final pass sees only the cited notes and the list of pages found, and
    copies its addresses from that list, so each fact can be traced to a page."""
    result = StageResult(answer={}, model=model_for(True))
    pieces = research_pieces(task)
    per_piece = max(2, (max_searches or 12) // max(1, len(pieces)))
    context = {k: task.get(k) for k in ("brief", "today", "existing_evidence") if k in task}
    sections: list[str] = []
    for number, piece in enumerate(pieces, start=1):
        prompt = (system + "\n\nNOTES STEP. Research only this part now, with web search: " + piece + ". "
                  f"Use at most {per_piece} searches. Prefer official and primary sources. For every fact you keep, "
                  "write one short sentence with the figure or rule in it, citing the page you read. Do not write "
                  "JSON and do not call any other tool.")
        before = len(result.notes)
        try:
            _search_turn(result, system=prompt, content=json.dumps(context, ensure_ascii=False), max_uses=per_piece)
        except DeepResearchError:
            if number == 1:
                raise  # nothing found yet: let the next AI service try
            logger.warning("Claude research piece %d of %d failed; keeping the earlier pieces.", number, len(pieces))
            continue
        sections.append(f"## Part {number}: {piece}\n{result.notes[before:].strip()}")
    if not result.pages:
        raise DeepResearchError("The web search returned no pages.")
    pages = [{"url": url, "title": page.get("title", ""), "page_age": page.get("page_age", "")}
             for url, page in result.pages.items()]
    second = {**task, "research_notes": "\n\n".join(sections)[:60_000], "pages_found": pages[:120]}
    instructions = (system + "\n\nEVIDENCE STEP. Turn research_notes into the answer. Use only facts in the notes "
                    "and student_files. url must be copied character for character from pages_found (or file:F1 for "
                    "a student file). source_text must be a passage shown in the notes after \"quote:\" for that "
                    "page, copied exactly. Keep at most " + str(settings.deep_research_max_evidence_items) +
                    " facts: the ones the brief needs most.")
    result.answer = _call_tool(result, name=name, schema=schema, system=instructions,
                               content=json.dumps(second, ensure_ascii=False), max_tokens=max_tokens)
    return result


def _search_turn(result: StageResult, *, system: str, content: str, max_uses: int) -> None:
    """One research conversation with web search only; its cited text is added to result.notes."""
    messages: list[dict] = [{"role": "user", "content": content}]
    for _turn in range(8):
        body = {"model": result.model, "max_tokens": settings.deep_research_piece_tokens, "system": system,
                "messages": messages, "tools": [_search_tool(max_uses)]}
        payload = _send(body)
        result.model = body["model"]
        _collect(payload, result)
        if payload.get("stop_reason") != "pause_turn":
            return  # end_turn, or max_tokens with the notes written so far
        messages = messages + [{"role": "assistant", "content": payload.get("content") or []}]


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
                    # The notes carry each cited passage and its page, for the evidence step.
                    result.notes += f' [source: {url} | quote: "{passage.strip()}"]'
            if block.get("citations"):
                result.notes += "\n"
