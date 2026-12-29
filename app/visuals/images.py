"""Pictures for figures: real photos from Wikimedia Commons, and illustrations from Gemini.

Real things (an organ, a monument, a machine, a landform) are shown with a real photo or drawing
from Wikimedia Commons. Only openly licensed files are used (public domain, CC0, CC BY, CC BY-SA),
and every one carries a credit line with the author and licence, as those licences require.
Non-commercial (NC) and no-derivatives (ND) files are never used.

Before a photo is used, an AI check looks at it and confirms it really shows what the lesson
needs, so a search for "heart" never puts a Valentine's card in an anatomy guide. The same check
finds where named parts are, for the numbered markers on a labelled photo.

Scenes and situations (a market, a courtroom) are drawn as illustrations by the Gemini image
model, with no text in them; labels are added by code.

Every step can fail without stopping a lesson: no photo means the section keeps its diagram.
"""

from __future__ import annotations

import hashlib
import html
import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from app.core.config import settings

logger = logging.getLogger(__name__)

COMMONS_API = "https://commons.wikimedia.org/w/api.php"
# Since 2026 Wikimedia serves thumbnails only in standard widths (20, 40, 60, 120, 250, 330, 500,
# 960, 1280, 1920, 3840 px; https://w.wiki/GHai). Other widths, such as the 1600 px used before,
# are refused to apps with "429 Use thumbnail steps", so no searched picture could be downloaded.
COMMONS_THUMB_WIDTH = 1280
ALLOWED_LICENCES = re.compile(r"^(?:public domain|pd\b|cc0|cc[- ]by(?:[- ]sa)?(?:[- ]\d(?:\.\d)?)?(?:[- ]\w+)?$)",
                              re.IGNORECASE)
BLOCKED_LICENCES = re.compile(r"\b(?:nc|nd|non-?commercial|no ?deriv|fair use|copyrighted)\b", re.IGNORECASE)


@dataclass
class Picture:
    path: Path
    credit: str  # "Photo: Jane Doe, CC BY-SA 4.0, via Wikimedia Commons"
    source_url: str
    title: str


class PictureUnavailable(RuntimeError):
    pass


def _user_agent() -> str:
    # Wikimedia asks every client to identify itself with a way to reach its operator.
    contact = settings.wikimedia_contact or settings.research_contact_email or "no-contact-configured"
    return f"KairozResearchAssistant/1.0 (educational lesson figures; {contact})"


def _get_json(url: str) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": _user_agent()})
    with urllib.request.urlopen(request, timeout=settings.figure_image_timeout_seconds) as response:
        return json.loads(response.read().decode("utf-8"))


def _get_bytes(url: str, limit: int = 12 * 1024 * 1024) -> bytes:
    import time
    import urllib.error

    request = urllib.request.Request(url, headers={"User-Agent": _user_agent()})
    for attempt in range(2):
        try:
            with urllib.request.urlopen(request, timeout=settings.figure_image_timeout_seconds) as response:
                data = response.read(limit + 1)
            break
        except urllib.error.HTTPError as exc:
            # The image servers ask busy clients to slow down (429/503): wait once, then retry.
            if exc.code not in (429, 503) or attempt:
                raise
            try:
                wait = float(exc.headers.get("Retry-After") or 2)
            except ValueError:
                wait = 2.0
            time.sleep(min(max(wait, 0.5), 4.0))
    if len(data) > limit:
        raise PictureUnavailable("image too large")
    return data


def _plain(value: str) -> str:
    text = re.sub(r"<[^>]+>", " ", html.unescape(str(value or "")))
    return " ".join(text.split())


def licence_ok(short_name: str) -> bool:
    name = _plain(short_name)
    if not name or BLOCKED_LICENCES.search(name):
        return False
    return bool(ALLOWED_LICENCES.match(name))


COMMONS_MIMES = {"image/jpeg", "image/png", "image/webp", "image/tiff", "image/svg+xml"}


class SearchUnavailable(RuntimeError):
    """The picture service answered with an error (rate limit, blocked client, bad key)."""


