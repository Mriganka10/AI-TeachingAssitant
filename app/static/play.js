// The phone page for a live quiz: /q/<code>. No sign-in. Answers are kept on the phone until
// submitted, so a refresh or a dropped connection does not lose them.
const $ = (selector) => document.querySelector(selector);
const LETTERS = "ABCDEF";
const play = { code: "", participant: "", questions: [], answers: {}, index: 0, startedAt: 0, name: "", roll: "" };

function storageKey() {
  return `quiz:${play.code}`;
}

function save() {
  try {
    localStorage.setItem(storageKey(), JSON.stringify({
      participant: play.participant, answers: play.answers, index: play.index,
      startedAt: play.startedAt, name: play.name, roll: play.roll,
    }));
  } catch (_) { /* private browsing: keep going without saving */ }
}

function load() {
  try { return JSON.parse(localStorage.getItem(storageKey()) || "null"); } catch (_) { return null; }
}

function show(step) {
  ["code-step", "name-step", "question-step", "result-step", "closed-step"].forEach((id) => {
    $(`#${id}`).classList.toggle("hidden", id !== step);
  });
  $("#question-nav").classList.toggle("hidden", step !== "question-step");
  window.scrollTo({ top: 0 });
}

function escapeHtml(value) {
  const node = document.createElement("div");
  node.textContent = String(value ?? "");
  return node.innerHTML;
}

async function request(url, options = {}) {
  const response = await fetch(url, {
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    credentials: "same-origin",
    ...options,
  });
  let data = {};
  try { data = await response.json(); } catch (_) { /* not JSON */ }
  if (!response.ok) {
    const error = new Error(typeof data.detail === "string" ? data.detail
      : Array.isArray(data.detail) ? data.detail[0]?.msg || "Please check your answers."
      : "Could not reach the quiz. Check your internet and try again.");
    error.status = response.status;
    throw error;
  }
  return data;
}

function setMessage(selector, text = "", error = false) {
  $(selector).textContent = text;
  $(selector).classList.toggle("error", error);
}

function showClosed(title, text) {
  $("#closed-title").textContent = title;
  $("#closed-text").textContent = text;
  show("closed-step");
}

async function start(code) {
  play.code = code;
  history.replaceState(null, "", `/q/${code}`);
  let info;
  try {
    info = await request(`/api/play/${encodeURIComponent(code)}`);
  } catch (error) {
    if (error.status === 404) {
      show("code-step");
      setMessage("#code-message", error.message, true);
      return;
    }
    showClosed("Can't reach the quiz", error.message);
    return;
  }
  document.title = `${info.title} · Live quiz`;
  const saved = load();
  if (saved?.participant) {
    Object.assign(play, saved);
    try {
      const resume = await request(`/api/play/${encodeURIComponent(code)}/questions?participant=${encodeURIComponent(play.participant)}`);
      if (resume.submitted) return showResult(resume);
      play.questions = resume.questions;
      return showQuestion(Math.min(play.index || 0, play.questions.length - 1));
    } catch (error) {
      if (error.status === 409) return showClosed("This quiz has closed", "Your teacher closed the quiz before you submitted.");
    }
  }
  if (info.status !== "open") return showClosed("This quiz is closed", "Ask your teacher if it will open again.");
  $("#quiz-title").textContent = info.title;
  $("#quiz-count").textContent = `${info.question_count} questions`;
  if (info.signed_in_as) $("#name-input").placeholder = info.signed_in_as.split("@")[0];
  try { $("#name-input").value = localStorage.getItem("quiz:name") || ""; } catch (_) { /* ignore */ }
  show("name-step");
  if (!$("#name-input").value) $("#name-input").focus();
}

$("#code-form").onsubmit = (event) => {
  event.preventDefault();
  const code = $("#code-input").value.replace(/\D/g, "");
  if (code.length !== 6) return setMessage("#code-message", "The code has 6 digits.", true);
  setMessage("#code-message", "Opening...");
  start(code);
};

$("#name-form").onsubmit = async (event) => {
  event.preventDefault();
  const name = $("#name-input").value.trim();
  if (!name) return;
  $("#start-button").disabled = true;
  setMessage("#name-message", "Starting...");
  try {
    const joined = await request(`/api/play/${encodeURIComponent(play.code)}/join`, {
      method: "POST", body: JSON.stringify({ name, roll_number: $("#roll-input").value.trim() }),
    });
    Object.assign(play, {
      participant: joined.participant, questions: joined.questions, answers: {}, index: 0,
      startedAt: Date.now(), name, roll: $("#roll-input").value.trim(),
    });
    try { localStorage.setItem("quiz:name", name); } catch (_) { /* ignore */ }
    save();
    showQuestion(0);
  } catch (error) {
    setMessage("#name-message", error.message, true);
  } finally {
    $("#start-button").disabled = false;
  }
};

