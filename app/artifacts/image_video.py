"""Narrated tour of one picture: a 3D-style camera visits each part (student explainer).

How a video is made:

1. The picture is placed on a "board" in a 3D scene. A virtual camera starts with a slow orbit of
   the whole board, then flies to each part in turn: it zooms in, tilts the board in perspective
   (yaw and pitch), dims everything except the part and draws its outline, number and name.
   Between distant parts the camera pulls back a little mid-flight, like a drone, so the student
   never loses their place. A mini-map in the side panel shows where the camera is.
2. The side panel shows the part's name and short facts as they are spoken; captions run along
   the bottom and are also written as a subtitle track.
3. In "motion" mode, Gemini Omni Flash also turns the picture (or a close-up of a part) into a
   short AI motion shot. A shot plays first, then the camera tour shows the labelled part, so
   labels always sit on the real picture. Without billing on the Gemini key the shots are
   refused and the video is made with the camera tour alone.

Frames are drawn with Pillow and piped straight into FFmpeg, so no frame files are written.
"""

from __future__ import annotations

import contextvars
import logging
import math
import subprocess
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from io import BytesIO
from pathlib import Path
from typing import Any

from app.agents.image_explainer import PreparedImage
from app.artifacts import captions as caption_tools
from app.artifacts import omni
from app.artifacts import video as video_tools
from app.core import labels, languages
from app.core.config import settings
from app.core.labels import T, fmt

logger = logging.getLogger(__name__)

FRAME_W, FRAME_H = 1280, 720
STAGE = (40, 76, 860, 652)  # where the 3D board is shown
STAGE_W, STAGE_H = STAGE[2] - STAGE[0], STAGE[3] - STAGE[1]
WORLD_W, WORLD_H = STAGE_W * 2, STAGE_H * 2  # the board, drawn at twice the stage size
PANEL = (884, 76, 1244, 652)
CAPTION_TOP = 662
MINIMAP_W = PANEL[2] - PANEL[0] - 32
MINIMAP_H = int(MINIMAP_W * STAGE_H / STAGE_W)

FRAME_TOP = (6, 22, 40)
FRAME_BOTTOM = (11, 39, 62)
BOARD = (19, 45, 74)
PANEL_FILL = (15, 38, 64)
WHITE = (255, 255, 255)
MUTED = (167, 189, 211)
ACCENTS = ((242, 178, 64), (64, 196, 196), (240, 112, 96), (140, 160, 255), (110, 210, 140), (232, 120, 200))

MAX_ZOOM = 4.0
FOCAL = 1700.0  # virtual camera focal length, in stage pixels
MOTION_SLOWDOWN = 1.25  # AI shots are played a little slower for a calmer pace


@dataclass(frozen=True)
class Camera:
    cx: float
    cy: float
    zoom: float
    yaw: float = 0.0
    pitch: float = 0.0

    def view(self) -> tuple[float, float, float, float]:
        width = WORLD_W / self.zoom
        height = WORLD_H / self.zoom
        return (self.cx - width / 2, self.cy - height / 2, self.cx + width / 2, self.cy + height / 2)


FULL = Camera(WORLD_W / 2, WORLD_H / 2, 1.0)


@dataclass
class Shot:
    kind: str  # intro | part | recap
    narration: str
    part: int | None = None
    audio: Path | None = None
    speech: float = 0.0
    duration: float = 0.0
    clip: Path | None = None
    clip_seconds: float = 0.0
    captions: list[tuple[float, float, str]] = field(default_factory=list)


@dataclass(frozen=True)
class Scene:
    """Everything fixed for one video: the board, the parts, fonts and the static background."""

    world: Any  # PIL image, WORLD_W x WORLD_H
    boxes: list[tuple[float, float, float, float]]  # parts, in world pixels
    analysis: dict
    background: Any  # PIL image with header and panel card drawn
    minimap: Any
    fonts: dict


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def create_image_explainer_video(
    analysis: dict, prepared: PreparedImage, output: Path, *, mode: str = "camera", language: str = "English"
) -> tuple[Path, str | None]:
    """Render the explainer in `language` and return (video path, warning or None)."""
    sample = " ".join([analysis.get("title", ""), *(part["name"] for part in analysis.get("parts", []))])
    with languages.using_language(language, sample) as script, labels.using_labels(language):
        if script != "latin" and languages.font_file(script) is None:
            raise RuntimeError(languages.missing_font_message(script))
        return _create_video(analysis, prepared, output, mode=mode)


