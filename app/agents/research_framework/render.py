"""Builds the finished report. Code writes the references, search record,
source counts and AI use statement, so a model cannot invent them."""
import re
from datetime import date

from .checks import REF, indian_format

PARTS = ["Executive summary", "Problem, questions and expected outcomes", "Context",
         "Stakeholder and needs analysis", "Competitors or existing solutions",
         "Findings and discussion", "Recommendations and business case",
         "Roadmap and measures", "Risks, limitations and further research",
         "Literature review", "Method", "References and AI use statement"]
THESIS_ORDER = [1, 2, 10, 11, 3, 4, 5, 6, 7, 8, 9, 12]
MONTHS = ["", "January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]


def _family(author):
    return author.split(",")[0].strip()


def _year(item):
    return (item.get("date") or "")[:4] or "n.d."


def citations(evidence, used):
    """Return ({evidence id: 'Author, 2026a'}, [APA references])."""
    works = {}
    for item in evidence:
        if item["id"] in used:
            works.setdefault(item["url"], {**item, "ids": []})["ids"].append(item["id"])
    groups = {}
    for work in works.values():
        names = [_family(a) for a in work["authors"]] or [work["publisher"]]
        work["short"] = (names[0] if len(names) == 1 else
                         f"{names[0]} & {names[1]}" if len(names) == 2 else f"{names[0]} et al.")
        groups.setdefault((work["short"], _year(work)), []).append(work)
    labels, references = {}, []
    for (short, year), group in groups.items():
        group.sort(key=lambda w: (w.get("date") or "", w["title"]))
        for i, work in enumerate(group):
            suffix = chr(97 + i) if len(group) > 1 else ""
            tag = f"{year}-{suffix}" if suffix and year == "n.d." else year + suffix
            for eid in work["ids"]:
                labels[eid] = f"{short}, {tag}"
            authors = work["authors"] or [work["publisher"]]
            who = (authors[0] if len(authors) == 1 else
                   ", ".join(authors[:-1]) + ", & " + authors[-1])
            bits = (work.get("date") or "").split("-")
            when = tag
            if len(bits) > 1 and not work.get("journal"):
                when += f", {MONTHS[int(bits[1])]}" + (f" {int(bits[2])}" if len(bits) > 2 else "")
            dot = "" if who.endswith(".") else "."
            if work.get("journal"):
                source = f"{work['title']}. *{work['journal']}*"
            else:
                source = f"*{work['title']}*"
                if work["publisher"] and work["publisher"] != who:
                    source += f". {work['publisher']}"
            references.append(f"{who}{dot} ({when}). {source}. {work['url']}")
    return labels, sorted(references, key=str.lower)


def ai_statement(state, today=None):
    models = sorted({r["model"] for r in state["runs"]})
    changes = [c for c in state["change_log"] if c["decision"] == "kept"]
    checked = state.get("person_checks", [])
    text = (f"AI models ({', '.join(models) or 'not recorded'}) planned the research, extracted evidence, analysed it "
            f"and drafted every part of this report between {state['started']} and {today or date.today().isoformat()}. "
            "They suggested the scores, assumptions and recommendations. Code checked figures, sums and references. "
            f"The student asked for {len(changes)} change(s) that were kept. ")
    if checked:
        text += "Checked by a person: " + "; ".join(
            f"{c['name']} ({c['what']}, {c['date']})" for c in checked) + "."
    else:
        text += "No person has yet checked the report against the original sources."
    return text


def _table(columns, rows):
    clean = lambda c: str(c).replace("|", "/").replace("\n", " ")
    lines = ["| " + " | ".join(map(clean, columns)) + " |", "|" + " --- |" * len(columns)]
    return "\n".join(lines + ["| " + " | ".join(map(clean, r)) + " |" for r in rows])


def to_markdown(state, today=None, draft=None):
    """draft: mark the report as a draft (default: until the framework's own final step). One-step
    projects pass False: their report is the result."""
    r, brief, tables = state["report"], state["brief"], state["tables"]
    evidence = state["evidence"]
    order = THESIS_ORDER if brief["layout"] == "thesis" else list(range(1, 13))
    new_no = {old: i + 1 for i, old in enumerate(order)}
    everything = str(r) + str(tables)
    used = {m for m in REF.findall(everything) if m.startswith("E")}
    used |= {i for f in r["findings"] for i in f["evidence_ids"]}
    used |= {s["evidence_id"] for s in r["literature_review"]["studies"]}
    labels, references = citations(evidence, used)
    ordered = sorted(tables, key=lambda t: new_no[t["part"]])
    table_no = {t["id"]: i + 1 for i, t in enumerate(ordered)}

    body = {n: [] for n in range(1, 13)}
    add = lambda n, *blocks: body[n].extend(b for b in blocks if b)
    p = r["problem"]
    add(1, r["executive_summary"])
    add(2, p["situation"], f"**Main question.** {p['main_question']}",
        "\n".join(f"- **{q['id']}.** {q['text']}" for q in p["research_questions"]),
        f"**Scope.** {p['scope']}", f"**Framework.** {p['framework']['name']}: {p['framework']['why_it_fits']}",
        _table(["Expected outcome", "Answered in", "Status"],
               [[f"{o['id']}. {o['text']}", ", ".join(f"Part {n}" for n in o["answered_in"]),
                 o["status"].replace("_", " ")] for o in p["expected_outcomes"]]))
    add(3, r["context"])
    add(4, _table(["Group", "Goal", "Problem today", "Basis"],
                  [[s["group"], s["goal"], s["problem"], s["basis"]] for s in r["stakeholders"]]),
        f"**Priority group: {r['priority_group']['group']}.** {r['priority_group']['reason']}")
    add(5, _table(["Name", "Strength", "Weakness", "Likely next move", "What it means here"],
                  [[c["name"], c["strength"], c["weakness"], c["likely_next_move"], c["meaning_for_plan"]]
                   for c in r["competitors"]]), r["own_position"])
    add(6, _table(["Question", "Finding", "Confidence"],
                  [[f["rq_id"], f["finding"], f"{f['confidence'].capitalize()}: {f['confidence_reason']}"]
                   for f in r["findings"]]),
        r["discussion"], "\n".join(f"- **Sources differ.** {d}" for d in r["source_disagreements"]),
        f"**The strongest objection.** {r['counter_argument']}")
    add(7, _table(["Idea", "Delivers", "Value", "Feasibility", "Return or impact", "Total"],
                  [[x["idea"], ", ".join(x["delivers"]), *x["scores"].values(), sum(x["scores"].values())]
                   for x in r["recommendations"]]),
        "*Scores run from 1 to 5 and are judgement.*",
        *[f"**{x['idea']}.** {x['how_it_works']} {x['business_case']} {x['feasibility']} *Why these scores:* "
          f"{x['score_reasons']}" for x in r["recommendations"]],
        f"**Rejected: {r['rejected_option']['idea']}.** {r['rejected_option']['reason']}")
    add(8, _table(["Phase", "Work", "Owner", "Measure", "Condition to continue"],
                  [[x["phase"], x["work"], x["owner"], x["measure"], x["condition"]] for x in r["roadmap"]]),
        f"**Funding.** {r['funding']}")
    bullets = lambda title, items: f"**{title}**\n\n" + "\n".join(f"- {i}" for i in items) if items else ""
    add(9, _table(["Risk", "Likelihood", "Impact", "Response"],
                  [[x["risk"], x["likelihood"], x["impact"], x["action"]] for x in r["risks"]]),
        bullets("Limitations", r["limitations"]), bullets("Not found", r["not_found"]),
        f"**Ethics.** {r['ethics']}", bullets("Further research", r["further_research"]))
    lit = r["literature_review"]
    add(10, lit["review"], lit["gap"], _table(
        ["Study", "Method and sample", "Finding", "Used in"],
        [[labels.get(s["evidence_id"], s["evidence_id"]), s["method_and_sample"], s["finding"],
          ", ".join(f"Part {n}" for n in s["used_in"])] for s in lit["studies"]]) if lit["studies"] else "")
    urls = {}
    for e in evidence:
        if e["id"] in used:
            urls[e["url"]] = e["grade"]
    add(11, r["method"]["design"], r["method"]["selection"], r["method"]["analysis"],
        f"**Search record.** {len(state['searches_run'])} searches on {state['started']}: "
        + "; ".join(state["searches_run"]) + ".",
        _table(["Grade", "Sources cited"], [[g, list(urls.values()).count(g)] for g in "ABC"]))
    add(12, "\n\n".join(references), f"**AI use statement.** {ai_statement(state, today)}")
    for t in ordered:
        block = f"**Table {table_no[t['id']]}. {t['title']}**\n\n{_table(t['columns'], t['rows'])}"
        body[t["part"]].insert(1 if body[t["part"]] else 0, block)

    out = [f"# {r['title']}", "**Keywords:** " + ", ".join(r["keywords"])]
    if (state["status"] != "final") if draft is None else draft:
        out.insert(1, "> Draft. Not released.")
    for old in order:
        out += [f"## {new_no[old]}. {PARTS[old - 1]}", *body[old]]
    if state.get("tools"):
        out.append("## Appendix")
        out += [f"### {i['name']}\n\n{i['content']}" for i in state["tools"]["items"]]
    text = "\n\n".join(out)
    text = re.sub(r"\bPart (\d+)\b", lambda m: f"Part {new_no.get(int(m.group(1)), m.group(1))}", text)
    text = re.sub(r"\bTable (T\d+)\b", lambda m: f"Table {table_no.get(m.group(1), m.group(1))}", text)

    def cite(match):
        names = list(dict.fromkeys(labels[i] for i in re.findall(r"E\d+", match.group(0)) if i in labels))
        own = " (student data)" if "[S]" in match.group(0) else ""
        return (f" ({'; '.join(sorted(names))})" if names else "") + own
    return re.sub(r"\s*(?:\[(?:E\d+|C\d+|S|J)\]\s?)+(?<!\s)", cite, text)
