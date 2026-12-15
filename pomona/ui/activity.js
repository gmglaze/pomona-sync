/* Pomona UI: Activity, one place for everything Pomona is doing (the owner's decision, 13 Dec 2026). It took in
   History (every import, now under Done), New (the album folders waiting in the incoming folder, now Ready to import) and
   the plugins' pages (their plans, now rows like any other). GET /api/activity (pomona/activity.py) gives one row per
   thing: an import, a plugin's plan, a job nobody else shows, a new album; an album that a plan converts and sends
   is one row through all its stages. Each row has a cover (or an icon), a title, a small source label, its state, one
   line saying what is happening or what is needed, a bar while it runs, and its buttons. Opening it shows its steps,
   its log, what an import changed song by song, and a plugin's own panel (activityPanel in app.js: Explicit
   content's songs to listen to, keep or clean).

   The groups: Needs you (always open), Under way, Ready to import, and Done (folded, searchable, "Show more"). The
   sidebar's badge counts what needs you from every source; a small spinner shows while work runs and nothing does.
   A toast that says something needs you opens its row here (openActivity), scrolled to and open.

   Loaded after app.js; built on its helpers (api, esc, $, $$, icons, toast, poll, setView, openSettings, openSheet,
   openReview, startPreview, handlePaths, S, PLUGIN_UI) and, at run time, plugins.js's (loadPlugins, plStep, plJobs, PL).
   No inline handlers: the Content-Security-Policy allows none. */
"use strict";

ICONS.inbox = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M4 13h4l1.5 3h5L16 13h4"/><path d="M5 5h14l1 8v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1v-5l1-8z"/><path d="M12 6v6m-2.5-2.5L12 12l2.5-2.5"/></svg>';
ICONS.sparkle = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v4M12 17v4M3 12h4M17 12h4M6 6l2.5 2.5M15.5 15.5 18 18M6 18l2.5-2.5M15.5 8.5 18 6"/></svg>';
ICONS.zip = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M6 3h9l4 4v14H6z"/><path d="M11 3v2m0 2v2m0 2v2m-1 2h2v3h-2z"/></svg>';

/* rows: the last answer; open: the rows you opened; detail: an import's changes or a job's log, by row id; plugin: the
   plugin Activity is shown for ("" for everything); doneOpen: Done unfolded (null: as it starts, folded); more: how many
   of Done are shown; focus: the row to open and bring into view once drawn ({id} or {import} or {folder}) */
const ACT = {rows: null, at: 0, busy: false, sig: "", open: new Set(), detail: new Map(), plugin: "", doneOpen: null,
             more: 40, focus: null, need: null, noCover: new Set()};
const ACT_GROUPS = [["need", "Needs you"], ["running", "Under way"], ["ready", "Ready to import"], ["done", "Done"]];
const ACT_ICON = {import: "inbox", new: "sparkle", pomona: "pulse"};
const IMP_COUNTS = [["add", "added", "green"], ["update", "updated", "teal"], ["replace", "replaced", "amber"], ["remove", "removed", "red"], ["same", "same", ""]];
const IMP_ACT = {add: "Add", replace: "Replace", update: "Fix tags", remove: "Remove", keep: "Not in folder", same: "Unchanged"};
const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
const actWhen = t => t ? new Date(t * 1000).toLocaleString(undefined, {dateStyle: "medium", timeStyle: "short"}) : "";

/* ---------- the sidebar: one badge for everything that needs you, a spinner while work runs, and a quiet line ---------- */
function actStatus(st) {
  const a = st.activity || {need: 0, running: 0}, el = $("#c-act");
  if (el) {
    const need = a.need || 0, running = a.running || 0;
    el.className = "cnt" + (need ? " warn" : running ? " run" : "");
    el.innerHTML = need ? String(need) : running ? '<span class="spin sm"></span>' : "";
    el.title = need ? `${plural(need, "thing")} need${need === 1 ? "s" : ""} you` : running ? `${plural(running, "thing")} under way` : "";
  }
  actLine(st);
  const changed = ACT.need !== null && ACT.need !== a.need;
  ACT.need = a.need;
  if (S.view === "activity") loadActivity(changed);
}
/* The quiet line under the sidebar while an import runs or waits for the iPod (what needs you is the badge's) */
function actLine(st) {
  const line = $("#impline"); if (!line) return;
  const sends = (st.active || []).filter(j => j.kind === "send"), run = sends.find(j => j.state === "running");
  const more = sends.length - (run ? 1 : 0), name = j => esc(j.title.replace(/^(Import|Send) /, "").replace(/ \(automation\)$/, ""));
  line.innerHTML = run ? `<a class="row" id="imp-run"><span class="spin sm"></span><span class="grow">Importing ${name(run)}${more ? ` <span class="dim">+${more}</span>` : ""}</span></a>`
    : more ? `<a class="row" id="imp-run"><span class="pausemark"></span><span class="grow">${plural(more, "import")} waiting for the iPod</span></a>` : "";
  line.classList.toggle("hidden", !sends.length);
  const a = $("#imp-run", line); if (a) a.onclick = () => openActivity();
}

