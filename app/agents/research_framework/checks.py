"""Quality checks done by code. No AI model is used here."""
import ast
import copy
import json
import math
import operator
import re
from collections import Counter
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).parent
CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))

REF = re.compile(r"\[(E\d+|C\d+|S|J)\]")
SCALE = {"lakh crore": 1e12, "crore": 1e7, "lakh": 1e5, "trillion": 1e12,
         "billion": 1e9, "million": 1e6}
NUMBER = re.compile(
    r"(?<![\w.])[₹$€£]?\s?(\d[\d,]*(?:\.\d+)?)"
    r"(?:\s*(%|per cent|percent|lakh crore|crore|lakh|trillion|billion|million)(?!\w))?",
    re.I)
MONTHS = ("January|February|March|April|May|June|July|August|September|"
          "October|November|December")
# Numbers that are names or dates, not figures to verify.
NOT_FIGURES = re.compile(
    r"\b(?:Part|Parts|Table|Figure|Option|Section|Phase|Stage|Tier|Question|Step|Q|H|FY|RQ|O|T)"
    r"\s?\d+(?:\.\d+)*(?:\s?FY\s?\d+)?\b"
    rf"|\b\d{{1,2}}\s(?:{MONTHS})\b|\b(?:{MONTHS})\s\d{{1,2}}\b"
    r"|\b(?:19|20)\d{2}(?:[-–]\d{2,4})?\b(?!\s*(?:%|per cent|crore|lakh|million|billion|trillion))",
    re.I)


# ---------- helpers ----------

def walk(obj, path=""):
    """Yield (path, text) for every string in a report."""
    if isinstance(obj, str):
        yield path, obj
    elif isinstance(obj, dict):
        for key, value in obj.items():
            yield from walk(value, f"{path}.{key}" if path else key)
    elif isinstance(obj, list):
        for i, value in enumerate(obj):
            yield from walk(value, f"{path}[{i}]")


def _steps(path):
    return [int(p[1:-1]) if p.startswith("[") else p
            for p in re.findall(r"[^.\[\]]+|\[\d+\]", path)]


def get_path(obj, path):
    for step in _steps(path):
        obj = obj[step]
    return obj


def set_path(obj, path, value):
    steps = _steps(path)
    for step in steps[:-1]:
        obj = obj[step]
    obj[steps[-1]] = value


def sentences(text):
    parts = re.split(r"(?<=[.!?])\s+(?=[\"“‘'(\[]?[A-Z0-9₹$])", text.strip())
    out = []
    for part in parts:   # join pieces split after "et al." or an initial
        if out and re.search(r"(?:\bet al|\bvs|\bno|\bRs|\b[A-Z])\.$", out[-1]):
            out[-1] += " " + part
        elif part:
            out.append(part)
    return out


def numbers(text):
    """Return [(value, unit, decimals, original text)]."""
    clean = NOT_FIGURES.sub(" ", REF.sub(" ", text))
    found = []
    for match in NUMBER.finditer(clean):
        raw = match.group(1).rstrip(",")
        unit = (match.group(2) or "").lower()
        unit = "%" if unit in ("per cent", "percent") else unit
        decimals = len(raw.split(".")[1]) if "." in raw else 0
        found.append((float(raw.replace(",", "")), unit, decimals, match.group(0).strip()))
    return found


def _same(claimed, source):
    """True if a figure equals the source figure, allowing for rounding."""
    value, unit, decimals, _ = claimed
    other, other_unit = source[0], source[1]
    if (unit == "%") != (other_unit == "%") and "" not in (unit, other_unit):
        return False
    options = {other}
    if unit in SCALE and other_unit in SCALE:
        options = {other * SCALE[other_unit] / SCALE[unit]}
    return any(math.isclose(value, o, rel_tol=1e-9)
               or abs(value - o) <= 0.5 * 10 ** -decimals + 1e-9
               and (decimals > 0 or abs(o) >= 10 or unit)
               for o in options)


def answer(ok, proof="", problem="", fields=(), step=""):
    return {"answer": ok if isinstance(ok, str) else ("yes" if ok else "no"),
            "proof": proof, "problem": problem,
            "fields": sorted({re.split(r"[.\[]", f)[0] for f in fields}),
            "fix_step": "" if ok is True else step}


