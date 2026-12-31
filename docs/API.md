# API Reference

Local base URL:

```text
http://127.0.0.1:8000
```

Interactive OpenAPI documentation:

```text
http://127.0.0.1:8000/docs
```

## Health

```http
GET /health
```

```json
{"status":"ok","service":"Kairoz Scholar Studio by Kairoz Corporation"}
```

## Authentication

### Request OTP

```http
POST /api/auth/request-otp
Content-Type: application/json
```

```json
{"email":"professor@university.edu"}
```

Local non-production mode may return `dev_otp`. Production must deliver OTP through SMTP and must
not return the code.

### Verify OTP

```http
POST /api/auth/verify
Content-Type: application/json
```

```json
{"email":"professor@university.edu","otp":"123456"}
```

The response sets an HTTP-only session cookie.

### Current User

```http
GET /api/auth/me
```

### Logout

```http
POST /api/auth/logout
```

## Documents

### Upload Source

```http
POST /api/documents
Content-Type: multipart/form-data
```

Fields:

- `collection`: `previous_notes` (lecture notes), `books` or `case_studies` (read by the Teaching
  Assistant); `research_papers` (related literature for paper reviews); or `manuscripts` (papers to
  review).
- Students: `knowledge_base` only (their own resources for Deep and Quick Search).
- `file`: PDF, DOCX, TXT, MD, or CSV

`DELETE /api/documents/{id}` removes one of your own files.

Example:

```bash
curl -X POST http://127.0.0.1:8000/api/documents \
  -b cookies.txt \
  -F "collection=previous_notes" \
  -F "file=@week3-notes.pdf"
```

Maximum size defaults to 50 MB and is configured by `MAX_UPLOAD_MB`.

### List Sources

```http
GET /api/documents
```

Only documents for the signed-in tenant are returned. Each item has `id`, `filename`,
`collection`, `size_bytes`, `status` and `uploaded_at`.

## Quick Response

```http
POST   /api/answers                {"question": "...", "use_web_search": true, "language": ""}
POST   /api/answers/{id}/ask       {"question": "a follow-up"}
POST   /api/answers/{id}/retry     ask the last question again after it failed
GET    /api/answers                the account's conversations (newest first)
GET    /api/answers/{id}           one conversation
DELETE /api/answers/{id}
```

Teachers (Teaching workspace) and students; researchers get 403. A conversation is a job of type
`answer`; each turn has `status` `pending`, `done` or `failed`. Answers are made in the
background (the worker in production), so poll `GET /api/answers/{id}` while a turn is pending.
A done turn has `answer` = `{title, blocks, follow_ups, sources}` and `text` (plain text). Block
`kind` is `paragraph`, `heading`, `bullets`, `steps`, `formula` (with `latex` and `mathml`),
`example` or `table` (`rows`, first row = header). `sources` are only the pages the web search
cited. Settings: `QUICK_ANSWER_ENABLED`, `QUICK_ANSWER_MODEL` (empty = `OPENAI_MODEL`),
`QUICK_ANSWER_REASONING_EFFORT` (default low), `QUICK_ANSWER_MAX_OUTPUT_TOKENS`,
`QUICK_ANSWER_MAX_TURNS` (30 per conversation).

## Deep Research (students and researchers)

```http
POST   /api/deep-research                     {problem_statement, expected_outcome, organisation, sector, level,
                                               institute, team_name, voice_choice, file_ids}
GET    /api/deep-research                     the account's projects
GET    /api/deep-research/{id}                one project (poll while "busy" is true)
POST   /api/deep-research/{id}/inputs         fix the five fields after "needs_input"
POST   /api/deep-research/{id}/answers        {answers: [{id, answer, skipped}], voice_choice, ai_allowed};
                                               Q4 is required; framework projects also need ai_allowed (true/false)
POST   /api/deep-research/{id}/brief/correct  {correction}
POST   /api/deep-research/{id}/brief/confirm  start the research
POST   /api/deep-research/{id}/changes        {request, selection, suggestion_id}
POST   /api/deep-research/{id}/changes/confirm | cancel | keep | undo
POST   /api/deep-research/{id}/versions/{n}/restore
POST   /api/deep-research/{id}/set-b          {answers: {B1..B5}}
POST   /api/deep-research/{id}/finalise       needs B3 answered "yes"; exports Word and PDF
POST   /api/deep-research/{id}/retry          run the step that failed again
DELETE /api/deep-research/{id}
GET    /api/deep-research/allowance           today's Deep Search tokens {used, limit, left, resets_at}
POST   /api/deep-research/{id}/export         one-step projects: Word and PDF of the current version
GET    /api/deep-research/admin/held          admins: reports held after failed checks
POST   /api/deep-research/admin/{id}/release
```

