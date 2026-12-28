from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select

from app.api import routes
from app.core.auth import auth_service
from app.core.config import settings
from app.core.database import SessionLocal
from app.core.models import AgentJob, Artifact
from app.main import app
from app.schemas import TeachingRequest


def login(client: TestClient, portal: str = "teacher") -> None:
    requested = client.post("/api/auth/request-otp", json={"email": "professor@example.edu", "portal": portal})
    assert requested.status_code == 200
    verified = client.post(
        "/api/auth/verify",
        json={"email": "professor@example.edu", "otp": requested.json()["dev_otp"], "portal": portal},
    )
    assert verified.status_code == 200


def test_health_and_auth() -> None:
    with TestClient(app) as client:
        assert client.get("/health").json()["status"] == "ok"
        login(client)
        assert client.get("/api/auth/me").json()["role"] == "professor"


def test_upload_and_teaching_agent() -> None:
    with TestClient(app) as client:
        login(client)
        upload = client.post(
            "/api/documents",
            data={"collection": "previous_notes"},
            files={"file": ("paper.txt", b"Longitudinal evidence is limited.", "text/plain")},
        )
        assert upload.status_code == 200
        teaching = client.post(
            "/api/agents/teaching",
            json={"topic": "Responsible AI", "use_web_search": False},
        )
        assert teaching.status_code == 200
        teaching_job = client.get(f"/api/jobs/{teaching.json()['job_id']}")
        assert teaching_job.status_code == 200
        assert teaching_job.json()["status"] == "completed"
        assert {a["type"] for a in teaching_job.json()["artifacts"]} == {"json", "docx", "pdf", "pptx"}
        jobs = client.get("/api/jobs")
        assert jobs.status_code == 200
        assert jobs.json()[0]["title"] == "Responsible AI"
        assert Path("data").exists()


def test_research_endpoint_requires_an_uploaded_manuscript() -> None:
    with TestClient(app) as client:
        login(client, "researcher")
        missing = client.post(
            "/api/agents/research", json={"manuscript_document_id": "does-not-exist"}
        )
        assert missing.status_code == 404
        invalid = client.post("/api/agents/research", json={"research_topic": "Old request"})
        assert invalid.status_code == 422

        # An unknown assistant type fails cleanly instead of running.
        tenant = client.get("/api/auth/me").json()["tenant_id"]
        with SessionLocal() as db:
            legacy = AgentJob(
                tenant_id=tenant,
                created_by="professor@example.edu",
                agent_type="synthesis",
                request_payload={"research_topic": "Legacy synthesis"},
            )
            db.add(legacy)
            db.commit()
            legacy_id = legacy.id
        routes.run_agent_job(legacy_id)
        job = client.get(f"/api/jobs/{legacy_id}").json()
        assert job["status"] == "failed"
        assert "Unsupported assistant" in job["error"]
        assert all(item["id"] != legacy_id for item in client.get("/api/jobs").json())


def test_new_user_email_verification_starts_ses_identity(monkeypatch) -> None:
    created: list[str] = []

    class FakeSesClient:
        def get_email_identity(self, **kwargs):
            return {"VerificationStatus": "NOT_STARTED"}

        def create_email_identity(self, **kwargs):
            created.append(kwargs["EmailIdentity"])
            return {}

    monkeypatch.setattr(settings, "email_provider", "ses")
    monkeypatch.setattr(settings, "otp_dev_mode", False)
    monkeypatch.setattr(settings, "ses_from", "no-reply@professoraihub.com")
    monkeypatch.setattr(auth_service, "_ses_client", lambda: FakeSesClient())

    with TestClient(app) as client:
        response = client.post("/api/auth/register-email", json={"email": "new-prof@example.edu"})

    assert response.status_code == 200
    assert response.json()["status"] == "verification_required"
    assert created == ["new-prof@example.edu"]


def test_unverified_ses_user_must_register_before_otp(monkeypatch) -> None:
    created: list[str] = []

    class FakeSesClient:
        def get_email_identity(self, **kwargs):
            return {"VerificationStatus": "NOT_STARTED"}

        def create_email_identity(self, **kwargs):
            created.append(kwargs["EmailIdentity"])
            return {}

    monkeypatch.setattr(settings, "email_provider", "ses")
    monkeypatch.setattr(settings, "otp_dev_mode", False)
    monkeypatch.setattr(settings, "ses_from", "no-reply@professoraihub.com")
    monkeypatch.setattr(auth_service, "_ses_client", lambda: FakeSesClient())

    with TestClient(app) as client:
        response = client.post("/api/auth/request-otp", json={"email": "pending-prof@example.edu"})

    assert response.status_code == 403
    assert "Verify your email first" in response.json()["detail"]
    assert created == []


