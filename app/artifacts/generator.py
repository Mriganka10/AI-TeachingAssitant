import contextvars
import json
import logging
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from docx import Document
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Inches, Pt, RGBColor
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFError, TTFont
from reportlab.platypus import Image as PdfImage
from reportlab.platypus import (
    KeepTogether,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from app.core import labels, languages
from app.core.config import settings
from app.core.labels import T, fmt

NAVY = "12243F"
CYAN = "22A6B6"
INK = "253247"
MUTED = "667386"
LIGHT = "F3F6FA"
ACCENT = "1F6F6A"  # the guide's one accent colour (teal), as in the figures
ACCENT_TINT = "E6F2F0"
LINE = "DDE4ED"
WHITE = "FFFFFF"
_OPTION_PREFIX = re.compile(r"^\s*(?:option\s+)?[A-Ha-h]\s*[.):\-]\s*", re.IGNORECASE)
_MATH_CHARACTERS = re.compile(
    r"[\u0370-\u03ff\u2070-\u209f\u2200-\u22ff\u00b5\u0176\u0177\u0232\u0233]"
)
_PDF_FONT_REGULAR = "Helvetica"
_PDF_FONT_BOLD = "Helvetica-Bold"
_SUBSCRIPT_TRANSLATION = str.maketrans("0123456789ijn", "₀₁₂₃₄₅₆₇₈₉ᵢⱼₙ")
_SUPERSCRIPT_TRANSLATION = str.maketrans("0123456789+-", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻")


def _plain_text(value: Any, fallback: str = "") -> str:
    if value is None:
        return fallback
    if isinstance(value, str):
        return _clean_generated_text(value.strip())
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, dict):
        for preferred_key in (
            "title",
            "text",
            "value",
            "name",
            "objective",
            "question",
            "summary",
            "description",
            "evidence",
        ):
            if preferred_key in value and value[preferred_key] is not None:
                return _plain_text(value[preferred_key], fallback)
        return "; ".join(f"{_humanize(key)}: {_plain_text(item)}" for key, item in value.items())
    if isinstance(value, (list, tuple)):
        return "\n".join(_plain_text(item) for item in value if item is not None)
    return str(value)


def _clean_generated_text(value: str) -> str:
    """Remove model-facing Markdown and tracking parameters from exported prose."""
    value = re.sub(
        r"\[([^\]]+)\]\((https?://[^)]+)\)",
        lambda match: f"{match.group(1)} ({_clean_url(match.group(2))})",
        value,
    )
    value = re.sub(r"(?<!\()https?://[^\s)]+", lambda match: _clean_url(match.group(0)), value)
    value = value.replace("utm_source=openai&", "").replace("?utm_source=openai", "")
    return _format_math_notation(value)


def _format_math_notation(value: str) -> str:
    """Convert common model notation into portable, readable Unicode mathematics."""
    replacements = {
        r"\hat{y}": "ŷ",
        r"\mu": "μ",
        r"\Sigma": "Σ",
        r"\sum": "Σ",
        r"\approx": "≈",
        r"\times": "×",
        r"\leq": "≤",
        r"\geq": "≥",
    }
    for source, replacement in replacements.items():
        value = value.replace(source, replacement)
    value = value.replace("$", "")
    value = re.sub(
        r"_\{([0-9ijn]+)\}|_([0-9ijn]+)",
        lambda match: (match.group(1) or match.group(2)).translate(_SUBSCRIPT_TRANSLATION),
        value,
    )
    value = re.sub(
        r"\^\{([0-9+\-]+)\}|\^([0-9+\-]+)",
        lambda match: (match.group(1) or match.group(2)).translate(_SUPERSCRIPT_TRANSLATION),
        value,
    )
    return value


def _objective_reference(item: Any) -> str:
    """Teacher-facing objective line with its ID and Bloom level, e.g. `LO1 (Understand): ...`."""
    if not isinstance(item, dict):
        return _plain_text(item)
    objective = _plain_text(item.get("objective") or item.get("text"))
    label = _plain_text(item.get("id"))
    if item.get("bloom_level"):
        label = f"{label} ({_plain_text(item.get('bloom_level'))})".strip()
    return f"{label}: {objective}" if label else objective


def _mcq_answer_key(item: dict) -> str:
    """Teacher answer-key text: correct option, rationale, and what the item assesses."""
    meta = " - ".join(
        value
        for value in (
            f"Objective {_plain_text(item.get('objective_id'))}" if item.get("objective_id") else "",
            _plain_text(item.get("difficulty")).capitalize(),
        )
        if value
    )
    return "\n".join(
        value
        for value in (
            _plain_text(item.get("answer")),
            _plain_text(item.get("explanation")),
            f"Assesses: {meta}" if meta else "",
        )
        if value
    )


def _mcq_option_text(value: Any) -> str:
    """Return an option without a model-supplied A./B)/Option C prefix."""
    return _OPTION_PREFIX.sub("", _plain_text(value), count=1).strip()


def _contains_math(text: Any) -> bool:
    return bool(_MATH_CHARACTERS.search(_plain_text(text)))


def _set_script_fonts(fonts) -> None:
    """Word picks the complex-script (w:cs) or East Asian font for non-Latin letters."""
    script = languages.current_script()
    name = languages.office_font(script)
    if script == "latin" or not name:
        return
    fonts.set(qn("w:cs"), name)
    if languages.is_east_asian(script):
        fonts.set(qn("w:eastAsia"), name)


def _register_script_pdf_fonts(script: str) -> tuple[str, str] | None:
    """Embed a font for the lesson's script (with English letters) and turn on shaping."""
    regular_path = languages.font_file(script, False)
    if regular_path is None:
        return None
    bold_path = languages.font_file(script, True) or regular_path
    regular, bold = f"DocScript-{script}", f"DocScript-{script}-Bold"
    if regular not in pdfmetrics.getRegisteredFontNames():
        try:
            pdfmetrics.registerFont(TTFont(regular, regular_path))
            pdfmetrics.registerFont(TTFont(bold, bold_path))
            pdfmetrics.registerFontFamily(regular, normal=regular, bold=bold, italic=regular, boldItalic=bold)
        except TTFError:
            return None
    return regular, bold


def _register_pdf_fonts() -> tuple[str, str]:
    """Register an embedded font that actually contains our mathematical glyphs."""
    global _PDF_FONT_REGULAR, _PDF_FONT_BOLD
    script = languages.current_script()
    if script != "latin":
        names = _register_script_pdf_fonts(script)
        if names:
            return names
    if _PDF_FONT_REGULAR != "Helvetica":
        return _PDF_FONT_REGULAR, _PDF_FONT_BOLD

    candidates = [
        (Path("C:/Windows/Fonts/segoeui.ttf"), Path("C:/Windows/Fonts/segoeuib.ttf")),
        (Path("C:/Windows/Fonts/calibri.ttf"), Path("C:/Windows/Fonts/calibrib.ttf")),
        (
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        ),
        (Path("C:/Windows/Fonts/arial.ttf"), Path("C:/Windows/Fonts/arialbd.ttf")),
        (
            Path(pdfmetrics.__file__).resolve().parents[1] / "fonts" / "Vera.ttf",
            Path(pdfmetrics.__file__).resolve().parents[1] / "fonts" / "VeraBd.ttf",
        ),
    ]
    for regular_path, bold_path in candidates:
        if not (regular_path.exists() and bold_path.exists()):
            continue
        try:
            regular = TTFont("DocSans", str(regular_path))
            bold = TTFont("DocSans-Bold", str(bold_path))
            required = "₀₁₂₃₄₅₆₇₈₉ᵢⱼₙ⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻Σŷμ√−"
            if any(
                ord(character) not in font.face.charToGlyph
                for font in (regular, bold)
                for character in required
            ):
                continue
            pdfmetrics.registerFont(regular)
            pdfmetrics.registerFont(bold)
            pdfmetrics.registerFontFamily(
                "DocSans",
                normal="DocSans",
                bold="DocSans-Bold",
                italic="DocSans",
                boldItalic="DocSans-Bold",
            )
        except TTFError:
            _PDF_FONT_REGULAR = "Helvetica"
            _PDF_FONT_BOLD = "Helvetica-Bold"
        else:
            _PDF_FONT_REGULAR = "DocSans"
            _PDF_FONT_BOLD = "DocSans-Bold"
            break
    return _PDF_FONT_REGULAR, _PDF_FONT_BOLD


def _clean_url(value: str) -> str:
    try:
        parts = urlsplit(value)
        query = urlencode(
            [
                (key, item)
                for key, item in parse_qsl(parts.query)
                if not key.lower().startswith("utm_")
            ]
        )
        return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))
    except ValueError:
        return value


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _humanize(value: str) -> str:
    return value.replace("_", " ").strip().title()


def _safe_title(value: Any) -> str:
    text = _plain_text(value, "output")
    # Keep letters and vowel signs of every script (Hindi, Bengali...); everything else becomes "-".
    kept = "".join(c if c.isalnum() or unicodedata.category(c).startswith("M") else "-" for c in text)
    return re.sub(r"-{2,}", "-", kept).strip("-")[:60] or "output"