`stage` is one of planning, needs_input, questions, brief, researching, review, changing, held,
finalising, final, stopped (the institute does not allow AI-assisted work) or failed. Every Claude
step runs in the background; `progress` lists the steps. `review.answers` holds A1 to A18 with
`answer` (yes, no, cannot_tell, or not_run for A18), `proof`, `problem` and `by` (code, reviewer or
both). A held report is not sent to the student (`report` is null) until an admin releases it.
`pending_change.status` is planning, needs_answer, declined, awaiting_confirm, proposed or error;
a proposed change has `compare` (each changed part, before and after) and its own `review`.
Teachers in the Teaching workspace get 403. `engine` names the AI that wrote the project
("Claude (Anthropic)" or "GPT (OpenAI)"): Claude when `ANTHROPIC_API_KEY` is set, otherwise OpenAI
(`DEEP_RESEARCH_PROVIDER`).

New projects start with only `problem_statement` (plus organisation, sector, level, institute,
team_name, file_ids); `expected_outcome` and `voice_choice` are optional and not asked. They go from
`researching` straight to `review` with `artifacts` (Word and PDF) and `direct: true`; `needs_input`
means the problem statement must be clearer (POST /inputs). Every step that calls a model returns
429 once the user's daily allowance is used.

Projects on research framework v1 (`engine_version: "framework"`, the default for new projects)
return the same keys, plus: `report_html` (the twelve-part report as HTML, model text escaped),
`outcome_scores` (`[{id, text, percent}]`, how fully each expected outcome is covered),
`missing_items`, `still_missing`, `budget` (tokens allowed for one run), `budget_notes` and `usage`
(`agents.{name}.{model, calls, input, cache_write, cache_read, output, tokens, cost_usd}` and a
`total` with `searches` and `search_cost_usd`). Release returns 409 when a check that can never be
waived (A3, A7, A8, A17) still fails.

## Teaching Assistant

```http
POST /api/agents/teaching
Content-Type: application/json
```

Teachers (Teaching workspace) and students both use this. For a student account the server
sets `"learner": true` (the browser cannot set it) and ignores `collections`: the lesson is
written for the student as a study pack, the job result has `"for_learner": true`, and the guide
uses learner labels ("Study guide", "Try it yourself", "Study tip") instead of the teacher's.
`STUDENT_LESSONS_ENABLED=false` switches it off for students (503); a student video also needs
`STUDENT_VIDEO_ENABLED`. Researchers get 403.

```json
{
  "topic": "Time value of money",
  "course": "MBA Finance",
  "audience": "Postgraduate students",
  "duration_minutes": 60,
  "difficulty": "intermediate",
  "use_web_search": true,
  "generate_video": true,
  "video_min_minutes": 4,
  "video_max_minutes": 15,
  "collections": ["previous_notes", "books", "case_studies"],
  "instructions": "Include one Indian business example"
}
```

The response queues the job and returns immediately:

```json
{
  "job_id": "uuid",
  "status": "running",
  "result": null,
  "error": null,
  "artifacts": []
}
```

Use `GET /api/jobs/{job_id}` to poll until the job reaches `completed` or `failed`.
`video_min_minutes` and `video_max_minutes` are optional positive integers. Their deployment
defaults remain 4 and 15, but a request may select a shorter or longer range. Both values must be
provided together, and the minimum cannot exceed the maximum.

When `generate_video` is true, a successful teaching job includes an `mp4` artifact containing a
content-grounded multimedia overview with several explanatory visual compositions and
provider-selectable AI narration. The final duration is verified against the requested range. If it
fails, the job remains completed with its JSON, DOCX, PDF, and PPTX artifacts and returns a
non-fatal `warning`.

## Research Paper Assistant

