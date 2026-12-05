/* Pomona UI: the Cleanup view, the one place for things to fix. Each kind of cleanup is a tool registered on the server
   (pomona/cleanup, read with GET /api/cleanup, which also works out every tool's badge); this module draws a tab for
   each, mounts the chosen tool's own UI module under the tabs, and keeps the sidebar's badge (the sum of the tools'
   badges) fresh. Loaded after app.js and before the tools' modules, which register themselves with cleanupUI(). No
   inline handlers: the Content-Security-Policy allows none. */
"use strict";

ICONS.broom = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M20 4l-7.5 7.5"/><path d="M10 10l4 4"/><path d="M10 10c-3 .5-5.5 3-6.5 6.5L3 21l4.5-.5c3.5-1 6-3.5 6.5-6.5"/><path d="M8 15.5 6 19M11 16.5 9.5 19.5"/></svg>';
icons($("#nav"));

const CL = {tools: [], ui: {}, tool: null, at: 0, busy: false, again: false, running: false};

/* A tool's UI module registers itself under its ui id (the registry's "ui"): {icon, render(el)}. render draws the
   tool into el; the module may draw itself again later into cleanupBody(<tool id>). */
function cleanupUI(id, mod) { CL.ui[id] = mod; }
/* Where a tool draws while the Cleanup view shows it; null while it doesn't. A tool of Pomona's own that a plugin's
   tool took the place of (its "with") draws in its own part of that tool's tab. */
function cleanupBody(id) {
  if (S.view !== "cleanup") return null;
  return CL.tool === id ? $("#cl-tool") : $(`.cl-with[data-tool="${CSS.escape(id)}"]`);
}
/* Cleanup, on one tool's tab (a plugin placed in Cleanup is opened this way: plugins.js openPlugin) */
function cleanupOpen(id) { CL.tool = id; if (S.view === "cleanup") renderCleanup($("#view")); else setView("cleanup"); }
/* A tool's module calls this when the user settled something (and app.js when the library is read again), so the
   badges follow at once */
function cleanupRefresh() { return clLoad(); }
/* For the tools' modules: albums from the library, each with a count, opening the album when clicked */
function cleanupAlbums(albums, count) {
  return `<div class="list">${albums.map(a => `<div class="li" data-id="${esc(a.id)}"><div class="mini">${a.art ? `<img loading="lazy" src="${artUrl(a.art)}" data-optional alt="">` : ""}</div>
    <div style="min-width:0"><div>${esc(a.album)}</div><div class="small muted">${esc(a.album_artist)}</div></div><span class="cnt warn">${count(a)}</span></div>`).join("") || '<p class="dim">None.</p>'}</div>`;
}
document.addEventListener("click", e => {
  const li = S.view === "cleanup" && e.target.closest("#cl-body .li[data-id]");
  if (li) setView("album", li.dataset.id);
});

async function clLoad() {
  if (CL.busy) { CL.again = true; return; }  // asked again mid-read: read once more after, so nothing newer is missed
  CL.busy = true;
  try { CL.tools = await api("cleanup"); CL.at = Date.now(); } catch (e) { console.warn(e); } finally { CL.busy = false; }
  clBadges();
  if (CL.again) { CL.again = false; return clLoad(); }
}
const clSentence = s => { s = String(s || "").trim(); return s ? s.charAt(0).toUpperCase() + s.slice(1) + (/[.!?]$/.test(s) ? "" : ".") : ""; };
/* A tab's tooltip: what the tool does, and why it isn't fully set up when it isn't */
const clTip = t => [t.summary, t.state.ready ? "" : clSentence(t.state.note)].filter(Boolean).join(" ");
/* The sidebar's count and each tab's, updated in place so a tool's own screen is never drawn again for them */
function clBadges() {
  const n = CL.tools.reduce((k, t) => k + (t.badge || 0), 0), c = $("#c-cleanup");
  if (c) { c.textContent = n || ""; c.title = CL.tools.filter(t => t.badge).map(t => `${t.title}: ${t.badge} waiting for you`).join(" · "); }
  for (const t of CL.tools) {
    const tab = $(`.cl-tab[data-tool="${CSS.escape(t.id)}"]`); if (!tab) continue;
    $(".cnt", tab).textContent = t.badge || ""; tab.title = clTip(t);
  }
}

