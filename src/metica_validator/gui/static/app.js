"use strict";
// Metica Event Validator GUI. Device data is untrusted: always inserted as text, never as HTML.

const $ = (id) => document.getElementById(id);
const MAX_FEED_ROWS = 4000;

const S = {
  schema: null,        // last "schema" message
  status: null,        // last "status" message
  events: [],          // "event" messages of the current session
  devices: [],
  wasRunning: false,
  timeOffset: 0,       // server clock - browser clock (ms)
  openSeq: null,       // feed row whose details are open
};

// ---------------------------------------------------------------------------------------
// helpers

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

function tag(text, cls) { return h("span", { class: "tag " + (cls || text).replace(" ", "-") }, text); }

async function api(path, body) {
  const res = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-MEV": "1" },
    body: JSON.stringify(body || {}),
  });
  return readJson(res);
}

async function upload(path, file) {
  const res = await fetch(path, {
    method: "POST",
    headers: { "X-MEV": "1", "X-Filename": file.name, "Content-Type": "application/octet-stream" },
    body: file,
  });
  return readJson(res);
}

async function readJson(res) {
  let data = {};
  try { data = await res.json(); } catch (e) { /* empty body */ }
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

let toastTimer = null;
function toast(text, level) {
  const t = $("toast");
  t.textContent = text;
  t.className = "toast " + (level || "");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.add("hidden"), level === "bad" ? 9000 : 5000);
}

function fmtDuration(sec) {
  sec = Math.max(0, Math.floor(sec));
  const h_ = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  const mm = String(m).padStart(2, "0"), ss = String(s).padStart(2, "0");
  return h_ ? `${h_}:${mm}:${ss}` : `${mm}:${ss}`;
}

function shortTime(t) { return t ? t.split(/\s+/).pop() : ""; }

function busy(btn, on) { if (btn) btn.disabled = on; }

// ---------------------------------------------------------------------------------------
// live stream

function connect() {
  const es = new EventSource("/api/stream");
  es.onopen = () => { $("connState").classList.remove("down"); $("connState").title = "Connected"; };
  es.onerror = () => { $("connState").classList.add("down"); $("connState").title = "Disconnected: is mev gui still running?"; };
  es.onmessage = (e) => {
    const msg = JSON.parse(e.data);
    if (msg.type === "schema") onSchema(msg);
    else if (msg.type === "reset") onReset();
    else if (msg.type === "event") onEvent(msg);
    else if (msg.type === "status") onStatus(msg);
    else if (msg.type === "toast") toast(msg.text, msg.level);
  };
}

// ---------------------------------------------------------------------------------------
// schema & profiles

function onSchema(m) {
  S.schema = m;
  const url = $("schemaUrl");
  if (document.activeElement !== url) {
    const src = m.source || "";
    url.value = /^https?:/.test(src) ? src : "";
  }

  const sel = $("profileSel");
  sel.replaceChildren(...m.profiles.map((p) => h("option", { value: p.name }, p.title)));
  if (m.rules_path) {
    sel.append(h("option", { value: "__custom" }, "Custom: " + m.rules_path.split(/[\\/]/).pop()));
    sel.value = "__custom";
  } else {
    sel.value = m.profile || "generic";
  }
  const prof = m.profiles.find((p) => p.name === sel.value);
  $("profileDesc").textContent = m.rules_path ? "Using a custom rules file: " + m.rules_path : (prof ? prof.description : "");

  const st = $("schemaStatus");
  if (m.loading) { st.textContent = "Loading the schema…"; st.className = "hint"; }
  else if (m.error) { st.textContent = m.error; st.className = "hint bad"; }
  else if (m.loaded) {
    const drift = m.drift.length ? `, ${m.drift.length} drift note${m.drift.length === 1 ? "" : "s"}` : "";
    st.textContent = `✓ ${m.source_name}: ${m.events.length} events${drift}`;
    st.className = "hint ok";
  } else { st.textContent = "Paste the sheet's link, or choose a downloaded .xlsx."; st.className = "hint"; }

  $("empty").classList.toggle("hidden", !!m.loaded || !!S.status?.session);
  $("dash").classList.toggle("hidden", !m.loaded && !S.status?.session);

  // Schema tab
  const rows = [];
  for (const ev of m.events || []) {
    if (!ev.props.length) rows.push(h("tr", {}, h("td", { class: "mono" }, ev.name), h("td", { colspan: 4, class: "time" }, "base fields only")));
    ev.props.forEach((p, i) => rows.push(h("tr", {},
      h("td", { class: "mono" }, i === 0 ? ev.name : ""), h("td", { class: "mono" }, p.name), h("td", {}, p.type),
      h("td", {}, p.required), h("td", {}, p.allowed ? p.allowed.join(" | ") : ""))));
  }
  $("schemaBody").replaceChildren(...rows);

  // Drift tab
  const drift = m.drift || [];
  $("driftBody").replaceChildren(...drift.map((d) => h("tr", {},
    h("td", {}, d.kind), h("td", { class: "mono" }, d.event), h("td", { class: "mono" }, d.prop || ""),
    h("td", { class: "wrap" }, d.sheet), h("td", { class: "wrap" }, d.tool), h("td", { class: "wrap" }, d.note))));
  $("driftEmpty").classList.toggle("hidden", drift.length > 0);
  $("driftCount").textContent = drift.length || "";
  updateSetupSummary();
  updateButtons();
}

