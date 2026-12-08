"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const lines = (v) => String(v || "").split("\n").map((s) => s.trim()).filter(Boolean);
const fmt = (n) => Number(n || 0).toLocaleString();
const todayISO = () => new Date().toLocaleDateString("en-CA");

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
  const time = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  if (d.toDateString() === new Date().toDateString()) return `Today ${time}`;
  return d.toLocaleDateString([], { month: "short", day: "numeric" }) + ` ${time}`;
}
function day(iso) {
  if (!iso) return "";
  const d = new Date(iso.length === 10 ? iso + "T12:00:00" : iso);
  const diff = Math.round((new Date().setHours(12, 0, 0, 0) - new Date(d).setHours(12, 0, 0, 0)) / 864e5);
  if (diff === 0) return "Today";
  if (diff === 1) return "Yesterday";
  return d.toLocaleDateString([], { month: "short", day: "numeric" });
}

/* ------------------------------------------------------------ navigation */
const loaders = { collect: () => pollLog() };
let current = "collect";
function show(view) {
  current = view;
  $$(".nav button").forEach((b) => (b.dataset.view === view ? b.setAttribute("aria-current", "page") : b.removeAttribute("aria-current")));
  $$(".view").forEach((v) => (v.hidden = v.id !== `view-${view}`));
  if (location.hash.slice(1) !== view) history.replaceState(null, "", `#${view}`);
  loaders[view]?.();
}
$$(".nav button").forEach((b) => b.addEventListener("click", () => show(b.dataset.view)));
window.addEventListener("hashchange", () => {
  const v = location.hash.slice(1);
  if (v !== current && loaders[v]) show(v);
});

/* ------------------------------------------------------------ status */
let S = null;
async function refreshStatus() {
  let s;
  try { s = await api("/api/status"); } catch { return; }
  const was = S?.running;
  S = s;

  const nc = $("#new-count");
  nc.hidden = !s.new_today;
  nc.textContent = fmt(s.new_today);
  nc.title = `${s.new_today} new today`;

  const n = s.companies.length;
  $("#today").innerHTML = s.config_error
    ? esc(s.config_error)
    : `<b>${fmt(s.total)}</b> postings from ${n} compan${n === 1 ? "y" : "ies"}, <b>${fmt(s.new_today)}</b> new today.`;
  const h = s.search?.posted_within_hours;
  $("#window-note").textContent = h ? `(normally: posted in the last ${h < 48 ? h + " hours" : Math.round(h / 24) + " days"})` : "";

  const guest = s.collect_as === "guest";
  $("#session").innerHTML = guest
    ? `<span class="dot on"></span><span>Guest mode<span class="mode">No LinkedIn login used</span></span>`
    : s.logged_in
      ? `<span class="dot on"></span>Logged in to LinkedIn`
      : `<span class="dot"></span>Not logged in to LinkedIn`;
  $("#btn-login").textContent = s.logged_in ? "Log in again" : "Log in to LinkedIn";
  $("#btn-login").hidden = guest;

  $("#btn-collect").hidden = s.running;
  $("#btn-stop").hidden = !s.running;
  $("#btn-login").disabled = s.running;
  $$("[data-act]").forEach((b) => (b.disabled = s.running));

  const st = $("#run-state");
  st.classList.remove("bad");
  if (s.running) {
    const hint = s.kind === "login" ? "Log in using the Chrome window that opened."
      : s.headless ? "Chrome is running hidden; follow along in the log below."
      : "Leave the Chrome window alone until it finishes.";
    st.innerHTML = `<span class="live" aria-hidden="true"></span>${esc(s.label[0].toUpperCase() + s.label.slice(1))} since ${esc(when(s.started))}. ${esc(hint)}`;
  } else if (s.exit_code != null && s.kind) {
    const done = { collect: "Collection finished.", login: "Login finished.", resolve: "Company pages updated." }[s.kind];
    const msgs = {
      0: done,
      1: "Stopped with an error. Read the activity log below.",
      2: "Stopped: LinkedIn showed a security check. Open LinkedIn in your own browser, complete it, and try again later.",
      3: "Not logged in. Use Log in to LinkedIn first.",
      4: "Stopped at LinkedIn’s sign-in wall for guests. Everything found is saved, and the companies it didn’t finish go first next run.",
    };
    st.textContent = msgs[s.exit_code] ?? `Stopped by you.`;
    st.classList.toggle("bad", ![0, 4].includes(s.exit_code));
  } else {
    st.textContent = guest || s.logged_in ? "" : "Start by logging in to LinkedIn. The session is saved, so you only do this once.";
  }

  renderCompanies(s.companies, guest);
  if (was && !s.running) {
    pollLog();
    if (current === "postings") loadPostings();
    if (current === "settings") loadSettings();
  }
}

