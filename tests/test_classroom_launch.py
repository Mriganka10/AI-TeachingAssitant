"""Classroom tools for launch: quiz game mode, question types, quizzes from a photo or file,
maths follow-ups and practice checks, whole-paper grading, scanned class PDFs and class reports."""

from __future__ import annotations

import io
import json
import time
import uuid
from datetime import UTC, datetime, timedelta

import fitz
import pytest
from fastapi.testclient import TestClient

from app.agents import equation, grading
from app.agents import quiz as quiz_agent
from app.core.database import SessionLocal
from app.core.models import Quiz
from app.main import app
from tests.test_student import login, picture_bytes

RUN = uuid.uuid4().hex[:8]


def wait_for(client, job_id: str) -> dict:
    for _ in range(60):
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"completed", "failed", "artifact_failed"}:
            return job
        time.sleep(0.25)
    raise AssertionError("job did not finish")


# ---------------------------------------------------------------------------
# Question types and maths in questions
# ---------------------------------------------------------------------------


def test_question_types_are_cleaned_and_checked() -> None:
    questions = quiz_agent.clean_questions([
        {"type": "number", "question": "g on Earth?", "number_answer": 9.8, "tolerance": 0.1, "unit": "m/s²"},
        {"type": "true_false", "question": "Ice floats.", "options": ["Sí", "No"], "answer_index": 0},
        {"type": "choice", "question": "2+2", "options": ["3", "4"], "answer": "B"},
        {"type": "number", "question": "no answer"},  # dropped
        {"type": "choice", "question": "same", "options": ["a", "A"], "answer": 0},  # dropped
    ])
    assert [q["type"] for q in questions] == ["number", "true_false", "choice"]
    number, truth, choice = questions
    assert quiz_agent.check_answer(number, "9.75") == (9.75, True)
    assert quiz_agent.check_answer(number, "10.2")[1] is False
    assert quiz_agent.check_answer(number, "abc") == (None, False)
    assert quiz_agent.check_answer(truth, 0) == (0, True)
    assert quiz_agent.check_answer(choice, 1)[1] and not quiz_agent.check_answer(choice, True)[1]
    assert quiz_agent.check_answer(quiz_agent.clean_questions(
        [{"type": "number", "question": "x", "value": 1200}])[0], "1,200")[1]
    assert quiz_agent.public_question(number)["options"] == [] and "value" not in quiz_agent.public_question(number)


def test_maths_is_rendered_safely() -> None:
    html = quiz_agent.rich("Solve $x^2 = 4$ <script>alert(1)</script>")
    assert "<math" in html and "<msup>" in html
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert quiz_agent.rich("Cost is $5") == "Cost is $5"


def test_game_points_reward_speed() -> None:
    assert quiz_agent.live_points(True, 0, 20) == 1000
    assert quiz_agent.live_points(True, 20, 20) == 500
    assert quiz_agent.live_points(True, 10, 20) == 750
    assert quiz_agent.live_points(False, 1, 20) == 0


def test_self_paced_quiz_with_number_answers() -> None:
    with TestClient(app) as teacher:
        login(teacher, f"types{RUN}@college.edu", "teacher")
        quiz = teacher.post("/api/quizzes", json={"source": "topic", "topic": "Motion", "count": 3,
                                                  "types": ["choice", "true_false", "number"]}).json()
        assert [q["type"] for q in quiz["questions"]] == ["choice", "true_false", "number"]
        teacher.post(f"/api/quizzes/{quiz['id']}/open")
        phone = TestClient(app)
        joined = phone.post(f"/api/play/{quiz['code']}/join", json={"name": "Asha"}).json()
        assert joined["mode"] == "self" and joined["questions"][2]["type"] == "number"
        assert "<math" in joined["questions"][2]["question_html"]
        q1, q2, q3 = (q["id"] for q in joined["questions"])
        result = phone.post(f"/api/play/{quiz['code']}/submit", json={
            "participant": joined["participant"], "name": "Asha", "answers": {q1: 0, q2: 1, q3: "42"}}).json()
        assert result["score"] == 2
        assert result["review"][2]["your_answer"] == "42" and result["review"][2]["correct_text"] == "42"
        stats = teacher.get(f"/api/quizzes/{quiz['id']}").json()["stats"]
        assert stats[2]["type"] == "number" and stats[2]["percent_correct"] == 100
        csv = teacher.get(f"/api/quizzes/{quiz['id']}/results.csv").text
        assert "42 ✓" in csv and "B ✗" in csv


