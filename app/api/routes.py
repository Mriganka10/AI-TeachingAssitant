import json
import logging
import mimetypes
import re
import tempfile
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.llm import llm
from app.agents.manuscript import Manuscript, parse_manuscript
from app.agents.prompts import LEARNER_ADDENDUM, RESEARCH_SYSTEM, TEACHING_SYSTEM
from app.agents.retrieval import retrieve_context
from app.agents.revision import build_revision
from app.artifacts.generator import FIGURES_DIR, create_artifacts, figure_manifest
from app.artifacts.video import create_teaching_video
from app.core.audit import audit
from app.core.auth import (
    STAFF_ROLE,
    STUDENT_ROLE,
    CurrentUser,
    auth_service,
    current_user,
    is_student,
    portal_cookie_name,
    signed_in_user,
)
from app.core.config import settings
from app.core.database import SessionLocal, get_db
from app.core.documents import extract_text
from app.core.job_queue import enqueue_agent_job
from app.core.languages import normalize_language
from app.core.models import AgentJob, Artifact, SourceDocument, new_id
from app.core.storage import checksum, storage
from app.core.subjects import detect_subject
from app.core.subjects import guidance as subject_guidance
from app.core.usage import JOB_KINDS, record_usage
from app.core.user_messages import public_message
from app.schemas import (
    ExplainerLength,
    ExplainerMode,
    MathsQuestion,
    OTPRequest,
    OTPVerify,
    PictureSearch,
    PortalSwitch,
    PracticeAnswer,
    ResearchRequest,
    TeachingRequest,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api")

# Each workspace has its own tools. A staff account can use both, one workspace at a time.
TEACHER_JOB_TYPES = ("teaching", "image_explainer", "equation", "grading")
RESEARCH_JOB_TYPES = ("research",)
STAFF_JOB_TYPES = (*TEACHER_JOB_TYPES, *RESEARCH_JOB_TYPES)
# Students make their own study packs ("teaching" jobs written for a learner), picture videos and maths.
STUDENT_JOB_TYPES = ("teaching", "image_explainer", "equation")
# Uploaded files each workspace works with.
TEACHER_COLLECTIONS = ("previous_notes", "books", "case_studies")
RESEARCH_COLLECTIONS = ("research_papers", "manuscripts")
WORKSPACE_NAMES = {"teacher": "Teaching", "researcher": "Research"}
# Uploaded pictures the owner may view again: picture explainer and handwritten maths photos.
PICTURE_COLLECTIONS = ("student_images", "equation_images")
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}


def staff_user(user: CurrentUser = Depends(current_user)) -> CurrentUser:
    """Teacher and researcher tools: student accounts are turned away."""
    if is_student(user.role):
        raise HTTPException(status_code=403, detail="This tool is for teacher and researcher accounts.")
    return user


def _wrong_workspace(needed: str) -> HTTPException:
    name = WORKSPACE_NAMES[needed]
    return HTTPException(
        status_code=403,
        detail=f"This is in the {name} workspace. Use \"Switch to {name}\" in the sidebar to open it.",
    )


def teacher_user(user: CurrentUser = Depends(staff_user)) -> CurrentUser:
    """Teaching tools: lessons, picture videos, maths, classes, quizzes and grading."""
    if user.portal != "teacher":
        raise _wrong_workspace("teacher")
    return user


def researcher_user(user: CurrentUser = Depends(staff_user)) -> CurrentUser:
    """Research tools: paper reviews and revisions."""
    if user.portal != "researcher":
        raise _wrong_workspace("researcher")
    return user


def require_teaching_or_student(user: CurrentUser) -> None:
    """For tools students and teachers share (picture videos, maths): not in the Research workspace."""
    if not is_student(user.role) and user.portal != "teacher":
        raise _wrong_workspace("teacher")


def require_picture_tools(user: CurrentUser) -> None:
    """Explain a picture and picture videos: teachers, and students once switched on for them."""
    require_teaching_or_student(user)
    if is_student(user.role) and not settings.student_picture_tools_enabled:
        raise HTTPException(status_code=403, detail="This tool is not available on your account.")


def lesson_user(user: CurrentUser = Depends(current_user)) -> CurrentUser:
    """Lessons: teachers in the Teaching workspace, and students (a study pack written for them)."""
    if is_student(user.role):
        if not settings.student_lessons_enabled:
            raise HTTPException(status_code=503, detail="Study packs are switched off for student accounts.")
        return user
    if user.portal != "teacher":
        raise _wrong_workspace("teacher")
    return user


def job_types_for(user: CurrentUser) -> tuple[str, ...]:
    if is_student(user.role):
        return STUDENT_JOB_TYPES
    return RESEARCH_JOB_TYPES if user.portal == "researcher" else TEACHER_JOB_TYPES


STUDENT_COLLECTIONS = ("knowledge_base",)  # a student's own resources, used by Deep and Quick Search


def collections_for(user: CurrentUser) -> tuple[str, ...]:
    if is_student(user.role):
        return STUDENT_COLLECTIONS
    return RESEARCH_COLLECTIONS if user.portal == "researcher" else TEACHER_COLLECTIONS


def _set_portal_cookie(response: Response, portal: str) -> None:
    response.set_cookie(
        portal_cookie_name(),
        portal,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        max_age=settings.session_ttl_minutes * 60,
    )


@router.post("/auth/request-otp")
def request_otp(payload: OTPRequest, request: Request, db: Session = Depends(get_db)):
    result = auth_service.request_otp(db, payload.email, payload.portal)
    audit(
        db,
        tenant_id=result.email.split("@")[-1],
        actor_email=result.email,
        event_type="auth.email_verification_requested"
        if result.status == "verification_required"
        else "auth.otp_requested",
        status="success",
        request=request,
        details={"delivery": result.delivery, "status": result.status},
    )
    response = {
        "message": result.message,
        "email": result.email,
        "status": result.status,
        "delivery": result.delivery,
    }
    if result.dev_otp:
        response["dev_otp"] = result.dev_otp
    return response


@router.post("/auth/register-email")
def register_email(payload: OTPRequest, request: Request, db: Session = Depends(get_db)):
    result = auth_service.register_email(db, payload.email, payload.portal)
    audit(
        db,
        tenant_id=result.email.split("@")[-1],
        actor_email=result.email,
        event_type="auth.email_verification_requested",
        status="success",
        request=request,
        details={"delivery": result.delivery, "status": result.status},
    )
    return {
        "message": result.message,
        "email": result.email,
        "status": result.status,
        "delivery": result.delivery,
    }


@router.post("/auth/verify")
def verify_otp(payload: OTPVerify, response: Response, request: Request, db: Session = Depends(get_db)):
    user, token = auth_service.verify_otp(db, payload.email, payload.otp, payload.portal)
    response.set_cookie(
        settings.cookie_name,
        token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        max_age=settings.session_ttl_minutes * 60,
    )
    # Admins start in the Teaching workspace (they can switch to Research, and open the admin pages).
    portal = "student" if is_student(user.role) else ("teacher" if payload.portal == "admin" else payload.portal)
    _set_portal_cookie(response, portal)
    audit(
        db,
        tenant_id=user.tenant_id,
        actor_email=user.email,
        event_type="auth.login",
        status="success",
        request=request,
        details={"portal": payload.portal},
    )
    return _me(user, portal)


