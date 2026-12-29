"""Run with: python -m unittest discover tests
A scripted stand-in replaces the AI model, so this tests the code and the
workflow, not the quality of what a real model writes. All companies and
figures here are fictional."""
import copy
import json
import re
import sys
import unittest
from pathlib import Path

from app.agents.research_framework.schema_check import check_schemas_supported

ROOT = Path(__file__).parent.parent
from app.agents.research_framework import checks
from app.agents.research_framework import pipeline
from app.agents.research_framework.pipeline import NeedsPerson, Project, Services
from app.agents.research_framework.render import citations, to_markdown

PAGES = {
    "https://alpha.example/results": dict(title="Results", authors=[], publisher="Alpha Lender", date="2026-10-20",
        text="Alpha Lender manages loans of ₹1,000 crore. Loans grew 15% in the year to September 2026. "
             "Used vehicles are 12% of the book. The canteen has new chairs."),
    "https://beta.example/results": dict(title="Results", authors=[], publisher="Beta Lender", date="2026-10-21",
        text="Beta Lender grew 25% in the same year. Its Stage 3 loans are 3.25% of the total."),
    "https://rules.rbi.org.in/x": dict(title="Lending directions", authors=[], publisher="Reserve Bank of India",
        date="2026-07-01", text="Each lender must keep at least 10% of every joint loan."),
    "https://journal.example/study": dict(title="Diversification and risk", authors=["Rao, A.", "Sen, B.", "Das, C."],
        publisher="", journal="Journal of Lending", date="2020", text="Across 105 banks, diversification did not guarantee safety."),
}
FACTS = [("₹1,000 crore", "size", "A", False), ("grew 15%", "growth", "A", False), ("12% of the book", "mix", "A", False),
         ("grew 25%", "rival growth", "A", False), ("3.25%", "rival bad loans", "A", False),
         ("at least 10%", "", "A", True), ("105 banks", "", "A", False)]
BRIEF = dict(status="confirm_brief", outcomes=[dict(id="O1", text="Competitor analysis"), dict(id="O2", text="Three-year plan")],
    project_type="desk_research", second_type=None, subject="one_company", main_question="How should Alpha grow?",
    research_questions=[dict(id="RQ1", text="Can Alpha loans growth continue?")], scope="Lending in India",
    framework=dict(name="Ansoff matrix", why_it_fits="It sorts growth options."),
    outcome_map=[dict(outcome_id="O1", parts=[5], status="now")], expert_voice="business_analyst", mode="standard",
    layout="company", word_limit=2350, referencing_style="APA 7", assumptions=[], data_to_collect=[],
    outcome_checklists=[dict(outcome_id=o, items=[f"item {i}" for i in range(6)]) for o in ("O1", "O2")],
    must_have=["size", "growth", "mix", "rival growth", "rival bad loans"], searches=["alpha results", "beta results"])
ANALYSIS = dict(
    tables=[dict(id="T1", title="Growth of the two lenders", part=5, columns=["Lender", "Growth"],
                 rows=[["Alpha", "15% [E2]"], ["Beta", "25% [E4]"]]),
            dict(id="T2", title="Yearly targets", part=8, columns=["Year", "Loans, ₹ crore"], rows=[["2029", "=C1"]])],
    calculations=[dict(id="C1", label="Loans in 2029", formula="a*(1+g)**3", unit="₹ crore", decimals=0,
                       inputs=[{"name": "a", "value": 1000, "from": "E1"}, {"name": "g", "value": 0.14, "from": "J"}])],
    findings=[dict(rq_id="RQ1", finding="Growth can continue", confidence="medium", confidence_reason="one source", evidence_ids=["E2"])],
    disagreements=[], options=[dict(idea=f"Idea {'ABC'[i]}", delivers=["O2"], scores=dict(value=4, feasibility=4, return_or_impact=3),
                                    reason="fits", must_change_first="") for i in range(3)],
    rejected=dict(idea="Gold loans", reason="new skill"), counter_argument="It narrows the business.", unmet=[])