/* ---------- opening Activity on a row or a plugin ---------- */
/* to: {id} a row, {import: uid} an import's row, {folder} the newest row of an album folder, {plugin} everything one
   plugin is doing; nothing for all of Activity */
function openActivity(to) {
  to = to || {};
  ACT.plugin = to.plugin || "";
  ACT.focus = to.id || to.import || to.folder ? to : null;
  ACT.sig = "";
  setView("activity");
  loadActivity(true);
}
function actFind(f) {
  const key = x => String(x || "").replace(/[\\/]+$/, "").toLowerCase();
  const plan = r => (r.detail.plans || []).some(p => `plan:${p.plugin}:${p.id}` === f.id)   // a plan that joined an import's row
    || (r.links.plan && `plan:${r.links.plan.plugin}:${r.links.plan.id}` === f.id);
  return (ACT.rows || []).find(r => (f.id && (r.id === f.id || plan(r))) || (f.import && r.links.import === f.import)
    || (f.folder && key(r.links.folder) === key(f.folder)));
}

/* ---------- loading ---------- */
async function loadActivity(force) {
  if (ACT.busy || (!force && Date.now() - ACT.at < 2500)) return;
  ACT.busy = true;
  try { ACT.rows = await api("activity"); ACT.at = Date.now(); } catch (e) { console.warn(e); if (!ACT.rows) ACT.rows = []; }
  finally { ACT.busy = false; }
  if (S.view === "activity") renderActivity();
}

/* ---------- a row ---------- */
function actCover(r) {
  const icon = ACT_ICON[r.source.id] || (r.state === "zip" ? "zip" : "plug");
  const ph = `<div class="ph"><i data-i="${esc(r.state === "zip" ? "zip" : icon)}"></i></div>`;
  if (!r.cover || ACT.noCover.has(r.cover)) return `<div class="mini">${ph}</div>`;
  const src = `${r.cover}${r.cover.includes("?") ? "&" : "?"}s=80&t=${encodeURIComponent(T)}`;
  return `<div class="mini">${ph}<img loading="lazy" alt="" data-cover="${esc(r.cover)}" src="${esc(src)}"></div>`;
}
function actProgress(r) {
  const p = r.progress;
  if (!p) return "";
  return `<div class="jprog"><div class="bar"><span style="width:${+p.pct || 0}%"></span></div><small>${+p.pct || 0}% done${p.left_s !== null && p.left_s !== undefined ? ` &middot; ${jobLeft(p.left_s)} left` : ""}</small></div>`;
}
/* A row's buttons: its own (Send first on a new album), then the plugins' buttons for a new album (newAlbumAction)
   under one Actions menu, so Send leads and a plugin's button (Explicit cleanup) isn't the album's other button
   (14 Dec 2026) */
