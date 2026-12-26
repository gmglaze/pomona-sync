/* Pomona UI: talks only to the local API (token-protected). No framework, no build step. The page's
   Content-Security-Policy allows only this file's script: no inline script or on...= handlers in any markup. */
"use strict";
/* The token comes in the URL fragment (#t=...), which is never sent to the server or in a Referer. It is kept in
   memory only, and the fragment is cleared at once, so it isn't left in the address or the history. */
const T = (() => {
  const m = /(?:^#|&)t=([^&]+)/.exec(location.hash);
  if (location.hash) history.replaceState(null, "", location.pathname + location.search);
  try { return m ? decodeURIComponent(m[1]) : ""; } catch (e) { return ""; }
})();
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const mmss = ms => { const s = Math.round((ms || 0) / 1000); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };
const hrs = ms => { const m = Math.round((ms || 0) / 60000); return m >= 60 ? `${Math.floor(m / 60)} hr ${m % 60} min` : `${m} min`; };
const gb = b => (b / 1e9).toFixed(b > 1e10 ? 0 : 1) + " GB";
const size = b => b >= 1e9 ? gb(b) : Math.max(1, Math.round(b / 1e6)) + " MB";  // an album: 29 MB, not 0.0 GB
const day = iso => iso ? new Date(iso).toLocaleDateString(undefined, {day: "numeric", month: "short", year: "numeric"}) : "";

const ICONS = {
  album: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="2.5"/></svg>',
  note: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M9 18V5l11-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="17" cy="16" r="3"/></svg>',
  clock: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>',
  alert: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M12 3 2 20h20L12 3z"/><path d="M12 10v4M12 17v.5"/></svg>',
  pulse: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M3 12h4l3-7 4 14 3-7h4"/></svg>',
  refresh: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M20 11a8 8 0 1 0-2.3 5.7M20 4v7h-7"/></svg>',
  search: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>',
  plus: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 5v14M5 12h14"/></svg>',
  trash: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/></svg>',
  swap: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M4 8h13l-3-3M20 16H7l3 3"/></svg>',
  back: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M15 5 8 12l7 7"/></svg>',
  folder: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z"/></svg>',
  gear: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/></svg>',
  device: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="7" y="2" width="10" height="20" rx="2"/><path d="M11 18h2"/></svg>',
  check: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>',
  archive: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="5" rx="1"/><path d="M5 9v9a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V9M10 13h4"/></svg>',
  import: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v10M8 10.5l4 4 4-4M5 16.5V19h14v-2.5"/></svg>',
};
function icons(root = document) { $$("i[data-i]", root).forEach(i => { if (!i.innerHTML) i.innerHTML = ICONS[i.dataset.i] || ""; }); }
/* A cover marked data-optional that can't load is hidden, so the placeholder under it shows. (An error event
   doesn't bubble, but the capture phase sees it.) The iPod's cover reader waits while a job uses the iPod, and a new
   library is shown while its refresh is still finishing, so a cover asked for then is asked for again once the iPod is
   free (retryArt, from poll), up to ART_TRIES times, before it is given up (3 Dec 2026: albums just sent showed no
   cover until the view was drawn again). */
const ART_TRIES = 3, artRetry = new Set();
document.addEventListener("error", e => {
  const t = e.target; if (!(t instanceof HTMLImageElement) || !("optional" in t.dataset)) return;
  const n = +(t.dataset.tries || 0);
  if (n >= ART_TRIES) { t.remove(); return; }
  t.dataset.tries = n + 1; t.classList.add("art-wait"); artRetry.add(t);
}, true);
function retryArt() {
  for (const t of artRetry) {
    artRetry.delete(t); if (!t.isConnected) continue;
    const u = new URL(t.src, location.href); u.searchParams.set("r", t.dataset.tries);
    t.loading = "eager"; t.onload = () => t.classList.remove("art-wait"); t.src = u.toString();
  }
}
/* Ask again for the covers that failed: as soon as no job is running (the iPod just came free), else every 20 s */
function artPoll(st) {
  const busy = (st.active || []).some(j => j.state === "running");
  if (!busy && artRetry.size && (S.artBusy || Date.now() - (S.artAt || 0) > 20000)) { S.artAt = Date.now(); retryArt(); }
  S.artBusy = busy;
}

async function api(path, body) {
  const r = await fetch("/api/" + path, body === undefined ? {headers: {"X-Token": T}} :
    {method: "POST", headers: {"X-Token": T, "Content-Type": "application/json"}, body: JSON.stringify(body)});
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}

const S = {view: "albums", album: null, lib: {songs: [], albums: []}, byAlbum: new Map(), status: null, jobs: [],
           q: "", sort: "artist", songSort: {k: "album", dir: 1}, sel: new Set(), previews: [], watching: new Set(),
           lastDropTarget: null, seenDone: new Set(), libTaken: null, settings: {}, scope: {}, filters: {}};

/* ---------- data ---------- */
async function loadLibrary() {
  const lib = await api("library");
  S.lib = lib; S.libTaken = lib.taken; S.byAlbum = new Map();
  for (const s of lib.songs) { if (!S.byAlbum.has(s.album_id)) S.byAlbum.set(s.album_id, []); S.byAlbum.get(s.album_id).push(s); }
  for (const v of S.byAlbum.values()) v.sort((a, b) => (a.disc - b.disc) || (a.track - b.track));
  $("#c-albums").textContent = lib.albums.length || ""; $("#c-songs").textContent = lib.songs.length ? lib.songs.length.toLocaleString() : "";
  if (typeof cleanupRefresh === "function") cleanupRefresh();  // Cleanup's badges count covers, duplicates and flags
  for (const [, sc] of shownOf(PLUGIN_UI.scopes)) if (sc.libraryChanged) try { sc.libraryChanged(); } catch (e) { console.warn(e); }   // what is on the iPod changed
  render();
}
const artUrl = tok => String(tok || "").startsWith("/") ? tok : tok ? `/api/art/${encodeURIComponent(tok)}?t=${encodeURIComponent(T)}&d=${encodeURIComponent(S.shown || "")}` : "";  // d: each iPod's covers apart
const badge = s => s.explicit ? '<span class="e" title="Explicit">E</span>' : s.clean ? '<span class="cl" title="Clean version">C</span>' : "";
function coverHtml(tok, label, extra = "") {
  const ph = `<div class="ph">${esc((label || "?").trim().charAt(0).toUpperCase())}</div>`;
  return `<div class="cover">${ph}${tok ? `<img loading="lazy" src="${artUrl(tok)}" data-optional alt="">` : ""}${extra}</div>`;
}

/* ---------- what scripts add: Pomona's own modules, and the window scripts of the plugins switched on ----------
   A plugin's scripts and styles (Plugin.ui_scripts, ui_styles) are loaded from /static/plugins/<id>/ once the status
   poll says it is on, so the Content-Security-Policy's script-src 'self' holds and a plugin switched off loads nothing
   (its styles go when it is switched off; its scripts stay until the window is opened again, but what they added is
   used only while it is on). Besides cleanupUI (cleanup.js) and settingsGroup (settings.js), a script may add:
     reviewBlock(id, {html(review), mount(el), route(review, uid)})
                                                 a block in the review sheet that needs the owner: html
                                                 draws it from the review, mount fills it once on screen;
                                                 route, when given, may take a Review elsewhere first (openReview)
     jobFinished(kinds, fn)                      fn(job) when a watched job of one of those kinds ends
     songInfo(id, {head, cell(song), want(songs, opened)})
                                                 a column in an album's songs and in the Songs list: cell draws one
                                                 song from what the plugin has; want is told the songs drawn (opened:
                                                 an album opened, not the list scrolled) and calls redrawSongs() once
                                                 it has more to show (5 Dec 2026: Explicit content's status)
     albumInfo(id, {html(album, songs)})         (17 Dec 2026) something beside an album's name in its header, drawn from
                                                 what the plugin has (Explicit content's $ for a clean edition for sale)
     songAction(id, {label, icon, title, run(songs, album)})
                                                 a button over an album's songs and the Songs list: run gets the songs
                                                 selected (an album's: all of them when none is)
     newAlbumAction(id, {label, title, run(album)})
                                                 a button on each new album in Activity's Ready to import (album: its
                                                 path, name, album, artist)
     activityPanel(id, {html(row), mount(el, row)})
                                                 (Pomona's own plugins, 14 Dec 2026) its panel in an import's row in
                                                 Activity, for a row its activity hook asked a panel for
     activityRow(id, {icon, quiet, chips, lines, buttons, detail, foot, importNote, note, bind, act})
                                                 (Pomona's own plugins, 15 Dec 2026) what it draws on Activity's rows,
                                                 each handler optional and asked for every row (it answers for its own
                                                 by the row's plugin or state): icon(row) the picture's name in ICONS;
                                                 quiet(row) true to leave out the source label; chips(row), lines(row),
                                                 buttons(row), detail(row) (after the summary) and foot(row) (before the
                                                 folder's path), each HTML; importNote(d) HTML in an import's changes;
                                                 note(row) HTML under a group's note row; bind(el, rows, kept) after
                                                 Activity is drawn; act(row, action, say) when a button of the row's
                                                 own actions is pressed, returning true when it handled it
     viewScope(id, {title, icon, choices, shown, items, find, tile, row, hero, text, note, open, act, changed,
                    libraryChanged})
                                                 (Pomona's own plugins, 17 Dec 2026) more albums and songs in the Albums
                                                 and Songs views, shown by a switch in their header (the Archive plugin's
                                                 archive: faded tiles and rows, each with a button to import it). The
                                                 switch has three choices, in this order: the library's own (the
                                                 default), the library and the plugin's, only the plugin's; the choice is
                                                 kept for the window (localStorage, tried and caught). title and icon
                                                 (a name in ICONS) label the switch; choices is three [label, tooltip];
                                                 shown() whether the switch shows at all (the plugin on and set up:
                                                 with it false the views are exactly the library's). items("albums" |
                                                 "songs") are its rows now, plain objects like the library's own (album:
                                                 id, album, album_artist, genre, year, tracks, ms, art; song: id, title,
                                                 artist, album, album_id, track, ms, genre, year, explicit, clean, art;
                                                 an art that starts with "/" is an address), each with x set to the
                                                 plugin's id; it asks for more of them itself and calls redrawScope()
                                                 when it has them. They sort after the library's for Recently added and
                                                 Most played, and search covers them (text(album): more words an album
                                                 answers to, its songs' titles). tile(album) and row(song) return
                                                 {cls, bits}: a class for the tile or the row, and HTML for the corner of
                                                 the tile's cover or the row's last cell, usually a button with
                                                 data-xact="<plugin id>" (and any data-* it needs): a click on any
                                                 element with data-xact calls act(dataset, button) and goes no further.
                                                 kick is the line over its album page's title; find(id) is an album it has by id; open(album) is awaited before the
                                                 album's page opens (it fetches its songs, album.songs: id, title,
                                                 artist, track, ms, explicit, clean, on); hero(album) is HTML for the
                                                 page's actions. note() is HTML above the view (progress, a warning);
                                                 changed(mode) is told when the switch moves; libraryChanged() when the
                                                 iPod's library was read again.
     viewFilter(id, {title, tip, shown, album(a), song(s)})
                                                 (Pomona's own plugins, 26 Dec 2026) a toggle in the header of Albums and
                                                 Songs, "<title> (N)", that shows only the library's albums or songs it
                                                 says true for (N: how many there are; no toggle while N is 0). It works
                                                 with the search box and a scope's switch (a scope's own albums and
                                                 songs are left out while it is on) and is off again after a restart.
                                                 Call redrawFilters() when what it says true for has changed. */
const PLUGIN_UI = {blocks: new Map(), finished: [], files: new Set(), cols: new Map(), albums: new Map(), acts: new Map(), newActs: new Map(), panels: new Map(), rows: new Map(), scopes: new Map(), filters: new Map()};
const scriptPlugin = () => (document.currentScript && document.currentScript.dataset.plugin) || "";   // "" for Pomona's own
const pluginOn = id => !id || !!(S.status && (S.status.plugins || []).some(p => p.id === id));
function reviewBlock(id, b) { PLUGIN_UI.blocks.set(id, {...b, plugin: scriptPlugin()}); }
function jobFinished(kinds, fn) { PLUGIN_UI.finished.push({kinds: new Set(kinds), fn}); }
function songInfo(id, c) { PLUGIN_UI.cols.set(id, {...c, plugin: scriptPlugin()}); }
function albumInfo(id, a) { PLUGIN_UI.albums.set(id, {...a, plugin: scriptPlugin()}); }
function albumBits(a, songs) { return shownOf(PLUGIN_UI.albums).map(([, x]) => { try { return x.html(a, songs) || ""; } catch (e) { console.warn(e); return ""; } }).join(""); }
function songAction(id, a) { PLUGIN_UI.acts.set(id, {...a, plugin: scriptPlugin()}); }
function newAlbumAction(id, a) { PLUGIN_UI.newActs.set(id, {...a, plugin: scriptPlugin()}); }
/* A plugin's own panel in an Activity row it notes (ActivityNote.panel, pomona/plugins/base.py; 14 Dec 2026):
   html(row) draws it inside the opened row, mount(el, row) binds it. id is the plugin's id. */
function activityPanel(id, p) { PLUGIN_UI.panels.set(id, {...p, plugin: scriptPlugin()}); }
function activityRow(id, h) { PLUGIN_UI.rows.set(id, {...h, plugin: scriptPlugin()}); }
function viewScope(id, v) { PLUGIN_UI.scopes.set(id, {...v, plugin: scriptPlugin()}); }
function viewFilter(id, f) { PLUGIN_UI.filters.set(id, {...f, plugin: scriptPlugin()}); }
const shownOf = m => [...m.entries()].filter(([, x]) => pluginOn(x.plugin));
function songCells(s) { return shownOf(PLUGIN_UI.cols).map(([, c]) => { try { return c.cell(s) || ""; } catch (e) { console.warn(e); return ""; } }); }
function songActs(cls) {   // the plugins' buttons over a list of songs
  return shownOf(PLUGIN_UI.acts).map(([id, a]) => `<button class="${cls}" data-song-act="${esc(id)}" title="${esc(a.title || "")}">${a.icon ? `<i data-i="${esc(a.icon)}"></i>` : ""}${esc(a.label)}</button>`).join("");
}
function bindSongActs(el, songs, album) {   // songs(): the songs a button acts on now
  $$("[data-song-act]", el).forEach(b => b.onclick = async () => {
    const a = PLUGIN_UI.acts.get(b.dataset.songAct); if (!a) return;
    b.disabled = true;
    try { await a.run(songs(), album); } catch (e) { toast(e.message, "bad"); } finally { b.disabled = false; }
  });
}
function wantSongs(songs, opened) {   // tell the plugins' columns which songs are on screen
  for (const [, c] of shownOf(PLUGIN_UI.cols)) if (c.want) try { c.want(songs, opened); } catch (e) { console.warn(e); }
}
/* A plugin's column has more to show: the album or Songs view drawn again in place (selection and scroll kept) */
let redrawAt = 0;
function redrawSongs() {
  if (!["album", "songs"].includes(S.view) || Date.now() - redrawAt < 300) return;
  redrawAt = Date.now();
  if (S.view === "album") { const y = $("#view").scrollTop; renderAlbum($("#view"), true); $("#view").scrollTop = y; }
  else if (SONGS.draw) SONGS.draw();
}
function shownBlocks() { return [...PLUGIN_UI.blocks.values()].filter(b => pluginOn(b.plugin)); }
function reviewBlocks(r) {
  return shownBlocks().map(b => { try { return b.html(r) || ""; } catch (e) { console.warn(e); return ""; } }).join("");
}
function mountReviewBlocks(el) { for (const b of shownBlocks()) if (b.mount) try { b.mount(el); } catch (e) { console.warn(e); } }
/* A review the owner opens (Review on an import's row in Activity, the toast of an import that stopped for review). A
   plugin's block may take it where the work is first, returning true (Explicit content: the import's row in Activity
   while its flagged songs wait, its tile in Cleanup before 14 Dec 2026, and a fresh check once they are settled); else
   the sheet opens on the review as it was (3 Dec 2026) */
async function openReview(review, uid) {
  for (const b of shownBlocks()) {
    if (!b.route) continue;
    try { if (await b.route(review, uid)) return; } catch (e) { console.warn(e); }
  }
  openSheet(review);
}
function pluginFiles(list) {
  const on = new Set();
  for (const p of list || []) {
    for (const src of p.styles || []) {
      on.add(src);
      if (PLUGIN_UI.files.has(src)) continue;
      const l = document.createElement("link"); l.rel = "stylesheet"; l.href = src; l.dataset.plugin = p.id;
      document.head.appendChild(l); PLUGIN_UI.files.add(src);
    }
    for (const src of p.scripts || []) {
      if (PLUGIN_UI.files.has(src)) continue;
      const sc = document.createElement("script"); sc.src = src; sc.dataset.plugin = p.id; sc.async = false;
      sc.onload = () => render();   // what it added (a Cleanup tool, a Settings group) shows at once
      document.body.appendChild(sc); PLUGIN_UI.files.add(src);
    }
  }
  for (const l of $$("link[data-plugin]")) {   // a plugin switched off: its styles go
    const href = l.getAttribute("href");
    if (!on.has(href)) { l.parentNode.removeChild(l); PLUGIN_UI.files.delete(href); }
  }
}

/* ---------- status / device ---------- */
async function poll() {
  try {
    const st = await api("status"); S.status = st; renderDevice(); renderItunesBar(st); renderUpdate(st.update);
    artPoll(st);
    if (typeof renderDevices === "function") renderDevices();
    pluginFiles(st.plugins); scopeBar();
    actStatus(st);   // activity.js: Activity's badge and the quiet line under the sidebar
    const ver = $("#ver"); if (ver && st.version && ver.textContent !== "v" + st.version) ver.textContent = "v" + st.version;
    if (st.pending_paths && st.pending_paths.length) handlePaths(st.pending_paths);
    if (st.active.length || S.watching.size) {   // the jobs this window started say how they went (and a plugin reads S.jobs)
      S.jobs = await api("jobs");
      for (const j of S.jobs) if (["done", "failed", "cancelled"].includes(j.state) && S.watching.has(j.id)) { S.watching.delete(j.id); finished(j); }
    }
    if (st.shown !== S.shown) { S.shown = st.shown; await loadLibrary(); }  // another iPod shown: its own library
    else if (st.snapshot && st.snapshot.taken && st.snapshot.taken !== S.libTaken) await loadLibrary();
  } catch (e) { console.warn(e); }
}
function renderDevice() {
  const st = S.status; if (!st) return;
  const d = st.device || {}, snap = st.snapshot || {}, sp = snap.space || {}, dev = snap.device || {};
  const name = (d.connected && d.name) || dev.DeviceName || d.name || "iPod";
  let warn = "";
  if (st.itunes_running) warn = `<div class="warnline"><i data-i="alert"></i>iTunes is open: quit it before sending.</div>`;
  else if (d.trust) warn = `<div class="warnline"><i data-i="alert"></i>${esc(d.trust)}</div>`;   // plugged in, Trust not answered yet
  else if (d.error) warn = `<div class="warnline"><i data-i="alert"></i>${esc(d.error)}</div>`;
  if (st.rules_problem) warn += `<div class="warnline"><i data-i="alert"></i>Your tag rules aren't being used: ${esc(st.rules_problem)}. Fix the file, or delete it to go back to the defaults.</div>`;
  warn += healthLine(st.health);
  warn += versionsLine(st.versions);
  const used = sp.total ? Math.round(100 * (sp.total - sp.free) / sp.total) : null;
  $("#device").innerHTML = `
    <div class="row"><span class="dot ${d.connected ? (st.itunes_running ? "warn" : "on") : ""}"></span><b>${esc(name)}</b></div>
    <div class="meta">${d.connected ? (d.via === "Wi-Fi" ? "Connected over Wi-Fi" : "Connected by USB") : "Not connected"}${dev.ProductVersion ? " · iOS " + esc(dev.ProductVersion) : ""}${st.fake ? " · test mode" : ""}</div>
    ${used !== null ? `<div class="bar"><span style="width:${used}%"></span></div><div class="meta">${gb(sp.free)} free of ${gb(sp.total)}</div>` : ""}
    ${warn}${unplugLine(st, d)}`;
  icons($("#device"));
  const hl = $("#health-line"); if (hl) hl.onclick = openHealth;
  const tv = $("#trust-versions"); if (tv) tv.onclick = async e => {
    e.preventDefault();
    try { await api("trust_versions", {}); toast("Trusted: sends go ahead with these versions.", "ok"); poll(); }
    catch (err) { toast(err.message, "bad"); }
  };
  $("#snapinfo").textContent = snap.taken ? `Library read ${new Date(snap.taken).toLocaleString(undefined, {dateStyle: "medium", timeStyle: "short"})}` : "Library not read yet";
}
/* ---------- the versions the shown iPod last synced well with (pomona/devices/knowngood.py): iOS and Apple's driver
   on this PC. When either changed, sends stop before writing until the user trusts the new versions ---------- */
function versionsLine(v) {
  if (!v || !v.changes || !v.changes.length) return "";
  return `<div class="warnline"><i data-i="alert"></i><span>Changed since the last good send: ${v.changes.map(esc).join("; ")}. Sends stop before writing until you trust them. <a href="#" id="trust-versions">Trust these versions</a></span></div>`;
}
/* ---------- the iPod's health (pomona/devices/health.py): songs that can't play, found on every library read. The
   line on the iPod card opens Cleanup's Can't play tab (health.js) ---------- */
function healthLine(h) {
  if (!h || !(h.lost || h.cloud)) return "";
  const what = h.lost ? `${plural(h.lost, "song")} can't play: no audio file on the iPod` : `${plural(h.cloud, "store purchase")} never downloaded to the iPod`;
  return `<a class="warnline click" id="health-line"><i data-i="alert"></i>${what}${h.lost && h.cloud ? ` (and ${h.cloud} not downloaded)` : ""}. Look</a>`;
}
function unplugLine(st, d) {     // the shown iPod: is a job working on it, and is it safe to unplug
  const local = k => ["preview", "audit", "keep", "unzip"].includes(k) || String(k).includes(".");   // jobs that never touch the iPod (a plugin's are "<id>.<name>")
  const mine = j => !j.ipod || !st.shown || j.ipod === st.shown;   // this iPod's jobs (another iPod's are its own)
  const act = (st.active || []).filter(mine), running = act.some(j => j.state === "running" && !local(j.kind)), held = act.filter(j => j.state === "waiting").length;
  const wifi = d.via === "Wi-Fi";
  if (running) return `<div class="unplug busy"><span class="spin sm"></span>${wifi ? "Syncing over Wi-Fi: keep the iPod on this network" : "Syncing: keep the iPod plugged in"}</div>`;
  if (!d.connected) return held ? `<div class="unplug held"><span class="pausemark"></span>${held} job${held > 1 ? "s" : ""} waiting for the iPod</div>` : "";
  if (wifi) return `<div class="unplug ok"><i data-i="check"></i>Nothing syncing${held ? ` · ${held} waiting` : ""}</div>`;
  return `<div class="unplug ok"><i data-i="check"></i>Safe to unplug${held ? ` · ${held} waiting` : ""}</div>`;
}
const canSend = () => S.status && S.status.device && S.status.device.connected && !S.status.itunes_running;

/* The orange bar across the top of the window while iTunes is open and work waits for an iPod: a send can't start
   until iTunes is closed, and after buying in iTunes (a click on a $ opens it) that isn't obvious (owner, 17 Dec
   2026: the line on the iPod card was too easy to miss). It pulses gently (not with reduced motion) and goes away
   by itself once iTunes is closed. Jobs that never touch an iPod don't count. */
function renderItunesBar(st) {
  const bar = $("#itunes-bar"); if (!bar) return;
  const local = k => ["preview", "audit", "keep", "unzip"].includes(k) || String(k).includes(".");
  const held = (st.itunes_running ? st.active || [] : []).filter(j => ["waiting", "queued"].includes(j.state) && !local(j.kind));
  bar.classList.toggle("hidden", !held.length);
  if (!held.length) { bar.innerHTML = ""; return; }
  const d = st.device || {}, names = [...new Set(held.map(j => j.ipod_name).filter(Boolean))];
  const to = names.length === 1 ? names[0] : names.length ? "your iPods" : (d.name || "the iPod");
  const what = held.length === 1 ? esc(held[0].title) : `${held.length} jobs`;
  const plug = d.connected ? "" : ` Then connect ${esc(to)}.`;
  const text = `<b>Quit iTunes to send.</b> ${what} ${held.length === 1 ? "is" : "are"} waiting to go to ${esc(to)}, and Pomona can't send while iTunes is open. Let any download in iTunes finish first; the send then starts by itself.${plug}`;
  if (bar.dataset.text !== text) { bar.dataset.text = text; bar.innerHTML = `<i data-i="alert"></i><span>${text}</span>`; icons(bar); }
}

/* ---------- views ---------- */
function setView(v, album) {
  S.view = v; S.album = album || null; S.sel.clear();
  $$("#nav a").forEach(a => a.classList.toggle("on", a.dataset.view === v || (v === "album" && a.dataset.view === "albums")));
  $("#sort").classList.toggle("hidden", !["albums", "recent"].includes(v));
  $("#top .search").classList.toggle("hidden", v === "settings");   // nothing there to search
  render();
}
function render() {
  const v = S.view, el = $("#view");
  el.onscroll = null; if (VG.ro) { VG.ro.disconnect(); VG.ro = null; }   // the Albums grid's own, from the last drawing
  scopeBar(); filterBar();
  const titles = {albums: "Albums", songs: "Songs", recent: "Recently Added", activity: "Activity", cleanup: "Cleanup", settings: "Settings"};
  $("#title").textContent = v === "album" ? "" : titles[v];
  if (!T) {      // a bare address or a reload: the token was only ever in the address the app opened
    el.innerHTML = `<div class="empty"><i data-i="device" style="width:44px;height:44px"></i><b>Open Pomona from its shortcut</b>
      <span>This page was opened without its session key, so it can't reach the app. Close it and start Pomona again.</span></div>`;
    return icons(el);
  }
  if (v === "cleanup" && typeof renderCleanup === "function") return renderCleanup(el);   // cleanup.js
  if (v === "settings" && typeof renderSettings === "function") return renderSettings(el);   // settings.js
  if (v === "activity") return renderActivity();   // activity.js
  if (!S.lib.albums.length) return noLibrary(el);
  if (v === "albums" || v === "recent") return renderAlbums(el, v === "recent");
  if (v === "album") return renderAlbum(el);
  if (v === "songs") return renderSongs(el);
}
/* Before the iPod's library is read: what to do (the Cleanup tools that work from the library show it too) */
function noLibrary(el) {
  el.innerHTML = `<div class="empty"><i data-i="device" style="width:44px;height:44px"></i><b>No library yet</b>
    <span>Plug in the iPod (iTunes closed). The app reads its library automatically, or press "Read iPod again".</span></div>`;
  icons(el);
}
/* ---------- the scopes: more albums and songs a plugin adds (viewScope, above) ---------- */
const scopeList = () => shownOf(PLUGIN_UI.scopes).filter(([, v]) => { try { return !!v.shown(); } catch (e) { console.warn(e); return false; } });
function scopeMode(id) {   // 0 the library's own, 1 both, 2 only the plugin's; kept for the window
  if (S.scope[id] !== undefined) return S.scope[id];
  let n = 0;
  try { n = +localStorage.getItem("pomona.scope." + id) || 0; } catch (e) { /* storage may be refused */ }
  return S.scope[id] = n >= 0 && n <= 2 ? n : 0;
}
function setScopeMode(id, n) {
  S.scope[id] = n;
  try { localStorage.setItem("pomona.scope." + id, String(n)); } catch (e) { /* storage may be refused */ }
}
function scopeExtras(kind) {   // the plugins' albums or songs for the views as switched now
  const out = [];
  for (const [id, v] of scopeList()) if (scopeMode(id) > 0) try { out.push(...(v.items(kind) || [])); } catch (e) { console.warn(e); }
  return out;
}
const scopeOnly = () => scopeList().some(([id]) => scopeMode(id) === 2);   // the library's own are left out
const scopeNotes = () => scopeList().filter(([id]) => scopeMode(id) > 0).map(([, v]) => { try { return v.note ? v.note() || "" : ""; } catch (e) { return ""; } }).join("");
function scopeOf(x) { return x ? PLUGIN_UI.scopes.get(x.x) || null : null; }
function scopeBar() {   // the switch in the header of Albums and Songs
  const bar = $("#scope"); if (!bar) return;
  const list = ["albums", "songs"].includes(S.view) ? scopeList() : [];
  bar.classList.toggle("hidden", !list.length);
  const key = list.map(([id]) => id + ":" + scopeMode(id)).join();
  if (bar.dataset.key === key) return;
  bar.dataset.key = key;
  bar.innerHTML = list.map(([id, v]) => `<span class="scope-box" role="group" aria-label="${esc(v.title || "")}" title="${esc(v.title || "")}"><i data-i="${esc(v.icon || "")}"></i>${
    (v.choices || []).map((c, n) => `<button data-scope="${esc(id)}" data-mode="${n}" title="${esc(c[1] || "")}" aria-pressed="${scopeMode(id) === n}">${esc(c[0])}</button>`).join("")}</span>`).join("");
  icons(bar);
}
function redrawScope() {   // what a scope shows changed: the view drawn again in place (scroll kept)
  if (!["albums", "songs"].includes(S.view)) return;
  const el = $("#view"), y = el.scrollTop, body = $(".vt-body", el), y2 = body ? body.scrollTop : 0;
  render(); el.scrollTop = y;
  const b2 = $(".vt-body", el); if (b2) b2.scrollTop = y2;
}
$("#scope").addEventListener("click", e => {
  const b = e.target.closest("button[data-scope]"); if (!b) return;
  const v = PLUGIN_UI.scopes.get(b.dataset.scope), n = +b.dataset.mode;
  setScopeMode(b.dataset.scope, n); S.sel.clear();
  if (v && v.changed) try { v.changed(n); } catch (err) { console.warn(err); }
  render();
});
/* ---------- the views' filters (viewFilter, above) ---------- */
const filterCount = (f, kind) => (kind === "albums" ? S.lib.albums.filter(f.album) : S.lib.songs.filter(f.song)).length;
const filterList = kind => shownOf(PLUGIN_UI.filters).map(([id, f]) => {
  try { return !f.shown || f.shown() ? {id, f, n: filterCount(f, kind)} : null; } catch (e) { console.warn(e); return null; }
}).filter(x => x && x.n > 0);
function filtered(rows, kind) {   // the rows the filters switched on leave
  const on = filterList(kind).filter(x => S.filters[x.id]);
  return on.length ? rows.filter(r => !r.x && on.every(x => kind === "albums" ? x.f.album(r) : x.f.song(r))) : rows;
}
function filterBar() {
  const bar = $("#vfilter"); if (!bar) return;
  const list = ["albums", "songs"].includes(S.view) ? filterList(S.view) : [];
  bar.classList.toggle("hidden", !list.length);
  const key = list.map(x => `${x.id}:${x.n}:${!!S.filters[x.id]}`).join();
  if (bar.dataset.key === key) return;
  bar.dataset.key = key;
  bar.innerHTML = list.map(x => `<span class="scope-box" title="${esc(x.f.tip || "")}"><button data-vfilter="${esc(x.id)}" aria-pressed="${!!S.filters[x.id]}">${esc(x.f.title)} (${x.n.toLocaleString()})</button></span>`).join("");
}
function redrawFilters() { if (["albums", "songs"].includes(S.view)) redrawScope(); else filterBar(); }
$("#vfilter").addEventListener("click", e => {
  const b = e.target.closest("button[data-vfilter]"); if (!b) return;
  S.filters[b.dataset.vfilter] = !S.filters[b.dataset.vfilter]; S.sel.clear();
  render();
});
/* A button a scope drew (data-xact: its plugin's id): its plugin's act runs, and the click goes no further, so the tile
   or the row under it isn't opened. Seen first (capture), as the views' own handlers sit on what they draw. */
$("#view").addEventListener("click", e => {
  const b = e.target.closest("[data-xact]"); if (!b) return;
  e.stopPropagation(); e.preventDefault();
  const v = PLUGIN_UI.scopes.get(b.dataset.xact);
  if (!v || !pluginOn(v.plugin) || b.getAttribute("aria-disabled") === "true") return;
  Promise.resolve().then(() => v.act(b.dataset, b)).catch(err => toast(err.message, "bad"));
}, true);

function matches(a) {
  if (!S.q) return true;
  const q = S.q.toLowerCase();
  if ((a.album + " " + a.album_artist + " " + a.genre).toLowerCase().includes(q)) return true;
  if (a.x) { const v = scopeOf(a); return !!(v && v.text && String(v.text(a) || "").toLowerCase().includes(q)); }
  return (S.byAlbum.get(a.id) || []).some(s => (s.title + " " + s.artist).toLowerCase().includes(q));
}
function albumRows(recent) {   // the albums the Albums view lists now: filtered, sorted (the scopes' after the library's for added and plays)
  const k = recent ? "added" : S.sort;
  const own = !recent && scopeOnly() ? [] : S.lib.albums;
  let rows = (recent ? own : own.concat(scopeExtras("albums"))).filter(matches);
  if (!recent) rows = filtered(rows, "albums");
  const cmp = {artist: (a, b) => a.album_artist.localeCompare(b.album_artist) || a.album.localeCompare(b.album),
               album: (a, b) => a.album.localeCompare(b.album), added: (a, b) => (b.added || "").localeCompare(a.added || ""),
               plays: (a, b) => b.plays - a.plays}[k];
  const after = k === "added" || k === "plays";
  rows = rows.slice().sort((a, b) => after && !!a.x !== !!b.x ? (a.x ? 1 : -1) : cmp(a, b));
  return recent ? rows.slice(0, 60) : rows;
}
function tileHtml(a, recent) {
  const v = scopeOf(a), t = (v && v.tile && v.tile(a)) || {};
  const extra = a.missing_art ? `<span class="badge">${a.missing_art} without cover</span>` : t.bits || "";
  return `<div class="alb${a.x ? " xtra" : ""}${t.cls ? " " + esc(t.cls) : ""}" data-id="${esc(a.id)}">${coverHtml(a.art, a.album, extra)}
      <div class="t" title="${esc(a.album)}"><span>${esc(a.album)}</span>${a.explicit ? '<span class="e" title="Has explicit songs">E</span>' : ""}</div><div class="a">${esc(a.album_artist)}${recent && a.added ? " · " + day(a.added) : ""}</div></div>`;
}
/* The Albums grid draws only the rows of tiles on screen (with the archive, about 4,000 tiles): the grid keeps its
   own columns (CSS auto-fill), the columns are counted the same way here, a row's height is the tile's (the cover is
   square) plus its text, measured from the first tile drawn, and the rows around the view are put in place with a
   translate. Drawn again on scroll and when the window's width changes. */
const VG = {ro: null, GAP_X: 18, GAP_Y: 22, MIN: 168, TEXT: 46};
function renderAlbums(el, recent) {
  const rows = albumRows(recent), note = recent ? "" : scopeNotes();
  if (!rows.length) {
    el.innerHTML = note + `<div class="empty"><b>${S.q ? `Nothing matches "${esc(S.q)}"` : "Nothing to show"}</b></div>`;
    return;
  }
  el.innerHTML = `${note}<div class="vgrid"><div class="grid"></div></div>`;
  const wrap = $(".vgrid", el), grid = $(".grid", wrap);
  let cols = 1, stride = 1, from = -1, to = -1;
  const layout = () => {
    const w = wrap.clientWidth;
    cols = Math.max(1, Math.floor((w + VG.GAP_X) / (VG.MIN + VG.GAP_X)));
    stride = (w - (cols - 1) * VG.GAP_X) / cols + VG.TEXT + VG.GAP_Y;
    wrap.style.height = Math.max(0, Math.ceil(rows.length / cols) * stride - VG.GAP_Y) + "px";
  };
  const draw = (force) => {
    const top = el.getBoundingClientRect().top - wrap.getBoundingClientRect().top;   // how far the grid is scrolled up
    const nrows = Math.ceil(rows.length / cols);
    const r0 = Math.max(0, Math.floor(top / stride) - 2), r1 = Math.min(nrows, Math.ceil((top + el.clientHeight) / stride) + 2);
    if (!force && r0 === from && r1 === to) return;
    from = r0; to = r1;
    grid.style.transform = `translateY(${r0 * stride}px)`;
    grid.innerHTML = rows.slice(r0 * cols, r1 * cols).map(a => tileHtml(a, recent)).join("");
    icons(grid);
    const t = grid.firstElementChild, c = t && $(".cover", t);   // the text under a cover, as drawn
    if (c && Math.abs(t.offsetHeight - c.offsetHeight - VG.TEXT) > 1 && t.offsetHeight) { VG.TEXT = t.offsetHeight - c.offsetHeight; layout(); draw(true); }
  };
  let queued = false;
  el.onscroll = () => { if (!queued) { queued = true; requestAnimationFrame(() => { queued = false; draw(); }); } };
  if (window.ResizeObserver) { VG.ro = new ResizeObserver(() => { layout(); draw(true); }); VG.ro.observe(wrap); }
  layout(); draw(true);
  grid.onclick = async e => {
    const n = e.target.closest(".alb"); if (!n) return;
    const a = rows.find(x => x.id === n.dataset.id), v = scopeOf(a);
    if (v && v.open) { try { await v.open(a); } catch (err) { return toast(err.message, "bad"); } }
    setView("album", n.dataset.id);
  };
}
/* An album a scope adds: its page, its songs faded each with its own button (the scope's row), nothing that changes
   the iPod's own album */
function renderScopeAlbum(el, a, v) {
  const ts = a.songs || [];
  el.innerHTML = `
    <button class="ghost" id="back" style="margin:-8px 0 12px -8px"><i data-i="back"></i>Albums</button>
    <div class="hero xtra">${coverHtml(a.art, a.album)}
      <div><div class="kick">${esc(v.kick || "Album")}</div><h2>${esc(a.album)}${a.explicit ? ' <span class="e" title="Has explicit songs">E</span>' : ""}</h2><div class="by">${esc(a.album_artist)}</div>
        <div class="facts">${[a.genre, a.year || "", a.tracks ? `${a.tracks} songs` : "", a.ms ? hrs(a.ms) : "", a.size ? size(a.size) : ""].filter(Boolean).map(esc).join(" · ")}</div>
        <div class="actions">${v.hero ? v.hero(a) || "" : ""}</div></div></div>
    <table class="tracks"><thead><tr><th>#</th><th>Title</th><th>Artist</th><th style="text-align:right">Time</th><th></th></tr></thead>
    <tbody>${ts.map(s => { const t = (!s.on && v.row && v.row({...s, album_id: a.id, folder: a.folder, x: a.x})) || {};
      return `<tr class="${s.on ? "" : "xtra "}${esc(t.cls || "")}" data-id="${esc(s.id)}"><td class="n">${s.track || ""}</td>
      <td><span class="tcell"><span class="tt">${esc(s.title)}</span>${badge(s)}</span></td><td class="muted">${esc(s.artist)}</td>
      <td class="time">${mmss(s.ms)}</td><td style="text-align:right;white-space:nowrap">${s.on ? '<span class="chip">on the iPod</span>' : t.bits || ""}</td></tr>`; }).join("")}</tbody></table>`;
  icons(el);
  $("#back").onclick = () => setView("albums");
}
function renderAlbum(el, again) {
  const a = S.lib.albums.find(x => x.id === S.album) || scopeList().map(([, v]) => v.find && v.find(S.album)).find(Boolean);
  if (a && a.x && scopeOf(a)) return renderScopeAlbum(el, a, scopeOf(a));
  if (!a) return setView("albums");
  const ts = S.byAlbum.get(a.id) || [];
  const heads = shownOf(PLUGIN_UI.cols).map(([, c]) => `<th>${esc(c.head)}</th>`).join("");
  el.innerHTML = `
    <button class="ghost" id="back" style="margin:-8px 0 12px -8px"><i data-i="back"></i>Albums</button>
    <div class="hero">${coverHtml(a.art, a.album)}
      <div><div class="kick">Album on the iPod</div><h2>${esc(a.album)}${a.explicit ? ' <span class="e" title="Has explicit songs">E</span>' : ""}${albumBits(a, ts)}</h2><div class="by">${esc(a.album_artist)}</div>
        <div class="facts">${[a.genre, a.year, `${a.tracks} songs`, hrs(a.ms), size(a.size), a.added ? "added " + day(a.added) : ""].filter(Boolean).map(esc).join(" · ")}</div>
        <div class="sum">${a.missing_art ? `<span class="chip amber">${a.missing_art} without cover</span>` : ""}
          ${(a.duplicate_numbers || []).length ? `<span class="chip red">duplicate track numbers ${a.duplicate_numbers.join(", ")}</span>` : ""}</div>
        <div class="actions"><button id="upd"><i data-i="folder"></i>Update from folder</button>
          <button id="setcov" title="Use an image file as the cover of the selected songs, or of the whole album"><i data-i="album"></i>Set cover</button>
          ${songActs("")}
          <button id="delsel" class="danger" disabled><i data-i="trash"></i>Remove selected</button>
          <button id="delall" class="danger"><i data-i="trash"></i>Remove album</button></div></div></div>
    <table class="tracks"><thead><tr><th style="width:28px"><input type="checkbox" id="all"></th><th>#</th><th>Title</th><th>Artist</th>${heads}${showPlays() ? "<th>Plays</th>" : ""}<th style="text-align:right">Time</th><th></th></tr></thead>
    <tbody>${ts.map(s => `<tr data-id="${esc(s.id)}"><td><input type="checkbox" class="ck"${S.sel.has(s.id) ? " checked" : ""}></td><td class="n">${s.track || ""}</td>
      <td><span class="tcell"><span class="tt">${esc(s.title)}</span>${badge(s)}${s.art ? "" : '<span class="chip amber" style="margin-left:8px">no cover</span>'}</span></td><td class="muted">${esc(s.artist)}</td>${songCells(s).map(c => `<td class="plug">${c}</td>`).join("")}
      ${showPlays() ? `<td class="dim">${s.plays || ""}</td>` : ""}<td class="time">${mmss(s.ms)}</td>
      <td style="text-align:right;white-space:nowrap"><button class="rowbtn rep" title="Replace with another file"><i data-i="swap"></i>Replace</button>
      <button class="rowbtn danger del" title="Remove from the iPod"><i data-i="trash"></i></button></td></tr>`).join("")}</tbody></table>`;
  icons(el);
  $("#back").onclick = () => setView("albums");
  $("#upd").onclick = async () => { const p = await pick("folder"); if (p) startPreview(p); };
  $("#setcov").onclick = async () => {
    const ids = S.sel.size ? ts.filter(s => S.sel.has(s.id)).map(s => s.id) : ts.map(s => s.id);
    const img = await pick("image"); if (img) confirmCover(ids, img, S.sel.size ? null : a.album);
  };
  const upd = () => { $("#delsel").disabled = !S.sel.size; $$("tr[data-id]", el).forEach(r => r.classList.toggle("sel", S.sel.has(r.dataset.id))); };
  $$("tr[data-id]", el).forEach(r => {
    const id = r.dataset.id, ck = $(".ck", r);
    ck.onchange = () => { ck.checked ? S.sel.add(id) : S.sel.delete(id); upd(); };
    $(".rep", r).onclick = async () => { const p = await pick("file"); if (p) confirmReplace(id, p); };
    $(".del", r).onclick = () => confirmRemove([id]);
  });
  $("#all").onchange = e => { ts.forEach(s => e.target.checked ? S.sel.add(s.id) : S.sel.delete(s.id)); $$(".ck", el).forEach(c => c.checked = e.target.checked); upd(); };
  $("#delsel").onclick = () => confirmRemove([...S.sel]);
  $("#delall").onclick = () => confirmRemove(ts.map(s => s.id), `the whole album "${a.album}"`);
  bindSongActs(el, () => { const sel = ts.filter(s => S.sel.has(s.id)); return sel.length ? sel : ts; }, a);
  upd();
  if (!again) wantSongs(ts, true);
}
/* songs: virtual list */
const SONGS = {draw: null};   // the Songs list's draw, for redrawSongs
function renderSongs(el) {
  const plug = shownOf(PLUGIN_UI.cols).map(([, c]) => ["", c.head, c.width || "1.2fr"]);
  const cols = [["", "", "40px"], ["title", "Title", "2.2fr"], ["track", "#", "34px"], ["artist", "Artist", "1.5fr"], ["album", "Album", "1.8fr"], ...plug, ["ms", "Time", "58px"],
    ["genre", "Genre", "1fr"], ["year", "Year", "52px"], ...(showPlays() ? [["plays", "Plays", "52px"]] : []), ["added", "Added", "96px"]];
  const grid = cols.map(c => c[2]).join(" ");
  const q = S.q.toLowerCase();
  const own = scopeOnly() ? [] : S.lib.songs, more = scopeExtras("songs");
  let rows = q ? own.concat(more).filter(s => (s.title + " " + s.artist + " " + s.album).toLowerCase().includes(q)) : own.concat(more);
  rows = filtered(rows, "songs");
  const {k, dir} = S.songSort;
  rows.sort((a, b) => {
    if ((k === "added" || k === "plays") && !!a.x !== !!b.x) return a.x ? 1 : -1;   // a scope's have neither: after the library's
    let x = a[k], y = b[k];
    if (k === "album") return dir * (a.album.localeCompare(b.album) || a.track - b.track);
    if (k === "track") return dir * ((a.track || 0) - (b.track || 0)) || a.album.localeCompare(b.album);
    if (typeof x === "number" || typeof y === "number") return dir * ((x || 0) - (y || 0));
    return dir * String(x || "").localeCompare(String(y || ""));
  });
  el.innerHTML = `<div class="selbar"><span class="muted" id="nsongs">${rows.length.toLocaleString()} songs</span>${scopeNotes()}
      <span class="song-acts" hidden>${songActs("")}</span><button class="danger" id="sdel" disabled><i data-i="trash"></i>Remove selected</button></div>
    <div id="songs-wrap"><div class="vt" style="--vt-cols:${grid}"><div class="vt-head">${cols.map(([c, l]) => `<span data-k="${c}" class="${c === k ? "on" : ""}">${l}${c === k ? (dir > 0 ? " ▲" : " ▼") : ""}</span>`).join("")}</div>
    <div class="vt-body"><div class="vt-pad"></div></div></div></div>`;
  icons(el);
  const body = $(".vt-body", el), pad = $(".vt-pad", el), H = 40;
  pad.style.height = rows.length * H + "px"; pad.style.position = "relative";
  const draw = () => {
    const top = body.scrollTop, n0 = Math.max(0, Math.floor(top / H) - 8), n1 = Math.min(rows.length, Math.ceil((top + body.clientHeight) / H) + 8);
    pad.innerHTML = rows.slice(n0, n1).map((s, i) => { const t = s.x ? (scopeOf(s)?.row?.(s) || {}) : {}; return `<div class="vt-row${S.sel.has(s.id) ? " sel" : ""}${s.x ? " xtra " + esc(t.cls || "") : ""}" data-id="${esc(s.id)}" style="top:${(n0 + i) * H}px">
      <span class="sc">${s.art ? `<img src="${artUrl(s.art)}&s=64" loading="lazy" decoding="async" alt="" data-optional>` : '<b class="noart" title="No cover">!</b>'}</span><span class="tcell"><span class="tt">${esc(s.title)}</span>${badge(s)}</span><span class="dim num">${s.track || ""}</span><span class="muted">${esc(s.artist)}</span><span class="muted">${esc(s.album)}</span>${songCells(s).map(c => `<span class="plug">${c}</span>`).join("")}
      <span class="dim">${mmss(s.ms)}</span><span class="dim">${esc(s.genre)}</span><span class="dim">${s.year || ""}</span>${showPlays() ? `<span class="dim">${s.plays || ""}</span>` : ""}
      ${s.x ? `<span class="xcell">${t.bits || ""}</span>` : `<span class="dim">${day(s.added)}</span>`}</div>`; }).join("");
    icons(pad);
    clearTimeout(SONGS.want); SONGS.want = setTimeout(() => wantSongs(rows.slice(n0, n1), false), 250);   // once scrolling rests
  };
  SONGS.draw = draw;
  let last = null;
  pad.onclick = e => {
    const r = e.target.closest(".vt-row"); if (!r || r.classList.contains("xtra")) return;   // a scope's rows aren't selected
    const id = r.dataset.id, idx = rows.findIndex(s => s.id === id);
    if (e.shiftKey && last !== null) { const [a, b] = [Math.min(last, idx), Math.max(last, idx)]; for (let i = a; i <= b; i++) S.sel.add(rows[i].id); }
    else if (e.ctrlKey || e.metaKey) { S.sel.has(id) ? S.sel.delete(id) : S.sel.add(id); last = idx; }
    else { S.sel.clear(); S.sel.add(id); last = idx; }
    $("#sdel").disabled = !S.sel.size; $(".song-acts", el).hidden = !S.sel.size;
    $("#nsongs").textContent = S.sel.size > 1 ? `${S.sel.size} selected` : `${rows.length.toLocaleString()} songs`; draw();
  };
  bindSongActs(el, () => rows.filter(s => S.sel.has(s.id)), null);
  pad.ondblclick = async e => {
    const r = e.target.closest(".vt-row"); if (!r) return;
    const s = rows.find(x => x.id === r.dataset.id); if (!s) return;
    const v = scopeOf(s), a = v && v.find && v.find(s.album_id);   // a scope's song opens its album's page, if it has one
    if (v && !a) return;
    if (a && v.open) { try { await v.open(a); } catch (err) { return toast(err.message, "bad"); } }
    setView("album", s.album_id);
  };
  const head = $(".vt-head", el);
  const gutter = () => { head.style.paddingRight = (12 + body.offsetWidth - body.clientWidth) + "px"; };
  body.onscroll = () => requestAnimationFrame(draw); draw(); gutter();
  if (window.ResizeObserver) new ResizeObserver(gutter).observe(body);
  $$(".vt-head span[data-k]", el).forEach(h => h.onclick = () => { const kk = h.dataset.k; if (!kk) return;
    S.songSort = {k: kk, dir: S.songSort.k === kk ? -S.songSort.dir : 1}; renderSongs(el);
    api("settings", {settings: {song_sort: S.songSort}}).catch(() => {}); });
  $("#sdel").onclick = () => confirmRemove([...S.sel]);
}
/* The time left at the pace so far of a running job that says how far along it is (an explicit scan, 8 Dec 2026):
   Activity's rows show it under their bar (activity.js actProgress) */
function jobLeft(s) {
  if (s < 60) return "less than a minute";
  const m = Math.round(s / 60);
  return m < 90 ? `about ${m} min` : `about ${(s / 3600).toFixed(1)} h`;
}

/* ---------- picking, dropping ---------- */
async function pick(kind) {
  if (window.pywebview) { const r = await api("pick", {kind}); return r.path; }
  const one = await promptPath(kind === "folder" ? "Album folder path" : kind === "image" ? "Image file path (.jpg or .png)" : "MP3 file path");
  return kind === "files" ? (one ? [one] : null) : one;
}
function promptPath(label) {
  return new Promise(res => modal(`<h3>${esc(label)}</h3><p>Paste the full path (in the desktop window you can browse or drag instead).</p>
    <input type="text" id="mp" placeholder="C:\\Users\\you\\Music\\..."><div class="btns"><button id="mc">Cancel</button><button class="primary" id="mo">OK</button></div>`,
    m => { $("#mc", m).onclick = () => { closeModal(); res(null); }; $("#mo", m).onclick = () => { const v = $("#mp", m).value.trim(); closeModal(); res(v || null); }; $("#mp", m).focus(); }));
}
/* While something is dragged over the window, the overlay takes the drop (so the desktop shell only has to watch
   one small element); the row under the pointer is found through the overlay, for "drop an MP3 on a song". */
let dragDepth = 0, dragTimer = null, dragXY = null;
function dropOff() { dragDepth = 0; dragXY = null; clearTimeout(dragTimer); $("#drop").classList.remove("on"); }
function rowAt(x, y) {
  for (const el of document.elementsFromPoint(x, y)) {
    const r = el.closest && el.closest("tr[data-id], .vt-row");
    if (r) return r.dataset.id;
  }
  return null;
}
window.addEventListener("dragenter", e => { e.preventDefault(); dragDepth++; $("#drop").classList.add("on"); }, true);
window.addEventListener("dragleave", e => { dragDepth = Math.max(0, dragDepth - 1); if (!dragDepth) dropOff(); }, true);
window.addEventListener("dragover", e => {
  e.preventDefault(); dragXY = [e.clientX, e.clientY];
  clearTimeout(dragTimer); dragTimer = setTimeout(dropOff, 1500);     // a drag that ends outside the window never says so
}, true);
window.addEventListener("drop", async e => {
  e.preventDefault();
  S.lastDropTarget = dragXY ? rowAt(dragXY[0], dragXY[1]) : null;   // read under the overlay, before it goes away
  dropOff();
  if (window.pywebview) return;               // the desktop shell delivers full paths via pomonaDropped
  const names = [...(e.dataTransfer.files || [])].map(f => f.name);
  if (!names.length) return;
  const found = await api("resolve", {names});
  const ok = found.filter(f => f.path).map(f => f.path);
  if (found.some(f => !f.path)) toast(`Couldn't locate ${found.filter(f => !f.path).map(f => f.name).join(", ")} under your music folders. In the desktop window drops work from anywhere.`, "bad");
  if (ok.length) handlePaths(ok);
}, true);
window.addEventListener("keydown", e => { if (e.key === "Escape" && $("#drop").classList.contains("on")) dropOff(); });
window.pomonaDropped = paths => handlePaths(paths, S.lastDropTarget);
/* A drop (or Import, or paths handed over): the server says what each path is (a folder, a song, a zip), offers them
   to the plugins, and queues one import per album folder (each album folder under a folder of albums too), one per
   folder of dropped songs, and one unzip per zip (POST /api/drop, pomona/drops.py). One song dropped on a row is a
   replace, confirmed here first. */
async function handlePaths(paths, target, device) {
  let r;
  try { r = await api("drop", {paths, row: !!target, ...(device ? {device} : {})}); } catch (e) { return toast(e.message, "bad"); }
  if (r.replace) return confirmReplace(target, r.replace);
  dropSaid(r);
}
function dropSaid(r) {
  const name = p => String(p || "").split(/[\\/]/).pop();
  const imp = r.jobs.filter(j => j.kind !== "unzip"), unz = r.jobs.filter(j => j.kind === "unzip");
  r.jobs.forEach(j => S.watching.add(j.id));
  const said = [];
  if (imp.length === 1) said.push(imp[0].kind === "send" ? `Importing ${imp[0].title.replace(/^Import /, "")}: comparing it with the iPod…` : `Checking ${imp[0].title.replace(/^Check /, "")}…`);
  else if (imp.length) said.push(`${imp[0].kind === "send" ? "Importing" : "Checking"} ${plural(imp.length, "album")}…`);
  if (unz.length) said.push(`Extracting ${unz.length === 1 ? name(unz[0].title.replace(/^Unzip /, "")) : plural(unz.length, "zip")}, then importing it…`);
  if (said.length) toast(said.join(" "));
  const byPlugin = new Map();
  (r.claimed || []).forEach(c => { if (!byPlugin.has(c.plugin)) byPlugin.set(c.plugin, []); byPlugin.get(c.plugin).push(c); });
  byPlugin.forEach((cs, pid) => {
    const plans = cs.filter(c => c.proposal), waiting = plans.filter(c => c.proposal.state === "waiting").length;
    plans.forEach(c => (c.proposal.jobs || []).forEach(j => S.watching.add(j.id)));
    const one = plans.length === 1 ? plans[0].proposal : null;   // one plan: its own row; more: everything the plugin is doing
    toast(waiting ? `${cs[0].plugin_name}: ${plural(waiting, "plan")} ready, waiting for your Go. Click to see.` : `${cs[0].plugin_name} is taking ${plural(cs.length, "item")}.`,
      waiting ? "warn" : "ok", () => openActivity(one ? {id: `plan:${pid}:${one.id}`} : {plugin: pid}));
  });
  if ((r.skipped || []).length) toast(`Skipped ${r.skipped.map(s => `${s.name} (${s.why})`).join("; ")}`, "bad");
  poll();
}

/* ---------- preview, review, send ---------- */
async function startPreview(folder, opts = {}) {
  let j;
  try { j = await api("import", {folder, ...opts}); } catch (e) { return toast(e.message, "bad"); }
  const what = `${opts.files ? opts.files.length + " song" + (opts.files.length > 1 ? "s" : "") + " from " : ""}${folder.split(/[\\/]/).pop()}`;
  // an import compares the folder with the iPod first, whether the album is new or already there, so say so
  S.watching.add(j.id); toast(j.kind === "send" ? `Importing ${what}: comparing it with the iPod…` : `Checking ${what}…`); poll();
}
async function finished(j) {
  const full = await api("jobs/" + j.id);
  if (full.kind === "send" && full.params && full.params.auto === true) return importFinished(full);
  if (full.kind === "preview") {
    if (full.state === "done") openSheet(full.result); else toast(`Check failed: ${full.error}`, "bad");
    return;
  }
  const fin = PLUGIN_UI.finished.find(f => f.kinds.has(full.kind));
  if (fin) return fin.fn(full);
  if (full.kind === "unzip") return unzipFinished(full);
  // in words, not the job's verdict code (14 Dec 2026: "...: PASS")
  const said = {CHECK: "done, but have a look at it in Activity", REVIEW: "it needs you: see Activity"}[full.verdict] || "done";
  toast(`${full.title}: ${full.state === "failed" ? full.error : said}`, full.state === "failed" || full.verdict === "CHECK" ? "bad" : full.verdict === "REVIEW" ? "warn" : "ok");
  await loadLibrary();
}
/* An unzip ended: its imports are followed like a drop's (the review sheet opens for a check, a toast says how each went) */
function unzipFinished(j) {
  const zip = String(j.params.zip || "").split(/[\\/]/).pop();
  if (j.state !== "done") return toast(`Couldn't extract ${zip}: ${(j.error || j.state).replace(/^\w+: /, "")}`, "bad");
  const ids = (j.result || {}).jobs || [];
  ids.forEach(id => S.watching.add(id));
  toast(`${zip} is extracted: importing ${plural(ids.length, "album")}…`);
  poll();
}
const sheetQueue = [];
function openSheet(r) {
  if (!$("#sheet-wrap").classList.contains("hidden")) { sheetQueue.push(r); toast(`${r.album} is checked and waiting for review.`); return; }
  const p = r.plan, c = p.counts || {}, isNew = p.mode === "new";
  const order = ["add", "replace", "update", "remove", "keep", "same"];
  const label = {add: "Add", replace: "Replace", update: "Fix tags", remove: "Remove", keep: "Not in folder", same: "Unchanged"};
  const acts = p.actions.slice().sort((a, b) => order.indexOf(a.action) - order.indexOf(b.action) || a.n - b.n);
  const visible = acts.filter(a => a.action !== "same" && !(r.files && r.files.length && a.action === "keep")), same = acts.filter(a => a.action === "same");
  const part = !!(r.files && r.files.length);
  const keep = part ? [] : acts.filter(a => a.action === "keep");
  const others = part ? acts.filter(a => a.action === "keep").length : 0;
  const checks = r.checks || {};
  const chips = isNew ? `<span class="chip green">New album · ${r.tracks.length} songs</span>`
    : order.filter(k => c[k] && !(r.files && r.files.length && k === "keep")).map(k => `<span class="chip ${({add: "green", replace: "amber", update: "teal", remove: "red", keep: "", same: ""})[k]}">${c[k]} ${label[k].toLowerCase()}</span>`).join("");
  const changes = r.tracks.filter(t => t.changes.length);
  $("#sheet").innerHTML = `
    <div class="sh-top">${r.cover ? `<div class="cover"><img src="${r.cover}"></div>` : coverHtml(null, r.album)}
      <div style="min-width:0"><div class="kick" style="color:var(--amber);font-size:11.5px;letter-spacing:.12em;font-weight:700">${isNew ? "NEW ON THE IPOD" : p.renamed_from ? "ON THE IPOD UNDER AN OLD NAME" : "ALREADY ON THE IPOD"}</div>
        <h2>${esc(r.album)}</h2><div class="by">${esc(r.album_artist)} · ${esc(r.genre || "")} ${r.year && r.year !== "mixed" ? "· " + esc(r.year) : ""}</div>
        <div class="sum">${chips}</div><div class="dim small" style="margin-top:6px;word-break:break-all">${part ? `${r.files.length} selected song${r.files.length > 1 ? "s" : ""} from ` : ""}${esc(r.folder)}</div></div></div>
    <div class="sh-body">
      ${(r.concerns || []).length ? `<div class="note amber"><b>Worth a look before sending:</b><ul class="why-list">${r.concerns.map(c => `<li>${esc(c.reason)}</li>`).join("")}</ul></div>` : ""}
      ${reviewBlocks(r)}
      ${p.renamed_from ? `<div class="note">On the iPod as ${esc(p.renamed_from.album)}. Sending renames it there, keeping dates and plays.</div>` : ""}
      ${!isNew && p.split_on_ipod ? `<div class="note amber">This album is split into several albums on the iPod (an old iTunes first pass). Sending rebuilds it as one album in one go, keeping dates and plays.</div>` : ""}
      ${(checks.flags || []).map(f => `<div class="note amber">${esc(f)}</div>`).join("")}
      ${(checks.notes || []).map(f => `<div class="note">${esc(f)}</div>`).join("")}
      ${r.match && r.match.by ? `<div class="note">${esc(r.match.line)}</div>` : ""}
      ${r.catalog ? `<div class="note">Apple's catalogue: ${esc(r.catalog.name)} (${esc(r.catalog.genre || "")}, ${esc(r.catalog.year || "")})</div>` : ""}
      <div class="plan">${(isNew ? acts : visible).map(a => `<div class="pl"><b class="tag-${a.action}">${label[a.action]}</b><span class="dim">${String(a.n).padStart(2, "0")}</span>
          <div>${esc(a.title)}${a.plays ? ` <span class="dim small">· ${a.plays} plays kept</span>` : ""}</div>
          ${(a.reasons || []).length && a.action !== "add" ? `<div class="why">${esc(a.reasons.join("; "))}</div>` : ""}</div>`).join("")}
        ${!isNew && same.length ? `<div class="dim" style="padding:10px 6px">${same.length} song${same.length > 1 ? "s" : ""} already match the folder.</div>` : ""}
        ${others ? `<div class="dim" style="padding:4px 6px 10px">The album's other ${others} song${others > 1 ? "s" : ""} on the iPod stay as they are.</div>` : ""}</div>
      ${keep.length ? `<label class="opt"><input type="checkbox" id="o-rm"><span>Also remove the ${keep.length} song${keep.length > 1 ? "s" : ""} on the iPod that aren't in this folder<small>${keep.map(k => esc(k.title)).join(", ")}</small></span></label>` : ""}
      ${changes.length ? `<details><summary>Tag changes in your files (${changes.length} songs, written back after a successful send)</summary>
        ${changes.map(t => `<div class="pl"><span class="dim">file</span><span class="dim">${String(t.n).padStart(2, "0")}</span><div>${esc(t.title)}<div class="why">${esc(t.changes.join("; "))}</div></div></div>`).join("")}</details>` : ""}
    </div>
    <div class="sh-foot"><span class="grow" id="sh-why"></span><button id="sh-x">Close</button><button class="primary" id="sh-go"><i data-i="device"></i>${isNew ? "Send to iPod" : "Update the iPod"}</button></div>`;
  icons($("#sheet"));
  mountReviewBlocks($("#sheet"));
  const go = $("#sh-go"), why = $("#sh-why");
  const nothing = !isNew && !visible.filter(a => a.action !== "keep").length;
  const refresh = () => {
    const rm = $("#o-rm") && $("#o-rm").checked;
    const ready = canSend(), work = !nothing || rm;
    go.disabled = !ready || !work;
    why.textContent = !work ? "Nothing to send: the iPod already matches." : !S.status?.device?.connected ? "Plug in the iPod to send." : S.status.itunes_running ? "Quit iTunes to send." : "One sync session; the iPod's database is backed up first.";
  };
  refresh(); const t = setInterval(refresh, 1500);
  $("#o-rm") && ($("#o-rm").onchange = refresh);
  $("#sh-x").onclick = () => { clearInterval(t); closeSheet(); };
  go.onclick = async () => {
    clearInterval(t);
    const j = await api("send", {folder: r.folder, files: r.files || undefined, genre: r.genre_given || undefined, remove_missing: !part && !!($("#o-rm") && $("#o-rm").checked), rebuild: !part && !!p.split_on_ipod});
    S.watching.add(j.id); closeSheet(); toast(`Sending ${r.album}…`); setView("activity"); poll();
  };
  $("#sheet-wrap").classList.remove("hidden");
}
function closeSheet() { $("#sheet-wrap").classList.add("hidden"); const n = sheetQueue.shift(); if (n) setTimeout(() => openSheet(n), 250); }

function confirmRemove(ids, what) {
  const songs = ids.map(id => S.lib.songs.find(s => s.id === id)).filter(Boolean);
  modal(`<h3>Remove ${what ? esc(what) : songs.length === 1 ? `"${esc(songs[0].title)}"` : songs.length + " songs"} from the iPod?</h3>
    <p>${songs.length} song${songs.length > 1 ? "s" : ""} and their audio files are removed from the iPod. Your files on this PC are not touched, and the iPod's database is backed up first.</p>
    <div class="btns"><button id="mc">Cancel</button><button class="primary" id="mo" ${canSend() ? "" : "disabled"}>Remove</button></div>
    ${canSend() ? "" : `<p class="dim small">${S.status?.itunes_running ? "Quit iTunes first." : "Plug in the iPod first."}</p>`}`, m => {
    $("#mc", m).onclick = closeModal;
    $("#mo", m).onclick = async () => { closeModal(); const j = await api("remove", {ids}); S.watching.add(j.id); toast(j.title + "…"); poll(); };
  });
}
function confirmCover(ids, img, album) {
  const name = img.split(/[\\/]/).pop();
  modal(`<h3>Set the cover from ${esc(name)}?</h3>
    <p>${album ? `All ${ids.length} songs of <b>${esc(album)}</b>` : `${ids.length} selected song${ids.length > 1 ? "s" : ""}`} get this image as their cover on the iPod (shrunk to 600 x 600 if larger). No audio is re-sent, and the iPod's database is backed up first.</p>
    <div class="btns"><button id="mc">Cancel</button><button class="primary" id="mo" ${canSend() ? "" : "disabled"}>Set cover</button></div>
    ${canSend() ? "" : `<p class="dim small">${S.status?.itunes_running ? "Quit iTunes first." : "Plug in the iPod first."}</p>`}`, m => {
    $("#mc", m).onclick = closeModal;
    $("#mo", m).onclick = async () => { closeModal(); const images = Object.fromEntries(ids.map(i => [i, img]));
      try { const j = await api("fix_covers", {images}); S.watching.add(j.id); toast(j.title + "…"); poll(); } catch (e) { toast(e.message, "bad"); } };
  });
}
function confirmReplace(id, file) {
  const s = S.lib.songs.find(x => x.id === id); if (!s) return;
  modal(`<h3>Replace this song on the iPod?</h3><p><b>${esc(s.album)} #${s.track}</b>: ${esc(s.title)} (${mmss(s.ms)}, ${s.plays || 0} plays)</p>
    <p>with <b>${esc(file.split(/[\\/]/).pop())}</b>. It takes the same slot in the same album, keeps the date added and plays, and gets its cover. Its tags are cleaned to match the album and written back to the file.</p>
    <div class="btns"><button id="mc">Cancel</button><button class="primary" id="mo" ${canSend() ? "" : "disabled"}>Replace</button></div>`, m => {
    $("#mc", m).onclick = closeModal;
    $("#mo", m).onclick = async () => { closeModal();
      try { const j = await api("replace", {id, file}); S.watching.add(j.id); toast("Replacing…"); poll(); } catch (e) { toast(e.message, "bad"); } };
  });
}


/* ---------- updates ---------- */
function renderUpdate(u) {
  const b = $("#btn-update"); if (!b) return;
  const show = u && ["ready", "downloading", "available"].includes(u.state) && u.latest;
  b.classList.toggle("hidden", !show); if (!show) return;
  b.classList.toggle("busy", !!(u.state !== "ready" || u.after_sync));  // a boolean: toggle(x, undefined) flips it each time
  b.innerHTML = u.after_sync ? `Updating to ${esc(u.latest)}<small>${u.waiting ? esc(u.waiting) : "as soon as the current sync is done"}</small>`
    : u.state === "ready" ? `Update ready: ${esc(u.latest)}<small>Click to restart with it</small>`
    : u.state === "downloading" ? `Downloading ${esc(u.latest)}<small>${u.progress || 0}%</small>`
    : `${esc(u.latest)} is available<small>Install it from the Releases page</small>`;
  b.onclick = u.state === "ready" && !u.after_sync ? async () => {
    const r = await api("update", {action: "apply"});
    if (r.result !== "installing") toast(r.result === "after the current sync" ? "Pomona will update when the current sync is done."
      : r.result.startsWith("waiting for") ? `Update ready: Pomona is ${r.result}, then it installs.` : r.result);
  } : null;
}

/* ---------- settings: settings.js (the Settings view, its groups, openSettings) ---------- */

/* ---------- modal, toast ---------- */
function modal(html, bind) { const m = $("#modal"); m.innerHTML = html; $("#modal-wrap").classList.remove("hidden"); icons(m); bind && bind(m); }
function closeModal() { $("#modal-wrap").classList.add("hidden"); }
function toast(msg, kind = "", onClick) {
  const t = document.createElement("div"); t.className = "toast " + kind; t.textContent = msg; $("#toasts").appendChild(t);
  if (onClick) { t.classList.add("click"); t.onclick = () => { t.remove(); onClick(); }; }
  setTimeout(() => t.remove(), kind === "bad" || kind === "warn" ? 9000 : 5000);
}

/* ---------- wiring ---------- */
$$("#nav a").forEach(a => a.onclick = () => setView(a.dataset.view));
$("#q").oninput = e => { S.q = e.target.value.trim(); clearTimeout(window._qt); window._qt = setTimeout(render, 120); };
$("#sort").onchange = e => { S.sort = e.target.value; render(); api("settings", {settings: {album_sort: S.sort}}).catch(() => {}); };
$("#btn-add").onclick = e => { e.stopPropagation(); $("#imp-menu").classList.toggle("hidden"); };
document.addEventListener("click", () => $("#imp-menu").classList.add("hidden"));
$("#imp-folder").onclick = async () => { $("#imp-menu").classList.add("hidden"); const p = await pick("folder"); if (p) handlePaths([p]); };   // a folder of albums imports each
$("#imp-files").onclick = async () => { $("#imp-menu").classList.add("hidden"); const ps = await pick("files"); if (ps && ps.length) handlePaths(ps); };
$("#btn-settings").onclick = () => openSettings();   // settings.js
$("#btn-refresh").onclick = async () => { if (!canSend()) return toast(S.status?.itunes_running ? "Quit iTunes first." : "Plug in the iPod first.", "bad");
  const j = await api("refresh", {}); S.watching.add(j.id); toast("Reading the iPod's library…"); poll(); };
document.addEventListener("keydown", e => { if (e.key === "Escape") { closeModal(); closeSheet(); } if (e.key === "/" && document.activeElement.tagName !== "INPUT") { e.preventDefault(); $("#q").focus(); } });
function showPlays() { return !!(S.settings && S.settings.show_plays); }
function syncSortOptions() {
  const o = $('#sort option[value="plays"]'); if (o) o.hidden = !showPlays();
  if (!showPlays() && S.sort === "plays") { S.sort = "artist"; $("#sort").value = "artist"; }
}
icons();
function start() {
  if (!T) return render();     // opened without the token: render() says so, and nothing polls a server that refuses
  api("settings").then(r => {
    S.settings = r.settings || {};
    const ss = S.settings.song_sort; if (ss && ss.k) S.songSort = {k: ss.k, dir: ss.dir < 0 ? -1 : 1};
    if (S.settings.album_sort && $(`#sort option[value="${S.settings.album_sort}"]`)) { S.sort = S.settings.album_sort; $("#sort").value = S.sort; }
    syncSortOptions(); render();
  }).catch(() => {});
  loadLibrary().catch(() => render());
  poll(); setInterval(poll, 1500);
}
start();
