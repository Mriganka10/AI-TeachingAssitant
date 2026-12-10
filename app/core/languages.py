"""Languages, scripts and fonts for lessons, videos and documents in any language.

* A lesson or picture video can be made in any language. The language is a free-text name such
  as "Hindi", "Bengali", "Tamil" or "Japanese"; the models write in it and the narrator speaks it.
* Text is drawn with a font that covers the language's script. Script fonts such as Noto Sans
  Bengali do not include English letters, so they are merged once with a Latin font of the same
  design and cached; English terms and formulas inside Bengali text then show correctly.
* Indian and other complex scripts need "shaping" (joining letters and vowel signs). Pillow does
  this only when its optional Raqm library works, which is not the case on most Windows
  machines. ShapedFont shapes with HarfBuzz and draws with FreeType instead, so videos look the
  same on Windows, macOS and Linux.
* Word counts drive video length. Languages written without spaces (Chinese, Japanese, Thai...)
  are counted by characters.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import threading
import unicodedata
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_LANGUAGE = "English"

# Language name (lower case, English or native) -> script. Unknown names fall back to detecting
# the script from the text itself.
_LANGUAGE_SCRIPTS: dict[str, str] = {
    **dict.fromkeys(
        ["hindi", "हिन्दी", "हिंदी", "marathi", "मराठी", "nepali", "नेपाली", "sanskrit", "संस्कृतम्",
         "konkani", "maithili", "dogri", "bodo", "bhojpuri", "awadhi", "rajasthani", "chhattisgarhi",
         "magahi", "haryanvi"],
        "devanagari",
    ),
    **dict.fromkeys(["bengali", "bangla", "বাংলা", "assamese", "অসমীয়া", "manipuri", "meitei", "bishnupriya"], "bengali"),
    **dict.fromkeys(["punjabi", "panjabi", "ਪੰਜਾਬੀ", "gurmukhi"], "gurmukhi"),
    **dict.fromkeys(["gujarati", "ગુજરાતી"], "gujarati"),
    **dict.fromkeys(["odia", "oriya", "ଓଡ଼ିଆ"], "oriya"),
    **dict.fromkeys(["tamil", "தமிழ்"], "tamil"),
    **dict.fromkeys(["telugu", "తెలుగు"], "telugu"),
    **dict.fromkeys(["kannada", "ಕನ್ನಡ", "tulu"], "kannada"),
    **dict.fromkeys(["malayalam", "മലയാളം"], "malayalam"),
    **dict.fromkeys(["sinhala", "sinhalese", "සිංහල"], "sinhala"),
    **dict.fromkeys(["santali", "ᱥᱟᱱᱛᱟᱲᱤ"], "olchiki"),
    **dict.fromkeys(["urdu", "اردو", "arabic", "العربية", "persian", "farsi", "فارسی", "kashmiri",
                     "sindhi", "pashto", "uyghur", "kurdish"], "arabic"),
    **dict.fromkeys(["hebrew", "yiddish"], "hebrew"),
    **dict.fromkeys(["thai", "ไทย"], "thai"),
    **dict.fromkeys(["lao"], "lao"),
    **dict.fromkeys(["khmer", "cambodian"], "khmer"),
    **dict.fromkeys(["burmese", "myanmar"], "myanmar"),
    **dict.fromkeys(["tibetan", "dzongkha"], "tibetan"),
    **dict.fromkeys(["amharic", "tigrinya"], "ethiopic"),
    **dict.fromkeys(["georgian"], "georgian"),
    **dict.fromkeys(["armenian"], "armenian"),
    **dict.fromkeys(["chinese", "mandarin", "cantonese", "中文", "汉语", "普通话"], "han"),
    **dict.fromkeys(["japanese", "日本語"], "kana"),
    **dict.fromkeys(["korean", "한국어"], "hangul"),
}

# Unicode blocks of each script (for detecting the script of a piece of text).
_SCRIPT_RANGES: tuple[tuple[int, int, str], ...] = (
    (0x0900, 0x097F, "devanagari"), (0xA8E0, 0xA8FF, "devanagari"),
    (0x0980, 0x09FF, "bengali"), (0x0A00, 0x0A7F, "gurmukhi"), (0x0A80, 0x0AFF, "gujarati"),
    (0x0B00, 0x0B7F, "oriya"), (0x0B80, 0x0BFF, "tamil"), (0x0C00, 0x0C7F, "telugu"),
    (0x0C80, 0x0CFF, "kannada"), (0x0D00, 0x0D7F, "malayalam"), (0x0D80, 0x0DFF, "sinhala"),
    (0x1C50, 0x1C7F, "olchiki"), (0xABC0, 0xABFF, "meetei"),
    (0x0600, 0x06FF, "arabic"), (0x0750, 0x077F, "arabic"), (0xFB50, 0xFDFF, "arabic"),
    (0xFE70, 0xFEFF, "arabic"), (0x0590, 0x05FF, "hebrew"),
    (0x0E00, 0x0E7F, "thai"), (0x0E80, 0x0EFF, "lao"), (0x1780, 0x17FF, "khmer"),
    (0x1000, 0x109F, "myanmar"), (0x0F00, 0x0FFF, "tibetan"), (0x1200, 0x139F, "ethiopic"),
    (0x10A0, 0x10FF, "georgian"), (0x0530, 0x058F, "armenian"),
    (0x3040, 0x30FF, "kana"), (0x31F0, 0x31FF, "kana"),
    (0xAC00, 0xD7AF, "hangul"), (0x1100, 0x11FF, "hangul"), (0x3130, 0x318F, "hangul"),
    (0x4E00, 0x9FFF, "han"), (0x3400, 0x4DBF, "han"), (0xF900, 0xFAFF, "han"),
    (0x3000, 0x303F, "han"), (0xFF00, 0xFFEF, "han"),
)
# Scripts written without spaces between words: counted by characters.
SPACELESS_SCRIPTS = {"han", "kana", "thai", "lao", "khmer", "myanmar"}
CHARACTERS_PER_WORD = 2.0
# Scripts that need shaping to look right (joining, reordering, stacked vowel signs).
COMPLEX_SCRIPTS = {
    "devanagari", "bengali", "gurmukhi", "gujarati", "oriya", "tamil", "telugu", "kannada",
    "malayalam", "sinhala", "olchiki", "meetei", "arabic", "hebrew", "thai", "lao", "khmer",
    "myanmar", "tibetan",
}
# Sample character used to check that a font really covers a script.
_SAMPLE = {
    "devanagari": "क", "bengali": "ক", "gurmukhi": "ਕ", "gujarati": "ક", "oriya": "କ",
    "tamil": "க", "telugu": "క", "kannada": "ಕ", "malayalam": "ക", "sinhala": "ක",
    "olchiki": "ᱚ", "meetei": "ꯀ", "arabic": "ب", "hebrew": "ב", "thai": "ก", "lao": "ກ",
    "khmer": "ក", "myanmar": "က", "tibetan": "ཀ", "ethiopic": "ሀ", "georgian": "ა",
    "armenian": "ա", "kana": "あ", "hangul": "한", "han": "中", "latin": "A",
}
_NOTO_NAMES = {
    "devanagari": "Devanagari", "bengali": "Bengali", "gurmukhi": "Gurmukhi",
    "gujarati": "Gujarati", "oriya": "Oriya", "tamil": "Tamil", "telugu": "Telugu",
    "kannada": "Kannada", "malayalam": "Malayalam", "sinhala": "Sinhala", "olchiki": "OlChiki",
    "meetei": "MeeteiMayek", "arabic": "Arabic", "hebrew": "Hebrew", "thai": "Thai", "lao": "Lao",
    "khmer": "Khmer", "myanmar": "Myanmar", "ethiopic": "Ethiopic", "georgian": "Georgian",
    "armenian": "Armenian",
}
# Windows fonts that ship with the system, by script (regular, bold).
_WINDOWS_FONTS = {
    **dict.fromkeys(
        ["devanagari", "bengali", "gurmukhi", "gujarati", "oriya", "tamil", "telugu", "kannada",
         "malayalam", "sinhala", "olchiki", "meetei"],
        (("Nirmala.ttf", "Nirmala.ttc", "NirmalaUI.ttf"), ("NirmalaB.ttf", "NirmalaB.ttc", "NirmalaUI-Bold.ttf")),
    ),
    **dict.fromkeys(["arabic", "hebrew", "georgian", "armenian"], (("segoeui.ttf",), ("segoeuib.ttf",))),
    **dict.fromkeys(["thai", "lao", "khmer"], (("LeelawUI.ttf", "leelawui.ttf"), ("LeelaUIb.ttf", "leelauib.ttf"))),
    "myanmar": (("mmrtext.ttf",), ("mmrtextb.ttf",)),
    "tibetan": (("himalaya.ttf",), ("himalaya.ttf",)),
    "ethiopic": (("ebrima.ttf",), ("ebrimabd.ttf",)),
    "han": (("msyh.ttc", "simsun.ttc"), ("msyhbd.ttc", "simsun.ttc")),
    "kana": (("YuGothR.ttc", "meiryo.ttc", "msgothic.ttc"), ("YuGothB.ttc", "meiryob.ttc", "msgothic.ttc")),
    "hangul": (("malgun.ttf",), ("malgunbd.ttf",)),
    "latin": (("arial.ttf", "segoeui.ttf"), ("arialbd.ttf", "segoeuib.ttf")),
}
# Font names that Word and PowerPoint should use for each script.
_OFFICE_FONTS = {
    **dict.fromkeys(
        ["devanagari", "bengali", "gurmukhi", "gujarati", "oriya", "tamil", "telugu", "kannada",
         "malayalam", "sinhala", "olchiki", "meetei"],
        "Nirmala UI",
    ),
    "arabic": "Segoe UI", "hebrew": "Segoe UI", "thai": "Leelawadee UI", "lao": "Leelawadee UI",
    "khmer": "Leelawadee UI", "myanmar": "Myanmar Text", "tibetan": "Microsoft Himalaya",
    "ethiopic": "Ebrima", "georgian": "Sylfaen", "armenian": "Sylfaen", "han": "Microsoft YaHei",
    "kana": "Yu Gothic", "hangul": "Malgun Gothic",
}
_EAST_ASIAN = {"han", "kana", "hangul"}
_LATIN_COMPANIONS = (
    "/usr/share/fonts/truetype/noto/NotoSans-{weight}.ttf",
    "/usr/share/fonts/noto/NotoSans-{weight}.ttf",
    "/usr/share/fonts/google-noto/NotoSans-{weight}.ttf",
)
_SYSTEM_FONT_DIRS = (
    "C:/Windows/Fonts",
    "/usr/share/fonts",
    "/usr/local/share/fonts",
    "/Library/Fonts",
    "/System/Library/Fonts",
)

# ElevenLabs Multilingual v2 speaks these 29 languages; others use the newer multilingual model.
ELEVENLABS_V2_LANGUAGES = {
    "english", "japanese", "chinese", "mandarin", "german", "hindi", "french", "korean",
    "portuguese", "italian", "spanish", "indonesian", "dutch", "turkish", "filipino", "tagalog",
    "polish", "swedish", "bulgarian", "romanian", "arabic", "czech", "greek", "finnish",
    "croatian", "malay", "slovak", "danish", "tamil", "ukrainian", "russian",
}

_lesson_script: ContextVar[str] = ContextVar("lesson_script", default="latin")
_lesson_language: ContextVar[str] = ContextVar("lesson_language", default=DEFAULT_LANGUAGE)
_merge_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Language names and scripts
# ---------------------------------------------------------------------------


def normalize_language(value: object) -> str:
    """A tidy language name; blank or unusable input means English."""
    text = " ".join(str(value or "").split())
    text = re.sub(r"[^\w\s()\-'/]", "", text, flags=re.UNICODE)[:40].strip()
    if not text:
        return DEFAULT_LANGUAGE
    return text[:1].upper() + text[1:] if text.isascii() else text


def is_english(language: object) -> bool:
    return normalize_language(language).casefold() in {"english", "en", "eng"}


# "(Cerebrum)", "[Photosynthesis]": an English gloss after a translated term. Two or more letters,
# so formulas such as "(x + 1)" or labels such as "(a)" are left alone.
_ENGLISH_GLOSS = re.compile(r"\s*[(\[]\s*[A-Za-z][A-Za-z .,'’/&-]*[A-Za-z.]\s*[)\]]")


def spoken_text(text: str, language: object | None = None) -> str:
    """Narration as it should be spoken.

    Lessons in other languages show an English term in brackets after the translated one, such
    as "সেরিব্রাম (Cerebrum)". Read aloud, that says the same word twice, because the translated
    term is often the English word in another script. The brackets stay on screen; the voice
    says the term once. Doubled words are left alone: in many languages they are normal speech
    ("ধীরে ধীরে", "धीरे धीरे").
    """
    language = current_language() if language is None else language
    spoken = str(text or "")
    if not is_english(language):
        spoken = _ENGLISH_GLOSS.sub("", spoken)
    return re.sub(r"[ \t]{2,}", " ", spoken).strip()


def script_for_language(language: object) -> str:
    """The script a language is usually written in ("latin" when unknown or Latin-based)."""
    name = normalize_language(language).casefold()
    if name in _LANGUAGE_SCRIPTS:
        return _LANGUAGE_SCRIPTS[name]
    first = name.split("(")[0].split("/")[0].strip()
    if first in _LANGUAGE_SCRIPTS:
        return _LANGUAGE_SCRIPTS[first]
    detected = detect_script(name)
    return detected


def _char_script(character: str) -> str | None:
    code = ord(character)
    for start, end, script in _SCRIPT_RANGES:
        if start <= code <= end:
            return script
    return None


def detect_script(text: object) -> str:
    """The main non-Latin script in a text, or "latin"."""
    counts: dict[str, int] = {}
    for character in str(text or ""):
        script = _char_script(character)
        if script:
            counts[script] = counts.get(script, 0) + 1
    if not counts:
        return "latin"
    script = max(counts, key=counts.get)
    # Japanese text mixes kana with Chinese characters; any kana means Japanese.
    if script == "han" and counts.get("kana"):
        return "kana"
    return script


def script_for(language: object = None, text: object = None) -> str:
    """The script to draw: from the text when it has one, otherwise from the language name."""
    detected = detect_script(text) if text else "latin"
    return detected if detected != "latin" else script_for_language(language)


def count_words(text: object) -> int:
    """Words for timing: space-separated words, plus characters of spaceless scripts / 2."""
    value = str(text or "")
    spaceless = sum(1 for character in value if _char_script(character) in SPACELESS_SCRIPTS)
    if not spaceless:
        return len(value.split())
    others = re.sub(
        r"[\u3040-\u30ff\u31f0-\u31ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u0e00-\u0eff"
        r"\u1780-\u17ff\u1000-\u109f\u3000-\u303f\uff00-\uffef]",
        " ",
        value,
    )
    return len(others.split()) + round(spaceless / CHARACTERS_PER_WORD)


SENTENCE_END = r"(?<=[.!?।॥。！？؟])\s*(?=\S)"


def split_sentences(text: object) -> list[str]:
    """Split at full stops of any script (., ।, 。, ؟ ...)."""
    value = str(text or "").strip()
    parts = re.split(r"(?<=[.!?])\s+|(?<=[।॥。！？؟])\s*", value)
    return [part.strip() for part in parts if part and part.strip()]


# ---------------------------------------------------------------------------
# Current lesson script (so drawing code picks the right font without extra arguments)
# ---------------------------------------------------------------------------


def current_script() -> str:
    return _lesson_script.get()


def current_language() -> str:
    return _lesson_language.get()


@contextmanager
def using_script(script: str | None):
    token = _lesson_script.set(script or "latin")
    try:
        yield
    finally:
        _lesson_script.reset(token)


@contextmanager
def using_language(language: object, sample_text: object = None):
    """Draw and narrate in `language` inside this block (script taken from the text if possible)."""
    name = normalize_language(language)
    script = script_for(name, sample_text)
    language_token = _lesson_language.set(name)
    script_token = _lesson_script.set(script)
    try:
        yield script
    finally:
        _lesson_script.reset(script_token)
        _lesson_language.reset(language_token)


def elevenlabs_model(language: object, *, default_model: str, other_model: str) -> str:
    """The configured model for English and the 29 Multilingual v2 languages, else the newer one."""
    name = normalize_language(language).casefold()
    if name in ELEVENLABS_V2_LANGUAGES or default_model != "eleven_multilingual_v2":
        return default_model
    return other_model


# ---------------------------------------------------------------------------
# Font files
# ---------------------------------------------------------------------------


def pango_family(script: str | None) -> str:
    """A font family name that Manim's text engine (Pango) can find for the script."""
    script = script or "latin"
    if script == "latin":
        return "DejaVu Sans"
    if os.name == "nt":
        return _OFFICE_FONTS.get(script, "Segoe UI")
    if script in _EAST_ASIAN:
        return {"han": "Noto Sans CJK SC", "kana": "Noto Sans CJK JP", "hangul": "Noto Sans CJK KR"}[script]
    return f"Noto Sans {_NOTO_NAMES[script]}" if script in _NOTO_NAMES else "DejaVu Sans"


