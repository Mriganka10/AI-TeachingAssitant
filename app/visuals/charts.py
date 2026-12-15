"""Charts and function graphs drawn as scenes: bar, line, pie and y = f(x) plots.

Function plots evaluate the expression with a tiny parser that only knows numbers, x, + - * / ^,
brackets, pi, e and common maths functions. Nothing else is accepted, so an expression can
never run code.
"""

from __future__ import annotations

import ast
import math
from pathlib import Path

from app.visuals import theme
from app.visuals.scene import Scene, fit, text_width
from app.visuals.theme import GRID, INK, MUTED, PAPER, SMALL, WIDTH

MARGIN = 36


# ---------------------------------------------------------------------------
# Axis helpers
# ---------------------------------------------------------------------------


def nice_ticks(low: float, high: float, count: int = 5) -> list[float]:
    if not math.isfinite(low) or not math.isfinite(high):
        return [0, 1]
    if high == low:
        high = low + (abs(low) or 1)
    span = high - low
    raw = span / max(count, 1)
    power = 10 ** math.floor(math.log10(raw))
    step = min((s * power for s in (1, 2, 2.5, 5, 10) if s * power >= raw), default=10 * power)
    start = math.floor(low / step) * step
    ticks = []
    value = start
    while value <= high + step * 0.5 and len(ticks) < 20:
        ticks.append(round(value, 10))
        value += step
    return ticks


def fmt(value: float) -> str:
    if abs(value) >= 1e6 or (0 < abs(value) < 1e-3):
        return f"{value:.2g}"
    if float(value).is_integer():
        return f"{int(value):,}"
    return f"{value:,.2f}".rstrip("0").rstrip(".")


def _frame(scene: Scene, left, top, right, bottom, y_ticks, y_low, y_high, y_label):
    """Horizontal grid lines with y tick labels; returns a y-to-pixel function."""

    def to_y(v):
        return bottom - (v - y_low) / (y_high - y_low) * (bottom - top)

    for tick in y_ticks:
        y = to_y(tick)
        scene.line([(left, y), (right, y)], stroke=GRID, width=1)
        scene.text(left - 10, y - 8, fmt(tick), size=SMALL, color=MUTED, align="right")
    scene.line([(left, bottom), (right, bottom)], stroke=MUTED, width=1.5)
    if y_label:
        scene.text(left, top - 32, y_label, size=14, bold=True, color=MUTED)
    return to_y


def _legend(scene: Scene, names: list[str], top: float):
    x = WIDTH - MARGIN
    for i in reversed(range(len(names))):
        width = text_width(names[i], 14) + 28
        x -= width
        tone = theme.hue(i)
        scene.rect(x, top + 3, 14, 14, fill=tone.mid, radius=3)
        scene.text(x + 20, top, names[i], size=14, color=INK)
        x -= 12


# ---------------------------------------------------------------------------
# Bar and line charts
# ---------------------------------------------------------------------------


def _series(spec: dict):
    categories = spec["categories"]
    series = [s for s in spec["series"] if s["values"]][:6]
    for s in series:
        s["values"] = (s["values"] + [0] * len(categories))[: len(categories)]
    return categories, series


