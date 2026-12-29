"""Word and PDF files from the framework's report (render.to_markdown).

The markdown has a small, known shape: "#" title, "##" parts, "###" appendix items, "**bold**" and
"*italic*" inline, "- " bullets, "> " notes and pipe tables. It is parsed into blocks once, then
written to Word (python-docx) and to PDF (the browser if available, otherwise ReportLab).
"""

from __future__ import annotations

import html
import re
from pathlib import Path


def blocks(markdown_text: str) -> list[tuple[str, object]]:
    out: list[tuple[str, object]] = []
    lines = markdown_text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        if not line.strip():
            i += 1
            continue
        if line.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-{3,}:?", c) for c in cells):
                    rows.append(cells)
                i += 1
            out.append(("table", rows))
            continue
        if line.strip() == ">":        # a blank line inside a note
            i += 1
            continue
        if line.startswith("> - "):     # a list inside a note: shown as a note line with a bullet
            out.append(("note", "• " + line[4:].strip()))
            i += 1
            continue
        for mark, kind in (("### ", "h3"), ("## ", "h2"), ("# ", "h1"), ("> ", "note"), ("- ", "bullet")):
            if line.startswith(mark):
                out.append((kind, line[len(mark):].strip()))
                break
        else:
            out.append(("p", line.strip()))
        i += 1
    return out


def _runs(paragraph, text: str, size=None) -> None:
    from docx.shared import Pt

    for piece in re.split(r"(\*\*[^*]+\*\*|\*[^*]+\*)", text):
        if not piece:
            continue
        run = paragraph.add_run(piece.strip("*") if piece.startswith("*") else piece)
        run.bold = piece.startswith("**")
        run.italic = piece.startswith("*") and not piece.startswith("**")
        if size:
            run.font.size = Pt(size)


def to_docx(markdown_text: str, path: Path) -> Path:
    from docx import Document
    from docx.shared import Pt

    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "Times New Roman"
    style.font.size = Pt(11.5)
    for kind, value in blocks(markdown_text):
        if kind == "h1":
            doc.add_heading(value, level=0)
        elif kind == "h2":
            doc.add_heading(value, level=1)
        elif kind == "h3":
            doc.add_heading(value, level=2)
        elif kind == "bullet":
            _runs(doc.add_paragraph(style="List Bullet"), value)
        elif kind == "note":
            _runs(doc.add_paragraph(style="Intense Quote"), value)
        elif kind == "table":
            rows = value
            if not rows:
                continue
            width = max(len(r) for r in rows)
            table = doc.add_table(rows=len(rows), cols=width)
            table.style = "Table Grid"
            for r, row in enumerate(rows):
                for c in range(width):
                    cell = table.cell(r, c)
                    cell.text = ""
                    _runs(cell.paragraphs[0], row[c] if c < len(row) else "", size=9.5)
                    if r == 0:
                        for run in cell.paragraphs[0].runs:
                            run.bold = True
            doc.add_paragraph()
        else:
            _runs(doc.add_paragraph(), value)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(path)
    return path


def to_html(markdown_text: str, title: str) -> str:
    import markdown

    body = markdown.markdown(html.escape(markdown_text, quote=False), extensions=["tables"])
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{html.escape(title)}</title>
<style>body{{font:11.5pt/1.55 "Times New Roman",serif;margin:22mm 20mm;color:#111}}h1{{font:600 22pt/1.2 Arial,sans-serif}}
h2{{font:600 14pt/1.3 Arial,sans-serif;margin-top:18pt}}h3{{font:600 12pt Arial,sans-serif}}
table{{border-collapse:collapse;width:100%;margin:8pt 0;font-size:9.5pt}}td,th{{border:1px solid #999;padding:4pt;vertical-align:top}}
th{{background:#eee}}blockquote{{border-left:3px solid #999;margin:0;padding-left:10pt;color:#444}}</style></head>
<body>{body}</body></html>"""


def to_pdf(markdown_text: str, path: Path, title: str) -> Path:
    from app.artifacts.browser_pdf import BrowserPdfError, browser_available, html_to_pdf

    path.parent.mkdir(parents=True, exist_ok=True)
    if browser_available():
        page = path.with_suffix(".html")
        page.write_text(to_html(markdown_text, title), encoding="utf-8")
        try:
            return html_to_pdf(page, path)
        except (BrowserPdfError, OSError):
            pass
        finally:
            page.unlink(missing_ok=True)
    return _pdf_reportlab(markdown_text, path)


def _pdf_reportlab(markdown_text: str, path: Path) -> Path:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    body = ParagraphStyle("body", fontName="Times-Roman", fontSize=11, leading=15, spaceAfter=5)
    small = ParagraphStyle("small", parent=body, fontSize=8.5, leading=11)
    heads = {"h1": ParagraphStyle("h1", fontName="Helvetica-Bold", fontSize=18, leading=22, spaceAfter=8),
             "h2": ParagraphStyle("h2", fontName="Helvetica-Bold", fontSize=13, leading=17, spaceBefore=10, spaceAfter=4),
             "h3": ParagraphStyle("h3", fontName="Helvetica-Bold", fontSize=11.5, leading=15, spaceBefore=6)}

    def rich(text: str) -> str:
        text = html.escape(text)
        text = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", text)
        return re.sub(r"\*([^*]+)\*", r"<i>\1</i>", text)

    story = []
    for kind, value in blocks(markdown_text):
        if kind in heads:
            story.append(Paragraph(rich(value), heads[kind]))
        elif kind == "table":
            if value:
                data = [[Paragraph(rich(c), small) for c in row] for row in value]
                table = Table(data, repeatRows=1)
                table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, "#999999"),
                                           ("VALIGN", (0, 0), (-1, -1), "TOP"),
                                           ("BACKGROUND", (0, 0), (-1, 0), "#eeeeee")]))
                story += [table, Spacer(1, 6)]
        elif kind == "bullet":
            story.append(Paragraph("• " + rich(value), body))
        else:
            story.append(Paragraph(rich(value), body))
    path.parent.mkdir(parents=True, exist_ok=True)
    SimpleDocTemplate(str(path), pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=20 * mm,
                      bottomMargin=20 * mm).build(story)
    return path


def export(markdown_text: str, *, folder: Path, stem: str, title: str) -> list[Path]:
    safe = re.sub(r"[^\w\- ]+", "", stem).strip().replace(" ", "-")[:80] or "research-report"
    return [to_docx(markdown_text, folder / f"{safe}.docx"), to_pdf(markdown_text, folder / f"{safe}.pdf", title)]