def office_font(script: str | None) -> str | None:
    return _OFFICE_FONTS.get(script or "latin")


def is_east_asian(script: str | None) -> bool:
    return (script or "") in _EAST_ASIAN


@lru_cache(maxsize=256)
def _covers(path: str, characters: str, index: int = 0) -> bool:
    try:
        from fontTools.ttLib import TTFont

        font = TTFont(path, fontNumber=index, lazy=True)
        cmap = font.getBestCmap() or {}
        return all(ord(character) in cmap for character in characters)
    except Exception:  # noqa: BLE001 - unreadable or unsupported font file
        return False


def _font_dir() -> Path | None:
    from app.core.config import settings

    folder = getattr(settings, "font_dir", None) or os.environ.get("FONT_DIR")
    return Path(folder) if folder else None


def _candidates(script: str, bold: bool) -> list[Path]:
    weight = "Bold" if bold else "Regular"
    found: list[Path] = []
    folder = _font_dir()
    if folder and folder.is_dir():
        files = sorted(p for p in folder.rglob("*") if p.suffix.lower() in {".ttf", ".otf", ".ttc"})
        preferred = [p for p in files if ("bold" in p.stem.lower()) == bold]
        found += preferred + [p for p in files if p not in preferred]
    windows = _WINDOWS_FONTS.get(script)
    if windows:
        found += [Path("C:/Windows/Fonts") / name for name in windows[1 if bold else 0]]
    if script in _NOTO_NAMES:
        name = _NOTO_NAMES[script]
        for root in ("/usr/share/fonts/truetype/noto", "/usr/share/fonts/noto", "/usr/share/fonts/google-noto",
                     "/usr/share/fonts/opentype/noto"):
            found += [Path(root) / f"NotoSans{name}-{weight}.ttf", Path(root) / f"NotoSans{name}-Regular.ttf",
                      Path(root) / f"NotoSerif{name}-{weight}.ttf"]
    if script in _EAST_ASIAN:
        for root in ("/usr/share/fonts/opentype/noto", "/usr/share/fonts/noto-cjk", "/usr/share/fonts/google-noto-cjk"):
            found += [Path(root) / f"NotoSansCJK-{weight}.ttc", Path(root) / "NotoSansCJK-Regular.ttc"]
    if script == "latin":
        found += [Path(p.format(weight=weight)) for p in _LATIN_COMPANIONS]
        found += [Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else
                       "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")]
    return found


