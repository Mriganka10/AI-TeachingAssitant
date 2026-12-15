"""The teacher's guide as a printed book page: HTML and print CSS, printed to PDF by a browser.

Layout choices, so the guide reads like a well-edited textbook rather than a generated report:

* a serif text face for reading and a quiet sans for headings, one accent colour;
* explanations as real paragraphs (no "Explanation:" labels), with the figure placed after the
  first paragraph and a numbered caption under it;
* formulas set as display equations, numbered by part (2.1, 2.2), with what they mean below;
* worked examples, activities and checks in light boxes; teaching tips as margin notes;
* running head and page numbers in the page margin, each part starting on a new page.

Everything the model wrote is escaped. Only local files are referenced; a Content-Security-Policy
stops the page from loading anything from the network.
"""

from __future__ import annotations

import html
import re
import tempfile
from pathlib import Path
from typing import Any

from app.core import languages
from app.core.labels import T, fmt
from app.visuals.theme import HUES

ACCENT = HUES[0].deep  # teal
ACCENT_TINT = HUES[0].tint
WARM = HUES[1].deep
WARM_TINT = HUES[1].tint
BLUE_TINT = HUES[2].tint
INK = "#1F2A37"
MUTED = "#5B6573"
RULE = "#D5DCE3"

_MAX_PARAGRAPH_WORDS = 110

# Labels used only here, listed so app.core.labels collects them for translation:
# T("Part") T("Parts") T("Covers") T("Deliverables") T("Final answer") T("Problem")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _g():
    """Generator helpers (imported late: the generator imports this module lazily)."""
    from app.artifacts import generator

    return generator


def _text(value: Any, fallback: str = "") -> str:
    return _g()._plain_text(value, fallback)


def _e(value: Any, fallback: str = "") -> str:
    """Escaped text with line breaks kept."""
    return html.escape(_text(value, fallback)).replace("\n", "<br>")


def _list(value: Any) -> list:
    return _g()._as_list(value)


