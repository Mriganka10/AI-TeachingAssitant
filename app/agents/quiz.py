"""Questions for live QR quizzes: written by AI from a topic, a photo or a document, taken from
a lesson's quiz, or typed in.

A question is stored as one of three types:
    choice      {"id", "type": "choice", "question", "options": [2-6 str], "answer": int (0-based),
                 "explanation"}
    true_false  the same, with exactly two options (True, False in the quiz's language)
    number      {"id", "type": "number", "question", "options": [], "answer": None,
                 "value": float, "tolerance": float, "unit": str, "explanation"}
Questions saved before types existed have no "type" and are multiple choice.
Maths may be written as LaTeX between $ signs; it is turned into MathML for the screens.
The correct answer and explanation never reach a student's phone before they answer.
"""

from __future__ import annotations

import html
import math
import random
import re
from typing import Any

from app.agents.structured import (
    INTEGER,
    NUMBER,
    STRING,
    array_of,
    is_mock,
    strict_object,
    structured_call,
)
from app.core.languages import normalize_language
from app.core.mathml import latex_to_mathml

MAX_QUESTIONS = 30
MAX_OPTIONS = 6
TYPES = ("choice", "true_false", "number")

QUESTION_SCHEMA = strict_object(
    {
        "type": {"type": "string", "enum": list(TYPES)},
        "question": STRING,
        "options": array_of(STRING),
        "answer_index": INTEGER,
        "number_answer": NUMBER,
        "tolerance": NUMBER,
        "unit": STRING,
        "explanation": STRING,
    }
)
QUIZ_SCHEMA = strict_object({"title": STRING, "questions": array_of(QUESTION_SCHEMA)})

QUIZ_SYSTEM = """You write multiple-choice questions for a live classroom quiz that students answer
on their phones in a few minutes.

Rules:
- Exactly the number of questions asked for, each testing one clear idea from the topic (or from
  the material given: a photo of a page or text from a document; then ask only about what the
  material contains).
- Use only the question types allowed. When several are allowed, mix them, mostly "choice".
  - choice: four options, exactly one correct. Wrong options are plausible mistakes students
    really make, not jokes. Do not use "All of the above" or "None of the above".
  - true_false: a clear statement that is definitely true or definitely false. options are the
    words for True and False in the requested language, in that order.
  - number: a calculation or fact whose answer is a single number. Put it in number_answer, the
    unit (or "") in unit, and in tolerance how far off an answer may be and still count (0 for
    exact whole numbers; a little for rounded decimals). options is an empty list.
- answer_index is the 0-based position of the correct option (0 for number questions).
  number_answer and tolerance are 0 for choice and true_false questions.
- Write maths as LaTeX between single dollar signs, e.g. $x^2 + 3x = 10$ or $\\frac{1}{2}mv^2$.
- Keep each question under 30 words and each option under 12 words so they fit a phone screen.
- explanation: one or two sentences saying why the answer is right; shown after submitting.
- Mix recall, understanding and application, matched to the level asked for.
- Write the title, questions, options and explanations in the requested language. Keep standard
  technical terms, symbols and numbers as they are normally written in that language's classrooms.
- If instructions from the teacher are given, follow them."""


class QuizError(ValueError):
    """A problem the teacher can fix (no questions, bad input). The message is safe to show."""


def generate_questions(
    *,
    topic: str,
    count: int,
    level: str = "intermediate",
    language: str = "English",
    instructions: str = "",
    types: list[str] | tuple[str, ...] = ("choice",),
    material_text: str = "",
    images: list[bytes] | None = None,
) -> tuple[str, list[dict], str]:
    """Return (title, questions, model). material_text / images: questions come from them."""
    count = max(1, min(count, MAX_QUESTIONS))
    language = normalize_language(language)
    allowed = [kind for kind in TYPES if kind in (types or ())] or ["choice"]
    if is_mock():
        name = topic or "the material"
        return (f"Quick quiz: {name}",
                [_mock_question(name, index, allowed[index % len(allowed)]) for index in range(count)], "mock")
    task = {
        "topic": topic,
        "number_of_questions": count,
        "level": level,
        "language": language,
        "allowed_question_types": allowed,
        "teacher_instructions": instructions,
    }
    if material_text:
        task["material_text"] = material_text[:40_000]
    if images:
        task["material_photos_attached"] = len(images)
    answer, model = structured_call(
        name="live_quiz",
        schema=QUIZ_SCHEMA,
        instructions=QUIZ_SYSTEM,
        task=task,
        images=list(images or [])[:4],
        max_output_tokens=6_000 + count * (400 if language == "English" else 800),
    )
    raw = [item for item in answer.get("questions") or []
           if isinstance(item, dict) and (item.get("type") or "choice") in allowed]
    questions = clean_questions(raw)
    if not questions:
        raise QuizError("The AI did not return usable questions. Please try again.")
    title = _text(answer.get("title"), 200) or f"Quiz: {topic or 'the material'}"
    return title, questions[:count], model