@lru_cache(maxsize=64)
def _system_search(script: str) -> tuple[str, ...]:
    """Last resort: any installed font file that covers the script (name hints checked first)."""
    sample = _SAMPLE.get(script, "A")
    hits: list[str] = []
    for root in _SYSTEM_FONT_DIRS:
        base = Path(root)
        if not base.is_dir():
            continue
        try:
            files = [p for p in base.rglob("*") if p.suffix.lower() in {".ttf", ".otf"}]
        except OSError:
            continue
        for path in files[:4000]:
            if _covers(str(path), sample):
                hits.append(str(path))
                if len(hits) >= 6:
                    return tuple(hits)
    return tuple(hits)


@lru_cache(maxsize=64)
def font_file(script: str = "latin", bold: bool = False) -> str | None:
    """A font file that covers `script` and, where possible, English letters too."""
    sample = _SAMPLE.get(script, "A")
    chosen: Path | None = None
    for candidate in _candidates(script, bold):
        if candidate.exists() and _covers(str(candidate), sample):
            chosen = candidate
            break
    if chosen is None and script != "latin":
        for path in _system_search(script):
            if ("bold" in Path(path).stem.lower()) == bold:
                chosen = Path(path)
                break
        if chosen is None and _system_search(script):
            chosen = Path(_system_search(script)[0])
    if chosen is None and bold and script != "latin":
        # No bold font covers this script (common on Windows): use the regular one. pil_font
        # thickens it so headings still look bold. Never fall back to an English-only font,
        # which would draw the letters as empty boxes.
        return font_file(script, False)
    if chosen is None:
        return None
    if script == "latin" or _covers(str(chosen), "Aa1"):
        return str(chosen)
    return _with_latin(str(chosen), bold)


