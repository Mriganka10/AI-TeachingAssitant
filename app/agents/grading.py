"""AI grading of students' written answers: typed text, photos of handwritten work, PDFs.

How a batch is graded:
1. One marking scheme is fixed for the whole batch. The teacher's rubric is used as written; if
   there is none, the AI drafts one from the question and the model answer. Every student is
   then marked against the same scheme, so marks are consistent across the class.
2. Each answer is marked on its own (several at a time). Handwriting is read from the photos,
   and the reading is kept so the teacher can check it.
3. Marks are clamped to the allowed range and rounded to half marks. Answers the AI could not
   read, or was unsure about, are flagged for the teacher to check.

The AI suggests marks; the teacher decides. Nothing reaches students until the teacher releases.
"""

from __future__ import annotations

import logging
import math
import re
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any

from app.agents.structured import (
    BOOLEAN,
    NUMBER,
    STRING,
    array_of,
    is_mock,
    strict_object,
    structured_call,
)
from app.core.config import settings
from app.core.languages import normalize_language

logger = logging.getLogger(__name__)

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
TEXT_SUFFIXES = {".txt", ".md", ".docx", ".pdf"}
ANSWER_SUFFIXES = IMAGE_SUFFIXES | TEXT_SUFFIXES
IMAGE_SIDE = 1600


@dataclass
class AnswerSheet:
    """One student's answer, ready for the model."""

    key: str  # submission id or uploaded document id
    student: str
    text: str = ""
    images: list[bytes] = field(default_factory=list)
    source: str = ""  # file names, for the report


CRITERION_SCHEMA = strict_object({"criterion": STRING, "max_marks": NUMBER, "what_earns_marks": STRING})
SCHEME_SCHEMA = strict_object({"criteria": array_of(CRITERION_SCHEMA), "notes": STRING})

GRADE_SCHEMA = strict_object(
    {
        "readable": BOOLEAN,
        "transcription": STRING,
        "criteria": array_of(
            strict_object({"criterion": STRING, "marks": NUMBER, "max_marks": NUMBER, "comment": STRING})
        ),
        "marks_awarded": NUMBER,
        "feedback": STRING,
        "strengths": array_of(STRING),
        "improvements": array_of(STRING),
        "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
        "needs_review": BOOLEAN,
        "review_reason": STRING,
    }
)

SCHEME_SYSTEM = """You are an experienced examiner. Write a marking scheme for one written question.

- Split the total marks into 2 to 6 criteria that an examiner can apply consistently.
- The criteria's max_marks must add up exactly to the total marks.
- what_earns_marks says concretely what earns full, partial and no marks for that criterion.
- Base it on the question and, when given, the teacher's model answer.
- Write in the requested language."""

GRADE_SYSTEM = """You are a fair, careful examiner marking one student's answer against a fixed
marking scheme. The teacher will review your marks before students see them.

Reading the answer:
- The answer may be typed text, photos of handwritten pages, or both. Read handwriting carefully,
  including equations, diagrams and crossed-out work (ignore crossed-out parts).
- transcription: the student's answer as you read it, in plain text. Write maths in plain text
  (x^2, sqrt(), fractions as a/b). Do not correct the student's mistakes in the transcription.
- If the pages are blank, unreadable or clearly answer a different question, set readable to
  false, give 0 marks and explain in review_reason.

Marking:
- Mark each criterion in the scheme exactly once, never above its max_marks. marks_awarded is
  the sum of the criteria marks.
- Award marks for correct ideas expressed in the student's own words or in another valid method.
  Do not require the model answer's wording. Give partial credit where the scheme allows it.
- Do not reward length, neatness or confident tone by themselves. Do not penalise spelling or
  grammar unless the scheme says so.
- Be consistent: the same quality of answer gets the same marks for every student.

Feedback (written to the student, in the requested language, kind and specific):
- feedback: 2 to 4 sentences: what they did well and the single most important thing to fix.
- strengths and improvements: 1 to 3 short points each, pointing at their actual answer.
- confidence: low when handwriting was hard to read or the answer is borderline.
- needs_review: true when confidence is low, the answer is unusual, or a human should check;
  say why in review_reason. Otherwise review_reason is an empty string."""


class GradingError(RuntimeError):
    pass


