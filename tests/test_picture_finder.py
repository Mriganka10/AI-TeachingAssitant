"""Video reliability fixes and "Find a picture for me" in the picture explainer."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.agents import image_explainer, picture_finder
from app.artifacts import sketch_video, video
from app.core.config import settings
from app.main import app
from app.visuals import images
from tests.conftest import REAL_PICTURE_SEARCH
from tests.test_student import login, picture_bytes, quick_video  # noqa: F401 - fixture

# ---------------------------------------------------------------------------
# Lesson video scripts: a small overshoot is trimmed, a small shortfall is accepted
# ---------------------------------------------------------------------------


def sentence_narration(words: int) -> str:
    """Narration of about `words` words in 10-word sentences."""
    sentences, count = [], 0
    while count < words:
        sentences.append("Plants use light energy to make sugar from water and air.")
        count += 10
    return " ".join(sentences)


def sketch_plan(words_per_scene: int, scenes: int = 8) -> dict:
    middle = [{"kind": "points", "items": ["a", "b"], "narration": sentence_narration(words_per_scene)}
              for _ in range(scenes - 4)]
    return {
        "chapters": [],
        "scenes": [
            {"kind": "title", "narration": sentence_narration(words_per_scene)},
            {"kind": "agenda", "narration": sentence_narration(words_per_scene)},
            {"kind": "question", "narration": sentence_narration(words_per_scene)},
            *middle,
            {"kind": "closing", "narration": sentence_narration(words_per_scene)},
        ],
    }


def test_an_overshoot_like_740_of_724_words_is_trimmed() -> None:
    plan = sketch_plan(93)  # 8 scenes, 100 words each after rounding up = 800 words
    before = sketch_video.narration_words(plan)
    assert before > 724
    issues = sketch_video.plan_issues(plan, minimum_words=300, maximum_words=724, figures=[])
    assert issues and sketch_video.length_only(issues)
    trimmed = video._constrain_plan_narration(plan, maximum_words=724)
    assert sketch_video.narration_words(trimmed) <= 724
    assert not sketch_video.plan_issues(trimmed, minimum_words=300, maximum_words=724, figures=[])


@pytest.fixture
def scripted(monkeypatch):
    """generate_plan with a fake model that returns the plans given, in order."""
    monkeypatch.setattr(settings, "openai_api_key", "sk-test")
    monkeypatch.setattr(settings, "video_script_review_enabled", False)
    monkeypatch.setattr("app.agents.llm.create_openai_client", lambda **kwargs: object())
    monkeypatch.setattr(video, "_audience_video_package", lambda result: {"topic": "Photosynthesis"})

    def use(*plans):
        queue = list(plans)
        monkeypatch.setattr(sketch_video, "request_plan", lambda client, **kwargs: queue.pop(0))
    return use


def test_a_slightly_short_script_still_makes_the_video(scripted) -> None:
    # 1 to 5 minutes: at least about 128 words. 8 x 15 = 120 words is 94% of that.
    scripted(sketch_plan(15), sketch_plan(15))
    plan = sketch_video.generate_plan({"language": "English"}, min_minutes=1, max_minutes=5, figures=[])
    assert len(plan["scenes"]) == 8


def test_a_script_far_too_short_still_fails(scripted) -> None:
    scripted(sketch_plan(15, scenes=5), sketch_plan(15, scenes=5))
    with pytest.raises(RuntimeError, match="quality checks"):
        sketch_video.generate_plan({"language": "English"}, min_minutes=3, max_minutes=5, figures=[])


def test_a_broken_script_still_fails(scripted) -> None:
    broken = sketch_plan(40)
    broken["scenes"][0]["kind"] = "points"
    scripted(broken, broken)
    with pytest.raises(RuntimeError, match="title, agenda and question"):
        sketch_video.generate_plan({"language": "English"}, min_minutes=1, max_minutes=5, figures=[])


# ---------------------------------------------------------------------------
# Picture explainer: one retry when the AI reply is cut short
# ---------------------------------------------------------------------------


def test_a_cut_short_picture_explanation_is_retried(monkeypatch, tmp_path: Path) -> None:
    source = tmp_path / "p.png"
    source.write_bytes(picture_bytes())
    prepared = image_explainer.prepare_image(source, tmp_path / "work")
    monkeypatch.setattr(settings, "llm_service_mode", "openai")
    monkeypatch.setattr(settings, "openai_api_key", "sk-test")
    monkeypatch.setattr(settings, "gemini_api_key", None)
    calls = []

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("The picture explanation was cut short. Please try again.")
        return image_explainer.mock_analysis("Explain", max_parts=3), "gpt-test"

    monkeypatch.setattr(image_explainer, "_request_analysis", flaky)
    analysis, model = image_explainer.analyze_image(prepared, prompt="Explain", length="short")
    assert len(calls) == 2 and model == "gpt-test" and analysis["parts"]


# ---------------------------------------------------------------------------
# Find a picture for me
# ---------------------------------------------------------------------------


def fake_commons(monkeypatch, *, results=3, fail=False):
    def search(query, *, limit=8):
        if fail:
            raise OSError("network down")
        return [{"title": f"File {query} {n}.jpg", "url": f"https://upload.example/{query}/{n}.jpg",
                 "page": f"https://commons.wikimedia.org/wiki/File:{n}", "credit": f"Image: Author {n}, CC BY-SA 4.0, via Wikimedia Commons"}
                for n in range(results)]

    monkeypatch.setattr(images, "search_commons", search)
    if fail:
        monkeypatch.setattr(images, "search_openverse", search)
    monkeypatch.setattr(images, "_get_bytes", lambda url, limit=0: picture_bytes("JPEG"))


def test_finding_pictures_keeps_checked_open_pictures(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    fake_commons(monkeypatch, results=6)
    found = picture_finder.find_pictures("human brain anatomy")
    assert len(found) == picture_finder.MAX_RESULTS
    assert all(item["credit"].endswith("via Wikimedia Commons") for item in found)
    path, meta = picture_finder.load_found(found[0]["id"])
    assert path.exists() and meta["topic"] == "human brain anatomy"
    with pytest.raises(picture_finder.PictureSearchError):
        picture_finder.load_found("../../etc/passwd")

    # Pictures the AI check rejects are left out.
    monkeypatch.setattr(picture_finder, "_is_suitable", lambda path, topic: False)
    with pytest.raises(picture_finder.PictureSearchError, match="No clear"):
        picture_finder.find_pictures("human brain anatomy")


def test_search_problems_are_explained(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    fake_commons(monkeypatch, fail=True)
    with pytest.raises(picture_finder.PictureSearchError, match="could not be reached"):
        picture_finder.find_pictures("water cycle")
    monkeypatch.setattr(picture_finder, "search_queries", lambda topic: [])
    with pytest.raises(picture_finder.PictureSearchError, match="not something a picture can show"):
        picture_finder.find_pictures("happiness")


def test_find_a_picture_and_make_the_video(monkeypatch, tmp_path: Path, quick_video) -> None:  # noqa: F811
    fake_commons(monkeypatch)
    with TestClient(app) as client:
        login(client, "finder.student@gmail.com", "student")
        assert client.post("/api/pictures/search", json={"topic": "x"}).status_code == 422
        found = client.post("/api/pictures/search", json={"topic": "parts of a flower"})
        assert found.status_code == 200, found.text
        picture = found.json()["pictures"][0]
        preview = client.get(picture["preview_url"])
        assert preview.status_code == 200 and preview.headers["content-type"] == "image/jpeg"

        assert client.post("/api/agents/image-explainer", data={"mode": "camera"}).status_code == 422
        assert client.post("/api/agents/image-explainer", data={"picture_id": "0" * 24}).status_code == 404
        queued = client.post("/api/agents/image-explainer",
                             data={"picture_id": picture["id"], "mode": "camera", "length": "short"})
        assert queued.status_code == 200, queued.text
        job = client.get(f"/api/jobs/{queued.json()['job_id']}").json()
        assert job["status"] == "completed", job
        assert job["request"]["picture_credit"] == picture["credit"]
        assert job["request"]["prompt"] == "Explain parts of a flower part by part."
        assert job["result"]["picture_credit"] == picture["credit"]
        assert any(artifact["type"] == "mp4" for artifact in job["artifacts"])
        assert client.get(f"/api/images/{job['request']['image_document_id']}").status_code == 200

    with TestClient(app) as anonymous:
        assert anonymous.post("/api/pictures/search", json={"topic": "flower"}).status_code == 401


def test_the_credit_is_drawn_on_every_frame(tmp_path: Path) -> None:
    from app.artifacts import image_video

    source = tmp_path / "p.png"
    source.write_bytes(picture_bytes())
    prepared = image_explainer.prepare_image(source, tmp_path / "work")
    analysis = image_explainer.clean_analysis(image_explainer.mock_analysis("x", max_parts=3), max_parts=3)

    def strip(credit: str):
        scene = image_video.build_scene({**analysis, "picture_credit": credit} if credit else analysis, prepared.path)
        return scene.background.crop((700, 54, image_video.PANEL[2], image_video.STAGE[1])).tobytes()

    assert strip("Image: A. Author, CC BY-SA 4.0, via Wikimedia Commons") != strip("")


def test_the_page_offers_find_a_picture() -> None:
    page = Path("app/static/index.html").read_text(encoding="utf-8")
    script = Path("app/static/app.js").read_text(encoding="utf-8")
    assert 'value="find"' in page and 'id="find-topic"' in page and 'id="picture-credit"' in page
    assert "/api/pictures/search" in script and 'data.append("picture_id"' in script


# ---------------------------------------------------------------------------
# Wikimedia's standard thumbnail sizes (429 "Use thumbnail steps" since 2026)
# ---------------------------------------------------------------------------


def test_commons_is_asked_for_a_standard_thumbnail_width(monkeypatch) -> None:
    import urllib.parse

    asked: list[str] = []
    monkeypatch.setattr(images, "_get_json", lambda url: asked.append(url) or {"query": {"pages": {}}})
    images.search_commons("human heart diagram")
    width = urllib.parse.parse_qs(urllib.parse.urlparse(asked[0]).query)["iiurlwidth"][0]
    assert int(width) in {20, 40, 60, 120, 250, 330, 500, 960, 1280, 1920, 3840}


def test_a_busy_image_server_is_retried_once(monkeypatch) -> None:
    import io
    import urllib.error

    calls: list[int] = []

    class Reply(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_open(request, timeout):
        calls.append(1)
        if len(calls) == 1:
            raise urllib.error.HTTPError(request.full_url, 429, "Too Many Requests", {"Retry-After": "0"}, None)
        return Reply(b"picture")

    monkeypatch.setattr(images.urllib.request, "urlopen", fake_open)
    assert images._get_bytes("https://upload.wikimedia.org/x.jpg") == b"picture"
    assert len(calls) == 2


def test_blocked_downloads_say_so(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    fake_commons(monkeypatch, results=3)

    def refused(url, limit=0):
        raise OSError("HTTP Error 429: Use thumbnail steps")

    monkeypatch.setattr(images, "_get_bytes", refused)
    with pytest.raises(picture_finder.PictureSearchError, match="busy"):
        picture_finder.find_pictures("water cycle")


class _Reply(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_openverse_keeps_only_licences_that_allow_commercial_use(monkeypatch) -> None:
    data = {"results": [
        {"title": "Brain", "url": "https://live.staticflickr.com/1.jpg", "foreign_landing_url": "https://flickr.com/p/1",
         "creator": "Ann", "license": "by-sa", "license_version": "2.0", "source": "flickr", "width": 1200, "height": 900},
        {"title": "NC", "url": "https://x/2.jpg", "license": "by-nc", "width": 1200, "height": 900},
        {"title": "Tiny", "url": "https://x/3.jpg", "license": "cc0", "width": 100, "height": 90},
        {"title": "PD", "url": "https://x/4.jpg", "license": "pdm", "source": "smithsonian"},
    ]}
    sent = []
    monkeypatch.setattr(images.urllib.request, "urlopen",
                        lambda request, timeout=0: sent.append(request.full_url) or _Reply(json.dumps(data).encode()))
    found = REAL_PICTURE_SEARCH["openverse"]("brain")
    assert [item["title"] for item in found] == ["Brain", "PD"]
    assert found[0]["credit"] == "Image: Ann, CC BY-SA 2.0, via Flickr (Openverse)"
    assert "license=cc0%2Cpdm%2Cby%2Cby-sa" in sent[0]


def test_web_image_search_runs_only_with_a_key_and_credits_the_website(monkeypatch) -> None:
    search = REAL_PICTURE_SEARCH["web"]
    monkeypatch.setattr(settings, "brave_search_api_key", "")
    assert search("brain") == [] and not images.web_images_enabled()
    monkeypatch.setattr(settings, "brave_search_api_key", "key")
    data = {"results": [{"title": "Brain diagram", "url": "https://site.example/page", "source": "site.example",
                         "thumbnail": {"src": "https://imgs.search.brave.com/t.jpg"},
                         "properties": {"url": "https://site.example/brain.png", "width": 1600, "height": 1200}}]}
    headers = []
    monkeypatch.setattr(images.urllib.request, "urlopen",
                        lambda request, timeout=0: headers.append(request.headers) or _Reply(json.dumps(data).encode()))
    found = search("brain")
    assert found == [{"title": "Brain diagram", "url": "https://site.example/brain.png",
                      "fallback_url": "https://imgs.search.brave.com/t.jpg", "page": "https://site.example/page",
                      "credit": "Image: site.example", "source": "web"}]
    assert headers[0]["X-subscription-token"] == "key"


def test_results_from_several_sources_are_mixed(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    fake_commons(monkeypatch, results=1)
    monkeypatch.setattr(images, "search_openverse", lambda query, limit=8: [
        {"title": f"OV {n}", "url": f"https://ov.example/{query}/{n}.jpg", "page": "", "credit": "Image: B, CC0, via X (Openverse)",
         "source": "openverse"} for n in range(3)])
    found = picture_finder.find_pictures("human brain anatomy")
    assert len(found) == picture_finder.MAX_RESULTS
    assert found[0]["credit"].endswith("via Wikimedia Commons")  # Commons first, then the others in turn
    assert [item["source"] for item in found[1:]] == ["openverse"] * 3


def test_a_commons_error_reply_counts_as_unreachable(monkeypatch) -> None:
    monkeypatch.setattr(images, "_get_json", lambda url: {"error": {"code": "ratelimited", "info": "slow down"}})
    with pytest.raises(images.SearchUnavailable, match="ratelimited"):
        images.search_commons("brain")
