"""Formatter (framework, step 9): the final report as Word and PDF.

Code, not a model, turns evidence IDs into APA 7 citations and references, and places the
literature review and method for the chosen layout (standard: parts 10 and 11 just above the
references; thesis: straight after part 2). Look and feel follows the framework: a plain title
page, one serif face for body text and one sans serif for headings, numbered headings, numbered
and titled tables with a source line, page numbers, a short running title and references with
hanging indents.
"""

from __future__ import annotations

import html
import re
from datetime import UTC, datetime
from pathlib import Path

from app.agents.deep_research.checks import EVIDENCE_ID, EVIDENCE_REF, report_cited_ids

BODY_FONT = "Georgia"
HEAD_FONT = "Arial"


# ---------------------------------------------------------------------------
# Citations and references (APA 7)
# ---------------------------------------------------------------------------

def _year(date: str) -> str:
    match = re.search(r"(19|20)\d{2}", date or "")
    return match.group(0) if match else "n.d."


def _author(item: dict) -> str:
    author = (item.get("author") or item.get("publisher") or item.get("page_title") or "Unknown").strip()
    return author.rstrip(".")


def citation(item: dict) -> str:
    return f"{_author(item)}, {_year(item.get('date', ''))}"


def cite(text: str, evidence: dict[str, dict]) -> str:
    """[E1] or [E1; E2] -> (Author, 2026) or (Author, 2026; Other, n.d.)."""
    def swap(match: re.Match) -> str:
        names = []
        for eid in EVIDENCE_ID.findall(match.group(0)):
            item = evidence.get(eid)
            if item:
                value = citation(item)
                if value not in names:
                    names.append(value)
        return f"({'; '.join(names)})" if names else ""

    return re.sub(r"\s+([.,;:])", r"\1", EVIDENCE_REF.sub(swap, text or "")).strip()


def reference(item: dict) -> str:
    """One APA 7 reference (plain text, title marked with *asterisks* for italics)."""
    author = _author(item)
    date = (item.get("date") or "").strip()
    year = _year(date)
    when = date if re.fullmatch(r"(19|20)\d{2}(,? [A-Z][a-z]+( \d{1,2})?)?", date) else year
    title = (item.get("title") or item.get("page_title") or item.get("claim") or "").strip().rstrip(".")
    publisher = (item.get("publisher") or "").strip()
    url = (item.get("url") or "").strip()
    parts = [f"{author}. ({when}). *{title}*."]
    if publisher and publisher != author and not url.startswith("file:"):
        parts.append(f"{publisher}.")
    if url.startswith("file:"):
        parts.append("[Unpublished file supplied by the student].")
    elif year == "n.d." and url:
        parts.append(f"Retrieved {item.get('accessed') or datetime.now(UTC).strftime('%B %d, %Y')}, from {url}")
    elif url:
        parts.append(url)
    return " ".join(parts)


def references(report: dict, evidence_log: list[dict]) -> list[str]:
    cited = report_cited_ids(report)
    items = [item for item in evidence_log if item.get("id") in cited]
    seen, refs = set(), []
    for item in sorted(items, key=lambda i: (_author(i).lower(), _year(i.get("date", "")))):
        value = reference(item)
        if value not in seen:
            seen.add(value)
            refs.append(value)
    return refs


# ---------------------------------------------------------------------------
# The document model: sections of paragraphs and tables, shared by Word and PDF
# ---------------------------------------------------------------------------

def _paras(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"\n\s*\n|\n", text or "") if p.strip()]


