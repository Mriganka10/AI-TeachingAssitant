const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => document.querySelectorAll(selector);
let email = "";

// Collections each assistant reads from.
const LESSON_COLLECTIONS = ["previous_notes", "books", "case_studies"];
const REVIEW_COLLECTIONS = ["research_papers"];
const COLLECTION_LABELS = {
  previous_notes: "Lecture notes",
  books: "Textbook or book chapter",
  case_studies: "Case study",
  research_papers: "Research paper · used in reviews",
  manuscripts: "Manuscript for review",
};
// Research downloads are told apart by file name: review report, clean revision, tracked changes.
const REVIEW_FILES = [
  { match: /-revised-tracked-changes\.docx$/, group: "students", label: "Revised paper, tracked changes", note: "Word, accept or reject each edit", order: 3 },
  { match: /-revised\.docx$/, group: "students", label: "Revised paper", note: "Word, clean copy to edit", order: 1 },
  { match: /-revised\.pdf$/, group: "students", label: "Revised paper", note: "PDF, clean copy", order: 2 },
  { match: /\.pdf$/, group: "teacher", label: "Review report", note: "PDF, ready to share", order: 1 },
  { match: /\.docx$/, group: "teacher", label: "Review report", note: "Word, easy to edit", order: 2 },
  { match: /\.json$/, group: "raw", label: "Review data", note: "JSON for other systems", order: 9 },
];
const DECISIONS = {
  accept: "Accept",
  minor_revision: "Minor revision",
  major_revision: "Major revision",
  reject_and_resubmit: "Reject and resubmit",
};
const CRITERIA = {
  originality: "Originality",
  significance: "Significance",
  methodological_rigor: "Methodological rigour",
  evidence_and_analysis: "Evidence and analysis",
  clarity_and_structure: "Clarity and structure",
  literature_coverage: "Literature coverage",
  reproducibility: "Reproducibility",
  ethics_and_reporting: "Ethics and reporting",
};
const FILES = {
  pdf: { group: "teacher", label: "Teacher's guide", note: "PDF, ready to print" },
  docx: { group: "teacher", label: "Teacher's guide", note: "Word, easy to edit" },
  pptx: { group: "students", label: "Student slides", note: "PowerPoint with diagrams and animations" },
  mp4: { group: "students", label: "Explainer video", note: "Narrated MP4" },
  json: { group: "raw", label: "Lesson data", note: "JSON for other systems" },
};
const STATUS = {
  running: { label: "Writing", tone: "working" },
  content_ready: { label: "Building files", tone: "working" },
  documents_ready: { label: "Recording video", tone: "working" },
  completed: { label: "Ready", tone: "ready" },
  failed: { label: "Failed", tone: "failed" },
  artifact_failed: { label: "Needs retry", tone: "failed" },
};
const TERMINAL = ["completed", "failed", "artifact_failed"];
const state = { documents: [], jobs: [], pollToken: 0, role: "professor", portal: "teacher" };

// Sign-in portals. Teacher and researcher share one staff account; students get their own.
const PORTAL_TEXT = {
  student: {
    eyebrow: "STUDENT ACCESS",
    title: "Hello, student",
    intro: "Sign in with any email address. We'll send you a one-time code, so there is no password to remember.",
  },
  teacher: {
    eyebrow: "SECURE FACULTY ACCESS",
    title: "Welcome back",
    intro: "Sign in with your institutional email. We'll send you a one-time code, so there is no password to remember.",
  },
  researcher: {
    eyebrow: "RESEARCHER ACCESS",
    title: "Welcome, researcher",
    intro: "Sign in with your institutional email to review and revise your papers. We'll send you a one-time code.",
  },
};
const STUDENT_PAGES = ["explain", "videos", "lesson", "maths", "classes", "class", "join", "assignment"];
// Teacher and Researcher sign-ins open separate workspaces of one staff account.
const RESEARCH_PAGES = ["home", "review", "reviews", "materials", "lesson", "join"];
const TEACHER_ONLY_OUT = ["review", "reviews"];
const WORKSPACE = {
  teacher: { name: "Teaching workspace", other: "researcher", switchLabel: "Switch to Research" },
  researcher: { name: "Research workspace", other: "teacher", switchLabel: "Switch to Teaching" },
};
const UPLOAD_KINDS = {
  teacher: [["previous_notes", "Lecture notes"], ["books", "Textbook or book chapter"], ["case_studies", "Case study"]],
  researcher: [["research_papers", "Research paper (for comparisons in reviews)"], ["manuscripts", "Manuscript to review"]],
};
const isResearcher = () => state.portal === "researcher";
const isStudent = () => state.role === "student";

// ---------------------------------------------------------------------------
// API helpers
// ---------------------------------------------------------------------------

