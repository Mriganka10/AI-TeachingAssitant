"""The lesson's presenter: the same illustrated teacher who appears on the slides.

The presenter sits in a round badge in the corner of every video scene and talks: the mouth opens
while the narration is loud enough to be speech and closes in pauses, and the eyes blink now and
then. Three small pictures are drawn once per video (mouth closed, mouth open, eyes closed) and
switched by FFmpeg, so the character costs almost nothing to render.

The character is original: a teacher with dark hair, round glasses and a dark jacket, drawn from
simple shapes in the deck's colours.
"""

from __future__ import annotations

import wave
from dataclasses import dataclass
from pathlib import Path

SKIN = "#D9A27A"
HAIR = "#3B2F2A"
JACKET = "#10233F"
RING = "#FFFFFF"
BADGE_FILL = "#E7EEF7"
BADGE_SIZE = 132  # pixels in the 1280 x 720 frame
BADGE_POSITION = (1066, 506)  # top-left corner; the badge sits at the end of the key-idea banner


@dataclass(frozen=True)
class PresenterImages:
    closed: Path
    open: Path
    blink: Path


def draw_presenter(path: Path, *, mouth_open: bool = False, eyes_closed: bool = False,
                   accent: str = "#2B6DE8", size: int = BADGE_SIZE) -> Path:
    """One RGBA picture of the presenter's head and shoulders in a round badge."""
    from PIL import Image, ImageDraw

    scale = 4
    s = size * scale
    image = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    u = s / 100  # design units: the badge is 100 x 100

    draw.ellipse((0, 0, s - 1, s - 1), fill=accent)
    draw.ellipse((3 * u, 3 * u, 97 * u, 97 * u), fill=RING)
    draw.ellipse((6 * u, 6 * u, 94 * u, 94 * u), fill=BADGE_FILL)

    # Everything inside the badge is clipped to its circle.
    person = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    p = ImageDraw.Draw(person)
    p.rounded_rectangle((18 * u, 70 * u, 82 * u, 120 * u), radius=18 * u, fill=JACKET)  # shoulders
    p.polygon([(43 * u, 70 * u), (57 * u, 70 * u), (50 * u, 82 * u)], fill="#FFFFFF")  # shirt
    p.rectangle((44 * u, 58 * u, 56 * u, 72 * u), fill=SKIN)  # neck
    p.ellipse((28 * u, 10 * u, 72 * u, 48 * u), fill=HAIR)  # hair
    p.ellipse((31 * u, 18 * u, 69 * u, 66 * u), fill=SKIN)  # face
    p.ellipse((28 * u, 36 * u, 33 * u, 46 * u), fill=SKIN)  # ears
    p.ellipse((67 * u, 36 * u, 72 * u, 46 * u), fill=SKIN)
    line = max(2, round(1.6 * u))
    for left in (35, 51):  # glasses
        p.ellipse((left * u, 35 * u, (left + 14) * u, 47 * u), outline=HAIR, width=line)
    p.line((49 * u, 40 * u, 51 * u, 40 * u), fill=HAIR, width=line)
    for cx in (42, 58):  # eyes
        if eyes_closed:
            p.line(((cx - 3) * u, 42 * u, (cx + 3) * u, 42 * u), fill=HAIR, width=line)
        else:
            p.ellipse(((cx - 2) * u, 39.5 * u, (cx + 2) * u, 44 * u), fill=HAIR)
    if mouth_open:
        p.ellipse((45 * u, 53 * u, 55 * u, 60 * u), fill="#6B2E22")
        p.ellipse((47 * u, 57 * u, 53 * u, 59.5 * u), fill="#C96B5A")  # tongue
    else:
        p.arc((43 * u, 49 * u, 57 * u, 58 * u), start=20, end=160, fill="#7A3E2A", width=line)
    mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(mask).ellipse((6 * u, 6 * u, 94 * u, 94 * u), fill=255)
    image.alpha_composite(Image.composite(person, Image.new("RGBA", (s, s), (0, 0, 0, 0)), mask))
    image = image.resize((size, size), Image.Resampling.LANCZOS)
    image.save(path, format="PNG")
    return path


def presenter_images(folder: Path, *, accent: str = "#2B6DE8") -> PresenterImages:
    folder.mkdir(parents=True, exist_ok=True)
    return PresenterImages(
        closed=draw_presenter(folder / "presenter-closed.png", accent=accent),
        open=draw_presenter(folder / "presenter-open.png", mouth_open=True, accent=accent),
        blink=draw_presenter(folder / "presenter-blink.png", eyes_closed=True, accent=accent),
    )


def speech_intervals(wav_path: Path, *, tempo: float = 1.0, window: float = 0.08,
                     limit: int = 120) -> list[tuple[float, float]]:
    """When the mouth should be open: windows where the narration is loud, in output seconds.

    Short gaps are bridged so the mouth moves in syllable-sized steps rather than flickering, and
    the list is capped so the FFmpeg expression stays small."""
    import numpy as np

    with wave.open(str(wav_path), "rb") as audio:
        channels, width, rate = audio.getnchannels(), audio.getsampwidth(), audio.getframerate()
        raw = audio.readframes(audio.getnframes())
    if width != 2 or not raw:
        return []
    samples = np.frombuffer(raw, dtype="<i2").astype(np.float32)
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    step = max(1, int(rate * window))
    count = len(samples) // step
    if count == 0:
        return []
    levels = np.sqrt(np.mean(samples[: count * step].reshape(count, step) ** 2, axis=1))
    loud = float(np.percentile(levels, 90)) or 1.0
    open_windows = levels > loud * 0.35
    # Alternate inside long loud stretches so the mouth opens and closes like speech.
    intervals: list[tuple[float, float]] = []
    index = 0
    while index < count:
        if open_windows[index]:
            start = index
            while index < count and open_windows[index]:
                index += 1
            run = index - start
            position = start
            while position < start + run:
                length = min(2, start + run - position)
                intervals.append((position * window / tempo, (position + length) * window / tempo))
                position += length + 1  # one closed window between openings
        index += 1
    while len(intervals) > limit:  # merge the closest neighbours
        gaps = [intervals[i + 1][0] - intervals[i][1] for i in range(len(intervals) - 1)]
        i = gaps.index(min(gaps))
        intervals[i: i + 2] = [(intervals[i][0], intervals[i + 1][1])]
    return [(round(a, 3), round(b, 3)) for a, b in intervals]


def enable_expression(intervals: list[tuple[float, float]]) -> str:
    """An FFmpeg `enable` expression that is true inside any of the intervals."""
    if not intervals:
        return "0"
    return "+".join(f"between(t,{start:.3f},{end:.3f})" for start, end in intervals)


def label_image(path: Path, text: str, *, size: int = 15) -> Path:
    """A small rounded label (used for the AI-voice notice and the end credit)."""
    from PIL import Image, ImageDraw

    from app.artifacts.video import _font

    font = _font(size, bold=True)
    probe = ImageDraw.Draw(Image.new("RGBA", (8, 8)))
    left, top, right, bottom = probe.textbbox((0, 0), text, font=font)
    width, height = right - left + 28, max(28, bottom - top + 14)
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0, 0, width - 1, height - 1), radius=height // 2, fill=(16, 35, 63, 225),
                           outline=(120, 169, 255, 255), width=1)
    draw.text((14 - left, (height - (bottom - top)) / 2 - top), text, font=font, fill="#FFFFFF")
    image.save(path, format="PNG")
    return path
