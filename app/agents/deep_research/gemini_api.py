"""Gemini for Deep Research: the third choice, after Claude and OpenAI (GEMINI_API_KEY).

Same stages, prompts and JSON schemas. The researcher searches with Grounding with Google Search
in small pieces (one per research question, plus context and competitors), writing the facts as
text; a second call turns the notes into the stage's JSON. Google returns its sources as
redirect links (vertexaisearch.cloud.google.com/grounding-api-redirect/...) titled with the
site's name; each is followed once to the real page address, so references show real URLs.
Gemini does not return the text of the pages it read, so quotes are marked unchecked, as on OpenAI.
"""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from app.agents.deep_research.claude_api import DeepResearchError, StageResult
from app.core.config import settings

logger = logging.getLogger(__name__)
ROOT = "https://generativelanguage.googleapis.com/v1beta"
REDIRECT_HOST = "vertexaisearch.cloud.google.com"


def available() -> bool:
    return bool(settings.gemini_api_key)


def model_name() -> str:
    return settings.deep_research_gemini_model or settings.gemini_locator_model


def _post(body: dict) -> dict:
    model = model_name()
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    last: Exception | None = None
    for attempt in range(4):
        request = urllib.request.Request(f"{ROOT}/models/{model}:generateContent", data=data, method="POST",
                                         headers={"Content-Type": "application/json",
                                                  "x-goog-api-key": settings.gemini_api_key or ""})
        try:
            with urllib.request.urlopen(request, timeout=settings.deep_research_timeout_seconds) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            last = exc
            try:
                detail = exc.read().decode("utf-8", "replace")[:500]
            except OSError:
                detail = ""
            logger.warning("Gemini Deep Research call failed (attempt %d): HTTP %s %s", attempt + 1, exc.code, detail)
            if exc.code == 400 and "responseJsonSchema" in detail and "responseJsonSchema" in (body.get("generationConfig") or {}):
                body["generationConfig"].pop("responseJsonSchema")  # an older model: plain JSON mode
                data = json.dumps(body, ensure_ascii=False).encode("utf-8")
                continue
            if exc.code in (429, 500, 502, 503, 504) and attempt < 3:
                time.sleep(min(15 * (attempt + 1), settings.deep_research_openai_max_wait_seconds))
                continue
            break
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            last = exc
            logger.warning("Gemini Deep Research call failed (attempt %d): %s", attempt + 1, exc)
            if attempt < 1:
                continue
            break
    code = getattr(last, "code", 0)
    if code in (401, 403):
        raise DeepResearchError("The Gemini key on the server was refused. Please ask your administrator to check GEMINI_API_KEY.")
    if code == 429:
        raise DeepResearchError("The Gemini account has reached its rate limit or quota. Please try again in a few minutes.")
    if code == 404:
        raise DeepResearchError(f"The Gemini model {model} was not found. Ask your administrator to set DEEP_RESEARCH_GEMINI_MODEL.")
    raise DeepResearchError("Deep Research could not reach the AI service just now. Please try again.")


def _text(payload: dict) -> str:
    candidates = payload.get("candidates") or []
    if not candidates:
        reason = (payload.get("promptFeedback") or {}).get("blockReason")
        raise DeepResearchError(f"Gemini returned no answer{f' ({reason})' if reason else ''}. Please try again.")
    if candidates[0].get("finishReason") == "MAX_TOKENS":
        raise CutOff("This step was still too long for the AI service. Try a lower word limit (change the brief).")
    return "".join(part.get("text", "") for part in (candidates[0].get("content") or {}).get("parts") or []
                   if not part.get("thought"))


class CutOff(DeepResearchError):
    """The answer stopped at the length limit."""


def _usage(result: StageResult, payload: dict) -> None:
    usage = payload.get("usageMetadata") or {}
    result.usage["input_tokens"] = result.usage.get("input_tokens", 0) + int(usage.get("promptTokenCount") or 0)
    result.usage["output_tokens"] = result.usage.get("output_tokens", 0) + int(usage.get("candidatesTokenCount") or 0)


def _real_url(url: str) -> str:
    """Follow Google's grounding redirect once to the page's own address."""
    if REDIRECT_HOST not in url:
        return url

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    opener = urllib.request.build_opener(NoRedirect)
    try:
        opener.open(urllib.request.Request(url, method="HEAD"), timeout=8)
    except urllib.error.HTTPError as exc:
        location = exc.headers.get("Location") if exc.headers else None
        if exc.code in (301, 302, 303, 307, 308) and location:
            return location
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        pass
    return url