async function api(url, options = {}) {
  const response = await fetch(url, {
    headers: { Accept: "application/json", "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  return parseApiResponse(response, url);
}

async function parseApiResponse(response, url = "request") {
  const contentType = response.headers.get("content-type") || "";
  const raw = await response.text();
  const isJson = contentType.includes("application/json");
  let payload = null;
  if (isJson && raw) {
    try {
      payload = JSON.parse(raw);
    } catch (_) {
      throw new Error("The server returned malformed data. Please try again.");
    }
  }
  if (!response.ok) {
    const detail = payload?.detail;
    if (typeof detail === "string") throw new Error(detail);
    if (Array.isArray(detail) && detail[0]?.msg) throw new Error(detail[0].msg);
    if (payload?.message) throw new Error(payload.message);
    throw new Error(nonJsonApiMessage(response, raw, url));
  }
  if (!isJson) throw new Error(nonJsonApiMessage(response, raw, url));
  return payload ?? {};
}

function nonJsonApiMessage(response, raw, url) {
  const preview = String(raw || "").trim().slice(0, 120);
  if (response.status === 401 || preview.includes("<!DOCTYPE")) {
    return "Your session has ended. Please refresh the page and sign in again.";
  }
  if ([502, 503, 504].includes(response.status)) {
    return "The service is busy or briefly unavailable. Please try again in a minute.";
  }
  return "Something went wrong. Please refresh the page and try again.";
}

function escapeHtml(value) {
  const node = document.createElement("div");
  node.textContent = String(value ?? "");
  return node.innerHTML;
}

function formatDate(value) {
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? ""
    : date.toLocaleDateString("en", { day: "numeric", month: "short", year: "numeric" });
}

function formatSize(bytes) {
  if (!bytes) return "";
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// ---------------------------------------------------------------------------
// Sign in
// ---------------------------------------------------------------------------

function setAuthMessage(message = "", isError = false) {
  $("#auth-message").textContent = message;
  $("#auth-message").classList.toggle("error", isError);
}

function currentPortal() {
  return $('input[name="portal"]:checked')?.value || "teacher";
}

function applyPortalText() {
  const text = PORTAL_TEXT[currentPortal()];
  $("#auth-eyebrow").textContent = text.eyebrow;
  $("#auth-title").textContent = text.title;
  $("#auth-intro").textContent = text.intro;
  const student = currentPortal() === "student";
  $("#email").placeholder = student ? "you@example.com" : "professor@university.edu";
  $("#email-label").textContent = student ? "Email address" : "Institutional email";
}

function rememberPortal() {
  try { localStorage.setItem("portal", currentPortal()); } catch (_) { /* storage may be blocked */ }
}

function restorePortal() {
  let saved = "";
  try { saved = localStorage.getItem("portal") || ""; } catch (_) { /* storage may be blocked */ }
  const input = $(`input[name="portal"][value="${saved}"]`);
  if (input) input.checked = true;
  applyPortalText();
}

$$('input[name="portal"]').forEach((input) => input.addEventListener("change", () => {
  rememberPortal();
  if (!$("#email-register").classList.contains("hidden")) return;
  applyPortalText();
  setAuthMessage();
}));

function showLoginView(message = "") {
  history.replaceState(null, "", "/login");
  applyPortalText();
  $("#email-register").classList.add("hidden");
  $("#otp-verify").classList.add("hidden");
  $("#otp-request").classList.remove("hidden");
  setAuthMessage(message);
  $("#email").focus();
}

function showRegisterView(message = "") {
  history.replaceState(null, "", "/register");
  $("#auth-eyebrow").textContent = "FIRST-TIME VERIFICATION";
  $("#auth-title").textContent = "Verify your email";
  $("#auth-intro").textContent = "Enter your email once. We'll send a verification link before sign-in codes are enabled.";
  $("#otp-request").classList.add("hidden");
  $("#otp-verify").classList.add("hidden");
  $("#email-register").classList.remove("hidden");
  setAuthMessage(message);
  const emailValue = $("#email").value || email;
  if (emailValue) $("#register-email-input").value = emailValue;
  $("#register-email-input").focus();
}

$("#otp-request").onsubmit = async (event) => {
  event.preventDefault();
  const button = event.submitter;
  button.disabled = true;
  setAuthMessage("Sending your code...");
  try {
    email = $("#email").value;
    const data = await api("/api/auth/request-otp", { method: "POST", body: JSON.stringify({ email, portal: currentPortal() }) });
    $("#otp-request").classList.add("hidden");
    $("#otp-verify").classList.remove("hidden");
    $("#otp-destination").textContent = `Sent to ${data.email}`;
    setAuthMessage(data.dev_otp ? `Development code: ${data.dev_otp}` : data.message);
    $("#otp").focus();
  } catch (error) {
    setAuthMessage(error.message, true);
  } finally {
    button.disabled = false;
  }
};

$("#open-register").onclick = (event) => {
  event.preventDefault();
  showRegisterView();
};

$("#back-to-login").onclick = (event) => {
  event.preventDefault();
  showLoginView();
};

$("#email-register").onsubmit = async (event) => {
  event.preventDefault();
  const button = event.submitter;
  button.disabled = true;
  setAuthMessage("Requesting your verification link...");
  try {
    email = $("#register-email-input").value;
    const data = await api("/api/auth/register-email", { method: "POST", body: JSON.stringify({ email, portal: currentPortal() }) });
    setAuthMessage(data.message);
  } catch (error) {
    setAuthMessage(error.message, true);
  } finally {
    button.disabled = false;
  }
};

$("#change-email").onclick = () => {
  $("#otp-verify").classList.add("hidden");
  $("#otp-request").classList.remove("hidden");
  $("#otp").value = "";
  setAuthMessage();
  $("#email").focus();
};

$("#otp-verify").onsubmit = async (event) => {
  event.preventDefault();
  const button = event.submitter;
  button.disabled = true;
  setAuthMessage("Checking your code...");
  try {
    const user = await api("/api/auth/verify", {
      method: "POST",
      body: JSON.stringify({ email, otp: $("#otp").value, portal: currentPortal() }),
    });
    rememberPortal();
    const pendingJoin = takePendingJoin(false);
    const landing = pendingJoin ? `join/${pendingJoin}`
      : user.role === "student" ? "explain" : currentPortal() === "researcher" ? "review" : "home";
    history.replaceState(null, "", `/#/${landing}`);
    showWorkspace(user);
  } catch (error) {
    setAuthMessage(error.message, true);
  } finally {
    button.disabled = false;
  }
};

$("#logout").onclick = async () => {
  await api("/api/auth/logout", { method: "POST" });
  location.href = "/login";
};

// One staff account, two workspaces: move between them without signing in again.
$("#switch-workspace").onclick = async () => {
  const target = WORKSPACE[state.portal]?.other;
  if (!target) return;
  const button = $("#switch-workspace");
  button.disabled = true;
  try {
    const user = await api("/api/auth/portal", { method: "POST", body: JSON.stringify({ portal: target }) });
    const radio = $(`input[name="portal"][value="${target}"]`);
    if (radio) radio.checked = true;
    rememberPortal();
    state.jobs = [];
    state.documents = [];
    history.replaceState(null, "", "/#/home");
    showWorkspace(user);
  } catch (error) {
    alert(error.message);
  } finally {
    button.disabled = false;
  }
};

// ---------------------------------------------------------------------------
// Workspace shell and routing (#/home, #/create, #/lessons, #/materials, #/lesson/<id>)
// ---------------------------------------------------------------------------

const PAGE_TITLES = {
  maths: "Solve maths",
  classes: "Classes",
  class: "Class",
  join: "Join a class",
  quizzes: "Live quizzes",
  quiz: "Quiz",
  grade: "Grade answers",
  assignment: "Assignment",
  explain: "Explain a picture",
  videos: "Picture videos",
  home: "Home",
  create: "New lesson",
  lessons: "My lessons",
  review: "Review a paper",
  reviews: "Paper reviews",
  materials: "Uploaded files",
  lesson: "Details",
};

function greeting() {
  const hour = new Date().getHours();
  if (hour < 12) return "Good morning";
  if (hour < 17) return "Good afternoon";
  return "Good evening";
}

function showWorkspace(user) {
  // "prof.sen@..." or "dr_rao@..." -> "Sen", "Rao": the title is added below, so drop one in the email.
  const displayName = user.email.split("@")[0].replace(/[._-]+/g, " ").trim()
    .replace(/^(prof|professor|dr)\s+(?=\S)/i, "");
  const titleName = displayName.replace(/\b\w/g, (letter) => letter.toUpperCase());
  const generic = titleName.toLowerCase() === "professor";
  state.role = user.role || "professor";
  state.portal = isStudent() ? "student" : (user.portal === "researcher" ? "researcher" : "teacher");
  document.body.classList.toggle("role-student", isStudent());
  document.body.classList.toggle("role-staff", !isStudent());
  document.body.classList.toggle("portal-teacher", state.portal === "teacher");
  document.body.classList.toggle("portal-researcher", isResearcher());
  $("#login").classList.add("hidden");
  $("#workspace").classList.remove("hidden");
  if (isStudent()) {
    $("#user-name").textContent = titleName || "Student";
    $("#user-email").textContent = user.email;
    $("#user-avatar").textContent = titleName.charAt(0) || "S";
    $("#workspace-scope").textContent = "Private to you";
    $$(".classes-label").forEach((label) => { label.textContent = "My classes"; });
    $("#brand-sub").textContent = "Student workspace";
    route();
    return;
  }
  $$(".videos-label").forEach((label) => { label.textContent = "Picture videos"; });
  $$(".classes-label").forEach((label) => { label.textContent = "Classes"; });
  const workspace = WORKSPACE[state.portal];
  $("#brand-sub").textContent = workspace.name;
  $("#switch-label").textContent = workspace.switchLabel;
  $("#workspace-scope").textContent = "Private to your institution";
  $$(".materials-label").forEach((label) => { label.textContent = isResearcher() ? "Research files" : "Uploaded files"; });
  $("#collection").innerHTML = UPLOAD_KINDS[state.portal]
    .map(([value, label]) => `<option value="${value}">${escapeHtml(label)}</option>`).join("");
  $("#user-name").textContent = generic ? "Professor" : `Prof. ${titleName}`;
  $("#user-email").textContent = user.email;
  $("#user-avatar").textContent = titleName.charAt(0) || "P";
  $("#welcome").textContent = generic ? `${greeting()}, Professor.` : `${greeting()}, Professor ${titleName}.`;
  $("#today-label").textContent = new Date()
    .toLocaleDateString("en", { weekday: "long", day: "numeric", month: "long" })
    .toUpperCase();
  route();
}

function go(page) {
  const target = page.startsWith("#") ? page : `#/${page}`;
  if (location.hash === target) route();
  else location.hash = target;
}

function route() {
  const fallback = isStudent() ? "explain" : "home";
  const [, page = fallback, id] = (location.hash || `#/${fallback}`).split("/");
  let name = PAGE_TITLES[page] ? page : fallback;
  // Each kind of account only sees its own tools.
  if (isStudent() && !STUDENT_PAGES.includes(name)) name = fallback;
  if (isResearcher() && !RESEARCH_PAGES.includes(name)) name = fallback;
  if (state.portal === "teacher" && TEACHER_ONLY_OUT.includes(name)) name = fallback;
  state.pollToken += 1; // stop polling any lesson we navigated away from
  $$(".page").forEach((section) => section.classList.toggle("hidden", section.dataset.page !== name));
  const NAV_PARENT = {
    lesson: isResearcher() ? "reviews" : "lessons", class: "classes", join: "classes", assignment: "classes", quiz: "quizzes",
  };
  $$(".nav-item[data-go]").forEach((item) => {
    const active = item.dataset.go === name || NAV_PARENT[name] === item.dataset.go;
    item.classList.toggle("active", active);
  });
  $("#crumb").textContent = name === "videos" && isStudent() ? "My videos"
    : name === "classes" && isStudent() ? "My classes"
    : name === "materials" && isResearcher() ? "Research files" : PAGE_TITLES[name];
  $(".sidebar").classList.remove("open");
  window.scrollTo({ top: 0 });

  if (name === "home") refreshHome();
  if (name === "lessons") refreshLessons();
  if (name === "materials") refreshMaterials();
  if (name === "create") refreshCreate();
  if (name === "review") refreshReview();
  if (name === "reviews") refreshReviews();
  if (name === "explain") refreshExplain();
  if (name === "videos") refreshVideos();
  if (name === "lesson" && id) openLesson(id);
  if (name === "maths") refreshMaths();
  if (name === "classes") refreshClasses();
  if (name === "class" && id) openClass(id);
  if (name === "join" && id) openJoin(id);
  if (name === "quizzes") refreshQuizzes();
  if (name === "quiz" && id) openQuiz(id);
  if (name === "grade") refreshGrade();
  if (name === "assignment" && id) openAssignment(id);
}

window.addEventListener("hashchange", route);
document.addEventListener("click", (event) => {
  const target = event.target.closest("[data-go]");
  if (!target) return;
  event.preventDefault();
  go(target.dataset.go);
});
$("#mobile-menu").onclick = () => $(".sidebar").classList.toggle("open");

async function loadDocuments() {
  state.documents = await api("/api/documents");
  return state.documents;
}

async function loadJobs() {
  state.jobs = await api("/api/jobs");
  return state.jobs;
}

// ---------------------------------------------------------------------------
// Home and lesson lists
// ---------------------------------------------------------------------------

const isReview = (job) => job.agent_type === "research";
const isPicture = (job) => job.agent_type === "image_explainer";
const isEquation = (job) => job.agent_type === "equation";
const isGrading = (job) => job.agent_type === "grading";
const isLesson = (job) => job.agent_type === "teaching";
const ROW_KIND = { research: ["Paper review", "✎"], image_explainer: ["Picture video", "▷"], equation: ["Maths photo", "∑"], grading: ["Graded answers", "✓"] };

function lessonRow(job) {
  const status = STATUS[job.status] || { label: "Queued", tone: "working" };
  const kind = ROW_KIND[job.agent_type];
  const context = [
    kind ? kind[0] : "",
    job.course && job.course !== "General" ? job.course : "",
    formatDate(job.started_at),
  ].filter(Boolean).join(" · ");
  const icon = kind ? kind[1] : (job.title || "L").charAt(0).toUpperCase();
  return `<button class="lesson-row" data-go="#/lesson/${escapeHtml(job.id)}">
    <span class="row-icon ${kind ? "review" : ""}">${escapeHtml(icon)}</span>
    <span><strong>${escapeHtml(job.title)}</strong><small>${escapeHtml(context)}</small></span>
    <span class="pill ${status.tone}">${escapeHtml(status.label)}</span>
    <span class="chev">›</span>
  </button>`;
}

function emptyLessons() {
  return `<div class="empty">
    <strong>No lessons yet</strong>
    <span>Your lessons will appear here, ready to download again at any time.</span>
    <button class="secondary-button" data-go="create">+ Create your first lesson</button>
  </div>`;
}

function emptyReviews() {
  return `<div class="empty">
    <strong>No paper reviews yet</strong>
    <span>Upload a manuscript to get a reviewer's report and a revised version of the paper.</span>
    <button class="secondary-button" data-go="review">+ Review a paper</button>
  </div>`;
}

async function refreshHome() {
  try {
    const [documents, jobs, classes] = await Promise.all([
      loadDocuments(), loadJobs(), isResearcher() ? Promise.resolve([]) : api("/api/classes"),
    ]);
    const ready = jobs.filter((job) => job.status === "completed").length;
    const lessons = jobs.filter(isLesson);
    const reviews = jobs.filter(isReview);
    $("#stat-lessons").textContent = lessons.length;
    $("#stat-classes").textContent = classes.filter((item) => !item.is_archived).length;
    $("#stat-reviews").textContent = reviews.length;
    $("#stat-ready").textContent = ready;
    $("#stat-documents").textContent = documents.length;
    $("#recent-lessons").innerHTML = jobs.length
      ? jobs.slice(0, 5).map(lessonRow).join("")
      : isResearcher() ? emptyReviews() : emptyLessons();
    const firstDone = isResearcher()
      ? documents.some((doc) => REVIEW_COLLECTIONS.includes(doc.collection))
      : documents.some((doc) => LESSON_COLLECTIONS.includes(doc.collection));
    const secondDone = isResearcher() ? reviews.length > 0 : lessons.length > 0;
    $(isResearcher() ? "#setup-papers" : "#setup-materials").classList.toggle("done", firstDone);
    $(isResearcher() ? "#setup-review" : "#setup-lesson").classList.toggle("done", secondDone);
    $$(".setup-list li .tick").forEach((tick) => { tick.textContent = tick.closest("li").classList.contains("done") ? "✓" : ""; });
    $("#setup-score").textContent = `${1 + Number(firstDone) + Number(secondDone)} of 3`;
  } catch (error) {
    $("#recent-lessons").innerHTML = `<p class="notice error">${escapeHtml(error.message)}</p>`;
  }
}

async function refreshLessons() {
  try {
    const jobs = (await loadJobs()).filter(isLesson);
    $("#lesson-list").innerHTML = jobs.length ? jobs.map(lessonRow).join("") : emptyLessons();
  } catch (error) {
    $("#lesson-list").innerHTML = `<p class="notice error">${escapeHtml(error.message)}</p>`;
  }
}

async function refreshReviews() {
  try {
    const jobs = (await loadJobs()).filter(isReview);
    $("#review-list").innerHTML = jobs.length ? jobs.map(lessonRow).join("") : emptyReviews();
  } catch (error) {
    $("#review-list").innerHTML = `<p class="notice error">${escapeHtml(error.message)}</p>`;
  }
}

// ---------------------------------------------------------------------------
// Course materials
// ---------------------------------------------------------------------------

function documentRow(doc) {
  const extension = (doc.filename.split(".").pop() || "").toUpperCase().slice(0, 4);
  const used = [...LESSON_COLLECTIONS, ...REVIEW_COLLECTIONS, "manuscripts"].includes(doc.collection);
  const details = [formatSize(doc.size_bytes), doc.uploaded_at ? formatDate(doc.uploaded_at) : ""]
    .filter(Boolean)
    .join(" · ");
  return `<div class="doc-row ${used ? "" : "unused"}">
    <span class="row-icon">${escapeHtml(extension)}</span>
    <span><strong>${escapeHtml(doc.filename)}</strong><small>${escapeHtml(details)}</small></span>
    <span class="kind">${escapeHtml(COLLECTION_LABELS[doc.collection] || doc.collection.replaceAll("_", " "))}</span>
  </div>`;
}

async function refreshMaterials() {
  try {
    const documents = await loadDocuments();
    $("#materials-count").textContent = documents.length ? `${documents.length} total` : "";
    $("#documents").innerHTML = documents.length
      ? documents.map(documentRow).join("")
      : isResearcher()
        ? `<div class="empty"><strong>Nothing uploaded yet</strong><span>Add research papers to compare against, or a manuscript to review.</span></div>`
        : `<div class="empty"><strong>Nothing uploaded yet</strong><span>Add lecture notes, a textbook chapter or a case study. Lessons will use them first.</span></div>`;
  } catch (error) {
    $("#documents").innerHTML = `<p class="notice error">${escapeHtml(error.message)}</p>`;
  }
}

function setUploadMessage(message = "", isError = false) {
  $("#upload-message").textContent = message;
  $("#upload-message").classList.toggle("error", isError);
}

$("#file").onchange = () => {
  const name = $("#file").files[0]?.name;
  $("#file-label").textContent = name || "Choose a file or drag it here";
  setUploadMessage();
};

["dragenter", "dragover"].forEach((type) => {
  $("#drop-zone").addEventListener(type, (event) => {
    event.preventDefault();
    $("#drop-zone").classList.add("dragging");
  });
});
["dragleave", "drop"].forEach((type) => {
  $("#drop-zone").addEventListener(type, () => $("#drop-zone").classList.remove("dragging"));
});
$("#drop-zone").addEventListener("drop", (event) => {
  event.preventDefault();
  if (event.dataTransfer?.files?.length) {
    $("#file").files = event.dataTransfer.files;
    $("#file").onchange();
  }
});

$("#upload-form").onsubmit = async (event) => {
  event.preventDefault();
  const button = event.submitter;
  const file = $("#file").files[0];
  if (!file) {
    setUploadMessage("Choose a file first.", true);
    return;
  }
  const data = new FormData();
  data.append("collection", $("#collection").value);
  data.append("file", file);
  button.disabled = true;
  setUploadMessage(`Uploading ${file.name}...`);
  try {
    const response = await fetch("/api/documents", { method: "POST", body: data });
    await parseApiResponse(response, "/api/documents");
    event.target.reset();
    $("#file-label").textContent = "Choose a file or drag it here";
    setUploadMessage(`${file.name} was added.`);
    await refreshMaterials();
  } catch (error) {
    setUploadMessage(error.message, true);
  } finally {
    button.disabled = false;
  }
};

// ---------------------------------------------------------------------------
// Create a lesson
// ---------------------------------------------------------------------------

async function refreshCreate() {
  syncVideoControls();
  try {
    const documents = await loadDocuments();
    const usable = documents.filter((doc) => LESSON_COLLECTIONS.includes(doc.collection)).length;
    $("#materials-note").innerHTML = usable
      ? `Using <strong>${usable} course material${usable === 1 ? "" : "s"}</strong> from your library.`
      : `No course materials yet. <button class="text-button" data-go="materials">Add some</button> so lessons match how you teach.`;
  } catch (_) {
    $("#materials-note").textContent = "";
  }
  $("#teach-topic").focus();
}

function syncVideoControls() {
  const enabled = $("#teach-video").checked;
  $("#video-duration-settings").classList.toggle("hidden", !enabled);
  $("#video-duration-settings").setAttribute("aria-hidden", String(!enabled));
  $("#teach-video").setAttribute("aria-expanded", String(enabled));
  $("#teach-video-min").disabled = !enabled;
  $("#teach-video-max").disabled = !enabled;
  $("#video-output").classList.toggle("muted-out", !enabled);
  $("#video-output-note").textContent = enabled
    ? `Between ${$("#teach-video-min").value} and ${$("#teach-video-max").value} minutes, narrated.`
    : "Optional. Turn it on in step 3.";
}

function validateVideoRange() {
  const minimum = Number($("#teach-video-min").value);
  const maximum = Number($("#teach-video-max").value);
  const invalid = minimum > maximum;
  $("#teach-video-max").setCustomValidity(invalid ? "The longest length must be at least the shortest." : "");
  syncVideoControls();
  return !invalid;
}

function syncQuickPicks() {
  const minutes = $("#teach-duration").value;
  $$(".quick-picks button").forEach((button) => {
    button.classList.toggle("selected", button.dataset.minutes === minutes);
  });
}

$$(".quick-picks button").forEach((button) => {
  button.onclick = () => {
    $("#teach-duration").value = button.dataset.minutes;
    syncQuickPicks();
  };
});
$("#teach-duration").addEventListener("input", syncQuickPicks);
$("#teach-video").addEventListener("change", syncVideoControls);
$("#teach-video-min").addEventListener("input", validateVideoRange);
$("#teach-video-max").addEventListener("input", validateVideoRange);

function rememberLanguage(value) {
  try { localStorage.setItem("language", value); } catch (_) { /* storage may be blocked */ }
}

function restoreLanguage() {
  let saved = "";
  try { saved = localStorage.getItem("language") || ""; } catch (_) { /* storage may be blocked */ }
  if (saved) {
    $("#teach-language").value = saved;
    $("#explain-language").value = saved;
  }
}

$("#teaching-form").onsubmit = async (event) => {
  event.preventDefault();
  const videoRequested = $("#teach-video").checked;
  if (videoRequested && !validateVideoRange()) {
    $("#teach-video-max").reportValidity();
    return;
  }
  const button = $("#submit-lesson");
  button.disabled = true;
  button.querySelector("span").textContent = "Starting...";
  try {
    const queued = await api("/api/agents/teaching", {
      method: "POST",
      body: JSON.stringify({
        topic: $("#teach-topic").value.trim(),
        course: $("#teach-course").value.trim() || "General",
        audience: $("#teach-audience").value.trim() || "University students",
        duration_minutes: +$("#teach-duration").value,
        difficulty: $('input[name="difficulty"]:checked').value,
        instructions: $("#teach-instructions").value.trim(),
        language: $("#teach-language").value.trim() || "English",
        use_web_search: $("#teach-web").checked,
        generate_video: videoRequested,
        ...(videoRequested
          ? { video_min_minutes: +$("#teach-video-min").value, video_max_minutes: +$("#teach-video-max").value }
          : {}),
        collections: LESSON_COLLECTIONS,
      }),
    });
    rememberLanguage($("#teach-language").value.trim() || "English");
    event.target.reset();
    restoreLanguage();
    syncQuickPicks();
    syncVideoControls();
    go(`#/lesson/${queued.job_id}`);
  } catch (error) {
    alert(error.message);
  } finally {
    button.disabled = false;
    button.querySelector("span").textContent = "Create lesson";
  }
};

// ---------------------------------------------------------------------------
// Review a paper
// ---------------------------------------------------------------------------

function manuscriptSource() {
  return $('input[name="manuscript-source"]:checked').value;
}

function syncManuscriptSource() {
  const existing = manuscriptSource() === "existing";
  $("#manuscript-drop").classList.toggle("hidden", existing);
  $("#manuscript-existing-field").classList.toggle("hidden", !existing);
}

async function refreshReview() {
  syncManuscriptSource();
  try {
    const documents = await loadDocuments();
    const manuscripts = documents.filter((doc) => doc.collection === "manuscripts");
    const others = documents.filter((doc) => doc.collection !== "manuscripts");
    const option = (doc) => `<option value="${escapeHtml(doc.id)}">${escapeHtml(doc.filename)}</option>`;
    $("#manuscript-existing").innerHTML = documents.length
      ? `${manuscripts.length ? `<optgroup label="Manuscripts">${manuscripts.map(option).join("")}</optgroup>` : ""}
         ${others.length ? `<optgroup label="Other uploads">${others.map(option).join("")}</optgroup>` : ""}`
      : '<option value="">No uploaded files yet</option>';
    const papers = documents.filter((doc) => REVIEW_COLLECTIONS.includes(doc.collection)).length;
    $("#review-note").innerHTML = papers
      ? `Compares with <strong>${papers} research paper${papers === 1 ? "" : "s"}</strong> from your library.`
      : `No research papers to compare with yet. <button class="text-button" data-go="materials">Add some</button> for a stronger literature check.`;
  } catch (_) {
    $("#review-note").textContent = "";
  }
}

$$('input[name="manuscript-source"]').forEach((input) => input.addEventListener("change", syncManuscriptSource));
$("#manuscript-file").onchange = () => {
  $("#manuscript-label").textContent = $("#manuscript-file").files[0]?.name || "Choose the paper or drag it here";
};
["dragenter", "dragover"].forEach((type) => {
  $("#manuscript-drop").addEventListener(type, (event) => {
    event.preventDefault();
    $("#manuscript-drop").classList.add("dragging");
  });
});
["dragleave", "drop"].forEach((type) => {
  $("#manuscript-drop").addEventListener(type, () => $("#manuscript-drop").classList.remove("dragging"));
});
$("#manuscript-drop").addEventListener("drop", (event) => {
  event.preventDefault();
  if (event.dataTransfer?.files?.length) {
    $("#manuscript-file").files = event.dataTransfer.files;
    $("#manuscript-file").onchange();
  }
});
$("#review-revision").addEventListener("change", () => {
  $("#revision-output").classList.toggle("muted-out", !$("#review-revision").checked);
});

async function uploadManuscript(file) {
  const data = new FormData();
  data.append("collection", "manuscripts");
  data.append("file", file);
  const response = await fetch("/api/documents", { method: "POST", body: data });
  return parseApiResponse(response, "/api/documents");
}

$("#review-form").onsubmit = async (event) => {
  event.preventDefault();
  const button = $("#submit-review");
  const label = button.querySelector("span");
  let documentId = "";
  if (manuscriptSource() === "upload") {
    const file = $("#manuscript-file").files[0];
    if (!file) {
      alert("Choose the paper to review first.");
      return;
    }
    button.disabled = true;
    label.textContent = "Uploading...";
    try {
      documentId = (await uploadManuscript(file)).id;
    } catch (error) {
      alert(error.message);
      button.disabled = false;
      label.textContent = "Review paper";
      return;
    }
  } else {
    documentId = $("#manuscript-existing").value;
    if (!documentId) {
      alert("Upload the paper first, or choose an uploaded file.");
      return;
    }
  }
  button.disabled = true;
  label.textContent = "Starting...";
  try {
    const queued = await api("/api/agents/research", {
      method: "POST",
      body: JSON.stringify({
        manuscript_document_id: documentId,
        discipline: $("#review-discipline").value.trim(),
        paper_type: $("#review-type").value,
        target_venue: $("#review-venue").value.trim(),
        author_name: $("#review-author").value.trim(),
        instructions: $("#review-instructions").value.trim(),
        generate_revision: $("#review-revision").checked,
        use_web_search: $("#review-web").checked,
        collections: $("#review-related").checked ? REVIEW_COLLECTIONS : [],
      }),
    });
    event.target.reset();
    $("#manuscript-label").textContent = "Choose the paper or drag it here";
    syncManuscriptSource();
    go(`#/lesson/${queued.job_id}`);
  } catch (error) {
    alert(error.message);
  } finally {
    button.disabled = false;
    label.textContent = "Review paper";
  }
};

// ---------------------------------------------------------------------------
// Student: explain a picture
// ---------------------------------------------------------------------------

function emptyVideos() {
  return `<div class="empty">
    <strong>No videos yet</strong>
    <span>Upload a picture and ask a question to get your first explainer video.</span>
    <button class="secondary-button" data-go="explain">+ Explain a picture</button>
  </div>`;
}

async function refreshVideos() {
  try {
    const jobs = (await loadJobs()).filter(isPicture);
    $("#video-list").innerHTML = jobs.length ? jobs.map(lessonRow).join("") : emptyVideos();
  } catch (error) {
    $("#video-list").innerHTML = `<p class="notice error">${escapeHtml(error.message)}</p>`;
  }
}

function refreshExplain() {
  $("#explain-prompt").focus();
}

function showPicturePreview(file) {
  const preview = $("#picture-preview");
  if (preview.dataset.url) URL.revokeObjectURL(preview.dataset.url);
  if (!file) {
    preview.classList.add("hidden");
    $("#picture-icon").classList.remove("hidden");
    $("#picture-label").textContent = "Choose a picture or drag it here";
    return;
  }
  const url = URL.createObjectURL(file);
  preview.dataset.url = url;
  preview.src = url;
  preview.classList.remove("hidden");
  $("#picture-icon").classList.add("hidden");
  $("#picture-label").textContent = file.name;
}

$("#picture-file").onchange = () => showPicturePreview($("#picture-file").files[0]);
["dragenter", "dragover"].forEach((type) => {
  $("#picture-drop").addEventListener(type, (event) => {
    event.preventDefault();
    $("#picture-drop").classList.add("dragging");
  });
});
["dragleave", "drop"].forEach((type) => {
  $("#picture-drop").addEventListener(type, () => $("#picture-drop").classList.remove("dragging"));
});
$("#picture-drop").addEventListener("drop", (event) => {
  event.preventDefault();
  if (event.dataTransfer?.files?.length) {
    $("#picture-file").files = event.dataTransfer.files;
    $("#picture-file").onchange();
  }
});

$("#explain-form").onsubmit = async (event) => {
  event.preventDefault();
  const file = $("#picture-file").files[0];
  if (!file) {
    alert("Choose a picture first.");
    return;
  }
  const button = $("#submit-explain");
  const label = button.querySelector("span");
  button.disabled = true;
  label.textContent = "Uploading...";
  try {
    const data = new FormData();
    data.append("image", file);
    data.append("prompt", $("#explain-prompt").value.trim());
    data.append("mode", $('input[name="explain-mode"]:checked').value);
    data.append("length", $('input[name="explain-length"]:checked').value);
    data.append("language", $("#explain-language").value.trim() || "English");
    const response = await fetch("/api/agents/image-explainer", { method: "POST", body: data });
    const queued = await parseApiResponse(response, "/api/agents/image-explainer");
    rememberLanguage($("#explain-language").value.trim() || "English");
    event.target.reset();
    restoreLanguage();
    showPicturePreview(null);
    go(`#/lesson/${queued.job_id}`);
  } catch (error) {
    alert(error.message);
  } finally {
    button.disabled = false;
    label.textContent = "Make my video";
  }
};

function renderPictureResult(job) {
  const result = job.result;
  const video = (job.artifacts || []).find((artifact) => artifact.type === "mp4");
  const box = $("#picture-result");
  if (!result && !video) {
    box.classList.add("hidden");
    return;
  }
  box.classList.remove("hidden");
  const player = $("#picture-video");
  player.classList.toggle("hidden", !video);
  if (video) {
    const source = `/api/artifacts/${encodeURIComponent(video.id)}?inline=true`;
    if (player.dataset.src !== source) {
      player.dataset.src = source;
      player.src = source;
    }
  }
  const parts = result?.parts || [];
  const imageId = (job.request || {}).image_document_id;
  const mapKey = `${job.job_id}:${parts.length}`;
  if ($("#picture-map").dataset.key === mapKey) return;
  $("#picture-map").dataset.key = mapKey;
  const boxes = parts.map((part, index) => {
    const b = part.box || {};
    const style = `left:${b.x_min / 10}%;top:${b.y_min / 10}%;width:${(b.x_max - b.x_min) / 10}%;height:${(b.y_max - b.y_min) / 10}%`;
    return `<span class="map-box" data-part="${index}" style="${style}"><b>${index + 1}</b></span>`;
  }).join("");
  $("#picture-map").innerHTML = imageId
    ? `<img src="/api/images/${encodeURIComponent(imageId)}" alt="Your picture">${boxes}`
    : "";
  $("#picture-parts").innerHTML = parts.map((part, index) => `<li data-part="${index}">
      <strong>${escapeHtml(part.name)}</strong>
      <small>${escapeHtml((part.facts || []).join(" · "))}</small>
    </li>`).join("");
  $$("#picture-parts li").forEach((item) => {
    const target = $(`#picture-map .map-box[data-part="${item.dataset.part}"]`);
    item.addEventListener("mouseenter", () => target?.classList.add("active"));
    item.addEventListener("mouseleave", () => target?.classList.remove("active"));
  });
}

function pictureDownloads(job) {
  const video = (job.artifacts || []).filter((artifact) => artifact.type === "mp4");
  const working = !TERMINAL.includes(job.status);
  $("#downloads-teacher-title").textContent = "Your video";
  $("#downloads-students-title").textContent = "";
  const cards = video.map((artifact) => `<a class="download" href="/api/artifacts/${escapeHtml(artifact.id)}" download>
      <span class="file-badge mp4">MP4</span>
      <span><strong>Explainer video</strong><small>${escapeHtml(["Narrated, with captions", formatSize(artifact.size_bytes)].filter(Boolean).join(" · "))}</small></span>
      <span class="get">Download ↓</span>
    </a>`);
  if (working && !cards.length) {
    cards.push(`<div class="download pending"><span class="file-badge">MP4</span>
      <span><strong>Explainer video</strong><small>Being prepared...</small></span></div>`);
  }
  // The download sits right under the video player, not below the labelled picture.
  $("#picture-download").innerHTML = cards.join("");
  $("#downloads").classList.add("hidden");
  $("#downloads-teacher").innerHTML = "";
  $("#downloads-students").innerHTML = "";
  $("#downloads-raw").innerHTML = "";
}

function renderPicture(job, elapsedSeconds) {
  const request = job.request || {};
  const result = job.result;
  $("#lesson-title").textContent = result?.title || request.prompt || "Your picture";
  $("#lesson-meta").textContent = [
    request.mode === "motion" ? "AI motion video" : "3D camera tour",
    request.language && request.language !== "English" ? request.language : "",
    result?.subject_area || "",
    job.started_at ? formatDate(job.started_at) : "",
  ].filter(Boolean).join(" · ");
  $("#lesson-kicker").textContent = (PICTURE_STATUS[job.status] || STATUS[job.status]?.label || "Queued").toUpperCase();
  $("#raw-data").classList.add("hidden");
  $("#lesson-preview").classList.add("hidden");
  renderSteps(job, false, false);
  pictureDownloads(job);
  renderPictureResult(job);
  if (job.status === "failed") {
    showNotice(job.error || "This picture could not be explained. Please try again.", "error");
  } else if (job.status === "artifact_failed") {
    showNotice(job.error || "The video could not be made. Please try again.", "error");
  } else if (job.status === "completed" && job.warning) {
    showNotice(job.warning, "warning");
  } else if (job.status === "completed") {
    showNotice("Your video is ready. Watch it here or download it to keep.");
  } else if (job.status === "content_ready") {
    showNotice(`Your picture has been studied. Now recording the narration and making the video... (${elapsedSeconds}s)`);
  } else {
    showNotice(`Studying your picture... (${elapsedSeconds}s). You can leave this page; the video keeps going and will appear in My videos.`);
  }
}

const PICTURE_STATUS = { running: "Studying the picture", content_ready: "Making the video", completed: "Ready" };

// ---------------------------------------------------------------------------
// One lesson: progress, downloads and a readable preview
// ---------------------------------------------------------------------------

// A dropped connection (server restarting, Wi-Fi blip) is retried; other errors stop polling.
function isConnectionError(error) {
  return error instanceof TypeError || /busy or briefly unavailable/.test(error.message || "");
}

async function openLesson(jobId) {
  const token = state.pollToken;
  resetLessonView();
  $("#loader").classList.remove("hidden");
  const startedAt = Date.now();
  let failures = 0;
  try {
    for (;;) {
      let job;
      try {
        job = await api(`/api/jobs/${encodeURIComponent(jobId)}`);
        failures = 0;
      } catch (error) {
        if (!isConnectionError(error) || failures >= 60) throw error;
        failures += 1;
        if (token !== state.pollToken) return;
        showNotice("Connection lost. Reconnecting... Your work is still being prepared.", "warning");
        await sleep(Math.min(10000, 2000 + failures * 1000));
        if (token !== state.pollToken) return;
        continue;
      }
      if (token !== state.pollToken) return; // user navigated away
      renderLesson(job, Math.round((Date.now() - startedAt) / 1000));
      if (TERMINAL.includes(job.status)) break;
      await sleep(2500);
      if (token !== state.pollToken) return;
    }
  } catch (error) {
    if (token !== state.pollToken) return;
    showNotice(
      isConnectionError(error)
        ? "We could not connect. Check your internet connection, then reopen this page."
        : error.message,
      "error",
    );
  } finally {
    if (token === state.pollToken) $("#loader").classList.add("hidden");
  }
}

function resetLessonView() {
  $("#lesson-actions")?.remove();
  $("#lesson-title").textContent = "Loading lesson...";
  $("#lesson-meta").textContent = "";
  $("#lesson-message").classList.add("hidden");
  $("#downloads").classList.add("hidden");
  $("#lesson-preview").classList.add("hidden");
  $("#raw-data").classList.add("hidden");
  $("#picture-result").classList.add("hidden");
  $("#picture-download").innerHTML = "";
  $("#picture-map").dataset.key = "";
  $("#picture-video").removeAttribute("src");
  $("#picture-video").dataset.src = "";
  $$("#lesson-steps li").forEach((step) => { step.className = step.dataset.step === "video" ? "hidden" : ""; });
}

function showNotice(message, tone = "") {
  const notice = $("#lesson-message");
  notice.textContent = message;
  notice.className = `notice ${tone}`;
}

const STEP_LABELS = {
  teaching: { write: "Writing the lesson", files: "Building the files" },
  research: { write: "Reviewing the paper", files: "Revising and building files" },
  picture: { write: "Studying your picture", files: "Making the video" },
  equation: { write: "Reading your photo", files: "Explaining" },
  grading: { write: "Marking the answers", files: "Making the report" },
};

function renderSteps(job, videoRequested, hasVideo) {
  const labels = STEP_LABELS[isReview(job) ? "research" : isPicture(job) ? "picture"
    : isEquation(job) ? "equation" : isGrading(job) ? "grading" : "teaching"];
  $('#lesson-steps li[data-step="write"] em').textContent = labels.write;
  $('#lesson-steps li[data-step="files"] em').textContent = labels.files;
  const order = ["write", "files", ...(videoRequested ? ["video"] : []), "done"];
  $('#lesson-steps li[data-step="video"]').classList.toggle("hidden", !videoRequested);
  const position = {
    running: 0,
    content_ready: 1,
    documents_ready: 2,
    completed: order.length,
    failed: 0,
    artifact_failed: 1,
  }[job.status] ?? 0;
  order.forEach((name, index) => {
    const step = $(`#lesson-steps li[data-step="${name}"]`);
    step.classList.remove("done", "active", "failed");
    if (["failed", "artifact_failed"].includes(job.status) && index === position) step.classList.add("failed");
    else if (index < position) step.classList.add("done");
    else if (index === position && !TERMINAL.includes(job.status)) step.classList.add("active");
  });
  if (job.status === "completed" && videoRequested && !hasVideo) {
    $('#lesson-steps li[data-step="video"]').classList.replace("done", "failed");
  }
}

function downloadCard(artifact) {
  const info = FILES[artifact.type] || { label: artifact.filename, note: "" };
  const note = [info.note, formatSize(artifact.size_bytes)].filter(Boolean).join(" · ");
  return `<a class="download" href="/api/artifacts/${escapeHtml(artifact.id)}" download>
    <span class="file-badge ${escapeHtml(artifact.type)}">${escapeHtml(artifact.type.toUpperCase())}</span>
    <span><strong>${escapeHtml(info.label)}</strong><small>${escapeHtml(note)}</small></span>
    <span class="get">Download ↓</span>
  </a>`;
}

function pendingCard(type) {
  const info = FILES[type];
  return `<div class="download pending">
    <span class="file-badge">${type.toUpperCase()}</span>
    <span><strong>${escapeHtml(info.label)}</strong><small>Being prepared...</small></span>
  </div>`;
}

function reviewDownloads(job) {
  const working = !TERMINAL.includes(job.status);
  const revisionRequested = (job.request || {}).generate_revision !== false;
  const cards = { teacher: [], students: [], raw: [] };
  const items = (job.artifacts || []).map((artifact) => {
    const info = REVIEW_FILES.find((entry) => entry.match.test(artifact.filename)) || REVIEW_FILES[3];
    return { artifact, info };
  }).sort((a, b) => a.info.order - b.info.order);
  for (const { artifact, info } of items) {
    const note = [info.note, formatSize(artifact.size_bytes)].filter(Boolean).join(" · ");
    cards[info.group].push(`<a class="download" href="/api/artifacts/${escapeHtml(artifact.id)}" download>
      <span class="file-badge ${escapeHtml(artifact.type)}">${escapeHtml(artifact.type.toUpperCase())}</span>
      <span><strong>${escapeHtml(info.label)}</strong><small>${escapeHtml(note)}</small></span>
      <span class="get">Download ↓</span>
    </a>`);
  }
  const pending = (label) => `<div class="download pending"><span class="file-badge">…</span>
    <span><strong>${escapeHtml(label)}</strong><small>Being prepared...</small></span></div>`;
  if (working && !cards.teacher.length) cards.teacher.push(pending("Review report"));
  if (working && revisionRequested && !cards.students.length) cards.students.push(pending("Revised paper"));
  $("#downloads-teacher-title").textContent = "Review report";
  $("#downloads-students-title").textContent = "Revised paper";
  $("#downloads").classList.toggle("hidden", !(cards.teacher.length || cards.students.length));
  $("#downloads-teacher").innerHTML = cards.teacher.join("") || '<p class="empty">No files yet.</p>';
  $("#downloads-students").innerHTML = cards.students.join("")
    || `<p class="empty">${revisionRequested ? "No files yet." : "Not requested for this review."}</p>`;
  $("#downloads-raw").innerHTML = cards.raw.join("");
}

function renderDownloads(job, videoRequested) {
  if (isReview(job)) {
    reviewDownloads(job);
    return;
  }
  $("#downloads-teacher-title").textContent = "For you";
  $("#downloads-students-title").textContent = "For your students";
  const artifacts = job.artifacts || [];
  const have = new Set(artifacts.map((artifact) => artifact.type));
  const expected = ["docx", "pdf", "pptx", ...(videoRequested ? ["mp4"] : [])];
  const working = !TERMINAL.includes(job.status);
  const cards = { teacher: [], students: [], raw: [] };
  for (const type of ["pdf", "docx", "pptx", "mp4", "json"]) {
    const group = FILES[type].group;
    artifacts.filter((artifact) => artifact.type === type).forEach((artifact) => cards[group].push(downloadCard(artifact)));
    if (working && expected.includes(type) && !have.has(type)) cards[group].push(pendingCard(type));
  }
  const showGroups = cards.teacher.length || cards.students.length;
  $("#downloads").classList.toggle("hidden", !showGroups);
  $("#downloads-teacher").innerHTML = cards.teacher.join("") || '<p class="empty">No files yet.</p>';
  $("#downloads-students").innerHTML = cards.students.join("") || '<p class="empty">No files yet.</p>';
  $("#downloads-raw").innerHTML = cards.raw.join("");
}

function listItems(values, limit = 99) {
  return (values || [])
    .slice(0, limit)
    .map((value) => `<li>${escapeHtml(typeof value === "object" ? value.objective || value.text || "" : value)}</li>`)
    .join("");
}

function renderReviewPreview(result) {
  const recommendation = result.recommendation || {};
  const scores = result.scorecard || [];
  const average = scores.length
    ? (scores.reduce((sum, item) => sum + Number(item.score || 0), 0) / scores.length).toFixed(1)
    : "";
  const bars = scores.map((item) => {
    const score = Number(item.score || 0);
    const tone = score <= 2 ? "low" : score === 3 ? "mid" : "";
    return `<li class="${tone}"><span>${escapeHtml(CRITERIA[item.criterion] || item.criterion)}</span>
      <span class="bar"><i style="width:${score * 20}%"></i></span><b>${score}/5</b></li>`;
  }).join("");
  const concerns = (result.major_concerns || []).slice(0, 4).map((item) => `<li>
      <strong><span class="tag ${escapeHtml(item.priority)}">${escapeHtml(item.priority)}</span>${escapeHtml(item.issue)}</strong>
      <small>${escapeHtml(item.suggested_fix || "")}</small></li>`).join("");
  const revisedSections = ((result.revision || {}).sections || [])
    .filter((section) => section.status === "revised" || section.status === "partly_revised").length;
  const counts = [
    [result.strengths?.length || 0, "Strengths"],
    [result.major_concerns?.length || 0, "Major concerns"],
    [result.minor_issues?.length || 0, "Minor issues"],
    [result.revision ? revisedSections : "-", "Sections revised"],
  ];
  $("#lesson-preview").innerHTML = `
    <div class="decision ${escapeHtml(recommendation.decision || "")}">
      <div><span class="overline">RECOMMENDATION</span>
        <strong>${escapeHtml(DECISIONS[recommendation.decision] || "Under review")}</strong>
        <p>${escapeHtml(recommendation.rationale || "")}</p></div>
      ${average ? `<div class="avg"><b>${average}</b><small>average of 5</small></div>` : ""}
    </div>
    <div class="preview-grid">
      <div class="panel"><h3>Scores</h3><ul class="scores">${bars || '<li class="empty">No scores.</li>'}</ul></div>
      <div class="panel"><h3>Main concerns</h3><ul class="concerns">${concerns || '<li class="empty">None.</li>'}</ul></div>
    </div>
    <div class="panel"><h3>At a glance</h3>
      <div class="counts">${counts.map(([value, label]) => `<div><strong>${value}</strong><small>${label}</small></div>`).join("")}</div>
    </div>`;
  $("#lesson-preview").classList.remove("hidden");
}

function renderPreview(result, job) {
  if (result && job && isReview(job)) {
    renderReviewPreview(result);
    return;
  }
  if (!result) {
    $("#lesson-preview").classList.add("hidden");
    return;
  }
  const overview = result.overview || {};
  const sections = result.lecture_sections || [];
  const parts = sections
    .map((section) => {
      const points = (section.content?.key_points || []).slice(0, 3);
      return `<div class="part">
        <div class="part-head"><strong>${escapeHtml(section.title)}</strong><span>${escapeHtml(section.minutes ?? "")} min</span></div>
        ${points.length ? `<ul>${listItems(points)}</ul>` : ""}
      </div>`;
    })
    .join("");
  const counts = [
    [result.mcqs?.length || 0, "Quiz questions"],
    [result.assignments?.length || 0, "Assignments"],
    [result.discussion_questions?.length || 0, "Discussion prompts"],
    [result.numerical_problems?.length || 0, "Practice problems"],
  ];
  $("#lesson-preview").innerHTML = `
    ${overview.lesson_purpose ? `<div class="panel"><h3>The lesson in one line</h3><p class="purpose">${escapeHtml(overview.lesson_purpose)}</p></div>` : ""}
    <div class="preview-grid">
      <div class="panel"><h3>Learning goals</h3><ol class="objective-list">${listItems(result.learning_objectives)}</ol></div>
      <div class="panel"><h3>Lesson plan</h3>${parts || '<p class="empty">No sections.</p>'}</div>
    </div>
    <div class="panel"><h3>Practice and assessment</h3>
      <div class="counts">${counts.map(([value, label]) => `<div><strong>${value}</strong><small>${label}</small></div>`).join("")}</div>
    </div>`;
  $("#lesson-preview").classList.remove("hidden");
}

function renderReview(job, elapsedSeconds) {
  const request = job.request || {};
  const result = job.result;
  $("#lesson-title").textContent = result?.title || request.manuscript_filename || "Your paper";
  $("#lesson-meta").textContent = [
    "Paper review",
    request.target_venue || "",
    request.discipline || "",
    job.started_at ? formatDate(job.started_at) : "",
  ].filter(Boolean).join(" · ");
  $("#lesson-kicker").textContent = (STATUS[job.status]?.label || "Queued").toUpperCase();
  $("#raw-data-title").textContent = "Advanced: review data (JSON)";
  renderSteps(job, false, false);
  renderDownloads(job, false);
  renderPreview(result, job);
  if (result) {
    $("#raw-data").classList.add("hidden");
  }
  if (job.status === "failed") {
    showNotice(job.error || "This paper could not be reviewed. Please try again.", "error");
  } else if (job.status === "artifact_failed") {
    showNotice(`The review was written, but the files could not be built. ${job.error || ""}`, "error");
  } else if (job.status === "completed" && job.warning) {
    showNotice(job.warning, "warning");
  } else if (job.status === "completed") {
    showNotice("Your review is ready. Highlighted [Author: ...] notes in the revised paper mark details only you can add.");
  } else if (job.status === "content_ready") {
    showNotice(`The review is written. Now revising the paper and building the files... (${elapsedSeconds}s)`);
  } else {
    showNotice(`Reading and reviewing the paper... (${elapsedSeconds}s). You can leave this page; the review keeps going and will appear in Paper reviews.`);
  }
}

function syncSection(review, picture = false, other = "") {
  const back = $('[data-page="lesson"] .back-link');
  const section = other || (picture ? "videos" : review ? "reviews" : "lessons");
  back.dataset.go = section;
  const videos = isStudent() ? "← My videos" : "← Picture videos";
  back.textContent = {
    videos, reviews: "← Paper reviews", lessons: "← My lessons", maths: "← Solve maths", grade: "← Grade answers",
  }[section];
  $$(".nav-item[data-go]").forEach((item) => {
    item.classList.toggle("active", item.dataset.go === section);
  });
}

function renderLesson(job, elapsedSeconds) {
  syncSection(isReview(job), isPicture(job), isEquation(job) ? "maths" : isGrading(job) ? "grade" : "");
  if (isEquation(job)) {
    renderEquation(job, elapsedSeconds);
    return;
  }
  if (isGrading(job)) {
    renderGrading(job, elapsedSeconds);
    return;
  }
  if (isPicture(job)) {
    renderPicture(job, elapsedSeconds);
    return;
  }
  if (isReview(job)) {
    renderReview(job, elapsedSeconds);
    return;
  }
  $("#raw-data-title").textContent = "Advanced: lesson data (JSON)";
  const request = job.request || {};
  const result = job.result;
  const videoRequested = Boolean(request.generate_video);
  const hasVideo = (job.artifacts || []).some((artifact) => artifact.type === "mp4");

  $("#lesson-title").textContent = result?.title || request.topic || "Your lesson";
  const level = request.difficulty ? `${request.difficulty.charAt(0).toUpperCase()}${request.difficulty.slice(1)}` : "";
  $("#lesson-meta").textContent = [
    request.course && request.course !== "General" ? request.course : "",
    request.language && request.language !== "English" ? request.language : "",
    request.duration_minutes ? `${request.duration_minutes} minutes` : "",
    level,
    job.started_at ? formatDate(job.started_at) : "",
  ].filter(Boolean).join(" · ");
  $("#lesson-kicker").textContent = (STATUS[job.status]?.label || "Lesson").toUpperCase();

  renderSteps(job, videoRequested, hasVideo);
  renderDownloads(job, videoRequested);
  renderPreview(result);
  if (result && (result.mcqs || []).length && !isStudent()) addLessonActions(job);

  if (result) {
    $("#raw-data").classList.add("hidden");
  }

  if (job.status === "failed") {
    showNotice(job.error || "This lesson could not be created. Please try again.", "error");
  } else if (job.status === "artifact_failed") {
    showNotice(`The lesson was written, but the files could not be built. ${job.error || ""}`, "error");
  } else if (job.status === "completed" && job.warning) {
    showNotice(job.warning, "warning");
  } else if (job.status === "completed") {
    showNotice("Your lesson is ready. Share the slides and video with students, and keep the guide for yourself.");
  } else if (job.status === "documents_ready") {
    showNotice("Your guide and slides are ready to download. The video is still being recorded.");
  } else {
    showNotice(`Working on it... (${elapsedSeconds}s). You can leave this page; the lesson keeps going and will appear in My lessons.`);
  }
}

// ---------------------------------------------------------------------------
// Phase 3 helpers
// ---------------------------------------------------------------------------

const LETTERS = "ABCDEF";

function takePendingJoin(clear = true) {
  let token = "";
  try {
    token = sessionStorage.getItem("pendingJoin") || "";
    if (clear) sessionStorage.removeItem("pendingJoin");
  } catch (_) { /* storage may be blocked */ }
  return token;
}

function setNotice(selector, message = "", tone = "") {
  const node = $(selector);
  if (!node) return;
  node.textContent = message;
  node.className = `${node.classList.contains("form-message") ? "form-message" : "notice"} ${tone}`.trim();
  node.classList.toggle("hidden", !message);
}

async function postForm(url, data) {
  const response = await fetch(url, { method: "POST", body: data });
  return parseApiResponse(response, url);
}

function formatMarks(value) {
  if (value === null || value === undefined || value === "") return "-";
  const number = Number(value);
  return Number.isInteger(number) ? String(number) : number.toFixed(1);
}

function formatTime(value) {
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? ""
    : date.toLocaleString("en", { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
}

function formatSeconds(seconds) {
  if (!seconds && seconds !== 0) return "";
  const minutes = Math.floor(seconds / 60);
  return minutes ? `${minutes}m ${seconds % 60}s` : `${seconds}s`;
}

// MathML from the server is already sanitised (only maths elements and escaped text).
function mathBlock(item) {
  if (!item) return "";
  if (item.mathml) return `<div class="math" title="${escapeHtml(item.plain || "")}">${item.mathml}</div>`;
  return `<div class="math plain">${escapeHtml(item.plain || item.latex || "")}</div>`;
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch (_) {
    const area = document.createElement("textarea");
    area.value = text;
    document.body.appendChild(area);
    area.select();
    const done = document.execCommand("copy");
    area.remove();
    return done;
  }
}

document.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-copy]");
  if (!button) return;
  const source = $(button.dataset.copy);
  const text = button.dataset.copyText || source?.value || source?.textContent || "";
  const label = button.textContent;
  button.textContent = (await copyText(text)) ? "Copied" : "Copy failed";
  setTimeout(() => { button.textContent = label; }, 1500);
});

function showQrOverlay(imageUrl, code, url) {
  $("#qr-overlay-image").src = imageUrl;
  $("#qr-overlay-code").textContent = code || "";
  $("#qr-overlay-url").textContent = url || "";
  $("#qr-overlay").classList.remove("hidden");
  $("#qr-overlay").requestFullscreen?.().catch(() => {});
}

function hideQrOverlay() {
  $("#qr-overlay").classList.add("hidden");
  if (document.fullscreenElement) document.exitFullscreen?.().catch(() => {});
}

$("#qr-overlay").addEventListener("click", hideQrOverlay);
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !$("#qr-overlay").classList.contains("hidden")) hideQrOverlay();
});

