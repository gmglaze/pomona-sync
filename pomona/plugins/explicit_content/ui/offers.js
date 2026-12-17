/* Explicit content plugin, window script: clean versions for sale (17 Dec 2026, owner: "a small dollar sign icon/button
   (with tooltip describing what is being offered) when there is an available clean download, next to the track/album").
   - A $ button next to each explicit song that has a priced offer (in the Explicit column, songs.js), next to the album's
     name in its header (albumInfo), and on its row in Activity (activityRow). Its tooltip lists the options best price
     first, and says where a click goes; a click opens the best price in the store (POST /api/plugin/explicit/offer_open,
     by the offer's id: no URL ever comes from here).
   - A $ always means a confirmed clean match (a store's own catalogue says so): its tooltip lists only those. A search
     is never a $: each explicit song, the album's header and its tile in Cleanup have a magnifier, the "Find a clean
     version" menu, whose items (iTunes Store, Amazon Music, Qobuz, Bandcamp, 7digital, Beatport) open that store's own
     search page for "<artist> <title> clean". The window sends words, never a link.
   - In the album's tile in Cleanup, Explicit content: every option as a line with its own button and Not interested,
     the menu for the album and every explicit song, and Check again.
   Nothing is bought by Pomona: the store's page opens outside the app and the owner buys there.
   Built on Pomona's own scripts (api, esc, toast, S, redrawSongs, albumInfo, activityRow, renderActivity, ACT) and the
   plugin's explicit.js (xfOpen, xfaRedraw, XF). No inline handlers: the Content-Security-Policy allows none. */
"use strict";

ICONS.dollar = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M12 3v18"/><path d="M16.5 7.5C15.8 6.2 14.3 5.5 12 5.5c-2.6 0-4.2 1.2-4.2 3 0 4.2 8.6 2.2 8.6 6.5 0 1.8-1.8 3-4.4 3-2.3 0-3.9-.8-4.7-2.4"/></svg>';

/* songs: song id -> the song's view; albums: the albums asked about (with the window's own album and artist);
   folders: Activity's folder -> its album's view; asked: folder -> when it was asked */
const XO = {songs: new Map(), albums: [], folders: new Map(), asked: new Map(), last: "", at: 0, sig: "", menu: [], official: new Set(), on: false,
  again: null};   // again: the timer of an ask repeated while a first look runs

ICONS.find = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="10.5" cy="10.5" r="6"/><path d="M15 15l5 5"/></svg>';
const xoIcon = ICONS.dollar;
/* The "Find a clean version" menu button for words (artist, album, a song's title or none for the album) */
function xoFind(artist, album, song, check) {
  if (!XO.on || !XO.menu.length) return "";
  const what = song ? `"${song}"` : "this album";
  return `<button class="xo-btn xo-find" type="button" data-xo-menu data-artist="${esc(artist)}" data-album="${esc(album)}"${song ? ` data-song="${esc(song)}"` : ""}${check ? " data-check" : ""}
    title="Find a clean version of ${esc(what)} in a store's own search" aria-label="Find a clean version of ${esc(what)}">${ICONS.find}</button>`;
}
/* The $ button for a view that has offers (an album's or a song's): it opens the best price */
function xoBtn(v, tile) {
  const best = (v.offers || [])[0];
  if (!best) return "";
  const open = tile ? ` data-xo-tile="${esc(tile)}"` : ` data-xo-open="${esc(best.id)}"`;
  return `<button class="xo-btn" type="button"${open} title="${esc(v.tip)}" aria-label="${esc(v.tip)}">${xoIcon}</button>`;
}

/* The songs on screen (as the window lists them) and the folders of Activity's rows: what is for sale for them */
async function xoWant(songs, again) {
  const ask = songs.slice(0, 600).filter(s => s.explicit).map(s => ({id: s.id, title: s.title, album: s.album,
    album_artist: s.album_artist}));
  if (!ask.length) return;
  const key = ask.map(s => s.id).join(",");
  if (!again && key === XO.last && Date.now() - XO.at < 15000) return;
  if (again && key !== XO.last) return;   // other songs are on screen now: their own ask stands
  XO.last = key; XO.at = Date.now();
  clearTimeout(XO.again);
  let d;
  try { d = await api("plugin/explicit/offers", {songs: ask}); } catch (e) { console.warn(e); return; }
  if (XO.last !== key) return;   // a newer ask took its place
  const sig = JSON.stringify([d.songs, d.albums, d.official, d.menu, d.on]);
  XO.on = !!d.on; XO.menu = d.menu || []; XO.official = new Set(d.official || []);
  XO.songs = new Map(Object.entries(d.songs || {}));
  XO.albums = d.albums || [];
  if (sig !== XO.sig) { XO.sig = sig; redrawSongs(); }
  /* a first look for one of these albums is still running (an album imported before this feature, opened for the
     first time): ask again in a moment, so its $ shows up without opening the album again */
  if (d.looking) XO.again = setTimeout(() => xoWant(songs, true), 3000);
}
const xoSong = s => XO.songs.get(s.id);
/* A song's menu button: an explicit song with no official clean copy of it in its album's folder */
const xoSongFind = s => s.explicit && !XO.official.has(s.id) ? xoFind(s.album_artist || s.artist, s.album, s.title) : "";
const xoAlbum = a => XO.albums.find(x => x.window_album === a.album && x.window_album_artist === a.album_artist);