def _create_video(
    analysis: dict, prepared: PreparedImage, output: Path, *, mode: str = "camera"
) -> tuple[Path, str | None]:
    workspace = output.parent / f"{output.stem}-work"
    workspace.mkdir(parents=True, exist_ok=True)
    ffmpeg = video_tools._ffmpeg_executable()
    scene = build_scene(analysis, prepared.path)
    shots = plan_shots(analysis)

    pending: dict[int, Future] = {}
    pool: ThreadPoolExecutor | None = None
    warning = None
    if mode == "motion":
        if omni.omni_available():
            pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="omni")
            deadline = time.monotonic() + settings.omni_timeout_seconds
            for index in motion_targets(shots):
                image_bytes = shot_picture(scene, shots[index])
                prompt = motion_prompt(analysis, shots[index])
                path = workspace / f"motion-{index:02d}.mp4"
                pending[index] = pool.submit(omni.generate_shot, image_bytes, prompt, path, deadline=deadline)
        else:
            logger.info("AI motion shots skipped: no video AI key configured.")
            warning = "AI motion shots are not available right now, so this video uses the 3D camera tour."

    try:
        record_narration(shots, workspace)
        if pending:
            warning = collect_motion(shots, pending, ffmpeg)
    finally:
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)

    for shot in shots:
        shot.duration = max(3.2, shot.speech + 0.9)
        if shot.clip is not None and shot.kind == "part":
            shot.duration = max(shot.duration, min(shot.clip_seconds, 10.0) + 2.6)
        shot.captions = caption_tools.timed_captions(shot.narration, shot.speech)

    silent = workspace / "picture-tour.mp4"
    encode_frames(scene, shots, silent, ffmpeg)
    audio = workspace / "narration.wav"
    build_audio(shots, audio, ffmpeg)
    subtitles = caption_tools.write_srt(_global_captions(shots), workspace / "captions.srt")
    video_tools._run_ffmpeg(
        ffmpeg,
        "-i", str(silent), "-i", str(audio), "-i", str(subtitles),
        "-map", "0:v", "-map", "1:a", "-map", "2:s",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-c:s", "mov_text",
        "-metadata:s:s:0", "language=eng", "-movflags", "+faststart",
        str(output),
    )
    expected = sum(shot.duration for shot in shots)
    actual = video_tools._media_duration(ffmpeg, output)
    if actual < expected * 0.9:
        raise RuntimeError("The video came out shorter than planned. Please try again.")
    return output, warning


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------


def plan_shots(analysis: dict) -> list[Shot]:
    shots = [Shot("intro", analysis["intro_narration"])]
    shots += [Shot("part", part["narration"], part=index) for index, part in enumerate(analysis["parts"])]
    shots.append(Shot("recap", analysis["recap_narration"]))
    return shots


def motion_targets(shots: list[Shot]) -> list[int]:
    """The opening orbit first, then parts in order, up to the configured number of shots."""
    limit = max(0, settings.student_video_max_motion_clips)
    return [index for index, shot in enumerate(shots) if shot.kind in {"intro", "part"}][:limit]


def motion_prompt(analysis: dict, shot: Shot) -> str:
    if shot.kind == "intro":
        base = analysis.get("intro_motion_prompt") or "Slow cinematic 3D orbit around the whole subject."
        return f"{base} The subject is: {analysis['title']}."
    part = analysis["parts"][shot.part or 0]
    base = part.get("motion_prompt") or f"Slow push in toward the {part['name']}."
    return f"{base} This close-up shows the {part['name']} from: {analysis['title']}."


def shot_picture(scene: Scene, shot: Shot) -> bytes:
    """The picture Omni animates: the whole board for the intro, a close-up for a part."""
    image = scene.world
    if shot.kind == "part" and shot.part is not None:
        camera = camera_for_box(scene.boxes[shot.part])
        image = scene.world.crop(tuple(int(value) for value in camera.view()))
    buffer = BytesIO()
    image.convert("RGB").save(buffer, format="JPEG", quality=92)
    return buffer.getvalue()


