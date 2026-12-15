"""Claim-by-claim evidence check of a manuscript against published literature.

1. Pick the claims worth checking: statistics, findings, causal statements, background facts,
   legal statements; whether the paper already cites a source for each.
2. Search open databases (app.agents.scholarly) with two short queries per claim.
3. Judge each claim against the abstracts that were found: supported, partly supported,
   contradicted, or no evidence found in the open databases. The judge must quote the exact
   sentence it relies on; a quote that is not in the abstract is thrown away, so a verdict can
   never rest on invented evidence.
4. Check the paper's own reference list: is each reference findable, and was any retracted?

The judge is Claude when ANTHROPIC_API_KEY is set, otherwise the OpenAI model. Everything shown
about a source (title, authors, year, journal, DOI, retraction) comes from the databases.
"""

from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any

from app.agents import scholarly
from app.agents.claude import claude_available
from app.agents.claude import structured as judge_structured
from app.agents.manuscript import Manuscript, location_label
from app.agents.structured import INTEGER, STRING, strict_object, structured_call
from app.core.config import settings

logger = logging.getLogger(__name__)

VERDICTS = ("supported", "partly_supported", "contradicted", "no_evidence_found")
VERDICT_LABELS = {
    "supported": "Supported",
    "partly_supported": "Partly supported",
    "contradicted": "Contradicted",
    "no_evidence_found": "No evidence found",
}
KINDS = ("statistic", "finding", "causal", "definition", "background", "legal", "other")

CLAIMS_SCHEMA = strict_object({
    "claims": {"type": "array", "items": strict_object({
        "location": STRING,
        "claim": STRING,
        "kind": {"type": "string", "enum": list(KINDS)},
        "cited_in_paper": {"type": "boolean"},
        "queries": {"type": "array", "items": STRING},
    })},
})

CLAIMS_SYSTEM = """
You pick the factual claims in a research manuscript that a careful reviewer would check against
the published literature. Choose claims from the introduction, background, discussion and
conclusions (statistics, prevalence figures, established findings, causal statements, definitions,
legal or policy statements), plus the paper's headline result if it can be compared with earlier
work. Skip the paper's own new measurements, methods descriptions, and opinions.

For each claim give: location (the paragraph ID, e.g. S2.P3), the claim as one self-contained
sentence close to the paper's wording, its kind, whether the paper cites a source for it at that
point, and two short English search queries (4 to 8 keywords each, no quotes or operators) that
would find papers about it. Return at most the requested number of claims, most important first.
"""

JUDGE_SCHEMA = strict_object({
    "results": {"type": "array", "items": strict_object({
        "claim_number": INTEGER,
        "verdict": {"type": "string", "enum": list(VERDICTS)},
        "explanation": STRING,
        "suggested_action": STRING,
        "evidence": {"type": "array", "items": strict_object({
            "source": STRING,
            "quote": STRING,
            "relation": {"type": "string", "enum": ["supports", "partly_supports", "contradicts"]},
        })},
    })},
})

JUDGE_SYSTEM = """
You are a meticulous research fact-checker. For each numbered claim you get the abstracts of papers
found in open scholarly databases (sources E1, E2, ...). Decide what those abstracts show:

- supported: at least one abstract clearly states the same thing;
- partly_supported: the abstracts agree in part (different population, size of effect, setting,
  or a weaker version of the claim);
- contradicted: an abstract clearly reports the opposite;
- no_evidence_found: the abstracts do not address the claim. Say this whenever you are unsure.

Rules: judge only from the supplied abstracts, never from memory. For each piece of evidence,
copy one sentence (or a short part of one) exactly, character for character, from that source's
abstract or title into "quote", and give the source ID. Do not paraphrase inside quotes. A source
marked retracted can only be cited as a warning. Keep "explanation" to one or two plain sentences
for the authors. "suggested_action" is one short instruction, e.g. "Cite E2 here.", "Soften to
'in adults'.", "Add a source; none was found in open databases.", or "" if nothing is needed.
"""


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------