```http
POST /api/agents/research
Content-Type: application/json
```

```json
{
  "manuscript_document_id": "id returned by POST /api/documents",
  "discipline": "Educational psychology",
  "paper_type": "auto",
  "target_venue": "Computers & Education",
  "author_name": "Dr A. Sen",
  "generate_revision": true,
  "use_web_search": false,
  "check_claims": true,
  "citation_style": "auto",
  "ai_disclosure": true,
  "collections": ["research_papers"],
  "instructions": "Is the methodology strong enough for a Q1 journal?"
}
```

- `manuscript_document_id` (required): an uploaded document of the same tenant with readable
  text. Unknown IDs return 404; documents without text return 422.
- `paper_type`: `auto`, `empirical`, `review`, `theoretical`, `methods`, `case_study` or `other`.
- `author_name`: written into the document properties of the exported files and used as the
  author of the tracked changes. Leave blank for blank metadata.
- `generate_revision`: when false, only the review report is produced.
- `collections`: where related literature is retrieved from; the manuscript itself is excluded.
- `check_claims`: look up the paper's key claims in open scholarly databases (OpenAlex, Crossref,
  Semantic Scholar, arXiv, Europe PMC, CourtListener); quotes are accepted only when found word
  for word.
- `citation_style`: `auto` (follow the paper), `apa`, `ieee`, `vancouver`, `harvard` or `chicago`,
  for references added to the revised paper.
- `ai_disclosure`: add a suggested declaration of AI-assisted writing to the review report.

A completed review job has these artifacts: `<title>-review.json`, `<title>-review.docx`,
`<title>-review.pdf` and, with a revision, `<title>-revised.docx`, `<title>-revised.pdf` and
`<title>-revised-tracked-changes.docx`. `result` holds the review, the request summary, the parsed
manuscript (`manuscript`) and the revision: `revision.sections[]` (with `heading`,
`original_heading`, `level`, `action` keep/revise/expand/add, `status`, `original`, `revised`,
`tables`, `changes` and `author_notes`), `revision.keywords`, `revision.new_references` (verified,
with DOI or arXiv ID) and `revision.dropped_sections`. Set `use_web_search` to true to allow
verified new references. If some sections had to keep their original text, the job
is `completed` with a `warning` naming them.

## Picture Explainer and Maths

```http
POST /api/pictures/search               {"topic": "human brain anatomy"}
GET  /api/pictures/{picture_id}         a found picture (JPEG)
POST /api/agents/image-explainer        multipart: image or picture_id, prompt, mode (camera|motion), length (short|standard|detailed), language
GET  /api/images/{document_id}
POST /api/agents/equation               multipart: image, prompt, language
POST /api/maths/{job_id}/ask            {"question": "Why do we divide by 2?", "step": 2}
POST /api/maths/{job_id}/practice/{index}   {"answer": "x = 3, 4"}
```

- `pictures/search` returns `{"pictures": [{id, title, credit, source_url, preview_url}]}`: up to
  four openly licensed Wikimedia Commons pictures that an AI check confirmed show the topic. It
  takes about 10 to 30 seconds. 404 with a message when none is found or the library cannot be
  reached. Send the chosen `id` as `picture_id`; the job's `request` and `result` then carry
  `picture_credit` and `picture_source`, and the credit is drawn on every frame of the video.
  With no `prompt`, the question becomes "Explain <topic> part by part."
- `mode=motion` adds Gemini Omni Flash motion shots (needs Gemini billing); without it the video is
  a camera tour and the job carries a warning.
- Maths follow-ups and practice checks work only on a finished maths job that the signed-in person
  created (others get 404). `step` is 0-based and optional. Follow-ups are saved in
  `result.followups` (at most 20 per solution, then 429) and practice attempts in
  `result.practice_attempts`. A practice answer is `{"correct", "feedback", "hint"}`; plain number
  answers ("4 or 3", "1/2") are checked without calling the AI.

## Classes and Assignments

