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
  research_papers: "Research paper, used in reviews",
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
  admin: {
    eyebrow: "KAIROZ ADMIN",
    title: "Admin sign-in",
    intro: "For the Kairoz team. Only emails on the admin list can sign in here. We'll send you a one-time code.",
  },
};
// /admin-login: the separate sign-in for the Kairoz team (emails in ADMIN_EMAILS only).
const ADMIN_LOGIN = location.pathname === "/admin-login";
// Students: Home, My classes, Research (Deep and Quick Search), Knowledge base, Solve maths, 3D models,
// Account. Explain a picture and My videos are listed but switched off for now.
const STUDENT_PAGES = ["start", "classes", "class", "join", "assignment", "deep", "quick", "knowledge", "maths", "lesson", "models", "account", "admin"];
// Teacher and Researcher sign-ins open separate workspaces of one staff account.
const RESEARCH_PAGES = ["home", "review", "reviews", "materials", "lesson", "join", "deep", "quick", "account", "admin"];
const TEACHER_ONLY_OUT = ["review", "reviews", "deep", "start", "knowledge"];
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
    : date.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" }); // 28 Dec 2026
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
  // A request to join that waits for an admin is news, not an error.
  if (isError && /request to join has been sent|once a Kairoz admin approves/i.test(message)) isError = false;
  $("#auth-message").textContent = message;
  $("#auth-message").classList.toggle("error", isError);
}

function currentPortal() {
  if (ADMIN_LOGIN) return "admin";
  return $('input[name="portal"]:checked')?.value || "teacher";
}

function applyPortalText() {
  const text = PORTAL_TEXT[currentPortal()];
  $("#auth-eyebrow").textContent = text.eyebrow;
  $("#auth-title").textContent = text.title;
  $("#auth-intro").textContent = text.intro;
  const student = currentPortal() === "student";
  $("#email").placeholder = ADMIN_LOGIN ? "you@kairoz.example" : student ? "you@example.com" : "professor@university.edu";
  $("#email-label").textContent = ADMIN_LOGIN ? "Kairoz email" : student ? "Email address" : "Institutional email";
  $(".portal-switch").classList.toggle("hidden", ADMIN_LOGIN);
  $("#open-register").classList.toggle("hidden", ADMIN_LOGIN);
  $("#admin-signin-link").classList.toggle("hidden", ADMIN_LOGIN);
  $("#user-signin-link").classList.toggle("hidden", !ADMIN_LOGIN);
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
  history.replaceState(null, "", ADMIN_LOGIN ? "/admin-login" : "/login");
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
    forgetOtherAccount(user.email);
    const pendingJoin = takePendingJoin(false);
    const landing = pendingJoin ? `join/${pendingJoin}`
      : user.admin ? "admin" : user.role === "student" ? "start" : "home";
    history.replaceState(null, "", `/#/${landing}`);
    // Start from a clean page so nothing from an earlier account stays in memory.
    location.reload();
    return;
  } catch (error) {
    setAuthMessage(error.message, true);
  } finally {
    button.disabled = false;
  }
};

// What this browser remembers for one account (language, quiz progress on this device). It is
// cleared when that account signs out, and when a different account signs in.
const ACCOUNT_KEYS = ["language", "quiz:name"];
const ACCOUNT_KEY_PREFIXES = ["quiz:"];

function clearAccountStorage() {
  try {
    ACCOUNT_KEYS.forEach((key) => localStorage.removeItem(key));
    Object.keys(localStorage).filter((key) => ACCOUNT_KEY_PREFIXES.some((prefix) => key.startsWith(prefix)))
      .forEach((key) => localStorage.removeItem(key));
    localStorage.removeItem("account");
  } catch (_) { /* storage may be blocked */ }
}

// A short fingerprint of the email, so the browser can tell accounts apart without storing it.
function accountMark(email) {
  let hash = 0;
  for (const char of String(email).toLowerCase()) hash = (hash * 31 + char.codePointAt(0)) >>> 0;
  return hash.toString(36);
}

function forgetOtherAccount(email) {
  try {
    if (localStorage.getItem("account") !== accountMark(email)) {
      clearAccountStorage();
      localStorage.setItem("account", accountMark(email));
    }
  } catch (_) { /* storage may be blocked */ }
}

// Sign out from the sidebar or from the top bar (always in view, whatever the screen height).
async function signOut() {
  try {
    await api("/api/auth/logout", { method: "POST" });
  } finally {
    const wasAdmin = Boolean(state.me?.admin);
    clearAccountStorage();
    try { sessionStorage.clear(); } catch (_) { /* storage may be blocked */ }
    location.href = wasAdmin ? "/admin-login" : "/login";
  }
}
$("#logout").onclick = signOut;
$("#logout-top").onclick = signOut;

// One staff account, two workspaces: move between them without signing in again.
// Admins move between all three workspaces (Student runs as a student account in their own workspace).
async function openWorkspace(target) {
  if (!target || target === state.portal) return;
  try {
    const user = await api("/api/auth/portal", { method: "POST", body: JSON.stringify({ portal: target }) });
    state.jobs = [];
    state.documents = [];
    history.replaceState(null, "", target === "student" ? "/#/start" : "/#/home");
    showWorkspace(user);
  } catch (error) {
    alert(error.message);
  }
}

document.addEventListener("click", (event) => {
  const choice = event.target.closest("[data-workspace]");
  if (choice) openWorkspace(choice.dataset.workspace);
});

function showAdminWorkspaces() {
  const box = $("#admin-workspaces");
  if (!box) return;
  const isAdminSession = Boolean(state.me?.admin);
  box.classList.toggle("hidden", !isAdminSession);
  $("#switch-workspace").classList.toggle("hidden-for-admin", isAdminSession);
  box.querySelectorAll("[data-workspace]").forEach((button) => {
    button.classList.toggle("active", button.dataset.workspace === state.portal);
    button.setAttribute("aria-pressed", String(button.dataset.workspace === state.portal));
  });
}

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
  models: "3D models",
  account: "Account and privacy",
  admin: "Admin",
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
  start: "Home",
  deep: "Deep Search",
  knowledge: "Knowledge base",
  create: "New lesson",
  quick: "Quick answers",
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

function nameFromEmail(email) {
  // "prof.sen@..." or "dr_rao@..." -> "Sen", "Rao": the title is added in greetings, so drop one.
  return String(email || "").split("@")[0].replace(/[._-]+/g, " ").trim()
    .replace(/^(prof|professor|dr)\s+(?=\S)/i, "")
    .replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function showWorkspace(user) {
  forgetOtherAccount(user.email);
  state.me = user;
  // First the name (asked once), then the privacy notice and, for learners, age / guardian consent.
  if (user.needs_profile || user.needs_name) askForProfile(user);
  else checkAccount();
  // The name the person gave; until then, a guess from the email.
  const titleName = (user.name || "").trim() || nameFromEmail(user.email);
  const generic = titleName.toLowerCase() === "professor";
  state.role = user.role || "professor";
  state.portal = isStudent() ? "student" : (user.portal === "researcher" ? "researcher" : "teacher");
  document.body.classList.toggle("role-student", isStudent());
  document.body.classList.toggle("role-staff", !isStudent());
  document.body.classList.toggle("portal-teacher", state.portal === "teacher");
  document.body.classList.toggle("portal-researcher", isResearcher());
  showAdminWorkspaces();
  $("#login").classList.add("hidden");
  $("#workspace").classList.remove("hidden");
  if (isStudent()) {
    $("#user-name").textContent = titleName || "Student";
    $$(".student-welcome").forEach((line) => {
      line.textContent = user.name ? `${greeting()}, ${user.name}.` : `${greeting()}.`;
    });
    $("#user-email").textContent = user.email;
    $("#user-avatar").textContent = titleName.charAt(0) || "S";
    $("#workspace-scope").textContent = "Private to you";
    $("#start-today").textContent = new Date()
      .toLocaleDateString("en-GB", { weekday: "long", day: "numeric", month: "long" });
    route();
    return;
  }
  $$(".videos-label").forEach((label) => { label.textContent = "Picture videos"; });
  $$(".lessons-label").forEach((label) => { label.textContent = "My lessons"; });
  $$(".classes-label").forEach((label) => { label.textContent = "Classes"; });
  const workspace = WORKSPACE[state.portal];
  $("#switch-label").textContent = workspace.switchLabel;
  $$(".materials-label").forEach((label) => { label.textContent = isResearcher() ? "Research files" : "Uploaded files"; });
  $("#collection").innerHTML = UPLOAD_KINDS[state.portal]
    .map(([value, label]) => `<option value="${value}">${escapeHtml(label)}</option>`).join("");
  // Admins (the Kairoz team) are greeted by name, without "Professor".
  $("#user-name").textContent = user.admin ? titleName : generic ? "Professor" : `Prof. ${titleName}`;
  $("#workspace-scope").textContent = "Private to you";
  $("#user-email").textContent = user.email;
  $("#user-avatar").textContent = titleName.charAt(0) || "P";
  $("#welcome").textContent = user.admin ? `${greeting()}, ${titleName}.`
    : generic ? `${greeting()}, Professor.` : `${greeting()}, Professor ${titleName}.`;
  $("#today-label").textContent = new Date()
    .toLocaleDateString("en-GB", { weekday: "long", day: "numeric", month: "long" });
  route();
}

function go(page) {
  const target = page.startsWith("#") ? page : `#/${page}`;
  if (location.hash === target) route();
  else location.hash = target;
}

function route() {
  // Students land on their Home; staff on Home.
  const fallback = isStudent() ? "start" : "home";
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
    : name === "quick" && (isStudent() || isResearcher()) ? "Quick Search"
    : name === "materials" && isResearcher() ? "Research files" : PAGE_TITLES[name];
  $(".sidebar").classList.remove("open");
  window.scrollTo({ top: 0 });

  if (name === "home") refreshHome();
  if (name === "start") refreshStart();
  if (name === "deep") refreshDeep(id);
  if (name === "knowledge") refreshKnowledge();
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
  if (name === "join" && !$("#join-name").value) $("#join-name").value = state.me?.name || "";
  if (name === "quizzes") refreshQuizzes();
  if (name === "quiz" && id) openQuiz(id);
  if (name === "grade") refreshGrade();
  if (name === "assignment" && id) openAssignment(id);
  if (name === "quick") refreshQuick(id);
  if (name === "models") refreshModels();
  if (name === "account") refreshAccount();
  if (name === "admin") refreshAdmin();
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
  ].filter(Boolean).join(", ");
  const icon = kind ? kind[1] : (job.title || "L").charAt(0).toUpperCase();
  return `<button class="lesson-row" data-go="#/lesson/${escapeHtml(job.id)}">
    <span class="row-icon ${kind ? "review" : ""}">${escapeHtml(icon)}</span>
    <span><strong>${escapeHtml(job.title)}</strong><small>${escapeHtml(context)}</small></span>
    <span class="pill ${status.tone}">${escapeHtml(status.label)}</span>
    <span class="chev">›</span>
  </button>`;
}

function emptyLessons() {
  if (isStudent()) {
    return `<div class="empty">
    <strong>No study packs yet</strong>
    <span>Ask about any topic and get a study guide, slides and an explainer video written for you.</span>
    <button class="secondary-button" data-go="create">+ Learn a topic</button>
  </div>`;
  }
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
    .join(", ");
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
  if (state.prefillTopic) {
    // "Make a full package" from a quick answer: start from the same question.
    $("#teach-topic").value = state.prefillTopic;
    state.prefillTopic = "";
  }
  $("#submit-lesson span").textContent = submitLabel();
  $("#teach-topic").placeholder = isStudent()
    ? "e.g. How can Axis Bank grow its NRI banking and design new products and services for global Indians?"
    : "e.g. Time value of money";
  $("#teach-course").placeholder = isStudent() ? "e.g. MBA Marketing" : "e.g. MBA Finance";
  $("#teach-audience").placeholder = isStudent() ? "e.g. First-year MBA student" : "e.g. First-year MBA students";
  $("#teach-instructions").placeholder = isStudent()
    ? "What you need it for and what to cover"
    : "Must-cover points, examples you like, assessment style, things to leave out";
  if (isStudent()) {
    // Students have no course-material library; their study packs use the topic and web sources.
    $("#teach-topic").focus();
    return;
  }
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

function submitLabel() {
  return isStudent() ? "Create my study pack" : "Create lesson";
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
        audience: $("#teach-audience").value.trim() || (isStudent() ? "University student" : "University students"),
        duration_minutes: +$("#teach-duration").value,
        difficulty: $('input[name="difficulty"]:checked').value,
        instructions: $("#teach-instructions").value.trim(),
        language: $("#teach-language").value.trim() || "English",
        use_web_search: $("#teach-web").checked,
        generate_video: videoRequested,
        ...(videoRequested
          ? { video_min_minutes: +$("#teach-video-min").value, video_max_minutes: +$("#teach-video-max").value }
          : {}),
        collections: isStudent() ? [] : LESSON_COLLECTIONS,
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
    button.querySelector("span").textContent = submitLabel();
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
        check_claims: $("#review-claims").checked,
        ai_disclosure: $("#review-disclosure").checked,
        citation_style: $("#review-citation-style").value,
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

// "Find a picture for me": search openly licensed pictures for a topic, then pick one.
function pictureSource() {
  return $('input[name="picture-source"]:checked').value;
}
function syncPictureSource() {
  $$("[data-picture-source]").forEach((block) => block.classList.toggle("hidden", block.dataset.pictureSource !== pictureSource()));
  if (pictureSource() === "find" && !$("#find-topic").value) $("#find-topic").focus();
}
$$('input[name="picture-source"]').forEach((input) => input.addEventListener("change", syncPictureSource));

async function findPictures() {
  const topic = $("#find-topic").value.trim();
  const message = $("#find-message");
  if (topic.length < 2) {
    $("#find-topic").focus();
    return;
  }
  const button = $("#find-button");
  button.disabled = true;
  button.textContent = "Searching...";
  state.foundPicture = "";
  $("#find-results").innerHTML = "";
  message.className = "fine-print";
  message.textContent = "Looking for clear, openly licensed pictures and checking each one. This takes about 10 to 30 seconds.";
  try {
    const { pictures } = await api("/api/pictures/search", { method: "POST", body: JSON.stringify({ topic }) });
    state.foundTopic = topic;
    $("#find-results").innerHTML = pictures.map((picture, index) => `
      <label class="find-card">
        <input type="radio" name="found-picture" value="${escapeHtml(picture.id)}" ${index === 0 ? "checked" : ""}>
        <img src="${escapeHtml(picture.preview_url)}" alt="${escapeHtml(picture.title)}" loading="lazy">
        <span class="find-title">${escapeHtml(picture.title.replace(/\.[a-z]+$/i, ""))}</span>
        <small>${escapeHtml(picture.credit)}${picture.source_url ? `, <a href="${escapeHtml(picture.source_url)}" target="_blank" rel="noopener">source</a>` : ""}</small>
      </label>`).join("");
    state.foundPicture = pictures[0]?.id || "";
    message.textContent = `Pick the picture to explain (${pictures.length} found).`;
  } catch (error) {
    message.className = "fine-print form-error";
    message.textContent = error.message;
  } finally {
    button.disabled = false;
    button.textContent = "Find pictures";
  }
}
$("#find-button").onclick = findPictures;
$("#find-topic").addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    event.preventDefault();
    findPictures();
  }
});
$("#find-results").addEventListener("change", (event) => {
  if (event.target.name === "found-picture") state.foundPicture = event.target.value;
});