REPORT = dict(title="Alpha Lender: grow used vehicles first", keywords=["lending", "vehicles", "growth"],
    executive_summary="Alpha Lender should grow used-vehicle lending first. Its loans grew 15% [E2].",
    problem=dict(situation="Alpha Lender manages ₹1,000 crore of loans [E1].", main_question="How should Alpha grow?",
        research_questions=[dict(id="RQ1", text="Can growth continue?")], scope="Lending in India.",
        framework=dict(name="Ansoff matrix", why_it_fits="it sorts growth options."),
        expected_outcomes=[dict(id="O1", text="Competitor analysis", answered_in=[5], status="answered"),
                           dict(id="O2", text="Three-year plan", answered_in=[7, 8], status="answered")]),
    context="Used vehicles are 12% of the book [E3]. See Part 10.",
    stakeholders=[dict(group="Repeat borrowers", goal="A second loan", problem="Slow approval", basis="Hypothesis")] * 2,
    priority_group=dict(group="Repeat borrowers", reason="Their record is known."),
    competitors=[dict(name="Beta Lender", strength="Growth of 25% [E4]", weakness="Bad loans of 3.25% [E5]",
                      likely_next_move="Expand branches [J]", meaning_for_plan="Lend early to known customers")],
    own_position="Alpha Lender is slower than Beta Lender, as Table T1 shows.",
    findings=[dict(rq_id="RQ1", finding="Growth can continue", confidence="medium", confidence_reason="one company source", evidence_ids=["E2"])],
    discussion="The evidence supports caution. Moreover, the study covered 105 banks [E7].", source_disagreements=[],
    counter_argument="The plan narrows the business.",
    recommendations=[dict(idea=f"Idea {'ABC'[i]}", delivers=["O2"], answers_rq=["RQ1"], group="Repeat borrowers",
        how_it_works="Offer a second loan.", business_case="Loans reach ₹1,482 crore by 2029 [C1][J].",
        feasibility="Each lender keeps at least 10% of a joint loan [E6].", scores=dict(value=4, feasibility=4, return_or_impact=3),
        score_reasons="Judgement.") for i in range(3)],
    rejected_option=dict(idea="Gold loans", reason="It needs new skills."),
    roadmap=[dict(phase="To 2027", work="Pilot", owner="Vehicle head", measure="Arrears", condition="Arrears stay level")] * 2,
    funding="Profit funds the plan [J].", risks=[dict(risk="Drought", likelihood="H", impact="H", action="Limit loans")] * 2,
    limitations=["Published sources only."], not_found=["Profit by product"], ethics="Do not lend beyond means.",
    further_research=["Interview borrowers."],
    literature_review=dict(review="Diversification gives no guarantee of safety [E7].", gap="No Indian study was found.",
        studies=[dict(evidence_id="E7", method_and_sample="105 banks", finding="No guarantee", used_in=[6])]),
    method=dict(design="Case study.", selection="Latest results.", analysis="Comparison."))


