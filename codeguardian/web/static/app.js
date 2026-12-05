/* CodeGuardian web app: home (bench demo + samples) -> run (live test bench, log, inspection tag). */
"use strict";

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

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
  test_strength: '<rect x="8" y="7" width="8" height="12" rx="4"/><path d="M12 7V4M8 11H4M8 15H4M16 11h4M16 15h4"/>',
  report: '<path d="M7 3h7l5 5v13H7z"/><path d="M14 3v5h5M10 13h6M10 17h6"/>',
  human_review: '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
  open_pr: '<circle cx="12" cy="12" r="3.5"/><path d="M3 12h5.5M15.5 12H21"/>',
  checkpoint: '<path d="M5 21V4M5 4h11l-2 4 2 4H5"/>',
};
const TITLES = {
  setup: "Made a safe working copy", run_tests: "Ran the tests", write_issue_test: "Turned the bug report into a test",
  localize: "Located the suspicious code", hypothesize: "Listed possible causes", investigate: "Checked the causes with probes",
  generate_candidates: "Wrote candidate fixes", select_candidate: "Tested the candidates", validate_patch: "Checked the guardrails",
  apply_and_test: "Ran the full test suite", reflect: "Learned from a failed attempt", impact: "Measured what the fix changes",
  repro_test: "Wrote a regression test", test_strength: "Checked the tests can catch bugs", report: "Wrote the report",
  human_review: "Your decision", open_pr: "Committed the fix", checkpoint: "Kept a partial fix",
  diagnose: "Pinned down the bugs", choose_bugs: "Your choice of bugs",
};
const WORKING = { find: "Finding the failing tests", diagnose: "Working out the cause", fix: "Writing and testing fixes",
  prove: "Proving the fix", review: "Waiting for your decision" };
const BAD = /^(Rejected|Checks failed|Attempt \d+ failed|Patch could not|No candidate|LLM error|Issue not reproduced|Regression test not kept|Collection error|Probes skipped|No hypotheses)/i;
const GOOD = /^(All checks pass|Committed|PR opened|Reviewer decision: approve|Added regression test|Added |Kept the partial fix|Partial progress)/i;
const SVG = (d) => `<svg viewBox="0 0 24 24" aria-hidden="true">${d}</svg>`;
const CHECK = SVG('<path d="m5 12 5 5 9-10"/>'), CROSS = SVG('<path d="M6 6l12 12M18 6 6 18"/>');
const BANG = SVG('<path d="M12 6v8M12 18h.01"/>'), DASH = SVG('<path d="M7 12h10"/>');
const CHEVRON = SVG('<path d="m6 9 6 6 6-6"/>');

let CONFIG = null;
let run = null; // { id, next, timer, cells: Map(name -> state), seenProof: Set }

/* ================= settings (remembered in this browser) ================= */
const store = {
  get() { try { return JSON.parse(localStorage.getItem("cg-settings") || "{}"); } catch { return {}; } },
  set(v) { try { localStorage.setItem("cg-settings", JSON.stringify(v)); } catch { /* private mode */ } },
};
function readSettings() {
  const fast = $("optFast").checked;
  return {
    max_attempts: Number($("optAttempts").value) || undefined,
    candidates: fast ? 1 : Number($("optCandidates").value) || undefined,
    probes: fast ? false : $("optProbes").checked, bisect: $("optBisect").checked,
    repro_tests: fast ? false : $("optRepro").checked, mutation: fast ? false : $("optMutation").checked,
    install_deps: $("optInstall").checked,
    test_paths: $("testPaths").value.trim() || undefined,
  };
}
function applyFast() {
  ["optProbes", "optRepro", "optMutation", "optCandidates"].forEach((id) => { $(id).disabled = $("optFast").checked; });
}
function saveSettings() {
  store.set({ demo: $("optDemo").checked, fast: $("optFast").checked, attempts: $("optAttempts").value,
    candidates: $("optCandidates").value, probes: $("optProbes").checked, bisect: $("optBisect").checked,
    repro: $("optRepro").checked, mutation: $("optMutation").checked, install: $("optInstall").checked });
  applyFast();
  renderSamples();
}

