"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const lines = (v) => String(v || "").split("\n").map((s) => s.trim()).filter(Boolean);

const STATUS = {
  applied: "Applied",
  skipped_unknown: "Needs answer",
  external: "Company site",
  dry_run: "Dry run",
  skipped_filter: "Filtered out",
  already_applied: "Already applied",
  closed: "Closed",
  error: "Error",
};
const EXP_LEVELS = { 1: "Internship", 2: "Entry level", 3: "Associate", 4: "Mid-Senior", 5: "Director", 6: "Executive" };
const WORKPLACE = { 1: "On-site", 2: "Remote", 3: "Hybrid" };
const PROFILE_FIELDS = [
  ["first_name", "First name"], ["last_name", "Last name"], ["email", "Email", "email"],
  ["phone", "Phone", "tel"], ["phone_country_code", "Phone country code", "text", "As LinkedIn shows it, e.g. India (+91)"],
  ["city", "City", "text", "e.g. Hyderabad, Telangana, India"],
  ["linkedin_url", "LinkedIn profile URL", "url"], ["website", "Website or GitHub", "url"],
  ["current_company", "Current company"], ["current_title", "Current job title"],
  ["salary_expectation", "Expected salary", "text", "Numbers only"], ["notice_period_days", "Notice period (days)", "number"],
  ["years_of_experience_default", "Total years of experience", "number"],
];

async function api(path, opts = {}) {
  const init = { ...opts };
  if (opts.json !== undefined) {
    init.method = init.method || "POST";
    init.headers = { "Content-Type": "application/json" };
    init.body = JSON.stringify(opts.json);
  }
  const res = await fetch(path, init);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

let toastTimer;
function toast(msg, bad = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.toggle("bad", bad);
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), bad ? 6000 : 3000);
}

function when(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  const today = new Date();
  const time = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  if (d.toDateString() === today.toDateString()) return `Today ${time}`;
  return d.toLocaleDateString([], { month: "short", day: "numeric" }) + ` ${time}`;
}

/* ------------------------------------------------------------ navigation */
const loaders = {};
let current = "run";
function show(view) {
  current = view;
  $$(".nav button").forEach((b) => (b.dataset.view === view ? b.setAttribute("aria-current", "page") : b.removeAttribute("aria-current")));
  $$(".view").forEach((v) => (v.hidden = v.id !== `view-${view}`));
  history.replaceState(null, "", `#${view}`);
  loaders[view]?.();
}
$$(".nav button").forEach((b) => b.addEventListener("click", () => show(b.dataset.view)));
window.addEventListener("hashchange", () => {
  const v = location.hash.slice(1);
  if (v !== current && $(`#view-${CSS.escape(v)}`)) show(v);
});

/* ------------------------------------------------------------ status + run */
let lastStatus = null;
async function refreshStatus() {
  let s;
  try { s = await api("/api/status"); } catch { return; }
  const wasRunning = lastStatus?.running;
  lastStatus = s;

  const qc = $("#q-count");
  qc.hidden = !s.unanswered;
  qc.textContent = s.unanswered;

  const t = s.today || {};
  const parts = [`<b>${s.applied_today}</b> sent today`];
  if (s.limits?.max_applications_per_day) parts[0] += ` of ${s.limits.max_applications_per_day} allowed`;
  if (s.unanswered) parts.push(`<b>${s.unanswered}</b> question${s.unanswered === 1 ? "" : "s"} waiting on you`);
  if (t.external) parts.push(`<b>${t.external}</b> new on company sites`);
  if (t.dry_run) parts.push(`<b>${t.dry_run}</b> dry-run forms filled`);
  $("#today").innerHTML = parts.join(", ") + ".";

  $("#btn-start").hidden = s.running;
  $("#btn-stop").hidden = !s.running;
  $("#btn-login").disabled = s.running;
  const st = $("#run-state");
  st.classList.remove("bad");
  if (s.running) {
    const what = s.kind === "login" ? "Waiting for you to log in. Use the browser window that opened." : "Run in progress. The bot is working in its own browser window; leave it alone until it finishes.";
    st.innerHTML = `<span class="live" aria-hidden="true"></span>${esc(what)} Started ${esc(when(s.started))}.`;
  } else if (s.exit_code != null && s.kind) {
    const msgs = {
      0: s.kind === "login" ? "Login finished." : "Run finished.",
      2: "Stopped: LinkedIn showed a security check. Open LinkedIn yourself, complete it, and try again later.",
      3: "Not logged in. Use Log in to LinkedIn first.",
      1: "The run could not start. Check Settings, then read the log below.",
    };
    st.textContent = msgs[s.exit_code] ?? `Stopped (exit code ${s.exit_code}).`;
    st.classList.toggle("bad", s.exit_code !== 0);
  } else {
    st.textContent = "";
  }

  const setup = s.setup;
  const items = [
    [setup.config && setup.answers, "Settings saved"],
    [setup.resume, "Resume uploaded"],
    [setup.login, "Logged in to LinkedIn"],
    [s.summary.dry_run || s.summary.applied, "First dry run done"],
  ];
  $("#setup").innerHTML = `<h2>Getting started</h2><ul>${items.map(([ok, l]) => `<li class="${ok ? "done" : ""}">${esc(l)}</li>`).join("")}</ul>`;

  if (wasRunning && !s.running) {
    pollLog();
    if (current === "jobs") loadJobs();
    if (current === "questions") loadQuestions();
  }
}