class Model:
    """Plays every agent. `quirks` makes it misbehave on purpose."""
    def __init__(self, **quirks):
        self.q, self.calls, self.reviews = quirks, [], 0

    def __call__(self, model, system, user):
        assert not re.search(r"\{\{\w+\}\}", system + user), "unfilled placeholder"
        assert "JSON SCHEMA FOR YOUR REPLY" in system
        agent = next(k for k, v in {"planner": "You plan research", "researcher": "You extract", "analyst": "You are the analyst",
            "toolmaker": "You prepare the working", "writer": "You write research", "editor": "senior editor",
            "reviewer": "final quality reviewer", "reviser": "You help a management"}.items() if v in system[:200])
        self.calls.append(agent)
        out = getattr(self, agent)(user)
        return (out if isinstance(out, str) else json.dumps(out)), 100

    def planner(self, user):
        if "Answers so far: none" in user:
            return dict(status="needs_answers", questions=[dict(id="Q4", text="Does your institute allow AI?")])
        brief = copy.deepcopy(BRIEF)
        brief.update(self.q.get("brief", {}))
        return brief

    def researcher(self, user):
        lost = self.q.get("lost") if self.calls.count("researcher") == 1 else None
        found = []
        for key, must, grade, rule in FACTS:
            hit = re.search(rf"^(P\d+\.\d+) .*{re.escape(key)}", user, re.M)
            if hit and must != lost and key not in user.split("Already saved:")[1].split("Passages:")[0]:
                found.append(dict(claim=f"Claim: {key}", source_sentences=[hit.group(1)], helps="RQ1", must_have=must, grade=grade, is_rule=rule))
        if self.q.get("fake_label"):
            found.append(dict(claim="Invented", source_sentences=["P9.99"], helps="RQ1", must_have="", grade="A", is_rule=False))
        return dict(evidence=found, open_in_full=[], still_missing=[])

    def analyst(self, user):
        return ANALYSIS

    def toolmaker(self, user):
        return dict(type="field_research", items=[dict(name="Questionnaire", content="1. How often do you borrow?", links_to=["RQ1"])])

    def writer(self, user):
        report = copy.deepcopy(REPORT)
        fixing = not user.rstrip().endswith("Parts to fix, with reasons: none")
        if self.q.get("wrong_number") and (not fixing or self.q["wrong_number"] == "always"):
            report["context"] = "Used vehicles are 21% of the book [E3]."
        if fixing and "student_request" in user:
            report["context"] = "Used vehicles are 12% of the book [E3], a small share."
        return report

    def editor(self, user):
        return dict(edits=[dict(field="discussion", old_text="Moreover, the study", new_text="The study")], not_found=[])

    def reviewer(self, user):
        self.reviews += 1
        asked = json.loads(re.search(r"Questions to answer: (\[.*?\])", user).group(1))
        weak = self.q.get("weak_outcome", 0) >= self.reviews
        items = [dict(item=f"item {i}", score=0.5 if weak and i < 3 else 1, part="Part 5", missing="rivals" if weak and i < 3 else "",
                      private_data=bool(self.q.get("private"))) for i in range(6)]
        return dict(answers=[dict(id=q, answer="yes", proof="Part 1", problem="", fields=[], fix_step="") for q in asked],
                    outcome_match=[dict(outcome_id=o, items=items) for o in ("O1", "O2")])

    def reviser(self, user):
        if user.startswith("Mode: suggest"):
            return dict(status="suggestions", message_to_student="", suggestions=[dict(change="Add a bank", reason="none covered", fields=["competitors"], type="new_evidence")])
        if "invent" in user.split("Student request:")[1]:
            return dict(status="declined", message_to_student="I cannot invent answers. I can write a questionnaire.")
        kind = self.q.get("change", "emphasis")
        return dict(status="confirm", message_to_student="ok", changes=[dict(type=kind, instruction="say more", fields=["context"], searches=["beta results"], may_change_recommendation=False)])


def project(similarity=5, answers=True, student="", **quirks):
    model = Model(**quirks)
    p = Project(Services(model, lambda q: list(PAGES), lambda u: PAGES[u],
                         (lambda t: similarity) if similarity is not None else None, lambda u: True),
                dict(problem_statement="How should Alpha grow?", expected_outcome="Competitor analysis; three-year plan",
                     organisation="Alpha", sector="Finance", level="MBA"), student)
    if answers:
        p.start()
        p.answer({"Q4": "AI allowed, company layout"})
        p.confirm_brief()
    return p, model