def _css_string(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"'


def _paragraphs(value: Any) -> list[str]:
    """Split prose into readable paragraphs: at blank lines or line breaks, then long blocks
    into groups of about three sentences."""
    text = _text(value)
    if not text:
        return []
    blocks = [block.strip() for block in re.split(r"\n\s*\n|\n", text) if block.strip()]
    result: list[str] = []
    for block in blocks:
        if languages.count_words(block) <= _MAX_PARAGRAPH_WORDS:
            result.append(block)
            continue
        sentences = languages.split_sentences(block)
        group: list[str] = []
        for sentence in sentences:
            group.append(sentence)
            if len(group) >= 3 and languages.count_words(" ".join(group)) >= 45:
                result.append(" ".join(group))
                group = []
        if group:
            result.append(" ".join(group))
    return result


def _steps(value: Any) -> list[str]:
    """Solution text as steps: one per line, or one per sentence for long single blocks."""
    if isinstance(value, list):
        return [_text(item) for item in value if _text(item)]
    text = _text(value)
    lines = [line.strip(" -•\t") for line in text.split("\n") if line.strip(" -•\t")]
    if len(lines) > 1:
        return lines
    sentences = languages.split_sentences(text)
    return sentences if len(sentences) >= 3 else ([text] if text else [])


def _ul(items: list, css: str = "") -> str:
    values = [_e(item) for item in items if _text(item)]
    if not values:
        return ""
    attribute = f' class="{css}"' if css else ""
    return f"<ul{attribute}>" + "".join(f"<li>{value}</li>" for value in values) + "</ul>"


def _ol(items: list, css: str = "") -> str:
    values = [_e(item) for item in items if _text(item)]
    if not values:
        return ""
    attribute = f' class="{css}"' if css else ""
    return f"<ol{attribute}>" + "".join(f"<li>{value}</li>" for value in values) + "</ol>"


def _box(kind: str, label: str, body: str) -> str:
    if not body.strip():
        return ""
    return f'<aside class="box {kind}"><div class="box-label">{html.escape(label)}</div>{body}</aside>'


def _prose(value: Any) -> str:
    return "".join(f"<p>{html.escape(part)}</p>" for part in _paragraphs(value))


def _table(headers: list[str], rows: list[list[Any]], css: str = "") -> str:
    if not rows:
        return ""
    head = "".join(f"<th>{html.escape(header)}</th>" for header in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{_e(cell)}</td>" for cell in row) + "</tr>" for row in rows
    )
    return f'<table class="grid {css}"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>'


def _file_uri(path: Any) -> str:
    return Path(str(path)).resolve().as_uri()


# ---------------------------------------------------------------------------
# Formulas
# ---------------------------------------------------------------------------


class _Formulas:
    """Draws each LaTeX formula once as an SVG (matplotlib, no fonts needed in the browser)."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.count = 0

    def image(self, latex: str) -> str:
        from app.visuals.equations import render_latex

        latex = str(latex or "").strip()
        if not latex:
            return ""
        self.count += 1
        try:
            picture = render_latex(latex, self.folder / f"formula-{self.count}.png", size=15, color=INK,
                                   display=True)
        except Exception:  # noqa: BLE001 - a formula that cannot be drawn is shown as text
            return f'<span class="formula-text">{html.escape(latex)}</span>'
        source = picture.svg or picture.png
        return (
            f'<img class="formula-img" src="{_file_uri(source)}" alt="{html.escape(latex)}" '
            f'style="width:{picture.width:.1f}pt;height:{picture.height:.1f}pt">'
        )

    def block(self, formulas: list, part: int) -> str:
        rows = []
        for index, formula in enumerate(_list(formulas), start=1):
            if not isinstance(formula, dict) or not str(formula.get("latex") or "").strip():
                continue
            image = self.image(formula.get("latex"))
            meaning = _text(formula.get("meaning"))
            rows.append(
                '<div class="equation">'
                f'<div class="equation-body">{image}</div>'
                f'<div class="equation-number">({part}.{index})</div>'
                + (f'<div class="equation-meaning">{html.escape(meaning)}</div>' if meaning else "")
                + "</div>"
            )
        return "".join(rows)


# ---------------------------------------------------------------------------
# Page parts
# ---------------------------------------------------------------------------


def _cover(result: dict, author: str) -> str:
    g = _g()
    overview = result.get("overview") if isinstance(result.get("overview"), dict) else {}
    title = _text(result.get("title"), T("Untitled"))
    course = g._document_subject(result)
    sections = [s for s in _list(result.get("lecture_sections")) if isinstance(s, dict)]
    facts = [
        (T("Audience"), _text(overview.get("audience"))),
        (T("Duration"), fmt("{minutes} minutes", minutes=overview.get("duration_minutes", ""))
         if overview.get("duration_minutes") else ""),
        (T("Level"), _text(overview.get("difficulty")).capitalize()),
        (T("Parts"), str(len(sections)) if sections else ""),
    ]
    facts_html = "".join(
        f"<div><dt>{html.escape(label)}</dt><dd>{html.escape(value)}</dd></div>"
        for label, value in facts if value
    )
    byline = author
    return f"""
<section class="cover">
  <div class="cover-kicker">{html.escape(T("TEACHER'S GUIDE"))}{(" · " + html.escape(course)) if course else ""}</div>
  <h1 class="cover-title">{html.escape(title)}</h1>
  <div class="cover-sub">{html.escape(g._cover_subtitle(result))}</div>
  {f'<p class="cover-purpose">{_e(overview.get("lesson_purpose"))}</p>' if overview.get("lesson_purpose") else ""}
  <dl class="cover-facts">{facts_html}</dl>
  <div class="cover-foot">
    <p class="cover-note"><strong>{html.escape(T("Teacher's copy: "))}</strong>{html.escape(T(g.REFERENCE_NOTE))}</p>
    {f'<p class="cover-byline">{html.escape(byline)}</p>' if byline else ""}
  </div>
</section>"""


def _overview(result: dict, formulas: _Formulas) -> str:
    g = _g()
    overview = result.get("overview") if isinstance(result.get("overview"), dict) else {}
    parts = [f'<section class="chapter"><h1>{html.escape(T("Session at a Glance"))}</h1>']
    parts.append(_table(
        [T("Course"), T("Audience"), T("Duration"), T("Level")],
        [[overview.get("course", "General"), overview.get("audience", ""),
          fmt("{minutes} minutes", minutes=overview.get("duration_minutes", "")),
          _text(overview.get("difficulty")).capitalize()]],
        "facts",
    ))
    if overview.get("lesson_purpose"):
        parts.append(f'<p class="lead">{_e(overview.get("lesson_purpose"))}</p>')

    objectives = _list(result.get("learning_objectives"))
    if objectives:
        parts.append(f"<h2>{html.escape(T('Learning Objectives'))}</h2>")
        parts.append(_ol([g._objective_reference(item) for item in objectives], "objectives"))

    prerequisites = _list(overview.get("prerequisite_knowledge"))
    if prerequisites:
        parts.append(f"<h2>{html.escape(T('Prerequisite Knowledge'))}</h2>")
        parts.append(_ul(prerequisites))

    sections = [s for s in _list(result.get("lecture_sections")) if isinstance(s, dict)]
    if sections:
        parts.append(f"<h2>{html.escape(T('Session Plan'))}</h2><ol class=\"plan\">")
        start = 0
        for number, section in enumerate(sections, start=1):
            minutes = section.get("minutes") or 0
            try:
                end = start + int(minutes)
            except (TypeError, ValueError):
                end = start
            content = section.get("content") if isinstance(section.get("content"), dict) else {}
            focus = _text((_list(content.get("key_points")) or [""])[0])
            when = fmt("{minutes} minutes", minutes=minutes) if minutes else ""
            parts.append(
                f'<li><span class="plan-time">{start}–{end} min</span>'
                f'<span class="plan-body"><strong>{html.escape(T("Part"))} {number}. '
                f'{_e(section.get("title"))}</strong> <span class="muted">· {html.escape(when)}</span>'
                + (f"<br><span class=\"muted\">{html.escape(focus)}</span>" if focus else "")
                + "</span></li>"
            )
            start = end
        parts.append("</ol>")

    sheet = _formula_sheet(result, formulas)
    if sheet:
        parts.append(f"<h2>{html.escape(T('Core Formula Sheet'))}</h2>{sheet}")
    parts.append("</section>")
    return "".join(parts)


def _formula_sheet(result: dict, formulas: _Formulas) -> str:
    overview = result.get("overview") if isinstance(result.get("overview"), dict) else {}
    rows = []
    for number, section in enumerate(
        [s for s in _list(result.get("lecture_sections")) if isinstance(s, dict)], start=1
    ):
        content = section.get("content") if isinstance(section.get("content"), dict) else {}
        for index, formula in enumerate(_list(content.get("formulas")), start=1):
            if isinstance(formula, dict) and str(formula.get("latex") or "").strip():
                rows.append(
                    f'<tr><td class="sheet-no">({number}.{index})</td>'
                    f'<td class="sheet-formula">{formulas.image(formula.get("latex"))}</td>'
                    f"<td>{_e(formula.get('meaning'))}</td></tr>"
                )
    for item in _list(overview.get("core_formulas")):
        if _text(item):
            rows.append(f'<tr><td class="sheet-no"></td><td colspan="2">{_e(item)}</td></tr>')
    return f'<table class="sheet"><tbody>{"".join(rows)}</tbody></table>' if rows else ""


def _figure(content: dict) -> str:
    figure = content.get("_figure")
    if not figure:
        return ""
    number = content.get("_figure_number") or 1
    g = _g()
    width_pct = min(100.0, 100.0 * figure.width / 2000)
    credit = ""
    if figure.credit:
        credit = f'<div class="figure-credit">{html.escape(figure.credit)}</div>'
    return (
        f'<figure class="figure"><img src="{_file_uri(figure.png)}" '
        f'alt="{html.escape(figure.alt_text or figure.caption or "")}" style="width:{width_pct:.0f}%">'
        f"<figcaption>{html.escape(g._figure_caption_text(figure, number))}{credit}</figcaption></figure>"
    )


def _section(section: dict, number: int, formulas: _Formulas) -> str:
    content = section.get("content") if isinstance(section.get("content"), dict) else {}
    minutes = section.get("minutes")
    kicker = f"{T('Part')} {number}" + (" · " + fmt("{minutes} minutes", minutes=minutes) if minutes else "")
    objectives = ", ".join(_text(item) for item in _list(section.get("learning_objective_ids")) if _text(item))
    parts = [
        '<section class="part">',
        f'<div class="part-kicker">{html.escape(kicker)}'
        + (f'<span class="part-covers">{html.escape(T("Covers"))} {html.escape(objectives)}</span>' if objectives else "")
        + "</div>",
        f'<h1 class="part-title">{_e(section.get("title"), T("Lecture Section"))}</h1>',
    ]
    paragraphs = _paragraphs(content.get("explanation"))
    figure = _figure(content)
    if paragraphs:
        parts.append(f'<p class="first">{html.escape(paragraphs[0])}</p>')
        parts.append(figure)
        parts.extend(f"<p>{html.escape(paragraph)}</p>" for paragraph in paragraphs[1:])
    else:
        parts.append(figure)

    parts.append(formulas.block(content.get("formulas"), number))

    key_points = _list(content.get("key_points"))
    if key_points:
        parts.append(_box("key", T("Key Points"), _ul(key_points)))

    for key in ("worked_example", "worked_examples"):
        for index, example in enumerate(_list(content.get(key)), start=1):
            if isinstance(example, dict):
                steps = _steps(example.get("solution"))
                solution = _ol(steps, "steps") if len(steps) > 1 else _prose(example.get("solution"))
                body = (
                    f'<p class="problem">{_e(example.get("problem"))}</p>'
                    f'<div class="sub-label">{html.escape(T("Solution"))}</div>{solution}'
                )
                label = T("Worked example") + (f" {index}" if len(_list(content.get(key))) > 1 else "")
                parts.append(_box("example", label, body))
            elif _text(example):
                parts.append(_box("example", T("Worked example"), _prose(example)))

    parts.append(_box("activity", T("Classroom activity"), _prose(content.get("classroom_activity"))))
    parts.append(_box("check", T("Concept check"), _prose(content.get("concept_check"))))
    for label, key in ((T("Mini discussion"), "mini_discussion"), (T("Closing prompt"), "closing_prompt"),
                       (T("Expected answer"), "expected_answer")):
        parts.append(_box("check", label, _prose(content.get(key))))
    board = _list(content.get("board_work"))
    if board:
        parts.append(_box("plain", T("Board / Slide Work"), _ul(board)))
    errors = _list(content.get("common_errors"))
    if errors:
        parts.append(_box("watch", T("Common Errors to Address"), _ul(errors)))
    if _text(content.get("teaching_tip")):
        parts.append(
            f'<aside class="tip"><span class="tip-label">{html.escape(T("Teaching tip"))}</span>'
            f"{_e(content.get('teaching_tip'))}</aside>"
        )
    refs = [_text(item) for item in _list(content.get("source_refs")) if _text(item)]
    if refs:
        parts.append(f'<p class="refs">{html.escape(T("Source references: "))}{html.escape("; ".join(refs))}</p>')
    parts.append("</section>")
    return "".join(part for part in parts if part)


def _assessment(result: dict) -> str:
    g = _g()
    mcqs = _list(result.get("mcqs"))
    assignments = _list(result.get("assignments"))
    numerical = _list(result.get("numerical_problems"))
    bloom = _list(result.get("bloom_mapping"))
    discussion = _list(result.get("discussion_questions"))
    viva = _list(result.get("viva_questions"))
    if not any((mcqs, assignments, numerical, bloom, discussion, viva)):
        return ""
    parts = [f'<section class="chapter"><h1>{html.escape(T("Assessment and Engagement Toolkit"))}</h1>']
    if mcqs:
        parts.append(f"<h2>{html.escape(T('Multiple-Choice Questions'))}</h2>")
        for index, item in enumerate(mcqs, start=1):
            if not isinstance(item, dict):
                parts.append(f"<p>{index}. {_e(item)}</p>")
                continue
            options = "".join(
                f'<li><span class="opt">{chr(65 + i)}.</span> {html.escape(g._mcq_option_text(option))}</li>'
                for i, option in enumerate(_list(item.get("options")))
            )
            key = g._mcq_answer_key(item).split("\n")
            answer = (
                f'<div class="answer"><span class="answer-label">{html.escape(T("Answer key and rationale"))}</span>'
                + "<br>".join(html.escape(line) for line in key if line)
                + "</div>"
            )
            parts.append(
                f'<div class="mcq"><p class="question"><span class="qno">{index}.</span> '
                f'{_e(item.get("question"))}</p><ol class="options">{options}</ol>{answer}</div>'
            )
    if numerical:
        parts.append(f"<h2>{html.escape(T('Numerical Problems'))}</h2>")
        for index, item in enumerate(numerical, start=1):
            if not isinstance(item, dict):
                parts.append(f"<p>{index}. {_e(item)}</p>")
                continue
            given = _list(item.get("given"))
            body = f'<p class="problem">{_e(item.get("problem"))}</p>'
            if given:
                body += f'<div class="sub-label">{html.escape(T("Given"))}</div>{_ul(given)}'
            steps = _steps(item.get("solution_steps") or item.get("solution"))
            if steps:
                body += f'<div class="sub-label">{html.escape(T("Solution steps"))}</div>{_ol(steps, "steps")}'
            if _text(item.get("final_answer")):
                body += (f'<p class="final"><strong>{html.escape(T("Final answer"))}:</strong> '
                         f"{_e(item.get('final_answer'))}</p>")
            parts.append(_box("example", f"{T('Problem')} {index}", body))
    if assignments:
        parts.append(f"<h2>{html.escape(T('Assignments'))}</h2>")
        for item in assignments:
            if not isinstance(item, dict):
                parts.append(_ul([item]))
                continue
            parts.append(f"<h3>{_e(item.get('title'), T('Assignment'))}</h3>{_prose(item.get('prompt'))}")
            deliverables = _list(item.get("deliverables"))
            if deliverables:
                parts.append(f'<div class="sub-label">{html.escape(T("Deliverables"))}</div>{_ul(deliverables)}')
            rubric = [
                [c.get("criterion"), f"{c.get('weight_percent', '')}%", c.get("description")]
                if isinstance(c, dict) else [c, "", ""]
                for c in _list(item.get("rubric"))
            ]
            parts.append(_table([T("Criterion"), T("Weight"), T("Performance description")], rubric, "rubric"))
    if bloom:
        rows = [[i.get("objective"), i.get("level"), i.get("assessment")] if isinstance(i, dict) else [i, "", ""]
                for i in bloom]
        parts.append(f"<h2>{html.escape(T(BLOOM_HEADING))}</h2>")
        parts.append(_table([T("Learning Objective"), T("Bloom Level"), T("Assessment")], rows))
    if discussion:
        parts.append(f"<h2>{html.escape(T('Discussion Questions'))}</h2>{_ol(discussion)}")
    if viva:
        rows = [[i.get("question"), i.get("expected_answer"), _text(i.get("difficulty")).capitalize()]
                if isinstance(i, dict) else [i, "", ""] for i in viva]
        parts.append(f"<h2>{html.escape(T('Viva Questions and Expected Answers'))}</h2>")
        parts.append(_table([T("Question"), T("Expected Answer / Talking Points"), T("Level")], rows, "viva"))
    parts.append("</section>")
    return "".join(parts)


BLOOM_HEADING = "Bloom's Taxonomy Mapping"  # T("Bloom's Taxonomy Mapping")


def _case_study(result: dict) -> str:
    case = result.get("case_study")
    if not isinstance(case, dict) or not case:
        return ""
    return (
        f'<section class="chapter"><h1>{html.escape(T("Case Study"))}</h1>'
        f"<h2>{_e(case.get('title'), T('Applied Case'))}</h2>"
        f"{_box('plain', T('Scenario'), _prose(case.get('scenario')))}"
        + (f"<h3>{html.escape(T('Case Questions'))}</h3>{_ol(_list(case.get('questions')))}"
           if _list(case.get("questions")) else "")
        + _box("check", T("Teaching notes"), _prose(case.get("teaching_notes")))
        + "</section>"
    )


def _sources(result: dict) -> str:
    sources = _list(result.get("sources"))
    overview = result.get("overview") if isinstance(result.get("overview"), dict) else {}
    evidence = _list(overview.get("evidence_base"))
    if not sources and not evidence:
        return ""
    items = []
    for item in sources:
        if isinstance(item, dict):
            ident = _text(item.get("id"))
            title = _text(item.get("title"), T("Source"))
            year = _text(item.get("year"))
            url = _text(item.get("url"))
            link = (f'<br><a href="{html.escape(url)}">{html.escape(url)}</a>' if url.startswith("http") else
                    (f"<br>{html.escape(url)}" if url else ""))
            items.append(
                f'<li>{f"<span class=src-id>[{html.escape(ident)}]</span> " if ident else ""}'
                f"{html.escape(title)}{f' ({html.escape(year)})' if year else ''}{link}</li>"
            )
        elif _text(item):
            items.append(f"<li>{_e(item)}</li>")
    parts = [f'<section class="chapter"><h1>{html.escape(T("Sources and Further Reading"))}</h1>']
    if items:
        parts.append(f'<ol class="sources">{"".join(items)}</ol>')
    if evidence:
        parts.append(f"<h2>{html.escape(T('Evidence Base Named in the Teaching Plan'))}</h2>{_ul(evidence)}")
    parts.append("</section>")
    return "".join(parts)


def _notes(result: dict) -> str:
    g = _g()
    notes = result.get("quality_notes")
    if not isinstance(notes, dict):
        return ""
    blocks = [
        f"<h2>{html.escape(heading)}</h2>{_ul(_list(notes.get(key)))}"
        for heading, key in g._NOTE_SECTIONS if _list(notes.get(key))
    ]
    if not blocks:
        return ""
    return f'<section class="notes"><h1>{html.escape(g._notes_heading(result))}</h1>{"".join(blocks)}</section>'


# ---------------------------------------------------------------------------
# Styles
# ---------------------------------------------------------------------------


def _font_faces() -> tuple[str, str]:
    """@font-face rules for the lesson script, and the family name to add to the stacks."""
    script = languages.current_script()
    if script == "latin":
        return "", ""
    system = languages.office_font(script)  # e.g. "Nirmala UI" on Windows
    system_family = f'"{system}", ' if system else ""
    regular = languages.font_file(script, False)
    bold = languages.font_file(script, True)
    if not regular:
        return "", system_family
    faces = f'@font-face {{ font-family: "LessonScript"; src: url("{_file_uri(regular)}"); font-weight: 400; }}\n'
    if bold and bold != regular:
        faces += f'@font-face {{ font-family: "LessonScript"; src: url("{_file_uri(bold)}"); font-weight: 700; }}\n'
    return faces, '"LessonScript", ' + system_family


def _css(title: str) -> str:
    faces, script = _font_faces()
    page_prefix, _, page_suffix = fmt("Page {number}", number="\u0000").partition("\u0000")
    serif = (f'"Source Serif 4", "Source Serif Pro", Charter, "Bitstream Charter", Cambria, Georgia, '
             f'"Noto Serif", "DejaVu Serif", {script}serif')
    sans = (f'"Inter", "Segoe UI", "Noto Sans", "Helvetica Neue", Arial, "DejaVu Sans", {script}sans-serif')
    running = _css_string(T(_g().REFERENCE_LABEL))
    return f"""
{faces}
@page {{
  size: A4;
  margin: 21mm 19mm 20mm 19mm;
  @top-left {{ content: {running}; font: 600 7.2pt {sans}; letter-spacing: .06em; color: {MUTED}; }}
  @top-right {{ content: {_css_string(title[:80])}; font: 7.6pt {sans}; color: {MUTED}; }}
  @bottom-center {{ content: {_css_string(page_prefix)} counter(page) {_css_string(page_suffix)};
                    font: 8pt {sans}; color: {MUTED}; }}
}}
@page :first {{ margin: 0; @top-left {{ content: none; }} @top-right {{ content: none; }}
               @bottom-center {{ content: none; }} }}
* {{ box-sizing: border-box; }}
html {{ -webkit-print-color-adjust: exact; print-color-adjust: exact; }}
body {{ margin: 0; font-family: {serif}; font-size: 10.6pt; line-height: 1.55; color: {INK};
        hyphens: auto; -webkit-hyphens: auto; font-kerning: normal; font-variant-numeric: lining-nums proportional-nums;
        font-feature-settings: "calt" 0; }}
/* "calt" off: some sans fonts swap in case-sensitive dashes and brackets that copy out of the PDF
   as unreadable characters. */
* {{ font-feature-settings: "calt" 0; }}
h1, h2, h3, .box-label, .sub-label, .part-kicker, .cover-kicker, th, .plan-time, figcaption,
.tip-label, .answer-label, .equation-number, .cover-facts dt, .cover-sub, .cover-note, .cover-byline,
p.refs, .opt, .src-id {{ font-family: {sans}; font-feature-settings: "calt" 0; }}
h1 {{ font-size: 20pt; line-height: 1.2; font-weight: 700; margin: 0 0 10pt; color: {INK}; letter-spacing: -.01em; }}
h2 {{ font-size: 12.5pt; font-weight: 700; margin: 18pt 0 6pt; color: {INK}; break-after: avoid; }}
h3 {{ font-size: 11pt; font-weight: 700; margin: 12pt 0 4pt; break-after: avoid; }}
p {{ margin: 0 0 7pt; text-align: justify; text-justify: inter-word; orphans: 2; widows: 2; }}
.muted {{ color: {MUTED}; }}
ul, ol {{ margin: 3pt 0 8pt; padding-left: 16pt; }}
li {{ margin: 0 0 3pt; }}
a {{ color: {ACCENT}; text-decoration: none; word-break: break-all; }}
section.chapter, section.part, section.notes {{ break-before: page; }}

/* Cover */
.cover {{ height: 297mm; padding: 34mm 24mm 22mm; display: flex; flex-direction: column;
          border-left: 9mm solid {ACCENT}; break-after: page; }}
.cover-kicker {{ font-size: 8.5pt; font-weight: 700; letter-spacing: .14em; color: {ACCENT}; text-transform: uppercase; }}
.cover-title {{ font-family: {serif}; font-size: 34pt; line-height: 1.08; font-weight: 700; margin: 14mm 0 5mm; letter-spacing: -.015em; }}
.cover-sub {{ font-family: {sans}; font-size: 10pt; color: {MUTED}; padding-bottom: 7mm; border-bottom: 1px solid {RULE}; }}
.cover-purpose {{ font-size: 14pt; line-height: 1.45; font-style: italic; margin: 9mm 0 0; text-align: left; max-width: 140mm; }}
.cover-facts {{ display: grid; grid-template-columns: repeat(4, auto); justify-content: start; gap: 0 12mm; margin: 12mm 0 0; }}
.cover-facts dt {{ font-size: 7.5pt; letter-spacing: .1em; text-transform: uppercase; color: {MUTED}; }}
.cover-facts dd {{ margin: 1mm 0 0; font-size: 11pt; }}
.cover-foot {{ margin-top: auto; }}
.cover-note {{ font-family: {sans}; font-size: 8.8pt; line-height: 1.5; text-align: left; color: {INK};
               background: {ACCENT_TINT}; padding: 4mm 5mm; border-radius: 2mm; max-width: 150mm; }}
.cover-byline {{ font-family: {sans}; font-size: 8.5pt; color: {MUTED}; margin-top: 5mm; }}

/* Overview */
p.lead {{ font-size: 12pt; font-style: italic; text-align: left; margin: 10pt 0 4pt; }}
ol.objectives li {{ margin-bottom: 4pt; }}
ol.plan {{ list-style: none; padding: 0; margin: 4pt 0 8pt; border-left: 2px solid {ACCENT}; }}
ol.plan li {{ display: flex; gap: 10pt; padding: 4pt 0 6pt 10pt; position: relative; break-inside: avoid; }}
ol.plan li::before {{ content: ""; position: absolute; left: -5px; top: 8pt; width: 8px; height: 8px;
                      border-radius: 50%; background: #fff; border: 2px solid {ACCENT}; }}
.plan-time {{ flex: 0 0 52pt; font-size: 8.5pt; color: {ACCENT}; font-weight: 700; padding-top: 1.5pt; }}

/* Tables */
table {{ border-collapse: collapse; width: 100%; margin: 6pt 0 10pt; font-size: 9.4pt; line-height: 1.4; }}
table.grid th {{ text-align: left; font-size: 8pt; letter-spacing: .04em; text-transform: uppercase; color: {MUTED};
                border-bottom: 1.4px solid {INK}; padding: 4pt 6pt; font-weight: 700; }}
table.grid td {{ border-bottom: 1px solid {RULE}; padding: 5pt 6pt; vertical-align: top; }}
table.grid tr {{ break-inside: avoid; }}
table.facts td {{ font-size: 10pt; }}
table.rubric td:nth-child(2) {{ white-space: nowrap; text-align: right; }}
table.sheet td {{ padding: 5pt 6pt; border-bottom: 1px solid {RULE}; vertical-align: middle; }}
table.sheet tr {{ break-inside: avoid; }}
.sheet-no {{ width: 34pt; font-family: {sans}; font-size: 8.5pt; color: {MUTED}; }}
.sheet-formula {{ width: 45%; }}

/* Parts */
.part-kicker {{ font-size: 8.5pt; font-weight: 700; letter-spacing: .12em; text-transform: uppercase; color: {ACCENT};
                border-top: 3px solid {ACCENT}; padding-top: 4pt; display: flex; justify-content: space-between; }}
.part-covers {{ color: {MUTED}; font-weight: 600; letter-spacing: .06em; }}
h1.part-title {{ font-family: {serif}; font-size: 23pt; margin: 6pt 0 12pt; }}
figure.figure {{ margin: 10pt 0 12pt; text-align: center; break-inside: avoid; }}
figure.figure img {{ max-width: 100%; max-height: 165mm; object-fit: contain; }}
figcaption {{ font-size: 8.6pt; color: {MUTED}; margin-top: 4pt; text-align: center; line-height: 1.4; }}
.figure-credit {{ font-size: 7pt; margin-top: 2pt; }}
.equation {{ display: grid; grid-template-columns: 1fr auto; align-items: center; margin: 8pt 0 10pt;
             break-inside: avoid; }}
.equation-body {{ text-align: center; }}
.equation-number {{ font-size: 9pt; color: {MUTED}; }}
.equation-meaning {{ grid-column: 1 / -1; font-size: 9pt; color: {MUTED}; text-align: center; margin-top: 2pt; }}
.formula-img {{ vertical-align: middle; }}
.formula-text {{ font-family: "Cambria Math", "STIX Two Math", {serif}; }}

/* Boxes */
.box {{ margin: 10pt 0 12pt; padding: 8pt 11pt 4pt; border-radius: 3pt; break-inside: avoid; background: #F6F8FA; }}
.box p {{ text-align: left; }}
.box-label {{ font-size: 7.8pt; font-weight: 700; letter-spacing: .1em; text-transform: uppercase; margin-bottom: 4pt; }}
.box.key {{ background: {ACCENT_TINT}; }}
.box.key .box-label {{ color: {ACCENT}; }}
.box.example {{ background: #fff; border: 1px solid {RULE}; border-left: 3px solid {HUES[2].deep}; }}
.box.example .box-label {{ color: {HUES[2].deep}; }}
.box.activity {{ background: {BLUE_TINT}; }}
.box.check {{ background: #F4F1F7; }}
.box.watch {{ background: {WARM_TINT}; }}
.box.watch .box-label {{ color: {WARM}; }}
.sub-label {{ font-size: 7.6pt; font-weight: 700; letter-spacing: .08em; text-transform: uppercase; color: {MUTED}; margin: 6pt 0 2pt; }}
ol.steps {{ padding-left: 18pt; }}
ol.steps li {{ margin-bottom: 4pt; }}
.problem {{ font-weight: 600; }}
.tip {{ margin: 10pt 0 12pt; padding: 2pt 0 2pt 10pt; border-left: 2px solid {WARM}; font-style: italic; font-size: 10pt;
        break-inside: avoid; }}
.tip-label {{ font-style: normal; font-size: 7.6pt; font-weight: 700; letter-spacing: .1em; text-transform: uppercase;
              color: {WARM}; display: block; margin-bottom: 1pt; }}
p.refs {{ font-family: {sans}; font-size: 7.8pt; color: {MUTED}; text-align: left; }}

/* Assessment */
.mcq {{ margin: 0 0 12pt; break-inside: avoid; }}
.question {{ font-weight: 600; margin-bottom: 3pt; text-align: left; }}
.qno {{ color: {ACCENT}; margin-right: 2pt; }}
ol.options {{ list-style: none; padding-left: 14pt; margin: 0 0 4pt; columns: 2; column-gap: 14pt; }}
ol.options li {{ break-inside: avoid; }}
.opt {{ font-family: {sans}; font-weight: 700; color: {MUTED}; margin-right: 2pt; }}
.answer {{ font-size: 9pt; padding: 4pt 8pt; margin-left: 14pt; border-left: 2px solid {HUES[5].deep}; background: {HUES[5].tint}; }}
.answer-label {{ display: block; font-family: {sans}; font-size: 7.4pt; font-weight: 700; letter-spacing: .08em;
                 text-transform: uppercase; color: {HUES[5].deep}; }}
p.final {{ text-align: left; }}
ol.sources li {{ margin-bottom: 6pt; font-size: 9.5pt; }}
.src-id {{ font-family: {sans}; font-weight: 700; color: {MUTED}; }}
"""


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def build_guide_html(result: dict, work_dir: Path, *, author: str = "") -> Path:
    """Write the guide page and its formula pictures into `work_dir`; return the HTML path."""
    work_dir.mkdir(parents=True, exist_ok=True)
    formulas = _Formulas(work_dir)
    title = _text(result.get("title"), T("Untitled"))
    sections = [s for s in _list(result.get("lecture_sections")) if isinstance(s, dict)]
    body = [
        _cover(result, author),
        _overview(result, formulas),
        *(_section(section, number, formulas) for number, section in enumerate(sections, start=1)),
        _assessment(result),
        _case_study(result),
        _sources(result),
        _notes(result),
    ]
    language = languages.current_language() or "en"
    lang_attr = html.escape(language if len(language) <= 12 else "en")
    page = f"""<!DOCTYPE html>
<html lang="{lang_attr}">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src file: data:; font-src file: data:; style-src 'unsafe-inline'">
<title>{html.escape(title)}</title>
<style>{_css(title)}</style>
</head>
<body>
{"".join(body)}
</body>
</html>"""
    path = work_dir / "guide.html"
    path.write_text(page, encoding="utf-8")
    return path


def create_guide_pdf(result: dict, path: Path, *, author: str = "") -> Path:
    """Print the guide with the browser. Raises BrowserPdfError when that is not possible."""
    from app.artifacts.browser_pdf import html_to_pdf, set_pdf_properties

    title = _text(result.get("title"), T("Untitled"))
    with tempfile.TemporaryDirectory(prefix="guide-") as folder:
        page = build_guide_html(result, Path(folder), author=author)
        html_to_pdf(page, path)
    set_pdf_properties(path, title=title, author=author, subject=_g()._document_subject(result))
    return path
