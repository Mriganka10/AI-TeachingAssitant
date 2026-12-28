"""Equations: LaTeX drawn as pictures, and as native Word equations.

The lesson writer gives formulas in LaTeX. From one LaTeX string this module makes:

* a PNG and an SVG drawn by matplotlib's maths renderer (no TeX installation needed);
* MathML for the browser (`app.core.mathml`, sanitised);
* OMML, Word's own equation format, so equations in the guide stay editable (used from Phase 2).

matplotlib understands most school and university notation, but not every LaTeX command, so
the input is normalised first (\\dfrac becomes \\frac, \\text{} becomes \\mathrm{}, and
environments such as aligned are split into separate lines). If a line still cannot be drawn, it
is shown as plain text rather than failing the figure.
"""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()  # matplotlib's renderer is not thread-safe

_REPLACEMENTS = (
    (r"\\[dt]frac", r"\\frac"),
    (r"\\(?:text|textrm|operatorname|mbox)\s*\{", r"\\mathrm{"),
    (r"\\textbf\s*\{", r"\\mathbf{"),
    (r"\\(?:displaystyle|textstyle|scriptstyle|limits|nolimits|notag|nonumber)\b", ""),
    (r"\\boxed\s*\{", "{"),
    (r"\\(?:begin|end)\{(?:aligned|align\*?|equation\*?|gathered|split|cases|array)\}(?:\{[^}]*\})?", ""),
    (r"&", ""),
    (r"\\left\.", ""),
    (r"\\right\.", ""),
    (r"\\[,;:!]", " "),
    (r"\\quad|\\qquad", "  "),
    (r"\\tfrac", r"\\frac"),
    (r"\\le\b", r"\\leq"),
    (r"\\ge\b", r"\\geq"),
    (r"\\ne\b", r"\\neq"),
    (r"\\implies", r"\\Rightarrow"),
    (r"\\iff", r"\\Leftrightarrow"),
    (r"\\degree", r"^\\circ"),
    (r"\\%", r"\\%"),
)


# Characters the lesson writer sometimes types instead of LaTeX. The maths font has no glyph for
# most of them (yᵢ was drawn as y¤), so they become the LaTeX they stand for.
_SUBSCRIPTS = dict(zip("₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₒₓₕₖₗₘₙₚₛₜᵢⱼᵣᵤᵥ", "0123456789+-=()aeoxhklmnpstijruv", strict=True))
_SUPERSCRIPTS = dict(zip("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱᵀ", "0123456789+-=()niT", strict=True))
_SYMBOLS = {
    "−": "-", "–": "-", "×": r"\times ", "·": r"\cdot ", "⋅": r"\cdot ", "÷": r"\div ", "±": r"\pm ",
    "∓": r"\mp ", "≤": r"\leq ", "≥": r"\geq ", "≠": r"\neq ", "≈": r"\approx ", "≡": r"\equiv ",
    "∝": r"\propto ", "∞": r"\infty ", "∑": r"\sum ", "∏": r"\prod ", "∫": r"\int ", "∂": r"\partial ",
    "∇": r"\nabla ", "∈": r"\in ", "∉": r"\notin ", "→": r"\rightarrow ", "←": r"\leftarrow ",
    "⇒": r"\Rightarrow ", "⇔": r"\Leftrightarrow ", "↔": r"\leftrightarrow ", "°": r"^\circ ",
    "′": "'", "″": "''", "…": r"\ldots ", "∀": r"\forall ", "∃": r"\exists ", "∅": r"\emptyset ",
    "∪": r"\cup ", "∩": r"\cap ", "⊂": r"\subset ", "⊆": r"\subseteq ", "∧": r"\wedge ", "∨": r"\vee ",
    "¬": r"\neg ", "∠": r"\angle ", "⊥": r"\perp ", "∥": r"\parallel ", "∴": r"\therefore ",
    "Σ": r"\Sigma ", "Π": r"\Pi ", "Δ": r"\Delta ", "Ω": r"\Omega ", "Θ": r"\Theta ", "Λ": r"\Lambda ",
    "Φ": r"\Phi ", "Ψ": r"\Psi ", "Γ": r"\Gamma ", "α": r"\alpha ", "β": r"\beta ", "γ": r"\gamma ",
    "δ": r"\delta ", "ε": r"\epsilon ", "ζ": r"\zeta ", "η": r"\eta ", "θ": r"\theta ", "ι": r"\iota ",
    "κ": r"\kappa ", "λ": r"\lambda ", "μ": r"\mu ", "ν": r"\nu ", "ξ": r"\xi ", "π": r"\pi ",
    "ρ": r"\rho ", "σ": r"\sigma ", "τ": r"\tau ", "φ": r"\phi ", "χ": r"\chi ", "ψ": r"\psi ",
    "ω": r"\omega ",
}
_FUNCTIONS = {"sin", "cos", "tan", "cot", "sec", "csc", "log", "ln", "exp", "lim", "max", "min", "det",
              "arcsin", "arccos", "arctan", "sinh", "cosh", "tanh"}