function wireDropZone(zone, input, onChange) {
  ["dragenter", "dragover"].forEach((type) => zone.addEventListener(type, (event) => {
    event.preventDefault();
    zone.classList.add("dragging");
  }));
  ["dragleave", "drop"].forEach((type) => zone.addEventListener(type, () => zone.classList.remove("dragging")));
  zone.addEventListener("drop", (event) => {
    event.preventDefault();
    if (event.dataTransfer?.files?.length) {
      input.files = event.dataTransfer.files;
      onChange();
    }
  });
  input.addEventListener("change", onChange);
}

// ---------------------------------------------------------------------------
// Solve maths: photo of handwritten maths -> clean equations and steps
// ---------------------------------------------------------------------------

function showMathsPreview(file) {
  const preview = $("#maths-preview");
  if (preview.dataset.url) URL.revokeObjectURL(preview.dataset.url);
  if (!file) {
    preview.classList.add("hidden");
    $("#maths-icon").classList.remove("hidden");
    $("#maths-label").textContent = "Take or choose a photo";
    return;
  }
  preview.dataset.url = URL.createObjectURL(file);
  preview.src = preview.dataset.url;
  preview.classList.remove("hidden");
  $("#maths-icon").classList.add("hidden");
  $("#maths-label").textContent = file.name;
}