class Workflow(unittest.TestCase):
    def test_full_run_to_final(self):
        p, m = project()
        result = p.run()
        self.assertEqual(result, {"status": "with_student", "open_checks": {}})
        self.assertNotIn("Moreover", p.state["report"]["discussion"])
        self.assertEqual(p.state["still_missing"], [])
        self.assertTrue(p.suggest())
        self.assertEqual(p.finalise({"B3": False})["status"], "blocked")
        out = p.finalise({"B3": True})
        self.assertEqual(out["status"], "final")
        text = out["markdown"]
        for wanted in ("(Alpha Lender, 2026)", "(Beta Lender, 2026)", "(Rao et al., 2020)", "1,482", "## 12. References",
                       "Rao, A., Sen, B., & Das, C. (2020). Diversification and risk. *Journal of Lending*", "AI use statement"):
            self.assertIn(wanted, text)
        self.assertIsNone(re.search(r"\[(E\d+|C\d+|S|J)\]|\bT\d\b|\{\{", text))
        json.dumps(p.state)   # the project can be saved

    def test_no_research_before_confirmation(self):
        p, m = project(answers=False)
        self.assertEqual(p.start()["status"], "needs_answers")
        with self.assertRaises(ValueError):
            p.run()
        self.assertEqual(p.answer({"Q4": "Not allowed", "ai_allowed": False})["status"], "stopped")
        self.assertNotIn("researcher", m.calls)

    def test_brief_without_ai_permission_is_refused(self):
        p, _ = project(answers=False)
        p.start()
        with self.assertRaises(NeedsPerson):
            p.answer({"Q1": "Mentor"})

    def test_lost_must_have_figure_is_recovered(self):
        p, m = project(lost="mix")
        p.run()
        self.assertEqual(p.state["still_missing"], [])
        self.assertEqual(m.calls.count("researcher"), 2)

    def test_invented_sentence_label_is_dropped(self):
        p, _ = project(fake_label=True)
        p.run()
        self.assertFalse([e for e in p.state["evidence"] if e["claim"] == "Invented"])

    def test_wrong_number_is_fixed_or_stopped(self):
        p, m = project(wrong_number="once")
        self.assertEqual(p.run()["status"], "with_student")
        self.assertIn("12%", p.state["report"]["context"])
        p, m = project(wrong_number="always")
        result = p.run()
        self.assertEqual(result["status"], "with_person")
        self.assertIn("A3", result["open_checks"])
        self.assertEqual(m.calls.count("writer"), 3)   # first draft and two fixes
        with self.assertRaises(ValueError):
            p.person_decision("A3", "Asha", "looks fine")

    def test_outcome_below_90_goes_back(self):
        p, m = project(weak_outcome=1)
        self.assertEqual(p.run()["status"], "with_student")
        self.assertEqual(p.state["outcome_scores"], {"O1": 100, "O2": 100})
        p, m = project(weak_outcome=9, private=True)
        result = p.run()
        self.assertEqual((result["status"], p.state["outcome_scores"]["O1"]), ("with_person", 75))
        self.assertEqual(p.person_decision("A1", "Asha Rao", "company will not share costs"), "with_student")

    def test_no_similarity_checker_needs_a_named_person(self):
        p, _ = project(similarity=None)
        result = p.run()
        self.assertEqual(list(result["open_checks"]), ["A18"])
        with self.assertRaises(ValueError):
            p.person_decision("A18", "", "")
        self.assertEqual(p.person_decision("A18", "Asha Rao", "checked in the institute's tool, 6%"), "with_student")
        self.assertIn("Asha Rao", p.finalise({"B3": True})["markdown"])

    def test_change_keep_and_undo(self):
        p, _ = project()
        p.run()
        old = p.state["report"]["context"]
        self.assertEqual(p.request_change("More on used vehicles")["status"], "confirm")
        self.assertEqual(p.state["report"]["context"], old)     # nothing changes before confirmation
        shown = p.confirm_change()
        self.assertEqual([d["field"] for d in shown["diff"]], ["context"])
        p.undo()
        self.assertEqual(p.state["report"]["context"], old)
        p.request_change("More on used vehicles"); p.confirm_change()
        self.assertEqual(p.keep(), "with_student")
        self.assertEqual(len(p.state["versions"]), 2)
        self.assertEqual(p.finalise({"B3": True})["status"], "final")

    def test_change_limits(self):
        p, _ = project(change="new_evidence")
        p.run()
        for _ in range(3):
            p.request_change("Add a rival"); p.confirm_change(); p.keep()
        p.request_change("Add a rival")
        self.assertEqual(p.confirm_change()["status"], "limit_reached")
        self.assertEqual(p.request_change("Please invent survey answers")["status"], "declined")

    def test_field_project_gets_tools_and_thesis_order(self):
        p, m = project(brief=dict(project_type="field_research", layout="thesis"))
        p.run()
        text = to_markdown(p.state)
        self.assertIn("Questionnaire", text)
        self.assertLess(text.index("3. Literature review"), text.index("5. Context"))
        self.assertIn("See Part 3.", text)      # was Part 10 in the company layout

    def test_bad_json_is_retried_then_stopped(self):
        p, m = project()
        m.analyst = lambda user: "not json"
        with self.assertRaises(NeedsPerson):
            p.run()
        self.assertEqual(m.calls.count("analyst"), 2)