// ---------------------------------------------------------------------------------------
// devices

async function refreshDevices() {
  try {
    const res = await fetch("/api/devices");
    const info = await res.json();
    S.devices = info.devices;
    const sel = $("deviceSel");
    const prev = sel.value;
    if (!info.devices.length) {
      sel.replaceChildren(h("option", { value: "" }, "No device found"));
    } else {
      sel.replaceChildren(...info.devices.map((d) =>
        h("option", { value: d.platform + "|" + d.id, disabled: d.state !== "device" }, d.label)));
      const ready = info.devices.find((d) => (d.platform + "|" + d.id) === prev && d.state === "device")
        || info.devices.find((d) => d.state === "device");
      if (ready) sel.value = ready.platform + "|" + ready.id;
    }
    const hints = [];
    if (info.devices.some((d) => d.state === "unauthorized")) hints.push("Unlock the phone and allow USB debugging.");
    if (!info.adb) hints.push("adb not found (Android): install Android platform-tools or Unity with Android support.");
    if (!info.idevicesyslog) hints.push("iOS needs libimobiledevice: brew install libimobiledevice");
    if (!info.devices.length && info.adb) hints.push("Connect a phone over USB with USB debugging on.");
    $("deviceHint").textContent = hints.join(" ");
    updateButtons();
  } catch (e) { /* server gone; the connection dot shows it */ }
}

function selectedDevice() {
  const v = $("deviceSel").value;
  if (!v) return null;
  const [platform, ...rest] = v.split("|");
  return { platform, id: rest.join("|") };
}

// ---------------------------------------------------------------------------------------
// session events

function onReset() {
  S.events = [];
  S.openSeq = null;
  $("feedBody").replaceChildren();
  $("feedEmpty").classList.remove("hidden");
  $("feedCount").textContent = "";
}

function feedFilter() {
  const q = $("feedSearch").value.trim().toLowerCase();
  const problems = $("feedProblems").checked;
  return (e) => (!q || e.name.toLowerCase().includes(q)) && (!problems || e.status !== "PASS");
}

function firstProblem(e) {
  const p = e.issues.find((i) => i.severity === "error") || e.issues.find((i) => i.severity === "warning");
  return p ? p.message : "";
}

function eventRow(e) {
  const tr = h("tr", { class: "ev", "data-seq": e.seq, onclick: () => toggleDetail(e.seq) },
    h("td", { class: "n" }, e.seq),
    h("td", { class: "time" }, shortTime(e.time)),
    h("td", { class: "mono" }, e.name),
    h("td", {}, tag(e.status)),
    h("td", {}, firstProblem(e), extraCount(e)));
  return tr;
}

function extraCount(e) {
  const n = e.issues.filter((i) => i.severity !== "info").length;
  return n > 1 ? h("span", { class: "time" }, `  (+${n - 1} more)`) : null;
}

function detailRow(e) {
  const issues = e.issues.length
    ? h("ul", { class: "detail-issues" }, e.issues.map((i) => h("li", {}, tag(i.severity), " ", i.message)))
    : h("div", { class: "hint ok" }, "No problems.");
  const body = e.fields ? JSON.stringify(e.fields, null, 2) : (e.raw || "null");
  return h("tr", { class: "detail", "data-detail": e.seq },
    h("td", { colspan: 5 }, issues,
      h("div", { class: "hint" }, `${e.method} · log line ${e.line}`),
      h("pre", { class: "json" }, body)));
}