function renderCompanies(rows, guest = false) {
  const body = $("#company-rows");
  body.innerHTML = rows.map((c, i) => {
    const page = c.linkedin_slug
      ? `<a href="https://www.linkedin.com/company/${encodeURIComponent(c.linkedin_slug)}/jobs/" target="_blank" rel="noopener">${esc(c.linkedin_name || c.linkedin_slug)}</a>`
      : `<span class="muted">${guest ? "Searched by name" : "Not looked up yet"}</span>`;
    const last = c.last_run ? `${esc(when(c.last_run))}<span class="sub">${fmt(c.last_run_seen)} seen, ${fmt(c.last_run_new)} new</span>` : `<span class="muted">Never</span>`;
    const note = c.note ? `<span class="sub warn">${esc(c.note)}</span>` : "";
    return `<tr>
      <td><span class="role">${esc(c.name)}</span>${note}</td>
      <td>${page}</td>
      <td class="num">${c.total ? `<button class="linkish strong" data-filter="${i}">${fmt(c.total)}</button>` : "0"}</td>
      <td class="num">${c.new_today ? `<span class="stamp new">${fmt(c.new_today)} new</span>` : `<span class="muted">0</span>`}</td>
      <td class="when">${last}</td>
      <td class="acts"><button class="btn ghost small" data-act="collect" data-i="${i}">Collect</button>
        ${guest ? "" : `<button class="linkish" data-act="resolve" data-i="${i}">Find page again</button>`}</td>
    </tr>`;
  }).join("");
  $$("[data-act]", body).forEach((b) => {
    b.disabled = !!S?.running;
    b.addEventListener("click", () => {
      const c = rows[b.dataset.i].name;
      if (b.dataset.act === "collect") startCollect(c);
      else startTask("/api/resolve", { company: c }, `Finding ${c} on LinkedIn`);
    });
  });
  $$("[data-filter]", body).forEach((b) => b.addEventListener("click", () => {
    $("#f-company").value = rows[b.dataset.filter].name;
    show("postings");
  }));
}

async function startTask(path, body, msg) {
  try {
    await api(path, { json: body });
    $("#tape").textContent = "";
    logState = { offset: 0, name: "" };
    toast(msg);
    refreshStatus();
  } catch (e) { toast(e.message, true); }
}
function startCollect(company) {
  startTask("/api/collect", { company, all_time: $("#opt-all").checked, details: $("#opt-details").checked },
    company ? `Collecting ${company}` : "Collecting all companies");
}
$("#btn-collect").addEventListener("click", () => startCollect(null));
$("#btn-stop").addEventListener("click", async () => { await api("/api/stop", { method: "POST" }); toast("Stopped"); refreshStatus(); });
$("#btn-login").addEventListener("click", () => startTask("/api/login", {}, "A Chrome window opened. Log in there."));

