"""Questions for live QR quizzes: written by AI from a topic, or taken from a lesson's quiz.

A question is stored as:
    {"id": "q1", "question": str, "options": [str, ...] (2-6), "answer": int (0-based),
     "explanation": str}
The correct answer and explanation never reach a student's phone before they submit.
"""

from __future__ import annotations

import random
import re
from typing import Any

from app.agents.structured import (
    INTEGER,
    STRING,
    array_of,
    is_mock,
    strict_object,
    structured_call,
)
from app.core.languages import normalize_language

MAX_QUESTIONS = 30
MAX_OPTIONS = 6

QUESTION_SCHEMA = strict_object(
    {
        "question": STRING,
        "options": array_of(STRING),
        "answer_index": INTEGER,
        "explanation": STRING,
    }
)
QUIZ_SCHEMA = strict_object({"title": STRING, "questions": array_of(QUESTION_SCHEMA)})

QUIZ_SYSTEM = """You write multiple-choice questions for a live classroom quiz that students answer
on their phones in a few minutes.

Rules:
- Exactly the number of questions asked for, each testing one clear idea from the topic.
- Four options per question, exactly one correct. Wrong options are plausible mistakes students
  really make, not jokes. Do not use "All of the above" or "None of the above".
- answer_index is the 0-based position of the correct option.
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
) -> tuple[str, list[dict], str]:
    """Return (title, questions, model)."""
    count = max(1, min(count, MAX_QUESTIONS))
    language = normalize_language(language)
    if is_mock():
        return f"Quick quiz: {topic}", [_mock_question(topic, index) for index in range(count)], "mock"
    answer, model = structured_call(
        name="live_quiz",
        schema=QUIZ_SCHEMA,
        instructions=QUIZ_SYSTEM,
        task={
            "topic": topic,
            "number_of_questions": count,
            "level": level,
            "language": language,
            "teacher_instructions": instructions,
        },
        max_output_tokens=6_000 + count * (300 if language == "English" else 700),
    )
    questions = clean_questions(answer.get("questions") or [])
    if not questions:
        raise QuizError("The AI did not return usable questions. Please try again.")
    title = _text(answer.get("title"), 200) or f"Quiz: {topic}"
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
        question = _text(item.get("question"), 600)
        options = [_text(option, 300) for option in (item.get("options") or [])][:MAX_OPTIONS]
        options = [option for option in options if option]
        answer = item.get("answer_index", item.get("answer"))
        if isinstance(answer, str):
            answer = _answer_index(answer, options)
        if not question or len(options) < 2 or not isinstance(answer, int):
            continue
        if not 0 <= answer < len(options) or len({o.lower() for o in options}) < len(options):
            continue
        cleaned.append(
            {
                "id": f"q{len(cleaned) + 1}",
                "question": question,
                "options": options,
                "answer": answer,
                "explanation": _text(item.get("explanation"), 800),
            }
        )
    return cleaned


def public_questions(questions: list[dict], *, seed: str, shuffle: bool) -> list[dict]:
    """What a student's phone sees: no answers, options optionally shuffled per student.

    Each option keeps its original index so the answer can be checked on the server.
    """
    rng = random.Random(seed)
    public = []
    for question in questions:
        options = [{"index": index, "text": text} for index, text in enumerate(question["options"])]
        if shuffle and not _has_ordered_options(question["options"]):
            rng.shuffle(options)
        public.append({"id": question["id"], "question": question["question"], "options": options})
    return public


def score_answers(questions: list[dict], answers: dict[str, Any]) -> tuple[list[dict], int]:
    """Check each chosen option index. Returns (per-question results, score)."""
    results = []
    score = 0
    for question in questions:
        chosen = answers.get(question["id"])
        chosen = chosen if isinstance(chosen, int) and 0 <= chosen < len(question["options"]) else None
        correct = chosen == question["answer"]
        score += int(correct)
        results.append({"id": question["id"], "chosen": chosen, "correct": correct})
    return results, score


def question_stats(questions: list[dict], responses: list[dict]) -> list[dict]:
    """Per question: how many answered, how many got it right, and how often each option was picked."""
    stats = []
    for question in questions:
        counts = [0] * len(question["options"])
        answered = correct = 0
        for response in responses:
            for item in response.get("answers") or []:
                if item.get("id") != question["id"] or item.get("chosen") is None:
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
                "question": question["question"],
                "options": question["options"],
                "answer": question["answer"],
                "counts": counts,
                "answered": answered,
                "correct": correct,
                "percent_correct": round(100 * correct / answered) if answered else None,
                "common_wrong": common_wrong,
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


def _text(value: Any, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _mock_question(topic: str, index: int) -> dict:
    return {
        "id": f"q{index + 1}",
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
