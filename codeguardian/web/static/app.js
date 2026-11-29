/* CodeGuardian web app: home -> run (live) -> review. Talks to /api (see server.py). */
"use strict";

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const ICONS = {
  setup: '<path d="M3 7l9-4 9 4-9 4z"/><path d="M3 7v10l9 4 9-4V7"/><path d="M12 11v10"/>',
  run_tests: '<path d="M9 3h6M10 3v6L4.5 18.5A2 2 0 0 0 6.2 21h11.6a2 2 0 0 0 1.7-2.5L14 9V3"/><path d="M7 15h10"/>',
  write_issue_test: '<path d="M4 20h4L19 9l-4-4L4 16z"/><path d="M13 7l4 4"/>',
  localize: '<circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3"/>',
  hypothesize: '<path d="M9 18h6M10 21h4"/><path d="M12 3a6 6 0 0 0-3.5 10.9c.5.4.8 1 .8 1.6V16h5.4v-.5c0-.6.3-1.2.8-1.6A6 6 0 0 0 12 3z"/>',
  investigate: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
  generate_candidates: '<path d="M14.7 6.3a4 4 0 0 0-5.4 5.4L3 18l3 3 6.3-6.3a4 4 0 0 0 5.4-5.4l-2.5 2.5-2.4-.6-.6-2.4z"/>',
  select_candidate: '<path d="M7 4v13M7 17l-3-3M7 17l3-3M17 20V7M17 7l-3 3M17 7l3 3"/>',
  validate_patch: '<path d="M12 3 5 6v6c0 4.5 3 7.6 7 9 4-1.4 7-4.5 7-9V6z"/>',
  apply_and_test: '<path d="M9 6h11M9 12h11M9 18h11"/><path d="m3 6 1.5 1.5L7 5M3 12l1.5 1.5L7 11M3 18l1.5 1.5L7 17"/>',
  reflect: '<path d="M3 12a9 9 0 1 0 3-6.7"/><path d="M3 4v5h5"/>',
  impact: '<path d="M5 3v12M19 9v12"/><circle cx="5" cy="18" r="2.5"/><circle cx="19" cy="6" r="2.5"/><path d="M5 15c0-4 14-2 14-6"/>',
  repro_test: '<rect x="4" y="4" width="16" height="16" rx="3"/><path d="M12 8v8M8 12h8"/>',
  test_strength: '<rect x="8" y="7" width="8" height="12" rx="4"/><path d="M12 7V4M8 11H4M8 15H4M16 11h4M16 15h4M9 5l1.5 2M15 5l-1.5 2"/>',
  report: '<path d="M7 3h7l5 5v13H7z"/><path d="M14 3v5h5M10 13h6M10 17h6"/>',
  human_review: '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
  open_pr: '<circle cx="12" cy="12" r="3.5"/><path d="M3 12h5.5M15.5 12H21"/>',
};
const TITLES = {
  setup: "Made a safe working copy", run_tests: "Ran the tests", write_issue_test: "Turned the bug report into a test",
  localize: "Located the suspicious code", hypothesize: "Listed possible causes", investigate: "Checked the causes with probes",
  generate_candidates: "Wrote candidate fixes", select_candidate: "Tested the candidates", validate_patch: "Checked the guardrails",
  apply_and_test: "Ran the full test suite", reflect: "Learned from a failed attempt", impact: "Measured what the fix changes",
  repro_test: "Wrote a regression test", test_strength: "Checked how strong the tests are", report: "Wrote the report",
  human_review: "Your decision", open_pr: "Committed the fix",
};
const WORKING = {
  find: "Finding the failing tests", diagnose: "Working out the cause", fix: "Writing and testing fixes",
  prove: "Proving the fix", review: "Waiting for your decision",
};
const BAD = /^(Rejected|Checks failed|Attempt \d+ failed|Patch could not|No candidate|LLM error|Issue not reproduced|Regression test not kept|Collection error|Probes skipped|No hypotheses)/i;
const GOOD = /^(All checks pass|Committed|PR opened|Reviewer decision: approve|Added regression test|Added )/i;
const CHECK = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m5 12 5 5 9-10"/></svg>';
const CROSS = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg>';
const BANG = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 7v6M12 17h.01"/></svg>';
const INFO = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 11v6M12 7h.01"/></svg>';

let CONFIG = null;
let run = null; // { id, next, timer, source, finished }