function actButtons(r) {
  const own = r.actions.map((a, i) => `<button class="${a.primary ? "primary " : ""}act-b" data-i="${i}">${esc(a.label)}</button>`);
  const more = r.state === "new" ? shownOf(PLUGIN_UI.newActs) : [];
  if (more.length) own.push(`<span class="act-actions"><button class="act-acts" aria-haspopup="menu" aria-expanded="false">Actions &#9662;</button>`
    + `<div class="imp-menu act-menu hidden" role="menu">${more.map(([id, x]) => `<button role="menuitem" data-new-act="${esc(id)}" title="${esc(x.title || "")}">${esc(x.label)}</button>`).join("")}</div></span>`);
  return own.length ? `<div class="btns">${own.join("")}</div>` : "";
}
const actMenus = (except = null) => $$(".act-menu").forEach(m => { if (m !== except) { m.classList.add("hidden"); m.previousElementSibling.setAttribute("aria-expanded", "false"); } });
document.addEventListener("click", () => actMenus());
document.addEventListener("keydown", e => { if (e.key === "Escape") actMenus(); });
function actCounts(r) {
  const c = (r.detail || {}).counts;
  if (!c || r.group !== "done" || r.state === "failed") return "";
  return IMP_COUNTS.filter(([k]) => c[k] && k !== "same").map(([k, w, col]) => `<span class="chip ${col}">${c[k]} ${w}</span>`).join("");
}
/* Filing (pomona/filing.py) on a finished import: the folder moved to done, or why it stayed */
function actFiled(r) {
  const f = (r.detail || {}).filed;
  if (!f || r.group !== "done") return "";
  const parent = path => (path || "").split(/[\\/]/).filter(Boolean).slice(-2, -1)[0] || "";
  return f.moved_to ? `<span class="chip green">Moved to ${esc(parent(f.moved_to))}</span>`
    : `<span class="chip" title="${esc(f.why || "")}">Stayed in ${esc(parent(r.links.folder))}</span>`;
}
/* A new album's E (explicit) or Clean, so the owner knows whether Explicit cleanup is worth opening (14 Dec 2026):
   from a CLEAN or EXPLICIT marker in its names or titles, else Apple's match (readycheck.py) */
function actExplicit(r) {
  const d = r.state === "new" ? (r.detail.album || {}) : {};
  if (d.explicit === "explicit") {
    const n = d.explicit_songs, why = n ? `Apple Music marks ${plural(n, "song")} of this album explicit` : "Marked explicit in its name or song titles";
    return `<span class="chip e-badge" title="${esc(why)}" aria-label="Explicit">E</span>`;
  }
  return d.explicit === "clean" ? `<span class="chip green" title="A clean version: marked so in its name or song titles, or Apple's clean edition">Clean</span>` : "";
}
/* An album a matching plugin decided (14 Dec 2026, a ready album or an import): a small chip, "Matched by <plugin>", with
   the model, its confidence and its one-line reason on hover and in the row's detail (activity.py _match, imports.py) */
function actAi(r) {
  const a = (r.detail || {}).match;
  if (!a || !a.by || !(r.state === "new" ? a.model : a.decided)) return "";
  const sure = a.confidence === null || a.confidence === undefined ? "" : `, ${+a.confidence} sure`;
  return `<span class="chip ai-chip" title="${esc(`${a.model}${sure}: ${a.reason || ""}`)}">Matched by ${esc(a.by)}</span>`;
}
/* A new album's folder named for one act that holds another's songs (readycheck.py; 14 Dec 2026): one amber line */
const actWarn = r => r.state === "new" && (r.detail || {}).warn ? `<span class="line warn">${esc(r.detail.warn)}</span>` : "";
/* Whether a row names who is doing the work: a plugin's rows do ("Convert to MP3", then its state); Pomona's own,
   an import or a new album, show their state alone ("Importing", not "Import" beside it; 14 Dec 2026) */
const actSrc = r => r.source.id !== "import" && r.source.id !== "new";
function actRow(r) {
  const open = ACT.open.has(r.id), many = ((S.status || {}).devices || []).length > 1;
  const sub = r.sub && (many || !/ · to /.test(r.sub)) ? r.sub : (r.sub || "").replace(/ · to .*$/, "");
  return `<div class="act-row${r.group === "need" ? " att" : ""}${open ? " open" : ""}" data-id="${esc(r.id)}">
    <div class="hd" role="button" tabindex="0" aria-expanded="${open}">${actCover(r)}
      <div class="what"><b>${esc(r.title)}</b><small>${esc(sub)}</small><span class="line${r.group === "need" ? " need" : ""}">${esc(r.line)}</span>${actWarn(r)}</div>
      <span class="chips">${actSrc(r) ? `<span class="src">${esc(r.source.name)}</span>` : ""}${r.group === "running" && r.state === "running" ? '<span class="spin sm"></span>' : ""}${actSrc(r) && r.label === r.source.name ? "" : `<span class="chip ${esc(r.tone)}">${esc(r.label)}</span>`}${actExplicit(r)}${actAi(r)}${actCounts(r)}${actFiled(r)}</span>
      <span class="dim small when">${esc(actWhen(r.when))}</span></div>
    ${actProgress(r)}${actButtons(r)}
    ${open ? `<div class="detail">${actDetail(r)}</div>` : ""}</div>`;
}