def build(report: dict, *, evidence_log: list[dict], brief: dict, meta: dict) -> dict:
    """{title, keywords, cover, sections: [{number, heading, blocks}]}; blocks are
    {"p": text} | {"table": {title, header, rows, source}} | {"list": [..]} | {"refs": [..]}."""
    evidence = {item["id"]: item for item in evidence_log if item.get("id")}
    c = lambda text: cite(text, evidence)
    table_no = [0]

    def table(title: str, header: list[str], rows: list[list[str]], ids: list[list[str]] | None = None) -> dict:
        table_no[0] += 1
        used = sorted({i for row in ids or [] for i in row if i in evidence}, key=lambda x: int(x[1:]))
        source = "; ".join(citation(evidence[i]) for i in used) or "Analysis in this report (judgement)."
        return {"table": {"title": f"Table {table_no[0]}. {title}", "header": header,
                          "rows": [[c(str(cell)) for cell in row] for row in rows], "source": f"Source: {source}"}}

    problem = report.get("problem") or {}
    parts: dict[str, list[dict]] = {}
    parts["summary"] = [{"p": c(p)} for p in _paras(report.get("executive_summary"))]
    p2 = [{"p": c(problem.get("statement", ""))}] if problem.get("statement") else []
    p2.append({"p": f"Main question: {problem.get('main_question', '')}"})
    p2.append({"list": [f"{rq.get('id')}: {rq.get('text')}" for rq in problem.get("research_questions") or []]})
    if problem.get("scope"):
        p2.append({"p": f"Scope: {problem['scope']}"})
    framework = problem.get("framework") or {}
    if framework.get("name"):
        p2.append({"p": f"Framework: this report looks at the problem through {framework['name']}, because "
                        f"{framework.get('why_it_fits', '').rstrip('.')}. {problem.get('evidence_base', '')}".strip()})
    p2.append(table("Expected outcomes and where they are answered", ["Expected outcome", "Answered in", "Status"],
                    [[f"{o.get('id')}: {o.get('text')}", ", ".join(f"Part {n}" for n in o.get("answered_in") or []) or "-",
                      {"answered": "Answered", "partly": "Partly", "needs_data": "Needs data"}.get(o.get("status"), o.get("status", ""))]
                     for o in problem.get("expected_outcomes") or []]))
    parts["problem"] = p2
    parts["context"] = [{"p": c(p)} for p in _paras(report.get("context"))]
    needs = [{"p": c(p)} for p in _paras(report.get("needs_text"))]
    people = report.get("people_affected") or []
    needs.append(table("Stakeholders and their needs", ["Group", "Goal", "Problem today", "Basis"],
                       [[r.get("group", ""), r.get("goal", ""), r.get("problem", ""),
                         "Hypothesis" if r.get("hypothesis") else "Evidence"] for r in people],
                       [r.get("evidence_ids") or [] for r in people]))
    priority = report.get("priority_group") or {}
    if priority.get("group"):
        needs.append({"p": c(f"Priority group: {priority['group']}, because {priority.get('reason', '').rstrip('.')}.")})
    parts["needs"] = needs
    rivals = report.get("existing_solutions") or []
    parts["competitors"] = [{"p": c(p)} for p in _paras(report.get("competitors_text"))] + [
        table("Competitors and existing solutions", ["Player or programme", "What it does well", "Where it is weak"],
              [[r.get("player", ""), r.get("strength", ""), r.get("weakness", "")] for r in rivals],
              [r.get("evidence_ids") or [] for r in rivals])]
    findings = report.get("findings") or []
    parts["findings"] = [table("Findings by research question", ["Question", "Finding", "Confidence"],
                               [[f.get("rq_id", ""), f.get("finding", ""),
                                 f"{(f.get('confidence') or '').capitalize()}: {f.get('confidence_reason', '')}".strip(": ")]
                                for f in findings], [f.get("evidence_ids") or [] for f in findings])] + \
        [{"p": c(p)} for p in _paras(report.get("discussion"))]
    recs = report.get("recommendations") or []
    p7 = [{"p": c(p)} for p in _paras(report.get("recommendations_text"))]
    p7.append(table("Ideas scored (scores are judgement)", ["Idea", "Value", "Feasibility", "Return or impact", "Total"],
                    [[r.get("idea", ""), *(str((r.get("scores") or {}).get(k, "")) for k in ("value", "feasibility", "return_or_impact")),
                      str(sum(int((r.get("scores") or {}).get(k) or 0) for k in ("value", "feasibility", "return_or_impact")))]
                     for r in recs], [r.get("evidence_ids") or [] for r in recs]))
    for number, rec in enumerate(recs, start=1):
        case = rec.get("business_case") or {}
        feas = rec.get("feasibility") or {}
        p7.append({"subhead": f"7.{number} {rec.get('idea', '')}"})
        p7.append({"p": c(f"Delivers {', '.join(rec.get('delivers') or [])} for {rec.get('group', '')}. {rec.get('how_it_works', '')}")})
        if case.get("assumptions") or case.get("result"):
            p7.append({"p": c(f"Business case: {case.get('result', '')}")})
            p7.append({"list": [c(a) for a in case.get("assumptions") or []]})
        if any(feas.values()):
            p7.append({"p": c(f"Feasibility. Technology: {feas.get('technology', '')} Regulation: {feas.get('regulation', '')} "
                               f"Operations: {feas.get('operations', '')}")})
        reasons = (rec.get("scores") or {}).get("reasons")
        if reasons:
            p7.append({"p": c(f"Scores: {reasons}")})
    rejected = report.get("rejected_option") or {}
    if rejected.get("idea"):
        p7.append({"p": c(f"Rejected option: {rejected['idea']}. {rejected.get('reason', '')}")})
    if report.get("counter_argument"):
        p7.append({"p": c(f"The strongest argument against the main recommendation: {report['counter_argument']}")})
    parts["recommendations"] = p7
    road = report.get("roadmap") or []
    parts["roadmap"] = [{"p": c(p)} for p in _paras(report.get("roadmap_text"))] + [
        table("Roadmap and measures", ["Phase", "Work", "Owner", "Measure", "Condition to continue"],
              [[r.get("phase", ""), r.get("work", ""), r.get("owner", ""), r.get("measure", ""), r.get("condition", "")] for r in road])]
    p9 = [{"list": [c(f"Risk: {r.get('risk', '')} (likelihood {r.get('likelihood', '')}, impact {r.get('impact', '')}). "
                      f"Reduced by: {r.get('action', '')}") for r in report.get("risks") or []]}]
    p9 += [{"list": [c(f"Limitation: {item}") for item in report.get("limitations") or []]}]
    if report.get("not_found"):
        p9.append({"list": [c(f"Not found: {item}") for item in report["not_found"]]})
    if report.get("data_to_collect"):
        p9.append({"list": [f"To be collected: {item}" for item in report["data_to_collect"]]})
    if report.get("ethics"):
        p9.append({"p": c(f"Ethics: {report['ethics']}")})
    if report.get("further_research"):
        p9.append({"list": [c(f"Further research: {item}") for item in report["further_research"]]})
    parts["risks"] = p9
    lit = report.get("literature_review") or {}
    studies = lit.get("studies") or []
    p10 = [{"p": c(p)} for p in _paras(lit.get("review"))]
    if lit.get("gap"):
        p10.append({"p": c(f"The gap: {lit['gap']}")})
    if studies:
        p10.append(table("Studies used", ["Study", "Method and sample", "Finding", "Used in"],
                         [[citation(evidence[s["evidence_id"]]) if s.get("evidence_id") in evidence else s.get("evidence_id", ""),
                           s.get("method_and_sample", ""), s.get("finding", ""),
                           ", ".join(f"Part {n}" for n in s.get("used_in") or [])] for s in studies],
                         [[s.get("evidence_id", "")] for s in studies]))
    parts["literature"] = p10
    method = report.get("method") or {}
    used_ids = report_cited_ids(report)
    grades = {g: sum(1 for item in evidence_log if item.get("grade") == g and item.get("id") in used_ids) for g in "ABC"}
    parts["method"] = [table("Method", ["Item", "What was done"], [
        ["Design", method.get("design", "")], ["Search", method.get("search", "")],
        ["Selection", method.get("selection", "")],
        ["Sources used", f"{sum(grades.values())}: {grades['A']} grade A, {grades['B']} grade B, {grades['C']} grade C"],
        ["Analysis", method.get("analysis", "")], ["AI use", "See the AI use statement in the last part."]])]
    parts["references"] = [{"refs": references(report, evidence_log)},
                           {"p": "AI use statement: " + c(report.get("ai_use_statement", ""))}]

    order = [("summary", "Executive summary"), ("problem", "Problem, questions and expected outcomes"),
             ("context", "Context"), ("needs", "Stakeholder and needs analysis"),
             ("competitors", "Competitors or existing solutions"), ("findings", "Findings and discussion"),
             ("recommendations", "Recommendations and business case"), ("roadmap", "Roadmap and measures"),
             ("risks", "Risks, limitations and further research"), ("literature", "Literature review"),
             ("method", "Method"), ("references", "References and AI use statement")]
    if (brief.get("layout") or "standard") == "thesis":
        keys = [k for k, _ in order]
        for key in ("literature", "method"):
            keys.remove(key)
        keys[2:2] = ["literature", "method"]
        names = dict(order)
        order = [(k, names[k]) for k in keys]
    sections = [{"number": n, "heading": f"{n}. {name}", "key": key, "blocks": parts[key]}
                for n, (key, name) in enumerate(order, start=1)]
    appendix = meta.get("appendix") or {}
    if appendix.get("items"):
        sections.append({"number": None, "heading": "Appendix", "key": "appendix",
                         "blocks": [b for item in appendix["items"] for b in
                                    ({"subhead": item.get("name", "")}, *({"p": p} for p in _paras(item.get("content"))))]})
    return {"title": report.get("title") or "Research report", "keywords": report.get("keywords") or [],
            "cover": meta, "sections": sections}


