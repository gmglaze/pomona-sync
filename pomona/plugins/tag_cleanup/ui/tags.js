/* Tag cleanup plugin, window script: its Cleanup tab. Each album a new import left titles with an underscore in
   (GET /api/plugin/tags/list) shows as a tile: its cover (from its folder) and each song with its title, the
   underscore marked, and the titles it could be, the likeliest first; Edit to type it; Keep as is. A pick starts a
   tags.fix job (POST /api/plugin/tags/fix), which changes the file and keeps its old tags. An album already on the
   iPod then waits under "Not on the iPod yet" with Update the iPod: a fresh check of its folder, then the send sheet,
   as for any import. Built on Pomona's own helpers (api, esc, $, $$, icons, toast, poll, S, T, ICONS, cleanupUI,
   cleanupBody, cleanupRefresh, jobFinished). No inline handlers: the Content-Security-Policy allows none. */
"use strict";

ICONS.tag = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M3 12V4a1 1 0 0 1 1-1h8l9 9-9 9z"/><circle cx="7.5" cy="7.5" r="1.5"/></svg>';
const TG = {data: null, editing: null, jobs: new Map(), updates: new Map()};   // jobs: job id -> album; updates: folder -> album

async function tgLoad() { TG.data = await api("plugin/tags/list"); }
function tgRedraw() { const at = cleanupBody("tags"); if (at) renderTags(at); }

function renderTags(el) {
  if (!TG.data) {
    el.innerHTML = '<div class="empty"><span class="spin"></span></div>';
    tgLoad().then(tgRedraw).catch(e => toast(e.message, "bad"));
    return;
  }
  const albums = TG.data.albums || [];
  const updates = [...TG.updates.values()];
  const upd = updates.length ? `<section class="tg-upd"><h3 class="xp-group">Not on the iPod yet</h3>
    ${updates.map(a => `<div class="tg-urow"><span><b>${esc(a.album || "")}</b> <span class="dim">${esc(a.album_artist || "")}</span></span>
      <span class="dim small">a title fixed here; the iPod still has the old one</span>
      <button class="primary" data-tg="update" data-folder="${esc(a.folder)}">Update the iPod</button></div>`).join("")}</section>` : "";
  if (!albums.length) {
    el.innerHTML = upd + `<div class="empty"><i data-i="tag" style="width:40px;height:40px"></i><b>No titles to pick</b>
      <span>When a new import leaves a title with an underscore that Pomona can't settle on its own, it shows here with what it could be. Apple's titles and contractions such as We'll it settles itself.</span></div>`;
  } else {
    el.innerHTML = upd + `<p class="dim small tg-hint">An underscore often stands for a character a file name can't hold. Pick what each title should be: the file is changed and its old tags are kept.</p>`
      + albums.map(tgAlbum).join("");
  }
  icons(el);
  $$("[data-tg]", el).forEach(b => b.onclick = () => tgAct(b));
  const input = $(".tg-in", el);
  if (input) { input.focus(); input.onkeydown = e => { if (e.key === "Enter") $('[data-tg="save"]', el).click(); if (e.key === "Escape") $('[data-tg="cancel"]', el).click(); }; }
}
const tgMark = t => esc(t).replace(/_/g, '<mark class="tg-u">_</mark>');
function tgAlbum(a) {
  const where = a.sent ? "On the iPod: a new title reaches it with Update the iPod" : "Not sent yet: a new title goes with the send";
  return `<div class="tg-alb" data-uid="${esc(a.uid)}">
    <div class="cover tg-cover"><div class="ph">${esc((a.album || "?").trim().charAt(0).toUpperCase())}</div><img loading="lazy" src="/api/imports/${encodeURIComponent(a.uid)}/art?s=120&t=${encodeURIComponent(T)}" data-optional alt=""></div>
    <div class="tg-main"><div class="tg-name"><b>${esc(a.album || "")}</b><span>${esc(a.album_artist || "")}</span><small class="dim">${where}</small></div>
      ${a.songs.map(s => tgSong(a, s)).join("")}</div></div>`;
}
function tgSong(a, s) {
  const id = `data-uid="${esc(a.uid)}" data-n="${s.n}"`;
  const editing = TG.editing === `${a.uid}:${s.n}`;
  const picks = s.choices.map((c, i) => `<button class="${i ? "" : "primary "}tg-pick" data-tg="fix" ${id} data-title="${esc(c)}">${esc(c)}</button>`).join("");
  const acts = editing
    ? `<div class="tg-edit"><input type="text" class="tg-in" maxlength="250" value="${esc(s.title)}" aria-label="New title"><button class="primary" data-tg="save" ${id}>Save</button><button data-tg="cancel">Cancel</button></div>`
    : `<div class="tg-picks">${picks}<button data-tg="edit" ${id}>Edit</button><button class="tg-keep" data-tg="keep" ${id}>Keep as is</button></div>`;
  return `<div class="tg-song"><span class="num dim">${String(s.n).padStart(2, "0")}</span><div class="tg-body"><div class="tg-t" title="${esc(s.file)}">${tgMark(s.title)}</div>${acts}</div></div>`;
}
async function tgAct(b) {
  const what = b.dataset.tg, uid = b.dataset.uid, n = Number(b.dataset.n);
  if (what === "edit") { TG.editing = `${uid}:${n}`; return tgRedraw(); }
  if (what === "cancel") { TG.editing = null; return tgRedraw(); }
  const a = (TG.data.albums || []).find(x => x.uid === uid);
  b.disabled = true;
  try {
    if (what === "update") {
      const folder = b.dataset.folder, j = await api("preview", {folder});
      S.watching.add(j.id); TG.updates.delete(folder); toast("Checking the album before you update the iPod…"); poll();
      return tgRedraw();
    }
    if (what === "keep") { await api("plugin/tags/keep", {uid, n}); toast("Kept as it is."); }
    else {
      const title = what === "save" ? ($(".tg-in") || {}).value || "" : b.dataset.title;
      const j = await api("plugin/tags/fix", {uid, n, title});
      TG.jobs.set(j.id, a); S.watching.add(j.id); toast(`Changing the title to ${title}…`); poll();
    }
    TG.editing = null; TG.data = null; tgRedraw();
    if (typeof cleanupRefresh === "function") cleanupRefresh();
  } catch (e) { b.disabled = false; toast(e.message, "bad"); }
}
jobFinished(["tags.fix"], j => {
  const a = TG.jobs.get(j.id), r = j.result || {};
  TG.jobs.delete(j.id);
  if (j.state === "done") {
    if (r.sent && a) TG.updates.set(r.folder, {album: a.album, album_artist: a.album_artist, folder: r.folder});
    toast(`Title changed to ${r.title}${r.sent ? ": Update the iPod to send it" : ""}.`, "ok", r.sent ? () => cleanupOpen("tags") : undefined);
  } else toast(`The title wasn't changed: ${String(j.error || j.state).replace(/^\w+: /, "")}`, "bad");
  TG.data = null; tgRedraw();
  if (typeof cleanupRefresh === "function") cleanupRefresh();
});
cleanupUI("tags", {icon: "tag", render: renderTags});
