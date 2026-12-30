import os

os.environ["DATABASE_URL"] = "sqlite:///./data/test_professor_ai.db"
os.environ["LLM_SERVICE_MODE"] = "mock"
os.environ["OTP_DEV_MODE"] = "true"
os.environ["AUTH_ENABLED"] = "true"
os.environ["SECRET_KEY"] = "test-secret-key"
os.environ["RESUME_INTERRUPTED_JOBS"] = "false"  # tests start the app many times
# Off for students by default; on here so the older feature tests keep covering them. The
# defaults themselves are tested in tests/test_research_section.py.
os.environ["STUDENT_PICTURE_TOOLS_ENABLED"] = "true"
os.environ["STUDENT_LESSONS_ENABLED"] = "true"
# New accounts are approved at once during tests; approval by an admin is tested in
# tests/test_signin_access.py.
os.environ["SIGNIN_APPROVAL_REQUIRED"] = "false"

import pytest

from app.visuals import images as _images

# The real searches, for the tests of the searches themselves.
REAL_PICTURE_SEARCH = {"openverse": _images.search_openverse, "web": _images.search_web_images}


@pytest.fixture(autouse=True)
def _no_live_picture_search(monkeypatch):
    """Tests never call the real Openverse or web image search; a test can still replace these."""
    from app.visuals import images

    monkeypatch.setattr(images, "search_openverse", lambda query, limit=8: [])
    monkeypatch.setattr(images, "search_web_images", lambda query, limit=8: [])
