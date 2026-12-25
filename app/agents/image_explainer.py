"""Study a student's picture and plan a part-by-part explanation of it.

The student uploads one picture (an anatomy diagram, a map, a painting, a circuit, a balance
sheet...) and says what they want to understand. One vision request returns:

* a title and a short spoken introduction,
* the parts of the picture worth explaining, each with an outline box (0-1000 coordinates of the
  picture's width and height), a spoken explanation and a few short facts for the screen,
* a spoken recap and the key points.

Outline boxes from a language model are approximate. When a Gemini key is set, Gemini's Flash
model (free tier) is asked for tighter boxes for the same parts; any failure keeps the first set.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.core.openai_client import create_openai_client

logger = logging.getLogger(__name__)

# Target size of each explanation, by the length the student picked.
LENGTHS: dict[str, dict[str, int]] = {
    "short": {"min_parts": 3, "max_parts": 4, "part_words": 40, "intro_words": 35, "recap_words": 35},
    "standard": {"min_parts": 4, "max_parts": 6, "part_words": 60, "intro_words": 45, "recap_words": 45},
    "detailed": {"min_parts": 5, "max_parts": 8, "part_words": 85, "intro_words": 55, "recap_words": 55},
}
MIN_BOX = 25  # smallest side of a usable outline, in 0-1000 units
ANALYSIS_IMAGE_SIDE = 1600

_BOX_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "x_min": {"type": "integer"},
        "y_min": {"type": "integer"},
        "x_max": {"type": "integer"},
        "y_max": {"type": "integer"},
    },
    "required": ["x_min", "y_min", "x_max", "y_max"],
}

ANALYSIS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "can_explain": {"type": "boolean"},
        "problem": {"type": "string"},
        "title": {"type": "string"},
        "subject_area": {"type": "string"},
        "picture_kind": {"type": "string"},
        "intro_narration": {"type": "string"},
        "parts": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "name": {"type": "string"},
                    "box": _BOX_SCHEMA,
                    "narration": {"type": "string"},
                    "facts": {"type": "array", "items": {"type": "string"}},
                    "motion_prompt": {"type": "string"},
                },
                "required": ["name", "box", "narration", "facts", "motion_prompt"],
            },
        },
        "recap_narration": {"type": "string"},
        "key_points": {"type": "array", "items": {"type": "string"}},
        "intro_motion_prompt": {"type": "string"},
    },
    "required": [
        "can_explain",
        "problem",
        "title",
        "subject_area",
        "picture_kind",
        "intro_narration",
        "parts",
        "recap_narration",
        "key_points",
        "intro_motion_prompt",
    ],
}

SYSTEM_PROMPT = """You are a patient teacher who explains pictures to students of every subject:
science, medicine, geography, history, art, commerce, economics, engineering, languages and more.
A student has uploaded one picture and asked a question about it. Plan a narrated video that tours
the picture part by part and answers the question.

Rules:
- Look carefully at what is actually in the picture. Choose the parts that best answer the
  student's question, in a sensible teaching order (for example outside to inside, top to bottom,
  cause to effect, or the order of a process).
- For every part give an outline box around where it appears in the picture, as integers from 0
  to 1000: x is measured from the left edge as a share of the width, y from the top edge as a
  share of the height. Make the box fit the part tightly but include all of it.
- Write the narration for students: plain words, short sentences, explain any technical term the
  first time it is used, and connect each part to the student's question. Speak to the student
  directly. Do not read out coordinates or say "box".
- Maps: name the places, regions or features shown, then explain their geography (landforms,
  rivers, climate, population, economy, history) as far as is well established. Paintings and
  photographs: describe what is shown, then its meaning, technique and context.
- Facts are short on-screen notes of 3 to 9 words each. They must agree with the narration.
- Only state well-established facts. If you are unsure what a part is, say that it appears to be
  that thing. Never invent labels that are not supported by the picture.
- motion_prompt describes one slow camera move for a short AI video shot of that part (for example
  "slow push in toward the left lung while the camera orbits slightly to the right"). The shot
  must contain no text. intro_motion_prompt does the same for an opening 3D orbit of the whole
  picture.
