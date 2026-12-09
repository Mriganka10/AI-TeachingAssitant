"""Turn LaTeX into MathML that is safe to put straight into the page.

Every modern browser draws MathML natively, so equations look like a textbook without loading a
maths library. The LaTeX comes from an AI reading a student's photo, so it is untrusted: the
converter's output is parsed again and rebuilt with only MathML elements, a few harmless
attributes, and escaped text. Anything else is dropped.
"""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from html import escape

logger = logging.getLogger(__name__)

MATHML_NS = "http://www.w3.org/1998/Math/MathML"
ALLOWED_TAGS = {
    "math", "mrow", "mi", "mn", "mo", "ms", "mtext", "mspace", "msup", "msub", "msubsup",
    "mfrac", "msqrt", "mroot", "mover", "munder", "munderover", "mtable", "mtr", "mtd",
    "mstyle", "mpadded", "mphantom", "menclose", "semantics", "annotation", "merror",
}
ALLOWED_ATTRIBUTES = {
    "display", "mathvariant", "stretchy", "fence", "separator", "accent", "accentunder",
    "columnalign", "rowalign", "columnspan", "rowspan", "linethickness", "notation", "width",
    "lspace", "rspace", "minsize", "maxsize", "movablelimits", "largeop", "symmetric",
    "displaystyle", "scriptlevel", "form", "columnlines", "rowlines", "frame",
}
MAX_LATEX = 2_000


def latex_to_mathml(latex: str, *, display: bool = True) -> str:
    """Return safe MathML for the LaTeX, or "" if it cannot be converted."""
    source = (latex or "").strip().strip("$").strip()
    if not source or len(source) > MAX_LATEX:
        return ""
    try:
        from latex2mathml.converter import convert

        raw = convert(source, display="block" if display else "inline")
    except Exception as exc:  # noqa: BLE001 - a bad formula just shows as text instead
        logger.debug("LaTeX could not be converted: %s", exc)
        return ""
    return sanitize_mathml(raw)


def sanitize_mathml(raw: str) -> str:
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return ""
    if _tag(root) != "math":
        return ""
    return _render(root)


def _tag(element: ET.Element) -> str:
    return element.tag.split("}", 1)[-1]


def _render(element: ET.Element) -> str:
    tag = _tag(element)
    if tag not in ALLOWED_TAGS:
        # Keep only the text of an unknown element, escaped.
        return escape("".join(element.itertext()))
    attributes = []
    if tag == "math":
        attributes.append(f'xmlns="{MATHML_NS}"')
    for key, value in element.attrib.items():
        key = key.split("}", 1)[-1]
        if key in ALLOWED_ATTRIBUTES and _safe_value(value):
            attributes.append(f'{key}="{escape(value, quote=True)}"')
    inner = escape(element.text or "")
    for child in element:
        inner += _render(child)
        inner += escape(child.tail or "")
    opening = " ".join([tag, *attributes])
    return f"<{opening}>{inner}</{tag}>"


def _safe_value(value: str) -> bool:
    lowered = value.lower()
    return len(value) < 60 and "javascript" not in lowered and "(" not in value