# Running header on every DOCX/PDF page: these are the teacher's private copy.
REFERENCE_LABEL = "TEACHER'S GUIDE - CONTAINS ANSWER KEYS"  # T("TEACHER'S GUIDE - CONTAINS ANSWER KEYS")
REFERENCE_NOTE = (
    "This is the teacher's copy. It has the answer keys, model answers, timings and teaching "
    "notes, so keep it for your own use. Share the slides and the video with students."
)
# T("This is the teacher's copy. It has the answer keys, model answers, timings and teaching notes, so keep it for your own use. Share the slides and the video with students.")
SUPPORTED_AGENT_TYPES = ("teaching", "research")


def _document_subject(result: dict) -> str:
    overview = result.get("overview") if isinstance(result.get("overview"), dict) else {}
    subject = _plain_text(overview.get("course"))
    return "" if subject.lower() == "general" else subject


def _color(value: str) -> RGBColor:
    return RGBColor.from_string(value)




def create_artifacts(
    result: dict, *, agent_type: str = "teaching", output_dir: Path, author: str = ""
) -> list[Path]:
    """Write the teaching package as JSON, DOCX, PDF and PPTX, or a manuscript review.

    For research results this writes the review report (DOCX, PDF) and the revised manuscript
    (DOCX, PDF, and DOCX with tracked changes); see `research_docs`.

    DOCX and PDF are the teacher's guide; PPTX is the student presentation. `author` fills the
    document properties (for example the teacher's name). It defaults to blank so files never
    carry a tool or product name in their metadata.
    """
    if agent_type not in SUPPORTED_AGENT_TYPES:
        raise ValueError(f"Unsupported agent type: {agent_type}.")
    if agent_type == "research":
        # The manuscript review and the revised paper have their own exporters.
        from app.artifacts.research_docs import create_research_artifacts

        return create_research_artifacts(result, output_dir=output_dir, author=author)
    output_dir.mkdir(parents=True, exist_ok=True)
    base = _safe_title(result.get("title", "lesson"))
    json_path = output_dir / f"{base}.json"
    json_path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    # Each exporter writes a different file and has no shared mutable document state. Running
    # them together shortens the post-generation wait without changing any output format.
    # The lesson language picks fonts that cover its script in every file.
    sample = " ".join(str(result.get(key) or "") for key in ("title", "summary"))
    with (
        languages.using_language(result.get("language"), sample),
        labels.using_labels(result.get("language")),
        labels.for_learner(bool(result.get("for_learner"))),
    ):
        # Figures are drawn once and placed in the teacher's guide (DOCX and PDF).
        figures = _draw_figures(result, output_dir / FIGURES_DIR)
        guide = _with_figures(result, figures)
        builders = (
            (_create_docx, guide, output_dir / f"{base}.docx"),
            (_create_pdf, guide, output_dir / f"{base}.pdf"),
            (_create_pptx, guide, output_dir / f"{base}.pptx"),  # slides show the figures too
        )
        with ThreadPoolExecutor(max_workers=len(builders), thread_name_prefix="artifact") as executor:
            futures = [
                executor.submit(contextvars.copy_context().run, builder, content, destination, author=author)
                for builder, content, destination in builders
            ]
            generated = [future.result() for future in futures]
    return [json_path, *generated, *(Path(figure.png) for figure in figures if figure)]


# ---------------------------------------------------------------------------
# Lesson figures (drawn by app.visuals)
# ---------------------------------------------------------------------------

FIGURES_DIR = "figures"
FIGURE_MANIFEST = "figures.json"


def _draw_figures(result: dict, figures_dir: Path) -> list:
    """Draw one figure per lecture section. Never fails the documents: errors give no figure."""
    try:
        from app.visuals import render_lesson_figures

        figures = render_lesson_figures(result, figures_dir)
    except Exception:
        logging.getLogger(__name__).exception("Lesson figures could not be drawn")
        return []
    manifest = [
        {
            "section": index,
            "number": number,
            "filename": Path(figure.png).name,
            "kind": figure.kind,
            "caption": figure.caption,
            "alt_text": figure.alt_text,
            "credit": figure.credit,
            "source_url": figure.source_url,
        }
        for number, (index, figure) in enumerate(
            ((i, f) for i, f in enumerate(figures) if f), start=1
        )
    ]
    if manifest:
        (figures_dir / FIGURE_MANIFEST).write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
        )
    return figures


def figure_manifest(output_dir: Path) -> list[dict]:
    """The captions and file names of a lesson's figures, in order (empty when there are none)."""
    path = output_dir / FIGURES_DIR / FIGURE_MANIFEST
    if not path.exists():
        return []
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def _with_figures(result: dict, figures: list) -> dict:
    """A copy of the lesson whose section contents carry their drawn figure and its number."""
    if not any(figures):
        return result
    sections = []
    number = 0
    for index, section in enumerate(result.get("lecture_sections") or []):
        figure = figures[index] if index < len(figures) else None
        if figure and isinstance(section, dict) and isinstance(section.get("content"), dict):
            number += 1
            content = {**section["content"], "_figure": figure, "_figure_number": number}
            section = {**section, "content": content}
        sections.append(section)
    return {**result, "lecture_sections": sections}


def _figure_size(figure, max_width: float, max_height: float) -> tuple[float, float]:
    """Display size in inches. A full-width drawing (1000 units, 2000 px) fills max_width."""
    width = max_width * min(1.0, figure.width / 2000)
    height = width * figure.height / figure.width
    if height > max_height:
        width, height = width * max_height / height, max_height
    return width, height


def _figure_caption_text(figure, number: int) -> str:
    caption = fmt("Figure {number}", number=number)
    if figure.caption:
        caption = f"{caption}. {figure.caption}"
    return caption


# ---------------------------------------------------------------------------
# DOCX - standard_business_brief preset with academic-report named overrides
# ---------------------------------------------------------------------------


BODY_FONT = "Georgia"  # reading text (installed with Windows, macOS and Office)
HEAD_FONT = "Arial"  # headings, labels and table headers


def _set_docx_font(run, *, size: float, color: str = INK, bold: bool = False, font: str | None = None) -> None:
    font_name = "Cambria Math" if _contains_math(run.text) else (font or (HEAD_FONT if bold else BODY_FONT))
    run.font.name = font_name
    fonts = run._element.get_or_add_rPr().rFonts
    for attribute in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        fonts.set(qn(attribute), font_name)
    _set_script_fonts(fonts)
    run.font.size = Pt(size)
    run.font.color.rgb = _color(color)
    run.bold = bold