def search_commons(query: str, *, limit: int = 8) -> list[dict]:
    """Openly licensed photos, drawings and diagrams on Commons matching the query, best first.

    SVG diagrams are included (most labelled anatomy, science and engineering diagrams on Commons
    are SVG); Commons sends them as PNG thumbnails, which are used like any other picture."""
    params = {
        "action": "query",
        "format": "json",
        "generator": "search",
        "gsrsearch": query,
        "gsrnamespace": "6",
        "gsrlimit": str(limit * 3),
        "prop": "imageinfo",
        "iiprop": "url|extmetadata|size|mime",
        "iiurlwidth": str(COMMONS_THUMB_WIDTH),
    }
    data = _get_json(f"{COMMONS_API}?{urllib.parse.urlencode(params)}")
    if data.get("error"):
        raise SearchUnavailable(f"Commons: {(data['error'] or {}).get('code')} {(data['error'] or {}).get('info', '')[:120]}")
    pages = sorted((data.get("query") or {}).get("pages", {}).values(), key=lambda p: p.get("index", 0))
    found = []
    for page in pages:
        info = (page.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata") or {}
        licence = _plain((meta.get("LicenseShortName") or {}).get("value", ""))
        if not licence_ok(licence):
            continue
        mime = info.get("mime")
        if mime not in COMMONS_MIMES:
            continue
        if mime != "image/svg+xml" and min(info.get("width") or 0, info.get("height") or 0) < 400:
            continue  # a vector drawing has no real size; any thumbnail of it is sharp
        artist = _plain((meta.get("Artist") or {}).get("value", "")) or "Unknown author"
        found.append({
            "title": page.get("title", "").removeprefix("File:"),
            "url": info.get("thumburl") or info.get("url"),
            "page": info.get("descriptionurl") or "",
            "credit": f"Image: {artist[:80]}, {licence}, via Wikimedia Commons",
            "source": "wikimedia",
        })
        if len(found) >= limit:
            break
    return found


OPENVERSE_API = "https://api.openverse.org/v1/images/"
OPENVERSE_LICENCES = {"cc0": "CC0", "pdm": "Public domain", "by": "CC BY", "by-sa": "CC BY-SA"}


def search_openverse(query: str, *, limit: int = 8) -> list[dict]:
    """Openly licensed pictures from across the web (Flickr, museums, libraries, Wikimedia and
    other collections) through Openverse. Only licences that allow commercial use and changes."""
    params = {"q": query, "license": ",".join(OPENVERSE_LICENCES), "page_size": str(min(20, limit * 2)),
              "mature": "false", "extension": "jpg,jpeg,png,webp"}
    headers = {"User-Agent": _user_agent()}
    if settings.openverse_token:
        headers["Authorization"] = f"Bearer {settings.openverse_token}"
    request = urllib.request.Request(f"{OPENVERSE_API}?{urllib.parse.urlencode(params)}", headers=headers)
    with urllib.request.urlopen(request, timeout=settings.figure_image_timeout_seconds) as response:
        data = json.loads(response.read().decode("utf-8"))
    found = []
    for item in data.get("results") or []:
        licence = OPENVERSE_LICENCES.get(str(item.get("license") or "").lower())
        if not licence or not item.get("url"):
            continue
        if item.get("width") and item.get("height") and min(item["width"], item["height"]) < 400:
            continue
        version = str(item.get("license_version") or "").strip()
        licence_text = f"{licence} {version}".strip() if licence.startswith("CC BY") else licence
        creator = _plain(item.get("creator") or "") or "Unknown author"
        provider = _plain(item.get("source") or item.get("provider") or "Openverse")
        found.append({
            "title": _plain(item.get("title") or "")[:120] or query,
            "url": item["url"],
            "page": item.get("foreign_landing_url") or "",
            "credit": f"Image: {creator[:80]}, {licence_text}, via {provider.title()} (Openverse)",
            "source": "openverse",
        })
        if len(found) >= limit:
            break
    return found


BRAVE_IMAGES_API = "https://api.search.brave.com/res/v1/images/search"


def web_images_enabled() -> bool:
    return bool(settings.picture_web_search_enabled and settings.brave_search_api_key)


def search_web_images(query: str, *, limit: int = 8) -> list[dict]:
    """Pictures from anywhere on the web (Brave Image Search; BRAVE_SEARCH_API_KEY). Their licence
    is not known, so the credit names the website they come from."""
    if not web_images_enabled():
        return []
    params = {"q": query, "count": str(min(50, limit * 3)), "safesearch": "strict", "spellcheck": "1"}
    request = urllib.request.Request(f"{BRAVE_IMAGES_API}?{urllib.parse.urlencode(params)}", headers={
        "Accept": "application/json", "X-Subscription-Token": settings.brave_search_api_key})
    try:
        with urllib.request.urlopen(request, timeout=settings.figure_image_timeout_seconds) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise SearchUnavailable(f"Brave image search HTTP {exc.code}") from exc
    found = []
    for item in data.get("results") or []:
        props = item.get("properties") or {}
        url = props.get("url") or (item.get("thumbnail") or {}).get("src")
        if not url:
            continue
        if props.get("width") and props.get("height") and min(props["width"], props["height"]) < 400:
            continue
        site = item.get("source") or (item.get("meta_url") or {}).get("hostname") or "the web"
        found.append({
            "title": _plain(item.get("title") or "")[:120] or query,
            "url": url,
            "fallback_url": (item.get("thumbnail") or {}).get("src") or "",
            "page": item.get("url") or "",
            "credit": f"Image: {site}",
            "source": "web",
        })
        if len(found) >= limit:
            break
    return found


def _save_jpeg(data: bytes, path: Path) -> None:
    from PIL import Image, ImageOps

    with Image.open(BytesIO(data)) as picture:
        picture = ImageOps.exif_transpose(picture)
        if picture.mode != "RGB":
            background = Image.new("RGB", picture.size, "white")
            rgba = picture.convert("RGBA")
            background.paste(rgba, mask=rgba.split()[-1])
            picture = background
        picture.thumbnail((1600, 1600))
        picture.save(path, format="JPEG", quality=88)


def find_photo(query: str, *, topic: str, need: str, work: Path) -> Picture:
    """The first openly licensed Commons picture that the AI check confirms shows `need`."""
    if not settings.figure_photos_enabled:
        raise PictureUnavailable("photos are turned off")
    cache = settings.data_dir / "image_cache" / hashlib.sha256(query.lower().encode()).hexdigest()[:24]
    cache.mkdir(parents=True, exist_ok=True)
    try:
        candidates = search_commons(query)
    except Exception as exc:
        raise PictureUnavailable(f"search failed: {exc}") from exc
    for candidate in candidates[: settings.figure_photo_candidates]:
        # Keyed by the file's address so a cached picture always matches its credit line.
        path = cache / f"{hashlib.sha256(str(candidate['url']).encode()).hexdigest()[:20]}.jpg"
        try:
            if not path.exists():
                _save_jpeg(_get_bytes(candidate["url"]), path)
            if not suitable(path, need=need, topic=topic):
                continue
        except Exception as exc:  # noqa: BLE001
            logger.info("Photo candidate skipped (%s): %s", candidate["title"], exc)
            continue
        target = work / "photo.jpg"
        target.write_bytes(path.read_bytes())
        return Picture(target, candidate["credit"], candidate["page"], candidate["title"])
    raise PictureUnavailable("no suitable openly licensed picture found")


# ---------------------------------------------------------------------------
# AI checks: is this the right picture, and where are its parts?
# ---------------------------------------------------------------------------


def _jpeg_bytes(path: Path) -> bytes:
    from app.agents.grading import answer_image

    return answer_image(path.read_bytes())


def suitable(path: Path, *, need: str, topic: str) -> bool:
    from app.agents.structured import BOOLEAN, STRING, is_mock, strict_object, structured_call

    if is_mock() or not settings.figure_verify_photos:
        return True
    answer, _ = structured_call(
        name="picture_check",
        schema=strict_object({"suitable": BOOLEAN, "reason": STRING}),
        instructions=(
            "You choose pictures for a university or school textbook. Say whether this picture "
            "clearly and accurately shows what is needed, is appropriate for students, has no "
            "watermark or large text over it, and is not a cartoon, meme or advertisement."
        ),
        task={"needed": need, "lesson_topic": topic},
        images=[_jpeg_bytes(path)],
        max_output_tokens=800,
        reasoning_effort="low",
    )
    return bool(answer.get("suitable"))


def locate_parts(path: Path, names: list[str]) -> list[tuple[float, float] | None]:
    """Where each named part is in the picture, as fractions of width and height (or None)."""
    from app.agents.structured import (
        BOOLEAN,
        NUMBER,
        STRING,
        array_of,
        is_mock,
        strict_object,
        structured_call,
    )

    if not names:
        return []
    if is_mock():
        return [(0.3 + 0.4 * i / max(len(names) - 1, 1), 0.5) for i in range(len(names))]
    answer, _ = structured_call(
        name="part_locations",
        schema=strict_object({
            "parts": array_of(strict_object({"name": STRING, "visible": BOOLEAN, "x": NUMBER, "y": NUMBER}))
        }),
        instructions=(
            "For each named part, say whether it is visible in the picture and give the point at its "
            "centre, as x and y from 0 (left/top) to 1000 (right/bottom). Mark a part not visible "
            "rather than guessing."
        ),
        task={"parts": names},
        images=[_jpeg_bytes(path)],
        max_output_tokens=2000,
        reasoning_effort="low",
    )
    found = {p.get("name", "").strip().lower(): p for p in answer.get("parts") or []}
    points: list[tuple[float, float] | None] = []
    for name in names:
        part = found.get(name.strip().lower())
        if not part or not part.get("visible"):
            points.append(None)
            continue
        x, y = float(part.get("x", -1)), float(part.get("y", -1))
        points.append((x / 1000, y / 1000) if 0 <= x <= 1000 and 0 <= y <= 1000 else None)
    return points


# ---------------------------------------------------------------------------
# Illustrations (Gemini)
# ---------------------------------------------------------------------------


def make_illustration(description: str, *, topic: str, work: Path) -> Picture:
    from app.artifacts import illustrations

    if not settings.figure_illustrations_enabled or not illustrations.illustrations_available():
        raise PictureUnavailable("illustrations are not available")
    path = work / "illustration.png"
    try:
        illustrations.generate_image(illustrations.build_prompt(description, topic), path)
    except Exception as exc:
        raise PictureUnavailable(f"illustration failed: {exc}") from exc
    return Picture(path, "", "", description)
