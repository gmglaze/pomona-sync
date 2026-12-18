/* Archive plugin, window script: the archive in Albums and Songs (17 Dec 2026). It fills app.js's viewScope: a switch in
   the header of Albums and Songs (the archive-box icon: iPod / iPod and archive / Only in archive), the archive's albums
   and songs the iPod shown doesn't have as faded tiles and rows with an import button, and an album's page with its songs
   from the index. Everything comes from the plugin's own routes (/api/plugin/archive/<name>), which answer from the index
   and never wait on the archive. Loaded from /static/plugins/archive/ while the plugin is on, after Pomona's own scripts,
   and built on their helpers (api, esc, toast, icons, dropSaid, poll, redrawScope, viewScope). No inline handlers: the
   Content-Security-Policy allows none; the buttons carry data-xact and app.js's one handler calls act. */
"use strict";

const AR = {has: false, state: null, data: null, rev: -1, device: null, loading: false, albums: [], songs: [], byId: new Map(), titles: new Map(), names: {}, seen: false};
const arCover = id => `/api/plugin/archive/cover/${id}.jpg?t=${encodeURIComponent(T)}`;
const arQuery = () => S.shown ? `?device=${encodeURIComponent(S.shown)}` : "";
const arMode = () => scopeMode("archive");
const arReach = () => !(AR.state && AR.state.reachable === false);
function arDevice() {   // the iPod shown, as its card names it
  const st = S.status || {}, d = st.device || {}, dev = (st.snapshot || {}).device || {};
  return (d.connected && d.name) || dev.DeviceName || d.name || "the iPod";
}
function arButton(cls, data) {
  const off = !arReach();
  const tip = off ? "The archive isn't reachable" : `Import from the archive to ${arDevice()}`;
  return `<button class="xbtn ${cls}${off ? " off" : ""}" data-xact="archive" ${data}${off ? ' aria-disabled="true"' : ""} title="${esc(tip)}" aria-label="${esc(tip)}"><i data-i="import"></i></button>`;
}
function arAlbum(c) {   // an album as app.js's views have it, from a row of the items route
  const o = Object.fromEntries(c.map((v, i) => [AR.cols[i], v]));
  return {x: "archive", id: "archive:" + o.id, rid: o.id, album: o.album, album_artist: o.album_artist, genre: o.genre, year: o.year || "",
          tracks: o.tracks, ms: o.ms, size: o.size, explicit: !!o.explicit, art: o.cover ? arCover(o.id) : "", folder: o.folder, plays: 0, added: ""};
}
function arSet(r) {   // the items route's answer into the objects the views draw
  AR.cols = r.album_cols; AR.names = r.names;
  AR.albums = r.albums.map(row => arAlbum(row));
  AR.byId = new Map(AR.albums.map(a => [a.id, a]));
  const nm = r.names, sc = r.song_cols, ix = Object.fromEntries(sc.map((c, i) => [c, i]));
  AR.songs = r.songs.map(row => {
    const n = nm[row[ix.album_id]] || ["", "", 0, "", ""];
    return {x: "archive", id: "archive:s" + row[ix.id], rid: row[ix.id], aid: row[ix.album_id], album_id: "archive:" + row[ix.album_id], title: row[ix.title], artist: row[ix.artist],
            album: n[0], album_artist: n[1], disc: row[ix.disc], track: row[ix.track], year: row[ix.year] || "", genre: row[ix.genre], ms: row[ix.ms],
            explicit: row[ix.mark] === 1, clean: row[ix.mark] === 2, art: n[2] ? arCover(row[ix.album_id]) : "", folder: n[4], plays: 0, added: ""};
  });
  AR.titles = new Map();
  for (const s of AR.songs) AR.titles.set(s.album_id, (AR.titles.get(s.album_id) || "") + " " + s.title + " " + s.artist);
}
async function arLoad() {   // the archive's items for the iPod shown; again when the index or the iPod's library changed
  if (AR.loading) return;
  AR.loading = true;
  try {
    const r = await api("plugin/archive/items" + arQuery());
    arSet(r); AR.data = r; AR.rev = r.state.rev; AR.state = r.state; AR.device = S.shown || "";
  } catch (e) { console.warn(e); } finally { AR.loading = false; }
  redrawScope();
}
async function arState() {   // the switch shows only while the plugin has an archive folder; asked every few seconds
  let has = true;
  try { AR.state = await api("plugin/archive/state"); } catch (e) { has = false; }
  const changed = has !== AR.has; AR.has = has;
  if (changed) { scopeBar(); render(); }
  if (has && arMode() > 0 && !AR.loading && (AR.rev !== AR.state.rev || AR.device !== (S.shown || ""))) arLoad();
  else if (has && arMode() > 0 && AR.data) { const was = AR.data.state.reachable; if (was !== AR.state.reachable) redrawScope(); }
}
async function arSongs(a) {   // an album's songs from the index (its page, and a song's file to import)
  const r = await api(`plugin/archive/album?id=${encodeURIComponent(a.rid)}${S.shown ? "&device=" + encodeURIComponent(S.shown) : ""}`);
  const ix = Object.fromEntries(r.song_cols.map((c, i) => [c, i]));
  a.songs = r.songs.map(s => ({id: "archive:s" + s[ix.id], rid: s[ix.id], title: s[ix.title], artist: s[ix.artist], disc: s[ix.disc], track: s[ix.track], ms: s[ix.ms],
                               explicit: s[ix.mark] === 1, clean: s[ix.mark] === 2, file: s[ix.file], on: !!s[ix.on]}));
  return a.songs;
}
function arFind(id) {
  if (AR.byId.has(id)) return AR.byId.get(id);
  const n = AR.names[String(id).replace(/^archive:/, "")];   // an album the iPod has, with songs of it that it lacks
  if (!n) return null;
  const rid = +String(id).replace(/^archive:/, "");
  const a = {x: "archive", id, rid, album: n[0], album_artist: n[1], genre: n[3], year: "", tracks: 0, ms: 0, size: 0, explicit: false, art: n[2] ? arCover(rid) : "", folder: n[4], plays: 0, added: ""};
  AR.byId.set(id, a);
  return a;
}
async function arImport(ds) {   // the button: an album, or one song of it (Part 2's route does the rest)
  const body = {folder: ds.folder};
  if (ds.what === "song") {
    const a = arFind(ds.album) || {rid: +String(ds.album).replace(/^archive:/, "")};
    const songs = a.songs || await arSongs(a), s = songs.find(x => String(x.rid) === ds.song);
    if (!s) throw new Error("That song isn't in the archive's index any more.");
    body.files = [s.file];
  }
  if (S.shown) body.device = S.shown;
  const r = await api("plugin/archive/import", body);
  if (r && Array.isArray(r.jobs)) dropSaid(r); else toast((r && (r.message || r.said)) || "Importing from the archive...", "ok");
  poll();
}