def _outline_text(manuscript: Manuscript, limit: int = 90_000) -> list[dict]:
    """Paragraphs with IDs, without the reference list, trimmed to a budget."""
    paragraphs, used = [], 0
    for section in manuscript.sections:
        if section.kind in {"references", "back", "appendix"}:
            continue
        for index, text in enumerate(section.paragraphs, start=1):
            if used + len(text) > limit:
                return paragraphs
            paragraphs.append({"id": f"{section.id}.P{index}", "section": section.heading, "text": text})
            used += len(text)
    return paragraphs


def extract_claims(manuscript: Manuscript, review: dict) -> list[dict]:
    profile = review.get("manuscript_profile") or {}
    task = {
        "title": manuscript.title,
        "discipline": profile.get("discipline"),
        "maximum_claims": settings.research_max_claims,
        "paragraphs": _outline_text(manuscript),
    }
    answer, _ = structured_call(name="claims_to_check", schema=CLAIMS_SCHEMA, instructions=CLAIMS_SYSTEM,
                                task=task, max_output_tokens=8_000,
                                reasoning_effort=settings.research_reasoning_effort)
    claims = []
    for item in answer.get("claims") or []:
        claim = str(item.get("claim") or "").strip()
        if not claim:
            continue
        queries = [str(q).strip() for q in item.get("queries") or [] if str(q).strip()][:2]
        claims.append({
            "location": str(item.get("location") or ""),
            "claim": claim,
            "kind": item.get("kind") if item.get("kind") in KINDS else "other",
            "cited_in_paper": bool(item.get("cited_in_paper")),
            "queries": queries or [claim[:160]],
        })
    return claims[: settings.research_max_claims]


def _normal(text: str) -> str:
    text = str(text or "").replace("’", "'").replace("“", '"').replace("”", '"').replace("–", "-")
    return re.sub(r"\s+", " ", text).strip().casefold()


def quote_in(quote: str, record: scholarly.Record) -> bool:
    """The quote really appears in the source's abstract or title (spacing and case ignored)."""
    wanted = _normal(quote).strip(" .\"'")
    return len(wanted) >= 12 and (wanted in _normal(record.abstract) or wanted in _normal(record.title))


def judge(claims: list[dict], found: list[list[scholarly.Record]]) -> tuple[list[dict], str]:
    """Verdicts for every claim, in batches; evidence keeps only verbatim quotes."""
    results: list[dict] = [{} for _ in claims]
    model = ""
    batch = 5
    for start in range(0, len(claims), batch):
        chunk = list(range(start, min(start + batch, len(claims))))
        task = {"claims": []}
        for number, index in enumerate(chunk, start=1):
            sources = [{
                "id": f"E{position}",
                "title": record.title,
                "year": record.year,
                "venue": record.venue,
                "retracted": record.retracted,
                "abstract": record.abstract[:1_600],
            } for position, record in enumerate(found[index], start=1)]
            task["claims"].append({"claim_number": number, "claim": claims[index]["claim"], "sources": sources})
        try:
            answer, model = judge_structured(name="claim_verdicts", schema=JUDGE_SCHEMA,
                                             instructions=JUDGE_SYSTEM, task=task, max_tokens=8_000)
        except Exception as exc:  # noqa: BLE001 - leave these claims unjudged rather than fail the review
            logger.warning("Claim judging failed for a batch: %s", exc)
            continue
        for result in answer.get("results") or []:
            number = int(result.get("claim_number") or 0)
            if 1 <= number <= len(chunk):
                results[chunk[number - 1]] = result
    return results, model


def _evidence_entries(result: dict, records: list[scholarly.Record]) -> list[dict]:
    entries = []
    for item in result.get("evidence") or []:
        match = re.fullmatch(r"E(\d+)", str(item.get("source") or "").strip())
        if not match or not 1 <= int(match.group(1)) <= len(records):
            continue
        record = records[int(match.group(1)) - 1]
        quote = str(item.get("quote") or "").strip()
        if not quote_in(quote, record):
            continue  # an invented or altered quote is never shown
        entries.append({**record.to_dict(), "quote": quote,
                        "relation": item.get("relation") if item.get("relation") in
                        {"supports", "partly_supports", "contradicts"} else "supports"})
    return entries


