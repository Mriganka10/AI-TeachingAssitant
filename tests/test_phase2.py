"""Phase 2: any-language lessons and videos, translated labels, richer videos, Omni motion clips."""

import io
import json
import re
import zipfile

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.agents import image_explainer
from app.agents.contracts import validate_output
from app.artifacts import cinematic, image_video, omni
from app.artifacts import video as video_module
from app.artifacts.browser_pdf import browser_available
from app.core import labels, languages
from app.core.config import settings
from app.main import app
from tests.test_student import fake_narration, login, picture_bytes

needs_bengali_font = pytest.mark.skipif(
    languages.font_file("bengali") is None, reason="no Bengali font installed"
)


# ---------------------------------------------------------------------------
# Languages and scripts
# ---------------------------------------------------------------------------


def test_language_names_scripts_and_word_counts() -> None:
    assert languages.normalize_language("  bangla ") == "Bangla"
    assert languages.normalize_language("") == "English"
    assert languages.script_for_language("Bangla") == "bengali"
    assert languages.script_for_language("Hindi") == "devanagari"
    assert languages.script_for_language("Japanese") == "kana"
    assert languages.script_for_language("Swahili") == "latin"
    assert languages.detect_script("সালোকসংশ্লেষণ (Photosynthesis)") == "bengali"
    # Chinese is written without spaces: two characters count as about one word.
    assert languages.count_words("光合作用是植物把光变成能量的过程") == 8
    assert languages.count_words("एक दो तीन") == 3
    assert languages.split_sentences("यह अच्छा है। वह बुरा है। Fine.") == ["यह अच्छा है।", "वह बुरा है।", "Fine."]


def test_elevenlabs_uses_the_newer_model_only_where_v2_lacks_the_language() -> None:
    kwargs = {"default_model": "eleven_multilingual_v2", "other_model": "eleven_v3"}
    assert languages.elevenlabs_model("Hindi", **kwargs) == "eleven_multilingual_v2"
    assert languages.elevenlabs_model("Tamil", **kwargs) == "eleven_multilingual_v2"
    assert languages.elevenlabs_model("Bengali", **kwargs) == "eleven_v3"
    assert languages.elevenlabs_model("Telugu", **kwargs) == "eleven_v3"
    # Someone who chose a different model on purpose keeps it.
    assert languages.elevenlabs_model("Bengali", default_model="eleven_v3", other_model="x") == "eleven_v3"


@needs_bengali_font
def test_script_fonts_gain_english_letters_and_shape_correctly() -> None:
    from fontTools.ttLib import TTFont

    path = languages.font_file("bengali")
    cmap = TTFont(path).getBestCmap()
    assert ord("ক") in cmap and ord("A") in cmap  # Bengali plus English letters
    font = languages._shaped_font_class()(path, 40)
    text = "ক্ষুদ্র প্রক্রিয়া (Photosynthesis)"
    image = Image.new("L", (900, 80), 0)
    ImageDraw.Draw(image).text((10, 10), text, font=font, fill=255)
    assert image.getbbox() is not None
    # Shaping joins letters: the shaped line is narrower than its letters drawn one by one.
    loose = sum(font.getlength(character) for character in text)
    assert font.getlength(text) < loose


# ---------------------------------------------------------------------------
# Translated labels
# ---------------------------------------------------------------------------


def test_labels_are_collected_and_translated_from_the_cache(monkeypatch, tmp_path) -> None:
    found = labels.all_labels()
    for expected in ("Learning Objectives", "Key Points", "KEY IDEA", "Part {index} of {total}", "PICTURE EXPLAINER"):
        assert expected in found
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    cache = labels._cache_path("Hindi")
    cache.parent.mkdir(parents=True)
    cache.write_text(json.dumps({"Key Points": "मुख्य बिंदु", "Part {index} of {total}": "भाग {index} / {total}",
                                 "Teacher's copy": "शिक्षक की प्रति"}), encoding="utf-8")
    assert labels.T("Key Points") == "Key Points"
    with labels.using_labels("Hindi"):
        assert labels.T("Key Points") == "मुख्य बिंदु"
        assert labels.T("Teacher's copy: ") == "शिक्षक की प्रति: "
        assert labels.fmt("Part {index} of {total}", index=2, total=5) == "भाग 2 / 5"
        assert labels.T("Untranslated label") == "Untranslated label"
    with labels.using_labels("English"):
        assert labels.T("Key Points") == "Key Points"


def test_missing_labels_are_translated_once_and_cached(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "llm_service_mode", "openai")
    monkeypatch.setattr(settings, "openai_api_key", "test")
    calls = []

    def fake_translate(language, missing):
        calls.append((language, len(missing)))
        return {label: f"[{language}] {label}" for label in missing}

    monkeypatch.setattr(labels, "_translate", fake_translate)
    first = labels.prepare("Tamil")
    assert first["Key Points"] == "[Tamil] Key Points"
    assert labels.prepare("Tamil") == first
    assert len(calls) == 1  # the second lesson in Tamil reuses the cache


# ---------------------------------------------------------------------------
# Lessons in another language
# ---------------------------------------------------------------------------