def _shade_cell(cell, fill: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shading = tc_pr.find(qn("w:shd"))
    if shading is None:
        shading = OxmlElement("w:shd")
        tc_pr.append(shading)
    shading.set(qn("w:fill"), fill)


def _set_cell_margins(cell, top: int = 90, start: int = 120, bottom: int = 90, end: int = 120):
    tc = cell._tc
    tc_pr = tc.get_or_add_tcPr()
    tc_mar = tc_pr.first_child_found_in("w:tcMar")
    if tc_mar is None:
        tc_mar = OxmlElement("w:tcMar")
        tc_pr.append(tc_mar)
    for margin, value in (("top", top), ("start", start), ("bottom", bottom), ("end", end)):
        node = tc_mar.find(qn(f"w:{margin}"))
        if node is None:
            node = OxmlElement(f"w:{margin}")
            tc_mar.append(node)
        node.set(qn("w:w"), str(value))
        node.set(qn("w:type"), "dxa")


def _set_table_borders(table) -> None:
    table_properties = table._tbl.tblPr
    borders = table_properties.find(qn("w:tblBorders"))
    if borders is None:
        borders = OxmlElement("w:tblBorders")
        table_properties.append(borders)
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        element = borders.find(qn(f"w:{edge}"))
        if element is None:
            element = OxmlElement(f"w:{edge}")
            borders.append(element)
        element.set(qn("w:val"), "single")
        element.set(qn("w:sz"), "4")
        element.set(qn("w:color"), "D9D9D9")


def _add_page_number(paragraph) -> None:
    paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    run = paragraph.add_run("Page ")
    _set_docx_font(run, size=9, color=MUTED)
    fld_char_1 = OxmlElement("w:fldChar")
    fld_char_1.set(qn("w:fldCharType"), "begin")
    instr_text = OxmlElement("w:instrText")
    instr_text.set(qn("xml:space"), "preserve")
    instr_text.text = "PAGE"
    fld_char_2 = OxmlElement("w:fldChar")
    fld_char_2.set(qn("w:fldCharType"), "end")
    run._r.extend([fld_char_1, instr_text, fld_char_2])


def _configure_docx(doc: Document, title: str, *, author: str = "") -> None:
    section = doc.sections[0]
    # A4, the paper size used in India and most of the world.
    section.page_width = Cm(21.0)
    section.page_height = Cm(29.7)
    section.top_margin = Cm(2.1)
    section.bottom_margin = Cm(2.0)
    section.left_margin = Cm(2.0)
    section.right_margin = Cm(2.0)
    section.header_distance = Inches(0.35)
    section.footer_distance = Inches(0.35)

    normal = doc.styles["Normal"]
    normal.font.name = BODY_FONT
    normal._element.rPr.rFonts.set(qn("w:ascii"), BODY_FONT)
    normal._element.rPr.rFonts.set(qn("w:hAnsi"), BODY_FONT)
    _set_script_fonts(normal._element.rPr.rFonts)
    normal.font.size = Pt(10.5)
    normal.font.color.rgb = _color(INK)
    normal.paragraph_format.space_after = Pt(6)
    normal.paragraph_format.line_spacing = 1.2

    for style_name, size, color, before, after in (
        ("Title", 30, "1F2A37", 0, 8),
        ("Subtitle", 11, MUTED, 0, 18),
        ("Heading 1", 19, "1F2A37", 18, 8),
        ("Heading 2", 13, "1F2A37", 14, 6),
        ("Heading 3", 11, "1F2A37", 10, 4),
    ):
        style = doc.styles[style_name]
        family = BODY_FONT if style_name == "Title" else HEAD_FONT
        style.font.name = family
        style._element.rPr.rFonts.set(qn("w:ascii"), family)
        style._element.rPr.rFonts.set(qn("w:hAnsi"), family)
        _set_script_fonts(style._element.rPr.rFonts)
        style.font.size = Pt(size)
        style.font.color.rgb = _color(color)
        style.font.bold = style_name != "Subtitle"
        style.paragraph_format.space_before = Pt(before)
        style.paragraph_format.space_after = Pt(after)
        style.paragraph_format.keep_with_next = True
        p_pr = style._element.find(qn("w:pPr"))
        if p_pr is not None and p_pr.find(qn("w:pBdr")) is not None:
            p_pr.remove(p_pr.find(qn("w:pBdr")))  # the template's line under the title

    # The cover page has no running head or page number.
    section.different_first_page_header_footer = True
    header = section.header.paragraphs[0]
    header.text = T(REFERENCE_LABEL)
    _set_docx_font(header.runs[0], size=7.5, color=MUTED, bold=True)
    footer = section.footer.paragraphs[0]
    _add_page_number(footer)
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER

    # Neutral properties: replaces the python-docx template defaults.
    props = doc.core_properties
    props.title = title
    props.author = author
    props.last_modified_by = author
    props.comments = ""
    props.keywords = ""
    props.category = ""
    props.revision = 1


def _add_docx_cover(doc: Document, result: dict) -> None:
    overview = result.get("overview") if isinstance(result.get("overview"), dict) else {}
    title = _plain_text(result.get("title"), T("Untitled"))
    kicker = doc.add_paragraph()
    kicker.paragraph_format.space_before = Pt(70)
    kicker.paragraph_format.space_after = Pt(16)
    course = _document_subject(result)
    run = kicker.add_run(T("TEACHER'S GUIDE") + (f"  ·  {course}" if course else ""))
    _set_docx_font(run, size=8.5, color=ACCENT, bold=True)
    run.font.all_caps = True
    _letter_spacing(run, 30)

    title_p = doc.add_paragraph(style="Title")
    title_p.add_run(title)
    subtitle = doc.add_paragraph(style="Subtitle")
    subtitle.add_run(_cover_subtitle(result))
    _bottom_rule(subtitle)

    purpose = _plain_text(overview.get("lesson_purpose"))
    if purpose:
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(18)
        p.paragraph_format.space_after = Pt(18)
        run = p.add_run(purpose)
        _set_docx_font(run, size=14, color=INK)
        run.italic = True

    sections = [item for item in _as_list(result.get("lecture_sections")) if isinstance(item, dict)]
    facts = [
        (T("Audience"), _plain_text(overview.get("audience"))),
        (T("Duration"), fmt("{minutes} minutes", minutes=overview.get("duration_minutes", ""))
         if overview.get("duration_minutes") else ""),
        (T("Level"), _plain_text(overview.get("difficulty")).capitalize()),
        (T("Parts"), str(len(sections)) if sections else ""),
    ]
    facts = [fact for fact in facts if fact[1]]
    if facts:
        table = doc.add_table(rows=2, cols=len(facts))
        table.alignment = WD_TABLE_ALIGNMENT.LEFT
        for index, (label, value) in enumerate(facts):
            label_run = table.cell(0, index).paragraphs[0].add_run(label)
            _set_docx_font(label_run, size=7, color=MUTED, bold=True)
            label_run.font.all_caps = True
            value_run = table.cell(1, index).paragraphs[0].add_run(value)
            _set_docx_font(value_run, size=11, color=INK)
            for row in (0, 1):
                table.cell(row, index).paragraphs[0].paragraph_format.space_after = Pt(1)

    spacer = doc.add_paragraph()
    spacer.paragraph_format.space_before = Pt(150)
    _add_docx_box(doc, T("Teacher's copy"), T(REFERENCE_NOTE), ACCENT_TINT, ACCENT)
    doc.add_page_break()


def _letter_spacing(run, twentieths: int) -> None:
    spacing = OxmlElement("w:spacing")
    spacing.set(qn("w:val"), str(twentieths))
    run._element.get_or_add_rPr().append(spacing)


def _bottom_rule(paragraph, color: str = "D5DCE3", size: int = 6) -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    borders = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    for key, value in (("w:val", "single"), ("w:sz", str(size)), ("w:space", "8"), ("w:color", color)):
        bottom.set(qn(key), value)
    borders.append(bottom)
    p_pr.append(borders)


def _top_rule(paragraph, color: str, size: int = 18) -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    borders = OxmlElement("w:pBdr")
    top = OxmlElement("w:top")
    for key, value in (("w:val", "single"), ("w:sz", str(size)), ("w:space", "4"), ("w:color", color)):
        top.set(qn(key), value)
    borders.append(top)
    p_pr.append(borders)


def _cover_subtitle(result: dict) -> str:
    parts = [
        _document_subject(result),
        T("Teacher's guide"),
        datetime.now(UTC).strftime("%d %B %Y"),
    ]
    return " - ".join(part for part in parts if part)


def _add_docx_bullet(doc: Document, text: Any, *, level: int = 0) -> None:
    paragraph = doc.add_paragraph(style="List Bullet" if level == 0 else "List Bullet 2")
    paragraph.paragraph_format.space_after = Pt(3)
    run = paragraph.add_run(_plain_text(text))
    _set_docx_font(run, size=10)


def _add_docx_number(doc: Document, text: Any) -> None:
    """Numbered line. Numbering restarts at 1 for each new list (Word's shared "List Number"
    style would carry on counting from the previous list in the document)."""
    body = doc.element.body
    previous = body[-2] if len(body) > 1 and body[-1].tag == qn("w:sectPr") else (body[-1] if len(body) else None)
    last, count = getattr(doc, "_numbered_last", (None, 0))
    count = count + 1 if previous is not None and previous is last else 1
    paragraph = doc.add_paragraph()
    paragraph.paragraph_format.space_after = Pt(4)
    paragraph.paragraph_format.left_indent = Cm(0.75)
    paragraph.paragraph_format.first_line_indent = Cm(-0.75)
    paragraph.paragraph_format.tab_stops.add_tab_stop(Cm(0.75))
    _set_docx_font(paragraph.add_run(f"{count}.\t"), size=10, color=MUTED, font=HEAD_FONT)
    run = paragraph.add_run(_plain_text(text))
    _set_docx_font(run, size=10)
    doc._numbered_last = (paragraph._p, count)


def _add_docx_labelled(doc: Document, label: str, value: Any) -> None:
    text = _plain_text(value)
    if not text:
        return
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(5)
    run = p.add_run(f"{label}: ")
    _set_docx_font(run, size=10.5, color=NAVY, bold=True)
    body = p.add_run(text)
    _set_docx_font(body, size=10.5)


def _add_docx_figure(doc: Document, figure, number: int) -> None:
    """The figure centred at text width, then its caption and any image credit."""
    width, height = _figure_size(figure, 6.5, 7.6)
    picture = doc.add_paragraph()
    picture.alignment = WD_ALIGN_PARAGRAPH.CENTER
    picture.paragraph_format.space_before = Pt(6)
    picture.paragraph_format.space_after = Pt(3)
    picture.paragraph_format.keep_with_next = True
    picture.add_run().add_picture(figure.png, width=Inches(width), height=Inches(height))
    # Alt text for screen readers lives in the drawing's description.
    for doc_pr in picture._p.iter(qn("wp:docPr")):
        doc_pr.set("descr", figure.alt_text or figure.caption or "")
    caption = doc.add_paragraph()
    caption.alignment = WD_ALIGN_PARAGRAPH.CENTER
    caption.paragraph_format.space_after = Pt(2 if figure.credit else 9)
    _set_docx_font(caption.add_run(_figure_caption_text(figure, number)), size=9, color=MUTED)
    if figure.credit:
        credit = doc.add_paragraph()
        credit.alignment = WD_ALIGN_PARAGRAPH.CENTER
        credit.paragraph_format.space_after = Pt(9)
        _set_docx_font(credit.add_run(figure.credit), size=7.5, color=MUTED)


def _add_docx_callout(doc: Document, label: str, value: Any, fill: str = LIGHT) -> None:
    _add_docx_box(doc, label, value, fill, _BOX_LABEL_COLORS.get(fill.upper(), NAVY))


_BOX_LABEL_COLORS = {"EAF6F0": "56702B", "FFF7E7": "9A6A12", "FBF1DD": "9A6A12", "E6F2F0": "1F6F6A"}


def _add_docx_box(doc: Document, label: str, value: Any, fill: str, label_color: str,
                  body: list | None = None) -> None:
    """A light shaded box: small capital label, then paragraphs (or prepared parts)."""
    text = _plain_text(value)
    if not text and not body:
        return
    table = doc.add_table(rows=1, cols=1)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    cell = table.cell(0, 0)
    _shade_cell(cell, fill)
    _set_cell_margins(cell, top=140, start=220, bottom=110, end=220)
    _no_borders(table)
    _keep_row_together(table)
    first = cell.paragraphs[0]
    first.paragraph_format.space_after = Pt(3)
    first.paragraph_format.keep_with_next = True
    label_run = first.add_run(label)
    _set_docx_font(label_run, size=7.5, color=label_color, bold=True)
    label_run.font.all_caps = True  # shown in capitals; the text itself keeps its case
    _letter_spacing(label_run, 16)
    for part in body or _split_paragraphs(text):
        if isinstance(part, tuple):  # ("bullet"|"number"|"strong", text)
            kind, value_text = part
            paragraph = cell.add_paragraph()
            paragraph.paragraph_format.space_after = Pt(2)
            if kind in {"bullet", "number"}:
                paragraph.paragraph_format.left_indent = Cm(0.5)
                paragraph.paragraph_format.first_line_indent = Cm(-0.4)
                marker = "•\u2002" if kind == "bullet" else ""
                run = paragraph.add_run(marker + _plain_text(value_text))
                _set_docx_font(run, size=10)
            elif kind == "label":
                run = paragraph.add_run(_plain_text(value_text))
                _set_docx_font(run, size=7, color=MUTED, bold=True)
                run.font.all_caps = True
                paragraph.paragraph_format.space_before = Pt(4)
            else:
                run = paragraph.add_run(_plain_text(value_text))
                _set_docx_font(run, size=10.2, bold=True)
        else:
            paragraph = cell.add_paragraph()
            paragraph.paragraph_format.space_after = Pt(3)
            _set_docx_font(paragraph.add_run(_plain_text(part)), size=10.2)
    gap = doc.add_paragraph()
    gap.paragraph_format.space_after = Pt(2)
    gap.paragraph_format.line_spacing = Pt(6)


def _no_borders(table) -> None:
    table_properties = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        element = OxmlElement(f"w:{edge}")
        element.set(qn("w:val"), "nil")
        borders.append(element)
    table_properties.append(borders)


def _keep_row_together(table) -> None:
    for row in table.rows:
        tr_pr = row._tr.get_or_add_trPr()
        cant_split = OxmlElement("w:cantSplit")
        tr_pr.append(cant_split)


def _split_paragraphs(text: str) -> list[str]:
    from app.artifacts.guide_html import _paragraphs

    return _paragraphs(text)


def _add_docx_prose(doc: Document, value: Any) -> None:
    for paragraph_text in _split_paragraphs(_plain_text(value)):
        paragraph = doc.add_paragraph()
        paragraph.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        paragraph.paragraph_format.space_after = Pt(7)
        _set_docx_font(paragraph.add_run(paragraph_text), size=10.8)


def _add_docx_formulas(doc: Document, formulas: Any, part: int) -> None:
    """Display equations in Word's own format (editable), numbered (part.n), with their meaning."""
    from app.visuals.equations import latex_to_omml

    for index, formula in enumerate(_as_list(formulas), start=1):
        if not isinstance(formula, dict) or not str(formula.get("latex") or "").strip():
            continue
        # Book-style display equation: centred on a centre tab, number on a right tab.
        paragraph = doc.add_paragraph()
        paragraph.paragraph_format.space_before = Pt(6)
        paragraph.paragraph_format.space_after = Pt(1)
        paragraph.paragraph_format.keep_with_next = True
        paragraph.paragraph_format.tab_stops.add_tab_stop(Cm(8.5), WD_TAB_ALIGNMENT.CENTER)
        paragraph.paragraph_format.tab_stops.add_tab_stop(Cm(17.0), WD_TAB_ALIGNMENT.RIGHT)
        paragraph.add_run("\t")
        _append_equation(paragraph, latex_to_omml(formula.get("latex")), formula.get("latex"))
        number = paragraph.add_run(f"\t({part}.{index})")
        _set_docx_font(number, size=9, color=MUTED, font=HEAD_FONT)
        meaning = _plain_text(formula.get("meaning"))
        if meaning:
            note = doc.add_paragraph()
            note.alignment = WD_ALIGN_PARAGRAPH.CENTER
            note.paragraph_format.space_after = Pt(8)
            _set_docx_font(note.add_run(meaning), size=9, color=MUTED)


def _append_equation(paragraph, omml: str, latex: Any) -> None:
    """Insert an OMML equation; if conversion failed, the LaTeX is shown as plain text."""
    if omml:
        from docx.oxml import parse_xml

        from app.visuals.equations import OMML_NS

        element = parse_xml(omml.replace("<m:oMath>", f'<m:oMath xmlns:m="{OMML_NS}">', 1))
        paragraph._p.append(element)
        return
    _set_docx_font(paragraph.add_run(_plain_text(latex)), size=11, font="Cambria Math")


def _cell_border(cell, edge: str, color: str, size: int) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    borders = tc_pr.find(qn("w:tcBorders"))
    if borders is None:
        borders = OxmlElement("w:tcBorders")
        tc_pr.append(borders)
    element = OxmlElement(f"w:{edge}")
    for key, value in (("w:val", "single"), ("w:sz", str(size)), ("w:color", color)):
        element.set(qn(key), value)
    borders.append(element)


def _rule_borders(table) -> None:
    """Rows separated by thin rules only, like a book table (no boxes or vertical lines)."""
    table_properties = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge, value in (("top", "nil"), ("left", "nil"), ("right", "nil"), ("insideV", "nil"),
                        ("bottom", "single"), ("insideH", "single")):
        element = OxmlElement(f"w:{edge}")
        element.set(qn("w:val"), value)
        if value == "single":
            element.set(qn("w:sz"), "4")
            element.set(qn("w:color"), "D5DCE3")
        borders.append(element)
    table_properties.append(borders)


def _add_docx_table(doc: Document, headers: list[str], rows: list[list[Any]], widths: list[float]):
    if not rows:
        return
    table = doc.add_table(rows=1, cols=len(headers))
    table.alignment = WD_TABLE_ALIGNMENT.LEFT
    table.autofit = False
    _rule_borders(table)
    table.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
    for index, width in enumerate(widths):
        table.columns[index].width = Inches(width)
    header_cells = table.rows[0].cells
    for index, header in enumerate(headers):
        header_cells[index].width = Inches(widths[index])
        header_cells[index].vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
        _set_cell_margins(header_cells[index], top=80, bottom=80)
        _cell_border(header_cells[index], "bottom", "1F2A37", 10)
        p = header_cells[index].paragraphs[0]
        p.paragraph_format.space_after = Pt(0)
        run = p.add_run(header)
        _set_docx_font(run, size=7.5, color=MUTED, bold=True)
        run.font.all_caps = True
    for row_index, values in enumerate(rows):
        row = table.add_row()
        row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
        cells = row.cells
        for index, value in enumerate(values):
            cells[index].width = Inches(widths[index])
            cells[index].vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            _set_cell_margins(cells[index], top=90, bottom=90)
            p = cells[index].paragraphs[0]
            p.paragraph_format.space_after = Pt(0)
            run = p.add_run(_plain_text(value))
            _set_docx_font(run, size=9.2, color=INK)
    doc.add_paragraph().paragraph_format.space_after = Pt(1)


def _create_docx(result: dict, path: Path, *, author: str = "") -> Path:
    doc = Document()
    title = _plain_text(result.get("title"), T("Untitled"))
    _configure_docx(doc, title, author=author)
    doc.core_properties.subject = _document_subject(result)
    _add_docx_cover(doc, result)
    _render_teaching_docx(doc, result)
    doc.save(path)
    return path


def _render_teaching_docx(doc: Document, result: dict) -> None:
    overview = result.get("overview") if isinstance(result.get("overview"), dict) else {}
    doc.add_heading(T("Session at a Glance"), level=1)
    _add_docx_table(
        doc,
        [T("Course"), T("Audience"), T("Duration"), T("Level")],
        [
            [
                overview.get("course", "General"),
                overview.get("audience", "University students"),
                fmt("{minutes} minutes", minutes=overview.get('duration_minutes', '')),
                overview.get("difficulty", "Intermediate"),
            ]
        ],
        [1.7, 2.0, 1.3, 1.7],
    )
    _add_docx_callout(doc, T("Lesson purpose"), overview.get("lesson_purpose"))

    prerequisites = _as_list(overview.get("prerequisite_knowledge"))
    if prerequisites:
        doc.add_heading(T("Prerequisite Knowledge"), level=2)
        for item in prerequisites:
            _add_docx_bullet(doc, item)


    objectives = _as_list(result.get("learning_objectives"))
    if objectives:
        doc.add_heading(T("Learning Objectives"), level=1)
        for item in objectives:
            _add_docx_number(doc, _objective_reference(item))

    sections = _as_list(result.get("lecture_sections"))
    if not sections:
        _add_docx_formula_sheet(doc, result)
    if sections:
        doc.add_heading(T("Session Plan"), level=1)
        plan_rows = []
        for section in sections:
            if not isinstance(section, dict):
                plan_rows.append(["", section, ""])
                continue
            content = section.get("content", {})
            focus = ""
            if isinstance(content, dict):
                focus = _plain_text(
                    content.get("key_points")
                    or content.get("classroom_activity")
                    or content.get("worked_example")
                )
            else:
                focus = _plain_text(content)
            plan_rows.append(
                [
                    fmt("{minutes} min", minutes=section.get('minutes', '')),
                    section.get("title", T("Lecture Section")),
                    focus[:260],
                ]
            )
        _add_docx_table(doc, [T("Time"), T("Section"), T("Teaching Focus")], plan_rows, [0.8, 2.35, 3.55])
        _add_docx_formula_sheet(doc, result)

        doc.add_page_break()
        doc.add_heading(T("Detailed Lecture Notes"), level=1)
        part = 0
        for section in sections:
            if not isinstance(section, dict):
                doc.add_heading(T("Lecture Section"), level=2)
                _add_docx_bullet(doc, section)
                continue
            part += 1
            if part > 1:
                doc.add_page_break()
            minutes = section.get("minutes")
            kicker = doc.add_paragraph()
            kicker.paragraph_format.space_before = Pt(10 if part == 1 else 0)
            kicker.paragraph_format.space_after = Pt(2)
            kicker.paragraph_format.keep_with_next = True
            _top_rule(kicker, ACCENT)
            kicker_run = kicker.add_run(
                f"{T('Part')} {part}" + ("  ·  " + fmt("{minutes} minutes", minutes=minutes) if minutes else "")
            )
            _set_docx_font(kicker_run, size=8, color=ACCENT, bold=True)
            kicker_run.font.all_caps = True
            _letter_spacing(kicker_run, 20)
            heading = doc.add_heading(_plain_text(section.get("title"), T("Lecture Section")), level=2)
            for run in heading.runs:
                _set_docx_font(run, size=17, color="1F2A37", bold=True, font=BODY_FONT)
            _render_teaching_section_docx(doc, section.get("content", {}), part)

    _render_teaching_assessment_docx(doc, result)

    case_study = result.get("case_study")
    if isinstance(case_study, dict) and case_study:
        doc.add_page_break()
        doc.add_heading(T("Case Study"), level=1)
        doc.add_heading(_plain_text(case_study.get("title"), T("Applied Case")), level=2)
        _add_docx_callout(doc, T("Scenario"), case_study.get("scenario"), "EEF3FA")
        questions = _as_list(case_study.get("questions"))
        if questions:
            doc.add_heading(T("Case Questions"), level=3)
            for question in questions:
                _add_docx_number(doc, question)
        _add_docx_callout(doc, T("Teaching notes"), case_study.get("teaching_notes"), "F3F0FB")

    _render_sources_docx(doc, result)
    _render_quality_notes_docx(doc, result)


def _render_teaching_section_docx(doc: Document, content: Any, part: int = 1) -> None:
    if not isinstance(content, dict):
        for item in _as_list(content):
            _add_docx_bullet(doc, item)
        return
    # The explanation reads as running text; the figure follows its first paragraph.
    paragraphs = _split_paragraphs(_plain_text(content.get("explanation")))
    if paragraphs:
        _add_docx_prose(doc, paragraphs[0])
    if content.get("_figure"):
        _add_docx_figure(doc, content["_figure"], content.get("_figure_number") or 1)
    for paragraph_text in paragraphs[1:]:
        _add_docx_prose(doc, paragraph_text)
    _add_docx_formulas(doc, content.get("formulas"), part)

    key_points = _as_list(content.get("key_points"))
    if key_points:
        _add_docx_box(doc, T("Key Points"), "", ACCENT_TINT, ACCENT,
                      body=[("bullet", point) for point in key_points])
    for key in ("worked_example", "worked_examples"):
        examples = _as_list(content.get(key))
        for index, example in enumerate(examples, start=1):
            label = T("Worked example") + (f" {index}" if len(examples) > 1 else "")
            if isinstance(example, dict):
                steps = _solution_steps(example.get("solution"))
                body = [("strong", example.get("problem")), ("label", T("Solution"))]
                body += [("number", f"{n}. {step}") for n, step in enumerate(steps, start=1)] \
                    if len(steps) > 1 else [_plain_text(example.get("solution"))]
                _add_docx_box(doc, label, "", "EEF3F9", "2C5A8C", body=body)
            elif example:
                _add_docx_box(doc, label, example, "EEF3F9", "2C5A8C")
    for label, key, fill in (
        (T("Classroom activity"), "classroom_activity", "E7EEF7"),
        (T("Concept check"), "concept_check", "F0EAF4"),
        (T("Mini discussion"), "mini_discussion", "F0EAF4"),
        (T("Closing prompt"), "closing_prompt", "F0EAF4"),
        (T("Expected answer"), "expected_answer", "EAF6F0"),
    ):
        _add_docx_callout(doc, label, content.get(key), fill)
    board_work = _as_list(content.get("board_work"))
    if board_work:
        _add_docx_box(doc, T("Board / Slide Work"), "", LIGHT, NAVY,
                      body=[("bullet", item) for item in board_work])
    common_errors = _as_list(content.get("common_errors"))
    if common_errors:
        _add_docx_box(doc, T("Common Errors to Address"), "", "FBF1DD", "9A6A12",
                      body=[("bullet", item) for item in common_errors])
    tip = _plain_text(content.get("teaching_tip"))
    if tip:
        paragraph = doc.add_paragraph()
        paragraph.paragraph_format.left_indent = Cm(0.4)
        paragraph.paragraph_format.space_before = Pt(4)
        paragraph.paragraph_format.space_after = Pt(9)
        _left_rule(paragraph, "9A6A12")
        label_run = paragraph.add_run(T("Teaching tip") + "\n")
        _set_docx_font(label_run, size=7.5, color="9A6A12", bold=True)
        label_run.font.all_caps = True
        tip_run = paragraph.add_run(tip)
        _set_docx_font(tip_run, size=10)
        tip_run.italic = True
    source_refs = _as_list(content.get("source_refs"))
    if source_refs:
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(8)
        run = p.add_run(
            T("Source references: ") + "; ".join(_plain_text(item) for item in source_refs)
        )
        _set_docx_font(run, size=8, color=MUTED, font=HEAD_FONT)


def _solution_steps(value: Any) -> list[str]:
    from app.artifacts.guide_html import _steps

    return _steps(value)


def _left_rule(paragraph, color: str, size: int = 12) -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    borders = OxmlElement("w:pBdr")
    left = OxmlElement("w:left")
    for key, value in (("w:val", "single"), ("w:sz", str(size)), ("w:space", "8"), ("w:color", color)):
        left.set(qn(key), value)
    borders.append(left)
    p_pr.append(borders)


def _add_docx_formula_sheet(doc: Document, result: dict) -> None:
    """Every section formula (as Word equations) plus the overview's formula lines."""
    from app.visuals.equations import latex_to_omml

    overview = result.get("overview") if isinstance(result.get("overview"), dict) else {}
    rows: list[tuple[str, Any, str]] = []
    sections = [item for item in _as_list(result.get("lecture_sections")) if isinstance(item, dict)]
    for part, section in enumerate(sections, start=1):
        content = section.get("content") if isinstance(section.get("content"), dict) else {}
        for index, formula in enumerate(_as_list(content.get("formulas")), start=1):
            if isinstance(formula, dict) and str(formula.get("latex") or "").strip():
                rows.append((f"({part}.{index})", formula, _plain_text(formula.get("meaning"))))
    lines = [item for item in _as_list(overview.get("core_formulas")) if _plain_text(item)]
    if not rows and not lines:
        return
    doc.add_heading(T("Core Formula Sheet"), level=2)
    if rows:
        table = doc.add_table(rows=0, cols=3)
        _rule_borders(table)
        for number, formula, meaning in rows:
            cells = table.add_row().cells
            for cell, width in zip(cells, (Cm(1.4), Cm(7.6), Cm(8.0)), strict=True):
                cell.width = width
                _set_cell_margins(cell, top=80, bottom=80)
                cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
                cell.paragraphs[0].paragraph_format.space_after = Pt(0)
            _set_docx_font(cells[0].paragraphs[0].add_run(number), size=8.5, color=MUTED, font=HEAD_FONT)
            _append_equation(cells[1].paragraphs[0], latex_to_omml(formula.get("latex")), formula.get("latex"))
            _set_docx_font(cells[2].paragraphs[0].add_run(meaning), size=9.2)
        doc.add_paragraph().paragraph_format.space_after = Pt(1)
    if lines:
        _add_docx_table(doc, [T("Concept and Formula")], [[item] for item in lines], [6.7])


def _render_teaching_assessment_docx(doc: Document, result: dict) -> None:
    mcqs = _as_list(result.get("mcqs"))
    assignments = _as_list(result.get("assignments"))
    numerical = _as_list(result.get("numerical_problems"))
    bloom = _as_list(result.get("bloom_mapping"))
    discussion = _as_list(result.get("discussion_questions"))
    viva = _as_list(result.get("viva_questions"))
    if any((mcqs, assignments, numerical, bloom, discussion, viva)):
        doc.add_page_break()
        doc.add_heading(T("Assessment and Engagement Toolkit"), level=1)

    if mcqs:
        doc.add_heading(T("Multiple-Choice Questions"), level=2)
        for index, item in enumerate(mcqs, start=1):
            if not isinstance(item, dict):
                _add_docx_number(doc, item)
                continue
            q = doc.add_paragraph()
            q.paragraph_format.space_before = Pt(7)
            q.paragraph_format.space_after = Pt(3)
            run = q.add_run(f"{index}. {_plain_text(item.get('question'))}")
            _set_docx_font(run, size=10.5, color=NAVY, bold=True)
            for option_index, option in enumerate(_as_list(item.get("options"))):
                _add_docx_bullet(
                    doc,
                    f"{chr(65 + option_index)}. {_mcq_option_text(option)}",
                    level=1,
                )
            _add_docx_callout(
                doc,
                T("Answer key and rationale"),
                _mcq_answer_key(item),
                "EAF6F0",
            )

    if numerical:
        doc.add_heading(T("Numerical Problems"), level=2)
        for index, item in enumerate(numerical, start=1):
            if isinstance(item, dict):
                doc.add_heading(f"Problem {index}", level=3)
                _add_docx_labelled(doc, T("Question"), item.get("problem"))
                if item.get("given"):
                    _add_docx_labelled(doc, T("Given"), item.get("given"))
                steps = item.get("solution_steps") or item.get("solution")
                _add_docx_labelled(doc, T("Solution steps"), steps)
                _add_docx_labelled(doc, T("Final answer"), item.get("final_answer"))
            else:
                _add_docx_number(doc, item)

    if assignments:
        doc.add_heading(T("Assignments"), level=2)
        for item in assignments:
            if isinstance(item, dict):
                doc.add_heading(_plain_text(item.get("title"), T("Assignment")), level=3)
                _add_docx_callout(doc, T("Brief"), item.get("prompt"), "EEF3FA")
                deliverables = _as_list(item.get("deliverables"))
                if deliverables:
                    doc.add_paragraph("Deliverables", style="Heading 3")
                    for deliverable in deliverables:
                        _add_docx_bullet(doc, deliverable)
                rubric = _as_list(item.get("rubric"))
                if rubric:
                    rows = []
                    for criterion in rubric:
                        if isinstance(criterion, dict):
                            rows.append(
                                [
                                    criterion.get("criterion"),
                                    f"{criterion.get('weight_percent', '')}%",
                                    criterion.get("description"),
                                ]
                            )
                        else:
                            rows.append([criterion, "", ""])
                    doc.add_paragraph("Assessment criteria", style="Heading 3")
                    _add_docx_table(
                        doc,
                        [T("Criterion"), T("Weight"), T("Performance description")],
                        rows,
                        [1.6, 0.8, 4.3],
                    )
            else:
                _add_docx_bullet(doc, item)

    if bloom:
        rows = []
        for item in bloom:
            if isinstance(item, dict):
                rows.append([item.get("objective"), item.get("level"), item.get("assessment")])
            else:
                rows.append([item, "", ""])
        doc.add_heading(T("Bloom's Taxonomy Mapping"), level=2)
        _add_docx_table(
            doc,
            [T("Learning Objective"), T("Bloom Level"), T("Assessment")],
            rows,
            [2.5, 1.2, 3.0],
        )

    if discussion:
        doc.add_heading(T("Discussion Questions"), level=2)
        for item in discussion:
            _add_docx_number(doc, item)

    if viva:
        doc.add_heading(T("Viva Questions and Expected Answers"), level=2)
        rows = []
        for item in viva:
            if isinstance(item, dict):
                rows.append(
                    [
                        item.get("question"),
                        item.get("expected_answer"),
                        _plain_text(item.get("difficulty")).capitalize(),
                    ]
                )
            else:
                rows.append([item, "", ""])
        _add_docx_table(
            doc,
            [T("Question"), T("Expected Answer / Talking Points"), T("Level")],
            rows,
            [2.7, 3.0, 1.0],
        )


def _render_sources_docx(doc: Document, result: dict) -> None:
    sources = _as_list(result.get("sources"))
    evidence = (
        result.get("overview", {}).get("evidence_base", [])
        if isinstance(result.get("overview"), dict)
        else []
    )
    if not sources and not evidence:
        return
    doc.add_page_break()
    doc.add_heading(T("Sources and Further Reading"), level=1)
    for item in sources:
        if isinstance(item, dict):
            title = _plain_text(item.get("title"), T("Source"))
            year = _plain_text(item.get("year"))
            url = _plain_text(item.get("url"))
            text = title + (f" ({year})" if year else "") + (f"\n{url}" if url else "")
        else:
            text = _plain_text(item)
        _add_docx_number(doc, text)
    if evidence:
        doc.add_heading(T("Evidence Base Named in the Teaching Plan"), level=2)
        for item in _as_list(evidence):
            _add_docx_bullet(doc, item)


# Preparation notes keep every review item but read like an ordinary planning checklist.
_NOTE_SECTIONS = (
    (T("Check these points against your sources"), "unverified_claims"),
    (T("Look at these first"), "review_priorities"),
    (T("Limits of this material"), "limitations"),
)


def _notes_heading(result: dict) -> str:
    return T("Before You Teach")


def _render_quality_notes_docx(doc: Document, result: dict) -> None:
    notes = result.get("quality_notes")
    if not isinstance(notes, dict):
        return
    doc.add_heading(_notes_heading(result), level=1)
    for heading, key in _NOTE_SECTIONS:
        values = _as_list(notes.get(key))
        if values:
            doc.add_heading(heading, level=2)
            for value in values:
                _add_docx_bullet(doc, value)


# ---------------------------------------------------------------------------
# PDF - academic report layout mirroring the DOCX semantic structure
# ---------------------------------------------------------------------------


def _pdf_styles():
    styles = _pdf_style_sheet()
    if languages.current_script() in languages.COMPLEX_SCRIPTS:
        for style in styles.values():
            style.shaping = 1  # join letters and vowel signs (needs uharfbuzz)
    return styles


def _pdf_style_sheet():
    regular_font, bold_font = _register_pdf_fonts()
    base = getSampleStyleSheet()
    return {
        "title": ParagraphStyle(
            "AcademicTitle",
            parent=base["Title"],
            fontName=bold_font,
            fontSize=23,
            leading=28,
            textColor=colors.HexColor(f"#{NAVY}"),
            alignment=TA_LEFT,
            spaceAfter=12,
        ),
        "subtitle": ParagraphStyle(
            "AcademicSubtitle",
            parent=base["Normal"],
            fontName=regular_font,
            fontSize=9,
            leading=12,
            textColor=colors.HexColor(f"#{MUTED}"),
            spaceAfter=16,
        ),
        "h1": ParagraphStyle(
            "AcademicH1",
            parent=base["Heading1"],
            fontName=bold_font,
            fontSize=15,
            leading=18,
            textColor=colors.black,
            spaceBefore=14,
            spaceAfter=7,
        ),
        "h2": ParagraphStyle(
            "AcademicH2",
            parent=base["Heading2"],
            fontName=bold_font,
            fontSize=11.5,
            leading=14,
            textColor=colors.black,
            spaceBefore=10,
            spaceAfter=5,
        ),
        "h3": ParagraphStyle(
            "AcademicH3",
            parent=base["Heading3"],
            fontName=bold_font,
            fontSize=10,
            leading=12,
            textColor=colors.black,
            spaceBefore=7,
            spaceAfter=4,
        ),
        "body": ParagraphStyle(
            "AcademicBody",
            parent=base["BodyText"],
            fontName=regular_font,
            fontSize=9.2,
            leading=12.5,
            textColor=colors.HexColor(f"#{INK}"),
            spaceAfter=5,
        ),
        "small": ParagraphStyle(
            "AcademicSmall",
            parent=base["BodyText"],
            fontName=regular_font,
            fontSize=7.8,
            leading=10,
            textColor=colors.HexColor(f"#{MUTED}"),
        ),
        "bullet": ParagraphStyle(
            "AcademicBullet",
            parent=base["BodyText"],
            fontName=regular_font,
            fontSize=9.2,
            leading=12.5,
            leftIndent=14,
            firstLineIndent=-7,
            bulletIndent=3,
            spaceAfter=3,
        ),
        "callout": ParagraphStyle(
            "AcademicCallout",
            parent=base["BodyText"],
            fontName=regular_font,
            fontSize=9,
            leading=12,
            textColor=colors.HexColor(f"#{INK}"),
        ),
    }


def _pdf_paragraph(text: Any, style) -> Paragraph:
    return Paragraph(escape(_plain_text(text)).replace("\n", "<br/>"), style)


def _pdf_bullets(story: list, values: Any, styles) -> None:
    for item in _as_list(values):
        story.append(Paragraph("• " + escape(_plain_text(item)), styles["bullet"]))


def _pdf_callout(story: list, label: str, value: Any, styles, fill: str = "F3F6FA"):
    text = _plain_text(value)
    if not text:
        return
    story.append(
        Paragraph(
            f"<b>{escape(label)}:</b> {escape(text).replace(chr(10), '<br/>')}",
            styles["body"],
        )
    )


def _pdf_table(story: list, headers: list[str], rows: list[list[Any]], widths: list[float], styles):
    if not rows:
        return
    data = [[_pdf_paragraph(h, styles["small"]) for h in headers]]
    for row in rows:
        data.append([_pdf_paragraph(value, styles["small"]) for value in row])
    table = Table(data, colWidths=[width * inch for width in widths], repeatRows=1, hAlign="LEFT")
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(f"#{NAVY}")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), _PDF_FONT_BOLD),
                ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor(f"#{LINE}")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
            ]
        )
    )
    story.extend([table, Spacer(1, 7)])