/* ---------------- settings (remembered in this browser) ---------------- */
const store = {
  get() { try { return JSON.parse(localStorage.getItem("cg-settings") || "{}"); } catch { return {}; } },
  set(v) { try { localStorage.setItem("cg-settings", JSON.stringify(v)); } catch { /* private mode */ } },
};

function readSettings() {
  const fast = $("optFast").checked;
  return {
    max_attempts: Number($("optAttempts").value) || undefined,
    candidates: fast ? 1 : Number($("optCandidates").value) || undefined,
    probes: fast ? false : $("optProbes").checked,
    bisect: $("optBisect").checked,
    repro_tests: fast ? false : $("optRepro").checked,
    mutation: fast ? false : $("optMutation").checked,
    install_deps: $("optInstall").checked,
  };
}

function applyFast() {
  const fast = $("optFast").checked;
  ["optProbes", "optRepro", "optMutation", "optCandidates"].forEach((id) => { $(id).disabled = fast; });
}

function saveSettings() {
  store.set({
    demo: $("optDemo").checked, fast: $("optFast").checked, attempts: $("optAttempts").value,
    candidates: $("optCandidates").value, probes: $("optProbes").checked, bisect: $("optBisect").checked,
    repro: $("optRepro").checked, mutation: $("optMutation").checked, install: $("optInstall").checked,
  });
  applyFast();
}

/* ---------------- config: model status, examples ---------------- */
async function loadConfig() {
  const res = await fetch("/api/config");
  CONFIG = await res.json();
  const d = CONFIG.defaults;
  const s = store.get();
  const ready = CONFIG.providers.filter((p) => p.ready);
  $("optDemo").checked = s.demo ?? !CONFIG.has_model;
  $("optFast").checked = s.fast ?? (ready.length > 0 && ready.every((p) => p.local));
  $("optAttempts").value = s.attempts ?? d.max_attempts;
  $("optCandidates").value = s.candidates ?? d.candidates;
  $("optProbes").checked = s.probes ?? d.probes;
  $("optBisect").checked = s.bisect ?? d.bisect;
  $("optRepro").checked = s.repro ?? d.repro_tests;
  $("optMutation").checked = s.mutation ?? d.mutation;
  $("optInstall").checked = s.install ?? true;
  applyFast();

  const pill = $("modelPill");
  if (ready.length) {
    pill.classList.add("ready");
    $("modelText").textContent = `${ready[0].name}: ${ready[0].model}`;
  } else {
    pill.classList.add("missing");
    $("modelText").textContent = "No model set up";
  }
  $("providers").innerHTML = CONFIG.providers.map((p) => `
    <li class="${p.ready ? "ready" : ""}">
      <span>${esc(p.name)}${p.local ? " (on this computer)" : ""}</span>
      ${p.ready ? `<code>${esc(p.model)}</code>` : ""}
      <span class="state">${p.ready ? "Ready" : "Not set up"}</span>
    </li>`).join("");

  if (!$("source").value) $("source").value = CONFIG.examples[0].path;
  renderExamples();
}

function renderExamples() {
  const hasModel = CONFIG.has_model;
  $("exSub").textContent = hasModel
    ? "Each one shows a different part of the agent."
    : "No model is set up yet, so two examples run offline. The other two need a model (see Settings).";
  $("examples").innerHTML = CONFIG.examples.map((ex, i) => {
    const offline = !hasModel && ex.demo;
    const disabled = !hasModel && !ex.demo && ex.id !== "missing";
    return `<li><article class="example">
      ${offline ? '<span class="tag">Runs offline</span>' : disabled ? '<span class="tag off">Needs a model</span>' : ""}
      <h3>${esc(ex.title)}</h3>
      <p>${esc(ex.desc)}</p>
      <p class="expect"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m5 12 5 5 9-10"/></svg><span>${esc(ex.expect)}</span></p>
      <button class="btn${i === 0 ? " btn-primary" : ""}" type="button" data-ex="${i}" ${disabled ? "disabled" : ""}>
        ${offline ? "Run the offline demo" : "Run this example"}</button>
    </article></li>`;
  }).join("");
  document.querySelectorAll("[data-ex]").forEach((b) => b.addEventListener("click", () => {
    const ex = CONFIG.examples[Number(b.dataset.ex)];
    $("source").value = ex.path;
    $("issue").value = ex.issue || "";
    if (ex.issue) $("issueBox").open = true;
    startRun({ demo: (!CONFIG.has_model || $("optDemo").checked) && !!ex.demo });
  }));
}

