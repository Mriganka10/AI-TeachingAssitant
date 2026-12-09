"""Phase 3: classes and share links, live QR quizzes, AI grading, handwritten maths."""

import csv
import io
import uuid

from fastapi.testclient import TestClient

from app.agents import grading, quiz
from app.core.mathml import latex_to_mathml
from app.main import app
from tests.test_student import login, picture_bytes


def unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def teacher() -> TestClient:
    client = TestClient(app)
    assert login(client, f"{unique('t')}@college.edu", "teacher").status_code == 200
    return client


def student(name: str = "s") -> tuple[TestClient, str]:
    client = TestClient(app)
    email = f"{unique(name)}@gmail.com"
    assert login(client, email, "student").status_code == 200
    return client, email


def wait_job(client: TestClient, job_id: str) -> dict:
    # Background tasks run before TestClient returns, so the job is already finished.
    return client.get(f"/api/jobs/{job_id}").json()


# ---------------------------------------------------------------------------
# Classes and share links
# ---------------------------------------------------------------------------


def test_class_share_link_join_and_shared_lesson_files():
    staff = teacher()
    with staff:
        created = staff.post("/api/classes", json={"name": "BBA Section A", "subject": "Finance"}).json()
        assert len(created["join_code"]) == 6 and "/join/" in created["share_url"]
        assert staff.get(f"/api/classes/{created['id']}/qr.png").headers["content-type"] == "image/png"

        lesson = staff.post(
            "/api/agents/teaching", json={"topic": "Time value of money", "duration_minutes": 60}
        ).json()
        assert wait_job(staff, lesson["job_id"])["status"] == "completed"
        shared = staff.post(
            f"/api/classes/{created['id']}/shares", json={"kind": "lesson", "ref_id": lesson["job_id"]}
        )
        assert shared.status_code == 200
        assert {item["type"] for item in shared.json()["files"]} == {"pptx"}

    pupil, email = student()
    with pupil:
        token = created["share_url"].rsplit("/", 1)[-1]
        assert pupil.get(f"/api/classes/lookup/{token}").json()["name"] == "BBA Section A"
        joined = pupil.post("/api/classes/join", json={"code": token, "display_name": "Asha"})
        assert joined.status_code == 200 and joined.json()["joined"] is True
        # The join code works too and joining twice is harmless.
        assert pupil.post("/api/classes/join", json={"code": created["join_code"].lower()}).json()["joined"] is False

        classes = pupil.get("/api/classes").json()
        assert [item["name"] for item in classes] == ["BBA Section A"]
        detail = pupil.get(f"/api/classes/{created['id']}").json()
        files = detail["shares"][0]["files"]
        assert [item["type"] for item in files] == ["pptx"]
        # Slides open for the class member...
        assert pupil.get(f"/api/artifacts/{files[0]['id']}").status_code == 200
        # ...but never the teacher's guide.
        full = staff.get(f"/api/jobs/{lesson['job_id']}").json()
        guide = next(item for item in full["artifacts"] if item["type"] == "pdf")
        assert pupil.get(f"/api/artifacts/{guide['id']}").status_code == 404
        # Students cannot see the teacher's own lesson job.
        assert pupil.get(f"/api/jobs/{lesson['job_id']}").status_code == 404

    roster = staff.get(f"/api/classes/{created['id']}").json()
    assert roster["member_list"][0]["email"] == email and roster["member_list"][0]["name"] == "Asha"

    outsider, _ = student("o")
    with outsider:
        assert outsider.get(f"/api/artifacts/{files[0]['id']}").status_code == 404
        assert outsider.get(f"/api/classes/{created['id']}").status_code == 404


def test_closed_joining_new_link_and_staff_cannot_join():
    staff = teacher()
    created = staff.post("/api/classes", json={"name": "Physics"}).json()
    other_staff = teacher()
    assert other_staff.post("/api/classes/join", json={"code": created["join_code"]}).status_code == 403
    assert other_staff.get(f"/api/classes/{created['id']}").status_code == 404

    staff.patch(f"/api/classes/{created['id']}", json={"joining_open": False})
    pupil, _ = student()
    assert pupil.post("/api/classes/join", json={"code": created["join_code"]}).status_code == 403

    staff.patch(f"/api/classes/{created['id']}", json={"joining_open": True})
    renewed = staff.post(f"/api/classes/{created['id']}/new-link").json()
    assert renewed["join_code"] != created["join_code"]
    assert pupil.post("/api/classes/join", json={"code": created["join_code"]}).status_code == 404
    assert pupil.post("/api/classes/join", json={"code": renewed["join_code"]}).status_code == 200


