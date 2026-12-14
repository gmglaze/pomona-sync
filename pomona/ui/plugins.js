/* Pomona UI: what the plugins (pomona/plugins) share with the rest of the window. Their plans (plan, then Go: decided
   1 Dec 2026) are rows in Activity since 14 Dec 2026 (activity.js), like everything else Pomona is doing: a plan that
   converts and sends an album is that album's row through all its stages. The plugins' own pages and sidebar entries
   went (the owner's decision, 13 Dec 2026: one place); openPlugin shows Activity for one plugin, with what it says about
   itself, Look now and its Settings. A plugin placed in Cleanup (Plugin.place "cleanup", 3 Dec 2026) keeps its
   library-wide tool there, with a line pointing to its plans in Activity (pluginPlans, which cleanup.js calls).
   Loaded after app.js and activity.js; built on their helpers (api, esc, $, $$, icons, openActivity, openSettings, S). */
"use strict";

ICONS.plug = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M9 3v5M15 3v5M6 8h12v3a6 6 0 0 1-12 0V8zM12 17v4"/></svg>';
ICONS.chev = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 6l6 6-6 6"/></svg>';
// data: the plugins as GET /api/plugins gives them (asked again at most every 2.5 s)
const PL = {data: null, at: 0, busy: false};
const PL_STEP = {extract: "Extract", convert: "Convert", copy: "Copy", move: "Move", rename: "Rename", tag: "Tags", archive: "Archive", send: "Send", file: "File", note: "Note"};
const PL_STATE = {waiting: ["Waiting for your Go", "amber"], approved: ["Under way", "teal"], done: ["Done", "green"], failed: ["Stopped", "red"],
                  stopped: ["Not finished", "amber"], skipped: ["Skipped", ""]};
const PL_JOB = {queued: "queued", waiting: "waiting for the iPod", running: "running", done: "done", failed: "failed", cancelled: "cancelled", gone: "not run"};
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
/* ---------- a plugin placed in Cleanup: a line in its tab pointing to its plans in Activity ---------- */
const PLC = {sig: new Map()};
/* How many of its plans wait for your Go, run or stopped, and a link to them in Activity; force: draw now, as the tab
   was just drawn. A plugin whose Cleanup screen draws this itself (its UI module's plans(el, force)) does so. */
async function pluginPlans(el, id, force) {
  const tool = CL.tools.find(t => t.plugin === id), mod = tool && CL.ui[tool.ui];
  if (mod && typeof mod.plans === "function") return mod.plans(el, force);
  if (force) PLC.sig.delete(id);
  const list = await loadPlugins(force);
  if (!el || !el.isConnected) return;
  const p = (list || []).find(x => x.id === id);
  const props = p && p.enabled ? (p.proposals || []).filter(x => ["waiting", "approved", "failed", "stopped"].includes(x.state)) : [];
  const n = st => props.filter(x => x.state === st).length;
  const said = [n("waiting") && `${n("waiting")} waiting for your Go`, n("approved") && `${n("approved")} under way`,
                n("failed") + n("stopped") && `${n("failed") + n("stopped")} stopped`].filter(Boolean).join(", ");
  const sig = said + (p && p.hands_off);
  if (PLC.sig.get(id) === sig) return;
  PLC.sig.set(id, sig);
  if (!said) { el.innerHTML = ""; return; }
  el.innerHTML = `<p class="note${n("waiting") ? " amber" : ""}">${esc(p.name)}: ${plural(props.length, "plan")}, ${esc(said)}. <button class="lnk plc-show">Show them in Activity</button></p>`;
  $(".plc-show", el).onclick = () => openActivity({plugin: id});
}
/* A plugin's place in the window: Activity, shown for that plugin */
function openPlugin(pid) { openActivity({plugin: pid}); }
