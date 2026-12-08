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
           lastDropTarget: null, seenDone: new Set(), libTaken: null, settings: {}};

/* ---------- data ---------- */
async function loadLibrary() {
  const lib = await api("library");
  S.lib = lib; S.libTaken = lib.taken; S.byAlbum = new Map();
  for (const s of lib.songs) { if (!S.byAlbum.has(s.album_id)) S.byAlbum.set(s.album_id, []); S.byAlbum.get(s.album_id).push(s); }
  for (const v of S.byAlbum.values()) v.sort((a, b) => (a.disc - b.disc) || (a.track - b.track));
  $("#c-albums").textContent = lib.albums.length || ""; $("#c-songs").textContent = lib.songs.length ? lib.songs.length.toLocaleString() : "";
  if (typeof cleanupRefresh === "function") cleanupRefresh();  // Cleanup's badges count covers, duplicates and flags
  render();
}
const artUrl = tok => tok ? `/api/art/${encodeURIComponent(tok)}?t=${encodeURIComponent(T)}&d=${encodeURIComponent(S.shown || "")}` : "";  // d: each iPod's covers apart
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
                                                 a block in the review sheet and in History's import that needs the
                                                 owner: html draws it from the review, mount fills it once on screen;
                                                 route, when given, may take a Review elsewhere first (openReview)
     jobFinished(kinds, fn)                      fn(job) when a watched job of one of those kinds ends
     songInfo(id, {head, cell(song), want(songs, opened)})
                                                 a column in an album's songs and in the Songs list: cell draws one
                                                 song from what the plugin has; want is told the songs drawn (opened:
                                                 an album opened, not the list scrolled) and calls redrawSongs() once
                                                 it has more to show (5 Dec 2026: Explicit content's status)
     songAction(id, {label, icon, title, run(songs, album)})
                                                 a button over an album's songs and the Songs list: run gets the songs
                                                 selected (an album's: all of them when none is)
     newAlbumAction(id, {label, title, run(album)})
                                                 a button on each album in New (album: its path, name, album, artist) */
const PLUGIN_UI = {blocks: new Map(), finished: [], files: new Set(), cols: new Map(), acts: new Map(), newActs: new Map()};
const scriptPlugin = () => (document.currentScript && document.currentScript.dataset.plugin) || "";   // "" for Pomona's own
const pluginOn = id => !id || !!(S.status && (S.status.plugins || []).some(p => p.id === id));
function reviewBlock(id, b) { PLUGIN_UI.blocks.set(id, {...b, plugin: scriptPlugin()}); }
function jobFinished(kinds, fn) { PLUGIN_UI.finished.push({kinds: new Set(kinds), fn}); }
function songInfo(id, c) { PLUGIN_UI.cols.set(id, {...c, plugin: scriptPlugin()}); }
function songAction(id, a) { PLUGIN_UI.acts.set(id, {...a, plugin: scriptPlugin()}); }
function newAlbumAction(id, a) { PLUGIN_UI.newActs.set(id, {...a, plugin: scriptPlugin()}); }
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
/* A review the owner opens (History's Review, the toast of an import that stopped for review). A plugin's block may
   take it where the work is first, returning true (Explicit content: the album's tile in Cleanup while its flagged
   songs wait, a fresh check once they are settled); else the sheet opens on the review as it was (3 Dec 2026) */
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
    const st = await api("status"); S.status = st; renderDevice(); renderActBadge(st.active || []); renderUpdate(st.update);
    artPoll(st);
    if (typeof renderDevices === "function") renderDevices();
    if (typeof renderPluginNav === "function") renderPluginNav(st.plugins);   // plugins.js
    pluginFiles(st.plugins);
    impStatus(st);
    const ver = $("#ver"); if (ver && st.version && ver.textContent !== "v" + st.version) ver.textContent = "v" + st.version;
    if (st.pending_paths && st.pending_paths.length) handlePaths(st.pending_paths);
    if (st.active.length || S.watching.size || S.view === "activity") {
      S.jobs = await api("jobs");
      for (const j of S.jobs) if (["done", "failed", "cancelled"].includes(j.state) && S.watching.has(j.id)) { S.watching.delete(j.id); finished(j); }
      if (S.view === "activity") renderActivity();
    }
    if (st.shown !== S.shown) { S.shown = st.shown; await loadLibrary(); }  // another iPod shown: its own library
    else if (st.snapshot && st.snapshot.taken && st.snapshot.taken !== S.libTaken) await loadLibrary();
  } catch (e) { console.warn(e); }
}
/* Activity in the sidebar: a spinner while anything runs, and the number of songs the running and queued jobs cover */
function renderActBadge(active) {
  const el = $("#c-act"); if (!el) return;
  if (!active.length) { el.innerHTML = ""; el.className = "cnt"; el.title = ""; return; }
  const songs = active.reduce((n, j) => n + (j.tracks || 0), 0);
  const running = active.filter(j => j.state === "running").length, held = active.filter(j => j.state === "waiting").length;
  const queued = active.length - running - held;
  el.className = "cnt " + (running ? "run" : "held");
  el.innerHTML = `${running ? '<span class="spin sm"></span>' : '<span class="pausemark"></span>'}${songs ? songs.toLocaleString() : ""}`;
  el.title = [running ? `${running} job${running > 1 ? "s" : ""} running` : "", queued ? `${queued} queued` : "",
              held ? `${held} waiting for the iPod` : "", songs ? `${songs.toLocaleString()} song${songs > 1 ? "s" : ""}` : ""].filter(Boolean).join(" · ");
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

/* ---------- views ---------- */
function setView(v, album) {
  S.view = v; S.album = album || null; S.sel.clear();
  $$("#nav a").forEach(a => a.classList.toggle("on", a.dataset.view === v || (v === "album" && a.dataset.view === "albums")));
  $("#sort").classList.toggle("hidden", !["albums", "recent"].includes(v));
  $("#top .search").classList.toggle("hidden", v === "settings" || v.startsWith("plugin:"));   // nothing there to search
  render();
}
function render() {
  const v = S.view, el = $("#view");
  const titles = {albums: "Albums", songs: "Songs", recent: "Recently Added", incoming: "New", activity: "Activity", cleanup: "Cleanup", imports: "History", settings: "Settings"};
  if (!v.startsWith("plugin:")) $("#title").textContent = v === "album" ? "" : titles[v];
  if (!T) {      // a bare address or a reload: the token was only ever in the address the app opened
    el.innerHTML = `<div class="empty"><i data-i="device" style="width:44px;height:44px"></i><b>Open Pomona from its shortcut</b>
      <span>This page was opened without its session key, so it can't reach the app. Close it and start Pomona again.</span></div>`;
    return icons(el);
  }
  if (v === "cleanup" && typeof renderCleanup === "function") return renderCleanup(el);   // cleanup.js
  if (v === "incoming" && typeof renderIncoming === "function") return renderIncoming(el);   // incoming.js
  if (v === "settings" && typeof renderSettings === "function") return renderSettings(el);   // settings.js
  if (v.startsWith("plugin:") && typeof renderPlugin === "function") return renderPlugin(el, v.slice(7));   // plugins.js
  if (!S.lib.albums.length && !["activity", "imports"].includes(v)) return noLibrary(el);
  if (v === "albums" || v === "recent") return renderAlbums(el, v === "recent");
  if (v === "album") return renderAlbum(el);
  if (v === "songs") return renderSongs(el);
  if (v === "activity") return renderActivity();
  if (v === "imports") return renderImports(el);
}
/* Before the iPod's library is read: what to do (the Cleanup tools that work from the library show it too) */
function noLibrary(el) {
  el.innerHTML = `<div class="empty"><i data-i="device" style="width:44px;height:44px"></i><b>No library yet</b>
    <span>Plug in the iPod (iTunes closed). The app reads its library automatically, or press "Read iPod again".</span></div>`;
  icons(el);
}
function matches(a) {
  if (!S.q) return true;
  const q = S.q.toLowerCase();
  if ((a.album + " " + a.album_artist + " " + a.genre).toLowerCase().includes(q)) return true;
  return (S.byAlbum.get(a.id) || []).some(s => (s.title + " " + s.artist).toLowerCase().includes(q));
}
function renderAlbums(el, recent) {
  let rows = S.lib.albums.filter(matches);
  const k = recent ? "added" : S.sort;
  const cmp = {artist: (a, b) => a.album_artist.localeCompare(b.album_artist) || a.album.localeCompare(b.album),
               album: (a, b) => a.album.localeCompare(b.album), added: (a, b) => (b.added || "").localeCompare(a.added || ""),
               plays: (a, b) => b.plays - a.plays}[k];
  rows = rows.slice().sort(cmp);
  if (recent) rows = rows.slice(0, 60);
  el.innerHTML = rows.length ? `<div class="grid">${rows.map(a => `
    <div class="alb" data-id="${esc(a.id)}">${coverHtml(a.art, a.album, a.missing_art ? `<span class="badge">${a.missing_art} without cover</span>` : "")}
      <div class="t" title="${esc(a.album)}"><span>${esc(a.album)}</span>${a.explicit ? '<span class="e" title="Has explicit songs">E</span>' : ""}</div><div class="a">${esc(a.album_artist)}${recent && a.added ? " · " + day(a.added) : ""}</div></div>`).join("")}</div>`
    : `<div class="empty"><b>Nothing matches "${esc(S.q)}"</b></div>`;
  $$(".alb", el).forEach(n => n.onclick = () => setView("album", n.dataset.id));
}
function renderAlbum(el, again) {
  const a = S.lib.albums.find(x => x.id === S.album);
  if (!a) return setView("albums");
  const ts = S.byAlbum.get(a.id) || [];
  const heads = shownOf(PLUGIN_UI.cols).map(([, c]) => `<th>${esc(c.head)}</th>`).join("");
  el.innerHTML = `
    <button class="ghost" id="back" style="margin:-8px 0 12px -8px"><i data-i="back"></i>Albums</button>
    <div class="hero">${coverHtml(a.art, a.album)}
      <div><div class="kick">Album on the iPod</div><h2>${esc(a.album)}${a.explicit ? ' <span class="e" title="Has explicit songs">E</span>' : ""}</h2><div class="by">${esc(a.album_artist)}</div>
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
  let rows = q ? S.lib.songs.filter(s => (s.title + " " + s.artist + " " + s.album).toLowerCase().includes(q)) : S.lib.songs.slice();
  const {k, dir} = S.songSort;
  rows.sort((a, b) => {
    let x = a[k], y = b[k];
    if (k === "album") return dir * (a.album.localeCompare(b.album) || a.track - b.track);
    if (k === "track") return dir * ((a.track || 0) - (b.track || 0)) || a.album.localeCompare(b.album);
    if (typeof x === "number" || typeof y === "number") return dir * ((x || 0) - (y || 0));
    return dir * String(x || "").localeCompare(String(y || ""));
  });
  el.innerHTML = `<div class="selbar"><span class="muted" id="nsongs">${rows.length.toLocaleString()} songs</span>
      <span class="song-acts" hidden>${songActs("")}</span><button class="danger" id="sdel" disabled><i data-i="trash"></i>Remove selected</button></div>
    <div id="songs-wrap"><div class="vt" style="--vt-cols:${grid}"><div class="vt-head">${cols.map(([c, l]) => `<span data-k="${c}" class="${c === k ? "on" : ""}">${l}${c === k ? (dir > 0 ? " ▲" : " ▼") : ""}</span>`).join("")}</div>
    <div class="vt-body"><div class="vt-pad"></div></div></div></div>`;
  icons(el);
  const body = $(".vt-body", el), pad = $(".vt-pad", el), H = 40;
  pad.style.height = rows.length * H + "px"; pad.style.position = "relative";
  const draw = () => {
    const top = body.scrollTop, n0 = Math.max(0, Math.floor(top / H) - 8), n1 = Math.min(rows.length, Math.ceil((top + body.clientHeight) / H) + 8);
    pad.innerHTML = rows.slice(n0, n1).map((s, i) => `<div class="vt-row${S.sel.has(s.id) ? " sel" : ""}" data-id="${esc(s.id)}" style="top:${(n0 + i) * H}px">
      <span class="sc">${s.art ? `<img src="${artUrl(s.art)}&s=64" loading="lazy" decoding="async" alt="" data-optional>` : '<b class="noart" title="No cover">!</b>'}</span><span class="tcell"><span class="tt">${esc(s.title)}</span>${badge(s)}</span><span class="dim num">${s.track || ""}</span><span class="muted">${esc(s.artist)}</span><span class="muted">${esc(s.album)}</span>${songCells(s).map(c => `<span class="plug">${c}</span>`).join("")}
      <span class="dim">${mmss(s.ms)}</span><span class="dim">${esc(s.genre)}</span><span class="dim">${s.year || ""}</span>${showPlays() ? `<span class="dim">${s.plays || ""}</span>` : ""}
      <span class="dim">${day(s.added)}</span></div>`).join("");
    clearTimeout(SONGS.want); SONGS.want = setTimeout(() => wantSongs(rows.slice(n0, n1), false), 250);   // once scrolling rests
  };
  SONGS.draw = draw;
  let last = null;
  pad.onclick = e => {
    const r = e.target.closest(".vt-row"); if (!r) return;
    const id = r.dataset.id, idx = rows.findIndex(s => s.id === id);
    if (e.shiftKey && last !== null) { const [a, b] = [Math.min(last, idx), Math.max(last, idx)]; for (let i = a; i <= b; i++) S.sel.add(rows[i].id); }
    else if (e.ctrlKey || e.metaKey) { S.sel.has(id) ? S.sel.delete(id) : S.sel.add(id); last = idx; }
    else { S.sel.clear(); S.sel.add(id); last = idx; }
    $("#sdel").disabled = !S.sel.size; $(".song-acts", el).hidden = !S.sel.size;
    $("#nsongs").textContent = S.sel.size > 1 ? `${S.sel.size} selected` : `${rows.length.toLocaleString()} songs`; draw();
  };
  bindSongActs(el, () => rows.filter(s => S.sel.has(s.id)), null);
  pad.ondblclick = e => { const r = e.target.closest(".vt-row"); if (r) { const s = rows.find(x => x.id === r.dataset.id); if (s) setView("album", s.album_id); } };
  const head = $(".vt-head", el);
  const gutter = () => { head.style.paddingRight = (12 + body.offsetWidth - body.clientWidth) + "px"; };
  body.onscroll = () => requestAnimationFrame(draw); draw(); gutter();
  if (window.ResizeObserver) new ResizeObserver(gutter).observe(body);
  $$(".vt-head span[data-k]", el).forEach(h => h.onclick = () => { const kk = h.dataset.k; if (!kk) return;
    S.songSort = {k: kk, dir: S.songSort.k === kk ? -S.songSort.dir : 1}; renderSongs(el);
    api("settings", {settings: {song_sort: S.songSort}}).catch(() => {}); });
  $("#sdel").onclick = () => confirmRemove([...S.sel]);
}
/* A running job that says how far along it is (an explicit scan, 8 Dec 2026): a bar, the %, and the time left at the
   pace so far once the job is far enough along to say */
function jobLeft(s) {
  if (s < 60) return "less than a minute";
  const m = Math.round(s / 60);
  return m < 90 ? `about ${m} min` : `about ${(s / 3600).toFixed(1)} h`;
}
function jobProgress(j) {
  const p = j.progress;
  if (!p || j.state !== "running") return "";
  return `<div class="jprog"><div class="bar"><span style="width:${p.pct}%"></span></div><small>${p.pct}% done${p.left_s !== null && p.left_s !== undefined ? ` &middot; ${jobLeft(p.left_s)} left` : ""}</small></div>`;
}
function renderActivity() {
  if (S.view !== "activity") return;
  const el = $("#view");
  const jobs = S.jobs;
  el.innerHTML = jobs.length ? jobs.map(j => `<div class="job"><div class="hd">${j.state === "running" ? '<span class="spin"></span>' : ""}
      <b>${esc(j.title)}</b>${j.ipod_name && ((S.status || {}).devices || []).length > 1 ? `<span class="dim small">${esc(j.ipod_name)}</span>` : ""}${j.tracks ? `<span class="dim small">${j.tracks} song${j.tracks > 1 ? "s" : ""}</span>` : ""}<span class="chip ${j.state === "failed" ? "red" : j.verdict === "PASS" ? "green" : j.verdict === "CHECK" || j.state === "waiting" ? "amber" : j.state === "cancelled" ? "" : "teal"}">${esc(j.verdict || j.state)}</span>
      <span class="dim small" style="margin-left:auto">${new Date(j.created * 1000).toLocaleTimeString()}</span>
      ${["queued", "waiting"].includes(j.state) || (j.state === "running" && String(j.kind).includes(".")) ? `<button class="rowbtn cancel" data-id="${j.id}" style="opacity:1">Cancel</button>` : ""}</div>
      ${jobProgress(j)}${j.error ? `<div class="note red">${esc(j.error)}</div>` : ""}${(j.log || []).length ? `<pre>${esc(j.log.join("\n"))}</pre>` : `<div class="dim small" style="padding:2px 2px 4px">Waiting its turn.</div>`}</div>`).join("")
    : `<div class="empty"><b>Nothing yet</b><span>Jobs you start appear here with their full log.</span></div>`;
  $$("pre", el).forEach(p => p.scrollTop = p.scrollHeight);
  $$(".cancel", el).forEach(b => b.onclick = async () => { await api("cancel", {id: +b.dataset.id}); toast("Cancelled; nothing was sent."); poll(); });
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
    toast(waiting ? `${cs[0].plugin_name}: ${plural(waiting, "plan")} ready, waiting for your Go. Click to see.` : `${cs[0].plugin_name} is taking ${plural(cs.length, "item")}.`,
      waiting ? "warn" : "ok", () => openPlugin(pid));   // plugins.js: its page, or its Cleanup tab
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
  toast(`${full.title}: ${full.state === "failed" ? full.error : full.verdict}`, full.state === "failed" || full.verdict === "CHECK" ? "bad" : "ok");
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


/* ---------- imports: in the background, a line while they run, a badge when one needs you, and their history ----------
   An import (a drop or Import with "Import without review" on) goes onto the iPod on its own. Only one that stopped
   for a look, failed, or didn't verify asks for attention; the History view (view id "imports") lists every send
   with what it changed. */
ICONS.inbox = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M4 13h4l1.5 3h5L16 13h4"/><path d="M5 5h14l1 8v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1v-5l1-8z"/><path d="M12 6v6m-2.5-2.5L12 12l2.5-2.5"/></svg>';
const IMP = {list: [], open: new Set(), detail: new Map(), fetched: 0, attention: null, busy: false, doneOpen: null};
const IMP_LABEL = {waiting: "Waiting for the iPod", running: "Importing", added: "Added", updated: "Updated", renamed: "Renamed", same: "No changes",
                   review: "Needs you", failed: "Failed", check: "Check", cancelled: "Cancelled"};
const IMP_CHIP = {added: "green", updated: "teal", renamed: "teal", running: "teal", waiting: "amber", review: "amber", check: "amber", failed: "red"};
const IMP_COUNTS = [["add", "added", "green"], ["update", "updated", "teal"], ["replace", "replaced", "amber"], ["remove", "removed", "red"], ["same", "same", ""]];
const IMP_TODO = {add: "to add", update: "to fix", replace: "to replace", remove: "to remove", same: "same"};  // not sent (yet)
const IMP_ACT = {add: "Add", replace: "Replace", update: "Fix tags", remove: "Remove", keep: "Not in folder", same: "Unchanged"};
const impWhat = e => e.album || (e.folder || "").split(/[\\/]/).pop() || "Import";
const impWhen = t => t ? new Date(t * 1000).toLocaleString(undefined, {dateStyle: "medium", timeStyle: "short"}) : "";
const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;

/* The sidebar: History's badge, only the number of imports that need you (History is a record: what is running shows
   on Activity's badge and in the quiet line under the nav, so History never spins), and that line */
function impStatus(st) {
  const sends = (st.active || []).filter(j => j.kind === "send"), need = st.attention || 0;
  const run = sends.find(j => j.state === "running"), more = sends.length - (run ? 1 : 0);
  const c = $("#c-imp");
  if (c) {
    c.className = "cnt" + (need ? " warn" : "");
    c.innerHTML = need ? String(need) : "";
    c.title = need ? `${plural(need, "import")} need${need === 1 ? "s" : ""} you` : "";
  }
  const line = $("#impline");
  if (line) {
    const name = j => esc(j.title.replace(/^(Import|Send) /, "").replace(/ \(automation\)$/, ""));
    const parts = [];
    if (run) parts.push(`<span class="row"><span class="spin sm"></span><span class="grow">Importing ${name(run)}${more ? ` <span class="dim">+${more}</span>` : ""}</span></span>`);
    else if (more) parts.push(`<span class="row"><span class="pausemark"></span><span class="grow">${plural(more, "import")} waiting for the iPod</span></span>`);
    if (need) parts.push(`<a class="need" id="imp-need"><i data-i="alert"></i>${plural(need, "import")} need${need === 1 ? "s" : ""} you</a>`);
    line.innerHTML = parts.join("");
    line.classList.toggle("hidden", !parts.length);
    icons(line);
    const a = $("#imp-need", line); if (a) a.onclick = () => setView("imports");
  }
  const changed = IMP.attention !== null && IMP.attention !== need;
  IMP.attention = need;
  if (S.view === "imports" && (sends.length || changed || Date.now() - IMP.fetched > 10000)) loadImports();
}
async function loadImports() {
  if (IMP.busy) return;
  IMP.busy = true;
  try { IMP.list = await api("imports"); IMP.fetched = Date.now(); } catch (e) { console.warn(e); } finally { IMP.busy = false; }
  if (S.view === "imports") renderImports($("#view"));
}
/* An import this window started has ended: say so quietly; only one that needs you asks for more */
async function importFinished(j) {
  const r = j.result || {}, what = r.album || j.title.replace(/^Import /, "").replace(/ \(automation\)$/, "");
  if (j.state === "failed") {  // the reason as History words it (the cleaner's own words are in the log)
    const e = await api("imports").then(l => l.find(x => x.job === j.id), () => null);
    toast(`Couldn't import ${what}: ${(e && e.reasons[0]) || (j.error || "").replace(/^\w+: /, "")}`, "bad", () => setView("imports"));
  }
  else if (j.verdict === "REVIEW") toast(`${what} needs you: ${((r.concerns || [])[0] || {}).reason || "have a look"}. Click to review.`, "warn", () => r.review && openReview(r.review));
  else if (j.verdict === "CHECK") toast(`${what} was sent, but the iPod didn't show all of it. See History.`, "bad", () => setView("imports"));
  else toast(importOutcome(what, r), "ok");
  if (S.view === "imports") loadImports();
  await loadLibrary();
}
/* What an import did, in the plan's words: a check that found nothing to do must not read like an album skipped */
function importOutcome(what, r) {
  const c = (r.plan && r.plan.counts) || {}, same = c.same || 0;
  const did = IMP_COUNTS.filter(([k]) => k !== "same" && c[k]).map(([k, w]) => `${c[k]} ${w}`).join(", ");
  if (!r.ops) return same ? `${what}: all ${plural(same, "song")} checked against the iPod and already match the folder. Nothing to change.`
                          : `${what}: checked against the iPod, which already matches the folder. Nothing to change.`;
  if (r.plan && r.plan.renamed_from) return `${what} is renamed on the iPod, from ${r.plan.renamed_from.album}${c.add ? ` (${plural(c.add, "song")} added)` : ""}.`;
  if (r.plan && r.plan.mode === "new") return `${what} is on the iPod${c.add ? ` (${plural(c.add, "song")})` : ""}.`;
  return `${what} is updated on the iPod${did ? `: ${did}` : ""}${did && same ? `; ${same} unchanged` : ""}.`;
}
/* The album's cover on the iPod, else (not sent yet: stopped for review, failed) the one in its folder */
function impCover(e) {
  const a = e.album && S.lib.albums.find(x => x.album === e.album && x.album_artist === e.album_artist);
  const src = a && a.art ? `${artUrl(a.art)}&s=64` : e.folder ? `/api/imports/${encodeURIComponent(e.uid)}/art?s=64&t=${encodeURIComponent(T)}` : "";
  return `<div class="mini">${src ? `<img loading="lazy" src="${src}" data-optional alt="">` : ""}</div>`;
}
function impFiled(e) {         // filing (pomona/filing.py): the folder moved to done, or why it stayed
  const f = e.filed;
  if (!f) return "";
  const parent = path => (path || "").split(/[\\/]/).filter(Boolean).slice(-2, -1)[0] || "";
  return f.moved_to ? `<span class="chip green">Moved to ${esc(parent(f.moved_to))}</span>`
    : `<span class="chip" title="${esc(f.why || "")}">Stayed in ${esc(parent(e.folder))}</span>`;
}
function impRow(e) {
  const todo = ["review", "waiting", "running"].includes(e.outcome);
  const counts = e.outcome === "failed" ? "" : IMP_COUNTS.filter(([k]) => e.counts[k]).map(([k, w, c]) => todo
    ? `<span class="chip">${e.counts[k]} ${IMP_TODO[k]}</span>` : `<span class="chip ${c}">${e.counts[k]} ${w}</span>`).join("");
  const many = ((S.status || {}).devices || []).length > 1;  // with several iPods, which one it went to
  const sub = [e.album_artist, e.renamed_from ? `renamed from ${e.renamed_from}` : "", e.files ? `${plural(e.files.length, "song")} from ${(e.folder || "").split(/[\\/]/).pop()}` : (e.album ? "" : e.folder), many && e.ipod_name ? `to ${e.ipod_name}` : ""].filter(Boolean).map(esc).join(" · ");
  const open = IMP.open.has(e.uid);
  return `<div class="imp-row${e.attention ? " att" : ""}${open ? " open" : ""}" data-uid="${esc(e.uid)}">
    <div class="hd">${impCover(e)}<div class="what"><b>${esc(impWhat(e))}</b><small>${sub}</small></div>
      <span class="chips">${e.outcome === "running" ? '<span class="spin sm"></span>' : ""}<span class="chip ${IMP_CHIP[e.outcome] || ""}">${esc(IMP_LABEL[e.outcome] || e.outcome)}</span>${counts}${impFiled(e)}</span>
      <span class="dim small when">${esc(impWhen(e.created))}</span></div>
    ${e.reasons.length && (e.attention || open) ? `<div class="reasons">${e.reasons.map(x => `<div>${esc(x)}</div>`).join("")}</div>` : ""}
    ${e.attention ? `<div class="btns">${e.outcome === "review" ? '<button class="primary rv">Review</button>' : ""}${e.outcome === "failed" && (e.asks || []).includes("genre") ? '<button class="primary gn">Choose a genre</button>' : ""}<button class="dm">Dismiss</button></div>` : ""}
    ${open ? `<div class="detail">${impDetail(IMP.detail.get(e.uid))}</div>` : ""}</div>`;
}
/* An import that stopped because no song has a genre and none was found: the owner names one, and it imports again */
function chooseGenre(e) {
  const known = [...new Set(S.lib.albums.map(a => a.genre).filter(Boolean))].sort((a, b) => a.localeCompare(b));
  const name = e.album || (e.folder || "").split(/[\\/]/).pop();
  modal(`<h3>Choose a genre for ${esc(name)}</h3>
    <p>No song has one, and neither your library nor Apple has one for this artist. It goes on every song, and into your files once the album is sent.</p>
    <input id="g-in" list="g-list" maxlength="60" placeholder="Genre" style="width:100%"><datalist id="g-list">${known.map(g => `<option value="${esc(g)}">`).join("")}</datalist>
    <div class="btns"><button id="g-x">Cancel</button><button class="primary" id="g-go" disabled>Import with this genre</button></div>`, m => {
    const inp = $("#g-in", m), go = $("#g-go", m);
    inp.oninput = () => { go.disabled = !inp.value.trim(); };
    $("#g-x", m).onclick = closeModal;
    go.onclick = async () => {
      const genre = inp.value.trim(); closeModal();
      await api("dismiss", {uid: e.uid}).catch(() => {});
      startPreview(e.folder, {files: e.files || undefined, genre});
      loadImports();
    };
    inp.focus();
  });
}
function impDetail(d) {
  if (!d) return '<div class="dim small">Loading…</div>';
  const home = d.tag_backup ? d.tag_backup.replace(/[\\/]$/, "") : null;  // each song's old tags, within that folder
  const where = f => home && f.startsWith(home) ? f.slice(home.length + 1) : f;
  const songs = d.songs.map(s => `<div class="pl"><b class="tag-${s.action}">${IMP_ACT[s.action] || esc(s.action)}</b><span class="dim">${s.n != null ? String(s.n).padStart(2, "0") : ""}</span>
      <div>${esc(s.title)}${s.plays ? ` <span class="dim small">· ${s.plays} plays kept</span>` : ""}
        ${(s.reasons || []).length && s.action !== "add" ? `<div class="why">${esc(s.reasons.join("; "))}</div>` : ""}
        ${s.tag_changes.length ? `<div class="why">Tags: ${esc(s.tag_changes.join("; "))}</div>` : ""}
        ${s.renamed_to ? `<div class="why">Renamed to ${esc(s.renamed_to)}</div>` : ""}
        ${s.old_tags ? `<div class="why path">Old tags kept: ${esc(where(s.old_tags))}</div>` : ""}</div></div>`).join("");
  const sent = !["review", "failed", "waiting", "running", "cancelled"].includes(d.outcome);
  return `${d.error && d.outcome === "failed" ? `<div class="note red">${esc(d.error)}</div>` : ""}
    ${d.problems.length ? `<div class="note amber">${esc(d.problems.join("; "))}</div>` : ""}
    ${d.filed && d.filed.why ? `<div class="note">The folder stayed where it is: ${esc(d.filed.why)}.</div>` : ""}
    ${!sent && d.outcome !== "waiting" && d.outcome !== "running" ? '<div class="dim small">Nothing was sent to the iPod.</div>' : ""}
    ${d.outcome === "review" && d.review ? reviewBlocks(d.review) : ""}
    ${songs ? `<div class="plan">${songs}</div>` : ""}
    ${d.tag_backup ? `<div class="dim small foot">Old tags saved in <span class="path">${esc(d.tag_backup)}</span>. To put them back: <code>${esc(d.restore)}</code></div>` : ""}
    ${d.log.length ? `<details><summary>Log</summary><pre>${esc(d.log.join("\n"))}</pre></details>` : ""}`;
}
async function impFetch(uid) {
  try { IMP.detail.set(uid, {...await api("imports/" + uid), at: Date.now()}); } catch (e) { IMP.open.delete(uid); toast(e.message, "bad"); }
  renderImports($("#view"));
}
function impToggle(uid) {
  if (IMP.open.has(uid)) IMP.open.delete(uid); else { IMP.open.add(uid); impFetch(uid); }
  renderImports($("#view"));
}
/* History in three parts (3 Dec 2026): what needs you on top, then what is still going, then the finished ones, folded
   away by day while anything above them waits (open otherwise, or as the owner last left them) */