def marking_scheme(
    *, question: str, model_answer: str, rubric: str, max_marks: int, language: str
) -> tuple[dict, str]:
    """The teacher's rubric as written, or one drafted from the question and model answer."""
    language = normalize_language(language)
    if rubric.strip():
        return {"criteria": [], "teacher_rubric": rubric.strip(), "notes": ""}, "teacher"
    if is_mock():
        half = max_marks / 2
        return {
            "criteria": [
                {"criterion": "Correct ideas", "max_marks": half, "what_earns_marks": "Accurate key ideas."},
                {"criterion": "Explanation", "max_marks": max_marks - half, "what_earns_marks": "Clear reasoning."},
            ],
            "teacher_rubric": "",
            "notes": "",
        }, "mock"
    answer, model = structured_call(
        name="marking_scheme",
        schema=SCHEME_SCHEMA,
        instructions=SCHEME_SYSTEM,
        task={
            "question": question,
            "model_answer": model_answer,
            "total_marks": max_marks,
            "language": language,
        },
        max_output_tokens=4_000,
    )
    criteria = [
        {
            "criterion": str(item.get("criterion", "")).strip()[:200],
            "max_marks": _half(item.get("max_marks")),
            "what_earns_marks": str(item.get("what_earns_marks", "")).strip()[:1200],
        }
        for item in answer.get("criteria") or []
        if str(item.get("criterion", "")).strip()
    ]
    total = sum(item["max_marks"] for item in criteria)
    if not criteria or abs(total - max_marks) > 0.01:
        # Rescale so the parts add up to the total; fall back to one criterion if empty.
        if not criteria:
            criteria = [{"criterion": "Overall answer", "max_marks": max_marks, "what_earns_marks": ""}]
        else:
            scale = max_marks / total if total else 0
            for item in criteria:
                item["max_marks"] = _half(item["max_marks"] * scale)
            criteria[-1]["max_marks"] = _half(max_marks - sum(i["max_marks"] for i in criteria[:-1]))
    return {"criteria": criteria, "teacher_rubric": "", "notes": str(answer.get("notes", ""))[:1000]}, model


def grade_answers(
    sheets: list[AnswerSheet],
    *,
    question: str,
    model_answer: str,
    scheme: dict,
    max_marks: int,
    language: str,
) -> list[dict]:
    """Grade every sheet; one failure is recorded on that student and does not stop the rest."""
    language = normalize_language(language)

    def grade(sheet: AnswerSheet) -> dict:
        try:
            result = grade_one(
                sheet,
                question=question,
                model_answer=model_answer,
                scheme=scheme,
                max_marks=max_marks,
                language=language,
            )
        except Exception as exc:  # noqa: BLE001 - one student's failure must not lose the batch
            logger.warning("Grading failed for %s: %s", sheet.student, exc)
            result = _failed_grade(str(exc), max_marks)
        return {"key": sheet.key, "student": sheet.student, "source": sheet.source, **result}

    workers = max(1, min(settings.grading_workers, len(sheets) or 1))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(copy_context().run, grade, sheet) for sheet in sheets]
        return [future.result() for future in futures]


def grade_one(
    sheet: AnswerSheet,
    *,
    question: str,
    model_answer: str,
    scheme: dict,
    max_marks: int,
    language: str,
) -> dict:
    if not sheet.text.strip() and not sheet.images:
        return {
            **_failed_grade("No answer was submitted.", max_marks),
            "readable": False,
            "error": "",
        }
    if is_mock():
        answer = _mock_grade(sheet, scheme, max_marks)
    else:
        answer, _ = structured_call(
            name="graded_answer",
            schema=GRADE_SCHEMA,
            instructions=GRADE_SYSTEM,
            task={
                "question": question,
                "model_answer": model_answer,
                "marking_scheme": scheme,
                "total_marks": max_marks,
                "language_for_feedback": language,
                "typed_answer": sheet.text[: settings.grading_max_answer_chars],
                "answer_pages_attached": len(sheet.images),
            },
            images=sheet.images[: settings.grading_max_pages],
            model=settings.grading_model or None,
            max_output_tokens=8_000 if language == "English" else 14_000,
        )
    return clean_grade(answer, max_marks)


def clean_grade(answer: dict, max_marks: int) -> dict:
    criteria = []
    for item in answer.get("criteria") or []:
        limit = max(0.0, _half(item.get("max_marks")))
        criteria.append(
            {
                "criterion": str(item.get("criterion", "")).strip()[:200],
                "marks": min(limit, max(0.0, _half(item.get("marks")))),
                "max_marks": limit,
                "comment": str(item.get("comment", "")).strip()[:600],
            }
        )
    marks = sum(item["marks"] for item in criteria) if criteria else _half(answer.get("marks_awarded"))
    marks = min(float(max_marks), max(0.0, _half(marks)))
    readable = bool(answer.get("readable", True))
    confidence = answer.get("confidence") if answer.get("confidence") in {"high", "medium", "low"} else "medium"
    needs_review = bool(answer.get("needs_review")) or confidence == "low" or not readable
    return {
        "readable": readable,
        "transcription": str(answer.get("transcription", "")).strip()[:8000],
        "criteria": criteria,
        "marks": marks,
        "max_marks": max_marks,
        "percent": round(100 * marks / max_marks) if max_marks else 0,
        "feedback": str(answer.get("feedback", "")).strip()[:2000],
        "strengths": [str(item).strip()[:300] for item in answer.get("strengths") or []][:3],
        "improvements": [str(item).strip()[:300] for item in answer.get("improvements") or []][:3],
        "confidence": confidence,
        "needs_review": needs_review,
        "review_reason": str(answer.get("review_reason", "")).strip()[:600]
        or ("The answer could not be read." if not readable else ""),
        "error": "",
    }


