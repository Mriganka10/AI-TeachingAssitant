"""Quick Response: a direct, well-written answer to one question, with follow-up questions.

Teachers and students sometimes need an answer, not a full package (guide, slides, video). This
answers a question the way an expert teacher or colleague would write it: the direct answer
first, then as much explanation as the question needs, in plain, natural prose with no chatbot
habits ("Great question!", "I hope this helps", "As an AI..."). Earlier turns of the same thread
are given as context, so a follow-up ("and for small banks?") is understood.

The answer comes back as blocks (paragraph, heading, bullets, steps, formula, example, table) so
the page can show it cleanly; formulas also get MathML. With web search on, the sources listed
are only the pages the search actually cited, never ones the model wrote itself.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from app.core.config import settings

logger = logging.getLogger(__name__)

KINDS = ("paragraph", "heading", "bullets", "steps", "formula", "example", "table")
MAX_QUESTION = 4000
HISTORY_TURNS = 6

_STRING = {"type": "string"}
SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "title": _STRING,
        "blocks": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "kind": {"type": "string", "enum": list(KINDS)},
                    "text": _STRING,
                    "items": {"type": "array", "items": _STRING},
                    "latex": _STRING,
                    "rows": {"type": "array", "items": {"type": "array", "items": _STRING}},
                },
                "required": ["kind", "text", "items", "latex", "rows"],
            },
        },
        "follow_ups": {"type": "array", "items": _STRING},
        "files_used": {"type": "array", "items": _STRING},
    },
    "required": ["title", "blocks", "follow_ups", "files_used"],
}

SYSTEM = """You answer questions from teachers and students the way an expert teacher or a
knowledgeable colleague would answer in writing. The answer must read as if a thoughtful person
wrote it for this reader.

How to answer:
- Start with the direct answer in the first one or two sentences. Do not restate the question.
- Then explain only as much as the question needs. A simple question gets a short answer (one to
  three paragraphs). A broad question (a strategy, a comparison, a case such as how a bank could
  grow a business line) gets a structured answer: short headings, the reasoning, options with
  their trade-offs, a clear recommendation, and what to watch or measure.
- Give concrete examples, numbers and named frameworks where they help, and say why each matters.
- Use blocks: "paragraph" for prose; "heading" for a short section title (text only); "bullets"
  or "steps" for lists (items, each one line or two); "formula" for an equation (latex = LaTeX,
  text = what it means); "example" for a worked example or illustration (text); "table" for a
  comparison (rows: the first row is the header, at most 5 columns and 8 rows). Leave unused
  fields empty. Mark at most a few key terms in a paragraph with **double asterisks**; use no
  other markdown.
- For a student: help them understand. For homework, exam or assignment-style questions, show
  the reasoning and the method, not only the final answer. For a teacher: answer as a colleague,
  and add a short note on how to explain or teach it only when that clearly helps.
- If there is earlier conversation, the new question may build on it: answer it in that context
  without repeating what was already said.
- your_files are excerpts from the person's own files (notes, readings, data). When one is
  relevant, use it and say so in the text ("your notes on ... say ..."); list the names of the
  files you used in files_used. Never claim a file says something it does not.

Accuracy:
- Never invent facts, figures, quotations, studies, sources or URLs. When web search is
  available, use current, credible sources for anything recent or time-sensitive (company
  results, products, prices, rules, people in roles) and give the date of time-sensitive facts
  ("as of March 2026"). Do not write URLs in the answer: the sources are listed separately.
- When something is uncertain, disputed or depends on the situation, say so plainly in one
  sentence and say what it depends on.
- Decline briefly, without lecturing, anything unsafe or unsuitable for an education setting.

Writing style:
- Plain, natural, confident prose. Vary sentence length. Use "you" where it reads naturally.
- Never open with filler such as "Great question", "Certainly", "Sure", "Absolutely", "Of
  course" or "Here is"; never close with "I hope this helps", "Let me know if", "Feel free to"
  or an offer of more help; no summary paragraph that repeats the answer.
- Never mention AI, a language model, an assistant, training data, a knowledge cutoff or how the
  answer was produced. Never call yourself an expert.
- No emojis. No em dashes (use a comma or a full stop). Avoid stock phrases such as "delve",
  "dive into", "in today's world", "it is important to note", "plays a crucial role", "a
  testament to", "landscape", "realm", "furthermore", "moreover", "in conclusion", "unlock",
  "harness", "seamless", "robust", "leverage", "game-changer".