def _pdf_page(canvas, doc):
    canvas.saveState()
    width, height = LETTER
    regular, bold = _register_pdf_fonts()
    shaping = languages.current_script() in languages.COMPLEX_SCRIPTS
    canvas.setFont(bold, 7.5)
    canvas.setFillColor(colors.HexColor(f"#{MUTED}"))
    canvas.drawString(0.82 * inch, height - 0.35 * inch, T(REFERENCE_LABEL), shaping=shaping)
    canvas.setFont(regular, 8)
    canvas.drawRightString(width - 0.82 * inch, 0.38 * inch, fmt("Page {number}", number=doc.page), shaping=shaping)
    canvas.restoreState()


def _create_pdf(result: dict, path: Path, *, author: str = "") -> Path:
    """The teacher's guide PDF: book layout printed by the browser, or the built-in layout.

    PDF_ENGINE=auto (default) uses Chrome/Edge/Chromium when one is installed and falls back to
    the built-in layout if it is missing or fails; "browser" and "reportlab" force one engine.
    """
    engine = (getattr(settings, "pdf_engine", "auto") or "auto").strip().lower()
    if engine != "reportlab":
        from app.artifacts.browser_pdf import BrowserPdfError, browser_available
        from app.artifacts.guide_html import create_guide_pdf

        if engine == "browser" or browser_available():
            try:
                return create_guide_pdf(result, path, author=author)
            except (BrowserPdfError, OSError, ValueError) as exc:
                if engine == "browser":
                    raise
                logging.getLogger(__name__).warning("Browser PDF failed, using built-in layout: %s", exc)
    return _create_pdf_reportlab(result, path, author=author)


