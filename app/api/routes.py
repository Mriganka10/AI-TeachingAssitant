import mimetypes
import tempfile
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
from app.agents.prompts import RESEARCH_SYSTEM, TEACHING_SYSTEM
from app.agents.retrieval import retrieve_context
from app.agents.revision import build_revision
from app.artifacts.generator import create_artifacts
from app.artifacts.video import create_teaching_video
from app.core.audit import audit
from app.core.user_messages import public_message
from app.core.auth import CurrentUser, auth_service, current_user, is_student, portal_cookie_name
from app.core.config import settings
from app.core.database import SessionLocal, get_db
from app.core.documents import extract_text
from app.core.job_queue import enqueue_agent_job
from app.core.languages import normalize_language
from app.core.models import AgentJob, Artifact, SourceDocument, new_id
from app.core.storage import checksum, storage
from app.schemas import (
    PortalSwitch,
    ExplainerLength,
    ExplainerMode,
    OTPRequest,
    OTPVerify,
    ResearchRequest,
    TeachingRequest,
)

router = APIRouter(prefix="/api")

# Each workspace has its own tools. A staff account can use both, one workspace at a time.
TEACHER_JOB_TYPES = ("teaching", "image_explainer", "equation", "grading")
RESEARCH_JOB_TYPES = ("research",)
STAFF_JOB_TYPES = (*TEACHER_JOB_TYPES, *RESEARCH_JOB_TYPES)
STUDENT_JOB_TYPES = ("image_explainer", "equation")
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


def job_types_for(user: CurrentUser) -> tuple[str, ...]:
    if is_student(user.role):
        return STUDENT_JOB_TYPES
    return RESEARCH_JOB_TYPES if user.portal == "researcher" else TEACHER_JOB_TYPES


def collections_for(user: CurrentUser) -> tuple[str, ...]:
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
    portal = "student" if is_student(user.role) else payload.portal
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
    return {"email": user.email, "role": user.role, "portal": portal}