$("#btn-start").addEventListener("click", async () => {
  try {
    await api("/api/run", { json: { dry_run: $("#opt-dry").checked, max: Number($("#opt-max").value) || null } });
    $("#tape").textContent = "";
    logState = { offset: 0, name: "" };
    toast($("#opt-dry").checked ? "Dry run started" : "Run started");
    refreshStatus();
  } catch (e) { toast(e.message, true); }
});
$("#btn-stop").addEventListener("click", async () => {
  await api("/api/stop", { method: "POST" });
  toast("Run stopped");
  refreshStatus();
});
$("#btn-login").addEventListener("click", async () => {
  try {
    await api("/api/login", { method: "POST" });
    toast("A browser window opened. Log in there.");
    refreshStatus();
  } catch (e) { toast(e.message, true); }
});

let logState = { offset: 0, name: "" };
function lineClass(l) {
  if (/ERROR|Traceback|Exception/.test(l)) return "err";
  if (/\[applied\]|Logged in/.test(l)) return "ok";
  if (/\[(skipped_unknown|error)\]|WARNING/.test(l)) return "warn";
  if (/ Search '|Run started|Run finished/.test(l)) return "head";
  if (/\[(skipped_filter|already_applied|closed|external)\]|page \d+:/.test(l)) return "dim";
  return "";
}
async function pollLog() {
  let r;
  try { r = await api(`/api/log?offset=${logState.offset}&name=${encodeURIComponent(logState.name)}`); } catch { return; }
  const tape = $("#tape");
  if (r.name && r.name !== logState.name) tape.textContent = "";
  logState = { offset: r.offset, name: r.name };
  if (!r.text) return;
  const frag = document.createDocumentFragment();
  r.text.split(/(?<=\n)/).forEach((l) => {
    const span = document.createElement("span");
    const c = lineClass(l);
    if (c) span.className = c;
    span.textContent = l;
    frag.appendChild(span);
  });
  tape.appendChild(frag);
  if ($("#opt-follow").checked) tape.scrollTop = tape.scrollHeight;
}

/* ------------------------------------------------------------ jobs */
let jobTimer;
async function loadJobs() {
  const q = encodeURIComponent($("#job-q").value);
  const st = encodeURIComponent($("#job-status").value);
  const rows = await api(`/api/jobs?q=${q}&status=${st}`).catch((e) => (toast(e.message, true), []));
  $("#jobs-empty").hidden = rows.length > 0;
  $(".table-wrap").hidden = rows.length === 0;
  $("#job-rows").innerHTML = rows.map((j) => `
    <tr>
      <td><span class="stamp ${esc(j.status)}">${esc(STATUS[j.status] || j.status)}</span></td>
      <td><span class="role">${esc(j.title || "Untitled role")}</span><span class="sub">${esc(j.company)}</span><span class="sub loc-m">${esc(j.location)}</span>
        ${j.reason ? `<span class="reason">${esc(j.reason)}</span>` : ""}</td>
      <td>${esc(j.location)}</td>
      <td class="when">${esc(when(j.updated_at))}</td>
      <td>${j.url ? `<a class="open" href="${esc(j.url)}" target="_blank" rel="noopener">Open on LinkedIn</a>` : ""}</td>
    </tr>`).join("");
}
loaders.jobs = loadJobs;
$("#job-q").addEventListener("input", () => { clearTimeout(jobTimer); jobTimer = setTimeout(loadJobs, 250); });
$("#job-status").addEventListener("change", loadJobs);

/* ------------------------------------------------------------ questions */
async function loadQuestions() {
  const rows = await api("/api/questions").catch((e) => (toast(e.message, true), []));
  $("#questions-empty").hidden = rows.length > 0;
  const list = $("#question-list");
  list.innerHTML = "";
  rows.forEach((r, i) => {
    const li = document.createElement("li");
    li.className = "q";
    const seen = `Seen ${r.times_seen} time${r.times_seen === 1 ? "" : "s"}, last ${when(r.last_seen)}`;
    let body;
    if (r.options.length) {
      body = `<div class="choices" role="radiogroup" aria-label="Answer">${r.options.map((o) => `
        <label class="choice"><input type="radio" name="q${i}" value="${esc(o)}"><span>${esc(o)}</span></label>`).join("")}</div>
        <div class="answer-row"><button class="btn primary small" data-save>Save answer</button><button class="linkish" data-ignore>Ignore</button></div>`;
    } else if (r.skill) {
      body = `<div class="skill-line"><label class="sr" for="sk${i}">Skill</label>Years of experience with
        <input type="text" id="sk${i}" value="${esc(r.skill)}" data-skill> <label class="sr" for="yr${i}">Years</label><input type="number" id="yr${i}" min="0" max="60" step="1" data-years style="width:90px"> years</div>
        <div class="answer-row"><button class="btn primary small" data-save>Save for this skill</button><button class="linkish" data-ignore>Ignore</button></div>`;
    } else {
      body = `<div class="answer-row"><label class="sr" for="a${i}">Answer</label><input type="text" id="a${i}" data-text placeholder="Your answer">
        <button class="btn primary small" data-save>Save answer</button><button class="linkish" data-ignore>Ignore</button></div>`;
    }
    li.innerHTML = `<h3>${esc(r.question)}</h3><p class="meta">${esc(seen)}</p>${body}`;

    $("[data-save]", li).addEventListener("click", async () => {
      const payload = { question: r.question };
      if (r.options.length) payload.answer = $("input[type=radio]:checked", li)?.value || "";
      else if (r.skill) { payload.answer = $("[data-years]", li).value; payload.skill = $("[data-skill]", li).value.trim(); }
      else payload.answer = $("[data-text]", li).value;
      try {
        const res = await api("/api/questions/answer", { json: payload });
        li.classList.add("saved");
        toast(res.also_resolved ? `Saved. That also answered ${res.also_resolved} other question${res.also_resolved === 1 ? "" : "s"}.` : "Saved. The bot will use it from the next run.");
        setTimeout(() => { loadQuestions(); refreshStatus(); }, 600);
      } catch (e) { toast(e.message, true); }
    });
    $("[data-ignore]", li).addEventListener("click", async () => {
      await api("/api/questions/ignore", { json: { question: r.question } });
      li.remove();
      refreshStatus();
      if (!list.children.length) $("#questions-empty").hidden = false;
    });
    $("[data-text]", li)?.addEventListener("keydown", (e) => { if (e.key === "Enter") $("[data-save]", li).click(); });
    list.appendChild(li);
  });
}
loaders.questions = loadQuestions;

/* ------------------------------------------------------------ settings */
function chipBoxes(container, map, selected, name) {
  container.innerHTML = Object.entries(map).map(([v, l]) => `
    <label class="choice"><input type="checkbox" name="${name}" value="${v}" ${selected.map(String).includes(v) ? "checked" : ""}><span>${esc(l)}</span></label>`).join("");
}
function companyRow(c = {}) {
  const tr = document.createElement("tr");
  tr.innerHTML = `
    <td><input type="text" data-k="name" aria-label="Company name" value="${esc(c.name)}" placeholder="Company name"></td>
    <td><input type="text" data-k="match" aria-label="Also matches" value="${esc((c.match || []).join(", "))}" placeholder="comma separated"></td>
    <td><input type="text" data-k="linkedin_id" aria-label="LinkedIn company ID" value="${esc(c.linkedin_id ?? "")}" placeholder="optional"></td>
    <td><button type="button" class="icon-btn">Remove</button></td>`;
  $("button", tr).addEventListener("click", () => tr.remove());
  return tr;
}
async function loadSettings() {
  const c = await api("/api/config").catch((e) => (toast(e.message, true), null));
  if (!c) return;
  const f = $("#settings-form");
  const s = c.search || {}, fl = c.filters || {}, li = c.limits || {}, ap = c.apply || {};
  f.keywords.value = (s.keywords || []).join("\n");
  f.locations.value = (s.locations || []).join("\n");
  const hrs = s.posted_within_hours == null ? "" : String(s.posted_within_hours);
  if (![...f.posted_within_hours.options].some((o) => o.value === hrs)) f.posted_within_hours.add(new Option(`Last ${hrs} hours`, hrs));
  f.posted_within_hours.value = hrs;
  f.max_pages_per_search.value = s.max_pages_per_search ?? 2;
  f.easy_apply_only.checked = !!s.easy_apply_only;
  chipBoxes($("#exp-levels"), EXP_LEVELS, s.experience_levels || [], "exp");
  chipBoxes($("#workplace"), WORKPLACE, s.workplace_types || [], "wt");
  const body = $("#company-rows");
  body.innerHTML = "";
  (c.companies || []).forEach((co) => body.appendChild(companyRow(co)));
  f.title_include_any.value = (fl.title_include_any || []).join("\n");
  f.title_exclude.value = (fl.title_exclude || []).join("\n");
  f.description_exclude.value = (fl.description_exclude || []).join("\n");
  f.max_applications_per_run.value = li.max_applications_per_run ?? 20;
  f.max_applications_per_day.value = li.max_applications_per_day ?? 40;
  f.on_unknown_question.value = ap.on_unknown_question || "skip";
  f.unfollow_company.checked = ap.unfollow_company !== false;
  f.dry_run.checked = !!ap.dry_run;
  $("#resume-line").textContent = ap.resume_path ? (lastStatus?.setup.resume ? ap.resume_path : `${ap.resume_path} (file not found)`) : "No resume set";
  $("#opt-max").value = li.max_applications_per_run ?? 20;
}
loaders.settings = loadSettings;
$("#add-company").addEventListener("click", () => {
  const tr = companyRow();
  $("#company-rows").appendChild(tr);
  $("input", tr).focus();
});
$("#settings-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target;
  const num = (v, d) => (v === "" || v == null ? d : Number(v));
  const companies = $$("#company-rows tr").map((tr) => {
    const name = $("[data-k=name]", tr).value.trim();
    const match = $("[data-k=match]", tr).value.split(",").map((s) => s.trim()).filter(Boolean);
    const id = $("[data-k=linkedin_id]", tr).value.trim();
    const o = { name, match: match.length ? match : [name.toLowerCase()] };
    if (id) o.linkedin_id = /^\d+$/.test(id) ? Number(id) : id;
    return o;
  }).filter((o) => o.name);
  const payload = {
    search: {
      keywords: lines(f.keywords.value),
      locations: lines(f.locations.value),
      posted_within_hours: f.posted_within_hours.value === "" ? null : Number(f.posted_within_hours.value),
      easy_apply_only: f.easy_apply_only.checked,
      max_pages_per_search: num(f.max_pages_per_search.value, 2),
      experience_levels: $$("input[name=exp]:checked").map((i) => Number(i.value)),
      workplace_types: $$("input[name=wt]:checked").map((i) => Number(i.value)),
    },
    companies,
    filters: {
      title_include_any: lines(f.title_include_any.value),
      title_exclude: lines(f.title_exclude.value),
      description_exclude: lines(f.description_exclude.value),
    },
    limits: {
      max_applications_per_run: num(f.max_applications_per_run.value, 20),
      max_applications_per_day: num(f.max_applications_per_day.value, 40),
    },
    apply: {
      on_unknown_question: f.on_unknown_question.value,
      unfollow_company: f.unfollow_company.checked,
      dry_run: f.dry_run.checked,
    },
  };
  if (!payload.search.keywords.length) return toast("Add at least one job title or keyword.", true);
  try {
    await api("/api/config", { method: "PUT", json: payload });
    toast("Settings saved");
    refreshStatus();
  } catch (err) { toast(err.message, true); }
});
$("#resume-file").addEventListener("change", async (e) => {
  const file = e.target.files[0];
  if (!file) return;
  const fd = new FormData();
  fd.append("file", file);
  try {
    const r = await api("/api/resume", { method: "POST", body: fd });
    $("#resume-line").textContent = r.resume_path;
    toast("Resume uploaded");
    refreshStatus();
  } catch (err) { toast(err.message, true); }
  e.target.value = "";
});

