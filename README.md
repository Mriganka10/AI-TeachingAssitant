# Kairoz Scholar Studio by Kairoz Corporation

Your AI workspace for learning, teaching and research.

(Formerly "Professor AI Workspace".)

A deployable, multi-tenant workspace for professors with two assistants.

**AI Teaching Assistant.** From one topic and the professor's own course materials it prepares a
complete lesson:

- **Teacher's guide** (DOCX and PDF): session plan with timings, teaching notes, answer keys,
  model answers, Bloom's mapping, assignments with rubrics, and a "Before You Teach" checklist.
- **Student slides** (PPTX): native, editable PowerPoint with a diagram for every section,
  drawn icons, worked examples, knowledge checks with answer slides, transitions and animations.
- **Optional narrated video** (MP4): by default a hand-drawn "sketch" lesson on grid paper with one
  narrator, one colour per subject, pictures drawn by Gemini and text written by the app; optional
  Manim animations for maths and science scenes, and optional short Gemini Omni Flash motion clips.

**Research Paper Assistant.** From one uploaded manuscript (PDF or Word) it prepares:

- **Review report** (DOCX and PDF): a peer-review style report with a recommendation, a scored
  assessment on six to eight criteria, strengths, major and minor issues pinned to exact sections
  and paragraphs, a check of the central claims against the evidence, methodology, statistics and
  reproducibility checks, a reporting-guideline checklist (CONSORT, PRISMA, STROBE and others),
  research gaps, literature positioning against the professor's own research library (and,
  optionally, recent web sources), title and abstract advice, venue fit, a prioritised revision
  plan and questions for the authors. An evidence check looks up the paper's key claims in open
  scholarly databases (OpenAlex, Crossref, Semantic Scholar, arXiv, Europe PMC, CourtListener) and
  only accepts quotes found word for word. Reviews can use Claude (`ANTHROPIC_API_KEY`) with
  OpenAI as the fallback.
- **Revised paper** (DOCX and PDF, plus a Word copy with tracked changes): a journal-style
  revision planned from the review. Sections are rewritten in a scholarly register or expanded,
  missing sections (related work, limitations, open challenges) are added, comparison tables are
  built, and recent literature is cited, but only references confirmed in Crossref or arXiv, in the
  paper's own citation style. Every original citation and number is kept exactly and no result is
  invented. Where a fix needs the author's own data, a highlighted `[Author: ...]` note marks the
  place.

Content is written in plain, natural language, and exported files carry no tool or AI markers in
their text or metadata.

**Also in the workspace:** classroom tools (classes, live QR quizzes and class games, AI grading
of single questions or whole question papers, maths from a photo), 3D models with point-and-ask
explanations, and account pages for privacy (data download, account deletion, consent).

## Documentation

- [Project brief](docs/PROJECT_BRIEF.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Code walkthrough](docs/CODE_WALKTHROUGH.md)
- [Agent workflows](docs/AGENTS.md)
- [Models and techniques](docs/MODELS_AND_AGENTS.md)
- [RAG design](docs/RAG_DESIGN.md)
- [API reference](docs/API.md)
- [Local setup](docs/SETUP.md)
- [Data model and audit](docs/DATA_MODEL_AND_AUDIT.md)
- [Security and compliance](docs/SECURITY_AND_COMPLIANCE.md)
- [AWS deployment](docs/AWS_DEPLOYMENT.md)
- [AWS deployment walkthrough](docs/AWS_DEPLOYMENT_WALKTHROUGH.md)
- [Operations runbook](docs/OPERATIONS_RUNBOOK.md)
- [Testing and QA](docs/TESTING_AND_QA.md)
- [Roadmap](docs/ROADMAP.md)
- [Owner handoff guide](docs/OWNER_HANDOFF_GUIDE.md)

## Architecture

```text
Browser
  │ email + OTP / HTTPS
  ▼
CloudFront -> shared ALB -> isolated ECS web service
  ├── SQS -> isolated ECS worker service
  ├── shared RDS instance / dedicated logical database and role
  ├── S3: tenant-isolated uploads, RAG sources, generated artifacts
  └── OpenAI Responses API: configured model + optional web search
```