- title: the topic in 3 to 8 words, like a heading in a notebook.
- follow_ups: three short questions this person might ask next, written the way they would
  type them (first person, no question numbers).
- Language: write everything in `language` when it is given; otherwise in the language the
  question is written in. Keep formulas, numbers, units and names as they are.
"""

# Chatbot habits removed if they slip through.
_OPENER = re.compile(
    r"^(?:(?:that's |what )?(?:a )?(?:great|good|excellent|interesting) question[.!,]?\s*|"
    r"(?:certainly|sure|absolutely|of course)[!.,]\s*|here(?:'s| is) (?:a|an|the) [^.:\n]{0,60}[:.]\s*)",
    re.IGNORECASE,
)
_CLOSER = re.compile(
    r"\s*(?:i hope (?:this|that) helps|let me know if|feel free to|if you have any (?:other|more|further) "
    r"questions|happy to help|hope this (?:helps|clarifies))[^.!?]*[.!?]?\s*$",
    re.IGNORECASE,
)
_SELF = re.compile(r"\b(?:as an ai(?: language model)?|as a language model|as an assistant),?\s*", re.IGNORECASE)


class QuickAnswerError(RuntimeError):
    """The answer could not be made. The message is safe to show."""


def _clean_text(text: str) -> str:
    from app.agents.plain_language import polish_text

    value = _SELF.sub("", str(text or "")).strip()
    value = re.sub(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]\ufe0f?", "", value)
    return polish_text(value).strip()


def _clean_answer(answer: dict) -> dict:
    """Tidy the model's answer: known filler removed, limits applied, MathML added."""
    from app.core.mathml import latex_to_mathml

    blocks = []
    for raw in (answer.get("blocks") or [])[:40]:
        if not isinstance(raw, dict) or raw.get("kind") not in KINDS:
            continue
        kind = raw["kind"]
        block: dict[str, Any] = {"kind": kind, "text": _clean_text(raw.get("text", ""))[:4000]}
        if kind in ("bullets", "steps"):
            block["items"] = [_clean_text(item)[:1200] for item in (raw.get("items") or [])[:15] if str(item).strip()]
            if not block["items"]:
                continue
        if kind == "formula":
            latex = str(raw.get("latex") or "").strip()[:600]
            if not latex:
                continue
            block.update({"latex": latex, "mathml": latex_to_mathml(latex)})
        if kind == "table":
            rows = [[_clean_text(cell)[:300] for cell in row[:5]] for row in (raw.get("rows") or [])[:9]
                    if isinstance(row, list) and any(str(cell).strip() for cell in row)]
            if len(rows) < 2:
                continue
            block["rows"] = rows
        if kind in ("paragraph", "heading", "example") and not block["text"]:
            continue
        blocks.append(block)
    if blocks and blocks[0]["kind"] == "paragraph":
        blocks[0]["text"] = _OPENER.sub("", blocks[0]["text"]).strip()
        if blocks[0]["text"]:
            blocks[0]["text"] = blocks[0]["text"][0].upper() + blocks[0]["text"][1:]
    if blocks and blocks[-1]["kind"] == "paragraph":
        blocks[-1]["text"] = _CLOSER.sub("", blocks[-1]["text"]).strip()
    blocks = [block for block in blocks if block["kind"] not in ("paragraph", "heading") or block["text"]]
    if not blocks:
        raise QuickAnswerError("The answer came back empty. Please ask again.")
    follow_ups = [_clean_text(item)[:200] for item in (answer.get("follow_ups") or [])[:3] if str(item).strip()]
    return {"title": _clean_text(answer.get("title", ""))[:120], "blocks": blocks, "follow_ups": follow_ups}


def plain_text(answer: dict) -> str:
    """The answer as plain text: for the next turn's context and for "Copy"."""
    lines: list[str] = []
    for block in answer.get("blocks") or []:
        kind = block.get("kind")
        if kind in ("bullets", "steps"):
            lines += [f"{'-' if kind == 'bullets' else str(n) + '.'} {item}"
                      for n, item in enumerate(block.get("items") or [], start=1)]
        elif kind == "formula":
            lines.append(f"{block.get('latex', '')}  ({block.get('text', '')})".strip())
        elif kind == "table":
            lines += [" | ".join(row) for row in block.get("rows") or []]
        elif block.get("text"):
            lines.append(block["text"])
    return "\n".join(lines).replace("**", "")