- Write title, subject_area, picture_kind, every narration, name, fact, key point and problem in
  the requested language, the way a good teacher of that language speaks. In names and facts
  (on screen), when a technical term is usually said in English, you may give it in brackets after
  the translated term. In narration (spoken aloud) never use brackets and say each term only once,
  the way a teacher says it in class; never repeat a term in another form or language. Write
  motion_prompt and intro_motion_prompt in English (they are instructions for video software).
- If the picture is blank, unreadable or unsafe to explain to a student, set can_explain to false
  and explain why in problem; otherwise leave problem empty.
"""


class ExplainerError(RuntimeError):
    """The picture could not be explained; the message is safe to show to the student."""


@dataclass(frozen=True)
class PreparedImage:
    path: Path  # normalized PNG used for rendering
    width: int
    height: int
    analysis_jpeg: bytes  # smaller copy sent to the vision models


def prepare_image(source: Path, workspace: Path) -> PreparedImage:
    """Fix rotation, drop transparency and cap the size so rendering stays fast and sharp."""
    from PIL import Image, ImageOps

    workspace.mkdir(parents=True, exist_ok=True)
    try:
        with Image.open(source) as opened:
            image = ImageOps.exif_transpose(opened)
            image.load()
    except Exception as exc:  # any decoder error means the file is unusable
        raise ExplainerError("This file could not be opened as a picture. Upload a PNG or JPG.") from exc
    if image.mode in {"RGBA", "LA", "P"}:
        image = image.convert("RGBA")
        background = Image.new("RGBA", image.size, (255, 255, 255, 255))
        background.alpha_composite(image)
        image = background
    image = image.convert("RGB")
    if min(image.size) < 64:
        raise ExplainerError("This picture is too small to explain. Upload a larger picture.")
    image.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
    path = workspace / "picture.png"
    image.save(path, format="PNG")
    analysis = image.copy()
    analysis.thumbnail((ANALYSIS_IMAGE_SIDE, ANALYSIS_IMAGE_SIDE), Image.Resampling.LANCZOS)
    buffer = BytesIO()
    analysis.save(buffer, format="JPEG", quality=90)
    return PreparedImage(path, image.width, image.height, buffer.getvalue())


def analyze_image(
    prepared: PreparedImage, *, prompt: str, length: str = "standard", language: str = "English"
) -> tuple[dict, str]:
    """Return (analysis, model name). Raises ExplainerError with a student-friendly message."""
    plan = LENGTHS.get(length, LENGTHS["standard"])
    max_parts = max(1, min(plan["max_parts"], settings.student_video_max_parts))
    if settings.llm_service_mode.lower() == "mock":
        analysis, model = mock_analysis(prompt, max_parts=max_parts), "mock"
    else:
        if not settings.openai_api_key:
            raise RuntimeError("OPENAI_API_KEY is required. Configure it as an environment variable.")
        try:
            analysis, model = _request_analysis(
                prepared, prompt=prompt, plan=plan, max_parts=max_parts, language=language
            )
        except (RuntimeError, TypeError) as exc:
            # A reply cut short or not valid JSON happens now and then; one fresh try usually works.
            if "OPENAI_API_KEY" in str(exc):
                raise
            logger.info("Picture explanation retried: %s", exc)
            analysis, model = _request_analysis(
                prepared, prompt=prompt, plan=plan, max_parts=max_parts, language=language
            )
    analysis = clean_analysis(analysis, max_parts=max_parts)
    if settings.llm_service_mode.lower() != "mock" and _use_gemini_locator():
        analysis = refine_boxes(prepared, analysis)
    return analysis, model


def _request_analysis(
    prepared: PreparedImage, *, prompt: str, plan: dict[str, int], max_parts: int, language: str = "English"
) -> tuple[dict, str]:
    model = settings.student_video_model or settings.openai_model
    client = create_openai_client(api_key=settings.openai_api_key)
    task = {
        "student_question": prompt.strip() or "Explain this picture part by part.",
        "parts_wanted": {"minimum": min(plan["min_parts"], max_parts), "maximum": max_parts},
        "words": {
            "intro_narration": plan["intro_words"],
            "each_part_narration": plan["part_words"],
            "recap_narration": plan["recap_words"],
        },
        "facts_per_part": "2 to 4",
        "key_points": "3 to 5",
        "language": language,
        "picture_size_pixels": {"width": prepared.width, "height": prepared.height},
    }
    image_url = "data:image/jpeg;base64," + base64.b64encode(prepared.analysis_jpeg).decode("ascii")
    kwargs: dict[str, Any] = {
        "model": model,
        "instructions": SYSTEM_PROMPT,
        "input": [
            {
                "role": "user",
                "content": [
                    {"type": "input_text", "text": json.dumps(task, ensure_ascii=False)},
                    {"type": "input_image", "image_url": image_url, "detail": "high"},
                ],
            }
        ],
        "max_output_tokens": 12_000 if language == "English" else 24_000,
        "store": False,
        "text": {
            "format": {
                "type": "json_schema",
                "name": "picture_explainer",
                "schema": ANALYSIS_SCHEMA,
                "strict": True,
            }
        },
    }
    if model.startswith("gpt-5"):
        kwargs["reasoning"] = {"effort": settings.openai_reasoning_effort}
    response = client.responses.create(**kwargs)
    if getattr(response, "status", None) == "incomplete":
        raise RuntimeError("The picture explanation was cut short. Please try again.")
    try:
        return json.loads(response.output_text), model
    except (TypeError, json.JSONDecodeError) as exc:
        raise RuntimeError("The picture explanation came back unreadable. Please try again.") from exc


def clean_analysis(analysis: dict, *, max_parts: int) -> dict:
    """Validate the plan and repair small problems (box order, out-of-range numbers, blanks)."""
    if not isinstance(analysis, dict):
        raise TypeError("The picture explanation came back in an unexpected shape.")
    if analysis.get("can_explain") is False:
        reason = _text(analysis.get("problem")) or "This picture could not be explained."
        raise ExplainerError(reason)
    parts = []
    for raw in analysis.get("parts") or []:
        if not isinstance(raw, dict):
            continue
        name = _text(raw.get("name"))
        narration = _text(raw.get("narration"))
        box = normalize_box(raw.get("box"))
        if not name or not narration or box is None:
            continue
        facts = [_text(fact) for fact in raw.get("facts") or [] if _text(fact)][:4]
        parts.append(
            {
                "name": name[:80],
                "box": box,
                "narration": narration,
                "facts": facts or [name],
                "motion_prompt": _text(raw.get("motion_prompt")),
            }
        )
        if len(parts) >= max_parts:
            break
    if not parts:
        raise ExplainerError(
            "No clear parts could be found in this picture. Try a sharper picture, or say in your "
            "question which parts you want explained."
        )
    title = _text(analysis.get("title")) or "Your picture, explained"
    return {
        "title": title[:120],
        "subject_area": _text(analysis.get("subject_area")),
        "picture_kind": _text(analysis.get("picture_kind")),
        "intro_narration": _text(analysis.get("intro_narration")) or f"Let's explore {title}.",
        "parts": parts,
        "recap_narration": _text(analysis.get("recap_narration"))
        or "That was a tour of every part. Watch again any time to review.",
        "key_points": [_text(point) for point in analysis.get("key_points") or [] if _text(point)][:5],
        "intro_motion_prompt": _text(analysis.get("intro_motion_prompt")),
    }


def normalize_box(value: Any) -> dict[str, int] | None:
    if not isinstance(value, dict):
        return None
    try:
        x0, y0, x1, y1 = (round(float(value[key])) for key in ("x_min", "y_min", "x_max", "y_max"))
    except (KeyError, TypeError, ValueError):
        return None
    x0, x1 = sorted((max(0, min(1000, x0)), max(0, min(1000, x1))))
    y0, y1 = sorted((max(0, min(1000, y0)), max(0, min(1000, y1))))
    # Grow a box that is too thin around its centre, so it can still be seen.
    x0, x1 = _grow(x0, x1)
    y0, y1 = _grow(y0, y1)
    return {"x_min": x0, "y_min": y0, "x_max": x1, "y_max": y1}


def _grow(low: int, high: int) -> tuple[int, int]:
    if high - low >= MIN_BOX:
        return low, high
    low = min(max(0, (low + high) // 2 - MIN_BOX // 2), 1000 - MIN_BOX)
    return low, low + MIN_BOX


# ---------------------------------------------------------------------------
# Optional: tighter outlines from Gemini's Flash model (free tier)
# ---------------------------------------------------------------------------

GEMINI_ROOT = "https://generativelanguage.googleapis.com/v1beta"


def _use_gemini_locator() -> bool:
    mode = settings.student_video_locator
    return mode == "gemini" or (mode == "auto" and bool(settings.gemini_api_key))


def refine_boxes(prepared: PreparedImage, analysis: dict) -> dict:
    """Ask Gemini for a tighter outline of each named part; keep the original box on any failure."""
    names = [part["name"] for part in analysis["parts"]]
    prompt = (
        "Find each of these parts in the picture and return a JSON array. For each part found, "
        'return {"index": <number from the list>, "box_2d": [ymin, xmin, ymax, xmax]} with '
        "coordinates normalized to 0-1000. Leave out parts you cannot see. Parts:\n"
        + "\n".join(f"{index}. {name}" for index, name in enumerate(names))
    )
    body = {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {
                        "inline_data": {
                            "mime_type": "image/jpeg",
                            "data": base64.b64encode(prepared.analysis_jpeg).decode("ascii"),
                        }
                    },
                    {"text": prompt},
                ],
            }
        ],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
    }
    request = urllib.request.Request(
        f"{GEMINI_ROOT}/models/{settings.gemini_locator_model}:generateContent",
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", "x-goog-api-key": settings.gemini_api_key or ""},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            payload = json.loads(response.read().decode("utf-8"))
        text = "".join(
            part.get("text", "")
            for candidate in payload.get("candidates") or []
            for part in (candidate.get("content") or {}).get("parts") or []
        )
        found = json.loads(_strip_fences(text))
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        logger.info("Gemini outlines skipped: %s", exc)
        return analysis
    parts = [dict(part) for part in analysis["parts"]]
    improved = 0
    for item in found if isinstance(found, list) else []:
        try:
            index = int(item["index"])
            y0, x0, y1, x1 = (round(float(value)) for value in item["box_2d"])
        except (KeyError, TypeError, ValueError):
            continue
        box = normalize_box({"x_min": x0, "y_min": y0, "x_max": x1, "y_max": y1})
        if box and 0 <= index < len(parts):
            parts[index]["box"] = box
            improved += 1
    if improved:
        logger.info("Gemini tightened %s of %s outlines.", improved, len(parts))
    return {**analysis, "parts": parts}


def _strip_fences(text: str) -> str:
    return re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())


# ---------------------------------------------------------------------------
# Mock analysis (tests and LLM_SERVICE_MODE=mock)
# ---------------------------------------------------------------------------


def mock_analysis(prompt: str, *, max_parts: int = 4) -> dict:
    regions = [
        ("Top left area", (40, 40, 480, 470)),
        ("Top right area", (520, 40, 960, 470)),
        ("Bottom left area", (40, 530, 480, 960)),
        ("Bottom right area", (520, 530, 960, 960)),
    ][: max(1, min(4, max_parts))]
    question = prompt.strip() or "this picture"
    return {
        "can_explain": True,
        "problem": "",
        "title": "Exploring the picture",
        "subject_area": "General",
        "picture_kind": "Picture",
        "intro_narration": f"Let's look closely at this picture to answer: {question}",
        "parts": [
            {
                "name": name,
                "box": {"x_min": x0, "y_min": y0, "x_max": x1, "y_max": y1},
                "narration": f"Here is the {name.lower()}. Notice its shape and what it connects to.",
                "facts": [f"{name} of the picture", "Look at its shape"],
                "motion_prompt": f"Slow push in toward the {name.lower()}.",
            }
            for name, (x0, y0, x1, y1) in regions
        ],
        "recap_narration": "Those are the main parts. Each one plays its own role in the whole.",
        "key_points": ["Every part has a role", "Parts work together"],
        "intro_motion_prompt": "Slow 3D orbit around the whole picture.",
    }


def _text(value: Any) -> str:
    return " ".join(str(value or "").split())
