"""AI grading of students' written answers: typed text, photos of handwritten work, PDFs.

A batch is marked against a question paper: one question, or a whole paper (Q1 5 marks, Q2 10
marks ...) answered in one script per student. Scripts can come one file per student, or as one
scanned PDF of the whole class that is split into students here.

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
    INTEGER,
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
    # For each picture: (index of the file it came from, page within that file, 0-based), so the
    # student's own pages can be shown next to the feedback.
    image_sources: list[tuple[int, int]] = field(default_factory=list)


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


def sheet_from_files(key: str, student: str, files: list[Path], *, text: str = "",
                     max_pages: int | None = None) -> AnswerSheet:
    """Build one answer from typed text plus any pictures, PDFs or Word files."""
    from app.core.documents import extract_text

    limit = max_pages or settings.grading_max_pages
    parts = [text.strip()] if text.strip() else []
    images: list[bytes] = []
    sources: list[tuple[int, int]] = []
    for file_index, path in enumerate(files):
        suffix = path.suffix.lower()
        if suffix in IMAGE_SUFFIXES:
            images.append(answer_image(path.read_bytes()))
            sources.append((file_index, 0))
        elif suffix == ".pdf":
            page_images, page_text = _pdf_pages(path, limit=limit)
            images.extend(page_images)
            sources.extend((file_index, page) for page in range(len(page_images)))
            if page_text.strip() and not page_images:
                parts.append(page_text)
        elif suffix in {".docx", ".txt", ".md"}:
            parts.append(extract_text(path))
    return AnswerSheet(
        key=key,
        student=student,
        text="\n\n".join(part for part in parts if part).strip(),
        images=images[:limit],
        source=", ".join(path.name for path in files),
        image_sources=sources[:limit],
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


def _pdf_pages(path: Path, *, limit: int | None = None) -> tuple[list[bytes], str]:
    """Scanned answer sheets are pictures; render each page. Typed PDFs keep their text too."""
    import fitz  # PyMuPDF

    images: list[bytes] = []
    texts: list[str] = []
    with fitz.open(path) as document:
        for page in list(document)[: limit or settings.grading_max_pages]:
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


# ---------------------------------------------------------------------------
# Question papers: several questions answered in one script per student
# ---------------------------------------------------------------------------


def normalize_paper(paper: list[Any] | None, *, question: str = "", model_answer: str = "", rubric: str = "",
                    max_marks: int = 10) -> list[dict]:
    """[{number, question, marks, model_answer, rubric}]. A single question becomes a paper of one."""
    items: list[dict] = []
    for index, item in enumerate(paper or []):
        if not isinstance(item, dict):
            continue
        text = str(item.get("question", "")).strip()[:8000]
        if not text:
            continue
        try:
            marks = round(float(item.get("marks") or 0))
        except (TypeError, ValueError):
            marks = 0
        items.append({
            "number": (str(item.get("number") or "").strip() or str(index + 1))[:12],
            "question": text,
            "marks": max(1, min(1000, marks or 1)),
            "model_answer": str(item.get("model_answer", "")).strip()[:8000],
            "rubric": str(item.get("rubric", "")).strip()[:8000],
        })
    if not items and question.strip():
        items = [{"number": "1", "question": question.strip(), "marks": max(1, int(max_marks or 10)),
                  "model_answer": model_answer.strip(), "rubric": rubric.strip()}]
    return items[:40]


def paper_total(paper: list[dict]) -> int:
    return sum(int(item["marks"]) for item in paper)


def paper_schemes(paper: list[dict], *, language: str) -> tuple[list[dict], str]:
    """One marking scheme per question (the teacher's, or drafted by AI), fixed for the batch."""
    models: list[str] = []

    def one(item: dict) -> dict:
        scheme, model = marking_scheme(question=item["question"], model_answer=item["model_answer"],
                                       rubric=item["rubric"], max_marks=item["marks"], language=language)
        models.append(model)
        return scheme

    with ThreadPoolExecutor(max_workers=max(1, min(4, len(paper)))) as pool:
        schemes = list(pool.map(lambda item: copy_context().run(one, item), paper))
    model = next((m for m in models if m not in {"teacher", "mock"}), models[0] if models else "teacher")
    return schemes, model


SCRIPT_SCHEMA = strict_object(
    {
        "readable": BOOLEAN,
        "questions": array_of(strict_object({
            "number": STRING,
            "attempted": BOOLEAN,
            "pages": array_of(INTEGER),
            "transcription": STRING,
            "criteria": array_of(
                strict_object({"criterion": STRING, "marks": NUMBER, "max_marks": NUMBER, "comment": STRING})
            ),
            "comment": STRING,
        })),
        "feedback": STRING,
        "strengths": array_of(STRING),
        "improvements": array_of(STRING),
        "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
        "needs_review": BOOLEAN,
        "review_reason": STRING,
    }
)

SCRIPT_SYSTEM = """You are a fair, careful examiner marking one student's complete answer script
for a question paper with several questions. Each question has its own marks and marking scheme.
The teacher will review your marks before students see them.

Reading the script:
- The pages are photos or scans of handwriting, in order (page 1 is the first picture). Students
  label answers ("Q1", "1.", "Ans 2(a)"), answer in any order, and may continue an answer on a
  later page. Find every question's answer wherever it is. Ignore crossed-out work.
- For every question in the paper, in paper order, give one entry with its number exactly as in
  the paper. attempted is false if there is no answer to it (then marks are 0).
- pages: the page numbers (1-based) where that answer is written.
- transcription: that answer as you read it, in plain text (maths as x^2, sqrt(), a/b). Do not
  correct mistakes.

Marking:
- Mark each criterion of that question's scheme exactly once, never above its max_marks. If the
  scheme is the teacher's own text, split it into its parts as criteria.
- Award marks for correct ideas in the student's own words or another valid method. Give partial
  credit where the scheme allows. Do not reward length or neat writing; do not penalise spelling
  unless the scheme says so. The same quality of answer gets the same marks for every student.
- comment: one sentence to the student about that answer: what earned marks, what was missing.

Overall (to the student, kind and specific, in the requested language):
- feedback: 2 to 4 sentences on the whole script: the strongest part and the most important fix.
- strengths and improvements: 1 to 3 short points each, pointing at their actual answers.
- confidence low when handwriting was hard to read or answers could not be matched to questions.
- needs_review true when confidence is low, pages are missing or unreadable, or an answer is
  unusual; say why in review_reason (else an empty string).
- If the pages are blank or clearly not this paper, readable is false and everything gets 0."""


def _qkey(value: Any) -> str:
    return re.sub(r"^(q|que|question|ans|answer)\s*", "", str(value or "").strip().lower()).strip(" .:)(")


def grade_scripts(sheets: list[AnswerSheet], *, paper: list[dict], schemes: list[dict], language: str) -> list[dict]:
    """Mark every student's script against the paper. Each grade has "questions": one entry per
    question with marks, comment, transcription and the pages it is on."""
    language = normalize_language(language)
    total = paper_total(paper)
    if len(paper) == 1:
        item = paper[0]
        grades = grade_answers(sheets, question=item["question"], model_answer=item["model_answer"],
                               scheme=schemes[0], max_marks=item["marks"], language=language)
        by_key = {sheet.key: sheet for sheet in sheets}
        for grade in grades:
            sheet = by_key.get(grade["key"])
            grade["questions"] = [] if grade.get("error") else [{
                "number": item["number"], "question": item["question"], "attempted": grade.get("readable", True),
                "marks": grade["marks"], "max_marks": item["marks"], "criteria": grade.get("criteria", []),
                "comment": grade.get("feedback", ""), "transcription": grade.get("transcription", ""),
                "pages": list(range(1, len(sheet.images) + 1)) if sheet else [],
            }]
            _attach_sources(grade, sheet)
        return grades

    def grade(sheet: AnswerSheet) -> dict:
        try:
            result = grade_script_one(sheet, paper=paper, schemes=schemes, language=language)
        except Exception as exc:  # noqa: BLE001 - one student's failure must not lose the batch
            logger.warning("Grading failed for %s: %s", sheet.student, exc)
            result = {**_failed_grade(str(exc), total), "questions": []}
        out = {"key": sheet.key, "student": sheet.student, "source": sheet.source, **result}
        _attach_sources(out, sheet)
        return out

    workers = max(1, min(settings.grading_workers, len(sheets) or 1))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(copy_context().run, grade, sheet) for sheet in sheets]
        return [future.result() for future in futures]


