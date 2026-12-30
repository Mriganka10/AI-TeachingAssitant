"""Hand-drawn lesson videos: sketched pictures on grid paper, one calm narrator.

The video follows the shape of a good illustrated explainer:

    title  ->  agenda (numbered chapter cards)  ->  hook question
    chapter break -> 2-4 explaining scenes  (repeated for every chapter)
    closing question

Every scene is one large hand-drawn picture made for that exact idea, with very little text on
screen and key words marked with a highlighter. The pictures come from Google's Gemini image model
and never contain text; all words, numbers, tables and formulas are drawn by this module, so they
are always spelled right, in any language. One accent colour per subject (red for medicine, blue
for physics...) keeps each video consistent.

Scene kinds the script writer can choose:

    title, agenda, question, chapter, big_fact, pair, timeline, table, definition, points,
    steps, formula, figure, closing

If a picture cannot be made (no Gemini key, quota, network), the scene keeps its layout without
the picture; the video is never lost because of an image.
"""

from __future__ import annotations

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from app.core import languages
from app.core.config import settings
from app.core.labels import T

logger = logging.getLogger(__name__)

WIDTH, HEIGHT = 1920, 1080  # drawing size; frames are saved at the video size below
VIDEO_SIZE = (1280, 720)  # sharp after downscaling, and fast to encode
PAPER = "#F8F8F5"
GRID = "#E9EAE6"
INK = "#1E1E1E"
MUTED = "#5E636B"
HIGHLIGHT = "#FCE9A6"
SCENE_WORDS = 70  # about 30 seconds of narration per scene

KINDS = ("title", "agenda", "question", "chapter", "big_fact", "pair", "timeline", "table",
         "definition", "points", "steps", "formula", "figure", "closing")
CONTENT_KINDS = ("big_fact", "pair", "timeline", "table", "definition", "points", "steps",
                 "formula", "figure")

# One accent per subject, with the colour's name for the image model.
SUBJECT_ACCENTS = {
    "medicine": ("#C8443A", "warm red"),
    "biology": ("#3E8E4F", "leaf green"),
    "geography": ("#3E8E4F", "leaf green"),
    "physics": ("#2F6DB5", "clear blue"),
    "chemistry": ("#7B4FA8", "violet"),
    "commerce": ("#14857A", "teal"),
    "economics": ("#14857A", "teal"),
    "management": ("#14857A", "teal"),
    "law": ("#2C4A7A", "navy blue"),
    "history": ("#9A5B2E", "sepia brown"),
    "social": ("#B5602B", "terracotta"),
    "languages": ("#B5602B", "terracotta"),
    "arts": ("#B5602B", "terracotta"),
    "mathematics": ("#E07A1F", "orange"),
    "engineering": ("#E07A1F", "orange"),
}
DEFAULT_ACCENT = ("#E07A1F", "orange")

PICTURE_STYLE = (
    "Hand-drawn educational sketch in black ink pencil line art with light watercolour shading. "
    "Use {colour} as the main accent colour with soft greys; keep most of the drawing uncoloured. "
    "Plain pure white background, one clear subject centred with empty space around it, no "
    "frame, no border, no shadow box. Absolutely no text, letters, words, numbers, labels, "
    "arrows with writing, captions, logos, signatures or watermarks anywhere in the image."
)


# ---------------------------------------------------------------------------
# Storyboard
# ---------------------------------------------------------------------------

_STRING = {"type": "string"}
_ITEM = {
    "type": "object",
    "properties": {"label": _STRING, "detail": _STRING, "picture": _STRING},
    "required": ["label", "detail", "picture"],
    "additionalProperties": False,
}
PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "title": _STRING,
        "subtitle": _STRING,
        "chapters": {
            "type": "array", "minItems": 2, "maxItems": 6,
            "items": {
                "type": "object",
                "properties": {"title": _STRING, "subtitle": _STRING},
                "required": ["title", "subtitle"],
                "additionalProperties": False,
            },
        },
        "scenes": {
            "type": "array", "minItems": 6,
            "items": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": list(KINDS)},
                    "chapter": {"type": "integer", "minimum": 0},
                    "heading": _STRING,
                    "text": _STRING,
                    "highlights": {"type": "array", "maxItems": 3, "items": _STRING},
                    "items": {"type": "array", "maxItems": 6, "items": _ITEM},
                    "big_value": _STRING,
                    "columns": {"type": "array", "maxItems": 4, "items": _STRING},
                    "rows": {"type": "array", "maxItems": 6,
                             "items": {"type": "array", "maxItems": 4, "items": _STRING}},
                    "picture": _STRING,
                    "latex": {"type": "array", "maxItems": 3, "items": _STRING},
                    "figure_number": {"type": "integer", "minimum": 0},
                    "narration": _STRING,
                },
                "required": ["kind", "chapter", "heading", "text", "highlights", "items", "big_value",
                             "columns", "rows", "picture", "latex", "figure_number", "narration"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["title", "subtitle", "chapters", "scenes"],
    "additionalProperties": False,
}


