"""Quality checks done by code (framework, "Set A: the tool checks the report").

The framework marks A3, A7, A8, A15, A17 and A18, and parts of A1, A4, A14 and A16, as code
checks. These run here; the reviewer agent gets the results and may not overrule a failure.
A18 (similarity) needs an external checker, so it is reported as not run, with what to do.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from app.agents.deep_research.prompts import BANNED_PHRASES

EVIDENCE_REF = re.compile(r"\[(E\d+)(?:\s*[,;]\s*(E\d+))*\]")
EVIDENCE_ID = re.compile(r"\bE\d+\b")
# Labels such as RQ1, O2, E12, A3, Q4, F1 and "Part 7" are not figures.
_LABELS = re.compile(r"\b(?:RQ|O|E|A|B|Q|F|S|P)\d+\b|\bparts?\s+\d+(?:\s*(?:and|to|,)\s*\d+)*", re.IGNORECASE)
_NUMBER = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?![\w])")


def _strings(value) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def part_texts(report: dict) -> dict[int, str]:
    """The report's text per part (1-12), for comparison and scanning."""
    def text(*values) -> str:
        return "\n".join(s for value in values for s in _strings(value))

    r = report or {}
    return {
        1: text(r.get("title"), r.get("keywords"), r.get("executive_summary")),
        2: text(r.get("problem")),
        3: text(r.get("context")),
        4: text(r.get("needs_text"), r.get("people_affected"), r.get("priority_group")),
        5: text(r.get("competitors_text"), r.get("existing_solutions")),
        6: text(r.get("findings"), r.get("discussion")),
        7: text(r.get("recommendations_text"), r.get("recommendations"), r.get("rejected_option"),
                r.get("counter_argument")),
        8: text(r.get("roadmap_text"), r.get("roadmap")),
        9: text(r.get("risks"), r.get("limitations"), r.get("not_found"), r.get("ethics"),
                r.get("further_research"), r.get("data_to_collect")),
        10: text(r.get("literature_review")),
        11: text(r.get("method")),
        12: text(r.get("ai_use_statement")),
    }


def numbers(text: str) -> list[str]:
    """Figures in a text, normalised (commas removed), without labels such as RQ1 or Part 7."""
    cleaned = EVIDENCE_REF.sub(" ", _LABELS.sub(" ", text or ""))
    found = []
    for match in _NUMBER.finditer(cleaned):
        value = match.group(1).replace(",", "")
        if "." in value:
            value = value.rstrip("0").rstrip(".")
        found.append(value)
    return found


def _significant(value: str) -> bool:
    """Figures worth checking: two or more digits, or a decimal. Single digits (scores, counts
    such as "three") are left to the reviewer."""
    return len(value.replace(".", "")) >= 2 or "." in value


def cited_ids(text: str) -> set[str]:
    ids: set[str] = set()
    for match in EVIDENCE_REF.finditer(text or ""):
        ids.update(EVIDENCE_ID.findall(match.group(0)))
    return ids


def report_cited_ids(report: dict) -> set[str]:
    ids = set()
    for text in part_texts(report).values():
        ids |= cited_ids(text)
    for item in _id_lists(report):
        ids |= set(item)
    return ids


def _id_lists(report: dict) -> Iterable[list[str]]:
    for key in ("people_affected", "existing_solutions", "findings", "recommendations"):
        for row in report.get(key) or []:
            yield [i for i in row.get("evidence_ids") or [] if isinstance(i, str)]
    for study in (report.get("literature_review") or {}).get("studies") or []:
        if study.get("evidence_id"):
            yield [study["evidence_id"]]


def _normalise(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("\u00a0", " ")).strip().lower()


TRACKING_PARAMS = re.compile(r"^(utm_|gclid$|fbclid$|mc_|ref$|ref_src$|amp$)")


def url_key(url: str) -> str:
    """A web address reduced to what identifies the page: no scheme, "www.", "#anchor", tracking
    codes or trailing slash, and the host in lower case. "http://www.Example.com/a/?utm_source=x#top"
    and "https://example.com/a" give the same key."""
    from urllib.parse import parse_qsl, urlencode, urlsplit

    url = (url or "").strip()
    if not url:
        return ""
    if "://" not in url:
        url = "https://" + url
    parts = urlsplit(url)
    host = parts.netloc.lower().removeprefix("www.").removeprefix("m.")
    path = parts.path.rstrip("/")
    query = urlencode(sorted((k, v) for k, v in parse_qsl(parts.query) if not TRACKING_PARAMS.match(k.lower())))
    return host + path + ("?" + query if query else "")


