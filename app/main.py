import logging
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import resume_interrupted_jobs, router, run_agent_job
from app.core.config import settings
from app.core.database import create_schema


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


app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)
app.include_router(router)
static_dir = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=static_dir), name="static")


def spa_response() -> FileResponse:
    response = FileResponse(static_dir / "index.html")
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


@app.exception_handler(Exception)
async def api_exception_handler(request: Request, exc: Exception):
    if request.url.path.startswith("/api/"):
        return JSONResponse(
            status_code=500,
            content={
                "detail": "The Professor AI service hit an unexpected error. Please retry.",
                "error_type": exc.__class__.__name__,
            },
        )
    raise exc


@app.get("/health")
def health():
    return {"status": "ok", "service": settings.app_name}


@app.get("/")
def index():
    return spa_response()


@app.get("/login")
def login():
    return spa_response()


@app.get("/register")
def register():
    return spa_response()
