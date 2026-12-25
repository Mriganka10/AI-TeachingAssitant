"""A small drawing scene that can be written as SVG or as a PNG.

Layouts place shapes and text in design units (a figure is about 1000 units wide). The same
scene is then written twice:

* `to_svg` gives a crisp vector file for PDFs and the browser. Text stays real text, so the
  browser shapes any script (Bengali, Hindi, Arabic...) itself.
* `to_png` draws with Pillow at 4x and scales down to 2x for smooth edges. Text goes through the
  app's own font loader (`languages.pil_font`), which shapes Indian scripts correctly on Windows
  too.

Text is wrapped and measured once, with the PNG fonts, so both files break lines in the same
places.
"""

from __future__ import annotations

import base64
import itertools
import math
from dataclasses import dataclass, field
from html import escape
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from app.core import languages
from app.visuals.theme import PAPER

DRAW_SCALE = 4  # PNG drawing resolution, relative to design units
OUT_SCALE = 2  # PNG file resolution, relative to design units


@dataclass
class TextBlock:
    lines: list[str]
    size: float
    bold: bool
    line_height: float

    @property
    def height(self) -> float:
        return len(self.lines) * self.line_height


def _font(size: float, bold: bool):
    return languages.pil_font(max(1, round(size)), bold=bold)


def text_width(text: str, size: float, bold: bool = False) -> float:
    if not text:
        return 0.0
    # Measure at a larger size for precision, then scale back.
    font = _font(size * DRAW_SCALE, bold)
    return font.getlength(text) / DRAW_SCALE


def wrap(text: str, width: float, size: float, bold: bool = False, max_lines: int | None = None) -> list[str]:
    """Break text into lines no wider than `width`. Words that do not fit are split."""
    text = " ".join(str(text or "").split())
    if not text:
        return []
    words = text.split(" ") if " " in text or not _spaceless(text) else list(text)
    joiner = " " if " " in text or not _spaceless(text) else ""
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current}{joiner}{word}" if current else word
        if text_width(candidate, size, bold) <= width:
            current = candidate
            continue
        if current:
            lines.append(current)
        # A single word wider than the line: break after a hyphen if possible, else by characters.
        while text_width(word, size, bold) > width and len(word) > 1:
            cut = len(word)
            while cut > 1 and text_width(word[:cut], size, bold) > width:
                cut -= 1
            hyphen = word.rfind("-", 0, cut)
            if hyphen > 0:
                cut = hyphen + 1
            lines.append(word[:cut])
            word = word[cut:]
        current = word
    if current:
        lines.append(current)
    if max_lines and len(lines) > max_lines:
        kept = lines[:max_lines]
        last = kept[-1]
        while last and text_width(last + "…", size, bold) > width:
            last = last[:-1]
        kept[-1] = last.rstrip() + "…"
        return kept
    return lines


def _spaceless(text: str) -> bool:
    return languages.detect_script(text) in languages.SPACELESS_SCRIPTS


