"""Hand-drawn lesson videos: storyboard checks, layouts, highlights and the subject colour."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

from app.artifacts import illustrations
from app.artifacts import sketch_video as S
from app.core.config import settings


def scene(kind: str, chapter: int = 0, **fields) -> dict:
    base = {"kind": kind, "chapter": chapter, "heading": "Heading", "text": "A short line of text.",
            "highlights": [], "items": [], "big_value": "", "columns": [], "rows": [], "picture": "",
            "latex": [], "figure_number": 0, "narration": " ".join(["word"] * 40)}
    return {**base, **fields}


def item(label: str, detail: str = "", picture: str = "") -> dict:
    return {"label": label, "detail": detail, "picture": picture}


def good_plan() -> dict:
    return {
        "title": "Heart", "subtitle": "How blood moves",
        "chapters": [{"title": "Chambers", "subtitle": "Four rooms"}, {"title": "Valves", "subtitle": "One-way doors"}],
        "scenes": [
            scene("title", picture="a heart"), scene("agenda"),
            scene("question", text="Why does blood never flow backwards?", highlights=["flow backwards"]),
            scene("chapter", 1), scene("pair", 1, items=[item("Atria", "Receive blood.", "a"), item("Ventricles", "Pump blood.", "b")]),
            scene("big_fact", 1, big_value="4", text="Four chambers work as two pumps."),
            scene("chapter", 2), scene("timeline", 2, items=[item("Fill"), item("Squeeze"), item("Relax")]),
            scene("table", 2, columns=["Valve", "Between"], rows=[["Mitral", "Left atrium and ventricle"]]),
            scene("steps", 2, items=[item("Step one", "result"), item("Step two", "result")]),
            scene("formula", 2, latex=[r"Q = HR \times SV"]),
            scene("closing", text="What happens when a valve leaks?"),
        ],
    }


def test_a_good_storyboard_passes_and_broken_ones_are_explained() -> None:
    plan = good_plan()
    assert S.plan_issues(plan, minimum_words=100, maximum_words=2000, figures=[]) == []
    broken = good_plan()
    broken["scenes"][4]["items"] = broken["scenes"][4]["items"][:1]  # a pair with one side
    broken["scenes"].pop()  # no closing question
    broken["scenes"].append(scene("figure", 2, figure_number=9))
    issues = " ".join(S.plan_issues(broken, minimum_words=100, maximum_words=2000, figures=[]))
    assert "exactly two items" in issues and "closing question" in issues and "figure_number" in issues
    assert S.plan_issues(good_plan(), minimum_words=5000, maximum_words=9000, figures=[])


def test_every_kind_renders_builds_up_and_never_puts_text_in_pictures(monkeypatch, tmp_path: Path) -> None:
    prompts = []

    def fake_image(prompt, path, *, attempts=2, aspect_ratio="4:3"):
        prompts.append(prompt)
        Image.new("RGB", (800, 600), "white").save(path)
        return path

    monkeypatch.setattr(settings, "gemini_api_key", "test")
    monkeypatch.setattr(settings, "video_illustrations_enabled", True)
    monkeypatch.setattr(illustrations, "generate_image", fake_image)
    plan = good_plan()
    scenes = S.draw_pictures(S.scenes_from_plan(plan, []), tmp_path, topic="Heart", colour="warm red")
    assert prompts and all("no text" in prompt.casefold() and "warm red" in prompt for prompt in prompts)
    for index, item_scene in enumerate(scenes, start=1):
        frames = S.render_scene(item_scene, chapters=plan["chapters"], accent="#C8443A", workspace=tmp_path,
                                index=index, title="Heart")
        assert len(frames) >= 1
        with Image.open(frames[-1]) as final:
            assert final.size == S.VIDEO_SIZE
        if len(frames) > 1:  # each step adds something
            assert Image.open(frames[0]).tobytes() != Image.open(frames[-1]).tobytes()


def test_scenes_without_pictures_still_render(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(settings, "gemini_api_key", None)
    plan = good_plan()
    scenes = S.draw_pictures(S.scenes_from_plan(plan, []), tmp_path, topic="Heart", colour="red")
    assert all(not s.picture_path for s in scenes)
    for index, item_scene in enumerate(scenes, start=1):
        S.render_scene(item_scene, chapters=plan["chapters"], accent="#C8443A", workspace=tmp_path,
                       index=index, title="Heart")


def test_highlights_mark_whole_phrases_only() -> None:
    tokens = ["Why", "does", "blood", "never", "flow", "backwards?"]
    flags = S._marked(tokens, ["flow backwards"])
    assert flags == [False, False, False, False, True, True]
    assert S._marked(["flowing"], ["flow"]) == [False]
    image = Image.new("RGB", (800, 300), "white")
    bottom = S.rich_text(ImageDraw.Draw(image), "Why does blood never flow backwards?", (20, 20, 780, 280),
                         size=48, highlights=["flow backwards"])
    assert bottom > 20
    assert any(pixel == (252, 233, 166) for pixel in image.convert("RGB").getcolors(1_000_000) and [c for _, c in image.getcolors(1_000_000)])  # the highlighter colour


def test_each_subject_has_its_own_colour() -> None:
    assert S.subject_accent({"title": "Cardiac cycle", "overview": {"course": "MBBS"}})[1] == "warm red"
    assert S.subject_accent({"title": "Newton's laws of motion", "overview": {"course": "Physics"}})[1] == "clear blue"
    assert S.subject_accent({"title": "Something else"}) == S.DEFAULT_ACCENT


def test_sketches_lie_on_the_paper(tmp_path: Path) -> None:
    sketch = tmp_path / "s.png"
    picture = Image.new("RGB", (400, 400), "white")
    ImageDraw.Draw(picture).ellipse((100, 100, 300, 300), fill="black")
    picture.save(sketch)
    page = S.paper()
    assert S.paste_sketch(page, str(sketch), (0, 0, 400, 400))
    # White parts of the sketch let the grid show through (multiply), black stays black.
    assert page.getpixel((200, 200)) == (0, 0, 0)
    assert page.getpixel((10, 10)) == Image.new("RGB", (1, 1), S.PAPER).getpixel((0, 0))