/* ------------------------------------------------------------ answers */
function skillRow(name = "", years = "") {
  const tr = document.createElement("tr");
  tr.innerHTML = `
    <td><input type="text" data-k="skill" aria-label="Skill" value="${esc(name)}" placeholder="e.g. python"></td>
    <td><input type="number" data-k="years" aria-label="Years" min="0" max="60" step="0.5" value="${esc(years)}" style="width:90px"></td>
    <td><button type="button" class="icon-btn">Remove</button></td>`;
  $("button", tr).addEventListener("click", () => tr.remove());
  return tr;
}
function ruleRow(rule = { match: [], answer: "" }) {
  const li = document.createElement("li");
  li.className = "rule";
  li.innerHTML = `
    <label>When the question matches<textarea data-k="match" rows="${Math.max(2, (rule.match || []).length)}" spellcheck="false">${esc((rule.match || []).join("\n"))}</textarea></label>
    <label>Answer<input type="text" data-k="answer" value="${esc(rule.answer ?? "")}" placeholder="Leave blank to skip these jobs"><span class="blank-note">No answer yet: jobs asking this are skipped.</span></label>
    <button type="button" class="icon-btn" aria-label="Remove rule">Remove</button>`;
  const sync = () => li.classList.toggle("blank", !$("[data-k=answer]", li).value.trim());
  $("[data-k=answer]", li).addEventListener("input", sync);
  $("button", li).addEventListener("click", () => li.remove());
  sync();
  return li;
}
async function loadAnswers() {
  const a = await api("/api/answers").catch((e) => (toast(e.message, true), null));
  if (!a) return;
  const p = a.profile || {};
  $("#profile-fields").innerHTML = PROFILE_FIELDS.map(([k, l, type = "text", hint]) => `
    <label>${esc(l)}${hint ? `<small>${esc(hint)}</small>` : ""}<input type="${type}" name="p_${k}" value="${esc(p[k] ?? "")}" ${type === "number" ? 'min="0"' : ""}></label>`).join("");
  const f = $("#answers-form");
  f.cover_letter.value = p.cover_letter || "";
  f.use_default_years_for_unknown_skills.checked = !!a.use_default_years_for_unknown_skills;
  const sk = $("#skill-rows");
  sk.innerHTML = "";
  Object.entries(a.skills_experience || {}).forEach(([k, v]) => sk.appendChild(skillRow(k, v)));
  const rl = $("#rule-rows");
  rl.innerHTML = "";
  (a.rules || []).forEach((r) => rl.appendChild(ruleRow(r)));
}
loaders.answers = loadAnswers;
$("#add-skill").addEventListener("click", () => { const tr = skillRow(); $("#skill-rows").appendChild(tr); $("input", tr).focus(); });
$("#add-rule").addEventListener("click", () => { const li = ruleRow(); $("#rule-rows").appendChild(li); $("textarea", li).focus(); });
$("#answers-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target;
  const profile = {};
  PROFILE_FIELDS.forEach(([k, , type]) => {
    const v = f[`p_${k}`].value.trim();
    profile[k] = type === "number" ? (v === "" ? "" : Number(v)) : v;
  });
  profile.cover_letter = f.cover_letter.value.trim();
  const skills = {};
  $$("#skill-rows tr").forEach((tr) => {
    const name = $("[data-k=skill]", tr).value.trim().toLowerCase();
    const yrs = $("[data-k=years]", tr).value;
    if (name && yrs !== "") skills[name] = Number(yrs);
  });
  const rules = $$("#rule-rows .rule").map((li) => ({
    match: lines($("[data-k=match]", li).value),
    answer: $("[data-k=answer]", li).value.trim(),
  })).filter((r) => r.match.length);
  try {
    const res = await api("/api/answers", { method: "PUT", json: {
      profile, skills_experience: skills, rules,
      use_default_years_for_unknown_skills: f.use_default_years_for_unknown_skills.checked,
    } });
    toast(res.also_resolved ? `Answers saved. ${res.also_resolved} waiting question${res.also_resolved === 1 ? " is" : "s are"} now answered.` : "Answers saved");
    refreshStatus();
  } catch (err) { toast(err.message, true); }
});

/* ------------------------------------------------------------ boot */
(async function boot() {
  await refreshStatus();
  loadSettings(); // fills the run-size default too
  pollLog();
  const start = location.hash.slice(1);
  show(loaders[start] ? start : "run");
  setInterval(refreshStatus, 3000);
  setInterval(() => { if (lastStatus?.running || current === "run") pollLog(); }, 1500);
})();
