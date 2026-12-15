"""Phase 5: open-database evidence check, Claude judge, reference styles and the report."""

from __future__ import annotations

import io
import json
import urllib.error

import pytest
from docx import Document

from app.agents import claims as C
from app.agents import claude as claude_module
from app.agents import scholarly as S
from app.agents.revision import build_revision, chosen_reference_format
from app.agents.sources import (
    Source,
    format_chicago,
    format_harvard,
    format_reference,
    format_vancouver,
)
from app.core.config import settings
from tests.test_research import _review_result, paper  # noqa: F401 - fixture


def record(title="Retrieval practice improves long-term retention", abstract="", **fields) -> S.Record:
    return S.Record(database="OpenAlex", title=title, authors=["Jane Roe", "Amit Sen", "Li Wei"], year="2020",
                    venue="Journal of Learning", doi=fields.pop("doi", "10.1000/xyz1"),
                    abstract=abstract or ("Students who practised retrieval remembered more after one week. "
                                          "The effect was largest for spaced sessions."), **fields)


# ---------------------------------------------------------------------------
# Databases
# ---------------------------------------------------------------------------


def test_openalex_record_rebuilds_the_abstract_and_keeps_retraction() -> None:
    work = {"display_name": "A study", "publication_year": 2019, "doi": "https://doi.org/10.1/ABC",
            "abstract_inverted_index": {"Retrieval": [0], "helps": [1], "memory.": [2]},
            "authorships": [{"author": {"display_name": "Jane Roe"}}], "is_retracted": True,
            "primary_location": {"source": {"display_name": "J. Mem."}}, "biblio": {"volume": "4", "first_page": "1",
                                                                                   "last_page": "9"}}
    item = S._openalex_record(work)
    assert item.abstract == "Retrieval helps memory." and item.retracted and item.doi == "10.1/abc"
    assert item.pages == "1-9" and item.url == "https://doi.org/10.1/abc"


def test_crossref_and_europe_pmc_records_lose_their_markup(monkeypatch) -> None:
    item = S._crossref_record({"DOI": "10.2/Q", "title": ["T"], "abstract": "<jats:p>Plain   text.</jats:p>",
                               "author": [{"given": "A", "family": "B"}], "issued": {"date-parts": [[2021]]},
                               "update-to": [{"type": "retraction"}]})
    assert item.abstract == "Plain text." and item.retracted and item.year == "2021"
    data = {"resultList": {"result": [{"title": "Heart failure.", "pubYear": "2018", "pmid": "123",
                                       "abstractText": "<b>Results</b> fewer deaths.",
                                       "authorList": {"author": [{"firstName": "Ann", "lastName": "Lee"}]},
                                       "journalInfo": {"journal": {"title": "Lancet"}, "volume": "3"}}]}}
    monkeypatch.setattr(S, "_json", lambda url, **k: data)
    found = S.search_europe_pmc("heart")
    assert found[0].title == "Heart failure" and found[0].abstract == "Results fewer deaths."
    assert found[0].url == "https://pubmed.ncbi.nlm.nih.gov/123/"