def _create_pdf_reportlab(result: dict, path: Path, *, author: str = "") -> Path:
    title = _plain_text(result.get("title"), T("Untitled"))
    styles = _pdf_styles()
    story = [
        Spacer(1, 0.2 * inch),
        _pdf_paragraph(title, styles["title"]),
        _pdf_paragraph(_cover_subtitle(result), styles["subtitle"]),
    ]
    _pdf_callout(
        story,
        T("Teacher's copy"),
        T(REFERENCE_NOTE),
        styles,
        "EAF2FB",
    )
    _render_teaching_pdf(story, result, styles)
    document = SimpleDocTemplate(
        str(path),
        pagesize=LETTER,
        rightMargin=0.82 * inch,
        leftMargin=0.82 * inch,
        topMargin=0.64 * inch,
        bottomMargin=0.62 * inch,
        # Neutral properties instead of the library's default creator and producer strings.
        title=title,
        author=author,
        subject=_document_subject(result),
        creator=author,
        producer=author,
    )
    document.build(
        story,
        onFirstPage=_pdf_page,
        onLaterPages=_pdf_page,
    )
    return path


def _render_teaching_pdf(story: list, result: dict, styles) -> None:
    overview = result.get("overview") if isinstance(result.get("overview"), dict) else {}
    story.append(_pdf_paragraph(T("Session at a Glance"), styles["h1"]))
    _pdf_table(
        story,
        [T("Course"), T("Audience"), T("Duration"), T("Level")],
        [
            [
                overview.get("course"),
                overview.get("audience"),
                fmt("{minutes} minutes", minutes=overview.get('duration_minutes', '')),
                overview.get("difficulty"),
            ]
        ],
        [1.6, 2.0, 1.35, 1.75],
        styles,
    )
    _pdf_callout(story, T("Lesson purpose"), overview.get("lesson_purpose"), styles, "EEF3FA")
    if overview.get("prerequisite_knowledge"):
        story.append(_pdf_paragraph(T("Prerequisite Knowledge"), styles["h2"]))
        _pdf_bullets(story, overview.get("prerequisite_knowledge"), styles)
    if overview.get("core_formulas"):
        story.append(_pdf_paragraph(T("Core Formula Sheet"), styles["h2"]))
        _pdf_table(
            story,
            [T("Concept and Formula")],
            [[item] for item in _as_list(overview.get("core_formulas"))],
            [6.7],
            styles,
        )

    objectives = _as_list(result.get("learning_objectives"))
    if objectives:
        story.append(_pdf_paragraph(T("Learning Objectives"), styles["h1"]))
        for index, item in enumerate(objectives, start=1):
            story.append(
                Paragraph(f"{index}. {escape(_objective_reference(item))}", styles["bullet"])
            )

    sections = _as_list(result.get("lecture_sections"))
    if sections:
        story.append(_pdf_paragraph(T("Session Plan"), styles["h1"]))
        rows = []
        for section in sections:
            if isinstance(section, dict):
                content = section.get("content", {})
                focus = content.get("key_points") if isinstance(content, dict) else content
                rows.append(
                    [
                        fmt("{minutes} min", minutes=section.get('minutes', '')),
                        section.get("title"),
                        _plain_text(focus)[:250],
                    ]
                )
        _pdf_table(story, [T("Time"), T("Section"), T("Teaching Focus")], rows, [0.75, 2.3, 3.65], styles)
        story.extend([PageBreak(), _pdf_paragraph(T("Detailed Lecture Notes"), styles["h1"])])
        for section in sections:
            if not isinstance(section, dict):
                continue
            story.append(
                _pdf_paragraph(
                    _plain_text(section.get("title"))
                    + (" - " + fmt("{minutes} minutes", minutes=section.get("minutes")) if section.get("minutes") else ""),
                    styles["h2"],
                )
            )
            _render_teaching_section_pdf(story, section.get("content", {}), styles)

    _render_teaching_assessment_pdf(story, result, styles)
    case_study = result.get("case_study")
    if isinstance(case_study, dict) and case_study:
        story.extend([Spacer(1, 10), _pdf_paragraph(T("Case Study"), styles["h1"])])
        story.append(_pdf_paragraph(case_study.get("title"), styles["h2"]))
        _pdf_callout(story, T("Scenario"), case_study.get("scenario"), styles, "EEF3FA")
        if case_study.get("questions"):
            story.append(_pdf_paragraph(T("Case Questions"), styles["h3"]))
            for index, question in enumerate(_as_list(case_study.get("questions")), start=1):
                story.append(
                    Paragraph(f"{index}. {escape(_plain_text(question))}", styles["bullet"])
                )
        _pdf_callout(story, T("Teaching notes"), case_study.get("teaching_notes"), styles, "F3F0FB")
    _render_sources_pdf(story, result, styles)
    _render_quality_notes_pdf(story, result, styles)