/* ---------- a row opened: its plans, steps, log, changes and a plugin's panel ---------- */
function actDetail(r) {
  const d = r.detail || {}, parts = [];
  if ((d.reasons || []).length > 1) parts.push(`<div class="reasons">${d.reasons.map(x => `<div>${esc(x)}</div>`).join("")}</div>`);
  if (d.summary && d.summary !== r.line) parts.push(`<div class="dim small">${esc(d.summary)}</div>`);
  if (r.state === "new" && d.match) {
    const m = d.match, who = m.by || "The matching plugin";
    parts.push(m.model ? `<div class="dim small">${esc(who)}, ${esc(m.model)}, ${m.confidence ?? "?"} sure: ${esc(m.reason)}</div>`
      : `<div class="dim small">${esc(who)} couldn't decide for this one (${esc(m.unable)}): the rules decided.</div>`);
  }
  if (d.note && r.group !== "need") parts.push(`<div class="note${r.tone === "red" ? " red" : ""}">${esc(d.note)}</div>`);
  if (d.owner_only && r.state === "waiting") parts.push('<div class="dim small">Bulk work: it starts only when you press Go, even when hands-off.</div>');
  if ((d.jobs || []).length > 1 || (d.jobs || []).some(j => j.state === "failed")) parts.push(plJobs({jobs: d.jobs}));
  for (const p of d.plans || []) parts.push(`<div class="dim small">${esc(p.title)}: ${esc(p.label)}</div>`);
  const panel = d.panel && PLUGIN_UI.panels.get(d.panel);
  if (panel && pluginOn(panel.plugin)) {
    try { parts.push(`<div class="act-panel" data-panel="${esc(d.panel)}">${panel.html(r) || ""}</div>`); } catch (e) { console.warn(e); }
  }
  if ((d.steps || []).length) parts.push(`<ol class="pl-steps">${d.steps.map(plStep).join("")}</ol>`);
  if (d.changes) parts.push(impDetail(ACT.detail.get(r.id)));
  else if (r.links.job && d.log) parts.push(actLog(ACT.detail.get(r.id)));
  if (d.filed && d.filed.moved_to) parts.push(`<div class="dim small">The folder was moved to <span class="path">${esc(d.filed.moved_to)}</span>.</div>`);
  if (r.links.folder && !d.changes) parts.push(`<div class="dim small path">${esc(r.links.folder)}</div>`);
  return parts.join("") || '<div class="dim small">Nothing more to show.</div>';
}
function actLog(j) {
  if (!j) return '<div class="dim small">Loading…</div>';
  return `${j.error ? `<div class="note red">${esc(j.error)}</div>` : ""}${(j.log || []).length ? `<pre>${esc(j.log.join("\n"))}</pre>` : '<div class="dim small">Waiting its turn.</div>'}`;
}
/* Who matched an import's album, when a plugin did (14 Dec 2026): its one line, and Not this album, which tells the
   plugin the folder isn't this album, so the next import of it treats it as not on Apple Music */