def _collect(payload: dict, text: str, result: StageResult, real: dict[str, str], ids: dict[str, str]) -> str:
    """Record the pages Google returned and mark each supported sentence with its source, as
    [S3]. Google gives the sentence positions as byte offsets in the UTF-8 text."""
    candidate = (payload.get("candidates") or [{}])[0]
    metadata = candidate.get("groundingMetadata") or {}
    result.searches += len(metadata.get("webSearchQueries") or [])
    chunks = []
    for chunk in metadata.get("groundingChunks") or []:
        web = chunk.get("web") or {}
        chunks.append((str(web.get("uri") or ""), web.get("title") or ""))
    todo = list(dict.fromkeys(url for url, _title in chunks if url and url not in real))
    if todo:
        with ThreadPoolExecutor(max_workers=6) as pool:
            for url, resolved in zip(todo, pool.map(_real_url, todo), strict=True):
                real[url] = resolved
    for url, title in chunks:
        if url:
            page = real.get(url, url)
            result.pages.setdefault(page, {"title": title or page, "page_age": ""})
            ids.setdefault(page, f"S{len(ids) + 1}")
    raw = text.encode("utf-8")
    marks: dict[int, list[str]] = {}
    for support in metadata.get("groundingSupports") or []:
        segment = support.get("segment") or {}
        sentence = segment.get("text") or ""
        refs = []
        for index in support.get("groundingChunkIndices") or []:
            if 0 <= index < len(chunks) and chunks[index][0]:
                page = real.get(chunks[index][0], chunks[index][0])
                refs.append(ids[page])
                if sentence:
                    result.cited.setdefault(page, []).append(sentence)
        end = segment.get("endIndex")
        if refs and isinstance(end, int) and 0 <= end <= len(raw):
            marks.setdefault(end, []).extend(refs)
    for end in sorted(marks, reverse=True):
        label = " [" + ", ".join(dict.fromkeys(marks[end])) + "]"
        raw = raw[:end] + label.encode("utf-8") + raw[end:]
    return raw.decode("utf-8", "replace")


def _json(text: str) -> dict:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    try:
        value = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise DeepResearchError("Deep Research returned an unreadable answer for this step. Please try again.") from exc
    if not isinstance(value, dict):
        raise DeepResearchError("Deep Research returned an unreadable answer for this step. Please try again.")
    return value


def _json_call(system: str, task: dict, schema: dict, max_tokens: int, result: StageResult) -> dict:
    body = {
        "systemInstruction": {"parts": [{"text": system + "\n\nAnswer with one JSON object that follows the schema."}]},
        "contents": [{"role": "user", "parts": [{"text": json.dumps(task, ensure_ascii=False)}]}],
        "generationConfig": {"responseMimeType": "application/json", "responseJsonSchema": schema,
                             "maxOutputTokens": max_tokens},
    }
    for attempt in range(3):
        payload = _post(body)
        _usage(result, payload)
        try:
            return _json(_text(payload))
        except CutOff:
            if attempt == 2:
                raise
            # Cut off at the length limit: try again with room for a longer answer.
            body["generationConfig"]["maxOutputTokens"] = min(body["generationConfig"]["maxOutputTokens"] * 2, 65_536)
    raise DeepResearchError("This step could not finish. Please try again.")


def run_stage(*, name: str, schema: dict, system: str, task: dict, web_search: bool = False,
              max_searches: int = 0, max_tokens: int = 16_000) -> StageResult:
    from app.agents.deep_research.openai_api import _research_pieces

    if not available():
        raise DeepResearchError("Deep Research needs an AI key on the server (Anthropic, OpenAI or Gemini).")
    result = StageResult(answer={}, model=model_name(), engine="gemini")
    max_tokens = min(max_tokens, settings.deep_research_gemini_max_output_tokens)
    if web_search:
        real: dict[str, str] = {}
        ids: dict[str, str] = {}  # page -> S1, S2... (the markers in the notes)
        for number, piece in enumerate(_research_pieces(task), start=1):
            body = {
                "systemInstruction": {"parts": [{"text": system + "\n\nFIRST PASS. Research only this part now, with "
                                                 "Google Search: " + piece + ". Write every fact you keep as one line: "
                                                 "the fact, the exact passage from the page in quotation marks (with "
                                                 "its number), the publisher and the date. Do not write JSON."}]},
                "contents": [{"role": "user", "parts": [{"text": json.dumps(task, ensure_ascii=False)}]}],
                "tools": [{"google_search": {}}],
                "generationConfig": {"maxOutputTokens": settings.deep_research_openai_piece_tokens},
            }
            payload = _post(body)
            _usage(result, payload)
            try:
                text = _text(payload)
            except CutOff:  # keep what was written before the limit
                text = "".join(part.get("text", "") for candidate in payload.get("candidates") or []
                               for part in (candidate.get("content") or {}).get("parts") or [] if not part.get("thought"))
            result.notes += f"\n\n## Part {number}: {piece}\n" + _collect(payload, text, result, real, ids)
        if not result.pages:
            raise DeepResearchError("The research found no usable sources for this question. Try wording it differently.",
                                    fallback=False)
        pages = [{"id": ids.get(url, ""), "url": url, "title": page.get("title", "")} for url, page in result.pages.items()]
        second = {**task, "research_notes": result.notes[:40_000], "pages_found": pages[:80]}
        result.answer = _json_call(system + "\n\nSECOND PASS. Turn research_notes into the answer. Use only facts in "
                                   "the notes. Each fact is marked with its source, such as [S3]: set url to that "
                                   "source's url from pages_found. Leave out a fact with no marker. Copy each quoted "
                                   "passage into source_text, under 300 characters. Keep at most "
                                   f"{settings.deep_research_max_evidence_items} facts: the ones the brief needs most.",
                                   second, schema, max_tokens, result)
    else:
        result.answer = _json_call(system, task, schema, max_tokens, result)
    return result