def bar_chart(spec: dict, _work: Path) -> Scene:
    categories, series = _series(spec)
    height = 560
    scene = Scene(WIDTH, height, alt=spec["alt_text"])
    values = [v for s in series for v in s["values"]]
    low, high = min(0, min(values)), max(0, max(values))
    ticks = nice_ticks(low, high)
    y_low, y_high = ticks[0], ticks[-1]
    left = MARGIN + 30 + max(text_width(fmt(t), SMALL) for t in ticks)
    top, right = MARGIN + (84 if len(series) > 1 else 50), WIDTH - MARGIN
    label_h = 46
    bottom = height - MARGIN - label_h - (24 if spec["x_label"] else 0)
    to_y = _frame(scene, left, top, right, bottom, ticks, y_low, y_high, spec["y_label"])
    if len(series) > 1:
        _legend(scene, [s["name"] for s in series], MARGIN)
    group_w = (right - left) / len(categories)
    bar_w = min(70, group_w * 0.7 / len(series))
    zero = to_y(0)
    for c, category in enumerate(categories):
        start = left + group_w * c + (group_w - bar_w * len(series)) / 2
        for k, s in enumerate(series):
            value = s["values"][c]
            y = to_y(value)
            tone = theme.hue(k)
            scene.rect(start + k * bar_w + 2, min(y, zero), bar_w - 4, abs(zero - y), fill=tone.mid, radius=3)
            if len(series) == 1 or len(categories) <= 4:
                scene.text(start + k * bar_w + bar_w / 2, (y - 20) if value >= 0 else (y + 4), fmt(value),
                           size=12, color=INK, align="center")
        block = fit(category, group_w - 6, label_h, size=14, min_size=11)
        scene.text(left + group_w * (c + 0.5), bottom + 8, block, color=INK, align="center")
    if spec["x_label"]:
        scene.text((left + right) / 2, height - MARGIN - 18, spec["x_label"], size=14, bold=True,
                   color=MUTED, align="center")
    return scene


def line_chart(spec: dict, _work: Path) -> Scene:
    categories, series = _series(spec)
    height = 540
    scene = Scene(WIDTH, height, alt=spec["alt_text"])
    values = [v for s in series for v in s["values"]]
    low, high = min(values), max(values)
    pad = (high - low) * 0.08 or 1
    ticks = nice_ticks(low - pad if low < 0 or low - pad > 0 else 0, high + pad)
    left = MARGIN + 30 + max(text_width(fmt(t), SMALL) for t in ticks)
    top, right = MARGIN + (84 if len(series) > 1 else 50), WIDTH - MARGIN - 20
    bottom = height - MARGIN - 40 - (24 if spec["x_label"] else 0)
    to_y = _frame(scene, left, top, right, bottom, ticks, ticks[0], ticks[-1], spec["y_label"])
    if len(series) > 1:
        _legend(scene, [s["name"] for s in series], MARGIN)
    step = (right - left) / max(len(categories) - 1, 1)
    every = max(1, math.ceil(len(categories) / 10))
    for c, category in enumerate(categories):
        if c % every == 0:
            scene.text(left + step * c, bottom + 10, category, size=13, color=INK, align="center")
    for k, s in enumerate(series):
        tone = theme.hue(k)
        points = [(left + step * c, to_y(v)) for c, v in enumerate(s["values"])]
        scene.line(points, stroke=tone.deep, width=3)
        for x, y in points:
            scene.circle(x, y, 5, fill=PAPER, stroke=tone.deep, width=2.5)
    if spec["x_label"]:
        scene.text((left + right) / 2, height - MARGIN - 18, spec["x_label"], size=14, bold=True,
                   color=MUTED, align="center")
    return scene


def pie_chart(spec: dict, _work: Path) -> Scene:
    categories, series = _series(spec)
    values = [max(0.0, v) for v in series[0]["values"]]
    total = sum(values) or 1
    height = 520
    scene = Scene(WIDTH, height, alt=spec["alt_text"])
    r = 200
    cx, cy = MARGIN + 40 + r, height / 2
    angle = -90.0
    for i, value in enumerate(values):
        sweep = 360 * value / total
        if sweep <= 0:
            continue
        scene.wedge(cx, cy, r, angle, angle + sweep, fill=theme.hue(i).mid)
        if sweep > 18:
            mid = math.radians(angle + sweep / 2)
            scene.text(cx + r * 0.62 * math.cos(mid), cy + r * 0.62 * math.sin(mid) - 10,
                       f"{100 * value / total:.0f}%", size=16, bold=True, color=PAPER, align="center")
        angle += sweep
    key_x = cx + r + 70
    rows = len(categories)
    y = cy - rows * 34 / 2
    for i, category in enumerate(categories):
        tone = theme.hue(i)
        scene.rect(key_x, y + 4, 18, 18, fill=tone.mid, radius=4)
        label = f"{category}  ({fmt(values[i])})"
        block = fit(label, WIDTH - MARGIN - key_x - 30, 34, size=16, min_size=12)
        scene.text(key_x + 30, y, block, color=INK)
        y += 34
    return scene


