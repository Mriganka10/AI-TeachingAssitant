"""Measure Quick Search against the expected outcomes in Queries.xlsx.

Each problem statement is asked as a Quick Search question, exactly as a user would ask it (the
expected outcome is never shown to Quick Search). A separate grader then scores the answer against
the sheet's expected outcome: each outcome counts 1 if the answer covers it fully, 0.5 if partly,
0 if not. The target is an average of 90% or more.

    python scripts/eval_quick_search.py                   # all 20 problems (needs OPENAI_API_KEY)
    python scripts/eval_quick_search.py --only 4 18 10    # some rows (0-19)
    python scripts/eval_quick_search.py --no-check        # without the check, to compare

Results and the answers go to eval-quick-search/ (summary.json and one .md per problem).
Each problem costs one answer, one check (and a revision when needed) and one grading call.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.agents.quick_answer import QuickAnswerError, answer_question, plain_text
from app.core.config import settings

EXAMPLES = ROOT / "app" / "agents" / "deep_research" / "examples.json"
SCORES = {"full": 1.0, "partly": 0.5, "missing": 0.0}

GRADER = """You grade an answer against the outcomes the person asking expected. You did not write it.
Split the expected outcome into its separate outcomes. For each, score:
- full: the answer delivers it specifically, as a specialist would (figures, named options,
  concrete steps where the outcome needs them);
- partly: it is touched on but thin, generic or incomplete;
- missing: it is not there.
Be strict: a heading or a passing mention is not "full". Return JSON only."""

GRADE_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {"outcomes": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "properties": {"outcome": {"type": "string"}, "score": {"type": "string", "enum": list(SCORES)},
                       "reason": {"type": "string"}},
        "required": ["outcome", "score", "reason"]}}},
    "required": ["outcomes"],
}


def question_for(example: dict) -> str:
    """The problem statement as a user would type it, with the organisation when it is not named."""
    problem = example["problem_statement"].strip()
    org = example.get("organisation", "").strip()
    if org and org.lower() not in problem.lower():
        problem = f"{problem} (for {org}, {example.get('sector', '').strip()})".replace(", )", ")")
    return problem


def grade(question: str, expected: str, answer_text: str) -> list[dict]:
    from app.agents.llm import create_openai_client

    client = create_openai_client(api_key=settings.openai_api_key)
    kwargs = {"model": settings.quick_answer_model or settings.openai_model, "instructions": GRADER, "store": False,
              "input": [{"role": "user", "content": [{"type": "input_text", "text": json.dumps(
                  {"question": question, "expected_outcome": expected, "answer": answer_text}, ensure_ascii=False)}]}],
              "max_output_tokens": 3000,
              "text": {"format": {"type": "json_schema", "name": "grade", "schema": GRADE_SCHEMA, "strict": True}}}
    if kwargs["model"].startswith("gpt-5"):
        kwargs["reasoning"] = {"effort": "low"}
    return json.loads(client.responses.create(**kwargs).output_text)["outcomes"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", nargs="*", type=int, help="rows of the sheet to run (0-19)")
    parser.add_argument("--no-check", action="store_true", help="switch off the check before an answer is shown")
    parser.add_argument("--out", default="eval-quick-search")
    args = parser.parse_args()
    if not settings.openai_api_key:
        print("Set OPENAI_API_KEY in .env first: Quick Search runs on OpenAI.")
        return 1
    if args.no_check:
        settings.quick_answer_verify = False

    examples = json.loads(EXAMPLES.read_text(encoding="utf-8"))["projects"]
    rows = args.only if args.only else range(len(examples))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    results = []
    for index in rows:
        example = examples[index]
        question = question_for(example)
        started = time.time()
        try:
            answer, model = answer_question(question, history=[], role="student", use_web_search=True)
        except QuickAnswerError as error:
            print(f"\n[{index}] {example['organisation']}: no answer ({error})")
            results.append({"row": index, "organisation": example["organisation"], "error": str(error)})
            continue
        quality = answer.pop("quality", {})
        text = plain_text(answer)
        outcomes = grade(question, example["expected_outcome"], text)
        percent = round(100 * statistics.mean(SCORES[o["score"]] for o in outcomes)) if outcomes else 0
        row = {"row": index, "organisation": example["organisation"], "question": question,
               "expected_outcome": example["expected_outcome"], "percent": percent, "outcomes": outcomes,
               "check_coverage": quality.get("coverage"), "revised": quality.get("revised", False),
               "wrong_facts": len(quality.get("wrong_facts") or []), "sources": len(answer.get("sources") or []),
               "seconds": round(time.time() - started, 1), "model": model}
        results.append(row)
        (out / f"{index:02d}-{example['organisation'][:30].replace('/', '-')}.md").write_text(
            f"# {question}\n\nExpected outcome: {example['expected_outcome']}\n\nScore: {percent}%\n\n"
            + "\n".join(f"- {o['score']}: {o['outcome']}: {o['reason']}" for o in outcomes)
            + f"\n\n---\n\n{text}\n", encoding="utf-8")
        print(f"\n[{index}] {example['organisation']}: {percent}%  (check said {row['check_coverage']}%, "
              f"revised {row['revised']}, {row['wrong_facts']} fact(s) corrected, {row['sources']} sources, {row['seconds']} s)")
        for o in outcomes:
            print(f"    {o['score']:7} {o['outcome'][:70]}")

    scored = [r["percent"] for r in results if "percent" in r]
    if scored:
        print(f"\nAverage: {statistics.mean(scored):.0f}% over {len(scored)} problems "
              f"(target 90%); {sum(p >= 90 for p in scored)} at 90% or more; lowest {min(scored)}%")
    (out / "summary.json").write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Answers and scores written to {out}/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
