/* Explicit content plugin, window script: explicit status in the song lists, and scans the owner asks for (5 Dec 2026:
   "for all existing and new found albums, I should be able to see all tracks with their current status ... and click on
   those tracks, or a full album, to request to scan").
   - An Explicit column in an album's songs and in the Songs list (app.js songInfo): where the song's scan stands, when
     it has been scanned (its MP3 found on this PC), else what its published lyrics say: strong words, clean, not found,
     instrumental, or not checked (lyrics in a language Pomona has no words for), with the song's language beside it
     when that isn't English. An album opened has its songs' lyrics looked up (in the background, a second or so each); the
     Songs list shows only what is known. A click on a status opens the album's tile in Cleanup, Explicit content.
   - Scan for explicit words over an album's songs (the selected ones, or all) and over the Songs list's selection
     (app.js songAction): the songs join their album's tile in Cleanup (POST /api/plugin/explicit/ask) and a scan of
     them starts, again for songs scanned before.
   - Explicit cleanup on each album ready to import (Activity's Actions menu, app.js newAlbumAction): the album's tile
     with all its songs, to see where each stands and scan them.
   Loaded after the plugin's explicit.js (xfOpen) and Pomona's own scripts (api, esc, toast, poll, S, songInfo,
   songAction, newAlbumAction, redrawSongs). Words are never shown here, only their labels ("f-word"). */
"use strict";

const XE = {got: new Map(), asking: null, again: null, last: "", at: 0};   // song id -> evidence; the request in flight; a re-ask timer; the songs last asked about, when
const XE_SCAN = {listen: ["to hear", "amber"], approved: ["approved", "teal"], scanning: ["scanning", "teal"], failed: ["scan stopped", "red"],
  nothing: ["nothing heard", "green"], not_explicit: ["not explicit", "green"], cleaned: ["cleaned", "green"], kept: ["kept explicit", "green"],
  unreadable: ["can't be read", "red"]};
const XE_LYR = {strong: ["lyrics: strong words", "amber"], clean: ["lyrics: clean", ""], instrumental: ["instrumental", ""],
  not_found: ["no lyrics found", ""], checking: ["checking lyrics", ""], other_language: ["not checked", ""]};
const xeSong = s => ({id: s.id, title: s.title, artist: s.artist, album: s.album, album_artist: s.album_artist, ms: s.ms,
  track: s.track, disc: s.disc, art: s.art || null});
const xeOffer = s => typeof xoSong !== "function" ? "" : (xoSong(s) ? xoBtn(xoSong(s)) : "") + xoSongFind(s);   // the $ (offers.js)

function xeCell(s) {
  return xeStatus(s) + xeOffer(s);
}
function xeStatus(s) {
  const e = XE.got.get(s.id);
  /* a song nothing could check says so where it said no lyrics were found (unchecked.js, 26 Dec 2026) */
  const rec = typeof xuSong === "function" ? xuSong(s) : null;
  if (rec && !(e && XE_SCAN[e.scan]) && (!e || e.lyrics === "not_found" || !XE_LYR[e.lyrics]))
    return `<span class="chip xe amber" title="${esc(xuTip(rec))}">not checked</span>`;
  if (!e) return "";
  const [label, col] = XE_SCAN[e.scan] || XE_LYR[e.lyrics] || ["", ""];
  if (!label) return "";
  const n = e.scan === "listen" && e.pending ? `${e.pending} ` : "";
  const why = e.scan && XE_SCAN[e.scan] ? "Where its scan stands: open it in Cleanup, Explicit content"
    : e.lyrics === "strong" ? `The published lyrics have ${e.labels.join(", ") || "strong words"}: a scan tells if this copy has them`
    : e.lyrics === "not_found" ? "No published lyrics were found: only a scan can tell"
    : e.lyrics === "other_language" ? `The lyrics are in ${e.language}; Pomona doesn't know ${e.language} words yet.` : "";
  const where = e.archive ? " Its MP3 is in the archive folder: scanned there, cleaned only from a copy on this PC." : "";
  const spin = e.scan === "scanning" || e.lyrics === "checking" ? '<span class="spin sm"></span>' : "";
  const open = e.folder && e.scan && XE_SCAN[e.scan] ? ` data-xe-open="${esc(e.folder)}"` : "";
  const said = e.language ? ` <small class="dim">${esc(e.language)}</small>` : "";
  return `<span class="chip xe ${col}"${open} title="${esc(why + where)}">${spin}${esc(n + label)}</span>${said}`;
}

async function xeWant(songs, opened, force) {
  if (!songs.length) return;
  if (typeof xoWant === "function") xoWant(songs);   // what is for sale (offers.js)
  const key = songs.map(s => s.id).join(",");
  if (!force && key === XE.last && Date.now() - XE.at < 15000) return;   // drawn again with what it has: not asked again
  XE.last = key; XE.at = Date.now();
  clearTimeout(XE.again);
  const ask = songs.slice(0, 600).map(xeSong), mine = {};
  XE.asking = mine;
  let d;
  try { d = await api("plugin/explicit/evidence", {songs: ask, lookup: opened}); } catch (e) { console.warn(e); return; }
  if (XE.asking !== mine) return;   // a newer request took its place
  for (const [id, e] of Object.entries(d.songs || {})) XE.got.set(id, e);
  redrawSongs();
  const busy = Object.values(d.songs || {}).some(e => e.lyrics === "checking" || e.scan === "scanning");
  if (busy) XE.again = setTimeout(() => { if (["album", "songs"].includes(S.view) && XE.last === key) xeWant(songs, false, true); }, 4000);
}

/* A click on a song's status opens its album's tile */
document.addEventListener("click", ev => {
  const c = ev.target.closest && ev.target.closest("[data-xe-open]");
  if (!c) return;
  ev.preventDefault(); ev.stopPropagation();
  xfOpen(null, c.dataset.xeOpen);
}, true);

async function xeAsk(body, what) {
  const r = await api("plugin/explicit/ask", body);
  (r.jobs || []).forEach(j => S.watching.add(j.id));
  const making = r.archive && r.archive.making ? " The archive folder's album list is still being made: try again in a few minutes." : "";
  const missing = (r.missing || []).length ? ` ${r.missing.length} song${r.missing.length > 1 ? "s have" : " has"} no MP3 that Pomona can find.${making}` : "";
  toast(body.scan ? (r.ready ? `Scanning ${what} for explicit words.${missing}` : `Added ${what} to Explicit content: the audio scan isn't set up, so the scan waits.${missing}`)
    : `${what} is in Explicit content.${missing}`, missing ? "warn" : "");
  const a = (r.albums || [])[0];
  if (a) xfOpen(a.uid, a.folder);
  poll();
}

songInfo("explicit", {head: "Explicit", width: "1.3fr", cell: xeCell, want: xeWant});
songAction("explicit-scan", {label: "Scan for explicit words", icon: "ear",
  title: "Scans the selected songs (none selected: all of the album's) for explicit words, from their MP3s on this PC; they join the album's tile in Cleanup, Explicit content",
  run: (songs) => xeAsk({songs: songs.map(xeSong), scan: true}, songs.length === 1 ? `"${songs[0].title}"` : `${songs.length} songs`)});
newAlbumAction("explicit", {label: "Explicit cleanup", title: "Opens this album in Cleanup, Explicit content: what each song's lyrics say and where its scan stands, to scan them. Marks nothing by itself",
  run: (a) => xeAsk({folder: a.path, album: a.album || "", album_artist: a.album_artist || "", scan: false}, a.album || a.name)});
