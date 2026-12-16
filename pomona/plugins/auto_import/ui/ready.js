/* Pomona UI: Auto-import's part of Activity (pomona/plugins/auto_import), loaded while the plugin is on. Activity's Ready
   to import group is this plugin's (Plugin.activity_rows: rows.py), and what its rows and an import's row show of it is
   drawn here through activityRow (app.js): a new album's E (explicit) or Clean chip, Matched by, the folder-named-for-
   another-act line, its Actions menu (the plugins' newAlbumAction buttons), a zip's icon, the albums a matching plugin
   held back with Offer anyway, and where the folder went once it was filed (Filing: filing.py). Its Import, Extract and
   import, and Not this album buttons end here too. Its settings are drawn by Settings from the three it declares
   (settings.js pluginGroup). Loaded after app.js and activity.js. */
"use strict";

ICONS.sparkle = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v4M12 17v4M3 12h4M17 12h4M6 6l2.5 2.5M15.5 15.5 18 18M6 18l2.5-2.5M15.5 8.5 18 6"/></svg>';
ICONS.zip = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M6 3h9l4 4v14H6z"/><path d="M11 3v2m0 2v2m0 2v2m-1 2h2v3h-2z"/></svg>';

const aiRows = r => r.plugin === "auto_import";
const aiMenus = (except = null) => $$(".act-menu").forEach(m => { if (m !== except) { m.classList.add("hidden"); m.previousElementSibling.setAttribute("aria-expanded", "false"); } });
document.addEventListener("click", () => aiMenus());
document.addEventListener("keydown", e => { if (e.key === "Escape") aiMenus(); });

/* Filing (pomona/plugins/auto_import/filing.py) on a finished import: the folder moved to done, or why it stayed */
function aiFiled(r) {
  const f = (r.detail || {}).filed;
  if (!f || r.group !== "done") return "";
  const parent = path => (path || "").split(/[\\/]/).filter(Boolean).slice(-2, -1)[0] || "";
  return f.moved_to ? `<span class="chip green">Moved to ${esc(parent(f.moved_to))}</span>`
    : `<span class="chip" title="${esc(f.why || "")}">Stayed in ${esc(parent(r.links.folder))}</span>`;
}
/* A new album's E (explicit) or Clean, so the owner knows whether Explicit cleanup is worth opening (14 Dec 2026):
   from a CLEAN or EXPLICIT marker in its names or titles, else Apple's match (readycheck.py) */
function aiExplicit(r) {
  const d = r.state === "new" ? (r.detail.album || {}) : {};
  if (d.explicit === "explicit") {
    const n = d.explicit_songs, why = n ? `Apple Music marks ${plural(n, "song")} of this album explicit` : "Marked explicit in its name or song titles";
    return `<span class="chip e-badge" title="${esc(why)}" aria-label="Explicit">E</span>`;
  }
  return d.explicit === "clean" ? `<span class="chip green" title="A clean version: marked so in its name or song titles, or Apple's clean edition">Clean</span>` : "";
}
/* An album a matching plugin decided: its chip, "Matched by <plugin>" (aiChip, activity.js; 14 Dec 2026) */
function aiMatched(r) {
  const a = r.state === "new" ? (r.detail || {}).match : null;
  return a && a.by && a.model ? aiChip(a) : "";
}
/* The albums a matching plugin held back, in the ready note's details, each with Offer anyway (14 Dec 2026) */
function aiHeld(n) {
  const held = (n.detail || {}).held || [];
  if (!held.length) return "";
  const by = held[0].match.by || "the matching plugin";
  return `<details class="act-held"><summary class="dim small">${plural(held.length, "album")} ${esc(by)} held back</summary>${held.map(h => `<div class="pl">
    <div><b>${esc(h.title)}</b>${h.artist ? ` <span class="dim small">${esc(h.artist)}</span>` : ""}<div class="why">${esc(h.match.reason || "")}</div></div>
    <button class="act-offer" data-offer="${esc(h.path)}" data-plugin="${esc(h.match.plugin)}">Offer anyway</button></div>`).join("")}</details>`;
}
/* A new album's Actions menu: the plugins' buttons for it (newAlbumAction) under one menu, so Import leads and a
   plugin's button (Explicit cleanup) isn't the album's other button (14 Dec 2026) */