def _final_verdict(verdict: str, evidence: list[dict]) -> str:
    """A verdict must rest on kept evidence; otherwise it falls back to "no evidence found"."""
    if verdict not in VERDICTS:
        return "no_evidence_found"
    live = [item for item in evidence if not item.get("retracted")]
    if verdict == "supported" and not any(i["relation"] == "supports" for i in live):
        return "partly_supported" if any(i["relation"] == "partly_supports" for i in live) else "no_evidence_found"
    if verdict == "partly_supported" and not any(i["relation"] in {"supports", "partly_supports"} for i in live):
        return "no_evidence_found"
    if verdict == "contradicted" and not any(i["relation"] == "contradicts" for i in live):
        return "no_evidence_found"
    return verdict


# ---------------------------------------------------------------------------
# Reference list
# ---------------------------------------------------------------------------

_DOI = re.compile(r"10\.\d{4,9}/[^\s\"<>]+", re.IGNORECASE)


def _reference_title_guess(entry: str) -> str:
    """The likeliest title in a reference string (the longest sentence-like part)."""
    text = re.sub(r"^\s*(\[\d+\]|\d+\.)\s*", "", entry)
    quoted = re.search(r"[“\"]([^”\"]{15,300})[”\"]", text)
    if quoted:
        return quoted.group(1)
    parts = [p.strip() for p in re.split(r"(?<=[.?!])\s+", text) if len(p.strip()) > 20]
    parts = [p for p in parts if not re.match(r"^[A-Z][a-z]+,\s+[A-Z]\.", p)]  # skip author runs
    return max(parts, key=len) if parts else text[:200]


def check_references(manuscript: Manuscript) -> dict:
    """Find each listed reference in Crossref/OpenAlex; flag retracted works and unfindable ones."""
    section = next((s for s in manuscript.sections if s.kind == "references"), None)
    entries = [p for p in (section.paragraphs if section else []) if len(p.strip()) > 25]
    entries = entries[: settings.research_max_reference_checks]

    def one(entry: str) -> dict:
        try:
            doi = _DOI.search(entry)
            record = scholarly.openalex_by_doi(doi.group(0).rstrip(".,;)").lower()) if doi else None
            if record is None:
                title = _reference_title_guess(entry)
                candidates = scholarly.search_openalex(title, limit=3)
                record = next((c for c in candidates if _title_in(c.title, entry)), None)
            if record is None:
                return {"entry": entry, "status": "not_found"}
            return {"entry": entry, "status": "retracted" if record.retracted else "found",
                    "record": record.to_dict()}
        except Exception as exc:  # noqa: BLE001
            logger.info("Reference lookup failed: %s", exc)
            return {"entry": entry, "status": "not_checked"}

    if not entries:
        return {"checked": 0, "found": 0, "retracted": [], "not_found": []}
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="refcheck") as pool:
        results = list(pool.map(one, entries))
    return {
        "checked": sum(r["status"] != "not_checked" for r in results),
        "found": sum(r["status"] in {"found", "retracted"} for r in results),
        "retracted": [r for r in results if r["status"] == "retracted"],
        "not_found": [r["entry"] for r in results if r["status"] == "not_found"],
    }


def _title_in(title: str, entry: str) -> bool:
    words = scholarly.terms(title)
    return bool(words) and len(words & scholarly.terms(entry)) >= max(3, round(len(words) * 0.75))


# ---------------------------------------------------------------------------
# Whole check
# ---------------------------------------------------------------------------


