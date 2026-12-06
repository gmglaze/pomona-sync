/* Pomona UI: the plugins' pages (pomona/plugins). Each plugin that is on has an entry in the sidebar, with a badge for
   the plans waiting for your Go, and a page (view "plugin:<id>"): what it is watching and doing, what needs you, and
   what it found, each with its plan readable on its own and Go and Skip. A plan that goes ahead shows its jobs as
   they run (Activity has their logs, History the albums they sent). Plan, then Go: decided 1 Dec 2026.

   The page stays still (2 Dec 2026): every plan is one row (its title, what it is, its state and its buttons) that
   opens to show its jobs and its steps, and stays as you left it, open or closed; each group (waiting, under way,
   done, skipped) folds away too, and a plan its plugin has a picture for (a release's cover) shows it. The page is
   drawn again only when something on it changed, and keeps its place when it is. Loaded after app.js; built on its helpers (api, esc, $, $$, icons, toast, poll, setView,
   openSettings, S).

   A plugin placed in Cleanup (Plugin.place "cleanup", 3 Dec 2026) has no sidebar entry and no page: its plans show in
   its Cleanup tab, above the tool's own screen (pluginPlans, which cleanup.js calls), and openPlugin opens that tab. */
"use strict";

ICONS.plug = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M9 3v5M15 3v5M6 8h12v3a6 6 0 0 1-12 0V8zM12 17v4"/></svg>';
ICONS.chev = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 6l6 6-6 6"/></svg>';
// open: the plans you opened; groups: the groups you folded or unfolded (by plugin and group); sig: what is drawn
// noArt: plans whose picture the plugin didn't give (not asked for again this run)
const PL = {data: null, at: 0, busy: false, navSig: "", open: new Set(), groups: {}, sig: "", noArt: new Set()};
const PL_STEP = {extract: "Extract", convert: "Convert", copy: "Copy", move: "Move", rename: "Rename", tag: "Tags", archive: "Archive", send: "Send", file: "File", note: "Note"};
const PL_STATE = {waiting: ["Waiting for your Go", "amber"], approved: ["Under way", "teal"], done: ["Done", "green"], failed: ["Stopped", "red"],
                  stopped: ["Not finished", "amber"], skipped: ["Skipped", ""]};
const PL_JOB = {queued: "queued", waiting: "waiting for the iPod", running: "running", done: "done", failed: "failed", cancelled: "cancelled", gone: "not run"};
// The groups, in page order, and whether each starts open
const PL_GROUPS = [["waiting", "Waiting for your Go", x => x.state === "waiting", true],
                   ["approved", "Under way", x => x.state === "approved", true],
                   ["finished", "Done and stopped", x => ["done", "failed", "stopped"].includes(x.state), false],
                   ["skipped", "Skipped", x => x.state === "skipped", false]];

