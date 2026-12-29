"""3D models: upload, view, point at any part and ask what it is; make a model from a photo.

Teachers, researchers and students can upload a 3D model (GLB, binary or ASCII STL, OBJ) and open
it in the browser viewer (three.js, served from this app). Tapping a part, or zooming into one,
sends a picture of the current view, with the spot marked, to the vision model, which names the
part and gives what it is, what it does, where it sits and a few facts, in the chosen language. "Make 3D from a photo" turns one photo into a textured GLB with Stability
AI's Stable Fast 3D (needs STABILITY_API_KEY; about 2 credits, roughly USD 0.02, per model).

Models are stored like other uploads (local disk or S3) as SourceDocument rows in the
"models_3d" collection, so no database migration is needed. Each person sees their own models.
"""

from __future__ import annotations

import base64
import tempfile
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.structured import (
    STRING,
    StructuredCallError,
    is_mock,
    strict_object,
    structured_call,
)
from app.core.audit import audit
from app.core.auth import CurrentUser, current_user, is_student
from app.core.config import settings
from app.core.database import get_db
from app.core.languages import normalize_language
from app.core.models import SourceDocument
from app.core.storage import checksum, storage
from app.core.usage import record_usage


def not_research_workspace(user: CurrentUser = Depends(current_user)) -> CurrentUser:
    """3D models are for teachers and students; the Research workspace does not have them."""
    if user.portal == "researcher" and not is_student(user.role):
        raise HTTPException(status_code=403, detail="3D models are in the Teaching workspace.")
    return user


router = APIRouter(prefix="/api/models", dependencies=[Depends(not_research_workspace)])

COLLECTION = "models_3d"
FORMATS = {".glb": "model/gltf-binary", ".stl": "model/stl", ".obj": "model/obj"}
STABILITY_URL = "https://api.stability.ai/v2beta/3d/stable-fast-3d"


def model_format(path: Path, suffix: str) -> str | None:
    """Check the file really is the format its name says (by its first bytes)."""
    with path.open("rb") as handle:
        head = handle.read(4096)
    if suffix == ".glb":
        return ".glb" if head[:4] == b"glTF" else None
    if suffix == ".stl":
        if head[:5].lower() == b"solid" and b"facet" in head.lower():
            return ".stl"
        size = path.stat().st_size
        if size >= 84:
            triangles = int.from_bytes(head[80:84], "little")
            if 84 + triangles * 50 == size:
                return ".stl"
        return None
    if suffix == ".obj":
        text = head.decode("utf-8", errors="ignore")
        return ".obj" if any(line.startswith(("v ", "f ", "o ", "g ")) for line in text.splitlines()) else None
    return None


def _serialize(doc: SourceDocument) -> dict:
    return {
        "id": doc.id,
        "title": Path(doc.filename).stem.replace("_", " ").replace("-", " ").strip() or "3D model",
        "filename": doc.filename,
        "format": Path(doc.filename).suffix.lower().lstrip("."),
        "size_bytes": doc.size_bytes,
        "uploaded_at": doc.created_at,
        "source": (doc.extracted_text or "upload")[:20],
    }


def _own_model(db: Session, model_id: str, user: CurrentUser) -> SourceDocument:
    doc = db.scalar(select(SourceDocument).where(
        SourceDocument.id == model_id,
        SourceDocument.tenant_id == user.tenant_id,
        SourceDocument.collection == COLLECTION,
        SourceDocument.uploaded_by == user.email,
    ))
    if not doc:
        raise HTTPException(status_code=404, detail="3D model not found.")
    return doc


def _store(db: Session, path: Path, *, user: CurrentUser, filename: str, source: str) -> SourceDocument:
    suffix = Path(filename).suffix.lower()
    doc = SourceDocument(
        tenant_id=user.tenant_id,
        uploaded_by=user.email,
        collection=COLLECTION,
        filename=Path(filename).name,
        content_type=FORMATS[suffix],
        size_bytes=path.stat().st_size,
        checksum_sha256=checksum(path),
        storage_uri="pending",
        extracted_text=source,  # "upload" or "photo": how the model was made
    )
    db.add(doc)
    db.flush()
    doc.storage_uri = storage.save(path, tenant_id=user.tenant_id, category="models3d", object_id=doc.id)
    db.commit()
    return doc


@router.get("/capabilities")
def capabilities(user: CurrentUser = Depends(current_user)):
    return {
        "formats": sorted(FORMATS),
        "max_mb": settings.model3d_max_mb,
        "photo_to_3d": bool(settings.stability_api_key),
    }