/* ================= home: bench demo ================= */
function playBenchDemo() {
  const grid = $("demoGrid");
  const failing = [3, 9, 14, 20, 22, 27, 31, 36, 38];
  grid.innerHTML = Array.from({ length: 40 }, (_, i) => `<span class="cell ${failing.includes(i) ? "fail" : "pass"}"></span>`).join("");
  const cells = grid.children;
  const steps = [...$("demoSteps").children];
  const count = $("demoCount");
  const finish = () => {
    failing.forEach((i) => cells[i].className = "cell pass");
    steps.forEach((s) => s.classList.add("on"));
    count.textContent = "40 passing, 0 failing";
  };
  if (reduceMotion) { finish(); return; }
  // one orchestrated sequence: walk the stages, then turn the red cells green one by one
  let t = 700;
  steps.slice(0, 3).forEach((s, i) => setTimeout(() => s.classList.add("on"), t + i * 500));
  t += 1500;
  failing.forEach((i, k) => {
    setTimeout(() => cells[i].classList.add("scan"), t + k * 260);
    setTimeout(() => {
      cells[i].className = "cell pass flip";
      count.textContent = `${31 + k + 1} passing, ${failing.length - k - 1} failing`;
    }, t + k * 260 + 220);
  });
  t += failing.length * 260 + 300;
  steps.slice(3).forEach((s, i) => setTimeout(() => s.classList.add("on"), t + i * 450));
}

/* ================= config: model status, samples ================= */
async function loadConfig() {
  const cfgRes = await fetch("/api/config");
  if (cfgRes.status === 401) { location.href = "/login"; return; }
  CONFIG = await cfgRes.json();
  if (CONFIG.hosted) {   // hosted version: samples or public GitHub repos only
    document.querySelector('label[for="source"]').textContent = "Public GitHub repo URL";
    $("source").placeholder = "https://github.com/owner/repo";
  }
  const d = CONFIG.defaults, s = store.get();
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
    const backups = ready.flatMap((p, i) => [...(i ? [p.model] : []), ...(p.fallbacks || [])]);
    pill.title = backups.length ? `Falls back to ${backups.join(", ")} if it is busy` : "";
  }
  else { pill.classList.add("missing"); $("modelText").textContent = "No model set up"; }
  $("providers").innerHTML = CONFIG.providers.map((p) => `
    <li class="${p.ready ? "ready" : ""}"><span class="lamp" aria-hidden="true"></span>
      <span>${esc(p.name)}${p.local ? " (on this computer)" : ""}</span>${p.ready ? ` <code>${esc([p.model, ...(p.fallbacks || [])].join(", "))}</code>` : ""}
      <span class="state">${p.ready ? "Ready" : "Not set up"}</span></li>`).join("");
  if (!$("source").value) $("source").value = CONFIG.examples[0].path;
  renderSamples();
}

function previewCells(code) {
  const map = { p: "pass", f: "fail", n: "new", "?": "unknown" };
  return [...code].map((c) => `<span class="cell ${map[c]}"></span>`).join("");
}

function renderSamples() {
  if (!CONFIG) return;
  const hasModel = CONFIG.has_model;
  const demoOn = $("optDemo").checked;
  $("samplesSub").textContent = hasModel
    ? "Each one shows a different part of the agent."
    : "No model is set up, so two samples run offline. The other two need a model (see Settings).";
  $("samples").innerHTML = CONFIG.examples.map((ex, i) => {
    const offline = ex.demo && (!hasModel || (demoOn && ex.id === "shop"));
    const blocked = (!hasModel && !ex.demo) || !!ex.needs;
    const legend = { shop: "9 tests, 4 failing", issue: "2 tests pass, 1 to write", conflict: "2 tests, 1 failing", missing: "Tests can't load", thefuck: "1,431 tests, 2 failing", tqdm: "55 tests, 1 failing" }[ex.id] || "";
    return `<li class="sample">
      <div class="sample-cells" role="img" aria-label="${esc(legend)}" title="${esc(legend)}">${previewCells(ex.preview || "")}</div>
      <div><h3>${esc(ex.title)}</h3><p>${esc(ex.desc)}</p>
        ${ex.needs ? `<span class="note off">${esc(ex.needs)}</span>` : offline ? '<span class="note">Runs offline, no model needed</span>' : blocked ? '<span class="note off">Needs a model</span>' : ""}</div>
      <p class="expect"><small>What you'll see</small>${esc(ex.expect)}</p>
      <button class="${i === 0 ? "start" : "plain"}" type="button" data-ex="${i}" ${blocked ? "disabled" : ""}>Run sample</button>
    </li>`;
  }).join("");
  document.querySelectorAll("[data-ex]").forEach((b) => b.addEventListener("click", () => {
    const ex = CONFIG.examples[Number(b.dataset.ex)];
    $("source").value = ex.path;
    $("issue").value = ex.issue || "";
    if (ex.issue) $("issueBox").open = true;
    $("testPaths").value = ex.tests || "";
    $("testsBox").open = !!ex.tests;
    $("source").dataset.sample = "1";   // typing another folder clears what the sample filled in
    startRun({ demo: !!ex.demo && (!CONFIG.has_model || ($("optDemo").checked && ex.id === "shop") || ex.id === "missing"),
               install: ex.install });
  }));
}

