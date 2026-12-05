/* Pomona UI: the Explicit flags tool of the Cleanup view: songs on the iPod whose title says EXPLICIT or CLEAN while
   the iPod's own flag doesn't, and the flag_explicit job that sets it. Tag data for any album, so it is the base
   app's, with or without the Explicit content plugin. Drawn from the library the window already has; the server counts
   the same songs for the badge. Loaded after app.js and cleanup.js. No inline handlers: the Content-Security-Policy
   allows none. */
"use strict";

function renderFlags(el) {
  if (!S.lib.albums.length) return noLibrary(el);
  const n = S.lib.songs.filter(s => s.flag).length;
  el.innerHTML = `<div class="cl-cards"><div class="card"><h3>Explicit flags on the iPod</h3>
      <p>${n ? `${n} song${n > 1 ? "s say" : " says"} EXPLICIT or CLEAN in the title, but the iPod's own flag isn't set, so the Music app shows no E.` : "Every EXPLICIT or CLEAN song is flagged on the iPod."}</p>
      ${n ? `<button class="primary" id="fx-flag" ${canSend() ? "" : "disabled"}>Flag them on the iPod</button>` : ""}</div></div>`;
  icons(el);
  const b = $("#fx-flag", el);
  if (b) b.onclick = async () => {
    try { const j = await api("flag_explicit", {}); S.watching.add(j.id); toast(j.title + "…"); poll(); } catch (e) { toast(e.message, "bad"); }
  };
}
cleanupUI("flags", {icon: "check", render: renderFlags});
