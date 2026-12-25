"""Diagram layouts: each turns a cleaned figure spec into a Scene.

Every layout sizes itself to its content (the figure is 1000 units wide, its height follows what
it holds), keeps text inside its boxes, and uses the house colours from `theme`. Captions and
figure numbers are added by the document, not drawn into the picture, as in a textbook.
"""

from __future__ import annotations

import math
from pathlib import Path

from app.visuals import theme
from app.visuals.scene import Scene, TextBlock, fit, text_width, wrap
from app.visuals.theme import DETAIL, INK, LABEL, LINE, MUTED, PAPER, WIDTH

MARGIN = 36


def _node_text(width: float, label: str, detail: str, *, label_lines=2, detail_lines=4,
               label_size=LABEL, detail_size=DETAIL) -> tuple[TextBlock, TextBlock | None, float]:
    """Wrapped label and detail for a box of this inner width, and their total height."""
    label_block = fit(label, width, label_size * 1.25 * label_lines, size=label_size, min_size=14, bold=True)
    detail_block = None
    height = label_block.height
    if detail:
        detail_block = fit(detail, width, detail_size * 1.3 * detail_lines, size=detail_size, min_size=12,
                           line_spacing=1.3)
        height += 6 + detail_block.height
    return label_block, detail_block, height


def _draw_node(scene: Scene, x, y, w, h, label_block, detail_block, h_index: int, *, number=None,
               align="center"):
    tone = theme.hue(h_index)
    scene.rect(x, y, w, h, fill=tone.tint, stroke=tone.deep, width=1.6, radius=12)
    inner_h = label_block.height + (6 + detail_block.height if detail_block else 0)
    top = y + (h - inner_h) / 2
    cx = x + w / 2 if align == "center" else x + 18
    scene.text(cx, top, label_block, color=INK, align=align)
    if detail_block:
        scene.text(cx, top + label_block.height + 6, detail_block, color=MUTED, align=align)
    if number is not None:
        scene.circle(x + 2, y + 2, 15, fill=tone.deep)
        scene.text(x + 2, y + 2 - 9, str(number), size=14, bold=True, color=PAPER, align="center")


# ---------------------------------------------------------------------------
# Process: ordered steps, up to four per row
# ---------------------------------------------------------------------------


def process(spec: dict, _work: Path) -> Scene:
    items = spec["items"]
    count = len(items)
    per_row = count if count <= 4 else math.ceil(count / 2)
    gap = 46
    node_w = (WIDTH - 2 * MARGIN - gap * (per_row - 1)) / per_row
    texts = [_node_text(node_w - 28, i["label"], i["detail"]) for i in items]
    rows = [list(range(start, min(start + per_row, count))) for start in range(0, count, per_row)]
    row_heights = [max(texts[i][2] for i in row) + 40 for row in rows]
    row_gap = 56
    height = MARGIN * 2 + sum(row_heights) + row_gap * (len(rows) - 1)
    scene = Scene(WIDTH, height, alt=spec["alt_text"])
    y = MARGIN
    previous = None
    for r, row in enumerate(rows):
        h = row_heights[r]
        for position, index in enumerate(row):
            x = MARGIN + position * (node_w + gap)
            label, detail, _ = texts[index]
            _draw_node(scene, x, y, node_w, h, label, detail, 0 if index % 2 == 0 else 2, number=index + 1)
            if previous is not None:
                px, py, pw, ph = previous
                if py == y:  # same row: straight arrow
                    scene.line([(px + pw + 6, y + h / 2), (x - 8, y + h / 2)], stroke=MUTED, width=2, arrow=True)
                else:  # next row: elbow from the bottom of the last box to the top of the first
                    mid = py + ph + row_gap / 2
                    scene.line([(px + pw / 2, py + ph + 4), (px + pw / 2, mid), (x + node_w / 2, mid),
                                (x + node_w / 2, y - 8)], stroke=MUTED, width=2, arrow=True)
            previous = (x, y, node_w, h)
        y += h + row_gap
    return scene