@router.get("")
def list_models(user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    docs = db.scalars(select(SourceDocument).where(
        SourceDocument.tenant_id == user.tenant_id,
        SourceDocument.collection == COLLECTION,
        SourceDocument.uploaded_by == user.email,
    ).order_by(SourceDocument.created_at.desc()))
    return [_serialize(doc) for doc in docs]


@router.post("")
async def upload_model(
    request: Request,
    file: UploadFile = File(...),
    user: CurrentUser = Depends(current_user),
    db: Session = Depends(get_db),
):
    suffix = Path(file.filename or "").suffix.lower()
    if suffix == ".gltf":
        raise HTTPException(status_code=415, detail="Please upload the model as a single .glb file "
                                                    "(a .gltf file needs its separate texture files).")
    if suffix not in FORMATS:
        raise HTTPException(status_code=415, detail="Upload a .glb, .stl or .obj 3D model.")
    limit = settings.model3d_max_mb * 1024 * 1024
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as temp:
        content = await file.read(limit + 1)
        if len(content) > limit:
            raise HTTPException(status_code=413, detail=f"The model is larger than {settings.model3d_max_mb} MB.")
        temp.write(content)
        path = Path(temp.name)
    try:
        if not model_format(path, suffix):
            raise HTTPException(status_code=415, detail="This file does not look like a valid 3D model.")
        doc = _store(db, path, user=user, filename=file.filename or f"model{suffix}", source="upload")
    finally:
        path.unlink(missing_ok=True)
    audit(db, tenant_id=user.tenant_id, actor_email=user.email, event_type="model3d.uploaded", status="success",
          request=request, entity_type="model3d", entity_id=doc.id, details={"filename": doc.filename})
    return _serialize(doc)


@router.get("/{model_id}/file")
def model_file(model_id: str, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    doc = _own_model(db, model_id, user)
    return FileResponse(storage.materialize(doc.storage_uri), media_type=doc.content_type or "application/octet-stream",
                        filename=doc.filename, content_disposition_type="inline")


@router.delete("/{model_id}")
def delete_model(model_id: str, request: Request, user: CurrentUser = Depends(current_user),
                 db: Session = Depends(get_db)):
    doc = _own_model(db, model_id, user)
    storage.delete(doc.storage_uri)
    db.delete(doc)
    db.commit()
    audit(db, tenant_id=user.tenant_id, actor_email=user.email, event_type="model3d.deleted", status="success",
          request=request, entity_type="model3d", entity_id=model_id, details={})
    return {"deleted": True}


# ---------------------------------------------------------------------------
# Point and ask
# ---------------------------------------------------------------------------

ASK_SCHEMA = strict_object({
    "model_subject": STRING,
    "part_name": STRING,
    "explanation": STRING,
    "function": STRING,
    "location": STRING,
    "facts": {"type": "array", "items": STRING},
    "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
})

ASK_SYSTEM = """
You are a patient teacher looking at a 3D model in a viewer. The model can be anything: a body or
an organ, an animal or plant, a machine or engine, a vehicle, a building, a molecule or crystal, a
cell, a landform or map, a sculpture or artefact, a product, a scan of a real object.

The first picture is the current view; a red marker with a white ring shows the exact spot the
learner tapped or zoomed into. The second picture, when there is one, is a close-up of the area
around the spot, with a thin red ring round the spot in its centre.

First decide what the whole model shows (model_subject), using the model's title, the part names
from its file and the pictures. If model_subject_so_far is given, that was decided earlier for this
same model: keep it unless the pictures clearly show otherwise, so the names stay consistent.

Then name the part or region exactly under the centre of the marker, as a textbook or manual for
that subject would (for example: the temple, the left atrium, the crankshaft, the rear wing, the
cornice, a carbon atom, the nucleus, a river delta), not a well-known part nearby. The part name
from the file, when given, is the name of the piece that was tapped: use it if it fits the
pictures, as files are often named carelessly. When it is empty, identify the spot from the
pictures alone. A single-piece model (a scan) has no part names; then name the region under the
marker.

Give its complete details for the learner's level, in plain words:
- explanation: what it is, in 2 to 4 sentences;
- function: what it does or why it matters, in 2 to 3 sentences (for a region of a sculpture or a
  landform: what it shows or how it formed);
- location: where it sits in the whole and what it connects to or works with, in 1 to 2 sentences;
- facts: up to four short, accurate facts that help it stick.
If you cannot tell what the spot is, say so honestly, give your best guess with confidence "low",
and suggest turning the model or zooming in for a clearer view. If the learner asks a question,
answer it about this part in explanation, and keep the other fields short. Write in the requested
language; keep standard scientific or technical names and give them in brackets when the language
is not English.
"""


class AskRequest(BaseModel):
    image: str = Field(min_length=100, max_length=6_000_000)  # data:image/jpeg;base64,...
    closeup: str = Field(default="", max_length=3_000_000)  # the area around the marker
    model_parts: list[str] = Field(default_factory=list, max_length=80)  # part names in the file
    model_subject: str = Field(default="", max_length=200)  # what earlier answers said the model shows
    part_hint: str = Field(default="", max_length=200)
    question: str = Field(default="", max_length=1000)
    level: str = Field(default="", max_length=200)
    language: str = Field(default="English", max_length=40)


def _jpeg(data_url: str) -> bytes:
    from io import BytesIO

    from PIL import Image

    encoded = data_url.split(",", 1)[1] if data_url.startswith("data:") else data_url
    try:
        raw = base64.b64decode(encoded, validate=True)
        with Image.open(BytesIO(raw)) as picture:
            picture = picture.convert("RGB")
            picture.thumbnail((1280, 1280))
            out = BytesIO()
            picture.save(out, format="JPEG", quality=88)
            return out.getvalue()
    except Exception as exc:
        raise HTTPException(status_code=422, detail="The view picture could not be read.") from exc


@router.post("/{model_id}/ask")
def ask_about_part(model_id: str, body: AskRequest, request: Request,
                   user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    doc = _own_model(db, model_id, user)
    picture = _jpeg(body.image)
    pictures = [picture] + ([_jpeg(body.closeup)] if len(body.closeup) >= 100 else [])
    task = {
        "model_title": _serialize(doc)["title"],
        "model_part_name": body.part_hint,
        "part_names_in_file": [name[:80] for name in body.model_parts[:60]],
        "model_subject_so_far": body.model_subject,
        "learner_question": body.question,
        "learner_level": body.level,
        "language": normalize_language(body.language),
    }
    if is_mock():
        answer = {"model_subject": body.model_subject or _serialize(doc)["title"], "part_name": body.part_hint or "Selected part",
                  "explanation": "Offline mode: the details appear when the server is connected.",
                  "function": "", "location": "", "facts": [], "confidence": "low"}
    else:
        try:
            answer, _ = structured_call(name="model_part", schema=ASK_SCHEMA, instructions=ASK_SYSTEM,
                                        task=task, images=pictures, max_output_tokens=3_000)
        except StructuredCallError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
    record_usage(db, user, "model_ask")
    audit(db, tenant_id=user.tenant_id, actor_email=user.email, event_type="model3d.asked", status="success",
          request=request, entity_type="model3d", entity_id=doc.id, details={"part": answer.get("part_name", "")[:80]})
    return answer


# ---------------------------------------------------------------------------
# Photo to 3D (Stability AI, Stable Fast 3D)
# ---------------------------------------------------------------------------


def _multipart(fields: dict[str, str], file_field: str, filename: str, data: bytes, mime: str) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    parts = []
    for name, value in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
                  f"Content-Type: {mime}\r\n\r\n").encode() + data + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def photo_to_glb(image: bytes, *, mime: str) -> bytes:
    """Send one photo to Stable Fast 3D; return the GLB bytes."""
    body, content_type = _multipart({"texture_resolution": "1024", "foreground_ratio": "0.85"},
                                    "image", "photo.png" if mime == "image/png" else "photo.jpg", image, mime)
    request = urllib.request.Request(STABILITY_URL, data=body, method="POST", headers={
        "Authorization": f"Bearer {settings.stability_api_key}",
        "Content-Type": content_type,
    })
    try:
        with urllib.request.urlopen(request, timeout=settings.model3d_photo_timeout_seconds) as response:
            data = response.read(80 * 1024 * 1024)
    except urllib.error.HTTPError as exc:
        detail = exc.read(2000).decode("utf-8", "replace")
        message = "The 3D service could not use this photo."
        if exc.code in (401, 403):
            message = "The 3D service key was refused. Check STABILITY_API_KEY."
        elif exc.code == 402:
            message = "The 3D service account has no credits left."
        elif exc.code == 429:
            message = "The 3D service is busy. Please try again in a minute."
        raise HTTPException(status_code=502, detail=message) from RuntimeError(detail)
    except (urllib.error.URLError, TimeoutError) as exc:
        raise HTTPException(status_code=504, detail="The 3D service did not answer in time.") from exc
    if data[:4] != b"glTF":
        raise HTTPException(status_code=502, detail="The 3D service returned an unexpected file.")
    return data


@router.post("/from-photo")
async def model_from_photo(
    request: Request,
    photo: UploadFile = File(...),
    title: str = Form(default="", max_length=120),
    user: CurrentUser = Depends(current_user),
    db: Session = Depends(get_db),
):
    if not settings.stability_api_key:
        raise HTTPException(status_code=503, detail="Making 3D models from photos is not switched on yet.")
    raw = await photo.read(12 * 1024 * 1024 + 1)
    if len(raw) > 12 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="The photo is larger than 12 MB.")
    from io import BytesIO

    from PIL import Image

    try:
        with Image.open(BytesIO(raw)) as picture:
            picture = picture.convert("RGB")
            picture.thumbnail((2048, 2048))
            out = BytesIO()
            picture.save(out, format="PNG")
    except Exception as exc:
        raise HTTPException(status_code=422, detail="Upload a photo (JPEG or PNG).") from exc
    glb = photo_to_glb(out.getvalue(), mime="image/png")
    name = "".join(c if c.isalnum() or c in " -_" else " " for c in (title or Path(photo.filename or "").stem))
    name = (name.strip() or "photo model")[:80]
    with tempfile.NamedTemporaryFile(suffix=".glb", delete=False) as temp:
        temp.write(glb)
        path = Path(temp.name)
    try:
        doc = _store(db, path, user=user, filename=f"{name}.glb", source="photo")
    finally:
        path.unlink(missing_ok=True)
    record_usage(db, user, "photo_to_3d")
    audit(db, tenant_id=user.tenant_id, actor_email=user.email, event_type="model3d.from_photo", status="success",
          request=request, entity_type="model3d", entity_id=doc.id, details={"title": name})
    return _serialize(doc)
