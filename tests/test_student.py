"""Three sign-ins (student, teacher, researcher) and the student picture explainer."""

import base64
import io
import json
import math
import struct
import wave
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.agents import image_explainer
from app.artifacts import image_video, omni
from app.core.config import settings
from app.main import app


def login(client: TestClient, email: str, portal: str):
    requested = client.post("/api/auth/request-otp", json={"email": email, "portal": portal})
    if requested.status_code != 200:
        return requested
    return client.post(
        "/api/auth/verify",
        json={"email": email, "otp": requested.json()["dev_otp"], "portal": portal},
    )


def picture_bytes(kind: str = "PNG") -> bytes:
    image = Image.new("RGB", (640, 480), "white")
    draw = ImageDraw.Draw(image)
    draw.ellipse((60, 60, 280, 260), fill="#e07a5f")
    draw.rectangle((360, 60, 580, 240), fill="#3d85c6")
    draw.polygon([(120, 440), (220, 300), (320, 440)], fill="#81b29a")
    buffer = io.BytesIO()
    image.save(buffer, format=kind)
    return buffer.getvalue()


def fake_narration(text: str, path: Path) -> None:
    rate = 16000
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(rate)
        audio.writeframes(
            b"".join(struct.pack("<h", int(6000 * math.sin(2 * math.pi * 220 * i / rate))) for i in range(rate))
        )


@pytest.fixture
def quick_video(monkeypatch):
    monkeypatch.setattr(image_video, "narrate", fake_narration)
    monkeypatch.setattr(settings, "student_video_fps", 12)
    monkeypatch.setattr(settings, "gemini_api_key", None)


# ---------------------------------------------------------------------------
# Sign-in and access
# ---------------------------------------------------------------------------


def test_student_signs_in_to_a_private_workspace() -> None:
    with TestClient(app) as client:
        verified = login(client, "riya.student@gmail.com", "student")
        assert verified.status_code == 200
        assert verified.json()["role"] == "student"
        me = client.get("/api/auth/me").json()
        assert me["role"] == "student"
        assert me["tenant_id"].startswith("student-")  # not shared with other gmail.com users

        # Teacher and researcher tools are closed to student accounts (study packs are open:
        # see tests/test_student_study.py).
        # Students see only their own knowledge base, and cannot upload course materials.
        assert client.get("/api/documents").json() == []
        upload = client.post("/api/documents", data={"collection": "previous_notes"},
                             files={"file": ("n.txt", b"notes", "text/plain")})
        assert upload.status_code == 422
        assert client.post("/api/agents/research", json={"manuscript_document_id": "x"}).status_code == 403
        assert client.get("/api/jobs").json() == []


def test_account_kinds_cannot_be_mixed_but_teacher_and_researcher_share_one() -> None:
    with TestClient(app) as client:
        assert login(client, "arun.student@example.org", "student").status_code == 200
        client.post("/api/auth/logout")
        refused = client.post(
            "/api/auth/request-otp", json={"email": "arun.student@example.org", "portal": "teacher"}
        )
        assert refused.status_code == 403
        assert "student account" in refused.json()["detail"]

        assert login(client, "dr.bose@college.edu", "teacher").status_code == 200
        client.post("/api/auth/logout")
        as_researcher = login(client, "dr.bose@college.edu", "researcher")
        assert as_researcher.status_code == 200
        assert as_researcher.json()["role"] == "professor"
        client.post("/api/auth/logout")
        assert login(client, "dr.bose@college.edu", "student").status_code == 403


def test_teachers_can_use_the_picture_explainer_too(quick_video) -> None:
    with TestClient(app) as client:
        login(client, "teacher.pictures@college.edu", "teacher")
        response = client.post(
            "/api/agents/image-explainer",
            files={"image": ("map.png", picture_bytes(), "image/png")},
            data={"prompt": "Explain this map", "length": "short"},
        )
        assert response.status_code == 200, response.text
        job = client.get(f"/api/jobs/{response.json()['job_id']}").json()
        assert job["status"] == "completed"
        assert any(item["id"] == job["job_id"] for item in client.get("/api/jobs").json())


# ---------------------------------------------------------------------------
# Picture explainer end to end
# ---------------------------------------------------------------------------


