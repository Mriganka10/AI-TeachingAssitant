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