@router.post("/auth/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    auth_service.logout(db, request.cookies.get(settings.cookie_name))
    response.delete_cookie(settings.cookie_name)
    response.delete_cookie(portal_cookie_name())
    return {"message": "Signed out."}


def _me(user: CurrentUser, portal: str | None = None) -> dict:
    """Who is signed in. needs_profile: sign-up details are still missing (asked once)."""
    return {"email": user.email, "role": user.role, "tenant_id": user.tenant_id, "portal": portal or user.portal,
            "name": user.name, "needs_name": not user.name, "admin": user.admin,
            "needs_profile": bool(user.missing_details), "missing_details": list(user.missing_details),
            "access": user.access, "teaching_allowed": user.teaching_allowed}


@router.get("/auth/me")
def me(user: CurrentUser = Depends(signed_in_user)):
    return _me(user)


@router.post("/auth/portal")
def switch_portal(
    payload: PortalSwitch,
    response: Response,
    request: Request,
    user: CurrentUser = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Move this session between the Teaching and Research workspaces (no new sign-in). Admins can
    also open the Student workspace, which runs as a student account in their own workspace."""
    if not user.admin and (is_student(user.role) or payload.portal == "student"):
        raise HTTPException(status_code=403, detail="Only Kairoz admins can switch to this workspace.")
    if not user.admin and payload.portal == "teacher" and not user.teaching_allowed:
        from app.core import access

        raise HTTPException(status_code=403, detail=access.TEACHING_WAITS)
    _set_portal_cookie(response, payload.portal)
    role = STUDENT_ROLE if payload.portal == "student" else STAFF_ROLE
    user = replace(user, role=role, portal=payload.portal) if user.admin else replace(user, portal=payload.portal)
    audit(
        db,
        tenant_id=user.tenant_id,
        actor_email=user.email,
        event_type="auth.portal_switched",
        status="success",
        request=request,
        details={"portal": payload.portal},
    )
    return _me(user, payload.portal)


@router.post("/documents")
async def upload_document(
    request: Request,
    collection: str = Form(...),
    file: UploadFile = File(...),
    user: CurrentUser = Depends(current_user),
    db: Session = Depends(get_db),
):
    if collection not in collections_for(user):
        if is_student(user.role):
            raise HTTPException(status_code=422, detail="Students upload to their knowledge base.")
        workspace = "Research" if collection in RESEARCH_COLLECTIONS else "Teaching"
        if collection in (*TEACHER_COLLECTIONS, *RESEARCH_COLLECTIONS):
            raise _wrong_workspace("researcher" if workspace == "Research" else "teacher")
        raise HTTPException(status_code=422, detail="Unknown kind of material.")
    size_limit = settings.max_upload_mb * 1024 * 1024
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in {".pdf", ".docx", ".txt", ".md", ".csv"}:
        raise HTTPException(status_code=415, detail="Unsupported document format.")
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as temp:
        content = await file.read(size_limit + 1)
        if len(content) > size_limit:
            raise HTTPException(status_code=413, detail="File exceeds upload limit.")
        temp.write(content)
        temp_path = Path(temp.name)
    try:
        text = extract_text(temp_path)
        document = SourceDocument(
            tenant_id=user.tenant_id,
            uploaded_by=user.email,
            collection=collection,
            filename=Path(file.filename or "document").name,
            content_type=file.content_type,
            size_bytes=len(content),
            checksum_sha256=checksum(temp_path),
            storage_uri="pending",
            extracted_text=text,
        )
        db.add(document)
        db.flush()
        document.storage_uri = storage.save(
            temp_path, tenant_id=user.tenant_id, category="rag", object_id=document.id
        )
        db.commit()
        audit(
            db,
            tenant_id=user.tenant_id,
            actor_email=user.email,
            event_type="document.uploaded",
            status="success",
            request=request,
            entity_type="document",
            entity_id=document.id,
            details={"filename": document.filename, "collection": collection},
        )
        return {"id": document.id, "filename": document.filename, "collection": collection}
    finally:
        temp_path.unlink(missing_ok=True)


@router.delete("/documents/{document_id}")
def delete_document(document_id: str, request: Request, user: CurrentUser = Depends(current_user),
                    db: Session = Depends(get_db)):
    """Remove one of your own files (knowledge base, uploaded files or research files)."""
    document = db.scalar(select(SourceDocument).where(
        SourceDocument.id == document_id, SourceDocument.tenant_id == user.tenant_id,
        SourceDocument.collection.in_(collections_for(user))))
    if not document:
        raise HTTPException(status_code=404, detail="That file was not found.")
    try:
        storage.delete(document.storage_uri)
    except Exception:  # noqa: BLE001 - the record goes even if the stored copy is already gone
        logging.getLogger(__name__).warning("Could not delete the stored copy of document %s", document.id)
    db.delete(document)
    db.commit()
    audit(db, tenant_id=user.tenant_id, actor_email=user.email, event_type="document.deleted", status="success",
          request=request, entity_type="document", entity_id=document_id, details={})
    return {"deleted": document_id}


@router.get("/documents")
def list_documents(
    user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)
):
    docs = db.scalars(
        select(SourceDocument)
        .where(
            SourceDocument.tenant_id == user.tenant_id,
            SourceDocument.collection.in_(collections_for(user)),
        )
        .order_by(SourceDocument.created_at.desc())
    )
    return [
        {
            "id": doc.id,
            "filename": doc.filename,
            "collection": doc.collection,
            "size_bytes": doc.size_bytes,
            "uploaded_at": doc.created_at,
            "status": doc.status,
        }
        for doc in docs
    ]


@router.post("/agents/teaching")
def teaching_agent(
    payload: TeachingRequest,
    background_tasks: BackgroundTasks,
    request: Request,
    user: CurrentUser = Depends(lesson_user),
    db: Session = Depends(get_db),
):
    data = payload.model_dump()
    # Set here, never by the browser: a student's lesson is written for the student who asked.
    data["learner"] = is_student(user.role)
    if data["learner"]:
        data["collections"] = []  # students have no course-material library
        if data["generate_video"] and not settings.student_video_enabled:
            raise HTTPException(status_code=503, detail="Videos are switched off for student accounts.")
    return _enqueue_agent("teaching", data, background_tasks, request, user, db)


@router.post("/agents/research")
def research_agent(
    payload: ResearchRequest,
    background_tasks: BackgroundTasks,
    request: Request,
    user: CurrentUser = Depends(researcher_user),
    db: Session = Depends(get_db),
):
    manuscript = db.scalar(
        select(SourceDocument).where(
            SourceDocument.id == payload.manuscript_document_id,
            SourceDocument.tenant_id == user.tenant_id,
        )
    )
    if not manuscript:
        raise HTTPException(status_code=404, detail="Manuscript not found. Upload the paper first.")
    if not (manuscript.extracted_text or "").strip():
        raise HTTPException(status_code=422, detail="No readable text was found in the manuscript.")
    data = payload.model_dump()
    data["manuscript_filename"] = manuscript.filename
    return _enqueue_agent("research", data, background_tasks, request, user, db)


@router.post("/agents/image-explainer")
async def image_explainer_agent(
    background_tasks: BackgroundTasks,
    request: Request,
    image: UploadFile | None = File(None),
    picture_id: str = Form("", max_length=40),
    prompt: str = Form("", max_length=1000),
    mode: ExplainerMode = Form("camera"),
    length: ExplainerLength = Form("standard"),
    language: str = Form("English", max_length=40),
    user: CurrentUser = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Students and teachers upload one picture, or pick one found for a topic
    (POST /api/pictures/search), and ask about it; the video tours it part by part."""
    from app.agents.picture_finder import PictureSearchError, load_found

    require_picture_tools(user)
    if not settings.student_video_enabled:
        raise HTTPException(status_code=503, detail="The picture explainer is switched off.")
    found: dict = {}
    if picture_id:
        try:
            found_path, found = load_found(picture_id)
        except PictureSearchError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        content, suffix = found_path.read_bytes(), ".jpg"
        filename = (re.sub(r"[^\w\- ]+", "", Path(found.get("title") or "picture").stem)[:80].strip() or "picture") + ".jpg"
    else:
        if image is None or not image.filename:
            raise HTTPException(status_code=422, detail="Upload a picture, or find one for your topic.")
        suffix = Path(image.filename or "").suffix.lower()
        if suffix not in IMAGE_TYPES:
            raise HTTPException(status_code=415, detail="Upload a PNG, JPG or WEBP picture.")
        size_limit = settings.student_image_max_mb * 1024 * 1024
        content = await image.read(size_limit + 1)
        if len(content) > size_limit:
            raise HTTPException(
                status_code=413, detail=f"The picture is larger than {settings.student_image_max_mb} MB."
            )
        if not content:
            raise HTTPException(status_code=422, detail="The picture is empty.")
        filename = Path(image.filename or f"picture{suffix}").name
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as temp:
        temp.write(content)
        temp_path = Path(temp.name)
    try:
        _check_picture(temp_path)
        document = SourceDocument(
            tenant_id=user.tenant_id,
            uploaded_by=user.email,
            collection="student_images",
            filename=filename,
            content_type=IMAGE_TYPES[suffix],
            size_bytes=len(content),
            checksum_sha256=checksum(temp_path),
            storage_uri="pending",
            extracted_text="",
        )
        db.add(document)
        db.flush()
        document.storage_uri = storage.save(
            temp_path, tenant_id=user.tenant_id, category="student-images", object_id=document.id
        )
        db.commit()
    finally:
        temp_path.unlink(missing_ok=True)
    payload = {
        "image_document_id": document.id,
        "image_filename": document.filename,
        "prompt": prompt.strip() or (f"Explain {found['topic']} part by part." if found.get("topic") else ""),
        "mode": mode,
        "length": length,
        "language": normalize_language(language),
    }
    if found:
        # Open licences (CC BY, CC BY-SA) require the credit wherever the picture is shown.
        payload.update({"picture_credit": found.get("credit", ""), "picture_source": found.get("source_url", ""),
                        "topic": found.get("topic", "")})
    return _enqueue_agent("image_explainer", payload, background_tasks, request, user, db)


@router.post("/pictures/search")
def search_pictures(body: PictureSearch, user: CurrentUser = Depends(current_user)):
    """Openly licensed pictures for a topic, checked by AI, for the picture explainer to tour."""
    from app.agents.picture_finder import PictureSearchError, find_pictures
    from app.agents.structured import StructuredCallError

    require_picture_tools(user)
    try:
        found = find_pictures(body.topic)
    except PictureSearchError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except StructuredCallError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"pictures": [{**item, "preview_url": f"/api/pictures/{item['id']}"} for item in found]}


@router.get("/pictures/{found_id}")
def found_picture(found_id: str, user: CurrentUser = Depends(current_user)):
    from app.agents.picture_finder import PictureSearchError, load_found

    try:
        path, _ = load_found(found_id)
    except PictureSearchError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


def _check_picture(path: Path) -> None:
    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(path) as picture:
            picture.verify()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="This file is not a readable picture.") from exc