$("#explain-form").onsubmit = async (event) => {
  event.preventDefault();
  const finding = pictureSource() === "find";
  const file = $("#picture-file").files[0];
  if (finding && !state.foundPicture) {
    alert($("#find-topic").value.trim() ? "Press Find pictures, then pick one." : "Type what the picture should show, then press Find pictures.");
    return;
  }
  if (!finding && !file) {
    alert("Choose a picture first.");
    return;
  }
  const button = $("#submit-explain");
  const label = button.querySelector("span");
  button.disabled = true;
  label.textContent = "Uploading...";
  try {
    const data = new FormData();
    if (finding) data.append("picture_id", state.foundPicture);
    else data.append("image", file);
    data.append("prompt", $("#explain-prompt").value.trim()
      || (finding && state.foundTopic ? `Explain ${state.foundTopic} part by part.` : ""));
    data.append("mode", $('input[name="explain-mode"]:checked').value);
    data.append("length", $('input[name="explain-length"]:checked').value);
    data.append("language", $("#explain-language").value.trim() || "English");
    const response = await fetch("/api/agents/image-explainer", { method: "POST", body: data });
    const queued = await parseApiResponse(response, "/api/agents/image-explainer");
    rememberLanguage($("#explain-language").value.trim() || "English");
    event.target.reset();
    restoreLanguage();
    showPicturePreview(null);
    $("#find-results").innerHTML = "";
    $("#find-message").classList.add("hidden");
    state.foundPicture = "";
    syncPictureSource();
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
  const credit = result?.picture_credit || (job.request || {}).picture_credit;
  const source = result?.picture_source || (job.request || {}).picture_source;
  $("#picture-credit").classList.toggle("hidden", !credit);
  $("#picture-credit").innerHTML = credit
    ? `${escapeHtml(credit)}${source ? `, <a href="${escapeHtml(source)}" target="_blank" rel="noopener">source</a>` : ""}`
    : "";
  $("#picture-parts").innerHTML = parts.map((part, index) => `<li data-part="${index}">
      <strong>${escapeHtml(part.name)}</strong>
      <small>${escapeHtml((part.facts || []).join(", "))}</small>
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
      <span><strong>Explainer video</strong><small>${escapeHtml(["Narrated, with captions", formatSize(artifact.size_bytes)].filter(Boolean).join(", "))}</small></span>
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
    request.mode === "motion" ? "Motion video" : "3D camera tour",
    request.language && request.language !== "English" ? request.language : "",
    result?.subject_area || "",
    job.started_at ? formatDate(job.started_at) : "",
  ].filter(Boolean).join(", ");
  $("#lesson-kicker").textContent = PICTURE_STATUS[job.status] || STATUS[job.status]?.label || "Queued";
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

// A student's own lesson is a study pack: the guide is theirs, not a teacher's copy.
function fileInfo(type) {
  const info = FILES[type];
  if (info && isStudent() && (type === "pdf" || type === "docx")) return { ...info, label: "Study guide" };
  if (info && isStudent() && type === "pptx") return { ...info, label: "Slides" };
  return info;
}

function downloadCard(artifact) {
  const info = fileInfo(artifact.type) || { label: artifact.filename, note: "" };
  const note = [info.note, formatSize(artifact.size_bytes)].filter(Boolean).join(", ");
  return `<a class="download" href="/api/artifacts/${escapeHtml(artifact.id)}" download>
    <span class="file-badge ${escapeHtml(artifact.type)}">${escapeHtml(artifact.type.toUpperCase())}</span>
    <span><strong>${escapeHtml(info.label)}</strong><small>${escapeHtml(note)}</small></span>
    <span class="get">Download ↓</span>
  </a>`;
}

function pendingCard(type) {
  const info = fileInfo(type);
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
    const note = [info.note, formatSize(artifact.size_bytes)].filter(Boolean).join(", ");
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
  $("#downloads-teacher-title").textContent = isStudent() ? "Study guide" : "For you";
  $("#downloads-students-title").textContent = isStudent() ? "Slides and video" : "For your students";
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
    ${evidencePanel(result.evidence)}
    <div class="panel"><h3>At a glance</h3>
      <div class="counts">${counts.map(([value, label]) => `<div><strong>${value}</strong><small>${label}</small></div>`).join("")}</div>
    </div>`;
  $("#lesson-preview").classList.remove("hidden");
}

const EVIDENCE_VERDICTS = {
  supported: "Supported",
  partly_supported: "Partly supported",
  contradicted: "Contradicted",
  no_evidence_found: "No evidence found",
};

// Claim-by-claim evidence check: each claim, its result and the exact quote it rests on.
function evidencePanel(evidence) {
  if (!evidence) return "";
  if (evidence.error && !(evidence.claims || []).length) {
    return `<div class="panel"><h3>Evidence check</h3><p class="empty">${escapeHtml(evidence.error)}</p></div>`;
  }
  const claims = evidence.claims || [];
  if (!claims.length) return "";
  const summary = Object.entries(EVIDENCE_VERDICTS)
    .filter(([key]) => (evidence.summary || {})[key])
    .map(([key, label]) => `<span class="ev-verdict ${key}">${evidence.summary[key]} ${escapeHtml(label.toLowerCase())}</span>`)
    .join("");
  const rows = claims.map((claim) => {
    const item = (claim.evidence || [])[0];
    const link = item ? (item.doi ? `https://doi.org/${item.doi}` : item.url || "") : "";
    const source = item
      ? `<blockquote>“${escapeHtml(item.quote)}”</blockquote>
         <small>${link ? `<a href="${escapeHtml(link)}" target="_blank" rel="noopener">${escapeHtml(item.title)}</a>` : escapeHtml(item.title)}
         ${item.year ? ` (${escapeHtml(item.year)})` : ""}, ${escapeHtml(item.database || "")}${item.retracted ? ", <b>retracted</b>" : ""}</small>`
      : "";
    return `<li>
      <div class="claim-head"><span class="ev-verdict ${escapeHtml(claim.verdict)}">${escapeHtml(EVIDENCE_VERDICTS[claim.verdict] || "")}</span>
        <small>${escapeHtml(claim.location_label || "")}${claim.cited_in_paper ? "" : ", not cited in the paper"}</small></div>
      <p>${escapeHtml(claim.claim)}</p>
      ${claim.explanation ? `<small class="muted">${escapeHtml(claim.explanation)}</small>` : ""}
      ${source}
    </li>`;
  }).join("");
  const refs = evidence.references || {};
  const refLine = refs.checked
    ? `<p class="muted">Reference list: ${refs.found || 0} of ${refs.checked} found${(refs.retracted || []).length ? `, <b>${refs.retracted.length} retracted</b>` : ", none retracted"}.</p>`
    : "";
  return `<div class="panel evidence"><h3>Evidence check</h3>
    <div class="verdicts">${summary}</div>
    <p class="muted">Searched: ${escapeHtml((evidence.databases || []).join(", ") || "open databases")}. Quotes are copied exactly from the abstracts found.</p>
    ${refLine}
    <ul class="claims">${rows}</ul></div>`;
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
    ${lessonFigures(result, sections)}
    <div class="panel"><h3>Practice and assessment</h3>
      <div class="counts">${counts.map(([value, label]) => `<div><strong>${value}</strong><small>${label}</small></div>`).join("")}</div>
    </div>`;
  $("#lesson-preview").classList.remove("hidden");
}

// The figures drawn for the teacher's guide, each under its section title.
function lessonFigures(result, sections) {
  const figures = (result.figures || []).filter((figure) => figure.artifact_id);
  if (!figures.length) return "";
  const cards = figures.map((figure) => {
    const section = sections[figure.section] || {};
    const src = `/api/artifacts/${encodeURIComponent(figure.artifact_id)}?inline=true`;
    const credit = figure.credit
      ? `<small class="figure-credit">${figure.source_url
        ? `<a href="${escapeHtml(figure.source_url)}" target="_blank" rel="noopener">${escapeHtml(figure.credit)}</a>`
        : escapeHtml(figure.credit)}</small>`
      : "";
    return `<figure class="lesson-figure">
      <a href="${src}" target="_blank" rel="noopener"><img src="${src}" alt="${escapeHtml(figure.alt_text || figure.caption || "")}" loading="lazy"></a>
      <figcaption><strong>Figure ${escapeHtml(figure.number)}</strong>${section.title ? `, ${escapeHtml(section.title)}` : ""}
        ${figure.caption ? `<span>${escapeHtml(figure.caption)}</span>` : ""}${credit}</figcaption>
    </figure>`;
  }).join("");
  return `<div class="panel"><h3>Figures in the guide</h3><div class="figure-grid">${cards}</div></div>`;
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
  ].filter(Boolean).join(", ");
  $("#lesson-kicker").textContent = STATUS[job.status]?.label || "Queued";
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
    videos, reviews: "← Paper reviews", lessons: isStudent() ? "← My study packs" : "← My lessons", maths: "← Solve maths", grade: "← Grade answers",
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
  ].filter(Boolean).join(", ");
  $("#lesson-kicker").textContent = STATUS[job.status]?.label || "Lesson";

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
    showNotice(isStudent()
      ? "Your study pack is ready. Start with the study guide, then try the questions before you read the answers."
      : "Your lesson is ready. Share the slides and video with students, and keep the guide for yourself.");
  } else if (job.status === "documents_ready") {
    showNotice("Your guide and slides are ready to download. The video is still being recorded.");
  } else {
    showNotice(`Working on it... (${elapsedSeconds}s). You can leave this page; it keeps going and will appear in ${isStudent() ? "My study packs" : "My lessons"}.`);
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
  ].filter(Boolean).join(", ");
  $("#lesson-kicker").textContent = job.status === "completed" ? "Explained" : "Working";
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
  const mine = job.status === "completed" && (!job.created_by || !state.me?.email || job.created_by === state.me.email);
  const followups = result.followups || [];
  const steps = (result.steps || []).map((step, index) => `<li>
      <div class="step-head"><b>${index + 1}</b><strong>${escapeHtml(step.heading)}</strong></div>
      <p>${escapeHtml(step.explanation)}</p>${mathBlock(step)}
      ${mine ? `<button class="text-button step-ask" type="button" data-step-ask="${index}">I don't get this step</button>
        <div class="step-replies" data-step-replies="${index}">${followups.filter((item) => item.step === index).map(followUpHtml).join("")}</div>` : ""}</li>`).join("");
  const attempts = result.practice_attempts || {};
  const practice = (result.practice || []).map((item, index) => {
    const tried = attempts[String(index)];
    return `<li>${mathBlock(item)}
      ${mine ? `<form class="practice-check" data-practice="${index}">
        <input maxlength="200" placeholder="Your answer, e.g. x = 3, 4" value="${escapeHtml(tried?.answer || "")}" aria-label="Your answer to practice problem ${index + 1}">
        <button class="secondary-button" type="submit">Check</button></form>
        <p class="practice-result ${tried ? (tried.correct ? "right" : "wrong") : "hidden"}" data-practice-result="${index}">${tried ? practiceText(tried) : ""}</p>` : ""}
      <details><summary>Show answer</summary><span>${escapeHtml(item.answer)}</span></details></li>`;
  }).join("");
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
    ${mine ? `<div class="panel maths-ask">
      <h3>Still stuck? Ask about this solution</h3>
      <div id="maths-replies">${followups.filter((item) => item.step === null || item.step === undefined).map(followUpHtml).join("")}</div>
      <form id="maths-ask-form" class="inline-form">
        <input id="maths-ask-input" maxlength="600" placeholder="e.g. Why do we divide both sides by 2?, Can I solve it another way?">
        <button class="primary-button inline" type="submit">Ask</button>
      </form></div>` : ""}
    <div class="preview-grid">
      <div class="panel"><h3>Remember</h3><ul class="plain-list">${(result.key_ideas || []).map((idea) => `<li>${escapeHtml(idea)}</li>`).join("")}</ul></div>
      <div class="panel"><h3>Try these</h3><ol class="practice">${practice}</ol></div>
    </div>`;
  $("#lesson-preview").classList.remove("hidden");
  state.mathsJob = job.job_id || job.id;
}

function followUpHtml(item) {
  return `<div class="follow-up"><p class="follow-q">${escapeHtml(item.question)}</p>
    <p>${escapeHtml(item.answer)}</p>${(item.lines || []).map(mathBlock).join("")}</div>`;
}

function practiceText(result) {
  return `${result.correct ? "✓" : "✗"} ${escapeHtml(result.feedback || "")}${result.hint ? ` <span>Hint: ${escapeHtml(result.hint)}</span>` : ""}`;
}

async function askMaths(question, step, target, button) {
  if (!question || !state.mathsJob) return;
  const waiting = document.createElement("div");
  waiting.className = "follow-up waiting";
  waiting.innerHTML = `<p class="follow-q">${escapeHtml(question)}</p><p>Thinking...</p>`;
  target.append(waiting);
  if (button) button.disabled = true;
  try {
    const reply = await api(`/api/maths/${encodeURIComponent(state.mathsJob)}/ask`, {
      method: "POST", body: JSON.stringify({ question, step }),
    });
    waiting.outerHTML = followUpHtml(reply);
  } catch (error) {
    waiting.innerHTML = `<p class="follow-q">${escapeHtml(question)}</p><p class="form-error">${escapeHtml(error.message)}</p>`;
  } finally {
    if (button) button.disabled = false;
  }
}

$("#lesson-preview").addEventListener("click", (event) => {
  const ask = event.target.closest("[data-step-ask]");
  if (!ask) return;
  const step = Number(ask.dataset.stepAsk);
  const box = $(`[data-step-replies="${step}"]`);
  if (box.querySelector(".step-ask-form")) return box.querySelector("input").focus();
  const form = document.createElement("form");
  form.className = "inline-form step-ask-form";
  form.innerHTML = `<input maxlength="600" value="Can you explain step ${step + 1} more simply?" aria-label="Your question about step ${step + 1}">
    <button class="primary-button inline" type="submit">Ask</button>`;
  form.onsubmit = (submit) => {
    submit.preventDefault();
    const question = form.querySelector("input").value.trim();
    form.remove();
    askMaths(question, step, box);
  };
  box.append(form);
  form.querySelector("input").select();
});

$("#lesson-preview").addEventListener("submit", async (event) => {
  if (event.target.id === "maths-ask-form") {
    event.preventDefault();
    const input = $("#maths-ask-input");
    const question = input.value.trim();
    if (!question) return;
    input.value = "";
    askMaths(question, null, $("#maths-replies"), event.target.querySelector("button"));
    return;
  }
  const form = event.target.closest("[data-practice]");
  if (!form) return;
  event.preventDefault();
  const index = Number(form.dataset.practice);
  const answer = form.querySelector("input").value.trim();
  const out = $(`[data-practice-result="${index}"]`);
  if (!answer) return;
  const button = form.querySelector("button");
  button.disabled = true;
  out.className = "practice-result";
  out.textContent = "Checking...";
  try {
    const result = await api(`/api/maths/${encodeURIComponent(state.mathsJob)}/practice/${index}`, {
      method: "POST", body: JSON.stringify({ answer }),
    });
    out.className = `practice-result ${result.correct ? "right" : "wrong"}`;
    out.innerHTML = practiceText(result);
  } catch (error) {
    out.className = "practice-result wrong";
    out.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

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
  if ($('input[name="grade-upload"]:checked')?.value === "scan") {
    $("#grade-file-list").innerHTML = files.map((file) => `<li>${escapeHtml(file.name)}, ${formatSize(file.size)}</li>`).join("");
    return;
  }
  $("#grade-file-list").innerHTML = files.length
    ? `<li class="chip-note">${students.size} student${students.size === 1 ? "" : "s"}</li>`
      + files.slice(0, 40).map((file) => `<li>${escapeHtml(file.name)}</li>`).join("")
    : "";
}

wireDropZone($("#grade-drop"), $("#grade-files"), syncGradeFiles);

// A question paper: Q1 5 marks, Q2 10 marks... used by "Grade answers" and by class assignments.
function paperRow(item = {}, index = 0) {
  return `<li class="paper-row">
    <div class="paper-row-top"><input class="paper-number" maxlength="12" value="${escapeHtml(item.number || String(index + 1))}" aria-label="Question number">
      <textarea class="paper-question" maxlength="8000" rows="2" placeholder="The question as students saw it">${escapeHtml(item.question || "")}</textarea>
      <label class="paper-marks"><input type="number" min="1" max="1000" value="${item.marks || 5}" aria-label="Marks"><span>marks</span></label>
      <button class="icon-text" type="button" data-paper-remove aria-label="Remove question">×</button></div>
    <details class="paper-more" ${item.model_answer || item.rubric ? "open" : ""}><summary>Model answer and marking scheme <span class="optional">optional</span></summary>
      <div class="field-row"><textarea class="paper-model" maxlength="8000" rows="2" placeholder="Model answer">${escapeHtml(item.model_answer || "")}</textarea>
        <textarea class="paper-rubric" maxlength="8000" rows="2" placeholder="e.g. Definition 2 marks; example 3 marks">${escapeHtml(item.rubric || "")}</textarea></div></details>
  </li>`;
}

function readPaper(listId) {
  return [...$$(`#${listId} .paper-row`)].map((row) => ({
    number: row.querySelector(".paper-number").value.trim(),
    question: row.querySelector(".paper-question").value.trim(),
    marks: +row.querySelector(".paper-marks input").value || 0,
    model_answer: row.querySelector(".paper-model").value.trim(),
    rubric: row.querySelector(".paper-rubric").value.trim(),
  }));
}

function syncPaperTotal(listId) {
  const paper = readPaper(listId);
  const total = paper.reduce((sum, item) => sum + (item.marks || 0), 0);
  $(`#${listId}-total`).textContent = `${paper.length} question${paper.length === 1 ? "" : "s"}, ${total} marks in all`;
}

function ensurePaper(listId) {
  if (!$$(`#${listId} .paper-row`).length) {
    $(`#${listId}`).innerHTML = [0, 1, 2].map((index) => paperRow({}, index)).join("");
  }
  syncPaperTotal(listId);
}

function checkPaper(paper) {
  if (!paper.length) return "Add at least one question.";
  for (const [index, item] of paper.entries()) {
    if (!item.question) return `Type question ${item.number || index + 1}, or remove it.`;
    if (!(item.marks >= 1)) return `Give question ${item.number || index + 1} its marks.`;
  }
  return "";
}

document.addEventListener("click", (event) => {
  const add = event.target.closest("[data-paper-add]");
  if (add) {
    const list = $(`#${add.dataset.paperAdd}`);
    const count = list.querySelectorAll(".paper-row").length;
    if (count >= 40) return alert("A paper can have at most 40 questions.");
    list.insertAdjacentHTML("beforeend", paperRow({}, count));
    list.querySelectorAll(".paper-question")[count].focus();
    syncPaperTotal(list.id);
    return;
  }
  const remove = event.target.closest("[data-paper-remove]");
  if (remove) {
    const list = remove.closest(".paper-rows");
    remove.closest(".paper-row").remove();
    syncPaperTotal(list.id);
  }
});
document.addEventListener("input", (event) => {
  const list = event.target.closest(".paper-rows");
  if (list) syncPaperTotal(list.id);
});

function gradeKind() {
  return $('input[name="grade-kind"]:checked').value;
}
function gradeUpload() {
  return $('input[name="grade-upload"]:checked').value;
}
function syncGradeForm() {
  $$("[data-grade-kind]").forEach((block) => block.classList.toggle("hidden", block.dataset.gradeKind !== gradeKind()));
  if (gradeKind() === "paper") ensurePaper("grade-paper");
  const scan = gradeUpload() === "scan";
  $("#grade-scan-options").classList.toggle("hidden", !scan);
  $("#grade-files").accept = scan ? ".pdf,.png,.jpg,.jpeg,.webp" : ".png,.jpg,.jpeg,.webp,.pdf,.docx,.txt,.md";
  $("#grade-drop-hint").textContent = scan
    ? "The whole class's scripts scanned in order, one after another (a scanner or a phone scanning app). Up to 400 pages."
    : 'Name each file after the student, e.g. "Asha Roy.jpg". Several pages: "Asha Roy page 1.jpg", "Asha Roy page 2.jpg".';
  syncGradeFiles();
}
$$('input[name="grade-kind"], input[name="grade-upload"]').forEach((input) => input.addEventListener("change", syncGradeForm));

function syncAssignmentKind() {
  const kind = $('input[name="as-kind"]:checked').value;
  $$("[data-as-kind]").forEach((block) => block.classList.toggle("hidden", block.dataset.asKind !== kind));
  if (kind === "paper") ensurePaper("as-paper");
}
$$('input[name="as-kind"]').forEach((input) => input.addEventListener("change", syncAssignmentKind));

async function refreshGrade() {
  syncGradeForm();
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
    alert(gradeUpload() === "scan" ? "Add the scanned PDF of the class first." : "Add the students' answer files first.");
    return;
  }
  let paper = null;
  if (gradeKind() === "paper") {
    paper = readPaper("grade-paper");
    const problem = checkPaper(paper);
    if (problem) return alert(problem);
  } else if (!$("#grade-question").value.trim()) {
    return alert("Type the question first.");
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
    if (paper) data.append("paper", JSON.stringify(paper));
    if (gradeUpload() === "scan") {
      data.append("scan", "true");
      data.append("pages_per_student", String(+$("#grade-pages-per").value || 0));
    }
    files.forEach((file) => data.append("files", file));
    const queued = await postForm("/api/agents/grading", data);
    event.target.reset();
    $("#grade-paper").innerHTML = "";
    syncGradeForm();
    go(`#/lesson/${queued.job_id}`);
  } catch (error) {
    alert(error.message);
  } finally {
    button.disabled = false;
    button.querySelector("span").textContent = "Mark the answers";
  }
};

function questionBreakdown(questions) {
  return `<ol class="q-breakdown">${questions.map((q) => {
    const share = q.max_marks ? q.marks / q.max_marks : 0;
    const tone = !q.attempted ? "skipped" : share >= 0.75 ? "good" : share >= 0.4 ? "mid" : "low";
    const parts = (q.criteria || []).map((c) => `<li><span>${escapeHtml(c.criterion)}</span><b>${formatMarks(c.marks)} / ${formatMarks(c.max_marks)}</b>${c.comment ? `<small>${escapeHtml(c.comment)}</small>` : ""}</li>`).join("");
    return `<li class="${tone}"><div class="q-head"><b>Q${escapeHtml(q.number)}</b>
        <span class="q-marks">${formatMarks(q.marks)} / ${formatMarks(q.max_marks)}</span>
        ${q.pages?.length ? `<small>page${q.pages.length === 1 ? "" : "s"} ${q.pages.join(", ")}</small>` : ""}
        ${q.attempted === false ? '<span class="pill failed">Not attempted</span>' : ""}</div>
      ${q.comment ? `<p>${escapeHtml(q.comment)}</p>` : ""}
      ${parts ? `<details><summary>Marks by part</summary><ul class="criteria">${parts}</ul></details>` : ""}</li>`;
  }).join("")}</ol>`;
}

function gradeDetails(grade) {
  const many = (grade.questions || []).length > 1;
  const criteria = many ? "" : (grade.criteria || []).map((item) => `<li><span>${escapeHtml(item.criterion)}</span>
      <b>${formatMarks(item.marks)} / ${formatMarks(item.max_marks)}</b>${item.comment ? `<small>${escapeHtml(item.comment)}</small>` : ""}</li>`).join("");
  const points = (title, values) => (values || []).length
    ? `<div><strong>${title}</strong><ul>${values.map((value) => `<li>${escapeHtml(value)}</li>`).join("")}</ul></div>` : "";
  return `${grade.feedback ? `<p>${escapeHtml(grade.feedback)}</p>` : ""}
    <div class="grade-points">${points("Strengths", grade.strengths)}${points("To improve", grade.improvements)}</div>
    ${many ? questionBreakdown(grade.questions) : ""}
    ${criteria ? `<ul class="criteria">${criteria}</ul>` : ""}
    ${grade.transcription ? `<details class="transcript"><summary>Answer as read from the script</summary><pre>${escapeHtml(grade.transcription)}</pre></details>` : ""}`;
}

function renderGrading(job, elapsedSeconds) {
  const request = job.request || {};
  const result = job.result;
  $("#lesson-title").textContent = request.title || "Graded answers";
  const students = request.answer_count ?? result?.summary?.students;
  $("#lesson-meta").textContent = [
    request.course || "",
    students ? `${students} student${students === 1 ? "" : "s"}` : request.scan ? "scanned scripts" : "",
    (request.paper || []).length > 1 ? `${request.paper.length} questions` : "",
    `out of ${request.max_marks || result?.max_marks || ""} marks`,
    job.started_at ? formatDate(job.started_at) : "",
  ].filter(Boolean).join(", ");
  $("#lesson-kicker").textContent = STATUS[job.status]?.label || "Queued";
  $("#raw-data").classList.add("hidden");
  renderSteps(job, false, false);

  const files = (job.artifacts || []).map((artifact) => {
    const label = artifact.type === "csv" ? ["Marks sheet", "CSV for Excel or Google Sheets"] : ["Feedback sheets", "Word, one page per student"];
    return `<a class="download" href="/api/artifacts/${escapeHtml(artifact.id)}" download>
      <span class="file-badge ${escapeHtml(artifact.type)}">${escapeHtml(artifact.type.toUpperCase())}</span>
      <span><strong>${label[0]}</strong><small>${escapeHtml([label[1], formatSize(artifact.size_bytes)].filter(Boolean).join(", "))}</small></span>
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
  else if (job.status === "completed") showNotice("Marking is done. These are suggested marks: check them before sharing.");
  else if (job.status === "content_ready") showNotice(`The marks are ready. Making the report files... (${elapsedSeconds}s)`);
  else if (request.scan && !request.page_count) showNotice(`Reading the scanned pages and finding each student's script... (${elapsedSeconds}s)`);
  else showNotice(`Marking ${request.answer_count === 1 ? "1 answer" : `${request.answer_count || ""} answers`}... (${elapsedSeconds}s). You can leave this page; marking continues.`);

  if (!result) {
    $("#lesson-preview").classList.add("hidden");
    return;
  }
  const summary = result.summary || {};
  const jobId = job.job_id || job.id;
  const rows = (result.grades || []).map((grade) => `<details class="grade-row ${grade.needs_review ? "flagged" : ""}" ${grade.scan_pages?.length ? `data-scan-pages="${grade.scan_pages.join(",")}" data-job="${escapeHtml(jobId)}"` : ""}>
      <summary><strong>${escapeHtml(grade.student)}${grade.source && request.scan ? `<small class="grade-source">${escapeHtml(grade.source)}</small>` : ""}</strong>
        <span class="marks">${formatMarks(grade.marks)} / ${formatMarks(grade.max_marks)}</span>
        <span class="bar"><i style="width:${Math.max(0, Math.min(100, grade.percent || 0))}%"></i></span>
        ${grade.needs_review ? `<span class="pill working" title="${escapeHtml(grade.review_reason || "")}">Check</span>` : '<span></span>'}
      </summary>
      ${grade.review_reason ? `<p class="notice warning">${escapeHtml(grade.review_reason)}</p>` : ""}
      ${gradeDetails(grade)}
      ${grade.scan_pages?.length ? '<div class="scan-pages"></div>' : ""}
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
    ${classReportHtml(result.class_report, result)}
    <div class="panel"><h3>Students</h3><div class="grade-rows">${rows}</div></div>
    ${(result.schemes || []).length > 1 ? `<details class="panel scheme"><summary><h3>Marking schemes used</h3></summary>${(result.paper || []).map((item, index) => {
      const each = result.schemes[index] || {};
      return `<h4>Q${escapeHtml(item.number)}, ${item.marks} marks</h4>${each.teacher_rubric ? `<p>${escapeHtml(each.teacher_rubric)}</p>`
        : `<ul class="criteria">${(each.criteria || []).map((c) => `<li><span>${escapeHtml(c.criterion)}</span><b>${formatMarks(c.max_marks)}</b><small>${escapeHtml(c.what_earns_marks || "")}</small></li>`).join("")}</ul>`}`;
    }).join("")}</details>`
    : `<details class="panel scheme"><summary><h3>Marking scheme used</h3></summary>${schemeText}</details>`}`;
  $("#lesson-preview").classList.remove("hidden");
}

function classReportHtml(report, result) {
  if (!report || !(result.grades || []).length) return "";
  const most = Math.max(1, ...(report.bands || []).map((band) => band.students));
  const bands = (report.bands || []).map((band, index) => `<div class="band b${index}">
      <span class="band-bar"><i style="height:${(100 * band.students) / most}%"></i></span><b>${band.students}</b><small>${escapeHtml(band.label)}</small></div>`).join("");
  const questions = (report.questions || []).filter((q) => q.percent !== null && q.percent !== undefined);
  const questionBars = questions.length > 1 ? `<div class="report-block"><h4>By question</h4><ul class="q-bars">${questions.map((q) => {
    const weakest = (q.weakest_parts || [])[0];
    return `<li class="${q.percent < 40 ? "low" : q.percent < 65 ? "mid" : ""}"><span>Q${escapeHtml(q.number)}</span>
      <span class="bar"><i style="width:${q.percent}%"></i></span><b>${q.percent}%</b>
      ${weakest && weakest.percent < 60 ? `<small>Weakest part: ${escapeHtml(weakest.criterion)} (${weakest.percent}%)</small>` : ""}</li>`;
  }).join("")}</ul></div>` : "";
  const mistakes = (report.common_mistakes || []).map((item) => `<li><strong>${item.question ? `Q${escapeHtml(item.question)}, ` : ""}${escapeHtml(item.mistake)}</strong>
      <small>about ${item.students} student${item.students === 1 ? "" : "s"}</small>${item.reteach_tip ? `<span>Re-teach: ${escapeHtml(item.reteach_tip)}</span>` : ""}</li>`).join("");
  const list = (title, values) => (values || []).length ? `<div class="report-block"><h4>${title}</h4><ul class="plain-list">${values.map((value) => `<li>${escapeHtml(value)}</li>`).join("")}</ul></div>` : "";
  return `<div class="panel class-report"><div class="panel-head"><h3>Class report</h3><span class="score">What to re-teach</span></div>
    ${report.headline ? `<p class="report-headline">${escapeHtml(report.headline)}</p>` : ""}
    <div class="report-grid">
      <div class="report-block"><h4>Marks spread</h4><div class="bands">${bands}</div></div>
      ${questionBars}
    </div>
    ${mistakes ? `<div class="report-block"><h4>Common mistakes</h4><ul class="mistake-list">${mistakes}</ul></div>` : ""}
    <div class="report-grid">${list("What went well", report.strengths)}${list("Next lesson", report.next_lesson)}</div>
  </div>`;
}

// Scanned scripts: show a student's pages when their row is opened (loaded only then).
document.addEventListener("toggle", (event) => {
  const row = event.target;
  if (!(row instanceof HTMLDetailsElement) || !row.open || !row.dataset.scanPages) return;
  const box = row.querySelector(".scan-pages");
  if (!box || box.childElementCount) return;
  box.innerHTML = row.dataset.scanPages.split(",").map((index, position) => {
    const url = `/api/jobs/${encodeURIComponent(row.dataset.job)}/pages/${Number(index) + 1}`;
    return `<a href="${url}" target="_blank" rel="noopener"><img src="${url}" loading="lazy" alt="Page ${position + 1}"><small>Page ${position + 1}</small></a>`;
  }).join("");
}, true);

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
        <small>${item.members} student${item.members === 1 ? "" : "s"}${item.join_code ? `, code ${escapeHtml(item.join_code)}` : ""}${item.is_archived ? ", archived" : ""}</small>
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
    $("#join-meta").textContent = [info.subject, `Teacher: ${info.teacher}`].filter(Boolean).join(", ");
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
    if (!$("#join-confirm-name").value) $("#join-confirm-name").value = state.me?.name || "";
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
  return `<div class="quiz-share"><span class="pill ${status[1]}">${status[0]}</span><small>${quiz.question_count} questions, code ${escapeHtml(quiz.code)}</small>${score}${action}</div>`;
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
        <div class="share-top"><span><small>${label}, ${formatDate(share.created_at)}</small>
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
      pill = [`${item.submissions} submitted${item.graded ? `, ${item.graded} marked` : ""}`, item.grades_released ? "ready" : "working"];
    } else if (item.grade) {
      pill = [`${formatMarks(item.grade.marks)} / ${item.max_marks}`, "ready"];
    } else {
      pill = item.submitted ? ["Submitted", "ready"] : item.accepting ? ["To do", "working"] : ["Closed", "failed"];
    }
    return `<button class="lesson-row" data-go="#/assignment/${escapeHtml(item.id)}">
      <span class="row-icon">✎</span>
      <span><strong>${escapeHtml(item.title)}</strong><small>${item.max_marks} marks, ${formatDate(item.created_at)}</small></span>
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
    $("#class-kicker").textContent = classroom.is_archived ? "Archived class" : (classroom.subject || "Class");
    $("#class-meta").textContent = [
      `${classroom.members} student${classroom.members === 1 ? "" : "s"}`,
      staff ? "" : `Teacher: ${classroom.teacher}`,
    ].filter(Boolean).join(", ");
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
          <span><strong>${escapeHtml(member.name || member.email)}</strong><small>${escapeHtml(member.email)}, joined ${formatDate(member.joined_at)}</small></span>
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
    const paperMode = $('input[name="as-kind"]:checked').value === "paper";
    const questions = paperMode ? readPaper("as-paper") : [];
    if (paperMode) {
      const problem = checkPaper(questions);
      if (problem) return alert(problem);
    } else if (!$("#as-question").value.trim()) {
      return alert("Type the question first.");
    }
    const created = await api(`/api/classes/${state.classroom.id}/assignments`, {
      method: "POST",
      body: JSON.stringify({
        title: $("#as-title").value.trim(),
        question: paperMode ? "" : $("#as-question").value.trim(),
        model_answer: paperMode ? "" : $("#as-model").value.trim(),
        rubric: paperMode ? "" : $("#as-rubric").value.trim(),
        max_marks: paperMode ? 10 : +$("#as-marks").value || 10,
        language: $("#as-language").value.trim() || "English",
        questions,
      }),
    });
    event.target.reset();
    $("#as-paper").innerHTML = "";
    syncAssignmentKind();
    $("#assignment-details").open = false;
    go(`#/assignment/${created.id}`);
  } catch (error) {
    alert(error.message);
  }
};

// ---------------------------------------------------------------------------
// Assignments: students submit; teachers get suggested marks, adjust and release
// ---------------------------------------------------------------------------

function syncSubmissionFiles() {
  const files = [...$("#submission-files").files];
  $("#submission-label").textContent = files.length
    ? files.map((file) => file.name).join(", ")
    : "Add photos of your written answer";
}
wireDropZone($("#submission-drop"), $("#submission-files"), syncSubmissionFiles);

function studentGradeCard(grade, maxMarks, submission) {
  if (!grade) return "";
  return `<div class="panel grade-card"><span class="overline">YOUR MARKS</span>
    <div class="grade-score"><b>${formatMarks(grade.marks)}</b><span>/ ${maxMarks}</span></div>
    ${gradeDetails({ ...grade, transcription: "" })}
    ${studentPages(grade, submission)}</div>`;
}

// The student's own pages, each labelled with the questions found on it and their marks.
function studentPages(grade, submission) {
  if (!submission || !(submission.files || []).length || !(grade.questions || []).length) return "";
  const sources = grade.page_sources || [];
  const onPage = (pageNumber) => grade.questions.filter((q) => (q.pages || []).includes(pageNumber));
  const cards = sources.map(([fileIndex, pageInFile], position) => {
    const file = submission.files.find((item) => item.index === fileIndex);
    if (!file) return "";
    const url = `/api/submissions/${encodeURIComponent(submission.id)}/files/${fileIndex}`;
    const isImage = /\.(png|jpe?g|webp)$/i.test(file.name);
    const chips = onPage(position + 1).map((q) => {
      const share = q.max_marks ? q.marks / q.max_marks : 0;
      return `<span class="page-chip ${share >= 0.75 ? "good" : share >= 0.4 ? "mid" : "low"}">Q${escapeHtml(q.number)}, ${formatMarks(q.marks)}/${formatMarks(q.max_marks)}</span>`;
    }).join("");
    return `<figure class="student-page">${chips ? `<div class="page-chips">${chips}</div>` : ""}
      ${isImage ? `<a href="${url}" target="_blank" rel="noopener"><img src="${url}" loading="lazy" alt="Your page ${position + 1}"></a>`
        : `<a class="page-file" href="${url}" target="_blank" rel="noopener">${escapeHtml(file.name)}<small>page ${pageInFile + 1}</small></a>`}
      <figcaption>Page ${position + 1}</figcaption></figure>`;
  }).join("");
  return cards ? `<div class="student-pages"><h4>Your pages</h4><p class="field-hint">Each page shows which answers the marker found on it.</p><div class="page-grid">${cards}</div></div>` : "";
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
    $("#assignment-question").innerHTML = (item.paper || []).length
      ? `<ol class="paper-view">${item.paper.map((q) => `<li><b>Q${escapeHtml(q.number)}</b><span>${escapeHtml(q.question)}</span><small>${q.marks} marks</small></li>`).join("")}</ol>`
      : escapeHtml(item.question);
    if (isStudent()) {
      renderStudentAssignment(item);
      return;
    }
    renderStaffAssignment(item);
    const job = item.latest_grading_job;
    if (job && !TERMINAL.includes(job.status)) {
      setNotice("#assignment-message", "Marking the answers. This page updates when it is done.");
      await sleep(3000);
      if (token === state.pollToken) openAssignment(assignmentId);
    }
  } catch (error) {
    setNotice("#assignment-message", error.message, "error");
  }
}

function renderStudentAssignment(item) {
  $("#assignment-meta").textContent = `${item.max_marks} marks, ${item.accepting ? "accepting answers" : "closed"}`;
  $("#assignment-grade").innerHTML = studentGradeCard(item.grade, item.max_marks, item.my_submission);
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
  $("#assignment-meta").textContent = `${item.class_name}, ${item.max_marks} marks, ${item.language}`;
  $("#assignment-count").textContent = `${item.submissions.length} of ${item.members} submitted, ${marked} marked`;
  const running = item.latest_grading_job && !TERMINAL.includes(item.latest_grading_job.status);
  $("#assignment-actions").innerHTML = `
    <button class="secondary-button" type="button" data-assignment="accepting">${item.accepting ? "Stop accepting answers" : "Accept answers again"}</button>
    <button class="secondary-button" type="button" data-assignment="release" ${marked ? "" : "disabled"}>${item.grades_released ? "Hide marks from students" : "Release marks to students"}</button>
    <button class="primary-button inline" type="button" data-assignment="grade" ${item.submissions.length && !running ? "" : "disabled"}>${running ? "Marking..." : marked ? "Mark again" : "Mark all"}</button>`;
  $("#assignment-missing").textContent = item.not_submitted.length ? `Not submitted yet: ${item.not_submitted.join(", ")}` : "";
  $("#submission-table").innerHTML = item.submissions.length ? item.submissions.map((submission) => {
    const grade = submission.grade;
    const files = submission.files.map((file) => `<a href="/api/submissions/${escapeHtml(submission.id)}/files/${file.index}" target="_blank" rel="noopener">${escapeHtml(file.name)}</a>`).join(", ");
    return `<details class="grade-row ${grade?.needs_review ? "flagged" : ""}">
      <summary><strong>${escapeHtml(submission.name || submission.email)}</strong>
        <span class="marks">${grade ? `${formatMarks(grade.marks)} / ${item.max_marks}` : "Not marked"}</span>
        <span class="bar"><i style="width:${grade ? Math.max(0, Math.min(100, grade.percent || 0)) : 0}%"></i></span>
        ${grade?.teacher_edited ? '<span class="pill ready">Your marks</span>' : grade?.needs_review ? '<span class="pill working">Check</span>' : "<span></span>"}
      </summary>
      <p class="field-hint">${escapeHtml(submission.email)}, submitted ${formatTime(submission.submitted_at)}${files ? `, ${files}` : ""}</p>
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
    setNotice("#assignment-message", "Marks saved. They are kept even if you mark again.");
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
  const source = quizSource();
  // The topic block also holds level, language and focus, which the photo/file source uses too.
  $$(".quiz-source").forEach((block) => block.classList.toggle("hidden",
    !(block.dataset.source === source || (block.dataset.source === "topic" && source === "material"))));
  $("#quiz-topic").closest(".field").classList.toggle("hidden", source !== "topic");
  $("#quiz-types").classList.toggle("hidden", !["topic", "material"].includes(source));
  $("#quiz-count").closest(".field").classList.toggle("hidden", source === "manual");
}
$$('input[name="quiz-source"]').forEach((input) => input.addEventListener("change", syncQuizSource));
function syncQuizMaterial() {
  const file = $("#quiz-material").files[0];
  $("#quiz-material-label").textContent = file ? `${file.name}, ${formatSize(file.size)}` : "Photograph a textbook page, or choose a PDF or Word file";
  if (file) $("#quiz-document").value = "";
}
wireDropZone($("#quiz-material-zone"), $("#quiz-material"), syncQuizMaterial);

function quizTypes() {
  const picked = [...$$("#quiz-types input:checked")].map((input) => input.value);
  return picked.length ? picked : ["choice"];
}

const QUIZ_STATUS = { draft: ["Draft", "working"], open: ["Open", "ready"], closed: ["Closed", "failed"] };

async function refreshQuizzes() {
  syncQuizSource();
  try {
    const [quizzes, jobs, classes, documents] = await Promise.all([
      api("/api/quizzes"), loadJobs(), api("/api/classes"), loadDocuments().catch(() => []),
    ]);
    $("#quiz-document").innerHTML = '<option value="">None</option>' + documents
      .filter((doc) => doc.status !== "failed")
      .map((doc) => `<option value="${escapeHtml(doc.id)}">${escapeHtml(doc.filename)}</option>`).join("");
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
        <span class="row-icon review">${quiz.mode === "live" ? "▶" : "▦"}</span>
        <span><strong>${escapeHtml(quiz.title)}</strong><small>${quiz.question_count} questions, ${quiz.response_count} answers, code ${escapeHtml(quiz.code)}, ${formatDate(quiz.created_at)}</small></span>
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
      types: quizTypes(),
    });
  } else if (source === "material") {
    if (!$("#quiz-material").files[0] && !$("#quiz-document").value) {
      alert("Choose a photo or file, or pick one of your uploaded files.");
      return;
    }
  } else if (source === "lesson") {
    if (!$("#quiz-lesson").value) {
      alert("Create a lesson first, or choose \"Write them for me\".");
      return;
    }
    payload.lesson_job_id = $("#quiz-lesson").value;
  } else {
    payload.questions = [{ type: "choice", question: "Type your first question here", options: ["Option A", "Option B", "Option C", "Option D"], answer: 0, explanation: "" }];
  }
  const button = $("#submit-quiz");
  button.disabled = true;
  button.querySelector("span").textContent = ["topic", "material"].includes(source) ? "Writing questions..." : "Making the quiz...";
  try {
    let quiz;
    if (source === "material") {
      const form = new FormData();
      if ($("#quiz-material").files[0]) form.append("file", $("#quiz-material").files[0]);
      else form.append("document_id", $("#quiz-document").value);
      form.append("title", payload.title);
      form.append("count", String(payload.count));
      form.append("level", $("#quiz-level").value);
      form.append("language", $("#quiz-language").value.trim() || "English");
      form.append("instructions", $("#quiz-instructions").value.trim());
      form.append("types", quizTypes().join(","));
      if (payload.class_id) form.append("class_id", payload.class_id);
      quiz = await parseApiResponse(await fetch("/api/quizzes/from-material", { method: "POST", body: form }),
        "/api/quizzes/from-material");
    } else {
      quiz = await api("/api/quizzes", { method: "POST", body: JSON.stringify(payload) });
    }
    event.target.reset();
    $("#quiz-material-label").textContent = "Photograph a textbook page, or choose a PDF or Word file";
    syncQuizSource();
    go(`#/quiz/${quiz.id}`);
  } catch (error) {
    alert(error.message);
  } finally {
    button.disabled = false;
    button.querySelector("span").textContent = "Make the quiz";
  }
};

const QUESTION_TYPES = { choice: "Multiple choice", true_false: "True or false", number: "Number answer" };

function questionEditor(question, index) {
  const kind = question.type || "choice";
  const typePick = `<select class="question-type" aria-label="Question type">${Object.entries(QUESTION_TYPES)
    .map(([value, label]) => `<option value="${value}" ${kind === value ? "selected" : ""}>${label}</option>`).join("")}</select>`;
  let body;
  if (kind === "number") {
    body = `<div class="number-fields">
      <label class="field">Correct answer <input class="number-value" inputmode="decimal" maxlength="30" value="${question.value ?? ""}" placeholder="e.g. 9.8"></label>
      <label class="field"><span class="label-line">Allowed error <span class="optional">±</span></span><input class="number-tolerance" inputmode="decimal" maxlength="20" value="${question.tolerance || 0}"></label>
      <label class="field"><span class="label-line">Unit <span class="optional">optional</span></span><input class="number-unit" maxlength="30" value="${escapeHtml(question.unit || "")}" placeholder="e.g. m/s²"></label>
    </div><small class="field-hint">Students type a number. Answers within the allowed error count as right.</small>`;
  } else {
    const fixed = kind === "true_false";
    const options = question.options.map((option, optionIndex) => `<li class="option-row">
      <label class="correct-pick" title="Correct answer"><input type="radio" name="answer-${index}" value="${optionIndex}" ${question.answer === optionIndex ? "checked" : ""}><span>${LETTERS[optionIndex]}</span></label>
      <input class="option-text" maxlength="300" value="${escapeHtml(option)}" aria-label="Option ${LETTERS[optionIndex]}">
      ${fixed ? "" : `<button class="icon-text" type="button" data-remove-option="${optionIndex}" aria-label="Remove option" ${question.options.length <= 2 ? "disabled" : ""}>×</button>`}
    </li>`).join("");
    body = `<ol class="option-list">${options}</ol>
    <div class="question-foot">
      ${fixed ? "" : `<button class="text-button" type="button" data-add-option ${question.options.length >= 6 ? "disabled" : ""}>+ Option</button>`}
      <small>Pick the letter of the correct answer.</small>
    </div>`;
  }
  return `<li class="question-card" data-index="${index}">
    <div class="question-top"><b>${index + 1}</b>
      <textarea class="question-text-input" maxlength="600" rows="2" aria-label="Question ${index + 1}">${escapeHtml(question.question)}</textarea>
      <div class="question-side">${typePick}<button class="text-button danger" type="button" data-remove-question>Remove</button></div></div>
    ${body}
    <label class="field"><span class="label-line">Why it is right <span class="optional">shown after answering</span></span>
      <input class="explanation-input" maxlength="800" value="${escapeHtml(question.explanation || "")}"></label>
  </li>`;
}

function readQuestions() {
  return [...$$("#quiz-questions .question-card")].map((card) => {
    const type = card.querySelector(".question-type").value;
    const base = {
      type,
      question: card.querySelector(".question-text-input").value.trim(),
      explanation: card.querySelector(".explanation-input").value.trim(),
    };
    if (type === "number") {
      const raw = card.querySelector(".number-value").value.trim().replace(/,/g, "");
      return {
        ...base, options: [], answer: null,
        value: raw === "" || Number.isNaN(Number(raw)) ? null : Number(raw),
        tolerance: Math.abs(Number(card.querySelector(".number-tolerance").value.replace(/,/g, "")) || 0),
        unit: card.querySelector(".number-unit").value.trim(),
      };
    }
    return {
      ...base,
      options: [...card.querySelectorAll(".option-text")].map((input) => input.value.trim()),
      answer: Number(card.querySelector('input[type="radio"]:checked')?.value ?? -1),
    };
  });
}

function retype(question, type) {
  if (type === question.type) return question;
  if (type === "number") return { ...question, type, options: [], answer: null, value: null, tolerance: 0, unit: "" };
  if (type === "true_false") return { ...question, type, options: ["True", "False"], answer: 0 };
  const options = question.type === "choice" ? question.options : ["", "", "", ""];
  return { ...question, type, options, answer: 0 };
}

function drawQuestions(questions) {
  state.quizEditTypes = questions.map((question) => question.type || "choice");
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
$("#quiz-questions").addEventListener("change", (event) => {
  const select = event.target.closest(".question-type");
  if (!select) return;
  const questions = readQuestions();
  const index = Number(select.closest(".question-card").dataset.index);
  const before = { ...questions[index], type: state.quizEditTypes?.[index] || "choice" };
  questions[index] = retype(before, select.value);
  state.quizDirty = true;
  drawQuestions(questions);
});
$("#quiz-add-question").onclick = () => {
  const questions = readQuestions();
  if (questions.length >= 30) return alert("A quiz can have at most 30 questions.");
  questions.push({ type: "choice", question: "", options: ["", "", "", ""], answer: 0, explanation: "" });
  state.quizDirty = true;
  drawQuestions(questions);
  $$("#quiz-questions .question-text-input")[questions.length - 1].focus();
};

function validateQuestions(questions) {
  for (const [index, question] of questions.entries()) {
    if (!question.question) return `Question ${index + 1} has no text.`;
    if (question.type === "number") {
      if (question.value === null) return `Type the correct number for question ${index + 1}.`;
      continue;
    }
    const filled = question.options.filter(Boolean);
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
    const head = `<div class="stat-head"><strong>${stat.question_html || escapeHtml(stat.question)}</strong><b>${percent === null ? "–" : `${percent}%`}</b></div>`;
    if (stat.type === "number") {
      const wrong = (stat.common_wrong_values || []).map(([value, count]) => `${escapeHtml(value)} (${count})`).join(", ");
      return `<li class="${tone}">${head}
        <p class="number-stat"><span class="right-answer">Answer: ${escapeHtml(stat.correct_text)}</span>, ${stat.correct} of ${stat.answered} right</p>
        ${wrong && percent !== null && percent < 75 ? `<small>Common wrong answers: ${wrong}. Worth going over.</small>` : ""}</li>`;
    }
    return `<li class="${tone}">${head}
      <ul class="option-bars">${stat.options.map((option, index) => `<li class="${index === stat.answer ? "right" : index === stat.common_wrong ? "wrong" : ""}">
        <span>${LETTERS[index]}. ${(stat.options_html || [])[index] || escapeHtml(option)}</span><span class="bar"><i style="width:${(100 * stat.counts[index]) / most}%"></i></span><b>${stat.counts[index]}</b></li>`).join("")}</ul>
      ${stat.common_wrong !== null && percent !== null && percent < 75 ? `<small>Most common wrong answer: ${LETTERS[stat.common_wrong]}. Worth going over.</small>` : ""}
    </li>`;
  }).join("");
  $("#quiz-board").innerHTML = (quiz.responses || []).length ? quiz.responses.map((response, index) => `<li>
      <b>${index + 1}</b>
      <span><strong>${hide ? `Student ${index + 1}` : escapeHtml(response.name)}</strong><small>${hide ? "" : escapeHtml(response.roll_number || response.email || "")}</small></span>
      <span class="board-score">${quiz.mode === "live" ? `${response.points} pts` : `${response.score} / ${response.total}`}</span>
      <small>${quiz.mode === "live" ? `${response.score} / ${response.total} right` : formatSeconds(response.seconds_taken)}</small></li>`).join("")
    : '<li class="empty"><span>Answers appear here as students submit.</span></li>';
}

function renderQuiz(quiz) {
  state.quiz = quiz;
  const status = QUIZ_STATUS[quiz.status] || ["", ""];
  $("#quiz-heading").textContent = quiz.title;
  $("#quiz-kicker").textContent = `Quiz, ${status[0].toLowerCase()}`;
  $("#quiz-meta").textContent = [
    `${quiz.questions.length} questions`, quiz.language !== "English" ? quiz.language : "", `code ${quiz.code}`, formatDate(quiz.created_at),
  ].filter(Boolean).join(", ");
  const seconds = [10, 20, 30, 45, 60, 90].map((value) => `<option value="${value}" ${value === (quiz.seconds_per_question || 20) ? "selected" : ""}>${value} s a question</option>`).join("");
  const live = quiz.mode === "live";
  const actions = {
    draft: `<button class="primary-button inline" data-quiz="game">▶ Play as a class game</button>
      <select id="quiz-seconds" class="compact-select" aria-label="Time for each question">${seconds}</select>
      <button class="secondary-button" data-quiz="open">Open self-paced</button><button class="secondary-button" data-quiz="delete">Delete</button>`,
    open: live
      ? '<button class="primary-button inline" data-quiz="screen">Show the game screen</button><button class="secondary-button" data-quiz="end">End the game</button>'
      : '<button class="primary-button inline danger-fill" data-quiz="close">Close the quiz</button>',
    closed: live
      ? '<button class="secondary-button" data-quiz="screen">Show the podium</button><button class="secondary-button" data-quiz="restart">Clear answers and edit</button><button class="secondary-button" data-quiz="delete">Delete</button>'
      : '<button class="secondary-button" data-quiz="open">Reopen</button><button class="secondary-button" data-quiz="restart">Clear answers and edit</button><button class="secondary-button" data-quiz="delete">Delete</button>',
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
    setNotice("#quiz-message", "Check the questions, then start. Play it as a game on the projector, or open it for students to answer at their own pace.");
    return;
  }
  $("#quiz-url").textContent = quiz.play_url;
  $("#quiz-code").textContent = quiz.code;
  const qr = `/api/quizzes/${encodeURIComponent(quiz.id)}/qr.png?v=${quiz.code}`;
  if (!$("#quiz-qr").src.endsWith(qr)) $("#quiz-qr").src = qr;
  $("#quiz-csv").href = `/api/quizzes/${encodeURIComponent(quiz.id)}/results.csv`;
  $("#quiz-stage").classList.toggle("closed", quiz.status === "closed");
  setNotice("#quiz-message", live
    ? quiz.status === "open" ? "The game is running. Use the game screen to move through the questions." : "The game has finished. Here is how the class did."
    : quiz.status === "open" ? "The quiz is open. Results update every few seconds." : "The quiz is closed. New answers are not accepted.",
    quiz.status === "open" ? "" : "warning");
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
    if ((action === "open" || action === "game") && quiz.status === "draft" && state.quizDirty) await saveQuiz();
    if (action === "game") {
      await api(`/api/quizzes/${quiz.id}/live/start`, { method: "POST", body: JSON.stringify({ seconds: +($("#quiz-seconds")?.value || 20) }) });
      state.quizDirty = false;
      openGameHost(quiz.id);
      return;
    }
    if (action === "screen") return openGameHost(quiz.id);
    if (action === "end") {
      if (!confirm("End the game now and show the podium?")) return;
      await api(`/api/quizzes/${quiz.id}/live/end`, { method: "POST" });
      state.pollToken += 1;
      openQuiz(quiz.id);
      return;
    }
    await api(`/api/quizzes/${quiz.id}/${action}`, { method: "POST" });
    state.quizDirty = false;
    state.pollToken += 1;
    openQuiz(quiz.id);
  } catch (error) {
    setNotice("#quiz-message", error.message, "error");
  }
});

$("#quiz-hide-names").addEventListener("change", () => state.quiz && renderQuizStats(state.quiz));

// ---------------------------------------------------------------------------
// Game screen (projector): lobby -> question -> reveal -> ... -> podium
// ---------------------------------------------------------------------------

const GAME_SHAPES = ["▲", "◆", "●", "■", "★", "⬟"];
const host = { quizId: "", timer: 0, view: null, key: "", deadline: 0, busy: false };

function openGameHost(quizId) {
  host.quizId = quizId;
  host.key = "";
  $("#game-host").classList.remove("hidden");
  $("#game-host").requestFullscreen?.().catch(() => {});
  pollGameHost();
}

function closeGameHost() {
  clearTimeout(host.timer);
  host.timer = 0;
  host.quizId = "";
  $("#game-host").classList.add("hidden");
  if (document.fullscreenElement) document.exitFullscreen?.().catch(() => {});
  if (state.quiz) { state.pollToken += 1; openQuiz(state.quiz.id); }
}

async function pollGameHost() {
  clearTimeout(host.timer);
  if (!host.quizId) return;
  try {
    const view = await api(`/api/quizzes/${encodeURIComponent(host.quizId)}/live`);
    renderGameHost(view);
    // Everyone has answered, or time ran out: show the answer by itself.
    if (view.phase === "question" && !host.busy && (view.seconds_left <= 0 || (view.players && view.answered >= view.players))) {
      await gameStep("reveal");
      return;
    }
  } catch (error) {
    $("#game-status").textContent = error.message;
  }
  host.timer = setTimeout(pollGameHost, host.view?.phase === "podium" ? 5000 : 1000);
}

async function gameStep(step) {
  if (host.busy) return;
  host.busy = true;
  try {
    renderGameHost(await api(`/api/quizzes/${encodeURIComponent(host.quizId)}/live/${step}`, { method: "POST" }));
  } catch (error) {
    $("#game-status").textContent = error.message;
  } finally {
    host.busy = false;
  }
  host.timer = setTimeout(pollGameHost, 1000);
}

function hostTiles(question, reveal) {
  if (question.type === "number") {
    return reveal
      ? `<div class="host-number"><span>Answer</span><strong>${reveal.correct_html || escapeHtml(reveal.correct_text)}</strong>
          <small>${reveal.right} right, ${reveal.wrong} wrong</small></div>`
      : `<div class="host-number waiting"><span>Type the answer on your phone${question.unit ? ` (in ${escapeHtml(question.unit)})` : ""}</span></div>`;
  }
  const most = reveal ? Math.max(1, ...reveal.counts) : 1;
  return `<div class="host-tiles n${question.options.length}">${question.options.map((option) => {
    const right = reveal && option.index === reveal.answer;
    const faded = reveal && !right;
    const count = reveal ? reveal.counts[option.index] || 0 : 0;
    return `<div class="host-tile c${option.index % 6} ${right ? "right" : ""} ${faded ? "faded" : ""}">
      <span class="shape" aria-hidden="true">${GAME_SHAPES[option.index % 6]}</span>
      <span class="text">${option.html || escapeHtml(option.text)}</span>
      ${reveal ? `<span class="count"><i style="height:${(100 * count) / most}%"></i><b>${count}</b></span>` : ""}
      ${right ? '<span class="tick">✓</span>' : ""}</div>`;
  }).join("")}</div>`;
}

function renderGameHost(view) {
  host.view = view;
  host.deadline = Date.now() + (view.seconds_left || 0) * 1000;
  $("#game-title").textContent = view.title;
  $("#game-progress").textContent = view.index >= 0 && view.phase !== "lobby" ? `Question ${Math.min(view.index + 1, view.total)} of ${view.total}` : `${view.total} questions`;
  const next = $("#game-next");
  next.textContent = { lobby: view.players ? "Start ▶" : "Waiting for players...", question: "Show the answer", reveal: view.index + 1 >= view.total ? "Show the podium 🏆" : "Next question ▶", podium: "Close" }[view.phase] || "Next";
  next.disabled = view.phase === "lobby" && !view.players;
  $("#game-end").classList.toggle("hidden", view.phase === "podium" || view.phase === "lobby");
  $("#game-status").textContent = view.phase === "question" ? `${view.answered || 0} of ${view.players} answered`
    : `${view.players} player${view.players === 1 ? "" : "s"}`;
  const key = `${view.phase}:${view.index}:${view.phase === "lobby" ? view.players : ""}`;
  if (key === host.key && view.phase === "question") { updateHostClock(); return; }
  host.key = key;
  const body = $("#game-body");
  if (view.phase === "lobby") {
    const qr = `/api/quizzes/${encodeURIComponent(view.id)}/qr.png?v=${view.code}`;
    body.innerHTML = `<div class="host-lobby">
      <div class="host-join"><img class="qr" src="${qr}" alt="QR code to join">
        <div><span>Scan, or go to</span><strong class="host-url">${escapeHtml(view.play_url)}</strong>
          <span>Game code</span><strong class="host-code">${escapeHtml(view.code)}</strong></div></div>
      <div class="host-players"><b>${view.players}</b> joined
        <div class="host-names">${view.names.map((name) => `<span>${escapeHtml(name)}</span>`).join("")}</div></div></div>`;
  } else if (view.phase === "question" && view.question) {
    body.innerHTML = `<div class="host-question"><span class="host-clock" id="host-clock"></span>
      <h2>${view.question.question_html || escapeHtml(view.question.question)}</h2></div>${hostTiles(view.question, null)}`;
    updateHostClock();
  } else if (view.phase === "reveal" && view.question) {
    const board = view.leaderboard.slice(0, 5).map((row) => `<li><b>${row.rank}</b><span>${escapeHtml(row.name)}</span><strong>${row.points}</strong></li>`).join("");
    body.innerHTML = `<div class="host-question small"><h2>${view.question.question_html || escapeHtml(view.question.question)}</h2></div>
      <div class="host-reveal">${hostTiles(view.question, view.reveal)}
        <aside class="host-board"><h3>Leaderboard</h3><ol>${board || "<li>No answers yet</li>"}</ol></aside></div>
      ${view.reveal?.explanation_html ? `<p class="host-why">${view.reveal.explanation_html}</p>` : ""}`;
  } else if (view.phase === "podium") {
    const [first, second, third] = view.leaderboard;
    const step = (row, place) => row ? `<div class="podium-step p${place}"><span class="podium-name">${escapeHtml(row.name)}</span>
      <span class="podium-points">${row.points} pts</span><div class="podium-block">${place}</div></div>` : `<div class="podium-step p${place} empty"></div>`;
    const rest = view.leaderboard.slice(3, 10).map((row) => `<li><b>${row.rank}</b><span>${escapeHtml(row.name)}</span><strong>${row.points}</strong></li>`).join("");
    body.innerHTML = `<div class="host-podium"><h2>🏆 Well played!</h2><div class="podium">${step(second, 2)}${step(first, 1)}${step(third, 3)}</div>
      ${rest ? `<ol class="host-rest" start="4">${rest}</ol>` : ""}</div>`;
  }
}

function updateHostClock() {
  const clock = $("#host-clock");
  if (!clock) return;
  const left = Math.max(0, Math.ceil((host.deadline - Date.now()) / 1000));
  clock.textContent = left;
  clock.classList.toggle("low", left <= 5);
}
setInterval(updateHostClock, 250);

$("#game-next").onclick = () => {
  const phase = host.view?.phase;
  if (phase === "podium") return closeGameHost();
  gameStep(phase === "question" ? "reveal" : "next");
};
$("#game-end").onclick = () => confirm("End the game now and show the podium?") && gameStep("end");
$("#game-exit").onclick = closeGameHost;
document.addEventListener("keydown", (event) => {
  if ($("#game-host").classList.contains("hidden")) return;
  if (event.key === "Escape") closeGameHost();
  if ((event.key === " " || event.key === "Enter" || event.key === "ArrowRight") && !$("#game-next").disabled) {
    event.preventDefault();
    $("#game-next").click();
  }
});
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

// ---------------------------------------------------------------------------
// Account, consent and privacy (Phase 7)
// ---------------------------------------------------------------------------

state.account = null;

// Sign-up details, by kind of account (app/core/profile.py). Asked once after sign-in.
const PROFILE_FIELDS = {
  staff: [
    ["department", "Department", "e.g. Commerce and Management", "text"],
    ["mobile", "Mobile number", "e.g. 98765 43210", "tel"],
    ["experience", "Years of experience", "e.g. 7", "number"],
    ["experience_details", "Your experience", "e.g. 7 years teaching corporate finance at an MBA school, and 3 years in banking", "textarea"],
  ],
  student: [
    ["course", "Course", "e.g. MBA", "text"],
    ["batch", "Batch", "e.g. 2025 to 2027", "text"],
    ["specialisation", "Specialisation", "e.g. Finance", "text"],
    ["cgpa", "CGPA (out of 10)", "e.g. 8.2", "number"],
    ["mobile", "Mobile number", "e.g. 98765 43210", "tel"],
  ],
  admin: [],
};

function profileKind(user) {
  if (user.admin) return "admin";
  return isStudentRole(user.role) ? "student" : "staff";
}

// The form fields for this kind of account, filled with what is saved. prefix keeps ids unique.
function profileFieldsHtml(user, profile, prefix) {
  const kind = profileKind(user);
  const value = (key) => escapeHtml((profile || {})[key] || "");
  const field = ([key, label, placeholder, type]) => {
    const optional = kind === "student" && (key === "specialisation" || key === "cgpa");
    const attrs = type === "number" ? (key === "cgpa" ? 'inputmode="decimal" step="0.01" min="0" max="10"' : 'inputmode="decimal" step="0.5" min="0" max="60"')
      : type === "tel" ? 'inputmode="tel" autocomplete="tel" maxlength="20"' : 'maxlength="200"';
    if (type === "textarea") {
      return `<label class="field profile-wide">${escapeHtml(label)}
        <textarea id="${prefix}-${key}" data-profile="${key}" rows="3" maxlength="1000" required placeholder="${escapeHtml(placeholder)}">${value(key)}</textarea></label>`;
    }
    return `<label class="field"><span class="label-line">${escapeHtml(label)}${optional ? ' <span class="optional">or the other</span>' : ""}</span>
      <input id="${prefix}-${key}" data-profile="${key}" type="${type}" ${attrs} placeholder="${escapeHtml(placeholder)}" value="${value(key)}" ${optional ? "" : "required"}></label>`;
  };
  return `
    <label class="field">Name<input id="${prefix}-name" data-profile="name" maxlength="80" autocomplete="name" required
      placeholder="${kind === "student" ? "e.g. Riya Das" : "e.g. Sameer Sharma"}" value="${escapeHtml(user.name || "")}"></label>
    <label class="field">Email<input value="${escapeHtml(user.email || "")}" disabled aria-readonly="true"></label>
    <div class="profile-grid">${PROFILE_FIELDS[kind].map(field).join("")}</div>`;
}

function readProfile(container) {
  const values = {};
  container.querySelectorAll("[data-profile]").forEach((input) => { values[input.dataset.profile] = input.value.trim(); });
  return values;
}

function askForProfile(user) {
  const dialog = $("#name-dialog");
  const kind = profileKind(user);
  $("#name-title").textContent = user.name ? "A few more details" : "Tell us about yourself";
  $("#name-why").textContent = kind === "admin"
    ? "Your name appears in your greeting. You can change it later in Account and privacy."
    : "Asked once, so your teachers and the Kairoz team know who you are. You can change these later in Account and privacy.";
  $("#profile-fields").innerHTML = profileFieldsHtml(user, state.account?.profile || {}, "signup");
  if (!state.account?.profile) {
    api("/api/account").then((account) => {
      state.account = account;
      $("#profile-fields").innerHTML = profileFieldsHtml(user, account.profile || {}, "signup");
    }).catch(() => {});
  }
  dialog.classList.remove("hidden");
  setTimeout(() => dialog.querySelector("input[required]:not([disabled])")?.focus(), 50);
}

function isStudentRole(role) {
  return (role || "").toLowerCase() === "student";
}

async function saveProfile(values) {
  const saved = await api("/api/account/profile", { method: "POST", body: JSON.stringify(values) });
  state.me = { ...state.me, name: saved.name, needs_name: false, needs_profile: saved.needs_profile,
    missing_details: saved.missing_details };
  if (state.account) state.account = { ...state.account, name: saved.name, profile: saved.profile, needs_profile: saved.needs_profile };
  return saved;
}

$("#name-form").onsubmit = async (event) => {
  event.preventDefault();
  const error = $("#name-error");
  const button = event.target.querySelector("button[type=submit]");
  error.classList.add("hidden");
  button.disabled = true;
  try {
    await saveProfile(readProfile($("#profile-fields")));
    $("#name-dialog").classList.add("hidden");
    showWorkspace(state.me);
  } catch (err) {
    error.textContent = err.message;
    error.classList.remove("hidden");
  } finally {
    button.disabled = false;
  }
};

$("#account-profile-form").onsubmit = async (event) => {
  event.preventDefault();
  const note = $("#account-name-note");
  try {
    await saveProfile(readProfile($("#account-profile-fields")));
    note.className = "fine-print";
    note.textContent = "Saved.";
    showWorkspace(state.me);
  } catch (err) {
    note.className = "fine-print form-error";
    note.textContent = err.message;
  }
};

async function checkAccount() {
  try {
    state.account = await api("/api/account");
  } catch (_) {
    return;
  }
  $$(".admin-only").forEach((item) => item.classList.toggle("hidden", !state.account.is_admin));
  const consent = state.account.consent || {};
  const needed = !consent.privacy_accepted || consent.needs_age_check;
  $("#consent-age").classList.toggle("hidden", !consent.needs_age_check);
  $("#consent-dialog").classList.toggle("hidden", !needed);
}

$$('input[name="consent-adult"]').forEach((input) => input.addEventListener("change", () => {
  $("#consent-guardian").classList.toggle("hidden", input.value !== "no" || !input.checked);
}));

$("#consent-form").onsubmit = async (event) => {
  event.preventDefault();
  const adult = $('input[name="consent-adult"]:checked')?.value;
  const needsAge = !$("#consent-age").classList.contains("hidden");
  const error = $("#consent-error");
  error.classList.add("hidden");
  if (needsAge && !adult) {
    error.textContent = "Please tell us whether you are 18 or older.";
    error.classList.remove("hidden");
    return;
  }
  try {
    await api("/api/account/consent", {
      method: "POST",
      body: JSON.stringify({
        privacy_notice: $("#consent-privacy").checked,
        is_adult: needsAge ? adult === "yes" : null,
        guardian_name: $("#guardian-name").value.trim(),
        guardian_email: $("#guardian-email").value.trim(),
        guardian_agrees: $("#guardian-agrees").checked,
      }),
    });
    $("#consent-dialog").classList.add("hidden");
  } catch (err) {
    error.textContent = err.message;
    error.classList.remove("hidden");
  }
};

async function refreshAccount() {
  let account;
  try {
    account = await api("/api/account");
  } catch (error) {
    $("#usage-list").innerHTML = `<li class="empty">${escapeHtml(error.message)}</li>`;
    return;
  }
  state.account = account;
  if (!$("#account-profile-form").contains(document.activeElement)) {
    $("#account-profile-fields").innerHTML = profileFieldsHtml(state.me || account, account.profile || {}, "account");
  }
  const usage = account.usage || {};
  $("#usage-note").textContent = `Since ${new Date(usage.period_start).toLocaleDateString()}. Shown for your information only; nothing is limited.`;
  $("#usage-list").innerHTML = (usage.items || []).map((item) => `
    <li><span>${escapeHtml(item.label)}</span><b>${item.used}</b></li>`).join("");
  const contact = $("#privacy-contact");
  if (account.privacy_contact) {
    contact.href = `mailto:${account.privacy_contact}`;
    contact.textContent = account.privacy_contact;
  }
}

$("#export-data").onclick = async () => {
  const button = $("#export-data");
  button.disabled = true;
  button.textContent = "Preparing your download...";
  try {
    const response = await fetch("/api/account/export");
    if (!response.ok) await parseApiResponse(response, "/api/account/export");
    const blob = await response.blob();
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = `my-data-${new Date().toISOString().slice(0, 10)}.zip`;
    link.click();
    URL.revokeObjectURL(link.href);
  } catch (error) {
    alert(error.message);
  } finally {
    button.disabled = false;
    button.textContent = "Download my data";
  }
};

$("#delete-account").onclick = async () => {
  const typed = prompt("This erases your account, your uploads and everything made from them. It cannot be undone.\n\nType DELETE to confirm.");
  if (!typed) return;
  try {
    const response = await fetch("/api/account/delete", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ confirm: typed }),
    });
    if (!response.ok) await parseApiResponse(response, "/api/account/delete");
    alert("Your account has been deleted.");
    location.href = "/login";
  } catch (error) {
    alert(error.message);
  }
};