def _with_latin(path: str, bold: bool) -> str:
    """Merge a script font with a Latin font of the same design, once, and cache the result."""
    from app.core.config import settings

    weight = "Bold" if bold else "Regular"
    companion = next((p.format(weight=weight) for p in _LATIN_COMPANIONS if Path(p.format(weight=weight)).exists()), None)
    if companion is None or path.lower().endswith(".ttc"):
        return path
    digest = hashlib.sha1(f"{path}|{companion}".encode()).hexdigest()[:12]
    target = settings.data_dir / "fonts" / f"{Path(path).stem}-latin-{digest}.ttf"
    if target.exists():
        return str(target)
    with _merge_lock:
        if target.exists():
            return str(target)
        try:
            from fontTools.merge import Merger, Options
            from fontTools.ttLib import TTFont

            if TTFont(path, lazy=True)["head"].unitsPerEm != TTFont(companion, lazy=True)["head"].unitsPerEm:
                return path
            merged = Merger(options=Options(drop_tables=["vmtx", "vhea", "MATH"])).merge([path, companion])
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_suffix(".tmp")
            merged.save(str(temporary))
            temporary.replace(target)
        except Exception as exc:  # noqa: BLE001 - the script font alone still works
            logger.warning("Could not add Latin letters to %s: %s", path, exc)
            return path
    return str(target)