def script_instructions() -> str:
    return """
You are writing a hand-drawn explainer video that teaches one lesson to a student who has never
met the topic. One calm narrator speaks; every scene shows one large sketch made for that idea,
with very little text on screen. Use only facts from the supplied teaching package.

Structure (in this order):
1. kind "title" (chapter 0): heading = the lesson title; text = one short line saying what the
   viewer will understand. Narration: a simple, warm introduction a teacher would give, two or three
   sentences: what this lesson explains and why it is worth knowing. Never "Welcome to this
   video", never describe the video itself, never mention AI or the voice.
2. kind "agenda" (chapter 0): narration names the chapters in one or two sentences.
3. kind "question" (chapter 0): the hook, one short intriguing question (text) that the lesson
   answers, with the key words in highlights. Narration opens with an everyday situation.
4. For each chapter in "chapters" (2 to 6 chapters, in teaching order): one kind "chapter" scene
   (its chapter number; narration introduces what this chapter covers), then 2 to 4 explaining
   scenes with that chapter number.
5. Last: kind "closing" (chapter 0): text = one reflective question; narration recaps the few
   ideas to remember in plain words, then asks the question.

Explaining scene kinds (choose what shows the idea best; vary them, avoid the same kind twice in
a row):
- big_fact: one striking number or very short fact in big_value (for example "22" or "1-2 years"),
  text = what it means. picture: a sketch that goes with it.
- pair: two things side by side (two structures, two causes, before/after). items = exactly two,
  each with label (2-4 words), detail (one short sentence) and its own picture.
- timeline: 2 to 4 stages in order; items with label (a time or stage name, very short),
  detail (one short sentence) and a picture for each stage.
- table: a compact table (2-4 columns, up to 6 rows of short cells) for lists of named things;
  picture: one small sketch that goes beside it.
- definition: one important term in heading, its meaning in text (one sentence); picture.
- points: heading + 2 to 4 short items (label only, detail may be empty) beside one big picture.
- steps: a worked example. heading = the question; items = 2 to 5 steps (label = the step, short;
  detail = the result of the step). The narration says why each step happens.
- formula: up to three LaTeX formulas in latex (from the package only) and text = what they mean.
  Write subscripts as y_{i} (never yᵢ), and words inside a formula as \\text{correct predictions}.
  Keep each formula short enough for one line; use \\frac{}{} for a ratio of words.
- figure: use a ready figure from video_requirements.lesson_figures by setting figure_number;
  narration walks the viewer through what the figure shows.

On-screen text is short: heading at most 8 words, text at most 20 words, item labels at most 5
words, item details at most 14 words. highlights are 1 to 3 key words or short phrases copied
exactly from that scene's heading or text, to be marked with a highlighter. Write every heading,
text, item, table cell and narration in video_requirements.language. Keep formulas, symbols,
numbers and units as they are.

Pictures: "picture" (and each item's "picture") is an instruction for an illustrator, always
in English: describe one concrete object or simple scene to sketch (for example "a human skull
seen from the side, with the brain faintly visible inside"). Never ask for text, labels, numbers or
symbols in a picture. Leave picture empty for agenda, chapter scenes may have one small picture,
formula and figure scenes need none. Use the same visual world across the video so it feels like
one set of drawings.

Narration: natural spoken explanation, about 50 to 90 words per explaining scene, linking each
scene to the one before ("Now that you know X, ..."). Define every technical term in plain words,
give an everyday comparison for abstract ideas, explain why, not just what. Describe what is on
screen in the order the viewer should look. Never read the on-screen text word for word only;
explain it. Do not mention teacher notes, timings, learning-objective IDs, Bloom's levels, answer
keys, AI or how the video was made. Respect the narration word range in video_requirements.
"""


def review_instructions() -> str:
    return """
You are a senior teacher checking a hand-drawn explainer video script before it is recorded.
Return the complete revised plan in the same schema. Fix: undefined terms, missing everyday
examples, scenes that do not connect, on-screen text that is too long, highlights that are not
copied exactly from the heading or text, pictures that ask for text, and narration that only
reads the screen. Keep unchanged: the language, the facts (only the teaching package), the scene
kinds and their order, chapter numbers, figure_number values, and a total narration length inside
the requested range. Do not mention the review, AI, the voice or how the video was made.
"""


def plan_issues(plan: Any, *, minimum_words: int, maximum_words: int, figures: list[dict]) -> list[str]:
    """Problems that make a storyboard unusable; returned to the model for a corrected plan."""
    if not isinstance(plan, dict) or not isinstance(plan.get("scenes"), list):
        return ["The plan must be a JSON object with scenes."]
    issues: list[str] = []
    scenes = [scene for scene in plan["scenes"] if isinstance(scene, dict)]
    chapters = plan.get("chapters") if isinstance(plan.get("chapters"), list) else []
    kinds = [scene.get("kind") for scene in scenes]
    if kinds[:3] != ["title", "agenda", "question"]:
        issues.append("The video must start with the title, agenda and question scenes, in that order.")
    if not kinds or kinds[-1] != "closing":
        issues.append("The last scene must be the closing question.")
    if kinds.count("chapter") != len(chapters):
        issues.append("Give exactly one chapter scene for every chapter.")
    figure_numbers = {figure.get("number") for figure in figures}
    words = 0
    for index, scene in enumerate(scenes, start=1):
        kind = scene.get("kind")
        narration = str(scene.get("narration") or "")
        count = languages.count_words(narration)
        words += count
        if count < 15:
            issues.append(f"Scene {index} needs a fuller narration.")
        items = scene.get("items") or []
        if kind == "pair" and len(items) != 2:
            issues.append(f"Scene {index} (pair) needs exactly two items.")
        if kind == "timeline" and not 2 <= len(items) <= 4:
            issues.append(f"Scene {index} (timeline) needs two to four items.")
        if kind in {"points", "steps"} and not 2 <= len(items) <= 5:
            issues.append(f"Scene {index} ({kind}) needs two to five items.")
        if kind == "table" and (len(scene.get("columns") or []) < 2 or not scene.get("rows")):
            issues.append(f"Scene {index} (table) needs at least two columns and one row.")
        if kind == "big_fact" and not str(scene.get("big_value") or "").strip():
            issues.append(f"Scene {index} (big_fact) needs a big_value.")
        if kind == "formula" and not [latex for latex in scene.get("latex") or [] if str(latex).strip()]:
            issues.append(f"Scene {index} (formula) needs at least one LaTeX formula.")
        if kind == "figure" and scene.get("figure_number") not in figure_numbers:
            issues.append(f"Scene {index} (figure) must use a figure_number from lesson_figures.")
        if kind == "chapter" and not 1 <= int(scene.get("chapter") or 0) <= len(chapters):
            issues.append(f"Scene {index} (chapter) has no matching chapter.")
    if words < minimum_words:
        issues.append(f"Narration has {words} words; it needs at least {minimum_words}.")
    if words > maximum_words:
        issues.append(f"Narration has {words} words; it must not exceed {maximum_words}.")
    return issues


