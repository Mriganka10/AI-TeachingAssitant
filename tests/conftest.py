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
