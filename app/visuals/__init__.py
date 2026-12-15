"""The visual engine: diagrams, charts, equations and pictures for lessons.

Every figure is described by a small JSON spec that the lesson writer chooses (see `figures`),
then drawn by code so labels, numbers and formulas are always exact. Each figure is written as
an SVG (sharp in PDFs and the browser) and a high-resolution PNG (Word and PowerPoint).

The same figure is meant to be reused across the teacher's guide, the slides and the video, so a
lesson's "Figure 3" looks the same everywhere.
"""

from app.visuals.figures import (
    FIGURE_GUIDE,
    FIGURE_KINDS,
    FIGURE_SCHEMA,
    FigureResult,
    clean_figure,
    figure_from_diagram,
    render_figure,
    render_lesson_figures,
)

__all__ = [
    "FIGURE_GUIDE",
    "FIGURE_KINDS",
    "FIGURE_SCHEMA",
    "FigureResult",
    "clean_figure",
    "figure_from_diagram",
    "render_figure",
    "render_lesson_figures",
]