def test_editing_saves_number_and_true_false_questions() -> None:
    with TestClient(app) as teacher:
        login(teacher, f"editor{RUN}@college.edu", "teacher")
        quiz = teacher.post("/api/quizzes", json={"source": "manual", "questions": [
            {"question": "x", "options": ["a", "b"], "answer": 0}]}).json()
        saved = teacher.patch(f"/api/quizzes/{quiz['id']}", json={"questions": [
            {"type": "number", "question": "Speed of light (×10⁸ m/s)?", "value": 3, "tolerance": 0.05, "unit": "×10⁸ m/s"},
            {"type": "true_false", "question": "Sound needs a medium.", "options": ["True", "False"], "answer": 0},
        ]})
        assert saved.status_code == 200, saved.text
        assert [q["type"] for q in saved.json()["questions"]] == ["number", "true_false"]
        bad = teacher.patch(f"/api/quizzes/{quiz['id']}", json={"questions": [{"type": "number", "question": "x"}]})
        assert bad.status_code == 422


# ---------------------------------------------------------------------------
# Game mode
# ---------------------------------------------------------------------------


def test_game_mode_end_to_end() -> None:
    with TestClient(app) as teacher:
        login(teacher, f"gamehost{RUN}@college.edu", "teacher")
        quiz = teacher.post("/api/quizzes", json={"source": "topic", "topic": "Cells", "count": 2,
                                                  "types": ["choice", "number"]}).json()
        lobby = teacher.post(f"/api/quizzes/{quiz['id']}/live/start", json={"seconds": 20}).json()
        assert lobby["phase"] == "lobby" and lobby["players"] == 0
        phones = []
        for name in ("Asha", "Ravi"):
            phone = TestClient(app)
            joined = phone.post(f"/api/play/{quiz['code']}/join", json={"name": name}).json()
            assert joined["mode"] == "live" and "questions" not in joined
            phones.append((phone, joined["participant"]))
        assert teacher.get(f"/api/quizzes/{quiz['id']}/live").json()["names"] == ["Asha", "Ravi"]

        host = teacher.post(f"/api/quizzes/{quiz['id']}/live/next").json()
        assert host["phase"] == "question" and "reveal" not in host
        qid = host["question"]["id"]
        phone_view = phones[0][0].get(f"/api/play/{quiz['code']}/live", params={"participant": phones[0][1]}).json()
        assert phone_view["phase"] == "question" and "result" not in phone_view
        assert all("answer" not in option for option in phone_view["question"]["options"])
        url = f"/api/play/{quiz['code']}/answer"
        assert phones[0][0].post(url, json={"participant": phones[0][1], "question_id": qid, "answer": 0}).json()["accepted"]
        again = phones[0][0].post(url, json={"participant": phones[0][1], "question_id": qid, "answer": 1}).json()
        assert again.get("again")  # the first answer stands
        assert phones[1][0].post(url, json={"participant": phones[1][1], "question_id": "q9", "answer": 0}).status_code == 409

        reveal = teacher.post(f"/api/quizzes/{quiz['id']}/live/reveal").json()
        assert reveal["phase"] == "reveal" and reveal["reveal"]["counts"][0] == 1
        late = phones[1][0].post(url, json={"participant": phones[1][1], "question_id": qid, "answer": 0})
        assert late.status_code == 409
        mine = phones[0][0].get(f"/api/play/{quiz['code']}/live", params={"participant": phones[0][1]}).json()
        assert mine["result"]["correct"] and mine["result"]["gained"] >= 900 and mine["me"]["rank"] == 1

        host = teacher.post(f"/api/quizzes/{quiz['id']}/live/next").json()
        qid = host["question"]["id"]
        # Time ran out: answers after the grace period are refused.
        with SessionLocal() as db:
            row = db.get(Quiz, quiz["id"])
            row.live = {**row.live, "started_at": (datetime.now(UTC) - timedelta(seconds=40)).isoformat()}
            db.commit()
        assert phones[1][0].post(url, json={"participant": phones[1][1], "question_id": qid, "answer": "42"}).status_code == 409
        teacher.post(f"/api/quizzes/{quiz['id']}/live/next")  # reveal
        podium = teacher.post(f"/api/quizzes/{quiz['id']}/live/next").json()
        assert podium["phase"] == "podium" and podium["status"] == "closed"
        assert podium["leaderboard"][0]["name"] == "Asha"
        end = phones[1][0].get(f"/api/play/{quiz['code']}/live", params={"participant": phones[1][1]}).json()
        assert end["phase"] == "podium" and end["podium"][0]["name"] == "Asha" and end["me"]["rank"] == 2
        results = teacher.get(f"/api/quizzes/{quiz['id']}").json()
        assert results["mode"] == "live" and results["responses"][0]["points"] > 0
        assert "Points" in teacher.get(f"/api/quizzes/{quiz['id']}/results.csv").text
        # A finished game can't be reopened as self-paced without clearing the answers.
        assert teacher.post(f"/api/quizzes/{quiz['id']}/open").status_code == 409
        cleared = teacher.post(f"/api/quizzes/{quiz['id']}/restart").json()
        assert cleared["status"] == "draft" and cleared["mode"] == "self" and cleared["response_count"] == 0