def missing_font_message(script: str) -> str:
    noto = _NOTO_NAMES.get(script, "")
    hint = f"Noto Sans {noto}" if noto else "a Noto font for this language"
    return (
        f"No installed font covers this language's script ({script}). Install {hint} (free from "
        "fonts.google.com/noto) or put the font file in the folder set by FONT_DIR."
    )


# ---------------------------------------------------------------------------
# Drawing fonts for Pillow
# ---------------------------------------------------------------------------


def pil_font(size: int, *, bold: bool = False, script: str | None = None):
    """A Pillow font for the current lesson script (or the one given)."""
    from PIL import ImageFont

    script = script or current_script()
    path = font_file(script, bold)
    if path is None and script != "latin":
        # Only when no font covers the script at all (the video checks this before it starts).
        path = font_file("latin", bold)
    if path is None:
        return ImageFont.load_default()
    # A bold heading whose script has no bold font installed: thicken the regular letters.
    fake_bold = bold and script != "latin" and path == font_file(script, False)
    return _load(path, size, script in COMPLEX_SCRIPTS, fake_bold)


@lru_cache(maxsize=128)
def _load(path: str, size: int, complex_script: bool, fake_bold: bool = False):
    from PIL import ImageFont, features

    if fake_bold:
        try:
            return ShapedFont(path, size, embolden=True)
        except ImportError:
            pass  # without freetype-py the regular weight is used: readable, just not bold
    if not complex_script:
        return ImageFont.truetype(path, size=size)
    if features.check("raqm"):
        return ImageFont.truetype(path, size=size, layout_engine=ImageFont.Layout.RAQM)
    try:
        return ShapedFont(path, size)
    except ImportError:
        logger.warning(
            "Install uharfbuzz and freetype-py so Indian and other complex scripts are drawn "
            "correctly; letters may not join without them."
        )
        return ImageFont.truetype(path, size=size)


