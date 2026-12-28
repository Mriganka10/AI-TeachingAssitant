"""The 20 MBA group projects from Queries.xlsx: worked examples for the planner, and a test set.

Each project is labelled with the project type the framework gives it (Step 3: desk research,
field research, company data, build; Group 9 needs input because its problem and expected outcome
describe different projects). The planner sees them as examples of how real projects are typed.
`scripts/eval_deep_research.py` runs the planner on each one with that project left out of the
examples (leave-one-out), so the test never grades the planner on an answer it was shown.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

FILE = Path(__file__).with_name("examples.json")


@lru_cache(maxsize=1)
def projects() -> list[dict]:
    return json.loads(FILE.read_text(encoding="utf-8"))["projects"]


def _short(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0] + "…"


def for_prompt(exclude_group: int | None = None) -> list[dict]:
    """Compact examples for the planner's input."""
    return [
        {
            "problem_statement": _short(item["problem_statement"], 220),
            "expected_outcome": _short(item["expected_outcome"], 220),
            "organisation": item["organisation"],
            "sector": item["sector"],
            "project_type": item["expected_type"],
            **({"note": item["note"]} if item.get("note") else {}),
        }
        for item in projects()
        if item["group"] != exclude_group
    ]
