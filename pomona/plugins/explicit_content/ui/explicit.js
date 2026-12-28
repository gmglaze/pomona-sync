/* Explicit content plugin, window script: its Cleanup tool (the listening queue) and its Settings group. Loaded from
   /static/plugins/explicit/ while the plugin is on, after Pomona's own scripts, and built on their helpers (api, esc, $,
   $$, icons, toast, modal, pick, setView, S, T; cleanupUI, cleanupBody, cleanupRefresh; settingsGroup, setTog,
   setRules, setSave; jobFinished; activityPanel, openActivity, loadActivity). Its tool lives in Cleanup; what holds up
   an import (an album's tile and its listening cards) is the panel of that album's row in Activity. Its routes are /api/plugin/explicit/<name>. Words are shown only masked ("f***"); the
   lyrics and the transcript are never in anything the API sends. No inline handlers: the Content-Security-Policy
   allows none. */
"use strict";

ICONS.ear = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M6.5 9a5.5 5.5 0 1 1 11 0c0 2.6-1.6 3.8-2.7 5.1-.9 1-1.2 2.1-1.6 3.4-.5 1.6-1.8 2.5-3.3 2.5a3 3 0 0 1-2.6-1.5"/><path d="M9.5 9a2.5 2.5 0 0 1 5 0c0 1.4-1.3 2-1.3 3.2"/></svg>';
ICONS.play = '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M8 5.5v13l10.5-6.5z"/></svg>';
ICONS.stop = '<svg viewBox="0 0 24 24" fill="currentColor"><rect x="7" y="7" width="10" height="10" rx="1.5"/></svg>';

const XP = {data: null, sig: "", pcts: "", audio: new Audio(), playing: null, busy: false};
const XP_STATE = {review: ["Listen", "amber"], approved: ["Approved", "green"], failed: ["Stopped", "red"],
  needs_worker: ["Apple and lyrics only", ""], referenced: ["Scanning", "teal"], clean: ["Nothing to clean", ""], installed: ["Clean copy made", "green"],
  kept: ["Kept explicit", "green"]};
const XP_STATUS = {confirmed: ["confirmed", "red"], suspect: ["suspect", "amber"], "expected-unlocated": ["expected", "amber"], dropped: ["dropped", ""]};
const XP_TECH = {repeat_prev: "Repeat previous", donor: "Donor splice", repeat_next: "Repeat next", mute: "Mute",
  vocal_reverse: "Reverse vocal", muffle: "Muffle", duck: "Duck", fullmix_reverse: "Reverse mix"};
const XP_TECH_TITLE = {mute: "The vocal muted over the window", repeat_prev: "The vocal replaced by the one just before it",
  repeat_next: "The vocal replaced by the one just after it", donor: "The vocal replaced by the one where the music recurs",
  vocal_reverse: "The vocal reversed over the window", muffle: "The vocal muffled over the window", duck: "The vocal turned down over the window",
  fullmix_reverse: "The whole mix reversed over the window, for when the vocal can't be split off"};
const xpTime = t => { t = +t || 0; const m = Math.floor(t / 60); return `${m}:${(t - 60 * m).toFixed(2).padStart(5, "0")}`; };
const xpSentence = s => { s = String(s || "").trim(); return s ? s.charAt(0).toUpperCase() + s.slice(1) + (/[.!?]$/.test(s) ? "" : ".") : ""; };
const xpOffset = ms => ms ? `${ms > 0 ? "+" : ""}${ms} ms` : "as found";
const xpProbeUrl = (sha, file) => `/api/plugin/explicit/probe/${encodeURIComponent(sha)}/${encodeURIComponent(file)}?t=${encodeURIComponent(T)}`;

async function xpLoad() {
  const d = await api("plugin/explicit/queue");
  const sig = JSON.stringify(d);
  const changed = sig !== XP.sig;
  XP.data = d; XP.sig = sig;
  return changed;
}