# ---------------------------------------------------------------------------
# Word
# ---------------------------------------------------------------------------

def _runs(paragraph, text: str, *, size=None) -> None:
    """Add text; *x* becomes italic (titles in references)."""
    for index, piece in enumerate(re.split(r"\*([^*]+)\*", text)):
        if not piece:
            continue
        run = paragraph.add_run(piece)
        run.italic = index % 2 == 1
        if size:
            from docx.shared import Pt

            run.font.size = Pt(size)


def to_docx(doc_model: dict, path: Path) -> Path:
    from docx import Document
    from docx.enum.section import WD_SECTION
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor

    doc = Document()
    styles = doc.styles
    styles["Normal"].font.name = BODY_FONT
    styles["Normal"].font.size = Pt(11.5)
    styles["Normal"].paragraph_format.space_after = Pt(6)
    styles["Normal"].paragraph_format.line_spacing = 1.25
    for name, size in (("Title", 24), ("Heading 1", 15), ("Heading 2", 12)):
        style = styles[name]
        style.font.name = HEAD_FONT
        style.font.size = Pt(size)
        style.font.bold = True
        style.font.color.rgb = RGBColor(0, 0, 0)
    core = doc.core_properties
    core.title, core.author, core.comments = doc_model["title"], doc_model["cover"].get("author", ""), ""

    cover = doc_model["cover"]
    doc.add_paragraph("\n\n")
    doc.add_paragraph(doc_model["title"], style="Title")
    for line in (cover.get("author"), cover.get("institute"), cover.get("date"), f"Version {cover.get('version', 1)}"):
        if line:
            paragraph = doc.add_paragraph(line)
            paragraph.runs[0].font.name = HEAD_FONT
    if doc_model["keywords"]:
        doc.add_paragraph("")
        _runs(doc.add_paragraph(), "Keywords: " + ", ".join(doc_model["keywords"]))
    doc.add_section(WD_SECTION.NEW_PAGE)

    section = doc.sections[-1]
    header = section.header.paragraphs[0]
    header.text = doc_model["title"][:70]
    header.runs[0].font.size = Pt(8)
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    for kind, text in (("begin", None), (None, "PAGE"), ("end", None)):
        run = footer.add_run()
        if kind:
            element = OxmlElement("w:fldChar")
            element.set(qn("w:fldCharType"), kind)
            run._r.append(element)
        else:
            element = OxmlElement("w:instrText")
            element.text = text
            run._r.append(element)

    for sec in doc_model["sections"]:
        doc.add_heading(sec["heading"], level=1)
        for block in sec["blocks"]:
            if "p" in block:
                _runs(doc.add_paragraph(), block["p"])
            elif "subhead" in block:
                doc.add_heading(block["subhead"], level=2)
            elif "list" in block:
                for item in block["list"]:
                    _runs(doc.add_paragraph(style="List Bullet"), item)
            elif "refs" in block:
                for item in block["refs"]:
                    paragraph = doc.add_paragraph()
                    paragraph.paragraph_format.left_indent = Pt(36)
                    paragraph.paragraph_format.first_line_indent = Pt(-36)
                    _runs(paragraph, item)
            elif "table" in block:
                spec = block["table"]
                caption = doc.add_paragraph()
                run = caption.add_run(spec["title"])
                run.bold, run.font.name, run.font.size = True, HEAD_FONT, Pt(10)
                table = doc.add_table(rows=1, cols=len(spec["header"]))
                table.style = "Table Grid"
                for cell, text in zip(table.rows[0].cells, spec["header"], strict=False):
                    cell.text = ""
                    run = cell.paragraphs[0].add_run(text)
                    run.bold, run.font.size = True, Pt(9.5)
                for row in spec["rows"]:
                    cells = table.add_row().cells
                    for cell, text in zip(cells, row, strict=False):
                        cell.text = ""
                        _runs(cell.paragraphs[0], text, size=9.5)
                note = doc.add_paragraph()
                run = note.add_run(spec["source"])
                run.italic, run.font.size = True, Pt(9)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(path)
    return path