/* The sidebar's entries, from the status poll: one per plugin that is on, but those placed in Cleanup */
function renderPluginNav(all) {
  const nav = $("#nav"); if (!nav) return;
  const list = (all || []).filter(p => p.place !== "cleanup");
  const sig = JSON.stringify(list);
  if (sig === PL.navSig) return;
  PL.navSig = sig;
  $$("a[data-plugin]", nav).forEach(a => a.remove());
  for (const p of list) {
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

const plGroupOpen = (pid, g, dflt) => (PL.groups[pid + ":" + g] ?? dflt);

/* A plan's jobs in one line while it is closed: "3 of 110 done, 1 running, 2 failed" */
function plJobCount(pr) {
  const n = pr.jobs.length; if (!n) return "";
  const c = {}; for (const j of pr.jobs) c[j.state] = (c[j.state] || 0) + 1;
  const busy = (c.running || 0) + (c.queued || 0) + (c.waiting || 0);
  const parts = [`${c.done || 0} of ${n} job${n === 1 ? "" : "s"} done`];
  if (c.running) parts.push(`${c.running} running`);
  if (c.waiting) parts.push(`${c.waiting} waiting for the iPod`);
  if (c.queued) parts.push(`${c.queued} queued`);
  if (c.failed) parts.push(`${c.failed} failed`);
  return n === 1 && !busy && !c.failed ? "" : parts.join(", ");
}
function plStep(s) {
  const where = s.src || s.dest ? `<div class="pl-where">${s.src ? `<span class="path">${esc(s.src)}</span>` : ""}${s.src && s.dest ? '<span class="dim"> to </span>' : ""}${s.dest ? `<span class="path">${esc(s.dest)}</span>` : ""}</div>` : "";
  return `<li><b class="pl-act">${esc(PL_STEP[s.action] || s.action)}</b><div>${esc(s.text)}${where}</div></li>`;
}
function plJobs(pr) {
  if (!pr.jobs.length) return "";
  return `<div class="pl-jobs">${pr.jobs.map(j => `<span class="chip ${j.state === "failed" ? "red" : j.state === "done" ? "green" : ["running", "queued", "waiting"].includes(j.state) ? "teal" : ""}">${["running"].includes(j.state) ? '<span class="spin sm"></span>' : ""}${esc(j.title)}: ${esc(PL_JOB[j.state] || j.state)}</span>`).join("")}</div>`;
}
/* The plan's picture (a release's cover), when its plugin gives one: asked for once, and left out after a miss */
function plArt(p, pr) {
  if (!pr.art || PL.noArt.has(pr.id)) return "";
  return `<img class="pl-art" alt="" loading="lazy" data-id="${esc(pr.id)}" src="/api/plugin_art?plugin=${encodeURIComponent(p.id)}&id=${encodeURIComponent(pr.id)}&t=${encodeURIComponent(T)}">`;
}
function plButtons(pr) {
  return pr.state === "waiting" ? '<button class="primary pl-go">Go</button><button class="pl-skip" title="Not now: set it aside. You can bring it back from Skipped.">Skip</button>'
    : ["failed", "stopped"].includes(pr.state) ? '<button class="pl-go">Go again</button>'
    : pr.state === "skipped" ? '<button class="pl-back" title="Back to waiting for your Go">Bring back</button>' : "";
}
function plProposal(p, pr) {
  const [label, col] = PL_STATE[pr.state] || [pr.state, ""];
  const when = pr.created ? new Date(pr.created * 1000).toLocaleString(undefined, {dateStyle: "medium", timeStyle: "short"}) : "";
  const to = pr.ipod_name ? ` · to ${esc(pr.ipod_name)}` : "";
  const how = pr.origin === "drop" ? "dropped" : "found";
  const open = PL.open.has(pr.id), jobs = plJobCount(pr);
  const busy = pr.jobs.some(j => j.state === "running");
  return `<div class="pl-prop${pr.state === "waiting" ? " att" : ""}${open ? " open" : ""}" data-id="${esc(pr.id)}">
    <div class="hd" role="button" tabindex="0" aria-expanded="${open}" title="${open ? "Close" : "Open"} the plan">
      <i data-i="chev" class="pl-chev"></i>${plArt(p, pr)}
      <div class="what"><b>${esc(pr.title)}</b><small>${esc(pr.summary)}</small>
        <span class="dim small">${esc(how)} ${esc(when)}${to}${pr.steps.length ? ` · ${pr.steps.length} step${pr.steps.length === 1 ? "" : "s"}` : ""}${jobs ? ` · ${esc(jobs)}` : ""}</span></div>
      ${["waiting", "skipped"].includes(pr.state) ? "" : `<span class="chip ${col}">${busy ? '<span class="spin sm"></span>' : ""}${esc(label)}</span>`}
      <div class="btns">${plButtons(pr)}</div></div>
    ${pr.note ? `<div class="note ${pr.state === "failed" ? "red" : ""}">${esc(pr.note)}</div>` : ""}
    ${open ? `<div class="pl-body">
      ${pr.owner_only && pr.state === "waiting" ? '<div class="dim small">Bulk work: it starts only when you press Go, even when hands-off.</div>' : ""}
      ${plJobs(pr)}
      <ol class="pl-steps" data-id="${esc(pr.id)}">${pr.steps.map(plStep).join("")}</ol></div>` : ""}</div>`;
}
function plGroup(p, [g, title, test, dflt], props) {
  const xs = props.filter(test); if (!xs.length) return "";
  const open = plGroupOpen(p.id, g, dflt);
  return `<section class="pl-group${open ? " open" : ""}" data-g="${g}">
    <h3 class="xp-group pl-gh" role="button" tabindex="0" aria-expanded="${open}"><i data-i="chev" class="pl-chev"></i>${esc(title)} <span class="dim small">${xs.length}</span></h3>
    ${open ? xs.map(x => plProposal(p, x)).join("") : ""}</section>`;
}

/* The page, drawn only when what it shows changed (the poll asks every 3 s), keeping its place and each plan's
   steps where they were scrolled to */
async function renderPlugin(el, id, again) {
  const list = await loadPlugins(!again);
  if (S.view !== "plugin:" + id) return;
  const p = (list || []).find(x => x.id === id);
  if (!p || !p.enabled) { PL.sig = ""; el.innerHTML = '<div class="empty"><b>This plugin is off</b><span>Switch it on in Settings, Plugins.</span></div>'; return; }
  $("#title").textContent = p.name;
  const sig = JSON.stringify([p, [...PL.open].sort(), PL.groups]);
  if (sig === PL.sig && $(".pl-page", el)) return;   // nothing changed: leave the page as it is
  PL.sig = sig;
  const top = el.scrollTop, inner = {};
  $$(".pl-steps", el).forEach(o => { inner[o.dataset.id] = o.scrollTop; });
  const st = p.status || {}, props = p.proposals || [];
  el.innerHTML = `<div class="pl-page"><div class="pl-top"><div class="xp-intro"><b>${esc(st.line || p.description)}</b>${st.doing ? `<span class="muted">${esc(st.doing)}</span>` : ""}${p.checking ? `<span class="muted">Checking ${p.checking} in the background.</span>` : ""}</div>
      ${props.length ? '<button id="pl-openall" title="Open every plan shown">Open all</button><button id="pl-closeall" title="Close every plan">Close all</button>' : ""}
      ${p.watches ? '<button id="pl-look"><i data-i="refresh"></i>Look now</button>' : ""}<button id="pl-set"><i data-i="gear"></i>Settings</button></div>
    ${(st.needs || []).map(n => `<div class="note amber">${esc(n)}</div>`).join("")}
    <p class="dim small">${p.hands_off ? "Hands-off: what it finds goes straight through." : "Each plan waits for your Go."}${p.claims_drops ? (p.drop_go ? " Drops of its files go straight through." : " Drops of its files show their plan first.") : ""}</p>
    ${props.length ? PL_GROUPS.map(g => plGroup(p, g, props)).join("")
      : `<div class="empty"><i data-i="plug" style="width:44px;height:44px"></i><b>Nothing found yet</b><span>${p.claims_drops ? "Drop its files on the window, or wait for it to find them." : "It shows here what it finds."}</span></div>`}</div>`;
  icons(el);
  $$(".pl-art", el).forEach(img => {
    const gone = () => { PL.noArt.add(img.dataset.id); img.remove(); };
    if (img.complete && !img.naturalWidth) gone(); else img.addEventListener("error", gone);
  });
  el.scrollTop = top;
  $$(".pl-steps", el).forEach(o => { if (inner[o.dataset.id]) o.scrollTop = inner[o.dataset.id]; });
  const redraw = () => renderPlugin($("#view"), id, true);
  $("#pl-set", el).onclick = () => openSettings("plugin:" + p.id);
  const look = $("#pl-look", el);
  if (look) look.onclick = async () => {
    look.disabled = true;
    try { const r = await api("plugin_look", {plugin: p.id}); toast(r.found ? `${p.name} found ${r.found} new thing${r.found === 1 ? "" : "s"}.` : `${p.name} found nothing new.`); }
    catch (e) { toast(e.message, "bad"); }
    renderPlugin($("#view"), id);
  };
  const all = (open) => {
    for (const [g, , test, dflt] of PL_GROUPS) {
      if (!plGroupOpen(p.id, g, dflt)) continue;   // a folded group's plans stay as they are
      props.filter(test).forEach(x => open ? PL.open.add(x.id) : PL.open.delete(x.id));
    }
    redraw();
  };
  const oa = $("#pl-openall", el), ca = $("#pl-closeall", el);
  if (oa) oa.onclick = () => all(true);
  if (ca) ca.onclick = () => all(false);
  const keys = (node, fn) => { node.onclick = fn; node.onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); fn(e); } }; };
  $$(".pl-group", el).forEach(sec => {
    const g = sec.dataset.g, dflt = PL_GROUPS.find(x => x[0] === g)[3];
    keys($(".pl-gh", sec), () => { PL.groups[p.id + ":" + g] = !plGroupOpen(p.id, g, dflt); redraw(); });
  });
  $$(".pl-prop", el).forEach(row => {
    const pid = row.dataset.id, pr = props.find(x => x.id === pid);
    keys($(".hd", row), e => {
      if (e.target.closest("button")) return;   // a button in the row does its own thing
      PL.open.has(pid) ? PL.open.delete(pid) : PL.open.add(pid); redraw();
    });
    const act = async (path, body, said, onToast) => {
      try { const r = await api(path, {plugin: p.id, id: pid, ...body}); (r.jobs || []).forEach(j => S.watching.add(j.id)); if (said) toast(said, "", onToast); poll(); }
      catch (e) { toast(e.message, "bad"); }
      renderPlugin($("#view"), id);
    };
    const go = $(".pl-go", row), skip = $(".pl-skip", row), back = $(".pl-back", row);
    if (go) go.onclick = () => { go.disabled = true; act("plugin_go", {}, `Going ahead with "${pr.title}": Activity shows each step.`); };
    if (skip) skip.onclick = () => { skip.disabled = true; act("plugin_skip", {}, `Skipped "${pr.title}". Click here to bring it back.`, () => act("plugin_skip", {undo: true}, `"${pr.title}" is waiting for your Go again.`)); };
    if (back) back.onclick = () => { back.disabled = true; act("plugin_skip", {undo: true}, `"${pr.title}" is waiting for your Go again.`); };
  });
}