wireDropZone($("#maths-drop"), $("#maths-file"), () => showMathsPreview($("#maths-file").files[0]));

async function refreshMaths() {
  try {
    const jobs = (await loadJobs()).filter(isEquation);
    $("#maths-list").innerHTML = jobs.length
      ? jobs.map(lessonRow).join("")
      : '<div class="empty"><span>Your explained photos will appear here.</span></div>';
  } catch (error) {
    $("#maths-list").innerHTML = `<p class="notice error">${escapeHtml(error.message)}</p>`;
  }
}

$("#maths-form").onsubmit = async (event) => {
  event.preventDefault();
  const file = $("#maths-file").files[0];
  if (!file) {
    alert("Choose a photo first.");
    return;
  }
  const button = $("#submit-maths");
  button.disabled = true;
  button.querySelector("span").textContent = "Uploading...";
  try {
    const data = new FormData();
    data.append("image", file);
    data.append("prompt", $("#maths-prompt").value.trim());
    data.append("language", $("#maths-language").value.trim() || "English");
    const queued = await postForm("/api/agents/equation", data);
    rememberLanguage($("#maths-language").value.trim() || "English");
    event.target.reset();
    $("#maths-language").value = localStorage.getItem("language") || "English";
    showMathsPreview(null);
    go(`#/lesson/${queued.job_id}`);
  } catch (error) {
    alert(error.message);
  } finally {
    button.disabled = false;
    button.querySelector("span").textContent = "Explain it";
  }
};