@router.get("/images/{document_id}")
def student_image(
    document_id: str,
    user: CurrentUser = Depends(current_user),
    db: Session = Depends(get_db),
):
    """The picture a student uploaded, for the labelled preview next to the video."""
    document = db.scalar(
        select(SourceDocument).where(
            SourceDocument.id == document_id,
            SourceDocument.tenant_id == user.tenant_id,
            SourceDocument.collection.in_(PICTURE_COLLECTIONS),
        )
    )
    if not document:
        raise HTTPException(status_code=404, detail="Picture not found.")
    path = storage.materialize(document.storage_uri)
    return FileResponse(path, media_type=document.content_type or "image/png")


async def _store_upload(
    upload: UploadFile,
    *,
    user: CurrentUser,
    collection: str,
    allowed: set[str],
    max_mb: int,
    category: str,
) -> SourceDocument | None:
    """Save one uploaded file as a SourceDocument (not committed). Returns None for empty slots."""
    if not upload.filename:
        return None
    suffix = Path(upload.filename).suffix.lower()
    if suffix not in allowed:
        raise HTTPException(status_code=415, detail=f"{upload.filename}: this file type is not supported.")
    limit = max_mb * 1024 * 1024
    content = await upload.read(limit + 1)
    if len(content) > limit:
        raise HTTPException(status_code=413, detail=f"{upload.filename} is larger than {max_mb} MB.")
    if not content:
        raise HTTPException(status_code=422, detail=f"{upload.filename} is empty.")
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as temp:
        temp.write(content)
        temp_path = Path(temp.name)
    try:
        if suffix in IMAGE_TYPES:
            _check_picture(temp_path)
        document = SourceDocument(
            tenant_id=user.tenant_id,
            uploaded_by=user.email,
            collection=collection,
            filename=Path(upload.filename).name,
            content_type=IMAGE_TYPES.get(suffix) or upload.content_type,
            size_bytes=len(content),
            checksum_sha256=checksum(temp_path),
            storage_uri="pending",
            extracted_text="",
        )
        document.id = new_id()
        document.storage_uri = storage.save(
            temp_path, tenant_id=user.tenant_id, category=category, object_id=document.id
        )
        return document
    finally:
        temp_path.unlink(missing_ok=True)