# ---------------------------------------------------------------------------
# Live QR quiz
# ---------------------------------------------------------------------------


def test_live_quiz_from_topic_play_without_sign_in_and_results():
    staff = teacher()
    made = staff.post("/api/quizzes", json={"source": "topic", "topic": "Photosynthesis", "count": 4}).json()
    assert made["status"] == "draft" and len(made["questions"]) == 4 and len(made["code"]) == 6
    code = made["code"]

    phone = TestClient(app)
    assert phone.get(f"/api/play/{code}").status_code == 404  # drafts are hidden

    staff.post(f"/api/quizzes/{made['id']}/open")
    info = phone.get(f"/api/play/{code}").json()
    assert info["question_count"] == 4 and info["status"] == "open"
    joined = phone.post(f"/api/play/{code}/join", json={"name": "Ravi"}).json()
    questions = joined["questions"]
    assert all("answer" not in item and "explanation" not in item for item in questions)
    # Same order after a reload.
    again = phone.get(f"/api/play/{code}/questions", params={"participant": joined["participant"]}).json()
    assert [q["options"] for q in again["questions"]] == [q["options"] for q in questions]

    correct = {q["id"]: q["answer"] for q in made["questions"]}
    answers = {qid: correct[qid] for qid in list(correct)[:3]}  # 3 right, 1 skipped
    submitted = phone.post(
        f"/api/play/{code}/submit",
        json={"participant": joined["participant"], "name": "Ravi", "roll_number": "12", "answers": answers},
    ).json()
    assert submitted["score"] == 3 and submitted["total"] == 4
    assert submitted["review"][0]["answer"] == correct["q1"]
    # A second submit returns the first result instead of a new attempt.
    repeat = phone.post(
        f"/api/play/{code}/submit",
        json={"participant": joined["participant"], "name": "Ravi", "answers": {}},
    ).json()
    assert repeat["score"] == 3

    second = phone.post(f"/api/play/{code}/join", json={"name": "Meera"}).json()
    phone.post(
        f"/api/play/{code}/submit",
        json={"participant": second["participant"], "name": "Meera", "answers": {"q1": (correct["q1"] + 1) % 4}},
    )

    live = staff.get(f"/api/quizzes/{made['id']}").json()
    assert live["response_count"] == 2
    assert live["responses"][0]["name"] == "Ravi"
    first = live["stats"][0]
    assert first["answered"] == 2 and first["correct"] == 1 and first["percent_correct"] == 50
    assert first["common_wrong"] == (correct["q1"] + 1) % 4

    report = staff.get(f"/api/quizzes/{made['id']}/results.csv")
    rows = list(csv.reader(io.StringIO(report.content.decode("utf-8-sig"))))
    assert rows[0][:4] == ["Name", "Roll number", "Email", "Score"] and len(rows) == 3
    assert staff.get(f"/api/quizzes/{made['id']}/qr.png").status_code == 200

    staff.post(f"/api/quizzes/{made['id']}/close")
    late = phone.post(f"/api/play/{code}/join", json={"name": "Late"})
    assert late.status_code == 409
    # Editing questions after students answered is refused.
    edit = staff.patch(
        f"/api/quizzes/{made['id']}",
        json={"questions": [{"question": "New?", "options": ["a", "b"], "answer": 0}]},
    )
    assert edit.status_code == 409