# ---------------------------------------------------------------------------
# PDF: the same document printed by the browser, or a plain built-in layout
# ---------------------------------------------------------------------------

def _inline(text: str) -> str:
    return re.sub(r"\*([^*]+)\*", r"<em>\1</em>", html.escape(text))


def to_html(doc_model: dict) -> str:
    cover = doc_model["cover"]
    out = [f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>{html.escape(doc_model['title'])}</title>
<style>
@page {{ size: A4; margin: 22mm 20mm 20mm; @bottom-center {{ content: counter(page); }} }}
body {{ font-family: Georgia, 'Times New Roman', serif; font-size: 11.5pt; line-height: 1.5; color: #000; }}
h1, h2, h3, .cover p, caption, .src {{ font-family: Arial, Helvetica, sans-serif; }}
.cover {{ page-break-after: always; padding-top: 70mm; }} .cover h1 {{ font-size: 24pt; margin-bottom: 18mm; }}
.cover p {{ margin: 2mm 0; font-size: 12pt; }}
h2 {{ font-size: 15pt; margin: 9mm 0 3mm; page-break-after: avoid; }} h3 {{ font-size: 12pt; margin: 5mm 0 2mm; }}
table {{ width: 100%; border-collapse: collapse; margin: 2mm 0 1mm; font-size: 9.5pt; page-break-inside: avoid; }}
th, td {{ border: 0.6pt solid #444; padding: 1.6mm 2mm; text-align: left; vertical-align: top; }} th {{ background: #f1f1f1; }}
caption {{ caption-side: top; text-align: left; font-weight: bold; font-size: 10pt; padding-bottom: 1.5mm; }}
.src {{ font-size: 9pt; font-style: italic; margin: 0 0 4mm; }}
.ref {{ padding-left: 12mm; text-indent: -12mm; margin: 0 0 2mm; }}
</style></head><body>
<div class="cover"><h1>{html.escape(doc_model['title'])}</h1>"""]
    for line in (cover.get("author"), cover.get("institute"), cover.get("date"), f"Version {cover.get('version', 1)}"):
        if line:
            out.append(f"<p>{html.escape(str(line))}</p>")
    if doc_model["keywords"]:
        out.append(f"<p><br>Keywords: {html.escape(', '.join(doc_model['keywords']))}</p>")
    out.append("</div>")
    for sec in doc_model["sections"]:
        out.append(f"<h2>{html.escape(sec['heading'])}</h2>")
        for block in sec["blocks"]:
            if "p" in block:
                out.append(f"<p>{_inline(block['p'])}</p>")
            elif "subhead" in block:
                out.append(f"<h3>{html.escape(block['subhead'])}</h3>")
            elif "list" in block:
                out.append("<ul>" + "".join(f"<li>{_inline(i)}</li>" for i in block["list"]) + "</ul>")
            elif "refs" in block:
                out += [f'<p class="ref">{_inline(r)}</p>' for r in block["refs"]]
            elif "table" in block:
                spec = block["table"]
                out.append(f"<table><caption>{html.escape(spec['title'])}</caption><tr>"
                           + "".join(f"<th>{html.escape(h)}</th>" for h in spec["header"]) + "</tr>"
                           + "".join("<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in row) + "</tr>" for row in spec["rows"])
                           + f'</table><p class="src">{html.escape(spec["source"])}</p>')
    out.append("</body></html>")
    return "\n".join(out)


def to_pdf(doc_model: dict, path: Path) -> Path:
    from app.artifacts.browser_pdf import BrowserPdfError, browser_available, html_to_pdf

    path.parent.mkdir(parents=True, exist_ok=True)
    if browser_available():
        page = path.with_suffix(".html")
        page.write_text(to_html(doc_model), encoding="utf-8")
        try:
            return html_to_pdf(page, path)
        except (BrowserPdfError, OSError) as exc:
            import logging

            logging.getLogger(__name__).warning("Browser PDF failed, using the built-in layout: %s", exc)
        finally:
            page.unlink(missing_ok=True)
    return _pdf_reportlab(doc_model, path)


def _pdf_reportlab(doc_model: dict, path: Path) -> Path:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        PageBreak,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    body = ParagraphStyle("body", fontName="Times-Roman", fontSize=11, leading=15, spaceAfter=5)
    head = ParagraphStyle("head", fontName="Helvetica-Bold", fontSize=14, leading=18, spaceBefore=10, spaceAfter=5)
    sub = ParagraphStyle("sub", parent=head, fontSize=11.5, leading=15)
    small = ParagraphStyle("small", parent=body, fontSize=8.5, leading=11)
    ref = ParagraphStyle("ref", parent=body, leftIndent=12 * mm, firstLineIndent=-12 * mm)

    def para(text, style=body):
        return Paragraph(re.sub(r"\*([^*]+)\*", r"<i>\1</i>", html.escape(text)), style)

    cover = doc_model["cover"]
    story = [Spacer(1, 60 * mm), para(doc_model["title"], ParagraphStyle("t", parent=head, fontSize=22, leading=27))]
    for line in (cover.get("author"), cover.get("institute"), cover.get("date"), f"Version {cover.get('version', 1)}"):
        if line:
            story.append(para(str(line)))
    story.append(PageBreak())
    for sec in doc_model["sections"]:
        story.append(para(sec["heading"], head))
        for block in sec["blocks"]:
            if "p" in block:
                story.append(para(block["p"]))
            elif "subhead" in block:
                story.append(para(block["subhead"], sub))
            elif "list" in block:
                story += [para("• " + item) for item in block["list"]]
            elif "refs" in block:
                story += [para(item, ref) for item in block["refs"]]
            elif "table" in block:
                spec = block["table"]
                story.append(para(spec["title"], ParagraphStyle("cap", parent=small, fontName="Helvetica-Bold")))
                data = [[para(h, small) for h in spec["header"]]] + [[para(c, small) for c in row] for row in spec["rows"]]
                grid = Table(data, repeatRows=1)
                grid.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                                          ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F1F1F1")),
                                          ("VALIGN", (0, 0), (-1, -1), "TOP")]))
                story += [grid, para(spec["source"], small)]

    def page_number(canvas, document):
        canvas.setFont("Helvetica", 8)
        canvas.drawCentredString(A4[0] / 2, 12 * mm, str(document.page))
        canvas.drawString(20 * mm, A4[1] - 12 * mm, doc_model["title"][:80])

    SimpleDocTemplate(str(path), pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=20 * mm,
                      bottomMargin=20 * mm, title=doc_model["title"]).build(story, onLaterPages=page_number)
    return path


def export(report: dict, *, evidence_log: list[dict], brief: dict, meta: dict, folder: Path, stem: str) -> list[Path]:
    model = build(report, evidence_log=evidence_log, brief=brief, meta=meta)
    safe = re.sub(r"[^A-Za-z0-9]+", "-", stem).strip("-")[:60] or "research-report"
    return [to_docx(model, folder / f"{safe}.docx"), to_pdf(model, folder / f"{safe}.pdf")]