# ---------------------------------------------------------------------------
# Cycle: steps around a circle, each leading to the next and back to the start
# ---------------------------------------------------------------------------


def cycle(spec: dict, _work: Path) -> Scene:
    items = spec["items"]
    count = len(items)
    node_w = 230 if count <= 5 else 200
    texts = [_node_text(node_w - 26, i["label"], i["detail"], detail_lines=3) for i in items]
    node_h = max(t[2] for t in texts) + 32
    radius_x = (WIDTH - 2 * MARGIN - node_w) / 2
    radius_y = max(150, 110 + 32 * count)
    height = MARGIN * 2 + 2 * radius_y + node_h
    cx, cy = WIDTH / 2, MARGIN + node_h / 2 + radius_y
    scene = Scene(WIDTH, height, alt=spec["alt_text"])
    angles = [-90 + 360 * i / count for i in range(count)]
    # Arrows first, so boxes sit on top of them.
    for i in range(count):
        start, end = angles[i], angles[(i + 1) % count] + (360 if i == count - 1 else 0)
        pad = min(26, (end - start) / 3.2)
        points = []
        steps = 24
        for k in range(steps + 1):
            a = math.radians(start + pad + (end - start - 2 * pad) * k / steps)
            points.append((cx + radius_x * 0.86 * math.cos(a), cy + radius_y * 0.86 * math.sin(a)))
        scene.line(points, stroke=LINE, width=3, arrow=True, head=13)
    if spec["title"] and text_width(spec["title"], 18, True) < radius_x:
        block = fit(spec["title"], radius_x * 0.9, 80, size=18, bold=True)
        scene.text(cx, cy - block.height / 2, block, color=MUTED, align="center")
    for i, angle in enumerate(angles):
        a = math.radians(angle)
        x = cx + radius_x * math.cos(a) - node_w / 2
        y = cy + radius_y * math.sin(a) - node_h / 2
        label, detail, _ = texts[i]
        _draw_node(scene, x, y, node_w, node_h, label, detail, i, number=i + 1)
    return scene


# ---------------------------------------------------------------------------
# Hierarchy: a tree (types of, parts of, organisation charts)
# ---------------------------------------------------------------------------


def hierarchy(spec: dict, _work: Path) -> Scene:
    items = spec["items"]
    by_label = {i["label"]: i for i in items}
    children: dict[str, list[str]] = {}
    roots = []
    for item in items:
        parent = item["parent"] if item["parent"] in by_label and item["parent"] != item["label"] else ""
        if parent:
            children.setdefault(parent, []).append(item["label"])
        else:
            roots.append(item["label"])
    root_label = None
    if len(roots) > 1:
        root_label = spec["title"] or "Overview"
        by_label[root_label] = {"label": root_label, "detail": "", "parent": "", "group": ""}
        children[root_label] = roots
        roots = [root_label]
    root = roots[0]

    depth: dict[str, int] = {}

    def walk(label: str, level: int, seen: set):
        if label in seen:
            return
        seen.add(label)
        depth[label] = level
        for child in children.get(label, []):
            walk(child, level + 1, seen)

    walk(root, 0, set())
    leaves: dict[str, int] = {}

    def leaf_count(label: str) -> int:
        kids = [k for k in children.get(label, []) if depth.get(k, -1) == depth[label] + 1]
        leaves[label] = sum(leaf_count(k) for k in kids) if kids else 1
        return leaves[label]

    total_leaves = leaf_count(root)
    levels = max(depth.values()) + 1
    slot = (WIDTH - 2 * MARGIN) / total_leaves
    node_w = min(230, slot - 20)
    texts = {
        label: _node_text(node_w - 22, by_label[label]["label"], by_label[label]["detail"],
                          detail_lines=3, label_size=LABEL if node_w > 170 else 17, detail_size=DETAIL if node_w > 170 else 13)
        for label in depth
    }
    level_h = [max((texts[l][2] for l in depth if depth[l] == lv), default=40) + 30 for lv in range(levels)]
    gap = 58
    height = MARGIN * 2 + sum(level_h) + gap * (levels - 1)
    scene = Scene(WIDTH, height, alt=spec["alt_text"])
    level_y = [MARGIN + sum(level_h[:lv]) + gap * lv for lv in range(levels)]
    positions: dict[str, tuple[float, float]] = {}

    def place(label: str, left: float):
        width = leaves[label] * slot
        positions[label] = (left + width / 2, level_y[depth[label]])
        cursor = left
        for kid in children.get(label, []):
            if depth.get(kid) == depth[label] + 1:
                place(kid, cursor)
                cursor += leaves[kid] * slot

    place(root, MARGIN)
    for label, (x, y) in positions.items():
        for kid in children.get(label, []):
            if kid in positions and depth[kid] == depth[label] + 1:
                kx, ky = positions[kid]
                h = level_h[depth[label]]
                mid = y + h + gap / 2
                scene.line([(x, y + h), (x, mid), (kx, mid), (kx, ky - 6)], stroke=LINE, width=2, arrow=True, head=9)
    for label, (x, y) in positions.items():
        lb, db, _ = texts[label]
        tone = 1 if depth[label] == 0 else (0 if depth[label] == 1 else 2)
        _draw_node(scene, x - node_w / 2, y, node_w, level_h[depth[label]], lb, db, tone)
    return scene