def questions_from_lesson(result: dict) -> list[dict]:
    """Turn a lesson's multiple-choice questions into quiz questions."""
    items = []
    for item in result.get("mcqs") or []:
        options = item.get("options") or []
        answer = _answer_index(item.get("answer"), options)
        items.append(
            {
                "question": item.get("question"),
                "options": options,
                "answer_index": answer,
                "explanation": item.get("explanation", ""),
            }
        )
    return clean_questions(items)


def clean_questions(items: list[Any]) -> list[dict]:
    """Validate and normalise questions; anything unusable is dropped."""
    cleaned: list[dict] = []
    for item in items[:MAX_QUESTIONS]:
        if not isinstance(item, dict):
            continue
        kind = item.get("type") if item.get("type") in TYPES else "choice"
        question = _text(item.get("question"), 600)
        explanation = _text(item.get("explanation"), 800)
        if not question:
            continue
        if kind == "number":
            value = _number(item.get("value", item.get("number_answer")))
            if value is None:
                continue
            tolerance = abs(_number(item.get("tolerance")) or 0.0)
            cleaned.append({
                "id": f"q{len(cleaned) + 1}", "type": "number", "question": question, "options": [],
                "answer": None, "value": value, "tolerance": tolerance,
                "unit": _text(item.get("unit"), 30), "explanation": explanation,
            })
            continue
        options = [_text(option, 300) for option in (item.get("options") or [])][:MAX_OPTIONS]
        options = [option for option in options if option]
        if kind == "true_false":
            options = options[:2] if len(options) >= 2 else ["True", "False"]
        answer = item.get("answer_index", item.get("answer"))
        if isinstance(answer, str):
            answer = _answer_index(answer, options)
        if isinstance(answer, bool) or not isinstance(answer, int) or len(options) < 2:
            continue
        if not 0 <= answer < len(options) or len({o.lower() for o in options}) < len(options):
            continue
        cleaned.append(
            {
                "id": f"q{len(cleaned) + 1}",
                "type": kind,
                "question": question,
                "options": options,
                "answer": answer,
                "explanation": explanation,
            }
        )
    return cleaned


def kind_of(question: dict) -> str:
    return question.get("type") if question.get("type") in TYPES else "choice"


# ---------------------------------------------------------------------------
# Maths in questions: $...$ -> MathML
# ---------------------------------------------------------------------------

_MATH = re.compile(r"\$([^$]{1,400})\$")


def rich(text: str) -> str:
    """Escaped text with $LaTeX$ turned into inline MathML. Safe to put into a page."""
    text = str(text or "")
    out, last = [], 0
    for match in _MATH.finditer(text):
        out.append(html.escape(text[last:match.start()]))
        mathml = latex_to_mathml(match.group(1), display=False)
        out.append(mathml or html.escape(match.group(0)))
        last = match.end()
    out.append(html.escape(text[last:]))
    return "".join(out)


def has_math(questions: list[dict]) -> bool:
    return any("$" in (q.get("question", "") + "".join(q.get("options") or [])) for q in questions)


def format_value(question: dict) -> str:
    value = question.get("value")
    if value is None:
        return ""
    shown = f"{value:g}" if isinstance(value, float) else str(value)
    unit = question.get("unit") or ""
    return f"{shown} {unit}".strip()


def public_questions(questions: list[dict], *, seed: str, shuffle: bool) -> list[dict]:
    """What a student's phone sees: no answers, options optionally shuffled per student.

    Each option keeps its original index so the answer can be checked on the server.
    """
    rng = random.Random(seed)
    public = []
    for question in questions:
        public.append(public_question(question, rng=rng if shuffle else None))
    return public


def public_question(question: dict, *, rng: random.Random | None = None) -> dict:
    kind = kind_of(question)
    options = [{"index": index, "text": text, "html": rich(text)} for index, text in enumerate(question["options"])]
    if rng and kind == "choice" and not _has_ordered_options(question["options"]):
        rng.shuffle(options)
    return {"id": question["id"], "type": kind, "question": question["question"],
            "question_html": rich(question["question"]), "options": options, "unit": question.get("unit", "")}


def check_answer(question: dict, given: Any) -> tuple[Any, bool]:
    """(the answer as stored, whether it is right). Choice answers are option indexes; number
    answers are numbers (text such as "12.5" or "1,200" is read too)."""
    if kind_of(question) == "number":
        value = _number(given)
        if value is None:
            return None, False
        target = float(question.get("value") or 0)
        tolerance = float(question.get("tolerance") or 0)
        slack = max(tolerance, 1e-9 * max(1.0, abs(target)))
        return value, abs(value - target) <= slack + 1e-12
    chosen = given if isinstance(given, int) and not isinstance(given, bool) else None
    if chosen is not None and not 0 <= chosen < len(question["options"]):
        chosen = None
    return chosen, chosen is not None and chosen == question["answer"]


def answer_text(question: dict, stored: Any) -> str:
    if stored is None:
        return ""
    if kind_of(question) == "number":
        unit = question.get("unit") or ""
        return f"{stored:g} {unit}".strip() if isinstance(stored, (int, float)) else str(stored)
    try:
        return question["options"][stored]
    except (IndexError, TypeError):
        return ""