function showQuestion(index) {
  play.index = index;
  save();
  const question = play.questions[index];
  const total = play.questions.length;
  $("#question-number").textContent = `Question ${index + 1} of ${total}`;
  $("#progress-bar").style.width = `${(100 * Object.keys(play.answers).length) / total}%`;
  $("#question-text").textContent = question.question;
  $("#options").innerHTML = question.options.map((option, position) => `<li>
      <button class="option ${play.answers[question.id] === option.index ? "chosen" : ""}" type="button" data-index="${option.index}">
        <b>${LETTERS[position]}</b><span>${escapeHtml(option.text)}</span></button></li>`).join("");
  $("#dots").innerHTML = play.questions.map((item, position) => `<button type="button" data-jump="${position}"
      class="${item.id in play.answers ? "done" : ""} ${position === index ? "here" : ""}" aria-label="Question ${position + 1}">${position + 1}</button>`).join("");
  $("#back-button").disabled = index === 0;
  $("#next-button").textContent = index === total - 1 ? "Submit" : "Next";
  setMessage("#question-message");
  show("question-step");
}

$("#options").addEventListener("click", (event) => {
  const button = event.target.closest(".option");
  if (!button) return;
  const question = play.questions[play.index];
  play.answers[question.id] = Number(button.dataset.index);
  save();
  showQuestion(play.index);
});
$("#dots").addEventListener("click", (event) => {
  const button = event.target.closest("[data-jump]");
  if (button) showQuestion(Number(button.dataset.jump));
});
$("#back-button").onclick = () => play.index > 0 && showQuestion(play.index - 1);
$("#next-button").onclick = () => {
  if (play.index < play.questions.length - 1) return showQuestion(play.index + 1);
  submit();
};

async function submit() {
  const missing = play.questions.filter((question) => !(question.id in play.answers)).length;
  if (missing && !confirm(`${missing} question${missing === 1 ? " is" : "s are"} not answered. Submit anyway?`)) return;
  $("#next-button").disabled = true;
  setMessage("#question-message", "Submitting...");
  try {
    const result = await request(`/api/play/${encodeURIComponent(play.code)}/submit`, {
      method: "POST",
      body: JSON.stringify({
        participant: play.participant, name: play.name, roll_number: play.roll || "",
        answers: play.answers, seconds_taken: Math.round((Date.now() - play.startedAt) / 1000),
      }),
    });
    showResult(result);
  } catch (error) {
    setMessage("#question-message", `${error.message} Your answers are saved on this phone; tap Submit again.`, true);
  } finally {
    $("#next-button").disabled = false;
  }
}

function showResult(result) {
  const percent = result.total ? Math.round((100 * result.score) / result.total) : 0;
  $("#result-title").textContent = percent >= 80 ? `Great work, ${result.name}!` : percent >= 50 ? `Good effort, ${result.name}` : `Thanks, ${result.name}`;
  $("#result-score").innerHTML = `${result.score}<span> / ${result.total}</span>`;
  $("#result-note").textContent = "Here are the right answers. Your teacher can see your score.";
  $("#review").innerHTML = result.review.map((item, index) => {
    const right = item.chosen === item.answer;
    const yours = item.chosen === null || item.chosen === undefined ? "Not answered" : item.options[item.chosen];
    return `<li class="${right ? "right" : "wrong"}">
      <p>${index + 1}. ${escapeHtml(item.question)}</p>
      <span class="answer ${right ? "good" : "bad"}">${right ? "✓" : "✗"} Your answer: ${escapeHtml(yours)}</span>
      ${right ? "" : `<span class="answer good">Correct: ${escapeHtml(item.options[item.answer])}</span>`}
      ${item.explanation ? `<small>${escapeHtml(item.explanation)}</small>` : ""}</li>`;
  }).join("");
  show("result-step");
}

$("#closed-retry").onclick = () => start(play.code);

const fromPath = location.pathname.match(/^\/q\/(\d{6})$/);
if (fromPath) start(fromPath[1]);
else show("code-step");