# ---------------------------------------------------------------------------
# Concept map: a central idea with related ideas around it
# ---------------------------------------------------------------------------


def concept_map(spec: dict, _work: Path) -> Scene:
    items = spec["items"]
    centre = next((i for i in items if not i["parent"]), items[0])
    others = [i for i in items if i is not centre]
    count = len(others)
    node_w = 230
    texts = [_node_text(node_w - 24, i["label"], i["detail"], detail_lines=3) for i in others]
    node_h = max((t[2] for t in texts), default=40) + 30
    centre_text = _node_text(220, centre["label"], centre["detail"], detail_lines=2, label_size=23)
    centre_w, centre_h = 260, centre_text[2] + 40
    radius_x = (WIDTH - 2 * MARGIN - node_w) / 2
    radius_y = max(150, 70 + 36 * count)
    height = MARGIN * 2 + 2 * radius_y + node_h
    cx, cy = WIDTH / 2, MARGIN + node_h / 2 + radius_y
    scene = Scene(WIDTH, height, alt=spec["alt_text"])
    link_labels = {l["target"]: l["label"] for l in spec["links"] if l["source"] in (centre["label"], "")}
    link_labels.update({l["source"]: l["label"] for l in spec["links"] if l["target"] == centre["label"]})
    placed = []
    for i, item in enumerate(others):
        angle = math.radians(-90 + 360 * i / count + (180 / count if count % 2 == 0 and count > 2 else 0))
        x = cx + radius_x * math.cos(angle)
        y = cy + radius_y * math.sin(angle)
        placed.append((x, y))
        scene.line([(cx, cy), (x, y)], stroke=LINE, width=2)
    # Links between outer ideas (dashed), drawn under the boxes.
    index = {item["label"]: k for k, item in enumerate(others)}
    for link in spec["links"]:
        if link["source"] in index and link["target"] in index:
            a, b = placed[index[link["source"]]], placed[index[link["target"]]]
            scene.line([a, b], stroke=LINE, width=1.5, dash=(7, 6))
    for i, item in enumerate(others):
        x, y = placed[i]
        label = link_labels.get(item["label"])
        if label:
            mx, my = (cx + x) / 2, (cy + y) / 2
            block = fit(label, 150, 40, size=13, min_size=11)
            w = max(text_width(line, block.size) for line in block.lines) + 16
            scene.rect(mx - w / 2, my - block.height / 2 - 4, w, block.height + 8, fill=PAPER, stroke=LINE, radius=10)
            scene.text(mx, my - block.height / 2, block, color=MUTED, align="center")
        lb, db, _ = texts[i]
        _draw_node(scene, x - node_w / 2, y - node_h / 2, node_w, node_h, lb, db, i + 1)
    lb, db, _ = centre_text
    tone = theme.hue(0)
    scene.rect(cx - centre_w / 2, cy - centre_h / 2, centre_w, centre_h, fill=tone.deep, radius=16)
    inner = lb.height + (6 + db.height if db else 0)
    top = cy - inner / 2
    scene.text(cx, top, lb, color=PAPER, align="center")
    if db:
        scene.text(cx, top + lb.height + 6, db, color="#DCEDEB", align="center")
    return scene


