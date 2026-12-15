"""Lesson figures: the JSON spec the lesson writer fills in, its clean-up, and rendering.

One `figure` per lecture section. The writer picks the kind that makes the section's main idea
easiest to see (`FIGURE_KINDS`), fills only the fields that kind uses, and leaves the rest empty.
`clean_figure` checks the spec and returns None if it cannot be drawn, in which case the section
falls back to its simple diagram, so a lesson always has a picture per section.
"""

from __future__ import annotations

import logging
import math
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from app.core.config import settings

logger = logging.getLogger(__name__)

FIGURE_KINDS = [
    "process", "cycle", "hierarchy", "concept_map", "comparison", "table", "timeline", "venn",
    "bar_chart", "line_chart", "pie_chart", "function_plot", "equation_steps",
    "labelled_photo", "illustration", "circuit", "molecule",
]

_S = {"type": "string"}
_N = {"type": "number"}


def _obj(properties: dict) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def _arr(item: dict, maximum: int) -> dict:
    return {"type": "array", "items": item, "maxItems": maximum}


FIGURE_SCHEMA = _obj({
    "kind": {"type": "string", "enum": FIGURE_KINDS},
    "caption": _S,
    "alt_text": _S,
    "title": _S,
    "items": _arr(_obj({"label": _S, "detail": _S, "parent": _S, "group": _S}), 12),
    "links": _arr(_obj({"source": _S, "target": _S, "label": _S}), 12),
    "columns": _arr(_S, 6),
    "rows": _arr(_arr(_S, 6), 12),
    "categories": _arr(_S, 16),
    "series": _arr(_obj({"name": _S, "values": _arr(_N, 16)}), 6),
    "x_label": _S,
    "y_label": _S,
    "expression": _S,
    "x_min": _N,
    "x_max": _N,
    "equations": _arr(_obj({"latex": _S, "note": _S}), 10),
    "image_query": _S,
    "parts": _arr(_obj({"name": _S, "description": _S}), 8),
    "smiles": _S,
})

# Written into the lesson prompt: how to fill the figure for each kind.
FIGURE_GUIDE = """
Figures: give every lecture section one `figure`, the picture a good textbook would print next to
that section so its main idea is easiest to understand. Choose the kind that fits the idea and the
field (see subject_profile.figures_that_suit_this_field). Fill only the fields that kind uses;
leave every other field empty ("" , [] or 0).
- process: ordered steps. items = 2-8 steps (label 1-5 words, detail one short phrase).
- cycle: steps that repeat. items = 3-8 steps.
- hierarchy: types or parts of something. items with parent = the label of the item above it
  (empty for the top). 3-12 items, at most 3 levels.
- concept_map: one central idea (the first item, parent empty) with 3-7 related ideas (parent =
  central label). links (optional) label the relation: source, target, label (2-4 words).
- comparison: 2-3 things compared on 3-7 aspects. columns = ["Aspect", thing 1, thing 2, ...];
  rows = one row per aspect, first cell the aspect.
- table: any small grid: journal entries, T-accounts, statements, values, grammar forms.
  columns = headings (2-6), rows = 1-12 rows of short cells.
- timeline: dated events in order. items: label = event, detail = one phrase, group = the date.
- venn: 2-3 overlapping groups. columns = the group names; items: label = a member, group = the
  names of every group it belongs to, comma-separated.
- bar_chart / line_chart / pie_chart: categories = x labels; series = named number lists (one
  value per category; pie uses one series). Use real figures only from the sources; otherwise use
  clearly illustrative numbers and say "Illustrative figures" in the caption. Set x_label, y_label
  with units.
- function_plot: expression = y in terms of x using + - * / ^ ( ) and sin cos tan exp log sqrt
  abs, e.g. "x^2 - 4x + 3"; up to 3 curves separated by ";". x_min < x_max. series[k].name can
  name each curve.
- equation_steps: a derivation or worked calculation. equations = 2-8 steps; latex = one line of
  standard LaTeX (no $ signs); note = a few words saying what that step does.
- labelled_photo: a real object, organism, structure, place or artefact. image_query = a short
  English search phrase for an openly licensed photo or drawing on Wikimedia Commons (for example
  "human heart anatomy diagram", "Taj Mahal", "Venus flytrap"); parts = 2-6 parts to point out
  (name, description). title = what the picture must show.
- illustration: a situation or scene that has no real photo (a market at work, a courtroom). image_query
  = an English description of the scene, with no text in it.
- circuit: a simple series circuit. items in order around the loop: label = component (battery,
  resistor, lamp, switch, capacitor, inductor, diode, led, ammeter, voltmeter), detail = its value
  label such as "R1 = 10 Ω".
- molecule: smiles = a correct SMILES string for the compound; title = its name.
caption: one sentence saying what the figure shows, written like a textbook caption, without a
"Figure n" number. alt_text: one sentence describing the picture for a reader who cannot see it.
Labels and captions are in the lesson language; image_query is always in English. The figure
must agree exactly with the section's explanation.
"""


