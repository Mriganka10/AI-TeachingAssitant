import re
from functools import lru_cache
from pathlib import Path

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "Kairoz Scholar Studio by Kairoz Corporation"
    environment: str = "local"
    secret_key: str = "local-development-only-change-me"
    database_url: str = "sqlite:///./data/professor_ai.db"
    data_dir: Path = Path("data")
    database_pool_size: int = 5
    database_max_overflow: int = 10
    database_pool_recycle_seconds: int = 1800
    database_connect_timeout_seconds: int = 10

    openai_api_key: str | None = None
    openai_model: str = "gpt-5.5"
    openai_reasoning_effort: str = "low"
    openai_text_verbosity: str = "high"
    openai_max_output_tokens: int = 24_000
    openai_service_tier: str | None = None
    openai_prompt_cache_retention: str | None = None
    llm_repair_attempts: int = 1
    llm_service_mode: str = "openai"
    video_generation_enabled: bool = True
    video_min_minutes: int = 4
    video_max_minutes: int = 15
    video_script_model: str | None = None
    video_script_max_output_tokens: int = 14_000
    video_tts_provider: str = "openai"
    video_tts_model: str = "gpt-4o-mini-tts"
    video_tts_voice: str = "marin"
    video_tts_speed: float = 0.95
    elevenlabs_api_key: str | None = None
    elevenlabs_model_id: str = "eleven_multilingual_v2"
    # Used for languages Multilingual v2 does not speak (Bengali, Telugu, Marathi, Gujarati...).
    elevenlabs_language_model_id: str = "eleven_v3"
    elevenlabs_voice_id: str = "JBFqnCBsd6RMkjVDRZzb"
    elevenlabs_output_format: str = "mp3_44100_128"
    elevenlabs_stability: float = 0.55
    elevenlabs_similarity_boost: float = 0.78
    # Phase 1 video quality: reviewer pass, illustrations, captions. Each can be switched off.
    video_script_review_enabled: bool = True
    video_illustrations_enabled: bool = True
    video_max_illustrations: int = 8
    video_captions_enabled: bool = True
    # Lesson figures (visual engine): diagrams and charts are always drawn by code; real photos
    # come from Wikimedia Commons (open licences only, credited); illustrations from Gemini.
    # Teacher's guide PDF: "auto" prints the book layout with Chrome/Edge/Chromium when one is
    # installed (falls back to the built-in layout); "browser" or "reportlab" forces one engine.
    pdf_engine: str = "auto"
    pdf_browser_path: str = ""
    pdf_browser_timeout_seconds: int = 90
    # 3D models (Phase 6). Photo to 3D uses Stability AI Stable Fast 3D (about 2 credits each).
    model3d_max_mb: int = 100
    stability_api_key: str = ""
    model3d_photo_timeout_seconds: int = 150
    # Launch readiness (Phase 7): privacy, data rights and operations.
    # Comma-separated emails that may open the admin page.
    admin_emails: str = ""
    # "personal": every teacher and researcher email has its own private workspace (default).
    # "institution": staff with the same email domain share one workspace (the old behaviour).
    staff_workspace: str = "personal"
    # Bump when the privacy notice changes; everyone is asked to accept the new version once.
    privacy_notice_version: str = "2026-12"
    privacy_contact_email: str = ""  # grievance officer / privacy contact shown in the notice
    company_name: str = ""
    max_export_mb: int = 500  # largest "download my data" ZIP; bigger files are listed instead
    metrics_token: str = ""  # protects /metrics; empty = /metrics is off
    sentry_dsn: str = ""  # optional error reporting (pip install sentry-sdk)
    # Lesson video style: "sketch" (hand-drawn pictures on grid paper, one narrator) or "classic"
    # (the earlier diagram cards). Sketch pictures need GEMINI_API_KEY; without it scenes keep
    # their hand-drawn layout without the picture.
    video_style: str = "sketch"
    video_sketch_max_pictures: int = 28
    # Classic style only: the presenter badge in the corner of every scene.
    video_presenter: bool = False
    figures_enabled: bool = True
    figure_photos_enabled: bool = True
    figure_verify_photos: bool = True  # an AI check confirms each photo shows what is needed
    figure_photo_candidates: int = 3
    figure_illustrations_enabled: bool = True  # needs GEMINI_API_KEY
    figure_max_photos: int = 4  # per lesson
    figure_max_illustrations: int = 3  # per lesson
    figure_image_timeout_seconds: int = 20
    wikimedia_contact: str = ""  # email or URL Wikimedia can reach you at (falls back to RESEARCH_CONTACT_EMAIL)
    openverse_token: str = ""  # optional Openverse API token for higher rate limits (works without one)
    # Pictures from anywhere on the web for the picture explainer (Brave Image Search). Their licence is
    # not known; they are used only when BRAVE_SEARCH_API_KEY is set and this is on.
    picture_web_search_enabled: bool = True
    brave_search_api_key: str = ""
    gemini_api_key: str | None = None
    gemini_image_model: str = "gemini-2.5-flash-image"
    gemini_image_timeout_seconds: int = 90
    # Phase 2: Manim animations for STEM scenes (needs `pip install .[animations]`).
    video_animations_enabled: bool = True
    video_max_animations: int = 6
    # Slow push-in or pull-back on every scene, so diagrams feel filmed rather than shown as slides.
    video_camera_motion: bool = True
    video_animation_render_timeout_seconds: int = 180
    video_animation_repair_attempts: int = 1
    # Phase 3: short Veo motion clips for picture scenes (uses GEMINI_API_KEY; billed per second).
    video_cinematic_clips: bool = False
    video_max_cinematic_clips: int = 2
    video_cinematic_seconds: int = 8
    veo_model: str = "veo-3.1-lite-generate-preview"
    veo_resolution: str = "720p"
    veo_timeout_seconds: int = 420
    # "omni" (Gemini Omni Flash, the current model) or "veo" (Veo 3.1 preview, shut down 22 Oct 2026).
    video_motion_provider: str = "omni"
    veo_poll_interval_seconds: int = 10
    # Student picture explainer: a student uploads one picture and asks a question; the video
    # tours the picture part by part. "camera" mode needs only OpenAI; "motion" mode adds AI
    # motion shots from Gemini Omni Flash (needs Gemini billing) and falls back to "camera".
    # Optional folder of extra font files (.ttf/.otf/.ttc) for languages the system fonts lack.
    font_dir: str | None = None
    student_video_enabled: bool = True
    # Students can ask about any topic and get a study guide, slides and (optionally) a video.
    student_lessons_enabled: bool = False  # study packs were replaced by Deep Research
    # Quick Response: a direct written answer to a question (teachers and students), as a thread.
    quick_answer_enabled: bool = True
    quick_answer_model: str = ""  # empty = OPENAI_MODEL
    # Used when OpenAI is not set up or fails (Anthropic key), so a Quick Search still gets an answer.
    quick_answer_claude_model: str = "claude-sonnet-5-6"
    quick_answer_reasoning_effort: str = "low"
    quick_answer_max_output_tokens: int = 8_000
    quick_answer_max_turns: int = 30
    # Before an answer is shown: a check lists what a complete answer must contain and verifies its
    # facts (web search); under the target coverage, or with a wrong fact, one revision fixes it.
    quick_answer_verify: bool = True
    quick_answer_target_coverage: int = 90
    quick_answer_check_max_output_tokens: int = 3_000
    # Check the revised answer again (one more short call, no web search), for the coverage figure.
    quick_answer_recheck: bool = False
    # Deep Research (students and researchers): the framework's planner -> research -> report flow on
    # Claude (ANTHROPIC_API_KEY) with web search. Empty model = ANTHROPIC_MODEL.
    deep_research_enabled: bool = True
    # auto = Claude, then OpenAI, then Gemini, whichever keys are set (a step one cannot do moves to
    # the next); "anthropic", "openai" or "gemini" use only that one.
    deep_research_provider: str = "auto"
    deep_research_gemini_model: str = ""  # empty = GEMINI_LOCATOR_MODEL
    deep_research_gemini_max_output_tokens: int = 32_000
    deep_research_model: str = ""  # empty = ANTHROPIC_MODEL (plans, analyses and writes the report)
    # Cheaper Claude model for the steps that do not write the report: searching, editing, quality
    # checks and suggestions. Empty = the main model. If the account cannot use it, the main model is used.
    deep_research_light_model: str = "claude-sonnet-5-6"
    # Engine for new Deep Research projects: "framework" (research framework 1.0: Haiku reads the
    # sources, Sonnet plans, analyses and writes, Opus reviews) or "legacy" (the earlier engine).
    # Projects keep the engine they started with.
    deep_research_engine: str = "framework"
    deep_research_token_budget: int = 100_000  # a complete framework run stays under this many tokens
    # Deep Search tokens each user may spend per day (framework projects: agents and Claude web search).
    # 0 = no daily limit. The day starts at midnight at this offset from UTC (330 = India time).
    # Framework projects go straight from the problem statement to the report (no expected outcome,
    # no questions, no brief to confirm, no word limit). False brings back the questions and brief.
    # New accounts (everyone not in ADMIN_EMAILS) wait until a Kairoz admin approves them on the Admin
    # page (app/core/access.py). false approves them at once: for local testing only.
    signin_approval_required: bool = True
    # Emails that use the Student and Research workspaces without waiting for an admin (comma-
    # separated). No admin rights; the Teaching workspace still needs an admin's approval.
    preapproved_emails: str = ""
    deep_research_direct: bool = True
    # Automatic fix rounds after the final review (framework engine). Reports go to the user even
    # with open points, so one round is enough; each round costs about US$0.20.
    deep_research_fix_rounds: int = 1
    # One-step projects: when Claude or the search is busy, wait this long and try the step once more.
    deep_research_busy_retry_seconds: int = 30
    deep_research_daily_tokens_per_user: int = 1_000_000
    deep_research_day_utc_offset_minutes: int = 330
    # Web search for the framework: "auto" uses the first service with a key, cheapest first:
    # DeepSeek Search ($0.75 per 1,000, page text included), then Brave, then Tavily.
    deep_research_search_provider: str = "auto"
    deep_research_results_per_search: int = 5
    deepseek_api_key: str = ""
    tavily_api_key: str = ""
    deep_research_research_pieces: int = 5  # research runs as this many short searches, not one long one
    deep_research_piece_tokens: int = 5_000  # notes written per research piece (Claude)
    deep_research_search_country: str = "IN"  # ranks local results first (two letters; empty = none)
    deep_research_fix_loops: int = 1  # automatic fixes when a quality check fails (each redraft costs a full write)
    # Safety stop: a run (a first report, or one change) stops once its AI calls have used this many
    # tokens in total. Finished steps are kept, so "Try again" continues. 0 = no limit.
    deep_research_max_tokens_per_run: int = 2_500_000
    deep_research_openai_model: str = ""  # empty = OPENAI_MODEL
    deep_research_openai_reasoning_effort: str = "medium"
    # OpenAI research runs as several small searches; these keep each request small enough for
    # accounts with a low tokens-per-minute limit.
    deep_research_openai_search_context: str = "low"  # low, medium or high
    deep_research_openai_piece_tokens: int = 6_000
    deep_research_openai_max_output_tokens: int = 16_000  # per call (the writer asks for more on Claude)
    # An answer cut off at that limit is retried with up to this many tokens and low reasoning.
    deep_research_openai_retry_max_output_tokens: int = 64_000
    deep_research_max_evidence_items: int = 45  # facts kept from one round of research
    deep_research_openai_max_wait_seconds: float = 65
    deep_research_timeout_seconds: int = 600
    deep_research_max_searches: int = 15  # web searches for a first report
    deep_research_change_searches: int = 6  # web searches for one "new evidence" change
    deep_research_new_evidence_changes: int = 3  # per report (each repeats part of the research)
    deep_research_max_versions: int = 25
    # Students: Explain a picture and My videos are listed but switched off until enabled.
    student_picture_tools_enabled: bool = False
    student_image_max_mb: int = 15
    student_video_model: str | None = None  # defaults to OPENAI_MODEL
    student_video_max_parts: int = 8
    student_video_fps: int = 24
    # Where part outlines come from: "auto" asks Gemini's free Flash model for more precise
    # outlines when GEMINI_API_KEY is set and keeps OpenAI's outlines if that fails.
    student_video_locator: str = "auto"
    gemini_locator_model: str = "gemini-3.8-flash"
    student_video_max_motion_clips: int = 4
    omni_model: str = "gemini-omni-1.2-flash"
    omni_resolution: str = "720p"
    omni_timeout_seconds: int = 600
    omni_poll_interval_seconds: int = 8

    # Phase 3 classroom tools.
    # Address students' phones use to open quiz and class links (e.g. https://class.myschool.edu
    # or http://192.168.1.20:8000 on a classroom Wi-Fi). Empty: the address the teacher's browser
    # used, which does not work from phones if that is "localhost".
    public_app_url: str | None = None
    quiz_max_questions: int = 30
    quiz_max_responses: int = 500
    grading_model: str | None = None  # defaults to OPENAI_MODEL
    grading_workers: int = 4
    grading_max_answers: int = 80
    grading_max_pages: int = 6  # pages (photos or PDF pages) read per student
    grading_max_script_pages: int = 24  # pages per student when marking a whole question paper
    grading_max_scan_pages: int = 400  # pages in one scanned PDF of a whole class
    grading_max_answer_chars: int = 20_000
    grading_file_max_mb: int = 15
    equation_model: str | None = None  # defaults to OPENAI_MODEL

    auth_enabled: bool = True
    otp_dev_mode: bool = True
    otp_ttl_minutes: int = 10
    session_ttl_minutes: int = 720
    cookie_name: str = "professor_ai_session"
    cookie_secure: bool = False
    email_provider: str = "smtp"
    ses_region: str | None = None
    ses_from: str | None = None
    require_verified_email_for_otp: bool = True
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_from: str = "no-reply@example.edu"

    storage_provider: str = "local"
    s3_bucket: str | None = None
    s3_prefix: str = "professor-ai"
    s3_kms_key_id: str | None = None
    aws_region: str = "ap-south-1"
    max_upload_mb: int = 50
    max_context_chars: int = 120_000
    # Research assistant: manuscript size and section-revision limits.
    research_max_manuscript_chars: int = 220_000
    research_related_context_chars: int = 40_000
    research_revision_workers: int = 4
    research_revision_max_words: int = 1_600
    # Depth of the review and revision calls (low, medium, high).
    research_reasoning_effort: str = "medium"
    # Verified literature added to revisions (needs web search on the request).
    research_max_new_sources: int = 12
    research_max_new_sections: int = 4
    research_source_timeout_seconds: int = 15
    research_contact_email: str = ""  # optional; identifies requests to Crossref's polite pool
    # Claim-by-claim evidence check (Phase 5): open scholarly databases, no keys required.
    research_check_claims: bool = True
    research_max_claims: int = 20
    research_max_reference_checks: int = 80
    # Comma-separated subset of: openalex, crossref, semantic_scholar, arxiv, europe_pmc,
    # courtlistener. Empty = choose by the paper's field.
    research_databases: str = ""
    openalex_api_key: str = ""  # optional, raises OpenAlex limits
    semantic_scholar_api_key: str = ""  # optional, raises Semantic Scholar limits
    courtlistener_token: str = ""  # optional, enables US case law for law papers
    # Optional second model for judging claims: Claude (Anthropic). "auto" uses Claude when
    # ANTHROPIC_API_KEY is set and falls back to OpenAI; "openai" never uses Claude.
    research_judge_provider: str = "auto"
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-opus-5-5"
    anthropic_timeout_seconds: int = 180
    agent_execution_backend: str = "background"
    # In "background" mode jobs run inside the web process, so a restart interrupts them. On
    # startup, unfinished jobs are resumed (or completed with a note if only the video was left).
    # Turn off when several web processes share one database without SQS.
    resume_interrupted_jobs: bool = True
    agent_queue_url: str | None = None
    agent_queue_wait_seconds: int = 20
    agent_queue_visibility_timeout_seconds: int = 900
    ocr_enabled: bool = True
    ocr_provider: str = "local"
    ocr_language: str = "eng"
    ocr_dpi: int = 200
    ocr_min_text_chars: int = 80
    ocr_max_pages: int = 100

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    @field_validator("database_url")
    @classmethod
    def normalize_database_url(cls, value: str) -> str:
        if value.startswith("postgres://"):
            return "postgresql+psycopg://" + value.removeprefix("postgres://")
        if value.startswith("postgresql://") and "+psycopg" not in value:
            return "postgresql+psycopg://" + value.removeprefix("postgresql://")
        return value

    @field_validator("video_min_minutes", "video_max_minutes")
    @classmethod
    def validate_video_minutes(cls, value: int) -> int:
        if value < 1:
            raise ValueError("Video duration limits must be positive whole minutes.")
        return value

    @field_validator("video_tts_speed")
    @classmethod
    def validate_video_tts_speed(cls, value: float) -> float:
        if not 0.75 <= value <= 1.20:
            raise ValueError("VIDEO_TTS_SPEED must be between 0.75 and 1.20.")
        return value

    @field_validator("video_tts_provider")
    @classmethod
    def validate_video_tts_provider(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"openai", "elevenlabs"}:
            raise ValueError("VIDEO_TTS_PROVIDER must be 'openai' or 'elevenlabs'.")
        return normalized

    @field_validator("video_motion_provider")
    @classmethod
    def validate_video_motion_provider(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"omni", "veo"}:
            raise ValueError("VIDEO_MOTION_PROVIDER must be 'omni' or 'veo'.")
        return normalized

    @field_validator("student_video_locator")
    @classmethod
    def validate_student_video_locator(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"auto", "openai", "gemini"}:
            raise ValueError("STUDENT_VIDEO_LOCATOR must be 'auto', 'openai' or 'gemini'.")
        return normalized

    @field_validator("elevenlabs_stability", "elevenlabs_similarity_boost")
    @classmethod
    def validate_elevenlabs_voice_setting(cls, value: float) -> float:
        if not 0.0 <= value <= 1.0:
            raise ValueError("ElevenLabs voice settings must be between 0 and 1.")
        return value

    @field_validator("elevenlabs_output_format")
    @classmethod
    def validate_elevenlabs_output_format(cls, value: str) -> str:
        normalized = value.strip().lower()
        if not re.fullmatch(r"mp3_\d+_\d+", normalized):
            raise ValueError(
                "ELEVENLABS_OUTPUT_FORMAT must be an MP3 format such as mp3_44100_128."
            )
        return normalized

    @model_validator(mode="after")
    def validate_video_duration_range(self):
        if self.video_min_minutes > self.video_max_minutes:
            raise ValueError("VIDEO_MIN_MINUTES cannot exceed VIDEO_MAX_MINUTES.")
        return self

    @property
    def is_production(self) -> bool:
        return self.environment.lower() == "production"

    @property
    def is_postgresql(self) -> bool:
        return self.database_url.startswith("postgresql+psycopg://")

    @property
    def uses_sqs_agent_queue(self) -> bool:
        return self.agent_execution_backend.lower() == "sqs"

    @property
    def resolved_ses_region(self) -> str:
        return self.ses_region or self.aws_region

    @property
    def resolved_from_email(self) -> str:
        return (self.ses_from or self.smtp_from).strip()


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
