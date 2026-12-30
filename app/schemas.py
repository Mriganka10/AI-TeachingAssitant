from typing import Literal

from pydantic import BaseModel, Field, model_validator

Portal = Literal["student", "teacher", "researcher", "admin"]


class OTPRequest(BaseModel):
    email: str
    # Which sign-in the person chose. Teacher and researcher share one staff account.
    portal: Portal = "teacher"


class OTPVerify(BaseModel):
    email: str
    otp: str = Field(min_length=4, max_length=12)
    portal: Portal = "teacher"


class TeachingRequest(BaseModel):
    topic: str = Field(min_length=3, max_length=500)
    course: str = "General"
    audience: str = "University students"
    duration_minutes: int = Field(default=60, ge=15, le=300)
    difficulty: Literal["introductory", "intermediate", "advanced"] = "intermediate"
    use_web_search: bool = True
    generate_video: bool = False
    video_min_minutes: int | None = Field(default=None, ge=1)
    video_max_minutes: int | None = Field(default=None, ge=1)
    collections: list[str] = Field(default_factory=list)
    instructions: str = ""
    # Any language: the lesson, slides, guide and video are written and narrated in it.
    language: str = Field(default="English", max_length=40)

    @model_validator(mode="after")
    def validate_video_duration_range(self):
        if (self.video_min_minutes is None) != (self.video_max_minutes is None):
            raise ValueError("video_min_minutes and video_max_minutes must be provided together")
        if (
            self.video_min_minutes is not None
            and self.video_max_minutes is not None
            and self.video_min_minutes > self.video_max_minutes
        ):
            raise ValueError("video_min_minutes cannot exceed video_max_minutes")
        return self


class ResearchRequest(BaseModel):
    """Review one uploaded manuscript and, optionally, return a revised version of it."""

    manuscript_document_id: str = Field(min_length=1, max_length=64)
    discipline: str = Field(default="", max_length=200)
    paper_type: Literal[
        "auto", "empirical", "review", "theoretical", "methods", "case_study", "other"
    ] = "auto"
    target_venue: str = Field(default="", max_length=300)
    author_name: str = Field(default="", max_length=200)
    generate_revision: bool = True
    use_web_search: bool = False
    # Check the paper's important claims against open scholarly databases.
    check_claims: bool = True
    # Style for references added to the revised paper. "auto" follows the paper; a numbered paper
    # can use ieee or vancouver, an author-year paper apa, harvard or chicago.
    citation_style: Literal["auto", "apa", "ieee", "vancouver", "harvard", "chicago"] = "auto"
    # Add a suggested declaration of AI-assisted writing to the review report.
    ai_disclosure: bool = True
    # Other uploaded papers used to position the manuscript in its literature.
    collections: list[str] = Field(default_factory=lambda: ["research_papers"])
    instructions: str = Field(default="", max_length=4000)


ExplainerMode = Literal["camera", "motion"]
ExplainerLength = Literal["short", "standard", "detailed"]


# ---------------------------------------------------------------------------
# Phase 3: classes, live quizzes, assignments
# ---------------------------------------------------------------------------


class ClassCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    subject: str = Field(default="", max_length=200)


class ClassUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    subject: str | None = Field(default=None, max_length=200)
    joining_open: bool | None = None
    is_archived: bool | None = None


class ClassJoin(BaseModel):
    code: str = Field(min_length=4, max_length=64)  # join code or share-link token
    display_name: str = Field(default="", max_length=120)


ShareKind = Literal["lesson", "video", "quiz"]


class ClassShareCreate(BaseModel):
    kind: ShareKind
    ref_id: str = Field(min_length=1, max_length=64)
    note: str = Field(default="", max_length=1000)


class QuizQuestionIn(BaseModel):
    """choice / true_false: options and the 0-based answer. number: value, tolerance and unit."""

    type: Literal["choice", "true_false", "number"] = "choice"
    question: str = Field(min_length=1, max_length=600)
    options: list[str] = Field(default_factory=list, max_length=6)
    answer: int | None = Field(default=None, ge=0, le=5)
    value: float | None = None
    tolerance: float = Field(default=0, ge=0)
    unit: str = Field(default="", max_length=30)
    explanation: str = Field(default="", max_length=800)