@dataclass
class FigureResult:
    kind: str
    caption: str
    alt_text: str
    svg: str
    png: str
    width: int  # PNG pixels
    height: int
    credit: str = ""
    source_url: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------------------
# Clean-up
# ---------------------------------------------------------------------------


def _text(value: Any, limit: int = 300) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _cell(value: Any) -> str:
    """Table cell text. Leading spaces are kept (up to 8): they indent, as in journal entries."""
    raw = str(value or "")
    stripped = raw.lstrip(" \t")
    indent = min(len(raw) - len(stripped), 8)
    return " " * indent + _text(stripped, 200)


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def clean_figure(raw: Any) -> dict | None:
    """A drawable spec, or None if the figure is empty or does not fit its kind."""
    if not isinstance(raw, dict) or raw.get("kind") not in FIGURE_KINDS:
        return None
    spec = {
        "kind": raw["kind"],
        "title": _text(raw.get("title"), 160),
        "caption": _text(raw.get("caption"), 400),
        "alt_text": _text(raw.get("alt_text"), 400),
        "items": [
            {k: _text(item.get(k), 220 if k == "detail" else 90) for k in ("label", "detail", "parent", "group")}
            for item in (raw.get("items") or [])[:12] if isinstance(item, dict) and _text(item.get("label"))
        ],
        "links": [
            {k: _text(link.get(k), 90) for k in ("source", "target", "label")}
            for link in (raw.get("links") or [])[:12] if isinstance(link, dict)
        ],
        "columns": [_text(c, 80) for c in (raw.get("columns") or [])[:6]],
        "rows": [[_cell(c) for c in row[:6]] for row in (raw.get("rows") or [])[:12] if isinstance(row, list)],
        "categories": [_text(c, 60) for c in (raw.get("categories") or [])[:16]],
        "series": [],
        "x_label": _text(raw.get("x_label"), 60),
        "y_label": _text(raw.get("y_label"), 60),
        "expression": _text(raw.get("expression"), 200),
        "x_min": _number(raw.get("x_min")) or 0.0,
        "x_max": _number(raw.get("x_max")) or 0.0,
        "equations": [
            {"latex": str(e.get("latex") or "").strip()[:400], "note": _text(e.get("note"), 160)}
            for e in (raw.get("equations") or [])[:10] if isinstance(e, dict) and str(e.get("latex") or "").strip()
        ],
        "image_query": _text(raw.get("image_query"), 160),
        "parts": [
            {"name": _text(p.get("name"), 60), "description": _text(p.get("description"), 160)}
            for p in (raw.get("parts") or [])[:8] if isinstance(p, dict) and _text(p.get("name"))
        ],
        "smiles": _text(raw.get("smiles"), 300).replace(" ", ""),
    }
    for series in (raw.get("series") or [])[:6]:
        if not isinstance(series, dict):
            continue
        values = [_number(v) for v in series.get("values") or []]
        if values and all(v is not None for v in values):
            spec["series"].append({"name": _text(series.get("name"), 60), "values": values[:16]})
    spec["alt_text"] = spec["alt_text"] or spec["caption"] or spec["title"]
    return spec if _drawable(spec) else None


def _drawable(spec: dict) -> bool:
    kind, items = spec["kind"], spec["items"]
    if kind == "process":
        return 2 <= len(items) <= 8
    if kind == "cycle":
        return 3 <= len(items) <= 8
    if kind == "hierarchy":
        return 3 <= len(items) <= 12
    if kind == "concept_map":
        return 3 <= len(items) <= 8
    if kind == "timeline":
        return 2 <= len(items) <= 10
    if kind == "venn":
        return 2 <= len(spec["columns"]) <= 3 and len(items) >= 2
    if kind in {"comparison", "table"}:
        return 2 <= len(spec["columns"]) and len(spec["rows"]) >= 1
    if kind in {"bar_chart", "line_chart"}:
        return len(spec["categories"]) >= 2 and bool(spec["series"])
    if kind == "pie_chart":
        return len(spec["categories"]) >= 2 and bool(spec["series"]) and sum(spec["series"][0]["values"]) > 0
    if kind == "function_plot":
        from app.visuals.charts import ExpressionError, compile_expression

        try:
            for expression in spec["expression"].split(";"):
                if expression.strip():
                    compile_expression(expression)
        except ExpressionError:
            return False
        return bool(spec["expression"].strip())
    if kind == "equation_steps":
        return bool(spec["equations"])
    if kind in {"labelled_photo", "illustration"}:
        return bool(spec["image_query"])
    if kind == "circuit":
        return bool(items)
    if kind == "molecule":
        return bool(spec["smiles"])
    return False


