// The phone page for a live quiz: /q/<code>. No sign-in.
// Two modes:
// * self: all questions on the phone; answers are kept on the phone until submitted, so a
//   refresh or a dropped connection does not lose them.
// * live (game): the teacher's projector shows one question at a time. This page polls the
//   server, shows the answer buttons while the question is open, then whether you were right,
//   your points and your place.
const $ = (selector) => document.querySelector(selector);
const LETTERS = "ABCDEF";
const SHAPES = ["▲", "◆", "●", "■", "★", "⬟"];
const play = { code: "", participant: "", questions: [], answers: {}, index: 0, startedAt: 0, name: "", roll: "", mode: "self" };
const game = { timer: 0, key: "", view: null, sending: false, deadline: 0 };

function storageKey() {
  return `quiz:${play.code}`;
}

function save() {
  try {
    localStorage.setItem(storageKey(), JSON.stringify({
      participant: play.participant, answers: play.answers, index: play.index,
      startedAt: play.startedAt, name: play.name, roll: play.roll, mode: play.mode,
    }));
  } catch (_) { /* private browsing: keep going without saving */ }
}

function load() {
  try { return JSON.parse(localStorage.getItem(storageKey()) || "null"); } catch (_) { return null; }
}

function show(step) {
  ["code-step", "name-step", "question-step", "game-step", "result-step", "closed-step"].forEach((id) => {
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

// The server sends question_html / option html with maths already turned into safe MathML.
function richText(html, text) {
  return html || escapeHtml(text);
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
  stopGame();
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
  play.mode = info.mode || "self";
  const saved = load();
  if (saved?.participant) {
    Object.assign(play, saved, { mode: info.mode || "self" });
    if (play.mode === "live") return startGame();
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
  $("#quiz-count").textContent = play.mode === "live" ? `Game · ${info.question_count} questions` : `${info.question_count} questions`;
  $("#start-button").textContent = play.mode === "live" ? "Join the game" : "Start the quiz";
  if (info.signed_in_as) $("#name-input").placeholder = info.signed_in_as.split("@")[0];
  try { $("#name-input").value = localStorage.getItem("quiz:name") || ""; } catch (_) { /* ignore */ }
  if (!$("#name-input").value && info.signed_in_name) $("#name-input").value = info.signed_in_name;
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
  setMessage("#name-message", play.mode === "live" ? "Joining..." : "Starting...");
  try {
    const joined = await request(`/api/play/${encodeURIComponent(play.code)}/join`, {
      method: "POST", body: JSON.stringify({ name, roll_number: $("#roll-input").value.trim() }),
    });
    Object.assign(play, {
      participant: joined.participant, questions: joined.questions || [], answers: {}, index: 0,
      startedAt: Date.now(), name, roll: $("#roll-input").value.trim(), mode: joined.mode || "self",
    });
    try { localStorage.setItem("quiz:name", name); } catch (_) { /* ignore */ }
    save();
    if (play.mode === "live") startGame();
    else showQuestion(0);
  } catch (error) {
    setMessage("#name-message", error.message, true);
  } finally {
    $("#start-button").disabled = false;
  }
};

// ---------------------------------------------------------------------------
// Self-paced mode
// ---------------------------------------------------------------------------

function answered(question) {
  const value = play.answers[question.id];
  return value !== undefined && value !== null && value !== "";
}

function showQuestion(index) {
  play.index = index;
  save();
  const question = play.questions[index];
  const total = play.questions.length;
  $("#question-number").textContent = `Question ${index + 1} of ${total}`;
  $("#progress-bar").style.width = `${(100 * play.questions.filter(answered).length) / total}%`;
  $("#question-text").innerHTML = richText(question.question_html, question.question);
  if (question.type === "number") {
    const value = play.answers[question.id] ?? "";
    $("#options").innerHTML = `<li class="number-answer">
      <label>Your answer ${question.unit ? `<small class="unit">in ${escapeHtml(question.unit)}</small>` : ""}
        <input id="number-input" inputmode="decimal" autocomplete="off" maxlength="30" value="${escapeHtml(value)}" placeholder="e.g. 12.5"></label></li>`;
    $("#number-input").addEventListener("input", (event) => {
      play.answers[question.id] = event.target.value.trim();
      save();
      $("#progress-bar").style.width = `${(100 * play.questions.filter(answered).length) / total}%`;
    });
  } else {
    $("#options").innerHTML = question.options.map((option, position) => `<li>
      <button class="option ${question.type === "true_false" ? "tf" : ""} ${play.answers[question.id] === option.index ? "chosen" : ""}" type="button" data-index="${option.index}">
        ${question.type === "true_false" ? "" : `<b>${LETTERS[position]}</b>`}<span>${richText(option.html, option.text)}</span></button></li>`).join("");
  }
  $("#dots").innerHTML = play.questions.map((item, position) => `<button type="button" data-jump="${position}"
      class="${answered(item) ? "done" : ""} ${position === index ? "here" : ""}" aria-label="Question ${position + 1}">${position + 1}</button>`).join("");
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
  const missing = play.questions.filter((question) => !answered(question)).length;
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
    const right = item.correct ?? item.chosen === item.answer;
    const yours = item.your_answer || (item.chosen === null || item.chosen === undefined ? "" : item.options[item.chosen]) || "Not answered";
    const correct = item.correct_text ?? item.options[item.answer];
    return `<li class="${right ? "right" : "wrong"}">
      <p>${index + 1}. ${richText(item.question_html, item.question)}</p>
      <span class="answer ${right ? "good" : "bad"}">${right ? "✓" : "✗"} Your answer: ${escapeHtml(yours)}</span>
      ${right ? "" : `<span class="answer good">Correct: ${escapeHtml(correct)}</span>`}
      ${item.explanation ? `<small>${richText(item.explanation_html, item.explanation)}</small>` : ""}</li>`;
  }).join("");
  show("result-step");
}

// ---------------------------------------------------------------------------
// Game mode
// ---------------------------------------------------------------------------

function stopGame() {
  clearTimeout(game.timer);
  game.timer = 0;
}

function startGame() {
  stopGame();
  game.key = "";
  show("game-step");
  pollGame();
}

async function pollGame() {
  try {
    const view = await request(`/api/play/${encodeURIComponent(play.code)}/live?participant=${encodeURIComponent(play.participant)}`);
    game.view = view;
    renderGame(view);
    if (view.phase === "podium") return stopGame();
  } catch (error) {
    if (error.status === 404) {
      try { localStorage.removeItem(storageKey()); } catch (_) { /* ignore */ }
      return showClosed("Join again", error.message);
    }
    // A network blip: keep trying.
  }
  game.timer = setTimeout(pollGame, game.view?.phase === "question" ? 1000 : 1500);
}

function ordinal(n) {
  const s = ["th", "st", "nd", "rd"], v = n % 100;
  return n + (s[(v - 20) % 10] || s[v] || s[0]);
}

function renderGame(view) {
  const key = `${view.phase}:${view.index}:${view.answered ? 1 : 0}:${view.phase === "lobby" ? view.me?.players : ""}`;
  game.deadline = Date.now() + (view.seconds_left || 0) * 1000;
  const clock = $("#game-clock");
  if (key === game.key) {
    if (clock) updateClock();
    return;
  }
  game.key = key;
  const me = view.me || {};
  const box = $("#game-step");
  if (view.phase === "lobby") {
    box.innerHTML = `<span class="overline">You're in!</span><h1>${escapeHtml(me.name)}</h1>
      <div class="big-emoji">👀</div><p class="muted">Look at your teacher's screen. The first question will appear here.</p>
      <p class="muted names-hint">${me.players} player${me.players === 1 ? "" : "s"} joined</p>`;
  } else if (view.phase === "question" && view.answered) {
    box.innerHTML = `<span class="overline">Question ${view.index + 1} of ${view.total}</span>
      <div class="big-emoji">✅</div><h1>Answer locked in</h1><p class="muted">Wait for the others...</p>`;
  } else if (view.phase === "question") {
    const q = view.question;
    let answers;
    if (q.type === "number") {
      answers = `<form id="game-number" class="card number-answer">
          <label>Your answer ${q.unit ? `<small class="unit">in ${escapeHtml(q.unit)}</small>` : ""}
            <input id="game-number-input" inputmode="decimal" autocomplete="off" maxlength="30" placeholder="e.g. 12.5" required></label>
          <button class="button" type="submit">Send</button>
          <p id="game-message" class="message" role="status"></p></form>`;
    } else {
      answers = `<div class="tiles ${q.options.length === 2 ? "one" : ""}">${q.options.map((option, position) => `
          <button class="tile c${option.index % 6}" type="button" data-answer="${option.index}">
            <span class="shape" aria-hidden="true">${SHAPES[option.index % 6]}</span><span>${richText(option.html, option.text)}</span></button>`).join("")}</div>
          <p id="game-message" class="message" role="status"></p>`;
    }
    box.innerHTML = `<span class="overline">Question ${view.index + 1} of ${view.total}</span>
      <div><span class="clock" id="game-clock"></span></div>
      <p class="question">${richText(q.question_html, q.question)}</p>${answers}`;
    updateClock();
    const form = $("#game-number");
    if (form) {
      form.onsubmit = (event) => { event.preventDefault(); sendAnswer($("#game-number-input").value.trim()); };
      $("#game-number-input").focus();
    }
  } else if (view.phase === "reveal") {
    const result = view.result || {};
    const tone = !result.answered ? "none" : result.correct ? "right" : "wrong";
    const headline = !result.answered ? "Time's up" : result.correct ? `Correct! +${result.gained}` : "Not this time";
    box.innerHTML = `<span class="overline">Question ${view.index + 1} of ${view.total}</span>
      <div class="result-banner ${tone}">${headline}
        ${result.answered && !result.correct ? `<small>You said: ${escapeHtml(result.your_answer)}</small>` : ""}</div>
      ${result.correct ? "" : `<p>Right answer: <strong>${richText(result.correct_html, result.correct_text)}</strong></p>`}
      ${result.explanation_html ? `<p class="muted">${result.explanation_html}</p>` : ""}
      <div class="stand"><div><b>${me.points}</b><span>points</span></div><div><b>${me.rank ? ordinal(me.rank) : "-"}</b><span>of ${me.players}</span></div></div>`;
  } else if (view.phase === "podium") {
    const medal = me.rank === 1 ? "🥇" : me.rank === 2 ? "🥈" : me.rank === 3 ? "🥉" : "🎉";
    box.innerHTML = `<span class="overline">Game over</span><div class="medal">${medal}</div>
      <h1>${me.rank ? `You came ${ordinal(me.rank)}` : "Thanks for playing"}</h1>
      <div class="stand"><div><b>${me.points}</b><span>points</span></div><div><b>${me.score} / ${view.total}</b><span>right</span></div></div>
      <ol class="review">${(view.podium || []).map((row) => `<li><p>${row.rank}. ${escapeHtml(row.name)}</p><small>${row.points} points</small></li>`).join("")}</ol>`;
  }
}

function updateClock() {
  const clock = $("#game-clock");
  if (!clock) return;
  const left = Math.max(0, Math.ceil((game.deadline - Date.now()) / 1000));
  clock.textContent = left;
  clock.classList.toggle("low", left <= 5);
}
setInterval(updateClock, 250);

$("#game-step").addEventListener("click", (event) => {
  const tile = event.target.closest("[data-answer]");
  if (tile) sendAnswer(Number(tile.dataset.answer));
});

async function sendAnswer(answer) {
  if (game.sending || !game.view?.question) return;
  if (answer === "") return;
  game.sending = true;
  $$tiles(true);
  try {
    await request(`/api/play/${encodeURIComponent(play.code)}/answer`, {
      method: "POST",
      body: JSON.stringify({ participant: play.participant, question_id: game.view.question.id, answer }),
    });
    game.view.answered = true;
    renderGame(game.view);
  } catch (error) {
    const message = $("#game-message");
    if (message) { message.textContent = error.message; message.classList.add("error"); }
    $$tiles(false);
  } finally {
    game.sending = false;
  }
}

function $$tiles(disabled) {
  document.querySelectorAll("#game-step .tile, #game-step button[type=submit]").forEach((button) => { button.disabled = disabled; });
}

$("#closed-retry").onclick = () => start(play.code);

const fromPath = location.pathname.match(/^\/q\/(\d{6})$/);
if (fromPath) start(fromPath[1]);
else show("code-step");