The local profile uses SQLite and local disk. Production switches to PostgreSQL and S3 using
environment variables; no code change is required.

## Local setup

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
# Set OPENAI_API_KEY in .env. For reuse, copy the value from your existing local
# Multi-Rag-AI environment; do not commit it.
uvicorn app.main:app --reload --reload-dir app
```

Open `http://127.0.0.1:8000`. In local mode, the OTP is returned by the request endpoint and shown
in the UI. Use `LLM_SERVICE_MODE=mock` to test without calling OpenAI.

## Sign-ins and the student picture explainer

The sign-in page has three choices: **Student**, **Teacher** and **Researcher**.

- Teacher and Researcher use the same staff account, so one email can use both the lesson and the
  paper-review tools. Teacher opens on Home; Researcher opens on Review a paper.
- **Every account has a private workspace.** No other account sees its lessons, files, reviews,
  quizzes, classes, grading or models, even with the same email domain (set
  `STAFF_WORKSPACE=institution` to let staff of one domain share a workspace instead). Content
  made before this change moves into its owner's workspace the first time they use the app.
  Signing in reloads the page, and signing out clears what the browser kept for that account.
- After the first sign-in, everyone is asked once for their name. Teachers and researchers are
  greeted "Good morning, Professor <name>", students "Good morning, <name>"; the name is also used
  on classes and live quizzes and can be changed under Account and privacy.
- **Two ways to ask, for teachers and students.** *Full package* (New lesson / Learn a topic) makes
  the guide, slides and optional video. *Quick answer* (Quick answers in the sidebar) gives a
  clear, direct written answer in a few seconds, with follow-up questions in the same
  conversation, formulas, tables and, with web sources on, the pages it used. Answers are written
  like an expert teacher's reply, without chatbot phrasing. Any answer can be turned into a full
  package with one click. Conversations are private to the account and can be deleted.
- Student accounts are separate. A student can sign in with any email (Gmail included) and gets a
  private workspace too. The student sidebar is: Home, My classes, **Research** (Deep Search and
  Quick Search), Knowledge base, Explain a picture and My videos (listed but switched off for
  now: `STUDENT_PICTURE_TOOLS_ENABLED=true` turns them on), Solve maths, 3D models, and Account
  and privacy. This is the same for a student who joined through a class QR code and one who
  signed in on the portal. (The older study packs are switched off: `STUDENT_LESSONS_ENABLED`.)
- The researcher sidebar is: Home, Paper reviews, Research files, **Research** (Deep Search and
  Quick Search), and Account and privacy. Researchers have no 3D models.
- **Quick Search** (students and researchers; teachers call it Quick answers) uses the OpenAI key
  with web search and gives a direct answer with follow-ups. It also draws on the person's own
  files (a student's knowledge base, a researcher's research files) when they help.
- **Deep Search** takes only the problem statement (plus organisation, sector and level) and
  goes straight to the report with its Word and PDF files (`DEEP_RESEARCH_DIRECT`): the planner sets
  the outcomes itself, nothing is asked, no brief is confirmed and there is no word limit. The
  user's own files from the knowledge base can be added. Each user may spend
  `DEEP_RESEARCH_DAILY_TOKENS_PER_USER` (1,000,000) Deep Search tokens a day, India time; the form
  shows today's use, new work is refused once it is used, and a run stops at its next step.
- **Quick Search** answers on OpenAI; before an answer is shown, a check lists what a complete
  answer must contain, verifies the facts with web search, and when coverage is under 90% (or a
  fact is wrong) one revision fixes it (`QUICK_ANSWER_VERIFY`). `scripts/eval_quick_search.py`
  scores answers to the Queries.xlsx problems against their expected outcomes.