_UPRIGHT_GROUP = re.compile(r"\\math(?:rm|bf|it|sf|tt|cal|bb)\s*\{[^{}]*\}")
# A word of three or more letters, with any words after it ("correct predictions"), that is not
# part of a command name such as \hat.
_WORDS = re.compile(r"(?<![\\A-Za-z])[A-Za-z]{3,}(?:(?:\s+|\\ )[A-Za-z]{2,}(?![A-Za-z]))*(?![A-Za-z])")


def _unicode_to_latex(text: str) -> str:
    def scripts(table: dict[str, str], mark: str):
        pattern = "[" + re.escape("".join(table)) + "]+"
        return lambda value: re.sub(pattern, lambda m: mark + "{" + "".join(table[c] for c in m.group()) + "}",
                                    value)

    import unicodedata

    # ŷ, x̄, ã: a letter with an accent mark becomes \\hat{y}, \\bar{x}, \\tilde{a}.
    accents = {"\u0302": "hat", "\u0304": "bar", "\u0305": "bar", "\u0303": "tilde", "\u0307": "dot",
               "\u0308": "ddot", "\u20d7": "vec"}
    text = unicodedata.normalize("NFD", text)
    text = re.sub("([A-Za-z])([" + "".join(accents) + "])",
                  lambda m: "\\" + accents[m.group(2)] + "{" + m.group(1) + "}", text)
    text = unicodedata.normalize("NFC", text)
    text = scripts(_SUBSCRIPTS, "_")(text)
    text = scripts(_SUPERSCRIPTS, "^")(text)
    text = re.sub(r"√\s*(\([^()]*\)|\{[^{}]*\}|[A-Za-z0-9.]+)",
                  lambda m: r"\sqrt{" + re.sub(r"^[({](.*)[)}]$", r"\1", m.group(1)) + "}", text)
    text = text.replace("√", r"\surd ")
    return "".join(_SYMBOLS.get(char, char) for char in text)


def _words_upright(text: str) -> str:
    """Words written into a formula keep their spaces and are set upright, as in a book.

    In maths mode "correct predictions" would be drawn as one run of italic letters,
    correctpredictions. Function names become their commands (sin -> \\sin)."""
    def word(match: re.Match) -> str:
        value = match.group()
        if value in _FUNCTIONS:
            return "\\" + value + " "
        parts = re.split(r"\s+|\\ ", value)
        return r"\mathrm{" + r"\ ".join(parts) + "}"

    pieces, last = [], 0
    for group in _UPRIGHT_GROUP.finditer(text):
        pieces += [_WORDS.sub(word, text[last:group.start()]), group.group()]
        last = group.end()
    pieces.append(_WORDS.sub(word, text[last:]))
    return "".join(pieces)


def clean_latex(latex: str) -> list[str]:
    """Normalised LaTeX, one entry per line (environments and \\\\ breaks become lines)."""
    text = _unicode_to_latex(str(latex or "").strip())
    text = re.sub(r"^\$+|\$+$", "", text).strip()
    text = re.sub(r"^\\\[|\\\]$", "", text).strip()
    # Words in \text{...} keep their spaces (maths mode would drop them).
    text = re.sub(
        r"\\(?:text|textrm|mbox)\s*\{([^{}]*)\}",
        lambda m: r"\mathrm{" + m.group(1).replace(" ", r"\ ") + "}",
        text,
    )
    for pattern, replacement in _REPLACEMENTS:
        text = re.sub(pattern, replacement, text)
    lines = [_words_upright(line.strip()) for line in re.split(r"\\\\|\n", text)]
    return [line for line in lines if line]


@dataclass
class EquationImage:
    png: Path
    svg: Path | None
    width: float  # design units
    height: float
    plain: bool  # True when the LaTeX could not be drawn and plain text was used