def test_only_the_owner_runs_the_game() -> None:
    with TestClient(app) as teacher:
        login(teacher, f"owner{RUN}@college.edu", "teacher")
        quiz = teacher.post("/api/quizzes", json={"source": "topic", "topic": "Atoms", "count": 1}).json()
    with TestClient(app) as other:
        login(other, f"intruder{RUN}@college.edu", "teacher")
        assert other.post(f"/api/quizzes/{quiz['id']}/live/start", json={"seconds": 20}).status_code == 404
        assert other.get(f"/api/quizzes/{quiz['id']}/live").status_code == 404


# ---------------------------------------------------------------------------
# Quiz from a photo or a file
# ---------------------------------------------------------------------------


def test_quiz_from_a_photo_a_text_file_and_an_uploaded_document(monkeypatch) -> None:
    seen = []

    def fake_generate(**kwargs):
        seen.append(kwargs)
        return "Quiz: Chapter 3", quiz_agent.clean_questions([
            {"type": "choice", "question": "What is shown?", "options": ["A cell", "A star"], "answer": 0}]), "test-model"

    monkeypatch.setattr(quiz_agent, "generate_questions", fake_generate)
    with TestClient(app) as teacher:
        login(teacher, f"material{RUN}@college.edu", "teacher")
        photo = teacher.post("/api/quizzes/from-material", data={"count": "5", "types": "choice,number"},
                             files={"file": ("page.jpg", io.BytesIO(picture_bytes("JPEG")), "image/jpeg")})
        assert photo.status_code == 200, photo.text
        assert photo.json()["source"]["type"] == "material" and len(seen[-1]["images"]) == 1
        assert seen[-1]["types"] == ["choice", "number"]
        text = ("Photosynthesis makes glucose from carbon dioxide and water using light energy. " * 5).encode()
        made = teacher.post("/api/quizzes/from-material", data={"title": "Bio warm-up"},
                            files={"file": ("notes.txt", io.BytesIO(text), "text/plain")})
        assert made.json()["title"] == "Bio warm-up" and "Photosynthesis" in seen[-1]["material_text"]
        assert teacher.post("/api/quizzes/from-material", files={"file": ("x.exe", io.BytesIO(b"MZ"), "application/x")}).status_code == 415
        assert teacher.post("/api/quizzes/from-material", files={"file": ("tiny.txt", io.BytesIO(b"hi"), "text/plain")}).status_code == 422
        assert teacher.post("/api/quizzes/from-material", data={}).status_code == 422
        assert teacher.post("/api/quizzes/from-material", data={"document_id": "nope"}).status_code == 404