```http
POST /api/classes                       {"name": "Physics 11A", "subject": "Physics"}
GET  /api/classes
GET/PATCH /api/classes/{class_id}
POST /api/classes/{class_id}/new-link
GET  /api/classes/{class_id}/qr.png
GET  /api/classes/lookup/{code}
POST /api/classes/join                  {"code": "ABC123", "display_name": "Riya"}
POST /api/classes/{class_id}/leave
DELETE /api/classes/{class_id}/members/{member_id}
POST /api/classes/{class_id}/shares     DELETE /api/classes/{class_id}/shares/{share_id}
POST /api/classes/{class_id}/assignments
GET/PATCH /api/assignments/{assignment_id}
POST /api/assignments/{assignment_id}/submit     students; multipart: text, files
POST /api/assignments/{assignment_id}/grade      queue AI marking of all submissions
PUT  /api/submissions/{submission_id}/grade      teacher's own mark
GET  /api/submissions/{submission_id}/files/{index}
```

An assignment is one question or a whole question paper:

```json
{
  "title": "Unit 2 paper",
  "language": "English",
  "questions": [
    {"number": "1", "question": "Define force.", "marks": 5, "model_answer": "", "rubric": ""},
    {"number": "2", "question": "A 2 kg mass accelerates at 3 m/s². Find the force.", "marks": 10}
  ]
}
```

With `questions`, `max_marks` is their total. Without them, `question` is required (422 otherwise)
and `model_answer`, `rubric` and `max_marks` apply. `PATCH` with `{"grades_released": true}` shows
marks to students. A released grade has `marks`, `feedback`, `strengths`, `improvements`,
`criteria`, `questions[]` (`number`, `marks`, `max_marks`, `comment`, `criteria`, `pages`,
`attempted`) and `page_sources` (for each page the marker read: `[file index, page in file]`).

## AI Grading

```http
POST /api/agents/grading     multipart
```

| Field | Meaning |
| --- | --- |
| `files` | Answer files: one per student, or "Name page 1.jpg"... With `scan=true`: the scanned class PDF(s) or page photos, in order |
| `question`, `model_answer`, `rubric`, `max_marks` | One question |
| `paper` | Instead of `question`: a JSON list of questions as in assignments above |
| `scan` | `true` = the files are one pile of scripts for the whole class (up to `GRADING_MAX_SCAN_PAGES`, 400) |
| `pages_per_student` | With `scan`: 0 finds each script by the name or roll number on its first page; N splits every N pages |
| `title`, `language` | Report title and feedback language |

Without a question or a paper the request is refused (422). The job's `result` holds `paper`,
`schemes` (one marking scheme per question), `grades[]` (per student: `marks`, `max_marks`,
`questions[]`, `criteria`, `feedback`, `needs_review`, and for scans `scan_pages`), `summary` and
`class_report`:

```json
{
  "headline": "The class averaged 70%.",
  "bands": [{"label": "Below 40%", "students": 0}, {"label": "40-54%", "students": 1}],
  "questions": [{"number": "1", "max_marks": 5, "average": 2.5, "percent": 50,
                 "weakest_parts": [{"criterion": "Definition", "percent": 40}]}],
  "common_mistakes": [{"mistake": "Units left out", "question": "2", "students": 6,
                       "reteach_tip": "Model one full worked answer on the board."}],
  "strengths": ["Key terms used correctly"],
  "next_lesson": ["Re-teach Q2 with a worked example"]
}
```

For scans, `request.page_count` is the number of pages and
`GET /api/jobs/{job_id}/pages/{n}` (1-based, staff of the same institution) returns a page as JPEG.
Stored file locations are never returned. Artifacts: a CSV marks sheet and a Word file with the
class report and one page per student.

## Live Quizzes

```http
POST /api/quizzes                       {"source": "topic", "topic": "Kinematics", "count": 10, "types": ["choice", "true_false", "number"]}
POST /api/quizzes/from-material         multipart: file (photo, PDF, Word, text) or document_id, count, level, language, types, title, class_id
GET  /api/quizzes
GET/PATCH/DELETE /api/quizzes/{quiz_id}
POST /api/quizzes/{quiz_id}/open|close|restart
GET  /api/quizzes/{quiz_id}/qr.png
GET  /api/quizzes/{quiz_id}/results.csv
```

`source` is `topic`, `lesson` (with `job_id`) or `manual` (with `questions`). Question types:

| `type` | Fields |
| --- | --- |
| `choice` | `options` (2-6), `answer` (0-based) |
| `true_false` | `options` (the two words), `answer` |
| `number` | `value`, `tolerance` (±), `unit`; `options` is empty |