def _shaped_font_class():
    from PIL import Image, ImageFont

    class _ShapedFont(ImageFont.FreeTypeFont):
        """A Pillow font that shapes with HarfBuzz and renders glyphs with FreeType."""

        def __init__(self, path: str, size: int, embolden: bool = False) -> None:
            import freetype
            import uharfbuzz

            super().__init__(path, size=size, layout_engine=ImageFont.Layout.BASIC)
            data = Path(path).read_bytes()
            face = uharfbuzz.Face(uharfbuzz.Blob(data))
            self._hb = uharfbuzz.Font(face)
            self._hb_module = uharfbuzz
            self._upem = face.upem
            self._ft = freetype.Face(path)
            self._ft.set_char_size(int(size * 64))
            self._ft_module = freetype
            metrics = self._ft.size
            self._ascent = metrics.ascender / 64
            self._descent = -metrics.descender / 64
            self._lock = threading.Lock()
            self._shape_cache: dict[str, tuple] = {}
            # Synthetic bold: grow each outline by about 1/24 of the size (26.6 fixed point).
            self._embolden = max(64, int(size * 64 / 24)) if embolden else 0

        def _shape(self, text: str):
            cached = self._shape_cache.get(text)
            if cached is not None:
                return cached
            buffer = self._hb_module.Buffer()
            buffer.add_str(text)
            buffer.guess_segment_properties()
            self._hb_module.shape(self._hb, buffer, {})
            scale = self.size / self._upem
            glyphs = [
                (info.codepoint, pos.x_advance * scale, pos.x_offset * scale, pos.y_offset * scale)
                for info, pos in zip(buffer.glyph_infos, buffer.glyph_positions, strict=True)
            ]
            width = sum(advance for _, advance, _, _ in glyphs)
            result = (glyphs, width)
            if len(self._shape_cache) > 2048:
                self._shape_cache.clear()
            self._shape_cache[text] = result
            return result

        def getlength(self, text, mode="", direction=None, features=None, language=None):
            return self._shape(str(text))[1]

        def getbbox(self, text, mode="", direction=None, features=None, language=None,
                    stroke_width=0, anchor=None):
            width = self._shape(str(text))[1]
            left, top = self._anchor_offset(width, anchor)
            return (left, top, left + width, top + self._ascent + self._descent)

        def getmetrics(self):
            return round(self._ascent), round(self._descent)

        def _anchor_offset(self, width: float, anchor: str | None) -> tuple[float, float]:
            anchor = anchor or "la"
            horizontal, vertical = anchor[0], anchor[1]
            x = {"l": 0.0, "m": -width / 2, "r": -width}.get(horizontal, 0.0)
            y = {"a": 0.0, "t": 0.0, "m": -(self._ascent + self._descent) / 2 + 0.0,
                 "s": -self._ascent, "b": -(self._ascent + self._descent),
                 "d": -(self._ascent + self._descent)}.get(vertical, 0.0)
            return x, y

        def getmask2(self, text, mode="", direction=None, features=None, language=None,
                     stroke_width=0, anchor=None, ink=0, start=None, *args, **kwargs):
            glyphs, width = self._shape(str(text))
            height = round(self._ascent + self._descent) + 2
            spread = self._embolden // 64 + 1 if self._embolden else 0
            canvas = Image.new("L", (max(1, int(width) + 4 + spread), max(1, height + spread)), 0)
            pen = 0.0
            with self._lock:
                for glyph, advance, x_offset, y_offset in glyphs:
                    self._ft.load_glyph(glyph, self._ft_module.FT_LOAD_DEFAULT)
                    if self._embolden:
                        import ctypes

                        self._ft_module.raw.FT_Outline_Embolden(
                            ctypes.byref(self._ft.glyph.outline._FT_Outline), self._embolden
                        )
                    self._ft.glyph.render(self._ft_module.FT_RENDER_MODE_NORMAL)
                    bitmap = self._ft.glyph.bitmap
                    if bitmap.width and bitmap.rows:
                        rows = bytes(bitmap.buffer)
                        pitch = abs(bitmap.pitch)
                        packed = b"".join(rows[row * pitch: row * pitch + bitmap.width] for row in range(bitmap.rows))
                        piece = Image.frombytes("L", (bitmap.width, bitmap.rows), packed)
                        x = round(pen + x_offset) + self._ft.glyph.bitmap_left + 1
                        y = round(self._ascent - y_offset) - self._ft.glyph.bitmap_top + 1
                        region = (x, y, x + bitmap.width, y + bitmap.rows)
                        current = canvas.crop(region)
                        from PIL import ImageChops

                        canvas.paste(ImageChops.lighter(current, piece), region)
                    pen += advance
            if mode == "1":
                canvas = canvas.point(lambda value: 255 if value > 127 else 0, "1")
            left, top = self._anchor_offset(width, anchor)
            return canvas.im, (round(left) - 1, round(top) - 1)

        def getmask(self, text, mode="", *args, **kwargs):
            return self.getmask2(text, mode, *args, **kwargs)[0]

    return _ShapedFont


class _ShapedFontFactory:
    _cls = None

    def __call__(self, path: str, size: int, embolden: bool = False):
        if _ShapedFontFactory._cls is None:
            _ShapedFontFactory._cls = _shaped_font_class()
        return _ShapedFontFactory._cls(path, size, embolden)


ShapedFont = _ShapedFontFactory()


def text_needs_shaping(text: object) -> bool:
    return any(_char_script(character) in COMPLEX_SCRIPTS for character in str(text or ""))


def strip_marks(text: str) -> str:
    """Text without combining marks (used only for rough comparisons)."""
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