def test_quiz_from_lesson_and_manual_edit_and_class_share():
    staff = teacher()
    lesson = staff.post("/api/agents/teaching", json={"topic": "Supply and demand"}).json()
    made = staff.post(
        "/api/quizzes", json={"source": "lesson", "lesson_job_id": lesson["job_id"], "count": 3}
    ).json()
    assert len(made["questions"]) == 3 and made["questions"][0]["answer"] == 0

    edited = staff.patch(
        f"/api/quizzes/{made['id']}",
        json={
            "title": "Week 3 check",
            "questions": [
                {"question": "2 + 2?", "options": ["3", "4", "5"], "answer": 1, "explanation": "Add."},
                {"question": "Bad", "options": ["same", "same"], "answer": 0},
            ],
        },
    ).json()
    assert edited["title"] == "Week 3 check" and len(edited["questions"]) == 1

    room = staff.post("/api/classes", json={"name": "Econ"}).json()
    staff.post("/api/classes/" + room["id"] + "/shares", json={"kind": "quiz", "ref_id": made["id"]})
    pupil, _ = student()
    pupil.post("/api/classes/join", json={"code": room["join_code"]})
    # A draft quiz is not shown to students yet.
    assert [s for s in pupil.get(f"/api/classes/{room['id']}").json()["shares"] if s] == []
    staff.post(f"/api/quizzes/{made['id']}/open")
    shares = [s for s in pupil.get(f"/api/classes/{room['id']}").json()["shares"] if s]
    assert shares[0]["quiz"]["code"] == made["code"]

    # A signed-in student's answer is linked to their account and shown in the class.
    joined = pupil.post(f"/api/play/{made['code']}/join", json={"name": "Asha"}).json()
    pupil.post(
        f"/api/play/{made['code']}/submit",
        json={"participant": joined["participant"], "name": "Asha", "answers": {"q1": 1}},
    )
    shares = [s for s in pupil.get(f"/api/classes/{room['id']}").json()["shares"] if s]
    assert shares[0]["quiz"]["my_score"] == {"score": 1, "total": 1}


def test_question_cleaning_and_shuffle_rules():
    cleaned = quiz.clean_questions(
        [
            {"question": "Q", "options": ["a", "b", "c"], "answer": "B", "explanation": ""},
            {"question": "Q", "options": ["a"], "answer_index": 0},
            {"question": "Q", "options": ["a", "b"], "answer_index": 5},
        ]
    )
    assert len(cleaned) == 1 and cleaned[0]["answer"] == 1
    ordered = quiz.public_questions(
        [{"id": "q1", "question": "n", "options": ["1", "2", "3", "4"], "answer": 0}], seed="x", shuffle=True
    )
    assert [o["text"] for o in ordered[0]["options"]] == ["1", "2", "3", "4"]


# ---------------------------------------------------------------------------
# Assignments and AI grading
# ---------------------------------------------------------------------------


def test_assignment_submit_grade_edit_and_release():
    staff = teacher()
    room = staff.post("/api/classes", json={"name": "Chemistry"}).json()
    task = staff.post(
        f"/api/classes/{room['id']}/assignments",
        json={"title": "Bonding", "question": "Explain ionic bonding with an example.", "max_marks": 10},
    ).json()

    first, first_email = student("a")
    second, _ = student("b")
    for client, name in ((first, "Asha"), (second, "Bilal")):
        client.post("/api/classes/join", json={"code": room["join_code"], "display_name": name})
    long_answer = "Ionic bonding transfers electrons from a metal to a non-metal. " * 6
    assert first.post(f"/api/assignments/{task['id']}/submit", data={"text": long_answer}).status_code == 200
    photo = second.post(
        f"/api/assignments/{task['id']}/submit",
        files=[("files", ("page1.png", picture_bytes(), "image/png"))],
    )
    assert photo.status_code == 200
    assert first.post(f"/api/assignments/{task['id']}/submit", data={"text": " "}).status_code == 422

    queued = staff.post(f"/api/assignments/{task['id']}/grade").json()
    job = wait_job(staff, queued["job_id"])
    assert job["status"] == "completed", job
    assert {item["type"] for item in job["artifacts"]} == {"csv", "docx"}
    assert job["result"]["summary"]["graded"] == 2

    detail = staff.get(f"/api/assignments/{task['id']}").json()
    asha = next(item for item in detail["submissions"] if item["email"] == first_email)
    assert asha["grade"]["marks"] == 10 and asha["name"] == "Asha"
    assert detail["submissions"][1]["files"][0]["name"] == "page1.png"
    assert staff.get(f"/api/submissions/{detail['submissions'][1]['id']}/files/0").status_code == 200

    # Hidden from the student until released.
    assert first.get(f"/api/assignments/{task['id']}").json()["grade"] is None
    override = staff.put(f"/api/submissions/{asha['id']}/grade", json={"marks": 8.3, "feedback": "Good."}).json()
    assert override["grade"]["marks"] == 8.5 and override["grade"]["teacher_edited"] is True
    # Marking again keeps the teacher's own marks.
    wait_job(staff, staff.post(f"/api/assignments/{task['id']}/grade").json()["job_id"])
    staff.patch(f"/api/assignments/{task['id']}", json={"grades_released": True})
    seen = first.get(f"/api/assignments/{task['id']}").json()["grade"]
    assert seen["marks"] == 8.5 and seen["feedback"] == "Good."

    # Another student cannot open someone else's answer file.
    other = second.get(f"/api/submissions/{asha['id']}/files/0")
    assert other.status_code == 404
    staff.patch(f"/api/assignments/{task['id']}", json={"accepting": False})
    assert first.post(f"/api/assignments/{task['id']}/submit", data={"text": "late"}).status_code == 409