# ---------------------------------------------------------------------------
# Tables: comparisons, T-accounts, statements, any small grid
# ---------------------------------------------------------------------------


def _is_number(text: str) -> bool:
    cleaned = text.replace(",", "").replace("₹", "").replace("$", "").replace("%", "").replace("(", "-").replace(")", "").strip()
    try:
        float(cleaned)
        return True
    except ValueError:
        return False


def table(spec: dict, _work: Path, *, comparison: bool = False) -> Scene:
    columns = spec["columns"]
    rows = spec["rows"]
    n = len(columns)
    usable = WIDTH - 2 * MARGIN
    # Column widths follow content, with the first column of a comparison a little narrower.
    weights = []
    for c in range(n):
        longest = max([text_width(columns[c], 17, True)] + [text_width(r[c], 15) for r in rows if c < len(r)])
        weights.append(min(max(longest, 90), 420))
    if comparison and n > 1:
        weights[0] = min(weights[0], 230)
    scale = usable / sum(weights)
    widths = [w * scale for w in weights]
    pad = 12
    header = [fit(c, widths[i] - 2 * pad, 60, size=17, min_size=13, bold=True) for i, c in enumerate(columns)]
    header_h = max(b.height for b in header) + 2 * pad
    body = []
    for row in rows:
        cells = []
        for c in range(n):
            value = row[c] if c < len(row) else ""
            indent = (len(value) - len(value.lstrip(" "))) * 7
            cells.append(fit(value.strip(), widths[c] - 2 * pad - indent, 15 * 1.3 * 5, size=15, min_size=12,
                             bold=comparison and c == 0, line_spacing=1.3))
        body.append((cells, max(b.height for b in cells) + 2 * pad))
    height = MARGIN * 2 + header_h + sum(h for _, h in body)
    scene = Scene(WIDTH, height, alt=spec["alt_text"])
    x0, y = MARGIN, MARGIN
    scene.rect(x0, y, usable, height - 2 * MARGIN, fill=PAPER, stroke=LINE, width=1.2, radius=10)
    x = x0
    for c in range(n):
        tone = theme.hue(c - 1) if comparison and c > 0 else theme.hue(0)
        fill = tone.deep if not comparison or c > 0 else "#334155"
        scene.rect(x, y, widths[c], header_h, fill=fill, radius=0)
        scene.text(x + widths[c] / 2, y, header[c], color=PAPER, align="center", height=header_h, valign="middle")
        x += widths[c]
    y += header_h
    for r, (cells, h) in enumerate(body):
        x = x0
        for c in range(n):
            if comparison and c > 0:
                scene.rect(x, y, widths[c], h, fill=theme.hue(c - 1).tint)
            elif r % 2 == 1:
                scene.rect(x, y, widths[c], h, fill="#F6F8FA")
            value = rows[r][c] if c < len(rows[r]) else ""
            numeric = _is_number(value) and not (comparison and c == 0)
            if numeric:
                scene.text(x + widths[c] - pad, y, cells[c], color=INK, align="right", height=h, valign="middle")
            else:
                indent = (len(value) - len(value.lstrip(" "))) * 7
                scene.text(x + pad + indent, y, cells[c], color=INK, height=h, valign="middle")
            x += widths[c]
        scene.line([(x0, y), (x0 + usable, y)], stroke=theme.GRID, width=1)
        y += h
    # Column rules.
    x = x0
    for c in range(n - 1):
        x += widths[c]
        scene.line([(x, MARGIN), (x, height - MARGIN)], stroke=theme.GRID, width=1)
    return scene


