"""House style for figures: restrained, like a well-made textbook, not a slide template.

A few calm colours used consistently, thin lines, generous space and dark readable text. Each
colour has a pale tint for fills and a deep shade for borders and emphasis.
"""

from __future__ import annotations

from dataclasses import dataclass

INK = "#1F2A37"  # main text
MUTED = "#5B6573"  # secondary text, axis labels
LINE = "#B8C2CC"  # connectors, grid
GRID = "#E4E8EC"
PAPER = "#FFFFFF"


@dataclass(frozen=True)
class Hue:
    name: str
    deep: str  # borders, emphasis, chart marks
    tint: str  # fills behind text
    mid: str  # chart fills that need more weight than a tint


HUES = (
    Hue("teal", "#1F6F6A", "#E6F2F0", "#4F9C95"),
    Hue("amber", "#9A6A12", "#FBF1DD", "#D7A23F"),
    Hue("blue", "#2C5A8C", "#E7EEF7", "#5D88B8"),
    Hue("coral", "#A9472F", "#FAE9E4", "#D47A62"),
    Hue("plum", "#6B4C7F", "#F0EAF4", "#9579A8"),
    Hue("olive", "#56702B", "#EEF3E2", "#86A055"),
)


def hue(index: int) -> Hue:
    return HUES[index % len(HUES)]


# Design sizes (the PNG is drawn at twice these, the SVG scales freely).
WIDTH = 1000
LABEL = 20  # node labels
DETAIL = 15  # node details
SMALL = 13  # axis ticks, notes