function toggleDetail(seq) {
  const body = $("feedBody");
  const existing = body.querySelector(`tr[data-detail="${seq}"]`);
  body.querySelectorAll("tr.detail").forEach((r) => r.remove());
  body.querySelectorAll("tr.ev.open").forEach((r) => r.classList.remove("open"));
  if (existing) { S.openSeq = null; return; }
  const row = body.querySelector(`tr.ev[data-seq="${seq}"]`);
  const e = S.events.find((x) => x.seq === seq);
  if (!row || !e) return;
  row.classList.add("open");
  row.after(detailRow(e));
  S.openSeq = seq;
}

function onEvent(e) {
  S.events.push(e);
  $("feedCount").textContent = S.events.length;
  if (!feedFilter()(e)) return;
  $("feedEmpty").classList.add("hidden");
  const body = $("feedBody");
  const row = eventRow(e);
  if (!e.replay) row.classList.add("flash");
  body.append(row);
  while (body.querySelectorAll("tr.ev").length > MAX_FEED_ROWS) body.firstElementChild.remove();
  if ($("feedFollow").checked) {
    const wrap = $("feedWrap");
    wrap.scrollTop = wrap.scrollHeight;
  }
}

function renderFeed() {
  const f = feedFilter();
  const shown = S.events.filter(f).slice(-MAX_FEED_ROWS);
  $("feedBody").replaceChildren(...shown.map(eventRow));
  $("feedEmpty").classList.toggle("hidden", shown.length > 0);
  $("feedEmpty").textContent = S.events.length ? "No events match the filter." : "Waiting for events… Play the game on the device.";
  if (S.openSeq && shown.some((e) => e.seq === S.openSeq)) { const s = S.openSeq; S.openSeq = null; toggleDetail(s); }
}

function jumpToEvent(seq) {
  switchTab("feed");
  $("feedSearch").value = "";
  $("feedProblems").checked = false;
  $("feedFollow").checked = false;
  selectChecklist(null);
  renderFeed();
  S.openSeq = null;
  toggleDetail(seq);
  const row = $("feedBody").querySelector(`tr.ev[data-seq="${seq}"]`);
  if (row) row.scrollIntoView({ block: "center" });
}

function seqLinks(seqs) {
  const shown = (seqs || []).filter(Boolean).slice(0, 12);
  const kids = [];
  shown.forEach((s, i) => {
    if (i) kids.push(", ");
    kids.push(h("a", { class: "seq", onclick: () => jumpToEvent(s) }, "#" + s));
  });
  if ((seqs || []).length > shown.length) kids.push(" …");
  return kids;
}

// ---------------------------------------------------------------------------------------
// status

function onStatus(m) {
  S.status = m;
  const t = m.totals;
  const sess = m.session;
  if (sess) S.timeOffset = sess.now * 1000 - Date.now();

  $("stEvents").textContent = t.events;
  $("stCov").textContent = `${t.fired} / ${t.schema_events}`;
  const pct = t.schema_events ? Math.round((100 * t.fired) / t.schema_events) : 0;
  $("stCovPct").textContent = t.schema_events ? `${pct}%` : "";
  $("covBar").style.width = pct + "%";
  $("stErr").textContent = t.errors;
  $("stWarn").textContent = t.warnings;
  $("stUnknown").textContent = t.unknown_events.length;
  $("stUnknown").title = t.unknown_events.join(", ");

  renderCoverage();

  // issues
  const issues = m.issues || [];
  const errorsAndWarnings = issues.filter((g) => g.severity !== "info").length;
  $("issuesCount").textContent = errorsAndWarnings || "";
  $("issuesBody").replaceChildren(...issues.map((g) => h("tr", {},
    h("td", {}, tag(g.severity)), h("td", {}, g.check), h("td", { class: "mono" }, g.event),
    h("td", { class: "mono" }, g.prop || ""), h("td", { class: "n" }, g.count),
    h("td", { class: "wrap" }, g.message), h("td", { class: "seqs" }, seqLinks(g.seqs)))));
  $("issuesEmpty").classList.toggle("hidden", issues.length > 0);

  // flows
  const flows = m.flows || [];
  const enabled = S.schema?.flows_enabled?.length;
  $("flowsCount").textContent = flows.filter((f) => f.result === "FAIL" || f.result === "WARN").length || "";
  $("flowsBody").replaceChildren(...flows.map((f) => h("tr", {},
    h("td", {}, f.flow), h("td", { class: "mono" }, f.subject), h("td", {}, tag(f.result)),
    h("td", { class: "wrap" }, f.details), h("td", { class: "seqs" }, seqLinks(f.seqs)))));
  $("flowsEmpty").classList.toggle("hidden", flows.length > 0);
  $("flowsEmpty").textContent = enabled ? "No flow checks yet." : "The selected profile has no flow checks (the Generic profile only checks events against the schema).";

  // notes
  const notes = m.notes || [];
  $("notes").replaceChildren(...notes.map((n) => h("div", {}, n)));
  $("notes").classList.toggle("hidden", !notes.length);

  // session header
  const running = !!sess && sess.state === "running";
  if (running && !S.wasRunning) $("setup").classList.add("collapsed");
  S.wasRunning = running;
  $("empty").classList.toggle("hidden", !!S.schema?.loaded || !!sess);
  $("dash").classList.toggle("hidden", !S.schema?.loaded && !sess);
  $("downloadBtn").classList.toggle("hidden", !(sess && sess.report_ready));
  $("exportBtn").classList.toggle("hidden", !running);
  $("openFolderBtn").classList.toggle("hidden", !sess);
  const folder = sess ? sess.out_dir.split(/[\\/]/).pop() : "";
  $("reportInfo").textContent = sess ? (sess.report_ready ? "Saved in " : "Will be saved in ") + folder : "";
  $("reportInfo").title = sess ? sess.out_dir : "";
  $("stopBtn").classList.toggle("hidden", !(running && sess.mode === "live"));
  updatePill();
  updateSetupSummary();
  updateButtons();
}