def fit(
    text: str,
    width: float,
    height: float,
    *,
    size: float,
    min_size: float = 11,
    bold: bool = False,
    line_spacing: float = 1.25,
) -> TextBlock:
    """The largest size (down to `min_size`) at which the text fits the box."""
    current = size
    # A word that cannot fit on one line shrinks the text first (down to min_size).
    words = [w for part in str(text or "").split() for w in part.split("-") if w]
    while current > min_size and words and max(text_width(w, current, bold) for w in words) > width:
        current -= 1
    while True:
        line_height = current * line_spacing
        max_lines = max(1, int(height // line_height))
        lines = wrap(text, width, current, bold)
        if len(lines) <= max_lines or current <= min_size:
            if len(lines) > max_lines:
                lines = wrap(text, width, current, bold, max_lines=max_lines)
            return TextBlock(lines, current, bold, line_height)
        current = max(min_size, current - 1)


@dataclass
class Scene:
    width: float
    height: float
    background: str = PAPER
    ops: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    alt: str = ""

    # --- shapes ---------------------------------------------------------------------------
    def rect(self, x, y, w, h, *, fill="none", stroke="none", width=1.5, radius=0, opacity=1.0, dash=None):
        self.ops.append(("rect", {"x": x, "y": y, "w": w, "h": h, "fill": fill, "stroke": stroke, "width": width,
                                      "radius": radius, "opacity": opacity, "dash": dash}))

    def circle(self, cx, cy, r, *, fill="none", stroke="none", width=1.5, opacity=1.0):
        self.ops.append(("circle", {"cx": cx, "cy": cy, "r": r, "fill": fill, "stroke": stroke, "width": width,
                                        "opacity": opacity}))

    def polygon(self, points, *, fill="none", stroke="none", width=1.5, opacity=1.0):
        self.ops.append(("polygon", {"points": [tuple(p) for p in points], "fill": fill, "stroke": stroke,
                                         "width": width, "opacity": opacity}))

    def line(self, points, *, stroke, width=1.5, dash=None, arrow=False, arrow_start=False, head=11):
        points = [tuple(p) for p in points]
        if len(points) < 2:
            return
        self.ops.append(("line", {"points": points, "stroke": stroke, "width": width, "dash": dash}))
        if arrow:
            self.arrowhead(points[-2], points[-1], stroke, head)
        if arrow_start:
            self.arrowhead(points[1], points[0], stroke, head)

    def arrowhead(self, start, end, color, size=11):
        angle = math.atan2(end[1] - start[1], end[0] - start[0])
        spread = math.radians(24)
        left = (end[0] - size * math.cos(angle - spread), end[1] - size * math.sin(angle - spread))
        right = (end[0] - size * math.cos(angle + spread), end[1] - size * math.sin(angle + spread))
        self.polygon([end, left, right], fill=color)

    def wedge(self, cx, cy, r, start_deg, end_deg, *, fill, stroke=PAPER, width=2):
        steps = max(4, int(abs(end_deg - start_deg) / 3))
        points = [(cx, cy)]
        for i in range(steps + 1):
            a = math.radians(start_deg + (end_deg - start_deg) * i / steps)
            points.append((cx + r * math.cos(a), cy + r * math.sin(a)))
        self.polygon(points, fill=fill, stroke=stroke, width=width)

    # --- text and pictures --------------------------------------------------------------------
    def text(self, x, y, block: TextBlock | str, *, width=None, size=16, bold=False, color="#000",
             align="left", valign="top", height=None, italic=False):
        """Draw text with its top-left (or centre, for align='center') at x, y.

        `block` is a TextBlock from `fit`, or plain text wrapped to `width`.
        """
        if isinstance(block, str):
            lines = wrap(block, width, size, bold) if width else [block]
            block = TextBlock(lines, size, bold, size * 1.25)
        top = y
        if height is not None and valign == "middle":
            top = y + (height - block.height) / 2
        elif height is not None and valign == "bottom":
            top = y + height - block.height
        self.ops.append(("text", {"x": x, "y": top, "block": block, "color": color, "align": align, "width": width,
                                      "italic": italic}))
        return block

    def image(self, x, y, w, h, path: str | Path, *, mode="contain", radius=0, svg_path=None):
        """A picture. `svg_path`, when given, is used in the SVG instead (sharp equations)."""
        self.ops.append(("image", {"x": x, "y": y, "w": w, "h": h, "path": str(path), "mode": mode, "radius": radius,
                                       "svg_path": str(svg_path) if svg_path else None}))

    # --- output ---------------------------------------------------------------------------------
    def to_svg(self) -> str:
        parts = [
            (f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
            f'viewBox="0 0 {self.width:.0f} {self.height:.0f}" width="{self.width:.0f}" '
            f'height="{self.height:.0f}" role="img" aria-label="{escape(self.alt, quote=True)}">'),
            f'<rect width="100%" height="100%" fill="{self.background}"/>',
        ]
        family = _svg_family()
        for kind, op in self.ops:
            parts.append(_SVG[kind](op, family))
        parts.append("</svg>")
        return "\n".join(part for part in parts if part)

    def to_png(self) -> Image.Image:
        s = DRAW_SCALE
        canvas = Image.new("RGBA", (round(self.width * s), round(self.height * s)), self.background)
        for kind, op in self.ops:
            _PNG[kind](canvas, op, s)
        out = canvas.convert("RGB").resize(
            (round(self.width * OUT_SCALE), round(self.height * OUT_SCALE)), Image.Resampling.LANCZOS
        )
        return out

    def save(self, svg_path: Path, png_path: Path) -> None:
        svg_path.write_text(self.to_svg(), encoding="utf-8")
        self.to_png().save(png_path, format="PNG")


# ---------------------------------------------------------------------------
# SVG writers
# ---------------------------------------------------------------------------


def _svg_family() -> str:
    script = languages.current_script()
    names = []
    if script and script != "latin":
        names.append(languages.pango_family(script))
        office = languages.office_font(script)
        if office:
            names.append(office)
    names += ["Noto Sans", "Segoe UI", "Arial", "sans-serif"]
    return ", ".join(dict.fromkeys(f"'{n}'" if " " in n and n != "sans-serif" else n for n in names))


def _paint(value: str) -> str:
    return value if value and value != "none" else "none"


def _svg_rect(op, _family) -> str:
    dash = f' stroke-dasharray="{op["dash"][0]} {op["dash"][1]}"' if op["dash"] else ""
    return (
        f'<rect x="{op["x"]:.1f}" y="{op["y"]:.1f}" width="{op["w"]:.1f}" height="{op["h"]:.1f}" '
        f'rx="{op["radius"]:.1f}" fill="{_paint(op["fill"])}" stroke="{_paint(op["stroke"])}" '
        f'stroke-width="{op["width"]}" opacity="{op["opacity"]}"{dash}/>'
    )


def _svg_circle(op, _family) -> str:
    return (
        f'<circle cx="{op["cx"]:.1f}" cy="{op["cy"]:.1f}" r="{op["r"]:.1f}" fill="{_paint(op["fill"])}" '
        f'stroke="{_paint(op["stroke"])}" stroke-width="{op["width"]}" fill-opacity="{op["opacity"]}"/>'
    )


def _svg_polygon(op, _family) -> str:
    points = " ".join(f"{x:.1f},{y:.1f}" for x, y in op["points"])
    return (
        f'<polygon points="{points}" fill="{_paint(op["fill"])}" stroke="{_paint(op["stroke"])}" '
        f'stroke-width="{op["width"]}" fill-opacity="{op["opacity"]}" stroke-linejoin="round"/>'
    )


def _svg_line(op, _family) -> str:
    points = " ".join(f"{x:.1f},{y:.1f}" for x, y in op["points"])
    dash = f' stroke-dasharray="{op["dash"][0]} {op["dash"][1]}"' if op["dash"] else ""
    return (
        f'<polyline points="{points}" fill="none" stroke="{op["stroke"]}" stroke-width="{op["width"]}" '
        f'stroke-linecap="round" stroke-linejoin="round"{dash}/>'
    )


def _svg_text(op, family) -> str:
    block: TextBlock = op["block"]
    anchor = {"left": "start", "center": "middle", "right": "end"}[op["align"]]
    weight = ' font-weight="700"' if block.bold else ""
    style = ' font-style="italic"' if op["italic"] else ""
    out = []
    for index, line in enumerate(block.lines):
        # Baseline sits about 0.8 of the size below the top of the line box.
        y = op["y"] + index * block.line_height + (block.line_height - block.size) / 2 + block.size * 0.82
        out.append(
            f'<text x="{op["x"]:.1f}" y="{y:.1f}" font-family="{escape(family, quote=True)}" '
            f'font-size="{block.size:.1f}" fill="{op["color"]}" text-anchor="{anchor}"{weight}{style}>'
            f"{escape(line)}</text>"
        )
    return "\n".join(out)


def _svg_image(op, _family) -> str:
    path = Path(op.get("svg_path") or op["path"])
    if not path.exists():
        return ""
    mime = "image/svg+xml" if path.suffix.lower() == ".svg" else "image/png"
    if mime == "image/png":
        with Image.open(path) as picture:
            buffer = BytesIO()
            picture.convert("RGBA").save(buffer, format="PNG")
            data = buffer.getvalue()
    else:
        data = path.read_bytes()
    encoded = base64.b64encode(data).decode("ascii")
    aspect = "xMidYMid slice" if op["mode"] == "cover" else "xMidYMid meet"
    return (
        f'<image x="{op["x"]:.1f}" y="{op["y"]:.1f}" width="{op["w"]:.1f}" height="{op["h"]:.1f}" '
        f'preserveAspectRatio="{aspect}" href="data:{mime};base64,{encoded}"/>'
    )


_SVG = {
    "rect": _svg_rect,
    "circle": _svg_circle,
    "polygon": _svg_polygon,
    "line": _svg_line,
    "text": _svg_text,
    "image": _svg_image,
}


# ---------------------------------------------------------------------------
# PNG writers (Pillow at DRAW_SCALE)
# ---------------------------------------------------------------------------


def _rgba(value: str, opacity: float = 1.0):
    if not value or value == "none":
        return None
    value = value.lstrip("#")
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    r, g, b = (int(value[i : i + 2], 16) for i in (0, 2, 4))
    return (r, g, b, round(255 * opacity))


def _layer(canvas: Image.Image, opacity: float):
    """Draw translucent shapes on their own layer so overlaps blend like the SVG."""
    if opacity >= 1:
        return canvas, ImageDraw.Draw(canvas), None
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    return layer, ImageDraw.Draw(layer), layer


def _merge(canvas, layer):
    if layer is not None:
        canvas.alpha_composite(layer)


def _png_rect(canvas, op, s):
    _target, draw, layer = _layer(canvas, op["opacity"])
    box = [op["x"] * s, op["y"] * s, (op["x"] + op["w"]) * s, (op["y"] + op["h"]) * s]
    fill = _rgba(op["fill"], op["opacity"] if layer is None else 1)
    outline = _rgba(op["stroke"])
    width = max(1, round(op["width"] * s)) if outline else 0
    if op["dash"] and outline:
        if fill:
            draw.rounded_rectangle(box, radius=op["radius"] * s, fill=fill)
        x0, y0, x1, y1 = box
        _dashed(draw, [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)], outline, width,
                [d * s for d in op["dash"]])
    else:
        draw.rounded_rectangle(box, radius=op["radius"] * s, fill=fill, outline=outline, width=width)
    if layer is not None:
        alpha = layer.getchannel("A").point(lambda v: round(v * op["opacity"]))
        layer.putalpha(alpha)
    _merge(canvas, layer)


def _png_circle(canvas, op, s):
    r = op["r"] * s
    box = [op["cx"] * s - r, op["cy"] * s - r, op["cx"] * s + r, op["cy"] * s + r]
    fill = _rgba(op["fill"], op["opacity"])
    if fill:
        layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        ImageDraw.Draw(layer).ellipse(box, fill=fill)
        canvas.alpha_composite(layer)
    outline = _rgba(op["stroke"])
    if outline:
        ImageDraw.Draw(canvas).ellipse(box, outline=outline, width=max(1, round(op["width"] * s)))


def _png_polygon(canvas, op, s):
    points = [(x * s, y * s) for x, y in op["points"]]
    fill = _rgba(op["fill"], op["opacity"])
    if fill:
        if op["opacity"] < 1:
            layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
            ImageDraw.Draw(layer).polygon(points, fill=fill)
            canvas.alpha_composite(layer)
        else:
            ImageDraw.Draw(canvas).polygon(points, fill=fill)
    outline = _rgba(op["stroke"])
    if outline:
        ImageDraw.Draw(canvas).line(points + [points[0]], fill=outline,
                                    width=max(1, round(op["width"] * s)), joint="curve")


def _png_line(canvas, op, s):
    draw = ImageDraw.Draw(canvas)
    points = [(x * s, y * s) for x, y in op["points"]]
    color = _rgba(op["stroke"])
    width = max(1, round(op["width"] * s))
    if op["dash"]:
        _dashed(draw, points, color, width, [d * s for d in op["dash"]])
        return
    draw.line(points, fill=color, width=width, joint="curve")
    # Round caps.
    radius = width / 2
    for x, y in (points[0], points[-1]):
        draw.ellipse([x - radius, y - radius, x + radius, y + radius], fill=color)


def _dashed(draw, points, color, width, pattern):
    on, off = pattern
    for (x0, y0), (x1, y1) in itertools.pairwise(points):
        length = math.hypot(x1 - x0, y1 - y0)
        if not length:
            continue
        dx, dy = (x1 - x0) / length, (y1 - y0) / length
        position = 0.0
        while position < length:
            end = min(position + on, length)
            draw.line([(x0 + dx * position, y0 + dy * position), (x0 + dx * end, y0 + dy * end)],
                      fill=color, width=width)
            position = end + off


def _png_text(canvas, op, s):
    draw = ImageDraw.Draw(canvas)
    block: TextBlock = op["block"]
    font = _font(block.size * s, block.bold)
    color = _rgba(op["color"])
    for index, line in enumerate(block.lines):
        top = (op["y"] + index * block.line_height + (block.line_height - block.size) / 2) * s
        width = font.getlength(line)
        if op["align"] == "center":
            x = op["x"] * s - width / 2
        elif op["align"] == "right":
            x = op["x"] * s - width
        else:
            x = op["x"] * s
        # Pillow places text by its ascender; nudge so the visual top matches the SVG.
        draw.text((x, top - block.size * s * 0.08), line, font=font, fill=color)


def _png_image(canvas, op, s):
    path = Path(op["path"])
    if not path.exists() or path.suffix.lower() == ".svg":
        return
    with Image.open(path) as source:
        picture = source.convert("RGBA")
    box_w, box_h = round(op["w"] * s), round(op["h"] * s)
    if op["mode"] == "cover":
        scale = max(box_w / picture.width, box_h / picture.height)
    else:
        scale = min(box_w / picture.width, box_h / picture.height)
    size = (max(1, round(picture.width * scale)), max(1, round(picture.height * scale)))
    picture = picture.resize(size, Image.Resampling.LANCZOS)
    if op["mode"] == "cover":
        left = (picture.width - box_w) // 2
        top = (picture.height - box_h) // 2
        picture = picture.crop((left, top, left + box_w, top + box_h))
    x = round(op["x"] * s + (box_w - picture.width) / 2)
    y = round(op["y"] * s + (box_h - picture.height) / 2)
    if op["radius"]:
        mask = Image.new("L", picture.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, *picture.size], radius=op["radius"] * s, fill=255)
        picture.putalpha(Image.composite(picture.getchannel("A"), mask, mask))
    canvas.alpha_composite(picture, (x, y))


_PNG = {
    "rect": _png_rect,
    "circle": _png_circle,
    "polygon": _png_polygon,
    "line": _png_line,
    "text": _png_text,
    "image": _png_image,
}