def correct_text(question: dict) -> str:
    if kind_of(question) == "number":
        return format_value(question)
    return question["options"][question["answer"]]


def live_points(correct: bool, elapsed: float, seconds: int) -> int:
    """Game points: 1000 for an instant right answer, falling to 500 at the buzzer; 0 if wrong."""
    if not correct:
        return 0
    share = min(1.0, max(0.0, elapsed / max(1, seconds)))
    return round(1000 - 500 * share)


def score_answers(questions: list[dict], answers: dict[str, Any]) -> tuple[list[dict], int]:
    """Check each answer. Returns (per-question results, score)."""
    results = []
    score = 0
    for question in questions:
        chosen, correct = check_answer(question, answers.get(question["id"]))
        score += int(correct)
        results.append({"id": question["id"], "chosen": chosen, "correct": correct})
    return results, score


def question_stats(questions: list[dict], responses: list[dict]) -> list[dict]:
    """Per question: how many answered, how many got it right, and how often each option was picked.
    For number questions: the most common wrong numbers instead of option counts."""
    stats = []
    for question in questions:
        kind = kind_of(question)
        counts = [0] * len(question["options"])
        wrong_values: dict[str, int] = {}
        answered = correct = 0
        for response in responses:
            for item in response.get("answers") or []:
                if item.get("id") != question["id"] or item.get("chosen") is None:
                    continue
                if kind == "number":
                    answered += 1
                    if item.get("correct"):
                        correct += 1
                    else:
                        key = answer_text(question, item["chosen"])
                        wrong_values[key] = wrong_values.get(key, 0) + 1
                    continue
                if 0 <= item["chosen"] < len(counts):
                    counts[item["chosen"]] += 1
                    answered += 1
                    correct += int(item["chosen"] == question["answer"])
        wrong = [(count, index) for index, count in enumerate(counts) if index != question["answer"] and count]
        common_wrong = max(wrong)[1] if wrong else None
        stats.append(
            {
                "id": question["id"],
                "type": kind,
                "question": question["question"],
                "question_html": rich(question["question"]),
                "options": question["options"],
                "options_html": [rich(option) for option in question["options"]],
                "answer": question["answer"],
                "correct_text": correct_text(question),
                "counts": counts,
                "answered": answered,
                "correct": correct,
                "percent_correct": round(100 * correct / answered) if answered else None,
                "common_wrong": common_wrong,
                "common_wrong_values": sorted(wrong_values.items(), key=lambda kv: -kv[1])[:3],
            }
        )
    return stats


def _has_ordered_options(options: list[str]) -> bool:
    """Options like "Both A and B" or plain numbers in order should not be shuffled."""
    joined = " ".join(options).lower()
    if re.search(r"\b(both|all|none|neither) (of|a|b)\b", joined):
        return True
    numbers = []
    for option in options:
        try:
            numbers.append(float(option.replace(",", "")))
        except ValueError:
            return False
    return numbers == sorted(numbers)


def _answer_index(answer: Any, options: list) -> int | None:
    if isinstance(answer, int):
        return answer
    text = str(answer or "").strip()
    if len(text) == 1 and text.upper() in "ABCDEF":
        return "ABCDEF".index(text.upper())
    for index, option in enumerate(options):
        if str(option).strip().lower() == text.lower():
            return index
    match = re.match(r"^\(?([A-Fa-f])[\).:]", text)
    if match:
        return "ABCDEF".index(match.group(1).upper())
    return None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else None
    text = str(value).strip().replace(",", "").replace("\u2212", "-").replace(" ", "")
    if not text or len(text) > 40:
        return None
    try:
        number = float(text)
    except ValueError:
        match = re.fullmatch(r"(-?\d+)/(\d+)", text)
        if not match or int(match.group(2)) == 0:
            return None
        number = int(match.group(1)) / int(match.group(2))
    return number if math.isfinite(number) else None


def _text(value: Any, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _mock_question(topic: str, index: int, kind: str = "choice") -> dict:
    if kind == "true_false":
        return {"id": f"q{index + 1}", "type": "true_false",
                "question": f"{topic} is supported by evidence. ({index + 1})",
                "options": ["True", "False"], "answer": 0,
                "explanation": "The statement matches the evidence."}
    if kind == "number":
        return {"id": f"q{index + 1}", "type": "number", "question": f"What is $6 \\times 7$? ({index + 1})",
                "options": [], "answer": None, "value": 42.0, "tolerance": 0.0, "unit": "",
                "explanation": "Six sevens are forty-two."}
    return {
        "id": f"q{index + 1}",
        "type": "choice",
        "question": f"Which statement about {topic} is correct? ({index + 1})",
        "options": [
            f"It is applied using evidence ({index + 1})",
            "It ignores the evidence",
            "It uses an unrelated rule",
            "It assumes the conclusion",
        ],
        "answer": 0,
        "explanation": "The correct statement applies the idea and supports it with evidence.",
    }