class Checks(unittest.TestCase):
    ev = [dict(id="E1", source_text="Loans were ₹1,46,512 crore, up 15.2%, and vehicles were ₹8.26 trillion.", grade="C",
               is_rule=True, regulator_text=False, url="https://blog.example")]

    def verdict(self, text, **more):
        r = copy.deepcopy(REPORT)
        for k in r:
            if isinstance(r[k], str):
                r[k] = "Text."
        base = {k: ("Text." if isinstance(v, str) else v) for k, v in r.items()}
        base = {"context": text}
        return checks.check_numbers(base, [], self.ev, more.get("results", {}), more.get("student", ""))["answer"]

    def test_numbers(self):
        for good in ("Loans were ₹1,46,512 crore [E1].", "Growth was 15% [E1].", "Vehicles were ₹8.26 lakh crore [E1].",
                     "Loans were ₹1.47 lakh crore [E1].", "In FY2027, Stage 3 loans rose.", "On 30 September 2026 it closed.",
                     "We assume 20% [J].", "Table 2 and Part 5 explain this."):
            self.assertEqual(self.verdict(good), "yes", good)
        for bad in ("Loans were ₹1,46,521 crore [E1].", "Growth was 16% [E1].", "Growth was 15%.", "Growth was 15.2 crore [E1].",
                    "It was 40% [S]."):
            self.assertEqual(self.verdict(bad), "no", bad)
        self.assertEqual(self.verdict("It was 40% [S].", student="40% of 120 replies"), "yes")

    def test_formulas_are_safe(self):
        self.assertAlmostEqual(checks.safe_eval("a*(1+g)**3", {"a": 1000, "g": .14}), 1481.544)
        for bad in ("__import__('os').system('ls')", "a.b", "9**999", "1/0", "x"):
            with self.assertRaises((ValueError, ZeroDivisionError)):
                checks.safe_eval(bad, {"a": 1})

    def test_calculation_input_must_match_source(self):
        calc = dict(calculations=[dict(id="C1", label="", formula="a*2", unit="", decimals=0, inputs=[{"name": "a", "value": 999, "from": "E1"}])])
        self.assertTrue(checks.calculate(calc, self.ev)[1])

    def test_edits_cannot_change_facts(self):
        for new in ("Its loans grew 16% [E2].", "Its loans grew 15%.", "Its loans grew 15% [E3]."):
            _, refused = checks.apply_edits(REPORT, [dict(field="executive_summary", old_text="Its loans grew 15% [E2].", new_text=new)])
            self.assertEqual(len(refused), 1, new)
        _, refused = checks.apply_edits(REPORT, [dict(field="findings[0].confidence", old_text="medium", new_text="high")])
        self.assertEqual(len(refused), 1)

    def test_other_checks(self):
        r = copy.deepcopy(REPORT)
        r["findings"][0]["evidence_ids"] = ["E1"]
        self.assertEqual(checks.check_confidence(r, self.ev)["answer"], "no")
        r["context"] = "Joint loans need a share [E1]."
        self.assertEqual(checks.check_rules(r, self.ev)["answer"], "no")
        r["discussion"] = "The team surveyed 40 borrowers."
        self.assertEqual(checks.check_data_claims(r)["answer"], "no")
        self.assertTrue(checks.is_regulator("https://www.rbi.org.in/a"))
        self.assertFalse(checks.is_regulator("https://rbi.org.in.fake.example/a"))
        self.assertEqual(checks.check_similarity(12)["answer"], "no")
        self.assertEqual(checks.indian_format(146512), "1,46,512")
        self.assertEqual(checks.indian_format(12345678.5, 1), "1,23,45,678.5")

    def test_same_author_and_year_get_letters(self):
        ev = [dict(id=f"E{i}", url=f"https://x/{i}", authors=[], publisher="Mahindra", date=f"2026-0{i}-01", title=f"T{i}") for i in (1, 2)]
        self.assertEqual(citations(ev, {"E1", "E2"})[0], {"E1": "Mahindra, 2026a", "E2": "Mahindra, 2026b"})

    def test_files_agree(self):
        for name in ("planner", "researcher", "analyst", "toolmaker", "writer", "editor", "reviewer", "reviser"):
            _, _, schema = pipeline._load(name)
            check_schemas_supported(schema)
            self.assertIn(name, checks.CONFIG["models"])


if __name__ == "__main__":
    unittest.main()