function impMatch(d) {
  const m = d.match;
  if (!m || !m.by) return "";
  const can = m.decided && m.plugin && m.owner !== "not_this";
  return `<div class="note">${esc(m.line)}${can ? ` <button class="imp-not-this" data-plugin="${esc(m.plugin)}" data-folder="${esc(m.folder)}" data-sig="${esc(JSON.stringify(m.signature))}">Not this album</button>` : ""}</div>`;
}
/* What an import did, song by song */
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
  return `${impMatch(d)}${d.error && d.outcome === "failed" ? `<div class="note red">${esc(d.error)}</div>` : ""}
    ${d.problems.length ? `<div class="note amber">${esc(d.problems.join("; "))}</div>` : ""}
    ${d.filed && d.filed.why ? `<div class="note">The folder stayed where it is: ${esc(d.filed.why)}.</div>` : ""}
    ${!sent && d.outcome !== "waiting" && d.outcome !== "running" ? '<div class="dim small">Nothing was sent to the iPod.</div>' : ""}
    ${songs ? `<div class="plan">${songs}</div>` : ""}
    ${d.tag_backup ? `<div class="dim small foot">Old tags saved in <span class="path">${esc(d.tag_backup)}</span>. To put them back: <code>${esc(d.restore)}</code></div>` : ""}
    ${d.log.length ? `<details><summary>Log</summary><pre>${esc(d.log.join("\n"))}</pre></details>` : ""}`;
}
/* An opened row's changes (an import) or log (a job): asked again while it runs, or once it moved on */
async function actFetch(r) {
  const d = r.detail || {}, have = ACT.detail.get(r.id);
  const stale = !have || have.at < ACT.at && (r.group === "running" || have.state !== r.state);
  if (!stale) return;
  try {
    const got = d.changes ? await api("imports/" + d.changes) : r.links.job && d.log ? await api("jobs/" + r.links.job) : null;
    if (got) ACT.detail.set(r.id, {...got, at: Date.now(), state: r.state});
  } catch (e) { ACT.detail.set(r.id, {error: e.message, log: [], songs: [], problems: [], at: Date.now(), state: r.state}); }
  if (S.view === "activity" && ACT.open.has(r.id)) { ACT.sig = ""; renderActivity(); }
}

/* ---------- the view ---------- */
function actMatches(r) {
  if (ACT.plugin && r.plugin !== ACT.plugin && r.source.id !== ACT.plugin) return false;
  if (!S.q) return true;
  return `${r.title} ${r.sub} ${r.line} ${r.source.name}`.toLowerCase().includes(S.q.toLowerCase());
}
/* The albums a matching plugin held back, in the ready note's details, each with Offer anyway (14 Dec 2026) */
function actHeld(n) {
  const held = (n.detail || {}).held || [];
  if (!held.length) return "";
  const by = held[0].match.by || "the matching plugin";
  return `<details class="act-held"><summary class="dim small">${plural(held.length, "album")} ${esc(by)} held back</summary>${held.map(h => `<div class="pl">
    <div><b>${esc(h.title)}</b>${h.artist ? ` <span class="dim small">${esc(h.artist)}</span>` : ""}<div class="why">${esc(h.match.reason || "")}</div></div>
    <button class="act-offer" data-offer="${esc(h.path)}" data-plugin="${esc(h.match.plugin)}">Offer anyway</button></div>`).join("")}</details>`;
}
/* The owner's correction of a matching plugin's answer for an album folder (the plugin's own route); kept as a labelled
   example, sent nowhere. signature: the folder's as an import recorded it, for a folder that has moved since */
async function actCorrect(plugin, folder, action, signature) {
  await api(`plugin/${plugin}/correct`, {folder, action, ...(signature ? {signature} : {})});
  loadActivity(true);
}
/* A group; a note in it (state "note": Ready to import's albums still being checked against Apple Music, or not known
   there) is a line under its heading, not a row */
