"""Phase 6: 3D model upload, private access, point-and-ask and photo-to-3D."""

from __future__ import annotations

import base64
import io
import json
import struct

import pytest
from fastapi.testclient import TestClient

from app.api import models3d
from app.core.config import settings
from app.main import app
from tests.test_student import login, picture_bytes


def tiny_glb() -> bytes:
    gltf = json.dumps({"asset": {"version": "2.0"}, "scenes": [{"nodes": []}], "scene": 0}).encode()
    gltf += b" " * ((4 - len(gltf) % 4) % 4)
    body = struct.pack("<II", len(gltf), 0x4E4F534A) + gltf
    return b"glTF" + struct.pack("<II", 2, 12 + len(body)) + body


def tiny_stl() -> bytes:
    return b"solid t\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\nendloop\nendfacet\nendsolid t\n"


def snapshot() -> str:
    return "data:image/png;base64," + base64.b64encode(picture_bytes()).decode()


def upload(client, name, data):
    return client.post("/api/models", files={"file": (name, io.BytesIO(data), "application/octet-stream")})


def test_upload_checks_the_file_and_keeps_models_private() -> None:
    with TestClient(app) as client:
        login(client, "anatomy.teacher@college.edu", "teacher")
        assert client.get("/api/models/capabilities").json()["formats"] == [".glb", ".obj", ".stl"]
        glb = upload(client, "Skull.glb", tiny_glb())
        assert glb.status_code == 200, glb.text
        model = glb.json()
        assert model["format"] == "glb" and model["title"] == "Skull"
        assert upload(client, "part.stl", tiny_stl()).json()["format"] == "stl"
        assert upload(client, "fake.glb", b"not a model at all").status_code == 415
        assert upload(client, "scene.gltf", b"{}").status_code == 415
        assert upload(client, "virus.exe", b"MZ....").status_code == 415
        served = client.get(f"/api/models/{model['id']}/file")
        assert served.status_code == 200 and served.content[:4] == b"glTF"
        assert len(client.get("/api/models").json()) >= 2

    with TestClient(app) as other:
        login(other, "someone.else@college.edu", "teacher")
        assert other.get(f"/api/models/{model['id']}/file").status_code == 404
        assert other.delete(f"/api/models/{model['id']}").status_code == 404
        assert all(item["id"] != model["id"] for item in other.get("/api/models").json())


def test_point_and_ask_sends_the_view_and_part_name(monkeypatch) -> None:
    seen = {}

    def fake_call(**kwargs):
        seen.update(kwargs)
        return {"part_name": "Mandible", "explanation": "The lower jaw bone.", "facts": ["Only movable skull bone"],
                "confidence": "high"}, {}

    monkeypatch.setattr(models3d, "is_mock", lambda: False)
    monkeypatch.setattr(models3d, "structured_call", fake_call)
    with TestClient(app) as client:
        login(client, "riya.models@gmail.com", "student")
        model = upload(client, "head.glb", tiny_glb()).json()
        answer = client.post(f"/api/models/{model['id']}/ask",
                             json={"image": snapshot(), "part_hint": "Mandible", "language": "Bengali"})
        assert answer.status_code == 200, answer.text
        assert answer.json()["part_name"] == "Mandible"
        assert seen["task"]["model_part_name"] == "Mandible" and seen["task"]["language"] == "Bengali"
        assert len(seen["images"]) == 1
        # complete details: what it is, what it does, where it sits, facts
        assert {"explanation", "function", "location", "facts"} <= set(seen["schema"]["properties"])
        # a close-up of the spot is sent as a second picture
        client.post(f"/api/models/{model['id']}/ask", json={"image": snapshot(), "closeup": snapshot()})
        assert len(seen["images"]) == 2 and seen["task"]["model_part_name"] == ""
        # the part names in the file and what earlier answers said the model is go along as context
        client.post(f"/api/models/{model['id']}/ask", json={"image": snapshot(), "model_parts": ["Crankshaft", "Piston"],
                                                           "model_subject": "a car engine"})
        assert seen["task"]["part_names_in_file"] == ["Crankshaft", "Piston"]
        assert seen["task"]["model_subject_so_far"] == "a car engine"
        assert "model_subject" in seen["schema"]["properties"]
        bad = client.post(f"/api/models/{model['id']}/ask", json={"image": "data:image/png;base64,AAAA"})
        assert bad.status_code == 422


def test_photo_to_3d_is_off_without_a_key_and_stores_the_result(monkeypatch) -> None:
    with TestClient(app) as client:
        login(client, "photo.teacher@college.edu", "teacher")
        files = {"photo": ("heart.png", io.BytesIO(picture_bytes()), "image/png")}
        monkeypatch.setattr(settings, "stability_api_key", "")
        assert client.post("/api/models/from-photo", files=files).status_code == 503
        assert client.get("/api/models/capabilities").json()["photo_to_3d"] is False

        monkeypatch.setattr(settings, "stability_api_key", "sk-test")
        monkeypatch.setattr(models3d, "photo_to_glb", lambda image, mime: tiny_glb())
        files = {"photo": ("heart.png", io.BytesIO(picture_bytes()), "image/png")}
        made = client.post("/api/models/from-photo", files=files, data={"title": "Heart model"})
        assert made.status_code == 200, made.text
        assert made.json()["title"] == "Heart model" and made.json()["source"] == "photo"


@pytest.mark.parametrize("code,words", [(401, "key"), (402, "credits"), (429, "busy")])
def test_photo_to_3d_errors_are_explained(monkeypatch, code, words) -> None:
    import urllib.error

    def refused(*args, **kwargs):
        raise urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(b"{}"))

    monkeypatch.setattr(models3d.urllib.request, "urlopen", refused)
    with pytest.raises(models3d.HTTPException) as caught:
        models3d.photo_to_glb(b"abc", mime="image/png")
    assert words in caught.value.detail


def test_frontend_has_the_viewer_and_bundle() -> None:
    from pathlib import Path

    static = Path("app/static")
    page = (static / "index.html").read_text(encoding="utf-8")
    assert 'data-page="models"' in page and 'id="model-canvas"' in page and 'id="consent-dialog"' in page
    viewer = (static / "viewer3d.js").read_text(encoding="utf-8")
    assert "export function createViewer" in viewer and "./vendor/three-bundle.js" in viewer
    assert (static / "vendor" / "three-bundle.js").stat().st_size > 300_000
    assert (static / "vendor" / "THREE-LICENSE.txt").exists()