@router.post("/agents/equation")
async def equation_agent(
    background_tasks: BackgroundTasks,
    request: Request,
    image: UploadFile = File(...),
    prompt: str = Form("", max_length=1000),
    language: str = Form("English", max_length=40),
    user: CurrentUser = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Students and teachers photograph handwritten maths and get clean equations explained."""
    require_teaching_or_student(user)
    document = await _store_upload(
        image,
        user=user,
        collection="equation_images",
        allowed=set(IMAGE_TYPES),
        max_mb=settings.student_image_max_mb,
        category="equation-images",
    )
    if not document:
        raise HTTPException(status_code=422, detail="Choose a photo first.")
    db.add(document)
    db.commit()
    payload = {
        "image_document_id": document.id,
        "image_filename": document.filename,
        "prompt": prompt.strip(),
        "language": normalize_language(language),
    }
    return _enqueue_agent("equation", payload, background_tasks, request, user, db)


def _my_maths(db: Session, job_id: str, user: CurrentUser) -> AgentJob:
    """A finished maths explanation that this person asked for."""
    require_teaching_or_student(user)
    job = db.scalar(select(AgentJob).where(AgentJob.id == job_id, AgentJob.tenant_id == user.tenant_id,
                                           AgentJob.agent_type == "equation", AgentJob.created_by == user.email))
    if not job or job.status != "completed" or not job.result_payload:
        raise HTTPException(status_code=404, detail="Maths explanation not found.")
    return job


@router.post("/maths/{job_id}/ask")
def maths_follow_up(job_id: str, body: MathsQuestion, user: CurrentUser = Depends(current_user),
                    db: Session = Depends(get_db)):
    """"I don't understand step 3": a simpler explanation of just that part. Kept with the solution."""
    from app.agents.equation import follow_up
    from app.agents.structured import StructuredCallError

    job = _my_maths(db, job_id, user)
    result = dict(job.result_payload)
    earlier = list(result.get("followups") or [])
    if len(earlier) >= 20:
        raise HTTPException(status_code=429, detail="This solution has had 20 questions. Start a new photo to ask more.")
    try:
        reply = follow_up(result, question=body.question.strip(), step=body.step,
                          language=result.get("language", "English"))
    except StructuredCallError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    entry = {"question": body.question.strip(), "step": body.step, **reply,
             "asked_at": datetime.now(UTC).isoformat()}
    job.result_payload = {**result, "followups": [*earlier, entry]}
    db.commit()
    record_usage(db, user, "maths")
    return entry


@router.post("/maths/{job_id}/practice/{index}")
def maths_practice(job_id: str, index: int, body: PracticeAnswer, user: CurrentUser = Depends(current_user),
                   db: Session = Depends(get_db)):
    """Check a student's answer to one of the practice problems, with a hint if it is wrong."""
    from app.agents.equation import check_practice
    from app.agents.structured import StructuredCallError

    job = _my_maths(db, job_id, user)
    result = dict(job.result_payload)
    practice = result.get("practice") or []
    if not 0 <= index < len(practice):
        raise HTTPException(status_code=404, detail="Practice problem not found.")
    try:
        verdict = check_practice(practice[index], body.answer, language=result.get("language", "English"))
    except StructuredCallError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    attempts = dict(result.get("practice_attempts") or {})
    attempts[str(index)] = {"answer": body.answer.strip(), **verdict}
    job.result_payload = {**result, "practice_attempts": attempts}
    db.commit()
    return attempts[str(index)]


@router.post("/agents/grading")
async def grading_agent(
    background_tasks: BackgroundTasks,
    request: Request,
    question: str = Form("", max_length=8000),
    title: str = Form("", max_length=300),
    model_answer: str = Form("", max_length=8000),
    rubric: str = Form("", max_length=8000),
    max_marks: int = Form(10, ge=1, le=1000),
    language: str = Form("English", max_length=40),
    paper: str = Form("", max_length=200_000),
    scan: bool = Form(False),
    pages_per_student: int = Form(0, ge=0, le=60),
    files: list[UploadFile] = File(...),
    user: CurrentUser = Depends(teacher_user),
    db: Session = Depends(get_db),
):
    """Mark a pile of answer sheets against one question or a whole question paper.

    Answers come one file per student (several pages named "Asha page 1.jpg", "Asha page 2.jpg"...
    are joined into one answer), or with scan=true as one scanned PDF of the whole class, which is
    split into students by the name on each script's first page (or every N pages)."""
    from app.agents.grading import (
        ANSWER_SUFFIXES,
        normalize_paper,
        paper_total,
        student_name_from_file,
    )

    try:
        raw_paper = json.loads(paper) if paper.strip() else []
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="The question paper could not be read.") from exc
    questions = normalize_paper(raw_paper if isinstance(raw_paper, list) else [], question=question,
                                model_answer=model_answer, rubric=rubric, max_marks=max_marks)
    if not questions:
        raise HTTPException(status_code=422, detail="Type the question, or add the questions of the paper.")
    uploads = [item for item in files if item.filename]
    if not uploads:
        raise HTTPException(status_code=422, detail="Add at least one answer sheet.")
    if scan:
        documents = []
        for upload in uploads:
            document = await _store_upload(upload, user=user, collection="answer_sheets",
                                           allowed={".pdf", ".png", ".jpg", ".jpeg", ".webp"},
                                           max_mb=max(settings.grading_file_max_mb, 200), category="answer-sheets")
            db.add(document)
            documents.append(document)
        db.commit()
        payload = {
            "mode": "upload", "title": title.strip() or "Graded answer scripts",
            "paper": questions, "question": questions[0]["question"] if len(questions) == 1 else "",
            "model_answer": model_answer.strip(), "rubric": rubric.strip(),
            "max_marks": paper_total(questions), "language": normalize_language(language),
            "scan": {"document_ids": [document.id for document in documents], "pages_per_student": pages_per_student},
            "answer_count": None,
        }
        return _enqueue_agent("grading", payload, background_tasks, request, user, db)
    if len(uploads) > settings.grading_max_answers * settings.grading_max_pages:
        raise HTTPException(status_code=413, detail="Too many files at once. Split them into smaller batches.")
    students: dict[str, list[str]] = {}
    for upload in sorted(uploads, key=lambda item: item.filename.lower()):
        document = await _store_upload(
            upload,
            user=user,
            collection="answer_sheets",
            allowed=ANSWER_SUFFIXES,
            max_mb=settings.grading_file_max_mb,
            category="answer-sheets",
        )
        db.add(document)
        students.setdefault(student_name_from_file(document.filename), []).append(document.id)
    if len(students) > settings.grading_max_answers:
        db.rollback()
        raise HTTPException(
            status_code=413, detail=f"At most {settings.grading_max_answers} students can be marked at once."
        )
    db.commit()
    payload = {
        "mode": "upload",
        "title": title.strip() or "Graded answers",
        "question": questions[0]["question"] if len(questions) == 1 else "",
        "paper": questions,
        "model_answer": model_answer.strip(),
        "rubric": rubric.strip(),
        "max_marks": paper_total(questions),
        "language": normalize_language(language),
        "answers": [{"student": name, "document_ids": ids} for name, ids in students.items()],
        "answer_count": len(students),
    }
    return _enqueue_agent("grading", payload, background_tasks, request, user, db)


SUPPORTED_JOB_TYPES = (*STAFF_JOB_TYPES, *STUDENT_JOB_TYPES, "answer", "deep_research")  # app/api/answers.py, deep_research.py


def _review_manuscript(db: Session, job: AgentJob, payload: dict) -> tuple[dict, str]:
    """Run the peer review of one uploaded manuscript."""
    document = db.scalar(
        select(SourceDocument).where(
            SourceDocument.id == payload.get("manuscript_document_id"),
            SourceDocument.tenant_id == job.tenant_id,
        )
    )
    if not document or not (document.extracted_text or "").strip():
        raise RuntimeError("The manuscript is no longer available or has no readable text.")
    manuscript = parse_manuscript(document.extracted_text)
    outline = manuscript.to_payload()
    abstract = " ".join(
        paragraph["text"]
        for section in outline["sections"]
        if section["kind"] == "abstract"
        for paragraph in section["paragraphs"]
    )
    related = retrieve_context(
        db,
        tenant_id=job.tenant_id,
        query=f"{manuscript.title} {abstract}"[:4000],
        collections=payload.get("collections") or [],
        exclude_document_ids=(document.id,),
        max_chars=settings.research_related_context_chars,
    )
    request_fields = {
        key: payload.get(key)
        for key in ("discipline", "paper_type", "target_venue", "instructions")
    }
    review, model = llm.generate(
        agent_type="research",
        system=RESEARCH_SYSTEM,
        payload={**request_fields, "manuscript": outline, "related_literature": related},
        use_web_search=bool(payload.get("use_web_search")),
        reasoning_effort=settings.research_reasoning_effort,
    )
    request_summary = {
        **request_fields,
        "author_name": payload.get("author_name", ""),
        "manuscript_filename": payload.get("manuscript_filename") or document.filename,
        "citation_style": payload.get("citation_style", "auto"),
        "ai_disclosure": payload.get("ai_disclosure", True),
    }
    return {**review, "request": request_summary, "manuscript": outline}, model