/* ------------------------------------------------------------ log */
let logState = { offset: 0, name: "" };
function lineClass(l) {
  if (/ERROR|Traceback|Exception/.test(l)) return "err";
  if (/WARNING|skipped/.test(l)) return "warn";
  if (/done: |Logged in|Finished:/.test(l)) return "ok";
  if (/^\S+ INFO {4}\S/.test(l) && !/page \d+:/.test(l)) return "head";
  if (/page \d+:|details: /.test(l)) return "dim";
  return "";
}
let logBusy = false;
async function pollLog() {
  if (logBusy) return;
  logBusy = true;
  let r;
  try { r = await api(`/api/log?offset=${logState.offset}&name=${encodeURIComponent(logState.name)}`); } catch { return; } finally { logBusy = false; }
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

/* ------------------------------------------------------------ postings */
function filters() {
  return new URLSearchParams({
    q: $("#f-q").value, company: $("#f-company").value, seen: $("#f-seen").value, workplace: $("#f-workplace").value,
  });
}
let pTimer;
async function loadPostings() {
  const sel = $("#f-company");
  const keep = sel.value;
  sel.innerHTML = `<option value="">All companies</option>` + (S?.companies || []).map((c) => `<option>${esc(c.name)}</option>`).join("");
  sel.value = keep;

  const p = filters();
  $("#btn-export").href = "/api/export.csv?" + p;
  const data = await api("/api/postings?" + p).catch((e) => (toast(e.message, true), { total: 0, rows: [] }));
  const rows = data.rows;
  $("#postings-empty").hidden = rows.length > 0;
  $("#view-postings .table-wrap").hidden = rows.length === 0;
  $("#result-count").textContent = rows.length
    ? (data.total > rows.length ? `Showing the newest ${fmt(rows.length)} of ${fmt(data.total)}. Download CSV for all of them.` : `${fmt(data.total)} posting${data.total === 1 ? "" : "s"}`)
    : "";
  const today = todayISO();
  $("#posting-rows").innerHTML = rows.map((j) => {
    const isNew = (j.first_seen || "").startsWith(today);
    const apply = j.easy_apply === 1 ? `<span class="chip">Easy Apply</span>` : j.easy_apply === 0 ? `<span class="chip plain">Company site</span>` : "";
    return `<tr class="prow" data-id="${esc(j.job_id)}" tabindex="0" aria-expanded="false">
      <td><span class="role">${esc(j.title || "Untitled")}</span>${isNew ? ` <span class="stamp new">New</span>` : ""}
          <span class="sub">${esc(j.company || j.company_key)}</span></td>
      <td>${esc(j.location)}${j.workplace ? `<span class="sub">${esc(j.workplace)}</span>` : ""}</td>
      <td class="when">${esc(day(j.posted_date || j.first_seen))}</td>
      <td>${apply}</td>
      <td><a class="open" href="${esc(j.url)}" target="_blank" rel="noopener">Open</a></td>
    </tr>`;
  }).join("");
  $$(".prow").forEach((tr) => {
    const toggle = (e) => { if (!e.target.closest("a")) expand(tr); };
    tr.addEventListener("click", toggle);
    tr.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(e); } });
  });
}
async function expand(tr) {
  const next = tr.nextElementSibling;
  if (next?.classList.contains("detail")) {
    next.remove();
    tr.setAttribute("aria-expanded", "false");
    return;
  }
  const j = await api(`/api/postings/${encodeURIComponent(tr.dataset.id)}`).catch(() => null);
  if (!j) return;
  const meta = [j.posted_text, j.applicants, j.job_insights].filter(Boolean).map(esc).join("<br>");
  const d = document.createElement("tr");
  d.className = "detail";
  d.innerHTML = `<td colspan="5"><div class="desc">
    ${meta ? `<p class="meta">${meta}</p>` : ""}
    ${j.description ? `<div class="text">${esc(j.description)}</div>`
      : `<p class="muted">No description collected yet. Tick “Also read each new posting’s description” on the Collect page, or open it on LinkedIn.</p>`}
    <p class="meta">First seen ${esc(when(j.first_seen))}, last seen ${esc(when(j.last_seen))}. LinkedIn job ID ${esc(j.job_id)}.</p>
  </div></td>`;
  tr.after(d);
  tr.setAttribute("aria-expanded", "true");
}
loaders.postings = loadPostings;
$("#f-q").addEventListener("input", () => { clearTimeout(pTimer); pTimer = setTimeout(loadPostings, 250); });
["#f-company", "#f-seen", "#f-workplace"].forEach((s) => $(s).addEventListener("change", loadPostings));