/* ---------------- start a run ---------------- */
function showFormError(msg, offerDemo) {
  const el = $("formError");
  el.innerHTML = esc(msg) + (offerDemo ? ' <button type="button" id="demoInstead">Run the offline demo instead</button>' : "");
  el.hidden = false;
  if (offerDemo) $("demoInstead").addEventListener("click", () => {
    $("source").value = CONFIG.examples[0].path; $("issue").value = ""; startRun({ demo: true });
  });
}

async function startRun({ demo } = {}) {
  $("formError").hidden = true;
  const source = $("source").value.trim();
  const isShop = CONFIG && source === CONFIG.examples[0].path;
  const useDemo = demo ?? ($("optDemo").checked && isShop);
  const btn = $("startBtn");
  btn.disabled = true;
  try {
    const res = await fetch("/api/runs", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ source, issue: $("issue").value, demo: useDemo, settings: readSettings() }),
    });
    const data = await res.json();
    if (!res.ok) { showFormError(data.detail || "Could not start the run.", /No model/.test(data.detail || "")); return; }
    openRun(data.id, source);
  } catch {
    showFormError("Can't reach the CodeGuardian server. Is it still running in Terminal?");
  } finally {
    btn.disabled = false;
  }
}

/* ---------------- run view ---------------- */
function openRun(id, source) {
  if (run && run.timer) clearTimeout(run.timer);
  run = { id, next: 0, timer: null, source: source || "", finished: false };
  location.hash = `run=${id}`;
  $("home").hidden = true;
  $("run").hidden = false;
  $("feed").innerHTML = "";
  $("note").value = "";
  delete $("diffBox").dataset.autoOpened;
  delete $("diffBox").dataset.diff;
  delete $("proof").dataset.key;
  const parts = (source || "").split(/[\\/]/).filter(Boolean);
  $("runName").textContent = parts.length ? parts[parts.length - 1] : "Project";
  $("runPath").textContent = source || "";
  window.scrollTo({ top: 0 });
  poll();
}

function goHome() {
  if (run && run.timer) clearTimeout(run.timer);
  run = null;
  history.replaceState(null, "", location.pathname);
  $("run").hidden = true;
  $("home").hidden = false;
  $("source").focus();
}

async function poll() {
  if (!run) return;
  const current = run;
  try {
    const res = await fetch(`/api/runs/${current.id}?since=${current.next}`);
    if (res.status === 404) { goHome(); showFormError("That run is gone (the server was restarted). Start a new one."); return; }
    const data = await res.json();
    if (run !== current) return;
    current.next = data.next;
    data.events.forEach(addEvent);
    renderSummary(data.summary);
    const s = data.summary;
    current.finished = !s.busy && !s.waiting && ["approved", "rejected", "gave_up", "nothing_to_fix", "error"].includes(s.status);
    if (!current.finished) current.timer = setTimeout(poll, s.waiting ? 1500 : 700);
  } catch {
    current.timer = setTimeout(poll, 2000);
  }
}

function renderRail(stages) {
  $("rail").innerHTML = stages.map((s, i) => {
    const label = { done: "done", active: "in progress", failed: "stopped", todo: "not started" }[s.state];
    const inner = s.state === "done" ? CHECK : s.state === "failed" ? CROSS : "";
    return `<li class="${s.state}" ${s.state === "active" ? 'aria-current="step"' : ""}>
      <span class="node">${inner}</span><span>${esc(s.label)}<span class="sr-only">, step ${i + 1}, ${label}</span></span></li>`;
  }).join("");
}

/* ---------------- activity feed ---------------- */
function addEvent(ev) {
  const title = TITLES[ev.node] || ev.node;
  const tone = BAD.test(ev.msg) ? "bad" : GOOD.test(ev.msg) ? "good" : "";
  const body = eventBody(ev);
  const icon = `<span class="ev-icon"><svg viewBox="0 0 24 24" aria-hidden="true">${ICONS[ev.node] || '<circle cx="12" cy="12" r="4"/>'}</svg></span>`;
  const head = `<span class="ev-text"><span class="ev-title">${esc(title)}</span><p class="ev-msg">${esc(ev.msg)}</p></span>
                <span class="ev-time">${esc(ev.t)}</span>`;
  const li = document.createElement("li");
  li.className = `ev new ${tone}`;
  const openByDefault = ev.node === "investigate" || ev.node === "select_candidate";
  li.innerHTML = icon + (body
    ? `<details${openByDefault ? " open" : ""}><summary>${head}</summary><div class="ev-body">${body}</div></details>`
    : `<div class="ev-flat">${head}</div>`);
  $("feed").appendChild(li);
}