def test_student_gets_a_narrated_picture_video(quick_video) -> None:
    with TestClient(app) as client:
        login(client, "meera.student@school.in", "student")
        queued = client.post(
            "/api/agents/image-explainer",
            files={"image": ("heart.png", picture_bytes(), "image/png")},
            data={"prompt": "Explain each part", "mode": "camera", "length": "short"},
        )
        assert queued.status_code == 200, queued.text
        job = client.get(f"/api/jobs/{queued.json()['job_id']}").json()
        assert job["status"] == "completed", job
        assert job["warning"] is None
        assert job["result"]["parts"] and all("box" in part for part in job["result"]["parts"])
        videos = [artifact for artifact in job["artifacts"] if artifact["type"] == "mp4"]
        assert len(videos) == 1

        played = client.get(f"/api/artifacts/{videos[0]['id']}?inline=true")
        assert played.status_code == 200
        assert played.headers["content-disposition"].startswith("inline")
        assert len(played.content) > 10_000
        downloaded = client.get(f"/api/artifacts/{videos[0]['id']}")
        assert downloaded.headers["content-disposition"].startswith("attachment")

        picture = client.get(f"/api/images/{job['request']['image_document_id']}")
        assert picture.status_code == 200 and picture.headers["content-type"] == "image/png"
        listed = client.get("/api/jobs").json()
        assert listed and {item["agent_type"] for item in listed} == {"image_explainer"}

    # Another account from the same school domain sees nothing of it.
    with TestClient(app) as other:
        login(other, "principal@school.in", "teacher")
        assert other.get(f"/api/jobs/{queued.json()['job_id']}").status_code == 404
        assert other.get(f"/api/images/{job['request']['image_document_id']}").status_code == 404


def test_motion_mode_without_billing_falls_back_to_the_camera_tour(quick_video) -> None:
    with TestClient(app) as client:
        login(client, "kabir.student@school.in", "student")
        queued = client.post(
            "/api/agents/image-explainer",
            files={"image": ("map.jpg", picture_bytes("JPEG"), "image/jpeg")},
            data={"prompt": "Tell me about this map", "mode": "motion", "length": "short"},
        )
        job = client.get(f"/api/jobs/{queued.json()['job_id']}").json()
        assert job["status"] == "completed"
        assert "3D camera tour" in job["warning"]
        assert any(artifact["type"] == "mp4" for artifact in job["artifacts"])


def test_motion_shots_are_used_when_gemini_makes_them(quick_video, monkeypatch, tmp_path) -> None:
    from app.artifacts import video as video_tools

    ffmpeg = video_tools._ffmpeg_executable()
    sample = tmp_path / "sample.mp4"
    video_tools._run_ffmpeg(
        ffmpeg, "-f", "lavfi", "-i", "testsrc=size=640x360:rate=12:duration=2",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(sample),
    )
    calls = []

    def fake_shot(image_jpeg, prompt, path, *, deadline):
        calls.append(prompt)
        assert image_jpeg[:2] == b"\xff\xd8"
        path.write_bytes(sample.read_bytes())
        return path

    monkeypatch.setattr(settings, "gemini_api_key", "test-key")
    monkeypatch.setattr(settings, "student_video_max_motion_clips", 2)
    monkeypatch.setattr(omni, "generate_shot", fake_shot)
    analysis = image_explainer.clean_analysis(image_explainer.mock_analysis("q", max_parts=3), max_parts=3)
    source = tmp_path / "picture.png"
    source.write_bytes(picture_bytes())
    prepared = image_explainer.prepare_image(source, tmp_path / "work")
    output, warning = image_video.create_image_explainer_video(
        analysis, prepared, tmp_path / "out.mp4", mode="motion"
    )
    assert warning is None
    assert len(calls) == 2  # the opening orbit and the first part
    assert output.stat().st_size > 10_000


def test_unreadable_upload_is_rejected() -> None:
    with TestClient(app) as client:
        login(client, "sam.student@school.in", "student")
        wrong_type = client.post(
            "/api/agents/image-explainer", files={"image": ("notes.pdf", b"%PDF-1.4", "application/pdf")}
        )
        assert wrong_type.status_code == 415
        broken = client.post(
            "/api/agents/image-explainer", files={"image": ("photo.png", b"not a picture", "image/png")}
        )
        assert broken.status_code == 422


# ---------------------------------------------------------------------------
# Units
# ---------------------------------------------------------------------------


def test_outline_boxes_are_repaired_and_unusable_pictures_explained() -> None:
    assert image_explainer.normalize_box({"x_min": 900, "y_min": -20, "x_max": 100, "y_max": 1300}) == {
        "x_min": 100, "y_min": 0, "x_max": 900, "y_max": 1000,
    }
    thin = image_explainer.normalize_box({"x_min": 500, "y_min": 100, "x_max": 502, "y_max": 400})
    assert thin["x_max"] - thin["x_min"] >= image_explainer.MIN_BOX
    assert image_explainer.normalize_box({"x_min": "a"}) is None
    with pytest.raises(image_explainer.ExplainerError, match="too blurry"):
        image_explainer.clean_analysis({"can_explain": False, "problem": "The picture is too blurry."}, max_parts=4)
    with pytest.raises(image_explainer.ExplainerError):
        image_explainer.clean_analysis({"can_explain": True, "parts": []}, max_parts=4)


