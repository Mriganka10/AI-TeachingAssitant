"""Find a picture for the picture explainer when the person types a topic instead of uploading one.

The topic ("human brain anatomy") becomes two or three short search phrases, which are searched on
Wikimedia Commons. Only openly licensed files are used (public domain, CC0, CC BY, CC BY-SA; see
app/visuals/images.py), and each carries its credit line, which the video shows as the licences
require. An AI check looks at every candidate and keeps only clear pictures that really show the
topic and have parts worth explaining. The person then picks one of up to four pictures.

Found pictures are kept in DATA_DIR/picture_search under an id made from the file's address, so a
picked picture is the exact file that was checked, with its credit.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from pathlib import Path

from app.core.config import settings
from app.visuals import images

logger = logging.getLogger(__name__)

ID_PATTERN = re.compile(r"^[0-9a-f]{24}$")
MAX_CANDIDATES = 8
MAX_RESULTS = 4

QUERY_SYSTEM = """You help find a picture on Wikimedia Commons that a teacher can explain part by
part in a short video. Turn the person's topic (any language) into two or three short English
search phrases (2 to 5 words each) that would find a clear, labelled or well-structured diagram,
cross-section, map or photo of it. Put the most likely phrase first, e.g. for "how the heart
pumps blood": "human heart diagram", "heart anatomy labelled", "heart cross section".
If the topic is not something a picture can show, or is not suitable for students, return no
phrases."""

CHECK_SYSTEM = """You pick pictures for a student explainer video that tours a picture part by part.
Say whether this picture clearly and accurately shows the topic, has several distinct parts worth
explaining, is appropriate for school and university students, and has no watermark. Reject
cartoons, memes, advertisements, blurry or tiny pictures, and pictures of something else."""


class PictureSearchError(RuntimeError):
    """No usable picture could be found. The message is safe to show."""


def _folder() -> Path:
    folder = settings.data_dir / "picture_search"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def picture_id(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]


def search_queries(topic: str) -> list[str]:
    """Short English search phrases for the topic, best first."""
    from app.agents.structured import STRING, array_of, is_mock, strict_object, structured_call

    if is_mock():
        return [topic]
    answer, _ = structured_call(
        name="picture_queries",
        schema=strict_object({"queries": array_of(STRING)}),
        instructions=QUERY_SYSTEM,
        task={"topic": topic},
        max_output_tokens=600,
        reasoning_effort="low",
    )
    phrases = []
    for phrase in answer.get("queries") or []:
        phrase = " ".join(str(phrase).split())[:80]
        if phrase and phrase.lower() not in {p.lower() for p in phrases}:
            phrases.append(phrase)
    return phrases[:3]


def _is_suitable(path: Path, topic: str) -> bool:
    from app.agents.structured import BOOLEAN, STRING, is_mock, strict_object, structured_call

    if is_mock() or not settings.figure_verify_photos:
        return True
    answer, _ = structured_call(
        name="explainer_picture_check",
        schema=strict_object({"suitable": BOOLEAN, "reason": STRING}),
        instructions=CHECK_SYSTEM,
        task={"topic": topic},
        images=[images._jpeg_bytes(path)],
        max_output_tokens=800,
        reasoning_effort="low",
    )
    return bool(answer.get("suitable"))


def _fetch(candidate: dict, topic: str) -> dict | str:
    """Download, save and check one candidate. When it is unusable, why: "download", "check" or
    "rejected"."""
    found_id = picture_id(str(candidate["url"]))
    folder = _folder()
    path = folder / f"{found_id}.jpg"
    try:
        if not path.exists():
            images._save_jpeg(images._get_bytes(candidate["url"]), path)
    except Exception as exc:  # noqa: BLE001 - one bad candidate must not stop the search
        logger.warning("Picture candidate could not be downloaded (%s): %s", candidate.get("title"), exc)
        path.unlink(missing_ok=True)
        return "download"
    try:
        if not _is_suitable(path, topic):
            return "rejected"
    except Exception as exc:  # noqa: BLE001
        logger.warning("Picture candidate could not be checked (%s): %s", candidate.get("title"), exc)
        return "check"
    meta = {"id": found_id, "title": candidate.get("title", ""), "credit": candidate.get("credit", ""),
            "source_url": candidate.get("page", ""), "topic": topic}
    (folder / f"{found_id}.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return meta


def find_pictures(topic: str) -> list[dict]:
    """Up to four checked, openly licensed pictures for the topic: [{id, title, credit, source_url}]."""
    topic = " ".join(topic.split())[:200]
    if not topic:
        raise PictureSearchError("Type what the picture should show.")
    if not settings.figure_photos_enabled:
        raise PictureSearchError("Finding pictures is switched off. Upload your own picture instead.")
    queries = search_queries(topic)
    if not queries:
        raise PictureSearchError("This is not something a picture can show. Try other words.")
    candidates, seen, failures = [], set(), 0
    for query in queries:
        try:
            results = images.search_commons(query, limit=6)
        except Exception as exc:  # noqa: BLE001 - try the next phrase
            failures += 1
            logger.info("Picture search failed for %r: %s", query, exc)
            continue
        for item in results:
            if item.get("url") and item["url"] not in seen:
                seen.add(item["url"])
                candidates.append(item)
        if len(candidates) >= MAX_CANDIDATES:
            break
    if failures == len(queries):
        raise PictureSearchError("The picture library could not be reached. Try again, or upload your own picture.")
    if not candidates:
        raise PictureSearchError(
            "No openly licensed picture was found for this. Try other words, or upload your own picture."
        )
    # Each download runs in a copy of this request's context (settings chosen for the request).
    # Two at a time: the image servers slow down apps that ask for many files at once.
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(copy_context().run, _fetch, item, topic) for item in candidates[:MAX_CANDIDATES]]
        checked = [job.result() for job in jobs]
    found = [meta for meta in checked if isinstance(meta, dict)][:MAX_RESULTS]
    if found:
        return found
    if all(reason == "download" for reason in checked):
        raise PictureSearchError(
            "The picture library is busy and did not send the pictures. Try again in a minute, "
            "or upload your own picture."
        )
    if all(reason in ("download", "check") for reason in checked):
        raise PictureSearchError("The pictures could not be checked just now. Try again, or upload your own picture.")
    raise PictureSearchError(
        "No clear, openly licensed picture was found for this. Try other words, or upload your own picture."
    )


def load_found(found_id: str) -> tuple[Path, dict]:
    """A picture found earlier: (its JPEG, its title, credit and source)."""
    if not ID_PATTERN.match(found_id or ""):
        raise PictureSearchError("That picture was not found. Search again.")
    folder = _folder()
    path, meta = folder / f"{found_id}.jpg", folder / f"{found_id}.json"
    if not path.exists() or not meta.exists():
        raise PictureSearchError("That picture is no longer available. Search again.")
    return path, json.loads(meta.read_text(encoding="utf-8"))
