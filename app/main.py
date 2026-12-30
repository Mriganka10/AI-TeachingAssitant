import html
import logging
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.account import router as account_router
from app.api.admin import router as admin_router
from app.api.answers import router as answers_router
from app.api.classroom import router as classroom_router
from app.api.deep_research import router as deep_research_router
from app.api.models3d import router as models3d_router
from app.api.routes import resume_interrupted_jobs, router, run_agent_job
from app.core.config import settings
from app.core.database import create_schema
from app.core.user_messages import public_message


@asynccontextmanager
async def lifespan(_: FastAPI):
    if settings.is_production and settings.secret_key == "local-development-only-change-me":
        raise RuntimeError("Set SECRET_KEY before starting in production.")
    if settings.is_production and not settings.is_postgresql:
        raise RuntimeError("Production requires a PostgreSQL DATABASE_URL.")
    if not settings.is_production:
        create_schema()
    restarted = resume_interrupted_jobs()
    if restarted:
        logging.getLogger(__name__).info("Resuming %s interrupted job(s).", len(restarted))
        # One at a time, off the startup path, so the server answers requests immediately.
        threading.Thread(
            target=lambda: [run_agent_job(job_id) for job_id in restarted],
            name="resume-jobs",
            daemon=True,
        ).start()
    yield


if settings.sentry_dsn:  # optional error reporting; pip install sentry-sdk
    try:
        import sentry_sdk

        sentry_sdk.init(dsn=settings.sentry_dsn, environment=settings.environment, traces_sample_rate=0.0,
                        send_default_pii=False)
    except ImportError:
        logging.getLogger(__name__).warning("SENTRY_DSN is set but sentry-sdk is not installed.")

app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)


@app.middleware("http")
async def private_responses(request, call_next):
    """Account data must not be kept by the browser or a shared proxy: after one person signs out,
    the next person on the same computer must never see it. Files that set their own caching
    (pictures, scanned pages, downloads) keep it, as private."""
    response = await call_next(request)
    if request.url.path.startswith("/api/") and "cache-control" not in response.headers:
        response.headers["Cache-Control"] = "no-store"
        response.headers["Vary"] = "Cookie"
    return response
app.include_router(router)
app.include_router(classroom_router)
app.include_router(models3d_router)
app.include_router(account_router)
app.include_router(answers_router)
app.include_router(deep_research_router)
app.include_router(admin_router)
static_dir = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=static_dir), name="static")


def spa_response() -> FileResponse:
    response = FileResponse(static_dir / "index.html")
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    """Error responses keep their status, with technical details replaced by plain words."""
    detail = public_message(exc.detail) if isinstance(exc.detail, str) else exc.detail
    return JSONResponse(status_code=exc.status_code, content={"detail": detail}, headers=exc.headers)


@app.exception_handler(Exception)
async def api_exception_handler(request: Request, exc: Exception):
    if request.url.path.startswith("/api/"):
        logging.getLogger("professor_ai").exception("Unexpected error on %s", request.url.path)
        return JSONResponse(
            status_code=500,
            content={"detail": "Something went wrong on our side. Please try again."},
        )
    raise exc


@app.get("/health")
def health():
    return {"status": "ok", "service": settings.app_name}


@app.get("/")
def index():
    return spa_response()


@app.get("/privacy")
def privacy_notice():
    """The privacy notice, filled with the organisation's details from the settings."""
    from fastapi.responses import HTMLResponse

    page = (static_dir / "privacy.html").read_text(encoding="utf-8")
    values = {
        "{{VERSION}}": settings.privacy_notice_version,
        "{{COMPANY}}": settings.company_name or "[Company name]",
        "{{CONTACT}}": settings.privacy_contact_email or "[privacy contact email]",
        "{{HOSTING}}": "Amazon Web Services" if settings.storage_provider.lower() == "s3" else "[hosting provider]",
        "{{BACKUP_DAYS}}": "[30]",
        "{{LOG_DAYS}}": "[365]",
    }
    for key, value in values.items():
        page = page.replace(key, html.escape(value))
    return HTMLResponse(page)


@app.get("/login")
def login():
    return spa_response()


@app.get("/register")
def register():
    return spa_response()


@app.get("/admin-login")
def admin_login():
    """The Kairoz admin sign-in: only emails in ADMIN_EMAILS can sign in here."""
    return spa_response()


@app.get("/join/{token}")
def join_class_page(token: str):
    """A class share link. The page signs the student in, then joins them to the class."""
    return spa_response()


def _play_page() -> FileResponse:
    response = FileResponse(static_dir / "play.html")
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response


@app.get("/q")
def play_page_without_code():
    return _play_page()


@app.get("/q/{code}")
def play_page(code: str):
    """The quiz page students open on their phones after scanning the QR code."""
    return _play_page()