# ---------- calculations (A8) ----------

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.Pow: operator.pow,
        ast.USub: operator.neg, ast.UAdd: operator.pos}


def safe_eval(formula, names):
    def run(node):
        if isinstance(node, ast.Expression):
            return run(node.body)
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return node.value
        if isinstance(node, ast.Name) and node.id in names:
            return names[node.id]
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            left, right = run(node.left), run(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > 100:
                raise ValueError("power too large")
            return _OPS[type(node.op)](left, right)
        if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](run(node.operand))
        raise ValueError(f"not allowed in a formula: {ast.dump(node)[:60]}")
    if len(formula) > 300:
        raise ValueError("formula too long")
    result = run(ast.parse(formula, mode="eval"))
    if isinstance(result, complex) or not math.isfinite(result):
        raise ValueError("result is not a real number")
    return result


def calculate(analysis, evidence, student_text=""):
    """Work out every calculation. Returns (results, problems)."""
    by_id = {e["id"]: e for e in evidence}
    results, problems = {}, []
    for calc in analysis.get("calculations", []):
        cid, names = calc["id"], {}
        try:
            for item in calc["inputs"]:
                origin = item["from"]
                if origin.startswith("C"):
                    if origin not in results:
                        raise ValueError(f"{origin} must be calculated earlier")
                    names[item["name"]] = results[origin]["raw"]
                    continue
                if "value" not in item:
                    raise ValueError(f"input {item['name']} has no value")
                value = item["value"]
                names[item["name"]] = value
                if origin == "J":
                    continue
                if origin == "S":
                    text = student_text
                elif origin in by_id:
                    text = by_id[origin]["source_text"]
                else:
                    raise ValueError(f"unknown source {origin}")
                # A ratio input such as 0.13 may appear as 13% in the source.
                found = [n[0] for n in numbers(text)]
                if not any(math.isclose(value, f, rel_tol=1e-9)
                           or math.isclose(value * 100, f, rel_tol=1e-9) for f in found):
                    raise ValueError(f"{value} is not in the text of {origin}")
            raw = safe_eval(calc["formula"], names)
            results[cid] = {"raw": raw, "value": round(raw, calc["decimals"]),
                            "unit": calc["unit"], "label": calc["label"],
                            "decimals": calc["decimals"],
                            "judgement": any(i["from"] == "J" for i in calc["inputs"])}
        except (ValueError, ZeroDivisionError, SyntaxError, OverflowError, KeyError) as err:
            problems.append(f"{cid}: {err}")
    return results, problems


def indian_format(value, decimals=0):
    sign = "-" if value < 0 else ""
    whole, _, part = f"{abs(value):.{decimals}f}".partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        head = re.sub(r"(?<=\d)(?=(?:\d\d)+$)", ",", head)
        whole = f"{head},{tail}"
    return sign + whole + (f".{part}" if part else "")


def fill_tables(analysis, results):
    """Replace '=C3' cells with the calculated value."""
    tables, problems = copy.deepcopy(analysis.get("tables", [])), []
    for table in tables:
        for row in table["rows"]:
            if len(row) != len(table["columns"]):
                problems.append(f"{table['id']}: a row has {len(row)} cells, not {len(table['columns'])}")
            for i, cell in enumerate(row):
                match = re.fullmatch(r"=\s*(C\d+)", cell.strip())
                if match and match.group(1) in results:
                    r = results[match.group(1)]
                    unit = "%" if r["unit"] == "%" else ""
                    row[i] = f"{indian_format(r['value'], r['decimals'])}{unit} [{match.group(1)}]"
                elif match:
                    problems.append(f"{table['id']}: {match.group(1)} has no result")
    return tables, problems


# ---------- report checks ----------