const VERDICTS = {
  correct: ["Your working is correct", "ready"],
  has_mistakes: ["There are mistakes in the working", "failed"],
  incomplete: ["The working is not finished", "working"],
};

function renderEquation(job, elapsedSeconds) {
  const request = job.request || {};
  const result = job.result;
  $("#lesson-title").textContent = result?.title || request.prompt || "Your maths photo";
  $("#lesson-meta").textContent = [
    result?.subject || "", result?.kind || "",
    request.language && request.language !== "English" ? request.language : "",
    job.started_at ? formatDate(job.started_at) : "",
  ].filter(Boolean).join(" · ");
  $("#lesson-kicker").textContent = job.status === "completed" ? "EXPLAINED" : "WORKING";
  $("#raw-data").classList.add("hidden");
  $("#downloads").classList.add("hidden");
  renderSteps(job, false, false);
  if (job.status === "failed") {
    showNotice(job.error || "This photo could not be read. Try a clearer, closer photo.", "error");
  } else if (job.status === "completed" && job.warning) {
    showNotice(job.warning, "warning");
  } else if (job.status === "completed") {
    $("#lesson-message").classList.add("hidden");
  } else {
    showNotice(`Reading your photo... (${elapsedSeconds}s)`);
  }
  if (!result) {
    $("#lesson-preview").classList.add("hidden");
    return;
  }
  const check = result.work_check || {};
  const verdict = VERDICTS[check.verdict];
  const mistakes = (check.mistakes || []).map((item) => `<li><strong>${escapeHtml(item.where)}</strong>
      <span>${escapeHtml(item.issue)}</span><small>Fix: ${escapeHtml(item.fix)}</small></li>`).join("");
  const steps = (result.steps || []).map((step, index) => `<li>
      <div class="step-head"><b>${index + 1}</b><strong>${escapeHtml(step.heading)}</strong></div>
      <p>${escapeHtml(step.explanation)}</p>${mathBlock(step)}</li>`).join("");
  const practice = (result.practice || []).map((item) => `<li>${mathBlock(item)}
      <details><summary>Show answer</summary><span>${escapeHtml(item.answer)}</span></details></li>`).join("");
  const imageId = request.image_document_id;
  $("#lesson-preview").innerHTML = `
    <div class="maths-top">
      <div class="panel">
        <h3>What the photo says</h3>
        ${imageId ? `<img class="maths-photo" src="/api/images/${encodeURIComponent(imageId)}" alt="Your photo">` : ""}
        <div class="transcription">${(result.transcription || []).map(mathBlock).join("")}</div>
        <button class="text-button" type="button" data-copy="#maths-latex">Copy as LaTeX</button>
        <textarea id="maths-latex" class="visually-hidden" readonly>${escapeHtml((result.transcription || []).map((line) => line.latex).join("\n"))}</textarea>
      </div>
      <div class="panel answer-panel">
        <span class="overline">ANSWER</span>
        ${mathBlock(result.final_answer)}
        <p>${escapeHtml(result.final_answer?.explanation || "")}</p>
        ${verdict && check.has_student_work ? `<div class="verdict ${verdict[1]}"><strong>${verdict[0]}</strong><span>${escapeHtml(check.summary || "")}</span></div>` : ""}
        ${mistakes ? `<ul class="mistakes">${mistakes}</ul>` : ""}
      </div>
    </div>
    <div class="panel">
      <h3>${escapeHtml(result.task || "Step by step")}</h3>
      ${result.intro ? `<p class="purpose">${escapeHtml(result.intro)}</p>` : ""}
      <ol class="worked-steps">${steps}</ol>
    </div>
    <div class="preview-grid">
      <div class="panel"><h3>Remember</h3><ul class="plain-list">${(result.key_ideas || []).map((idea) => `<li>${escapeHtml(idea)}</li>`).join("")}</ul></div>
      <div class="panel"><h3>Try these</h3><ol class="practice">${practice}</ol></div>
    </div>`;
  $("#lesson-preview").classList.remove("hidden");
}

// ---------------------------------------------------------------------------
// Grade answers (uploaded answer sheets) and the grading result page
// ---------------------------------------------------------------------------

function syncGradeFiles() {
  const files = [...$("#grade-files").files];
  $("#grade-label").textContent = files.length
    ? `${files.length} file${files.length === 1 ? "" : "s"} chosen`
    : "Choose answer files or drag them here";
  const students = new Set(files.map((file) => file.name.replace(/\.[^.]+$/, "")
    .replace(/[_\-.]+/g, " ").replace(/\s+(page|pg|p)\s*\d+$/i, "").trim().toLowerCase()));
  $("#grade-file-list").innerHTML = files.length
    ? `<li class="chip-note">${students.size} student${students.size === 1 ? "" : "s"}</li>`
      + files.slice(0, 40).map((file) => `<li>${escapeHtml(file.name)}</li>`).join("")
    : "";
}

wireDropZone($("#grade-drop"), $("#grade-files"), syncGradeFiles);

async function refreshGrade() {
  try {
    const jobs = (await loadJobs()).filter(isGrading);
    $("#grade-list").innerHTML = jobs.length
      ? jobs.map(lessonRow).join("")
      : '<div class="empty"><span>Marked batches will appear here.</span></div>';
  } catch (error) {
    $("#grade-list").innerHTML = `<p class="notice error">${escapeHtml(error.message)}</p>`;
  }
}

$("#grade-form").onsubmit = async (event) => {
  event.preventDefault();
  const files = [...$("#grade-files").files];
  if (!files.length) {
    alert("Add the students' answer files first.");
    return;
  }
  const button = $("#submit-grade");
  button.disabled = true;
  button.querySelector("span").textContent = "Uploading...";
  try {
    const data = new FormData();
    data.append("title", $("#grade-title").value.trim());
    data.append("question", $("#grade-question").value.trim());
    data.append("model_answer", $("#grade-model").value.trim());
    data.append("rubric", $("#grade-rubric").value.trim());
    data.append("max_marks", $("#grade-marks").value);
    data.append("language", $("#grade-language").value.trim() || "English");
    files.forEach((file) => data.append("files", file));
    const queued = await postForm("/api/agents/grading", data);
    event.target.reset();
    syncGradeFiles();
    go(`#/lesson/${queued.job_id}`);
  } catch (error) {
    alert(error.message);
  } finally {
    button.disabled = false;
    button.querySelector("span").textContent = "Mark the answers";
  }
};

function gradeDetails(grade) {
  const criteria = (grade.criteria || []).map((item) => `<li><span>${escapeHtml(item.criterion)}</span>
      <b>${formatMarks(item.marks)} / ${formatMarks(item.max_marks)}</b>${item.comment ? `<small>${escapeHtml(item.comment)}</small>` : ""}</li>`).join("");
  const points = (title, values) => (values || []).length
    ? `<div><strong>${title}</strong><ul>${values.map((value) => `<li>${escapeHtml(value)}</li>`).join("")}</ul></div>` : "";
  return `${grade.feedback ? `<p>${escapeHtml(grade.feedback)}</p>` : ""}
    <div class="grade-points">${points("Strengths", grade.strengths)}${points("To improve", grade.improvements)}</div>
    ${criteria ? `<ul class="criteria">${criteria}</ul>` : ""}
    ${grade.transcription ? `<details class="transcript"><summary>Answer as read by AI</summary><pre>${escapeHtml(grade.transcription)}</pre></details>` : ""}`;
}