- Deep Search runs research framework v1
  (`app/agents/research_framework`, `DEEP_RESEARCH_ENGINE=framework`). Eight agents share the
  work: Claude Haiku 5.5 picks facts from web pages; Claude Sonnet 5.6 plans, analyses, makes the
  tools, writes, edits and revises; Claude Opus 5.6 does the final quality review. Search is
  DeepSeek Search (`DEEPSEEK_API_KEY`), with Brave or Tavily as backups, and Claude's own web search
  on the Anthropic key when none of those keys is set; pages are read from the
  search reply or downloaded (HTML and PDF), and each page is cut to its best passages before
  Haiku sees it. Evidence quotes are copied by code from the page, never written by a model.
  A complete run is kept under `DEEP_RESEARCH_TOKEN_BUDGET` (100,000): when a fix round would go
  past it, the report goes to an admin instead. The page shows how fully each expected outcome is
  covered; admins also see tokens and cost per agent. `scripts/pilot_research_framework.py` runs
  six Queries.xlsx problems end to end and prints these figures (`--simulate` for an offline run,
  `--only mahindra --repeat 3` for an average cost per report). Projects started earlier keep the
  earlier engine, described next.
- The earlier Deep Search engine (`DEEP_RESEARCH_ENGINE=legacy`) runs the Kairoz business research framework on
  Claude (`ANTHROPIC_API_KEY`) with Claude's web search when that key is set, otherwise on the
  OpenAI key (OpenAI web search), otherwise on the Gemini key (Grounding with Google Search); a
  step one service cannot do (no credit, rate limit, unreachable) moves to the next. On OpenAI
  the cited pages are still checked against the search results, but the quoted passages cannot
  be matched to the page text, so the reviewer is told to confirm them. The page and the AI use
  statement name the service that was used. On Claude, research runs as short searches (one per
  part of the brief, `DEEP_RESEARCH_RESEARCH_PIECES`) instead of one long conversation, because
  search results are billed again at every later step of the same conversation; a last call
  writes the evidence from the cited notes, copying addresses from the list of pages found.
  Searching, editing, checks and suggestions use the cheaper `DEEP_RESEARCH_LIGHT_MODEL`; the plan,
  analysis and report use `DEEP_RESEARCH_MODEL` or `ANTHROPIC_MODEL`. Each finished step is saved,
  so "Try again" continues from the step that failed instead of searching again, and a run stops
  at `DEEP_RESEARCH_MAX_TOKENS_PER_RUN`. Paper reviews work the same way: Claude checks the
  claims when its key is set, otherwise OpenAI does. The planner checks the problem against
  the expected outcome and asks up to five questions (the AI-permission question cannot be
  skipped; "no" stops the work); the student confirms a one-page brief; then a researcher, analyst,
  toolmaker (field, company-data and build projects), writer and editor produce a twelve-part
  report. Eighteen quality checks follow: A1, A3, A4, A7, A8 and A14 to A17 are done by code (every
  figure must match its source's quoted text, every cited page must be one the search really
  returned, sums are recalculated) and a separate reviewer answers the rest with proof. A report
  that still fails after the automatic fixes (`DEEP_RESEARCH_FIX_LOOPS`, one by default) is held until an admin releases it (Admin page). The student
  then sees the report beside five Set B questions, three to five suggestions and a box for change
  requests in plain words (or a comment on selected text); each change shows before and after and
  is kept as a new version or undone. Finalise runs every check again and exports Word and PDF
  with APA 7 references made by code, in the standard or thesis layout. Similarity (A18) needs the
  institute's own checker. Settings: `DEEP_RESEARCH_*` in `.env.example`.
- Deep Search adapts to who asks. Students get the framework as written (mentor, institute's AI
  rules, standard layout). Researchers get a researcher version: the questions ask about the
  target journal or funder and its AI rules, the brief defaults to the thesis (academic) layout,
  the academician voice and 6,000 words, the literature review looks for ten to fifteen studies,
  and the Set B questions ask about reviewers instead of a mentor.
- The 20 MBA projects in `app/agents/deep_research/examples.json` (from Queries.xlsx) are the
  planner's worked examples and its test set: `python scripts/eval_deep_research.py` plans each one
  with itself left out of the examples and reports how many it typed as the framework does.
- Teachers can use the picture explainer (Explain a picture, Picture videos).
- An email keeps its kind once it has signed in: a student email cannot open the teacher tools and
  the reverse. Use a different email for the other kind of account.

