/* Explicit content plugin, window script: the songs an import's checks flagged as maybe explicit (Apple's catalogue
   or the lyrics screen), in the review sheet and on History's import that needs you. Where each one stands in the
   explicit-content pipeline (POST /api/plugin/explicit/songs reads it from the records), a scan of just those songs
   (explicit.scan with their files), and the way to the listening queue (Cleanup, Explicit content). When the audio
   scan is off or not set up it says so and points to Settings instead of starting a scan that would stop short.
   Loaded after Pomona's own scripts and the plugin's explicit.js, and built on their helpers (api, esc, $, $$, icons, toast, poll, setView, openSettings, S, CL, XP,
   xpSentence). Words are never shown here. No inline handlers: the Content-Security-Policy allows none. */
"use strict";

const FX = {got: new Map(), asking: new Set(), what: new Map()};   // key -> {at, d}; keys being asked; key -> {folder, songs}
const FX_LABEL = {
  not_scanned: ["Not scanned", "amber"], scanning: ["Scanning", "teal"], failed: ["Scan stopped", "red"],
  listen: ["Waiting for a listen", "amber"], approved: ["Approved, no clean version yet", "amber"],
  nothing: ["Nothing to clean", "green"], not_explicit: ["Not explicit", "green"], cleaned: ["Clean version made", "green"],
  kept: ["Kept explicit", "green"], gone: ["Not in the folder any more", ""], unreadable: ["Can't be read now", "red"]};
const FX_SCAN = new Set(["not_scanned", "failed"]);   // the songs Scan starts on
const FX_SETTLED = new Set(["nothing", "not_explicit", "cleaned", "kept"]);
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
  const by = new Map(((d && d.songs) || []).map(s => [s.file, s]));
  const rows = songs.map(s => {
    const x = by.get(s.file), [label, col] = x ? FX_LABEL[x.status] || [x.status, ""] : ["Checking…", ""];
    const words = x && x.status === "listen" && x.pending ? ` (${x.pending} word${x.pending > 1 ? "s" : ""})` : "";
    return `<div class="fx-row"><span class="dim">${String(s.n).padStart(2, "0")}</span><span class="fx-t" title="${esc(x && x.now ? x.now : s.file)}">${esc(s.title)}</span><span class="chip ${col}" title="${esc((x && x.note) || "")}">${esc(label + words)}</span></div>`;
  }).join("");
  const list = (d && d.songs) || [], todo = list.filter(x => FX_SCAN.has(x.status)), setup = (d && d.setup) || {};
  const settled = list.filter(x => FX_SETTLED.has(x.status)).length;
  const head = `<div class="fx-hd"><b>Maybe explicit</b><span class="dim small">${songs.length} song${songs.length > 1 ? "s" : ""} the checks flagged${d ? `, ${settled} settled` : ""}</span></div>`;
  let foot = "";
  if (d && !setup.ready) {
    foot = `<div class="note amber fx-setup">${setup.on ? esc(xpSentence(setup.note || "the audio scan isn't set up")) : "The audio scan is off in Settings."} These songs can't be scanned until it is on and set up. <a href="#" data-fx-act="settings">Open Settings</a></div>`;
  }
  const n = todo.length, what = n === songs.length ? (n > 1 ? `these ${n} songs` : "this song") : `${n} song${n > 1 ? "s" : ""}`;
  const scan = d && setup.ready && n ? `<button class="primary" data-fx-act="scan" title="The songs not scanned yet, or whose scan stopped">Scan ${what}</button>` : "";
  const acts = d ? `<div class="fx-acts">${scan}<button data-fx-act="queue">Open the listening queue</button></div>` : "";
  return head + `<div class="fx-list">${rows}</div>` + foot + acts;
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
  if (act === "queue") {
    const close = $("#sh-x"); if (close && box.closest("#sheet")) close.click();   // the sheet's own Close stops its timer
    CL.tool = "explicit"; XP.data = null; return setView("cleanup");
  }
  if (act !== "scan" || !w || !got || !got.d) return;
  const files = got.d.songs.filter(x => FX_SCAN.has(x.status)).map(x => x.now || x.file);
  b.disabled = true;
  try {
    const j = await api("plugin_job", {kind: "explicit.scan", folder: w.folder, files});
    S.watching.add(j.id); toast(`${j.title}…`); poll();
    setTimeout(() => fxAsk(key, true), 600);
  } catch (err) { b.disabled = false; toast(err.message, "bad"); }
});
/* While a block is on screen it follows the scan and the listening queue's decisions */
setInterval(() => { if (T) $$(".fx[data-fx]").forEach(el => fxAsk(el.dataset.fx)); }, 4000);
reviewBlock("explicit", {html: fxBlock, mount: fxMount});   // app.js draws it in the review sheet and History