function renderGrading(job, elapsedSeconds) {
  const request = job.request || {};
  const result = job.result;
  $("#lesson-title").textContent = request.title || "Graded answers";
  $("#lesson-meta").textContent = [
    request.course || "",
    `${request.answer_count || "?"} student${request.answer_count === 1 ? "" : "s"}`,
    `out of ${request.max_marks || result?.max_marks || ""} marks`,
    job.started_at ? formatDate(job.started_at) : "",
  ].filter(Boolean).join(" · ");
  $("#lesson-kicker").textContent = (STATUS[job.status]?.label || "Queued").toUpperCase();
  $("#raw-data").classList.add("hidden");
  renderSteps(job, false, false);

  const files = (job.artifacts || []).map((artifact) => {
    const label = artifact.type === "csv" ? ["Marks sheet", "CSV for Excel or Google Sheets"] : ["Feedback sheets", "Word, one page per student"];
    return `<a class="download" href="/api/artifacts/${escapeHtml(artifact.id)}" download>
      <span class="file-badge ${escapeHtml(artifact.type)}">${escapeHtml(artifact.type.toUpperCase())}</span>
      <span><strong>${label[0]}</strong><small>${escapeHtml([label[1], formatSize(artifact.size_bytes)].filter(Boolean).join(" · "))}</small></span>
      <span class="get">Download ↓</span></a>`;
  });
  $("#downloads-teacher-title").textContent = "Files";
  $("#downloads-students-title").textContent = "";
  $("#downloads-teacher").innerHTML = files.join("");
  $("#downloads-students").innerHTML = request.assignment_id
    ? `<a class="secondary-button" href="#/assignment/${escapeHtml(request.assignment_id)}">Open the assignment to check and release marks</a>` : "";
  $("#downloads-raw").innerHTML = "";
  $("#downloads").classList.toggle("hidden", !files.length);

  if (job.status === "failed") showNotice(job.error || "The answers could not be marked.", "error");
  else if (job.status === "artifact_failed") showNotice(job.error || "The report files could not be made.", "error");
  else if (job.status === "completed" && job.warning) showNotice(job.warning, "warning");
  else if (job.status === "completed") showNotice("Marking is done. These are AI suggestions: check them before sharing marks.");
  else if (job.status === "content_ready") showNotice(`The marks are ready. Making the report files... (${elapsedSeconds}s)`);
  else showNotice(`Marking ${request.answer_count === 1 ? "1 answer" : `${request.answer_count || ""} answers`}... (${elapsedSeconds}s). You can leave this page; marking continues.`);

  if (!result) {
    $("#lesson-preview").classList.add("hidden");
    return;
  }
  const summary = result.summary || {};
  const rows = (result.grades || []).map((grade) => `<details class="grade-row ${grade.needs_review ? "flagged" : ""}">
      <summary><strong>${escapeHtml(grade.student)}</strong>
        <span class="marks">${formatMarks(grade.marks)} / ${formatMarks(grade.max_marks)}</span>
        <span class="bar"><i style="width:${Math.max(0, Math.min(100, grade.percent || 0))}%"></i></span>
        ${grade.needs_review ? `<span class="pill working" title="${escapeHtml(grade.review_reason || "")}">Check</span>` : '<span></span>'}
      </summary>
      ${grade.review_reason ? `<p class="notice warning">${escapeHtml(grade.review_reason)}</p>` : ""}
      ${gradeDetails(grade)}
    </details>`).join("");
  const scheme = result.scheme || {};
  const schemeText = scheme.teacher_rubric
    ? `<p>${escapeHtml(scheme.teacher_rubric)}</p>`
    : `<ul class="criteria">${(scheme.criteria || []).map((item) => `<li><span>${escapeHtml(item.criterion)}</span><b>${formatMarks(item.max_marks)}</b><small>${escapeHtml(item.what_earns_marks || "")}</small></li>`).join("")}</ul>`;
  $("#lesson-preview").innerHTML = `
    <div class="panel"><div class="counts">
      <div><strong>${summary.graded ?? 0}</strong><small>Marked</small></div>
      <div><strong>${formatMarks(summary.average)}</strong><small>Average of ${formatMarks(summary.max_marks)}</small></div>
      <div><strong>${formatMarks(summary.highest)}</strong><small>Highest</small></div>
      <div><strong>${summary.needs_review ?? 0}</strong><small>To check</small></div>
    </div></div>
    <div class="panel"><h3>Students</h3><div class="grade-rows">${rows}</div></div>
    <details class="panel scheme"><summary><h3>Marking scheme used</h3></summary>${schemeText}</details>`;
  $("#lesson-preview").classList.remove("hidden");
}

// ---------------------------------------------------------------------------
// Classes and share links
// ---------------------------------------------------------------------------

async function refreshClasses() {
  setNotice("#join-message");
  try {
    const classes = await api("/api/classes");
    $("#class-list").innerHTML = classes.length ? classes.map((item) => `
      <button class="class-card ${item.is_archived ? "archived" : ""}" data-go="#/class/${escapeHtml(item.id)}">
        <span class="overline">${escapeHtml(item.subject || "CLASS")}</span>
        <strong>${escapeHtml(item.name)}</strong>
        <small>${item.members} student${item.members === 1 ? "" : "s"}${item.join_code ? ` · code ${escapeHtml(item.join_code)}` : ""}${item.is_archived ? " · archived" : ""}</small>
        ${isStudent() ? `<small>${escapeHtml(item.teacher)}</small>` : ""}
      </button>`).join("")
      : `<div class="empty panel"><strong>No classes yet</strong><span>${isStudent()
        ? "Ask your teacher for the class link, QR code or join code."
        : "Create a class above, then share its link or QR code with your students."}</span></div>`;
  } catch (error) {
    $("#class-list").innerHTML = `<p class="notice error">${escapeHtml(error.message)}</p>`;
  }
}

$("#class-create-form").onsubmit = async (event) => {
  event.preventDefault();
  try {
    const created = await api("/api/classes", {
      method: "POST",
      body: JSON.stringify({ name: $("#class-name").value.trim(), subject: $("#class-subject").value.trim() }),
    });
    event.target.reset();
    go(`#/class/${created.id}`);
  } catch (error) {
    alert(error.message);
  }
};

$("#class-join-form").onsubmit = async (event) => {
  event.preventDefault();
  setNotice("#join-message", "Joining...");
  try {
    const joined = await api("/api/classes/join", {
      method: "POST",
      body: JSON.stringify({ code: $("#join-code").value.trim(), display_name: $("#join-name").value.trim() }),
    });
    event.target.reset();
    go(`#/class/${joined.id}`);
  } catch (error) {
    setNotice("#join-message", error.message, "error");
  }
};

async function openJoin(token) {
  $("#join-title").textContent = "Joining...";
  $("#join-meta").textContent = "";
  $("#join-confirm-form").classList.add("hidden");
  setNotice("#join-confirm-message");
  if (!isStudent()) {
    takePendingJoin(true);
    $("#join-title").textContent = "This link is for students";
    $("#join-meta").textContent = "You are signed in as a teacher. Sign out, choose Student, and sign in to join a class.";
    return;
  }
  try {
    const info = await api(`/api/classes/lookup/${encodeURIComponent(token)}`);
    $("#join-title").textContent = info.name;
    $("#join-meta").textContent = [info.subject, `Teacher: ${info.teacher}`].filter(Boolean).join(" · ");
    if (info.already_member) {
      takePendingJoin(true);
      setNotice("#join-confirm-message", "You are already in this class.");
      setTimeout(() => go(`#/class/${info.id}`), 900);
      return;
    }
    if (!info.joining_open) {
      setNotice("#join-confirm-message", "This class is not accepting new students right now. Ask your teacher.", "error");
      return;
    }
    $("#join-confirm-form").classList.remove("hidden");
    $("#join-confirm-form").dataset.token = token;
    $("#join-confirm-name").focus();
  } catch (error) {
    takePendingJoin(true);
    $("#join-title").textContent = "Link not valid";
    setNotice("#join-confirm-message", error.message, "error");
  }
}

$("#join-confirm-form").onsubmit = async (event) => {
  event.preventDefault();
  try {
    const joined = await api("/api/classes/join", {
      method: "POST",
      body: JSON.stringify({ code: event.target.dataset.token, display_name: $("#join-confirm-name").value.trim() }),
    });
    takePendingJoin(true);
    go(`#/class/${joined.id}`);
  } catch (error) {
    setNotice("#join-confirm-message", error.message, "error");
  }
};

const SHARE_KIND = { lesson: ["Lesson", "▤"], video: ["Picture video", "▷"], quiz: ["Live quiz", "▦"] };

function shareFiles(files) {
  return (files || []).map((file) => {
    const href = `/api/artifacts/${encodeURIComponent(file.id)}`;
    if (file.type === "mp4") {
      return `<video controls playsinline preload="metadata" src="${href}?inline=true"></video>
        <a class="text-button" href="${href}" download>Download video</a>`;
    }
    return `<a class="download compact" href="${href}" download><span class="file-badge ${escapeHtml(file.type)}">${escapeHtml(file.type.toUpperCase())}</span>
      <span><strong>${file.type === "pptx" ? "Slides" : escapeHtml(file.filename)}</strong><small>${formatSize(file.size_bytes)}</small></span><span class="get">↓</span></a>`;
  }).join("");
}

function quizShareBody(quiz, staff) {
  if (!quiz || quiz.missing) return "<small>This quiz was deleted.</small>";
  const status = { open: ["Open now", "ready"], closed: ["Closed", "failed"], draft: ["Not opened yet", "working"] }[quiz.status] || ["", ""];
  const score = quiz.my_score ? `<small>Your score: ${quiz.my_score.score} / ${quiz.my_score.total}</small>` : "";
  const action = staff
    ? ""
    : quiz.status === "open" && !quiz.my_score
      ? `<a class="primary-button inline" href="${escapeHtml(quiz.play_url)}" target="_blank" rel="noopener">Take the quiz →</a>`
      : "";
  return `<div class="quiz-share"><span class="pill ${status[1]}">${status[0]}</span><small>${quiz.question_count} questions · code ${escapeHtml(quiz.code)}</small>${score}${action}</div>`;
}

function renderShares(shares, staff) {
  const visible = shares.filter((share) => share && share.kind);
  if (!visible.length) {
    return `<div class="empty"><span>${staff ? "Nothing shared yet. Choose a lesson, video or quiz above." : "Nothing shared yet."}</span></div>`;
  }
  return visible.map((share) => {
    const [label, icon] = SHARE_KIND[share.kind] || ["", "•"];
    const open = staff
      ? share.kind === "quiz" ? `#/quiz/${share.ref_id}` : `#/lesson/${share.ref_id}`
      : "";
    return `<article class="share-item">
      <span class="row-icon review">${icon}</span>
      <div class="share-main">
        <div class="share-top"><span><small>${label} · ${formatDate(share.created_at)}</small>
          ${open ? `<a href="${escapeHtml(open)}"><strong>${escapeHtml(share.title)}</strong></a>` : `<strong>${escapeHtml(share.title)}</strong>`}</span>
          ${staff ? `<button class="text-button danger" type="button" data-unshare="${escapeHtml(share.id)}">Remove</button>` : ""}</div>
        ${share.note ? `<p class="share-note">${escapeHtml(share.note)}</p>` : ""}
        ${share.kind === "quiz" ? quizShareBody(share.quiz, staff) : `<div class="share-files">${shareFiles(share.files)}</div>`}
      </div>
    </article>`;
  }).join("");
}

function renderClassAssignments(classroom, staff) {
  const items = classroom.assignments || [];
  if (!items.length) {
    return `<div class="empty"><span>${staff ? "No assignments yet." : "No assignments yet."}</span></div>`;
  }
  return items.map((item) => {
    let pill;
    if (staff) {
      pill = [`${item.submissions} submitted${item.graded ? ` · ${item.graded} marked` : ""}`, item.grades_released ? "ready" : "working"];
    } else if (item.grade) {
      pill = [`${formatMarks(item.grade.marks)} / ${item.max_marks}`, "ready"];
    } else {
      pill = item.submitted ? ["Submitted", "ready"] : item.accepting ? ["To do", "working"] : ["Closed", "failed"];
    }
    return `<button class="lesson-row" data-go="#/assignment/${escapeHtml(item.id)}">
      <span class="row-icon">✎</span>
      <span><strong>${escapeHtml(item.title)}</strong><small>${item.max_marks} marks · ${formatDate(item.created_at)}</small></span>
      <span class="pill ${pill[1]}">${escapeHtml(pill[0])}</span><span class="chev">›</span></button>`;
  }).join("");
}

async function shareOptions() {
  const [jobs, quizzes] = await Promise.all([loadJobs(), api("/api/quizzes")]);
  const ready = jobs.filter((job) => job.status === "completed");
  const group = (label, items) => items.length ? `<optgroup label="${label}">${items.join("")}</optgroup>` : "";
  return `<option value="">Choose a lesson, picture video or quiz...</option>
    ${group("Lessons", ready.filter(isLesson).map((job) => `<option value="lesson:${escapeHtml(job.id)}">${escapeHtml(job.title)}</option>`))}
    ${group("Picture videos", ready.filter(isPicture).map((job) => `<option value="video:${escapeHtml(job.id)}">${escapeHtml(job.title)}</option>`))}
    ${group("Live quizzes", quizzes.map((quiz) => `<option value="quiz:${escapeHtml(quiz.id)}">${escapeHtml(quiz.title)} (${quiz.status})</option>`))}`;
}

