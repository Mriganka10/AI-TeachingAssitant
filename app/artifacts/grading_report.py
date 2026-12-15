"""Files for a graded batch: a CSV marks sheet and a Word file with one feedback page per student.

The marks sheet opens in Excel or Google Sheets (UTF-8 with a byte-order mark so names in any
script show correctly). The Word file is for the teacher to check, edit and print.
"""

from __future__ import annotations

import csv
import re
from pathlib import Path

from docx import Document
from docx.enum.text import WD_BREAK
from docx.shared import Pt, RGBColor

from app.artifacts.generator import INK, MUTED, NAVY, _set_docx_font
from app.core import languages


def create_grading_files(result: dict, output_dir: Path) -> list[Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    stem = _stem(result.get("title") or "grading")
    sample = " ".join(item.get("feedback", "") for item in result.get("grades", [])[:5])
    with languages.using_language(result.get("language"), sample):
        return [_csv(result, output_dir / f"{stem}-marks.csv"), _docx(result, output_dir / f"{stem}-feedback.docx")]


def _csv(result: dict, path: Path) -> Path:
    grades = result.get("grades") or []
    criteria = []
    for item in grades:
        for criterion in item.get("criteria") or []:
            if criterion["criterion"] not in criteria:
                criteria.append(criterion["criterion"])
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            ["Student", "Marks", "Out of", "Percent", *criteria, "Needs review", "Reason", "Feedback", "Answer file"]
        )
        for item in grades:
            by_name = {c["criterion"]: c["marks"] for c in item.get("criteria") or []}
            writer.writerow(
                [
                    item.get("student", ""),
                    _number(item.get("marks")),
                    item.get("max_marks", ""),
                    item.get("percent", ""),
                    *[_number(by_name.get(name, "")) for name in criteria],
                    "Yes" if item.get("needs_review") else "No",
                    item.get("review_reason", ""),
                    item.get("feedback", ""),
                    item.get("source", ""),
                ]
            )
    return path


def _docx(result: dict, path: Path) -> Path:
    document = Document()
    for section in document.sections:
        section.left_margin = section.right_margin = Pt(54)
    summary = result.get("summary") or {}
    _para(document, result.get("title") or "Graded answers", size=20, bold=True, color=NAVY)
    if result.get("question"):
        _para(document, result["question"], size=11, color=INK)
    elif result.get("paper"):
        for item in result["paper"]:
            _para(document, f"Q{item['number']} ({item['marks']} marks): {item['question'][:300]}", size=10, color=INK)
    _para(
        document,
        "  ·  ".join(
            part
            for part in (
                f"{summary.get('graded', 0)} of {summary.get('students', 0)} answers marked",
                f"average {_number(summary.get('average'))} / {summary.get('max_marks')}"
                if summary.get("average") is not None
                else "",
                f"{summary.get('needs_review', 0)} to check" if summary.get("needs_review") else "",
            )
            if part
        ),
        size=10,
        color=MUTED,
    )
    _para(
        document,
        "Marks are suggested by AI. Check them, especially answers marked 'check', before sharing.",
        size=9,
        color=MUTED,
    )

    grades = result.get("grades") or []
    table = document.add_table(rows=1, cols=4)
    table.style = "Light Grid Accent 1"
    for cell, label in zip(table.rows[0].cells, ("Student", "Marks", "%", "Check?"), strict=True):
        _cell(cell, label, bold=True)
    for item in grades:
        row = table.add_row().cells
        _cell(row[0], item.get("student", ""))
        _cell(row[1], f"{_number(item.get('marks'))} / {item.get('max_marks')}")
        _cell(row[2], str(item.get("percent", "")))
        _cell(row[3], "Check" if item.get("needs_review") else "")

    _class_report(document, result.get("class_report") or {})

    for item in grades:
        document.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
        _para(document, item.get("student", "Student"), size=16, bold=True, color=NAVY)
        _para(
            document,
            f"{_number(item.get('marks'))} / {item.get('max_marks')} marks ({item.get('percent', 0)}%)",
            size=12,
            bold=True,
            color=INK,
        )
        if item.get("needs_review"):
            _para(document, f"Teacher to check: {item.get('review_reason') or 'low confidence'}", size=10, color="B54708")
        if item.get("feedback"):
            _para(document, item["feedback"], size=11, color=INK)
        for heading, values in (("Strengths", item.get("strengths")), ("To improve", item.get("improvements"))):
            if values:
                _para(document, heading, size=11, bold=True, color=NAVY)
                for value in values:
                    _para(document, f"•  {value}", size=10.5, color=INK)
        if len(item.get("questions") or []) > 1:
            _para(document, "Marks by question", size=11, bold=True, color=NAVY)
            for question in item["questions"]:
                line = f"Q{question['number']}: {_number(question['marks'])} / {_number(question['max_marks'])}"
                if not question.get("attempted"):
                    line += " — not attempted"
                elif question.get("comment"):
                    line += f" — {question['comment']}"
                _para(document, line, size=10, color=INK)
                for criterion in question.get("criteria") or []:
                    _para(document, f"      {criterion['criterion']}: {_number(criterion['marks'])} / "
                                    f"{_number(criterion['max_marks'])}", size=9, color=MUTED)
        elif item.get("criteria"):
            _para(document, "Marks by criterion", size=11, bold=True, color=NAVY)
            for criterion in item["criteria"]:
                line = f"{criterion['criterion']}: {_number(criterion['marks'])} / {_number(criterion['max_marks'])}"
                if criterion.get("comment"):
                    line += f" — {criterion['comment']}"
                _para(document, line, size=10, color=INK)
        if item.get("transcription"):
            _para(document, "Answer as read by AI", size=11, bold=True, color=NAVY)
            _para(document, item["transcription"][:4000], size=9.5, color=MUTED)
    document.save(path)
    return path