/* ---------- the view ---------- */
function renderCleanup(el) {
  if (!CL.at) {
    el.innerHTML = `<div class="empty"><span class="spin"></span></div>`;
    clLoad().then(() => { if (S.view === "cleanup" && CL.at) renderCleanup($("#view")); });
    return;
  }
  if (!CL.tools.some(t => t.id === CL.tool)) CL.tool = CL.tools.length ? CL.tools[0].id : null;
  const t = CL.tools.find(x => x.id === CL.tool);
  if (!t) { el.innerHTML = `<div class="empty"><b>No cleanup tools</b></div>`; return; }
  // a plugin placed in Cleanup: its plans first (plugins.js); then the tool's own screen; then those of the tools of
  // Pomona's own it took the place of (3 Dec 2026: Explicit content, with the iPod's explicit flags under it)
  const withs = t.with || [];
  el.innerHTML = `<div class="cl-tabs" role="tablist">${CL.tools.map(clTab).join("")}</div>
    <div id="cl-body">${t.plugin ? '<div id="cl-plans"></div>' : ""}<div id="cl-tool"></div>${withs.map(w => `<div class="cl-with" data-tool="${esc(w.id)}"></div>`).join("")}</div>${clLeftover()}`;
  icons(el);
  $$(".cl-tab", el).forEach(b => b.onclick = () => { if (b.dataset.tool !== CL.tool) { CL.tool = b.dataset.tool; renderCleanup(el); } });
  if (t.plugin && typeof pluginPlans === "function") pluginPlans($("#cl-plans", el), t.plugin, true);
  for (const w of withs) clDraw(w, $(`.cl-with[data-tool="${CSS.escape(w.id)}"]`, el));
  return clDraw(t, $("#cl-tool", el));
}
function clDraw(t, at) {
  const mod = CL.ui[t.ui];
  if (mod) return mod.render(at);
  at.innerHTML = `<div class="empty"><b>${esc(t.title)}</b><span>This window has no screen for this tool yet.</span></div>`;
}
/* Leftover album records: nothing to do about them, so a line under every tool rather than a tool */
function clLeftover() {
  const n = (S.lib.stats || {}).empty_album_records || 0;
  return n ? `<p class="cl-foot dim small"><b>Leftover album records:</b> ${n.toLocaleString()} empty album record${n > 1 ? "s" : ""}, left by years of copy-delete-copy. The sync protocol has no way to delete an album record; the iPod drops them on its own terms. They are invisible in the Music app.</p>` : "";
}
function clTab(t) {
  const on = t.id === CL.tool, icon = (CL.ui[t.ui] || {}).icon || "broom";
  return `<button class="cl-tab${on ? " on" : ""}" role="tab" aria-selected="${on}" data-tool="${esc(t.id)}" title="${esc(clTip(t))}">
    <i data-i="${esc(icon)}"></i>${esc(t.title)}<span class="cnt warn">${t.badge || ""}</span></button>`;
}

/* The badges follow the tools while the view is open or one of their jobs is queued or running, and once more after */
setInterval(() => {
  if (!T) return;
  const kinds = new Set(CL.tools.flatMap(t => t.jobs || []));
  const running = ((S.status || {}).active || []).some(j => kinds.has(j.kind));
  if (S.view === "cleanup" || running || CL.running) clLoad();
  CL.running = running;
  const t = S.view === "cleanup" && CL.tools.find(x => x.id === CL.tool), at = $("#cl-plans");
  if (t && t.plugin && at && typeof pluginPlans === "function") pluginPlans(at, t.plugin);   // drawn again only when they change
}, 4000);
if (T) clLoad();