def _pdf_figure(story: list, figure, number: int, styles) -> None:
    """The figure centred at frame width with its caption kept on the same page."""
    width, height = _figure_size(figure, 6.8, 7.4)
    image = PdfImage(figure.png, width=width * inch, height=height * inch)
    image.hAlign = "CENTER"
    caption_style = ParagraphStyle("FigureCaption", parent=styles["small"], alignment=TA_CENTER, spaceBefore=4)
    parts = [Spacer(1, 6), image, _pdf_paragraph(_figure_caption_text(figure, number), caption_style)]
    if figure.credit:
        credit_style = ParagraphStyle("FigureCredit", parent=caption_style, fontSize=6.6, leading=8, spaceBefore=1)
        parts.append(_pdf_paragraph(figure.credit, credit_style))
    parts.append(Spacer(1, 8))
    story.append(KeepTogether(parts))


def _render_teaching_section_pdf(story: list, content: Any, styles) -> None:
    if not isinstance(content, dict):
        _pdf_bullets(story, content, styles)
        return
    if content.get("explanation"):
        _pdf_callout(story, T("Explanation"), content.get("explanation"), styles)
    if content.get("_figure"):
        _pdf_figure(story, content["_figure"], content.get("_figure_number") or 1, styles)
    if content.get("key_points"):
        story.append(_pdf_paragraph(T("Key Points"), styles["h3"]))
        _pdf_bullets(story, content.get("key_points"), styles)
    for label, key, fill in (
        (T("Classroom activity"), "classroom_activity", "EAF7F8"),
        (T("Concept check"), "concept_check", "EEF3FA"),
        (T("Mini discussion"), "mini_discussion", "F3F0FB"),
        (T("Teaching tip"), "teaching_tip", "FFF7E7"),
        (T("Closing prompt"), "closing_prompt", "EEF3FA"),
        (T("Expected answer"), "expected_answer", "EAF6F0"),
    ):
        _pdf_callout(story, label, content.get(key), styles, fill)
    for key in ("worked_example", "worked_examples"):
        for index, example in enumerate(_as_list(content.get(key)), start=1):
            if isinstance(example, dict):
                story.append(_pdf_paragraph(f"Worked Example {index}", styles["h3"]))
                _pdf_callout(
                    story,
                    T("Problem"),
                    example.get("problem"),
                    styles,
                    "EEF3FA",
                )
                _pdf_callout(
                    story,
                    T("Solution"),
                    example.get("solution"),
                    styles,
                    "EAF6F0",
                )
    if content.get("board_work"):
        story.append(_pdf_paragraph(T("Board / Slide Work"), styles["h3"]))
        _pdf_bullets(story, content.get("board_work"), styles)
    if content.get("common_errors"):
        story.append(_pdf_paragraph(T("Common Errors to Address"), styles["h3"]))
        _pdf_bullets(story, content.get("common_errors"), styles)
    if content.get("source_refs"):
        story.append(
            _pdf_paragraph(
                T("Source references: ")
                + "; ".join(map(_plain_text, _as_list(content.get("source_refs")))),
                styles["small"],
            )
        )