def _class_report(document, report: dict) -> None:
    """How the class did: bands, each question's average, and what to re-teach."""
    if not report:
        return
    document.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
    _para(document, "How the class did", size=16, bold=True, color=NAVY)
    if report.get("headline"):
        _para(document, report["headline"], size=11, color=INK)
    bands = [f"{band['label']}: {band['students']}" for band in report.get("bands") or []]
    if bands:
        _para(document, "  ·  ".join(bands), size=10, color=MUTED)
    questions = [q for q in report.get("questions") or [] if q.get("average") is not None]
    if len(questions) > 1:
        table = document.add_table(rows=1, cols=4)
        table.style = "Light Grid Accent 1"
        for cell, label in zip(table.rows[0].cells, ("Question", "Average", "%", "Weakest part"), strict=True):
            _cell(cell, label, bold=True)
        for question in questions:
            row = table.add_row().cells
            weakest = (question.get("weakest_parts") or [{}])[0]
            _cell(row[0], f"Q{question['number']}")
            _cell(row[1], f"{_number(question['average'])} / {question['max_marks']}")
            _cell(row[2], str(question.get("percent", "")))
            _cell(row[3], f"{weakest.get('criterion', '')} ({weakest.get('percent', '')}%)" if weakest else "")
    if report.get("common_mistakes"):
        _para(document, "Common mistakes", size=12, bold=True, color=NAVY)
        for item in report["common_mistakes"]:
            where = f"Q{item['question']}: " if item.get("question") else ""
            _para(document, f"•  {where}{item['mistake']} (about {item['students']} students)", size=10.5, color=INK)
            if item.get("reteach_tip"):
                _para(document, f"     Re-teach: {item['reteach_tip']}", size=10, color=MUTED)
    for heading, key in (("What went well", "strengths"), ("Next lesson", "next_lesson")):
        if report.get(key):
            _para(document, heading, size=12, bold=True, color=NAVY)
            for value in report[key]:
                _para(document, f"•  {value}", size=10.5, color=INK)


def _para(document, text: str, *, size: float, color: str, bold: bool = False):
    paragraph = document.add_paragraph()
    paragraph.paragraph_format.space_after = Pt(4)
    run = paragraph.add_run(str(text))
    _set_docx_font(run, size=size, color=color, bold=bold)
    run.font.color.rgb = RGBColor.from_string(color)
    return paragraph


def _cell(cell, text: str, *, bold: bool = False) -> None:
    cell.text = ""
    run = cell.paragraphs[0].add_run(str(text))
    _set_docx_font(run, size=10, bold=bold)


def _number(value) -> str:
    if value is None or value == "":
        return ""
    number = float(value)
    return str(int(number)) if number.is_integer() else f"{number:.1f}"


def _stem(value: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9]+", "-", value).strip("-").lower()
    return stem[:60] or "grading"
