"""Teacher's guide: book-style HTML printed by the browser, the fallback, and Word equations."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest
from docx import Document
from pypdf import PdfReader

from app.agents.llm import LLMService
from app.artifacts import browser_pdf, generator
from app.artifacts.browser_pdf import BrowserPdfError, browser_available
from app.artifacts.generator import create_artifacts
from app.artifacts.guide_html import _paragraphs, _steps, build_guide_html
from app.core.config import settings
from app.visuals.equations import latex_to_omml

needs_browser = pytest.mark.skipif(not browser_available(), reason="No Chrome, Edge or Chromium installed")


def lesson(topic: str = "Statistics basics") -> dict:
    return LLMService._mock({"topic": topic, "duration_minutes": 60})


def test_guide_html_escapes_model_text_and_blocks_network(tmp_path: Path) -> None:
    result = lesson()
    result["lecture_sections"][0]["content"]["explanation"] = "Use <script>alert(1)</script> & <b>care</b>."
    page = build_guide_html(result, tmp_path).read_text(encoding="utf-8")
    assert "<script>" not in page and "&lt;script&gt;" in page
    assert "Content-Security-Policy" in page and "default-src 'none'" in page
    # Formulas are numbered by part, and drawn as pictures from local files.
    assert "(3.1)" in page and "(3.2)" in page
    assert 'class="formula-img"' in page and "file://" in page


def test_long_explanations_become_paragraphs_and_solutions_become_steps() -> None:
    long_text = " ".join(f"Sentence number {i} explains one more idea about the topic." for i in range(18))
    parts = _paragraphs(long_text)
    assert len(parts) >= 3 and all(part.endswith(".") for part in parts)
    assert _paragraphs("First paragraph.\n\nSecond paragraph.") == ["First paragraph.", "Second paragraph."]
    assert _steps("Find a.\nFind b.\nAdd them.") == ["Find a.", "Find b.", "Add them."]
    assert _steps("Just one short answer.") == ["Just one short answer."]


@needs_browser
def test_browser_pdf_reads_like_a_book_and_carries_no_tool_names(tmp_path: Path) -> None:
    paths = {p.suffix: p for p in create_artifacts(lesson(), output_dir=tmp_path, author="Dr. A. Rao")}
    reader = PdfReader(paths[".pdf"])
    text = "\n".join(page.extract_text() or "" for page in reader.pages)
    assert len(reader.pages) >= 6
    assert "Statistics basics" in text and "TEACHER'S GUIDE" in text
    assert "Figure 1" in text and "(3.1)" in text
    meta = reader.metadata
    assert meta.get("/Author") == "Dr. A. Rao"
    for value in (meta.get("/Creator"), meta.get("/Producer")):
        assert "Chrome" not in str(value) and "Skia" not in str(value)
    # A4 pages
    width, height = float(reader.pages[1].mediabox.width), float(reader.pages[1].mediabox.height)
    assert abs(width - 595) < 3 and abs(height - 842) < 3


def test_pdf_falls_back_to_the_built_in_layout_when_the_browser_fails(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(browser_pdf, "browser_available", lambda: True)

    def broken(*args, **kwargs):
        raise BrowserPdfError("simulated failure")

    monkeypatch.setattr(browser_pdf, "html_to_pdf", broken)
    paths = {p.suffix: p for p in create_artifacts(lesson(), output_dir=tmp_path)}
    text = "\n".join(page.extract_text() or "" for page in PdfReader(paths[".pdf"]).pages)
    assert "Statistics basics" in text


def test_reportlab_engine_can_be_forced(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(settings, "pdf_engine", "reportlab")
    called = []
    monkeypatch.setattr(browser_pdf, "html_to_pdf", lambda *a, **k: called.append(1))
    paths = {p.suffix: p for p in create_artifacts(lesson(), output_dir=tmp_path)}
    assert paths[".pdf"].exists() and not called


def test_browser_engine_reports_a_missing_browser(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(settings, "pdf_engine", "browser")
    monkeypatch.setattr(browser_pdf, "find_browser", lambda: None)
    with pytest.raises(BrowserPdfError):
        generator._create_pdf(lesson(), tmp_path / "guide.pdf")


@pytest.mark.parametrize("latex", [
    r"\bar{x} = \frac{1}{n}\sum_{i=1}^{n} x_i", r"\vec{F} = m\vec{a}", r"s = \sqrt{\frac{\sum (x_i - \bar{x})^{2}}{n - 1}}",
    r"\begin{pmatrix}1 & 2\\ 3 & 4\end{pmatrix}", r"\text{NPV} = \sum_{t=0}^{n} \frac{C_t}{(1+r)^t}",
])
def test_formulas_become_valid_word_equations(latex: str) -> None:
    from lxml import etree

    omml = latex_to_omml(latex)
    assert omml.startswith("<m:oMath")
    root = etree.fromstring(f'<w xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">{omml}</w>')
    m = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
    assert not list(root.iter(f"{m}groupChr")) or r"\bar" not in latex
    for radical in root.iter(f"{m}rad"):
        assert radical.find(f"{m}deg") is not None  # Word needs a degree element


def test_docx_has_native_equations_a4_pages_and_restarted_numbering(tmp_path: Path) -> None:
    paths = {p.suffix: p for p in create_artifacts(lesson(), output_dir=tmp_path)}
    with zipfile.ZipFile(paths[".docx"]) as archive:
        xml = archive.read("word/document.xml").decode("utf-8")
    assert xml.count("<m:oMath") >= 4  # two formulas in the part, two in the formula sheet
    document = Document(paths[".docx"])
    section = document.sections[0]
    assert abs(section.page_width.cm - 21.0) < 0.1 and abs(section.page_height.cm - 29.7) < 0.1
    numbered = [p.text for p in document.paragraphs if p.text[:3] in {"1.\t", "2.\t", "3.\t", "4.\t"}]
    # Learning objectives and discussion questions each start again at 1.
    assert sum(text.startswith("1.\t") for text in numbered) >= 2