The picture explainer (`POST /api/agents/image-explainer`), for students and teachers: upload one picture (PNG, JPG
or WEBP), or choose **Find a picture for me** and type a topic, and ask a question. Find a picture
searches Wikimedia Commons (photos and SVG diagrams) and Openverse (Flickr, museums, libraries and
other collections) for openly licensed pictures (public domain, CC0, CC BY, CC BY-SA), and, when
`BRAVE_SEARCH_API_KEY` is set, the whole web through Brave Image Search (licence unknown; the credit
names the website). Each candidate is checked to really show the topic, and up to four are offered
to pick from; the picture's credit is shown on every frame of the video and under the labelled
picture. OpenAI's vision model finds the parts worth explaining and writes the
narration; the video then tours the picture in a 3D-style camera: it orbits the picture, flies to
each part, tilts the view in perspective, dims everything else and names the part. A side panel
shows short facts and a mini-map. Narration uses the same voice settings as the lesson videos.

- **3D camera tour with labels** works with only `OPENAI_API_KEY` (plus ElevenLabs if that is your
  narration provider).
- **AI motion video** adds short AI motion shots from Gemini Omni Flash. These need billing on the
  Gemini API key. Without it the video is still made as a camera tour and the student sees a note.
- With `GEMINI_API_KEY` set (billing not needed), Gemini's free Flash model tightens the part
  outlines. Free-tier requests may be used by Google to improve its products; set
  `STUDENT_VIDEO_LOCATOR=openai` to turn this off.

## Languages

Lessons and picture videos can be made in any language. Type it in the Language box on either
form (English, Hindi, Bengali, Tamil, Telugu, Marathi, Urdu, Japanese ... any language name).

- The lesson package, teacher's guide (Word and PDF), slides and video are written in that
  language; technical terms usually said in English are given in brackets the first time.
- Fixed headings such as "Learning Objectives" are translated once per language with OpenAI and
  cached in `DATA_DIR/labels`.
- Narration: OpenAI speech is told which language to speak. With ElevenLabs, the 29 languages of
  Multilingual v2 use `ELEVENLABS_MODEL_ID`; others (Bengali, Telugu, Marathi, Gujarati...) use
  `ELEVENLABS_LANGUAGE_MODEL_ID` (default `eleven_v3`).
- Fonts: Windows already has Nirmala UI (all Indian scripts), Segoe UI, Leelawadee UI, Microsoft
  YaHei, Yu Gothic and Malgun Gothic. On Linux install `fonts-noto-core` (and `fonts-noto-cjk` for
  Chinese, Japanese, Korean). Script fonts without English letters are merged once with Noto Sans
  and cached in `DATA_DIR/fonts`. Extra fonts can go in `FONT_DIR`.
- Indian scripts need shaping (joined letters). `uharfbuzz` and `freetype-py` do this for video
  frames and PDFs on every operating system; they are installed with the project.

## Classroom tools

**Classes and share links.** A teacher creates a class (Classes page) and gets a share link, a QR
code and a 6-letter join code. Students sign in as a student with any email, open the link (or
type the code) and join. Inside the class the teacher shares lessons, picture videos and live
quizzes, and sets assignments. Students only ever get a lesson's slides and video, never the
teacher's guide. Joining can be paused, the link replaced, and students removed.

**Live QR quiz.** On Live quizzes, the AI writes questions on a topic in any language, from a
photo of a textbook page or a PDF, Word or uploaded file (it asks only about what is in it), or
they are taken from a lesson's quiz, or typed in. Question types: multiple choice, true or false,
and number answers (with an allowed error and a unit). Maths written between `$` signs, such as
`$x^2 + 3x = 10$`, shows as a formula on phones and the projector. Students answer on their
phones at `/q/<code>` with only their name - no sign-in. A quiz runs in one of two modes:

- *Class game* (projector): the teacher's screen shows the QR code and the names as students
  join, then one question at a time with a countdown and coloured, shaped answer tiles. Faster
  right answers score more (1000 down to 500 points). After each question it shows the right
  answer, how many picked each option and a top-5 leaderboard, and it ends with a podium. The
  answer is shown by itself when time runs out or everyone has answered; Space or Enter moves on.
  Times are measured on the server.
- *Self-paced*: students answer every question at their own pace; options are shuffled per phone
  and the right answers with explanations appear after submitting.

Either way the teacher sees the percentage right per question, the most common wrong answer (or
wrong numbers), and a ranking (names can be hidden), with a CSV of results.