def _check_evidence(manuscript: Manuscript, result: dict) -> dict:
    """Claim-by-claim evidence check; a failure leaves a note instead of stopping the review."""
    from app.agents.claims import check_claims, mock_evidence

    if settings.llm_service_mode.lower() == "mock":
        return mock_evidence(manuscript)
    try:
        return check_claims(manuscript, result)
    except Exception as exc:  # noqa: BLE001 - the review and revision are still useful without it
        logger.warning("Evidence check failed: %s", exc)
        return {"error": "The evidence check could not be completed this time.", "claims": []}


def parse_manuscript_payload(result: dict) -> Manuscript:
    return Manuscript.from_payload(result.get("manuscript") or {})


def _revision_warning(result: dict) -> str | None:
    revision = result.get("revision") or {}
    sections = revision.get("sections") or []
    kept = [
        section.get("heading") or section.get("id")
        for section in sections
        if section.get("kind") in {"abstract", "body"}
        and section.get("status") in {"kept_original", "partly_revised"}
    ]
    dropped = revision.get("dropped_sections") or []
    notes = []
    if kept:
        notes.append(
            "These sections were left fully or partly as written because an automatic edit could "
            "not keep every citation and number intact: " + ", ".join(str(item) for item in kept) + "."
        )
    if dropped:
        notes.append(
            "These planned new sections were left out because they could not be written without "
            "unsupported content: " + ", ".join(str(item) for item in dropped) + "."
        )
    if not notes:
        return None
    return "The review and revised paper are ready. " + " ".join(notes)


def _enqueue_agent(
    agent_type: str,
    payload: dict,
    background_tasks: BackgroundTasks,
    request: Request,
    user: CurrentUser,
    db: Session,
):
    # Counted per institution for the Account and Admin pages (nothing is limited).
    kinds = [JOB_KINDS.get(agent_type, agent_type)]
    if agent_type == "teaching" and payload.get("generate_video"):
        kinds.append("video")
    job = AgentJob(
        tenant_id=user.tenant_id,
        created_by=user.email,
        agent_type=agent_type,
        request_payload=payload,
    )
    db.add(job)
    db.commit()
    for kind in kinds:
        record_usage(db, user, kind)
    audit(
        db,
        tenant_id=user.tenant_id,
        actor_email=user.email,
        event_type=f"agent.{agent_type}.queued",
        status="success",
        request=request,
        entity_type="job",
        entity_id=job.id,
        details={"async": True},
    )
    if settings.uses_sqs_agent_queue:
        try:
            enqueue_agent_job(job.id)
        except Exception as exc:
            job.status = "failed"
            job.error_message = "The agent queue is temporarily unavailable."
            job.completed_at = datetime.now(UTC)
            db.commit()
            raise HTTPException(status_code=503, detail=job.error_message) from exc
    else:
        background_tasks.add_task(run_agent_job, job.id)
    return _serialize_job(db, job, include_result=False)


def run_agent_job(job_id: str) -> None:
    db = SessionLocal()
    job = None
    try:
        job = db.get(AgentJob, job_id)
        if not job:
            return
        if job.status == "completed":
            return
        agent_type = job.agent_type
        payload = job.request_payload
        tenant_id = job.tenant_id
        actor_email = job.created_by
        if agent_type not in SUPPORTED_JOB_TYPES:
            raise RuntimeError(f"Unsupported assistant: {agent_type}.")
        if agent_type == "answer":
            from app.api.answers import run_answer

            run_answer(db, job)
            return
        if agent_type == "deep_research":
            from app.api.deep_research import run_deep_research

            run_deep_research(db, job)
            return
        if agent_type == "image_explainer":
            _run_image_explainer(db, job)
            return
        if agent_type == "equation":
            _run_equation(db, job)
            return
        if agent_type == "grading":
            _run_grading(db, job)
            return

        # A worker may be restarted after the validated content was committed but before all
        # exports were written. Reuse that content instead of paying for and waiting on a second
        # model request.
        if job.result_payload:
            # Figure entries from an earlier run point to that run's files; they are redrawn.
            result = {key: value for key, value in job.result_payload.items() if key != "figures"}
            model = job.model or settings.openai_model
        elif agent_type == "research":
            result, model = _review_manuscript(db, job, payload)
            job.result_payload = result
            job.model = model
            job.status = "content_ready"
            job.error_message = None
            db.commit()
        else:
            learner = bool(payload.get("learner"))
            system_prompt = TEACHING_SYSTEM + (LEARNER_ADDENDUM if learner else "")
            query = " ".join(
                str(value)
                for value in (
                    payload.get("topic", ""),
                    payload.get("course", ""),
                    payload.get("instructions", ""),
                )
                if value
            )
            contexts = retrieve_context(
                db,
                tenant_id=tenant_id,
                query=query,
                collections=payload.get("collections", []),
            )
            model_payload = {
                **payload,
                "uploaded_context": contexts,
                "subject_profile": subject_guidance(
                    detect_subject(
                        payload.get("topic", ""),
                        payload.get("course", ""),
                        payload.get("audience", ""),
                        payload.get("instructions", ""),
                    )
                ),
            }
            result, model = llm.generate(
                agent_type=agent_type,
                system=system_prompt,
                payload=model_payload,
                use_web_search=payload.get("use_web_search", False),
            )
            # The video, slides and documents read the lesson language from the result.
            result = {**result, "language": normalize_language(payload.get("language"))}
            if learner:
                # The guide, slides and video read this to speak to the student, not a teacher.
                result["for_learner"] = True
            # Make validated content available to the browser before DOCX, PDF, and PPTX export.
            job.result_payload = result
            job.model = model
            job.status = "content_ready"
            job.error_message = None
            db.commit()

        if (
            agent_type == "research"
            and payload.get("check_claims", True)
            and settings.research_check_claims
            and "evidence" not in result
        ):
            # Before the revision, so supported-but-uncited claims can get verified references.
            result = {**result, "evidence": _check_evidence(parse_manuscript_payload(result), result)}
            job.result_payload = result
            db.commit()

        if (
            agent_type == "research"
            and payload.get("generate_revision", True)
            and not result.get("revision")
        ):
            manuscript = parse_manuscript_payload(result)
            result = {**result, "revision": build_revision(manuscript, result, payload)}
            job.result_payload = result
            db.commit()

        output_dir = settings.data_dir / "generated" / job.id
        paths = create_artifacts(
            result,
            agent_type=agent_type,
            output_dir=output_dir,
            author=payload.get("author_name", "") if agent_type == "research" else "",
        )
        figure_ids = {}
        for path in paths:
            is_figure = path.parent.name == FIGURES_DIR
            artifact = _persist_artifact(
                db, path, tenant_id=tenant_id, job_id=job.id,
                artifact_type="figure" if is_figure else None,
            )
            if is_figure:
                figure_ids[path.name] = artifact.id
        if figure_ids:
            # Captions and credits for the lesson preview; the pictures are stored as artifacts.
            job.result_payload = {
                **result,
                "figures": [
                    {**entry, "artifact_id": figure_ids[entry["filename"]]}
                    for entry in figure_manifest(output_dir)
                    if entry.get("filename") in figure_ids
                ],
            }
        video_requested = agent_type == "teaching" and bool(payload.get("generate_video"))
        if video_requested:
            # Make the four established formats downloadable while the slower narration and video
            # encoder continue in the worker.
            job.status = "documents_ready"
        db.commit()

        video_warning = None
        if video_requested:
            try:
                base = next(path.stem for path in paths if path.suffix == ".json")
                video_path = create_teaching_video(
                    result,
                    output_dir / f"{base}-explainer.mp4",
                    min_minutes=payload.get("video_min_minutes"),
                    max_minutes=payload.get("video_max_minutes"),
                )
                _persist_artifact(db, video_path, tenant_id=tenant_id, job_id=job.id)
                db.commit()
            except Exception as exc:  # noqa: BLE001 - optional video must not fail core artifacts
                db.rollback()
                job = db.get(AgentJob, job.id)
                # Video is optional. Preserve all established document formats if narration or
                # encoding is temporarily unavailable.
                video_warning = (
                    "Your teacher's guide and slides are ready, but the video could not be "
                    f"made this time: {exc}"
                )[:2000]
        job.status = "completed"
        job.error_message = video_warning or (
            _revision_warning(result) if agent_type == "research" else None
        )
        job.completed_at = datetime.now(UTC)
        db.commit()
        persisted_artifacts = db.scalars(
            select(Artifact).where(Artifact.job_id == job.id, Artifact.tenant_id == tenant_id)
        ).all()
        audit(
            db,
            tenant_id=tenant_id,
            actor_email=actor_email,
            event_type=f"agent.{agent_type}.completed",
            status="success",
            entity_type="job",
            entity_id=job.id,
            details={
                "model": model,
                "artifact_count": len(persisted_artifacts),
                "video_requested": video_requested,
                "video_generated": any(
                    item.artifact_type == "mp4" for item in persisted_artifacts
                ),
                "video_warning": video_warning,
            },
        )
    except Exception as exc:  # noqa: BLE001 - any failure marks the job failed instead of losing it
        db.rollback()
        job = db.get(AgentJob, job_id)
        if not job:
            return
        content_was_generated = bool(job.result_payload)
        job.status = "artifact_failed" if content_was_generated else "failed"
        if job.agent_type == "image_explainer":
            prefix = "The picture was studied, but the video could not be made: " if content_was_generated else ""
        elif job.agent_type == "grading":
            prefix = "The answers were marked, but the report files could not be made: " if content_was_generated else ""
        else:
            prefix = "Content was generated, but document export failed: " if content_was_generated else ""
        job.error_message = (prefix + str(exc))[:2000]
        job.completed_at = datetime.now(UTC)
        db.commit()
        audit(
            db,
            tenant_id=tenant_id,
            actor_email=job.created_by,
            event_type=(
                f"agent.{job.agent_type}.artifact_failed"
                if content_was_generated
                else f"agent.{job.agent_type}.failed"
            ),
            status="failed",
            entity_type="job",
            entity_id=job.id,
            details={"error": str(exc)[:500]},
        )
    finally:
        db.close()


