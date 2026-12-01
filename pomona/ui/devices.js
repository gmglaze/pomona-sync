/* Pomona: the iPod switcher (pomona/devices). The device panel above it is the iPod shown; when Pomona knows more than
   one iPod, each is listed here and a click shows it: its Albums, Songs, Cleanup and covers, and drops go to it.
   Pomona switches to an iPod as it is plugged in, unless the shown one is still connected and in use. Loaded after
   app.js. */

function renderDevices() {
  const el = $("#devices"), st = S.status;
  if (!el || !st) return;
  const list = st.devices || [];
  if (list.length < 2) { el.innerHTML = ""; return; }
  const how = d => d.connected ? (d.via === "Wi-Fi" ? "Wi-Fi" : "USB") : "not connected";
  el.innerHTML = list.map(d => `<button class="dev-row${d.shown ? " on" : ""}" data-u="${esc(d.udid)}"${d.shown ? ' aria-current="true"' : ""} title="${esc(d.name)}${d.ios ? ` · iOS ${esc(d.ios)}` : ""}">
      <span class="dot ${d.connected ? "on" : ""}"></span><span class="nm">${esc(d.name)}</span>${d.main ? '<span class="chip sm">main</span>' : ""}
      <small>${how(d)}${d.songs != null ? ` · ${Number(d.songs).toLocaleString()} songs` : ""}</small></button>`).join("");
  $$(".dev-row", el).forEach(b => b.onclick = async () => {
    if (b.classList.contains("on")) return;
    try { await api("show", {device: b.dataset.u}); await poll(); }
    catch (e) { toast(e.message, "bad"); }
  });
}

/* Settings' iPods section: what each iPod keeps (pomona/devices/rules.py). Folders whose albums an iPod should hold;
   when it connects (or on Check now), the albums it doesn't have yet are sent to it. Nothing is ever removed. */
const deviceSettings = {
  html() {
    return `<details class="xp-set dv-set"><summary>iPods<small>what each keeps</small></summary><div id="dv-rules" class="dim small">Loading…</div></details>`;
  },
  async bind(m) {
    const el = $("#dv-rules", m);
    let all;
    try { all = await api("rules"); } catch (e) { el.textContent = e.message; return; }
    el.className = "";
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
