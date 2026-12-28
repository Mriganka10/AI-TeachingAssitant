"""Classroom tools: classes with share links, live QR quizzes, assignments with AI grading.

Who can do what:
* Teachers and researchers (staff) create classes, quizzes and assignments, share lessons and
  picture videos with a class, and grade.
* Students join a class with its link, QR code or join code. Inside a class they see what the
  teacher shared, open quizzes and submit assignments. They only ever get the student files of a
  shared lesson (slides and video), never the teacher's guide.
* Anyone with a quiz's QR code or 6-digit code can take an open quiz on their phone without
  signing in; they type their name. Answers are checked on the server and the correct answers
  are only sent back after submitting.
* A quiz runs in one of two modes. "self": students answer every question at their own pace.
  "live": the teacher runs it as a game on the projector - one question at a time with a
  countdown, points for fast right answers, and a leaderboard after each question.
"""

from __future__ import annotations

import csv
import hashlib
import io
import secrets
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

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
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.agents import quiz as quiz_agent
from app.agents.grading import ANSWER_SUFFIXES, IMAGE_SUFFIXES
from app.agents.structured import StructuredCallError
from app.api.routes import (
    _enqueue_agent,
    collections_for,
    require_teaching_or_student,
    teacher_user,
)
from app.core.audit import audit
from app.core.auth import CurrentUser, current_user, is_student
from app.core.config import settings
from app.core.database import get_db
from app.core.languages import normalize_language
from app.core.models import (
    AgentJob,
    Artifact,
    Assignment,
    ClassMember,
    Classroom,
    ClassShare,
    Quiz,
    QuizResponse,
    SourceDocument,
    Submission,
)
from app.core.qr import qr_png
from app.core.storage import storage
from app.schemas import (
    AssignmentCreate,
    AssignmentUpdate,
    ClassCreate,
    ClassJoin,
    ClassShareCreate,
    ClassUpdate,
    GradeEdit,
    LiveAnswer,
    LiveStart,
    QuizCreate,
    QuizJoin,
    QuizSubmit,
    QuizUpdate,
)

router = APIRouter(prefix="/api")

JOIN_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O or 1/I
# Which files of a shared item a student may open.
STUDENT_FILES = {"lesson": {"pptx", "mp4"}, "video": {"mp4"}}
SHARE_JOB_TYPES = {"lesson": "teaching", "video": "image_explainer"}
SUBMISSION_FILES = 6


def now() -> datetime:
    return datetime.now(UTC)


def public_url(request: Request, path: str) -> str:
    """A link students' phones can open. Set PUBLIC_APP_URL when the teacher uses localhost."""
    base = (settings.public_app_url or str(request.base_url)).rstrip("/")
    return f"{base}/{path.lstrip('/')}"


def optional_user(request: Request, db: Session = Depends(get_db)) -> CurrentUser | None:
    if not request.cookies.get(settings.cookie_name):
        return None
    try:
        return current_user(request, db)
    except HTTPException:
        return None


def student_user(user: CurrentUser = Depends(current_user)) -> CurrentUser:
    if not is_student(user.role):
        raise HTTPException(
            status_code=403,
            detail="Joining and submitting are for student accounts. Sign in as a student to join a class.",
        )
    return user