def _attach_sources(grade: dict, sheet: AnswerSheet | None) -> None:
    if sheet:
        grade["page_sources"] = [list(item) for item in sheet.image_sources]


def grade_script_one(sheet: AnswerSheet, *, paper: list[dict], schemes: list[dict], language: str) -> dict:
    total = paper_total(paper)
    if not sheet.text.strip() and not sheet.images:
        return {**_failed_grade("No answer was submitted.", total), "error": "", "questions": []}
    if is_mock():
        answer = _mock_script(sheet, paper, schemes)
    else:
        answer, _ = structured_call(
            name="graded_script",
            schema=SCRIPT_SCHEMA,
            instructions=SCRIPT_SYSTEM,
            task={
                "question_paper": [
                    {"number": item["number"], "question": item["question"], "marks": item["marks"],
                     "model_answer": item["model_answer"], "marking_scheme": scheme}
                    for item, scheme in zip(paper, schemes, strict=False)
                ],
                "total_marks": total,
                "language_for_feedback": language,
                "typed_answer": sheet.text[: settings.grading_max_answer_chars * 3],
                "answer_pages_attached": len(sheet.images),
            },
            images=sheet.images[: settings.grading_max_script_pages],
            model=settings.grading_model or None,
            max_output_tokens=(10_000 if language == "English" else 18_000) + 1_500 * len(paper),
        )
    return clean_script(answer, paper, pages=len(sheet.images))


