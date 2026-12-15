"""Photo of handwritten (or printed) maths -> clean equations and a step-by-step explanation.

One vision request reads the photo and returns each line as LaTeX and as plain text, a worked
explanation, the final answer, a check of the student's own working when there is some, and two
practice problems. The server turns every LaTeX string into safe MathML, which browsers draw
like a textbook; the plain text is kept as a fallback and for copying.
"""

from __future__ import annotations

from typing import Any

from app.agents.grading import answer_image
from app.agents.structured import (
    BOOLEAN,
    STRING,
    array_of,
    is_mock,
    strict_object,
    structured_call,
)
from app.core.config import settings
from app.core.languages import normalize_language
from app.core.mathml import latex_to_mathml

MATH = strict_object({"latex": STRING, "plain": STRING})
EQUATION_SCHEMA = strict_object(
    {
        "readable": BOOLEAN,
        "problem": STRING,
        "title": STRING,
        "subject": STRING,
        "kind": STRING,
        "transcription": array_of(MATH),
        "task": STRING,
        "intro": STRING,
        "steps": array_of(
            strict_object({"heading": STRING, "explanation": STRING, "latex": STRING, "plain": STRING})
        ),
        "final_answer": strict_object({"latex": STRING, "plain": STRING, "explanation": STRING}),
        "work_check": strict_object(
            {
                "has_student_work": BOOLEAN,
                "verdict": {"type": "string", "enum": ["correct", "has_mistakes", "incomplete", "not_applicable"]},
                "summary": STRING,
                "mistakes": array_of(strict_object({"where": STRING, "issue": STRING, "fix": STRING})),
            }
        ),
        "key_ideas": array_of(STRING),
        "practice": array_of(strict_object({"latex": STRING, "plain": STRING, "answer": STRING})),
    }
)

EQUATION_SYSTEM = """You are a patient maths and science teacher. A student or teacher sends a
photo of handwritten or printed maths: an equation, an expression, a problem, a derivation or
their own worked solution. Read it exactly, then explain it clearly.

Reading:
- transcription: every line in the photo, top to bottom, as written - including the student's
  mistakes. Give each line as LaTeX (no $ signs, no \\begin{document}) and as plain text using
  Unicode maths symbols (x², √, ÷, ≤, π, ∫).
- If the photo has no maths, or it cannot be read, set readable to false and say why in problem.
  If only part is unclear, read what you can and say which part was unclear in problem.

Explaining:
- task: one sentence on what is being asked or done (solve, simplify, prove, differentiate...).
  If the person asked a question, answer that question.
- intro: 1-2 sentences on the idea or method used, in simple words.
- steps: a full worked solution, one small step at a time (3 to 10 steps). Each step has a short
  heading, a plain explanation of WHY this step is done, and the resulting line as LaTeX and
  plain text. Do not skip algebra a student would find hard.
- final_answer: the result as LaTeX and plain text, with one sentence explaining it (units if any).
- work_check: if the photo contains the student's own working, check every line. verdict is
  correct, has_mistakes or incomplete; list each mistake with where it is, what is wrong and the
  fix. If there is no working to check, has_student_work is false and verdict is not_applicable.
- key_ideas: 2 to 4 short rules or facts worth remembering.
- practice: two similar problems to try, with their final answers.

Write all explanations in the requested language. Keep maths notation standard. LaTeX must be
valid and self-contained; never include HTML."""


class EquationError(ValueError):
    """The photo could not be used. The message is safe to show."""


FOLLOW_UP_SCHEMA = strict_object({"answer": STRING, "lines": array_of(MATH)})
FOLLOW_UP_SYSTEM = """You are the same patient maths teacher who wrote the worked solution given in
the task. The student has a follow-up question, often about one step they did not understand.

- Answer only their question, more simply than before: smaller steps, plain words, a tiny example
  with easier numbers if it helps. 2 to 6 short sentences in answer.
- lines: up to 4 lines of maths that support the answer, as LaTeX (no $ signs) and plain text.
  Use an empty list if no maths is needed.
- Stay consistent with the worked solution unless it contains a real mistake; if so, say so.
- If the question is not about this maths, gently say you can only help with this problem.
- Write in the requested language."""

