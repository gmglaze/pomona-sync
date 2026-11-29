/* Pomona UI: the Duplicates tool of the Cleanup view: second copies of a song in one album (removed from the iPod
   with the usual confirmation) and two songs sharing a track number (fixed in the album's folder). Drawn from the
   library the window already has; the server counts the same albums for the badge. Loaded after app.js and
   cleanup.js. No inline handlers: the Content-Security-Policy allows none. */
"use strict";

ICONS.copy = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2"/></svg>';

function renderDuplicates(el) {
  if (!S.lib.albums.length) return noLibrary(el);
  const copies = S.lib.albums.filter(a => (a.dupes || []).length);
  const numbers = S.lib.albums.filter(a => (a.duplicate_numbers || []).length && !(a.dupes || []).length);
  const extra = copies.reduce((n, a) => n + a.dupes.length, 0);
  el.innerHTML = `<div class="cl-cards">
    <div class="card"><h3>Duplicate copies</h3><p>The same song twice in one album (same title, length and file size). The copy with the most plays stays.</p>
      ${copies.length ? `<button class="danger" id="fx-dup" ${canSend() ? "" : "disabled"}><i data-i="trash"></i>Remove ${extra} extra copies</button>` : ""}
      ${cleanupAlbums(copies, a => a.dupes.length)}</div>
    <div class="card"><h3>Duplicate track numbers</h3><p>Two different songs share a number: usually a bonus disc that restarts at 1, or an edited version beside the original. Fix the numbers in the album's folder, then Update from folder.</p>
      ${cleanupAlbums(numbers.slice(0, 80), a => a.duplicate_numbers.length)}</div>
  </div>`;
  icons(el);
  const b = $("#fx-dup", el);
  if (b) b.onclick = () => confirmRemove(copies.flatMap(a => a.dupes), `${extra} extra copies`);
}
cleanupUI("duplicates", {icon: "copy", render: renderDuplicates});