**AI grading.** Mark one question or a whole question paper (Q1 5 marks, Q2 10 marks ..., each
with an optional model answer and marking scheme). A student's script is read as a whole:
answers can be in any order and run over several pages. Ways in:
- *Grade answers* page: upload answer sheets (photos, scanned PDFs, Word or text), one file per
  student or "Name page 1.jpg", "Name page 2.jpg" for several pages - or **one scanned PDF of the
  whole class** (up to 400 pages), split into students by the name or roll number on each
  script's first page, or by a fixed number of pages per student. The teacher can open any
  student's pages next to their marks.
- *Assignments* in a class (one question or a question paper): students submit typed answers or
  photos; the teacher clicks "Mark all with AI".
One marking scheme per question is fixed for the batch (the teacher's, or one drafted by AI), so
every student is marked the same way. Each answer gets marks per question and per criterion,
which page each answer is on, feedback, strengths and points to improve; handwriting is read and
shown so the teacher can check it; unclear answers are flagged. A **class report** shows the
spread of marks, each question's average and weakest part, the common mistakes (with about how
many students made each and how to re-teach it) and steps for the next lesson. The teacher can
change any mark (kept even if AI marks again) and chooses when to release marks; students then
see each question's marks and comment next to their own pages. Output: a CSV marks sheet and a
Word file with the class report and one feedback page per student.

**Maths from a photo.** *Solve maths* (students and teachers): a photo of handwritten or printed
maths becomes clean equations (shown as MathML, copyable as LaTeX), a step-by-step solution in the
chosen language, the final answer, a check of the student's own working, and two practice problems.
Students can ask "I don't get this step" under any step, or any other question about the
solution, and type their answers to the practice problems to get right or wrong with a hint.
Plain number answers are checked without calling the AI.

**3D models.** Teachers, researchers and students can upload a `.glb`, `.stl` or `.obj` model (up
to `MODEL3D_MAX_MB`, 100 MB by default) and look at it in the browser: turn, zoom, part names on
hover, show one part alone, wireframe, and an "Open up" slider that pulls the parts apart.
Tap or click any part to see what it is, what it does, where it sits and a few facts, in the chosen
language; zoom into a part (scroll or pinch) and its details appear when the zoom stops; double-tap
flies the camera to a part. Each part is explained once per session, so tapping it again is free. With
`STABILITY_API_KEY` set, a model can also be made from a photo (Stability AI Stable Fast 3D). Each
person sees only their own models.

## Account and privacy

The *Account and privacy* page shows this month's use at the institution (for information; nothing
is limited or charged), a **Download my data** ZIP, and **Delete my account**, which erases the
person's uploads, generated files, answers and consents and replaces their email with a code in the
audit log. Everyone accepts the privacy notice (`/privacy`, filled from `COMPANY_NAME` and
`PRIVACY_CONTACT_EMAIL`) once; learners under 18 also give a parent or guardian's name, email and
agreement. The notice is a template: have it reviewed by a lawyer before launch. Guardian consent
is recorded as the student's declaration, not verified with the parent.

Operations: `/health/ready` checks the database, `/metrics` serves Prometheus metrics behind
`METRICS_TOKEN`, and `SENTRY_DSN` turns on error reporting.

Sign-up details are asked once after sign-in (`app/core/profile.py`): teachers and researchers give
their name, department, mobile number, years of experience and their experience in their own words;
students their name, course, batch, specialisation or CGPA, and mobile number. The email is the
sign-in email.

Every new user waits for a Kairoz admin (`app/core/access.py`): after the sign-in code they give
their details and see a "waiting for approval" page; the tools stay closed until an admin approves
them. On the Admin page, users are listed as Pending, Approved and Rejected with their details; an
admin approves, rejects (no sign-in, and signed out at once) or puts an account back to pending.
Approved and rejected users get an email (through the same SES or SMTP service as the sign-in
codes, with a sign-in link from `PUBLIC_APP_URL`); without an email service it is printed to the
server log, and the admin is told to let the person know.
Accounts that existed before are approved, and the Kairoz team (`ADMIN_EMAILS`) is always approved.
`SIGNIN_APPROVAL_REQUIRED=false` approves new users at once, for local testing only.
Emails in `PREAPPROVED_EMAILS` skip the wait in the Student and Research workspaces only: they
sign in and use the tools at once, without admin rights; the Teaching workspace still needs an
admin's approval, and an admin who rejects them shuts them out.