$("source").addEventListener("input", () => {
  if (!$("source").dataset.sample) return;
  delete $("source").dataset.sample;
  $("issue").value = ""; $("testPaths").value = "";
  $("issueBox").open = $("testsBox").open = false;
});

/* ================= start a run ================= */
function showFormError(msg, offerDemo) {
  const el = $("formError");
  el.innerHTML = esc(msg) + (offerDemo ? ' <button type="button" id="demoInstead">Run the offline sample instead</button>' : "");
  el.hidden = false;
  if (offerDemo) $("demoInstead").addEventListener("click", () => {
    $("source").value = CONFIG.examples[0].path; $("issue").value = ""; startRun({ demo: true });
  });
}

async function startRun({ demo, testOnly = false, install } = {}) {
  $("formError").hidden = true;
  const source = $("source").value.trim();
  const isShop = CONFIG && source === CONFIG.examples[0].path;
  const useDemo = !testOnly && (demo ?? ($("optDemo").checked && isShop));
  $("startBtn").disabled = $("testOnlyBtn").disabled = true;
  try {
    const res = await fetch("/api/runs", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ source, issue: testOnly ? "" : $("issue").value, demo: useDemo,
        test_only: testOnly, settings: { ...readSettings(), ...(install === undefined ? {} : { install_deps: install }) } }) });
    const data = await res.json();
    if (!res.ok) { showFormError(data.detail || "Could not start the run.", /No model/.test(data.detail || "")); return; }
    openRun(data.id, source);
  } catch {
    showFormError("Can't reach the CodeGuardian server. Is it still running in Terminal?");
  } finally { $("startBtn").disabled = $("testOnlyBtn").disabled = false; }
}

/* ================= run view ================= */
function openRun(id, source) {
  if (run && run.timer) clearTimeout(run.timer);
  run = { id, next: 0, timer: null, cells: new Map(), seenProof: new Set() };
  location.hash = `run=${id}`;
  $("home").hidden = true; $("run").hidden = false;
  $("feed").innerHTML = ""; $("benchGrid").innerHTML = ""; $("note").value = ""; $("proof").innerHTML = "";
  delete $("proof").dataset.key;
  delete $("diffBox").dataset.autoOpened; delete $("diffBox").dataset.diff;
  setTitle(source);
  window.scrollTo({ top: 0 });
  poll();
}
function setTitle(source) {
  const parts = (source || "").split(/[\\/]/).filter(Boolean);
  $("runName").textContent = parts.length ? parts[parts.length - 1] : "Project";
  $("runPath").textContent = source || "";
}
function goHome() {
  if (run && run.timer) clearTimeout(run.timer);
  run = null;
  history.replaceState(null, "", location.pathname);
  $("run").hidden = true; $("home").hidden = false;
  $("source").focus();
}

async function poll() {
  if (!run) return;
  const current = run;
  try {
    const res = await fetch(`/api/runs/${current.id}?since=${current.next}`);
    if (res.status === 401) { location.href = "/login"; return; }
    if (res.status === 404) { goHome(); showFormError("That run is gone (the app was restarted). Start a new one."); return; }
    const data = await res.json();
    if (run !== current) return;
    current.next = data.next;
    data.events.forEach(addEvent);
    render(data.summary);
    const s = data.summary;
    const finished = !s.busy && !s.waiting &&
      ["approved", "rejected", "gave_up", "nothing_to_fix", "no_tests", "tests_passed", "tests_failed", "error", "diagnosed"].includes(s.status);
    if (!finished) current.timer = setTimeout(poll, s.waiting ? 1500 : 650);
  } catch { current.timer = setTimeout(poll, 2000); }
}