def comparison(spec: dict, work: Path) -> Scene:
    return table(spec, work, comparison=True)


# ---------------------------------------------------------------------------
# Timeline: events in order (horizontal up to 5, vertical beyond)
# ---------------------------------------------------------------------------


def timeline(spec: dict, _work: Path) -> Scene:
    items = spec["items"]
    count = len(items)
    if count > 5:
        return _vertical_timeline(spec)
    slot = (WIDTH - 2 * MARGIN) / count
    card_w = slot - 20
    texts = [_node_text(card_w - 22, i["label"], i["detail"], detail_lines=4, label_size=18) for i in items]
    card_h = max(t[2] for t in texts) + 28
    date_h = 26
    axis_y = MARGIN + card_h + 30 + date_h
    height = axis_y + 30 + card_h + date_h + MARGIN
    scene = Scene(WIDTH, height, alt=spec["alt_text"])
    scene.line([(MARGIN, axis_y), (WIDTH - MARGIN, axis_y)], stroke=MUTED, width=3, arrow=True, head=14)
    for i, item in enumerate(items):
        cx = MARGIN + slot * (i + 0.5)
        tone = theme.hue(i)
        above = i % 2 == 0
        scene.circle(cx, axis_y, 9, fill=tone.deep, stroke=PAPER, width=3)
        lb, db, _ = texts[i]
        if above:
            top = axis_y - 30 - card_h
            scene.line([(cx, axis_y - 10), (cx, top + card_h)], stroke=tone.deep, width=1.6)
            date_y = axis_y + 14
        else:
            top = axis_y + 30
            scene.line([(cx, axis_y + 10), (cx, top)], stroke=tone.deep, width=1.6)
            date_y = axis_y - 14 - date_h
        _draw_node(scene, cx - card_w / 2, top, card_w, card_h, lb, db, i)
        if item["group"]:
            block = fit(item["group"], slot - 8, date_h, size=17, min_size=12, bold=True)
            scene.text(cx, date_y, block, color=tone.deep, align="center")
    return scene


def _vertical_timeline(spec: dict) -> Scene:
    items = spec["items"]
    date_w, line_x = 170, MARGIN + 190
    card_x = line_x + 30
    card_w = WIDTH - MARGIN - card_x
    texts = [_node_text(card_w - 36, i["label"], i["detail"], detail_lines=3, label_size=18) for i in items]
    heights = [t[2] + 26 for t in texts]
    gap = 18
    height = MARGIN * 2 + sum(heights) + gap * (len(items) - 1)
    scene = Scene(WIDTH, height, alt=spec["alt_text"])
    scene.line([(line_x, MARGIN), (line_x, height - MARGIN)], stroke=LINE, width=3)
    y = MARGIN
    for i, item in enumerate(items):
        tone = theme.hue(i)
        h = heights[i]
        scene.circle(line_x, y + h / 2, 9, fill=tone.deep, stroke=PAPER, width=3)
        if item["group"]:
            block = fit(item["group"], date_w, h, size=17, min_size=12, bold=True)
            scene.text(line_x - 22, y, block, color=tone.deep, align="right", height=h, valign="middle")
        lb, db, _ = texts[i]
        _draw_node(scene, card_x, y, card_w, h, lb, db, i, align="left")
        y += h + gap
    return scene


# ---------------------------------------------------------------------------
# Venn diagram: two or three overlapping groups
# ---------------------------------------------------------------------------