def clean_script(answer: dict, paper: list[dict], *, pages: int) -> dict:
    found = {_qkey(item.get("number")): item for item in answer.get("questions") or [] if isinstance(item, dict)}
    questions = []
    for position, item in enumerate(paper):
        raw = found.get(_qkey(item["number"])) or ((answer.get("questions") or [None] * len(paper))[position]
                                                   if len(answer.get("questions") or []) == len(paper) else None) or {}
        attempted = bool(raw.get("attempted", bool(raw)))
        criteria = []
        for criterion in raw.get("criteria") or []:
            limit = max(0.0, _half(criterion.get("max_marks")))
            criteria.append({
                "criterion": str(criterion.get("criterion", "")).strip()[:200],
                "marks": min(limit, max(0.0, _half(criterion.get("marks")))),
                "max_marks": limit,
                "comment": str(criterion.get("comment", "")).strip()[:600],
            })
        marks = min(float(item["marks"]), sum(c["marks"] for c in criteria)) if attempted else 0.0
        questions.append({
            "number": item["number"], "question": item["question"], "attempted": attempted,
            "marks": _half(marks), "max_marks": item["marks"], "criteria": criteria,
            "comment": str(raw.get("comment", "")).strip()[:600],
            "transcription": str(raw.get("transcription", "")).strip()[:6000],
            "pages": sorted({int(p) for p in raw.get("pages") or [] if isinstance(p, int) and 1 <= p <= max(1, pages)}),
        })
    total = paper_total(paper)
    marks = min(float(total), sum(q["marks"] for q in questions))
    readable = bool(answer.get("readable", True))
    confidence = answer.get("confidence") if answer.get("confidence") in {"high", "medium", "low"} else "medium"
    needs_review = bool(answer.get("needs_review")) or confidence == "low" or not readable
    return {
        "readable": readable,
        "transcription": "\n\n".join(f"Q{q['number']}: {q['transcription']}" for q in questions if q["transcription"])[:8000],
        "criteria": [{"criterion": f"Q{q['number']}", "marks": q["marks"], "max_marks": q["max_marks"],
                      "comment": q["comment"]} for q in questions],
        "questions": questions,
        "marks": _half(marks),
        "max_marks": total,
        "percent": round(100 * marks / total) if total else 0,
        "feedback": str(answer.get("feedback", "")).strip()[:2000],
        "strengths": [str(item).strip()[:300] for item in answer.get("strengths") or []][:3],
        "improvements": [str(item).strip()[:300] for item in answer.get("improvements") or []][:3],
        "confidence": confidence,
        "needs_review": needs_review,
        "review_reason": str(answer.get("review_reason", "")).strip()[:600]
        or ("The script could not be read." if not readable else ""),
        "error": "",
    }


