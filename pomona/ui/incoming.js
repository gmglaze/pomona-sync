/* Pomona: the New view (GET /api/incoming, pomona/incoming.py). The album folders waiting in the incoming folder
   (Settings, Filing), the most recently added first; each says whether the main iPod has it already, and Send puts it on the main
   iPod (filed into done afterwards, when Filing is on). Nothing is sent on its own: decided 30 Nov 2026, "list them,
   I click". Zips of albums waiting there are listed under them (not extracted yet: Send extracts one beside itself
   and sends what it holds, as a drop of it would). Loaded after app.js. */
"use strict";

ICONS.sparkle = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v4M12 17v4M3 12h4M17 12h4M6 6l2.5 2.5M15.5 15.5 18 18M6 18l2.5-2.5M15.5 8.5 18 6"/></svg>';
icons($("#nav"));

const NEW = {data: null, at: 0, busy: false};

async function loadIncoming(force) {
  if (NEW.busy || (!force && Date.now() - NEW.at < 4000)) return NEW.data;
  NEW.busy = true;
  try { NEW.data = await api("incoming"); NEW.at = Date.now(); } catch (e) { NEW.data = {error: e.message}; }
  finally { NEW.busy = false; }
  const n = ((NEW.data || {}).albums || []).filter(a => !a.on_ipod).length;
  const c = $("#c-new");
  if (c) c.textContent = n ? n : "";
  return NEW.data;
}

function renderIncoming(el) {
  const d = NEW.data;
  if (!d) { el.innerHTML = '<div class="empty"><span class="spin"></span></div>'; loadIncoming(true).then(() => S.view === "incoming" && renderIncoming($("#view"))); return; }
  if (d.error) { el.innerHTML = `<div class="empty"><b>Couldn't list the new albums</b><span>${esc(d.error)}</span></div>`; return; }
  if (!d.set) {
    el.innerHTML = `<div class="empty"><i data-i="sparkle" style="width:44px;height:44px"></i><b>No incoming folder yet</b>
      <span>Set it in <a href="#" id="new-set">Settings, Import and filing</a>: the albums waiting in it are listed here, to send to ${esc(d.ipod_name || "the main iPod")} with a click.</span></div>`;
    $("#new-set", el).onclick = e => { e.preventDefault(); openSettings("import"); };
    return icons(el);
  }
  const ago = t => { const m = Math.round((Date.now() / 1000 - t) / 60); return m < 60 ? `${Math.max(m, 0)} min ago` : m < 2880 ? `${Math.round(m / 60)} h ago` : new Date(t * 1000).toLocaleDateString(); };
  const when = t => new Date(t * 1000).toLocaleString(undefined, {dateStyle: "medium", timeStyle: "short"});
  const albums = (d.albums || []).filter(a => matchesText(`${a.name} ${a.album} ${a.album_artist}`));
  const zipsIn = (d.zips || []).filter(z => matchesText(z.name));
  const head = `<p class="dim small" style="margin:0 2px 10px">${esc(d.folder)} · ${plural((d.albums || []).length, "album")} waiting${d.loose ? ` · ${plural(d.loose, "loose song")} not in an album folder` : ""} · Send puts an album on ${esc(d.ipod_name || "the main iPod")}</p>`;
  el.innerHTML = head + (albums.length ? `<div class="list new-list">${albums.map(a => `<div class="li" data-path="${esc(a.path)}">
      <div style="min-width:0"><div>${esc(a.album || a.name)}</div><div class="small muted">${esc([a.album_artist, a.album && a.album !== a.name ? a.name : ""].filter(Boolean).join(" · "))}</div></div>
      <span class="small muted" title="Added ${esc(when(a.added || a.changed))}; songs last changed ${esc(when(a.changed))}">${plural(a.songs, "song")} · added ${ago(a.added || a.changed)}</span>
      ${a.sending ? `<span class="chip teal">${esc(a.sending)}</span>` : a.on_ipod ? '<span class="chip green" title="The main iPod has an album of this name already: Send updates it">On the iPod</span>' : ""}
      ${shownOf(PLUGIN_UI.newActs).map(([id, x]) => `<button class="rowbtn" data-new-act="${esc(id)}" title="${esc(x.title || "")}">${esc(x.label)}</button>`).join("")}
      <button class="rowbtn send"${a.sending ? " disabled" : ""}>${a.on_ipod ? "Send again" : "Send"}</button></div>`).join("")}</div>`
    : zipsIn.length ? "" : `<div class="empty"><b>Nothing waiting</b><span>New album folders in ${esc(d.folder)} show up here.</span></div>`)
    + (zipsIn.length ? `<h3 class="xp-group">Zips not extracted yet <span class="dim small">${zipsIn.length}</span></h3><div class="list new-list">${zipsIn.map(z => `<div class="li" data-zip="${esc(z.path)}">
      <div style="min-width:0"><div>${esc(z.name)}</div><div class="small muted">${plural(z.songs, "song")}${z.albums > 1 ? ` in ${z.albums} albums` : ""} · ${(z.size / 1e6).toFixed(0)} MB</div></div>
      <span class="small muted">added ${ago(z.added)}</span>${z.unzipping ? '<span class="chip teal">extracting</span>' : ""}
      <button class="rowbtn unzip"${z.unzipping ? " disabled" : ""}>Extract and send</button></div>`).join("")}</div>` : "");
  $$(".send", el).forEach(b => b.onclick = async e => {
    const row = e.currentTarget.closest(".li");
    b.disabled = true;
    try {
      const j = await api("import", {folder: row.dataset.path, device: d.ipod || undefined});
      S.watching.add(j.id); toast(`Sending ${row.dataset.path.split(/[\\/]/).pop()} to ${d.ipod_name || "the main iPod"}…`);
      await loadIncoming(true); renderIncoming($("#view")); poll();
    } catch (err) { b.disabled = false; toast(err.message, "bad"); }
  });
  $$("[data-new-act]", el).forEach(b => b.onclick = async e => {   // a plugin's button (newAlbumAction)
    const x = PLUGIN_UI.newActs.get(b.dataset.newAct), path = e.currentTarget.closest(".li").dataset.path;
    const a = (d.albums || []).find(y => y.path === path);
    if (!x || !a) return;
    b.disabled = true;
    try { await x.run({path: a.path, name: a.name, album: a.album, album_artist: a.album_artist}); } catch (err) { toast(err.message, "bad"); } finally { b.disabled = false; }
  });
  $$(".unzip", el).forEach(b => b.onclick = async e => {
    b.disabled = true;
    await handlePaths([e.currentTarget.closest(".li").dataset.zip], null, d.ipod || undefined);   // as a drop of it, to the main iPod
    await loadIncoming(true); if (S.view === "incoming") renderIncoming($("#view"));
  });
  icons(el);
}

function matchesText(s) { return !S.q || s.toLowerCase().includes(S.q.toLowerCase()); }

setInterval(() => { if (document.visibilityState === "visible") loadIncoming().then(() => S.view === "incoming" && !NEW.busy && renderIncoming($("#view"))); }, 15000);
loadIncoming(true);
