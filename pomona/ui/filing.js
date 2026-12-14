/* Pomona: Settings' Filing section (pomona/filing.py), drawn in Settings, Import and filing (settings.js). A finished album's folder moves from the incoming folder to the
   done folder once it is on the iPod, checked, and its cleaned tags are written back. Loaded after app.js. */

const filingSettings = {
  html(st) {
    const path = (id, label, help, value, ph) => `<div class="set-row xp-path"><span>${label}<small>${help}</small><span class="fl-pick"><input type="text" id="${id}" value="${esc(value || "")}" placeholder="${esc(ph)}" spellcheck="false"><button class="fl-browse" data-for="${id}">Browse</button></span></span></div>`;
    return `<h3 class="set-h">Filing</h3>
      <label class="set-row"><span>Move finished albums to the done folder<small>Once an album from the incoming folder is on the iPod, checked, and its cleaned tags are written back to it, its folder moves to the done folder under its own name. It stays when only some songs were sent, a plugin holds it (Explicit content, for a song waiting for a decision), or the done folder has that name already; its row in Activity says why.</small></span><input type="checkbox" id="fl-on" ${st.file_done ? "checked" : ""}></label>
      ${path("fl-from", "Incoming folder", "Albums directly in this folder are filed.", st.file_from, "C:\\Music\\new")}
      ${path("fl-to", "Done folder", "Where finished albums go. Both folders must be inside your music folders.", st.file_to, "C:\\Music\\done")}
      ${path("fl-arch", "Archive folder", "Where every album ends up (your NAS, say). Pomona looks there for a song's MP3 when you ask for a scan and it has no copy on this PC, and reads it there; only the Archive plugin, when you switch it on, copies albums there.", st.archive_folder, "M:\\Music")}
      <p class="xs-own" id="fl-line"></p>`;
  },
  bind(m) {
    const line = $("#fl-line", m);
    const save = async changes => {
      try { await api("settings", {settings: changes}); line.textContent = ""; }
      catch (e) { line.textContent = e.message; }
    };
    $("#fl-on", m).onchange = e => save({file_done: e.target.checked});
    [["fl-from", "file_from"], ["fl-to", "file_to"], ["fl-arch", "archive_folder"]].forEach(([id, key]) => {
      $(`#${id}`, m).onchange = e => save({[key]: e.target.value.trim()});
    });
    $$(".fl-browse", m).forEach(b => b.onclick = async e => {
      e.preventDefault();
      const p = await pick("folder");
      if (!p) return;
      const f = $(`#${b.dataset.for}`, m);
      f.value = p;
      f.onchange({target: f});
    });
  },
};