function table(headers, rows, numeric = []) {
  return `<div class="scroll-x"><table class="mini"><thead><tr>${headers.map((h, i) =>
    `<th class="${numeric.includes(i) ? "num" : ""}">${esc(h)}</th>`).join("")}</tr></thead><tbody>${rows.map((r) =>
    `<tr>${r.map((c, i) => `<td class="${numeric.includes(i) ? "num" : ""}">${c}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
}

function eventBody(ev) {
  const parts = [];
  if (ev.suspicious && ev.suspicious.length) {
    parts.push("<h4>Most suspicious lines (Ochiai score: how strongly a line is linked to the failures)</h4>" +
      table(["Where", "Score", "Code"], ev.suspicious.map((s) => [`<code>${esc(s.file)}:${s.line}</code>`, esc(s.score), `<code>${esc(s.code)}</code>`]), [1]));
  }
  if (ev.origin) {
    const o = ev.origin;
    parts.push(`<h4>Commit that introduced the bug</h4><p><code>${esc(o.short)}</code> “${esc(o.subject)}” by ${esc(o.author)}, ${esc(o.date)}</p>${diffHtml(o.diff || "")}`);
  }
  if (ev.hypotheses && ev.hypotheses.length) {
    parts.push("<h4>Possible causes</h4>" + ev.hypotheses.map((h, i) => {
      const v = h.verdict;
      const badge = v === "confirmed" ? '<span class="badge pass">Confirmed</span>' : v === "rejected" ? '<span class="badge fail">Ruled out</span>'
        : v ? '<span class="badge warn">Unclear</span>' : "";
      return `<div class="hyp"><div class="hyp-head">${badge}<strong>${i + 1}. ${esc(h.cause)}</strong>
        <span class="hyp-loc">${esc(h.location || "")}</span></div>
        <p class="ev-msg">${esc(h.why || h.evidence || "")}</p>
        ${h.probe_output ? `<pre class="out">${esc(h.probe_output)}</pre>` : ""}</div>`;
    }).join(""));
  }
  if (ev.probes && ev.probes.length) {
    parts.push(`<details><summary class="link-btn">Show the probe scripts</summary>${ev.probes.map((p) => `<pre class="out">${esc(p.code)}</pre>`).join("")}</details>`);
  }
  if (ev.candidates && ev.candidates.length) {
    parts.push("<h4>Each candidate was tested in its own copy of the project</h4>" + table(
      ["Candidate", "Guardrails", "Failing tests fixed", "Tests broken", "Lines"],
      ev.candidates.map((c) => [String(c.candidate), c.guardrails ? '<span class="badge pass">Passed</span>' : '<span class="badge fail">Failed</span>',
        esc(c.targets_fixed), String(c.regressions), String(c.lines)]), [3, 4]));
    ev.candidates.filter((c) => c.note).forEach((c) => parts.push(`<p class="ev-msg">Candidate ${c.candidate} rejected: ${esc(c.note)}</p>`));
  }
  if (ev.diff && ev.node === "select_candidate") parts.push("<h4>The chosen change</h4>" + diffHtml(ev.diff));
  if (ev.reflection) parts.push(`<h4>What it learned</h4><p>${esc(ev.reflection)}</p>`);
  if (ev.flaky) parts.push(`<h4>Flaky tests (left alone)</h4><p>${Object.entries(ev.flaky).map(([k, v]) => `<code>${esc(k)}</code> passed ${Math.round(v * 100)}% of runs`).join("<br>")}</p>`);
  if (ev.impact && ev.impact.length) {
    const ok = ev.impact.filter((r) => r.status === "ok");
    if (ok.length) parts.push("<h4>Old code vs fixed code on generated inputs</h4>" + table(
      ["Function", "Inputs compared", "Outputs changed", "Crashes fixed", "New crashes"],
      ok.map((r) => [`<code>${esc(r.function)}</code>`, String(r.meaningful_inputs), String(r.outputs_changed), String(r.crashes_fixed), String(r.new_crashes)]),
      [1, 2, 3, 4]));
    const ex = ok.flatMap((r) => (r.examples || []).slice(0, 2).map((e) => `<code>${esc(r.function)}(${esc(e.input)})</code>: ${esc(e.before)} → ${esc(e.after)}`));
    if (ex.length) parts.push(`<p class="ev-msg">${ex.join("<br>")}</p>`);
  }
  if (ev.mutation && ev.mutation.results) {
    parts.push("<h4>Small bugs planted in the fixed lines</h4>" + table(["Where", "Planted bug", "Caught"],
      ev.mutation.results.map((r) => [`<code>${esc(r.file)}:${r.line}</code>`, esc(r.mutation).replace(/`([^`]+)`/g, "<code>$1</code>"),
        r.killed ? '<span class="badge pass">Yes</span>' : '<span class="badge warn">No</span>'])));
  }
  if (ev.code) parts.push(`<pre class="out">${esc(ev.code)}</pre>`);
  return parts.join("");
}