def verify_evidence(items: list[dict], *, pages: dict[str, dict], cited: dict[str, list[str]],
                    files: dict[str, str]) -> tuple[list[dict], list[dict]]:
    """(kept, dropped). An item is kept only if its page was really returned by the search (or it
    comes from a student file). Each kept item records whether its quoted passage was found in
    what Claude cited from that page (or in the file).

    The page is found by its address with small differences allowed (http/https, "www.",
    anchors, tracking codes, trailing slash). If the address still does not match, the item is
    kept when its quoted passage is one Claude cited from a page the search returned (that page's
    address is then used)."""
    kept, dropped = [], []
    by_key: dict[str, str] = {}
    for real in pages:
        by_key.setdefault(url_key(real), real)
    cited_norm = {real: [_normalise(p) for p in passages if p] for real, passages in cited.items()}

    def quoted_on(real: str, quote: str) -> bool:
        return bool(quote) and any(quote[:120] in p or p[:120] in quote for p in cited_norm.get(real, []))

    for item in items:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        quote = _normalise(item.get("source_text"))
        if url.startswith("file:"):
            text = _normalise(files.get(url[5:], ""))
            if not text:
                dropped.append({**item, "drop_reason": "file not found"})
                continue
            kept.append({**item, "source": "file", "quote_verified": bool(quote) and quote[:200] in text})
            continue
        real = pages.get(url) and url or by_key.get(url_key(url))
        if not real and quote:
            real = next((page for page in cited_norm if quoted_on(page, quote)), None)
        if not real:
            dropped.append({**item, "drop_reason": "page not among the search results"})
            continue
        kept.append({**item, "url": real, "source": "web", "quote_verified": quoted_on(real, quote),
                     "page_title": pages.get(real, {}).get("title", "")})
    return kept, dropped


def _ok(proof: str) -> dict:
    return {"answer": "yes", "proof": proof, "problem": ""}


def _fail(problem: str, proof: str = "") -> dict:
    return {"answer": "no", "proof": proof, "problem": problem}


def _check_numbers(report: dict, evidence: dict[str, dict]) -> dict:
    problems = []
    checked = 0
    for part, text in part_texts(report).items():
        for sentence in re.split(r"(?<=[.!?;])\s+|\n", text):
            ids = cited_ids(sentence)
            if not ids:
                continue
            figures = [n for n in numbers(sentence) if _significant(n)]
            if not figures:
                continue
            allowed: set[str] = set()
            for eid in ids:
                item = evidence.get(eid)
                if item:
                    allowed.update(numbers(" ".join(str(item.get(k) or "") for k in
                                                    ("claim", "source_text", "date", "title"))))
            sums = set()
            values = [float(v) for v in allowed if v.replace(".", "", 1).isdigit()]
            for a in values:
                for b in values:
                    sums.update({f"{a + b:g}", f"{abs(a - b):g}", f"{round(a + b, 2):g}", f"{round(abs(a - b), 2):g}"})
            for figure in figures:
                checked += 1
                if figure not in allowed and f"{float(figure):g}" not in sums:
                    problems.append(f"Part {part}: {figure} is not in the source text of {', '.join(sorted(ids))}")
    for eid, item in evidence.items():
        if item.get("source") == "web" and not item.get("quote_verified"):
            continue  # the quote itself could not be matched; A4 reports that
        claim_figures = [n for n in numbers(item.get("claim", "")) if _significant(n)]
        source_figures = set(numbers(" ".join(str(item.get(k) or "") for k in ("source_text", "date", "title"))))
        for figure in claim_figures:
            checked += 1
            if figure not in source_figures:
                problems.append(f"{eid}: the claim says {figure}, which its source text does not")
    if problems:
        return _fail("; ".join(problems[:8]) + (f" (and {len(problems) - 8} more)" if len(problems) > 8 else ""),
                     f"{checked} figures checked")
    return _ok(f"{checked} cited figures match their source text")


def _check_references(report: dict, evidence: dict[str, dict]) -> dict:
    cited = report_cited_ids(report)
    missing = sorted(cited - set(evidence), key=lambda x: int(x[1:]))
    unverified = sorted((eid for eid in cited & set(evidence)
                         if evidence[eid].get("source") == "web" and not evidence[eid].get("quote_verified")),
                        key=lambda x: int(x[1:]))
    if missing:
        return _fail(f"Cited but not in the evidence log: {', '.join(missing)}")
    if not cited:
        return _fail("The report cites no evidence.")
    note = f"{len(cited)} cited items, all found by the search or in student files"
    if unverified:
        return {"answer": "yes", "proof": note,
                "problem": f"Quote not matched to the cited passage (reviewer to confirm): {', '.join(unverified[:10])}"}
    return _ok(note)


_EXPR = re.compile(r"(\d[\d,]*(?:\.\d+)?%?(?:\s*[×x*]\s*\d[\d,]*(?:\.\d+)?%?)+)\s*=\s*(\d[\d,]*(?:\.\d+)?%?)")


def _value(token: str) -> float:
    token = token.strip().replace(",", "")
    return float(token[:-1]) / 100 if token.endswith("%") else float(token)


