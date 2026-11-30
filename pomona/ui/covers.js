/* Pomona UI: the Covers tool of the Cleanup view: the songs on the iPod without a cover, and the fix that finds them
   one (the fix_covers job). Drawn from the library the window already has; the server counts the same albums for
   the badge. Loaded after app.js and cleanup.js. No inline handlers: the Content-Security-Policy allows none. */
"use strict";

function renderCovers(el) {
  if (!S.lib.albums.length) return noLibrary(el);
  const noArt = S.lib.albums.filter(a => a.missing_art).sort((a, b) => b.missing_art - a.missing_art);
  const songs = noArt.reduce((n, a) => n + a.missing_art, 0);
  el.innerHTML = `<div class="cl-cards"><div class="card"><h3>Songs without a cover</h3><p>iTunes re-sends these on every sync. The fix looks for the same song elsewhere on the iPod, then Apple's cover for the album or single.</p>
      ${noArt.length ? `<button class="primary" id="fx-art" ${canSend() ? "" : "disabled"}>Find covers for ${songs} songs</button>` : ""}
      ${cleanupAlbums(noArt, a => a.missing_art)}</div></div>`;
  icons(el);
  const b = $("#fx-art", el);
  if (b) b.onclick = async () => {
    try { const j = await api("fix_covers", {}); S.watching.add(j.id); toast(j.title + "…"); setView("activity"); poll(); } catch (e) { toast(e.message, "bad"); }
  };
}
cleanupUI("covers", {icon: "album", render: renderCovers});