def test_verified_ses_user_receives_otp(monkeypatch) -> None:
    sent: list[dict] = []

    class FakeSesClient:
        def get_email_identity(self, **kwargs):
            return {"VerificationStatus": "SUCCESS"}

        def send_email(self, **kwargs):
            sent.append(kwargs)
            return {}

    monkeypatch.setattr(settings, "email_provider", "ses")
    monkeypatch.setattr(settings, "otp_dev_mode", False)
    monkeypatch.setattr(settings, "ses_from", "no-reply@professoraihub.com")
    monkeypatch.setattr(auth_service, "_ses_client", lambda: FakeSesClient())

    with TestClient(app) as client:
        response = client.post("/api/auth/request-otp", json={"email": "verified-prof@example.edu"})

    assert response.status_code == 200
    assert response.json()["status"] == "sent"
    assert response.json()["delivery"] == "email"
    assert sent[0]["FromEmailAddress"] == "no-reply@professoraihub.com"
    assert sent[0]["Destination"] == {"ToAddresses": ["verified-prof@example.edu"]}


def test_register_page_contains_first_time_verification_view() -> None:
    with TestClient(app) as client:
        response = client.get("/register")

    assert response.status_code == 200
    assert 'id="email-register"' in response.text
    assert "Send verification link" in response.text


def test_agent_failure_returns_json_detail(monkeypatch) -> None:
    def fail_generate(**kwargs):
        raise RuntimeError("simulated upstream failure")

    monkeypatch.setattr(routes.llm, "generate", fail_generate)

    with TestClient(app) as client:
        login(client)
        response = client.post(
            "/api/agents/teaching",
            json={"topic": "Responsible AI", "use_web_search": False},
        )

        failed_job = client.get(f"/api/jobs/{response.json()['job_id']}")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert failed_job.json()["status"] == "failed"
    assert failed_job.json()["error"] == "simulated upstream failure"


def test_validated_content_is_committed_before_artifact_generation(monkeypatch) -> None:
    observed: dict = {}

    def inspect_content_checkpoint(result, *, agent_type, output_dir, author=""):
        with SessionLocal() as db:
            job = db.get(AgentJob, output_dir.name)
            observed["status"] = job.status
            observed["result"] = job.result_payload
            observed["model"] = job.model
        return []

    monkeypatch.setattr(routes, "create_artifacts", inspect_content_checkpoint)

    with TestClient(app) as client:
        login(client)
        response = client.post(
            "/api/agents/teaching",
            json={"topic": "Progressive results", "use_web_search": False},
        )
        completed = client.get(f"/api/jobs/{response.json()['job_id']}").json()

    assert observed["status"] == "content_ready"
    assert observed["result"]["title"] == "Progressive results"
    assert observed["model"] == "mock"
    assert completed["status"] == "completed"
    assert completed["result"]["title"] == "Progressive results"


def test_artifact_failure_preserves_generated_content(monkeypatch) -> None:
    def fail_artifacts(*args, **kwargs):
        raise RuntimeError("simulated export failure")

    monkeypatch.setattr(routes, "create_artifacts", fail_artifacts)

    with TestClient(app) as client:
        login(client)
        response = client.post(
            "/api/agents/teaching",
            json={"topic": "Durable content", "use_web_search": False},
        )
        job = client.get(f"/api/jobs/{response.json()['job_id']}").json()

    assert job["status"] == "artifact_failed"
    assert job["result"]["lecture_sections"]
    assert "Content was generated, but document export failed" in job["error"]


def test_optional_teaching_video_is_downloadable(monkeypatch) -> None:
    observed = {}

    def create_fake_video(result, path, *, min_minutes, max_minutes):
        observed["duration_range"] = (min_minutes, max_minutes)
        with SessionLocal() as db:
            job = db.get(AgentJob, path.parent.name)
            observed["status"] = job.status
            observed["artifact_types"] = {
                artifact.artifact_type
                for artifact in db.scalars(
                    select(Artifact).where(Artifact.job_id == job.id)
                ).all()
            }
        path.write_bytes(b"mock-mp4")
        return path

    monkeypatch.setattr(routes, "create_teaching_video", create_fake_video)

    with TestClient(app) as client:
        login(client)
        response = client.post(
            "/api/agents/teaching",
            json={
                "topic": "Video-supported learning",
                "use_web_search": False,
                "generate_video": True,
                "video_min_minutes": 6,
                "video_max_minutes": 9,
            },
        )
        job = client.get(f"/api/jobs/{response.json()['job_id']}").json()

    assert job["status"] == "completed"
    assert job["warning"] is None
    assert observed == {
        "status": "documents_ready",
        # Lesson figures are stored too (shown in the preview, not listed as downloads).
        "artifact_types": {"json", "docx", "pdf", "pptx", "figure"},
        "duration_range": (6, 9),
    }
    assert {artifact["type"] for artifact in job["artifacts"]} == {
        "json",
        "docx",
        "pdf",
        "pptx",
        "mp4",
    }