def record_narration(shots: list[Shot], workspace: Path) -> None:
    def work(index: int) -> tuple[int, Path, float]:
        path = workspace / f"narration-{index:02d}.wav"
        narrate(shots[index].narration, path)
        return index, path, video_tools._trim_narration_silence(path)

    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="narration") as pool:
        # Each worker keeps the video language (the narrator speaks it).
        futures = [pool.submit(contextvars.copy_context().run, work, index) for index in range(len(shots))]
        for future in futures:
            index, path, seconds = future.result()
            if seconds <= 0.2:
                raise RuntimeError("The narration came back silent. Please try again.")
            shots[index].audio = path
            shots[index].speech = seconds


def narrate(text: str, path: Path) -> None:
    """Speak one shot's narration (uses the same voice settings as the lesson videos)."""
    video_tools._create_narration(text, path)


def collect_motion(shots: list[Shot], pending: dict[int, Future], ffmpeg: str) -> str | None:
    made, reasons = 0, []
    for index, future in sorted(pending.items()):
        try:
            path = future.result(timeout=max(1.0, settings.omni_timeout_seconds))
            seconds = video_tools._media_duration(ffmpeg, path)
            if seconds < 1.0:
                raise omni.MotionUnavailable("The motion shot was too short.")
            shots[index].clip = path
            shots[index].clip_seconds = seconds * MOTION_SLOWDOWN
            made += 1
        except Exception as exc:  # noqa: BLE001 - a missing shot only means the camera tour is used
            logger.warning("Motion shot %s skipped: %s", index, exc)
            reasons.append(str(exc))
    if made == len(pending):
        return None
    if made == 0:
        # The reasons (keys, billing, provider errors) are in the log above, not for the viewer.
        return "AI motion shots are not available right now, so this video uses the 3D camera tour."
    return f"{made} of {len(pending)} AI motion shots were made; the rest of the video uses the 3D camera tour."


# ---------------------------------------------------------------------------
# The board, background and camera
# ---------------------------------------------------------------------------


def build_scene(analysis: dict, picture_path: Path) -> Scene:
    from PIL import Image, ImageDraw

    world = Image.new("RGB", (WORLD_W, WORLD_H), BOARD)
    with Image.open(picture_path) as opened:
        picture = opened.convert("RGB")
    margin = 0.04
    scale = min(WORLD_W * (1 - 2 * margin) / picture.width, WORLD_H * (1 - 2 * margin) / picture.height)
    size = (max(1, round(picture.width * scale)), max(1, round(picture.height * scale)))
    picture = picture.resize(size, Image.Resampling.LANCZOS)
    left, top = (WORLD_W - size[0]) // 2, (WORLD_H - size[1]) // 2
    draw = ImageDraw.Draw(world)
    draw.rounded_rectangle((left - 10, top - 10, left + size[0] + 10, top + size[1] + 10), radius=18, fill=(30, 62, 98))
    world.paste(picture, (left, top))

    boxes = []
    for part in analysis["parts"]:
        box = part["box"]
        boxes.append(
            (
                left + box["x_min"] / 1000 * size[0],
                top + box["y_min"] / 1000 * size[1],
                left + box["x_max"] / 1000 * size[0],
                top + box["y_max"] / 1000 * size[1],
            )
        )
    fonts = {
        "title": video_tools._font(24, bold=True),
        "note": video_tools._font(14),
        "overline": video_tools._font(15, bold=True),
        "name": video_tools._font(29, bold=True),
        "body": video_tools._font(19),
        "small": video_tools._font(16),
        "tag": video_tools._font(20, bold=True),
        "badge": video_tools._font(18, bold=True),
        "caption": video_tools._font(22),
    }
    return Scene(world, boxes, analysis, _background(analysis, fonts), world.resize((MINIMAP_W, MINIMAP_H)), fonts)


def _background(analysis: dict, fonts: dict):
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (FRAME_W, FRAME_H))
    draw = ImageDraw.Draw(image)
    for y in range(FRAME_H):
        ratio = y / FRAME_H
        draw.line((0, y, FRAME_W, y), fill=tuple(int(a + (b - a) * ratio) for a, b in zip(FRAME_TOP, FRAME_BOTTOM, strict=True)))
    title = _fit(draw, analysis["title"], fonts["title"], 760)
    draw.text((44, 26), title, font=fonts["title"], fill=WHITE)
    note = T("AI explanation · check important facts with your teacher")
    draw.text((PANEL[2] - draw.textlength(note, font=fonts["note"]), 34), note, font=fonts["note"], fill=MUTED)
    if analysis.get("picture_credit"):
        # A found picture's licence (CC BY, CC BY-SA) requires its credit wherever it is shown, so
        # it sits on every frame, in the gap between the top line and the picture.
        credit = _fit(draw, analysis["picture_credit"], fonts["note"], 700)
        draw.text((PANEL[2] - draw.textlength(credit, font=fonts["note"]), 55), credit, font=fonts["note"], fill=MUTED)
    draw.rounded_rectangle(PANEL, radius=18, fill=PANEL_FILL)
    return image


