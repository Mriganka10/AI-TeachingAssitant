"""Test the Deep Research planner on the 20 projects from Queries.xlsx (leave-one-out).

Each project is planned with itself left out of the planner's examples, then the project type
the planner chose is compared with the type the framework gives it (Group 9 should come back
"needs_input", because its problem and expected outcome describe different projects).

Uses Claude when ANTHROPIC_API_KEY is set, otherwise OpenAI (one planner call per project, 20 in
all). Run from the project folder:

    python scripts/eval_deep_research.py            # all 20
    python scripts/eval_deep_research.py 19 5 9     # only these groups

It prints a table and writes data/eval_deep_research.json.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agents.deep_research import examples, pipeline
from app.agents.deep_research.claude_api import DeepResearchError
from app.core.config import settings


def main(groups: list[int]) -> int:
    from app.agents.deep_research.claude_api import provider

    if not provider() or pipeline.is_mock():
        print("Set ANTHROPIC_API_KEY or OPENAI_API_KEY, and LLM_SERVICE_MODE=openai (the default), to run the test set.")
        return 2
    print(f"Planner on {'Claude' if provider() == 'claude' else 'OpenAI'}.\n")
    rows, correct = [], 0
    for item in examples.projects():
        if groups and item["group"] not in groups:
            continue
        project = {"inputs": {"problem_statement": item["problem_statement"], "expected_outcome": item["expected_outcome"],
                              "organisation": item["organisation"], "sector": item["sector"], "level": "MBA",
                              "voice_choice": "auto"},
                   "exclude_example_group": item["group"]}
        started = time.time()
        try:
            plan = pipeline.plan(project)
        except DeepResearchError as exc:
            rows.append({"group": item["group"], "expected": item["expected_type"], "got": f"error: {exc}"})
            print(f"Group {item['group']:>2}: error {exc}")
            continue
        got = "needs_input" if plan.get("status") == "needs_input" else plan.get("project_type", "?")
        ok = got == item["expected_type"]
        correct += ok
        rows.append({"group": item["group"], "expected": item["expected_type"], "got": got, "ok": ok,
                     "status": plan.get("status"), "questions": [q.get("id") for q in plan.get("questions") or []],
                     "outcomes": plan.get("outcomes"), "input_issues": plan.get("input_issues"),
                     "seconds": round(time.time() - started, 1)})
        mark = "ok" if ok else "DIFFERENT"
        print(f"Group {item['group']:>2}: expected {item['expected_type']:<15} got {got:<15} {mark}")
    total = len(rows)
    print(f"\n{correct} of {total} typed as the framework types them.")
    out = Path(settings.data_dir) / "eval_deep_research.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"correct": correct, "total": total, "rows": rows}, indent=1, ensure_ascii=False),
                   encoding="utf-8")
    print(f"Details: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main([int(a) for a in sys.argv[1:]]))