# ---------------------------------------------------------------------------
# Function plots
# ---------------------------------------------------------------------------

_FUNCTIONS = {
    "sin": math.sin, "cos": math.cos, "tan": math.tan, "asin": math.asin, "acos": math.acos,
    "atan": math.atan, "sinh": math.sinh, "cosh": math.cosh, "tanh": math.tanh, "exp": math.exp,
    "log": math.log, "ln": math.log, "log10": math.log10, "log2": math.log2, "sqrt": math.sqrt,
    "abs": abs, "floor": math.floor, "ceil": math.ceil,
}
_CONSTANTS = {"pi": math.pi, "e": math.e}
_BINARY = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b, ast.Mult: lambda a, b: a * b,
           ast.Div: lambda a, b: a / b, ast.Pow: lambda a, b: a ** b, ast.Mod: lambda a, b: a % b}


class ExpressionError(ValueError):
    pass


def compile_expression(text: str):
    """Parse 'x^2 - 3x + sin(x)' into a function of x. Raises ExpressionError if unsafe."""
    source = str(text or "").strip()
    source = source.split("=", 1)[1] if source.lower().startswith(("y=", "y =", "f(x)=", "f(x) =")) else source
    source = source.replace("^", "**").replace("×", "*").replace("·", "*").replace("−", "-")
    source = _implicit_multiplication(source)
    if len(source) > 200:
        raise ExpressionError("Expression too long")
    try:
        tree = ast.parse(source, mode="eval")
    except SyntaxError as exc:
        raise ExpressionError("Not a valid expression") from exc

    def check(node):
        if isinstance(node, ast.Expression):
            return check(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return
        if isinstance(node, ast.Name) and (node.id == "x" or node.id in _CONSTANTS):
            return
        if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
            check(node.left)
            check(node.right)
            return
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            check(node.operand)
            return
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCTIONS
                and len(node.args) == 1 and not node.keywords):
            check(node.args[0])
            return
        raise ExpressionError("Only numbers, x, + - * / ^ and maths functions are allowed")

    check(tree)

    def evaluate(node, x):
        if isinstance(node, ast.Expression):
            return evaluate(node.body, x)
        if isinstance(node, ast.Constant):
            return float(node.value)
        if isinstance(node, ast.Name):
            return x if node.id == "x" else _CONSTANTS[node.id]
        if isinstance(node, ast.BinOp):
            left, right = evaluate(node.left, x), evaluate(node.right, x)
            if isinstance(node.op, ast.Pow) and abs(right) > 50:
                raise OverflowError
            return _BINARY[type(node.op)](left, right)
        if isinstance(node, ast.UnaryOp):
            value = evaluate(node.operand, x)
            return -value if isinstance(node.op, ast.USub) else value
        return _FUNCTIONS[node.func.id](evaluate(node.args[0], x))

    def function(x: float) -> float | None:
        try:
            value = evaluate(tree, x)
        except (ArithmeticError, ValueError, TypeError):
            return None
        if isinstance(value, complex) or not math.isfinite(value):
            return None
        return float(value)

    return function


def _implicit_multiplication(source: str) -> str:
    """'3x' -> '3*x', '2(x+1)' -> '2*(x+1)', ')(' -> ')*(', 'x(' stays for functions only."""
    import re

    source = re.sub(r"\b(\d+(?:\.\d+)?)\s*([a-zA-Z(])", r"\1*\2", source)
    source = re.sub(r"\)\s*([a-zA-Z(\d])", r")*\1", source)
    source = re.sub(r"\bx\s*\(", "x*(", source)
    return source


def pretty_expression(text: str) -> str:
    out = str(text).replace("**", "^").replace("*", "·")
    for digit, sup in zip("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹"):
        out = out.replace(f"^{digit}", sup)
    return out