def camera_for_box(box: tuple[float, float, float, float]) -> Camera:
    x0, y0, x1, y1 = box
    aspect = WORLD_W / WORLD_H
    width = max((x1 - x0) * 1.7, (y1 - y0) * 1.7 * aspect, WORLD_W / MAX_ZOOM)
    width = min(width, WORLD_W)
    height = width / aspect
    cx = min(max((x0 + x1) / 2, width / 2), WORLD_W - width / 2)
    cy = min(max((y0 + y1) / 2, height / 2), WORLD_H - height / 2)
    return Camera(cx, cy, WORLD_W / width)


def ease(value: float) -> float:
    value = max(0.0, min(1.0, value))
    return value * value * (3 - 2 * value)


def blend_camera(start: Camera, end: Camera, progress: float) -> Camera:
    """Fly between two cameras; pull back mid-flight when the parts are far apart."""
    p = ease(progress)
    zoom = math.exp(math.log(start.zoom) + (math.log(end.zoom) - math.log(start.zoom)) * p)
    distance = math.hypot(end.cx - start.cx, end.cy - start.cy) / (WORLD_W / max(start.zoom, end.zoom))
    dip = min(0.45, 0.25 * distance)
    zoom = max(1.0, zoom * (1 - dip * math.sin(math.pi * p)))
    camera = Camera(
        start.cx + (end.cx - start.cx) * p,
        start.cy + (end.cy - start.cy) * p,
        zoom,
        start.yaw + (end.yaw - start.yaw) * p,
        start.pitch + (end.pitch - start.pitch) * p,
    )
    return clamp_camera(camera)


def clamp_camera(camera: Camera) -> Camera:
    zoom = max(1.0, min(MAX_ZOOM, camera.zoom))
    half_w, half_h = WORLD_W / zoom / 2, WORLD_H / zoom / 2
    return replace(
        camera,
        zoom=zoom,
        cx=min(max(camera.cx, half_w), WORLD_W - half_w),
        cy=min(max(camera.cy, half_h), WORLD_H - half_h),
    )


def camera_at(shot: Shot, t: float, scene: Scene, start: Camera, duration: float) -> tuple[Camera, float]:
    """Camera `t` seconds into a shot of `duration` seconds, and the label fade (0-1)."""
    if shot.kind == "intro":
        p = t / max(0.1, duration)
        return clamp_camera(Camera(FULL.cx, FULL.cy, 1.0 + 0.07 * ease(p), -8 + 16 * ease(p), 5 - 3 * ease(p))), 0.0
    if shot.kind == "recap":
        target = Camera(FULL.cx, FULL.cy, 1.0, 0.0, 0.0)
        move = min(1.8, duration * 0.4)
        if t < move:
            return blend_camera(start, replace(target, yaw=-4, pitch=3), t / move), ease(t / move)
        p = (t - move) / max(0.1, duration - move)
        return Camera(FULL.cx, FULL.cy, 1.0 + 0.03 * p, -4 + 4 * ease(p), 3 - 3 * ease(p)), 1.0
    side = 1 if (shot.part or 0) % 2 == 0 else -1
    target = replace(camera_for_box(scene.boxes[shot.part or 0]), yaw=6.5 * side, pitch=3.0)
    move = min(1.7, duration * 0.35)
    if t < move:
        return blend_camera(start, target, t / move), 0.0
    p = (t - move) / max(0.1, duration - move)
    drift = replace(
        target,
        zoom=target.zoom * (1 + 0.06 * ease(p)),
        yaw=target.yaw * (1 - 0.55 * ease(p)),
        pitch=target.pitch * (1 - 0.4 * ease(p)),
    )
    return clamp_camera(drift), ease((t - move) / 0.6)