def test_video_failure_does_not_remove_existing_document_formats(monkeypatch) -> None:
    def fail_video(result, path, **_duration):
        raise RuntimeError("simulated narration failure")

    monkeypatch.setattr(routes, "create_teaching_video", fail_video)

    with TestClient(app) as client:
        login(client)
        response = client.post(
            "/api/agents/teaching",
            json={
                "topic": "Resilient video export",
                "use_web_search": False,
                "generate_video": True,
            },
        )
        job = client.get(f"/api/jobs/{response.json()['job_id']}").json()

    assert job["status"] == "completed"
    assert {artifact["type"] for artifact in job["artifacts"]} == {
        "json",
        "docx",
        "pdf",
        "pptx",
    }
    assert "the video could not be made" in job["warning"]


def test_frontend_handles_non_json_api_responses() -> None:
    script = Path("app/static/app.js").read_text()

    assert "parseApiResponse" in script
    assert "nonJsonApiMessage" in script
    assert "Your session has ended" in script  # HTML login page instead of JSON
    assert "openLesson" in script  # polls the job until it finishes
    assert "/api/jobs/" in script
    for status in ("content_ready", "documents_ready", "completed", "failed", "artifact_failed"):
        assert status in script
    assert "generate_video" in script
    assert "video_min_minutes" in script
    assert "video_max_minutes" in script
    assert "maxAttempts" not in script


def test_frontend_offers_both_assistants() -> None:
    page = Path("app/static/index.html").read_text()
    script = Path("app/static/app.js").read_text()

    assert "/api/agents/teaching" in script
    assert "/api/agents/research" in script
    assert 'id="teaching-form"' in page and 'id="review-form"' in page
    # Upload kinds are listed per workspace by the script.
    assert '"research_papers"' in script and '"manuscripts"' in script and '"previous_notes"' in script
    assert 'data-page="reviews"' in page


def test_teaching_video_duration_range_is_validated() -> None:
    with pytest.raises(ValidationError, match="cannot exceed"):
        TeachingRequest(
            topic="Invalid duration range",
            generate_video=True,
            video_min_minutes=12,
            video_max_minutes=6,
        )

    request = TeachingRequest(
        topic="Long user-selected video",
        generate_video=True,
        video_min_minutes=20,
        video_max_minutes=30,
    )
    assert (request.video_min_minutes, request.video_max_minutes) == (20, 30)


def test_sqs_backend_enqueues_existing_job_without_running_inline(monkeypatch) -> None:
    queued: list[str] = []

    monkeypatch.setattr(settings, "agent_execution_backend", "sqs")
    monkeypatch.setattr(routes, "enqueue_agent_job", queued.append)

    with TestClient(app) as client:
        login(client)
        response = client.post(
            "/api/agents/teaching",
            json={"topic": "Durable queues", "use_web_search": False},
        )
        job = client.get(f"/api/jobs/{response.json()['job_id']}")

    assert response.status_code == 200
    assert response.json()["status"] == "running"
    assert queued == [response.json()["job_id"]]
    assert job.json()["status"] == "running"


def test_interrupted_jobs_are_recovered_on_startup(monkeypatch) -> None:
    monkeypatch.setattr(settings, "resume_interrupted_jobs", True)
    with SessionLocal() as db:
        video_only = AgentJob(tenant_id="example-edu", created_by="professor@example.edu",
                              agent_type="teaching", request_payload={"topic": "Interrupted video"},
                              status="documents_ready")
        writing = AgentJob(tenant_id="example-edu", created_by="professor@example.edu",
                           agent_type="teaching", request_payload={"topic": "Interrupted writing"},
                           status="content_ready")
        db.add_all([video_only, writing])
        db.commit()
        video_id, writing_id = video_only.id, writing.id

    restarted = routes.resume_interrupted_jobs()
    assert writing_id in restarted and video_id not in restarted
    with SessionLocal() as db:
        job = db.get(AgentJob, video_id)
        assert job.status == "completed" and "server restarted" in job.error_message
        db.get(AgentJob, writing_id).status = "failed"  # tidy up for other tests
        db.commit()

    monkeypatch.setattr(settings, "agent_execution_backend", "sqs")
    assert routes.resume_interrupted_jobs() == []