async function openClass(classId) {
  const token = state.pollToken;
  setNotice("#class-message");
  $("#class-title").textContent = "Loading...";
  try {
    const classroom = await api(`/api/classes/${encodeURIComponent(classId)}`);
    if (token !== state.pollToken) return;
    state.classroom = classroom;
    const staff = !isStudent();
    $("#class-title").textContent = classroom.name;
    $("#class-kicker").textContent = classroom.is_archived ? "ARCHIVED CLASS" : (classroom.subject || "CLASS").toUpperCase();
    $("#class-meta").textContent = [
      `${classroom.members} student${classroom.members === 1 ? "" : "s"}`,
      staff ? "" : `Teacher: ${classroom.teacher}`,
    ].filter(Boolean).join(" · ");
    $("#class-shares").innerHTML = renderShares(classroom.shares || [], staff);
    $("#class-assignments").innerHTML = renderClassAssignments(classroom, staff);
    if (!staff) return;
    $("#class-archive").textContent = classroom.is_archived ? "Restore" : "Archive";
    $("#class-code").textContent = classroom.join_code;
    $("#class-link").value = classroom.share_url;
    $("#class-joining").checked = classroom.joining_open;
    $("#class-qr").src = `/api/classes/${encodeURIComponent(classId)}/qr.png?v=${encodeURIComponent(classroom.join_code)}`;
    $("#class-member-count").textContent = `${classroom.member_list.length}`;
    $("#class-members").innerHTML = classroom.member_list.length
      ? classroom.member_list.map((member) => `<div class="member">
          <span class="user-avatar small">${escapeHtml((member.name || member.email).charAt(0).toUpperCase())}</span>
          <span><strong>${escapeHtml(member.name || member.email)}</strong><small>${escapeHtml(member.email)} · joined ${formatDate(member.joined_at)}</small></span>
          <button class="text-button danger" type="button" data-remove-member="${escapeHtml(member.id)}">Remove</button></div>`).join("")
      : '<div class="empty"><span>No students yet. Share the link or show the QR code.</span></div>';
    if (localStorage.getItem("language")) $("#as-language").value = localStorage.getItem("language");
    $("#share-item").innerHTML = await shareOptions();
  } catch (error) {
    $("#class-title").textContent = "Class";
    setNotice("#class-message", error.message, "error");
  }
}

async function classAction(request, after = () => openClass(state.classroom.id)) {
  try {
    await request();
    await after();
  } catch (error) {
    setNotice("#class-message", error.message, "error");
  }
}

$("#class-joining").addEventListener("change", () => classAction(() => api(`/api/classes/${state.classroom.id}`, {
  method: "PATCH", body: JSON.stringify({ joining_open: $("#class-joining").checked }),
})));
$("#class-new-link").onclick = () => {
  if (!confirm("Make a new link and join code? The old link and code will stop working. Students already in the class stay in it.")) return;
  classAction(() => api(`/api/classes/${state.classroom.id}/new-link`, { method: "POST" }));
};
$("#class-archive").onclick = () => {
  const archive = !state.classroom.is_archived;
  if (archive && !confirm("Archive this class? Students will no longer see it. You can restore it later.")) return;
  classAction(
    () => api(`/api/classes/${state.classroom.id}`, { method: "PATCH", body: JSON.stringify({ is_archived: archive }) }),
    () => (archive ? go("classes") : openClass(state.classroom.id)),
  );
};
$("#class-leave").onclick = () => {
  if (!confirm("Leave this class? You can join again with the link or code.")) return;
  classAction(() => api(`/api/classes/${state.classroom.id}/leave`, { method: "POST" }), () => go("classes"));
};
$("#class-fullscreen").onclick = () => showQrOverlay($("#class-qr").src, state.classroom.join_code, state.classroom.share_url);

$("#class-members").addEventListener("click", (event) => {
  const button = event.target.closest("[data-remove-member]");
  if (!button || !confirm("Remove this student from the class?")) return;
  classAction(() => api(`/api/classes/${state.classroom.id}/members/${button.dataset.removeMember}`, { method: "DELETE" }));
});
$("#class-shares").addEventListener("click", (event) => {
  const button = event.target.closest("[data-unshare]");
  if (!button || !confirm("Stop sharing this with the class?")) return;
  classAction(() => api(`/api/classes/${state.classroom.id}/shares/${button.dataset.unshare}`, { method: "DELETE" }));
});

$("#class-share-form").onsubmit = async (event) => {
  event.preventDefault();
  const [kind, refId] = ($("#share-item").value || "").split(":");
  if (!kind) {
    alert("Choose what to share first.");
    return;
  }
  await classAction(() => api(`/api/classes/${state.classroom.id}/shares`, {
    method: "POST", body: JSON.stringify({ kind, ref_id: refId, note: $("#share-note").value.trim() }),
  }));
  $("#share-note").value = "";
};

$("#assignment-form").onsubmit = async (event) => {
  event.preventDefault();
  try {
    const created = await api(`/api/classes/${state.classroom.id}/assignments`, {
      method: "POST",
      body: JSON.stringify({
        title: $("#as-title").value.trim(),
        question: $("#as-question").value.trim(),
        model_answer: $("#as-model").value.trim(),
        rubric: $("#as-rubric").value.trim(),
        max_marks: +$("#as-marks").value,
        language: $("#as-language").value.trim() || "English",
      }),
    });
    event.target.reset();
    $("#assignment-details").open = false;
    go(`#/assignment/${created.id}`);
  } catch (error) {
    alert(error.message);
  }
};

// ---------------------------------------------------------------------------
// Assignments: students submit; teachers mark with AI, adjust and release
// ---------------------------------------------------------------------------

function syncSubmissionFiles() {
  const files = [...$("#submission-files").files];
  $("#submission-label").textContent = files.length
    ? files.map((file) => file.name).join(", ")
    : "Add photos of your written answer";
}
wireDropZone($("#submission-drop"), $("#submission-files"), syncSubmissionFiles);

function studentGradeCard(grade, maxMarks) {
  if (!grade) return "";
  return `<div class="panel grade-card"><span class="overline">YOUR MARKS</span>
    <div class="grade-score"><b>${formatMarks(grade.marks)}</b><span>/ ${maxMarks}</span></div>
    ${gradeDetails(grade)}</div>`;
}

async function openAssignment(assignmentId) {
  const token = state.pollToken;
  setNotice("#assignment-message");
  try {
    const item = await api(`/api/assignments/${encodeURIComponent(assignmentId)}`);
    if (token !== state.pollToken) return;
    state.assignment = item;
    $("#assignment-back").dataset.go = `#/class/${item.class_id}`;
    $("#assignment-back").textContent = `← ${item.class_name}`;
    $("#assignment-title").textContent = item.title;
    $("#assignment-question").textContent = item.question;
    if (isStudent()) {
      renderStudentAssignment(item);
      return;
    }
    renderStaffAssignment(item);
    const job = item.latest_grading_job;
    if (job && !TERMINAL.includes(job.status)) {
      setNotice("#assignment-message", "AI is marking the answers. This page updates when it is done.");
      await sleep(3000);
      if (token === state.pollToken) openAssignment(assignmentId);
    }
  } catch (error) {
    setNotice("#assignment-message", error.message, "error");
  }
}

function renderStudentAssignment(item) {
  $("#assignment-meta").textContent = `${item.max_marks} marks · ${item.accepting ? "accepting answers" : "closed"}`;
  $("#assignment-grade").innerHTML = studentGradeCard(item.grade, item.max_marks);
  const mine = item.my_submission;
  $("#submission-text").value = mine?.text || "";
  $("#submission-files").value = "";
  syncSubmissionFiles();
  $("#submission-current").innerHTML = mine
    ? `Submitted ${formatTime(mine.submitted_at)}${mine.files.length ? ` with ${mine.files.map((file) => `<a href="/api/submissions/${escapeHtml(mine.id)}/files/${file.index}" target="_blank" rel="noopener">${escapeHtml(file.name)}</a>`).join(", ")}` : ""}.`
    : "";
  $("#submission-form").classList.toggle("hidden", !item.accepting && !mine);
  $("#submission-form").querySelectorAll("textarea, input, button").forEach((field) => { field.disabled = !item.accepting; });
  if (!item.accepting) setNotice("#assignment-message", "This assignment is closed.", "warning");
}

$("#submission-form").onsubmit = async (event) => {
  event.preventDefault();
  const button = $("#submit-answer");
  button.disabled = true;
  button.querySelector("span").textContent = "Uploading...";
  try {
    const data = new FormData();
    data.append("text", $("#submission-text").value.trim());
    [...$("#submission-files").files].forEach((file) => data.append("files", file));
    await postForm(`/api/assignments/${state.assignment.id}/submit`, data);
    await openAssignment(state.assignment.id);
    setNotice("#assignment-message", "Your answer was submitted. You can submit again to replace it until the teacher closes the assignment.");
  } catch (error) {
    setNotice("#assignment-message", error.message, "error");
  } finally {
    button.disabled = false;
    button.querySelector("span").textContent = "Submit answer";
  }
};

function renderStaffAssignment(item) {
  const marked = item.submissions.filter((submission) => submission.grade).length;
  $("#assignment-meta").textContent = `${item.class_name} · ${item.max_marks} marks · ${item.language}`;
  $("#assignment-count").textContent = `${item.submissions.length} of ${item.members} submitted · ${marked} marked`;
  const running = item.latest_grading_job && !TERMINAL.includes(item.latest_grading_job.status);
  $("#assignment-actions").innerHTML = `
    <button class="secondary-button" type="button" data-assignment="accepting">${item.accepting ? "Stop accepting answers" : "Accept answers again"}</button>
    <button class="secondary-button" type="button" data-assignment="release" ${marked ? "" : "disabled"}>${item.grades_released ? "Hide marks from students" : "Release marks to students"}</button>
    <button class="primary-button inline" type="button" data-assignment="grade" ${item.submissions.length && !running ? "" : "disabled"}>${running ? "Marking..." : marked ? "Mark again with AI" : "Mark all with AI"}</button>`;
  $("#assignment-missing").textContent = item.not_submitted.length ? `Not submitted yet: ${item.not_submitted.join(", ")}` : "";
  $("#submission-table").innerHTML = item.submissions.length ? item.submissions.map((submission) => {
    const grade = submission.grade;
    const files = submission.files.map((file) => `<a href="/api/submissions/${escapeHtml(submission.id)}/files/${file.index}" target="_blank" rel="noopener">${escapeHtml(file.name)}</a>`).join(" · ");
    return `<details class="grade-row ${grade?.needs_review ? "flagged" : ""}">
      <summary><strong>${escapeHtml(submission.name || submission.email)}</strong>
        <span class="marks">${grade ? `${formatMarks(grade.marks)} / ${item.max_marks}` : "Not marked"}</span>
        <span class="bar"><i style="width:${grade ? Math.max(0, Math.min(100, grade.percent || 0)) : 0}%"></i></span>
        ${grade?.teacher_edited ? '<span class="pill ready">Your marks</span>' : grade?.needs_review ? '<span class="pill working">Check</span>' : "<span></span>"}
      </summary>
      <p class="field-hint">${escapeHtml(submission.email)} · submitted ${formatTime(submission.submitted_at)}${files ? ` · ${files}` : ""}</p>
      ${submission.text ? `<div class="answer-text">${escapeHtml(submission.text)}</div>` : ""}
      ${grade?.review_reason && !grade.teacher_edited ? `<p class="notice warning">${escapeHtml(grade.review_reason)}</p>` : ""}
      ${grade ? gradeDetails(grade) : ""}
      <form class="grade-edit" data-submission="${escapeHtml(submission.id)}">
        <label class="field">Marks <input type="number" name="marks" min="0" max="${item.max_marks}" step="0.5" value="${grade ? grade.marks : ""}" required></label>
        <label class="field">Feedback to the student <textarea name="feedback" maxlength="4000">${escapeHtml(grade?.feedback || "")}</textarea></label>
        <button class="secondary-button" type="submit">Save my marks</button>
      </form>
    </details>`;
  }).join("") : '<div class="empty"><span>No answers yet. Students submit from the class page.</span></div>';
}

$("#assignment-actions").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-assignment]");
  if (!button) return;
  const item = state.assignment;
  try {
    if (button.dataset.assignment === "grade") {
      button.disabled = true;
      await api(`/api/assignments/${item.id}/grade`, { method: "POST" });
    } else if (button.dataset.assignment === "release") {
      await api(`/api/assignments/${item.id}`, { method: "PATCH", body: JSON.stringify({ grades_released: !item.grades_released }) });
    } else {
      await api(`/api/assignments/${item.id}`, { method: "PATCH", body: JSON.stringify({ accepting: !item.accepting }) });
    }
    await openAssignment(item.id);
  } catch (error) {
    setNotice("#assignment-message", error.message, "error");
  }
});

$("#submission-table").addEventListener("submit", async (event) => {
  const form = event.target.closest(".grade-edit");
  if (!form) return;
  event.preventDefault();
  try {
    await api(`/api/submissions/${form.dataset.submission}/grade`, {
      method: "PUT",
      body: JSON.stringify({ marks: Number(form.marks.value), feedback: form.feedback.value.trim() }),
    });
    await openAssignment(state.assignment.id);
    setNotice("#assignment-message", "Marks saved. They are kept even if you mark again with AI.");
  } catch (error) {
    setNotice("#assignment-message", error.message, "error");
  }
});

// ---------------------------------------------------------------------------
// Live QR quizzes
// ---------------------------------------------------------------------------

function quizSource() {
  return $('input[name="quiz-source"]:checked').value;
}

function syncQuizSource() {
  $$(".quiz-source").forEach((block) => block.classList.toggle("hidden", block.dataset.source !== quizSource()));
  $("#quiz-count").closest(".field").classList.toggle("hidden", quizSource() === "manual");
}
$$('input[name="quiz-source"]').forEach((input) => input.addEventListener("change", syncQuizSource));

const QUIZ_STATUS = { draft: ["Draft", "working"], open: ["Open", "ready"], closed: ["Closed", "failed"] };

async function refreshQuizzes() {
  syncQuizSource();
  try {
    const [quizzes, jobs, classes] = await Promise.all([api("/api/quizzes"), loadJobs(), api("/api/classes")]);
    const lessons = jobs.filter((job) => isLesson(job) && job.status === "completed");
    $("#quiz-lesson").innerHTML = lessons.length
      ? lessons.map((job) => `<option value="${escapeHtml(job.id)}">${escapeHtml(job.title)}</option>`).join("")
      : '<option value="">No finished lessons yet</option>';
    $("#quiz-class").innerHTML = '<option value="">No class</option>'
      + classes.filter((item) => !item.is_archived).map((item) => `<option value="${escapeHtml(item.id)}">${escapeHtml(item.name)}</option>`).join("");
    if (localStorage.getItem("language")) $("#quiz-language").value = localStorage.getItem("language");
    $("#quiz-list").innerHTML = quizzes.length ? quizzes.map((quiz) => {
      const status = QUIZ_STATUS[quiz.status] || ["", ""];
      return `<button class="lesson-row" data-go="#/quiz/${escapeHtml(quiz.id)}">
        <span class="row-icon review">▦</span>
        <span><strong>${escapeHtml(quiz.title)}</strong><small>${quiz.question_count} questions · ${quiz.response_count} answers · code ${escapeHtml(quiz.code)} · ${formatDate(quiz.created_at)}</small></span>
        <span class="pill ${status[1]}">${status[0]}</span><span class="chev">›</span></button>`;
    }).join("") : '<div class="empty"><span>Your quizzes will appear here.</span></div>';
  } catch (error) {
    $("#quiz-list").innerHTML = `<p class="notice error">${escapeHtml(error.message)}</p>`;
  }
}