def _mock_script(sheet: AnswerSheet, paper: list[dict], schemes: list[dict]) -> dict:
    pages = max(1, len(sheet.images))
    seed = sum(ord(ch) for ch in sheet.student)
    questions = []
    for position, (item, scheme) in enumerate(zip(paper, schemes, strict=False)):
        share = 0.4 + 0.6 * (((seed + 3 * position) % 5) / 4)
        criteria = scheme.get("criteria") or [{"criterion": "Answer", "max_marks": item["marks"]}]
        questions.append({
            "number": item["number"], "attempted": True, "pages": [min(pages, position + 1)],
            "transcription": f"(answer to question {item['number']})",
            "criteria": [{"criterion": c["criterion"], "marks": c["max_marks"] * share, "max_marks": c["max_marks"],
                          "comment": "Mock comment."} for c in criteria],
            "comment": "Good start; show each step.",
        })
    return {"readable": True, "questions": questions, "feedback": "A solid script. Show your working in full.",
            "strengths": ["Clear definitions"], "improvements": ["Show every step of the calculation"],
            "confidence": "high", "needs_review": False, "review_reason": ""}


# ---------------------------------------------------------------------------
# One scanned PDF of the whole class -> one script per student
# ---------------------------------------------------------------------------

HEADER_SCHEMA = strict_object({"pages": array_of(strict_object({
    "page": INTEGER, "starts_new_script": BOOLEAN, "name": STRING, "roll_number": STRING}))})
HEADER_SYSTEM = """These are the tops of pages from one scanned pile of students' answer scripts,
in scan order. For each page decide whether it is the FIRST page of a new student's script: it
usually has a name, roll number, or a cover/header box filled in by hand, and the previous page
was the end of another script. Continuation pages usually have no name. Read the student's name
and roll number exactly as written ("" if none). Return one entry per page, numbered as given."""


def scan_pages(paths: list[Path]) -> list[bytes]:
    """Every page of the scanned files, in order, as JPEG pictures."""
    import fitz  # PyMuPDF

    pages: list[bytes] = []
    for path in paths:
        if path.suffix.lower() in IMAGE_SUFFIXES:
            pages.append(answer_image(path.read_bytes()))
            continue
        with fitz.open(path) as document:
            for page in document:
                if len(pages) >= settings.grading_max_scan_pages:
                    return pages
                pages.append(answer_image(page.get_pixmap(dpi=140).tobytes("png")))
    return pages[: settings.grading_max_scan_pages]


def _page_top(jpeg: bytes) -> bytes:
    from PIL import Image

    with Image.open(BytesIO(jpeg)) as image:
        top = image.crop((0, 0, image.width, max(1, int(image.height * 0.38))))
        top.thumbnail((900, 900))
        buffer = BytesIO()
        top.convert("RGB").save(buffer, format="JPEG", quality=80)
        return buffer.getvalue()