def _render_teaching_assessment_pdf(story: list, result: dict, styles) -> None:
    if any(
        result.get(key)
        for key in (
            "mcqs",
            "assignments",
            "numerical_problems",
            "bloom_mapping",
            "discussion_questions",
            "viva_questions",
        )
    ):
        story.extend(
            [PageBreak(), _pdf_paragraph(T("Assessment and Engagement Toolkit"), styles["h1"])]
        )
    mcqs = _as_list(result.get("mcqs"))
    if mcqs:
        story.append(_pdf_paragraph(T("Multiple-Choice Questions"), styles["h2"]))
        for index, item in enumerate(mcqs, start=1):
            if not isinstance(item, dict):
                continue
            story.append(
                _pdf_paragraph(f"{index}. {_plain_text(item.get('question'))}", styles["h3"])
            )
            for option_index, option in enumerate(_as_list(item.get("options"))):
                story.append(
                    Paragraph(
                        f"{chr(65 + option_index)}. {escape(_mcq_option_text(option))}",
                        styles["bullet"],
                    )
                )
            _pdf_callout(
                story,
                T("Answer key and rationale"),
                _mcq_answer_key(item),
                styles,
                "EAF6F0",
            )
    numerical = _as_list(result.get("numerical_problems"))
    if numerical:
        story.append(_pdf_paragraph(T("Numerical Problems"), styles["h2"]))
        for index, item in enumerate(numerical, start=1):
            if isinstance(item, dict):
                story.append(_pdf_paragraph(f"Problem {index}", styles["h3"]))
                _pdf_callout(story, T("Question"), item.get("problem"), styles, "EEF3FA")
                _pdf_callout(story, T("Given"), item.get("given"), styles)
                _pdf_callout(
                    story,
                    T("Solution steps"),
                    item.get("solution_steps") or item.get("solution"),
                    styles,
                )
                _pdf_callout(story, T("Final answer"), item.get("final_answer"), styles)
    assignments = _as_list(result.get("assignments"))
    if assignments:
        story.append(_pdf_paragraph(T("Assignments"), styles["h2"]))
        for item in assignments:
            if isinstance(item, dict):
                story.append(_pdf_paragraph(item.get("title"), styles["h3"]))
                _pdf_callout(story, T("Brief"), item.get("prompt"), styles, "EEF3FA")
                if item.get("deliverables"):
                    story.append(_pdf_paragraph(T("Deliverables"), styles["h3"]))
                    _pdf_bullets(story, item.get("deliverables"), styles)
                rubric_rows = []
                for criterion in _as_list(item.get("rubric")):
                    if isinstance(criterion, dict):
                        rubric_rows.append(
                            [
                                criterion.get("criterion"),
                                f"{criterion.get('weight_percent', '')}%",
                                criterion.get("description"),
                            ]
                        )
                    else:
                        rubric_rows.append([criterion, "", ""])
                if rubric_rows:
                    _pdf_table(
                        story,
                        [T("Criterion"), T("Weight"), T("Performance description")],
                        rubric_rows,
                        [1.6, 0.8, 4.3],
                        styles,
                    )
    bloom = _as_list(result.get("bloom_mapping"))
    if bloom:
        rows = [
            [item.get("objective"), item.get("level"), item.get("assessment")]
            for item in bloom
            if isinstance(item, dict)
        ]
        story.append(_pdf_paragraph(T("Bloom's Taxonomy Mapping"), styles["h2"]))
        _pdf_table(
            story,
            [T("Learning Objective"), T("Bloom Level"), T("Assessment")],
            rows,
            [2.5, 1.2, 3.0],
            styles,
        )
    discussion = _as_list(result.get("discussion_questions"))
    if discussion:
        story.append(_pdf_paragraph(T("Discussion Questions"), styles["h2"]))
        for index, item in enumerate(discussion, start=1):
            story.append(Paragraph(f"{index}. {escape(_plain_text(item))}", styles["bullet"]))
    viva = _as_list(result.get("viva_questions"))
    if viva:
        rows = []
        for item in viva:
            if isinstance(item, dict):
                rows.append(
                    [
                        item.get("question"),
                        item.get("expected_answer"),
                        _plain_text(item.get("difficulty")).capitalize(),
                    ]
                )
            else:
                rows.append([item, "", ""])
        story.append(_pdf_paragraph(T("Viva Questions and Expected Answers"), styles["h2"]))
        _pdf_table(
            story,
            [T("Question"), T("Expected Answer / Talking Points"), T("Level")],
            rows,
            [2.7, 3.0, 1.0],
            styles,
        )