function renderCoverage() {
  const m = S.status;
  if (!m) return;
  const filter = $("covFilter").value;
  const sel = $("feedSearch").dataset.exact || null;
  const items = [];
  let lastCat = null;
  for (const c of m.coverage) {
    const ok = filter === "all" || (filter === "todo" && c.status === "NOT FIRED")
      || (filter === "problems" && ["FAIL", "WARN", "UNKNOWN"].includes(c.status))
      || (filter === "ok" && c.status === "PASS");
    if (!ok) continue;
    const cat = c.category === "core" ? "Core events" : c.category === "unknown" ? "Not in the schema" : "Custom events";
    if (cat !== lastCat) { items.push(h("li", { class: "group" }, cat)); lastCat = cat; }
    const tip = c.first_problem ? c.first_problem : (c.status === "NOT FIRED" ? "Not fired yet" : "No problems");
    items.push(h("li", { class: sel === c.name ? "sel" : "", title: tip, onclick: () => selectChecklist(c.name) },
      h("span", { class: "dot " + c.status.replace(" ", "-") }),
      h("span", { class: "name" }, c.name),
      h("span", { class: "cnt" }, c.count ? "×" + c.count : ""),
      c.status === "NOT FIRED" ? h("span") : tag(c.status)));
  }
  $("covList").replaceChildren(...items);
}

function selectChecklist(name) {
  const search = $("feedSearch");
  if (!name || search.dataset.exact === name) { delete search.dataset.exact; search.value = ""; }
  else { search.dataset.exact = name; search.value = name; switchTab("feed"); }
  renderFeed();
  renderCoverage();
}

function updatePill() {
  const pill = $("sessionPill");
  const sess = S.status?.session;
  if (!sess) { pill.className = "pill idle"; pill.textContent = "Idle"; $("sessionInfo").textContent = ""; return; }
  const now = (Date.now() + S.timeOffset) / 1000;
  const dur = fmtDuration((sess.ended || now) - sess.started);
  if (sess.state === "running") {
    pill.className = "pill running";
    pill.textContent = sess.mode === "live" ? `Capturing · ${dur}` : "Validating log…";
  } else if (sess.state === "done") {
    pill.className = "pill done";
    pill.textContent = sess.mode === "live" ? `Finished · ${dur}` : "Log validated";
  } else { pill.className = "pill error"; pill.textContent = "Error"; }
  $("sessionInfo").textContent = sess.mode === "live" ? sess.device : sess.source;
}

function updateSetupSummary() {
  const m = S.schema;
  const bits = [];
  if (m?.loaded) bits.push(`Schema: ${m.source_name}`);
  const prof = $("profileSel");
  if (prof.selectedOptions[0]) bits.push(`Profile: ${prof.selectedOptions[0].textContent}`);
  const dev = $("deviceSel").selectedOptions[0];
  if (dev && dev.value) bits.push(`Device: ${dev.textContent}`);
  $("setupSummary").textContent = $("setup").classList.contains("collapsed") ? bits.join("  ·  ") : "";
  const collapsed = $("setup").classList.contains("collapsed");
  $("setupToggle").classList.toggle("hidden", !collapsed && !S.status?.session);
  $("setupToggle").textContent = collapsed ? (S.status?.session?.state === "running" ? "Show setup" : "New capture / change setup") : "Hide setup";
}