function actSection([g, title], rows) {
  const all = rows.filter(r => r.group === g), notes = all.filter(r => r.state === "note"), xs = all.filter(r => r.state !== "note");
  if (!all.length) return "";
  const said = notes.map(n => `<p class="dim small act-note">${esc(n.line)}</p>${actHeld(n)}`).join("");
  if (g !== "done") return `<section class="act-sec ${g}"><h3>${g === "need" ? '<i data-i="alert"></i>' : ""}${esc(title)}<span class="chip${g === "need" ? " amber" : ""}">${xs.length}</span></h3>${said}<div class="acts">${xs.map(actRow).join("")}</div></section>`;
  const open = ACT.doneOpen ?? !!S.q, shown = xs.slice(0, ACT.more);
  return `<details class="act-sec done"${open ? " open" : ""}><summary><b>Done</b><span class="dim">${xs.length}${rows.some(r => r.group === "need") ? "" : ", nothing needs you"}</span></summary>
    <div class="acts">${shown.map(actRow).join("")}</div>${xs.length > shown.length ? `<button class="act-more">Show more (${xs.length - shown.length} older)</button>` : ""}</details>`;
}
/* Shown for one plugin: what it says about itself (its status line and what it needs), Look now, and its Settings */
function actPluginHead() {
  if (!ACT.plugin) return "";
  const p = (PL.data || []).find(x => x.id === ACT.plugin);
  const sp = ((S.status || {}).plugins || []).find(x => x.id === ACT.plugin);
  if (!PL.data && !PL.busy) loadPlugins().then(() => { ACT.sig = ""; renderActivity(); });   // once, then from the status poll
  const name = (p && p.name) || (sp && sp.name) || ACT.plugin, st = (p && p.status) || {};
  return `<div class="act-plug"><div class="xp-intro"><b>${esc(st.line || (p && p.description) || name)}</b>${st.doing ? `<span class="muted">${esc(st.doing)}</span>` : ""}</div>
      ${p && p.watches ? '<button id="act-look"><i data-i="refresh"></i>Look now</button>' : ""}<button id="act-set"><i data-i="gear"></i>Settings</button><button id="act-all">Show everything</button></div>
    ${(st.needs || []).map(n => `<div class="note amber">${esc(n)}</div>`).join("")}
    ${p ? `<p class="dim small">${p.hands_off ? "Hands-off: what it finds goes straight through." : "Each plan waits for your Go."}${p.claims_drops ? (p.drop_go ? " Drops of its files go straight through." : " Drops of its files show their plan first.") : ""}</p>` : ""}`;
}
function renderActivity() {
  if (S.view !== "activity") return;
  const el = $("#view");
  const plugin = ACT.plugin && (((S.status || {}).plugins || []).find(x => x.id === ACT.plugin) || {}).name;
  $("#title").textContent = plugin ? `Activity: ${plugin}` : "Activity";
  if (!ACT.rows) { el.innerHTML = '<div class="empty"><span class="spin"></span></div>'; loadActivity(true); return; }
  const rows = ACT.rows.filter(actMatches);
  const focus = ACT.focus && actFind(ACT.focus);
  if (focus) ACT.open.add(focus.id);
  const sig = JSON.stringify([rows, [...ACT.open].sort(), ACT.doneOpen, ACT.more, S.q, ACT.plugin, [...ACT.detail.entries()].map(([k, v]) => [k, v.at])]);
  if (sig === ACT.sig && $(".act-page", el) && !focus) return;   // nothing changed: leave it as it is (a panel, a scroll)
  if (el.contains(document.activeElement) && document.activeElement.tagName === "SELECT") return;   // a choice being made
  ACT.sig = sig;
  const top = el.scrollTop, was = new Map($$(".act-row", el).map(n => [n.dataset.id, n]));
  el.innerHTML = `<div class="act-page">${actPluginHead()}${rows.length ? ACT_GROUPS.map(g => actSection(g, rows)).join("")
    : S.q ? `<div class="empty"><b>Nothing matches</b><span>Nothing here has "${esc(S.q)}" in it.</span></div>`
    : `<div class="empty"><i data-i="pulse" style="width:44px;height:44px"></i><b>Nothing going on</b><span>Drag album folders or songs onto the window, or use Import. Each one shows here, with what it changed.</span></div>`}</div>`;
  /* A row drawn just as it was keeps its node (14 Dec 2026): while a job runs, its progress changes every few seconds,
     and drawing every row again with it lost a click made just then and started an open panel over (a song playing in
     Explicit content's list stopped). Only the rows whose drawing changed are new. */
  const kept = new Set();
  for (const n of $$(".act-row", el)) {
    const html = n.outerHTML, o = was.get(n.dataset.id);
    if (o && o._drawn === html) { n.replaceWith(o); kept.add(o); } else n._drawn = html;
  }
  icons(el);
  el.scrollTop = top;
  actBind(el, rows, kept);
  for (const r of rows) if (ACT.open.has(r.id) && (r.detail.changes || (r.links.job && r.detail.log))) actFetch(r);
  if (focus) {
    ACT.focus = null;
    if (focus.group === "done") ACT.doneOpen = true;
    const row = $(`.act-row[data-id="${CSS.escape(focus.id)}"]`, el);
    if (row) { row.scrollIntoView({behavior: "smooth", block: "start"}); row.classList.add("act-flash"); setTimeout(() => row.classList.remove("act-flash"), 1800); }
    else if (focus.group === "done") { ACT.sig = ""; renderActivity(); }
  } else if (ACT.focus && ACT.rows.length) ACT.focus = null;   // not there (dismissed since, or gone)
}
function actBind(el, rows, kept = new Set()) {
  $$("img[data-cover]", el).filter(img => !kept.has(img.closest(".act-row"))).forEach(img => {
    const gone = () => { ACT.noCover.add(img.dataset.cover); img.remove(); };
    if (img.complete && !img.naturalWidth) gone(); else img.addEventListener("error", gone);
  });
  const fin = $("details.act-sec.done", el);
  if (fin) $("summary", fin).onclick = () => { ACT.doneOpen = !fin.open; };   // your choice holds across refreshes
  const more = $(".act-more", el); if (more) more.onclick = () => { ACT.more += 40; renderActivity(); };
  const set = $("#act-set", el); if (set) set.onclick = () => openSettings(typeof SET_GROUPS !== "undefined" && SET_GROUPS.has(ACT.plugin) ? ACT.plugin : "plugin:" + ACT.plugin);
  $$(".imp-not-this", el).forEach(b => b.onclick = async e => {
    e.stopPropagation(); b.disabled = true;
    try {
      await actCorrect(b.dataset.plugin, b.dataset.folder, "not_this", JSON.parse(b.dataset.sig));
      toast("Noted: the next import of this folder treats it as not on Apple Music.");
      b.textContent = "Noted";
    } catch (err) { b.disabled = false; toast(err.message, "bad"); }
  });
  $$(".act-offer", el).forEach(b => b.onclick = async e => {
    e.stopPropagation(); b.disabled = true;
    try { await actCorrect(b.dataset.plugin, b.dataset.offer, "offer"); toast("Offered: it is in Ready to import now."); } catch (err) { b.disabled = false; toast(err.message, "bad"); }
  });
  const all = $("#act-all", el); if (all) all.onclick = () => openActivity();
  const look = $("#act-look", el); if (look) look.onclick = async () => {
    look.disabled = true;
    try { const r = await api("plugin_look", {plugin: ACT.plugin}); toast(r.found ? `Found ${plural(r.found, "new thing")}.` : "Nothing new found."); }
    catch (e) { toast(e.message, "bad"); }
    loadActivity(true);
  };
  $$(".act-row", el).forEach(row => {
    const r = rows.find(x => x.id === row.dataset.id); if (!r) return;
    const hd = $(".hd", row), toggle = () => { ACT.open.has(r.id) ? ACT.open.delete(r.id) : ACT.open.add(r.id); renderActivity(); };
    hd.onclick = e => { if (!e.target.closest("button")) toggle(); };
    hd.onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(); } };
    $$(".act-b", row).forEach(b => b.onclick = () => actDo(r, r.actions[+b.dataset.i], b));
    const acts = $(".act-acts", row);
    if (acts) acts.onclick = e => {   // the Actions menu: opens under its button, one at a time
      e.stopPropagation();
      const m = acts.nextElementSibling, show = m.classList.contains("hidden");
      actMenus(m); m.classList.toggle("hidden", !show); acts.setAttribute("aria-expanded", String(show));
    };
    $$("[data-new-act]", row).forEach(b => b.onclick = async e => {   // a plugin's item for a new album (newAlbumAction)
      e.stopPropagation(); actMenus();
      const x = PLUGIN_UI.newActs.get(b.dataset.newAct), a = r.detail.album; if (!x || !a) return;
      b.disabled = true;
      try { await x.run({path: a.path, name: a.name, album: a.album, album_artist: a.album_artist}); } catch (err) { toast(err.message, "bad"); } finally { b.disabled = false; }
    });
    const pan = $(".act-panel", row), p = pan && PLUGIN_UI.panels.get(pan.dataset.panel);
    if (p && p.mount && !kept.has(row)) try { p.mount(pan, r); } catch (e) { console.warn(e); }   // a kept row's panel goes on
  });
}