LENGTH_ISSUE = "Narration has "
# A plan whose only problem is being a little short is still a good video: accept it when it has at
# least this share of the minimum words rather than losing the whole video.
SHORT_TOLERANCE = 0.85


def length_only(issues: list[str]) -> bool:
    return bool(issues) and all(issue.startswith(LENGTH_ISSUE) for issue in issues)


def narration_words(plan: Any) -> int:
    scenes = plan.get("scenes") if isinstance(plan, dict) else None
    return sum(languages.count_words(str(scene.get("narration") or ""))
               for scene in scenes or [] if isinstance(scene, dict))


def request_plan(client, *, instructions: str, payload: dict, maximum_words: int) -> dict:
    response = client.responses.create(
        model=settings.video_script_model or settings.openai_model,
        instructions=instructions,
        input=json.dumps(payload, ensure_ascii=False),
        max_output_tokens=max(
            settings.video_script_max_output_tokens,
            round(maximum_words * (3.2 if languages.is_english(
                (payload.get("video_requirements") or {}).get("language")) else 8)),
        ),
        store=False,
        text={"verbosity": "high", "format": {
            "type": "json_schema", "name": "sketch_video_plan", "strict": True, "schema": PLAN_SCHEMA,
        }},
        **(
            {"reasoning": {"effort": settings.openai_reasoning_effort}}
            if (settings.video_script_model or settings.openai_model).startswith("gpt-5") else {}
        ),
    )
    if getattr(response, "status", None) == "incomplete":
        raise RuntimeError("The video script response was incomplete.")
    try:
        return json.loads(getattr(response, "output_text", "") or "")
    except json.JSONDecodeError as exc:
        raise RuntimeError("The video script was not valid JSON.") from exc


def generate_plan(result: dict, *, min_minutes: int, max_minutes: int, figures: list[dict]) -> dict:
    from app.agents.llm import create_openai_client
    from app.artifacts.video import (
        SCRIPT_WORDS_PER_MINUTE,
        _audience_video_package,
        _constrain_plan_narration,
        _text,
        scrub_teacher_terms,
    )

    if not settings.openai_api_key:
        raise RuntimeError("OPENAI_API_KEY is required to prepare the video script.")
    package = _audience_video_package(result)
    source_words = languages.count_words(_text(package))
    target_minutes = min(max_minutes, max(min_minutes, round(2 + source_words / 500)))
    minimum_words = max(75, round(min_minutes * SCRIPT_WORDS_PER_MINUTE * 0.95))
    target_words = target_minutes * SCRIPT_WORDS_PER_MINUTE
    maximum_words = max(minimum_words, round(max_minutes * SCRIPT_WORDS_PER_MINUTE * 1.05))
    payload: dict[str, Any] = {
        "teaching_package": package,
        "video_requirements": {
            "language": languages.normalize_language(result.get("language")),
            "minimum_narration_words": minimum_words,
            "target_narration_words": target_words,
            "maximum_narration_words": maximum_words,
            "suggested_scene_count": max(8, round(target_words / SCENE_WORDS)),
            "lesson_figures": [
                {key: figure.get(key) for key in ("number", "part", "kind", "caption")}
                for figure in figures
            ],
        },
    }
    client = create_openai_client(api_key=settings.openai_api_key)
    issues: list[str] = []
    fallback = None  # a plan that is only a little short, kept in case the retry is worse
    for attempt in range(2):
        if attempt:
            payload = {**payload, "validation_issues": issues,
                       "task": "Return a corrected complete plan that fixes every validation issue."}
        plan = request_plan(client, instructions=script_instructions(), payload=payload,
                            maximum_words=maximum_words)
        # Models often overshoot the word budget slightly; trim the longest scenes at sentence
        # boundaries instead of throwing the whole script away.
        plan = _constrain_plan_narration(plan, maximum_words=maximum_words)
        plan = _scrub(plan, package, scrub_teacher_terms)
        issues = plan_issues(plan, minimum_words=minimum_words, maximum_words=maximum_words,
                             figures=figures)
        if length_only(issues) and narration_words(plan) >= SHORT_TOLERANCE * minimum_words:
            fallback = fallback or plan
        if not issues:
            if settings.video_script_review_enabled:
                try:
                    reviewed = request_plan(
                        client, instructions=review_instructions(),
                        payload={**payload, "plan_to_review": plan}, maximum_words=maximum_words,
                    )
                    reviewed = _scrub(reviewed, package, scrub_teacher_terms)
                    if not plan_issues(reviewed, minimum_words=minimum_words,
                                       maximum_words=maximum_words, figures=figures):
                        plan = reviewed
                except RuntimeError as exc:  # the first plan is already good enough
                    logger.info("Video script review skipped: %s", exc)
            return plan
    if fallback is not None:
        logger.info("Video script is a little short (%s); using it.", " ".join(issues))
        return fallback
    raise RuntimeError("The video script failed quality checks: " + " ".join(issues))


def _scrub(plan: Any, package: dict, scrubber) -> Any:
    """Remove teacher-only wording from narration and on-screen text."""
    if not isinstance(plan, dict) or not isinstance(plan.get("scenes"), list):
        return plan
    shaped = {"scenes": [
        {"title": scene.get("heading", ""), "takeaway": scene.get("text", ""),
         "narration": scene.get("narration", ""), "bullets": [], "visual_elements": []}
        for scene in plan["scenes"] if isinstance(scene, dict)
    ]}
    cleaned = scrubber(shaped, package)["scenes"]
    scenes = []
    for scene, clean in zip([s for s in plan["scenes"] if isinstance(s, dict)], cleaned, strict=True):
        scenes.append({**scene, "heading": clean["title"], "text": clean["takeaway"],
                       "narration": clean["narration"]})
    return {**plan, "scenes": scenes}


# ---------------------------------------------------------------------------
# Scenes and pictures
# ---------------------------------------------------------------------------