function diffHtml(diff) {
  return `<pre class="diff">${diff.split("\n").map((l) => {
    let c = "ctx";
    if (l.startsWith("+++") || l.startsWith("---") || l.startsWith("diff --git") || l.startsWith("index ")) c = "file";
    else if (l.startsWith("@@")) c = "hunk";
    else if (l.startsWith("+")) c = "add";
    else if (l.startsWith("-")) c = "del";
    if (c === "file" && !l.startsWith("diff --git")) return "";
    const text = c === "file" ? l.replace(/^diff --git a\/(\S+) b\/\S+$/, "$1") : l;
    return `<span class="${c}">${esc(text) || " "}</span>`;
  }).join("")}</pre>`;
}

/* ---------------- verdict panel ---------------- */
function renderSummary(s) {
  if (!$("runPath").textContent && s.source) {
    $("runPath").textContent = s.source;
    $("runName").textContent = s.source.split(/[\\/]/).filter(Boolean).pop() || "Project";
  }
  renderRail(s.stages);
  const card = document.querySelector(".verdict-card");
  const active = s.stages.find((x) => x.state === "active");
  let kicker = "Verdict", title = "", sub = "", tone = "";
  const spinner = '<span class="spinner" aria-hidden="true"></span>';
  if (s.status === "error") { tone = "fail"; title = "The run hit an error"; sub = s.error; }
  else if (s.waiting) { tone = "brand"; title = "Fix ready for your review"; sub = "Check the proof below, then decide."; }
  else if (s.busy || ["running", "starting"].includes(s.status)) {
    kicker = `${spinner} Working`; title = active ? WORKING[active.key] : "Starting";
    const last = $("feed").lastElementChild;
    sub = last ? last.querySelector(".ev-msg").textContent : "Setting up a safe copy of the project.";
  } else if (s.status === "approved") { tone = "pass"; title = "Fix approved and committed"; sub = "It's on its own branch. Download the patch or the report below."; }
  else if (s.status === "rejected") { title = "Fix rejected"; sub = "Nothing was committed."; }
  else if (s.status === "gave_up") { tone = "fail"; title = "Couldn't fix this one"; sub = "The agent stopped instead of handing you a weak fix."; }
  else if (s.status === "nothing_to_fix") { tone = "pass"; title = "Nothing to fix"; sub = s.stop_reason; }
  card.dataset.tone = tone;
  $("verdictKicker").innerHTML = kicker;
  $("verdictTitle").textContent = title;
  $("verdictSub").textContent = sub;

  if (s.failing_before !== null && s.failing_before !== undefined) {
    $("score").hidden = false;
    $("scoreBefore").textContent = s.failing_before;
    $("scoreAfter").textContent = s.failing_after ?? "–";
    $("scoreAfter").classList.toggle("zero", s.failing_after === 0);
  } else { $("score").hidden = true; }

  const meta = [];
  if (s.attempts) meta.push(`${s.attempts} attempt${s.attempts > 1 ? "s" : ""}`);
  if (s.usage && s.usage.calls) meta.push(`${s.usage.calls} model call${s.usage.calls > 1 ? "s" : ""}`);
  if (s.confidence) meta.push(`confidence ${s.confidence}`);
  if (s.demo) meta.push("offline demo model");
  $("meta").textContent = meta.length ? meta.join(", ").replace(/^./, (c) => c.toUpperCase()) : "";

  $("proofWrap").hidden = !s.proof.length;
  const proofKey = JSON.stringify(s.proof);
  if ($("proof").dataset.key !== proofKey) {          // re-render only on change, so the entrance plays once
    $("proof").dataset.key = proofKey;
    $("proof").innerHTML = s.proof.map((p) => {
      const ic = { pass: CHECK, fail: CROSS, warn: BANG, info: INFO }[p.status];
      return `<li class="${p.status}"><span class="p-icon">${ic}</span><div><strong>${esc(p.title)}</strong><span>${esc(p.detail)}</span></div></li>`;
    }).join("");
  }

  $("causeWrap").hidden = !s.explanation;
  $("cause").textContent = s.explanation;
  $("diffWrap").hidden = !s.diff;
  if (s.diff) {
    const box = $("diffBox");
    const html = diffHtml(s.diff);
    if (box.dataset.diff !== s.diff) {
      box.querySelector(".diff").outerHTML = html;
      box.dataset.diff = s.diff;
    }
    if (s.waiting && !box.dataset.autoOpened) { box.open = true; box.dataset.autoOpened = "1"; }
    $("diffFiles").textContent = s.files.join(", ");
  }

  $("review").hidden = !s.waiting;

  const done = $("done");
  done.hidden = true;
  done.className = "outcome";
  if (s.status === "approved" && s.pr) {
    done.hidden = false;
    done.innerHTML = s.pr.url ? `Pull request opened: <a href="${esc(s.pr.url)}">${esc(s.pr.url)}</a>`
      : `Committed <code>${esc((s.pr.commit || "").slice(0, 8))}</code> on branch <code>${esc(s.pr.branch)}</code>.` +
        (s.pr.error ? `<br><small>${esc(s.pr.error)}</small>` : "");
  } else if (["gave_up", "nothing_to_fix", "rejected"].includes(s.status) && s.stop_reason && s.status !== "nothing_to_fix") {
    done.hidden = false;
    done.className = "outcome neutral";
    done.innerHTML = esc(s.stop_reason) + (s.stop_detail
      ? `<details><summary>Technical details</summary><pre>${esc(s.stop_detail)}</pre></details>` : "");
  }

  $("downloads").hidden = !s.has_report;
  $("reportLink").href = `/api/runs/${run.id}/report`;
  $("patchLink").hidden = !(s.pr && s.pr.patch);
  $("patchLink").href = `/api/runs/${run.id}/patch`;
}