def _run_image_explainer(db: Session, job: AgentJob) -> None:
    """Study the student's picture, then render the narrated part-by-part video."""
    from app.agents.image_explainer import ExplainerError, analyze_image, prepare_image
    from app.artifacts.image_video import create_image_explainer_video

    payload = job.request_payload
    document = db.scalar(
        select(SourceDocument).where(
            SourceDocument.id == payload.get("image_document_id"),
            SourceDocument.tenant_id == job.tenant_id,
        )
    )
    if not document:
        raise RuntimeError("The uploaded picture is no longer available. Please upload it again.")
    output_dir = settings.data_dir / "generated" / job.id
    prepared = prepare_image(storage.materialize(document.storage_uri), output_dir / "picture")
    try:
        if job.result_payload:
            analysis, model = job.result_payload, job.model or settings.openai_model
        else:
            analysis, model = analyze_image(
                prepared,
                prompt=payload.get("prompt", ""),
                length=payload.get("length", "standard"),
                language=payload.get("language", "English"),
            )
            job.result_payload = analysis
            job.model = model
            job.status = "content_ready"
            job.error_message = None
            db.commit()
        if payload.get("picture_credit") and not analysis.get("picture_credit"):
            analysis = {**analysis, "picture_credit": payload["picture_credit"],
                        "picture_source": payload.get("picture_source", "")}
            job.result_payload = analysis
            db.commit()
        name = _safe_stem(analysis.get("title") or "picture") + "-explained.mp4"
        video_path, warning = create_image_explainer_video(
            analysis,
            prepared,
            output_dir / name,
            mode=payload.get("mode", "camera"),
            language=payload.get("language", "English"),
        )
    except ExplainerError as exc:
        # A message meant for the student (blank picture, no clear parts...).
        raise RuntimeError(str(exc)) from exc
    _persist_artifact(db, video_path, tenant_id=job.tenant_id, job_id=job.id)
    job.status = "completed"
    job.error_message = warning
    job.completed_at = datetime.now(UTC)
    db.commit()
    audit(
        db,
        tenant_id=job.tenant_id,
        actor_email=job.created_by,
        event_type="agent.image_explainer.completed",
        status="success",
        entity_type="job",
        entity_id=job.id,
        details={"model": model, "mode": payload.get("mode"), "warning": warning},
    )


def _run_equation(db: Session, job: AgentJob) -> None:
    """Read a photo of handwritten maths and explain it step by step."""
    from app.agents.equation import EquationError, explain_equation
    from app.agents.structured import StructuredCallError

    payload = job.request_payload
    document = db.scalar(
        select(SourceDocument).where(
            SourceDocument.id == payload.get("image_document_id"),
            SourceDocument.tenant_id == job.tenant_id,
        )
    )
    if not document:
        raise RuntimeError("The uploaded photo is no longer available. Please upload it again.")
    try:
        result, model = explain_equation(
            storage.materialize(document.storage_uri).read_bytes(),
            prompt=payload.get("prompt", ""),
            language=payload.get("language", "English"),
        )
    except (EquationError, StructuredCallError) as exc:
        raise RuntimeError(str(exc)) from exc
    job.result_payload = {**result, "language": payload.get("language", "English")}
    job.model = model
    job.status = "completed"
    unclear = result.get("problem") if result.get("readable", True) else ""
    job.error_message = f"Part of the photo was hard to read: {unclear}" if unclear else None
    job.completed_at = datetime.now(UTC)
    db.commit()
    audit(
        db,
        tenant_id=job.tenant_id,
        actor_email=job.created_by,
        event_type="agent.equation.completed",
        status="success",
        entity_type="job",
        entity_id=job.id,
        details={"model": model},
    )