class QuizCreate(BaseModel):
    """A quiz from a topic (AI writes the questions), from a lesson's questions, or typed in."""

    source: Literal["topic", "lesson", "manual"] = "topic"
    title: str = Field(default="", max_length=300)
    topic: str = Field(default="", max_length=500)
    lesson_job_id: str = Field(default="", max_length=64)
    count: int = Field(default=10, ge=1, le=30)
    level: Literal["introductory", "intermediate", "advanced"] = "intermediate"
    language: str = Field(default="English", max_length=40)
    instructions: str = Field(default="", max_length=2000)
    class_id: str | None = Field(default=None, max_length=64)
    questions: list[QuizQuestionIn] = Field(default_factory=list, max_length=30)
    types: list[Literal["choice", "true_false", "number"]] = Field(default_factory=lambda: ["choice"], max_length=3)


class QuizUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    questions: list[QuizQuestionIn] | None = Field(default=None, min_length=1, max_length=30)
    shuffle: bool | None = None
    class_id: str | None = Field(default=None, max_length=64)


class QuizJoin(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    roll_number: str = Field(default="", max_length=60)


class QuizSubmit(BaseModel):
    participant: str = Field(min_length=16, max_length=128)
    name: str = Field(min_length=1, max_length=120)
    roll_number: str = Field(default="", max_length=60)
    answers: dict[str, int | float | str | None] = Field(default_factory=dict)
    seconds_taken: int | None = Field(default=None, ge=0, le=24 * 3600)


class LiveStart(BaseModel):
    seconds: int = Field(default=20, ge=5, le=300)


class LiveAnswer(BaseModel):
    participant: str = Field(min_length=16, max_length=128)
    question_id: str = Field(min_length=1, max_length=20)
    answer: int | float | str | None = None


class PaperQuestionIn(BaseModel):
    """One question of a question paper."""

    number: str = Field(default="", max_length=12)
    question: str = Field(min_length=1, max_length=8000)
    marks: int = Field(ge=1, le=1000)
    model_answer: str = Field(default="", max_length=8000)
    rubric: str = Field(default="", max_length=8000)


class AssignmentCreate(BaseModel):
    """One question (question, model_answer, rubric, max_marks) or a whole paper (questions)."""

    title: str = Field(min_length=1, max_length=300)
    question: str = Field(default="", max_length=8000)
    model_answer: str = Field(default="", max_length=8000)
    rubric: str = Field(default="", max_length=8000)
    max_marks: int = Field(default=10, ge=1, le=1000)
    language: str = Field(default="English", max_length=40)
    questions: list[PaperQuestionIn] = Field(default_factory=list, max_length=40)


class AssignmentUpdate(BaseModel):
    accepting: bool | None = None
    grades_released: bool | None = None


class GradeEdit(BaseModel):
    """The teacher's own marks and feedback for one submission, overriding the AI's."""

    marks: float = Field(ge=0, le=1000)
    feedback: str = Field(default="", max_length=4000)


class PortalSwitch(BaseModel):
    """Move a staff session between the Teaching and Research workspaces (admins: and Student)."""

    portal: Literal["teacher", "researcher", "student"]


class MathsQuestion(BaseModel):
    """A follow-up question about a worked maths solution, optionally about one step (0-based)."""

    question: str = Field(min_length=1, max_length=600)
    step: int | None = Field(default=None, ge=0, le=20)


class PracticeAnswer(BaseModel):
    answer: str = Field(min_length=1, max_length=200)


class NameUpdate(BaseModel):
    """What the person wants to be called, e.g. "Sameer Sharma"."""

    name: str = Field(min_length=1, max_length=80)


class ProfileUpdate(BaseModel):
    """Sign-up details (app/core/profile.py). Teachers and researchers: department, mobile,
    experience. Students: course, batch, specialisation or CGPA, mobile. Keys for the other kind of
    account are ignored."""

    name: str = Field(min_length=1, max_length=80)
    department: str = Field(default="", max_length=200)
    mobile: str = Field(default="", max_length=30)
    experience: str = Field(default="", max_length=20)   # years
    experience_details: str = Field(default="", max_length=1000)
    course: str = Field(default="", max_length=200)
    batch: str = Field(default="", max_length=200)
    specialisation: str = Field(default="", max_length=200)
    cgpa: str = Field(default="", max_length=10)


class PictureSearch(BaseModel):
    """A topic to find a picture for, for the picture explainer."""

    topic: str = Field(min_length=2, max_length=200)