albumInfo("explicit", {
  html(a, songs) {
    const v = xoAlbum(a);
    const find = a.explicit && XO.on ? xoFind(a.album_artist, a.album, "", true) : "";
    const buy = v && v.offers.length ? xoBtn(v) : "";
    return buy || find ? ` <span class="xo-hd">${buy}${find}</span>` : "";
  },
});

/* Activity: the $ on an imported album's row, which opens the offer (an album's) or the album's tile (songs') */
function xoRowView(r) { return r && r.source && r.source.id === "import" && r.links.folder ? XO.folders.get(r.links.folder) : null; }
function xoRowTip(v) {
  return v.offers.length ? v.tip : "Clean versions for sale: " + v.songs.filter(s => s.offers.length)
    .map(s => `${s.title} ${s.offers[0].price_text} ${s.offers[0].store_name}`).join("; ") + ". Opens the album's row to see them.";
}
activityRow("explicit", {
  chips(r) {
    const v = xoRowView(r);
    if (!v) return "";
    return v.offers.length ? xoBtn(v) : `<button class="xo-btn" type="button" data-xo-tile="${esc(v.folder)}" title="${esc(xoRowTip(v))}" aria-label="${esc(xoRowTip(v))}">${xoIcon}</button>`;
  },
  bind(el, rows) {
    const todo = rows.filter(r => r.source && r.source.id === "import" && r.links.folder && Date.now() - (XO.asked.get(r.links.folder) || 0) > 20000)
      .map(r => r.links.folder).slice(0, 100);
    if (!todo.length) return;
    todo.forEach(f => XO.asked.set(f, Date.now()));
    api("plugin/explicit/offers", {folders: todo}).then(d => {
      const had = JSON.stringify([...XO.folders.entries()]);
      todo.forEach(f => XO.folders.delete(f));
      for (const [f, v] of Object.entries(d.folders || {})) XO.folders.set(f, v);
      if (JSON.stringify([...XO.folders.entries()]) !== had && S.view === "activity") { ACT.sig = ""; renderActivity(); }
    }).catch(e => console.warn(e));
  },
});

/* ---------- the album's tile in Cleanup, Explicit content ---------- */
const xoOffer = (o, what) => `<div class="xo-line"><span class="xo-p">${esc(o.price_text)}</span><span>${esc(o.store_name)}${o.collection && o.collection !== what ? ` <small class="dim">${esc(o.collection)}${o.songs ? `, ${o.songs} songs` : ""}</small>` : ""}</span>
  <button class="lnk" data-xo-open="${esc(o.id)}" title="Opens ${esc(o.opens)} to look at it and buy it there. Pomona buys nothing.">Open</button>
  <button class="lnk dim" data-xo-hide="${esc(o.id)}" title="Hides this offer: it isn't shown again">Not interested</button></div>`;

