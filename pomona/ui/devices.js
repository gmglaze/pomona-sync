/* Pomona: the iPod picker (pomona/devices). The device panel is the iPod shown; when Pomona knows more than one
   iPod, the panel opens a dropdown of them (asked for 30 Nov 2026: show only the one shown, not the whole list) and a
   click shows that one: its Albums, Songs, Cleanup and covers, and drops go to it. Pomona switches to an iPod as its
   cable is plugged in, unless the shown one is still connected and in use, and opens on the iPod shown last.
   Loaded after app.js. */

ICONS.chev = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m6 9 6 6 6-6"/></svg>';
const PICK = {open: false, html: ""};

function renderDevices() {
  const el = $("#devices"), card = $("#device"), st = S.status;
  if (!el || !card || !st) return;
  const list = st.devices || [], many = list.length > 1;
  card.classList.toggle("pick", many);
  if (many) {
    Object.assign(card, {tabIndex: 0, title: "Show another iPod"});
    card.setAttribute("role", "button"); card.setAttribute("aria-haspopup", "listbox"); card.setAttribute("aria-expanded", String(PICK.open));
    const row = $(".row", card);
    if (row && !$(".caret", row)) row.insertAdjacentHTML("beforeend", `<span class="caret" aria-hidden="true">${ICONS.chev}</span>`);
  } else {
    PICK.open = false; card.removeAttribute("tabindex"); card.removeAttribute("title");
    ["role", "aria-haspopup", "aria-expanded"].forEach(a => card.removeAttribute(a));
  }
  el.classList.toggle("open", PICK.open);
  if (!many || !PICK.open) { el.innerHTML = PICK.html = ""; return; }
  const how = d => d.connected ? (d.trusted === false ? "USB, waiting for Trust" : d.via === "Wi-Fi" ? "Wi-Fi" : "USB") : "not connected";
  const html = list.map(d => `<button class="dev-row${d.shown ? " on" : ""}" role="option" aria-selected="${d.shown}" data-u="${esc(d.udid)}" title="${esc(d.name)}${d.ios ? ` · iOS ${esc(d.ios)}` : ""}">
      <span class="dot ${d.connected ? "on" : ""}"></span><span class="nm">${esc(d.name)}</span>${d.main ? '<span class="chip sm">main</span>' : ""}
      <small>${how(d)}${d.songs != null ? ` · ${Number(d.songs).toLocaleString()} songs` : ""}</small></button>`).join("");
  const r = card.getBoundingClientRect();
  Object.assign(el.style, {top: `${Math.round(r.bottom + 4)}px`, left: `${Math.round(r.left)}px`, width: `${Math.round(r.width)}px`});
  if (html === PICK.html) return;  // the status poll changed nothing in it: keep the focus where it is
  el.innerHTML = PICK.html = html;
  $$(".dev-row", el).forEach(b => b.onclick = async e => {
    e.stopPropagation();
    pickOpen(false);
    if (b.classList.contains("on")) return;
    try { await api("show", {device: b.dataset.u}); await poll(); }
    catch (err) { toast(err.message, "bad"); }
  });
}

function pickOpen(open) {
  PICK.open = open;
  renderDevices();
  if (open) { const on = $("#devices .dev-row.on") || $("#devices .dev-row"); if (on) on.focus(); }
}

(() => {
  const card = $("#device");
  card.addEventListener("click", e => {
    if (!card.classList.contains("pick") || e.target.closest("a,button,input")) return;
    e.stopPropagation();
    pickOpen(!PICK.open);
  });
  card.addEventListener("keydown", e => {
    if (!card.classList.contains("pick")) return;
    if (e.key === "Enter" || e.key === " " || e.key === "ArrowDown") { e.preventDefault(); pickOpen(true); }
  });
  $("#devices").addEventListener("keydown", e => {
    const rows = $$("#devices .dev-row"), i = rows.indexOf(document.activeElement);
    if (e.key === "Escape") { e.preventDefault(); pickOpen(false); card.focus(); }
    else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const next = rows[(i + (e.key === "ArrowDown" ? 1 : rows.length - 1)) % rows.length];
      if (next) next.focus();
    }
  });
  document.addEventListener("click", e => { if (PICK.open && !e.target.closest("#devices")) pickOpen(false); });
  window.addEventListener("resize", () => { if (PICK.open) pickOpen(false); });
})();

/* Settings, iPods (settings.js draws it in that group): what each iPod keeps (pomona/devices/rules.py). Folders whose albums an iPod should hold;
   when it connects (or on Check now), the albums it doesn't have yet are sent to it. Nothing is ever removed. */
const deviceSettings = {
  html() {
    return `<h3 class="set-h">What each iPod keeps</h3><div id="dv-rules" class="dv-set dim small">Loading…</div>`;
  },
  async bind(m) {
    const el = $("#dv-rules", m);
    let all;
    try { all = await api("rules"); } catch (e) { el.textContent = e.message; return; }
    el.className = "dv-set";
    const draw = () => {
      const ids = Object.keys(all);
      el.innerHTML = ids.length ? ids.map(u => { const r = all[u];
        return `<div class="dv-ipod" data-u="${esc(u)}"><div class="set-row"><span><b>${esc(r.name)}</b>${r.main ? ' <span class="chip sm">main</span>' : ""}
          <small>${r.keep.length ? "Keeps the albums in these folders: what it doesn't have is sent to it. Nothing is removed." : "Keeps no folders: it gets what you send it."}</small></span></div>
          ${r.keep.length ? `<ul class="dv-folders">${r.keep.map((k, i) => `<li><span>${esc(k)}</span><button class="rowbtn dv-rm" data-i="${i}">Remove</button></li>`).join("")}</ul>` : ""}
          <div class="dv-btns"><button class="dv-add">Add a folder</button>
          ${r.keep.length ? `<label class="dv-auto-l"><input type="checkbox" class="dv-auto" ${r.auto ? "checked" : ""}> Send when it connects</label><button class="dv-check">Check now</button>` : ""}</div></div>`; }).join("")
        : "No iPods yet: plug one in.";
      $$(".dv-ipod", el).forEach(box => {
        const u = box.dataset.u, r = all[u];
        const save = async (keep, auto) => {
          try { const out = await api("rules", {device: u, keep, auto}); all[u] = {...r, keep: out.keep, auto: out.auto}; draw(); }
          catch (e) { toast(e.message, "bad"); }
        };
        $(".dv-add", box).onclick = async e => { e.preventDefault(); const p = await pick("folder"); if (p) save([...r.keep, p], r.auto); };
        $$(".dv-rm", box).forEach(b => b.onclick = e => { e.preventDefault(); save(r.keep.filter((_, i) => i !== +b.dataset.i), r.auto); });
        const auto = $(".dv-auto", box); if (auto) auto.onchange = () => save(r.keep, auto.checked);
        const chk = $(".dv-check", box);
        if (chk) chk.onclick = async e => {
          e.preventDefault();
          try { await api("keep", {device: u}); toast(`Checking what ${r.name} keeps: anything missing is queued in Activity.`); poll(); }
          catch (err) { toast(err.message, "bad"); }
        };
      });
    };
    draw();
  },
};
