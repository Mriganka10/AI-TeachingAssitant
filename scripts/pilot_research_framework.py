"""Pilot run of the Deep Research framework on problems from Queries.xlsx.

Each problem goes through the whole flow a student would: questions (answered automatically,
AI use allowed), brief confirmed, research, analysis, writing, editing and the final review.
For each problem it prints the status, the project type the planner chose against the type in
the Excel sheet, how fully each expected outcome is covered, open checks, and tokens and cost
per agent. Reports and a JSON summary go to the output folder.

    # Offline, with stand-in replies (no keys, no spending):
    python scripts/pilot_research_framework.py --simulate

    # Live (needs ANTHROPIC_API_KEY and DEEPSEEK_API_KEY, or BRAVE_SEARCH_API_KEY / TAVILY_API_KEY):
    python scripts/pilot_research_framework.py
    python scripts/pilot_research_framework.py --only mahindra --repeat 3   # cost per report

A live run of one problem costs roughly US$0.15-0.35 at the prices in services.PRICES.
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

from app.agents.research_framework.project import AppProject, usage_by_agent
from app.agents.research_framework.render import to_markdown
from app.agents.research_framework.services import (
    ServiceError,
    Web,
    make_call_model,
    make_services,
)

EXAMPLES = ROOT / "app" / "agents" / "deep_research" / "examples.json"
# Rows of Queries.xlsx (as stored in examples.json): Mahindra, Axis, Crisp, PAT, Techblocks, and
# the HDFC row, whose expected outcome does not fit its problem (the planner should stop and ask).
PROBLEMS = {"mahindra": 4, "axis": 18, "crisp": 10, "pat": 14, "techblocks": 2, "hdfc": 8}
AUTO_ANSWER = {"Q4": "Yes, AI-assisted work is allowed with a statement; standard layout; APA 7", "ai_allowed": True}


def run_one(key: str, example: dict, simulate: bool) -> dict:
    if simulate:
        from app.agents.research_framework.simulate import SimModel, SimWeb

        web, call_model = SimWeb(), SimModel()
    else:
        web, call_model = Web(), make_call_model()
    services, web = make_services(web, call_model=call_model)
    inputs = {"problem_statement": example["problem_statement"], "expected_outcome": example["expected_outcome"],
              "organisation": example["organisation"], "sector": example["sector"], "level": "MBA", "voice_samples": ""}
    project = AppProject(services, inputs, web=web)
    started = time.time()
    row = {"problem": key, "organisation": example["organisation"], "excel_type": example["expected_type"]}
    try:
        first = project.start()
        status = first["status"]
        if status == "needs_input":
            row["input_issues"] = [q.get("text", "") for q in first.get("questions") or []] or [first.get("reason", "")]
        if status == "needs_answers":
            status = project.answer(dict(AUTO_ANSWER))["status"]
        if status in ("confirm_brief", "confirmed"):
            project.confirm_brief()
            result = project.run()
            status = result["status"]
            row["open_checks"] = list(result.get("open_checks") or [])
    except (ServiceError, RuntimeError, ValueError) as error:
        row["error"] = str(error)
        status = "error"
    state = project.state
    brief = state.get("brief") or {}
    usage = usage_by_agent(state)
    row.update(
        status=status,
        planner_type=brief.get("project_type", ""),
        type_matches=bool(brief) and brief.get("project_type", "").lower() == example["expected_type"].lower(),
        outcomes=[{"id": key, "percent": percent, "text": next((o.get("text", "") for o in
                   brief.get("outcomes") or [] if isinstance(o, dict) and o.get("id") == key), "")}
                  for key, percent in (state.get("outcome_scores") or {}).items()],
        missing=state.get("missing_items") or [],
        budget_notes=state.get("budget_notes") or [],
        tokens=project.tokens(),
        usage=usage,
        seconds=round(time.time() - started, 1),
    )
    row["_markdown"] = to_markdown(state) if state.get("report") else ""
    return row


def print_row(row: dict) -> None:
    total = row["usage"]["total"]
    print(f"\n{row['organisation']}  ({row['problem']})")
    print(f"  status: {row['status']}   type: {row['planner_type'] or '-'} (Excel: {row['excel_type']})"
          f"{'  MATCH' if row['type_matches'] else ''}")
    if row.get("error"):
        print(f"  error: {row['error']}")
    for issue in row.get("input_issues") or []:
        print(f"  input issue: {issue if isinstance(issue, str) else json.dumps(issue, ensure_ascii=False)}")
    for outcome in row["outcomes"]:
        print(f"  outcome {outcome['id']}: {outcome['percent']}% covered {outcome.get('text', '')[:60]}")
    if row.get("open_checks"):
        print(f"  open checks: {', '.join(row['open_checks'])}")
    for note in row["budget_notes"]:
        print(f"  budget: {note}")
    print(f"  {'agent':11} {'model':18} {'calls':>5} {'input':>8} {'cache rd':>8} {'output':>7} {'tokens':>8} {'cost $':>7}")
    for agent, a in row["usage"]["agents"].items():
        print(f"  {agent:11} {a['model']:18} {a['calls']:5} {a['input']:8} {a['cache_read']:8} {a['output']:7}"
              f" {a['tokens']:8} {a['cost_usd']:7.3f}")
    print(f"  total: {total['tokens']:,} tokens (project.tokens() = {row['tokens']:,}), model ${total['cost_usd'] - total['search_cost_usd']:.3f}"
          f" + {total['searches']} searches ({', '.join(total.get('search_providers') or []) or '-'}"
          f"{', ' + format(total['search_tokens'], ',') + ' search tokens' if total.get('search_tokens') else ''})"
          f" ${total['search_cost_usd']:.3f} = ${total['cost_usd']:.3f}, {row['seconds']} s")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--simulate", action="store_true", help="stand-in replies; no keys, no cost")
    parser.add_argument("--only", nargs="*", choices=sorted(PROBLEMS), help="problems to run (default: all six)")
    parser.add_argument("--repeat", type=int, default=1, help="runs per problem, for an average cost")
    parser.add_argument("--out", default="pilot-output", help="folder for reports and summary.json")
    args = parser.parse_args()

    examples = json.loads(EXAMPLES.read_text(encoding="utf-8"))["projects"]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    for key in args.only or list(PROBLEMS):
        for run in range(1, args.repeat + 1):
            row = run_one(key, examples[PROBLEMS[key]], args.simulate)
            row["run"] = run
            print_row(row)
            markdown = row.pop("_markdown")
            if markdown:
                (out / f"{key}-{run}.md").write_text(markdown, encoding="utf-8")
            rows.append(row)

    print("\nSummary")
    for key in dict.fromkeys(r["problem"] for r in rows):
        mine = [r for r in rows if r["problem"] == key]
        tokens = [r["tokens"] for r in mine]
        costs = [r["usage"]["total"]["cost_usd"] for r in mine]
        print(f"  {key:11} runs {len(mine)}  status {', '.join(sorted({r['status'] for r in mine}))}  "
              f"tokens avg {statistics.mean(tokens):,.0f} (max {max(tokens):,})  cost avg ${statistics.mean(costs):.3f}")
    over = [r for r in rows if r["tokens"] > 100_000]
    print(f"  runs over 100,000 tokens: {len(over)} of {len(rows)}")
    (out / "summary.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"  reports and summary.json written to {out}/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