/* While a plugin's page shows, it follows its plans */
setInterval(() => { if (S.view.startsWith("plugin:") && document.visibilityState === "visible" && !PL.busy) renderPlugin($("#view"), S.view.slice(7), true); }, 3000);

/* ---------- a plugin placed in Cleanup: its plans in its tab, and the way to it ---------- */
const PLC = {sig: new Map()};
/* Its plans waiting for Go, under way or stopped, each with Go and Skip (Go again once stopped); a line says whether
   they wait for Go or go straight through (its hands-off) and where to change that. Drawn again only when they
   change; force: draw now, as the tab was just drawn. */
async function pluginPlans(el, id, force) {
  // a plugin whose Cleanup screen draws its plans itself (its UI module's plans(el, force)) does so
  const tool = CL.tools.find(t => t.plugin === id), mod = tool && CL.ui[tool.ui];
  if (mod && typeof mod.plans === "function") return mod.plans(el, force);
  if (force) PLC.sig.delete(id);
  const list = await loadPlugins(force);
  if (!el || !el.isConnected) return;
  const p = (list || []).find(x => x.id === id);
  const props = p && p.enabled ? (p.proposals || []).filter(x => ["waiting", "approved", "failed", "stopped"].includes(x.state)) : [];
  const sig = JSON.stringify([props.map(x => [x.id, x.state, x.note, (x.jobs || []).map(j => j.state)]), p && p.hands_off]);
  if (PLC.sig.get(id) === sig) return;
  PLC.sig.set(id, sig);
  if (!props.length) { el.innerHTML = ""; return; }
  const has = st => props.some(x => x.state === st);
  const head = has("waiting") ? "Waiting for your Go" : has("approved") ? "Under way" : "Stopped";
  el.innerHTML = `<section class="pl-cl"><h3 class="xp-group">${head} <span class="dim small">${props.length}</span></h3>
    <p class="dim small">${p.hands_off ? "These start on their own as they are found (hands-off)." : 'Each waits for your Go. <button class="lnk plc-set">Start them on their own</button>'}</p>
    ${props.map(pr => {
      const [label, col] = PL_STATE[pr.state] || [pr.state, ""], busy = (pr.jobs || []).some(j => j.state === "running");
      return `<div class="pl-prop plc${pr.state === "waiting" ? " att" : ""}" data-id="${esc(pr.id)}"><div class="hd">
        <div class="what"><b>${esc(pr.title)}</b><small>${esc(pr.summary)}</small></div>
        ${pr.state === "waiting" ? "" : `<span class="chip ${col}">${busy ? '<span class="spin sm"></span>' : ""}${esc(label)}</span>`}
        <div class="btns">${plButtons(pr)}</div></div>${pr.note ? `<div class="note ${pr.state === "failed" ? "red" : ""}">${esc(pr.note)}</div>` : ""}</div>`;
    }).join("")}</section>`;
  icons(el);
  const set = $(".plc-set", el);
  if (set) set.onclick = () => openSettings(SET_GROUPS.has(id) ? id : "plugin:" + id);   // its own group, or the generic one
  $$(".pl-prop", el).forEach(row => {
    const pid = row.dataset.id, pr = props.find(x => x.id === pid);
    const act = async (path, body, said) => {
      try { const r = await api(path, {plugin: id, id: pid, ...body}); (r.jobs || []).forEach(j => S.watching.add(j.id)); if (said) toast(said); poll(); }
      catch (e) { toast(e.message, "bad"); }
      PL.at = 0; pluginPlans(el, id, true); if (typeof cleanupRefresh === "function") cleanupRefresh();
    };
    const go = $(".pl-go", row), skip = $(".pl-skip", row), back = $(".pl-back", row);
    if (go) go.onclick = () => { go.disabled = true; act("plugin_go", {}, `Going ahead with "${pr.title}": Activity shows it.`); };
    if (skip) skip.onclick = () => { skip.disabled = true; act("plugin_skip", {}, `Skipped "${pr.title}".`); };
    if (back) back.onclick = () => { back.disabled = true; act("plugin_skip", {undo: true}); };
  });
}
/* A plugin's place in the window: its page, or for one placed in Cleanup the tab of its tool there */
function openPlugin(pid) {
  const p = (PL.data || []).find(x => x.id === pid) || ((S.status || {}).plugins || []).find(x => x.id === pid);
  const tool = p && p.place === "cleanup" && typeof cleanupOpen === "function" ? (CL.tools.find(t => t.plugin === pid) || {}).id : null;
  if (tool) return cleanupOpen(tool);
  if (p && p.place === "cleanup") return setView("cleanup");
  setView("plugin:" + pid);
}
