"""JSON schemas for each Deep Research stage (the input schema of the tool each stage calls).

The report follows the framework's "Output format"; the app keeps the fields it manages itself
(versions, suggestions, change log, brief, quality review) outside the report.
"""

from __future__ import annotations

S = {"type": "string"}
INT = {"type": "integer"}
BOOL = {"type": "boolean"}


def arr(items: dict) -> dict:
    return {"type": "array", "items": items}


def obj(properties: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": properties,
            "required": required if required is not None else list(properties)}


STRS = arr(S)
CONFIDENCE = {"type": "string", "enum": ["high", "medium", "low"]}
PROJECT_TYPES = ["desk_research", "field_research", "company_data", "build"]
SUBJECTS = ["one_company", "sector_or_policy", "social_or_behavioural"]
VOICE_IDS = ["business_analyst", "professor", "academician", "market_researcher", "thesis_researcher",
             "media_researcher", "political_researcher", "general_researcher"]

PLANNER = obj({
    "status": {"type": "string", "enum": ["needs_input", "needs_answers", "confirm_brief", "stopped"]},
    "input_issues": STRS,
    "stop_reason": S,
    "questions": arr(obj({"id": S, "text": S, "suggested_answer": S, "what_it_changes": S,
                          "choices": STRS})),
    "outcomes": arr(obj({"id": S, "text": S})),
    "project_type": {"type": "string", "enum": PROJECT_TYPES},
    "second_type": S,
    "subject": {"type": "string", "enum": SUBJECTS},
    "main_question": S,
    "research_questions": arr(obj({"id": S, "text": S})),
    "outcome_order": STRS,
    "scope": obj({"covers": S, "excludes": S}),
    "framework": obj({"name": S, "why_it_fits": S}),
    "outcome_map": arr(obj({"outcome_id": S, "part": INT,
                            "status": {"type": "string", "enum": ["now", "partly", "needs_data"]}})),
    "reader": S,
    "expert_voice": {"type": "string", "enum": VOICE_IDS},
    "layout": {"type": "string", "enum": ["standard", "thesis"]},
    "word_limit": INT,
    "referencing_style": S,
    "assumptions": STRS,
    "data_to_collect": STRS,
}, ["status"])

EVIDENCE_ITEM = obj({
    "id": S, "claim": S, "source_text": S, "author": S, "date": S, "title": S, "publisher": S,
    "url": S, "accessed": S, "grade": {"type": "string", "enum": ["A", "B", "C"]},
    "is_rule": BOOL, "regulator_text": BOOL,
})
RESEARCHER = obj({"evidence": arr(EVIDENCE_ITEM), "not_found": STRS, "conflicts": STRS})

ANALYSIS = obj({
    "people_affected": arr(obj({"group": S, "goal": S, "problem": S, "evidence_ids": STRS, "hypothesis": BOOL})),
    "priority_group": obj({"group": S, "reason": S}),
    "existing_solutions": arr(obj({"player": S, "strength": S, "weakness": S, "evidence_ids": STRS})),
    "findings": arr(obj({"rq_id": S, "finding": S, "confidence": CONFIDENCE, "confidence_reason": S,
                         "evidence_ids": STRS})),
    "recommendations": arr(obj({
        "idea": S, "group": S, "delivers": STRS, "answers_rq": STRS, "how_it_works": S,
        "business_case": obj({"assumptions": STRS, "result": S}),
        "feasibility": obj({"technology": S, "regulation": S, "operations": S}),
        "scores": obj({"value": INT, "feasibility": INT, "return_or_impact": INT, "reasons": S}),
        "evidence_ids": STRS,
    })),
    "rejected_option": obj({"idea": S, "reason": S}),
    "counter_argument": S,
    "roadmap": arr(obj({"phase": S, "work": S, "owner": S, "measure": S, "condition": S})),
    "risks": arr(obj({"risk": S, "likelihood": {"type": "string", "enum": ["H", "M", "L"]},
                      "impact": {"type": "string", "enum": ["H", "M", "L"]}, "action": S})),
    "data_to_collect": STRS,
    "change_notes": STRS,
})

APPENDIX = obj({"type": S, "items": arr(obj({"name": S, "content": S}))})

REPORT = obj({
    "title": S,
    "keywords": STRS,
    "executive_summary": S,
    "overall_confidence": CONFIDENCE,
    "problem": obj({
        "statement": S, "main_question": S,
        "research_questions": arr(obj({"id": S, "text": S})),
        "scope": S,
        "framework": obj({"name": S, "why_it_fits": S}),
        "evidence_base": S,
        "expected_outcomes": arr(obj({"id": S, "text": S, "answered_in": arr(INT),
                                      "status": {"type": "string", "enum": ["answered", "partly", "needs_data"]}})),
    }),
    "context": S,
    "needs_text": S,
    "people_affected": ANALYSIS["properties"]["people_affected"],
    "priority_group": ANALYSIS["properties"]["priority_group"],
    "competitors_text": S,
    "existing_solutions": ANALYSIS["properties"]["existing_solutions"],
    "findings": ANALYSIS["properties"]["findings"],
    "discussion": S,
    "recommendations_text": S,
    "recommendations": ANALYSIS["properties"]["recommendations"],
    "rejected_option": ANALYSIS["properties"]["rejected_option"],
    "counter_argument": S,
    "roadmap_text": S,
    "roadmap": ANALYSIS["properties"]["roadmap"],
    "risks": ANALYSIS["properties"]["risks"],
    "limitations": STRS,
    "not_found": STRS,
    "ethics": S,
    "further_research": STRS,
    "literature_review": obj({"review": S, "gap": S,
                              "studies": arr(obj({"evidence_id": S, "method_and_sample": S, "finding": S,
                                                  "used_in": arr(INT)}))}),
    "method": obj({"design": S, "search": S, "selection": S, "analysis": S}),
    "ai_use_statement": S,
    "data_to_collect": STRS,
})

REVIEW = obj({
    "answers": arr(obj({"id": S, "answer": {"type": "string", "enum": ["yes", "no", "cannot_tell"]},
                        "proof": S, "problem": S,
                        "fix_step": {"type": "string", "enum": ["none", "analyst", "writer", "editor"]}})),
})

REVISER = obj({
    "status": {"type": "string", "enum": ["suggestions", "ready", "confirm", "needs_answer", "declined"]},
    "suggestions": arr(obj({"id": S, "change": S, "reason": S, "parts": arr(INT),
                            "type": {"type": "string", "enum": ["wording", "emphasis", "assumption",
                                                                "new_evidence", "new_question"]}})),
    "changes": arr(obj({"type": {"type": "string", "enum": ["wording", "emphasis", "assumption",
                                                            "new_evidence", "new_question"]},
                        "instruction": S, "parts": arr(INT), "may_change_recommendation": BOOL})),
    "question": S,
    "message_to_student": S,
}, ["status", "message_to_student"])