# ---------------------------------------------------------------------------
# Drawing one frame
# ---------------------------------------------------------------------------


def perspective_quad(yaw: float, pitch: float) -> list[tuple[float, float]]:
    """Where the stage's four corners land when the board is turned by yaw and pitch (degrees)."""
    a, b = math.radians(yaw), math.radians(pitch)
    points = []
    for x, y in ((-STAGE_W / 2, -STAGE_H / 2), (STAGE_W / 2, -STAGE_H / 2), (STAGE_W / 2, STAGE_H / 2), (-STAGE_W / 2, STAGE_H / 2)):
        x1, z1 = x * math.cos(a), x * math.sin(a)
        y2, z2 = y * math.cos(b) - z1 * math.sin(b), y * math.sin(b) + z1 * math.cos(b)
        scale = FOCAL / (FOCAL + z2)
        points.append((x1 * scale, y2 * scale))
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    fit = min(STAGE_W * 0.97 / (max(xs) - min(xs)), STAGE_H * 0.97 / (max(ys) - min(ys)), 1.0)
    mid_x, mid_y = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2
    return [((x - mid_x) * fit + STAGE_W / 2, (y - mid_y) * fit + STAGE_H / 2) for x, y in points]


def perspective_coefficients(output: list[tuple[float, float]], source: list[tuple[float, float]]) -> list[float]:
    """Pillow's PERSPECTIVE coefficients that map output pixels back to source pixels."""
    rows = []
    for (x, y), (u, v) in zip(output, source, strict=True):
        rows.append([x, y, 1.0, 0.0, 0.0, 0.0, -u * x, -u * y, u])
        rows.append([0.0, 0.0, 0.0, x, y, 1.0, -v * x, -v * y, v])
    return _solve(rows)


def _solve(rows: list[list[float]]) -> list[float]:
    """Gaussian elimination with partial pivoting for a small augmented system."""
    size = len(rows)
    for column in range(size):
        pivot = max(range(column, size), key=lambda row: abs(rows[row][column]))
        if abs(rows[pivot][column]) < 1e-12:
            raise ValueError("The perspective corners do not form a usable shape.")
        rows[column], rows[pivot] = rows[pivot], rows[column]
        for row in range(size):
            if row != column:
                factor = rows[row][column] / rows[column][column]
                rows[row] = [a - factor * b for a, b in zip(rows[row], rows[column], strict=True)]
    return [rows[index][size] / rows[index][index] for index in range(size)]


def board_view(scene: Scene, camera: Camera, active: int | None, fade: float, *, show_all: bool = False):
    """The part of the board the camera sees, with the active part highlighted."""
    from PIL import Image, ImageDraw

    view = camera.view()
    image = scene.world.resize((STAGE_W, STAGE_H), Image.Resampling.BILINEAR, box=view)
    sx, sy = STAGE_W / (view[2] - view[0]), STAGE_H / (view[3] - view[1])

    def to_view(box):
        return ((box[0] - view[0]) * sx, (box[1] - view[1]) * sy, (box[2] - view[0]) * sx, (box[3] - view[1]) * sy)

    draw = ImageDraw.Draw(image)
    if show_all and fade > 0:
        for index, box in enumerate(scene.boxes):
            outline = to_view(box)
            accent = ACCENTS[index % len(ACCENTS)]
            draw.rounded_rectangle(outline, radius=10, outline=accent, width=3)
            _badge(draw, outline, index, accent, scene.fonts)
    elif active is not None and fade > 0:
        outline = to_view(scene.boxes[active])
        pad = 8
        spot = (outline[0] - pad, outline[1] - pad, outline[2] + pad, outline[3] + pad)
        mask = Image.new("L", (STAGE_W, STAGE_H), int(150 * fade))
        ImageDraw.Draw(mask).rounded_rectangle(spot, radius=14, fill=0)
        image.paste((4, 12, 26), mask=mask)
        if fade > 0.25:
            accent = ACCENTS[active % len(ACCENTS)]
            draw.rounded_rectangle(spot, radius=14, outline=accent, width=4)
            _badge(draw, spot, active, accent, scene.fonts)
            _name_tag(draw, spot, scene.analysis["parts"][active]["name"], accent, scene.fonts)
    return image