@dataclass
class Scene:
    kind: str
    chapter: int
    heading: str
    text: str
    highlights: list[str]
    items: list[dict]
    big_value: str
    columns: list[str]
    rows: list[list[str]]
    picture: str
    latex: list[str]
    narration: str
    figure_path: str = ""
    picture_path: str = ""
    item_paths: list[str] = field(default_factory=list)


def scenes_from_plan(plan: dict, figures: list[dict]) -> list[Scene]:
    pictures = {figure.get("number"): figure.get("png") for figure in figures}
    scenes = []
    for raw in plan.get("scenes") or []:
        if not isinstance(raw, dict) or raw.get("kind") not in KINDS:
            continue
        items = [item for item in raw.get("items") or [] if isinstance(item, dict)]
        scenes.append(Scene(
            kind=raw["kind"],
            chapter=int(raw.get("chapter") or 0),
            heading=_clean(raw.get("heading")),
            text=_clean(raw.get("text")),
            highlights=[_clean(value) for value in raw.get("highlights") or [] if _clean(value)],
            items=[{key: _clean(item.get(key)) for key in ("label", "detail", "picture")} for item in items],
            big_value=_clean(raw.get("big_value")),
            columns=[_clean(value) for value in raw.get("columns") or []][:4],
            rows=[[_clean(cell) for cell in row][:4] for row in (raw.get("rows") or []) if isinstance(row, list)][:6],
            picture=_clean(raw.get("picture")),
            latex=[str(value).strip() for value in raw.get("latex") or [] if str(value).strip()][:3],
            narration=_clean(raw.get("narration")),
            figure_path=str(pictures.get(raw.get("figure_number")) or "") if raw.get("kind") == "figure" else "",
        ))
    return scenes


def _clean(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def subject_accent(result: dict) -> tuple[str, str]:
    from app.core.subjects import detect_subject

    overview = result.get("overview") if isinstance(result.get("overview"), dict) else {}
    profile = detect_subject(result.get("title"), overview.get("course"), overview.get("audience"))
    return SUBJECT_ACCENTS.get(profile.key, DEFAULT_ACCENT)


def pictures_available() -> bool:
    from app.artifacts import illustrations

    return illustrations.illustrations_available()


def draw_pictures(scenes: list[Scene], folder: Path, *, topic: str, colour: str) -> list[Scene]:
    """Ask the image model for every sketch the storyboard describes (in parallel)."""
    from app.artifacts import illustrations

    if not pictures_available():
        return scenes
    jobs: list[tuple[int, int, str]] = []  # (scene, item or -1, description)
    for index, scene in enumerate(scenes):
        if scene.kind in {"agenda", "formula", "figure"}:
            continue
        if scene.kind in {"pair", "timeline"}:
            jobs += [(index, position, item["picture"]) for position, item in enumerate(scene.items)
                     if item.get("picture")]
        elif scene.picture:
            jobs.append((index, -1, scene.picture))
    jobs = jobs[: max(0, settings.video_sketch_max_pictures)]
    style = PICTURE_STYLE.format(colour=colour)

    def work(job: tuple[int, int, str]) -> tuple[int, int, str]:
        index, position, description = job
        path = folder / f"sketch-{index:02d}-{position + 1:02d}.png"
        prompt = f"For a lesson about {topic}. Draw: {description.strip()} {style}"
        try:
            illustrations.generate_image(prompt, path, aspect_ratio="1:1" if position >= 0 else "4:3")
            return index, position, str(path)
        except Exception as exc:  # noqa: BLE001 - a missing picture only simplifies the scene
            logger.warning("Sketch for scene %s skipped: %s", index + 1, exc)
            return index, position, ""

    updated = [replace(scene, item_paths=[""] * len(scene.items)) for scene in scenes]
    if not jobs:
        return updated
    with ThreadPoolExecutor(max_workers=min(4, len(jobs)), thread_name_prefix="sketch") as pool:
        for index, position, path in pool.map(work, jobs):
            if position < 0:
                updated[index].picture_path = path
            else:
                updated[index].item_paths[position] = path
    return updated


# ---------------------------------------------------------------------------
# Drawing
# ---------------------------------------------------------------------------


def _font(size: int, *, bold: bool = False):
    from app.artifacts.video import _font as video_font

    return video_font(size, bold=bold)


def paper():
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (WIDTH, HEIGHT), PAPER)
    draw = ImageDraw.Draw(image)
    for x in range(0, WIDTH, 48):
        draw.line((x, 0, x, HEIGHT), fill=GRID, width=1)
    for y in range(0, HEIGHT, 48):
        draw.line((0, y, WIDTH, y), fill=GRID, width=1)
    return image