/* ------------------------------------------------------------ settings */
function companyRow(c = {}) {
  const tr = document.createElement("tr");
  tr.dataset.lname = c.linkedin_name || "";
  tr.innerHTML = `
    <td><input type="text" data-k="name" aria-label="Company" value="${esc(c.name)}" placeholder="Company name"></td>
    <td><div class="prefixed"><span>linkedin.com/company/</span><input type="text" data-k="slug" aria-label="LinkedIn page" value="${esc(c.linkedin_slug ?? "")}" placeholder="found automatically"></div></td>
    <td><input type="text" data-k="ids" aria-label="Company ID" value="${esc((c.linkedin_ids || []).join(", "))}" placeholder="found automatically"></td>
    <td><button type="button" class="icon-btn">Remove</button></td>`;
  $("button", tr).addEventListener("click", () => tr.remove());
  return tr;
}
async function loadSettings() {
  const c = await api("/api/config").catch((e) => (toast(e.message, true), null));
  if (!c) return;
  const f = $("#settings-form");
  const s = c.search || {}, d = c.details || {};
  const body = $("#settings-companies");
  body.innerHTML = "";
  (c.companies || []).forEach((co) => body.appendChild(companyRow(typeof co === "string" ? { name: co } : co)));
  f.keywords.value = (s.keywords || []).join("\n");
  f.locations.value = (s.locations || []).join("\n");
  const hrs = s.posted_within_hours == null ? "" : String(s.posted_within_hours);
  if (![...f.posted_within_hours.options].some((o) => o.value === hrs)) f.posted_within_hours.add(new Option(`Last ${hrs} hours`, hrs));
  f.posted_within_hours.value = hrs;
  f.max_pages_per_search.value = s.max_pages_per_search ?? 10;
  f.details_fetch.checked = !!d.fetch;
  f.details_max.value = d.max_per_run ?? 100;
  f.headless.checked = !!(c.browser || {}).headless;
  const mode = c.collect_as === "guest" ? "guest" : "login";
  $(`input[name=collect_as][value=${mode}]`, f).checked = true;
  $("#opt-details").checked = !!d.fetch;
}
loaders.settings = loadSettings;
$("#add-company").addEventListener("click", () => { const tr = companyRow(); $("#settings-companies").appendChild(tr); $("input", tr).focus(); });
$("#settings-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target;
  const companies = $$("#settings-companies tr").map((tr) => {
    const slug = $("[data-k=slug]", tr).value.trim().replace(/^.*linkedin\.com\/company\//i, "").replace(/\/.*$/, "");
    const ids = $("[data-k=ids]", tr).value.split(/[,\s]+/).filter((x) => /^\d+$/.test(x)).map(Number);
    return { name: $("[data-k=name]", tr).value.trim(), linkedin_slug: slug, linkedin_ids: ids, linkedin_name: tr.dataset.lname };
  }).filter((c) => c.name);
  if (!companies.length) return toast("Add at least one company.", true);
  const payload = {
    companies,
    search: {
      keywords: lines(f.keywords.value),
      locations: lines(f.locations.value),
      posted_within_hours: f.posted_within_hours.value === "" ? null : Number(f.posted_within_hours.value),
      max_pages_per_search: Math.min(40, Number(f.max_pages_per_search.value) || 10),
    },
    details: { fetch: f.details_fetch.checked, max_per_run: Number(f.details_max.value) || 100 },
    browser: { headless: f.headless.checked },
    collect_as: $("input[name=collect_as]:checked", f)?.value || "login",
  };
  try {
    await api("/api/config", { method: "PUT", json: payload });
    toast("Settings saved");
    refreshStatus();
  } catch (err) { toast(err.message, true); }
});

/* ------------------------------------------------------------ boot */
(async function boot() {
  await refreshStatus();
  loadSettings();
  pollLog();
  const start = location.hash.slice(1);
  show(loaders[start] ? start : "collect");
  setInterval(refreshStatus, 3000);
  setInterval(() => { if (S?.running || current === "collect") pollLog(); }, 1500);
})();