def check_numbers(report, tables, evidence, results, student_text=""):
    """A3: every figure has a reference and matches it."""
    by_id = {e["id"]: e for e in evidence}
    problems, fields, checked = [], [], 0
    # Figures that repeat the student's own question need no reference.
    own_words = re.compile(r"^(title|keywords|problem\.(main_question|scope|research_questions|expected_outcomes))")
    # Findings and studies name their evidence in a separate field.
    implied = {f"findings[{i}]": f["evidence_ids"] for i, f in enumerate(report.get("findings", []))}
    implied |= {f"literature_review.studies[{i}]": [s["evidence_id"]] for i, s in
                enumerate(report.get("literature_review", {}).get("studies", []))}
    items = [(p, s) for p, t in walk(report) for s in sentences(t)]
    items += [(f"tables.{t['id']}", c) for t in tables for r in t["rows"] for c in r]
    for path, text in items:
        figures = numbers(text)
        if not figures or own_words.match(path):
            continue
        refs = REF.findall(text) + implied.get(path.rsplit(".", 1)[0], [])
        if not refs:
            problems.append(f"{path}: figure without a reference: {text[:90]}")
            fields.append(path)
            continue
        sources = []
        for ref in refs:
            if ref == "S":
                sources += numbers(student_text)
            elif ref in by_id:
                sources += numbers(by_id[ref]["source_text"])
            elif ref in results:
                sources.append((results[ref]["value"], "", 0, ""))
        for figure in figures:
            checked += 1
            if not any(_same(figure, s) for s in sources) and "J" not in refs:
                problems.append(f"{path}: {figure[3]} is not in {', '.join(refs)}")
                fields.append(path)
    return answer(not problems, f"{checked} figures checked", "; ".join(problems[:8]), fields, "writer")


def check_references(report, tables, evidence, results, link_ok=None):
    """A4, code part: every reference exists and every link opens."""
    known = {e["id"] for e in evidence} | set(results) | {"S", "J"}
    text = json.dumps([report, tables], ensure_ascii=False)
    used = set(REF.findall(text)) | {i for f in report["findings"] for i in f["evidence_ids"]}
    used |= {s["evidence_id"] for s in report["literature_review"]["studies"]}
    problems = [f"unknown reference {r}" for r in sorted(used - known)]
    if link_ok:
        problems += [f"{e['id']}: link does not open" for e in evidence
                     if e["id"] in used and not link_ok(e["url"])]
    elif not problems:
        return answer("cannot_tell", problem="no link checker is connected")
    return answer(not problems, f"{len(used)} references", "; ".join(problems[:8]), [], "writer")