def paste_sketch(image, path: str, box: tuple[int, int, int, int], *, align: str = "center") -> bool:
    """Lay a sketch onto the paper: white becomes transparent (multiply), size kept in proportion."""
    from PIL import Image, ImageChops

    if not path:
        return False
    try:
        with Image.open(path) as source:
            picture = source.convert("RGB")
    except (OSError, ValueError):
        return False
    width, height = box[2] - box[0], box[3] - box[1]
    scale = min(width / picture.width, height / picture.height, 1.8)  # fit the box; modest enlarging
    picture = picture.resize((max(1, round(picture.width * scale)), max(1, round(picture.height * scale))),
                             Image.Resampling.LANCZOS)
    x = box[0] + ((width - picture.width) // 2 if align == "center" else 0)
    y = box[1] + (height - picture.height) // 2
    region = image.crop((x, y, x + picture.width, y + picture.height))
    image.paste(ImageChops.multiply(region, picture), (x, y))
    return True


def _units(text: str) -> tuple[list[str], str]:
    if languages.detect_script(text) in languages.SPACELESS_SCRIPTS and text.count(" ") < len(text) / 12:
        return [character for character in text if character.strip()], ""
    return text.split(), " "


def _marked(tokens: list[str], highlights: list[str]) -> list[bool]:
    """Which tokens belong to a highlighted phrase."""
    flags = [False] * len(tokens)
    plain = [re.sub(r"[^\w]", "", token).casefold() for token in tokens]
    for phrase in highlights:
        target, _ = _units(phrase)
        target = [re.sub(r"[^\w]", "", word).casefold() for word in target]
        if not target or not any(target):
            continue
        for start in range(len(tokens) - len(target) + 1):
            if plain[start: start + len(target)] == target:
                for position in range(start, start + len(target)):
                    flags[position] = True
    return flags


def rich_text(draw, text: str, box: tuple[int, int, int, int], *, size: int, minimum: int = 22,
              highlights: list[str] | None = None, bold: bool = False, color: str = INK,
              align: str = "left", max_lines: int = 6, spacing: float = 1.28) -> int:
    """Wrapped text with highlighter marks behind key words; shrinks to fit. Returns bottom y."""
    if not text:
        return box[1]
    tokens, joiner = _units(text)
    flags = _marked(tokens, highlights or [])
    width, height = box[2] - box[0], box[3] - box[1]
    for current in range(size, minimum - 1, -2):
        font = _font(current, bold=bold)
        space = draw.textlength(" ", font=font) if joiner else 0
        lines: list[list[int]] = [[]]
        line_width = 0.0
        for position, token in enumerate(tokens):
            token_width = draw.textlength(token, font=font)
            extra = token_width + (space if lines[-1] else 0)
            if lines[-1] and line_width + extra > width:
                lines.append([position])
                line_width = token_width
            else:
                lines[-1].append(position)
                line_width += extra
        line_height = current * spacing
        if len(lines) <= max_lines and len(lines) * line_height <= height:
            break
    lines = lines[:max_lines]
    y = box[1]
    for line in lines:
        widths = [draw.textlength(tokens[i], font=font) for i in line]
        total = sum(widths) + space * (len(line) - 1)
        x = box[0] + ((width - total) / 2 if align == "center" else 0)
        # Highlighter first, so the words sit on top of it.
        hx = x
        for i, token_width in zip(line, widths, strict=True):
            if flags[i]:
                following = line.index(i) + 1 < len(line) and flags[line[line.index(i) + 1]]
                draw.rectangle((hx - 4, y + current * 0.12, hx + token_width + (space if following else 0) + 4,
                                y + current * 1.12), fill=HIGHLIGHT)
            hx += token_width + space
        for i, token_width in zip(line, widths, strict=True):
            draw.text((x, y), tokens[i], font=font, fill=color)
            x += token_width + space
        y += line_height
    return int(y)


def card(draw, box, *, accent: str, fill: str = "#FFFFFF", radius: int = 22, offset: int = 9) -> None:
    """A white card with a dark outline and a coloured offset shadow, like a sticky note."""
    x1, y1, x2, y2 = box
    draw.rounded_rectangle((x1 + offset, y1 + offset, x2 + offset, y2 + offset), radius=radius, fill=accent)
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=INK, width=3)


def soft_panel(draw, box, *, radius: int = 26) -> None:
    draw.rounded_rectangle(box, radius=radius, fill="#EFEFEC")


