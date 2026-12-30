"""A scripted stand-in for Claude and the web, for offline mode, the automated tests and the offline
runs of the Excel problems (scripts/pilot_research_framework.py --simulate).

It plays every agent with replies of realistic size built from the project's own words, and
reports tokens the way the API does: characters / 4, the fixed instructions written to the cache on
first use and read from it after. It tests the workflow, the checks and the token budget, not the
quality of what a real model writes; the live pilot measures that.
"""

from __future__ import annotations

import hashlib
import json
import re

from .services import Web

STOP = {"a", "an", "and", "are", "as", "at", "be", "by", "can", "could", "do", "does", "for", "from", "has", "have", "how", "in", "into", "is", "it", "its", "may", "more", "most", "of", "on", "or", "our", "should", "that", "the", "their", "them", "these", "this", "those", "to", "was", "we", "were", "what", "when", "which", "while", "who", "will", "with", "would", "you", "your", "about", "across", "after", "also", "among", "any", "because", "been", "being", "both", "each", "every", "further", "here", "new", "not", "only", "other", "over", "same", "such", "than", "then", "there", "they", "through", "under", "up", "very", "via"}


def words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z][a-z0-9-]{2,}", (text or "").lower()) if w not in STOP]


def field(user: str, label: str) -> str:
    match = re.search(rf"^{re.escape(label)}: (.*)$", user, re.MULTILINE)
    return match.group(1).strip() if match else ""


def _json_block(user: str, label: str):
    text = field(user, label)
    try:
        return json.loads(text)
    except ValueError:
        return text


def split_outcomes(text: str) -> list[str]:
    parts = re.split(r"(?:^|\s)(?:\d+[.)]|[•*-])\s+|\n+|;\s+", text or "")
    parts = [p.strip(" .:") for p in parts if len(p.strip()) > 12]
    if len(parts) < 2:
        parts = [p.strip() for p in re.split(r"(?<=[.])\s+", text or "") if len(p.strip()) > 12]
    return parts[:4] or [text.strip()[:200] or "The expected outcome"]


def project_type(problem: str, outcome: str) -> str:
    text = f"{problem} {outcome}".lower()
    if re.search(r"\b(agentic|prototype|workflow|ai mechanism|build|tool|radar|model that|platform)\b", text):
        return "build"
    if re.search(r"\b(audit|dashboard|seo|google business profile|kpi|internal data|operational visibility)\b", text):
        return "company_data"
    if re.search(r"\b(survey|consumer|preference|attitude|awareness|perception|participation|behaviou?r)\b", text):
        return "field_research"
    return "desk_research"