def _render_sources_pdf(story: list, result: dict, styles) -> None:
    sources = _as_list(result.get("sources"))
    evidence = (
        result.get("overview", {}).get("evidence_base", [])
        if isinstance(result.get("overview"), dict)
        else []
    )
    if not sources and not evidence:
        return
    story.extend([PageBreak(), _pdf_paragraph(T("Sources and Further Reading"), styles["h1"])])
    for index, item in enumerate(sources, start=1):
        if isinstance(item, dict):
            title = _plain_text(item.get("title"), T("Source"))
            year = _plain_text(item.get("year"))
            url = _plain_text(item.get("url"))
            story.append(
                Paragraph(
                    f"{index}. {escape(title)}"
                    + (f" ({escape(year)})" if year else "")
                    + (f"<br/><font color='#{MUTED}'>{escape(url)}</font>" if url else ""),
                    styles["body"],
                )
            )
        else:
            story.append(Paragraph(f"{index}. {escape(_plain_text(item))}", styles["body"]))
    if evidence:
        story.append(_pdf_paragraph(T("Evidence Base Named in the Teaching Plan"), styles["h2"]))
        _pdf_bullets(story, evidence, styles)


def _render_quality_notes_pdf(story: list, result: dict, styles) -> None:
    notes = result.get("quality_notes")
    if not isinstance(notes, dict):
        return
    story.append(_pdf_paragraph(_notes_heading(result), styles["h1"]))
    for heading, key in _NOTE_SECTIONS:
        values = _as_list(notes.get(key))
        if values:
            story.append(_pdf_paragraph(heading, styles["h2"]))
            _pdf_bullets(story, values, styles)


# ---------------------------------------------------------------------------
# PPTX - student presentation (see app/artifacts/slides.py)
# ---------------------------------------------------------------------------


def _create_pptx(result: dict, path: Path, *, author: str = "") -> Path:
    # Imported here because slides.py reuses this module's text helpers.
    from app.artifacts.slides import create_presentation

    return create_presentation(result, path, author=author)