def _png(data: bytes) -> Response:
    return Response(content=data, media_type="image/png", headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------------------
# Classes and share links
# ---------------------------------------------------------------------------


def _new_join_code(db: Session) -> str:
    for _ in range(50):
        code = "".join(secrets.choice(JOIN_ALPHABET) for _ in range(6))
        if not db.scalar(select(Classroom.id).where(Classroom.join_code == code)):
            return code
    raise HTTPException(status_code=503, detail="Could not create a join code. Please try again.")


def _owned_class(db: Session, class_id: str, user: CurrentUser) -> Classroom:
    classroom = db.get(Classroom, class_id)
    if not classroom or classroom.tenant_id != user.tenant_id or classroom.owner_email != user.email:
        raise HTTPException(status_code=404, detail="Class not found.")
    return classroom


def _membership(db: Session, class_id: str, user: CurrentUser) -> ClassMember | None:
    return db.scalar(
        select(ClassMember).where(ClassMember.class_id == class_id, ClassMember.email == user.email)
    )


def _member_class(db: Session, class_id: str, user: CurrentUser) -> Classroom:
    classroom = db.get(Classroom, class_id)
    if not classroom or classroom.is_archived or not _membership(db, class_id, user):
        raise HTTPException(status_code=404, detail="Class not found.")
    return classroom


def _class_links(request: Request, classroom: Classroom) -> dict:
    return {
        "join_code": classroom.join_code,
        "share_url": public_url(request, f"join/{classroom.share_token}"),
    }


def _class_summary(db: Session, classroom: Classroom) -> dict:
    members = db.scalar(select(func.count()).select_from(ClassMember).where(ClassMember.class_id == classroom.id))
    return {
        "id": classroom.id,
        "name": classroom.name,
        "subject": classroom.subject,
        "teacher": classroom.owner_email,
        "members": members or 0,
        "joining_open": classroom.joining_open,
        "is_archived": classroom.is_archived,
        "created_at": classroom.created_at,
    }


@router.post("/classes")
def create_class(
    payload: ClassCreate,
    request: Request,
    user: CurrentUser = Depends(teacher_user),
    db: Session = Depends(get_db),
):
    classroom = Classroom(
        tenant_id=user.tenant_id,
        owner_email=user.email,
        name=payload.name.strip(),
        subject=payload.subject.strip(),
        join_code=_new_join_code(db),
        share_token=secrets.token_urlsafe(16),
    )
    db.add(classroom)
    db.commit()
    audit(
        db,
        tenant_id=user.tenant_id,
        actor_email=user.email,
        event_type="class.created",
        status="success",
        request=request,
        entity_type="class",
        entity_id=classroom.id,
    )
    return {**_class_summary(db, classroom), **_class_links(request, classroom)}


@router.get("/classes")
def list_classes(request: Request, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    require_teaching_or_student(user)
    if is_student(user.role):
        classes = db.scalars(
            select(Classroom)
            .join(ClassMember, ClassMember.class_id == Classroom.id)
            .where(ClassMember.email == user.email, Classroom.is_archived.is_(False))
            .order_by(ClassMember.joined_at.desc())
        ).all()
        return [_class_summary(db, item) for item in classes]
    classes = db.scalars(
        select(Classroom)
        .where(Classroom.tenant_id == user.tenant_id, Classroom.owner_email == user.email)
        .order_by(Classroom.is_archived.asc(), Classroom.created_at.desc())
    ).all()
    return [{**_class_summary(db, item), **_class_links(request, item)} for item in classes]


@router.get("/classes/{class_id}")
def get_class(
    class_id: str,
    request: Request,
    user: CurrentUser = Depends(current_user),
    db: Session = Depends(get_db),
):
    require_teaching_or_student(user)
    if is_student(user.role):
        classroom = _member_class(db, class_id, user)
        return {
            **_class_summary(db, classroom),
            "shares": [_student_share(db, request, share, user) for share in _shares(db, classroom.id)],
            "assignments": [_student_assignment(db, item, user) for item in _assignments(db, classroom.id)],
        }
    classroom = _owned_class(db, class_id, user)
    members = db.scalars(
        select(ClassMember).where(ClassMember.class_id == classroom.id).order_by(ClassMember.joined_at.asc())
    ).all()
    return {
        **_class_summary(db, classroom),
        **_class_links(request, classroom),
        "member_list": [
            {"id": m.id, "email": m.email, "name": m.display_name, "joined_at": m.joined_at} for m in members
        ],
        "shares": [_staff_share(db, request, share) for share in _shares(db, classroom.id)],
        "assignments": [_staff_assignment(db, item) for item in _assignments(db, classroom.id)],
    }


@router.patch("/classes/{class_id}")
def update_class(
    class_id: str,
    payload: ClassUpdate,
    request: Request,
    user: CurrentUser = Depends(teacher_user),
    db: Session = Depends(get_db),
):
    classroom = _owned_class(db, class_id, user)
    for field in ("name", "subject", "joining_open", "is_archived"):
        value = getattr(payload, field)
        if value is not None:
            setattr(classroom, field, value.strip() if isinstance(value, str) else value)
    db.commit()
    return {**_class_summary(db, classroom), **_class_links(request, classroom)}


@router.post("/classes/{class_id}/new-link")
def renew_class_link(
    class_id: str,
    request: Request,
    user: CurrentUser = Depends(teacher_user),
    db: Session = Depends(get_db),
):
    """Replace the link and join code (the old ones stop working). Members stay in the class."""
    classroom = _owned_class(db, class_id, user)
    classroom.join_code = _new_join_code(db)
    classroom.share_token = secrets.token_urlsafe(16)
    db.commit()
    return {**_class_summary(db, classroom), **_class_links(request, classroom)}


@router.get("/classes/{class_id}/qr.png")
def class_qr(class_id: str, request: Request, user: CurrentUser = Depends(teacher_user), db: Session = Depends(get_db)):
    classroom = _owned_class(db, class_id, user)
    return _png(qr_png(_class_links(request, classroom)["share_url"]))


@router.delete("/classes/{class_id}/members/{member_id}")
def remove_member(
    class_id: str, member_id: str, user: CurrentUser = Depends(teacher_user), db: Session = Depends(get_db)
):
    classroom = _owned_class(db, class_id, user)
    member = db.get(ClassMember, member_id)
    if not member or member.class_id != classroom.id:
        raise HTTPException(status_code=404, detail="Student not found in this class.")
    db.delete(member)
    db.commit()
    return {"removed": member_id}


def _find_class_by_code(db: Session, code: str) -> Classroom | None:
    code = code.strip()
    return db.scalar(
        select(Classroom).where((Classroom.share_token == code) | (Classroom.join_code == code.upper()))
    )


@router.get("/classes/lookup/{code}")
def lookup_class(code: str, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    """What the join page shows before the student confirms: class name and teacher."""
    classroom = _find_class_by_code(db, code)
    if not classroom or classroom.is_archived:
        raise HTTPException(status_code=404, detail="This class link is not valid. Ask your teacher for a new one.")
    member = _membership(db, classroom.id, user)
    return {
        "id": classroom.id,
        "name": classroom.name,
        "subject": classroom.subject,
        "teacher": classroom.owner_email,
        "joining_open": classroom.joining_open,
        "already_member": bool(member),
    }


@router.post("/classes/join")
def join_class(
    payload: ClassJoin,
    request: Request,
    user: CurrentUser = Depends(student_user),
    db: Session = Depends(get_db),
):
    classroom = _find_class_by_code(db, payload.code)
    if not classroom or classroom.is_archived:
        raise HTTPException(status_code=404, detail="No class has this code. Check it and try again.")
    existing = _membership(db, classroom.id, user)
    if existing:
        return {**_class_summary(db, classroom), "joined": False}
    if not classroom.joining_open:
        raise HTTPException(status_code=403, detail="This class is not accepting new students right now.")
    name = payload.display_name.strip() or user.name or user.email.split("@")[0].replace(".", " ").title()
    db.add(ClassMember(class_id=classroom.id, user_id=user.id, email=user.email, display_name=name[:120]))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
    audit(
        db,
        tenant_id=classroom.tenant_id,
        actor_email=user.email,
        event_type="class.joined",
        status="success",
        request=request,
        entity_type="class",
        entity_id=classroom.id,
    )
    return {**_class_summary(db, classroom), "joined": True}


@router.post("/classes/{class_id}/leave")
def leave_class(class_id: str, user: CurrentUser = Depends(student_user), db: Session = Depends(get_db)):
    member = _membership(db, class_id, user)
    if member:
        db.delete(member)
        db.commit()
    return {"left": class_id}


# --- Shared lessons, videos and quizzes -------------------------------------------------------


def _shares(db: Session, class_id: str) -> list[ClassShare]:
    return db.scalars(
        select(ClassShare).where(ClassShare.class_id == class_id).order_by(ClassShare.created_at.desc())
    ).all()


@router.post("/classes/{class_id}/shares")
def share_with_class(
    class_id: str,
    payload: ClassShareCreate,
    request: Request,
    user: CurrentUser = Depends(teacher_user),
    db: Session = Depends(get_db),
):
    classroom = _owned_class(db, class_id, user)
    if payload.kind == "quiz":
        quiz = _owned_quiz(db, payload.ref_id, user)
        title = quiz.title
        if not quiz.class_id:
            quiz.class_id = classroom.id
    else:
        job = db.scalar(
            select(AgentJob).where(
                AgentJob.id == payload.ref_id,
                AgentJob.tenant_id == user.tenant_id,
                AgentJob.agent_type == SHARE_JOB_TYPES[payload.kind],
            )
        )
        if not job:
            raise HTTPException(status_code=404, detail="That lesson or video was not found.")
        if job.status != "completed":
            raise HTTPException(status_code=409, detail="Share it once it is ready.")
        from app.api.routes import _job_title

        title = _job_title(job)
    existing = db.scalar(
        select(ClassShare).where(
            ClassShare.class_id == classroom.id, ClassShare.kind == payload.kind, ClassShare.ref_id == payload.ref_id
        )
    )
    if existing:
        existing.note = payload.note.strip()
        db.commit()
        return _staff_share(db, request, existing)
    share = ClassShare(
        class_id=classroom.id,
        kind=payload.kind,
        ref_id=payload.ref_id,
        title=title[:300],
        note=payload.note.strip(),
        shared_by=user.email,
    )
    db.add(share)
    db.commit()
    return _staff_share(db, request, share)


@router.delete("/classes/{class_id}/shares/{share_id}")
def unshare(class_id: str, share_id: str, user: CurrentUser = Depends(teacher_user), db: Session = Depends(get_db)):
    classroom = _owned_class(db, class_id, user)
    share = db.get(ClassShare, share_id)
    if not share or share.class_id != classroom.id:
        raise HTTPException(status_code=404, detail="Not shared with this class.")
    db.delete(share)
    db.commit()
    return {"removed": share_id}


def _share_artifacts(db: Session, share: ClassShare) -> list[dict]:
    allowed = STUDENT_FILES.get(share.kind)
    if not allowed:
        return []
    artifacts = db.scalars(
        select(Artifact).where(Artifact.job_id == share.ref_id).order_by(Artifact.created_at.asc())
    ).all()
    return [
        {"id": item.id, "type": item.artifact_type, "filename": item.filename, "size_bytes": item.size_bytes}
        for item in artifacts
        if item.artifact_type in allowed
    ]


def _quiz_brief(request: Request, quiz: Quiz | None) -> dict:
    if not quiz:
        return {"missing": True}
    return {
        "code": quiz.code,
        "status": quiz.status,
        "play_url": public_url(request, f"q/{quiz.code}"),
        "question_count": len(quiz.questions or []),
    }


def _staff_share(db: Session, request: Request, share: ClassShare) -> dict:
    base = {"id": share.id, "kind": share.kind, "ref_id": share.ref_id, "title": share.title, "note": share.note,
            "created_at": share.created_at}
    if share.kind == "quiz":
        return {**base, "quiz": _quiz_brief(request, db.get(Quiz, share.ref_id))}
    return {**base, "files": _share_artifacts(db, share)}


def _student_share(db: Session, request: Request, share: ClassShare, user: CurrentUser) -> dict:
    base = {"id": share.id, "kind": share.kind, "title": share.title, "note": share.note,
            "created_at": share.created_at}
    if share.kind == "quiz":
        quiz = db.get(Quiz, share.ref_id)
        brief = _quiz_brief(request, quiz)
        if quiz and quiz.status == "draft":
            return {}
        mine = quiz and db.scalar(
            select(QuizResponse).where(QuizResponse.quiz_id == quiz.id, QuizResponse.email == user.email)
        )
        if mine:
            brief["my_score"] = {"score": mine.score, "total": mine.total}
        return {**base, "quiz": brief}
    return {**base, "files": _share_artifacts(db, share)}


def class_member_can_open(db: Session, artifact: Artifact, user: CurrentUser) -> bool:
    """A student may open a student file of a lesson or video shared with one of their classes."""
    shares = db.scalars(
        select(ClassShare)
        .join(Classroom, Classroom.id == ClassShare.class_id)
        .join(ClassMember, ClassMember.class_id == Classroom.id)
        .where(
            ClassShare.ref_id == artifact.job_id,
            ClassShare.kind.in_(tuple(STUDENT_FILES)),
            ClassMember.email == user.email,
            Classroom.is_archived.is_(False),
            Classroom.tenant_id == artifact.tenant_id,
        )
    ).all()
    return any(artifact.artifact_type in STUDENT_FILES[share.kind] for share in shares)


# ---------------------------------------------------------------------------
# Live QR quizzes
# ---------------------------------------------------------------------------


def _new_quiz_code(db: Session) -> str:
    for _ in range(80):
        code = f"{secrets.randbelow(900000) + 100000}"
        if not db.scalar(select(Quiz.id).where(Quiz.code == code)):
            return code
    raise HTTPException(status_code=503, detail="Could not create a quiz code. Please try again.")


def _owned_quiz(db: Session, quiz_id: str, user: CurrentUser) -> Quiz:
    quiz = db.get(Quiz, quiz_id)
    if not quiz or quiz.tenant_id != user.tenant_id or quiz.owner_email != user.email:
        raise HTTPException(status_code=404, detail="Quiz not found.")
    return quiz


def _responses(db: Session, quiz_id: str) -> list[QuizResponse]:
    return db.scalars(
        select(QuizResponse).where(QuizResponse.quiz_id == quiz_id).order_by(QuizResponse.submitted_at.asc())
    ).all()


def _quiz_view(db: Session, request: Request, quiz: Quiz, *, with_results: bool = True) -> dict:
    view = {
        "id": quiz.id,
        "title": quiz.title,
        "language": quiz.language,
        "status": quiz.status,
        "code": quiz.code,
        "shuffle": quiz.shuffle,
        "class_id": quiz.class_id,
        "source": quiz.source,
        "play_url": public_url(request, f"q/{quiz.code}"),
        "questions": quiz.questions,
        "mode": quiz.mode or "self",
        "seconds_per_question": quiz.seconds_per_question or 20,
        "live": quiz.live,
        "created_at": quiz.created_at,
        "opened_at": quiz.opened_at,
        "closed_at": quiz.closed_at,
    }
    responses = _responses(db, quiz.id)
    view["response_count"] = len(responses)
    if with_results:
        plain = [{"answers": item.answers} for item in responses]
        total = len(quiz.questions or [])
        view["stats"] = quiz_agent.question_stats(quiz.questions or [], plain)
        view["average"] = round(sum(r.score for r in responses) / len(responses), 1) if responses else None
        live = (quiz.mode or "self") == "live"
        order = (lambda r: (-(r.points or 0), -r.score)) if live else (lambda r: (-r.score, r.seconds_taken or 10**9))
        view["responses"] = [
            {
                "name": item.name,
                "roll_number": item.roll_number,
                "email": item.email,
                "score": item.score,
                "total": item.total or total,
                "points": item.points or 0,
                "seconds_taken": item.seconds_taken,
                "submitted_at": item.submitted_at,
            }
            for item in sorted(responses, key=order)
        ]
    return view


@router.post("/quizzes")
def create_quiz(
    payload: QuizCreate,
    request: Request,
    user: CurrentUser = Depends(teacher_user),
    db: Session = Depends(get_db),
):
    language = normalize_language(payload.language)
    source: dict = {"type": payload.source}
    model = None
    if payload.source == "manual":
        questions = quiz_agent.clean_questions([item.model_dump() for item in payload.questions])
        title = payload.title.strip() or "Quiz"
    elif payload.source == "lesson":
        job = db.scalar(
            select(AgentJob).where(
                AgentJob.id == payload.lesson_job_id,
                AgentJob.tenant_id == user.tenant_id,
                AgentJob.agent_type == "teaching",
            )
        )
        if not job or not job.result_payload:
            raise HTTPException(status_code=404, detail="That lesson was not found or is not written yet.")
        questions = quiz_agent.questions_from_lesson(job.result_payload)[: payload.count]
        title = payload.title.strip() or f"Quiz: {job.result_payload.get('title') or job.request_payload.get('topic')}"
        language = normalize_language(job.result_payload.get("language") or language)
        source.update({"lesson_job_id": job.id})
    else:
        topic = payload.topic.strip()
        if len(topic) < 2:
            raise HTTPException(status_code=422, detail="Type the topic the quiz is about.")
        try:
            title, questions, model = quiz_agent.generate_questions(
                topic=topic,
                count=min(payload.count, settings.quiz_max_questions),
                level=payload.level,
                language=language,
                instructions=payload.instructions,
                types=payload.types,
            )
        except (quiz_agent.QuizError, StructuredCallError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        title = payload.title.strip() or title
        source.update({"topic": topic, "level": payload.level, "model": model})
    return _save_new_quiz(db, request, user, title=title, language=language, source=source,
                          questions=questions, class_id=payload.class_id)


def _save_new_quiz(db: Session, request: Request, user: CurrentUser, *, title: str, language: str,
                   source: dict, questions: list[dict], class_id: str | None) -> dict:
    if not questions:
        raise HTTPException(status_code=422, detail="The quiz has no usable questions.")
    if class_id:
        class_id = _owned_class(db, class_id, user).id
    quiz = Quiz(
        tenant_id=user.tenant_id,
        owner_email=user.email,
        class_id=class_id,
        title=title[:300],
        language=language,
        source=source,
        questions=questions,
        code=_new_quiz_code(db),
    )
    db.add(quiz)
    db.flush()
    if class_id:
        db.add(ClassShare(class_id=class_id, kind="quiz", ref_id=quiz.id, title=quiz.title, shared_by=user.email))
    db.commit()
    audit(
        db,
        tenant_id=user.tenant_id,
        actor_email=user.email,
        event_type="quiz.created",
        status="success",
        request=request,
        entity_type="quiz",
        entity_id=quiz.id,
        details={"source": source.get("type"), "questions": len(questions)},
    )
    return _quiz_view(db, request, quiz)


MATERIAL_MAX_MB = 20
MATERIAL_TYPES = {".png", ".jpg", ".jpeg", ".webp", ".pdf", ".docx", ".txt", ".md"}


def _material_from_upload(name: str, raw: bytes) -> tuple[str, list[bytes]]:
    """(text, page pictures) from a photo of a page, a PDF, a Word or a text file."""
    from app.agents.grading import answer_image
    from app.core.documents import extract_text

    suffix = Path(name or "").suffix.lower()
    if suffix not in MATERIAL_TYPES:
        raise HTTPException(status_code=415, detail="Use a photo (JPG, PNG), a PDF, a Word file or a text file.")
    if suffix in {".png", ".jpg", ".jpeg", ".webp"}:
        try:
            return "", [answer_image(raw)]
        except Exception as exc:
            raise HTTPException(status_code=422, detail="This picture could not be read.") from exc
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / f"material{suffix}"
        path.write_bytes(raw)
        if suffix == ".pdf":
            import fitz  # PyMuPDF

            try:
                with fitz.open(path) as document:
                    text = "\n".join(page.get_text() for page in list(document)[:60])
                    pictures: list[bytes] = []
                    if len(text.strip()) < 200:  # a scanned PDF: read the first pages as pictures
                        for page in list(document)[:4]:
                            pixmap = page.get_pixmap(dpi=130)
                            pictures.append(answer_image(pixmap.tobytes("png")))
            except Exception as exc:
                raise HTTPException(status_code=422, detail="This PDF could not be opened.") from exc
            return text, pictures
        try:
            return extract_text(path), []
        except Exception as exc:
            raise HTTPException(status_code=422, detail="This file could not be read.") from exc


@router.post("/quizzes/from-material")
async def create_quiz_from_material(
    request: Request,
    file: UploadFile | None = File(default=None),
    document_id: str = Form(default="", max_length=64),
    title: str = Form(default="", max_length=300),
    count: int = Form(default=10, ge=1, le=30),
    level: str = Form(default="intermediate", max_length=20),
    language: str = Form(default="English", max_length=40),
    instructions: str = Form(default="", max_length=2000),
    types: str = Form(default="choice", max_length=60),
    class_id: str = Form(default="", max_length=64),
    user: CurrentUser = Depends(teacher_user),
    db: Session = Depends(get_db),
):
    """AI writes the questions from a photo of a textbook page, a PDF or Word file, or one of the
    teacher's uploaded files."""
    language = normalize_language(language)
    kinds = [kind for kind in types.split(",") if kind in quiz_agent.TYPES] or ["choice"]
    text, pictures, name = "", [], ""
    if file is not None and file.filename:
        raw = await file.read(MATERIAL_MAX_MB * 1024 * 1024 + 1)
        if len(raw) > MATERIAL_MAX_MB * 1024 * 1024:
            raise HTTPException(status_code=413, detail=f"The file is larger than {MATERIAL_MAX_MB} MB.")
        text, pictures = _material_from_upload(file.filename, raw)
        name = Path(file.filename).stem
    elif document_id:
        document = db.get(SourceDocument, document_id)
        if not document or document.tenant_id != user.tenant_id or document.collection not in collections_for(user):
            raise HTTPException(status_code=404, detail="That file was not found.")
        text, name = document.extracted_text or "", Path(document.filename).stem
    else:
        raise HTTPException(status_code=422, detail="Choose a photo or a file first.")
    if len(text.strip()) < 40 and not pictures:
        raise HTTPException(status_code=422, detail="There is not enough readable text in this file to write questions.")
    try:
        made_title, questions, model = quiz_agent.generate_questions(
            topic="", count=min(count, settings.quiz_max_questions),
            level=level if level in {"introductory", "intermediate", "advanced"} else "intermediate",
            language=language, instructions=instructions, types=kinds, material_text=text, images=pictures,
        )
    except (quiz_agent.QuizError, StructuredCallError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    if made_title.startswith("Quick quiz: the material") and name:
        made_title = f"Quiz: {name}"
    source = {"type": "material", "file": name[:120], "document_id": document_id or None, "model": model}
    return _save_new_quiz(db, request, user, title=title.strip() or made_title, language=language,
                          source=source, questions=questions, class_id=class_id or None)


@router.get("/quizzes")
def list_quizzes(request: Request, user: CurrentUser = Depends(teacher_user), db: Session = Depends(get_db)):
    quizzes = db.scalars(
        select(Quiz)
        .where(Quiz.tenant_id == user.tenant_id, Quiz.owner_email == user.email)
        .order_by(Quiz.created_at.desc())
        .limit(100)
    ).all()
    return [
        {
            "id": quiz.id,
            "title": quiz.title,
            "status": quiz.status,
            "code": quiz.code,
            "question_count": len(quiz.questions or []),
            "response_count": db.scalar(
                select(func.count()).select_from(QuizResponse).where(QuizResponse.quiz_id == quiz.id)
            ),
            "created_at": quiz.created_at,
        }
        for quiz in quizzes
    ]


@router.get("/quizzes/{quiz_id}")
def get_quiz(quiz_id: str, request: Request, user: CurrentUser = Depends(teacher_user), db: Session = Depends(get_db)):
    return _quiz_view(db, request, _owned_quiz(db, quiz_id, user))


@router.patch("/quizzes/{quiz_id}")
def update_quiz(
    quiz_id: str,
    payload: QuizUpdate,
    request: Request,
    user: CurrentUser = Depends(teacher_user),
    db: Session = Depends(get_db),
):
    quiz = _owned_quiz(db, quiz_id, user)
    if payload.questions is not None:
        if quiz.status != "draft" or _responses(db, quiz.id):
            raise HTTPException(status_code=409, detail="Questions can only be changed before the quiz is opened.")
        questions = quiz_agent.clean_questions([item.model_dump() for item in payload.questions])
        if not questions:
            raise HTTPException(status_code=422, detail="Each question needs text, at least two different options and a correct answer.")
        quiz.questions = questions
    if payload.title is not None:
        quiz.title = payload.title.strip()
    if payload.shuffle is not None:
        quiz.shuffle = payload.shuffle
    db.commit()
    return _quiz_view(db, request, quiz)


@router.post("/quizzes/{quiz_id}/{action}")
def quiz_action(
    quiz_id: str,
    action: str,
    request: Request,
    user: CurrentUser = Depends(teacher_user),
    db: Session = Depends(get_db),
):
    quiz = _owned_quiz(db, quiz_id, user)
    if action == "open":
        if (quiz.mode or "self") == "live" and _responses(db, quiz.id):
            raise HTTPException(status_code=409, detail="This quiz was played as a game. Clear the answers first to reopen it.")
        quiz.status = "open"
        quiz.mode, quiz.live = "self", None
        quiz.opened_at = quiz.opened_at or now()
        quiz.closed_at = None
    elif action == "close":
        quiz.status = "closed"
        quiz.closed_at = now()
    elif action == "restart":
        # Clear every answer and start again (e.g. after a practice run).
        for response in _responses(db, quiz.id):
            db.delete(response)
        quiz.status = "draft"
        quiz.mode, quiz.live = "self", None
        quiz.opened_at = quiz.closed_at = None
    else:
        raise HTTPException(status_code=404, detail="Unknown action.")
    db.commit()
    return _quiz_view(db, request, quiz)


@router.delete("/quizzes/{quiz_id}")
def delete_quiz(quiz_id: str, user: CurrentUser = Depends(teacher_user), db: Session = Depends(get_db)):
    quiz = _owned_quiz(db, quiz_id, user)
    for response in _responses(db, quiz.id):
        db.delete(response)
    for share in db.scalars(select(ClassShare).where(ClassShare.kind == "quiz", ClassShare.ref_id == quiz.id)):
        db.delete(share)
    db.delete(quiz)
    db.commit()
    return {"deleted": quiz_id}


@router.get("/quizzes/{quiz_id}/qr.png")
def quiz_qr(quiz_id: str, request: Request, user: CurrentUser = Depends(teacher_user), db: Session = Depends(get_db)):
    quiz = _owned_quiz(db, quiz_id, user)
    return _png(qr_png(public_url(request, f"q/{quiz.code}")))


@router.get("/quizzes/{quiz_id}/results.csv")
def quiz_results_csv(quiz_id: str, user: CurrentUser = Depends(teacher_user), db: Session = Depends(get_db)):
    quiz = _owned_quiz(db, quiz_id, user)
    questions = quiz.questions or []
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    game = (quiz.mode or "self") == "live"
    writer.writerow(
        ["Name", "Roll number", "Email", "Score", "Out of", "Percent", *(["Points"] if game else []),
         "Seconds", "Submitted (UTC)", *[f"Q{i + 1}" for i in range(len(questions))]]
    )
    for response in _responses(db, quiz.id):
        by_id = {item["id"]: item for item in response.answers or []}
        cells = []
        for question in questions:
            item = by_id.get(question["id"]) or {}
            chosen = item.get("chosen")
            if chosen is None:
                cells.append("")
                continue
            shown = quiz_agent.answer_text(question, chosen) if quiz_agent.kind_of(question) == "number" \
                else "ABCDEF"[chosen]
            cells.append(f"{shown} {'✓' if item.get('correct') else '✗'}")
        total = response.total or len(questions)
        writer.writerow(
            [response.name, response.roll_number, response.email or "", response.score, total,
             round(100 * response.score / total) if total else 0, *([response.points or 0] if game else []),
             response.seconds_taken or "", response.submitted_at.strftime("%Y-%m-%d %H:%M"), *cells]
        )
    data = ("﻿" + buffer.getvalue()).encode("utf-8")
    name = "".join(ch if ch.isalnum() else "-" for ch in quiz.title.lower()).strip("-")[:50] or "quiz"
    return Response(
        content=data,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}-results.csv"'},
    )


# --- Taking a quiz (phones; no sign-in needed) -------------------------------------------------


def _play_quiz(db: Session, code: str) -> Quiz:
    quiz = db.scalar(select(Quiz).where(Quiz.code == code.strip()))
    if not quiz or quiz.status == "draft":
        raise HTTPException(status_code=404, detail="No open quiz has this code. Check the code with your teacher.")
    return quiz


def _participant_hash(token: str) -> str:
    return hashlib.sha256(f"{settings.secret_key}:{token}".encode()).hexdigest()


@router.get("/play/{code}")
def play_info(code: str, db: Session = Depends(get_db), user: CurrentUser | None = Depends(optional_user)):
    quiz = _play_quiz(db, code)
    return {
        "title": quiz.title,
        "status": quiz.status,
        "language": quiz.language,
        "question_count": len(quiz.questions or []),
        "mode": quiz.mode or "self",
        "signed_in_as": user.email if user and is_student(user.role) else None,
        "signed_in_name": user.name if user and is_student(user.role) else None,
    }


@router.post("/play/{code}/join")
def play_join(code: str, payload: QuizJoin, db: Session = Depends(get_db),
              user: CurrentUser | None = Depends(optional_user)):
    """Give the phone a private participant token and the questions (without answers).
    In a game, the player is added to the room now and the questions come one at a time."""
    quiz = _play_quiz(db, code)
    if quiz.status != "open":
        raise HTTPException(status_code=409, detail="This quiz has closed.")
    token = secrets.token_urlsafe(24)
    if (quiz.mode or "self") == "live":
        return _join_game(db, quiz, token, payload, user)
    return {
        "participant": token,
        "mode": "self",
        "title": quiz.title,
        "questions": quiz_agent.public_questions(quiz.questions or [], seed=token, shuffle=quiz.shuffle),
    }


@router.get("/play/{code}/questions")
def play_questions(code: str, participant: str, db: Session = Depends(get_db)):
    """Questions again after a page reload, in the same order as before."""
    quiz = _play_quiz(db, code)
    if len(participant) < 16:
        raise HTTPException(status_code=422, detail="Join the quiz again.")
    done = db.scalar(
        select(QuizResponse).where(
            QuizResponse.quiz_id == quiz.id, QuizResponse.participant_hash == _participant_hash(participant)
        )
    )
    if done and (quiz.mode or "self") == "live":
        return {"submitted": False, "mode": "live", "title": quiz.title}
    if done:
        return {"submitted": True, **_result_view(quiz, done)}
    if quiz.status != "open":
        raise HTTPException(status_code=409, detail="This quiz has closed.")
    return {
        "submitted": False,
        "title": quiz.title,
        "questions": quiz_agent.public_questions(quiz.questions or [], seed=participant, shuffle=quiz.shuffle),
    }


@router.post("/play/{code}/submit")
def play_submit(
    code: str,
    payload: QuizSubmit,
    db: Session = Depends(get_db),
    user: CurrentUser | None = Depends(optional_user),
):
    quiz = _play_quiz(db, code)
    participant_hash = _participant_hash(payload.participant)
    existing = db.scalar(
        select(QuizResponse).where(QuizResponse.quiz_id == quiz.id, QuizResponse.participant_hash == participant_hash)
    )
    if existing:
        return _result_view(quiz, existing)
    if quiz.status != "open":
        raise HTTPException(status_code=409, detail="This quiz closed before your answers arrived.")
    email = user.email if user and is_student(user.role) else None
    if email:
        earlier = db.scalar(select(QuizResponse).where(QuizResponse.quiz_id == quiz.id, QuizResponse.email == email))
        if earlier:
            return _result_view(quiz, earlier)
    count = db.scalar(select(func.count()).select_from(QuizResponse).where(QuizResponse.quiz_id == quiz.id))
    if (count or 0) >= settings.quiz_max_responses:
        raise HTTPException(status_code=409, detail="This quiz is full.")
    clean_name = " ".join(payload.name.split())[:120]
    if not clean_name:
        raise HTTPException(status_code=422, detail="Type your name first.")
    results, score = quiz_agent.score_answers(quiz.questions or [], payload.answers)
    response = QuizResponse(
        quiz_id=quiz.id,
        participant_hash=participant_hash,
        name=clean_name,
        roll_number=" ".join(payload.roll_number.split())[:60],
        email=email,
        answers=results,
        score=score,
        total=len(quiz.questions or []),
        seconds_taken=payload.seconds_taken,
    )
    db.add(response)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        response = db.scalar(
            select(QuizResponse).where(
                QuizResponse.quiz_id == quiz.id, QuizResponse.participant_hash == participant_hash
            )
        )
    return _result_view(quiz, response)


def _result_view(quiz: Quiz, response: QuizResponse) -> dict:
    """After submitting: the score, and for each question the right answer and why."""
    by_id = {item["id"]: item for item in response.answers or []}
    return {
        "title": quiz.title,
        "name": response.name,
        "score": response.score,
        "total": response.total or len(quiz.questions or []),
        "points": response.points or 0,
        "review": [
            {
                "id": question["id"],
                "type": quiz_agent.kind_of(question),
                "question": question["question"],
                "question_html": quiz_agent.rich(question["question"]),
                "options": question["options"],
                "answer": question["answer"],
                "chosen": (by_id.get(question["id"]) or {}).get("chosen"),
                "correct": bool((by_id.get(question["id"]) or {}).get("correct")),
                "your_answer": quiz_agent.answer_text(question, (by_id.get(question["id"]) or {}).get("chosen")),
                "correct_text": quiz_agent.correct_text(question),
                "explanation": question.get("explanation", ""),
                "explanation_html": quiz_agent.rich(question.get("explanation", "")),
            }
            for question in quiz.questions or []
        ],
    }


# ---------------------------------------------------------------------------
# Game mode: the teacher runs the quiz on the projector, one question at a time
# ---------------------------------------------------------------------------
#
# quiz.live = {"phase": "lobby" | "question" | "reveal" | "podium", "index": int,
#              "started_at": ISO time the current question appeared, "seconds": int}
# Phones and the projector poll; times are measured on the server, so a slow phone clock
# cannot win extra points.

LIVE_GRACE_SECONDS = 2  # answers sent just as the timer ends (network delay) still count


def _game(quiz: Quiz) -> dict:
    return dict(quiz.live or {"phase": "lobby", "index": -1, "seconds": quiz.seconds_per_question or 20})


def _elapsed(state: dict) -> float:
    started = state.get("started_at")
    if not started:
        return 0.0
    return max(0.0, (now() - datetime.fromisoformat(started)).total_seconds())


def _seconds_left(state: dict) -> int:
    if state.get("phase") != "question":
        return 0
    return max(0, round(state.get("seconds", 20) - _elapsed(state)))


def _current_question(quiz: Quiz, state: dict) -> dict | None:
    index = state.get("index", -1)
    questions = quiz.questions or []
    return questions[index] if 0 <= index < len(questions) else None


def _answer_for(response: QuizResponse, question_id: str) -> dict | None:
    return next((item for item in response.answers or [] if item.get("id") == question_id), None)


def _ranked(responses: list[QuizResponse]) -> list[QuizResponse]:
    return sorted(responses, key=lambda r: (-(r.points or 0), -r.score, r.submitted_at))


def _board(responses: list[QuizResponse], limit: int) -> list[dict]:
    return [{"rank": rank, "name": item.name, "points": item.points or 0, "score": item.score}
            for rank, item in enumerate(_ranked(responses)[:limit], start=1)]


def _join_game(db: Session, quiz: Quiz, token: str, payload: QuizJoin, user: CurrentUser | None) -> dict:
    state = _game(quiz)
    if state.get("phase") == "podium":
        raise HTTPException(status_code=409, detail="This game has finished.")
    name = " ".join(payload.name.split())[:120]
    if not name:
        raise HTTPException(status_code=422, detail="Type your name first.")
    email = user.email if user and is_student(user.role) else None
    player = email and db.scalar(select(QuizResponse).where(QuizResponse.quiz_id == quiz.id, QuizResponse.email == email))
    if player:  # the same signed-in student on another phone: carry on with their points
        player.participant_hash = _participant_hash(token)
    else:
        count = db.scalar(select(func.count()).select_from(QuizResponse).where(QuizResponse.quiz_id == quiz.id))
        if (count or 0) >= settings.quiz_max_responses:
            raise HTTPException(status_code=409, detail="This game is full.")
        db.add(QuizResponse(quiz_id=quiz.id, participant_hash=_participant_hash(token), name=name,
                            roll_number=" ".join(payload.roll_number.split())[:60], email=email, answers=[],
                            score=0, points=0, total=len(quiz.questions or []), seconds_taken=0))
    db.commit()
    return {"participant": token, "mode": "live", "title": quiz.title}


def _host_view(db: Session, request: Request, quiz: Quiz) -> dict:
    state = _game(quiz)
    responses = list(_responses(db, quiz.id))
    question = _current_question(quiz, state)
    view: dict[str, Any] = {
        "id": quiz.id, "title": quiz.title, "code": quiz.code, "status": quiz.status,
        "play_url": public_url(request, f"q/{quiz.code}"),
        "phase": state.get("phase"), "index": state.get("index", -1), "total": len(quiz.questions or []),
        "seconds": state.get("seconds", 20), "seconds_left": _seconds_left(state),
        "players": len(responses), "names": [item.name for item in responses[-60:]],
        "leaderboard": _board(responses, 10),
    }
    if question:
        answers = [a for a in (_answer_for(item, question["id"]) for item in responses) if a]
        view["answered"] = len(answers)
        public = quiz_agent.public_question(question)
        view["question"] = public
        if state.get("phase") in {"reveal", "podium"}:
            counts = [0] * len(question["options"])
            for item in answers:
                chosen = item.get("chosen")
                if isinstance(chosen, int) and 0 <= chosen < len(counts) and quiz_agent.kind_of(question) != "number":
                    counts[chosen] += 1
            view["reveal"] = {
                "answer": question["answer"], "correct_text": quiz_agent.correct_text(question),
                "correct_html": quiz_agent.rich(quiz_agent.correct_text(question)),
                "explanation_html": quiz_agent.rich(question.get("explanation", "")),
                "counts": counts, "right": sum(1 for item in answers if item.get("correct")),
                "wrong": sum(1 for item in answers if not item.get("correct")),
            }
    return view


def _set_game(quiz: Quiz, **changes) -> dict:
    state = {**_game(quiz), **changes}
    quiz.live = state  # a new dict, so the JSON column is saved
    return state


@router.post("/quizzes/{quiz_id}/live/start")
def live_start(quiz_id: str, payload: LiveStart, request: Request,
               user: CurrentUser = Depends(teacher_user), db: Session = Depends(get_db)):
    """Open the game room: phones can join; the projector shows the code and who has joined."""
    quiz = _owned_quiz(db, quiz_id, user)
    if _responses(db, quiz.id) and (quiz.mode or "self") != "live":
        raise HTTPException(status_code=409, detail="Students have already answered this quiz. Clear the answers first.")
    if not quiz.questions:
        raise HTTPException(status_code=422, detail="The quiz has no questions.")
    quiz.mode, quiz.status = "live", "open"
    quiz.seconds_per_question = payload.seconds
    quiz.opened_at, quiz.closed_at = quiz.opened_at or now(), None
    if not quiz.live or quiz.live.get("phase") == "podium":
        quiz.live = {"phase": "lobby", "index": -1, "seconds": payload.seconds}
    else:
        _set_game(quiz, seconds=payload.seconds)
    db.commit()
    audit(db, tenant_id=user.tenant_id, actor_email=user.email, event_type="quiz.game_started", status="success",
          request=request, entity_type="quiz", entity_id=quiz.id, details={"seconds": payload.seconds})
    return _host_view(db, request, quiz)


@router.get("/quizzes/{quiz_id}/live")
def live_host(quiz_id: str, request: Request, user: CurrentUser = Depends(teacher_user),
              db: Session = Depends(get_db)):
    return _host_view(db, request, _owned_quiz(db, quiz_id, user))


@router.post("/quizzes/{quiz_id}/live/{step}")
def live_step(quiz_id: str, step: str, request: Request, user: CurrentUser = Depends(teacher_user),
              db: Session = Depends(get_db)):
    """next: the next question (or the podium after the last). reveal: stop answers, show the
    right answer. end: straight to the podium."""
    quiz = _owned_quiz(db, quiz_id, user)
    if (quiz.mode or "self") != "live" or quiz.live is None:
        raise HTTPException(status_code=409, detail="Start the game first.")
    state = _game(quiz)
    phase = state.get("phase")
    if step == "next":
        if phase == "question":
            _set_game(quiz, phase="reveal")
        else:
            index = state.get("index", -1) + 1
            if index < len(quiz.questions or []):
                _set_game(quiz, phase="question", index=index, started_at=now().isoformat())
            else:
                _set_game(quiz, phase="podium")
                quiz.status, quiz.closed_at = "closed", now()
    elif step == "reveal":
        if phase == "question":
            _set_game(quiz, phase="reveal")
    elif step == "end":
        _set_game(quiz, phase="podium")
        quiz.status, quiz.closed_at = "closed", now()
    else:
        raise HTTPException(status_code=404, detail="Unknown step.")
    db.commit()
    return _host_view(db, request, quiz)


def _player(db: Session, quiz: Quiz, participant: str) -> QuizResponse:
    player = db.scalar(select(QuizResponse).where(QuizResponse.quiz_id == quiz.id,
                                                  QuizResponse.participant_hash == _participant_hash(participant)))
    if not player:
        raise HTTPException(status_code=404, detail="Join the game again.")
    return player


@router.get("/play/{code}/live")
def play_live(code: str, participant: str, db: Session = Depends(get_db)):
    """What a player's phone shows now. Polled every second or two."""
    quiz = _play_quiz(db, code)
    if len(participant) < 16:
        raise HTTPException(status_code=422, detail="Join the game again.")
    player = _player(db, quiz, participant)
    state = _game(quiz)
    phase = state.get("phase")
    question = _current_question(quiz, state)
    ranked = _ranked(list(_responses(db, quiz.id)))
    rank = next((position for position, item in enumerate(ranked, start=1) if item.id == player.id), None)
    view: dict[str, Any] = {
        "title": quiz.title, "phase": phase, "index": state.get("index", -1), "total": len(quiz.questions or []),
        "seconds": state.get("seconds", 20), "seconds_left": _seconds_left(state),
        "me": {"name": player.name, "points": player.points or 0, "score": player.score, "rank": rank,
               "players": len(ranked)},
    }
    if question and phase in {"question", "reveal"}:
        mine = _answer_for(player, question["id"])
        view["question"] = quiz_agent.public_question(question)
        view["answered"] = bool(mine)
        if phase == "reveal":
            view["result"] = {
                "correct": bool(mine and mine.get("correct")), "gained": (mine or {}).get("points", 0),
                "answered": bool(mine), "your_answer": quiz_agent.answer_text(question, (mine or {}).get("chosen")),
                "correct_text": quiz_agent.correct_text(question),
                "correct_html": quiz_agent.rich(quiz_agent.correct_text(question)),
                "explanation_html": quiz_agent.rich(question.get("explanation", "")),
            }
    if phase == "podium":
        view["podium"] = _board(ranked, 3)
    return view


@router.post("/play/{code}/answer")
def play_answer(code: str, payload: LiveAnswer, db: Session = Depends(get_db)):
    """One answer in a game. Only the current question, once, before time runs out."""
    quiz = _play_quiz(db, code)
    state = _game(quiz)
    question = _current_question(quiz, state)
    if state.get("phase") != "question" or not question or question["id"] != payload.question_id:
        raise HTTPException(status_code=409, detail="Too late - this question has finished.")
    elapsed = _elapsed(state)
    if elapsed > state.get("seconds", 20) + LIVE_GRACE_SECONDS:
        raise HTTPException(status_code=409, detail="Time is up for this question.")
    player = _player(db, quiz, payload.participant)
    if _answer_for(player, question["id"]):
        return {"accepted": True, "again": True}
    chosen, correct = quiz_agent.check_answer(question, payload.answer)
    if chosen is None:
        raise HTTPException(status_code=422, detail="Choose an answer." if quiz_agent.kind_of(question) != "number"
                            else "Type a number, e.g. 12.5")
    gained = quiz_agent.live_points(correct, elapsed, state.get("seconds", 20))
    player.answers = [*(player.answers or []), {"id": question["id"], "chosen": chosen, "correct": correct,
                                                "points": gained, "seconds": round(elapsed, 1)}]
    player.score = (player.score or 0) + int(correct)
    player.points = (player.points or 0) + gained
    player.seconds_taken = (player.seconds_taken or 0) + round(elapsed)
    player.submitted_at = now()
    db.commit()
    return {"accepted": True}


# ---------------------------------------------------------------------------
# Assignments, submissions and grading
# ---------------------------------------------------------------------------


def _assignments(db: Session, class_id: str) -> list[Assignment]:
    return db.scalars(
        select(Assignment).where(Assignment.class_id == class_id).order_by(Assignment.created_at.desc())
    ).all()


def _submissions(db: Session, assignment_id: str) -> list[Submission]:
    return db.scalars(
        select(Submission).where(Submission.assignment_id == assignment_id).order_by(Submission.submitted_at.asc())
    ).all()


def _staff_assignment(db: Session, assignment: Assignment) -> dict:
    submissions = _submissions(db, assignment.id)
    return {
        "id": assignment.id,
        "title": assignment.title,
        "max_marks": assignment.max_marks,
        "accepting": assignment.accepting,
        "grades_released": assignment.grades_released,
        "submissions": len(submissions),
        "graded": sum(1 for item in submissions if item.grade),
        "created_at": assignment.created_at,
    }


def _student_grade(assignment: Assignment, submission: Submission | None) -> dict | None:
    if not submission or not submission.grade or not assignment.grades_released:
        return None
    grade = submission.grade
    return {
        "marks": grade.get("marks"),
        "max_marks": assignment.max_marks,
        "feedback": grade.get("feedback", ""),
        "strengths": grade.get("strengths", []),
        "improvements": grade.get("improvements", []),
        "criteria": grade.get("criteria", []),
        # Per question: marks, comment and the pages it is on; page_sources maps each page the AI
        # read back to (file index, page in that file), so the student sees their own pages.
        "questions": [{key: q.get(key) for key in ("number", "question", "marks", "max_marks", "comment", "criteria",
                                                   "pages", "attempted")} for q in grade.get("questions") or []],
        "page_sources": grade.get("page_sources", []),
        "teacher_edited": bool(grade.get("teacher_edited")),
    }


def _student_assignment(db: Session, assignment: Assignment, user: CurrentUser) -> dict:
    mine = db.scalar(
        select(Submission).where(Submission.assignment_id == assignment.id, Submission.email == user.email)
    )
    return {
        "id": assignment.id,
        "title": assignment.title,
        "max_marks": assignment.max_marks,
        "accepting": assignment.accepting,
        "submitted": bool(mine),
        "submitted_at": mine.submitted_at if mine else None,
        "created_at": assignment.created_at,
        "grade": _student_grade(assignment, mine),
    }


def _assignment_for(db: Session, assignment_id: str, user: CurrentUser) -> tuple[Assignment, Classroom, bool]:
    """(assignment, class, is_owner). Students must be members of the class."""
    require_teaching_or_student(user)
    assignment = db.get(Assignment, assignment_id)
    if not assignment:
        raise HTTPException(status_code=404, detail="Assignment not found.")
    classroom = db.get(Classroom, assignment.class_id)
    if not is_student(user.role):
        if classroom and classroom.tenant_id == user.tenant_id and classroom.owner_email == user.email:
            return assignment, classroom, True
        raise HTTPException(status_code=404, detail="Assignment not found.")
    if not classroom or classroom.is_archived or not _membership(db, classroom.id, user):
        raise HTTPException(status_code=404, detail="Assignment not found.")
    return assignment, classroom, False


@router.post("/classes/{class_id}/assignments")
def create_assignment(
    class_id: str,
    payload: AssignmentCreate,
    user: CurrentUser = Depends(teacher_user),
    db: Session = Depends(get_db),
):
    from app.agents.grading import normalize_paper, paper_total

    classroom = _owned_class(db, class_id, user)
    paper = normalize_paper([item.model_dump() for item in payload.questions])
    if not paper and not payload.question.strip():
        raise HTTPException(status_code=422, detail="Type the question, or add the questions of the paper.")
    question = payload.question.strip() or "\n\n".join(
        f"Q{item['number']}. {item['question']} ({item['marks']} marks)" for item in paper)
    assignment = Assignment(
        tenant_id=user.tenant_id,
        class_id=classroom.id,
        owner_email=user.email,
        title=payload.title.strip(),
        question=question,
        model_answer=payload.model_answer.strip(),
        rubric=payload.rubric.strip(),
        max_marks=paper_total(paper) if paper else payload.max_marks,
        language=normalize_language(payload.language),
        paper=paper or None,
    )
    db.add(assignment)
    db.commit()
    return _staff_assignment(db, assignment)


@router.get("/assignments/{assignment_id}")
def get_assignment(assignment_id: str, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)):
    assignment, classroom, owner = _assignment_for(db, assignment_id, user)
    base = {
        "id": assignment.id,
        "class_id": classroom.id,
        "class_name": classroom.name,
        "title": assignment.title,
        "question": assignment.question,
        "paper": [{key: item[key] for key in ("number", "question", "marks")} for item in assignment.paper or []],
        "max_marks": assignment.max_marks,
        "language": assignment.language,
        "accepting": assignment.accepting,
        "grades_released": assignment.grades_released,
    }
    if not owner:
        mine = db.scalar(
            select(Submission).where(Submission.assignment_id == assignment.id, Submission.email == user.email)
        )
        return {
            **base,
            "my_submission": {
                "id": mine.id,
                "text": mine.text,
                "files": [{"index": i, "name": f["name"]} for i, f in enumerate(mine.files or [])],
                "submitted_at": mine.submitted_at,
            }
            if mine
            else None,
            "grade": _student_grade(assignment, mine),
        }
    names = {
        m.email: m.display_name
        for m in db.scalars(select(ClassMember).where(ClassMember.class_id == classroom.id))
    }
    jobs = db.scalars(
        select(AgentJob)
        .where(AgentJob.tenant_id == user.tenant_id, AgentJob.agent_type == "grading")
        .order_by(AgentJob.started_at.desc())
        .limit(50)
    ).all()
    latest_job = next((job for job in jobs if job.request_payload.get("assignment_id") == assignment.id), None)
    return {
        **base,
        "model_answer": assignment.model_answer,
        "rubric": assignment.rubric,
        "members": len(names),
        "latest_grading_job": {"id": latest_job.id, "status": latest_job.status} if latest_job else None,
        "submissions": [
            {
                "id": item.id,
                "email": item.email,
                "name": item.student_name or names.get(item.email, ""),
                "text": item.text,
                "files": [{"index": i, "name": f["name"]} for i, f in enumerate(item.files or [])],
                "submitted_at": item.submitted_at,
                "grade": item.grade,
                "graded_at": item.graded_at,
            }
            for item in _submissions(db, assignment.id)
        ],
        "not_submitted": sorted(
            name or email
            for email, name in names.items()
            if email not in {item.email for item in _submissions(db, assignment.id)}
        ),
    }


@router.patch("/assignments/{assignment_id}")
def update_assignment(
    assignment_id: str,
    payload: AssignmentUpdate,
    user: CurrentUser = Depends(teacher_user),
    db: Session = Depends(get_db),
):
    assignment, _, _ = _assignment_for(db, assignment_id, user)
    if payload.accepting is not None:
        assignment.accepting = payload.accepting
    if payload.grades_released is not None:
        assignment.grades_released = payload.grades_released
    db.commit()
    return _staff_assignment(db, assignment)


@router.post("/assignments/{assignment_id}/submit")
async def submit_assignment(
    assignment_id: str,
    request: Request,
    text: str = Form("", max_length=20000),
    files: list[UploadFile] = File(default_factory=list),
    user: CurrentUser = Depends(student_user),
    db: Session = Depends(get_db),
):
    assignment, classroom, _ = _assignment_for(db, assignment_id, user)
    if not assignment.accepting:
        raise HTTPException(status_code=409, detail="This assignment is no longer accepting answers.")
    uploads = [item for item in files if item.filename]
    if len(uploads) > SUBMISSION_FILES:
        raise HTTPException(status_code=413, detail=f"Attach at most {SUBMISSION_FILES} files.")
    if not text.strip() and not uploads:
        raise HTTPException(status_code=422, detail="Type your answer or attach a photo of it.")
    limit = settings.grading_file_max_mb * 1024 * 1024
    saved = []
    for upload in uploads:
        suffix = Path(upload.filename).suffix.lower()
        if suffix not in ANSWER_SUFFIXES:
            raise HTTPException(status_code=415, detail="Attach photos (JPG, PNG, WEBP), PDF or Word files.")
        content = await upload.read(limit + 1)
        if len(content) > limit:
            raise HTTPException(status_code=413, detail=f"Each file must be under {settings.grading_file_max_mb} MB.")
        if suffix in IMAGE_SUFFIXES:
            _check_image(content)
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as temp:
            temp.write(content)
            temp_path = Path(temp.name)
        try:
            uri = storage.save(
                temp_path, tenant_id=classroom.tenant_id, category="submissions", object_id=secrets.token_hex(12)
            )
        finally:
            temp_path.unlink(missing_ok=True)
        saved.append({"name": Path(upload.filename).name[:200], "uri": uri, "suffix": suffix})
    member = _membership(db, classroom.id, user)
    submission = db.scalar(
        select(Submission).where(Submission.assignment_id == assignment.id, Submission.email == user.email)
    )
    if not submission:
        submission = Submission(assignment_id=assignment.id, email=user.email)
        db.add(submission)
    submission.student_name = member.display_name if member else ""
    submission.text = text.strip()
    submission.files = saved
    submission.grade = None  # a new answer needs marking again
    submission.graded_at = None
    submission.submitted_at = now()
    db.commit()
    audit(
        db,
        tenant_id=classroom.tenant_id,
        actor_email=user.email,
        event_type="assignment.submitted",
        status="success",
        request=request,
        entity_type="assignment",
        entity_id=assignment.id,
        details={"files": len(saved)},
    )
    return {"submitted": True, "submitted_at": submission.submitted_at}


def _check_image(content: bytes) -> None:
    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(io.BytesIO(content)) as picture:
            picture.verify()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="One of the photos could not be read.") from exc


@router.get("/submissions/{submission_id}/files/{index}")
def submission_file(
    submission_id: str, index: int, user: CurrentUser = Depends(current_user), db: Session = Depends(get_db)
):
    submission = db.get(Submission, submission_id)
    if not submission:
        raise HTTPException(status_code=404, detail="File not found.")
    _, _, owner = _assignment_for(db, submission.assignment_id, user)
    if not owner and submission.email != user.email:
        raise HTTPException(status_code=404, detail="File not found.")
    files = submission.files or []
    if not 0 <= index < len(files):
        raise HTTPException(status_code=404, detail="File not found.")
    item = files[index]
    path = storage.materialize(item["uri"])
    return FileResponse(path, filename=item["name"], content_disposition_type="inline")


@router.post("/assignments/{assignment_id}/grade")
def grade_assignment(
    assignment_id: str,
    background_tasks: BackgroundTasks,
    request: Request,
    user: CurrentUser = Depends(teacher_user),
    db: Session = Depends(get_db),
):
    """Mark every submission with AI. Grades stay hidden from students until released."""
    assignment, classroom, _ = _assignment_for(db, assignment_id, user)
    count = len(_submissions(db, assignment.id))
    if not count:
        raise HTTPException(status_code=409, detail="No answers have been submitted yet.")
    if count > settings.grading_max_answers:
        raise HTTPException(status_code=413, detail=f"At most {settings.grading_max_answers} answers can be marked at once.")
    payload = {
        "mode": "assignment",
        "assignment_id": assignment.id,
        "class_id": classroom.id,
        "title": assignment.title,
        "course": classroom.name,
        "question": assignment.question,
        "max_marks": assignment.max_marks,
        "language": assignment.language,
        "answer_count": count,
    }
    return _enqueue_agent("grading", payload, background_tasks, request, user, db)


@router.put("/submissions/{submission_id}/grade")
def edit_grade(
    submission_id: str,
    payload: GradeEdit,
    user: CurrentUser = Depends(teacher_user),
    db: Session = Depends(get_db),
):
    """The teacher's marks win over the AI's and are kept if grading is run again."""
    submission = db.get(Submission, submission_id)
    if not submission:
        raise HTTPException(status_code=404, detail="Submission not found.")
    assignment, _, _ = _assignment_for(db, submission.assignment_id, user)
    marks = min(float(assignment.max_marks), round(payload.marks * 2) / 2)
    grade = dict(submission.grade or {})
    grade.update(
        {
            "marks": marks,
            "max_marks": assignment.max_marks,
            "percent": round(100 * marks / assignment.max_marks),
            "feedback": payload.feedback.strip(),
            "teacher_edited": True,
            "needs_review": False,
        }
    )
    submission.grade = grade
    submission.graded_at = now()
    db.commit()
    return {"id": submission.id, "grade": grade}