def test_perspective_maps_the_turned_board_back_to_the_picture() -> None:
    quad = image_video.perspective_quad(8, 4)
    corners = [(0, 0), (image_video.STAGE_W, 0), (image_video.STAGE_W, image_video.STAGE_H), (0, image_video.STAGE_H)]
    a, b, c, d, e, f, g, h = image_video.perspective_coefficients(quad, corners)
    for (x, y), (u, v) in zip(quad, corners, strict=True):
        w = g * x + h * y + 1
        assert abs((a * x + b * y + c) / w - u) < 1e-6
        assert abs((d * x + e * y + f) / w - v) < 1e-6
    # Turning the board makes its near edge taller than its far edge.
    assert (quad[2][1] - quad[1][1]) != pytest.approx(quad[3][1] - quad[0][1])


def test_camera_frames_each_part_inside_the_board() -> None:
    camera = image_video.camera_for_box((100, 100, 300, 260))
    x0, y0, x1, y1 = camera.view()
    assert x0 <= 100 and y0 <= 100 and x1 >= 300 and y1 >= 260
    assert x0 >= 0 and y0 >= 0 and x1 <= image_video.WORLD_W and y1 <= image_video.WORLD_H
    mid = image_video.blend_camera(image_video.FULL, camera, 0.5)
    assert 1.0 <= mid.zoom <= image_video.MAX_ZOOM


def test_omni_reads_inline_video_and_reports_missing_billing(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(settings, "gemini_api_key", "test-key")
    monkeypatch.setattr(settings, "omni_poll_interval_seconds", 1)
    clip = b"\x00\x00\x00\x18ftypmp42" + b"0" * 4000
    responses = [
        {"id": "abc", "status": "in_progress"},
        {"id": "abc", "status": "completed", "steps": [
            {"type": "model_output", "content": [{"type": "video", "mime_type": "video/mp4",
                                                  "data": base64.b64encode(clip).decode()}]}]},
    ]
    sent = []

    def fake_call(url, *, body=None):
        sent.append((url, body))
        return responses.pop(0)

    monkeypatch.setattr(omni, "_call", fake_call)
    monkeypatch.setattr(omni.time, "sleep", lambda _: None)
    path = omni.generate_shot(b"\xff\xd8jpeg", "Slow orbit", tmp_path / "shot.mp4", deadline=10**12)
    assert path.read_bytes() == clip
    assert sent[0][1]["model"] == settings.omni_model
    assert sent[0][1]["generation_config"]["video_config"]["task"] == "image_to_video"
    assert sent[1][0].endswith("/interactions/abc")

    import urllib.error

    def refused(url, *, body=None):
        raise urllib.error.HTTPError(url, 403, "Forbidden", {}, io.BytesIO(b'{"error": "billing"}'))

    monkeypatch.setattr(omni, "_call", refused)
    with pytest.raises(omni.MotionUnavailable, match="billing"):
        omni.generate_shot(b"\xff\xd8jpeg", "Slow orbit", tmp_path / "shot2.mp4", deadline=10**12)


def test_gemini_outlines_replace_approximate_boxes(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(settings, "gemini_api_key", "test-key")
    source = tmp_path / "picture.png"
    source.write_bytes(picture_bytes())
    prepared = image_explainer.prepare_image(source, tmp_path / "work")
    analysis = image_explainer.clean_analysis(image_explainer.mock_analysis("q", max_parts=2), max_parts=2)
    answer = {"candidates": [{"content": {"parts": [{"text": json.dumps([{"index": 1, "box_2d": [100, 600, 300, 900]}])}]}}]}

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

    monkeypatch.setattr(
        image_explainer.urllib.request, "urlopen",
        lambda request, timeout=60: Response(json.dumps(answer).encode()),
    )
    refined = image_explainer.refine_boxes(prepared, analysis)
    assert refined["parts"][0]["box"] == analysis["parts"][0]["box"]
    assert refined["parts"][1]["box"] == {"x_min": 600, "y_min": 100, "x_max": 900, "y_max": 300}


def test_frontend_offers_three_sign_ins_and_the_student_explainer() -> None:
    with TestClient(app) as client:
        page = client.get("/").text
        script = client.get("/static/app.js").text
    for portal in ("student", "teacher", "researcher"):
        assert f'name="portal" value="{portal}"' in page
    assert 'id="explain-form"' in page and 'name="explain-mode" value="motion"' in page
    assert "/api/agents/image-explainer" in script and "portal: currentPortal()" in script