PRACTICE_SCHEMA = strict_object({"correct": BOOLEAN, "feedback": STRING, "hint": STRING})
PRACTICE_SYSTEM = """A student tried a practice problem. Decide if their answer is mathematically
equivalent to the expected answer (different but equal forms count: 0.5 = 1/2, x = 3 or 4 = {4, 3},
missing "x =" is fine). A partly right answer (one of two roots) is not correct.
- feedback: one short, encouraging sentence on their answer.
- hint: if not correct, one hint that points to the next thing to check WITHOUT giving the answer;
  empty if correct.
Write in the requested language."""


def explain_equation(image: bytes, *, prompt: str = "", language: str = "English") -> tuple[dict, str]:
    """Return (explanation with MathML added, model name)."""
    language = normalize_language(language)
    jpeg = answer_image(image)
    if is_mock():
        answer, model = mock_explanation(), "mock"
    else:
        answer, model = structured_call(
            name="equation_explainer",
            schema=EQUATION_SCHEMA,
            instructions=EQUATION_SYSTEM,
            task={"question": prompt.strip() or "Explain this and solve it step by step.", "language": language},
            images=[jpeg],
            model=settings.equation_model or None,
            max_output_tokens=12_000 if language == "English" else 20_000,
        )
    if not answer.get("readable", True) and not answer.get("transcription"):
        raise EquationError(answer.get("problem") or "No maths could be read in this photo. Try a clearer photo.")
    return add_mathml(answer), model


def follow_up(result: dict, *, question: str, step: int | None, language: str = "English") -> dict:
    """Answer a student's question about the worked solution. Returns {answer, lines (with MathML)}."""
    language = normalize_language(language)
    steps = result.get("steps") or []
    focus = steps[step] if step is not None and 0 <= step < len(steps) else None
    if is_mock():
        heading = f"step {step + 1}" if focus else "this solution"
        answer = {"answer": f"Offline mode: here is a simpler look at {heading}. Do one small change at a time "
                            "and check it by putting numbers back in.", "lines": []}
    else:
        solution = {key: result.get(key) for key in ("task", "intro", "transcription", "final_answer", "key_ideas")}
        solution["steps"] = [{k: item.get(k) for k in ("heading", "explanation", "latex")} for item in steps]
        answer, _ = structured_call(
            name="maths_follow_up",
            schema=FOLLOW_UP_SCHEMA,
            instructions=FOLLOW_UP_SYSTEM,
            task={"worked_solution": solution, "question": question, "language": language,
                  "step_asked_about": ({"number": step + 1, **{k: focus.get(k) for k in ("heading", "explanation", "latex")}}
                                       if focus else None)},
            model=settings.equation_model or None,
            max_output_tokens=3_000 if language == "English" else 6_000,
        )
    lines = [{"latex": str(line.get("latex", ""))[:400], "plain": str(line.get("plain", ""))[:400]}
             for line in (answer.get("lines") or [])[:4] if isinstance(line, dict)]
    return add_mathml({"answer": str(answer.get("answer", "")).strip()[:2000], "lines": lines})


def _numbers(text: str) -> list[float]:
    import re

    cleaned = str(text or "").replace("\u2212", "-").replace("−", "-").replace(",", " ")
    values = []
    for match in re.finditer(r"-?\d+(?:\.\d+)?(?:/\d+)?", cleaned):
        token = match.group(0)
        try:
            if "/" in token:
                top, bottom = token.split("/")
                values.append(float(top) / float(bottom))
            else:
                values.append(float(token))
        except (ValueError, ZeroDivisionError):
            continue
    return sorted(round(value, 6) for value in values)


def _letters(text: str) -> str:
    import re

    text = re.sub(r"\s+", "", str(text or "").lower())
    text = re.sub(r"\b(or|and)\b|(?<![a-z])[a-z]=", "", re.sub(r"(or|and)", " ", text))
    return re.sub(r"[^a-z]", "", text)