def read_page_headers(pages: list[bytes], indexes: list[int]) -> dict[int, dict]:
    """{page index: {starts_new_script, name, roll_number}} for the given pages (0-based)."""
    found: dict[int, dict] = {}
    if is_mock():
        for index in indexes:
            found[index] = {"starts_new_script": True, "name": "", "roll_number": ""}
        return found
    batches = [indexes[start:start + 12] for start in range(0, len(indexes), 12)]

    def read(batch: list[int]) -> dict[int, dict]:
        answer, _ = structured_call(
            name="script_headers", schema=HEADER_SCHEMA, instructions=HEADER_SYSTEM,
            task={"pages_attached_in_order": [index + 1 for index in batch]},
            images=[_page_top(pages[index]) for index in batch], max_output_tokens=3_000,
        )
        out = {}
        for item in answer.get("pages") or []:
            number = item.get("page")
            if isinstance(number, int) and number - 1 in batch:
                out[number - 1] = {"starts_new_script": bool(item.get("starts_new_script")),
                                   "name": str(item.get("name", "")).strip()[:120],
                                   "roll_number": str(item.get("roll_number", "")).strip()[:60]}
        return out

    with ThreadPoolExecutor(max_workers=4) as pool:
        for part in pool.map(lambda batch: copy_context().run(read, batch), batches):
            found.update(part)
    return found


def split_scan(pages: list[bytes], *, pages_per_student: int = 0) -> list[dict]:
    """Group scanned pages into scripts: [{"student", "roll_number", "pages": [indexes]}].
    With pages_per_student, every N pages is one script; otherwise the first page of each script
    is found by reading the name box at the top of each page."""
    if not pages:
        return []
    if pages_per_student > 0:
        groups = [list(range(start, min(start + pages_per_student, len(pages))))
                  for start in range(0, len(pages), pages_per_student)]
        headers = read_page_headers(pages, [group[0] for group in groups])
    else:
        headers = read_page_headers(pages, list(range(len(pages))))
        groups, current = [], []
        for index in range(len(pages)):
            if current and headers.get(index, {}).get("starts_new_script"):
                groups.append(current)
                current = []
            current.append(index)
        if current:
            groups.append(current)
    scripts, seen = [], {}
    for number, group in enumerate(groups, start=1):
        head = headers.get(group[0], {})
        name = head.get("name") or (f"Roll {head['roll_number']}" if head.get("roll_number") else f"Script {number}")
        seen[name] = seen.get(name, 0) + 1
        if seen[name] > 1:
            name = f"{name} ({seen[name]})"
        scripts.append({"student": name, "roll_number": head.get("roll_number", ""), "pages": group})
    return scripts


# ---------------------------------------------------------------------------
# Class report: what the class got wrong, and what to re-teach
# ---------------------------------------------------------------------------

REPORT_SCHEMA = strict_object({
    "headline": STRING,
    "common_mistakes": array_of(strict_object({
        "mistake": STRING, "question": STRING, "students": INTEGER, "reteach_tip": STRING})),
    "strengths": array_of(STRING),
    "next_lesson": array_of(STRING),
})
REPORT_SYSTEM = """You are an experienced teacher looking at a whole class's marked answers to plan
what to re-teach. You get the questions, and for each student the marks per question and part
with the examiner's comments and improvement points.

- headline: one sentence on how the class did overall.
- common_mistakes: up to 5 mistakes or gaps that several students share, most common first.
  question is the question number it is about ("" if general); students is about how many
  students made it; reteach_tip is one concrete way to fix it in the next class.
- strengths: up to 3 things most of the class did well.
- next_lesson: 2 to 4 short, practical steps for the next lesson.
Only use what the marked answers show; do not invent. Write in the requested language."""