def venn(spec: dict, _work: Path) -> Scene:
    sets = spec["columns"][:3]
    three = len(sets) == 3
    r = 190 if not three else 175
    cx, height = WIDTH / 2, (560 if not three else 700)
    if three:
        centres = [(cx - 105, 290), (cx + 105, 290), (cx, 470)]
    else:
        centres = [(cx - 125, 280), (cx + 125, 280)]
    scene = Scene(WIDTH, height, alt=spec["alt_text"])
    for i, (x, y) in enumerate(centres):
        tone = theme.hue([2, 3, 0][i])
        scene.circle(x, y, r, fill=tone.mid, opacity=0.28, stroke=tone.deep, width=2)
    # Set names outside the circles.
    for i, name in enumerate(sets):
        x, y = centres[i]
        tone = theme.hue([2, 3, 0][i])
        block = fit(name, 260, 50, size=19, bold=True)
        if three and i == 2:
            scene.text(x, y + r + 10, block, color=tone.deep, align="center")
        else:
            side = -1 if i == 0 else 1
            scene.text(x + side * r * 0.55, y - r - 12 - block.height, block, color=tone.deep, align="center")
    # Region of each item: which set names (or A/B/C letters) its group lists.
    letters = {s.lower(): k for k, s in enumerate(sets)}
    letters.update({chr(97 + k): k for k in range(len(sets))})
    regions: dict[tuple, list[str]] = {}
    for item in spec["items"]:
        member = set()
        for part in item["group"].replace("&", ",").replace("+", ",").replace("∩", ",").split(","):
            key = part.strip().lower()
            if key in letters:
                member.add(letters[key])
        if not member:
            member = {0}
        regions.setdefault(tuple(sorted(member)), []).append(item["label"])
    for members, labels in regions.items():
        if len(members) == 1:
            (k,) = members
            x, y = centres[k]
            others = [centres[j] for j in range(len(sets)) if j != k]
            ox = sum(o[0] for o in others) / len(others)
            oy = sum(o[1] for o in others) / len(others)
            dx, dy = x - ox, y - oy
            length = math.hypot(dx, dy) or 1
            px, py = x + dx / length * r * 0.45, y + dy / length * r * 0.45
            width = r * 0.75
        else:
            pts = [centres[k] for k in members]
            px, py = sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)
            if len(members) == 2 and three:
                third = centres[next(j for j in range(3) if j not in members)]
                dx, dy = px - third[0], py - third[1]
                length = math.hypot(dx, dy) or 1
                px, py = px + dx / length * 40, py + dy / length * 40
            width = r * (0.6 if len(members) == 2 else 0.45)
        blocks = [fit(label, width, 60, size=15, min_size=11) for label in labels[:5]]
        total = sum(b.height + 4 for b in blocks)
        y = py - total / 2
        for block in blocks:
            scene.text(px, y, block, color=INK, align="center")
            y += block.height + 4
    return scene


# ---------------------------------------------------------------------------
# Equation steps: a derivation or a worked calculation, one line at a time
# ---------------------------------------------------------------------------


def equation_steps(spec: dict, work: Path) -> Scene:
    from app.visuals.equations import clean_latex, render_latex

    rows = []
    counter = 0
    for step in spec["equations"]:
        lines = clean_latex(step["latex"]) or [step["latex"]]
        for k, line in enumerate(lines):
            counter += 1
            image = render_latex(line, work / f"eq-{counter}.png", size=30, display=True)
            rows.append((image, step["note"] if k == len(lines) - 1 else ""))
    number_w, note_w = 46, 300
    eq_w = WIDTH - 2 * MARGIN - number_w - note_w - 30
    layout = []
    for image, note in rows:
        scale = min(1.0, eq_w / max(image.width, 1))
        w, h = image.width * scale, image.height * scale
        note_block = fit(note, note_w, 15 * 1.3 * 4, size=15, min_size=12, line_spacing=1.3) if note else None
        layout.append((image, w, h, note_block, max(h, note_block.height if note_block else 0) + 26))
    height = MARGIN * 2 + sum(row[4] for row in layout)
    scene = Scene(WIDTH, height, alt=spec["alt_text"])
    scene.rect(MARGIN - 12, MARGIN - 10, WIDTH - 2 * MARGIN + 24, height - 2 * MARGIN + 20, fill="#FAFBFC",
               stroke=theme.GRID, radius=12)
    y = MARGIN
    tone = theme.hue(0)
    for index, (image, w, h, note_block, row_h) in enumerate(layout, start=1):
        scene.text(MARGIN + 18, y + row_h / 2 - 10, f"({index})", size=15, color=MUTED, align="center")
        scene.image(MARGIN + number_w, y + (row_h - h) / 2, w, h, image.png, svg_path=image.svg)
        if note_block:
            nx = WIDTH - MARGIN - note_w
            scene.line([(nx - 14, y + 8), (nx - 14, y + row_h - 8)], stroke=tone.mid, width=2)
            scene.text(nx, y, note_block, color=MUTED, height=row_h, valign="middle")
        y += row_h
    return scene