viewScope("archive", {
  title: "The archive: what the iPod shown has, and what only the archive has",
  icon: "archive",
  kick: "Album in the archive",
  choices: [["iPod", "Only what is on the iPod"], ["iPod and archive", "What is on the iPod, and what only the archive has, faded"], ["Only in archive", "Only what the iPod doesn't have"]],
  shown: () => AR.has,
  items(kind) {
    if (!AR.data && !AR.loading) arLoad();
    return kind === "albums" ? AR.albums : AR.songs;
  },
  find: arFind,
  text: a => AR.titles.get(a.id) || "",
  tile: a => ({bits: arButton("", `data-what="album" data-folder="${esc(a.folder)}"`)}),
  row: s => ({bits: arButton("row", `data-what="song" data-folder="${esc(s.folder)}" data-album="${esc(s.album_id)}" data-song="${esc(s.rid)}"`)}),
  hero: a => {
    const off = !arReach();
    return `<button class="primary${off ? " off" : ""}" data-xact="archive" data-what="album" data-folder="${esc(a.folder)}"${off ? ' aria-disabled="true"' : ""} title="${esc(off ? "The archive isn't reachable" : `Import from the archive to ${arDevice()}`)}"><i data-i="import"></i>Import the album</button>`;
  },
  async open(a) { await arSongs(a); },
  note() {
    const s = AR.state;
    if (!AR.data) return '<div class="scope-note">Reading the archive index...</div>';
    const parts = [];
    if (s && s.building) parts.push(s.listing ? `Archive index: listing the archive (${s.albums.toLocaleString()} albums found so far)` : `Archive index: ${s.done.toLocaleString()} of ${s.albums.toLocaleString()} albums`);
    if (s && s.reachable === false) parts.push("The archive isn't reachable now: showing what was indexed" + (s.looked ? ` on ${new Date(s.looked * 1000).toLocaleDateString()}` : ""));
    if (AR.data && !AR.data.read) parts.push("The iPod's library hasn't been read yet, so nothing counts as on it");
    return parts.length ? `<div class="scope-note">${parts.map(esc).join(" · ")}</div>` : "";
  },
  act: arImport,
  changed(mode) { if (mode > 0) arLoad(); },
  libraryChanged() { AR.rev = -1; if (arMode() > 0) arLoad(); },
});
arState(); setInterval(arState, 8000);