def is_regulator(url, domains=None):
    host = (urlparse(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in domains or CONFIG["regulator_domains"])


def check_rules(report, evidence):
    """A5, code part: cited rules come from the regulator's own site."""
    text = json.dumps(report, ensure_ascii=False)
    bad = [e["id"] for e in evidence
           if e["is_rule"] and not e["regulator_text"] and f"[{e['id']}]" in text]
    return answer(not bad, "all cited rules are regulator text",
                  f"rule not taken from the regulator: {', '.join(bad)}", [], "researcher")


def check_data_claims(report):
    """A7: survey, interview and test claims carry a source."""
    pattern = re.compile(r"\b(respondents?|interviewees?|(?:we|this report|the author|the team) "
                         r"(?:surveyed|interviewed|tested)|our (?:survey|interviews?|test))\b", re.I)
    bad = [(p, s) for p, t in walk(report) for s in sentences(t)
           if pattern.search(s) and not re.search(r"\[(?:S|E\d+)\]", s)
           and not re.search(r"to be collected|\bno\b|\bnot\b|should|would|could|plan", s, re.I)]
    return answer(not bad, "no unsupported data claims",
                  "; ".join(s[:90] for _, s in bad[:5]), [p for p, _ in bad], "writer")


def check_confidence(report, evidence):
    """A15: findings resting on grade C alone are marked low."""
    grade = {e["id"]: e["grade"] for e in evidence}
    bad = [f["rq_id"] for f in report["findings"]
           if f["confidence"] != "low" and not any(grade.get(i) in ("A", "B") for i in f["evidence_ids"])]
    return answer(not bad, "confidence matches source grades",
                  f"should be low: {', '.join(bad)}", ["findings"] if bad else [], "analyst")


def check_complete(report, brief):
    """A1 and A14, code part."""
    problems = []
    listed = {o["id"] for o in report["problem"]["expected_outcomes"]}
    problems += [f"{o['id']} is not in the outcomes table" for o in brief["outcomes"] if o["id"] not in listed]
    delivered = {d for r in report["recommendations"] for d in r["delivers"]}
    problems += [f"{d} is delivered but unknown" for d in sorted(delivered - {o["id"] for o in brief["outcomes"]})]
    answered = {f["rq_id"] for f in report["findings"]}
    problems += [f"{q['id']} has no finding" for q in brief["research_questions"] if q["id"] not in answered]
    if not report["ethics"].strip():
        problems.append("ethics is empty")
    return answer(not problems, "outcomes, questions and limits present", "; ".join(problems),
                  ["problem", "findings"] if problems else [], "writer")


def word_count(report):
    skip = {"title", "keywords"}
    return sum(len(REF.sub("", t).split()) for p, t in walk(report)
               if re.split(r"[.\[]", p)[0] not in skip)


def flag_sentences(report, limit=45):
    """Sentences the editor should look at in standard mode."""
    flagged = []
    for path, text in walk(report):
        parts = sentences(text)
        for i, s in enumerate(parts):
            low = s.lower().replace("’", "'")
            hits = [b for b in CONFIG["banned_phrases"] if re.search(rf"\b{re.escape(b)}\b", low)]
            if len(s.split()) > limit:
                hits.append("long sentence")
            if hits:
                flagged.append({"field": path, "why": hits, "sentence": s,
                                "before": parts[i - 1] if i else "",
                                "after": parts[i + 1] if i + 1 < len(parts) else ""})
    return flagged


def _fingerprint(text):
    names = re.findall(r"(?<![.!?]\s)(?<!^)\b[A-Z][\w&.-]+", REF.sub("", text))
    return (Counter((n[0], n[1]) for n in numbers(text)), Counter(REF.findall(text)), Counter(names))


def apply_edits(report, edits):
    """A17: apply edits, refusing any that changes a figure, reference or name."""
    new, refused = copy.deepcopy(report), []
    for edit in edits:
        try:
            text = get_path(new, edit["field"])
        except (KeyError, IndexError, TypeError):
            refused.append({**edit, "why": "field not found"})
            continue
        locked = re.search(r"confidence$|scores|status$|evidence_ids|\.id$|_id$", edit["field"])
        if not isinstance(text, str) or locked:
            refused.append({**edit, "why": "this field may not be edited"})
        elif text.count(edit["old_text"]) != 1:
            refused.append({**edit, "why": "old_text must appear exactly once"})
        else:
            changed = text.replace(edit["old_text"], edit["new_text"])
            if _fingerprint(text) != _fingerprint(changed):
                refused.append({**edit, "why": "changes a figure, reference or name"})
            else:
                set_path(new, edit["field"], changed)
    return new, refused


def check_similarity(percent, limit=None):
    """A18. Pass None when no similarity checker is connected."""
    limit = CONFIG["similarity_limit_percent"] if limit is None else limit
    if percent is None:
        return answer("cannot_tell", problem="no similarity checker is connected")
    return answer(percent <= limit, f"{percent}% similar", f"{percent}% is above {limit}%", [], "writer")


def score_outcomes(outcome_match, checklists):
    """A1: work out the percentages in code, not in the model."""
    given = {o["outcome_id"]: o["items"] for o in outcome_match}
    scores, missing = {}, []
    for check in checklists:
        items = given.get(check["outcome_id"], [])
        total = max(len(check["items"]), len(items))
        points = sum(i["score"] for i in items if i["score"] == 0 or i["part"].strip())
        scores[check["outcome_id"]] = round(100 * points / total) if total else 0
        missing += [{"outcome_id": check["outcome_id"], "item": i["item"], "missing": i["missing"],
                     "private_data": i["private_data"]} for i in items if i["score"] < 1]
    return scores, missing


def decide(answers, round_no, waived=()):
    """Turn all answers into one decision."""
    failed = [q for q, a in answers.items() if a["answer"] != "yes" and q not in waived]
    if not failed:
        return "release_to_student", []
    if round_no >= CONFIG["max_fix_rounds"]:
        return "send_to_person", failed
    fixable = [q for q in failed if answers[q]["fix_step"]]
    return ("fix", failed) if fixable else ("send_to_person", failed)