def render_latex(latex: str, png: Path, *, size: float = 24, color: str = "#1F2A37",
                 display: bool = False) -> EquationImage:
    """Draw one line of LaTeX. Returns the picture's size in design units.

    display=True sets fractions at full size, as in a displayed equation in a book."""
    import matplotlib

    matplotlib.use("Agg")
    from matplotlib import mathtext
    from matplotlib.font_manager import FontProperties

    line = " ".join(clean_latex(latex)) or str(latex or "")
    if display:
        line = re.sub(r"\\frac(?=\s*\{)", r"\\dfrac", line)
    svg = png.with_suffix(".svg")
    prop = FontProperties(size=size, math_fontfamily="stix")
    dpi = 72 * 4  # PNG at 4x design units
    plain = False
    with _LOCK:
        matplotlib.rcParams["mathtext.fontset"] = "stix"
        matplotlib.rcParams["savefig.transparent"] = True  # sits on any panel colour
        try:
            mathtext.math_to_image(f"${line}$", str(png), prop=prop, dpi=dpi, format="png", color=color)
            mathtext.math_to_image(f"${line}$", str(svg), prop=prop, dpi=72, format="svg", color=color)
        except Exception as exc:  # noqa: BLE001 - unknown commands fall back to text
            logger.info("Equation shown as text (%s): %s", exc.__class__.__name__, line[:120])
            plain = True
            text = re.sub(r"\\[a-zA-Z]+", " ", line).replace("{", "").replace("}", "")
            text = " ".join(text.split()) or str(latex)
            mathtext_text = text.replace("$", r"\$")
            matplotlib.rcParams["mathtext.fontset"] = "stix"
            from matplotlib import pyplot as plt

            figure = plt.figure(figsize=(0.01, 0.01))
            figure.text(0, 0, mathtext_text, fontproperties=prop, color=color)
            figure.savefig(str(png), dpi=dpi, bbox_inches="tight", pad_inches=0.02, transparent=True)
            figure.savefig(str(svg), dpi=72, bbox_inches="tight", pad_inches=0.02, transparent=True)
            plt.close(figure)
    from PIL import Image

    with Image.open(png) as picture:
        width, height = picture.size
    return EquationImage(png=png, svg=svg if svg.exists() else None, width=width / 4, height=height / 4,
                         plain=plain)


def latex_to_omml(latex: str) -> str:
    """Word's equation XML for the LaTeX, or "" if it cannot be converted.

    The result is an <m:oMath> element ready to insert into a Word paragraph.
    """
    from app.core.mathml import latex_to_mathml

    lines = clean_latex(latex)
    if not lines:
        return ""
    # The original LaTeX keeps matrices and aligned lines; the cleaned form is the fallback.
    raw = re.sub(r"^\$+|\$+$", "", str(latex or "").strip()).strip()
    mathml = latex_to_mathml(raw, display=False) or latex_to_mathml(" ".join(lines), display=False)
    if not mathml:
        return ""
    try:
        import mathml2omml

        omml = mathml2omml.convert(mathml)
    except Exception as exc:  # noqa: BLE001
        logger.info("Equation could not be converted for Word: %s", exc)
        return ""
    # mathml2omml leaves <m:groupChrPr> unclosed for accents such as \bar and \vec.
    omml = re.sub(r"(<m:groupChrPr>(?:(?!</m:groupChrPr>).)*?)</m:groupChr>", r"\1</m:groupChrPr>", omml)
    try:
        from lxml import etree

        root = etree.fromstring(f'<w xmlns:m="{OMML_NS}">{omml}</w>')
    except Exception:  # noqa: BLE001 - never put broken XML into a Word file
        logger.info("Equation XML for Word was not valid; the formula is shown as text instead")
        return ""
    _accents_to_acc(root)
    _complete_radicals(root)
    return "".join(etree.tostring(child, encoding="unicode") for child in root).replace(
        f' xmlns:m="{OMML_NS}"', ""
    )


# Accents that mathml2omml writes as a "group character"; Word draws them better as accents.
_ACCENTS = {"¯": "\u0305", "‾": "\u0305", "→": "\u20d7", "^": "\u0302", "ˆ": "\u0302",
            "~": "\u0303", "˜": "\u0303", "˙": "\u0307", "¨": "\u0308"}


def _complete_radicals(root) -> None:
    """Word expects <m:deg> in every radical; a square root has an empty, hidden degree."""
    m = "{" + OMML_NS + "}"
    for radical in root.iter(f"{m}rad"):
        if radical.find(f"{m}deg") is not None:
            continue
        props = radical.makeelement(f"{m}radPr", {})
        props.append(props.makeelement(f"{m}degHide", {f"{m}val": "1"}))
        radical.insert(0, props)
        radical.insert(1, radical.makeelement(f"{m}deg", {}))


def _accents_to_acc(root) -> None:
    m = "{" + OMML_NS + "}"
    for group in list(root.iter(f"{m}groupChr")):
        props = group.find(f"{m}groupChrPr")
        if props is None:
            continue
        chr_node, pos = props.find(f"{m}chr"), props.find(f"{m}pos")
        character = chr_node.get(f"{m}val") if chr_node is not None else None
        if character not in _ACCENTS or (pos is not None and pos.get(f"{m}val") != "top"):
            continue
        group.tag = f"{m}acc"
        props.tag = f"{m}accPr"
        for child in list(props):
            props.remove(child)
        accent = props.makeelement(f"{m}chr", {f"{m}val": _ACCENTS[character]})
        props.append(accent)


OMML_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