def _badge(draw, box, index: int, accent, fonts) -> None:
    x = min(max(box[0], 18), STAGE_W - 18)
    y = min(max(box[1], 18), STAGE_H - 18)
    draw.ellipse((x - 17, y - 17, x + 17, y + 17), fill=accent, outline=WHITE, width=2)
    label = str(index + 1)
    width = draw.textlength(label, font=fonts["badge"])
    draw.text((x - width / 2, y - 11), label, font=fonts["badge"], fill=(10, 20, 32))


def _name_tag(draw, box, name: str, accent, fonts) -> None:
    font = fonts["tag"]
    text = _fit(draw, name, font, STAGE_W - 60)
    width = draw.textlength(text, font=font) + 28
    left = min(max(box[0] + 24, 10), STAGE_W - width - 10)
    top = box[1] - 46 if box[1] > 56 else min(box[3] + 10, STAGE_H - 44)
    draw.rounded_rectangle((left, top, left + width, top + 36), radius=18, fill=accent)
    draw.text((left + 14, top + 6), text, font=font, fill=(10, 20, 32))


def place_on_frame(frame, image, camera: Camera) -> None:
    """Turn the board in perspective and draw it, with a soft shadow, onto the frame."""
    from PIL import Image, ImageDraw

    if abs(camera.yaw) < 0.05 and abs(camera.pitch) < 0.05:
        frame.paste(image, (STAGE[0], STAGE[1]))
        return
    quad = perspective_quad(camera.yaw, camera.pitch)
    coefficients = perspective_coefficients(quad, [(0, 0), (STAGE_W, 0), (STAGE_W, STAGE_H), (0, STAGE_H)])
    turned = image.convert("RGBA").transform(
        (STAGE_W, STAGE_H), Image.Transform.PERSPECTIVE, coefficients, Image.Resampling.BILINEAR, fillcolor=(0, 0, 0, 0)
    )
    shadow = [(STAGE[0] + x + 10, STAGE[1] + y + 14) for x, y in quad]
    ImageDraw.Draw(frame).polygon(shadow, fill=(3, 10, 20))
    frame.paste(turned, (STAGE[0], STAGE[1]), turned)


def draw_panel(frame, scene: Scene, shot: Shot, t: float, camera: Camera | None) -> None:
    from PIL import ImageDraw

    draw = ImageDraw.Draw(frame)
    fonts = scene.fonts
    left, top, right = PANEL[0] + 18, PANEL[1] + 20, PANEL[2] - 18
    width = right - left
    parts = scene.analysis["parts"]
    reveal = (t - 0.3) / max(0.5, shot.speech * 0.75)
    if shot.kind == "intro":
        draw.text((left, top), T("PICTURE EXPLAINER"), font=fonts["overline"], fill=ACCENTS[0])
        y = _wrapped(draw, scene.analysis["title"], fonts["name"], left, top + 28, width, WHITE, max_lines=3)
        if scene.analysis.get("subject_area"):
            y = _wrapped(draw, scene.analysis["subject_area"], fonts["small"], left, y + 4, width, MUTED, max_lines=2)
        draw.text((left, y + 14), T("IN THIS VIDEO"), font=fonts["overline"], fill=MUTED)
        y += 40
        for index, part in enumerate(parts[: 8]):
            if y > PANEL[3] - MINIMAP_H - 60:
                break
            y = _wrapped(draw, f"{index + 1}. {part['name']}", fonts["small"], left, y, width, WHITE, max_lines=1) + 2
    elif shot.kind == "part":
        index = shot.part or 0
        accent = ACCENTS[index % len(ACCENTS)]
        draw.text((left, top), fmt("PART {number} OF {total}", number=index + 1, total=len(parts)),
                  font=fonts["overline"], fill=accent)
        y = _wrapped(draw, parts[index]["name"], fonts["name"], left, top + 28, width, WHITE, max_lines=3)
        draw.line((left, y + 8, left + 60, y + 8), fill=accent, width=3)
        y += 22
        facts = parts[index]["facts"]
        shown = max(1, math.ceil(max(0.0, min(1.0, reveal)) * len(facts)))
        for fact in facts[:shown]:
            if y > PANEL[3] - MINIMAP_H - 70:
                break
            draw.ellipse((left, y + 8, left + 8, y + 16), fill=accent)
            y = _wrapped(draw, fact, fonts["body"], left + 18, y, width - 18, WHITE, max_lines=3) + 8
    else:
        draw.text((left, top), T("RECAP"), font=fonts["overline"], fill=ACCENTS[1])
        y = _wrapped(draw, T("Key points"), fonts["name"], left, top + 28, width, WHITE, max_lines=2)
        points = scene.analysis.get("key_points") or [part["name"] for part in parts]
        shown = max(1, math.ceil(max(0.0, min(1.0, reveal)) * len(points)))
        for point in points[:shown]:
            if y > PANEL[3] - MINIMAP_H - 70:
                break
            draw.ellipse((left, y + 8, left + 8, y + 16), fill=ACCENTS[1])
            y = _wrapped(draw, point, fonts["body"], left + 18, y, width - 18, WHITE, max_lines=3) + 8
    _minimap(frame, draw, scene, shot, camera)


