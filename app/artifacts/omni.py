"""AI motion shots from Google's Gemini Omni Flash (image to video).

Google retired the Veo 3.1 preview models in the Gemini API on 22 October 2026 and points to
Gemini Omni Flash instead. Omni runs through the Interactions API: a request is created in the
background, polled until it finishes, and the video comes back inline (base64) or as a file URI.

Video generation is paid only: a key without billing is refused. Callers treat every failure as
"no motion shot" and fall back to the drawn camera tour.
"""

from __future__ import annotations

import base64
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from app.core.config import settings

logger = logging.getLogger(__name__)

API_ROOT = "https://generativelanguage.googleapis.com/v1beta"
TERMINAL_OK = {"completed", "succeeded", "done"}
TERMINAL_FAILED = {"failed", "cancelled", "canceled", "expired", "incomplete"}
NO_TEXT = (
    " Keep the subject exactly as in the picture: same shapes, colours and positions. "
    "Single continuous shot, slow and smooth. No text, letters, numbers, labels, logos or "
    "watermarks anywhere."
)


class MotionUnavailable(RuntimeError):
    """Omni could not make a shot (no key, no billing, refused, or timed out)."""


def omni_available() -> bool:
    return bool(settings.gemini_api_key)


def generate_shot(image_jpeg: bytes, prompt: str, path: Path, *, deadline: float) -> Path:
    """Turn one picture into a short motion shot saved at `path` (MP4)."""
    if not omni_available():
        raise MotionUnavailable("GEMINI_API_KEY is not set.")
    body: dict[str, Any] = {
        "model": settings.omni_model,
        "input": [
            {
                "type": "image",
                "data": base64.b64encode(image_jpeg).decode("ascii"),
                "mime_type": "image/jpeg",
            },
            {"type": "text", "text": prompt.strip() + NO_TEXT},
        ],
        "generation_config": {"video_config": {"task": "image_to_video"}},
        "response_format": {
            "type": "video",
            "aspect_ratio": "16:9",
            "resolution": settings.omni_resolution,
        },
        "background": True,
    }
    try:
        interaction = _call(f"{API_ROOT}/interactions", body=body)
    except urllib.error.HTTPError as exc:
        if exc.code != 400:
            raise MotionUnavailable(_http_reason(exc)) from exc
        # Older deployments reject some output options: retry with the minimum request.
        body.pop("response_format", None)
        try:
            interaction = _call(f"{API_ROOT}/interactions", body=body)
        except urllib.error.HTTPError as retry_exc:
            raise MotionUnavailable(_http_reason(retry_exc)) from retry_exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise MotionUnavailable(f"Could not reach Gemini: {exc}") from exc

    interaction = _wait(interaction, deadline=deadline)
    video = find_video(interaction)
    if video is None:
        raise MotionUnavailable("Gemini finished without returning a video.")
    data = _video_bytes(video)
    if len(data) < 1024:
        raise MotionUnavailable("Gemini returned an unusable video file.")
    path.write_bytes(data)
    return path


def _wait(interaction: dict, *, deadline: float) -> dict:
    interaction_id = interaction.get("id") or interaction.get("name")
    while True:
        status = str(interaction.get("status") or "").lower()
        if status in TERMINAL_OK or (not status and find_video(interaction)):
            return interaction
        if status in TERMINAL_FAILED:
            detail = interaction.get("error") or interaction.get("status_details") or status
            raise MotionUnavailable(f"Gemini could not make the shot: {detail}")
        if not interaction_id:
            raise MotionUnavailable("Gemini did not return an interaction id to follow.")
        if time.monotonic() > deadline:
            raise MotionUnavailable("Gemini did not finish the shot in time.")
        time.sleep(max(1, settings.omni_poll_interval_seconds))
        try:
            interaction = _call(f"{API_ROOT}/interactions/{urllib.parse.quote(str(interaction_id), safe='/')}")
        except urllib.error.HTTPError as exc:
            raise MotionUnavailable(_http_reason(exc)) from exc
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise MotionUnavailable(f"Lost contact with Gemini: {exc}") from exc


def find_video(value: Any) -> dict | None:
    """Find the first video item (inline data or URI) anywhere in an interaction."""
    if isinstance(value, dict):
        if str(value.get("type", "")).lower() == "video" and (value.get("data") or value.get("uri")):
            return value
        for child in value.values():
            found = find_video(child)
            if found is not None:
                return found
    elif isinstance(value, list):
        for child in value:
            found = find_video(child)
            if found is not None:
                return found
    return None


def _video_bytes(video: dict) -> bytes:
    if video.get("data"):
        try:
            return base64.b64decode(video["data"])
        except (ValueError, TypeError) as exc:
            raise MotionUnavailable("Gemini returned unreadable video data.") from exc
    uri = str(video.get("uri"))
    if uri.startswith("files/"):
        uri = f"{API_ROOT}/{uri}"
    if urllib.parse.urlsplit(uri).scheme != "https":
        raise MotionUnavailable("Gemini returned an unexpected download address.")
    if "/files/" in uri and ":download" not in uri:
        uri = uri.split("?")[0] + ":download?alt=media"
    request = urllib.request.Request(uri, headers={"x-goog-api-key": settings.gemini_api_key or ""})
    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            return response.read(300 * 1024 * 1024)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise MotionUnavailable(f"The motion shot could not be downloaded: {exc}") from exc


def _call(url: str, *, body: dict | None = None) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        method="POST" if body is not None else "GET",
        headers={"Content-Type": "application/json", "x-goog-api-key": settings.gemini_api_key or ""},
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        return json.loads(response.read().decode("utf-8"))


def _http_reason(exc: urllib.error.HTTPError) -> str:
    try:
        detail = exc.read().decode("utf-8", errors="replace")[-400:]
    except Exception:  # noqa: BLE001
        detail = ""
    if exc.code in (402, 403, 429):
        return (
            f"Gemini refused the motion shot ({exc.code}). Video generation needs billing on the "
            f"Gemini API key. {detail}"
        ).strip()
    return f"Gemini motion shot failed ({exc.code}). {detail}".strip()