// Admin (admin sign-in only): every account with its details and work, and the service overview.
const admin = { users: [], query: "", kind: "all", open: "" };

function adminTab() {
  return $('input[name="admin-tab"]:checked')?.value || "users";
}

$$('input[name="admin-tab"]').forEach((input) => input.addEventListener("change", () => refreshAdmin()));

async function refreshAdmin() {
  if (adminTab() === "overview") return refreshAdminOverview();
  const body = $("#admin-body");
  try {
    const data = await api("/api/admin/users");
    admin.users = data.users;
    const t = data.totals;
    body.innerHTML = `
      ${adminSigninPanel(data.signin, t.waiting)}
      <div class="counts panel"><div><strong>${t.users}</strong><small>Accounts</small></div>
        <div><strong>${t.students}</strong><small>Students</small></div>
        <div><strong>${t.staff}</strong><small>Teachers and researchers</small></div>
        <div><strong>${t.waiting}</strong><small>Waiting for approval</small></div>
        <div><strong>${t.switched_off}</strong><small>Switched off</small></div></div>
      <div class="panel admin-users">
        <div class="admin-filter">
          <input id="admin-search" type="search" placeholder="Search by name, email, department, course or mobile" value="${escapeHtml(admin.query)}" aria-label="Search accounts">
          <select id="admin-kind" aria-label="Kind of account">
            <option value="all">All accounts</option><option value="student">Students</option><option value="staff">Teachers and researchers</option>
            <option value="waiting">Waiting for approval</option><option value="incomplete">Details missing</option></select>
        </div>
        <div id="admin-user-list"></div>
      </div>
      <div id="admin-user-detail"></div>`;
    $("#admin-kind").value = admin.kind;
    $("#admin-search").oninput = (event) => { admin.query = event.target.value; renderAdminUsers(); };
    $("#admin-kind").onchange = (event) => { admin.kind = event.target.value; renderAdminUsers(); };
    renderAdminUsers();
    if (admin.open) openAdminUser(admin.open);
  } catch (error) {
    body.innerHTML = `<p class="empty">${escapeHtml(error.message)}</p>`;
  }
}