class SimModel:
    """Plays every agent. Returns (text, usage) like services.make_call_model."""

    def __init__(self):
        self.calls: list[str] = []
        self.cached: set[str] = set()

    def __call__(self, model: str, system: str, user: str):
        agent = next(name for name, mark in (
            ("planner", "You plan research"), ("researcher", "You extract evidence"), ("analyst", "You are the analyst"),
            ("toolmaker", "You prepare the working"), ("writer", "You write research"), ("editor", "senior editor"),
            ("reviewer", "final quality reviewer"), ("reviser", "You help a management")) if mark in system[:300])
        self.calls.append(agent)
        reply = getattr(self, agent)(user)
        text = reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)
        key = hashlib.sha1(system.encode()).hexdigest()
        sys_tokens, user_tokens, out_tokens = len(system) // 4, len(user) // 4, len(text) // 4
        usage = {"input": user_tokens, "output": out_tokens,
                 "cache_write": 0 if key in self.cached else sys_tokens,
                 "cache_read": sys_tokens if key in self.cached else 0}
        self.cached.add(key)
        usage["tokens"] = sum(usage.values())
        from .services import cost

        usage["cost_usd"] = cost(model, usage)
        return text, usage

    # ---- agents ----

    def planner(self, user: str):
        problem, outcome = field(user, "Problem statement"), field(user, "Expected outcome")
        org = field(user, "Organisation") or "the organisation"
        direct = "Direct run" in field(user, "Answers so far")
        if direct and outcome.startswith("Not given"):
            # A direct run: the outcomes come from what the problem asks for.
            outcome = "1. Competitor analysis 2. Strategic plan" if re.search(r"\b(grow|growth|strateg)", problem, re.IGNORECASE) \
                else f"1. Causes and evidence for {problem[:80]} 2. Options compared and a recommendation"
            second_try = "second try" in field(user, "Answers so far")
            if len(words(problem)) < 2 or (len(words(problem)) < 4 and not second_try):
                return {"status": "needs_input", "questions": [
                    {"id": "I1", "text": "The problem statement is too short to research. What exactly should the report answer?"}]}
        overlap = set(words(problem)) & set(words(outcome))
        if not direct and (len(outcome) < 10 or not overlap):
            return {"status": "needs_input", "questions": [
                {"id": "I1", "text": "The expected outcome seems to be about a different subject from the problem. "
                                     "Which one should the report answer?"}]}
        if field(user, "Answers so far") in ("", "none"):
            return {"status": "needs_answers", "questions": [
                {"id": "Q1", "text": f"Who will read this report at {org}, and what should they decide after it?",
                 "suggested_answer": f"The {org} leadership team, deciding which option to fund first.",
                 "what_it_changes": "the recommendation's level of detail"},
                {"id": "Q2", "text": "Which expected outcome matters most?", "suggested_answer": "O1",
                 "what_it_changes": "the order and space of the parts"},
                {"id": "Q3", "text": "What do you already have: survey results, interviews, company data or your mentor's notes?",
                 "suggested_answer": "Nothing yet.", "what_it_changes": "whether the report uses your data"},
                {"id": "Q4", "text": "Does your institute allow AI-assisted work, and what layout, length and referencing style does it want?",
                 "what_it_changes": "whether the research can start, and its form"},
                {"id": "Q5", "text": "Has your mentor favoured or ruled out any option?",
                 "suggested_answer": "No option ruled out.", "what_it_changes": "which options are scored"}]}
        outcomes = split_outcomes(outcome)
        ptype = project_type(problem, outcome)
        keys = [w for w in dict.fromkeys(words(problem + " " + outcome))][:12]
        return {
            "status": "confirm_brief",
            "outcomes": [{"id": f"O{i}", "text": t} for i, t in enumerate(outcomes, start=1)],
            "project_type": ptype, "second_type": None,
            "subject": "one_company" if org and org != "the organisation" else "sector_or_policy",
            "main_question": problem[:300],
            "research_questions": [{"id": f"RQ{i}", "text": f"What does the evidence say about {t[:120].lower()}?"}
                                   for i, t in enumerate(outcomes[:3], start=1)] or [{"id": "RQ1", "text": problem[:200]}],
            "scope": f"{org} in India, the last three years, published sources and the student's data.",
            "framework": {"name": "Jobs to be done" if ptype == "field_research" else "Ansoff matrix",
                          "why_it_fits": "It links the needs found to the options scored."},
            "outcome_map": [{"outcome_id": f"O{i}", "parts": [5, 6, 7], "status": "now" if ptype == "desk_research" else "partly"}
                            for i in range(1, len(outcomes) + 1)],
            "expert_voice": "business_analyst" if ptype == "desk_research" else "market_researcher",
            "mode": "standard", "layout": "company", "word_limit": 0 if direct else 2350, "referencing_style": "APA 7",
            "assumptions": ["Q1 and Q5 were skipped: suggested answers used."],
            "data_to_collect": [] if ptype == "desk_research" else ["Primary data from the people the problem affects"],
            "outcome_checklists": [{"outcome_id": f"O{i}", "items": [f"{t[:60]}: point {n}" for n in range(1, 7)]}
                                   for i, t in enumerate(outcomes, start=1)],
            "must_have": [f"{org} {k} figure" for k in keys[:6]],
            "searches": [f"{org} {' '.join(keys[i:i + 3])}" for i in range(0, min(len(keys), 12), 2)][:10]
            + [f"{org} annual report 2026", f"{keys[0] if keys else org} India regulator rules"],
        }

    def researcher(self, user: str):
        must = _json_block(user, "Must-have figures") or []
        must = must if isinstance(must, list) else []
        saved = user.split("Already saved:")[1].split("Passages:")[0] if "Already saved:" in user else ""
        found, per_page = [], {}
        for label, sentence in re.findall(r"^(P\d+\.\d+) (.+)$", user, re.MULTILINE):
            page = label.split(".")[0]
            if not re.search(r"\d", sentence) or per_page.get(page, 0) >= 3 or sentence[:40] in saved:
                continue
            per_page[page] = per_page.get(page, 0) + 1
            hit = next((m for m in must if set(words(m)) & set(words(sentence)) - {"figure"}), "")
            found.append({"claim": sentence[:220], "source_sentences": [label], "helps": "RQ1", "must_have": hit,
                          "grade": "A" if "rbi" in sentence.lower() or "annual report" in sentence.lower() else "B",
                          "is_rule": bool(re.search(r"\b(must|shall|is required to)\b", sentence))})
        return {"evidence": found[:24], "open_in_full": [],
                "still_missing": [{"item": m, "search": m} for m in must[:1]] if not found else []}

    @staticmethod
    def _evidence(user: str) -> list[tuple[str, str, str]]:
        return re.findall(r"^(E\d+) \| ([ABC]) \| [^|]+(?:\| RULE[^|]*)?\| (.+)$", user, re.MULTILINE)

    def analyst(self, user: str):
        ev = [e for e in self._evidence(user) if "RULE" not in e[2]]
        brief = _json_block(user, "Brief") or {}
        rqs = [q["id"] for q in (brief.get("research_questions") or [])] if isinstance(brief, dict) else ["RQ1"]
        outs = [o["id"] for o in (brief.get("outcomes") or [])] if isinstance(brief, dict) else ["O1"]
        figure = lambda claim: (re.search(r"[₹$]?\d[\d,]*(?:\.\d+)?\s?(?:%|crore|lakh|million|billion)?", claim) or [""])[0]
        names = ["First source", "Second source", "Third source", "Fourth source", "Fifth source"]
        rows = [[names[i], f"{figure(c)} [{eid}]"] for i, (eid, _, c) in enumerate(ev[:5]) if figure(c)]
        amount = lambda claim: re.search(r"reached (\d[\d,]*) crore", claim)
        calc_input = next(((eid, float(amount(c).group(1).replace(",", ""))) for eid, _, c in ev if amount(c)), None)
        calculations = []
        if calc_input:
            calculations.append({"id": "C1", "label": "Value after three years at 12% a year", "formula": "a*(1+g)**3",
                                 "inputs": [{"name": "a", "value": calc_input[1], "from": calc_input[0]},
                                            {"name": "g", "value": 0.12, "from": "J"}], "unit": "", "decimals": 0})
        return {
            "tables": [{"id": "T1", "title": "Figures from the sources", "part": 5, "columns": ["Source", "Figure"],
                        "rows": rows or [["None found", "to be collected"]]}]
            + ([{"id": "T2", "title": "Three-year target", "part": 8, "columns": ["Year", "Target"], "rows": [["Third year", "=C1"]]}]
               if calculations else []),
            "calculations": calculations,
            "findings": [{"rq_id": q, "finding": f"The sources point one way on {q}.", "confidence": "medium",
                          "confidence_reason": "several grade B sources", "evidence_ids": [e[0] for e in ev[i:i + 2]] or ["E1"]}
                         for i, q in enumerate(rqs or ["RQ1"])],
            "disagreements": [],
            "options": [{"idea": ("Option A", "Option B", "Option C")[n - 1], "delivers": [outs[(n - 1) % len(outs)]] if outs else ["O1"],
                         "scores": {"value": 4, "feasibility": 3 + n % 2, "return_or_impact": 3}, "reason": "Fits the findings.",
                         "must_change_first": ""} for n in (1, 2, 3)],
            "rejected": {"idea": "Do nothing", "reason": "It leaves the problem as it is."},
            "counter_argument": "The leading option depends on figures that are still estimates.",
            "unmet": [],
        }

    def toolmaker(self, user: str):
        return {"type": "field_research", "items": [
            {"name": "Questionnaire", "content": "\n".join(f"{n}. Question {n} about the problem." for n in range(1, 15)),
             "links_to": ["RQ1"]},
            {"name": "Sampling plan", "content": "Who: the people the problem affects. How many: 150. Excluded: under 18.",
             "links_to": ["RQ1", "RQ2"]}]}

    def writer(self, user: str):
        brief = _json_block(user, "Brief") or {}
        brief = brief if isinstance(brief, dict) else {}
        ev = self._evidence(user)
        given = field(user, "Word limit")
        limit = int(given) if given.isdigit() else 2350   # "No word limit": a typical length
        prose_ev = [(e, c) for e, g, c in ev if "RULE" not in c]
        org = (brief.get("main_question") or "the organisation").split(" ")[0:6]
        org = " ".join(org)

        def para(n_words: int, k: int = 0) -> str:
            out, i = [], k
            while len(" ".join(out).split()) < n_words:
                if prose_ev and i % 3 == 0:
                    eid, claim = prose_ev[(i // 3) % len(prose_ev)]
                    out.append(f"{claim.rstrip('.')} [{eid}].")
                else:
                    out.append(f"This bears on {org.lower()} because the choice depends on what customers value and "
                               f"what rivals already offer, and the plan should test that before scaling.")
                i += 1
            return " ".join(out)

        share = lambda part: max(30, int(limit * part / 2350))
        outcomes = brief.get("outcomes") or [{"id": "O1", "text": "Outcome"}]
        rqs = brief.get("research_questions") or [{"id": "RQ1", "text": "Question"}]
        if "Parts to fix, with reasons: none" not in user and "Parts to fix" in user:
            return {"executive_summary": para(share(150))}
        return {
            "title": (brief.get("main_question") or "Research report")[:120], "keywords": ["strategy", "India", "research"],
            "executive_summary": para(share(150)),
            "problem": {"situation": para(share(120), 1), "main_question": brief.get("main_question", ""),
                        "research_questions": [{"id": q["id"], "text": q["text"]} for q in rqs],
                        "scope": "Published sources and the student's data.",
                        "framework": brief.get("framework") or {"name": "Ansoff matrix", "why_it_fits": "It sorts options."},
                        "expected_outcomes": [{"id": o["id"], "text": o["text"], "answered_in": [5, 7], "status": "answered"}
                                              for o in outcomes]},
            "context": para(share(200), 2),
            "stakeholders": [{"group": g, "goal": "A clear service", "problem": "Gaps in today's offer", "basis": "Hypothesis"}
                             for g in ("Customers", "Front-line staff", "Partners")],
            "priority_group": {"group": "Customers", "reason": "They decide whether the plan works."},
            "competitors": [{"name": n, "strength": "Reach", "weakness": "Slow service", "likely_next_move": "Price cuts [J]",
                             "meaning_for_plan": "Compete on service, not price."} for n in ("Largest rival", "Digital rival", "Regional rival")],
            "own_position": para(share(60), 3),
            "findings": [{"rq_id": q["id"], "finding": "The sources point one way.", "confidence": "medium",
                          "confidence_reason": "several grade B sources", "evidence_ids": [prose_ev[0][0]] if prose_ev else []}
                         for q in rqs],
            "discussion": para(share(300), 4), "source_disagreements": [],
            "counter_argument": "The leading option depends on estimates that may not hold.",
            "recommendations": [{"idea": ("Option A", "Option B", "Option C")[n - 1], "delivers": [outcomes[(n - 1) % len(outcomes)]["id"]],
                                 "answers_rq": [rqs[0]["id"]], "group": "Customers", "how_it_works": para(share(60), n),
                                 "business_case": "The case rests on the findings above [J].", "feasibility": "Feasible within a year.",
                                 "scores": {"value": 4, "feasibility": 3 + n % 2, "return_or_impact": 3},
                                 "score_reasons": "Judgement from the findings."} for n in (1, 2, 3)],
            "rejected_option": {"idea": "Do nothing", "reason": "It leaves the problem as it is."},
            "roadmap": [{"phase": p, "work": "Pilot and measure", "owner": "Product head", "measure": "Uptake",
                         "condition": "Uptake rises"} for p in ("First six months", "Months seven to eighteen")],
            "funding": "Funded from the existing budget [J].",
            "risks": [{"risk": r, "likelihood": "M", "impact": "H", "action": "Review each quarter"} for r in ("Low uptake", "Rule change")],
            "limitations": ["Published sources only."], "not_found": [], "ethics": "No personal data is used.",
            "further_research": ["Survey the priority group."],
            "literature_review": {"review": para(share(250), 5), "gap": "No study covers this organisation directly.", "studies": []},
            "method": {"design": "Desk research.", "selection": "Recent public sources.", "analysis": "Comparison."},
        }

    def editor(self, user: str):
        return {"edits": [], "not_found": []}

    def reviewer(self, user: str):
        questions = _json_block(user, "Questions to answer") or []
        questions = questions if isinstance(questions, list) else []
        checklists = _json_block(user, "Expected outcomes and checklists") or []
        checklists = checklists if isinstance(checklists, list) else []
        return {"answers": [{"id": q, "answer": "yes", "proof": "Part 6", "problem": "", "fields": [], "fix_step": ""}
                            for q in questions],
                "outcome_match": [{"outcome_id": c["outcome_id"], "items": [
                    {"item": i, "score": 1, "part": "Part 7", "missing": "", "private_data": False} for i in c["items"]]}
                    for c in checklists]}

    def reviser(self, user: str):
        if field(user, "Mode") == "suggest":
            return {"status": "suggestions", "message_to_student": "Three places to strengthen.", "suggestions": [
                {"change": "Give the competitor table a growth column on the same basis.", "reason": "Rivals are compared on different measures.",
                 "fields": ["competitors"], "type": "emphasis"},
                {"change": "Test the 12% growth assumption against a 9% case.", "reason": "The plan rests on it.",
                 "fields": ["recommendations", "roadmap"], "type": "assumption"},
                {"change": "Shorten the context part.", "reason": "It repeats the executive summary.",
                 "fields": ["context"], "type": "wording"}]}
        request = field(user, "Student request")
        kind = "wording" if re.search(r"\b(shorter|wording|tone|clearer|simpler)\b", request, re.IGNORECASE) else "emphasis"
        return {"status": "ready" if kind == "wording" else "confirm", "message_to_student": "Here is the plan for your change.",
                "changes": [{"type": kind, "instruction": request[:200] or "Edit", "fields": ["context"], "searches": [],
                             "may_change_recommendation": False}]}


class SimWeb(Web):
    """Search and pages built from the search phrase, in place of the real web."""

    def search(self, query: str) -> list[str]:
        self.searches["deepseek"] = self.searches.get("deepseek", 0) + 1
        slug = re.sub(r"[^a-z0-9]+", "-", query.lower()).strip("-")[:50]
        sites = ["https://www.rbi.org.in/notifications/", "https://economictimes.example/", "https://annualreport.example/",
                 "https://journal.example/article/", "https://industry.example/report/"]
        seed = int(hashlib.sha1(query.encode()).hexdigest(), 16)
        return [f"{sites[(seed + n) % len(sites)]}{slug}-{n}" for n in range(3)]

    def read_page(self, url: str) -> dict | None:
        slug = url.rstrip("/").rsplit("/", 1)[-1]
        topic = slug.replace("-", " ")
        seed = int(hashlib.sha1(url.encode()).hexdigest(), 16)
        lines = []
        for n in range(150):  # about 3,500 words, of which the researcher sees about 1,000 tokens
            value = (seed >> (n % 40)) % 900 + 10
            if n % 4 == 0:
                lines.append(f"In 2026 the {topic} measure reached {value} crore, up {value % 30 + 2}% on the year before.")
            elif n % 11 == 0 and "rbi" in url:
                lines.append(f"Every regulated entity must report {topic} data within {value % 20 + 5} days.")
            else:
                lines.append(f"Analysts describe the {topic} market as competitive, with service quality deciding which "
                             f"providers keep their customers over time.")
        text = " ".join(lines)
        self.read_ok.add(url)
        self.texts[url] = text
        return {"title": topic.title()[:120], "authors": [], "publisher": url.split("/")[2], "date": "2026-10-01",
                "journal": "", "text": text}