@router.post("/auth/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    auth_service.logout(db, request.cookies.get(settings.cookie_name))
    response.delete_cookie(settings.cookie_name)
    response.delete_cookie(portal_cookie_name())
    return {"message": "Signed out."}


@router.get("/auth/me")
def me(user: CurrentUser = Depends(current_user)):
    return {"email": user.email, "role": user.role, "tenant_id": user.tenant_id, "portal": user.portal}


@router.post("/auth/portal")
def switch_portal(
    payload: PortalSwitch,
    response: Response,
    request: Request,
    user: CurrentUser = Depends(staff_user),
    db: Session = Depends(get_db),
):
    """Move this session between the Teaching and Research workspaces (no new sign-in)."""
    _set_portal_cookie(response, payload.portal)
    audit(
        db,
        tenant_id=user.tenant_id,
        actor_email=user.email,
        event_type="auth.portal_switched",
        status="success",
        request=request,
        details={"portal": payload.portal},
    )
    return {"email": user.email, "role": user.role, "tenant_id": user.tenant_id, "portal": payload.portal}


@router.post("/documents")
async def upload_document(
    request: Request,
    collection: str = Form(...),
    file: UploadFile = File(...),
    user: CurrentUser = Depends(staff_user),
    db: Session = Depends(get_db),
):
    if collection not in collections_for(user):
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


@router.get("/documents")
def list_documents(
    user: CurrentUser = Depends(staff_user), db: Session = Depends(get_db)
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
    user: CurrentUser = Depends(teacher_user),
    db: Session = Depends(get_db),
):
    return _enqueue_agent("teaching", payload.model_dump(), background_tasks, request, user, db)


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
    image: UploadFile = File(...),
    prompt: str = Form("", max_length=1000),
    mode: ExplainerMode = Form("camera"),
    length: ExplainerLength = Form("standard"),
    language: str = Form("English", max_length=40),
    user: CurrentUser = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Students and teachers upload one picture and ask about it; the video tours it part by part."""
    require_teaching_or_student(user)
    if not settings.student_video_enabled:
        raise HTTPException(status_code=503, detail="The picture explainer is switched off.")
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
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as temp:
        temp.write(content)
        temp_path = Path(temp.name)
    try:
        _check_picture(temp_path)
        document = SourceDocument(
            tenant_id=user.tenant_id,
            uploaded_by=user.email,
            collection="student_images",
            filename=Path(image.filename or f"picture{suffix}").name,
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
        "prompt": prompt.strip(),
        "mode": mode,
        "length": length,
        "language": normalize_language(language),
    }
    return _enqueue_agent("image_explainer", payload, background_tasks, request, user, db)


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


@router.post("/agents/grading")
async def grading_agent(
    background_tasks: BackgroundTasks,
    request: Request,
    question: str = Form(..., min_length=1, max_length=8000),
    title: str = Form("", max_length=300),
    model_answer: str = Form("", max_length=8000),
    rubric: str = Form("", max_length=8000),
    max_marks: int = Form(10, ge=1, le=1000),
    language: str = Form("English", max_length=40),
    files: list[UploadFile] = File(...),
    user: CurrentUser = Depends(teacher_user),
    db: Session = Depends(get_db),
):
    """Mark a pile of answer sheets: one file per student, or several pages named
    "Asha page 1.jpg", "Asha page 2.jpg"... which are joined into one answer."""
    from app.agents.grading import ANSWER_SUFFIXES, student_name_from_file

    uploads = [item for item in files if item.filename]
    if not uploads:
        raise HTTPException(status_code=422, detail="Add at least one answer sheet.")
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
        "question": question.strip(),
        "model_answer": model_answer.strip(),
        "rubric": rubric.strip(),
        "max_marks": max_marks,
        "language": normalize_language(language),
        "answers": [{"student": name, "document_ids": ids} for name, ids in students.items()],
        "answer_count": len(students),
    }
    return _enqueue_agent("grading", payload, background_tasks, request, user, db)


SUPPORTED_JOB_TYPES = (*STAFF_JOB_TYPES, *STUDENT_JOB_TYPES)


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
    }
    return {**review, "request": request_summary, "manuscript": outline}, model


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
    job = AgentJob(
        tenant_id=user.tenant_id,
        created_by=user.email,
        agent_type=agent_type,
        request_payload=payload,
    )
    db.add(job)
    db.commit()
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
            result = job.result_payload
            model = job.model or settings.openai_model
        elif agent_type == "research":
            result, model = _review_manuscript(db, job, payload)
            job.result_payload = result
            job.model = model
            job.status = "content_ready"
            job.error_message = None
            db.commit()
        else:
            system_prompt = TEACHING_SYSTEM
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
            model_payload = {**payload, "uploaded_context": contexts}
            result, model = llm.generate(
                agent_type=agent_type,
                system=system_prompt,
                payload=model_payload,
                use_web_search=payload.get("use_web_search", False),
            )
            # The video, slides and documents read the lesson language from the result.
            result = {**result, "language": normalize_language(payload.get("language"))}
            # Make validated content available to the browser before DOCX, PDF, and PPTX export.
            job.result_payload = result
            job.model = model
            job.status = "content_ready"
            job.error_message = None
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
        for path in paths:
            _persist_artifact(db, path, tenant_id=tenant_id, job_id=job.id)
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
    except Exception as exc:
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


def _answer_sheets(db: Session, job: AgentJob) -> list:
    """The answers to mark, from uploaded files or from a class assignment's submissions."""
    from app.agents.grading import sheet_from_files
    from app.core.models import Submission

    payload = job.request_payload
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
                sheet_from_files(item.id, item.student_name or item.email, files, text=item.text or "")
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
        sheets.append(sheet_from_files(",".join(d.id for d in documents), answer["student"], files))
    return sheets


def _run_grading(db: Session, job: AgentJob) -> None:
    """Fix one marking scheme, mark every answer, write the report files and save the grades."""
    from app.agents.grading import grade_answers, marking_scheme, summarize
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
            }
        )
    max_marks = int(payload.get("max_marks") or 10)
    if job.result_payload:
        result, model = job.result_payload, job.model or settings.openai_model
    else:
        sheets = _answer_sheets(db, job)
        if not sheets:
            raise RuntimeError("There are no answers to mark.")
        scheme, model = marking_scheme(
            question=payload["question"],
            model_answer=payload.get("model_answer", ""),
            rubric=payload.get("rubric", ""),
            max_marks=max_marks,
            language=payload.get("language", "English"),
        )
        grades = grade_answers(
            sheets,
            question=payload["question"],
            model_answer=payload.get("model_answer", ""),
            scheme=scheme,
            max_marks=max_marks,
            language=payload.get("language", "English"),
        )
        result = {
            "title": payload.get("title") or "Graded answers",
            "question": payload["question"],
            "max_marks": max_marks,
            "language": payload.get("language", "English"),
            "scheme": scheme,
            "grades": grades,
            "summary": summarize(grades, max_marks),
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
            submission.grade = {key: value for key, value in grade.items() if key not in {"key", "source"}}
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
    import re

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


def _persist_artifact(db: Session, path: Path, *, tenant_id: str, job_id: str) -> Artifact:
    artifact = Artifact(
        tenant_id=tenant_id,
        job_id=job_id,
        artifact_type=path.suffix.lstrip("."),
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
        "request": job.request_payload,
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