// +919876543210 -> +91 98765 43210
function formatMobile(value) {
  const m = String(value || "").match(/^\+91(\d{5})(\d{5})$/);
  return m ? `+91 ${m[1]} ${m[2]}` : String(value || "");
}

function adminDetails(u) {
  const p = u.profile || {};
  if (u.kind === "student") {
    return [p.course, p.batch, p.specialisation, p.cgpa ? `CGPA ${p.cgpa}` : ""].filter(Boolean).join(", ");
  }
  return [p.department, p.experience ? `${p.experience} years` : "", p.experience_details].filter(Boolean).join(", ");
}

function renderAdminUsers() {
  const q = admin.query.trim().toLowerCase();
  const shown = admin.users.filter((u) => {
    if (admin.kind === "waiting") { if (u.access !== "pending") return false; }
    else if (admin.kind === "incomplete" ? u.details_complete : admin.kind !== "all" && u.kind !== admin.kind) return false;
    if (!q) return true;
    return [u.name, u.email, u.profile?.mobile, ...Object.values(u.profile || {})].join(" ").toLowerCase().includes(q);
  });
  const work = (u) => Object.entries(u.work || {}).map(([kind, count]) => `${escapeHtml(kind)} ${count}`).join(", ");
  $("#admin-user-list").innerHTML = shown.length ? `<table class="simple-table admin-table"><thead><tr>
      <th>Name</th><th>Kind</th><th>Details</th><th>Mobile</th><th>Last sign-in</th><th>Work</th><th>Status</th></tr></thead><tbody>
      ${shown.map((u) => `<tr data-admin-user="${escapeHtml(u.id)}" tabindex="0" class="${admin.open === u.id ? "current" : ""}">
        <td><strong>${escapeHtml(u.name || "No name yet")}</strong><small>${escapeHtml(u.email)}</small></td>
        <td>${escapeHtml(u.kind === "student" ? "Student" : "Teacher, researcher")}${u.is_admin ? " <em>admin</em>" : ""}</td>
        <td>${escapeHtml(adminDetails(u)) || (u.details_complete ? "" : '<span class="muted">Not given yet</span>')}</td>
        <td class="nowrap">${escapeHtml(formatMobile(u.profile?.mobile))}</td>
        <td>${u.last_sign_in_at ? formatDate(u.last_sign_in_at) : '<span class="muted">Never</span>'}</td>
        <td>${work(u) || '<span class="muted">None yet</span>'}${u.running ? `<small>${u.running} running</small>` : ""}${u.failed ? `<small class="bad">${u.failed} failed</small>` : ""}</td>
        <td>${adminAccess(u)}</td></tr>`).join("")}
      </tbody></table>` : '<p class="empty">No accounts match.</p>';
}