def check_practice(problem: dict, given: str, *, language: str = "English") -> dict:
    """Is the student's answer to a practice problem right? Numbers are compared directly first;
    anything else (expressions, words) is judged by the model."""
    language = normalize_language(language)
    expected = str(problem.get("answer", ""))
    given = given.strip()
    expected_numbers, given_numbers = _numbers(expected), _numbers(given)
    if expected_numbers and expected_numbers == given_numbers and _letters(expected) == _letters(given):
        return {"correct": True, "feedback": "Correct - well done!", "hint": ""}
    if is_mock():
        return {"correct": False, "feedback": "Not quite.",
                "hint": "Check each step again, then substitute your answer back into the problem."}
    answer, _ = structured_call(
        name="practice_check",
        schema=PRACTICE_SCHEMA,
        instructions=PRACTICE_SYSTEM,
        task={"problem": problem.get("latex") or problem.get("plain"), "expected_answer": expected,
              "student_answer": given, "language": language},
        model=settings.equation_model or None,
        max_output_tokens=1_500,
    )
    return {"correct": bool(answer.get("correct")), "feedback": str(answer.get("feedback", ""))[:400],
            "hint": "" if answer.get("correct") else str(answer.get("hint", ""))[:400]}


def add_mathml(answer: dict) -> dict:
    """Add a safe `mathml` string next to every LaTeX string."""

    def with_math(item: Any) -> Any:
        if isinstance(item, dict):
            result = {key: with_math(value) for key, value in item.items()}
            if isinstance(item.get("latex"), str):
                result["mathml"] = latex_to_mathml(item["latex"])
            return result
        if isinstance(item, list):
            return [with_math(value) for value in item]
        return item

    cleaned = with_math(answer)
    cleaned["steps"] = (cleaned.get("steps") or [])[:12]
    cleaned["practice"] = (cleaned.get("practice") or [])[:3]
    return cleaned


def mock_explanation() -> dict:
    return {
        "readable": True,
        "problem": "",
        "title": "Solving a quadratic equation",
        "subject": "Algebra",
        "kind": "Quadratic equation",
        "transcription": [
            {"latex": "x^2 - 5x + 6 = 0", "plain": "x² − 5x + 6 = 0"},
            {"latex": "(x-2)(x-3) = 0", "plain": "(x − 2)(x − 3) = 0"},
        ],
        "task": "Solve the equation for x.",
        "intro": "We factorise the quadratic and use the zero-product rule.",
        "steps": [
            {
                "heading": "Find two numbers",
                "explanation": "They multiply to 6 and add to −5.",
                "latex": "-2 \\times -3 = 6,\\quad -2 + -3 = -5",
                "plain": "−2 × −3 = 6, −2 + −3 = −5",
            },
            {
                "heading": "Factorise",
                "explanation": "Write the quadratic as a product.",
                "latex": "(x-2)(x-3)=0",
                "plain": "(x − 2)(x − 3) = 0",
            },
            {
                "heading": "Solve each factor",
                "explanation": "A product is zero only when one factor is zero.",
                "latex": "x = 2 \\text{ or } x = 3",
                "plain": "x = 2 or x = 3",
            },
        ],
        "final_answer": {"latex": "x = 2,\\ 3", "plain": "x = 2, 3", "explanation": "Both values satisfy the equation."},
        "work_check": {
            "has_student_work": True,
            "verdict": "correct",
            "summary": "The factorisation is correct.",
            "mistakes": [],
        },
        "key_ideas": ["If ab = 0 then a = 0 or b = 0.", "Check answers by substituting them back."],
        "practice": [
            {"latex": "x^2 - 7x + 12 = 0", "plain": "x² − 7x + 12 = 0", "answer": "x = 3, 4"},
            {"latex": "x^2 + x - 6 = 0", "plain": "x² + x − 6 = 0", "answer": "x = 2, −3"},
        ],
    }