Text may contain maths between `$` signs; phones and the projector get it as MathML in the
`*_html` fields. `from-material` accepts JPG, PNG, WEBP, PDF, DOCX, TXT and MD up to 20 MB (415
for other types; 422 when there is too little readable text).

### Class game

```http
POST /api/quizzes/{quiz_id}/live/start        {"seconds": 20}
GET  /api/quizzes/{quiz_id}/live              projector view (poll about once a second)
POST /api/quizzes/{quiz_id}/live/next         lobby -> question -> reveal -> ... -> podium
POST /api/quizzes/{quiz_id}/live/reveal       stop answers, show the right answer
POST /api/quizzes/{quiz_id}/live/end          straight to the podium
```

The projector view has `phase` (`lobby`, `question`, `reveal`, `podium`), `index`, `total`,
`seconds_left`, `players`, `names`, `answered`, `question`, and in reveal `reveal` (`answer`,
`counts`, `right`, `wrong`, `correct_html`, `explanation_html`) plus `leaderboard`. A quiz played as
a game cannot be reopened self-paced until its answers are cleared (`restart`; 409 otherwise).

### Phones

```http
GET  /api/play/{code}
POST /api/play/{code}/join          {"name": "Asha", "roll_number": ""}  -> {"participant", "mode"}
GET  /api/play/{code}/questions?participant=...      self-paced
POST /api/play/{code}/submit        self-paced: {"participant", "name", "answers": {"q1": 0, "q3": "42"}, "seconds_taken"}
GET  /api/play/{code}/live?participant=...           game
POST /api/play/{code}/answer        game: {"participant", "question_id", "answer"}
```

In a game a player answers the current question once; the first answer stands. Points are 1000
for an instant right answer, falling to 500 at the buzzer, and 0 for a wrong one. Answers after
the time plus a 2-second grace, or for a question that is not current, get 409. The correct answer
never reaches a phone before the reveal.

## 3D Models

```http
GET  /api/models/capabilities       {"formats": [".glb", ".obj", ".stl"], "max_mb": 100, "photo_to_3d": false}
GET  /api/models
POST /api/models                    multipart: file (.glb, .stl, .obj)
GET  /api/models/{model_id}/file
DELETE /api/models/{model_id}
POST /api/models/{model_id}/ask     {"image": "data:image/jpeg;base64,...", "part_hint": "Mandible", "question": "", "language": "English"}
POST /api/models/from-photo         multipart: photo, title  (needs STABILITY_API_KEY, else 503)
```

Files are checked by their content, not only the extension (415 otherwise; `.gltf` is refused with a
note to export `.glb`). Each person sees only their own models (404 for others). `ask` returns
`part_name`, `explanation`, `facts` and `confidence`.

## Account, Privacy and Operations

```http
GET  /api/account                   email, role, name, usage this month, consent status, is_admin, privacy contact
POST /api/account/name              {"name": "Sameer Sharma"} -> {"name", "needs_name": false}
POST /api/account/profile           sign-up details: {"name", "department", "mobile", "experience"} (teachers and
                                    researchers; also "experience_details", their experience in words) or
                                    {"name", "course", "batch", "specialisation", "cgpa", "mobile"}
                                    (students; specialisation or CGPA) -> {"name", "profile", "needs_profile"}
POST /api/account/consent           {"privacy_notice": true, "is_adult": false, "guardian_name": "...", "guardian_email": "...", "guardian_agrees": true}
GET  /api/account/export            ZIP of the person's data (up to MAX_EXPORT_MB)
POST /api/account/delete            {"confirm": "DELETE"} -> 204, signs out
GET  /api/admin/overview            admin sign-in only (portal "admin", ADMIN_EMAILS); 403 otherwise
GET  /api/admin/users               every account: details, kind, sign-ins, work by tool, running/failed, status
GET  /api/admin/users/{id}          one account: details, this month's use, Deep Search today, latest work
POST /api/admin/users/{id}/active   {"active": false} switches an account off (not admin accounts)
POST /api/admin/users/{id}/access   {"decision": "approve" | "reject" | "pending"} -> {"access", "email": "sent" |
                                    "not_set_up" | "none"} (approved and rejected users are emailed)
GET  /api/admin/access              {"counts": {"pending", "approved", "rejected"}, "approval_required"}
POST /api/auth/portal               {"portal": "teacher" | "researcher"}; admins also "student"; 403 for
                                    "teacher" when teaching_allowed is false (pre-approved, not approved)
GET  /privacy                       privacy notice
GET  /health/ready                  database check
GET  /metrics                       Prometheus text; needs "Authorization: Bearer <METRICS_TOKEN>" (404 otherwise)
```