/* ---------- the live test bench ---------- */
function renderBench(s) {
  const grid = $("benchGrid");
  const tests = s.tests || [];
  const names = new Set(tests.map((t) => t.name));
  for (const cell of grid.querySelectorAll("[data-name]")) {
    if (!names.has(cell.dataset.name)) {
      run.cells.delete(cell.dataset.name);
      cell.remove();
    }
  }
  if (!tests.length) {
    $("benchCount").textContent = s.status === "no_tests" ? "No tests collected" :
      ["gave_up", "error"].includes(s.status) ? "The tests couldn't complete" : "Running the tests…";
    if (!grid.children.length) grid.innerHTML = Array.from({ length: 8 }, () => '<li class="cell unknown"></li>').join("");
    return;
  }
  if (grid.querySelector(".unknown")) grid.innerHTML = "";
  // small suites get named tiles, so you can see which tests went green; big suites get compact cells
  const labeled = tests.length <= 30;
  grid.classList.toggle("labeled", labeled);
  grid.classList.toggle("dense", tests.length > 200);   // big real projects: keep the bench a few rows tall
  tests.forEach((t) => {
    const state = t.after || t.before;
    let li = grid.querySelector(`[data-name="${CSS.escape(t.name)}"]`);
    if (!li) {
      li = document.createElement("li");
      li.dataset.name = t.name;
      grid.appendChild(li);
    }
    const prev = run.cells.get(t.name);
    if (prev !== state || labeled !== !!li.querySelector("span")) {
      li.className = `cell ${state}${prev && prev !== state && state === "pass" ? " flip" : ""}`;
      run.cells.set(t.name, state);
      li.innerHTML = labeled ? `${{ pass: CHECK, fail: CROSS, new: DASH, flaky: BANG,
        skipped: DASH, xfailed: DASH, xpassed: BANG, not_run: DASH }[state] || ""}<span>${esc(readable(t.short))}</span>` : "";
    }
    const word = { pass: "passes", fail: "fails", new: "added by the agent", flaky: "flaky", skipped: "skipped",
      xfailed: "failed as expected", xpassed: "passed unexpectedly", not_run: "not run after the fix" }[state] || state;
    li.title = `${t.short}: ${word}${t.after && t.before !== t.after ? ` (was ${t.before === "fail" ? "failing" : t.before})` : ""}`;
    li.setAttribute("aria-label", li.title);
  });
  const now = tests.map((t) => t.after || t.before);
  const passing = now.filter((x) => x === "pass").length, failing = now.filter((x) => x === "fail").length;
  const before = tests.filter((t) => t.before === "fail").length;
  const flaky = tests.filter((t) => t.before === "flaky").length;
  let text = `${tests.length} tests: ${passing} passing, ${failing} failing`;
  if (tests.some((t) => t.after) && before !== failing) text += ` (was ${before} failing)`;
  if (flaky) text += `, ${flaky} flaky`;
  for (const outcome of ["skipped", "xfailed", "xpassed"]) {
    const count = now.filter((x) => x === outcome).length;
    if (count) text += `, ${count} ${outcome}`;
  }
  const notRun = now.filter((x) => x === "not_run").length;
  if (notRun) text += `, ${notRun} not run`;
  $("benchCount").textContent = text;
}

// "test_bulk_discount_at_threshold[3-0.1]" -> "bulk discount at threshold [3-0.1]"
function readable(name) {
  const m = name.match(/^(.*?)(\[.*\])?$/);
  const base = m[1].replace(/^test_?/i, "").replace(/_/g, " ").trim() || name;
  return m[2] ? `${base} ${m[2]}` : base;
}

function renderRail(stages) {
  $("rail").innerHTML = stages.map((s, i) => {
    const label = { done: "done", active: "in progress", failed: "stopped here", todo: "not started" }[s.state];
    return `<li class="${s.state}" ${s.state === "active" ? 'aria-current="step"' : ""}>${esc(s.label)}<span class="sr-only">, step ${i + 1}, ${label}</span></li>`;
  }).join("");
}

/* ---------- log ---------- */
function addEvent(ev) {
  const tone = BAD.test(ev.msg) ? "bad" : GOOD.test(ev.msg) ? "good" : "";
  const body = eventBody(ev);
  const row = `<span class="ev-icon">${SVG(ICONS[ev.node] || '<circle cx="12" cy="12" r="4"/>')}</span>
    <span><span class="ev-title">${esc(TITLES[ev.node] || ev.node)}</span><p class="ev-msg">${esc(ev.msg)}</p></span>
    <span class="ev-side"><time>${esc(ev.t)}</time>${body ? `<span class="more">${CHEVRON}</span>` : ""}</span>`;
  const li = document.createElement("li");
  li.className = `ev new ${tone}`;
  const open = ev.node === "investigate" || ev.node === "select_candidate";
  li.innerHTML = body ? `<details${open ? " open" : ""}><summary>${row}</summary><div class="ev-body">${body}</div></details>` : `<div class="ev-row">${row}</div>`;
  $("feed").appendChild(li);
}