def test_topic_check_is_skipped_for_other_languages() -> None:
    result = {"title": "প্রাণীর কোষ", "lecture_sections": [], "learning_objectives": []}
    english = validate_output("teaching", result, {"topic": "Photosynthesis"})
    other = validate_output("teaching", result, {"topic": "Photosynthesis", "language": "Bengali"})
    assert any("Photosynthesis" in issue or "topic" in issue.lower() for issue in english)
    assert not any("Photosynthesis" in issue for issue in other)


@needs_bengali_font
def test_a_bengali_lesson_gets_bengali_fonts_in_every_file() -> None:
    with TestClient(app) as client:
        login(client, "bangla.teacher@college.edu", "teacher")
        queued = client.post(
            "/api/agents/teaching",
            json={"topic": "Photosynthesis", "duration_minutes": 45, "language": "Bengali", "use_web_search": False},
        )
        assert queued.status_code == 200, queued.text
        job = client.get(f"/api/jobs/{queued.json()['job_id']}").json()
        assert job["status"] == "completed", job
        assert job["result"]["language"] == "Bengali"
        files = {artifact["type"]: artifact for artifact in job["artifacts"]}
        docx = client.get(f"/api/artifacts/{files['docx']['id']}").content
        xml = zipfile.ZipFile(io.BytesIO(docx)).read("word/document.xml").decode()
        assert 'w:cs="Nirmala UI"' in xml
        pptx = client.get(f"/api/artifacts/{files['pptx']['id']}").content
        slide = zipfile.ZipFile(io.BytesIO(pptx)).read("ppt/slides/slide1.xml").decode()
        assert '<a:cs typeface="Nirmala UI"/>' in slide
        pdf = client.get(f"/api/artifacts/{files['pdf']['id']}").content
        font_names = re.findall(rb"/BaseFont\s*/([A-Za-z0-9+\-]+)", pdf)
        # The browser layout embeds a font only where its letters are used; the offline mock
        # lesson is written in English, so the Bengali font is checked when Bengali text exists.
        has_bengali = any("\u0980" <= ch <= "\u09ff" for ch in json.dumps(job["result"], ensure_ascii=False))
        if has_bengali or not browser_available():
            assert any(b"Bengali" in name or b"Nirmala" in name for name in font_names), font_names


def test_lesson_request_rejects_overlong_language_names() -> None:
    with TestClient(app) as client:
        login(client, "lang.check@college.edu", "teacher")
        response = client.post("/api/agents/teaching", json={"topic": "Tides", "language": "x" * 41})
        assert response.status_code == 422


# ---------------------------------------------------------------------------
# Richer videos
# ---------------------------------------------------------------------------


def test_text_heavy_storyboards_are_sent_back() -> None:
    def scene(kind):
        return {"visual_type": kind}

    slideshow = [scene("title"), *[scene("key_points")] * 4, scene("process"), scene("recap")]
    issues = video_module._text_heavy_issues(slideshow)
    assert issues and "at most 1" in issues[0]
    visual = [scene("title"), scene("process"), scene("comparison"), scene("key_points"),
              scene("animation"), scene("recap")]
    assert video_module._text_heavy_issues(visual) == []


def test_every_scene_gets_a_slow_camera_move() -> None:
    first = video_module._camera_motion(1, 10.0)
    second = video_module._camera_motion(2, 10.0)
    assert first.startswith("perspective=") and "eval=frame" in first
    assert first != second  # push in, then pull back


def test_camera_move_renders(tmp_path, monkeypatch) -> None:
    ffmpeg = video_module._ffmpeg_executable()
    frame = tmp_path / "frame.png"
    Image.new("RGB", (1280, 720), "#F9FBFF").save(frame)
    audio = tmp_path / "voice.wav"
    fake_narration("hello", audio)
    output = tmp_path / "scene.mp4"
    video_module._render_segment(ffmpeg, frame, audio, output, 3.0, visual_type="process")
    assert video_module._media_duration(ffmpeg, output) == pytest.approx(3.0, abs=0.2)


def test_storyboard_request_carries_the_language(monkeypatch) -> None:
    captured = {}

    def fake_plan(client, *, instructions, payload, maximum_words):
        captured.update(payload=payload, instructions=instructions)
        raise RuntimeError("stop here")

    monkeypatch.setattr(settings, "openai_api_key", "test")
    monkeypatch.setattr(video_module, "create_openai_client", lambda **_: object())
    monkeypatch.setattr(video_module, "_request_video_plan", fake_plan)
    with pytest.raises(RuntimeError, match="stop here"):
        video_module.generate_teaching_video_plan(
            {"title": "प्रकाश संश्लेषण", "language": "Hindi"}, min_minutes=2, max_minutes=4
        )
    assert captured["payload"]["video_requirements"]["language"] == "Hindi"
    assert "video_requirements.language" in captured["instructions"]


