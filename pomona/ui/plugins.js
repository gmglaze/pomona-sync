/* Pomona UI: the plugins' pages (pomona/plugins). Each plugin that is on has an entry in the sidebar, with a badge for
   the plans waiting for your Go, and a page (view "plugin:<id>"): what it is watching and doing, what needs you, and
   what it found, each with its plan readable on its own and Go and Skip. A plan that goes ahead shows its jobs as
   they run (Activity has their logs, History the albums they sent). Plan, then Go: decided 1 Dec 2026. Loaded after
   app.js; built on its helpers (api, esc, $, $$, icons, toast, poll, setView, openSettings, S). */
"use strict";

ICONS.plug = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M9 3v5M15 3v5M6 8h12v3a6 6 0 0 1-12 0V8zM12 17v4"/></svg>';
const PL = {data: null, at: 0, busy: false, navSig: ""};
const PL_STEP = {extract: "Extract", copy: "Copy", move: "Move", rename: "Rename", tag: "Tags", archive: "Archive", send: "Send", file: "File", note: "Note"};
const PL_STATE = {waiting: ["Waiting for your Go", "amber"], approved: ["Under way", "teal"], done: ["Done", "green"], failed: ["Stopped", "red"],
                  stopped: ["Not finished", "amber"], skipped: ["Skipped", ""]};
const PL_JOB = {queued: "queued", waiting: "waiting for the iPod", running: "running", done: "done", failed: "failed", cancelled: "cancelled", gone: "not run"};

/* The sidebar's entries, from the status poll: one per plugin that is on */
function renderPluginNav(list) {
  const nav = $("#nav"); if (!nav) return;
  const sig = JSON.stringify(list || []);
  if (sig === PL.navSig) return;
  PL.navSig = sig;
  $$("a[data-plugin]", nav).forEach(a => a.remove());
  for (const p of list || []) {
    const a = document.createElement("a");
    a.dataset.view = "plugin:" + p.id; a.dataset.plugin = p.id;
    if (S.view === a.dataset.view) a.classList.add("on");
    const n = p.waiting + (p.problem ? 1 : 0);
    a.innerHTML = `<i data-i="plug"></i>${esc(p.name)}<span class="cnt${n ? " warn" : p.busy ? " run" : ""}">${n ? n : p.busy ? '<span class="spin sm"></span>' : ""}</span>`;
    a.title = n ? `${p.waiting} plan${p.waiting === 1 ? "" : "s"} waiting for your Go${p.problem ? "; something needs a look" : ""}` : "";
    a.onclick = () => setView(a.dataset.view);
    nav.appendChild(a);
  }
  icons(nav);
  if (S.view.startsWith("plugin:") && !(list || []).some(p => "plugin:" + p.id === S.view)) setView("albums");   // switched off
}

async function loadPlugins(force) {
  if (PL.busy || (!force && PL.data && Date.now() - PL.at < 2500)) return PL.data;
  PL.busy = true;
  try { PL.data = (await api("plugins")).plugins; PL.at = Date.now(); } catch (e) { console.warn(e); }
  finally { PL.busy = false; }
  return PL.data;
}

function plStep(s) {
  const where = s.src || s.dest ? `<div class="pl-where">${s.src ? `<span class="path">${esc(s.src)}</span>` : ""}${s.src && s.dest ? '<span class="dim"> to </span>' : ""}${s.dest ? `<span class="path">${esc(s.dest)}</span>` : ""}</div>` : "";
  return `<li><b class="pl-act">${esc(PL_STEP[s.action] || s.action)}</b><div>${esc(s.text)}${where}</div></li>`;
}
function plJobs(pr) {
  if (!pr.jobs.length) return "";
  return `<div class="pl-jobs">${pr.jobs.map(j => `<span class="chip ${j.state === "failed" ? "red" : j.state === "done" ? "green" : ["running", "queued", "waiting"].includes(j.state) ? "teal" : ""}">${["running"].includes(j.state) ? '<span class="spin sm"></span>' : ""}${esc(j.title)}: ${esc(PL_JOB[j.state] || j.state)}</span>`).join("")}</div>`;
}
function plProposal(p, pr) {
  const [label, col] = PL_STATE[pr.state] || [pr.state, ""];
  const when = pr.created ? new Date(pr.created * 1000).toLocaleString(undefined, {dateStyle: "medium", timeStyle: "short"}) : "";
  const to = pr.ipod_name ? ` · to ${esc(pr.ipod_name)}` : "";
  const how = pr.origin === "drop" ? "dropped" : "found";
  const btns = pr.state === "waiting" ? '<button class="primary pl-go">Go</button><button class="pl-skip" title="Not now: set it aside. You can bring it back.">Skip</button>'
    : ["failed", "stopped"].includes(pr.state) ? '<button class="pl-go">Go again</button>'
    : pr.state === "skipped" ? '<button class="pl-back">Bring back</button>' : "";
  const open = pr.state === "waiting" || PL.open === pr.id;
  return `<div class="pl-prop${pr.state === "waiting" ? " att" : ""}" data-id="${esc(pr.id)}">
    <div class="hd"><div class="what"><b>${esc(pr.title)}</b><small>${esc(pr.summary)}</small></div>
      <span class="chip ${col}">${esc(label)}</span><span class="dim small when">${esc(how)} ${esc(when)}${to}</span></div>
    ${pr.owner_only && pr.state === "waiting" ? '<div class="dim small">Bulk work: it starts only when you press Go, even when hands-off.</div>' : ""}
    ${pr.note ? `<div class="note ${pr.state === "failed" ? "red" : ""}">${esc(pr.note)}</div>` : ""}
    ${plJobs(pr)}
    <details class="pl-plan" ${open ? "open" : ""}><summary>The plan: ${pr.steps.length} step${pr.steps.length === 1 ? "" : "s"}</summary><ol>${pr.steps.map(plStep).join("")}</ol></details>
    ${btns ? `<div class="btns">${btns}</div>` : ""}</div>`;
}