document.addEventListener("click", (event) => {
  if (event.target.closest("[data-admin-decide]")) return;
  const row = event.target.closest("[data-admin-user]");
  if (row) openAdminUser(row.dataset.adminUser);
});
document.addEventListener("keydown", (event) => {
  const row = event.target.closest?.("[data-admin-user]");
  if (row && event.key === "Enter") openAdminUser(row.dataset.adminUser);
});

async function openAdminUser(id) {
  admin.open = id;
  const box = $("#admin-user-detail");
  if (!box) return;
  $$("[data-admin-user]").forEach((row) => row.classList.toggle("current", row.dataset.adminUser === id));
  box.innerHTML = '<div class="panel"><p class="empty">Loading...</p></div>';
  try {
    const u = await api(`/api/admin/users/${encodeURIComponent(id)}`);
    const p = u.profile || {};
    const labels = u.kind === "student"
      ? [["course", "Course"], ["batch", "Batch"], ["specialisation", "Specialisation"], ["cgpa", "CGPA"], ["mobile", "Mobile"]]
      : [["department", "Department"], ["experience", "Years of experience"], ["experience_details", "Experience"], ["mobile", "Mobile"]];
    const today = u.deep_search_today || {};
    const fmt = (n) => Number(n || 0).toLocaleString("en-IN");
    box.innerHTML = `<div class="panel admin-user">
      <div class="admin-user-head"><div><h3>${escapeHtml(u.name || "No name yet")}</h3>
        <small>${escapeHtml(u.email)}, ${escapeHtml(u.kind_label)}${u.is_admin ? ", admin" : ""}</small></div>
        ${u.is_admin ? "" : `<button class="${u.is_active ? "danger-button" : "secondary-button"}" type="button" data-admin-active="${u.is_active ? "off" : "on"}">${u.is_active ? "Switch off this account" : "Switch this account on again"}</button>`}</div>
      <dl class="admin-facts">
        ${(u.is_admin && !Object.values(p).some(Boolean) ? [] : labels).map(([key, label]) => `<dt>${label}</dt><dd>${escapeHtml(key === "mobile" ? formatMobile(p[key]) : p[key] || "") || '<span class="muted">Not given</span>'}</dd>`).join("")}
        <dt>Access</dt><dd>${adminAccess(u)}</dd>
        <dt>Joined</dt><dd>${formatDate(u.joined_at)}</dd>
        <dt>Last sign-in</dt><dd>${u.last_sign_in_at ? formatDate(u.last_sign_in_at) : "Never"}</dd>
        <dt>Signed in now</dt><dd>${u.signed_in_sessions ? `Yes (${u.signed_in_sessions})` : "No"}</dd>
        <dt>Deep Search today</dt><dd>${fmt(today.used)} of ${fmt(today.limit)} tokens</dd>
      </dl>
      ${(u.usage_this_month?.items || []).some((item) => item.used) ? `<h4>This month</h4><ul class="usage-list">${u.usage_this_month.items.filter((item) => item.used).map((item) => `<li><span>${escapeHtml(item.label || item.kind)}</span><b>${escapeHtml(String(item.used))}</b></li>`).join("")}</ul>` : ""}
      <h4>Latest work</h4>
      ${u.recent_work.length ? `<table class="simple-table"><thead><tr><th>Started</th><th>Tool</th><th>About</th><th>Status</th></tr></thead><tbody>
        ${u.recent_work.map((w) => `<tr><td>${formatDate(w.started_at)}</td><td>${escapeHtml(w.kind)}</td><td>${escapeHtml(w.subject || "")}</td>
          <td>${escapeHtml(adminStatus(w))}${w.error ? `<small class="bad">${escapeHtml(w.error)}</small>` : ""}</td></tr>`).join("")}</tbody></table>`
        : '<p class="empty">No work yet.</p>'}</div>`;
    const toggle = box.querySelector("[data-admin-active]");
    if (toggle) toggle.onclick = async () => {
      const on = toggle.dataset.adminActive === "on";
      if (!on && !confirm(`Switch off ${u.email}? They will be signed out and cannot sign in until an admin switches the account on again.`)) return;
      try {
        await api(`/api/admin/users/${encodeURIComponent(u.id)}/active`, { method: "POST", body: JSON.stringify({ active: on }) });
        refreshAdmin();
      } catch (error) {
        alert(error.message);
      }
    };
  } catch (error) {
    box.innerHTML = `<div class="panel"><p class="empty">${escapeHtml(error.message)}</p></div>`;
  }
}

// Status cell: waiting accounts get Approve and Decline buttons.
function adminAccess(u) {
  if (!u.is_active) return '<b class="bad">Switched off</b>';
  if (u.access === "pending") {
    return `<b class="waiting">Waiting for approval</b><span class="admin-decide">
      <button class="primary-button small" type="button" data-admin-decide="approve" data-id="${escapeHtml(u.id)}">Approve</button>
      <button class="secondary-button small" type="button" data-admin-decide="decline" data-id="${escapeHtml(u.id)}">Decline</button></span>`;
  }
  if (u.access === "declined") {
    return `<b class="bad">Declined</b><span class="admin-decide"><button class="secondary-button small" type="button" data-admin-decide="approve" data-id="${escapeHtml(u.id)}">Approve</button></span>`;
  }
  return u.details_complete ? "Active" : "Active, details missing";
}

const SIGNIN_MODES = [["open", "Open", "Anyone can sign in"], ["approval", "Approval", "New people wait for an admin"],
  ["closed", "Closed", "Nobody can sign in"]];

// Who can sign in, per kind of user, and for all at once. The Kairoz team can always sign in.
function adminSigninPanel(modes, waiting) {
  const row = (kind, label) => `<div class="signin-row"><strong>${label}</strong>
    <div class="signin-modes" role="radiogroup" aria-label="Sign-in for ${label.toLowerCase()}">
      ${SIGNIN_MODES.map(([mode, name, hint]) => `<button type="button" class="${modes[kind] === mode ? "active" : ""} mode-${mode}"
        data-signin-kind="${kind}" data-signin-mode="${mode}" role="radio" aria-checked="${modes[kind] === mode}" title="${hint}">${name}</button>`).join("")}
    </div></div>`;
  return `<div class="panel admin-signin"><div class="admin-signin-head"><div><h3>Who can sign in</h3>
      <p class="field-hint">Open: anyone can sign in. Approval: people who already have access keep it, and new people wait until an admin approves them below. Closed: nobody of that kind can sign in, and anyone signed in is stopped. The Kairoz team can always sign in.</p></div>
      <div class="signin-all"><span>Set all to</span>${SIGNIN_MODES.map(([mode, name]) => `<button type="button" class="secondary-button small" data-signin-all="${mode}">${name}</button>`).join("")}</div></div>
    ${row("student", "Students")}${row("teacher", "Teachers")}${row("researcher", "Researchers")}
    ${waiting ? `<p class="signin-waiting">${waiting === 1 ? "One person is" : `${waiting} people are`} waiting for approval. <button class="text-button" type="button" data-admin-show-waiting>Show them</button></p>` : ""}</div>`;
}

document.addEventListener("click", async (event) => {
  const kindButton = event.target.closest("[data-signin-mode]");
  const allButton = event.target.closest("[data-signin-all]");
  const decide = event.target.closest("[data-admin-decide]");
  const showWaiting = event.target.closest("[data-admin-show-waiting]");
  try {
    if (kindButton) {
      const { signinKind, signinMode } = kindButton.dataset;
      if (signinMode === "closed" && !confirm(`Close sign-in for ${signinKind}s? Anyone of them who is signed in will be stopped at their next step.`)) return;
      await api("/api/admin/access", { method: "POST", body: JSON.stringify({ [signinKind]: signinMode }) });
      refreshAdmin();
    } else if (allButton) {
      const mode = allButton.dataset.signinAll;
      if (mode === "closed" && !confirm("Close sign-in for everyone except the Kairoz team?")) return;
      await api("/api/admin/access", { method: "POST", body: JSON.stringify({ all: mode }) });
      refreshAdmin();
    } else if (decide) {
      event.stopPropagation();
      await api(`/api/admin/users/${encodeURIComponent(decide.dataset.id)}/access`, { method: "POST",
        body: JSON.stringify({ decision: decide.dataset.adminDecide }) });
      refreshAdmin();
    } else if (showWaiting) {
      admin.kind = "waiting";
      renderAdminUsers();
      $("#admin-kind").value = "waiting";
    }
  } catch (error) {
    alert(error.message);
  }
}, true);

function adminStatus(work) {
  if (work.status === "running") return "Running";
  if (work.status === "failed" || work.status === "artifact_failed") return "Failed";
  if (work.kind === "Deep Search" && work.stage) {
    return { review: "Report ready", final: "Report ready", held: "Waiting for review", researching: "Researching",
      needs_input: "Needs a clearer problem", failed: "Stopped" }[work.stage] || work.stage;
  }
  return "Done";
}

async function refreshAdminOverview() {
  const body = $("#admin-body");
  try {
    const data = await api("/api/admin/overview");
    const rows = (items, columns) => items.length
      ? `<table class="simple-table"><thead><tr>${columns.map(([, label]) => `<th>${label}</th>`).join("")}</tr></thead>
         <tbody>${items.map((item) => `<tr>${columns.map(([key]) => `<td>${escapeHtml(String(item[key] ?? ""))}</td>`).join("")}</tr>`).join("")}</tbody></table>`
      : '<p class="empty">Nothing yet.</p>';
    body.innerHTML = `
      <div class="counts panel"><div><strong>${data.users}</strong><small>Users</small></div>
        <div><strong>${data.institutions}</strong><small>Institutions</small></div></div>
      <div class="panel"><h3>Jobs in the last 7 days</h3>${rows(data.jobs_7_days, [["type", "Type"], ["status", "Status"], ["count", "Count"]])}</div>
      <div class="panel"><h3>Use in the last 7 days</h3>${rows(data.usage_7_days, [["kind", "Kind"], ["units", "Count"]])}</div>
      <div class="panel"><h3>Recent failures</h3>${rows(data.recent_failures, [["when", "When"], ["type", "Type"], ["tenant", "Workspace"], ["error", "Error"]])}</div>
      <div class="panel"><h3>Research reports waiting for review</h3><div id="admin-held"><p class="empty">Loading...</p></div></div>`;
    const held = await api("/api/deep-research/admin/held").catch(() => []);
    $("#admin-held").innerHTML = held.length
      ? held.map((item) => `<div class="mini-row"><div><strong>${escapeHtml(item.title || "Report")}</strong>
          <small>${escapeHtml(item.owner)}, ${formatDate(item.started_at)}</small>
          <ul>${item.failing.map((f) => `<li><b>${escapeHtml(f.id)}</b> ${escapeHtml(f.question || "")}${f.problem ? `: ${escapeHtml(f.problem)}` : ""}</li>`).join("")}</ul></div>
          <button class="secondary-button" type="button" data-release="${escapeHtml(item.id)}">Release to the student</button></div>`).join("")
      : '<p class="empty">No reports are waiting.</p>';
  } catch (error) {
    body.innerHTML = `<p class="empty">${escapeHtml(error.message)}</p>`;
  }
}

// ---------------------------------------------------------------------------
// 3D models (Phase 6)
// ---------------------------------------------------------------------------

const models = { viewer: null, current: null, lastPick: null, module: null, answers: new Map(), asking: 0, subject: "" };

async function viewerModule() {
  if (!models.module) models.module = await import("/static/viewer3d.js?v=20261229c");
  return models.module;
}

async function refreshModels() {
  try {
    const [capabilities, list] = await Promise.all([api("/api/models/capabilities"), api("/api/models")]);
    $("#model-max-mb").textContent = capabilities.max_mb;
    $("#model-photo-form").classList.toggle("hidden", !capabilities.photo_to_3d);
    $("#model-list").innerHTML = list.length ? list.map((model) => `
      <div class="doc-row">
        <div><strong>${escapeHtml(model.title)}</strong>
          <small>${escapeHtml(model.format.toUpperCase())}, ${formatSize(model.size_bytes)}${model.source === "photo" ? ", from a photo" : ""}</small></div>
        <div class="row-actions">
          <button class="secondary-button" type="button" data-open-model="${escapeHtml(model.id)}">Open</button>
          <button class="text-button" type="button" data-delete-model="${escapeHtml(model.id)}">Delete</button>
        </div>
      </div>`).join("") : '<p class="empty">No models yet. Upload a GLB, STL or OBJ file.</p>';
    state.models = list;
    $$("[data-open-model]").forEach((button) => { button.onclick = () => openModel(button.dataset.openModel); });
    $$("[data-delete-model]").forEach((button) => {
      button.onclick = async () => {
        if (!confirm("Delete this model?")) return;
        await api(`/api/models/${button.dataset.deleteModel}`, { method: "DELETE" });
        if (models.current === button.dataset.deleteModel) closeModel();
        refreshModels();
      };
    });
  } catch (error) {
    $("#model-list").innerHTML = `<p class="empty">${escapeHtml(error.message)}</p>`;
  }
}

function closeModel() {
  if (models.viewer) models.viewer.dispose();
  models.viewer = null;
  models.current = null;
  $("#model-viewer-panel").classList.add("hidden");
}