def test_arxiv_atom_feed_is_parsed(monkeypatch) -> None:
    feed = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>http://arxiv.org/abs/2101.00001v2</id>
      <title>Deep   nets</title><summary>We show deep nets work.</summary><published>2021-01-01</published>
      <author><name>Ada Love</name></author></entry></feed>"""
    monkeypatch.setattr(S, "_get", lambda url, **k: feed)
    found = S.search_arxiv("deep nets")
    assert found[0].arxiv_id == "2101.00001" and found[0].title == "Deep nets" and found[0].kind == "preprint"


def test_search_merges_duplicates_and_survives_a_failing_database(monkeypatch) -> None:
    def openalex(query, limit=8):
        return [record(), record(title="Cooking with rice", abstract="Rice recipes.", doi="10.9/rice")]

    def crossref(query, limit=6):
        return [record(abstract="", retracted=True)]  # same DOI, no abstract, but flagged retracted

    def broken(query, limit=8):
        raise urllib.error.URLError("down")

    monkeypatch.setitem(S.DATABASES, "openalex", openalex)
    monkeypatch.setitem(S.DATABASES, "crossref", crossref)
    monkeypatch.setitem(S.DATABASES, "semantic_scholar", broken)
    found = S.search("retrieval practice improves retention", ["retrieval practice"],
                     ["openalex", "crossref", "semantic_scholar"])
    assert len(found) == 1  # the duplicate merged, the unrelated paper dropped
    assert found[0].abstract and found[0].retracted  # richer copy kept, retraction remembered


def test_databases_follow_the_field(monkeypatch) -> None:
    monkeypatch.setattr(settings, "courtlistener_token", "")
    assert "europe_pmc" in S.databases_for("Clinical medicine") and "arxiv" not in S.databases_for("Clinical medicine")
    assert "arxiv" in S.databases_for("Computer science")
    assert "courtlistener" not in S.databases_for("Constitutional law")
    monkeypatch.setattr(settings, "courtlistener_token", "t")
    assert "courtlistener" in S.databases_for("Constitutional law")


# ---------------------------------------------------------------------------
# Judging
# ---------------------------------------------------------------------------


def test_only_verbatim_quotes_count_and_verdicts_need_evidence() -> None:
    source = record()
    assert C.quote_in("students who practised retrieval remembered more after one week", source)
    assert not C.quote_in("Students remembered everything forever.", source)
    kept = C._evidence_entries({"evidence": [
        {"source": "E1", "quote": "remembered more after one week", "relation": "supports"},
        {"source": "E1", "quote": "an invented sentence that is not there", "relation": "supports"},
        {"source": "E7", "quote": "remembered more after one week", "relation": "supports"},
    ]}, [source])
    assert len(kept) == 1 and kept[0]["doi"] == "10.1000/xyz1"
    assert C._final_verdict("supported", []) == "no_evidence_found"
    assert C._final_verdict("supported", [{"relation": "partly_supports", "retracted": False}]) == "partly_supported"
    assert C._final_verdict("contradicted", [{"relation": "contradicts", "retracted": True}]) == "no_evidence_found"


def test_check_claims_end_to_end(monkeypatch, paper) -> None:  # noqa: F811
    monkeypatch.setattr(C, "extract_claims", lambda manuscript, review: [
        {"location": "S2.P1", "claim": "Retrieval practice improves long-term retention.", "kind": "finding",
         "cited_in_paper": False, "queries": ["retrieval practice retention"]},
        {"location": "S2.P2", "claim": "Most students study by rereading.", "kind": "background",
         "cited_in_paper": True, "queries": ["rereading study habits"]},
    ])
    monkeypatch.setattr(S, "search", lambda claim, queries, databases, keep=6: [record()] if "Retrieval" in claim else [])
    monkeypatch.setattr(C, "check_references", lambda manuscript: {"checked": 3, "found": 2, "retracted": [],
                                                                   "not_found": ["X"]})

    def judge(**kwargs):
        assert kwargs["name"] == "claim_verdicts"
        return {"results": [
            {"claim_number": 1, "verdict": "supported", "explanation": "Matches.", "suggested_action": "Cite E1.",
             "evidence": [{"source": "E1", "quote": "remembered more after one week", "relation": "supports"}]},
            {"claim_number": 2, "verdict": "supported", "explanation": "?", "suggested_action": "",
             "evidence": [{"source": "E1", "quote": "made up", "relation": "supports"}]},
        ]}, "test-model"

    monkeypatch.setattr(C, "judge_structured", judge)
    evidence = C.check_claims(paper, {"manuscript_profile": {"discipline": "Education"}})
    first, second = evidence["claims"]
    assert first["verdict"] == "supported" and first["evidence"][0]["quote"] == "remembered more after one week"
    assert second["verdict"] == "no_evidence_found" and not second["evidence"]
    assert evidence["summary"]["supported"] == 1 and evidence["references"]["not_found"] == ["X"]
    # Supported, uncited claims supply verified references for the revised paper.
    sources = C.evidence_sources(evidence, limit=5)
    assert sources and sources[0]["doi"] == "10.1000/xyz1" and sources[0]["key_points"]


def test_reference_list_check_flags_retracted_and_missing(monkeypatch, paper) -> None:  # noqa: F811
    references = next(s for s in paper.sections if s.kind == "references")
    references.paragraphs = [
        "[1] J. Roe, “Retrieval practice improves long-term retention,” J. Learn., 2020, doi:10.1000/xyz1.",
        "[2] A. Nobody, “A paper that does not exist anywhere at all,” Imaginary J., 1999.",
    ]
    monkeypatch.setattr(S, "openalex_by_doi", lambda doi: record(retracted=True))
    monkeypatch.setattr(S, "search_openalex", lambda query, limit=3: [])
    check = C.check_references(paper)
    assert check["checked"] == 2 and check["found"] == 1 and len(check["retracted"]) == 1
    assert check["not_found"][0].startswith("[2]")


# ---------------------------------------------------------------------------
# Claude
# ---------------------------------------------------------------------------


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_claude_answers_through_the_forced_tool(monkeypatch) -> None:
    sent = {}

    def urlopen(request, timeout=0):
        sent.update(json.loads(request.data))
        sent["headers"] = dict(request.header_items())
        return _Response(json.dumps({"stop_reason": "tool_use", "content": [
            {"type": "text", "text": "ok"},
            {"type": "tool_use", "name": "claim_verdicts", "input": {"results": []}}]}).encode())

    monkeypatch.setattr(settings, "anthropic_api_key", "sk-ant-test")
    monkeypatch.setattr(claude_module.urllib.request, "urlopen", urlopen)
    answer, model = claude_module.claude_structured(name="claim_verdicts", schema=C.JUDGE_SCHEMA,
                                                    instructions="x", task={"claims": []})
    assert answer == {"results": []} and model == settings.anthropic_model
    assert sent["tool_choice"] == {"type": "tool", "name": "claim_verdicts"}
    assert sent["headers"]["X-api-key"] == "sk-ant-test"


def test_without_claude_or_when_it_fails_openai_is_used(monkeypatch) -> None:
    import app.agents.structured as structured_module

    monkeypatch.setattr(structured_module, "structured_call", lambda **k: ({"via": "openai"}, "gpt"))
    monkeypatch.setattr(settings, "anthropic_api_key", "")
    assert claude_module.structured(name="n", schema={}, instructions="", task={})[0] == {"via": "openai"}
    monkeypatch.setattr(settings, "anthropic_api_key", "sk-ant-test")
    monkeypatch.setattr(settings, "research_judge_provider", "auto")

    def fail(*a, **k):
        raise urllib.error.HTTPError("u", 401, "no", {}, None)

    monkeypatch.setattr(claude_module.urllib.request, "urlopen", fail)
    assert claude_module.structured(name="n", schema={}, instructions="", task={})[0] == {"via": "openai"}
    monkeypatch.setattr(settings, "research_judge_provider", "openai")
    assert not claude_module.claude_available()


# ---------------------------------------------------------------------------
# Reference styles and the report
# ---------------------------------------------------------------------------


def source() -> Source:
    return Source(key="N1", title="Retrieval practice and retention", authors=["Jane Ann Roe", "Amit Sen"],
                  year="2020", venue="J. Learn.", volume="12", issue="3", pages="45-60", doi="10.1000/xyz1")


def test_new_reference_styles() -> None:
    assert format_vancouver(source()) == ("Roe JA, Sen A. Retrieval practice and retention. J. Learn. "
                                          "2020;12(3):45-60. doi:10.1000/xyz1")
    assert format_harvard(source()).startswith("Roe, J.A. and Sen, A. (2020) 'Retrieval practice and retention', "
                                               "J. Learn., 12(3), pp. 45-60.")
    assert format_chicago(source()).startswith("Roe, Jane Ann, and Amit Sen. 2020. “Retrieval practice")
    assert format_reference(source(), "unknown") == format_reference(source(), "apa")


def test_chosen_style_must_fit_the_papers_citation_system(paper) -> None:  # noqa: F811
    from app.agents.revision import _citation_style

    numeric = _citation_style(paper) == "numeric"
    assert chosen_reference_format(paper, "vancouver" if numeric else "harvard") == (
        "vancouver" if numeric else "harvard")
    mismatched = chosen_reference_format(paper, "harvard" if numeric else "vancouver")
    assert mismatched not in ({"harvard"} if numeric else {"vancouver"})


def test_report_shows_the_evidence_table_and_respects_the_disclosure_choice(paper, tmp_path) -> None:  # noqa: F811
    from app.artifacts.generator import create_artifacts

    result = _review_result(paper)
    result["evidence"] = {
        "checked_at": "2026-12-15", "databases": ["OpenAlex", "Crossref"], "judge": "Claude",
        "summary": {"supported": 1},
        "claims": [{"id": "C1", "location_label": "Introduction, para. 1", "claim": "Retrieval helps.",
                    "cited_in_paper": False, "verdict": "supported", "explanation": "Matches.",
                    "suggested_action": "Cite it.", "evidence": [{**record().to_dict(), "quote": "remembered more",
                                                                  "relation": "supports"}]}],
        "references": {"checked": 4, "found": 3, "retracted": [{"entry": "[3] Bad paper."}], "not_found": ["[4] Gone."]},
    }
    result["request"] = {**result["request"], "ai_disclosure": False}
    paths = create_artifacts(result, agent_type="research", output_dir=tmp_path)
    review = next(p for p in paths if p.name.endswith("review.docx"))
    document = Document(review)
    text = "\n".join([p.text for p in document.paragraphs]
                     + [c.text for t in document.tables for r in t.rows for c in r.cells])
    assert "Checked against published literature" in text and "“remembered more”" in text
    assert "Roe et al., 2020" in text and "https://doi.org/10.1000/xyz1" in text
    assert "Reference list check" in text and "Retracted: [3] Bad paper." in text
    assert "Suggested declaration" not in text


def test_mock_revision_cites_evidence_sources(paper) -> None:  # noqa: F811
    review = _review_result(paper)
    review["evidence"] = {"claims": [{"cited_in_paper": False, "verdict": "supported", "claim": "Retrieval helps.",
                                      "evidence": [{**record().to_dict(), "quote": "remembered more",
                                                    "relation": "supports"}]}]}
    from app.agents.revision import find_sources

    found = find_sources(None, paper, review, {"use_web_search": False})
    assert found and found[0].doi == "10.1000/xyz1" and found[0].key == "N1"
    assert found[0].key_points == ["remembered more"]
    assert isinstance(build_revision, object)


@pytest.fixture(autouse=True)
def _no_real_keys(monkeypatch):
    monkeypatch.setattr(settings, "anthropic_api_key", "")
    monkeypatch.setattr(settings, "research_judge_provider", "auto")
