"""Subject profiles: how a good teacher of each field structures a lesson and what they draw.

A law class is taught with cases and statutes, an accounting class with worked entries, an
anatomy class with labelled structures, a history class with timelines and sources. The profile
for a lesson is chosen from its topic, course and audience (any language; English keywords and
common Indian course names are recognised), and its guidance is sent to the lesson writer.

Detection is by keywords and is deliberately forgiving: an unknown field gets the general
profile, which still works for any subject.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class SubjectProfile:
    key: str
    name: str
    keywords: tuple[str, ...]
    teaching: str  # how lessons in this field are built
    figures: str  # which figure kinds suit this field
    care: str = ""  # accuracy and safety notes


PROFILES: tuple[SubjectProfile, ...] = (
    SubjectProfile(
        "medicine", "Medicine and health sciences",
        ("mbbs", "medicine", "medical", "anatomy", "physiology", "pathology", "pharmacology", "nursing",
         "clinical", "surgery", "bds", "dental", "pharmacy", "b.pharm", "physiotherapy", "biochemistry",
         "microbiology", "heart", "kidney", "brain", "disease", "diagnosis", "organ", "nerve", "blood"),
        "Move from structure to function to clinical relevance. Use a short clinical vignette as the "
        "worked example. Name structures with standard anatomical terms.",
        "labelled_photo for real structures (organs, tissues, instruments), process or cycle for "
        "physiological pathways, table for comparisons of conditions or drugs, line_chart for "
        "physiological curves only with real reference values.",
        "Give no patient-specific dosing. Follow current standard guidance and say when practice "
        "differs between regions. Note that clinical decisions need a qualified professional.",
    ),
    SubjectProfile(
        "law", "Law",
        ("law", "llb", "ll.b", "legal", "constitution", "statute", "act,", " act ", "section ", "court",
         "judgment", "contract", "tort", "criminal", "ipc", "bns", "crpc", "bnss", "jurisprudence",
         "article 21", "writ", "evidence act", "case law", "legislation", "rights"),
        "Teach through cases and provisions: facts, issue, rule, analysis, conclusion. Quote the "
        "section or article number exactly and say which law and jurisdiction it belongs to.",
        "process for legal procedures (filing to judgment), hierarchy for court structures or "
        "classifications, timeline for case histories and amendments, table or comparison for "
        "distinguishing doctrines or old and new provisions.",
        "Never invent a case name, citation, section number or holding. Note that laws change and "
        "name the version or year you rely on.",
    ),
    SubjectProfile(
        "commerce", "Commerce, accounting and finance",
        ("commerce", "b.com", "bcom", "m.com", "accounting", "accountancy", "journal entry", "ledger",
         "balance sheet", "finance", "financial", "tax", "gst", "audit", "cost", "ca ", "cma", "banking",
         "investment", "time value of money", "interest", "depreciation", "cash flow", "ratio analysis"),
        "Teach with worked numerical examples using realistic figures and the local currency where it "
        "fits. Show each calculation step and the final entry or statement.",
        "table for journal entries, T-accounts, ledgers and statements, bar_chart or line_chart for "
        "real or clearly illustrative figures, equation_steps for formulas such as NPV or ratios, "
        "process for accounting cycles and procedures.",
        "Label example figures as examples. Name the accounting standard or tax year when it matters.",
    ),
    SubjectProfile(
        "economics", "Economics",
        ("economics", "economy", "demand", "supply", "elasticity", "gdp", "inflation", "market",
         "monetary", "fiscal", "macroeconomics", "microeconomics", "utility", "equilibrium"),
        "Explain with a familiar market example, then the model, then what changes when one factor "
        "moves.",
        "function_plot or line_chart for curves (demand and supply, cost curves), table for "
        "comparisons, concept_map for causes and effects, equation_steps for formulas.",
        "Use real data only from named sources; otherwise label numbers as illustrative.",
    ),
    SubjectProfile(
        "management", "Management and business",
        ("mba", "bba", "management", "marketing", "human resource", "hrm", "strategy", "leadership",
         "organisation", "organization", "operations", "entrepreneurship", "business"),
        "Teach with a short company case, then the framework, then how to apply it.",
        "concept_map or hierarchy for frameworks, process for procedures, comparison for options, "
        "bar_chart for data.",
    ),
    SubjectProfile(
        "engineering", "Engineering and technology",
        ("engineering", "b.tech", "btech", "b.e.", "m.tech", "circuit", "electrical", "electronics",
         "mechanical", "civil", "thermodynamics", "fluid", "structural", "signal", "control system",
         "machine", "semiconductor", "transistor", "voltage", "current", "resistance", "network",
         "computer science", "algorithm", "data structure", "programming", "software", "database"),
        "Build from the physical idea to the model to a worked design or calculation with units at "
        "every step.",
        "circuit for simple circuits, function_plot for characteristic curves, equation_steps for "
        "derivations, process for algorithms and procedures, table for specifications, "
        "hierarchy for system structures.",
        "Check units and significant figures in every calculation.",
    ),
    SubjectProfile(
        "physics", "Physics",
        ("physics", "force", "motion", "newton", "energy", "momentum", "wave", "optics", "electric",
         "magnetic", "quantum", "gravitation", "velocity", "acceleration", "kinematics"),
        "Start from an everyday observation, then the law, then a worked problem with units.",
        "function_plot for graphs of motion and fields, equation_steps for derivations, process "
        "for experiments, labelled_photo for apparatus.",
        "Check units in every equation.",
    ),
    SubjectProfile(
        "chemistry", "Chemistry",
        ("chemistry", "chemical", "molecule", "reaction", "acid", "base", "organic", "inorganic",
         "compound", "bond", "periodic", "mole", "titration", "polymer", "benzene", "ethanol"),
        "Move from what we observe to what happens to the particles, then the equation and a "
        "worked calculation.",
        "molecule (with a correct SMILES string) for structures, equation_steps for reactions "
        "and calculations, process for lab procedures, table for properties.",
        "Balance every chemical equation. Mention safety for any lab procedure.",
    ),
    SubjectProfile(
        "biology", "Biology and life sciences",
        ("biology", "botany", "zoology", "cell", "photosynthesis", "genetics", "dna", "evolution",
         "ecology", "plant", "animal", "enzyme", "respiration", "mitosis", "protein"),
        "Explain structure and function together, with a familiar living example.",
        "labelled_photo for real organisms and structures, cycle for life cycles and biochemical "
        "cycles, process for pathways, hierarchy for classification, venn for comparisons.",
    ),
    SubjectProfile(
        "mathematics", "Mathematics and statistics",
        ("mathematics", "maths", "math", "algebra", "calculus", "geometry", "trigonometry",
         "statistics", "probability", "matrix", "integral", "derivative", "equation", "theorem",
         "function", "linear", "differential"),
        "Give the idea in words, then the formal statement, then fully worked examples, then a "
        "common mistake.",
        "function_plot for functions and graphs, equation_steps for derivations and solutions, "
        "table for values, venn for sets.",
        "Check every step of every calculation.",
    ),
    SubjectProfile(
        "history", "History and heritage",
        ("history", "historical", "empire", "dynasty", "war", "revolution", "independence",
         "freedom struggle", "colonial", "ancient", "medieval", "civilization", "civilisation", "mughal"),
        "Tell it as causes, events and consequences, with dates and named primary sources.",
        "timeline for sequences of events, concept_map for causes and effects, comparison for "
        "periods or rulers, labelled_photo for monuments and artefacts.",
        "Give dates and names exactly; mention where historians disagree.",
    ),
    SubjectProfile(
        "geography", "Geography and environment",
        ("geography", "climate", "monsoon", "river", "soil", "population", "environment", "earth",
         "weather", "map", "region", "landform", "agriculture", "resources"),
        "Connect place, process and people, with real examples from the region the class knows.",
        "process or cycle for physical processes (water cycle, monsoon), bar_chart or line_chart "
        "for climate and population data, labelled_photo for landforms, comparison for regions.",
        "Use real data only from named sources.",
    ),
    SubjectProfile(
        "social", "Social sciences and humanities",
        ("political science", "politics", "sociology", "psychology", "philosophy", "anthropology",
         "public administration", "governance", "society", "social", "ethics", "education"),
        "Present the key ideas with thinkers and real examples, and contrast schools of thought.",
        "concept_map for theories, comparison for schools of thought, hierarchy for structures, "
        "timeline for the development of ideas.",
        "Present contested views fairly and attribute each to its thinkers.",
    ),
    SubjectProfile(
        "languages", "Languages and literature",
        ("literature", "poem", "poetry", "novel", "drama", "grammar", "english", "hindi", "bengali",
         "tamil", "sanskrit", "linguistics", "language", "prose", "author", "shakespeare", "tagore"),
        "Read closely: context, text, technique, meaning. Quote briefly and accurately.",
        "concept_map for themes and characters, timeline for an author's life or a plot, "
        "comparison for texts or devices, table for grammar forms.",
        "Quote only short passages, and only of works out of copyright or for analysis.",
    ),
    SubjectProfile(
        "arts", "Fine arts, design and media",
        ("art", "painting", "sculpture", "music", "dance", "design", "architecture", "film", "media",
         "photography", "fashion", "theatre"),
        "Look first: describe the work, then technique, then context and meaning.",
        "labelled_photo for works and techniques (only openly licensed images), timeline for "
        "movements, comparison for styles.",
    ),
)

GENERAL = SubjectProfile(
    "general", "General",
    (),
    "Start with why the topic matters, explain it simply, then give a worked example and a check.",
    "Choose whatever figure makes the main idea easiest to see.",
)


def detect_subject(*texts: object) -> SubjectProfile:
    """The best-matching profile for the lesson's topic, course, audience and instructions."""
    text = " " + re.sub(r"\s+", " ", " ".join(str(t or "") for t in texts)).lower() + " "
    best, best_score = GENERAL, 0
    for profile in PROFILES:
        score = 0
        for keyword in profile.keywords:
            # Whole words only: "revolution" must not count as "evolution".
            if re.search(r"(?<![a-z])" + re.escape(keyword.strip()) + r"(?:s|es)?(?![a-z])", text):
                # Course names and specific terms count more than common words.
                score += 3 if len(keyword) > 7 or "." in keyword else 1
        if score > best_score:
            best, best_score = profile, score
    return best


def guidance(profile: SubjectProfile) -> dict:
    """What the lesson writer receives in its request."""
    return {
        "field": profile.name,
        "how_to_teach_this_field": profile.teaching,
        "figures_that_suit_this_field": profile.figures,
        "accuracy_and_care": profile.care,
    }