function aiActions(r) {
  const more = r.state === "new" ? shownOf(PLUGIN_UI.newActs) : [];
  return more.length ? `<span class="act-actions"><button class="act-acts" aria-haspopup="menu" aria-expanded="false">Actions &#9662;</button>`
    + `<div class="imp-menu act-menu hidden" role="menu">${more.map(([id, x]) => `<button role="menuitem" data-new-act="${esc(id)}" title="${esc(x.title || "")}">${esc(x.label)}</button>`).join("")}</div></span>` : "";
}

activityRow("auto_import", {
  icon: r => !aiRows(r) ? "" : r.state === "zip" ? "zip" : "sparkle",
  quiet: r => aiRows(r),
  chips: r => aiRows(r) ? aiExplicit(r) + aiMatched(r) : aiFiled(r),
  lines: r => aiRows(r) && r.state === "new" && (r.detail || {}).warn ? `<span class="line warn">${esc(r.detail.warn)}</span>` : "",
  buttons: r => aiRows(r) ? aiActions(r) : "",
  detail: r => {
    const m = aiRows(r) && r.state === "new" ? (r.detail || {}).match : null;
    if (!m) return "";
    const who = m.by || "The matching plugin";
    return m.model ? `<div class="dim small">${esc(who)}, ${esc(m.model)}, ${m.confidence ?? "?"} sure: ${esc(m.reason)}</div>`
      : `<div class="dim small">${esc(who)} couldn't decide for this one (${esc(m.unable)}): the rules decided.</div>`;
  },
  foot: r => { const f = (r.detail || {}).filed; return f && f.moved_to ? `<div class="dim small">The folder was moved to <span class="path">${esc(f.moved_to)}</span>.</div>` : ""; },
  importNote: d => d.filed && d.filed.why ? `<div class="note">The folder stayed where it is: ${esc(d.filed.why)}.</div>` : "",
  note: n => aiRows(n) ? aiHeld(n) : "",
  bind(el, rows) {
    $$(".act-offer", el).forEach(b => b.onclick = async e => {
      e.stopPropagation(); b.disabled = true;
      try { await actCorrect(b.dataset.plugin, b.dataset.offer, "offer"); toast("Offered: it is in Ready to import now."); } catch (err) { b.disabled = false; toast(err.message, "bad"); }
    });
    $$(".act-row", el).forEach(row => {
      const r = rows.find(x => x.id === row.dataset.id); if (!r) return;
      const acts = $(".act-acts", row);
      if (acts) acts.onclick = e => {   // the Actions menu: opens under its button, one at a time
        e.stopPropagation();
        const m = acts.nextElementSibling, show = m.classList.contains("hidden");
        aiMenus(m); m.classList.toggle("hidden", !show); acts.setAttribute("aria-expanded", String(show));
      };
      $$("[data-new-act]", row).forEach(b => b.onclick = async e => {   // a plugin's item for a new album (newAlbumAction)
        e.stopPropagation(); aiMenus();
        const x = PLUGIN_UI.newActs.get(b.dataset.newAct), a = r.detail.album; if (!x || !a) return;
        b.disabled = true;
        try { await x.run({path: a.path, name: a.name, album: a.album, album_artist: a.album_artist}); } catch (err) { toast(err.message, "bad"); } finally { b.disabled = false; }
      });
    });
  },
  async act(r, a, say) {
    // Import: a drop of the album's folder (14 Dec 2026, the owner: the same as dragging it in), so the plugins see it
    // first and the import checks it the same way; to the main iPod, filed into done afterwards when Filing is on
    if (a.id === "import") await handlePaths([(r.detail.album || {}).path], null, a.device || undefined);
    else if (a.id === "not_this") { await actCorrect(r.detail.match.plugin, (r.detail.album || {}).path, "not_this"); say(`"${r.title}" is no longer offered.`); }
    else if (a.id === "unzip") await handlePaths([r.links.zip], null, a.device || undefined);   // as a drop of it, to the main iPod
    else return false;
    return true;
  },
});
