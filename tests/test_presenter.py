"""Lesson-video presenter, AI-voice notice, end credit and lesson figures in the video."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
from PIL import Image

from app.artifacts import presenter
from app.artifacts import video as video_module
from app.artifacts.video import VideoScene, _figure_issues, _plan_to_scenes, render_scene_stages


def write_speech(path: Path, seconds: float = 4.0, rate: int = 16000) -> Path:
    t = np.arange(int(rate * seconds)) / rate
    envelope = (np.sin(2 * np.pi * 3 * t) > 0).astype(float) * (t < seconds - 1)  # syllables, then silence
    samples = (0.5 * np.sin(2 * np.pi * 200 * t) * envelope * 32767).astype("<i2")
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(rate)
        audio.writeframes(samples.tobytes())
    return path


def test_presenter_pictures_differ_by_mouth_and_eyes(tmp_path: Path) -> None:
    faces = presenter.presenter_images(tmp_path)
    pictures = [Image.open(path).convert("RGBA") for path in (faces.closed, faces.open, faces.blink)]
    assert all(p.size == (presenter.BADGE_SIZE, presenter.BADGE_SIZE) for p in pictures)
    assert pictures[0].getpixel((2, 2))[3] == 0  # round badge, transparent corners
    assert pictures[0].tobytes() != pictures[1].tobytes() != pictures[2].tobytes()


def test_mouth_moves_only_while_speaking(tmp_path: Path) -> None:
    intervals = presenter.speech_intervals(write_speech(tmp_path / "a.wav"), tempo=1.0)
    assert intervals and all(end <= 3.1 for _, end in intervals)  # closed in the final silent second
    assert len(intervals) >= 4  # opens and closes, not one long block
    faster = presenter.speech_intervals(tmp_path / "a.wav", tempo=1.1)
    assert faster[-1][1] < intervals[-1][1]  # follows the sped-up narration
    expression = presenter.enable_expression(intervals[:2])
    assert expression.startswith("between(t,") and "+" in expression
    assert presenter.enable_expression([]) == "0"


def test_scene_overlays_put_the_notice_first_and_the_credit_last(tmp_path: Path) -> None:
    faces = presenter.presenter_images(tmp_path / "faces")
    audio = write_speech(tmp_path / "a.wav")
    notice = presenter.label_image(tmp_path / "n.png", "Narrated with an AI voice")
    credit = presenter.label_image(tmp_path / "c.png", "Made with Kairoz Scholar Studio by Kairoz")
    first = video_module._scene_overlays(faces, audio, tempo=1.0, duration=8.0, index=1, total=3,
                                         notice=notice, credit=credit)
    middle = video_module._scene_overlays(faces, audio, tempo=1.0, duration=8.0, index=2, total=3,
                                          notice=notice, credit=credit)
    last = video_module._scene_overlays(None, audio, tempo=1.0, duration=8.0, index=3, total=3,
                                        notice=notice, credit=credit)
    assert [item[0] for item in first][-1] == notice
    assert notice not in [item[0] for item in middle] and credit not in [item[0] for item in middle]
    assert [item[0] for item in last] == [credit]


def test_no_spoken_ai_line_in_the_script_rules() -> None:
    rules = video_module._video_script_instructions() + video_module._video_review_instructions()
    assert "saying the voice is AI-generated" not in rules
    assert "lesson_figures" in rules and "figure_number" in rules
    scenes = video_module.build_teaching_video_scenes({"title": "Photosynthesis"})
    assert "AI-generated" not in scenes[0].narration


def test_figure_scenes_use_the_guide_pictures(tmp_path: Path) -> None:
    picture = tmp_path / "figure-1.png"
    Image.new("RGB", (2000, 900), "#333333").save(picture)
    figures = [{"number": 1, "part": 0, "kind": "bar_chart", "caption": "Sales", "png": str(picture)}]
    base = {"section": "S", "title": "T", "bullets": ["a", "b"], "visual_elements": ["a", "b"],
            "takeaway": "k", "narration": "n", "illustration": "", "animation": "", "cinematic": ""}
    plan = {"scenes": [{**base, "visual_type": "figure", "figure_number": 1},
                       {**base, "visual_type": "figure", "figure_number": 7},
                       {**base, "visual_type": "process", "figure_number": 0}]}
    issues = _figure_issues(plan, figures)
    assert len(issues) == 1 and "Scene 2" in issues[0]
    scenes = _plan_to_scenes(plan, figures)
    assert scenes[0].image_path == str(picture) and scenes[2].image_path == ""
    stages = render_scene_stages(scenes[0], tmp_path, index=2, total=3)
    with Image.open(stages[-1]) as frame:
        # The picture never reaches into the presenter's corner.
        corner = frame.crop((presenter.BADGE_POSITION[0] + 10, presenter.BADGE_POSITION[1] + 10, 1190, 560))
        assert min(corner.convert("L").getextrema()) > 200  # still the light card, not the picture
        middle = frame.getpixel((640, 330))
        assert middle[0] < 80  # the (dark) picture is shown


def test_frames_leave_room_for_the_presenter(tmp_path: Path) -> None:
    scene = VideoScene(section="S", title="Title", bullets=("a", "b"), narration="n",
                       visual_type="process", visual_elements=("One", "Two", "Three"),
                       takeaway="A short key idea.")
    final = render_scene_stages(scene, tmp_path, index=1, total=2)[-1]
    with Image.open(final) as frame:
        x, _y = presenter.BADGE_POSITION
        # The key-idea banner (dark) stops before the badge area.
        assert frame.getpixel((x + 60, 596))[0] > 200
        assert frame.getpixel((400, 596))[0] < 40