function table(headers, rows, numeric = []) {
  const cls = (i) => (numeric.includes(i) ? ' class="num"' : "");
  return `<div class="scroll-x"><table class="mini"><thead><tr>${headers.map((h, i) => `<th${cls(i)}>${esc(h)}</th>`).join("")}</tr></thead>
    <tbody>${rows.map((r) => `<tr>${r.map((c, i) => `<td${cls(i)}>${c}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
}

function eventBody(ev) {
  const parts = [];
  if (ev.suspicious && ev.suspicious.length) parts.push("<h4>Lines most linked to the failures (Ochiai score)</h4>" +
    table(["Where", "Score", "Code"], ev.suspicious.map((s) => [`<code>${esc(s.file)}:${s.line}</code>`, esc(s.score), `<code>${esc(s.code)}</code>`]), [1]));
  if (ev.origin) {
    const o = ev.origin;
    parts.push(`<h4>Commit that introduced the bug</h4><p><code>${esc(o.short)}</code> “${esc(o.subject)}” by ${esc(o.author)}, ${esc(o.date)}</p>${diffHtml(o.diff || "")}`);
  }
  if (ev.hypotheses && ev.hypotheses.length) parts.push("<h4>Possible causes</h4>" + ev.hypotheses.map((h, i) => {
    const v = h.verdict;
    const badge = v === "confirmed" ? '<span class="badge pass">Confirmed</span>' : v === "rejected" ? '<span class="badge fail">Ruled out</span>'
      : v ? '<span class="badge warn">Unclear</span>' : "";
    return `<div class="hyp"><div class="hyp-head">${badge}<strong>${i + 1}. ${esc(h.cause)}</strong><span class="hyp-loc">${esc(h.location || "")}</span></div>
      <p class="ev-msg">${esc(h.why || h.evidence || "")}</p>${h.probe_output ? `<pre class="out">${esc(h.probe_output)}</pre>` : ""}</div>`;
  }).join(""));
  if (ev.probes && ev.probes.length) parts.push(`<details class="inline-more"><summary>Show the probe scripts</summary>${ev.probes.map((p) => `<pre class="out">${esc(p.code)}</pre>`).join("")}</details>`);
  if (ev.candidates && ev.candidates.length) {
    parts.push("<h4>Each fix was tested in its own copy of the project</h4>" + table(["Fix", "Guardrails", "Failing tests fixed", "Tests broken", "Lines"],
      ev.candidates.map((c) => [String(c.candidate), c.guardrails ? '<span class="badge pass">Passed</span>' : '<span class="badge fail">Failed</span>',
        esc(c.targets_fixed), String(c.regressions), String(c.lines)]), [3, 4]));
    ev.candidates.filter((c) => c.note).forEach((c) => parts.push(`<p class="ev-msg">Fix ${c.candidate} thrown out: ${esc(c.note)}</p>`));
  }
  if (ev.diff && ev.node === "select_candidate") parts.push("<h4>The chosen change</h4>" + diffHtml(ev.diff));
  if (ev.fixed && ev.left) parts.push(`<h4>Now passing</h4><p>${ev.fixed.map((t) => `<code>${esc(t.split("::").pop())}</code>`).join(", ")}</p>
    <h4>Still to fix</h4><p>${ev.left.map((t) => `<code>${esc(t.split("::").pop())}</code>`).join(", ")}</p>`);
  if (ev.reflection) parts.push(`<h4>What it learned</h4><p>${esc(ev.reflection)}</p>`);
  if (ev.flaky) parts.push(`<h4>Flaky tests, left alone</h4><p>${Object.entries(ev.flaky).map(([k, v]) => `<code>${esc(k)}</code> passed ${Math.round(v * 100)}% of runs`).join("<br>")}</p>`);
  if (ev.impact && ev.impact.length) {
    const ok = ev.impact.filter((r) => r.status === "ok");
    if (ok.length) parts.push("<h4>Old code against fixed code, on generated inputs</h4>" + table(["Function", "Inputs", "Outputs changed", "Crashes fixed", "New crashes"],
      ok.map((r) => [`<code>${esc(r.function)}</code>`, String(r.meaningful_inputs), String(r.outputs_changed), String(r.crashes_fixed), String(r.new_crashes)]), [1, 2, 3, 4]));
    const ex = ok.flatMap((r) => (r.examples || []).slice(0, 2).map((e) => `<code>${esc(r.function)}(${esc(e.input)})</code>: ${esc(e.before)} → ${esc(e.after)}`));
    if (ex.length) parts.push(`<p class="ev-msg">${ex.join("<br>")}</p>`);
  }
  if (ev.mutation && ev.mutation.results) parts.push("<h4>Small bugs planted in the fixed lines</h4>" + table(["Where", "Planted bug", "Caught"],
    ev.mutation.results.map((r) => [`<code>${esc(r.file)}:${r.line}</code>`, esc(r.mutation).replace(/`([^`]+)`/g, "<code>$1</code>"),
      r.killed ? '<span class="badge pass">Yes</span>' : '<span class="badge warn">No</span>'])));
  if (ev.code) parts.push(`<pre class="out">${esc(ev.code)}</pre>`);
  return parts.join("");
}