const IMP_GOING = ["running", "waiting"];
function impDay(t) {
  if (!t) return "Earlier";
  const d = new Date(t * 1000), day = x => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const ago = Math.round((day(new Date()) - day(d)) / 86400000);
  return ago === 0 ? "Today" : ago === 1 ? "Yesterday" : d.toLocaleDateString(undefined, {weekday: "long", month: "short", day: "numeric"});
}
function impSections() {
  const need = IMP.list.filter(e => e.attention), going = IMP.list.filter(e => !e.attention && IMP_GOING.includes(e.outcome));
  const done = IMP.list.filter(e => !e.attention && !IMP_GOING.includes(e.outcome));
  const days = [];
  for (const e of done) { const d = impDay(e.created); if (!days.length || days.at(-1)[0] !== d) days.push([d, []]); days.at(-1)[1].push(e); }
  const open = IMP.doneOpen ?? !(need.length || going.length);
  return (need.length ? `<section class="imp-sec need"><h3><i data-i="alert"></i>Needs you<span class="chip amber">${need.length}</span></h3><div class="imps">${need.map(impRow).join("")}</div></section>` : "")
    + (going.length ? `<section class="imp-sec"><h3>In progress</h3><div class="imps">${going.map(impRow).join("")}</div></section>` : "")
    + (done.length ? `<details class="imp-sec done"${open ? " open" : ""}><summary><b>Finished</b><span class="dim">${plural(done.length, "import")}${need.length ? "" : ", nothing needs you"}</span></summary>
        ${days.map(([d, es]) => `<div class="imp-day">${esc(d)}</div><div class="imps">${es.map(impRow).join("")}</div>`).join("")}</details>` : "");
}
function renderImports(el) {
  if (S.view !== "imports") return;
  $("#title").textContent = "History";
  if (!IMP.fetched) { el.innerHTML = '<div class="empty"><span class="spin"></span></div>'; loadImports(); return; }
  for (const e of IMP.list) {  // a detail read before the list goes stale once its import moved on
    const d = IMP.detail.get(e.uid);
    if (d && d.at < IMP.fetched && (d.outcome !== e.outcome || d.finished !== e.finished || d.dismissed !== e.dismissed)) {
      IMP.detail.delete(e.uid); if (IMP.open.has(e.uid)) impFetch(e.uid);
    }
  }
  el.innerHTML = IMP.list.length ? impSections()
    : `<div class="empty"><i data-i="inbox" style="width:44px;height:44px"></i><b>No imports yet</b><span>Drag album folders or songs onto the window, or use Import. Each one shows here with what it changed.</span></div>`;
  const fin = $("details.imp-sec.done", el);
  if (fin) $("summary", fin).onclick = () => { IMP.doneOpen = !fin.open; };  // the owner's choice holds across refreshes
  icons(el);
  mountReviewBlocks(el);
  $$(".imp-row", el).forEach(row => {
    const uid = row.dataset.uid, e = IMP.list.find(x => x.uid === uid);
    $(".hd", row).onclick = () => impToggle(uid);
    const rv = $(".rv", row), dm = $(".dm", row), gn = $(".gn", row);
    if (gn) gn.onclick = () => chooseGenre(e);
    if (rv) rv.onclick = async () => { const d = IMP.detail.get(uid) || await api("imports/" + uid); if (d.review) openReview(d.review, uid); else toast("Nothing to review: import it again.", "bad"); };
    if (dm) dm.onclick = async () => { await api("dismiss", {uid}); e.attention = false; poll(); loadImports(); };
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