/* ---------- the tool's screen, under the Cleanup view's tabs (cleanup.js mounts it) ---------- */
function renderExplicit(el) {
  if (!XP.data) {
    el.innerHTML = `<div class="empty"><span class="spin"></span></div>`;
    xpLoad().then(() => { const at = cleanupBody("explicit"); if (at) renderExplicit(at); }).catch(e => toast(e.message, "bad"));
    return;
  }
  const d = XP.data, setup = d.setup || {};
  const groups = [["To listen to", t => t.state === "review"], ["Approved, ready for clean copies", t => t.state === "approved"],
    ["Stopped or waiting for the audio scan", t => ["failed", "needs_worker", "referenced"].includes(t.state)],
    ["Done", t => ["clean", "installed", "kept"].includes(t.state)]];
  const approved = d.tracks.filter(t => t.state === "approved" && !t.archive).length;   // one in the archive is never cleaned there
  el.innerHTML = `
    <div class="xp-top">
      <div class="xp-intro"><b>Explicit words</b><span class="muted">Scan a folder; listen to each word the scan found; approve an edit or say it isn't explicit, or keep a song explicit. Clean copies go beside the originals, which are marked EXPLICIT and move to _to_delete.</span></div>
      <button id="xp-scan"><i data-i="folder"></i>Scan a folder...</button>
      <button class="primary" id="xp-clean" ${approved && setup.ready ? "" : "disabled"}><i data-i="check"></i>Make clean versions${approved ? ` (${approved})` : ""}</button>
    </div>
    <div id="xu-sec"></div>
    ${setup.ready ? "" : `<div class="note amber xp-setup">${esc(xpSentence(setup.note || "the audio scan isn't set up"))} Without it a scan checks Apple's flag and the lyrics only. <a href="#" id="xp-setup">Open Settings</a></div>`}
    ${d.tracks.length ? groups.map(([title, f]) => { const ts = d.tracks.filter(f); return ts.length ? `<h3 class="xp-group">${esc(title)} <span class="dim small">${ts.length}</span></h3>${ts.map(xpTrack).join("")}` : ""; }).join("")
      : `<div class="empty"><i data-i="ear" style="width:44px;height:44px"></i><b>Nothing scanned yet</b><span>Songs an import flags as maybe explicit show up here to scan. Or scan an album folder yourself.</span></div>`}`;
  icons(el);
  xpMarkPlaying(el);
  if (typeof xuPaint === "function") { xuPaint(); xuLoad(); }   // the albums not checked (unchecked.js)
}
/* A song a running scan is on now: how far through it, " 42%" (8 Dec 2026), or nothing; xpPcts says when they moved */
const xpKey = x => String(x || "").replace(/[\\/]+$/, "").toLowerCase();
const xpScans = () => (S.jobs || []).filter(j => j.kind === "explicit.scan" && j.state === "running" && j.progress && j.progress.item);
const xpPcts = () => xpScans().map(j => `${j.id}:${j.progress.item}:${j.progress.item_pct}`).join(",");
function xpPct(t) {
  const f = String(t.file || ""), cut = Math.max(f.lastIndexOf("/"), f.lastIndexOf("\\"));
  const j = xpScans().find(j => j.progress.item === f.slice(cut + 1) && xpKey(j.folder) === xpKey(f.slice(0, cut)));
  return j && j.progress.item_pct !== undefined ? ` ${j.progress.item_pct}%` : "";
}
function xpTrack(t) {
  const [st, col] = XP_STATE[t.state] || [t.state, ""];
  const s = t.song || {}, l = t.lyrics || {};
  const live = t.candidates.filter(c => c.action === "clean" && (c.status !== "dropped" || c.decision));
  const quiet = t.candidates.filter(c => !live.includes(c));
  const facts = [s.artist, s.version, t.language, s.apple ? `Apple: ${s.apple}` : (s.apple_note ? "no Apple match" : ""),
    l.found ? `lyrics: ${l.totals.strong} strong, ${l.totals.mild_clean} to clean, ${l.totals.mild_keep} kept` : (l.note || "")].filter(Boolean);
  return `<div class="xp-track" data-sha="${esc(t.sha)}">
    <div class="xp-hd"><b title="${esc(t.file)}">${esc(t.name)}</b><span class="chip ${col}">${esc(st)}${t.state === "referenced" ? xpPct(t) : ""}</span>${t.pending ? `<span class="chip amber">${t.pending} to listen to</span>` : ""}${xpCanKeep(t) ? (t.state === "clean" ? '<button class="xp-keep" data-act="keep" title="The scan heard nothing, but you did: no clean version; the song is marked EXPLICIT">Mark explicit</button>' : '<button class="xp-keep" data-act="keep" title="No clean version: the song stays as it is, marked EXPLICIT">Keep explicit</button>') : ""}</div>
    <div class="dim small">${facts.map(esc).join(" · ")}</div>
    ${t.note ? `<div class="note ${t.state === "failed" ? "red" : ""}">${esc(xpSentence(t.note))}</div>` : ""}
    ${t.language_note ? `<div class="dim small">${esc(xpSentence(t.language_note))}</div>` : ""}
    ${t.archive ? '<div class="note">In the archive folder: scanned there, never changed there. To clean it, copy its album to this PC and scan that copy.</div>' : ""}
    ${(l.unplaced || []).length ? `<div class="note amber">The lyrics have ${l.unplaced.map(u => `${esc(u.masked)} (stanza ${u.stanza})`).join(", ")} that the scan couldn't place in time.</div>` : ""}
    ${t.output ? `<div class="note">Clean copy: ${esc(t.output.file)}<br>Original moved to: ${esc(t.output.moved_to)}, marked EXPLICIT</div>` : ""}
    ${xpKept(t)}
    ${live.length ? `<div class="xp-words">${live.map(c => xpWord(t, c)).join("")}</div>` : ""}
    ${quiet.length ? `<details><summary>${quiet.length} more the rules dropped or your policy keeps</summary><div class="xp-words">${quiet.map(c => xpWord(t, c, true)).join("")}</div></details>` : ""}
  </div>`;
}
function xpWord(t, c, quiet) {
  const [st, col] = XP_STATUS[c.status] || [c.status, ""];
  const d = c.decision, done = ["installed", "kept"].includes(t.state);
  const offsets = [...new Set([0, ...c.probes.filter(p => p.tech === "mute").map(p => p.offset_ms)])].sort((a, b) => b - a);
  const tech = (d && d.technique) || c.technique || "mute";
  const ev = [c.status === "expected-unlocated" ? "not heard" : `${c.reads} reads`, c.p_max !== null && c.p_max !== undefined ? `p ${c.p_max}` : "",
    c.lyric === "no lyrics" ? "no lyrics" : `lyrics: ${c.lyric}`, c.vocal_share !== null && c.vocal_share !== undefined ? `vocals ${Math.round(c.vocal_share * 100)}%` : "",
    c.onset_shift_ms ? `start ${c.onset_shift_ms} ms` : ""].filter(Boolean).join(" · ");
  const probes = c.probes.map(p => `<button class="xp-play" data-act="play" data-file="${esc(p.file)}" title="${esc(xpProbeTitle(p, c))}"><i data-i="play"></i>${esc(xpProbeLabel(p, c))}${p.over ? ' <span class="chip red">loud</span>' : ""}</button>`).join("");
  const pick = c.action === "clean" && !done && c.techniques.length ? `
      <select data-pick="tech" title="Technique">${c.techniques.map(x => `<option value="${esc(x)}" ${x === tech ? "selected" : ""}>${esc(xpTechName(x, c))}</option>`).join("")}</select>
      <select data-pick="offset" title="Start">${offsets.map(o => `<option value="${o}" ${d && d.offset_ms === o ? "selected" : ""}>${esc(xpOffset(o))}</option>`).join("")}</select>
      <button data-act="approve" ${d && d.action === "approve" ? "class=on" : ""}>Approve</button>` : "";
  const decision = d ? `<span class="chip ${d.action === "approve" ? "green" : ""}">${d.action === "approve" ? `${d.by === "auto" ? "auto-approved" : "approved"}: ${esc(XP_TECH[d.technique] || d.technique)}, ${esc(xpOffset(d.offset_ms))}${d.spot_check ? ", spot-check" : ""}` : "not explicit"}</span>` : "";
  return `<div class="xp-word${quiet ? " quiet" : ""}" data-id="${esc(c.id)}">
    <div class="xp-w"><b>${esc(c.masked)}</b><span class="xp-t">${esc(xpTime(c.start))}</span><span class="chip ${col}">${esc(st)}</span>${c.action === "keep" ? '<span class="chip">kept by your policy</span>' : ""}${c.auto && c.auto.eligible && !d ? '<span class="chip teal" title="Meets the auto-approve bar">mute looks safe</span>' : ""}${decision}</div>
    <div class="dim small">${esc(c.reason)}${ev ? " · " + esc(ev) : ""}</div>
    ${probes ? `<div class="xp-probes">${probes}</div>` : ""}
    ${done ? "" : `<div class="xp-acts">${pick}${c.action === "clean" || d ? `<button data-act="not_explicit" ${d && d.action === "not_explicit" ? "class=on" : ""}>Not explicit</button>` : ""}${d ? '<button class="ghost" data-act="undo">Undo</button>' : ""}</div>`}
  </div>`;
}
/* A technique's name in the picker: the donor's place for a splice, and which one the policy suggests */
function xpTechName(x, c) {
  const name = x === "donor" && c.donor ? `Donor splice from ${xpTime(c.donor.t0)}` : (XP_TECH[x] || x);
  return x === c.technique ? `${name} (suggested)` : name;
}
/* Keep explicit, the decision on the whole song: no clean version; the mark job marks it EXPLICIT (title,
   file name, ITUNESADVISORY 1). Undo is there until it is marked. A song the scan heard nothing in can be marked
   explicit by hand as well (Mark explicit, 8 Dec 2026: a chant under the beat that no scan placed), when something
   already says it may be: its lyrics have strong words, or Apple marks it explicit. Songs nothing points at get no
   such button. */
const xpSays = t => ((((t.lyrics || {}).totals) || {}).strong || 0) > 0 || (t.song || {}).apple === "explicit";
const xpCanKeep = t => !["installed", "kept", "referenced"].includes(t.state) && !(t.song && t.song.marker === "CLEAN")
  && (t.state !== "clean" || xpSays(t));
function xpKept(t) {
  const k = t.kept; if (!k) return "";
  const what = k.was === "clean" ? "Marked explicit by you (the scan heard nothing)" : "Kept explicit";
  if (k.marked) return `<div class="note">${what}: marked EXPLICIT in its title and file name (ITUNESADVISORY 1). No clean version is made.${k.job ? ` To put its old tags back: <code>pomona restore-tags ${esc(k.job)}</code>` : ""}</div>`;
  return `<div class="note xp-kept">${what}: being marked EXPLICIT in its title and file name (Activity shows the job).
    ${t.note ? '<button data-act="keep">Try again</button>' : ""}<button class="ghost" data-act="undo_keep">Undo</button></div>`;
}
function xpConfirmKeep(t, then) {   // then: what to do once it is kept (the album tile draws itself again)
  const heard = t.state !== "clean";
  modal(`<h3>${heard ? "Keep" : "Mark"} ${esc(t.name)} explicit?</h3>
    <p>${heard ? "" : "The scan heard nothing in it, but you did. "}No clean version is made. The song stays as it is and is marked EXPLICIT: at the end of its title and its file name, with ITUNESADVISORY 1. Its old tags are kept, so they can be put back.</p>
    <div class="btns"><button id="mc">Cancel</button><button class="primary" id="mo">${heard ? "Keep" : "Mark"} explicit</button></div>`, m => {
    $("#mc", m).onclick = closeModal;
    $("#mo", m).onclick = async () => { closeModal(); await xpKeep(t.sha, "keep_explicit"); if (then) then(); };
  });
}
async function xpKeep(sha, action) {
  try {
    const view = await api("plugin/explicit/decide", {sha, action});
    if (view.job) { S.watching.add(view.job.id); poll(); }
    const i = XP.data ? XP.data.tracks.findIndex(t => t.sha === sha) : -1;
    if (i >= 0) XP.data.tracks[i] = view;
    const at = cleanupBody("explicit"); if (at) renderExplicit(at);
    xfaRedraw();
    cleanupRefresh();
  } catch (e) { toast(e.message, "bad"); }
}
function xpProbeLabel(p, c) {
  if (p.tech === "original") return "Original";
  if (p.tech === "donor_source") return c && c.donor ? `Donor at ${xpTime(c.donor.t0)}` : "Donor";
  const name = p.tech === "winchk" ? "Window" : (XP_TECH[p.tech] || p.tech);
  return p.offset_ms ? `${name} ${p.offset_ms > 0 ? "+" : ""}${p.offset_ms}` : name;
}
function xpProbeTitle(p, c) {
  const donor = c && c.donor ? ` at ${xpTime(c.donor.t0)} (${Math.round(c.donor.score * 100)}% match)` : "";
  if (p.tech === "donor") return XP_TECH_TITLE.donor + (donor || " elsewhere in the song");
  if (p.tech === "donor_source") return "The donor as it is" + donor;
  return {original: "The excerpt as it is", winchk: "The whole mix silenced over the edit window: where the edit starts and ends"}[p.tech]
    || XP_TECH_TITLE[p.tech] || "";
}
function xpMarkPlaying(root) {
  $$(".xp-play", root).forEach(b => { const on = XP.playing && b.dataset.file === XP.playing.file && b.closest(".xp-track").dataset.sha === XP.playing.sha;
    b.classList.toggle("on", !!on); const i = $("i", b); if (i) { i.dataset.i = on ? "stop" : "play"; i.innerHTML = ""; } });
  icons(root);
}
XP.audio.addEventListener("ended", () => { XP.playing = null; xpMarkPlaying($("#view")); });
XP.audio.addEventListener("error", () => { if (XP.playing) toast("That excerpt can't be played.", "bad"); XP.playing = null; xpMarkPlaying($("#view")); });

async function xpDecide(sha, id, action, row) {
  const body = {sha, id, action};
  if (action === "approve") {
    body.technique = $('[data-pick="tech"]', row).value;
    body.offset_ms = +$('[data-pick="offset"]', row).value;
  }
  try {
    const view = await api("plugin/explicit/decide", body);
    const i = XP.data.tracks.findIndex(t => t.sha === sha);
    if (i >= 0) XP.data.tracks[i] = view;
    const at = cleanupBody("explicit"); if (at) renderExplicit(at);
    xfaRedraw();
    cleanupRefresh();
  } catch (e) { toast(e.message, "bad"); }
}
document.addEventListener("click", async e => {   // in the Cleanup tab, and in an album's Activity row (.xp-zone)
  const b = e.target.closest("button, #xp-setup"); if (!b) return;
  const root = b.closest(".xp-zone") || cleanupBody("explicit"); if (!root || !root.contains(b)) return;
  if (b.id === "xp-setup") { e.preventDefault(); return openSettings("explicit"); }
  if (b.id === "xp-scan") {
    const folder = await pick("folder"); if (!folder) return;
    try { const j = await api("plugin_job", {kind: "explicit.scan", folder}); S.watching.add(j.id); toast(`${j.title}…`); poll(); } catch (err) { toast(err.message, "bad"); }
    return;
  }
  if (b.id === "xp-clean") return xpConfirmClean();
  const card = b.closest(".xp-track");
  if (card && b.dataset.act === "keep") { const t = XP.data.tracks.find(x => x.sha === card.dataset.sha); return t && (t.kept ? xpKeep(t.sha, "keep_explicit") : xpConfirmKeep(t)); }
  if (card && b.dataset.act === "undo_keep") return xpKeep(card.dataset.sha, "undo_keep");
  const row = b.closest(".xp-word"), track = b.closest(".xp-track"); if (!row || !track) return;
  const sha = track.dataset.sha, id = row.dataset.id;
  if (b.dataset.act === "play") {
    const file = b.dataset.file;
    if (XP.playing && XP.playing.sha === sha && XP.playing.file === file) { XP.audio.pause(); XP.playing = null; }
    else { XP.audio.src = xpProbeUrl(sha, file); XP.playing = {sha, file}; XP.audio.play().catch(() => {}); }
    return xpMarkPlaying(root);
  }
  if (["approve", "not_explicit", "undo"].includes(b.dataset.act)) xpDecide(sha, id, b.dataset.act, row);
});
function xpConfirmClean() {
  const n = XP.data.tracks.filter(t => t.state === "approved" && !t.archive).length;
  modal(`<h3>Make ${n} clean version${n > 1 ? "s" : ""}?</h3>
    <p>Each approved song gets a clean copy beside it, named and titled CLEAN (ITUNESADVISORY 2), with only the approved words changed. The original is marked EXPLICIT (title, file name, ITUNESADVISORY 1) and moves to a _to_delete folder; nothing is deleted, and its tags are kept so it can be put back.</p>
    <div class="btns"><button id="mc">Cancel</button><button class="primary" id="mo">Make clean versions</button></div>`, m => {
    $("#mc", m).onclick = closeModal;
    $("#mo", m).onclick = async () => { closeModal();
      try { const j = await api("plugin_job", {kind: "explicit.clean"}); S.watching.add(j.id); toast(`${j.title}…`); openActivity({plugin: "explicit"}); poll(); } catch (e) { toast(e.message, "bad"); } };
  });
}
/* While the tool is open it follows the scan: re-drawn only when something changed and nothing is being picked.
   Elsewhere its data is kept fresh while an explicit job runs (cleanup.js keeps the sidebar's count). */
setInterval(async () => {
  const open = !!cleanupBody("explicit");
  const running = ((S.status || {}).active || []).some(j => String(j.kind).startsWith("explicit."));
  if (XP.busy || !T || !(open || running)) return;
  XP.busy = true;
  try {
    const changed = await xpLoad(), at = cleanupBody("explicit"), pcts = xpPcts();   // a running scan's % too
    if (at && (changed || pcts !== XP.pcts) && !(document.activeElement && document.activeElement.tagName === "SELECT")) { XP.pcts = pcts; renderExplicit(at); }
  } catch (e) { console.warn(e); } finally { XP.busy = false; }
}, 4000);
if (T) xpLoad().catch(() => {});
/* ---------- The albums to check: a tile each (3 Dec 2026) ----------
   One tile per album whose songs an import flagged and that still waits in its folder, or whose songs you asked
   about, with its cover (from the folder: /api/imports/<uid>/art), artist, album and year, and each flagged song's
   number, title, why, where it stands and what the scan found (the words heard, masked, and how sure it was). Scan
   (the plan's Go, or a scan of the songs not scanned yet), Skip, and Listen.
   Since 14 Dec 2026 (the owner's decision of 13 Dec: what holds up an import shows in Activity) an import's tile is
   the panel of that album's row in Activity, with its songs' listening cards under it (xfaMount); the Cleanup tab
   keeps the albums you asked about from the iPod's views, and a line pointing to the rest in Activity (xfPlans). */
const XF = {sig: "", busy: false};
const XF_DONE = new Set(["nothing", "not_explicit", "cleaned", "kept", "gone"]);   // nothing left to do for the song
const XF_ST = {not_scanned: ["Not scanned", ""], scanning: ["Scanning", "teal"], failed: ["Scan stopped", "red"],
  listen: ["Words to listen to", "amber"], approved: ["Approved, clean copy next", "teal"], nothing: ["Nothing heard", "green"],
  not_explicit: ["Not explicit", "green"], cleaned: ["Cleaned", "green"], kept: ["Kept explicit", "green"],
  gone: ["Moved or gone", ""], unreadable: ["Couldn't be read", "red"]};
const XF_SCAN = new Set(["not_scanned", "failed"]);
const XF_AGAIN = new Set(["listen", "approved", "nothing", "not_explicit", "cleaned"]);   // scanned: Scan again rescans them
const XF_FOUND = new Set(["listen", "approved", "cleaned", "kept"]);   // a song the scan or you found explicit words in
/* Mark explicit on a song the scan heard nothing in (8 Dec 2026), only on an album something already says has explicit
   words: a song found so, or lyrics with strong words. An album thought clean gets no such button. Not in the archive
   folder, where Pomona changes nothing. */
const xfMarks = a => !a.archive && a.songs.some(s => XF_FOUND.has(s.status) || s.lyrics === "strong");
async function xfPlans(el, force) {
  if (XF.busy && !force) return;
  XF.busy = true;
  let d;
  try { d = await api("plugin/explicit/flagged"); } catch (e) { console.warn(e); return; } finally { XF.busy = false; }
  if (!el || !el.isConnected) return;
  const pcts = (S.jobs || []).filter(j => j.kind === "explicit.scan" && j.progress).map(j => `${j.id}:${j.progress.pct}:${j.progress.item_pct}`);
  const sig = JSON.stringify(d) + pcts.join(",");   // a running scan's % redraws its tile too
  if (!force && sig === XF.sig && el.firstChild) return;
  XF.sig = sig;
  const asked = d.albums.filter(a => a.asked), held = d.albums.length - asked.length + d.other.length;
  if (!asked.length && !held) { el.innerHTML = ""; return; }
  const hint = !d.ready ? 'The audio scan is off or not set up, so these wait. <button class="lnk" data-xf="settings">Settings</button>'
    : d.hands_off ? "They are scanned on their own as imports flag them."
    : 'Each waits for Scan. <button class="lnk" data-xf="settings">Scan them on their own</button>';
  const there = held ? `<p class="note${d.albums.some(a => !a.asked && a.songs.some(x => !XF_DONE.has(x.status))) ? " amber" : ""}">${held === 1 ? "One album an import flagged waits" : `${held} albums imports flagged wait`} in Activity, each in its row. <button class="lnk" data-xf="activity">Show them in Activity</button></p>` : "";
  el.innerHTML = `<section class="xf">${there}${asked.length ? `<h3 class="xp-group">Albums you asked about <span class="dim small">${asked.length}</span></h3>
    <p class="dim small xf-hint">${hint}</p>${asked.map(a => xfAlbum(a, d.ready)).join("")}` : ""}</section>`;
  icons(el);
  $$("[data-xf]", el).forEach(b => b.onclick = () => xfAct(el, b, d));
}
/* Open this album's row in Activity, its tile and listening cards showing (from the review sheet or the send sheet) */
function xfOpen(uid, folder) { openActivity({import: uid || null, folder: folder || null}); }
/* Review and send: the folder checked afresh (its clean versions changed it, and the check takes Apple's titles as
   this version has them), then the sheet opens on that check as for any import (app.js finished) */
async function xfCheck(folder, files) {
  const j = await api("preview", {folder, ...(files && files.length ? {files} : {})});
  S.watching.add(j.id); toast(`Checking ${String(folder).split(/[\\/]/).pop()} again before you send it…`); poll();
}
function xfAlbum(a, ready) {
  const todo = a.songs.filter(s => XF_SCAN.has(s.status)), plan = a.plan;
  const busy = a.songs.some(s => s.status === "scanning") || (plan && plan.state === "approved");
  const listen = a.songs.filter(s => s.status === "listen");
  const n = k => `${k} song${k === 1 ? "" : "s"}`;
  const done = a.songs.every(s => XF_DONE.has(s.status));
  const btns = [
    plan && plan.state === "waiting" ? `<button class="primary" data-xf="go" data-id="${esc(plan.id)}">Scan ${n(todo.length || a.songs.length)}</button><button data-xf="skip" data-id="${esc(plan.id)}">Skip</button>`
      : todo.length && ready && !busy ? `<button class="primary" data-xf="scan" data-uid="${esc(a.uid)}">${todo.some(s => s.status === "failed") ? "Scan again" : `Scan ${n(todo.length)}`}</button>` : "",
    !todo.length && ready && !busy && !(plan && plan.state === "waiting") && a.songs.some(s => XF_AGAIN.has(s.status))
      ? `<button data-xf="rescan" data-uid="${esc(a.uid)}" title="Scans the songs again with the words the scan knows now. Your decisions stay; a cleaned song gets a new clean copy only if new words need it.">Scan again</button>` : "",
    busy ? `<span class="chip teal"><span class="spin sm"></span>Scanning${xfPct(a)}</span>` : "",
    listen.length ? `<button data-xf="listen" data-sha="${esc(listen[0].sha || "")}">Listen</button>` : "",
    a.review ? `<button ${done ? 'class="primary" ' : ""}data-xf="send" data-uid="${esc(a.uid)}" title="Checks the folder again, then shows what sending changes">Review and send</button>` : "",
    a.asked && !busy ? `<button data-xf="close" data-uid="${esc(a.uid)}" title="Takes this album's tile away. What its scans found is kept.">Close</button>` : "",
  ].join("");
  const where = a.archive ? "In the archive folder: scanned there; copy the album to this PC to clean it"
    : a.asked ? (done ? "Asked by you: all settled" : "Asked by you")
    : a.review ? (done ? "Settled: ready for you to review and send" : "Stopped for review: sent when you say so")
    : (done ? "Sent: its folder is filed next" : "Sent: its folder is filed once these are settled");
  const whys = [...new Set(a.songs.map(s => xfCap(s.why)).filter(Boolean))];
  const one = whys.length === 1 ? whys[0] : "";
  const who = [a.album_artist, a.year].filter(Boolean).map(esc).join(" &middot; ");
  return `<div class="xf-alb" data-uid="${esc(a.uid)}">
    <div class="cover xf-cover"><div class="ph">${esc((a.album || "?").trim().charAt(0).toUpperCase())}</div>${xfCover(a)}</div>
    <div class="xf-main">
      <div class="xf-hd"><div class="xf-name"><b>${esc(a.album)}</b><span>${who}</span>
        <small>${n(a.songs.length)} ${a.asked ? "asked about" : `flagged${one ? `: ${esc(one.charAt(0).toLowerCase() + one.slice(1))}` : ""}`}${plan && plan.note && ["failed", "stopped"].includes(plan.state) ? ` &middot; <span class="red">${esc(plan.note)}</span>` : ""}</small>
        <small class="xf-where${done ? " green" : ""}">${where}</small></div>
        <div class="btns">${btns}</div></div>
      <div class="xf-songs">${a.songs.map(s => xfSong(s, !one && !a.asked, ready && !busy ? a.uid : "", !busy && xfMarks(a), xfSongPct(a, s))).join("")}</div>
      ${typeof xoTile === "function" ? xoTile(a) : ""}
    </div></div>`;
}
/* The running scan of this album's folder, as Activity shows it: " 42%" (8 Dec 2026), or nothing */
function xfScanOf(a) {
  const key = x => String(x || "").replace(/[\\/]+$/, "").toLowerCase();
  return (S.jobs || []).find(j => j.kind === "explicit.scan" && j.state === "running" && j.progress && key(j.folder) === key(a.folder));
}
function xfPct(a) { const j = xfScanOf(a); return j ? ` ${j.progress.pct}%` : ""; }
/* The song that scan is on now, by its file name: how far through it (8 Dec 2026: a Scan again of one song showed
   its row's Scanning with no %, the album's own chip being the only one that had it), or nothing */
function xfSongPct(a, s) {
  const j = xfScanOf(a), p = j && j.progress;
  return p && p.item && [s.now, s.file].includes(p.item) && p.item_pct !== undefined ? ` ${p.item_pct}%` : "";
}
/* An album the owner asked about from the iPod's views has its cover there; an import's comes from its folder */
function xfCover(a) {
  const src = a.asked ? (a.art ? `${artUrl(a.art)}&s=160` : "") : `/api/imports/${encodeURIComponent(a.uid)}/art?s=160&t=${encodeURIComponent(T)}`;
  return src ? `<img loading="lazy" src="${src}" data-optional alt="">` : "";
}
const XF_LYR = {strong: "Lyrics: strong words", clean: "Lyrics: clean", instrumental: "Lyrics: instrumental", not_found: "No published lyrics found"};
function xfLyrics(s) {   // what the published lyrics say, when it is known
  if (s.lyrics === "other_language")
    return `<small class="dim" title="${esc(`The lyrics are in ${s.language}; Pomona doesn't know ${s.language} words yet.`)}">Lyrics: not checked (${esc(s.language)})</small>`;
  const t = XF_LYR[s.lyrics];
  return t ? `<small class="${s.lyrics === "strong" ? "amber" : "dim"}">${esc(t)}${s.lyrics === "strong" && (s.labels || []).length ? ` (${s.labels.map(esc).join(", ")})` : ""}</small>` : "";
}
function xfSong(s, why, uid, marks, pct) {
  const [label, col] = XF_ST[s.status] || [s.status, ""];
  const heard = s.words ? `${s.words} word${s.words === 1 ? "" : "s"} heard${s.masked.length ? ` (${s.masked.map(esc).join(", ")})` : ""}`
    : s.scanned && s.status !== "scanning" ? "none heard" : "";
  const reads = s.reads ? `, heard in ${s.reads[0]} of ${s.reads[1]} reads` : "";
  const sure = s.p !== null && s.p !== undefined ? `<b class="xf-p" title="The scan's highest word probability${reads}">${Math.round(s.p * 100)}% sure</b>` : "";
  const stop = s.status === "failed" && s.note ? `<small class="red">${esc(xpSentence(s.note))}</small>` : "";
  return `<div class="xf-song"><span class="num dim">${s.n ? String(s.n).padStart(2, "0") : ""}</span>
    <span class="xf-t">${esc(s.title)}${why && s.why ? `<small class="dim">${esc(xfCap(s.why))}</small>` : ""}${xfLyrics(s)}${s.language && s.lyrics !== "other_language" ? `<small class="dim">${esc(s.language)}</small>` : ""}${stop}</span>
    <span class="xf-heard dim">${heard}${heard && sure ? " &middot; " : ""}${sure}</span>
    <span class="xf-one">${marks && s.sha && ["nothing", "not_explicit"].includes(s.status) ? `<button class="lnk" data-xf="mark" data-sha="${esc(s.sha)}" data-name="${esc(s.title)}" title="The scan heard nothing, but you did: no clean version; the song is marked EXPLICIT">Mark explicit</button>` : ""}${uid && (XF_SCAN.has(s.status) || XF_AGAIN.has(s.status)) ? `<button class="lnk" data-xf="scan1" data-uid="${esc(uid)}" data-file="${esc(s.now || s.file)}" title="Scans this song${XF_AGAIN.has(s.status) ? " again" : ""}">${XF_AGAIN.has(s.status) ? "Scan again" : "Scan"}</button>` : ""}
    <span class="chip ${col}">${s.status === "scanning" ? '<span class="spin sm"></span>' : ""}${esc(label)}${s.status === "scanning" ? pct || "" : ""}${s.status === "listen" && s.pending ? ` (${s.pending})` : ""}</span></span></div>`;
}
const xfCap = t => t ? t.charAt(0).toUpperCase() + t.slice(1) : "";
/* again: draws the tile again (its Cleanup tab, or its Activity row's panel) */
async function xfAct(el, b, d, again = () => xfPlans(el, true)) {
  const what = b.dataset.xf;
  if (what === "settings") return openSettings("explicit");
  if (what === "activity") return openActivity({plugin: "explicit"});
  if (what === "mark") return xpConfirmKeep({sha: b.dataset.sha, name: b.dataset.name, state: "clean"}, again);
  if (what === "listen") {   // the song in the listening queue below
    const row = $(`.xp-track[data-sha="${CSS.escape(b.dataset.sha)}"]`, el.closest(".xp-zone") || document);
    if (row) { row.scrollIntoView({behavior: "smooth", block: "start"}); row.classList.add("xf-flash"); setTimeout(() => row.classList.remove("xf-flash"), 1600); }
    return;
  }
  b.disabled = true;
  try {
    if (what === "go") { const r = await api("plugin_go", {plugin: "explicit", id: b.dataset.id}); (r.jobs || []).forEach(j => S.watching.add(j.id)); toast("Scanning the flagged songs: Activity shows it."); }
    else if (what === "skip") { await api("plugin_skip", {plugin: "explicit", id: b.dataset.id}); toast("Skipped."); }
    else if (what === "send") { await xfCheck(d.albums.find(x => x.uid === b.dataset.uid).folder); }
    else if (what === "scan") {
      const a = d.albums.find(x => x.uid === b.dataset.uid);
      const files = a.songs.filter(s => XF_SCAN.has(s.status)).map(s => s.now || s.file);
      const j = await api("plugin_job", {kind: "explicit.scan", folder: a.folder, files});
      S.watching.add(j.id); toast(`${j.title}…`);
    }
    else if (what === "scan1") {   // one song: scanned again if it was before (a cleaned one from its original)
      const a = d.albums.find(x => x.uid === b.dataset.uid);
      const j = await api("plugin_job", {kind: "explicit.scan", folder: a.folder, files: [b.dataset.file], rescan: true});
      S.watching.add(j.id); toast(`${j.title}…`);
    }
    else if (what === "close") { await api("plugin/explicit/close", {uid: b.dataset.uid}); }
    else if (what === "rescan") {   // a cleaned song's file now is its clean copy: the scan takes its original instead
      const a = d.albums.find(x => x.uid === b.dataset.uid);
      const files = a.songs.filter(s => XF_AGAIN.has(s.status) || XF_SCAN.has(s.status)).map(s => s.now || s.file);
      const j = await api("plugin_job", {kind: "explicit.scan", folder: a.folder, files, rescan: true});
      S.watching.add(j.id); toast(`${j.title} (again)…`);
    }
    poll();
  } catch (e) { b.disabled = false; toast(e.message, "bad"); return; }
  if (typeof PL !== "undefined") PL.at = 0;
  setTimeout(again, 500);
  if (typeof cleanupRefresh === "function") cleanupRefresh();
  if (typeof loadActivity === "function") loadActivity(true);
}

cleanupUI("explicit", {icon: "ear", render: renderExplicit, plans: xfPlans});

/* ---------- In Activity: the panel of an album's row (14 Dec 2026) ----------
   The row is this plugin's note on an import (Plugin.activity: flagged.activity). Opened, it shows the album's tile
   (Scan, Skip, Review and send) and under it the listening cards of its flagged songs (Listen, Keep explicit, approve
   an edit), so the review of an import this plugin stopped happens in that import's row. Drawn again only when what
   it shows changed, and never while an edit's choice is being made. */
const XFA = {d: null, at: 0, busy: null, sig: new WeakMap()};
async function xfaData(force) {
  if (XFA.busy) return XFA.busy;
  if (!force && XFA.d && Date.now() - XFA.at < 3000) return XFA.d;
  XFA.busy = (async () => {
    try { const [d] = await Promise.all([api("plugin/explicit/flagged"), xpLoad()]); XFA.d = d; XFA.at = Date.now(); return d; }
    finally { XFA.busy = null; }
  })();
  return XFA.busy;
}
async function xfaMount(el, force) {
  const zone = $(".xfa", el); if (!zone) return;
  let d;
  try { d = await xfaData(force); } catch (e) { zone.innerHTML = `<div class="note red">${esc(e.message)}</div>`; return; }
  if (!zone.isConnected) return;
  const uid = zone.dataset.uid, folder = xpKey(zone.dataset.folder);
  const a = d.albums.find(x => (uid && x.uid === uid) || (folder && xpKey(x.folder) === folder));
  const shas = new Set(a ? a.songs.map(x => x.sha).filter(Boolean) : []);
  const tracks = ((XP.data || {}).tracks || []).filter(t => shas.has(t.sha));
  const sig = JSON.stringify([a, tracks, d.ready, xpPcts(), a ? xfPct(a) : ""]);
  if (!force && XFA.sig.get(zone) === sig) return;
  if (zone.contains(document.activeElement) && document.activeElement.tagName === "SELECT") return;   // a choice being made
  XFA.sig.set(zone, sig);
  const listen = tracks.filter(t => t.state === "review").length;
  zone.innerHTML = a ? `${xfAlbum(a, d.ready)}${tracks.length ? `<h3 class="xp-group">${listen ? "To listen to" : "Its songs"} <span class="dim small">${listen || tracks.length}</span></h3>${tracks.map(xpTrack).join("")}` : ""}`
    : '<div class="dim small">Nothing of this album waits in Explicit content now.</div>';
  icons(zone);
  xpMarkPlaying(zone);
  $$("[data-xf]", zone).forEach(b => b.onclick = () => xfAct(zone, b, d, () => xfaMount(el, true)));
}
/* Every panel on screen, drawn again (a decision in one of its cards changed what it shows) */
function xfaRedraw() { $$('.act-panel[data-panel="explicit"]').forEach(el => xfaMount(el, true)); }
setInterval(() => {
  const els = $$('.act-panel[data-panel="explicit"]');
  if (!els.length || !T || document.visibilityState !== "visible") return;
  xfaData(true).then(() => els.forEach(el => xfaMount(el))).catch(e => console.warn(e));
}, 4000);
activityPanel("explicit", {
  html: r => `<div class="xp-zone xfa" data-uid="${esc(r.links.import || "")}" data-folder="${esc(r.links.folder || "")}"><span class="spin sm"></span></div>`,
  mount: el => xfaMount(el),
});

/* ---------- Settings: Set up audio scan and Remove (the explicit.setup and explicit.remove_worker jobs) ---------- */
/* GET /api/plugin/explicit/setup says where setup puts the worker, whose worker Settings name ("empty", "ours" or "theirs"),
   whether ffmpeg and the Python install manager are there, the models and their pages, and the last setup or removal.
   A first setup and a removal are confirmed inline first; Settings that name the user's own worker are only switched
   to Pomona's after the user says so (the server refuses it otherwise). Links open in the user's browser
   (target=_blank: pywebview hands them to it), never in the window. */
const XS = {s: null, timer: null, confirm: null, size: "", watch: null};   // watch: the job whose end refreshes the fields
const XS_SETUP = "explicit.setup", XS_REMOVE = "explicit.remove_worker";
const xsBusy = s => !!(s && s.job && ["queued", "waiting", "running"].includes(s.job.state));
const xsRemoving = s => xsBusy(s) && s.job.kind === XS_REMOVE;
const xsPlain = e => String(e || "").replace(/^[A-Za-z]+Error: /, "");
const xsLast = j => { const l = (j && j.log) || []; return l.length ? l[l.length - 1].replace(/^\d\d:\d\d:\d\d /, "") : ""; };
const xsLink = (url, text) => `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(text)}</a>`;
const xsModels = s => `The speech and separation models are downloaded from their authors' Hugging Face pages and are covered by their authors' terms: ${(s.models || []).map(m => xsLink(m.url, m.repo)).join(", ")}.`;
function xsLine(s) {
  const j = s.job, where = `<code>${esc(s.folder)}</code>`;
  if (xsBusy(s)) return `${xsRemoving(s) ? "Removing" : "Setting up"} in the background (Activity shows each step). ${esc(xpSentence(xsLast(j)))}`;
  const stopped = j && j.state === "failed" ? `The last ${j.kind === XS_REMOVE ? "removal" : "setup"} stopped: ${esc(xpSentence(xsPlain(j.error)))} ` : "";
  if (s.settings === "ours") {
    const behind = s.packages_current === false || s.script_current === false;
    return stopped + `Set up in ${where}. ${behind ? "This version of Pomona has changes for it: set up again to get them." : "Set up again checks every part and fixes what's missing."}`;
  }
  if (s.settings === "theirs") return stopped + `The fields below name your own worker${s.theirs_ok ? "" : ", but some of its files can't be found"}. Setting up makes Pomona's own in ${where}, and asks before switching to it.`;
  return stopped || `Downloads what the audio scan needs (about ${(s.download_mb / 1000).toFixed(1)} GB) and sets it up in ${where}. It runs in the background.`;
}
function xsConfirm(s) {
  if (XS.confirm === "remove") return `<div class="note amber">Remove the audio worker in <code>${esc(s.folder)}</code> (${esc(XS.size)})? The audio scan stops working until you set it up again; your music isn't touched.
    <div class="xs-acts"><button class="primary" id="xs-rm-yes">Remove it</button><button id="xs-rm-no">Keep it</button></div></div>`;
  if (XS.confirm !== "setup") return "";
  const theirs = s.settings === "theirs";
  return `<div class="note amber">Set up the audio scan in <code>${esc(s.folder)}</code>? It downloads about ${(s.download_mb / 1000).toFixed(1)} GB. ${xsModels(s)}${theirs ? " Settings switch to Pomona's own worker once it is ready; your own install stays as it is." : ""}
    <div class="xs-acts"><button class="primary" id="xs-yes">${theirs ? "Set up and switch" : "Set up"}</button><button id="xs-no">${theirs ? "Keep mine" : "Not now"}</button></div></div>`;
}
function xsMore(s) {
  const out = xsBusy(s) ? [] : [xsConfirm(s)];
  if (!s.ffmpeg) out.push(`<div class="note amber">The worker also needs ffmpeg, which isn't installed. In a terminal, run <code id="xs-cmd">${esc(s.ffmpeg_command)}</code>
    <button class="ghost" id="xs-copy">Copy</button> then press Test worker; or name its folder under ffmpeg folder below.</div>`);
  if (!s.python_manager && s.settings !== "ours") out.push(`<div class="note">Setup needs Python 3.14. With the Python install manager (from ${xsLink(s.python_url, s.python_url)}) it gets one by itself; or give the python.exe of a Python 3.14 you have:
    <input type="text" id="xs-py" placeholder="C:\\Python314\\python.exe" spellcheck="false"></div>`);
  return out.join("");
}
function xsRender(m) {
  const s = XS.s, line = $("#xs-line", m), go = $("#xs-go", m), rm = $("#xs-rm", m), more = $("#xs-more", m); if (!s || !line) return;
  line.innerHTML = xsLine(s);
  $("#xs-models", m).innerHTML = xsModels(s);
  go.disabled = xsBusy(s);
  go.textContent = xsRemoving(s) ? "Removing…" : xsBusy(s) ? "Setting up…" : s.settings === "ours" ? "Set up again" : "Set up audio scan";
  rm.classList.toggle("hidden", !s.made || xsBusy(s));
  const tok = $("#xp-token", m); if (tok) tok.placeholder = s.server_token ? "Saved. Paste a new one to replace it" : "Paste it here";
  const keep = $("#xs-py", m), typed = keep ? keep.value : "";
  more.innerHTML = xsMore(s);
  const py = $("#xs-py", m); if (py) py.value = typed;
  const on = (id, fn) => { const b = $(`#${id}`, m); if (b) b.onclick = fn; };
  on("xs-yes", () => xsStart(m, s.settings === "theirs"));
  on("xs-no", () => { XS.confirm = null; xsRender(m); });
  on("xs-rm-yes", () => xsRemove(m));
  on("xs-rm-no", () => { XS.confirm = null; xsRender(m); });
  on("xs-copy", () => navigator.clipboard.writeText(s.ffmpeg_command).then(() => toast("Copied."), () => toast("Select the command and copy it.", "bad")));
}
async function xsLoad(m) {
  try { XS.s = await api("plugin/explicit/setup"); } catch (e) { const l = $("#xs-line", m); if (l) l.textContent = e.message; return; }
  const j = XS.s.job;
  if (xsBusy(XS.s)) XS.watch = j.id;
  else if (j && j.id === XS.watch) { XS.watch = null; await xsRefreshFields(m); }   // it ended, however quickly
  xsRender(m);
}
/* A setup or removal that ends has changed Settings: the fields and the switch show the new values */
async function xsRefreshFields(m) {
  try {
    const st = (await api("settings")).settings; XP.data = null;
    [["xp-py", "explicit_python"], ["xp-script", "explicit_worker"], ["xp-models", "explicit_models"], ["xp-ffmpeg", "explicit_ffmpeg"]].forEach(([id, key]) => { const f = $(`#${id}`, m); if (f) f.value = st[key] || ""; });
    const on = $("#xp-on", m); if (on) on.checked = !!st.explicit_scan;
  } catch (e) { console.warn(e); }
}
async function xsSubmit(m, path, body, said) {
  try {
    const j = await api(path, body);
    XS.confirm = null; XS.watch = j.id; S.watching.add(j.id); toast(said); poll();
    await xsLoad(m);
  } catch (e) { toast(e.message, "bad"); }
}
function xsStart(m, replace) {
  const body = {}, py = $("#xs-py", m);
  if (py && py.value.trim()) body.python = py.value.trim();
  if (replace) body.replace = true;
  return xsSubmit(m, "plugin/explicit/setup", body, "Setting up the audio scan… Activity shows each step.");
}
const xsRemove = m => xsSubmit(m, "plugin/explicit/remove_worker", {}, "Removing the audio worker… Activity shows each step.");
function xsBind(m) {
  $("#xs-go", m).onclick = () => { if (XS.s && XS.s.settings !== "ours") { XS.confirm = "setup"; xsRender(m); } else xsStart(m, false); };
  $("#xs-rm", m).onclick = async () => {
    try { XS.size = (await api("plugin/explicit/setup?size=1")).size_text; XS.confirm = "remove"; xsRender(m); } catch (e) { toast(e.message, "bad"); }
  };
  clearInterval(XS.timer);
  XS.timer = setInterval(() => {   // while Settings is open, a running setup's or removal's line follows it
    const line = $("#xs-line", m);
    if (!line || !document.body.contains(line)) return clearInterval(XS.timer);
    if (xsBusy(XS.s)) xsLoad(m);
  }, 2000);
  xsLoad(m);
}
/* A watched setup or removal that ends (app.js's jobFinished) */
function xsFinished(j) {
  XP.data = null;
  const what = j.kind === XS_REMOVE ? "Removing" : "Setup";
  if (j.state === "failed") return toast(`${what} stopped: ${xsPlain(j.error)}`, "bad");
  if (j.state === "cancelled") return toast(j.kind === XS_REMOVE ? "Removal cancelled. What's left can be removed later." : "Setup cancelled. What was done is kept; set up again to carry on.");
  if (j.kind === XS_REMOVE) return toast("The audio worker is removed.", "ok");
  toast(j.verdict === "PASS" ? "The audio scan is set up and ready." : "Setup is done, with something left to do: Activity says what.", j.verdict === "PASS" ? "ok" : "warn");
}