/* ---------------- review ---------------- */
async function decide(decision) {
  const note = $("note").value.trim();
  ["approveBtn", "rejectBtn", "retryBtn"].forEach((id) => { $(id).disabled = true; });
  try {
    const res = await fetch(`/api/runs/${run.id}/review`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ decision, note }),
    });
    if (res.ok) { $("review").hidden = true; run.finished = false; clearTimeout(run.timer); poll(); }
  } finally {
    $("approveBtn").disabled = false; $("rejectBtn").disabled = false; $("retryBtn").disabled = !$("note").value.trim();
  }
}

/* ---------------- wire up ---------------- */
$("runForm").addEventListener("submit", (e) => { e.preventDefault(); startRun(); });
$("newRunBtn").addEventListener("click", goHome);
$("settingsBtn").addEventListener("click", () => $("settings").showModal());
$("modelPill").addEventListener("click", () => $("settings").showModal());
$("settings").addEventListener("click", (e) => { if (e.target === $("settings")) $("settings").close(); });
$("settings").addEventListener("change", saveSettings);
$("approveBtn").addEventListener("click", () => decide("approve"));
$("rejectBtn").addEventListener("click", () => decide("reject"));
$("retryBtn").addEventListener("click", () => decide("retry"));
$("note").addEventListener("input", () => { $("retryBtn").disabled = !$("note").value.trim(); });
document.querySelector(".brand").addEventListener("click", (e) => { e.preventDefault(); goHome(); });

loadConfig().then(() => {
  const m = location.hash.match(/run=([a-f0-9]+)/);
  if (m) openRun(m[1], "");
}).catch(() => showFormError("Can't reach the CodeGuardian server. Is it still running in Terminal?"));