def figure_from_diagram(diagram: Any) -> dict | None:
    """The section's simple diagram (process, cycle, ...) as a figure spec: the fallback."""
    if not isinstance(diagram, dict):
        return None
    kind = diagram.get("type")
    nodes = [n for n in diagram.get("nodes") or [] if isinstance(n, dict) and n.get("label")]
    raw: dict = {"kind": kind, "title": diagram.get("title", ""), "caption": diagram.get("title", ""),
                 "alt_text": diagram.get("title", "")}
    if kind in {"process", "cycle", "timeline"}:
        raw["items"] = [{"label": n["label"], "detail": n.get("detail", ""), "parent": "", "group": ""} for n in nodes]
        if kind == "cycle" and len(nodes) < 3:
            raw["kind"] = "process"
    elif kind == "hierarchy" or kind == "concept_map":
        top, *rest = nodes or [{}]
        raw["items"] = [{"label": top.get("label", ""), "detail": top.get("detail", ""), "parent": "", "group": ""}]
        raw["items"] += [{"label": n["label"], "detail": n.get("detail", ""), "parent": top.get("label", ""),
                          "group": ""} for n in rest]
    elif kind == "comparison":
        raw["kind"] = "table"
        raw["columns"] = ["", ""]
        raw["rows"] = [[n["label"], n.get("detail", "")] for n in nodes]
    else:
        return None
    return clean_figure(raw)


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


class FigureFailed(RuntimeError):
    pass


def render_figure(spec: dict, out_dir: Path, name: str, *, topic: str = "") -> FigureResult:
    """Draw one cleaned spec as `<name>.svg` and `<name>.png` in out_dir."""
    from app.visuals import images
    from app.visuals.charts import CHARTS
    from app.visuals.layouts import LAYOUTS
    from app.visuals.specialist import SPECIALIST

    out_dir.mkdir(parents=True, exist_ok=True)
    work = out_dir / f"{name}-work"
    work.mkdir(exist_ok=True)
    kind = spec["kind"]
    credit = source = ""
    try:
        if kind == "labelled_photo":
            picture = images.find_photo(spec["image_query"], topic=topic, need=spec["title"] or spec["image_query"],
                                        work=work)
            spec = {**spec, "_image_path": str(picture.path)}
            points = images.locate_parts(picture.path, [p["name"] for p in spec["parts"]])
            spec["parts"] = [{**p, "_point": points[i] if i < len(points) else None} for i, p in enumerate(spec["parts"])]
            credit, source = picture.credit, picture.source_url
            scene = LAYOUTS[kind](spec, work)
        elif kind == "illustration":
            picture = images.make_illustration(spec["image_query"], topic=topic, work=work)
            spec = {**spec, "_image_path": str(picture.path)}
            scene = LAYOUTS[kind](spec, work)
        elif kind in CHARTS:
            scene = CHARTS[kind](spec, work)
        elif kind in SPECIALIST:
            scene = SPECIALIST[kind](spec, work)
        else:
            scene = LAYOUTS[kind](spec, work)
        svg, png = out_dir / f"{name}.svg", out_dir / f"{name}.png"
        scene.save(svg, png)
    except Exception as exc:
        raise FigureFailed(f"{kind}: {exc}") from exc
    finally:
        # Working files (equation pictures, the downloaded photo) are already inside the figure.
        shutil.rmtree(work, ignore_errors=True)
    from PIL import Image

    with Image.open(png) as picture_file:
        width, height = picture_file.size
    return FigureResult(kind=kind, caption=spec["caption"], alt_text=spec["alt_text"], svg=str(svg),
                        png=str(png), width=width, height=height, credit=credit, source_url=source)


def render_lesson_figures(result: dict, out_dir: Path) -> list[FigureResult | None]:
    """One figure per lecture section (None where nothing could be drawn), in section order.

    Photos and illustrations are capped per lesson (FIGURE_MAX_PHOTOS / _ILLUSTRATIONS); beyond
    the cap, or when one cannot be made, the section uses its plain diagram instead.
    """
    sections = [s for s in result.get("lecture_sections") or [] if isinstance(s, dict)]
    if not settings.figures_enabled or not sections:
        return [None] * len(sections)
    topic = str(result.get("title") or "")
    plans: list[tuple[dict | None, dict | None]] = []
    photos = illustrations = 0
    for section in sections:
        content = section.get("content") if isinstance(section.get("content"), dict) else {}
        spec = clean_figure(content.get("figure"))
        if spec and spec["kind"] == "labelled_photo":
            photos += 1
            if photos > settings.figure_max_photos:
                spec = None
        if spec and spec["kind"] == "illustration":
            illustrations += 1
            if illustrations > settings.figure_max_illustrations:
                spec = None
        plans.append((spec, figure_from_diagram(content.get("diagram"))))

    def draw(index: int) -> FigureResult | None:
        spec, fallback = plans[index]
        for candidate in (spec, fallback):
            if candidate is None:
                continue
            try:
                return render_figure(candidate, out_dir, f"figure-{index + 1}", topic=topic)
            except Exception as exc:  # noqa: BLE001
                logger.info("Figure %s fell back (%s)", index + 1, exc)
        return None

    workers = min(4, len(sections))
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="figure") as pool:
        futures = [pool.submit(copy_context().run, draw, i) for i in range(len(sections))]
        return [future.result() for future in futures]