function updateButtons() {
  const running = S.status?.session?.state === "running";
  const loaded = !!S.schema?.loaded;
  const dev = selectedDevice();
  const ready = dev && S.devices.some((d) => d.platform === dev.platform && d.id === dev.id && d.state === "device");
  $("startBtn").disabled = running || !loaded || !ready;
  $("startBtn").title = !loaded ? "Load an event schema first" : !ready ? "Connect a device" : "";
  for (const id of ["schemaUrl", "loadUrlBtn", "profileSel", "deviceSel", "refreshDevBtn", "optClear", "optBuffer"]) $(id).disabled = running;
  for (const id of ["schemaFile", "rulesFile", "logFile"]) {
    $(id).disabled = running || (id === "logFile" && !loaded);
    $(id).parentElement.classList.toggle("disabled", $(id).disabled);
  }
}

function switchTab(name) {
  if (location.hash.slice(1) !== name) history.replaceState(null, "", "#" + name);
  document.querySelectorAll(".tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("hidden", t.id !== "tab-" + name));
}

// ---------------------------------------------------------------------------------------
// wiring

function wire() {
  $("loadUrlBtn").onclick = async () => {
    const btn = $("loadUrlBtn");
    busy(btn, true);
    try { await api("/api/schema", { source: $("schemaUrl").value.trim() }); }
    catch (e) { toast(e.message, "bad"); }
    finally { busy(btn, false); }
  };
  $("schemaUrl").addEventListener("keydown", (e) => { if (e.key === "Enter") $("loadUrlBtn").click(); });

  $("schemaFile").onchange = async (e) => {
    const f = e.target.files[0];
    e.target.value = "";
    if (!f) return;
    try { await upload("/api/schema/upload", f); } catch (err) { toast(err.message, "bad"); }
  };

  $("profileSel").onchange = async (e) => {
    if (e.target.value === "__custom") return;
    try { await api("/api/profile", { profile: e.target.value }); } catch (err) { toast(err.message, "bad"); }
  };

  $("rulesFile").onchange = async (e) => {
    const f = e.target.files[0];
    e.target.value = "";
    if (!f) return;
    try { await upload("/api/rules/upload", f); toast("Custom rules loaded."); } catch (err) { toast(err.message, "bad"); }
  };

  $("refreshDevBtn").onclick = refreshDevices;
  $("deviceSel").onchange = () => { updateButtons(); updateSetupSummary(); };

  $("startBtn").onclick = async () => {
    const dev = selectedDevice();
    if (!dev) return;
    busy($("startBtn"), true);
    try {
      await api("/api/session/start", { platform: dev.platform, device_id: dev.id,
        clear: $("optClear").checked, from_buffer: $("optBuffer").checked });
      switchTab("feed");
    } catch (e) { toast(e.message, "bad"); updateButtons(); }
  };

  $("stopBtn").onclick = async () => {
    busy($("stopBtn"), true);
    try { await api("/api/session/stop"); toast("Report written."); }
    catch (e) { toast(e.message, "bad"); }
    finally { busy($("stopBtn"), false); }
  };

  $("logFile").onchange = async (e) => {
    const f = e.target.files[0];
    e.target.value = "";
    if (!f) return;
    try { await upload("/api/session/validate-log", f); switchTab("feed"); } catch (err) { toast(err.message, "bad"); }
  };

  $("exportBtn").onclick = async () => {
    try { await api("/api/session/export"); toast("Report written. Download it from the button on the right."); }
    catch (e) { toast(e.message, "bad"); }
  };
  $("openFolderBtn").onclick = () => api("/api/open-folder").catch((e) => toast(e.message, "bad"));

  $("setupToggle").onclick = () => { $("setup").classList.toggle("collapsed"); updateSetupSummary(); };

  document.querySelectorAll(".tabs button").forEach((b) => (b.onclick = () => switchTab(b.dataset.tab)));
  $("feedSearch").addEventListener("input", () => { delete $("feedSearch").dataset.exact; renderFeed(); renderCoverage(); });
  $("feedProblems").onchange = renderFeed;
  $("covFilter").onchange = renderCoverage;
}

wire();
if (["feed", "issues", "flows", "schema", "drift"].includes(location.hash.slice(1))) switchTab(location.hash.slice(1));
connect();
refreshDevices();
setInterval(updatePill, 1000);
setInterval(() => { if (S.status?.session?.state !== "running") refreshDevices(); }, 5000);