function diffHtml(diff) {
  return `<pre class="diff">${diff.split("\n").map((l) => {
    if (l.startsWith("index ") || l.startsWith("--- ") || l.startsWith("+++ ")) return "";
    let c = "ctx", text = l;
    if (l.startsWith("diff --git")) { c = "file"; text = l.replace(/^diff --git a\/(\S+) b\/\S+$/, "$1"); }
    else if (l.startsWith("@@")) c = "hunk";
    else if (l.startsWith("+")) c = "add";
    else if (l.startsWith("-")) c = "del";
    return `<span class="${c}">${esc(text) || " "}</span>`;
  }).join("")}</pre>`;
}

/* ---------- inspection tag ---------- */
function render(s) {
  if (!$("runPath").textContent && s.source) setTitle(s.source);
  renderBench(s);
  renderRail(s.stages);

  const tag = $("tag");
  const active = s.stages.find((x) => x.state === "active");
  let kicker = "Inspection", title = "", sub = "", tone = "";
  if (s.status === "error") { tone = "fail"; kicker = "Inspection stopped"; title = "The run hit an error"; sub = s.error || s.stop_reason; }
  else if (s.waiting && s.waiting_for === "bugs") {
    kicker = "Scan complete"; title = `Found ${s.bugs.length} bug${s.bugs.length === 1 ? "" : "s"}`;
    sub = "No code has been changed yet. Pick the bugs to fix, or stop here.";
  }
  else if (s.waiting) { kicker = "Inspection complete"; title = "Fix ready for your review"; sub = "Look over the verification results and the patch."; }
  else if (s.status === "diagnosed") {
    kicker = "Scan complete"; title = s.bugs.length ? `Found ${s.bugs.length} bug${s.bugs.length === 1 ? "" : "s"}` : "No bug located";
    sub = s.stop_reason;
  }
  else if (s.busy || ["running", "starting"].includes(s.status)) {
    kicker = '<span class="spinner" aria-hidden="true"></span> Inspecting';
    title = active ? WORKING[active.key] : "Starting";
    const last = $("feed").lastElementChild;
    sub = last ? last.querySelector(".ev-msg").textContent : "Setting up a safe copy of the project.";
  } else if (s.status === "approved") { tone = "pass"; kicker = "Passed inspection"; title = "Approved and committed"; sub = "The fix is on its own branch. Download the patch or the report below."; }
  else if (s.status === "rejected") { kicker = "Inspection closed"; title = "Fix rejected"; sub = "Nothing was committed."; }
  else if (s.status === "gave_up") { tone = "fail"; kicker = "Failed inspection"; title = "Couldn't fix this one"; sub = "The agent stopped instead of handing you a weak fix."; }
  else if (s.status === "nothing_to_fix") {
    tone = s.failing_before ? "" : "pass"; kicker = "Inspection complete"; title = "Nothing to fix"; sub = s.stop_reason;
  }
  else if (s.status === "no_tests") { kicker = "Inspection complete"; title = "No test verdict"; sub = s.stop_reason; }
  else if (s.status === "tests_passed" || s.status === "tests_failed") {
    const pass = s.status === "tests_passed";
    tone = pass ? "pass" : "fail"; kicker = "Test run complete"; title = pass ? "Tests passed" : "Tests failed";
    sub = s.stop_reason;
  }
  tag.dataset.tone = tone;
  if (run.lastStatus !== s.status) { run.lastStatus = s.status; document.querySelector(".tag-wrap").scrollTop = 0; }
  $("verdictKicker").innerHTML = kicker;
  $("verdictTitle").textContent = title;
  $("verdictSub").textContent = sub;

  const hasScore = !s.test_only && s.failing_before !== null && s.failing_before !== undefined;
  $("score").hidden = !hasScore;
  if (hasScore) {
    $("scoreBefore").textContent = s.failing_before;
    $("scoreAfter").textContent = s.failing_after ?? "–";
    const skipped = (s.deferred || []).length;   // tests of bugs the user chose not to fix
    const onlySkipped = s.failing_after > 0 && s.failing_after <= skipped;
    $("scoreAfter").parentElement.classList.toggle("good", s.failing_after === 0 || onlySkipped);
    $("scoreAfter").nextElementSibling.textContent = onlySkipped ? "failing after: not picked to fix" : "failing after";
  }
  const meta = [];
  if (s.attempts) meta.push(`${s.attempts} attempt${s.attempts > 1 ? "s" : ""}`);
  if (s.usage && s.usage.calls) meta.push(`${s.usage.calls} model call${s.usage.calls > 1 ? "s" : ""}`);
  if (s.confidence) meta.push(`confidence ${s.confidence}`);
  if (s.demo) meta.push("offline demo model");
  $("meta").textContent = meta.join(", ").replace(/^./, (c) => c.toUpperCase());

  $("proofWrap").hidden = !s.proof.length;
  const key = JSON.stringify(s.proof);
  if ($("proof").dataset.key !== key) {
    $("proof").dataset.key = key;
    $("proof").innerHTML = s.proof.map((p, i) => {
      const fresh = !run.seenProof.has(p.title);
      run.seenProof.add(p.title);
      const box = { pass: CHECK, fail: CROSS, warn: BANG, info: DASH }[p.status];
      return `<li class="${p.status}${fresh && !reduceMotion ? " tick" : ""}" style="--i:${i}">
        <span class="box">${box}</span><div><strong>${esc(p.title)}</strong><span>${esc(p.detail)}</span></div></li>`;
    }).join("");
    $("proof").querySelectorAll("li.tick .box").forEach((b, i) => { b.style.animationDelay = `${i * 90}ms`; });
  }

  $("causeWrap").hidden = !s.explanation;
  $("cause").textContent = s.explanation;
  const box = $("diffBox");
  box.hidden = !s.diff;
  if (s.diff) {
    if (box.dataset.diff !== s.diff) { box.querySelector(".diff").outerHTML = diffHtml(s.diff); box.dataset.diff = s.diff; }
    if (s.waiting && !box.dataset.autoOpened) { box.open = true; box.dataset.autoOpened = "1"; }
    $("diffFiles").textContent = s.files.join(", ");
  }

  renderBugs(s);
  $("review").hidden = !s.waiting || s.waiting_for === "bugs";
  const done = $("done");
  done.hidden = true; done.className = "outcome";
  if (s.status === "approved" && s.pr && (s.pr.commit || s.pr.url)) {
    done.hidden = false;
    done.innerHTML = s.pr.url ? `Pull request opened: <a href="${esc(s.pr.url)}">${esc(s.pr.url)}</a>`
      : `Committed <code>${esc((s.pr.commit || "").slice(0, 8))}</code> on branch <code>${esc(s.pr.branch)}</code>.` + (s.pr.error ? `<br><small>${esc(s.pr.error)}</small>` : "");
  } else if (["gave_up", "rejected", "error"].includes(s.status) && s.stop_reason) {
    done.hidden = false; done.className = "outcome neutral";
    done.innerHTML = esc(s.stop_reason) + (s.stop_detail ? `<details><summary>Technical details</summary><pre>${esc(s.stop_detail)}</pre></details>` : "");
  }
  $("downloads").hidden = !s.has_report;
  $("reportLink").href = `/api/runs/${run.id}/report`;
  $("patchLink").hidden = !(s.pr && s.pr.patch);
  $("patchLink").href = `/api/runs/${run.id}/patch`;
}

