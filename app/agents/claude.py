"""Optional second model: Anthropic Claude for the careful judging steps of a research review.

When ANTHROPIC_API_KEY is set (and RESEARCH_JUDGE_PROVIDER is "auto" or "anthropic"), the
claim-by-claim evidence check asks Claude to compare each claim with the abstracts that were
found. Without a key, the same step runs on the OpenAI model, so nothing else changes.

The answer is forced into a JSON schema by asking Claude to call one "tool" whose input schema is
that JSON schema; the tool's input is the answer. No extra Python package is needed.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request

from app.core.config import settings

logger = logging.getLogger(__name__)

MESSAGES_URL = "https://api.anthropic.com/v1/messages"
API_VERSION = "2023-06-01"


class ClaudeError(RuntimeError):
    """Claude could not answer. The message is safe to log, never shown with the key."""


def claude_available() -> bool:
    provider = (settings.research_judge_provider or "auto").strip().lower()
    return bool(settings.anthropic_api_key) and provider in {"auto", "anthropic", "claude"}


def claude_structured(*, name: str, schema: dict, instructions: str, task: dict,
                      max_tokens: int = 8_000, attempts: int = 3) -> tuple[dict, str]:
    """Return (answer matching `schema`, model name)."""
    if not settings.anthropic_api_key:
        raise ClaudeError("ANTHROPIC_API_KEY is not set.")
    model = settings.anthropic_model
    body = json.dumps({
        "model": model,
        "max_tokens": max_tokens,
        "system": instructions,
        "messages": [{"role": "user", "content": json.dumps(task, ensure_ascii=False)}],
        "tools": [{
            "name": name,
            "description": "Return the complete answer through this tool, filling every field.",
            "input_schema": schema,
        }],
        "tool_choice": {"type": "tool", "name": name},
    }).encode("utf-8")
    last: Exception | None = None
    for attempt in range(attempts):
        request = urllib.request.Request(MESSAGES_URL, data=body, method="POST", headers={
            "x-api-key": settings.anthropic_api_key,
            "anthropic-version": API_VERSION,
            "content-type": "application/json",
        })
        try:
            with urllib.request.urlopen(request, timeout=settings.anthropic_timeout_seconds) as response:
                payload = json.loads(response.read().decode("utf-8"))
            return _tool_input(payload, name), model
        except urllib.error.HTTPError as exc:
            last = exc
            # 429 (rate limit), 529 (overloaded) and server errors are worth another try.
            if exc.code not in (429, 500, 502, 503, 504, 529) or attempt == attempts - 1:
                break
        except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
            last = exc
            if attempt == attempts - 1:
                break
        time.sleep(3 * (attempt + 1))
    raise ClaudeError(f"Claude request failed: {_describe(last)}")


def _tool_input(payload: dict, name: str) -> dict:
    if payload.get("stop_reason") == "max_tokens":
        raise ValueError("The answer was cut short.")
    for block in payload.get("content") or []:
        if block.get("type") == "tool_use" and block.get("name") == name and isinstance(block.get("input"), dict):
            return block["input"]
    raise ValueError("Claude returned no structured answer.")


def _describe(error: Exception | None) -> str:
    if isinstance(error, urllib.error.HTTPError):
        return f"HTTP {error.code}"
    return type(error).__name__ if error else "unknown error"


def structured(*, name: str, schema: dict, instructions: str, task: dict,
               max_tokens: int = 8_000) -> tuple[dict, str]:
    """Claude when available, otherwise the OpenAI model; same schema and instructions."""
    if claude_available():
        try:
            return claude_structured(name=name, schema=schema, instructions=instructions, task=task,
                                     max_tokens=max_tokens)
        except ClaudeError as exc:
            if (settings.research_judge_provider or "auto").strip().lower() != "auto":
                raise
            logger.warning("Claude unavailable, using the OpenAI model instead: %s", exc)
    from app.agents.structured import structured_call

    return structured_call(name=name, schema=schema, instructions=instructions, task=task,
                           max_output_tokens=max_tokens, reasoning_effort=settings.research_reasoning_effort)