def summarize(grades: list[dict], max_marks: int) -> dict:
    marked = [item for item in grades if not item.get("error")]
    marks = [item["marks"] for item in marked]
    return {
        "students": len(grades),
        "graded": len(marked),
        "failed": len(grades) - len(marked),
        "needs_review": sum(1 for item in grades if item.get("needs_review")),
        "average": round(sum(marks) / len(marks), 1) if marks else None,
        "highest": max(marks) if marks else None,
        "lowest": min(marks) if marks else None,
        "max_marks": max_marks,
    }


# ---------------------------------------------------------------------------
# Reading answer files
# ---------------------------------------------------------------------------


def sheet_from_files(key: str, student: str, files: list[Path], *, text: str = "") -> AnswerSheet:
    """Build one answer from typed text plus any pictures, PDFs or Word files."""
    from app.core.documents import extract_text

    parts = [text.strip()] if text.strip() else []
    images: list[bytes] = []
    for path in files:
        suffix = path.suffix.lower()
        if suffix in IMAGE_SUFFIXES:
            images.append(answer_image(path.read_bytes()))
        elif suffix == ".pdf":
            page_images, page_text = _pdf_pages(path)
            images.extend(page_images)
            if page_text.strip() and not page_images:
                parts.append(page_text)
        elif suffix in {".docx", ".txt", ".md"}:
            parts.append(extract_text(path))
    return AnswerSheet(
        key=key,
        student=student,
        text="\n\n".join(part for part in parts if part).strip(),
        images=images[: settings.grading_max_pages],
        source=", ".join(path.name for path in files),
    )


def answer_image(content: bytes) -> bytes:
    """Upright, flattened JPEG no larger than IMAGE_SIDE, so photos from phones read well."""
    from PIL import Image, ImageOps

    with Image.open(BytesIO(content)) as image:
        image = ImageOps.exif_transpose(image)
        if image.mode != "RGB":
            background = Image.new("RGB", image.size, "white")
            rgba = image.convert("RGBA")
            background.paste(rgba, mask=rgba.split()[-1])
            image = background
        image.thumbnail((IMAGE_SIDE, IMAGE_SIDE))
        buffer = BytesIO()
        image.save(buffer, format="JPEG", quality=88)
        return buffer.getvalue()


def _pdf_pages(path: Path) -> tuple[list[bytes], str]:
    """Scanned answer sheets are pictures; render each page. Typed PDFs keep their text too."""
    import fitz  # PyMuPDF

    images: list[bytes] = []
    texts: list[str] = []
    with fitz.open(path) as document:
        for page in list(document)[: settings.grading_max_pages]:
            texts.append(page.get_text())
            pixmap = page.get_pixmap(dpi=150)
            images.append(answer_image(pixmap.tobytes("png")))
    text = "\n".join(texts)
    # A typed PDF has plenty of text: send the text, not page pictures.
    if len(text.strip()) > 400:
        return [], text
    return images, text


def student_name_from_file(filename: str) -> str:
    stem = Path(filename).stem
    name = re.sub(r"[_\-.]+", " ", stem).strip()
    name = re.sub(r"\s+(page|pg|p)\s*\d+$", "", name, flags=re.IGNORECASE)
    return name[:120] or "Student"


def _half(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if math.isnan(number) or math.isinf(number):
        return 0.0
    return round(number * 2) / 2


def _failed_grade(reason: str, max_marks: int) -> dict:
    return {
        "readable": False,
        "transcription": "",
        "criteria": [],
        "marks": 0.0,
        "max_marks": max_marks,
        "percent": 0,
        "feedback": "",
        "strengths": [],
        "improvements": [],
        "confidence": "low",
        "needs_review": True,
        "review_reason": reason[:600],
        "error": reason[:600],
    }


def _mock_grade(sheet: AnswerSheet, scheme: dict, max_marks: int) -> dict:
    words = len(sheet.text.split()) + 40 * len(sheet.images)
    share = min(1.0, words / 60)
    criteria = scheme.get("criteria") or [{"criterion": "Overall answer", "max_marks": max_marks}]
    return {
        "readable": True,
        "transcription": sheet.text[:500] or "(handwritten answer)",
        "criteria": [
            {
                "criterion": item["criterion"],
                "marks": item["max_marks"] * share,
                "max_marks": item["max_marks"],
                "comment": "Mock comment.",
            }
            for item in criteria
        ],
        "marks_awarded": max_marks * share,
        "feedback": "A clear start. Explain each step of your reasoning.",
        "strengths": ["Uses the key term correctly"],
        "improvements": ["Add a worked example"],
        "confidence": "high",
        "needs_review": False,
        "review_reason": "",
    }