async function openModel(id) {
  const model = (state.models || []).find((item) => item.id === id);
  if (!model) return;
  closeModel();
  models.current = id;
  $("#model-viewer-panel").classList.remove("hidden");
  $("#model-title").textContent = model.title;
  $("#model-answer").classList.add("hidden");
  $("#model-card").classList.add("hidden");
  $("#model-explode").value = 0;
  $("#model-wire").checked = false;
  models.answers = new Map();
  models.subject = ""; // what the whole model shows, once a confident answer has said so
  const hover = $("#model-hover");
  const { createViewer } = await viewerModule();
  models.viewer = createViewer($("#model-canvas"), {
    onHover: (name, onPart) => {
      hover.textContent = name;
      hover.classList.toggle("hidden", !(onPart && name));
    },
    onSelect: () => {},
    onPick: (pick) => { models.lastPick = pick; askAboutPart(""); },
  });
  try {
    const info = await models.viewer.load(`/api/models/${id}/file`, model.format);
    $("#model-parts").textContent = info.meshes > 1 ? `${info.meshes} parts` : "1 piece";
    $("#model-explode").disabled = info.meshes < 2;
  } catch (error) {
    $("#model-canvas").innerHTML = `<p class="empty">${escapeHtml(error.message || "This model could not be shown.")}</p>`;
  }
  $("#model-viewer-panel").scrollIntoView({ behavior: "smooth", block: "start" });
}

document.querySelector(".viewer-toolbar").addEventListener("click", (event) => {
  const action = event.target.closest("[data-model]")?.dataset.model;
  const viewer = models.viewer;
  if (!action || !viewer) return;
  if (action === "left") viewer.turn(-20);
  if (action === "right") viewer.turn(20);
  if (action === "in") viewer.zoom(0.8);
  if (action === "out") viewer.zoom(1.25);
  if (action === "reset") { viewer.reset(); $("#model-explode").value = 0; }
  if (action === "focus" && !viewer.focusSelected()) $("#model-hint").textContent = "Tap a part first, then zoom to it.";
  if (action === "isolate" && !viewer.isolate()) $("#model-hint").textContent = "Tap a part first, then show it alone.";
  if (action === "all") viewer.showAll();
});
$("#model-explode").oninput = (event) => models.viewer && models.viewer.setExplode(Number(event.target.value));
$("#model-wire").onchange = (event) => models.viewer && models.viewer.setWireframe(event.target.checked);

function showPartAnswer(answer) {
  const sections = [["What it does", answer.function], ["Where it is", answer.location]]
    .filter(([, text]) => text && String(text).trim());
  $("#answer-part").textContent = answer.part_name;
  $("#answer-text").textContent = answer.explanation;
  $("#answer-sections").innerHTML = sections.map(([title, text]) =>
    `<h4>${escapeHtml(title)}</h4><p>${escapeHtml(text)}</p>`).join("");
  $("#answer-facts").innerHTML = listItems(answer.facts || []);
  $("#answer-confidence").textContent = answer.confidence === "low" ? "Not sure" : "";
  $("#card-part").textContent = answer.part_name;
  $("#card-text").textContent = answer.explanation;
  $("#model-card").classList.remove("hidden");
}

async function askAboutPart(question) {
  const pick = models.lastPick;
  if (!pick || !models.current) return;
  const language = $("#model-language").value || "English";
  // The same part (or the same region of a single-piece model) is explained once per language;
  // tapping it again shows the saved answer without asking again.
  const cacheKey = question ? "" : `${models.current}|${pick.key}|${language}`;
  if (cacheKey && models.answers.has(cacheKey)) {
    showPartAnswer(models.answers.get(cacheKey));
    $("#model-answer").classList.remove("hidden");
    return;
  }
  const ticket = ++models.asking; // only the latest tap or zoom updates the panel
  $("#model-answer").classList.remove("hidden");
  $("#model-card").classList.remove("hidden");
  $("#answer-part").textContent = $("#card-part").textContent = pick.partHint || "Looking...";
  $("#answer-text").textContent = "";
  $("#card-text").textContent = "Finding out what this is...";
  $("#answer-sections").innerHTML = "";
  $("#answer-facts").innerHTML = "";
  $("#answer-confidence").textContent = "";
  try {
    const answer = await api(`/api/models/${models.current}/ask`, {
      method: "POST",
      body: JSON.stringify({ image: pick.image, closeup: pick.closeup || "", part_hint: pick.partHint || "",
        model_parts: models.viewer ? models.viewer.partNames() : [], model_subject: models.subject, question, language }),
    });
    if (cacheKey) models.answers.set(cacheKey, answer);
    if (!models.subject && answer.model_subject && answer.confidence !== "low") models.subject = answer.model_subject;
    if (ticket === models.asking) showPartAnswer(answer);
  } catch (error) {
    if (ticket !== models.asking) return;
    $("#answer-part").textContent = $("#card-part").textContent = "Could not explain this spot";
    $("#answer-text").textContent = $("#card-text").textContent = error.message;
  }
}

$("#model-card-close").onclick = () => $("#model-card").classList.add("hidden");
$("#card-more").onclick = () => $("#model-answer").scrollIntoView({ behavior: "smooth", block: "nearest" });

$("#model-question-form").onsubmit = (event) => {
  event.preventDefault();
  askAboutPart($("#model-question").value.trim());
};

$("#model-file").onchange = () => {
  const file = $("#model-file").files[0];
  $("#model-file-label").textContent = file ? file.name : "Choose a 3D file";
};

$("#model-upload-form").onsubmit = async (event) => {
  event.preventDefault();
  const file = $("#model-file").files[0];
  if (!file) { alert("Choose a .glb, .stl or .obj file first."); return; }
  const button = $("#model-upload-button");
  button.disabled = true;
  button.textContent = "Uploading...";
  try {
    const data = new FormData();
    data.append("file", file);
    const model = await parseApiResponse(await fetch("/api/models", { method: "POST", body: data }), "/api/models");
    event.target.reset();
    $("#model-file-label").textContent = "Choose a 3D file";
    await refreshModels();
    openModel(model.id);
  } catch (error) {
    alert(error.message);
  } finally {
    button.disabled = false;
    button.textContent = "Upload model";
  }
};

$("#model-photo-form").onsubmit = async (event) => {
  event.preventDefault();
  const photo = $("#model-photo").files[0];
  if (!photo) { alert("Choose a photo first."); return; }
  const button = $("#model-photo-button");
  button.disabled = true;
  button.textContent = "Making the model (up to a minute)...";
  try {
    const data = new FormData();
    data.append("photo", photo);
    data.append("title", $("#model-photo-title").value.trim());
    const model = await parseApiResponse(await fetch("/api/models/from-photo", { method: "POST", body: data }),
      "/api/models/from-photo");
    event.target.reset();
    await refreshModels();
    openModel(model.id);
  } catch (error) {
    alert(error.message);
  } finally {
    button.disabled = false;
    button.textContent = "Make 3D model";
  }
};



// ---------------------------------------------------------------------------
// Quick Response: a direct answer to a question, with follow-ups (#/quick, #/quick/<id>)
// ---------------------------------------------------------------------------

const quick = { thread: null };

async function refreshQuick(id) {
  loadQuickThreads();
  if (id) {
    await openThread(id);
  } else {
    quick.thread = null;
    renderQuickEmpty();
    $("#quick-question").focus();
  }
}

function renderQuickEmpty() {
  $("#quick-question").placeholder = isStudent()
    ? "Ask about any topic, assignment or case you are working on"
    : "Ask about a topic, a concept to explain, or anything you are preparing";
  $("#quick-conversation").innerHTML = "";
}

async function loadQuickThreads() {
  try {
    const threads = await api("/api/answers");
    $("#quick-threads").innerHTML = threads.length
      ? threads.map((thread) => `<div class="quick-thread ${quick.thread?.id === thread.id ? "active" : ""}">
          <a href="#/quick/${escapeHtml(thread.id)}"><strong>${escapeHtml(thread.title)}</strong>
            <small>${thread.questions} question${thread.questions === 1 ? "" : "s"}, ${formatDate(thread.updated_at || thread.started_at)}</small></a>
          <button class="text-button danger" type="button" data-quick-delete="${escapeHtml(thread.id)}" aria-label="Delete this conversation">×</button>
        </div>`).join("")
      : '<p class="empty">Your questions will appear here.</p>';
  } catch (error) {
    $("#quick-threads").innerHTML = `<p class="notice error">${escapeHtml(error.message)}</p>`;
  }
}

async function openThread(id) {
  const token = state.pollToken;
  for (;;) {
    let thread;
    try {
      thread = await api(`/api/answers/${encodeURIComponent(id)}`);
    } catch (error) {
      if (token !== state.pollToken) return;
      $("#quick-conversation").innerHTML = `<p class="notice error">${escapeHtml(error.message)}</p>`;
      return;
    }
    if (token !== state.pollToken) return;
    const wasPending = quick.thread?.id === id && quick.thread.turns.some((turn) => turn.status === "pending");
    quick.thread = thread;
    renderThread(thread);
    const pending = thread.turns.some((turn) => turn.status === "pending");
    if (!pending) {
      if (wasPending) loadQuickThreads();
      return;
    }
    await sleep(1500);
    if (token !== state.pollToken) return;
  }
}

function quickInline(text) {
  return escapeHtml(text).replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>").replace(/\n/g, "<br>");
}