def _answer_sheets(db: Session, job: AgentJob, *, max_pages: int | None = None) -> list:
    """The answers to mark, from uploaded files, a scanned pile, or a class assignment's submissions."""
    from app.agents.grading import sheet_from_files
    from app.core.models import Submission

    payload = job.request_payload
    if payload.get("scan"):
        return _scanned_sheets(db, job)
    sheets = []
    if payload.get("mode") == "assignment":
        submissions = db.scalars(
            select(Submission)
            .where(Submission.assignment_id == payload["assignment_id"])
            .order_by(Submission.submitted_at.asc())
        ).all()
        for item in submissions:
            files = [storage.materialize(entry["uri"]) for entry in item.files or []]
            sheets.append(
                sheet_from_files(item.id, item.student_name or item.email, files, text=item.text or "",
                                 max_pages=max_pages)
            )
        return sheets
    for answer in payload.get("answers") or []:
        documents = db.scalars(
            select(SourceDocument).where(
                SourceDocument.id.in_(answer.get("document_ids") or []),
                SourceDocument.tenant_id == job.tenant_id,
            )
        ).all()
        documents = sorted(documents, key=lambda document: document.filename.lower())
        files = [storage.materialize(document.storage_uri) for document in documents]
        sheets.append(sheet_from_files(",".join(d.id for d in documents), answer["student"], files, max_pages=max_pages))
    return sheets


def _scanned_sheets(db: Session, job: AgentJob) -> list:
    """Split one scanned pile into students' scripts. Every page is kept so the teacher can look
    at a student's pages next to their marks (see /api/jobs/{id}/pages/{n})."""
    from app.agents.grading import AnswerSheet, scan_pages, split_scan

    scan = job.request_payload["scan"]
    documents = db.scalars(select(SourceDocument).where(SourceDocument.id.in_(scan.get("document_ids") or []),
                                                         SourceDocument.tenant_id == job.tenant_id)).all()
    order = {doc_id: position for position, doc_id in enumerate(scan.get("document_ids") or [])}
    documents = sorted(documents, key=lambda document: order.get(document.id, 0))
    pages = scan_pages([storage.materialize(document.storage_uri) for document in documents])
    if not pages:
        raise RuntimeError("No pages could be read from the scanned file.")
    folder = settings.data_dir / "generated" / job.id / "pages"
    folder.mkdir(parents=True, exist_ok=True)
    uris = []
    for index, jpeg in enumerate(pages):
        path = folder / f"page-{index + 1:04d}.jpg"
        path.write_bytes(jpeg)
        uris.append(storage.save(path, tenant_id=job.tenant_id, category="script-pages", object_id=job.id))
    job.request_payload = {**job.request_payload, "page_uris": uris}
    db.commit()
    scripts = split_scan(pages, pages_per_student=int(scan.get("pages_per_student") or 0))
    return [AnswerSheet(key=f"scan:{script['pages'][0]}-{script['pages'][-1]}", student=script["student"],
                        images=[pages[index] for index in script["pages"]][: settings.grading_max_script_pages],
                        source=f"pages {script['pages'][0] + 1}-{script['pages'][-1] + 1}",
                        image_sources=[(-1, index) for index in script["pages"]][: settings.grading_max_script_pages])
            for script in scripts]


def _run_grading(db: Session, job: AgentJob) -> None:
    """Fix one marking scheme, mark every answer, write the report files and save the grades."""
    from app.agents.grading import (
        class_report,
        grade_scripts,
        normalize_paper,
        paper_schemes,
        paper_total,
        summarize,
    )
    from app.artifacts.grading_report import create_grading_files
    from app.core.models import Assignment, Submission

    payload = dict(job.request_payload)
    if payload.get("mode") == "assignment":
        assignment = db.get(Assignment, payload.get("assignment_id"))
        if not assignment or assignment.tenant_id != job.tenant_id:
            raise RuntimeError("The assignment is no longer available.")
        payload.update(
            {
                "question": assignment.question,
                "model_answer": assignment.model_answer,
                "rubric": assignment.rubric,
                "max_marks": assignment.max_marks,
                "language": assignment.language,
                "paper": assignment.paper or [],
            }
        )
    paper = normalize_paper(payload.get("paper"), question=payload.get("question", ""),
                            model_answer=payload.get("model_answer", ""), rubric=payload.get("rubric", ""),
                            max_marks=int(payload.get("max_marks") or 10))
    if not paper:
        raise RuntimeError("There is no question to mark against.")
    max_marks = paper_total(paper)
    language = payload.get("language", "English")
    if job.result_payload:
        result, model = job.result_payload, job.model or settings.openai_model
    else:
        sheets = _answer_sheets(db, job, max_pages=settings.grading_max_script_pages if len(paper) > 1 else None)
        if not sheets:
            raise RuntimeError("There are no answers to mark.")
        if len(sheets) > settings.grading_max_answers:
            raise RuntimeError(f"The scan has {len(sheets)} scripts; at most {settings.grading_max_answers} can be marked at once.")
        schemes, model = paper_schemes(paper, language=language)
        grades = grade_scripts(sheets, paper=paper, schemes=schemes, language=language)
        if payload.get("scan"):
            for grade, sheet in zip(grades, sheets, strict=True):
                grade["scan_pages"] = [index for _, index in sheet.image_sources]
        result = {
            "title": payload.get("title") or "Graded answers",
            "question": paper[0]["question"] if len(paper) == 1 else "",
            "paper": [{key: item[key] for key in ("number", "question", "marks")} for item in paper],
            "max_marks": max_marks,
            "language": language,
            "scheme": schemes[0] if len(paper) == 1 else {"criteria": [], "teacher_rubric": ""},
            "schemes": schemes,
            "grades": grades,
            "summary": summarize(grades, max_marks),
            "class_report": class_report(grades, paper, language=language),
        }
        if model in {"teacher", "mock"} and settings.llm_service_mode.lower() != "mock":
            model = settings.grading_model or settings.openai_model
        job.result_payload = result
        job.model = model
        job.status = "content_ready"
        job.error_message = None
        db.commit()

    if payload.get("mode") == "assignment":
        submissions = {
            item.id: item
            for item in db.scalars(
                select(Submission).where(Submission.assignment_id == payload["assignment_id"])
            ).all()
        }
        for grade in result["grades"]:
            submission = submissions.get(grade["key"])
            if not submission or (submission.grade or {}).get("teacher_edited"):
                continue  # the teacher's own marks are never overwritten
            submission.grade = {key: value for key, value in grade.items() if key not in {"key", "source", "scan_pages"}}
            submission.graded_at = datetime.now(UTC)
        db.commit()

    paths = create_grading_files(result, settings.data_dir / "generated" / job.id)
    for path in paths:
        _persist_artifact(db, path, tenant_id=job.tenant_id, job_id=job.id)
    summary = result.get("summary") or {}
    notes = []
    if summary.get("failed"):
        notes.append(f"{summary['failed']} answer(s) could not be marked; they are listed with the reason.")
    if summary.get("needs_review"):
        notes.append(f"{summary['needs_review']} answer(s) are marked for you to check.")
    job.status = "completed"
    job.error_message = " ".join(notes) or None
    job.completed_at = datetime.now(UTC)
    db.commit()
    audit(
        db,
        tenant_id=job.tenant_id,
        actor_email=job.created_by,
        event_type="agent.grading.completed",
        status="success",
        entity_type="job",
        entity_id=job.id,
        details={"model": model, "students": summary.get("students"), "mode": payload.get("mode")},
    )


