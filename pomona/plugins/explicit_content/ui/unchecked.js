/* Explicit content plugin, window script: songs nothing could check for explicit words (26 Dec 2026: an album released
   the day before went onto the iPod with no sign that nothing had been checked).
   - "Not checked" (or "N songs not checked") beside the album's name in its header (app.js albumInfo), and "not checked"
     in the Explicit column (songs.js).
   - A "Not checked (N)" toggle in the header of Albums and Songs (app.js viewFilter).
   - The section Not checked in Cleanup, Explicit content: each album with its songs, when Pomona looks next, Check now
     and Scan (the same ask as any scan).
   The records come from GET /api/plugin/explicit/unchecked (unchecked.py). The line on an import's row in Activity is
   the plugin's activity note, not drawn here. No inline handlers: the Content-Security-Policy allows none. */
"use strict";

const XU = {albums: [], by: new Map(), sig: "", loading: false, again: false};
const xuKey = (album, albumArtist) => `${String(album || "").toLowerCase()}\n${String(albumArtist || "").toLowerCase()}`;
const xuTitle = t => String(t || "").replace(/\s+(EXPLICIT|CLEAN)\s*$/, "").toLowerCase();
const xuRec = a => (a && !a.x ? XU.by.get(xuKey(a.album, a.album_artist)) || null : null);
/* The record of a song as the window lists it, when the song is one nothing could check */
function xuSong(s) {
  const r = xuRec(s);
  return r && r.songs.some(u => (u.n !== null && s.track === u.n) || xuTitle(s.title) === xuTitle(u.title)) ? r : null;
}
const xuDate = t => new Date(t * 1000).toLocaleDateString(undefined, {day: "numeric", month: "short", year: "numeric"});
const xuNext = r => (r.next_check ? `Pomona looks again on ${xuDate(r.next_check)}.` : "Pomona has stopped looking.");
function xuTip(r) {
  const found = r.found.length ? " A later look has found something: see its plan in Activity." : "";
  const names = [...new Set(r.songs.map(u => u.language).filter(Boolean))].join(" and ");
  const why = names && r.songs.every(u => u.language) ? `The lyrics are in ${names}; Pomona doesn't know ${names} words yet.`
    : "Apple doesn't list it and no lyrics are published yet, so nothing says whether it is explicit.";
  return `${why} ${xuNext(r)}${found}`;
}
const xuCount = r => (r.songs.length >= r.total ? "Not checked" : `${r.songs.length} song${r.songs.length === 1 ? "" : "s"} not checked`);

async function xuLoad() {
  if (XU.loading) { XU.again = true; return; }
  XU.loading = true;
  let d;
  try { d = await api("plugin/explicit/unchecked"); } catch (e) { console.warn(e); return; } finally { XU.loading = false; }
  const sig = JSON.stringify(d.albums);
  if (sig !== XU.sig) {
    XU.sig = sig; XU.albums = d.albums || [];
    XU.by = new Map(XU.albums.map(r => [xuKey(r.album, r.album_artist), r]));
    xuPaint(); redrawFilters(); redrawAt = 0; redrawSongs();
  }
  if (XU.again) { XU.again = false; return xuLoad(); }
}

/* ---------- the section in Cleanup, Explicit content ---------- */
function xuRow(r) {
  const who = r.album_artist || "";
  const cover = r.uid ? `<img loading="lazy" src="/api/imports/${encodeURIComponent(r.uid)}/art?s=96&t=${encodeURIComponent(T)}" data-optional alt="">` : "";
  const next = r.found.length ? `<small class="amber">Something was found: see its plan in Activity.</small>`
    : `<small>${esc(xuNext(r))}${r.error ? ` Last time: ${esc(r.error)}.` : ""}</small>`;
  return `<div class="xu-row" data-xu="${esc(r.id)}">
    <div class="cover xu-cover"><div class="ph">${esc((r.album || "?").trim().charAt(0).toUpperCase())}</div>${cover}</div>
    <div class="xu-main"><b>${esc(r.album)}</b><small>${esc(who)}</small>
      <small>${r.songs.length} of ${r.total} song${r.total === 1 ? "" : "s"} not checked</small>${next}</div>
    <div class="xu-acts"><button data-xu-act="check" title="Asks Apple and the lyrics again now">Check now</button>
      <button data-xu-act="scan" ${r.scan.length ? 'title="Listens to these songs for explicit words"' : 'disabled title="Its folder isn\'t there"'}>Scan</button></div></div>`;
}
function xuPaint() {
  const el = $("#xu-sec"); if (!el) return;
  el.innerHTML = XU.albums.length ? `<section class="xu"><h3 class="xp-group">Not checked <span class="dim small">${XU.albums.length}</span></h3>${XU.albums.map(xuRow).join("")}</section>` : "";
}
document.addEventListener("click", async ev => {
  const b = ev.target.closest && ev.target.closest("[data-xu-act]"), row = b && b.closest("[data-xu]");
  if (!row) return;
  ev.preventDefault();
  const r = XU.albums.find(x => x.id === row.dataset.xu);
  if (!r) return;
  b.disabled = true;
  try {
    if (b.dataset.xuAct === "check") {
      const got = await api("plugin/explicit/unchecked_check", {id: r.id});
      toast(got.queued ? "Looking again: it takes a few seconds a song." : "It is being looked up already.");
      setTimeout(xuLoad, 6000);
    } else {
      for (const g of r.scan) await xeAsk({folder: g.folder, files: g.files, album: r.album, album_artist: r.album_artist, scan: true},
        `${g.files.length} song${g.files.length === 1 ? "" : "s"}`);
    }
  } catch (e) { toast(e.message, "bad"); } finally { b.disabled = false; }
});

albumInfo("unchecked", {
  html(a) {
    const r = xuRec(a);
    return r ? ` <span class="chip amber xu-chip" title="${esc(xuTip(r))}">${esc(xuCount(r))}</span>` : "";
  },
});
viewFilter("unchecked", {title: "Not checked", tip: "Only what nothing could check for explicit words",
  album: a => !!xuRec(a), song: s => !!xuSong(s)});
jobFinished(["send", "explicit.recheck"], () => setTimeout(xuLoad, 1500));
setInterval(() => { if (T && pluginOn("explicit") && document.visibilityState === "visible") xuLoad(); }, 10000);
if (T) xuLoad();