def function_plot(spec: dict, _work: Path) -> Scene:
    expressions = [e.strip() for e in spec["expression"].split(";") if e.strip()][:3]
    x_min, x_max = spec["x_min"], spec["x_max"]
    if not x_max > x_min:
        x_min, x_max = -10.0, 10.0
    functions = [(expr, compile_expression(expr)) for expr in expressions]
    samples = 480
    curves = []
    for expr, f in functions:
        points = []
        for i in range(samples + 1):
            x = x_min + (x_max - x_min) * i / samples
            points.append((x, f(x)))
        curves.append((expr, points))
    ys = sorted(y for _, pts in curves for _, y in pts if y is not None)
    if not ys:
        raise ExpressionError("The expression has no real values in this range")
    # Ignore the extreme 4% at each end so an asymptote does not flatten the curve.
    cut = int(len(ys) * 0.04)
    low, high = ys[cut], ys[-1 - cut]
    pad = (high - low) * 0.12 or 1
    y_low, y_high = low - pad, high + pad
    height = 600
    scene = Scene(WIDTH, height, alt=spec["alt_text"])
    left, right, top, bottom = MARGIN + 50, WIDTH - MARGIN - 10, MARGIN + 40, height - MARGIN - 40

    def to_px(x, y):
        return (left + (x - x_min) / (x_max - x_min) * (right - left),
                bottom - (y - y_low) / (y_high - y_low) * (bottom - top))

    x_ticks = [t for t in nice_ticks(x_min, x_max, 8) if x_min <= t <= x_max]
    y_ticks = [t for t in nice_ticks(y_low, y_high, 6) if y_low <= t <= y_high]
    for t in x_ticks:
        px, _ = to_px(t, 0)
        scene.line([(px, top), (px, bottom)], stroke=GRID, width=1)
        scene.text(px, bottom + 8, fmt(t), size=SMALL, color=MUTED, align="center")
    for t in y_ticks:
        _, py = to_px(0, t)
        scene.line([(left, py), (right, py)], stroke=GRID, width=1)
        scene.text(left - 8, py - 8, fmt(t), size=SMALL, color=MUTED, align="right")
    # Axes through zero when zero is in view, otherwise along the edges.
    axis_y = to_px(0, 0)[1] if y_low <= 0 <= y_high else bottom
    axis_x = to_px(0, 0)[0] if x_min <= 0 <= x_max else left
    scene.line([(left, axis_y), (right + 6, axis_y)], stroke=INK, width=1.8, arrow=True, head=10)
    scene.line([(axis_x, bottom), (axis_x, top - 6)], stroke=INK, width=1.8, arrow=True, head=10)
    scene.text(right + 4, axis_y + 6, spec["x_label"] or "x", size=15, italic=True, color=INK)
    scene.text(axis_x + 10, top - 22, spec["y_label"] or "y", size=15, italic=True, color=INK)
    for k, (expr, points) in enumerate(curves):
        tone = theme.hue(k)
        segment = []
        for x, y in points:
            if y is None or not (y_low - (y_high - y_low) <= y <= y_high + (y_high - y_low)):
                if len(segment) > 1:
                    scene.line(segment, stroke=tone.deep, width=3)
                segment = []
                continue
            px, py = to_px(x, min(max(y, y_low), y_high))
            if segment and abs(py - segment[-1][1]) > (bottom - top) * 0.8:
                scene.line(segment, stroke=tone.deep, width=3)
                segment = []
            segment.append((px, py))
        if len(segment) > 1:
            scene.line(segment, stroke=tone.deep, width=3)
        name = spec["series"][k]["name"] if k < len(spec["series"]) and spec["series"][k]["name"] else \
            f"y = {pretty_expression(expr)}"
        scene.rect(right - 260, top + 6 + k * 28, 18, 4, fill=tone.deep)
        scene.text(right - 234, top - 4 + k * 28, name, size=15, color=INK)
    return scene


CHARTS = {
    "bar_chart": bar_chart,
    "line_chart": line_chart,
    "pie_chart": pie_chart,
    "function_plot": function_plot,
}
