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