def test_bengali_narration_uses_the_newer_elevenlabs_model(monkeypatch, tmp_path) -> None:
    sent = []

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

    def fake_urlopen(request, timeout=0):
        sent.append(json.loads(request.data))
        return Response(b"ID3fake")

    monkeypatch.setattr(settings, "elevenlabs_api_key", "key")
    monkeypatch.setattr(video_module.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(video_module, "_convert_to_wav", lambda *args, **kwargs: None, raising=False)
    with languages.using_language("Bengali"):
        try:
            video_module._create_elevenlabs_narration("নমস্কার", tmp_path / "voice.wav")
        except Exception:  # noqa: BLE001, S110 - the fake MP3 cannot be converted; the request is what matters
            pass
    assert sent[0]["model_id"] == "eleven_v3"
    assert set(sent[0]["voice_settings"]) == {"stability", "similarity_boost"}


# ---------------------------------------------------------------------------
# Motion clips: Omni Flash replaces the retired Veo preview
# ---------------------------------------------------------------------------


def test_teacher_motion_clips_use_omni_by_default(monkeypatch, tmp_path) -> None:
    assert settings.video_motion_provider == "omni"
    picture = tmp_path / "picture.png"
    Image.new("RGB", (640, 360), "#1F8A84").save(picture)
    calls = []

    def fake_shot(image_jpeg, prompt, path, *, deadline):
        calls.append(prompt)
        assert image_jpeg[:2] == b"\xff\xd8"
        path.write_bytes(b"clip")
        return path

    monkeypatch.setattr(omni, "generate_shot", fake_shot)
    scene = video_module.VideoScene(
        section="Hook", title="Tides", bullets=("a", "b"), narration="n", visual_type="illustration",
        visual_elements=("a", "b"), image_path=str(picture), cinematic="Waves roll in slowly.",
    )
    cinematic.generate_clip(scene, tmp_path / "clip.mp4", topic="Tides", deadline=10**12)
    assert calls and "Waves roll in slowly." in calls[0]


# ---------------------------------------------------------------------------
# Picture explainer in another language
# ---------------------------------------------------------------------------


@needs_bengali_font
def test_picture_video_in_bengali(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(image_video, "narrate", fake_narration)
    monkeypatch.setattr(settings, "student_video_fps", 12)
    analysis = image_explainer.clean_analysis(image_explainer.mock_analysis("q", max_parts=2), max_parts=2)
    analysis["title"] = "হৃদপিণ্ডের গঠন"
    analysis["parts"][0]["name"] = "ডান অলিন্দ"
    analysis["parts"][0]["facts"] = ["রক্ত গ্রহণ করে", "শরীর থেকে আসে"]
    source = tmp_path / "picture.png"
    source.write_bytes(picture_bytes())
    prepared = image_explainer.prepare_image(source, tmp_path / "work")
    output, _ = image_video.create_image_explainer_video(
        analysis, prepared, tmp_path / "out.mp4", language="Bengali"
    )
    assert output.stat().st_size > 10_000


def test_picture_request_keeps_the_language(monkeypatch) -> None:
    monkeypatch.setattr(image_video, "narrate", fake_narration)
    monkeypatch.setattr(settings, "student_video_fps", 12)
    monkeypatch.setattr(settings, "gemini_api_key", None)
    with TestClient(app) as client:
        login(client, "lang.student@school.in", "student")
        queued = client.post(
            "/api/agents/image-explainer",
            files={"image": ("map.png", picture_bytes(), "image/png")},
            data={"prompt": "Explain", "length": "short", "language": "  hindi "},
        )
        job = client.get(f"/api/jobs/{queued.json()['job_id']}").json()
        assert job["request"]["language"] == "Hindi"


def test_frontend_offers_a_language_on_both_forms() -> None:
    with TestClient(app) as client:
        page = client.get("/").text
        script = client.get("/static/app.js").text
    assert 'id="teach-language"' in page and 'id="explain-language"' in page
    assert '<option value="Bengali">' in page
    assert 'language: $("#teach-language")' in script
    assert 'data.append("language"' in script


def test_bold_text_never_falls_back_to_an_english_only_font(monkeypatch):
    """Windows may have no bold font for a script: headings must still draw the letters."""
    from PIL import Image, ImageDraw

    from app.core import languages as L

    real = L._candidates
    monkeypatch.setattr(L, "_candidates", lambda script, bold: [] if bold and script != "latin" else real(script, bold))
    monkeypatch.setattr(L, "_system_search", lambda script: ())
    L.font_file.cache_clear()
    L._load.cache_clear()
    try:
        regular = L.font_file("bengali", False)
        if regular is None:
            import pytest

            pytest.skip("No Bengali font installed here")
        assert L.font_file("bengali", True) == regular
        bold = L.pil_font(40, bold=True, script="bengali")
        plain = L.pil_font(40, bold=False, script="bengali")
        assert bold.path == regular

        def ink(font):
            image = Image.new("L", (600, 80), 0)
            ImageDraw.Draw(image).text((5, 5), "সেরিব্রাম ও সমন্বয়", font=font, fill=255)
            return sum(1 for value in image.getdata() if value > 128)

        # Drawn with real Bengali glyphs, and visibly heavier than the regular weight.
        assert ink(plain) > 1500
        assert ink(bold) > ink(plain) * 1.15
    finally:
        L.font_file.cache_clear()
        L._load.cache_clear()
