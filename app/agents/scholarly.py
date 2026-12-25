"""Search open scholarly databases for evidence about a claim.

Databases (all free; keys are optional and only raise rate limits):

* OpenAlex           - 250M+ works across every field; also says whether a paper was retracted
* Crossref           - DOI registry for journals, books and conference papers
* Semantic Scholar   - strong in computer science, medicine and engineering; good abstracts
* arXiv              - preprints in physics, mathematics, computer science, statistics
* Europe PMC         - PubMed/MEDLINE and life-science journals
* CourtListener      - United States court opinions (only with COURTLISTENER_TOKEN)

Every record carries the database's own metadata (title, authors, year, venue, DOI) so nothing
about a source comes from a language model. Every network problem is non-fatal: a database that
cannot be reached simply returns no records.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass

from app.core.config import settings

logger = logging.getLogger(__name__)

OPENALEX = "https://api.openalex.org/works"
CROSSREF = "https://api.crossref.org/works"
SEMANTIC_SCHOLAR = "https://api.semanticscholar.org/graph/v1/paper/search"
ARXIV = "https://export.arxiv.org/api/query"
EUROPE_PMC = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
COURTLISTENER = "https://www.courtlistener.com/api/rest/v4/search/"
_ATOM = "{http://www.w3.org/2005/Atom}"

# Which extra databases suit which fields (OpenAlex and Crossref are always searched).
_BIOMEDICAL = ("medic", "clinic", "health", "nurs", "pharm", "biolog", "psycholog", "dental", "public health",
               "epidemiolog", "neuro", "genet", "patholog", "physiolog", "anatom", "biochem", "mbbs")
_PREPRINT = ("computer", "machine learning", "artificial intelligence", "physics", "mathemat", "statistic",
             "engineer", "data science", "quantitative finance", "electr", "robot")
_LEGAL = ("law", "legal", "jurisprud", "court", "constitution", "llb", "llm")

_LOCK = threading.Lock()
_LAST_CALL: dict[str, float] = {}
_MIN_GAP = {"semantic_scholar": 1.1, "arxiv": 3.0, "courtlistener": 1.0}  # polite spacing per database


@dataclass
class Record:
    database: str
    title: str
    authors: list[str]  # "Given Family"
    year: str
    venue: str = ""
    volume: str = ""
    issue: str = ""
    pages: str = ""
    doi: str = ""
    arxiv_id: str = ""
    pmid: str = ""
    url: str = ""
    abstract: str = ""
    citations: int = 0
    retracted: bool = False
    kind: str = "article"  # article | preprint | case

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def identity(self) -> str:
        return (self.doi or self.arxiv_id or self.pmid or re.sub(r"\W+", " ", self.title.lower())).strip()


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------


def _agent() -> str:
    contact = settings.research_contact_email
    return "ProfessorAI/1.0 (research evidence check" + (f"; mailto:{contact}" if contact else "") + ")"


def _wait_turn(database: str) -> None:
    gap = _MIN_GAP.get(database)
    if not gap:
        return
    with _LOCK:
        now = time.monotonic()
        ready = _LAST_CALL.get(database, 0.0) + gap
        _LAST_CALL[database] = max(now, ready)
    delay = ready - now
    if delay > 0:
        time.sleep(delay)


def _get(url: str, *, database: str, headers: dict | None = None, accept: str = "application/json") -> bytes:
    _wait_turn(database)
    request = urllib.request.Request(url, headers={"User-Agent": _agent(), "Accept": accept, **(headers or {})})
    with urllib.request.urlopen(request, timeout=settings.research_source_timeout_seconds) as response:
        return response.read(4_000_000)


def _json(url: str, *, database: str, headers: dict | None = None) -> dict:
    return json.loads(_get(url, database=database, headers=headers).decode("utf-8"))


def _clean(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", str(text or ""))  # Crossref and Europe PMC abstracts carry markup
    return re.sub(r"\s+", " ", text).strip()


def _year(value) -> str:
    match = re.search(r"\d{4}", str(value or ""))
    return match.group(0) if match else ""


# ---------------------------------------------------------------------------
# Databases
# ---------------------------------------------------------------------------


def _openalex_abstract(index: dict | None) -> str:
    """OpenAlex stores abstracts as {word: [positions]}; rebuild the text."""
    if not isinstance(index, dict):
        return ""
    words: dict[int, str] = {}
    for word, positions in index.items():
        for position in positions or []:
            words[int(position)] = word
    return " ".join(words[key] for key in sorted(words))


def _openalex_record(work: dict) -> Record:
    location = work.get("primary_location") or {}
    source = location.get("source") or {}
    biblio = work.get("biblio") or {}
    pages = "-".join(item for item in (biblio.get("first_page"), biblio.get("last_page")) if item)
    doi = str(work.get("doi") or "").replace("https://doi.org/", "").lower()
    return Record(
        database="OpenAlex",
        title=_clean(work.get("display_name") or work.get("title")),
        authors=[_clean((a.get("author") or {}).get("display_name")) for a in work.get("authorships") or []
                 if (a.get("author") or {}).get("display_name")][:30],
        year=_year(work.get("publication_year")),
        venue=_clean(source.get("display_name")),
        volume=str(biblio.get("volume") or ""),
        issue=str(biblio.get("issue") or ""),
        pages=pages,
        doi=doi,
        url=f"https://doi.org/{doi}" if doi else str(location.get("landing_page_url") or work.get("id") or ""),
        abstract=_openalex_abstract(work.get("abstract_inverted_index")),
        citations=int(work.get("cited_by_count") or 0),
        retracted=bool(work.get("is_retracted")),
        kind="preprint" if work.get("type") == "preprint" else "article",
    )


def _openalex_params(extra: dict) -> str:
    params = dict(extra)
    if settings.research_contact_email:
        params["mailto"] = settings.research_contact_email
    if settings.openalex_api_key:
        params["api_key"] = settings.openalex_api_key
    return urllib.parse.urlencode(params)


def search_openalex(query: str, limit: int = 8) -> list[Record]:
    url = OPENALEX + "?" + _openalex_params({"search": query, "per-page": limit})
    return [_openalex_record(work) for work in _json(url, database="openalex").get("results") or []]


def openalex_by_doi(doi: str) -> Record | None:
    url = f"{OPENALEX}/https://doi.org/{urllib.parse.quote(doi)}?" + _openalex_params({})
    try:
        return _openalex_record(_json(url, database="openalex"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def _crossref_record(item: dict) -> Record:
    doi = str(item.get("DOI") or "").lower()
    authors = [" ".join(p for p in (a.get("given"), a.get("family")) if p) or a.get("name", "")
               for a in item.get("author") or []]
    issued = ((item.get("issued") or {}).get("date-parts") or [[None]])[0][0]
    return Record(
        database="Crossref",
        title=_clean((item.get("title") or [""])[0]),
        authors=[a for a in authors if a][:30],
        year=_year(issued),
        venue=_clean((item.get("container-title") or [""])[0]),
        volume=str(item.get("volume") or ""),
        issue=str(item.get("issue") or ""),
        pages=str(item.get("page") or ""),
        doi=doi,
        url=f"https://doi.org/{doi}" if doi else "",
        abstract=_clean(item.get("abstract")),
        citations=int(item.get("is-referenced-by-count") or 0),
        retracted=any("retract" in str(u.get("type", "")).lower() for u in item.get("update-to") or []),
    )


def search_crossref(query: str, limit: int = 6) -> list[Record]:
    params = {"query.bibliographic": query, "rows": limit}
    if settings.research_contact_email:
        params["mailto"] = settings.research_contact_email
    data = _json(CROSSREF + "?" + urllib.parse.urlencode(params), database="crossref")
    return [_crossref_record(item) for item in (data.get("message") or {}).get("items") or []]


def search_semantic_scholar(query: str, limit: int = 8) -> list[Record]:
    params = {"query": query, "limit": limit,
              "fields": "title,abstract,year,venue,authors,externalIds,citationCount,url,journal"}
    headers = {"x-api-key": settings.semantic_scholar_api_key} if settings.semantic_scholar_api_key else None
    data = _json(SEMANTIC_SCHOLAR + "?" + urllib.parse.urlencode(params), database="semantic_scholar",
                 headers=headers)
    records = []
    for paper in data.get("data") or []:
        ids = paper.get("externalIds") or {}
        journal = paper.get("journal") or {}
        doi = str(ids.get("DOI") or "").lower()
        records.append(Record(
            database="Semantic Scholar",
            title=_clean(paper.get("title")),
            authors=[_clean(a.get("name")) for a in paper.get("authors") or [] if a.get("name")][:30],
            year=_year(paper.get("year")),
            venue=_clean(journal.get("name") or paper.get("venue")),
            volume=str(journal.get("volume") or ""),
            pages=str(journal.get("pages") or "").strip(),
            doi=doi,
            arxiv_id=str(ids.get("ArXiv") or ""),
            pmid=str(ids.get("PubMed") or ""),
            url=f"https://doi.org/{doi}" if doi else str(paper.get("url") or ""),
            abstract=_clean(paper.get("abstract")),
            citations=int(paper.get("citationCount") or 0),
        ))
    return records


def search_arxiv(query: str, limit: int = 5) -> list[Record]:
    words = " AND ".join(f"all:{word}" for word in re.findall(r"[A-Za-z0-9\-]{3,}", query)[:8])
    url = ARXIV + "?" + urllib.parse.urlencode({"search_query": words or query, "max_results": limit})
    root = ET.fromstring(_get(url, database="arxiv", accept="application/atom+xml"))
    records = []
    for entry in root.findall(f"{_ATOM}entry"):
        identifier = (entry.findtext(f"{_ATOM}id") or "").rsplit("/abs/", 1)[-1]
        identifier = re.sub(r"v\d+$", "", identifier)
        records.append(Record(
            database="arXiv",
            title=_clean(entry.findtext(f"{_ATOM}title")),
            authors=[_clean(a.findtext(f"{_ATOM}name")) for a in entry.findall(f"{_ATOM}author")][:30],
            year=_year(entry.findtext(f"{_ATOM}published")),
            venue="arXiv",
            arxiv_id=identifier,
            url=f"https://arxiv.org/abs/{identifier}",
            abstract=_clean(entry.findtext(f"{_ATOM}summary")),
            kind="preprint",
        ))
    return records


def search_europe_pmc(query: str, limit: int = 6) -> list[Record]:
    params = {"query": query, "format": "json", "resultType": "core", "pageSize": limit}
    data = _json(EUROPE_PMC + "?" + urllib.parse.urlencode(params), database="europe_pmc")
    records = []
    for item in (data.get("resultList") or {}).get("result") or []:
        journal = (item.get("journalInfo") or {})
        doi = str(item.get("doi") or "").lower()
        pmid = str(item.get("pmid") or "")
        authors = [" ".join(p for p in (a.get("firstName"), a.get("lastName")) if p) or a.get("fullName", "")
                   for a in (item.get("authorList") or {}).get("author") or []]
        records.append(Record(
            database="Europe PMC",
            title=_clean(item.get("title")).rstrip("."),
            authors=[a for a in authors if a][:30],
            year=_year(item.get("pubYear")),
            venue=_clean((journal.get("journal") or {}).get("title")),
            volume=str(journal.get("volume") or ""),
            issue=str(journal.get("issue") or ""),
            pages=str(item.get("pageInfo") or ""),
            doi=doi,
            pmid=pmid,
            url=f"https://doi.org/{doi}" if doi else (f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else ""),
            abstract=_clean(item.get("abstractText")),
            citations=int(item.get("citedByCount") or 0),
            retracted="retract" in " ".join(str(t) for t in (item.get("pubTypeList") or {}).get("pubType") or []).lower(),
        ))
    return records


def search_courtlistener(query: str, limit: int = 5) -> list[Record]:
    if not settings.courtlistener_token:
        return []
    url = COURTLISTENER + "?" + urllib.parse.urlencode({"q": query, "type": "o"})
    data = _json(url, database="courtlistener", headers={"Authorization": f"Token {settings.courtlistener_token}"})
    records = []
    for case in (data.get("results") or [])[:limit]:
        snippet = " ".join(_clean(o.get("snippet")) for o in case.get("opinions") or [] if o.get("snippet"))
        records.append(Record(
            database="CourtListener",
            title=_clean(case.get("caseName")),
            authors=[],
            year=_year(case.get("dateFiled")),
            venue=_clean(case.get("court")),
            url="https://www.courtlistener.com" + str(case.get("absolute_url") or ""),
            abstract=snippet,
            kind="case",
        ))
    return records


DATABASES = {
    "openalex": search_openalex,
    "crossref": search_crossref,
    "semantic_scholar": search_semantic_scholar,
    "arxiv": search_arxiv,
    "europe_pmc": search_europe_pmc,
    "courtlistener": search_courtlistener,
}
DATABASE_NAMES = {
    "openalex": "OpenAlex", "crossref": "Crossref", "semantic_scholar": "Semantic Scholar",
    "arxiv": "arXiv", "europe_pmc": "Europe PMC (PubMed)", "courtlistener": "CourtListener",
}


def databases_for(discipline: str) -> list[str]:
    """The databases worth searching for a field (always OpenAlex, Crossref, Semantic Scholar)."""
    text = (discipline or "").lower()
    chosen = ["openalex", "semantic_scholar", "crossref"]
    if any(word in text for word in _BIOMEDICAL) or not text:
        chosen.append("europe_pmc")
    if any(word in text for word in _PREPRINT) or not text:
        chosen.append("arxiv")
    if any(word in text for word in _LEGAL) and settings.courtlistener_token:
        chosen.append("courtlistener")
    enabled = {name.strip() for name in settings.research_databases.split(",") if name.strip()}
    return [name for name in chosen if not enabled or name in enabled]


# ---------------------------------------------------------------------------
# Search and rank
# ---------------------------------------------------------------------------

_STOP = {"the", "a", "an", "and", "or", "of", "in", "on", "for", "to", "with", "by", "from", "at", "as", "is", "are", "was", "were", "be", "been", "this", "that", "these", "those", "it", "its", "their", "our", "we", "using", "use", "used", "study", "studies", "paper", "results", "based", "between", "among", "into", "than"}


def terms(text: str) -> set[str]:
    return {word for word in re.findall(r"[a-z0-9][a-z0-9\-]+", (text or "").lower()) if word not in _STOP
            and len(word) > 2}


def relevance(claim: str, record: Record) -> float:
    """Share of the claim's words found in the record, title words counting double."""
    wanted = terms(claim)
    if not wanted:
        return 0.0
    title, abstract = terms(record.title), terms(record.abstract)
    score = sum(2.0 if word in title else 1.0 if word in abstract else 0.0 for word in wanted)
    return score / (2 * len(wanted)) + (0.05 if record.abstract else -0.15)