def _safe_stem(value: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9]+", "-", value).strip("-").lower()
    return stem[:60] or "picture"


INTERRUPTED_VIDEO_WARNING = (
    "Your teacher's guide and slides are ready, but the video was interrupted because the "
    "server restarted. Create the lesson again with video turned on to get it."
)


def resume_interrupted_jobs() -> list[str]:
    """Recover jobs a restart cut short when jobs run inside the web process.

    Jobs that only had the video left are completed with a note (their documents are already
    saved). Jobs still writing content or files are run again; `run_agent_job` reuses any
    content that was already generated. Returns the IDs that were restarted.
    """
    if settings.uses_sqs_agent_queue or not settings.resume_interrupted_jobs:
        return []  # SQS redelivers unfinished messages to the worker by itself
    restart: list[str] = []
    with SessionLocal() as db:
        jobs = db.scalars(
            select(AgentJob).where(AgentJob.status.in_(("running", "content_ready", "documents_ready")))
        ).all()
        for job in jobs:
            if job.status == "documents_ready":
                job.status = "completed"
                job.error_message = INTERRUPTED_VIDEO_WARNING
                job.completed_at = datetime.now(UTC)
            else:
                restart.append(job.id)
        db.commit()
    return restart


def _persist_artifact(
    db: Session, path: Path, *, tenant_id: str, job_id: str, artifact_type: str | None = None
) -> Artifact:
    artifact = Artifact(
        tenant_id=tenant_id,
        job_id=job_id,
        artifact_type=artifact_type or path.suffix.lstrip("."),
        filename=path.name,
        content_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
        storage_uri="pending",
        size_bytes=path.stat().st_size,
        checksum_sha256=checksum(path),
    )
    db.add(artifact)
    db.flush()
    artifact.storage_uri = storage.save(
        path, tenant_id=tenant_id, category="artifacts", object_id=artifact.id
    )
    return artifact


def _serialize_job(db: Session, job: AgentJob, *, include_result: bool = True) -> dict:
    artifacts = db.scalars(
        select(Artifact)
        .where(Artifact.job_id == job.id, Artifact.tenant_id == job.tenant_id)
        .order_by(Artifact.created_at.asc())
    ).all()
    response = {
        "job_id": job.id,
        "agent_type": job.agent_type,
        "status": job.status,
        # The original lesson request lets the UI show what was asked for (e.g. a video).
        # Stored file locations stay on the server; the page count is enough for the screen.
        "request": {**{k: v for k, v in (job.request_payload or {}).items() if k != "page_uris"},
                    **({"page_count": len(job.request_payload["page_uris"])} if (job.request_payload or {}).get("page_uris") else {})},
        "created_by": job.created_by,
        "started_at": job.started_at,
        "completed_at": job.completed_at,
        "result": job.result_payload if include_result else None,
        # Plain words only: technical details (keys, providers, codes) stay in the server log.
        "error": public_message(job.error_message) if job.status in {"failed", "artifact_failed"} else None,
        "warning": public_message(job.error_message) if job.status == "completed" else None,
        "artifacts": [
            {
                "id": item.id,
                "filename": item.filename,
                "type": item.artifact_type,
                "size_bytes": item.size_bytes,
            }
            for item in artifacts
            # Lesson figures are shown inside the lesson preview, not as downloads.
            if item.artifact_type != "figure"
        ],
    }
    return response


@router.get("/artifacts/{artifact_id}")
def download_artifact(
    artifact_id: str,
    inline: bool = False,
    user: CurrentUser = Depends(current_user),
    db: Session = Depends(get_db),
):
    artifact = db.scalar(
        select(Artifact).where(
            Artifact.id == artifact_id,
            Artifact.tenant_id == user.tenant_id,
        )
    )
    if not artifact and is_student(user.role):
        # Students may open the slides and video of lessons shared with one of their classes.
        from app.api.classroom import class_member_can_open

        shared = db.get(Artifact, artifact_id)
        if shared and class_member_can_open(db, shared, user):
            artifact = shared
    if not artifact:
        raise HTTPException(status_code=404, detail="Artifact not found.")
    path = storage.materialize(artifact.storage_uri)
    # inline=true lets the page play a video in place instead of downloading it.
    return FileResponse(
        path,
        filename=artifact.filename,
        media_type=artifact.content_type,
        content_disposition_type="inline" if inline else "attachment",
    )


@router.get("/jobs")
def list_jobs(user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    jobs = db.scalars(
        select(AgentJob)
        .where(AgentJob.tenant_id == user.tenant_id, AgentJob.agent_type.in_(job_types_for(user)))
        .order_by(AgentJob.started_at.desc())
        .limit(50)
    )
    return [
        {
            "id": job.id,
            "agent_type": job.agent_type,
            "status": job.status,
            "model": job.model,
            "title": _job_title(job),
            "course": job.request_payload.get("course") or job.request_payload.get("target_venue"),
            "started_at": job.started_at,
        }
        for job in jobs
    ]


def _job_title(job: AgentJob) -> str:
    if job.agent_type == "equation":
        explained = (job.result_payload or {}).get("title") if job.result_payload else None
        return explained or job.request_payload.get("prompt") or "Handwritten maths"
    if job.agent_type == "grading":
        return job.request_payload.get("title") or "Graded answers"
    if job.agent_type == "image_explainer":
        explained = (job.result_payload or {}).get("title") if job.result_payload else None
        return explained or job.request_payload.get("prompt") or "Picture explainer"
    if job.agent_type == "research":
        reviewed = (job.result_payload or {}).get("title") if job.result_payload else None
        return reviewed or job.request_payload.get("manuscript_filename") or "Manuscript review"
    return job.request_payload.get("topic") or "Untitled lesson"


@router.get("/jobs/{job_id}/pages/{number}")
def scanned_page(job_id: str, number: int, user: CurrentUser = Depends(teacher_user), db: Session = Depends(get_db)):
    """One page (1-based) of a scanned pile of answer scripts, for checking the marks."""
    job = db.scalar(select(AgentJob).where(AgentJob.id == job_id, AgentJob.tenant_id == user.tenant_id,
                                           AgentJob.agent_type == "grading"))
    uris = (job.request_payload or {}).get("page_uris") or [] if job else []
    if not job or not 1 <= number <= len(uris):
        raise HTTPException(status_code=404, detail="Page not found.")
    path = storage.materialize(uris[number - 1])
    if not path.exists():
        raise HTTPException(status_code=404, detail="Page not found.")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@router.get("/jobs/{job_id}")
def get_job(
    job_id: str,
    user: CurrentUser = Depends(current_user),
    db: Session = Depends(get_db),
):
    job = db.scalar(
        select(AgentJob).where(
            AgentJob.id == job_id,
            AgentJob.tenant_id == user.tenant_id,
        )
    )
    # Students see only their own picture videos and maths; staff see their current workspace.
    if not job or (is_student(user.role) and job.agent_type not in STUDENT_JOB_TYPES):
        raise HTTPException(status_code=404, detail="Job not found.")
    # A job of the other workspace's tools points there. Old job types stay viewable.
    if job.agent_type in STAFF_JOB_TYPES and job.agent_type not in job_types_for(user):
        raise _wrong_workspace("researcher" if job.agent_type in RESEARCH_JOB_TYPES else "teacher")
    return _serialize_job(db, job)