def _check_sums(report: dict) -> dict:
    problems, checked = [], 0
    for rec in report.get("recommendations") or []:
        scores = rec.get("scores") or {}
        for key in ("value", "feasibility", "return_or_impact"):
            score = scores.get(key)
            if not isinstance(score, int) or not 1 <= score <= 5:
                problems.append(f"{rec.get('idea', 'An idea')}: {key} score {score!r} is not 1 to 5")
        case = rec.get("business_case") or {}
        for text in [case.get("result", ""), *(case.get("assumptions") or [])]:
            for match in _EXPR.finditer(str(text)):
                checked += 1
                factors = re.split(r"\s*[×x*]\s*", match.group(1))
                product = 1.0
                for factor in factors:
                    product *= _value(factor)
                expected = _value(match.group(2))
                if expected and abs(product - expected) / abs(expected) > 0.01:
                    problems.append(f"{match.group(0)} does not add up (it gives {product:,.2f})")
    if problems:
        return _fail("; ".join(problems[:6]), f"{checked} sums recalculated")
    return _ok(f"{checked} business-case sums recalculated; all scores are 1 to 5")


def _check_grade_c(report: dict, evidence: dict[str, dict]) -> dict:
    problems = []
    for finding in report.get("findings") or []:
        ids = [i for i in finding.get("evidence_ids") or [] if i in evidence]
        if (not ids or all(evidence[i].get("grade") == "C" for i in ids)) and finding.get("confidence") != "low":
            basis = "no evidence" if not ids else "grade C sources only"
            problems.append(f"{finding.get('rq_id', 'A finding')} rests on {basis} but is marked {finding.get('confidence')}")
    return _fail("; ".join(problems)) if problems else _ok("Findings on grade C or no evidence are marked low")


def _check_phrases(report: dict, voice: str) -> dict:
    text = " ".join(part_texts(report).values()).lower()
    found = [p for p in BANNED_PHRASES if re.search(r"\b" + re.escape(p) + r"\b", text)]
    if "\u2014" in text:
        found.append("em dash (\u2014)")
    if not voice:
        return _fail("No expert voice was set.")
    return _fail(f"Banned phrases left: {', '.join(found)}") if found else _ok(f"No banned phrase; voice {voice}")


def _check_unchanged(before: dict, after: dict, allowed_parts: set[int]) -> dict:
    old, new = part_texts(before), part_texts(after)
    problems = []
    for part in range(1, 13):
        if part in allowed_parts:
            continue
        if sorted(numbers(old[part])) != sorted(numbers(new[part])):
            problems.append(f"Part {part}: numbers changed")
        if cited_ids(old[part]) != cited_ids(new[part]):
            problems.append(f"Part {part}: evidence IDs changed")
    old_conf = [f.get("confidence") for f in before.get("findings") or []]
    new_conf = [f.get("confidence") for f in after.get("findings") or []]
    if 6 not in allowed_parts and old_conf != new_conf:
        problems.append("Confidence levels in part 6 changed")
    return _fail("; ".join(problems)) if problems else _ok("Numbers, evidence IDs and confidence levels unchanged")


def run(report: dict, *, evidence_log: list[dict], outcomes: list[dict], project_type: str,
        student_data: bool, voice: str, before: dict | None = None,
        allowed_parts: Iterable[int] = ()) -> dict[str, dict]:
    """Results of the code checks, by check id."""
    evidence = {item["id"]: item for item in evidence_log if item.get("id")}
    results: dict[str, dict] = {}

    reported = {o.get("id"): o for o in (report.get("problem") or {}).get("expected_outcomes") or []}
    problems = []
    for outcome in outcomes:
        item = reported.get(outcome.get("id"))
        if not item:
            problems.append(f"{outcome.get('id')} is not in the outcome table")
        elif item.get("status") != "needs_data" and not item.get("answered_in"):
            problems.append(f"{outcome.get('id')} has no part that answers it")
    results["A1"] = _fail("; ".join(problems)) if problems else _ok(f"{len(outcomes)} outcomes mapped to parts")
    results["A3"] = _check_numbers(report, evidence)
    results["A4"] = _check_references(report, evidence)

    problems = []
    if project_type in ("field_research", "company_data") and not student_data and not report.get("data_to_collect"):
        problems.append("No student data was uploaded, but nothing is listed as data to collect")
    for row in report.get("people_affected") or []:
        if not row.get("hypothesis") and not row.get("evidence_ids"):
            problems.append(f"Needs of {row.get('group', 'a group')} are stated as fact without evidence")
    results["A7"] = _fail("; ".join(problems)) if problems else _ok("Results come only from cited sources or student data")
    results["A8"] = _check_sums(report)

    problems = []
    if not report.get("limitations"):
        problems.append("No limitations")
    statement = report.get("ai_use_statement") or ""
    if len(statement) < 60 or not re.search(r"claude|anthropic|\bai\b", statement, re.IGNORECASE):
        problems.append("The AI use statement is missing or incomplete")
    results["A14"] = _fail("; ".join(problems)) if problems else _ok("Limitations and AI use statement present")
    results["A15"] = _check_grade_c(report, evidence)
    results["A16"] = _check_phrases(report, voice)
    if before is not None:
        results["A17"] = _check_unchanged(before, report, set(allowed_parts))
    results["A18"] = {"answer": "not_run", "proof": "",
                      "problem": "Similarity is not checked here. Run your institute's checker before you "
                                 "submit (UGC treats up to 10% as minor)."}
    return results
