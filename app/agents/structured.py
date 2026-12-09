"""One OpenAI request that must answer in a fixed JSON shape, optionally looking at pictures.

Used by the Phase 3 tools (quiz questions, grading, handwritten maths). Each tool keeps its own
schema and prompt; this module only sends the request and reads the answer back.
"""

from __future__ import annotations

import base64
import json
from typing import Any

from app.core.config import settings
from app.core.openai_client import create_openai_client


class StructuredCallError(RuntimeError):
    """The model's answer was cut short or unreadable. The message is safe to show."""


def image_part(jpeg: bytes, *, detail: str = "high") -> dict[str, Any]:
    url = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")
    return {"type": "input_image", "image_url": url, "detail": detail}


def structured_call(
    *,
    name: str,
    schema: dict[str, Any],
    instructions: str,
    task: dict[str, Any],
    images: list[bytes] | None = None,
    model: str | None = None,
    max_output_tokens: int = 12_000,
    reasoning_effort: str | None = None,
) -> tuple[dict, str]:
    """Return (parsed JSON answer, model name)."""
    if not settings.openai_api_key:
        raise RuntimeError("OPENAI_API_KEY is required. Configure it as an environment variable.")
    model = model or settings.openai_model
    content: list[dict[str, Any]] = [{"type": "input_text", "text": json.dumps(task, ensure_ascii=False)}]
    content.extend(image_part(image) for image in images or [])
    kwargs: dict[str, Any] = {
        "model": model,
        "instructions": instructions,
        "input": [{"role": "user", "content": content}],
        "max_output_tokens": max_output_tokens,
        "store": False,
        "text": {"format": {"type": "json_schema", "name": name, "schema": schema, "strict": True}},
    }
    if model.startswith("gpt-5"):
        kwargs["reasoning"] = {"effort": reasoning_effort or settings.openai_reasoning_effort}
    client = create_openai_client(api_key=settings.openai_api_key)
    response = client.responses.create(**kwargs)
    if getattr(response, "status", None) == "incomplete":
        raise StructuredCallError("The AI answer was cut short. Please try again.")
    try:
        return json.loads(response.output_text), model
    except (TypeError, json.JSONDecodeError) as exc:
        raise StructuredCallError("The AI answer came back unreadable. Please try again.") from exc


def is_mock() -> bool:
    return settings.llm_service_mode.lower() == "mock"


def strict_object(properties: dict[str, Any]) -> dict[str, Any]:
    """A strict JSON-schema object: every property required, nothing extra allowed."""
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": properties,
        "required": list(properties),
    }


STRING = {"type": "string"}
INTEGER = {"type": "integer"}
NUMBER = {"type": "number"}
BOOLEAN = {"type": "boolean"}


def array_of(item: dict[str, Any]) -> dict[str, Any]:
    return {"type": "array", "items": item}
