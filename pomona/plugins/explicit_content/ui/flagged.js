/* Explicit content plugin, window script: the songs an import's checks flagged as maybe explicit (Apple's catalogue
   or the lyrics screen), in the review sheet, as one line: how many there are and where they stand (POST
   /api/plugin/explicit/songs reads it from the records), with Open in Activity, the album's row in Activity, where
   they are scanned, listened to and cleaned (14 Dec 2026; their tile was in Cleanup from 3 Dec). An import's Review
   (and the toast of an import that stopped for review) goes to that row while any of them waits, and once they are
   all settled checks the folder again and opens the sheet on that check: the row first, then send. When the audio
   scan is off or not set up it says so and points to Settings.
   Loaded after Pomona's own scripts and the plugin's explicit.js, and built on their helpers (api, esc, $, $$, icons, toast, poll, setView, openSettings, S, CL, XP,
   xpSentence). Words are never shown here. No inline handlers: the Content-Security-Policy allows none. */
"use strict";

const FX = {got: new Map(), asking: new Set(), what: new Map()};   // key -> {at, d}; keys being asked; key -> {folder, songs}
const FX_SETTLED = new Set(["nothing", "not_explicit", "cleaned", "kept"]);
const FX_DONE = new Set([...FX_SETTLED, "gone"]);   // nothing left to do (a song gone from the folder can't be)
const FX_SUM = [["listen", "waiting for a listen"], ["approved", "approved, clean version next"], ["scanning", "scanning"],
  ["failed", "scan stopped"], ["not_scanned", "not scanned"], ["unreadable", "can't be read now"], ["cleaned", "cleaned"],
  ["kept", "kept explicit"], ["not_explicit", "not explicit"], ["nothing", "nothing heard"], ["gone", "gone from the folder"]];
const FX_STALE = 3500;

/* The flagged songs of a review (a preview's result, or an import stopped for review): the songs whose track number an
   explicit or lyrics concern names, with their file names in the folder */
function fxFlagged(r) {
  const ns = new Set(((r && r.concerns) || []).filter(c => ["explicit", "lyrics"].includes(c.code) && c.song != null).map(c => c.song));
  return ((r && r.tracks) || []).filter(t => ns.has(t.n)).map(t => ({n: t.n, title: t.title, file: t.file}));
}

/* The block, drawn at once from the last answer (a view drawn again doesn't flicker); fxMount fills and refreshes it */
function fxBlock(r) {
  const songs = fxFlagged(r);
  if (!songs.length || !r.folder) return "";
  const key = JSON.stringify([r.folder, songs.map(s => s.file)]);
  FX.what.set(key, {folder: r.folder, songs});
  return `<div class="fx" data-fx="${esc(key)}">${fxInner(key)}</div>`;
}
function fxInner(key) {
  const {songs} = FX.what.get(key), got = FX.got.get(key), d = got && got.d;
  const many = `${songs.length} song${songs.length > 1 ? "s" : ""} the checks flagged`;
  if (!d) return `<div class="fx-hd"><b>Maybe explicit</b><span class="dim small">${many}: checking where they stand…</span></div>`;
  const list = d.songs || [], setup = d.setup || {};
  const count = new Map(); list.forEach(x => count.set(x.status, (count.get(x.status) || 0) + 1));
  const parts = FX_SUM.filter(([k]) => count.get(k)).map(([k, w]) => `${count.get(k)} ${w}`);
  const open = list.filter(x => !FX_DONE.has(x.status)).length;
  const line = `<div class="fx-hd"><b>Maybe explicit</b><span class="small ${open ? "dim" : "green"}">${many}: ${esc(parts.join(", ") || "none found")}</span></div>`;
  const note = open ? `<div class="dim small">${open === list.length ? "They are" : `${open} ${open > 1 ? "are" : "is"}`} scanned, listened to and cleaned in the album's row in Activity.</div>` : "";
  const off = open && !setup.ready ? `<div class="note amber fx-setup">${setup.on ? esc(xpSentence(setup.note || "the audio scan isn't set up")) : "The audio scan is off in Settings."} <a href="#" data-fx-act="settings">Open Settings</a></div>` : "";
  return line + note + off + `<div class="fx-acts"><button ${open ? 'class="primary" ' : ""}data-fx-act="open">Open in Activity</button></div>`;
}
function fxDraw(key) {
  $$(".fx[data-fx]").forEach(el => { if (el.dataset.fx === key) el.innerHTML = fxInner(key); });
}
async function fxAsk(key, force) {
  const w = FX.what.get(key), got = FX.got.get(key);
  if (!w || FX.asking.has(key) || (!force && got && Date.now() - got.at < FX_STALE)) return;
  FX.asking.add(key);
  try {
    const d = await api("plugin/explicit/songs", {folder: w.folder, files: w.songs.map(s => s.file)});
    FX.got.set(key, {at: Date.now(), d});
    fxDraw(key);
  } catch (e) { console.warn(e); FX.got.set(key, {at: Date.now(), d: got ? got.d : null}); } finally { FX.asking.delete(key); }
}
/* Fill every flagged-songs block under root with where its songs stand now */
function fxMount(root) { $$(".fx[data-fx]", root).forEach(el => fxAsk(el.dataset.fx)); }

document.addEventListener("click", async e => {
  const b = e.target.closest("[data-fx-act]"), box = b && b.closest(".fx[data-fx]");
  if (!b || !box) return;
  e.preventDefault();
  const key = box.dataset.fx, w = FX.what.get(key), got = FX.got.get(key), act = b.dataset.fxAct;
  if (act === "settings") return openSettings("explicit");
  if (act !== "open" || !w) return;
  const close = $("#sh-x"); if (close && box.closest("#sheet")) close.click();   // the sheet's own Close stops its timer
  XP.data = null; xfOpen(null, w.folder);
});
/* An import's Review: the album's row in Activity while any flagged song waits; once all are settled, a fresh check, then the sheet */
async function fxRoute(r, uid) {
  const songs = fxFlagged(r);
  if (!songs.length || !r.folder) return false;
  const d = await api("plugin/explicit/songs", {folder: r.folder, files: songs.map(s => s.file)});
  if ((d.songs || []).some(x => !FX_DONE.has(x.status))) { XP.data = null; xfOpen(uid, r.folder); return true; }
  await xfCheck(r.folder, r.files);
  return true;
}
/* While a block is on screen it follows the scan and the listening queue's decisions */
setInterval(() => { if (T) $$(".fx[data-fx]").forEach(el => fxAsk(el.dataset.fx)); }, 4000);
reviewBlock("explicit", {html: fxBlock, mount: fxMount, route: fxRoute});   // app.js: the review sheet, and an import's Review in Activity