async function renderPlugin(el, id, again) {
  const list = await loadPlugins(!again);
  if (S.view !== "plugin:" + id) return;
  const p = (list || []).find(x => x.id === id);
  if (!p || !p.enabled) { el.innerHTML = '<div class="empty"><b>This plugin is off</b><span>Switch it on in Settings, Plugins.</span></div>'; return; }
  $("#title").textContent = p.name;
  const st = p.status || {}, props = p.proposals || [];
  const groups = [["Waiting for your Go", x => x.state === "waiting"], ["Under way", x => x.state === "approved"],
                  ["Done and stopped", x => ["done", "failed", "stopped"].includes(x.state)], ["Skipped", x => x.state === "skipped"]];
  el.innerHTML = `<div class="pl-top"><div class="xp-intro"><b>${esc(st.line || p.description)}</b>${st.doing ? `<span class="muted">${esc(st.doing)}</span>` : ""}${p.checking ? `<span class="muted">Checking ${p.checking} in the background.</span>` : ""}</div>
      ${p.watches ? '<button id="pl-look"><i data-i="refresh"></i>Look now</button>' : ""}<button id="pl-set"><i data-i="gear"></i>Settings</button></div>
    ${(st.needs || []).map(n => `<div class="note amber">${esc(n)}</div>`).join("")}
    <p class="dim small">${p.hands_off ? "Hands-off: what it finds goes straight through." : "Each plan waits for your Go."}${p.claims_drops ? (p.drop_go ? " Drops of its files go straight through." : " Drops of its files show their plan first.") : ""}</p>
    ${props.length ? groups.map(([t, f]) => { const xs = props.filter(f); return xs.length ? `<h3 class="xp-group">${esc(t)} <span class="dim small">${xs.length}</span></h3>${xs.map(x => plProposal(p, x)).join("")}` : ""; }).join("")
      : `<div class="empty"><i data-i="plug" style="width:44px;height:44px"></i><b>Nothing found yet</b><span>${p.claims_drops ? "Drop its files on the window, or wait for it to find them." : "It shows here what it finds."}</span></div>`}`;
  icons(el);
  $("#pl-set", el).onclick = () => openSettings("plugin:" + p.id);
  const look = $("#pl-look", el);
  if (look) look.onclick = async () => {
    look.disabled = true;
    try { const r = await api("plugin_look", {plugin: p.id}); toast(r.found ? `${p.name} found ${r.found} new thing${r.found === 1 ? "" : "s"}.` : `${p.name} found nothing new.`); }
    catch (e) { toast(e.message, "bad"); }
    renderPlugin($("#view"), id);
  };
  $$(".pl-prop", el).forEach(row => {
    const pid = row.dataset.id;
    const act = async (path, body, said) => {
      try { const pr = await api(path, {plugin: p.id, id: pid, ...body}); (pr.jobs || []).forEach(j => S.watching.add(j.id)); if (said) toast(said); poll(); }
      catch (e) { toast(e.message, "bad"); }
      renderPlugin($("#view"), id);
    };
    const go = $(".pl-go", row), skip = $(".pl-skip", row), back = $(".pl-back", row);
    if (go) go.onclick = () => { go.disabled = true; act("plugin_go", {}, "Going ahead: Activity shows each step."); };
    if (skip) skip.onclick = () => act("plugin_skip", {});
    if (back) back.onclick = () => act("plugin_skip", {undo: true});
    const sum = $(".pl-plan", row); if (sum) sum.ontoggle = () => { PL.open = sum.open ? pid : (PL.open === pid ? null : PL.open); };
  });
}

/* While a plugin's page shows, it follows its plans */
setInterval(() => { if (S.view.startsWith("plugin:") && document.visibilityState === "visible" && !PL.busy) renderPlugin($("#view"), S.view.slice(7), true); }, 3000);
