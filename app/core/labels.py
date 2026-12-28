"""Fixed labels (headings, captions, button-like text) in the lesson's language.

Documents, slides and videos contain fixed English labels such as "Learning Objectives",
"Key idea" or "Part 2 of 5". Code wraps each one in T("..."). Before a lesson in another
language is exported, `prepare(language)` collects every T("...") label from the exporter
source files, translates the missing ones in one request and caches them under
DATA_DIR/labels, so each language is translated only once. T() then returns the translation.
English lessons, mock mode and any translation failure keep the English labels.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path

from app.core import languages
from app.core.config import settings

logger = logging.getLogger(__name__)

_SOURCES = (
    "app/artifacts/generator.py",
    "app/artifacts/guide_html.py",
    "app/artifacts/slides.py",
    "app/artifacts/video.py",
    "app/artifacts/image_video.py",
    "app/artifacts/learner_labels.py",
)
_LABEL = re.compile(r"""\b(?:T|fmt)\(\s*"((?:[^"\\]|\\.)+)"\s*[,)]""")
_current: ContextVar[dict[str, str] | None] = ContextVar("label_translations", default=None)
# True while a student's study pack is built: teacher labels become learner labels.
_learner: ContextVar[bool] = ContextVar("learner_labels", default=False)
_lock = threading.Lock()

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "labels": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {"english": {"type": "string"}, "translation": {"type": "string"}},
                "required": ["english", "translation"],
            },
        }
    },
    "required": ["labels"],
}


def T(text: str) -> str:
    """The label in the current lesson language (English when no translation is loaded)."""
    if _learner.get():
        text = _learner_text(text)
    table = _current.get()
    if not table:
        return text
    core = text.strip()
    suffix = ""
    if core.endswith(":"):
        core, suffix = core[:-1].rstrip(), ":"
    translated = table.get(core)
    if not translated:
        return text
    leading = text[: len(text) - len(text.lstrip())]
    trailing = text[len(text.rstrip()):]
    return f"{leading}{translated}{suffix}{trailing}"


def _learner_text(text: str) -> str:
    from app.artifacts.learner_labels import LEARNER_LABELS

    core = text.strip()
    suffix = ""
    if core.endswith(":"):
        core, suffix = core[:-1].rstrip(), ":"
    swapped = LEARNER_LABELS.get(core)
    if not swapped:
        return text
    leading = text[: len(text) - len(text.lstrip())]
    trailing = text[len(text.rstrip()):]
    return f"{leading}{swapped}{suffix}{trailing}"


@contextmanager
def for_learner(on: bool):
    """Build a student's study pack: labels speak to the student instead of a teacher."""
    token = _learner.set(bool(on))
    try:
        yield
    finally:
        _learner.reset(token)


def fmt(template: str, **values) -> str:
    """Translate a label with placeholders, e.g. fmt("Part {number} of {total}", ...)."""
    return T(template).format(**values)


@lru_cache(maxsize=1)
def all_labels() -> tuple[str, ...]:
    root = Path(__file__).resolve().parents[2]
    found: dict[str, None] = {}
    for relative in _SOURCES:
        path = root / relative
        if not path.exists():
            continue
        for match in _LABEL.finditer(path.read_text(encoding="utf-8")):
            label = bytes(match.group(1), "utf-8").decode("unicode_escape").strip()
            if label.endswith(":"):
                label = label[:-1].rstrip()
            if label:
                found[label] = None
    return tuple(found)


@contextmanager
def using_labels(language: object):
    """Inside this block T() returns labels in `language`."""
    token = _current.set(prepare(language))
    try:
        yield
    finally:
        _current.reset(token)


def prepare(language: object) -> dict[str, str] | None:
    """Translations for every label, loading the cache and translating what is missing."""
    name = languages.normalize_language(language)
    if languages.is_english(name):
        return None
    cache = _cache_path(name)
    table: dict[str, str] = {}
    if cache.exists():
        try:
            table = json.loads(cache.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            table = {}
    missing = [label for label in all_labels() if label not in table]
    if missing and settings.llm_service_mode.lower() != "mock" and settings.openai_api_key:
        with _lock:
            try:
                table.update(_translate(name, missing))
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_text(json.dumps(table, ensure_ascii=False, indent=1), encoding="utf-8")
            except Exception as exc:  # noqa: BLE001 - English labels are an acceptable fallback
                logger.warning("Label translation to %s failed: %s", name, exc)
    return table or None


def _cache_path(language: str) -> Path:
    slug = re.sub(r"[^a-z0-9]+", "-", language.casefold()).strip("-")[:30] or "language"
    digest = hashlib.sha1(language.casefold().encode("utf-8")).hexdigest()[:8]
    return settings.data_dir / "labels" / f"{slug}-{digest}.json"


def _translate(language: str, labels: list[str]) -> dict[str, str]:
    from app.core.openai_client import create_openai_client

    client = create_openai_client(api_key=settings.openai_api_key)
    instructions = (
        f"Translate each English label from a teaching document, slide deck or lesson video into "
        f"{language}. Use the short, natural wording a teacher in that language would print on a "
        "worksheet or slide. Keep placeholders such as {number} or {total} exactly as they are. "
        "Keep capital-letter labels in capitals if the script has capitals. Return every label."
    )
    translations: dict[str, str] = {}
    for start in range(0, len(labels), 120):
        batch = labels[start:start + 120]
        response = client.responses.create(
            model=settings.openai_model,
            instructions=instructions,
            input=json.dumps({"labels": batch}, ensure_ascii=False),
            max_output_tokens=8000,
            store=False,
            text={"format": {"type": "json_schema", "name": "labels", "schema": SCHEMA, "strict": True}},
        )
        for item in json.loads(response.output_text).get("labels", []):
            english, translated = str(item.get("english", "")).strip(), str(item.get("translation", "")).strip()
            if english in batch and translated and _placeholders(english) == _placeholders(translated):
                translations[english] = translated
    return translations


def _placeholders(text: str) -> set[str]:
    return set(re.findall(r"\{[a-z_]+\}", text))