def check_claims(manuscript: Manuscript, review: dict) -> dict:
    """The evidence section of the review (stored as result["evidence"])."""
    profile = review.get("manuscript_profile") or {}
    discipline = " ".join(str(profile.get(key) or "") for key in ("discipline", "paper_type"))
    databases = scholarly.databases_for(discipline)
    claims = extract_claims(manuscript, review)
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="claimsearch") as pool:
        found = list(pool.map(lambda c: scholarly.search(c["claim"], c["queries"], databases), claims))
    verdicts, model = judge(claims, found) if claims else ([], "")
    checked = []
    for number, (claim, records, result) in enumerate(zip(claims, found, verdicts, strict=True), start=1):
        evidence = _evidence_entries(result, records) if result else []
        verdict = _final_verdict(str(result.get("verdict") or ""), evidence) if result else "no_evidence_found"
        checked.append({
            "id": f"C{number}",
            "location": claim["location"],
            "location_label": location_label(manuscript, claim["location"]),
            "claim": claim["claim"],
            "kind": claim["kind"],
            "cited_in_paper": claim["cited_in_paper"],
            "verdict": verdict,
            "explanation": str(result.get("explanation") or "") if result else
            "No abstracts in the searched databases addressed this claim.",
            "suggested_action": str(result.get("suggested_action") or "") if result else "",
            "evidence": evidence,
            "judged": bool(result),
        })
    summary = {verdict: sum(c["verdict"] == verdict for c in checked) for verdict in VERDICTS}
    return {
        "checked_at": datetime.now(UTC).strftime("%Y-%m-%d"),
        "databases": [scholarly.DATABASE_NAMES[name] for name in databases],
        "judge": "Claude" if claude_available() else "OpenAI",
        "judge_model": model,
        "claims": checked,
        "summary": summary,
        "references": check_references(manuscript),
    }


def mock_evidence(manuscript: Manuscript) -> dict:
    """Offline placeholder so mock mode shows the section's layout (no network, no model)."""
    first = next((s for s in manuscript.sections if s.kind == "body" and s.paragraphs), None)
    claim = (first.paragraphs[0][:200] if first else manuscript.title) or "The paper's first claim."
    return {
        "checked_at": datetime.now(UTC).strftime("%Y-%m-%d"),
        "databases": [], "judge": "mock", "judge_model": "",
        "claims": [{
            "id": "C1", "location": f"{first.id}.P1" if first else "", "location_label":
            location_label(manuscript, f"{first.id}.P1") if first else "", "claim": claim, "kind": "background",
            "cited_in_paper": False, "verdict": "no_evidence_found",
            "explanation": "Offline mode: no databases were searched.", "suggested_action": "",
            "evidence": [], "judged": False,
        }],
        "summary": {verdict: int(verdict == "no_evidence_found") for verdict in VERDICTS},
        "references": {"checked": 0, "found": 0, "retracted": [], "not_found": []},
    }


def evidence_sources(evidence: dict, *, limit: int) -> list[dict]:
    """Registry records that support uncited claims: candidates for the revised paper's references."""
    picked: list[dict] = []
    seen: set[str] = set()
    for claim in (evidence or {}).get("claims") or []:
        if claim.get("cited_in_paper") or claim.get("verdict") not in {"supported", "partly_supported"}:
            continue
        for item in claim.get("evidence") or []:
            if item.get("retracted") or item.get("relation") == "contradicts" or item.get("kind") == "case":
                continue
            if not (item.get("doi") or item.get("arxiv_id")):
                continue
            identity = item.get("doi") or item.get("arxiv_id")
            if identity in seen:
                continue
            seen.add(identity)
            picked.append({**item, "key_points": [item.get("quote", "")], "relevance": claim.get("claim", "")})
            if len(picked) >= limit:
                return picked
    return picked


def summary_line(evidence: dict) -> str:
    counts: dict[str, Any] = (evidence or {}).get("summary") or {}
    total = sum(int(value or 0) for value in counts.values())
    if not total:
        return ""
    parts = [f"{counts.get(v, 0)} {VERDICT_LABELS[v].lower()}" for v in VERDICTS if counts.get(v)]
    return f"{total} claims checked: " + ", ".join(parts) + "."