/* ---------- a row's buttons ---------- */
async function actDo(r, a, b) {
  if (!a) return;
  const said = (x, kind) => x && toast(x, kind);
  const watch = res => ((res && res.jobs) || []).forEach(j => S.watching.add(j.id));
  b.disabled = true;
  try {
    if (a.id === "go") { watch(await api("plugin_go", {plugin: a.plugin, id: a.plan})); said(`Going ahead with "${r.title}".`); }
    else if (a.id === "skip") {
      await api("plugin_skip", {plugin: a.plugin, id: a.plan});
      toast(`Skipped "${r.title}". Click here to bring it back.`, "", () => api("plugin_skip", {plugin: a.plugin, id: a.plan, undo: true}).then(() => loadActivity(true)));
    }
    else if (a.id === "back") { await api("plugin_skip", {plugin: a.plugin, id: a.plan, undo: true}); said(`"${r.title}" is waiting for your Go again.`); }
    else if (a.id === "cancel") { await api("cancel", {id: a.job}); said("Cancelled; nothing was sent."); }
    else if (a.id === "dismiss") { await api("dismiss", {uid: a.uid}); }
    else if (a.id === "review" && a.uid) {
      const d = await api("imports/" + a.uid);
      if (d.review) openReview(d.review, a.uid); else toast("Nothing to review: import it again.", "bad");
    }
    else if (a.id === "review" && a.job) { const j = await api("jobs/" + a.job); if (j.result) openSheet(j.result); }
    else if (a.id === "genre") chooseGenre(r);
    else if (a.id === "retry") {   // import it again as it was (the same songs, to the same iPod), and the failure goes
      const d = await api("imports/" + a.uid);
      await api("dismiss", {uid: a.uid}).catch(() => {});
      await startPreview(r.links.folder, {files: d.files || undefined, device: d.ipod || undefined});
    }
    // Import: a drop of the album's folder (14 Dec 2026, the owner: the same as dragging it in), so the plugins see it
    // first and the import checks it the same way; to the main iPod, filed into done afterwards when Filing is on
    else if (a.id === "import") await handlePaths([(r.detail.album || {}).path], null, a.device || undefined);
    else if (a.id === "not_this") { await actCorrect(r.detail.match.plugin, (r.detail.album || {}).path, "not_this"); said(`"${r.title}" is no longer offered.`); }
    else if (a.id === "unzip") await handlePaths([r.links.zip], null, a.device || undefined);   // as a drop of it, to the main iPod
  } catch (e) { b.disabled = false; return toast(e.message, "bad"); }
  b.disabled = false;   // a row that reads the same afterwards is kept as it is (renderActivity), button and all
  PL.at = 0;
  poll(); loadActivity(true);
}
/* An import that stopped because no song has a genre and none was found: you name one, and it imports again */
function chooseGenre(r) {
  const known = [...new Set(S.lib.albums.map(a => a.genre).filter(Boolean))].sort((a, b) => a.localeCompare(b));
  modal(`<h3>Choose a genre for ${esc(r.title)}</h3>
    <p>No song has one, and neither your library nor Apple has one for this artist. It goes on every song, and into your files once the album is sent.</p>
    <input id="g-in" list="g-list" maxlength="60" placeholder="Genre" style="width:100%"><datalist id="g-list">${known.map(g => `<option value="${esc(g)}">`).join("")}</datalist>
    <div class="btns"><button id="g-x">Cancel</button><button class="primary" id="g-go" disabled>Import with this genre</button></div>`, m => {
    const inp = $("#g-in", m), go = $("#g-go", m);
    inp.oninput = () => { go.disabled = !inp.value.trim(); };
    $("#g-x", m).onclick = closeModal;
    go.onclick = async () => {
      const genre = inp.value.trim(); closeModal();
      const d = await api("imports/" + r.links.import).catch(() => ({}));
      await api("dismiss", {uid: r.links.import}).catch(() => {});
      startPreview(r.links.folder, {files: d.files || undefined, genre});
      loadActivity(true);
    };
    inp.focus();
  });
}

/* ---------- an import this window started has ended: said quietly; one that needs you opens its row ---------- */
async function importFinished(j) {
  const r = j.result || {}, what = r.album || j.title.replace(/^Import /, "").replace(/ \(automation\)$/, "");
  const row = () => openActivity({import: j.uid});
  if (j.state === "failed") toast(`Couldn't import ${what}: ${(j.error || "").replace(/^\w+: /, "")}. Click to see it in Activity.`, "bad", row);
  else if (j.verdict === "REVIEW") toast(`${what} needs you: ${((r.concerns || [])[0] || {}).reason || "have a look"}. Click to see it.`, "warn", row);
  else if (j.verdict === "CHECK") toast(`${what} was sent, but the iPod didn't show all of it. Click to see it.`, "bad", row);
  else toast(importOutcome(what, r), "ok");
  loadActivity(true);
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

/* While Activity shows, it follows what changes (the status poll asks too, when the badge moves) */
setInterval(() => { if (S.view === "activity" && document.visibilityState === "visible") loadActivity(); }, 3000);
