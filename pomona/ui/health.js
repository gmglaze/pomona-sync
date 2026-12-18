/* Pomona UI: the Can't play tool of the Cleanup view: songs on the iPod with no audio file, and store purchases never
   downloaded to it, as the iPod's health check found them on its last library read (GET /api/health). Send again
   gives the songs their files back (plays kept), Choose folder when Pomona doesn't know the album's, Remove (a second
   click), and Keep for a store album. The line on the iPod card opens this tab (openHealth). Loaded after app.js and
   cleanup.js. No inline handlers: the Content-Security-Policy allows none. */
"use strict";

ICONS.heart = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20s-7-4.4-7-10a4 4 0 0 1 7-2.6A4 4 0 0 1 19 10c0 5.6-7 10-7 10z"/><path d="M8 11h2l1-2 2 4 1-2h2"/></svg>';

function openHealth() { CL.tool = "health"; setView("cleanup"); }

async function renderHealth(el) {
  if (!S.lib.albums.length && !S.lib.songs.length) return noLibrary(el);
  el.innerHTML = '<div class="empty"><span class="spin"></span></div>';
  let v;
  try { v = await api("health"); } catch (e) { el.innerHTML = `<div class="empty"><b>Couldn't read the iPod's health</b><span>${esc(e.message)}</span></div>`; return; }
  if (cleanupBody("health") !== el) return;  // moved on while it was read
  const when = v.checked ? new Date(v.checked * 1000).toLocaleString(undefined, {dateStyle: "medium", timeStyle: "short"}) : "not yet";
  const folderName = f => (f || "").split(/[\\/]/).filter(Boolean).pop() || f;
  const lost = v.problems.filter(g => g.kind === "lost"), cloud = v.problems.filter(g => g.kind === "cloud");
  const title = g => `${g.artist ? `${esc(g.artist)} - ` : ""}${esc(g.album || "No album")}`;   // as the owner reads an album: artist first
  const cover = g => `<div class="mini">${g.art ? `<img loading="lazy" src="${artUrl(g.art)}&s=64" data-optional alt="">` : ""}</div>`;
  const songs = g => `${plural(g.songs.length, "song")}: ${esc(g.songs.map(x => x.title).slice(0, 4).join(", "))}${g.songs.length > 4 ? "…" : ""}`;
  const how = `<div class="hl-how hidden"><b>A sync can't remove these.</b> They came from your Apple account, not from a computer, so neither Pomona nor iTunes can take them off. To remove them for good:
      <ol><li>Hide the purchase. In iTunes on this PC, choose Account &gt; Purchased (in the Apple Music app, click your name in the sidebar, then Purchased); hold the pointer over the album or song, click its X, then Hide. A hidden purchase doesn't come back to your devices.</li>
      <li>On the iPod, open Music, touch and hold the album, and choose Delete from Library.</li>
      <li>Then click <button class="lnk hl-check">Check now</button> here.</li></ol></div>`;
  const btns = g => !g.synced ? '<button data-a="how">How to remove</button><button data-a="keep">Hide here</button>'
    : g.kind === "lost" ? `${g.folder ? '<button class="primary" data-a="fix">Send again</button>' : '<button data-a="choose">Choose folder…</button>'}<button data-a="remove">Remove</button>`
    : '<button data-a="keep">Keep</button><button data-a="remove">Remove</button>';
  const note = g => g.kind === "lost" && g.synced ? `<small class="dim">${g.folder ? `Sending it again from ${esc(folderName(g.folder))} gives the songs their files back, plays kept.` : "Pomona doesn't know this album's folder: choose it to send the album again."}</small>`
    : g.kind === "cloud" && g.converted ? `<small class="green">Your MP3 copy is on the iPod${g.synced ? (S.settings.remove_converted_store ? ": Pomona removes these after the next library read." : ": remove these, or switch on removing store purchases with an MP3 copy in Settings, Import and filing.") : ": remove these on the iPod as below."}</small>` : "";
  const row = g => `<div class="hl-row" data-key="${esc(g.key)}">${cover(g)}
      <div class="hl-what"><b>${title(g)}</b><small>${songs(g)}</small>${note(g)}</div>
      <div class="hl-btns">${btns(g)}</div>${g.synced ? "" : how}</div>`;
  const card = (title, text, groups) => `<div class="card"><h3>${title}</h3><p>${text}</p><div class="hl-list">${groups.map(row).join("")}</div></div>`;
  el.innerHTML = `<div class="cl-cards hl-cards">
      ${lost.length ? card(`Songs that can't play: ${plural(lost.reduce((n, g) => n + g.songs.length, 0), "song")}`, "The iPod has no audio file for these songs, so they show in the Music app but don't play. An interrupted sync can leave a song like this." + (v.auto ? " With Import without review on, Pomona sends such an album again by itself when it knows its folder." : ""), lost) : ""}
      ${cloud.length ? card(`Store purchases not on the iPod: ${plural(cloud.reduce((n, g) => n + g.songs.length, 0), "song")}`, "Bought from the iTunes Store but never downloaded to this iPod: they play only from your account online.", cloud) : ""}
      ${v.problems.length ? "" : `<div class="card"><h3>Every song has its audio file</h3><p>Nothing on ${esc(v.name)} is missing its file.</p></div>`}
    </div>
    <p class="cl-foot dim small">${esc(v.name)} checked ${esc(when)}${v.spare ? ` · ${plural(v.spare, "file")} in its music folders no song uses` : ""}. Every library read checks again. <button class="lnk hl-check">Check now</button></p>`;
  icons(el);
  $$(".hl-check", el).forEach(b => b.onclick = async () => {
    if (!canSend()) return toast(S.status?.itunes_running ? "Quit iTunes first." : "Plug in the iPod first.", "bad");
    try { const r = await api("health", {action: "check"}); S.watching.add(r.job.id); toast("Reading the iPod's library…"); poll(); } catch (e) { toast(e.message, "bad"); }
  });
  $$(".hl-row .hl-btns button", el).forEach(b => b.onclick = async () => {
    const key = b.closest(".hl-row").dataset.key, a = b.dataset.a;
    if (a === "how") { $(".hl-how", b.closest(".hl-row")).classList.toggle("hidden"); return; }  // the steps on the iPod and the account
    if (a === "remove" && !b.dataset.armed) { b.dataset.armed = "1"; b.textContent = "Remove for good?"; b.classList.add("danger"); return; }  // a second click removes
    const body = {action: a === "choose" ? "fix" : a, key};
    if (a === "choose") { const f = await pick("folder"); if (!f) return; body.folder = f; }
    try {
      const r = await api("health", body);
      if (r.job) S.watching.add(r.job.id);
      toast(a === "keep" ? "No longer listed here." : a === "remove" ? "Removing those songs from the iPod…" : "Sending the album again…");
    } catch (e) { return toast(e.message, "bad"); }
    poll(); cleanupRefresh(); renderHealth(el);
  });
}
cleanupUI("health", {icon: "heart", render: renderHealth});