def _minimap(frame, draw, scene: Scene, shot: Shot, camera: Camera | None) -> None:
    left = PANEL[0] + 16
    top = PANEL[3] - MINIMAP_H - 16
    frame.paste(scene.minimap, (left, top))
    scale = MINIMAP_W / WORLD_W
    draw.rectangle((left, top, left + MINIMAP_W, top + MINIMAP_H), outline=(60, 92, 128), width=1)
    if shot.kind == "part" and shot.part is not None:
        box = scene.boxes[shot.part]
        accent = ACCENTS[shot.part % len(ACCENTS)]
        draw.rectangle(
            (left + box[0] * scale, top + box[1] * scale, left + box[2] * scale, top + box[3] * scale),
            outline=accent,
            width=2,
        )
    if camera is not None and camera.zoom > 1.05:
        view = camera.view()
        draw.rectangle(
            (left + view[0] * scale, top + view[1] * scale, left + view[2] * scale, top + view[3] * scale),
            outline=WHITE,
            width=2,
        )


def draw_caption(frame, scene: Scene, shot: Shot, t: float) -> None:
    from PIL import ImageDraw

    line = next((text for start, end, text in shot.captions if start <= t < end), "")
    if not line:
        return
    draw = ImageDraw.Draw(frame)
    font = scene.fonts["caption"]
    text = _fit(draw, line, font, FRAME_W - 120)
    width = draw.textlength(text, font=font)
    left = (FRAME_W - width) / 2
    draw.rounded_rectangle((left - 16, CAPTION_TOP + 4, left + width + 16, CAPTION_TOP + 46), radius=14, fill=(4, 14, 26))
    draw.text((left, CAPTION_TOP + 12), text, font=font, fill=WHITE)


def _fit(draw, text: str, font, width: float) -> str:
    if draw.textlength(text, font=font) <= width:
        return text
    while text and draw.textlength(text + "…", font=font) > width:
        text = text[:-1]
    return text.rstrip() + "…"


def _wrapped(draw, text: str, font, left: float, top: float, width: float, fill, *, max_lines: int) -> float:
    words, joiner = video_tools._wrap_units(str(text))
    lines, current = [], ""
    for word in words:
        candidate = f"{current}{joiner}{word}" if current else word
        if draw.textlength(candidate, font=font) <= width or not current:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = _fit(draw, lines[-1] + " …", font, width)
    height = font.size + 6 if hasattr(font, "size") else 20
    for number, line in enumerate(lines):
        draw.text((left, top + number * height), line, font=font, fill=fill)
    return top + len(lines) * height


# ---------------------------------------------------------------------------
# Encoding
# ---------------------------------------------------------------------------


class ClipReader:
    """Decode an AI motion shot frame by frame, fitted to the stage."""

    def __init__(self, ffmpeg: str, path: Path, fps: int) -> None:
        size = f"{STAGE_W}:{STAGE_H}"
        color = "0x{:02x}{:02x}{:02x}".format(*BOARD)
        self._process = subprocess.Popen(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(path), "-an",
                "-vf", (
                    f"setpts={MOTION_SLOWDOWN}*PTS,fps={fps},"
                    f"scale={size}:force_original_aspect_ratio=decrease,"
                    f"pad={size}:(ow-iw)/2:(oh-ih)/2:color={color}"
                ),
                "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
            ],
            stdout=subprocess.PIPE,
        )
        self.last = None

    def next(self):
        from PIL import Image

        size = STAGE_W * STAGE_H * 3
        data = self._process.stdout.read(size) if self._process.stdout else b""
        if len(data) == size:
            self.last = Image.frombytes("RGB", (STAGE_W, STAGE_H), data)
        return self.last

    def close(self) -> None:
        if self._process.stdout:
            self._process.stdout.close()
        self._process.kill()
        self._process.wait()