/* ================= bugs (scan first, fix on approval) ================= */
function renderBugs(s) {
  const choosing = s.waiting && s.waiting_for === "bugs";
  $("bugsWrap").hidden = !s.bugs.length;
  $("bugActions").hidden = !choosing;
  $("bugsTitle").textContent = choosing ? "Pick the bugs to fix" : "Bugs found";
  const key = JSON.stringify([choosing, s.bugs.map((b) => b.id), s.deferred]);
  if ($("bugs").dataset.key === key) return;
  $("bugs").dataset.key = key;
  const deferred = new Set(s.deferred || []);
  $("bugs").innerHTML = s.bugs.map((b) => {
    const skipped = !choosing && b.tests.every((t) => deferred.has(t));
    const where = b.file ? `${b.file}:${b.line}${b.function ? ` in ${b.function}()` : ""}` : "Not located yet";
    const tests = b.tests.map((t) => readable(t.split("::").pop())).slice(0, 3).join(", ") + (b.tests.length > 3 ? "…" : "");
    return `<li class="bug${choosing ? "" : " readonly"}${skipped ? " deferred" : ""}"><label>
      <input type="checkbox" value="${b.id}" checked>
      <div><strong>${esc(b.title)}<span class="bug-conf ${b.confidence}">${b.confidence}</span></strong>
        <span class="bug-where">${esc(where)}</span>
        ${b.code ? `<code class="bug-line">${esc(b.code)}</code>` : ""}
        ${b.cause ? `<p class="bug-cause">${esc(b.cause)}</p>` : ""}
        <p class="bug-tests">${b.tests.length} failing test${b.tests.length === 1 ? "" : "s"}: ${esc(tests)}${skipped ? " (not fixed)" : ""}</p>
      </div></label></li>`;
  }).join("");
  $("bugs").querySelectorAll("input").forEach((i) => i.addEventListener("change", () => {
    $("fixBugsBtn").disabled = !$("bugs").querySelector("input:checked");
  }));
  $("fixBugsBtn").disabled = false;
}