# ---------------------------------------------------------------------------
# Maths: follow-ups and practice checks
# ---------------------------------------------------------------------------


def test_practice_answers_are_compared_without_ai() -> None:
    assert equation.check_practice({"answer": "x = 3, 4"}, "4 or 3")["correct"]
    assert equation.check_practice({"answer": "x = 2, −3"}, "x=-3 and 2")["correct"]
    assert equation.check_practice({"answer": "0.5"}, "1/2")["correct"]
    wrong = equation.check_practice({"answer": "x = 2, -3"}, "2")
    assert not wrong["correct"] and wrong["hint"]


def test_maths_follow_up_and_practice_check_belong_to_the_student() -> None:
    with TestClient(app) as student:
        login(student, f"mathsfan{RUN}@school.in", "student")
        queued = student.post("/api/agents/equation", files={"image": ("eq.png", io.BytesIO(picture_bytes()), "image/png")})
        job = wait_for(student, queued.json()["job_id"])
        assert job["status"] == "completed"
        reply = student.post(f"/api/maths/{job['job_id']}/ask", json={"question": "Why factorise?", "step": 1})
        assert reply.status_code == 200 and "step 2" in reply.json()["answer"]
        general = student.post(f"/api/maths/{job['job_id']}/ask", json={"question": "Another way?"}).json()
        assert general["step"] is None
        check = student.post(f"/api/maths/{job['job_id']}/practice/0", json={"answer": "x = 4, 3"}).json()
        assert check["correct"]
        assert student.post(f"/api/maths/{job['job_id']}/practice/7", json={"answer": "1"}).status_code == 404
        saved = student.get(f"/api/jobs/{job['job_id']}").json()["result"]
        assert len(saved["followups"]) == 2 and saved["practice_attempts"]["0"]["correct"]
    with TestClient(app) as other:
        login(other, f"classmate{RUN}@school.in", "student")
        assert other.post(f"/api/maths/{job['job_id']}/ask", json={"question": "hi"}).status_code == 404


# ---------------------------------------------------------------------------
# Grading: whole papers, scanned class PDFs, class report, student view
# ---------------------------------------------------------------------------

PAPER = [{"number": "1", "question": "Define force.", "marks": 5},
         {"number": "2", "question": "A 2 kg mass accelerates at 3 m/s². Find the force.", "marks": 10}]


def scanned_class(pages: int = 6) -> bytes:
    document = fitz.open()
    for index in range(pages):
        page = document.new_page()
        page.insert_text((72, 72), f"Student {index // 2} page {index % 2 + 1}")
    return document.tobytes()


def test_paper_normalising_and_script_cleaning() -> None:
    paper = grading.normalize_paper([{"question": "A", "marks": 4}, {"question": "", "marks": 3},
                                     {"number": "2(b)", "question": "B", "marks": "6"}])
    assert [q["number"] for q in paper] == ["1", "2(b)"] and grading.paper_total(paper) == 10
    assert grading.normalize_paper([], question="Only one", max_marks=7)[0]["marks"] == 7
    cleaned = grading.clean_script({"readable": True, "confidence": "high", "questions": [
        {"number": "Q2(b)", "attempted": True, "pages": [2, 9], "transcription": "b", "comment": "ok",
         "criteria": [{"criterion": "x", "marks": 99, "max_marks": 6, "comment": ""}]},
        {"number": "1", "attempted": False, "pages": [], "transcription": "", "comment": "",
         "criteria": [{"criterion": "y", "marks": 4, "max_marks": 4, "comment": ""}]},
    ]}, paper, pages=3)
    by_number = {q["number"]: q for q in cleaned["questions"]}
    assert by_number["2(b)"]["marks"] == 6 and by_number["2(b)"]["pages"] == [2]
    assert by_number["1"]["marks"] == 0  # not attempted earns nothing
    assert cleaned["marks"] == 6 and cleaned["max_marks"] == 10 and cleaned["criteria"][0]["criterion"] == "Q1"


