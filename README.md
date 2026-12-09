# Professor AI Workspace

A deployable, multi-tenant workspace for professors with two assistants.

**AI Teaching Assistant.** From one topic and the professor's own course materials it prepares a
complete lesson:

- **Teacher's guide** (DOCX and PDF): session plan with timings, teaching notes, answer keys,
  model answers, Bloom's mapping, assignments with rubrics, and a "Before You Teach" checklist.
- **Student slides** (PPTX): native, editable PowerPoint with a diagram for every section,
  drawn icons, worked examples, knowledge checks with answer slides, transitions and animations.
- **Optional narrated video** (MP4): diagrams build up step by step while the lesson is explained,
  with captions, optional illustrations (Gemini), optional Manim animations for maths and
  science scenes, and optional short Veo motion clips for picture scenes.

**Research Paper Assistant.** From one uploaded manuscript (PDF or Word) it prepares:

- **Review report** (DOCX and PDF): a peer-review style report with a recommendation, a scored
  assessment on six to eight criteria, strengths, major and minor issues pinned to exact sections
  and paragraphs, a check of the central claims against the evidence, methodology, statistics and
  reproducibility checks, a reporting-guideline checklist (CONSORT, PRISMA, STROBE and others),
  research gaps, literature positioning against the professor's own research library (and,
  optionally, recent web sources), title and abstract advice, venue fit, a prioritised revision
  plan and questions for the authors.
- **Revised paper** (DOCX and PDF, plus a Word copy with tracked changes): a journal-style
  revision planned from the review. Sections are rewritten in a scholarly register or expanded,
  missing sections (related work, limitations, open challenges) are added, comparison tables are
  built, and recent literature is cited, but only references confirmed in Crossref or arXiv, in the
  paper's own citation style. Every original citation and number is kept exactly and no result is
  invented. Where a fix needs the author's own data, a highlighted `[Author: ...]` note marks the
  place.

Content is written in plain, natural language, and exported files carry no tool or AI markers in
their text or metadata.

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
- Student accounts are separate. A student can sign in with any email (Gmail included) and gets a
  private workspace that no other account can see. Students see only the picture explainer.
  Teachers and researchers can use the picture explainer too (Explain a picture, Picture videos).
- An email keeps its kind once it has signed in: a student email cannot open the teacher tools and
  the reverse. Use a different email for the other kind of account.

The picture explainer (`POST /api/agents/image-explainer`), for students and teachers: upload one picture (PNG, JPG
or WEBP) and asks a question. OpenAI's vision model finds the parts worth explaining and writes the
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

**Live QR quiz.** On Live quizzes, the AI writes questions on a topic in any language, or they are
taken from a lesson's quiz, or typed in. The teacher checks and edits them, then opens the quiz
and shows the QR code (full-screen for a projector). Students scan it and answer on their phones
at `/q/<code>` with only their name - no sign-in. Options are shuffled per phone, answers are
checked on the server, and the right answers with explanations appear after submitting. The
teacher's screen shows answers arriving, the percentage right per question, the most common wrong
answer, and a ranking (names can be hidden), with a CSV of results.

**AI grading.** Two ways in:
- *Grade answers* page: upload answer sheets (photos, scanned PDFs, Word or text), one file per
  student or "Name page 1.jpg", "Name page 2.jpg" for several pages.
- *Assignments* in a class: students submit typed answers or photos; the teacher clicks "Mark all
  with AI".
One marking scheme is fixed for the batch (the teacher's, or one drafted by AI from the question
and model answer), so every student is marked the same way. Each answer gets marks per criterion,
feedback, strengths and points to improve; handwriting is read and shown so the teacher can check
it; unclear answers are flagged. The teacher can change any mark (kept even if AI marks again) and
chooses when to release marks to students. Output: a CSV marks sheet and a Word file with one
feedback page per student.

**Maths from a photo.** *Solve maths* (students and teachers): a photo of handwritten or printed
maths becomes clean equations (shown as MathML, copyable as LaTeX), a step-by-step solution in the
chosen language, the final answer, a check of the student's own working, and two practice problems.

Phones must be able to reach the app for quizzes and class links: set `PUBLIC_APP_URL` (see
`.env.example`).

## API summary

- `POST /api/auth/request-otp`, `POST /api/auth/verify` (body includes `portal`: student, teacher or
  researcher), `POST /api/auth/logout`
- `POST /api/documents`, `GET /api/documents` (teacher and researcher accounts)
- `POST /api/agents/teaching` — enqueue a lesson job
- `POST /api/agents/research` — enqueue a manuscript review (upload the paper first)
- `POST /api/agents/image-explainer` — student picture video (multipart: `image`, `prompt`, `mode`
  camera or motion, `length` short, standard or detailed); `GET /api/images/{id}` returns the picture
- `POST /api/agents/equation` — maths photo (multipart: `image`, `prompt`, `language`)
- `POST /api/agents/grading` — mark uploaded answer sheets (multipart: `question`, `model_answer`,
  `rubric`, `max_marks`, `language`, `files`)
- Classes: `POST/GET /api/classes`, `GET/PATCH /api/classes/{id}`, `POST /api/classes/{id}/new-link`,
  `GET /api/classes/{id}/qr.png`, `POST /api/classes/join`, `POST /api/classes/{id}/shares`,
  `POST /api/classes/{id}/assignments`
- Quizzes: `POST/GET /api/quizzes`, `GET/PATCH/DELETE /api/quizzes/{id}`,
  `POST /api/quizzes/{id}/open|close|restart`, `GET /api/quizzes/{id}/qr.png`,
  `GET /api/quizzes/{id}/results.csv`; phones: `GET /api/play/{code}`, `POST /api/play/{code}/join`,
  `POST /api/play/{code}/submit`
- Assignments: `GET/PATCH /api/assignments/{id}`, `POST /api/assignments/{id}/submit` (students),
  `POST /api/assignments/{id}/grade`, `PUT /api/submissions/{id}/grade`
- `GET /api/jobs`, `GET /api/jobs/{job_id}`, `GET /api/artifacts/{id}` (`?inline=true` to play a
  video in the page)
- `GET /health`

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