function xoTile(a) {
  if (!a.clean_on) return "";
  const v = a.clean;
  if (!v) return `<div class="xo-tile"><small class="dim">Clean versions for sale: not looked up yet.</small> <button class="lnk" data-xo-check="${esc(a.folder)}">Look now</button></div>`;
  if ((v.menu || []).length) { XO.menu = v.menu; XO.on = true; }   // the tile may be the first thing drawn
  const when = v.checked ? new Date(v.checked * 1000).toLocaleDateString() : "not yet";
  const songs = v.songs.filter(s => !s.done);
  return `<div class="xo-tile"><div class="xo-hd"><b>Clean versions for sale</b><small class="dim">looked up ${esc(when)}</small>
      <button class="lnk" data-xo-check="${esc(a.folder)}" title="Asks the stores again now">Check again</button></div>
    ${v.error ? `<small class="red">${esc(v.error)}</small>` : ""}
    ${(() => { const who = v.artist || v.album_artist || ""; return `<div class="xo-alb"><span>The album ${xoFindOn(who, v.album, "")}</span>${v.offers.map(o => xoOffer(o, "")).join("")}</div>
    ${songs.map(s => `<div class="xo-alb"><span>${esc(s.title)} ${xoFindOn(who, v.album, s.title)}</span>${s.offers.map(o => xoOffer(o, s.title)).join("")}${s.ours ? `<small class="dim" title="Your own clean edit doesn't stop an official clean version being shown">You have Pomona's clean edit</small>` : ""}</div>`).join("")}`; })()}
    ${!v.any ? '<small class="dim">None for sale yet. It looks again each week for eight weeks after the import.</small>' : ""}</div>`;
}

const xoFindOn = (artist, album, song) => (XO.menu.length ? xoFind(artist, album, song) : "");
function xoPopup(btn) {
  closePop();
  const d = btn.dataset, r = btn.getBoundingClientRect(), pop = document.createElement("div");
  pop.id = "xo-pop"; pop.className = "xo-pop";
  pop.innerHTML = `<div class="xo-pop-h">Find a clean version</div>${XO.menu.map(m => `<button type="button" data-xo-find="${esc(m.store)}">${esc(m.name)}</button>`).join("")}${d.check !== undefined ? '<button type="button" data-xo-now title="Asks the stores again now, for this album">Check the stores now</button>' : ""}`;
  pop.style.top = `${Math.min(r.bottom + 4, window.innerHeight - 40 - 34 * XO.menu.length)}px`;
  pop.style.left = `${Math.max(8, Math.min(r.left, window.innerWidth - 200))}px`;
  pop.dataset.artist = d.artist; pop.dataset.album = d.album; if (d.song) pop.dataset.song = d.song;
  document.body.appendChild(pop);
}
function closePop() { const p = document.getElementById("xo-pop"); if (p) p.remove(); }
document.addEventListener("keydown", ev => { if (ev.key === "Escape") closePop(); });
document.addEventListener("click", ev => { if (!ev.target.closest || !ev.target.closest("#xo-pop,[data-xo-menu]")) closePop(); });

/* ---------- clicks (delegated: a row drawn again keeps them) ---------- */
function xoRefresh() {
  XO.last = ""; XO.at = 0; XO.asked.clear();
  if (typeof XF !== "undefined") XF.sig = "";
  if (typeof xfaRedraw === "function") xfaRedraw();
  if (typeof cleanupRefresh === "function") cleanupRefresh();
  if (typeof loadActivity === "function" && S.view === "activity") loadActivity(true);
}
document.addEventListener("click", async ev => {
  const t = ev.target.closest && ev.target.closest("[data-xo-open],[data-xo-menu],[data-xo-now],[data-xo-find],[data-xo-hide],[data-xo-check],[data-xo-tile]");
  if (!t) return;
  ev.preventDefault(); ev.stopPropagation();
  const d = t.dataset;
  try {
    if (d.xoTile) return xfOpen(null, d.xoTile);
    if ("xoMenu" in d) return xoPopup(t);
    if (d.xoOpen) { await api("plugin/explicit/offer_open", {offer: d.xoOpen}); toast("Opened the store's page. Buy it there (Pomona buys nothing). Once iTunes has downloaded it, quit iTunes so Pomona can send it to your iPod."); }
    else if ("xoNow" in d) {
      const p = t.closest("#xo-pop"); closePop();
      const r = await api("plugin/explicit/offer_check", {album: p.dataset.album, album_artist: p.dataset.artist});
      toast(r.queued ? "Looking for clean versions for sale: it takes a few seconds a song." : "It can't be looked up now.", r.queued ? "" : "warn");
      setTimeout(xoRefresh, 15000);
    }
    else if (d.xoFind) {
      const p = t.closest("#xo-pop"); closePop();
      await api("plugin/explicit/offer_open", {store: d.xoFind, artist: p.dataset.artist, album: p.dataset.album, song: p.dataset.song || null});
      toast("Opened the store's search page.");
    }
    else if (d.xoHide) { await api("plugin/explicit/offer_hide", {offer: d.xoHide}); xoRefresh(); }
    else if (d.xoCheck) {
      const r = await api("plugin/explicit/offer_check", {folder: d.xoCheck});
      toast(r.queued ? "Looking for clean versions for sale: it takes a few seconds a song." : "It can't be looked up now.", r.queued ? "" : "warn");
      setTimeout(xoRefresh, 15000);
    }
  } catch (e) { toast(e.message, "bad"); }
}, true);