def encode_frames(scene: Scene, shots: list[Shot], output: Path, ffmpeg: str) -> None:
    from PIL import Image, ImageDraw

    fps = max(12, settings.student_video_fps)
    process = subprocess.Popen(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{FRAME_W}x{FRAME_H}", "-r", str(fps), "-i", "-",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", str(output),
        ],
        stdin=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    camera = FULL
    try:
        for shot in shots:
            start_camera = camera
            reader = ClipReader(ffmpeg, shot.clip, fps) if shot.clip is not None else None
            clip_end = 0.0
            if reader is not None:
                clip_end = shot.duration if shot.kind == "intro" else max(0.0, min(shot.clip_seconds, shot.duration - 2.6))
                start_camera = FULL
            frames = max(1, round(shot.duration * fps))
            try:
                for number in range(frames):
                    t = number / fps
                    frame = scene.background.copy()
                    frame_camera: Camera | None
                    if reader is not None and t < clip_end:
                        clip_frame = reader.next()
                        frame.paste(clip_frame, (STAGE[0], STAGE[1]))
                        _motion_chip(ImageDraw.Draw(frame), scene.fonts)
                        frame_camera = None
                    else:
                        local = t - clip_end
                        camera, fade = camera_at(shot, local, scene, start_camera, shot.duration - clip_end)
                        view = board_view(scene, camera, shot.part, fade, show_all=shot.kind == "recap")
                        if reader is not None and reader.last is not None and local < 0.4:
                            # Cross-fade from the last motion frame into the labelled tour.
                            flat = Image.new("RGB", (STAGE_W, STAGE_H), BOARD)
                            flat.paste(view, (0, 0))
                            view = Image.blend(reader.last, flat, local / 0.4)
                            frame.paste(view, (STAGE[0], STAGE[1]))
                        else:
                            place_on_frame(frame, view, camera)
                        frame_camera = camera
                    draw_panel(frame, scene, shot, t, frame_camera)
                    draw_caption(frame, scene, shot, t)
                    process.stdin.write(frame.tobytes())
            finally:
                if reader is not None:
                    reader.close()
        process.stdin.close()
        stderr = process.stderr.read().decode("utf-8", errors="replace") if process.stderr else ""
        if process.wait() != 0:
            raise RuntimeError(f"Video encoder failed: {stderr[-600:]}")
    except BrokenPipeError as exc:
        stderr = process.stderr.read().decode("utf-8", errors="replace") if process.stderr else ""
        raise RuntimeError(f"Video encoder stopped early: {stderr[-600:]}") from exc
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


def _motion_chip(draw, fonts) -> None:
    text = T("AI motion shot")
    width = draw.textlength(text, font=fonts["small"])
    left, top = STAGE[0] + 14, STAGE[1] + 14
    draw.rounded_rectangle((left, top, left + width + 24, top + 30), radius=15, fill=(4, 14, 26))
    draw.text((left + 12, top + 5), text, font=fonts["small"], fill=WHITE)


def build_audio(shots: list[Shot], output: Path, ffmpeg: str) -> None:
    """Join the narration of every shot, each padded with silence to its shot length."""
    inputs, filters = [], []
    for index, shot in enumerate(shots):
        inputs += ["-i", str(shot.audio)]
        filters.append(
            f"[{index}:a]aresample=44100,aformat=sample_fmts=s16:channel_layouts=mono,"
            f"apad=whole_dur={shot.duration:.3f},atrim=0:{shot.duration:.3f}[a{index}]"
        )
    joined = "".join(f"[a{index}]" for index in range(len(shots)))
    filters.append(f"{joined}concat=n={len(shots)}:v=0:a=1[out]")
    video_tools._run_ffmpeg(
        ffmpeg, *inputs, "-filter_complex", ";".join(filters), "-map", "[out]", "-c:a", "pcm_s16le", str(output)
    )


def _global_captions(shots: list[Shot]) -> list[tuple[float, float, str]]:
    entries, offset = [], 0.0
    for shot in shots:
        entries += [(offset + start, offset + end, text) for start, end, text in shot.captions]
        offset += shot.duration
    return entries