def class_report(grades: list[dict], paper: list[dict], *, language: str) -> dict:
    """Numbers for the whole class (always) and, with two or more marked answers, AI insights."""
    marked = [grade for grade in grades if not grade.get("error")]
    total = paper_total(paper) or 1
    bands = [0, 0, 0, 0, 0]  # 0-39, 40-54, 55-69, 70-84, 85-100 %
    for grade in marked:
        percent = 100 * float(grade.get("marks") or 0) / total
        bands[0 if percent < 40 else 1 if percent < 55 else 2 if percent < 70 else 3 if percent < 85 else 4] += 1
    per_question = []
    for item in paper:
        scores = [q for grade in marked for q in grade.get("questions") or [] if q.get("number") == item["number"]]
        attempted = [q for q in scores if q.get("attempted")]
        average = sum(q["marks"] for q in scores) / len(scores) if scores else None
        parts: dict[str, list[float]] = {}
        for q in scores:
            for c in q.get("criteria") or []:
                if c.get("max_marks"):
                    parts.setdefault(c["criterion"], []).append(c["marks"] / c["max_marks"])
        per_question.append({
            "number": item["number"], "max_marks": item["marks"],
            "average": round(average, 1) if average is not None else None,
            "percent": round(100 * average / item["marks"]) if average is not None else None,
            "attempted": len(attempted), "students": len(scores),
            "weakest_parts": sorted(({"criterion": name, "percent": round(100 * sum(v) / len(v))}
                                     for name, v in parts.items()), key=lambda x: x["percent"])[:3],
        })
    report = {
        "bands": [{"label": label, "students": count} for label, count in
                  zip(("Below 40%", "40-54%", "55-69%", "70-84%", "85% and above"), bands, strict=True)],
        "questions": per_question,
        "headline": "", "common_mistakes": [], "strengths": [], "next_lesson": [],
    }
    if len(marked) < 2:
        return report
    if is_mock():
        weakest = min((q for q in per_question if q["percent"] is not None), key=lambda q: q["percent"], default=None)
        report.update({
            "headline": f"The class averaged {round(100 * sum(g['marks'] for g in marked) / (total * len(marked)))}%.",
            "common_mistakes": [{"mistake": "Steps of working left out", "question": weakest["number"] if weakest else "",
                                 "students": max(1, len(marked) // 2), "reteach_tip": "Model one full worked answer on the board."}],
            "strengths": ["Key terms used correctly"],
            "next_lesson": ["Re-teach the weakest question with a worked example", "Give two short practice questions"],
        })
        return report
    digest = [{
        "student": f"Student {position + 1}",  # names are not needed to find patterns
        "marks": grade.get("marks"),
        "questions": [{"number": q["number"], "marks": q["marks"], "max_marks": q["max_marks"], "comment": q.get("comment", ""),
                       "parts": [{"criterion": c["criterion"], "marks": c["marks"], "max_marks": c["max_marks"],
                                  "comment": c.get("comment", "")} for c in q.get("criteria") or []]}
                      for q in grade.get("questions") or []],
        "improvements": grade.get("improvements", []),
    } for position, grade in enumerate(marked[:80])]
    try:
        answer, _ = structured_call(
            name="class_report", schema=REPORT_SCHEMA, instructions=REPORT_SYSTEM,
            task={"questions": [{"number": q["number"], "question": q["question"], "marks": q["marks"]} for q in paper],
                  "marked_students": digest, "language": normalize_language(language)},
            model=settings.grading_model or None, max_output_tokens=4_000,
        )
    except Exception as exc:  # noqa: BLE001 - the marks matter more than the insights
        logger.warning("Class report failed: %s", exc)
        return report
    report.update({
        "headline": str(answer.get("headline", "")).strip()[:400],
        "common_mistakes": [{
            "mistake": str(item.get("mistake", "")).strip()[:300], "question": str(item.get("question", "")).strip()[:12],
            "students": max(0, min(len(marked), int(item.get("students") or 0))),
            "reteach_tip": str(item.get("reteach_tip", "")).strip()[:300],
        } for item in (answer.get("common_mistakes") or [])[:5] if isinstance(item, dict)],
        "strengths": [str(item).strip()[:300] for item in answer.get("strengths") or []][:3],
        "next_lesson": [str(item).strip()[:300] for item in answer.get("next_lesson") or []][:4],
    })
    return report