async function chooseBugs(decision) {
  const bugs = [...$("bugs").querySelectorAll("input:checked")].map((i) => Number(i.value));
  ["fixBugsBtn", "stopBtn"].forEach((id) => { $(id).disabled = true; });
  try {
    const res = await fetch(`/api/runs/${run.id}/review`, { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ decision, bugs }) });
    if (res.ok) { $("bugActions").hidden = true; clearTimeout(run.timer); poll(); }
  } finally {
    $("fixBugsBtn").disabled = false; $("stopBtn").disabled = false;
  }
}

/* ================= review ================= */
async function decide(decision) {
  const note = $("note").value.trim();
  ["approveBtn", "rejectBtn", "retryBtn"].forEach((id) => { $(id).disabled = true; });
  try {
    const res = await fetch(`/api/runs/${run.id}/review`, { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ decision, note }) });
    if (res.ok) { $("review").hidden = true; clearTimeout(run.timer); poll(); }
  } finally {
    $("approveBtn").disabled = false; $("rejectBtn").disabled = false; $("retryBtn").disabled = !$("note").value.trim();
  }
}

/* ================= wire up ================= */
$("runForm").addEventListener("submit", (e) => { e.preventDefault(); startRun(); });
$("testOnlyBtn").addEventListener("click", () => startRun({ testOnly: true }));
$("newRunBtn").addEventListener("click", goHome);
$("settingsBtn").addEventListener("click", () => $("settings").showModal());
$("modelPill").addEventListener("click", () => $("settings").showModal());
$("settings").addEventListener("click", (e) => { if (e.target === $("settings")) $("settings").close(); });
$("settings").addEventListener("change", saveSettings);
$("approveBtn").addEventListener("click", () => decide("approve"));
$("fixBugsBtn").addEventListener("click", () => chooseBugs("fix"));
$("stopBtn").addEventListener("click", () => chooseBugs("stop"));
$("rejectBtn").addEventListener("click", () => decide("reject"));
$("retryBtn").addEventListener("click", () => decide("retry"));
$("note").addEventListener("input", () => { $("retryBtn").disabled = !$("note").value.trim(); });
document.querySelector(".brand").addEventListener("click", (e) => { e.preventDefault(); goHome(); });

playBenchDemo();
loadConfig().then(() => {
  const m = location.hash.match(/run=([a-f0-9]+)/);
  if (m) openRun(m[1], "");
}).catch(() => showFormError("Can't reach the CodeGuardian server. Is it still running in Terminal?"));