`/api/auth/request-otp` and `/api/auth/verify` take `"portal": "admin"` for the admin sign-in (403 for emails not on `ADMIN_EMAILS`). `/api/auth/verify`, `/api/auth/me` and `/api/auth/portal` also return `admin`, `access` ("approved", "pending" or "rejected"; pending accounts may only call
`/api/auth/me`, `/api/account` and `/api/account/profile` until approved), `needs_profile`,
`missing_details`, `name` and `needs_name`
(true until a name is saved). Names may be in any script; digits, links and symbols are refused
(422), and a leading Prof., Dr., Mr. or Ms. is removed because greetings add the title. Every
`/api/...` response that sets no caching of its own is sent with `Cache-Control: no-store`.

Learners who say they are under 18 must give a guardian name, a valid email and agreement (422
otherwise). Usage is counted per institution and shown for information only; nothing is limited or
charged.

## Jobs

```http
GET /api/jobs
```

Returns up to 50 recent tenant-scoped jobs (lessons and paper reviews) with `agent_type`, status,
model, title (the lesson topic, or the manuscript title once reviewed), course or target venue,
and start time. `GET /api/jobs/{job_id}` also returns `agent_type`.

### Job Detail / Polling

```http
GET /api/jobs/{job_id}
```

Queued or running job:

```json
{
  "job_id": "uuid",
  "status": "running",
  "result": null,
  "error": null,
  "artifacts": []
}
```

Completed job:

```json
{
  "job_id": "uuid",
  "status": "completed",
  "request": {"topic": "Time value of money", "duration_minutes": 60, "generate_video": false},
  "started_at": "2026-10-31T02:30:00Z",
  "completed_at": "2026-10-31T02:33:10Z",
  "result": {"title": "Time value of money"},
  "error": null,
  "warning": null,
  "artifacts": [
    {"id": "uuid", "filename": "time-value-of-money.json", "type": "json", "size_bytes": 18234},
    {"id": "uuid", "filename": "time-value-of-money.docx", "type": "docx", "size_bytes": 40211},
    {"id": "uuid", "filename": "time-value-of-money.pdf", "type": "pdf", "size_bytes": 51877},
    {"id": "uuid", "filename": "time-value-of-money.pptx", "type": "pptx", "size_bytes": 102400}
  ]
}
```

`request` is the original lesson request (the UI uses it to show whether a video was asked for).
Status moves through `running` → `content_ready` → (`documents_ready` when a video was requested)
→ `completed`, or ends in `failed` / `artifact_failed`. DOCX and PDF are the teacher's guide; PPTX
and MP4 are for students.

Failed job:

```json
{
  "job_id": "uuid",
  "status": "failed",
  "result": null,
  "error": "bounded failure message",
  "artifacts": []
}
```

## Artifact Download

```http
GET /api/artifacts/{artifact_id}
```

The artifact must belong to the signed-in tenant. Cross-tenant access returns 404.

## Error Behavior

| Status | Meaning |
| --- | --- |
| 401 | Sign-in required, invalid OTP, or expired session. |
| 403 | Signed in, but this account kind cannot use the endpoint (for example a student opening a teacher tool, or a non-admin opening Admin). |
| 404 | Tenant-scoped artifact not found, or a record that belongs to someone else. |
| 409 | The state does not allow it (quiz closed, game question finished, game already played). |
| 429 | Too many follow-up questions on one maths solution. |
| 413 | Upload exceeds configured size. |
| 415 | Unsupported document format. |
| 422 | Request validation error. |
| 502 | Unexpected API-level failure before a job is queued. |
| 503 | Production OTP email service is not configured. |

OpenAI/model generation and artifact errors are normally stored on the async job as `status:
failed` with a bounded `error` field instead of holding the original HTTP request open.