def test_scanned_pages_are_split_into_scripts(monkeypatch) -> None:
    pages = [b"p"] * 7
    monkeypatch.setattr(grading, "read_page_headers", lambda pages, indexes: {
        0: {"starts_new_script": True, "name": "Asha", "roll_number": ""},
        3: {"starts_new_script": True, "name": "", "roll_number": "12"},
        5: {"starts_new_script": True, "name": "Asha", "roll_number": ""},
    })
    scripts = grading.split_scan(pages)
    assert [s["pages"] for s in scripts] == [[0, 1, 2], [3, 4], [5, 6]]
    assert [s["student"] for s in scripts] == ["Asha", "Roll 12", "Asha (2)"]
    fixed = grading.split_scan(pages, pages_per_student=3)
    assert [s["pages"] for s in fixed] == [[0, 1, 2], [3, 4, 5], [6]]


def test_scanned_class_pdf_with_a_question_paper() -> None:
    with TestClient(app) as teacher:
        login(teacher, f"scanner{RUN}@college.edu", "teacher")
        queued = teacher.post("/api/agents/grading", data={
            "title": "Unit test", "paper": json.dumps(PAPER), "scan": "true", "pages_per_student": "2"},
            files=[("files", ("class.pdf", io.BytesIO(scanned_class()), "application/pdf"))])
        assert queued.status_code == 200, queued.text
        job = wait_for(teacher, queued.json()["job_id"])
        assert job["status"] == "completed", job
        assert job["request"]["page_count"] == 6 and "page_uris" not in job["request"]
        result = job["result"]
        assert len(result["grades"]) == 3 and result["max_marks"] == 15
        first = result["grades"][0]
        assert first["scan_pages"] == [0, 1] and [q["number"] for q in first["questions"]] == ["1", "2"]
        report = result["class_report"]
        assert sum(band["students"] for band in report["bands"]) == 3
        assert [q["number"] for q in report["questions"]] == ["1", "2"] and report["common_mistakes"]
        page = teacher.get(f"/api/jobs/{job['job_id']}/pages/1")
        assert page.status_code == 200 and page.headers["content-type"] == "image/jpeg"
        assert teacher.get(f"/api/jobs/{job['job_id']}/pages/7").status_code == 404
        csv = next(a for a in job["artifacts"] if a["type"] == "csv")
        assert "Q1" in teacher.get(f"/api/artifacts/{csv['id']}").content.decode("utf-8-sig")
    with TestClient(app) as other:
        login(other, f"otherschool{RUN}@elsewhere.edu", "teacher")
        assert other.get(f"/api/jobs/{job['job_id']}/pages/1").status_code == 404


def test_grading_needs_a_question_or_a_paper() -> None:
    with TestClient(app) as teacher:
        login(teacher, f"empty{RUN}@college.edu", "teacher")
        files = [("files", ("Asha.txt", io.BytesIO(b"force is a push"), "text/plain"))]
        assert teacher.post("/api/agents/grading", data={"question": ""}, files=files).status_code == 422
        assert teacher.post("/api/agents/grading", data={"paper": "not json"}, files=files).status_code == 422
        ok = teacher.post("/api/agents/grading", data={"paper": json.dumps(PAPER)}, files=files)
        job = wait_for(teacher, ok.json()["job_id"])
        assert job["result"]["grades"][0]["max_marks"] == 15