def _citations(response) -> list[dict]:
    """The pages the web search cited, in order, without duplicates."""
    sources, seen = [], set()
    for item in getattr(response, "output", None) or []:
        for content in getattr(item, "content", None) or []:
            for note in getattr(content, "annotations", None) or []:
                if getattr(note, "type", "") != "url_citation":
                    continue
                url = str(getattr(note, "url", "") or "").split("?utm_")[0]
                if not url.startswith(("https://", "http://")) or url in seen:
                    continue
                seen.add(url)
                sources.append({"title": str(getattr(note, "title", "") or url)[:200], "url": url[:500]})
    return sources[:8]


def _mock(question: str, role: str) -> dict:
    reader = "your students" if role != "student" else "you"
    return {
        "title": " ".join(question.split()[:6]).rstrip("?") or "Answer",
        "blocks": [
            {"kind": "paragraph", "text": f"Offline mode: this is a sample answer to \"{question[:120]}\". "
                                          "With an API key set, the full answer appears here.", "items": [],
             "latex": "", "rows": []},
            {"kind": "heading", "text": "What to look at", "items": [], "latex": "", "rows": []},
            {"kind": "bullets", "text": "", "items": ["The main idea in plain words",
                                                     f"An example that helps {reader}", "What to check next"],
             "latex": "", "rows": []},
            {"kind": "formula", "text": "The mean adds all values and divides by how many there are.",
             "items": [], "latex": r"\bar{x} = \frac{1}{n}\sum_{i=1}^{n} x_i", "rows": []},
        ],
        "follow_ups": ["Can you give me a real example?", "How would this come up in an exam?",
                       "What are the common mistakes?"],
        "files_used": [],
    }


def answer_question(question: str, *, history: list[dict], role: str, language: str = "",
                    use_web_search: bool = True, files: list[dict] | None = None) -> tuple[dict, str]:
    """(cleaned answer {title, blocks, follow_ups, sources}, model name)."""
    from app.agents.llm import create_openai_client
    from app.agents.structured import is_mock

    question = " ".join(str(question or "").split())[:MAX_QUESTION]
    if len(question) < 2:
        raise QuickAnswerError("Type your question first.")
    if is_mock():
        return {**_clean_answer(_mock(question, role)), "sources": []}, "mock"
    if not settings.openai_api_key:
        raise QuickAnswerError("Quick answers are not set up on the server yet. Please ask your administrator.")
    model = settings.quick_answer_model or settings.openai_model
    task = {
        "question": question,
        "asked_by": role if role in ("student", "researcher") else "teacher",
        "your_files": [{"name": f["name"], "excerpt": f["text"][:2000]} for f in files or []] or "none",
        "language": language or "",
        "earlier_conversation": [
            {"question": turn.get("question", "")[:1500], "answer": turn.get("answer_text", "")[:1500]}
            for turn in history[-HISTORY_TURNS:]
        ],
        "web_search_available": use_web_search,
    }
    kwargs: dict[str, Any] = {
        "model": model,
        "instructions": SYSTEM,
        "input": [{"role": "user", "content": [{"type": "input_text", "text": json.dumps(task, ensure_ascii=False)}]}],
        "max_output_tokens": settings.quick_answer_max_output_tokens,
        "store": False,
        "text": {"format": {"type": "json_schema", "name": "quick_answer", "schema": SCHEMA, "strict": True}},
    }
    if use_web_search:
        kwargs["tools"] = [{"type": "web_search"}]
    if model.startswith("gpt-5"):
        kwargs["reasoning"] = {"effort": settings.quick_answer_reasoning_effort}
    try:
        response = create_openai_client(api_key=settings.openai_api_key).responses.create(**kwargs)
    except Exception as exc:
        logger.warning("Quick answer request failed: %s", exc)
        raise QuickAnswerError("The answer could not be made just now. Please try again.") from exc
    if getattr(response, "status", None) == "incomplete":
        raise QuickAnswerError("The answer was cut short. Try a narrower question, or ask again.")
    try:
        parsed = json.loads(response.output_text)
    except (TypeError, json.JSONDecodeError) as exc:
        raise QuickAnswerError("The answer came back unreadable. Please ask again.") from exc
    used = {str(name) for name in parsed.get("files_used") or []}
    own = [{"title": f"Your file: {f['name']}", "url": ""} for f in files or [] if f["name"] in used]
    own = list({item["title"]: item for item in own}.values())
    return {**_clean_answer(parsed), "sources": own + (_citations(response) if use_web_search else [])}, model