$("#quiz-form").onsubmit = async (event) => {
  event.preventDefault();
  const source = quizSource();
  const payload = {
    source,
    title: $("#quiz-title").value.trim(),
    count: +$("#quiz-count").value || 10,
    class_id: $("#quiz-class").value || null,
  };
  if (source === "topic") {
    if ($("#quiz-topic").value.trim().length < 2) {
      alert("Type the topic first.");
      return;
    }
    Object.assign(payload, {
      topic: $("#quiz-topic").value.trim(),
      level: $("#quiz-level").value,
      language: $("#quiz-language").value.trim() || "English",
      instructions: $("#quiz-instructions").value.trim(),
    });
  } else if (source === "lesson") {
    if (!$("#quiz-lesson").value) {
      alert("Create a lesson first, or let AI write the questions.");
      return;
    }
    payload.lesson_job_id = $("#quiz-lesson").value;
  } else {
    payload.questions = [{ question: "Type your first question here", options: ["Option A", "Option B", "Option C", "Option D"], answer: 0, explanation: "" }];
  }
  const button = $("#submit-quiz");
  button.disabled = true;
  button.querySelector("span").textContent = source === "topic" ? "Writing questions..." : "Making the quiz...";
  try {
    const quiz = await api("/api/quizzes", { method: "POST", body: JSON.stringify(payload) });
    event.target.reset();
    syncQuizSource();
    go(`#/quiz/${quiz.id}`);
  } catch (error) {
    alert(error.message);
  } finally {
    button.disabled = false;
    button.querySelector("span").textContent = "Make the quiz";
  }
};

function questionEditor(question, index) {
  const options = question.options.map((option, optionIndex) => `<li class="option-row">
      <label class="correct-pick" title="Correct answer"><input type="radio" name="answer-${index}" value="${optionIndex}" ${question.answer === optionIndex ? "checked" : ""}><span>${LETTERS[optionIndex]}</span></label>
      <input class="option-text" maxlength="300" value="${escapeHtml(option)}" aria-label="Option ${LETTERS[optionIndex]}">
      <button class="icon-text" type="button" data-remove-option="${optionIndex}" aria-label="Remove option" ${question.options.length <= 2 ? "disabled" : ""}>×</button>
    </li>`).join("");
  return `<li class="question-card" data-index="${index}">
    <div class="question-top"><b>${index + 1}</b>
      <textarea class="question-text-input" maxlength="600" rows="2" aria-label="Question ${index + 1}">${escapeHtml(question.question)}</textarea>
      <button class="text-button danger" type="button" data-remove-question>Remove</button></div>
    <ol class="option-list">${options}</ol>
    <div class="question-foot">
      <button class="text-button" type="button" data-add-option ${question.options.length >= 6 ? "disabled" : ""}>+ Option</button>
      <small>Pick the letter of the correct answer.</small>
    </div>
    <label class="field"><span class="label-line">Why it is right <span class="optional">shown after submitting</span></span>
      <input class="explanation-input" maxlength="800" value="${escapeHtml(question.explanation || "")}"></label>
  </li>`;
}

function readQuestions() {
  return [...$$("#quiz-questions .question-card")].map((card) => ({
    question: card.querySelector(".question-text-input").value.trim(),
    options: [...card.querySelectorAll(".option-text")].map((input) => input.value.trim()),
    answer: Number(card.querySelector('input[type="radio"]:checked')?.value ?? -1),
    explanation: card.querySelector(".explanation-input").value.trim(),
  }));
}

function drawQuestions(questions) {
  $("#quiz-questions").innerHTML = questions.map(questionEditor).join("");
}

$("#quiz-questions").addEventListener("click", (event) => {
  const card = event.target.closest(".question-card");
  if (!card) return;
  const questions = readQuestions();
  const index = Number(card.dataset.index);
  if (event.target.closest("[data-remove-question]")) {
    if (questions.length <= 1) return alert("A quiz needs at least one question.");
    questions.splice(index, 1);
  } else if (event.target.closest("[data-add-option]")) {
    questions[index].options.push("");
  } else if (event.target.closest("[data-remove-option]")) {
    const option = Number(event.target.closest("[data-remove-option]").dataset.removeOption);
    questions[index].options.splice(option, 1);
    if (questions[index].answer === option) questions[index].answer = 0;
    else if (questions[index].answer > option) questions[index].answer -= 1;
  } else {
    return;
  }
  state.quizDirty = true;
  drawQuestions(questions);
});
$("#quiz-questions").addEventListener("input", () => { state.quizDirty = true; });
$("#quiz-add-question").onclick = () => {
  const questions = readQuestions();
  if (questions.length >= 30) return alert("A quiz can have at most 30 questions.");
  questions.push({ question: "", options: ["", "", "", ""], answer: 0, explanation: "" });
  state.quizDirty = true;
  drawQuestions(questions);
  $$("#quiz-questions .question-text-input")[questions.length - 1].focus();
};

function validateQuestions(questions) {
  for (const [index, question] of questions.entries()) {
    const filled = question.options.filter(Boolean);
    if (!question.question) return `Question ${index + 1} has no text.`;
    if (filled.length < 2 || filled.length !== question.options.length) return `Fill in or remove the empty options in question ${index + 1}.`;
    if (new Set(filled.map((option) => option.toLowerCase())).size !== filled.length) return `Question ${index + 1} has two identical options.`;
    if (!(question.answer >= 0)) return `Pick the correct answer for question ${index + 1}.`;
  }
  return "";
}

async function saveQuiz() {
  const questions = readQuestions();
  const problem = validateQuestions(questions);
  if (problem) throw new Error(problem);
  const quiz = await api(`/api/quizzes/${state.quiz.id}`, {
    method: "PATCH",
    body: JSON.stringify({ title: $("#quiz-edit-title").value.trim() || state.quiz.title, questions, shuffle: $("#quiz-shuffle").checked }),
  });
  state.quizDirty = false;
  return quiz;
}

$("#quiz-save").onclick = async () => {
  try {
    renderQuiz(await saveQuiz());
    setNotice("#quiz-message", "Saved.");
  } catch (error) {
    setNotice("#quiz-message", error.message, "error");
  }
};

function renderQuizStats(quiz) {
  const hide = $("#quiz-hide-names").checked;
  $("#quiz-count-live").textContent = quiz.response_count;
  $("#quiz-average").textContent = quiz.average === null || quiz.average === undefined
    ? "" : `Average ${quiz.average} / ${quiz.questions.length}`;
  $("#quiz-stats").innerHTML = (quiz.stats || []).map((stat) => {
    const most = Math.max(1, ...stat.counts);
    const percent = stat.percent_correct;
    const tone = percent === null ? "" : percent < 50 ? "low" : percent < 75 ? "mid" : "";
    return `<li class="${tone}">
      <div class="stat-head"><strong>${escapeHtml(stat.question)}</strong><b>${percent === null ? "–" : `${percent}%`}</b></div>
      <ul class="option-bars">${stat.options.map((option, index) => `<li class="${index === stat.answer ? "right" : index === stat.common_wrong ? "wrong" : ""}">
        <span>${LETTERS[index]}. ${escapeHtml(option)}</span><span class="bar"><i style="width:${(100 * stat.counts[index]) / most}%"></i></span><b>${stat.counts[index]}</b></li>`).join("")}</ul>
      ${stat.common_wrong !== null && percent !== null && percent < 75 ? `<small>Most common wrong answer: ${LETTERS[stat.common_wrong]}. Worth going over.</small>` : ""}
    </li>`;
  }).join("");
  $("#quiz-board").innerHTML = (quiz.responses || []).length ? quiz.responses.map((response, index) => `<li>
      <b>${index + 1}</b>
      <span><strong>${hide ? `Student ${index + 1}` : escapeHtml(response.name)}</strong><small>${hide ? "" : escapeHtml(response.roll_number || response.email || "")}</small></span>
      <span class="board-score">${response.score} / ${response.total}</span>
      <small>${formatSeconds(response.seconds_taken)}</small></li>`).join("")
    : '<li class="empty"><span>Answers appear here as students submit.</span></li>';
}

function renderQuiz(quiz) {
  state.quiz = quiz;
  const status = QUIZ_STATUS[quiz.status] || ["", ""];
  $("#quiz-heading").textContent = quiz.title;
  $("#quiz-kicker").textContent = `QUIZ · ${status[0].toUpperCase()}`;
  $("#quiz-meta").textContent = [
    `${quiz.questions.length} questions`, quiz.language !== "English" ? quiz.language : "", `code ${quiz.code}`, formatDate(quiz.created_at),
  ].filter(Boolean).join(" · ");
  const actions = {
    draft: '<button class="primary-button inline" data-quiz="open">Open the quiz →</button><button class="secondary-button" data-quiz="delete">Delete</button>',
    open: '<button class="primary-button inline danger-fill" data-quiz="close">Close the quiz</button>',
    closed: '<button class="secondary-button" data-quiz="open">Reopen</button><button class="secondary-button" data-quiz="restart">Clear answers and edit</button><button class="secondary-button" data-quiz="delete">Delete</button>',
  };
  $("#quiz-actions").innerHTML = actions[quiz.status] || "";
  const draft = quiz.status === "draft";
  $("#quiz-editor").classList.toggle("hidden", !draft);
  $("#quiz-live").classList.toggle("hidden", draft);
  if (draft) {
    if (!state.quizDirty) {
      $("#quiz-edit-title").value = quiz.title;
      $("#quiz-shuffle").checked = quiz.shuffle;
      drawQuestions(quiz.questions);
    }
    setNotice("#quiz-message", "Check the questions, then open the quiz. Students can't see it until you do.");
    return;
  }
  $("#quiz-url").textContent = quiz.play_url;
  $("#quiz-code").textContent = quiz.code;
  const qr = `/api/quizzes/${encodeURIComponent(quiz.id)}/qr.png?v=${quiz.code}`;
  if (!$("#quiz-qr").src.endsWith(qr)) $("#quiz-qr").src = qr;
  $("#quiz-csv").href = `/api/quizzes/${encodeURIComponent(quiz.id)}/results.csv`;
  $("#quiz-stage").classList.toggle("closed", quiz.status === "closed");
  setNotice("#quiz-message", quiz.status === "open"
    ? "The quiz is open. Results update every few seconds."
    : "The quiz is closed. New answers are not accepted.", quiz.status === "open" ? "" : "warning");
  renderQuizStats(quiz);
}

async function openQuiz(quizId) {
  const token = state.pollToken;
  state.quizDirty = false;
  setNotice("#quiz-message");
  $("#quiz-heading").textContent = "Loading...";
  try {
    for (;;) {
      const quiz = await api(`/api/quizzes/${encodeURIComponent(quizId)}`);
      if (token !== state.pollToken) return;
      renderQuiz(quiz);
      if (quiz.status !== "open") return;
      await sleep(3000);
      if (token !== state.pollToken) return;
    }
  } catch (error) {
    if (token === state.pollToken) setNotice("#quiz-message", error.message, "error");
  }
}

$("#quiz-actions").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-quiz]");
  if (!button) return;
  const action = button.dataset.quiz;
  const quiz = state.quiz;
  try {
    if (action === "delete") {
      if (!confirm("Delete this quiz and all its answers?")) return;
      await api(`/api/quizzes/${quiz.id}`, { method: "DELETE" });
      go("quizzes");
      return;
    }
    if (action === "restart" && !confirm("Clear every answer and go back to editing? Download the results first if you need them.")) return;
    if (action === "open" && quiz.status === "draft" && state.quizDirty) await saveQuiz();
    await api(`/api/quizzes/${quiz.id}/${action}`, { method: "POST" });
    state.quizDirty = false;
    state.pollToken += 1;
    openQuiz(quiz.id);
  } catch (error) {
    setNotice("#quiz-message", error.message, "error");
  }
});

$("#quiz-hide-names").addEventListener("change", () => state.quiz && renderQuizStats(state.quiz));
$("#quiz-fullscreen").onclick = () => showQrOverlay($("#quiz-qr").src, state.quiz.code, state.quiz.play_url);

function addLessonActions(job) {
  if ($("#lesson-actions") || job.status !== "completed") return;
  const bar = document.createElement("div");
  bar.id = "lesson-actions";
  bar.className = "lesson-actions";
  bar.innerHTML = `<button class="secondary-button" type="button" id="lesson-quiz">Make a live quiz from this lesson</button>
    <button class="secondary-button" type="button" data-go="classes">Share with a class</button>`;
  $("#downloads").after(bar);
  $("#lesson-quiz").onclick = async () => {
    try {
      const quiz = await api("/api/quizzes", { method: "POST", body: JSON.stringify({ source: "lesson", lesson_job_id: job.job_id, count: 30 }) });
      go(`#/quiz/${quiz.id}`);
    } catch (error) {
      alert(error.message);
    }
  };
}

// ---------------------------------------------------------------------------
// Start
// ---------------------------------------------------------------------------

async function boot() {
  const joinMatch = location.pathname.match(/^\/join\/([A-Za-z0-9_-]{4,64})$/);
  if (joinMatch) {
    try { sessionStorage.setItem("pendingJoin", joinMatch[1]); } catch (_) { /* storage may be blocked */ }
  }
  try {
    const user = await api("/api/auth/me");
    const pending = takePendingJoin(false);
    if (pending) history.replaceState(null, "", `/#/join/${pending}`);
    showWorkspace(user);
  } catch (_) {
    restorePortal();
    if (joinMatch) {
      $('input[name="portal"][value="student"]').checked = true;
      showLoginView("Sign in as a student to join the class. Any email works.");
    } else if (location.pathname === "/register") showRegisterView();
    else if (location.search.includes("verified=1")) showLoginView("Email verified. You can request your sign-in code now.");
  }
}

syncQuickPicks();
syncVideoControls();
restoreLanguage();
boot();