# ---------------------------------------------------------------------------
# Pictures: a labelled photo or an illustration (files found by `images`)
# ---------------------------------------------------------------------------


def labelled_photo(spec: dict, _work: Path) -> Scene:
    """The photo with numbered markers on located parts and a key beside it."""
    from PIL import Image

    path = Path(spec["_image_path"])
    with Image.open(path) as picture:
        ratio = picture.width / picture.height
    parts = spec["parts"]
    key_w = 330 if parts else 0
    photo_w = WIDTH - 2 * MARGIN - (key_w + 24 if parts else 0)
    photo_h = min(photo_w / ratio, 620)
    photo_w = min(photo_w, photo_h * ratio)
    texts = [_node_text(key_w - 60, p["name"], p["description"], label_size=16, detail_size=13, detail_lines=3)
             for p in parts]
    key_h = sum(t[2] + 18 for t in texts)
    height = MARGIN * 2 + max(photo_h, key_h)
    scene = Scene(WIDTH, height, alt=spec["alt_text"])
    px, py = MARGIN, MARGIN + (height - 2 * MARGIN - photo_h) / 2
    scene.image(px, py, photo_w, photo_h, path, radius=10)
    scene.rect(px, py, photo_w, photo_h, stroke=theme.GRID, width=1, radius=10)
    kx = MARGIN + photo_w + 24
    ky = MARGIN + (height - 2 * MARGIN - key_h) / 2
    for i, part in enumerate(parts, start=1):
        tone = theme.hue(i - 1)
        lb, db, h = texts[i - 1]
        point = part.get("_point")
        if point:
            mx, my = px + point[0] * photo_w, py + point[1] * photo_h
            scene.circle(mx, my, 15, fill=tone.deep, stroke=PAPER, width=3)
            scene.text(mx, my - 9, str(i), size=14, bold=True, color=PAPER, align="center")
        scene.circle(kx + 16, ky + 14, 14, fill=tone.deep)
        scene.text(kx + 16, ky + 5, str(i), size=13, bold=True, color=PAPER, align="center")
        scene.text(kx + 40, ky, lb, color=INK)
        if db:
            scene.text(kx + 40, ky + lb.height + 4, db, color=MUTED)
        ky += h + 18
    return scene


def picture(spec: dict, _work: Path) -> Scene:
    from PIL import Image

    path = Path(spec["_image_path"])
    with Image.open(path) as source:
        ratio = source.width / source.height
    w = WIDTH - 2 * MARGIN
    h = min(w / ratio, 640)
    w = h * ratio
    scene = Scene(WIDTH, h + 2 * MARGIN, alt=spec["alt_text"])
    scene.image((WIDTH - w) / 2, MARGIN, w, h, path, radius=12)
    return scene


LAYOUTS = {
    "process": process,
    "cycle": cycle,
    "hierarchy": hierarchy,
    "concept_map": concept_map,
    "comparison": comparison,
    "table": table,
    "timeline": timeline,
    "venn": venn,
    "equation_steps": equation_steps,
    "labelled_photo": labelled_photo,
    "illustration": picture,
}

__all__ = ["LAYOUTS", "wrap"]