/* ---------- Settings, Explicit content: the lyrics screen and the audio scan (its own group, in place of the one
   settings.js would draw from its declared settings) ---------- */
const explicitSettings = {
  html(st, auto, own) {
    // the plugin's own settings (Setting, no stored_as): Look for clean versions for sale, the stores, and where a page opens
    const mine = Object.fromEntries(((own || {}).settings || []).map(x => [x.key, x]));
    const of = {look: !mine.look || mine.look.value !== false, open_in: (mine.open_in || {}).value || "itunes",
      stores: Object.values(mine).filter(x => x.key.startsWith("store_")).map(x => [x.key, x.label, x.help, x.value !== false]),
      arrives: mine.clean_arrives || {label: "When a clean version arrives", help: "", choices: [], value: "replace"}};
    const path = (id, label, help, value, ph) => `<div class="set-row xp-path"><span>${label}<small>${help}</small><input type="text" id="${id}" value="${esc(value || "")}" placeholder="${esc(ph)}" spellcheck="false"></span></div>`;
    return `<div class="note xp-yours">Clean versions are for your own listening: made from music you own, kept on your own computer and your own iPods. Pomona has no way to share them, and it doesn't open copy-protected files. Copyright rules differ from country to country, so check what yours allows.</div>
      <h3 class="set-h">Clean versions for sale</h3>
      <label class="set-row"><span>Look for clean versions for sale<small>After an import of an album with explicit songs, look in the stores below for a clean edition of the album or clean versions of its songs, in the background. A $ button shows where one is for sale; a click opens the store's page, where you buy it. Pomona buys nothing.</small></span><input type="checkbox" data-xo="look" ${of.look ? "checked" : ""}></label>
      ${of.stores.map(([k, label, help, on]) => `<label class="set-row"><span>${esc(label)}<small>${esc(help)}</small></span><input type="checkbox" data-xo="${esc(k)}" ${on ? "checked" : ""}></label>`).join("")}
      <div class="set-row"><span>Open store pages in<small>iTunes opens Apple's link where iTunes is installed; Your browser opens Apple Music's page.</small></span>
        <select data-xo="open_in">${[["itunes", "iTunes"], ["browser", "Your browser"]].map(([v, l]) => `<option value="${v}" ${of.open_in === v ? "selected" : ""}>${l}</option>`).join("")}</select></div>
      <div class="set-row"><span>${esc(of.arrives.label)}<small>${esc(of.arrives.help)}</small></span>
        <select data-xo="clean_arrives">${(of.arrives.choices || []).map(([v, l]) => `<option value="${esc(v)}" ${(of.arrives.value || "replace") === v ? "selected" : ""}>${esc(l)}</option>`).join("")}</select></div>
      <h3 class="set-h">Audio scan</h3>
      <label class="set-row"><span>Scan the audio for explicit words<small>Off by default. Needs the audio worker: Set up audio scan gets it for you. Without it a scan checks Apple's flag and the lyrics only.</small></span><input type="checkbox" id="xp-on" ${st.explicit_scan ? "checked" : ""}></label>
      <label class="set-row"><span>Scan flagged songs on their own<small>When an import flags songs as maybe explicit, scan them in the background as soon as it does, so their results wait in Cleanup, Explicit content. Off: each scan waits there for your Go. Needs the audio scan on and set up.</small></span><input type="checkbox" id="xp-auto" ${auto ? "checked" : ""}></label>
      <div class="set-row xs-row"><span>Set up audio scan<small id="xs-line">Checking what's there…</small></span><button class="primary" id="xs-go">Set up audio scan</button><button class="hidden" id="xs-rm">Remove</button></div>
      <div id="xs-more"></div>
      <p class="xs-own" id="xs-models"></p>
      <p class="xs-own">Or set the worker up yourself (tools/explicit_worker.py says how) and name its parts here:</p>
      ${path("xp-py", "Worker's Python", "The python.exe of the worker's own install.", st.explicit_python, "C:\\PomonaWorker\\Scripts\\python.exe")}
      ${path("xp-script", "Worker script", "explicit_worker.py, wherever you keep it.", st.explicit_worker, "C:\\PomonaWorker\\explicit_worker.py")}
      ${path("xp-models", "Model folder", "Holds faster-whisper-base, faster-whisper-small and demucs.", st.explicit_models, "C:\\PomonaWorker\\models")}
      ${path("xp-ffmpeg", "ffmpeg folder", "Holds ffmpeg.exe and ffprobe.exe. Leave it empty to use the ffmpeg on PATH.", st.explicit_ffmpeg, "C:\\ffmpeg\\bin")}
      <div class="set-row"><span>Where scans run<small>This PC, or the scan service on your home server, an always-on Windows computer at home (Set up a home server, below, makes what it needs). When the server can't be reached, scans run on this PC if its worker is set up.</small></span>
        <select id="xp-where">${[["pc", "This PC"], ["server", "The home server"]].map(([v, l]) => `<option value="${v}" ${(st.explicit_where || "pc") === v ? "selected" : ""}>${l}</option>`).join("")}</select></div>
      <div id="xp-srv" class="${st.explicit_where === "server" ? "" : "hidden"}">
        <div class="set-row"><span>Set up a home server<small>Makes a folder to copy to the server. There, double-click Setup.cmd: it installs the scan service and all it needs, and takes this PC's token for the server, so nothing needs copying back. Then press Find the server.</small><small id="xp-kit-line" class="hidden xp-said"></small></span><button id="xp-kit">Make the setup folder</button><button class="hidden" id="xp-kit-show">Show it</button></div>
        <div class="set-row"><span>Find the server<small id="xp-find-line">Looks for the scan service on your home network, once its setup is done.</small></span><button id="xp-find">Find the server</button><button class="hidden primary" id="xp-find-use">Use it</button></div>
        ${path("xp-server", "Server's address", "Its name or IP address, and :port when it isn't 47811. List more than one, separated by commas, and they are tried in order: the home network's first, then one that reaches the server from away (a Meshnet address, say).", st.explicit_server, "192.168.1.20:47811, 100.64.0.20")}
        <div class="set-row xp-path"><span>Server's token<small>Made the setup folder here? Then it is saved already. Otherwise the one line of the token file on the server. It stays on this PC and is never shown again.</small><input type="password" id="xp-token" value="" placeholder="Paste it here" autocomplete="off" spellcheck="false"></span></div>
        ${path("xp-shared", "Folder the server reads itself", "Songs in it are named by their path, so nothing is uploaded (the NAS music share, as this PC names it). Any other song is uploaded for its scan.", st.explicit_shared, "M:\\Music")}
      </div>
      <div class="set-row"><span>Test the worker<small id="xp-test-line">Runs it once and lists what it found.</small></span><button id="xp-test">Test worker</button></div>`;
  },
  bind(m) {
    const save = async changes => { try { await api("settings", {settings: changes}); XP.data = null; xsLoad(m); } catch (e) { toast(e.message, "bad"); } };
    $("#xp-on", m).onchange = e => save({explicit_scan: e.target.checked});
    $$("[data-xo]", m).forEach(x => x.onchange = async () => {   // clean versions for sale: the plugin's own settings
      try { await setSave({plugins: {explicit: {settings: {[x.dataset.xo]: x.tagName === "SELECT" ? x.value : x.checked}}}}); }
      catch (err) { if (x.type === "checkbox") x.checked = !x.checked; toast(err.message, "bad"); }
    });
    // the plugin's hands-off: its plans (scans of flagged songs) go straight through
    $("#xp-auto", m).onchange = async e => {
      try { await setSave({plugins: {explicit: {hands_off: e.target.checked}}}); }
      catch (err) { e.target.checked = !e.target.checked; toast(err.message, "bad"); }
    };
    [["xp-py", "explicit_python"], ["xp-script", "explicit_worker"], ["xp-models", "explicit_models"], ["xp-ffmpeg", "explicit_ffmpeg"], ["xp-server", "explicit_server"], ["xp-shared", "explicit_shared"]].forEach(([id, key]) => {
      $(`#${id}`, m).onchange = e => save({[key]: e.target.value.trim()});
    });
    $("#xp-where", m).onchange = e => { $("#xp-srv", m).classList.toggle("hidden", e.target.value !== "server"); save({explicit_where: e.target.value}); };
    // the token is sent once and never comes back: the field only says whether one is saved (xsRender)
    $("#xp-token", m).onchange = async e => {
      try { const r = await api("plugin/explicit/server_token", {token: e.target.value.trim()}); toast(r.server_token ? "The server's token is saved." : "The server's token is removed."); XP.data = null; xsLoad(m); }
      catch (err) { toast(err.message, "bad"); }
      finally { e.target.value = ""; }
    };
    // Set up a home server (homeserver.py): the setup folder, made in Downloads, and Find the server
    let kitFolder = "", found = "";
    $("#xp-kit", m).onclick = async () => {
      const b = $("#xp-kit", m), line = $("#xp-kit-line", m);
      b.disabled = true;
      try {
        const r = await api("plugin/explicit/server_kit", {});
        kitFolder = r.folder;
        line.textContent = `Made: ${r.folder}. ${r.token_new ? "A new token for the server is saved here. " : ""}It holds this PC's token for the server until the setup there takes it, so keep it private.`;
        line.classList.remove("hidden"); $("#xp-kit-show", m).classList.remove("hidden");
        XP.data = null; xsLoad(m);
      } catch (e) { toast(e.message, "bad"); } finally { b.disabled = false; }
    };
    $("#xp-kit-show", m).onclick = () => { if (kitFolder) api("reveal", {path: kitFolder}).catch(e => toast(e.message, "bad")); };
    $("#xp-find", m).onclick = async () => {
      const b = $("#xp-find", m), line = $("#xp-find-line", m), use = $("#xp-find-use", m);
      b.disabled = true; use.classList.add("hidden"); line.textContent = "Looking on your home network…";
      try {
        const r = await api("plugin/explicit/find_server", {});
        const good = r.found.filter(f => !f.not_ours), other = r.found.filter(f => f.not_ours);
        if (r.suggested) {
          found = r.suggested;
          const now = $("#xp-server", m).value.trim();
          line.textContent = `Found the scan service at ${good[0].address} (version ${good[0].service}). ` + (now === found ? "Settings have it already." : `Use ${found} as the server's address?`);
          use.classList.toggle("hidden", now === found);
        } else if (other.length) line.textContent = `A scan service answered at ${other.map(f => f.address).join(", ")}, but it has another token: run Setup.cmd from a setup folder made here again there.`;
        else line.textContent = `No scan service answered on ${r.networks.length ? r.networks.join(", ") : "this PC's home network"}. Is the server on, and its setup done?`;
      } catch (e) { line.textContent = e.message; } finally { b.disabled = false; }
    };
    $("#xp-find-use", m).onclick = async () => {
      try {
        await api("settings", {settings: {explicit_server: found, explicit_where: "server"}});
        $("#xp-server", m).value = found; $("#xp-find-use", m).classList.add("hidden");
        $("#xp-find-line", m).textContent = `The server's address is ${found}. Test worker checks it.`;
        XP.data = null; xsLoad(m);
      } catch (e) { toast(e.message, "bad"); }
    };
    $("#xp-test", m).onclick = async () => {
      const line = $("#xp-test-line", m), b = $("#xp-test", m);
      line.textContent = "Starting the worker…"; b.disabled = true;
      try {
        const r = await api("plugin/explicit/ping", {});
        if (!r.ok) line.textContent = r.error;
        else {
          const pk = Object.entries(r.packages || {}).map(([k, v]) => `${k} ${v || "missing"}`).join(", ");
          const where = r.where === "server" ? ` on the home server (scan service ${r.service}${r.at ? `, at ${r.at}` : ""})` : r.where === "pc" ? " on this PC" : "";
          line.textContent = `${r.ready ? "Ready" : "Not ready"}${where}: Python ${r.python}; ${pk}${r.missing.length ? `. Missing: ${r.missing.join(", ")}` : ""}.${r.note ? ` ${xpSentence(r.note)}` : ""}`;
        }
      } catch (e) { line.textContent = e.message; } finally { b.disabled = false; }
    };
    xsBind(m);
  },
};
settingsGroup("explicit", {
  label: "Explicit content", section: "Plugins",
  html: ({settings: st, rules: ru, plugins: pl}) => `<h2>Explicit content</h2>
    ${setTog(ru, "lyrics", "Screen published lyrics for explicit words", "Counts only; lyrics are never stored or shown.")}
    ${explicitSettings.html(st, ((pl || []).find(x => x.id === "explicit") || {}).hands_off, (pl || []).find(x => x.id === "explicit"))}`,
  bind(el) { setRules(el); explicitSettings.bind(el); },
});
jobFinished([XS_SETUP, XS_REMOVE], xsFinished);