def test_grading_uploaded_answer_sheets_groups_pages_by_student():
    staff = teacher()
    files = [
        ("files", ("Asha page 1.png", picture_bytes(), "image/png")),
        ("files", ("Asha page 2.png", picture_bytes(), "image/png")),
        ("files", ("Ravi.txt", b"Short answer.", "text/plain")),
    ]
    queued = staff.post(
        "/api/agents/grading",
        data={"title": "Unit test", "question": "Define force.", "max_marks": "5"},
        files=files,
    )
    assert queued.status_code == 200, queued.text
    job = wait_job(staff, queued.json()["job_id"])
    assert job["status"] == "completed", job
    names = [item["student"] for item in job["result"]["grades"]]
    assert names == ["Asha", "Ravi"]
    asha = job["result"]["grades"][0]
    assert asha["marks"] == 5 and asha["max_marks"] == 5
    sheet = next(item for item in job["artifacts"] if item["type"] == "csv")
    rows = list(csv.reader(io.StringIO(staff.get(f"/api/artifacts/{sheet['id']}").content.decode("utf-8-sig"))))
    assert rows[0][:3] == ["Student", "Marks", "Out of"] and rows[1][0] == "Asha"

    pupil, _ = student()
    assert pupil.post("/api/agents/grading", data={"question": "x"}, files=files[:1]).status_code == 403


def test_grade_cleaning_clamps_and_flags():
    cleaned = grading.clean_grade(
        {
            "readable": True,
            "criteria": [
                {"criterion": "Ideas", "marks": 9, "max_marks": 5, "comment": ""},
                {"criterion": "Use", "marks": 2.26, "max_marks": 5, "comment": ""},
            ],
            "marks_awarded": 99,
            "confidence": "low",
            "needs_review": False,
        },
        10,
    )
    assert cleaned["marks"] == 7.5 and cleaned["needs_review"] is True
    assert grading.student_name_from_file("Priya_Sharma-page-3.jpg") == "Priya Sharma"


# ---------------------------------------------------------------------------
# Handwritten maths
# ---------------------------------------------------------------------------


def test_equation_photo_for_students_and_teachers():
    for client in (student()[0], teacher()):
        queued = client.post(
            "/api/agents/equation",
            files={"image": ("work.jpg", picture_bytes("JPEG"), "image/jpeg")},
            data={"prompt": "Check my working", "language": "English"},
        )
        assert queued.status_code == 200, queued.text
        job = wait_job(client, queued.json()["job_id"])
        assert job["status"] == "completed"
        result = job["result"]
        assert result["steps"][0]["mathml"].startswith("<math")
        assert result["final_answer"]["plain"] == "x = 2, 3"
        assert any(item["agent_type"] == "equation" for item in client.get("/api/jobs").json())
        image_id = job["request"]["image_document_id"]
        assert client.get(f"/api/images/{image_id}").status_code == 200


def test_mathml_is_safe():
    assert latex_to_mathml(r"\frac{1}{2}").startswith('<math xmlns="http://www.w3.org/1998/Math/MathML"')
    unsafe = latex_to_mathml(r"\text{<img src=x onerror=alert(1)>} + 1")
    assert "<img" not in unsafe and "onerror=" not in unsafe.replace("&lt;", "")
    assert latex_to_mathml("") == ""


def test_pages_are_served():
    client = TestClient(app)
    assert "quiz" in client.get("/q/123456").text.lower()
    assert client.get("/join/abc").status_code == 200