def search(claim: str, queries: list[str], databases: list[str], *, keep: int = 6) -> list[Record]:
    """Run every query in every database; merge, drop duplicates, keep the most relevant."""
    jobs = [(name, query) for query in queries[:2] if query.strip() for name in databases]

    def run(job: tuple[str, str]) -> list[Record]:
        name, query = job
        try:
            return DATABASES[name](query)
        except Exception as exc:  # noqa: BLE001 - one unreachable database never stops the check
            logger.info("%s search failed: %s", name, exc)
            return []

    if not jobs:
        return []
    with ThreadPoolExecutor(max_workers=min(6, len(jobs)), thread_name_prefix="scholar") as pool:
        results = [record for batch in pool.map(run, jobs) for record in batch]
    merged: dict[str, Record] = {}
    for record in results:
        if not record.title:
            continue
        key = record.identity
        current = merged.get(key)
        if current is None:
            merged[key] = record
        else:  # keep the richer copy, but remember a retraction from any database
            richer = record if len(record.abstract) > len(current.abstract) else current
            richer.retracted = current.retracted or record.retracted
            richer.citations = max(current.citations, record.citations)
            merged[key] = richer
    ranked = sorted(merged.values(), key=lambda r: (relevance(claim, r), min(r.citations, 500) / 5000),
                    reverse=True)
    return [record for record in ranked if relevance(claim, record) > 0.12][:keep]