def outlined_text(draw, xy, text: str, *, size: int, accent: str, bold: bool = True) -> None:
    """Big outlined numbers with a coloured shadow, as in a hand-made poster."""
    font = _font(size, bold=bold)
    x, y = xy
    draw.text((x + 10, y + 10), text, font=font, fill=accent)
    draw.text((x, y), text, font=font, fill="#FFFFFF", stroke_width=max(4, size // 28), stroke_fill=INK)


# ---------------------------------------------------------------------------
# Scene layouts. Each returns a list of frames that build the scene up step by step.
# ---------------------------------------------------------------------------


def render_scene(scene: Scene, *, chapters: list[dict], accent: str, workspace: Path, index: int,
                 title: str) -> list[Path]:
    from PIL import Image, ImageDraw

    layers = _LAYOUTS.get(scene.kind, _points)(scene, chapters=chapters, accent=accent,
                                                 workspace=workspace, title=title)
    frames: list[Path] = []
    image = paper() if scene.kind != "chapter" else _chapter_background(accent)
    for step, layer in enumerate(layers):
        layer(image, ImageDraw.Draw(image))
        path = workspace / f"sketch-scene-{index:02d}-{step:02d}.png"
        image.resize(VIDEO_SIZE, Image.Resampling.LANCZOS).save(path, format="PNG")
        frames.append(path)
    return frames


def _chapter_background(accent: str):
    from PIL import Image

    return Image.new("RGB", (WIDTH, HEIGHT), accent)


def _title(scene: Scene, *, accent: str, title: str, **_):
    def picture(image, draw):
        draw.rounded_rectangle((150, 330, 1770, 1010), radius=30, fill="#FFFFFF", outline=INK, width=3)
        draw.rounded_rectangle((1770 - 12, 340, 1784, 1020), radius=8, fill=accent)
        draw.ellipse((185, 365, 213, 393), fill=accent)
        if not paste_sketch(image, scene.picture_path, (420, 370, 1500, 990)):
            rich_text(draw, scene.text, (300, 600, 1620, 760), size=48, align="center", color=MUTED)

    def heading(image, draw):
        rich_text(draw, scene.heading or title, (200, 60, 1720, 320), size=112, minimum=60, bold=True,
                  align="center", max_lines=2, spacing=1.12)

    return [picture, heading]


def _agenda(scene: Scene, *, chapters: list[dict], accent: str, **_):
    count = max(1, len(chapters))
    columns = count if count <= 3 else 3 if count != 4 else 2
    rows = (count + columns - 1) // columns
    card_w, card_h, gap = (460, 300, 70) if columns == 3 else (560, 300, 90)
    left = (WIDTH - (columns * card_w + (columns - 1) * gap)) // 2
    top = (HEIGHT - (rows * card_h + (rows - 1) * 70)) // 2

    def one(position: int):
        def layer(image, draw):
            chapter = chapters[position]
            x = left + (position % columns) * (card_w + gap)
            y = top + (position // columns) * (card_h + 70)
            card(draw, (x, y, x + card_w, y + card_h), accent=accent)
            draw.text((x + 34, y + 26), str(position + 1), font=_font(52, bold=True), fill=accent)
            rich_text(draw, chapter.get("title", ""), (x + 34, y + 100, x + card_w - 40, y + card_h - 50),
                      size=44, minimum=28, max_lines=3)
            draw.ellipse((x + card_w - 58, y + card_h - 58, x + card_w - 32, y + card_h - 32), fill=accent,
                         outline=INK, width=2)
        return layer

    return [one(position) for position in range(len(chapters))] or [lambda image, draw: None]


def _question(scene: Scene, **_):
    def picture(image, draw):
        paste_sketch(image, scene.picture_path, (560, 90, 1360, 520))

    def text(image, draw):
        rich_text(draw, scene.text or scene.heading, (260, 560, 1660, 960), size=88, minimum=50,
                  highlights=scene.highlights, align="center", max_lines=3, spacing=1.18)

    return [picture, text]


def _chapter(scene: Scene, *, chapters: list[dict], accent: str, **_):
    number = max(1, scene.chapter)
    chapter = chapters[number - 1] if number - 1 < len(chapters) else {"title": scene.heading, "subtitle": scene.text}

    def panel(image, draw):
        outlined_text(draw, (110, 150), str(number), size=560, accent=INK)
        draw.rounded_rectangle((560, 300, 1920 + 60, 820), radius=140, fill="#FFFFFF", outline=INK, width=5)

    def words(image, draw):
        bottom = rich_text(draw, chapter.get("title") or scene.heading, (680, 400, 1340, 640), size=84,
                           minimum=50, max_lines=2, spacing=1.12)
        rich_text(draw, chapter.get("subtitle") or scene.text, (684, bottom + 16, 1340, 760), size=44,
                  minimum=30, max_lines=2, color=MUTED)
        paste_sketch(image, scene.picture_path, (1360, 330, 1880, 790))

    return [panel, words]


def _big_fact(scene: Scene, *, accent: str, **_):
    def picture(image, draw):
        paste_sketch(image, scene.picture_path, (80, 140, 860, 940))

    def value(image, draw):
        font_size = 300 if len(scene.big_value) <= 4 else 200 if len(scene.big_value) <= 8 else 130
        font = _font(font_size, bold=True)
        width = draw.textlength(scene.big_value, font=font)
        x = 900 + max(0, (900 - width) / 2)
        outlined_text(draw, (x, 220), scene.big_value, size=font_size, accent=accent)

    def text(image, draw):
        rich_text(draw, scene.text or scene.heading, (920, 640, 1820, 940), size=56, minimum=34,
                  highlights=scene.highlights, align="center", max_lines=3)

    return [picture, value, text]


def _pair(scene: Scene, **_):
    def one(position: int):
        def layer(image, draw):
            item = scene.items[position] if position < len(scene.items) else {}
            x = 120 + position * 860
            soft_panel(draw, (x, 120, x + 820, 960))
            path = scene.item_paths[position] if position < len(scene.item_paths) else ""
            if not paste_sketch(image, path, (x + 90, 150, x + 730, 640)):
                draw.ellipse((x + 330, 300, x + 490, 460), outline=MUTED, width=4)
            label = item.get("label", "")
            sentence = f"{label} {item.get('detail', '')}".strip() if label and not item.get("detail", "").startswith(label) \
                else item.get("detail", "") or label
            rich_text(draw, sentence, (x + 50, 680, x + 770, 940), size=46, minimum=30,
                      highlights=[label] if label else [], max_lines=4)
        return layer

    return [one(0), one(1)]


def _timeline(scene: Scene, *, accent: str, **_):
    count = max(1, min(4, len(scene.items)))
    slot = (WIDTH - 200) // count

    def axis(image, draw):
        if scene.heading:
            rich_text(draw, scene.heading, (100, 50, 1820, 140), size=50, minimum=36, bold=True,
                      highlights=scene.highlights, max_lines=1)
        draw.line((100, 560, WIDTH - 100, 560), fill=INK, width=4)

    def one(position: int):
        def layer(image, draw):
            item = scene.items[position]
            x = 100 + position * slot
            path = scene.item_paths[position] if position < len(scene.item_paths) else ""
            paste_sketch(image, path, (x + 20, 170, x + slot - 20, 530))
            draw.ellipse((x + 6, 548, x + 30, 572), fill=accent)
            font = _font(40, bold=True)
            label = item.get("label", "")
            label_width = min(slot - 40, draw.textlength(label, font=font) + 40)
            draw.rounded_rectangle((x + 20, 600, x + 20 + label_width, 670), radius=10, fill="#FFFFFF",
                                   outline=INK, width=3)
            rich_text(draw, label, (x + 40, 612, x + slot - 30, 668), size=40, minimum=26, max_lines=1)
            rich_text(draw, item.get("detail", ""), (x + 20, 700, x + slot - 30, 960), size=34, minimum=24,
                      color=MUTED, max_lines=4)
        return layer

    return [axis, *[one(position) for position in range(count)]]


def _table(scene: Scene, **_):
    columns = scene.columns or [""]
    rows = scene.rows
    has_picture = bool(scene.picture_path)
    right = 1300 if has_picture else 1800
    left = 120
    col_w = (right - left) / len(columns)
    row_h = min(110, 760 / (len(rows) + 1))
    top = 140 + (800 - row_h * (len(rows) + 1)) / 2

    def head(image, draw):
        if scene.heading:
            rich_text(draw, scene.heading, (left, 50, 1800, 130), size=50, minimum=34, bold=True,
                      highlights=scene.highlights, max_lines=1)
        draw.rectangle((left, top, right, top + row_h), fill="#EDEDEA")
        for c, name in enumerate(columns):
            rich_text(draw, name, (int(left + c * col_w + 24), int(top + row_h * 0.25), int(left + (c + 1) * col_w - 12),
                                   int(top + row_h)), size=40, minimum=24, bold=True, color=MUTED, max_lines=1)
        if has_picture:
            paste_sketch(image, scene.picture_path, (1340, 160, 1840, 960))

    def body(image, draw):
        for r, row in enumerate(rows, start=1):
            y = top + r * row_h
            draw.line((left, y + row_h, right, y + row_h), fill="#D8D8D3", width=2)
            for c in range(len(columns)):
                value = row[c] if c < len(row) else ""
                rich_text(draw, value, (int(left + c * col_w + 24), int(y + row_h * 0.22), int(left + (c + 1) * col_w - 12),
                                        int(y + row_h)), size=44, minimum=24, bold=c == 0, max_lines=2,
                          spacing=1.1)

    return [head, body]


def _definition(scene: Scene, *, accent: str, **_):
    def panel(image, draw):
        draw.rounded_rectangle((110, 200, 1380, 880), radius=36, fill=accent)
        draw.line((170, 270, 1320, 270), fill=INK, width=3)
        paste_sketch(image, scene.picture_path, (1180, 150, 1840, 960))

    def words(image, draw):
        bottom = rich_text(draw, scene.heading, (170, 520, 1300, 680), size=86, minimum=52, bold=True,
                           color="#FFFFFF", max_lines=2, spacing=1.1)
        rich_text(draw, scene.text, (174, bottom + 10, 1300, 860), size=44, minimum=30, color="#FFFFFF",
                  max_lines=3)

    return [panel, words]


def _points(scene: Scene, *, accent: str, **_):
    has_picture = bool(scene.picture_path)
    right = 1060 if has_picture else 1800

    def picture(image, draw):
        paste_sketch(image, scene.picture_path, (1080, 90, 1860, 990))
        rich_text(draw, scene.heading, (110, 290, right, 400), size=56, minimum=36, bold=True,
                  highlights=scene.highlights, max_lines=2)

    def one(position: int):
        def layer(image, draw):
            item = scene.items[position]
            y = 420 + position * 110
            draw.ellipse((120, y + 22, 138, y + 40), fill=INK)
            text = item.get("label", "") + (f": {item['detail']}" if item.get("detail") else "")
            rich_text(draw, text, (160, y, right, y + 104), size=42, minimum=26, max_lines=2, spacing=1.15)
        return layer

    return [picture, *[one(position) for position in range(min(5, len(scene.items)))]]


def _steps(scene: Scene, *, accent: str, **_):
    has_picture = bool(scene.picture_path)
    right = 1260 if has_picture else 1800

    def question(image, draw):
        card(draw, (100, 70, right, 250), accent=accent)
        rich_text(draw, scene.heading or scene.text, (140, 100, right - 40, 230), size=46, minimum=30,
                  bold=True, highlights=scene.highlights, max_lines=2)
        paste_sketch(image, scene.picture_path, (1320, 300, 1860, 980))

    count = min(5, len(scene.items))
    row = min(150, 720 / max(1, count))

    def one(position: int):
        def layer(image, draw):
            item = scene.items[position]
            y = 310 + position * row
            draw.ellipse((110, y, 174, y + 64), fill=accent, outline=INK, width=3)
            draw.text((131, y + 8), str(position + 1), font=_font(40, bold=True), fill="#FFFFFF")
            bottom = rich_text(draw, item.get("label", ""), (200, y + 4, right, y + row * 0.55), size=40,
                               minimum=26, max_lines=1, bold=True)
            if item.get("detail"):
                rich_text(draw, item["detail"], (200, bottom, right, y + row - 6), size=36, minimum=24,
                          color=MUTED, max_lines=1, highlights=[item["detail"]] if position == count - 1 else [])
        return layer

    return [question, *[one(position) for position in range(count)]]


def _formula(scene: Scene, *, workspace: Path, **_):
    from PIL import Image

    from app.visuals.equations import render_latex

    rendered = []
    for number, latex in enumerate(scene.latex, start=1):
        try:
            picture = render_latex(latex, workspace / f"sketch-formula-{id(scene)}-{number}.png", size=60,
                                   color=INK, display=True)
            rendered.append(str(picture.png))
        except Exception as exc:  # noqa: BLE001 - one bad formula must not stop the scene
            logger.info("Skipped a formula in a sketch scene: %s", exc)
            continue

    def heading(image, draw):
        rich_text(draw, scene.heading, (120, 70, 1800, 170), size=56, minimum=36, bold=True,
                  highlights=scene.highlights, max_lines=1)

    # One shared scale, so every formula in the scene has the same type size.
    slot = 640 / max(1, len(rendered))
    scale = 1.0
    for path in rendered:
        with Image.open(path) as source:
            scale = min(scale, 1440 / source.width, (slot - 50) / source.height)

    def one(position: int):
        def layer(image, draw):
            y = 200 + position * slot
            soft_panel(draw, (200, int(y), 1720, int(y + slot - 30)))
            _paste_png(image, rendered[position], (240, int(y + 10), 1680, int(y + slot - 40)), scale=scale)
        return layer

    def text(image, draw):
        rich_text(draw, scene.text, (200, 880, 1720, 1030), size=44, minimum=28, highlights=scene.highlights,
                  align="center", max_lines=2)

    return [heading, *[one(position) for position in range(len(rendered))], text]


def _paste_png(image, path: str, box, *, scale: float = 1.0) -> None:
    """A transparent PNG (formula) placed in the middle of the box at the given scale."""
    from PIL import Image

    with Image.open(path) as source:
        picture = source.convert("RGBA")
    picture = picture.resize((max(1, round(picture.width * scale)), max(1, round(picture.height * scale))),
                             Image.Resampling.LANCZOS)
    x = box[0] + (box[2] - box[0] - picture.width) // 2
    y = box[1] + (box[3] - box[1] - picture.height) // 2
    image.paste(picture, (x, y), picture)


def _figure(scene: Scene, **_):
    def heading(image, draw):
        rich_text(draw, scene.heading, (120, 60, 1800, 160), size=54, minimum=34, bold=True,
                  highlights=scene.highlights, max_lines=1)

    def picture(image, draw):
        draw.rounded_rectangle((120, 190, 1800, 960), radius=24, fill="#FFFFFF", outline="#D8D8D3", width=2)
        paste_sketch(image, scene.figure_path, (150, 215, 1770, 935))
        if scene.text:
            rich_text(draw, scene.text, (160, 975, 1760, 1060), size=36, minimum=24, color=MUTED,
                      align="center", max_lines=1, highlights=scene.highlights)

    return [heading, picture]


def _closing(scene: Scene, **_):
    def picture(image, draw):
        paste_sketch(image, scene.picture_path, (560, 80, 1360, 540))

    def text(image, draw):
        rich_text(draw, scene.text or scene.heading, (240, 580, 1680, 980), size=84, minimum=48,
                  highlights=scene.highlights, align="center", max_lines=3, spacing=1.18)

    return [picture, text]


_LAYOUTS = {
    "title": _title, "agenda": _agenda, "question": _question, "chapter": _chapter,
    "big_fact": _big_fact, "pair": _pair, "timeline": _timeline, "table": _table,
    "definition": _definition, "points": _points, "steps": _steps, "formula": _formula,
    "figure": _figure, "closing": _closing,
}


# ---------------------------------------------------------------------------
# The video
# ---------------------------------------------------------------------------


def create_sketch_video(result: dict, path: Path, *, min_minutes: int, max_minutes: int) -> Path:
    """Plan, draw, narrate and assemble the hand-drawn lesson video."""
    from app.artifacts import captions as caption_tools
    from app.artifacts import presenter
    from app.artifacts import video as V

    figures = V.lesson_figures(path.parent)
    plan = generate_plan(result, min_minutes=min_minutes, max_minutes=max_minutes, figures=figures)
    accent, colour = subject_accent(result)
    chapters = [chapter for chapter in plan.get("chapters") or [] if isinstance(chapter, dict)]
    title = _clean(plan.get("title")) or V._text(result.get("title"), "Lesson")
    scenes = scenes_from_plan(plan, figures)
    if len(scenes) < 4:
        raise RuntimeError("The video script did not contain enough scenes.")

    path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = V._ffmpeg_executable()
    minimum_seconds, maximum_seconds = min_minutes * 60, max_minutes * 60
    with TemporaryDirectory(prefix="sketch-video-", dir=path.parent) as name:
        workspace = Path(name)
        scenes = draw_pictures(scenes, workspace, topic=title, colour=colour)
        prepared = []
        narration_seconds = 0.0
        for index, scene in enumerate(scenes, start=1):
            frames = render_scene(scene, chapters=chapters, accent=accent, workspace=workspace,
                                  index=index, title=title)
            audio = workspace / f"sketch-scene-{index:02d}.wav"
            V._create_narration(scene.narration, audio)
            seconds = V._trim_narration_silence(audio)
            if seconds <= 0.1:
                raise RuntimeError(f"Narration for scene {index} was empty or unreadable.")
            prepared.append((scene, frames, audio, seconds))
            narration_seconds += seconds

        minimum_spoken = max(minimum_seconds * V.MINIMUM_AUDIO_COVERAGE, minimum_seconds - len(prepared))
        if narration_seconds < minimum_spoken:
            raise RuntimeError(
                "The narration is too short for the requested video length "
                f"({narration_seconds:.0f}s of speech; at least {minimum_spoken:.0f}s is needed)."
            )
        # A short breath after each scene, as a teacher pauses before the next drawing.
        pause = 1.0
        tempo = max(1.0, (narration_seconds + pause * len(prepared)) / maximum_seconds)
        if tempo > V.MAX_AUDIO_TEMPO:
            raise RuntimeError("The narration is longer than the maximum video length allows.")
        playback = narration_seconds / tempo
        pause = max(pause, (minimum_seconds - playback) / len(prepared))
        if playback + pause * len(prepared) > maximum_seconds:
            pause = max(0.0, (maximum_seconds - playback) / len(prepared))
        durations = [seconds / tempo + pause for _, _, _, seconds in prepared]

        notice = presenter.label_image(workspace / "notice.png", T("Narrated with an AI voice"), size=16)
        credit = presenter.label_image(workspace / "credit.png", T("Made with Kairoz Scholar Studio by Kairoz"), size=16)
        segments: list[Path] = []
        subtitles: list[tuple[float, float, str]] = []
        previous: Path | None = None
        elapsed = 0.0
        for index, ((scene, frames, audio, seconds), duration) in enumerate(
            zip(prepared, durations, strict=True), start=1
        ):
            overlays = []
            if index == 1:
                overlays.append((notice, VIDEO_SIZE[0] - 24 - V._png_width(notice), 16,
                                 f"between(t,0.4,{min(duration, 9.0):.2f})"))
            if index == len(prepared):
                overlays.append((credit, VIDEO_SIZE[0] - 24 - V._png_width(credit), 16,
                                 f"gte(t,{max(0.0, duration - 4.5):.2f})"))
            segment = workspace / f"sketch-scene-{index:02d}.mp4"
            V._render_segment(
                ffmpeg, frames[-1], audio, segment, duration, scene_index=index, tempo=tempo,
                stages=frames, previous_frame=previous, is_last=index == len(prepared),
                visual_type="sketch", captions=None, overlays=overlays, entry_transition="fade",
            )
            if settings.video_captions_enabled:
                subtitles += [(elapsed + start, elapsed + end, text) for start, end, text in
                              caption_tools.timed_captions(scene.narration, seconds / tempo)]
            elapsed += duration
            segments.append(segment)
            previous = frames[-1]

        rendered = workspace / "sketch-video.mp4"
        srt = caption_tools.write_srt(subtitles, workspace / "captions.srt") if subtitles else None
        V._concatenate_segments(ffmpeg, segments, rendered, maximum_seconds, subtitles=srt)
        length = V._media_duration(ffmpeg, rendered)
        if length < minimum_seconds - 1.0 or length > maximum_seconds + 1.0:
            raise RuntimeError(f"Video verification failed: the video is {length:.0f}s long.")
        V._verify_scene_progression(ffmpeg, rendered, durations)
        rendered.replace(path)
    if not path.exists() or path.stat().st_size == 0:
        raise RuntimeError("Video rendering did not produce a playable MP4 file.")
    return path