The Kairoz team signs in at `/admin-login`, which only accepts emails in `ADMIN_EMAILS` (set in
`.env`; restart after a change). An admin session has every tool (Teaching, Research and Student
workspaces; the Student one runs as a student account in the admin's own workspace) and the *Admin* page: every account with its details, sign-ins, work and its status (Users), an
account can be switched off and on again, and the service overview (jobs, failures, use, reports
waiting). Being on the list is not enough on its own: the rights come with the admin sign-in.

Results always arrive: a Deep Search that has started always finishes (the daily allowance is
checked before it starts), an unclear problem statement is researched on its most reasonable
reading, a search that finds nothing is followed by broader searches, a review or editing step that
cannot run is skipped with its points listed on the report, and a busy service is tried again once.
Quick Search answers with Claude when OpenAI is not set up or fails.

Phones must be able to reach the app for quizzes and class links: set `PUBLIC_APP_URL` (see
`.env.example`).

## API summary

- `POST /api/auth/request-otp`, `POST /api/auth/verify` (body includes `portal`: student, teacher or
  researcher), `POST /api/auth/logout`
- `POST /api/documents`, `GET /api/documents` (teacher and researcher accounts)
- `POST /api/agents/teaching` — enqueue a lesson job
- `POST /api/agents/research` — enqueue a manuscript review (upload the paper first)
- `POST /api/agents/image-explainer` — student picture video (multipart: `image` or `picture_id`,
  `prompt`, `mode` camera or motion, `length` short, standard or detailed); `GET /api/images/{id}`
  returns the picture; `POST /api/pictures/search` (`{"topic"}`) finds openly licensed pictures and
  `GET /api/pictures/{id}` shows one
- `POST /api/agents/equation` — maths photo (multipart: `image`, `prompt`, `language`);
  `POST /api/maths/{job_id}/ask` (follow-up question, optional `step`),
  `POST /api/maths/{job_id}/practice/{index}` (check a practice answer)
- `POST /api/agents/grading` — mark uploaded answer sheets (multipart: `question`, `model_answer`,
  `rubric`, `max_marks`, `language`, `files`; or `paper` as JSON for a question paper; `scan=true`
  and `pages_per_student` for one scanned PDF of the class); `GET /api/jobs/{job_id}/pages/{n}`
  returns a scanned page
- Classes: `POST/GET /api/classes`, `GET/PATCH /api/classes/{id}`, `POST /api/classes/{id}/new-link`,
  `GET /api/classes/{id}/qr.png`, `POST /api/classes/join`, `POST /api/classes/{id}/shares`,
  `POST /api/classes/{id}/assignments`
- Quizzes: `POST/GET /api/quizzes`, `POST /api/quizzes/from-material` (photo or file),
  `GET/PATCH/DELETE /api/quizzes/{id}`, `POST /api/quizzes/{id}/open|close|restart`,
  `GET /api/quizzes/{id}/qr.png`, `GET /api/quizzes/{id}/results.csv`; class game:
  `POST /api/quizzes/{id}/live/start`, `GET /api/quizzes/{id}/live`,
  `POST /api/quizzes/{id}/live/next|reveal|end`; phones: `GET /api/play/{code}`,
  `POST /api/play/{code}/join`, `POST /api/play/{code}/submit`, game: `GET /api/play/{code}/live`,
  `POST /api/play/{code}/answer`
- Assignments: `GET/PATCH /api/assignments/{id}`, `POST /api/assignments/{id}/submit` (students),
  `POST /api/assignments/{id}/grade`, `PUT /api/submissions/{id}/grade`
- 3D models: `GET /api/models/capabilities`, `GET/POST /api/models`, `GET /api/models/{id}/file`,
  `DELETE /api/models/{id}`, `POST /api/models/{id}/ask`, `POST /api/models/from-photo`
- Account: `GET /api/account`, `POST /api/account/consent`, `GET /api/account/export`,
  `POST /api/account/delete`; `GET /api/admin/overview` (admins)
- `GET /api/jobs`, `GET /api/jobs/{job_id}`, `GET /api/artifacts/{id}` (`?inline=true` to play a
  video in the page)
- `GET /health`, `GET /health/ready`, `GET /metrics` (with `METRICS_TOKEN`), `GET /privacy`

Interactive API documentation is available at `/docs`.

## Audit and security controls

- OTPs and session tokens are stored as salted SHA-256 hashes, never plaintext.
- OTPs expire, are single-use, and stop verifying after five failed attempts.
- Cookies are HTTP-only, SameSite=Lax, and Secure in production.
- Every login, upload, successful agent run, and failed agent run creates an `audit_events` row.
- Agent requests are queued immediately, then completed asynchronously and tracked through
  `agent_jobs`.
- Every query is tenant-scoped; S3 keys use `tenants/{tenant_id}/...`.
- Uploads enforce extension and size allow-lists. S3 server-side encryption is enabled, with
  optional KMS.
- Jobs retain request/result/model/error metadata for operational traceability.
- `AGENT_EXECUTION_BACKEND=sqs` moves long agent runs to a durable worker queue. Run the same
  image with `SERVICE_MODE=worker`; the default `background` mode preserves local development.
- Secrets belong in AWS Secrets Manager/SSM and ECS task configuration, not Git.

## AWS production deployment

1. Create an S3 bucket with public access blocked, versioning, lifecycle rules, and encryption.
2. Create PostgreSQL in RDS (recommended for production). Set `DATABASE_URL` to the psycopg URL.
3. Give the application task roles least-privilege access to the configured S3 prefix, SQS queue,
   secrets, and KMS key.
4. Run the image as separate ECS web and worker services behind the shared ALB:

```text
ENVIRONMENT=production
SECRET_KEY=<strong-random-secret>
DATABASE_URL=postgresql+psycopg://...
OPENAI_API_KEY=<secret>
OPENAI_MODEL=gpt-5.5
STORAGE_PROVIDER=s3
S3_BUCKET=<bucket>
AWS_REGION=ap-south-1
AUTH_ENABLED=true
OTP_DEV_MODE=false
COOKIE_SECURE=true
AGENT_EXECUTION_BACKEND=sqs
AGENT_QUEUE_URL=<sqs-queue-url>
SMTP_HOST=<smtp-host>
SMTP_USERNAME=<smtp-user>
SMTP_PASSWORD=<smtp-secret>
SMTP_FROM=<verified-sender>
```

5. Keep TLS and the public domain on CloudFront; route to the application's ALB target group by
   the private origin header.
6. Deploy a new immutable image, update task definitions, wait for service stability, and run the
   smoke checks in the deployment walkthrough.

For a quick prototype without RDS, SQLite runs on one EC2 instance, but it is not safe for
autoscaling or instance replacement.

## Validation

```bash
ruff check .
pytest
```

Database changes ship as alembic migrations in `migrations/versions` (latest: `20261215_0005`);
`alembic upgrade head` runs before the web service starts (see `Procfile` and `Dockerfile`). A local
SQLite database made by the app also gets any new columns added when the server starts.

## Current production behavior and boundaries

- Production agent execution uses SQS and a separate worker service: API calls enqueue work
  quickly, the UI polls job status, and completed teaching jobs expose JSON, DOCX, PDF, PPTX, and
  an optional content-grounded multimedia MP4. A separate structured storyboard expands the validated
  material into a mini-lecture with explanations, examples, misconceptions, and a recap. The
  default duration range is 4–15 minutes, and professors can override it per request.
- Local development keeps the `background` backend so developers do not need AWS services.
- Retrieval currently chunks up to 250 tenant documents, ranks excerpts with TF-IDF (with a lexical
  fallback), limits per-document dominance, and sends bounded source-labelled context.
  For large corpora, add OpenAI vector stores, pgvector, or Qdrant while retaining S3 as the
  source-of-record.
- Production OTP and first-time email verification use Amazon SES/SMTP configuration; development
  mode can display local OTPs.
- Scanned PDFs are supported when OCR is configured locally or through Amazon Textract; text PDFs
  continue to use native extraction.
- Model-created citations must still be reviewed by a professor before publication.