function quickBlock(block) {
  const text = block.text || "";
  switch (block.kind) {
    case "heading": return `<h4>${quickInline(text)}</h4>`;
    case "bullets": return `<ul>${(block.items || []).map((item) => `<li>${quickInline(item)}</li>`).join("")}</ul>`;
    case "steps": return `<ol>${(block.items || []).map((item) => `<li>${quickInline(item)}</li>`).join("")}</ol>`;
    case "formula": return `<div class="quick-formula">${block.mathml ? `<div class="math">${block.mathml}</div>` : `<code>${escapeHtml(block.latex || "")}</code>`}
      ${text ? `<p>${quickInline(text)}</p>` : ""}</div>`;
    case "example": return `<div class="quick-example"><span>Example</span><p>${quickInline(text)}</p></div>`;
    case "table": {
      const [head, ...rows] = block.rows || [];
      return `<div class="quick-table"><table><thead><tr>${(head || []).map((cell) => `<th>${quickInline(cell)}</th>`).join("")}</tr></thead>
        <tbody>${rows.map((row) => `<tr>${row.map((cell) => `<td>${quickInline(cell)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
    }
    default: return `<p>${quickInline(text)}</p>`;
  }
}

function quickTurn(turn, last) {
  const question = `<div class="quick-question"><p>${quickInline(turn.question)}</p></div>`;
  if (turn.status === "pending") {
    return `${question}<div class="quick-answer pending"><span class="typing"><i></i><i></i><i></i></span> Writing the answer...</div>`;
  }
  if (turn.status === "failed") {
    return `${question}<div class="quick-answer failed"><p>${escapeHtml(turn.error || "The answer could not be made.")}</p>
      ${last ? '<button class="secondary-button" type="button" data-quick-retry>Try again</button>' : ""}</div>`;
  }
  const answer = turn.answer || {};
  const sources = (answer.sources || []).map((source, index) =>
    source.url
      ? `<li><a href="${escapeHtml(source.url)}" target="_blank" rel="noopener noreferrer">${index + 1}. ${escapeHtml(source.title)}</a></li>`
      : `<li><span>${index + 1}. ${escapeHtml(source.title)}</span></li>`).join("");
  const followUps = last && (answer.follow_ups || []).length
    ? `<div class="quick-chips">${answer.follow_ups.map((text) => `<button type="button" class="quick-chip" data-quick-ask="${escapeHtml(text)}">${escapeHtml(text)}</button>`).join("")}</div>`
    : "";
  return `${question}<article class="quick-answer">
    ${(answer.blocks || []).map(quickBlock).join("")}
    ${sources ? `<div class="quick-sources"><span>Sources</span><ol>${sources}</ol></div>` : ""}
    <div class="quick-actions">
      <button class="text-button" type="button" data-quick-copy="${escapeHtml(turn.id)}">Copy</button>
      <button class="text-button" type="button" data-quick-package="${escapeHtml(turn.id)}">${isStudent() ? "Make a study pack from this" : "Make a full lesson from this"}</button>
    </div>
  </article>${followUps}`;
}

function renderThread(thread) {
  const turns = thread.turns || [];
  $("#quick-conversation").innerHTML = turns.map((turn, index) => quickTurn(turn, index === turns.length - 1)).join("");
  const busy = turns.some((turn) => turn.status === "pending");
  $("#quick-send").disabled = busy;
  $("#quick-question").placeholder = "Ask a follow-up question";
  $$(".quick-thread").forEach((row) => row.classList.toggle("active", row.querySelector("a")?.getAttribute("href") === `#/quick/${thread.id}`));
  const lastTurn = $("#quick-conversation").lastElementChild;
  if (lastTurn && busy) lastTurn.scrollIntoView({ block: "nearest", behavior: "smooth" });
}

async function sendQuick(question) {
  const text = (question || "").trim();
  if (text.length < 2) return;
  const button = $("#quick-send");
  button.disabled = true;
  try {
    const thread = quick.thread
      ? await api(`/api/answers/${encodeURIComponent(quick.thread.id)}/ask`, { method: "POST", body: JSON.stringify({ question: text }) })
      : await api("/api/answers", { method: "POST", body: JSON.stringify({ question: text, use_web_search: $("#quick-web").checked }) });
    $("#quick-question").value = "";
    quick.thread = thread;
    renderThread(thread);
    go(`#/quick/${thread.id}`);
  } catch (error) {
    alert(error.message);
    button.disabled = false;
  }
}

$("#quick-form").onsubmit = (event) => {
  event.preventDefault();
  sendQuick($("#quick-question").value);
};
$("#quick-question").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
    event.preventDefault();
    sendQuick($("#quick-question").value);
  }
});
$("#quick-new").onclick = () => {
  quick.thread = null;
  if (location.hash === "#/quick") refreshQuick();
  else go("quick");
};

document.addEventListener("click", async (event) => {
  const ask = event.target.closest("[data-quick-ask]");
  if (ask) {
    sendQuick(ask.dataset.quickAsk);
    return;
  }
  const copy = event.target.closest("[data-quick-copy]");
  if (copy) {
    const turn = quick.thread?.turns.find((item) => item.id === copy.dataset.quickCopy);
    try {
      await navigator.clipboard.writeText(turn?.text || "");
      copy.textContent = "Copied";
      setTimeout(() => { copy.textContent = "Copy"; }, 1500);
    } catch (_) {
      alert("Copying is blocked in this browser. Select the text and copy it instead.");
    }
    return;
  }
  const make = event.target.closest("[data-quick-package]");
  if (make) {
    const turn = quick.thread?.turns.find((item) => item.id === make.dataset.quickPackage);
    state.prefillTopic = (turn?.question || "").slice(0, 500);
    go("create");
    return;
  }
  if (event.target.closest("[data-quick-retry]") && quick.thread) {
    try {
      const thread = await api(`/api/answers/${encodeURIComponent(quick.thread.id)}/retry`, { method: "POST" });
      quick.thread = thread;
      openThread(thread.id);
    } catch (error) {
      alert(error.message);
    }
    return;
  }
  const remove = event.target.closest("[data-quick-delete]");
  if (remove) {
    if (!confirm("Delete this conversation?")) return;
    try {
      await api(`/api/answers/${encodeURIComponent(remove.dataset.quickDelete)}`, { method: "DELETE" });
      if (quick.thread?.id === remove.dataset.quickDelete) go("quick");
      else loadQuickThreads();
    } catch (error) {
      alert(error.message);
    }
  }
});

// ---------------------------------------------------------------------------
// Student home (#/start)
// ---------------------------------------------------------------------------

async function refreshStart() {
  const [classes, projects, threads, files] = await Promise.all([
    api("/api/classes").catch(() => []),
    api("/api/deep-research").catch(() => []),
    api("/api/answers").catch(() => []),
    api("/api/documents").catch(() => []),
  ]);
  $("#sstat-classes").textContent = (classes.classes || classes || []).length ?? 0;
  $("#sstat-reports").textContent = projects.length;
  $("#sstat-quick").textContent = threads.length;
  $("#sstat-files").textContent = files.length;
  $("#start-research").innerHTML = projects.length
    ? projects.slice(0, 4).map(deepRow).join("")
    : '<p class="empty">Start a Deep Search to get a full research report.</p>';
  $("#start-quick").innerHTML = threads.length
    ? threads.slice(0, 4).map((t) => `<a class="mini-row" href="#/quick/${escapeHtml(t.id)}"><strong>${escapeHtml(t.title)}</strong>
        <small>${t.questions} question${t.questions === 1 ? "" : "s"}, ${formatDate(t.updated_at || t.started_at)}</small></a>`).join("")
    : '<p class="empty">Ask a Quick Search for a direct answer.</p>';
}

// ---------------------------------------------------------------------------
// Knowledge base (#/knowledge): a student's own files
// ---------------------------------------------------------------------------

async function refreshKnowledge() {
  try {
    const files = await api("/api/documents");
    $("#knowledge-list").innerHTML = files.length
      ? files.map((file) => `<div class="mini-row file-row"><div><strong>${escapeHtml(file.filename)}</strong>
          <small>${Math.max(1, Math.round((file.size_bytes || 0) / 1024))} KB, ${formatDate(file.uploaded_at)}</small></div>
          <button class="text-button danger" type="button" data-delete-file="${escapeHtml(file.id)}">Delete</button></div>`).join("")
      : '<p class="empty">No files yet. Upload notes, readings or data to use in your research.</p>';
  } catch (error) {
    $("#knowledge-list").innerHTML = `<p class="notice error">${escapeHtml(error.message)}</p>`;
  }
}

$("#knowledge-form").onsubmit = async (event) => {
  event.preventDefault();
  const input = $("#knowledge-file");
  if (!input.files.length) return;
  const button = $("#knowledge-upload");
  const message = $("#knowledge-message");
  button.disabled = true;
  try {
    const data = new FormData();
    data.append("collection", "knowledge_base");
    data.append("file", input.files[0]);
    const response = await fetch("/api/documents", { method: "POST", body: data });
    await parseApiResponse(response, "/api/documents");
    input.value = "";
    message.className = "notice";
    message.textContent = "Uploaded. Deep Search and Quick Search can now use it.";
    refreshKnowledge();
  } catch (error) {
    message.className = "notice error";
    message.textContent = error.message;
  } finally {
    button.disabled = false;
  }
};

document.addEventListener("click", async (event) => {
  const remove = event.target.closest("[data-delete-file]");
  if (!remove) return;
  if (!confirm("Delete this file? Research that already used it keeps its report.")) return;
  try {
    await api(`/api/documents/${encodeURIComponent(remove.dataset.deleteFile)}`, { method: "DELETE" });
    if (location.hash.startsWith("#/knowledge")) refreshKnowledge();
    else if (location.hash.startsWith("#/materials")) refreshMaterials();
  } catch (error) {
    alert(error.message);
  }
});

// ---------------------------------------------------------------------------
// Deep Search (#/deep, #/deep/<id>): the business research framework
// ---------------------------------------------------------------------------

const VOICE_NAMES = {
  auto: "Chosen for the question",
  business_analyst: "Senior business research analyst",
  professor: "Professor",
  academician: "Academician",
  market_researcher: "Market researcher",
  thesis_researcher: "Thesis researcher",
  media_researcher: "Media researcher",
  political_researcher: "Political researcher",
  general_researcher: "General researcher",
};
const DEEP_STAGES = {
  planning: "Reading your question", needs_input: "Needs your input", questions: "Questions", brief: "Brief",
  researching: "Researching", review: "Review", changing: "Making a change", held: "Held for review",
  finalising: "Final checks", final: "Final", stopped: "Stopped", failed: "Could not finish",
};
const CHANGE_TYPES = {
  wording: "Wording", emphasis: "Emphasis or layout", assumption: "Assumption", new_evidence: "New evidence",
  new_question: "New question",
};
const deep = { project: null, selection: "" };

function deepRow(item) {
  return `<a class="mini-row" href="#/deep/${escapeHtml(item.id)}"><strong>${escapeHtml(item.title || "Research project")}</strong>
    <small>${escapeHtml(DEEP_STAGES[item.stage] || item.stage || "")}${item.version ? `, version ${item.version}` : ""}, ${formatDate(item.started_at)}</small></a>`;
}

async function refreshDeep(id) {
  const home = $("#deep-home");
  const view = $("#deep-project");
  if (id) {
    home.classList.add("hidden");
    view.classList.remove("hidden");
    await openDeep(id);
    return;
  }
  deep.project = null;
  view.classList.add("hidden");
  home.classList.remove("hidden");
  deepAllowance();
  // Researchers write papers, grant reports and policy briefs rather than student projects.
  if (isResearcher()) {
    $("#deep-level").value = "Faculty or researcher";
    $("#deep-org").placeholder = "e.g. Indian private banks, or one company";
    $("#deep-team").placeholder = "e.g. A. Banerjee and S. Sen";
    $("#deep-problem").placeholder = "e.g. How do digital onboarding rules affect NRI account opening at Indian private banks?";
  }
  try {
    const all = await api("/api/documents");
    // The same file uploaded twice shows once (the newest copy is used).
    const seen = new Set();
    const files = all.filter((file) => {
      const key = (file.filename || "").toLowerCase();
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    });
    const place = isStudent() ? "knowledge base" : "research files";
    const go = `<button class="text-button" type="button" data-go="${isStudent() ? "knowledge" : "materials"}">Go to your ${place}</button>`;
    $("#deep-files").innerHTML = `<p class="field-hint">Want this research to use your own documents, such as survey results, interviews,
        company data or mentor notes? Add them to your ${place} first. ${go}</p>
      ${files.length ? `<details class="deep-file-pick"><summary>Choose from your ${place} (${files.length})</summary>
        ${files.map((file) => `<label class="check-row"><input type="checkbox" name="deep-file" value="${escapeHtml(file.id)}">
          <span>${escapeHtml(file.filename)}</span></label>`).join("")}</details>` : ""}`;
  } catch (_) {
    $("#deep-files").innerHTML = "";
  }
  try {
    const projects = await api("/api/deep-research");
    $("#deep-list").innerHTML = projects.length ? projects.map(deepRow).join("")
      : '<p class="empty">Your research projects will appear here.</p>';
  } catch (error) {
    $("#deep-list").innerHTML = `<p class="notice error">${escapeHtml(error.message)}</p>`;
  }
}

// Today's use of the daily Deep Search allowance, under the Start button.
async function deepAllowance() {
  const note = $("#deep-allowance");
  if (!note) return;
  try {
    const a = await api("/api/deep-research/allowance");
    if (!a.limit) { note.textContent = ""; return; }
    const fmt = (n) => Number(n).toLocaleString("en-IN");
    note.textContent = a.left > 0 ? `Today you have used ${fmt(a.used)} of your ${fmt(a.limit)} Deep Search tokens.`
      : `You have used today's ${fmt(a.limit)} Deep Search tokens. They start again at midnight, India time.`;
    $("#deep-start").disabled = a.left <= 0;
  } catch (_) {
    note.textContent = "";
  }
}

function deepInputs() {
  return {
    problem_statement: $("#deep-problem").value.trim(),
    organisation: $("#deep-org").value.trim(),
    sector: $("#deep-sector").value.trim(),
    level: $("#deep-level").value,
    institute: $("#deep-institute").value.trim(),
    team_name: $("#deep-team").value.trim(),
    file_ids: Array.from($$('input[name="deep-file"]:checked')).map((box) => box.value).slice(0, 5),
  };
}

$("#deep-form").onsubmit = async (event) => {
  event.preventDefault();
  const button = $("#deep-start");
  button.disabled = true;
  try {
    const project = await api("/api/deep-research", { method: "POST", body: JSON.stringify(deepInputs()) });
    event.target.reset();
    go(`#/deep/${project.id}`);
  } catch (error) {
    alert(error.message);
  } finally {
    button.disabled = false;
  }
};

async function openDeep(id) {
  const token = state.pollToken;
  for (;;) {
    let project;
    try {
      project = await api(`/api/deep-research/${encodeURIComponent(id)}`);
    } catch (error) {
      if (token !== state.pollToken) return;
      $("#deep-project").innerHTML = `<button class="back-link" data-go="deep">← Deep Search</button><p class="notice error">${escapeHtml(error.message)}</p>`;
      return;
    }
    if (token !== state.pollToken) return;
    const changed = !deep.project || deep.project.id !== project.id || deep.project.stage !== project.stage
      || deep.project.busy !== project.busy || JSON.stringify(deep.project.progress) !== JSON.stringify(project.progress)
      || (deep.project.pending_change || {}).status !== (project.pending_change || {}).status
      || deep.project.current_version !== project.current_version || deep.project.error !== project.error;
    deep.project = project;
    if (changed) renderDeep(project);
    if (!project.busy) return;
    await sleep(2500);
    if (token !== state.pollToken) return;
  }
}

function deepText(text, evidence) {
  // [E1] or [E1; E2] become small links to the source list.
  return quickInline(text || "").replace(/\[(E\d+(?:\s*[;,]\s*E\d+)*)\]/g, (_, ids) =>
    ids.split(/\s*[;,]\s*/).map((id) => evidence[id]
      ? `<a class="cite" href="#" data-cite="${id}" title="${escapeHtml(evidence[id].title || evidence[id].claim || "")}">${id}</a>`
      : `<span class="cite missing">${id}</span>`).join(""));
}

function deepTable(title, header, rows) {
  if (!rows.length) return "";
  return `<div class="quick-table"><p class="table-title">${escapeHtml(title)}</p><table><thead><tr>${header.map((h) => `<th>${escapeHtml(h)}</th>`).join("")}</tr></thead>
    <tbody>${rows.map((row) => `<tr>${row.map((cell) => `<td>${cell}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
}

function deepReport(p) {
  // Framework projects: the server renders the report (model text escaped there).
  if (p.engine_version === "framework") return `<article class="deep-report deep-report-html" id="deep-report">${p.report_html || ""}</article>`;
  const r = p.report || {};
  const ev = Object.fromEntries((p.evidence_log || []).map((item) => [item.id, item]));
  const t = (text) => deepText(text, ev);
  const paras = (text) => String(text || "").split(/\n+/).filter(Boolean).map((x) => `<p>${t(x)}</p>`).join("");
  const list = (items) => (items || []).length ? `<ul>${items.map((x) => `<li>${t(x)}</li>`).join("")}</ul>` : "";
  const ids = (row) => (row.evidence_ids || []).map((id) => t(`[${id}]`)).join(" ");
  const prob = r.problem || {};
  const lit = r.literature_review || {};
  const parts = {
    1: paras(r.executive_summary),
    2: `${paras(prob.statement)}<p><strong>Main question:</strong> ${t(prob.main_question)}</p>${list((prob.research_questions || []).map((q) => `${q.id}: ${q.text}`))}
      ${prob.scope ? `<p><strong>Scope:</strong> ${t(prob.scope)}</p>` : ""}
      ${prob.framework?.name ? `<p><strong>Framework:</strong> ${t(prob.framework.name)}, because ${t(prob.framework.why_it_fits)}. ${t(prob.evidence_base)}</p>` : ""}
      ${deepTable("Expected outcomes and where they are answered", ["Expected outcome", "Answered in", "Status"],
        (prob.expected_outcomes || []).map((o) => [t(`${o.id}: ${o.text}`), (o.answered_in || []).map((n) => `Part ${n}`).join(", ") || "-",
          escapeHtml({ answered: "Answered", partly: "Partly", needs_data: "Needs data" }[o.status] || o.status || "")]))}`,
    3: paras(r.context),
    4: `${paras(r.needs_text)}${deepTable("Stakeholders and their needs", ["Group", "Goal", "Problem today", "Basis"],
        (r.people_affected || []).map((g) => [t(g.group), t(g.goal), t(g.problem), g.hypothesis ? "Hypothesis" : ids(g)]))}
      ${r.priority_group?.group ? `<p><strong>Priority group:</strong> ${t(r.priority_group.group)}, because ${t(r.priority_group.reason)}</p>` : ""}`,
    5: `${paras(r.competitors_text)}${deepTable("Competitors and existing solutions", ["Player", "What it does well", "Where it is weak", "Source"],
        (r.existing_solutions || []).map((c) => [t(c.player), t(c.strength), t(c.weakness), ids(c)]))}`,
    6: `${deepTable("Findings", ["Question", "Finding", "Confidence"], (r.findings || []).map((f) => [escapeHtml(f.rq_id), `${t(f.finding)} ${ids(f)}`,
        `<span class="conf ${escapeHtml(f.confidence)}">${escapeHtml(f.confidence || "")}</span> ${t(f.confidence_reason)}`]))}${paras(r.discussion)}`,
    7: `${paras(r.recommendations_text)}${deepTable("Ideas scored (judgement)", ["Idea", "Value", "Feasibility", "Return", "Total"],
        (r.recommendations || []).map((x) => { const s = x.scores || {}; return [t(x.idea), s.value, s.feasibility, s.return_or_impact,
          (s.value || 0) + (s.feasibility || 0) + (s.return_or_impact || 0)]; }))}
      ${(r.recommendations || []).map((x) => `<div class="deep-idea"><h5>${t(x.idea)}</h5><p>${t(x.how_it_works)} <small>Delivers ${escapeHtml((x.delivers || []).join(", "))}</small></p>
        ${x.business_case?.result ? `<p><strong>Business case:</strong> ${t(x.business_case.result)}</p>${list(x.business_case.assumptions)}` : ""}</div>`).join("")}
      ${r.rejected_option?.idea ? `<p><strong>Rejected option:</strong> ${t(r.rejected_option.idea)}. ${t(r.rejected_option.reason)}</p>` : ""}
      ${r.counter_argument ? `<p><strong>The strongest argument against:</strong> ${t(r.counter_argument)}</p>` : ""}`,
    8: `${paras(r.roadmap_text)}${deepTable("Roadmap and measures", ["Phase", "Work", "Owner", "Measure", "Condition to continue"],
        (r.roadmap || []).map((x) => [t(x.phase), t(x.work), t(x.owner), t(x.measure), t(x.condition)]))}`,
    9: `${list((r.risks || []).map((x) => `Risk: ${x.risk} (likelihood ${x.likelihood}, impact ${x.impact}). Reduced by: ${x.action}`))}
      ${list((r.limitations || []).map((x) => `Limitation: ${x}`))}${list((r.not_found || []).map((x) => `Not found: ${x}`))}
      ${list((r.data_to_collect || []).map((x) => `To be collected: ${x}`))}${r.ethics ? `<p><strong>Ethics:</strong> ${t(r.ethics)}</p>` : ""}
      ${list((r.further_research || []).map((x) => `Further research: ${x}`))}`,
    10: `${paras(lit.review)}${lit.gap ? `<p><strong>The gap:</strong> ${t(lit.gap)}</p>` : ""}${deepTable("Studies used", ["Study", "Method and sample", "Finding"],
        (lit.studies || []).map((s) => [t(`[${s.evidence_id}]`), t(s.method_and_sample), t(s.finding)]))}`,
    11: deepTable("Method", ["Item", "What was done"], Object.entries(r.method || {}).map(([k, v]) => [escapeHtml(k.charAt(0).toUpperCase() + k.slice(1)), t(v)])),
    12: `<p><strong>AI use statement:</strong> ${t(r.ai_use_statement)}</p><p class="field-hint">References are built from the sources below in APA 7 style when you export.</p>`,
  };
  const order = (p.plan?.layout === "thesis") ? [1, 2, 10, 11, 3, 4, 5, 6, 7, 8, 9, 12] : [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12];
  const sources = (p.evidence_log || []).map((item) => `<li id="src-${escapeHtml(item.id)}"><b>${escapeHtml(item.id)}</b>
    <span class="grade grade-${escapeHtml(item.grade || "C")}">${escapeHtml(item.grade || "")}</span>
    ${item.url && !item.url.startsWith("file:") ? `<a href="${escapeHtml(item.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(item.title || item.url)}</a>` : escapeHtml(item.title || item.publisher || "Your file")}
    <small>${escapeHtml(item.publisher || "")}${item.date ? `, ${escapeHtml(item.date)}` : ""}${item.quote_verified === false && item.source === "web" ? ", quote not matched to the page" : ""}</small>
    <div class="src-claim">${escapeHtml(item.claim || "")}</div></li>`).join("");
  return `<article class="deep-report" id="deep-report">
    <h1>${escapeHtml(r.title || "Research report")}</h1>
    ${(r.keywords || []).length ? `<p class="keywords">Keywords: ${escapeHtml(r.keywords.join(", "))}</p>` : ""}
    ${order.map((n, i) => `<section class="deep-part" data-part="${n}"><h3>${i + 1}. ${escapeHtml(p.parts[n])}</h3>${parts[n]}</section>`).join("")}
    <section class="deep-part"><h3>Sources</h3><ol class="deep-sources">${sources}</ol></section>
  </article>`;
}

function deepProgress(p) {
  const steps = p.progress || [];
  const long = p.stage === "researching" ? "A full report usually takes 5 to 15 minutes." : "This usually takes a minute or two.";
  return `<div class="panel deep-progress"><h3>${escapeHtml(DEEP_STAGES[p.stage] || "Working")}...</h3>
    <ol>${steps.map((s) => `<li class="${s.status}">${s.status === "done" ? "✓" : '<span class="typing"><i></i><i></i><i></i></span>'} ${escapeHtml(s.step)}</li>`).join("") || '<li class="running"><span class="typing"><i></i><i></i><i></i></span> Starting</li>'}</ol>
    <p class="fine-print">${long} You can leave this page; it keeps going.</p></div>`;
}

function deepStepper(stage, direct) {
  if (direct) {
    // One-step projects: research, then the report.
    const ready = ["review", "changing", "final"].includes(stage);
    return `<ol class="deep-stepper deep-stepper-2"><li class="${ready ? "done" : "now"}">Research</li><li class="${ready ? "now" : ""}">Report</li></ol>`;
  }
  const order = ["questions", "brief", "researching", "review", "final"];
  const at = { planning: 0, needs_input: 0, questions: 0, brief: 1, researching: 2, held: 2, review: 3, changing: 3, finalising: 3, final: 4, stopped: 0, failed: 0 }[stage] ?? 0;
  const names = ["Questions", "Brief", "Report", "Review and change", "Final"];
  return `<ol class="deep-stepper">${order.map((_, i) => `<li class="${i < at ? "done" : i === at ? "now" : ""}">${names[i]}</li>`).join("")}</ol>`;
}

function deepQuestions(p) {
  const qs = p.plan.questions || [];
  return `<form class="form-card" id="deep-answers"><h3>A few questions first</h3>
    <p class="field-hint">Each answer changes the ${p.audience === "researcher" ? "paper" : "report"}. Most come with a suggested answer you can keep; skip any except question 4.</p>
    ${qs.map((q) => `<div class="field deep-q"><span><b>${escapeHtml(q.id)}</b> ${escapeHtml(q.text)}</span>
      ${q.what_it_changes ? `<small class="field-hint">Changes: ${escapeHtml(q.what_it_changes)}</small>` : ""}
      ${(q.choices || []).length ? `<div class="quick-chips">${q.choices.map((c) => `<button type="button" class="quick-chip" data-fill="${escapeHtml(q.id)}" data-value="${escapeHtml(c)}">${escapeHtml(c)}</button>`).join("")}</div>` : ""}
      <textarea rows="2" data-question="${escapeHtml(q.id)}" ${q.id === "Q4" ? "required" : ""} placeholder="${q.id === "Q4"
        ? (p.audience === "researcher" ? "e.g. Yes, the journal allows AI assistance if it is disclosed; thesis layout, 6,000 words, APA 7"
          : "e.g. Yes, AI-assisted work is allowed with a statement; standard layout, 3,500 words, APA 7") : ""}">${escapeHtml(q.suggested_answer || "")}</textarea>
      ${q.id === "Q4" && p.engine_version === "framework" ? `<div class="deep-allowed" role="radiogroup" aria-label="Does your institute allow AI-assisted work?">
        <span>Does your institute allow AI-assisted work?</span>
        <label class="check-row"><input type="radio" name="deep-ai-allowed" value="yes" required> <span>Yes</span></label>
        <label class="check-row"><input type="radio" name="deep-ai-allowed" value="no"> <span>No</span></label></div>` : ""}
      ${q.id !== "Q4" ? `<label class="check-row"><input type="checkbox" data-skip="${escapeHtml(q.id)}"> <span>Skip: use the suggested answer</span></label>` : ""}</div>`).join("")}
    <label class="field">Expert voice<select id="deep-answer-voice">${Object.entries(VOICE_NAMES).map(([v, l]) =>
      `<option value="${v}" ${v === (p.inputs.voice_choice || "auto") ? "selected" : ""}>${escapeHtml(l)}</option>`).join("")}</select></label>
    <button class="primary-button" type="submit"><span>Continue</span><span aria-hidden="true">→</span></button></form>`;
}

function deepBrief(p) {
  const b = p.plan;
  const outcome = Object.fromEntries((b.outcomes || []).map((o) => [o.id, o.text]));
  return `<div class="form-card deep-brief"><h3>Your brief</h3><p class="field-hint">Research starts only after you confirm this page.</p>
    <dl>
      <dt>Main question</dt><dd>${escapeHtml(b.main_question || "")}</dd>
      <dt>Research questions</dt><dd>${(b.research_questions || []).map((q) => `${escapeHtml(q.id)}: ${escapeHtml(q.text)}`).join("<br>")}</dd>
      <dt>Expected outcomes, most important first</dt><dd>${(b.outcome_order || Object.keys(outcome)).map((id) => `${escapeHtml(id)}: ${escapeHtml(outcome[id] || "")}`).join("<br>")}</dd>
      <dt>Covers</dt><dd>${escapeHtml(b.scope?.covers || "")}</dd>${b.scope?.excludes ? `<dt>Leaves out</dt><dd>${escapeHtml(b.scope.excludes)}</dd>` : ""}
      <dt>Framework</dt><dd>${escapeHtml(b.framework?.name || "")}${b.framework?.why_it_fits ? `: ${escapeHtml(b.framework.why_it_fits)}` : ""}</dd>
      <dt>Voice, layout, length and referencing</dt><dd>${escapeHtml(VOICE_NAMES[b.expert_voice] || b.expert_voice || "")}, ${escapeHtml(b.layout || "standard")} layout,
        ${escapeHtml(String(b.word_limit || 3500))} words, ${escapeHtml(b.referencing_style || "APA 7")}</dd>
      <dt>Project type</dt><dd>${escapeHtml((b.project_type || "").replace("_", " "))}${b.second_type ? ` and ${escapeHtml(b.second_type.replace("_", " "))}` : ""}</dd>
      ${b.reader ? `<dt>Reader</dt><dd>${escapeHtml(b.reader)}</dd>` : ""}
      ${(b.must_have || []).length ? `<dt>Figures the report must have</dt><dd>${b.must_have.map(escapeHtml).join("<br>")}</dd>` : ""}
      <dt>Assumptions from skipped questions</dt><dd>${(b.assumptions || []).map(escapeHtml).join("<br>") || "None"}</dd>
      <dt>Data still to be collected</dt><dd>${(b.data_to_collect || []).map(escapeHtml).join("<br>") || "None"}</dd>
    </dl>
    <div class="deep-actions"><button class="primary-button inline" type="button" data-deep="confirm"><span>Start the research</span><span aria-hidden="true">→</span></button>
      <button class="secondary-button" type="button" data-deep="show-correct">Change something</button></div>
    <form id="deep-correct" class="hidden"><label class="field">What should change?<textarea id="deep-correction" rows="2" required minlength="3"></textarea></label>
      <button class="secondary-button" type="submit">Update the brief</button></form></div>`;
}

function deepInputForm(p) {
  const i = p.inputs || {};
  const issues = (p.plan.input_issues || []).map((x) => `<li>${escapeHtml(x)}</li>`).join("");
  return `<form class="form-card" id="deep-fix"><h3>Please check your project details</h3>${issues ? `<ul class="notice">${issues}</ul>` : ""}
    <label class="field">Problem statement<textarea id="fix-problem" rows="3" required>${escapeHtml(i.problem_statement || "")}</textarea></label>
    ${p.direct ? "" : `<label class="field">Expected outcome<textarea id="fix-outcome" rows="3" required>${escapeHtml(i.expected_outcome || "")}</textarea></label>`}
    <div class="field-row"><label class="field">Organisation<input id="fix-org" value="${escapeHtml(i.organisation || "")}"></label>
      <label class="field">Sector<input id="fix-sector" value="${escapeHtml(i.sector || "")}"></label></div>
    <button class="primary-button" type="submit"><span>Check again</span><span aria-hidden="true">→</span></button></form>`;
}

function deepChecks(p) {
  const answers = p.review.answers || [];
  if (!answers.length) return "";
  const passed = answers.filter((a) => a.answer === "yes").length;
  const notRun = answers.filter((a) => a.answer === "not_run").length;
  const mark = (a) => a.answer === "yes" ? "✓" : a.answer === "not_run" ? "–" : "✗";
  return `<details class="panel deep-checks"><summary><h3>Quality checks</h3><span>${passed} of ${answers.length - notRun} passed${notRun ? `, ${notRun} not run here` : ""}</span></summary>
    <ul>${answers.map((a) => `<li class="${a.answer === "yes" ? "ok" : a.answer === "not_run" ? "skip" : "bad"}"><b>${mark(a)} ${escapeHtml(a.id)}</b>
      ${escapeHtml(a.question || "")}${a.problem ? `<small>${escapeHtml(a.problem)}</small>` : ""}</li>`).join("")}</ul></details>`;
}

function deepPending(p) {
  const c = p.pending_change;
  if (!c) return "";
  const head = `<p class="pending-request">“${escapeHtml(c.request || "")}”</p>`;
  if (c.status === "planning") return "";
  if (c.status === "needs_answer") {
    return `<div class="panel deep-pending"><h3>One question about your change</h3>${head}<p>${escapeHtml(c.question || c.message || "")}</p>
      <form id="deep-change-answer"><textarea rows="2" id="deep-change-reply" required></textarea>
      <div class="deep-actions"><button class="primary-button inline" type="submit">Send</button>
      <button class="text-button" type="button" data-deep="cancel">Cancel</button></div></form></div>`;
  }
  if (c.status === "declined") {
    return `<div class="panel deep-pending"><h3>The tool can't make this change</h3>${head}<p>${escapeHtml(c.message || "")}</p>
      <button class="secondary-button" type="button" data-deep="cancel">OK</button></div>`;
  }
  if (c.status === "awaiting_confirm") {
    const changes = c.plan?.changes || [];
    return `<div class="panel deep-pending"><h3>Confirm this change</h3>${head}<p>${escapeHtml(c.message || "")}</p>
      <ul>${changes.map((x) => `<li><b>${escapeHtml(CHANGE_TYPES[x.type] || x.type)}</b>: ${escapeHtml(x.instruction || "")}
        <small>Parts ${escapeHtml((x.parts || []).join(", "))}${x.may_change_recommendation ? ", may change the main recommendation" : ""}</small></li>`).join("")}</ul>
      <div class="deep-actions"><button class="primary-button inline" type="button" data-deep="confirm-change">Confirm</button>
      <button class="text-button" type="button" data-deep="cancel">Cancel</button></div></div>`;
  }
  if (c.status === "proposed") {
    const stop = c.review?.decision === "stop";
    const failing = (c.review?.failing || []).join(", ");
    return `<div class="panel deep-pending"><h3>Before and after</h3>${head}
      ${(c.notes || []).length ? `<p class="field-hint">${c.notes.map(escapeHtml).join(", ")}</p>` : ""}
      ${(c.compare || []).map((x) => `<details><summary>Part ${x.part}: ${escapeHtml(x.name)}</summary>
        <div class="compare"><div><span>Before</span><p>${escapeHtml(x.before).replace(/\n/g, "<br>")}</p></div>
        <div><span>After</span><p>${escapeHtml(x.after).replace(/\n/g, "<br>")}</p></div></div></details>`).join("") || "<p>No text changed.</p>"}
      <p class="${stop ? "notice error" : "field-hint"}">${stop ? `A quality check failed (${escapeHtml(failing)}), so this change cannot be kept.` : failing ? `Checks to look at: ${escapeHtml(failing)}` : "The checks for this change passed."}</p>
      <div class="deep-actions">${stop ? "" : '<button class="primary-button inline" type="button" data-deep="keep">Keep</button>'}
      <button class="secondary-button" type="button" data-deep="undo">Undo</button></div></div>`;
  }
  if (c.status === "error") {
    return `<div class="panel deep-pending"><h3>The change could not be made</h3>${head}
      <div class="deep-actions"><button class="secondary-button" type="button" data-deep="retry">Try again</button>
      <button class="text-button" type="button" data-deep="undo">Discard it</button></div></div>`;
  }
  return "";
}

// How fully the report covers each expected outcome (the reviewer scores each outcome's checklist;
// code works out the percentage). Below 90%, the missing items go back to be fixed.
function deepOutcomes(p) {
  const scores = p.outcome_scores || [];
  if (!scores.length) return "";
  const missing = (p.missing_items || []).filter((m) => m.missing || m.item);
  return `<div class="panel deep-outcomes"><h3>${p.direct ? "What the report covers" : "Your expected outcomes"}</h3>
    <ul>${scores.map((o) => `<li class="${o.percent >= 90 ? "ok" : "bad"}"><span><b>${escapeHtml(o.id)}</b> ${escapeHtml(o.text)}</span>
      <span class="deep-meter" role="img" aria-label="${o.percent}% covered"><i style="width:${Math.max(0, Math.min(100, o.percent))}%"></i></span>
      <small>${o.percent}% covered</small></li>`).join("")}</ul>
    ${missing.length ? `<details><summary>Still missing (${missing.length})</summary><ul>${missing.map((m) =>
      `<li>${escapeHtml(m.outcome_id)}: ${escapeHtml(m.missing || m.item)}${m.private_data ? " <small>(needs your own data)</small>" : ""}</li>`).join("")}</ul></details>` : ""}</div>`;
}

// Tokens and cost of the project, per agent: for administrators.
function deepUsage(p) {
  if (!p.usage) return "";
  const t = p.usage.total;
  const rows = Object.entries(p.usage.agents || {}).map(([agent, r]) => `<tr><td>${escapeHtml(agent)}</td><td>${escapeHtml(String(r.model || "").replace(/^claude-/, "").replace(/-(\d+)-(\d+)$/, " $1.$2").replace(/^\w/, (c) => c.toUpperCase()))}</td>
    <td>${r.calls}</td><td>${r.tokens.toLocaleString("en-IN")}</td><td>$${r.cost_usd.toFixed(3)}</td></tr>`).join("");
  // Shown once the account check confirms an administrator (that check may finish after this draws).
  return `<details class="panel deep-usage admin-only${state.account?.is_admin ? "" : " hidden"}"><summary><h3>Tokens and cost</h3><span>${t.tokens.toLocaleString("en-IN")} tokens, $${t.cost_usd.toFixed(2)}</span></summary>
    <table><thead><tr><th>Agent</th><th>Model</th><th>Calls</th><th>Tokens</th><th>Cost</th></tr></thead><tbody>${rows}</tbody>
    <tfoot><tr><td colspan="3">Web search (${t.searches})</td><td>${t.search_tokens ? t.search_tokens.toLocaleString("en-IN") : ""}</td><td>$${t.search_cost_usd.toFixed(3)}</td></tr></tfoot></table>
    <p class="field-hint">Budget for one run: ${Number(p.budget || 0).toLocaleString("en-IN")} tokens for the agents${t.search_tokens ? "; web search tokens are counted on their own line" : ""}. ${(p.budget_notes || []).map(escapeHtml).join(" ")}</p></details>`;
}

// One-step projects: downloads, an optional change, then what the report covers.
function deepSideDirect(p) {
  const downloads = (p.artifacts || []).map((a) => `<a class="secondary-button" href="/api/artifacts/${escapeHtml(a.id)}">Download ${a.type === "pdf" ? "PDF" : "Word"}</a>`).join("");
  const open = p.pending_change && p.pending_change.status !== "planning";
  const log = (p.change_log || []).slice().reverse().map((x) => `<li><b>${escapeHtml(x.status)}</b> ${escapeHtml(x.request || "")}</li>`).join("");
  return `
    <div class="panel deep-final"><h3>Your report is ready</h3>
      ${(p.open_checks || []).length ? `<p class="field-hint">${p.open_checks.length === 1 ? "One point" : `${p.open_checks.length} points`} could not be confirmed by the final review. They are listed at the top of the report and in the files: check them before you use it.</p>` : ""}
      ${downloads ? `<div class="deep-actions">${downloads}</div>`
        : `<p class="field-hint">The Word and PDF files of this version are not made yet.</p>
           <button class="secondary-button" type="button" data-deep="export">Make Word and PDF</button>`}
      <p class="field-hint">${p.audience === "researcher"
        ? "Check every source and disclose the AI assistance as your journal or funder requires. Run a similarity check before you submit."
        : "Check the sources and keep the AI use statement. Run your institute's similarity checker before you submit."}</p></div>
    ${deepPending(p)}
    ${!open ? `<form class="panel" id="deep-change-form"><h3>Ask for a change <span class="optional">optional</span></h3>
      <p class="field-hint">For example “use 12% growth, not 14%”, “give more space to competitors” or “add HDFC Bank”. Select text in the report to comment on it.
        ${p.new_evidence_left === 0 ? "This report has no new-evidence changes left." : `New-evidence changes left: ${p.new_evidence_left}.`}</p>
      ${deep.selection ? `<blockquote class="deep-selection">${escapeHtml(deep.selection.slice(0, 400))} <button class="text-button" type="button" data-deep="clear-selection">Remove</button></blockquote>` : ""}
      <textarea id="deep-change-text" rows="3" required minlength="3" maxlength="2000"></textarea>
      <button class="primary-button inline" type="submit"><span>Send</span></button></form>` : ""}
    ${deepOutcomes(p)}
    ${deepChecks(p)}
    ${deepUsage(p)}
    ${(p.versions || []).length > 1 || log ? `<div class="panel"><h3>Versions</h3><ul class="deep-versions">${(p.versions || []).slice().reverse().map((v) => `<li class="${v.version === p.current_version ? "current" : ""}">
      <b>Version ${v.version}</b>
      ${v.version === p.current_version ? "<em>current</em>" : `<button class="text-button" type="button" data-restore="${v.version}">Restore</button>`}
      <small>${escapeHtml(v.note || "")}, ${formatDate(v.created_at)}</small></li>`).join("")}</ul>
      ${log ? `<h4>Changes</h4><ul class="deep-log">${log}</ul>` : ""}</div>` : ""}`;
}

function deepSide(p) {
  if (p.direct) return deepSideDirect(p);
  const final = p.stage === "final";
  const downloads = (p.artifacts || []).map((a) => `<a class="secondary-button" href="/api/artifacts/${escapeHtml(a.id)}">Download ${a.type === "pdf" ? "PDF" : "Word"}</a>`).join("");
  const open = p.pending_change && p.pending_change.status !== "planning";
  const suggestions = (p.suggestions || []).map((s) => `<li><button type="button" class="deep-suggestion" data-suggest="${escapeHtml(s.id)}">
      <strong>${escapeHtml(s.change)}</strong><small>${escapeHtml(s.reason || "")}</small>
      <em>${escapeHtml(CHANGE_TYPES[s.type] || s.type)}, parts ${escapeHtml((s.parts || []).join(", "))}</em></button></li>`).join("");
  const b = p.set_b || { questions: [], answers: {} };
  const log = (p.change_log || []).slice().reverse().map((x) => `<li><b>${escapeHtml(x.status)}</b> ${escapeHtml(x.request || "")}${x.version ? ` <small>version ${x.version}</small>` : ""}</li>`).join("");
  return `
    ${final ? `<div class="panel deep-final"><h3>Your report is ready</h3><div class="deep-actions">${downloads}</div>
      <p class="field-hint">${p.audience === "researcher"
        ? "Check every source and disclose the AI assistance as your journal or funder requires. Run a similarity check before you submit."
        : "Submit your own analysis: check the sources and keep the AI use statement. Run your institute's similarity checker before you submit."}</p></div>` : ""}
    ${deepPending(p)}
    ${!final && !open ? `<div class="panel"><h3>Suggestions</h3>${suggestions ? `<ul class="deep-suggestions">${suggestions}</ul>` : '<p class="empty">No suggestions right now.</p>'}</div>
    <form class="panel" id="deep-change-form"><h3>Ask for a change</h3>
      <p class="field-hint">For example “use 12% growth, not 14%”, “give more space to competitors” or “add HDFC Bank”. Select text in the report to comment on it.
        ${p.new_evidence_left === 0 ? "This report has no new-evidence changes left." : `New-evidence changes left: ${p.new_evidence_left}.`}</p>
      ${deep.selection ? `<blockquote class="deep-selection">${escapeHtml(deep.selection.slice(0, 400))} <button class="text-button" type="button" data-deep="clear-selection">Remove</button></blockquote>` : ""}
      <textarea id="deep-change-text" rows="3" required minlength="3" maxlength="2000"></textarea>
      <button class="primary-button inline" type="submit"><span>Send</span><span aria-hidden="true">→</span></button></form>` : ""}
    ${deepOutcomes(p)}
    ${deepChecks(p)}
    ${deepUsage(p)}
    ${!final ? `<form class="panel" id="deep-setb"><h3>Before the final version</h3>
      <p class="field-hint">Answer these before you finalise. Question 3 must be “yes”.</p>
      ${b.questions.map((q) => `<label class="field"><span><b>${q.id.slice(1)}.</b> ${escapeHtml(q.text)}</span>
        ${q.id === "B3" ? `<ol class="deep-keysources">${(p.key_sources || []).map((s) => `<li>${s.url && !s.url.startsWith("file:") ? `<a href="${escapeHtml(s.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(s.title || s.url)}</a>` : escapeHtml(s.title || "Your file")} <small>grade ${escapeHtml(s.grade || "")}</small></li>`).join("")}</ol>` : ""}
        ${q.id === "B2" && (p.assumptions || []).length ? `<ul class="deep-assumptions">${p.assumptions.map((a) => `<li>${escapeHtml(a)}</li>`).join("")}</ul>` : ""}
        <textarea rows="2" data-setb="${q.id}">${escapeHtml(b.answers[q.id] || "")}</textarea></label>`).join("")}
      <div class="deep-actions"><button class="secondary-button" type="submit">Save answers</button>
      <button class="primary-button inline" type="button" data-deep="finalise"><span>Finalise and export</span><span aria-hidden="true">→</span></button></div></form>` : ""}
    <div class="panel"><h3>Versions</h3><ul class="deep-versions">${(p.versions || []).slice().reverse().map((v) => `<li class="${v.version === p.current_version ? "current" : ""}">
      <b>Version ${v.version}</b>
      ${v.version === p.current_version ? "<em>current</em>" : `<button class="text-button" type="button" data-restore="${v.version}">Restore</button>`}
      <small>${escapeHtml(v.note || "")}, ${formatDate(v.created_at)}</small></li>`).join("")}</ul>
      ${log ? `<h4>Changes</h4><ul class="deep-log">${log}</ul>` : ""}</div>`;
}

function renderDeep(p) {
  const view = $("#deep-project");
  const head = `<button class="back-link" data-go="deep">← Deep Search</button>
    <div class="page-head"><div><span class="overline">${escapeHtml(DEEP_STAGES[p.stage] || p.stage || "")}</span>
      <h2>${escapeHtml(p.title || "Research project")}</h2>
      <p>${escapeHtml([p.inputs?.organisation, p.inputs?.sector, p.inputs?.level].filter(Boolean).join(", "))}</p>
      </div>
      ${p.busy ? "" : '<button class="text-button danger" type="button" data-deep="delete">Delete</button>'}</div>
    ${deepStepper(p.stage, p.direct)}
    ${p.error ? `<p class="notice error">${escapeHtml(p.error)} ${p.busy ? "" : '<button class="text-button" type="button" data-deep="retry">Try again</button>'}</p>` : ""}`;
  let body = "";
  if (p.busy && !["review", "final"].includes(p.stage) && p.stage !== "changing") body = deepProgress(p);
  else if (p.stage === "needs_input" || p.stage === "failed" && !p.plan?.status) body = p.stage === "failed" ? "" : deepInputForm(p);
  else if (p.stage === "questions") body = deepQuestions(p);
  else if (p.stage === "brief") body = deepBrief(p);
  else if (p.stage === "stopped") body = `<div class="panel"><h3>The research was not started</h3><p>${escapeHtml(p.plan.stop_reason || "")}</p></div>`;
  else if (p.stage === "held") {
    body = `<div class="panel"><h3>Waiting for a review</h3><p>${escapeHtml(p.held_reason)}</p>
      <ul>${(p.review.failing || []).map((id) => `<li>${escapeHtml(id)}: ${escapeHtml((p.review.answers.find((a) => a.id === id) || {}).question || "")}</li>`).join("")}</ul></div>`;
  } else if (p.report) {
    body = `<div class="deep-workspace"><div class="deep-main">${p.busy ? deepProgress(p) : ""}${deepReport(p)}</div>
      <aside class="deep-side">${p.busy ? "" : deepSide(p)}</aside></div>`;
  }
  view.innerHTML = head + body;
}

async function deepCall(path, body) {
  const p = deep.project;
  try {
    const project = await api(`/api/deep-research/${encodeURIComponent(p.id)}${path}`, { method: "POST", body: body ? JSON.stringify(body) : undefined });
    deep.project = project;
    renderDeep(project);
    if (project.busy) openDeep(project.id);
  } catch (error) {
    alert(error.message);
  }
}

document.addEventListener("click", async (event) => {
  if (!deep.project || !location.hash.startsWith("#/deep/")) return;
  const cite = event.target.closest("[data-cite]");
  if (cite) {
    event.preventDefault();
    const target = document.getElementById(`src-${cite.dataset.cite}`);
    if (target) { target.scrollIntoView({ behavior: "smooth", block: "center" }); target.classList.add("flash"); setTimeout(() => target.classList.remove("flash"), 1500); }
    return;
  }
  const fill = event.target.closest("[data-fill]");
  if (fill) {
    const box = document.querySelector(`[data-question="${fill.dataset.fill}"]`);
    if (box) box.value = fill.dataset.value;
    return;
  }
  const suggestion = event.target.closest("[data-suggest]");
  if (suggestion) {
    const s = (deep.project.suggestions || []).find((x) => x.id === suggestion.dataset.suggest);
    if (s) deepCall("/changes", { request: s.change, suggestion_id: s.id, selection: "" });
    return;
  }
  const restore = event.target.closest("[data-restore]");
  if (restore) {
    if (confirm(`Make version ${restore.dataset.restore} the current version?`)) deepCall(`/versions/${restore.dataset.restore}/restore`);
    return;
  }
  const action = event.target.closest("[data-deep]")?.dataset.deep;
  if (!action) return;
  if (action === "confirm") deepCall("/brief/confirm");
  if (action === "show-correct") $("#deep-correct").classList.toggle("hidden");
  if (action === "confirm-change") deepCall("/changes/confirm");
  if (action === "cancel") deepCall("/changes/cancel");
  if (action === "keep") deepCall("/changes/keep");
  if (action === "undo") deepCall("/changes/undo");
  if (action === "retry") deepCall("/retry");
  if (action === "export") deepCall("/export");
  if (action === "clear-selection") { deep.selection = ""; renderDeep(deep.project); }
  if (action === "finalise") {
    await saveSetB(false);
    deepCall("/finalise");
  }
  if (action === "delete" && confirm("Delete this research project and all its versions?")) {
    try {
      await api(`/api/deep-research/${encodeURIComponent(deep.project.id)}`, { method: "DELETE" });
      go("deep");
    } catch (error) {
      alert(error.message);
    }
  }
});

async function saveSetB(render = true) {
  const answers = Object.fromEntries(Array.from($$("[data-setb]")).map((box) => [box.dataset.setb, box.value]));
  try {
    const project = await api(`/api/deep-research/${encodeURIComponent(deep.project.id)}/set-b`, { method: "POST", body: JSON.stringify({ answers }) });
    deep.project = project;
    if (render) renderDeep(project);
  } catch (error) {
    alert(error.message);
  }
}

document.addEventListener("submit", (event) => {
  if (!deep.project || !location.hash.startsWith("#/deep/")) return;
  const form = event.target;
  if (form.id === "deep-answers") {
    event.preventDefault();
    const answers = Array.from($$("[data-question]")).map((box) => ({
      id: box.dataset.question, answer: box.value.trim(),
      skipped: Boolean(document.querySelector(`[data-skip="${box.dataset.question}"]`)?.checked),
    }));
    const allowed = document.querySelector('input[name="deep-ai-allowed"]:checked');
    deepCall("/answers", { answers, voice_choice: $("#deep-answer-voice").value,
      ...(allowed ? { ai_allowed: allowed.value === "yes" } : {}) });
  } else if (form.id === "deep-correct") {
    event.preventDefault();
    deepCall("/brief/correct", { correction: $("#deep-correction").value.trim() });
  } else if (form.id === "deep-fix") {
    event.preventDefault();
    const i = deep.project.inputs || {};
    deepCall("/inputs", { ...i, problem_statement: $("#fix-problem").value.trim(), expected_outcome: $("#fix-outcome") ? $("#fix-outcome").value.trim() : (i.expected_outcome || ""),
      organisation: $("#fix-org").value.trim(), sector: $("#fix-sector").value.trim(), file_ids: [] });
  } else if (form.id === "deep-change-form") {
    event.preventDefault();
    const request = $("#deep-change-text").value.trim();
    const selection = deep.selection;
    deep.selection = "";
    deepCall("/changes", { request, selection, suggestion_id: "" });
  } else if (form.id === "deep-change-answer") {
    event.preventDefault();
    const c = deep.project.pending_change || {};
    const reply = $("#deep-change-reply").value.trim();
    (async () => {
      await api(`/api/deep-research/${encodeURIComponent(deep.project.id)}/changes/cancel`, { method: "POST" }).catch(() => null);
      deepCall("/changes", { request: `${c.request} (${c.question} ${reply})`.slice(0, 2000), selection: c.selection || "", suggestion_id: c.suggestion_id || "" });
    })();
  } else if (form.id === "deep-setb") {
    event.preventDefault();
    saveSetB();
  }
});

// Select text in the report to comment on it.
document.addEventListener("mouseup", (event) => {
  if (!event.target.closest("#deep-report")) return;
  const text = String(window.getSelection() || "").trim();
  if (text.length < 12 || !deep.project || deep.project.busy || deep.project.pending_change) return;
  deep.selection = text.slice(0, 3000);
  const form = $("#deep-change-form");
  if (form) {
    renderDeep(deep.project);
    $("#deep-change-text").focus();
  }
});

document.addEventListener("click", async (event) => {
  const release = event.target.closest("[data-release]");
  if (!release) return;
  if (!confirm("Release this report? The student will see it with the failed checks listed.")) return;
  try {
    await api(`/api/deep-research/admin/${encodeURIComponent(release.dataset.release)}/release`, { method: "POST" });
    refreshAdmin();
  } catch (error) {
    alert(error.message);
  }
});