def test_assignment_paper_and_the_students_annotated_view() -> None:
    with TestClient(app) as teacher:
        login(teacher, f"classpaper{RUN}@school.in", "teacher")
        classroom = teacher.post("/api/classes", json={"name": "Physics 11A", "subject": "Physics"}).json()
        assert teacher.post(f"/api/classes/{classroom['id']}/assignments", json={"title": "Empty"}).status_code == 422
        assignment = teacher.post(f"/api/classes/{classroom['id']}/assignments",
                                  json={"title": "Unit 2", "questions": PAPER}).json()
        assert assignment["max_marks"] == 15
        code = teacher.get(f"/api/classes/{classroom['id']}").json()["join_code"]
        with TestClient(app) as student:
            login(student, f"riya{RUN}@school.in", "student")
            student.post("/api/classes/join", json={"code": code, "display_name": "Riya"})
            view = student.get(f"/api/assignments/{assignment['id']}").json()
            assert [q["number"] for q in view["paper"]] == ["1", "2"]
            student.post(f"/api/assignments/{assignment['id']}/submit", data={"text": ""},
                         files=[("files", ("p1.jpg", io.BytesIO(picture_bytes("JPEG")), "image/jpeg")),
                                ("files", ("p2.jpg", io.BytesIO(picture_bytes("JPEG")), "image/jpeg"))])
            job = teacher.post(f"/api/assignments/{assignment['id']}/grade").json()
            wait_for(teacher, job["job_id"])
            assert student.get(f"/api/assignments/{assignment['id']}").json()["grade"] is None  # not released
            teacher.patch(f"/api/assignments/{assignment['id']}", json={"grades_released": True})
            grade = student.get(f"/api/assignments/{assignment['id']}").json()["grade"]
            assert [q["number"] for q in grade["questions"]] == ["1", "2"]
            assert grade["page_sources"] == [[0, 0], [1, 0]]
            assert all(q["pages"] for q in grade["questions"])


@pytest.mark.parametrize("pages_per_student", [0, 3])
def test_split_runs_in_mock_mode(pages_per_student) -> None:
    pages = grading.scan_pages([])
    assert pages == []
    assert grading.split_scan([b"a", b"b", b"c"], pages_per_student=pages_per_student)


def test_old_local_database_gets_the_new_columns(tmp_path) -> None:
    import sqlalchemy as sa

    from app.core import database

    engine = sa.create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE quizzes (id VARCHAR(36) PRIMARY KEY, title VARCHAR(300))"))
        connection.execute(sa.text("CREATE TABLE assignments (id VARCHAR(36) PRIMARY KEY, title VARCHAR(300))"))
    original = database.engine
    database.engine = engine
    try:
        database.add_missing_columns()
    finally:
        database.engine = original
    columns = {c["name"] for c in sa.inspect(engine).get_columns("quizzes")}
    assert {"mode", "seconds_per_question", "live"} <= columns
    assert "paper" in {c["name"] for c in sa.inspect(engine).get_columns("assignments")}
    with engine.connect() as connection:
        connection.execute(sa.text("INSERT INTO quizzes (id, title) VALUES ('a', 'b')"))
        assert connection.execute(sa.text("SELECT mode, seconds_per_question FROM quizzes")).one() == ("self", 20)


def test_frontend_has_the_new_classroom_screens() -> None:
    from pathlib import Path

    page = Path("app/static/index.html").read_text(encoding="utf-8")
    script = Path("app/static/app.js").read_text(encoding="utf-8")
    phone = Path("app/static/play.js").read_text(encoding="utf-8")
    assert 'id="game-host"' in page and 'value="material"' in page and 'id="grade-paper"' in page
    assert 'name="grade-upload"' in page and 'id="as-paper"' in page
    assert "function openGameHost" in script and "function classReportHtml" in script and "function studentPages" in script
    assert "/api/maths/" in script and "function pollGame" in phone and "/answer" in phone
