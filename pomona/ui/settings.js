/* Pomona UI: the Settings view. Groups in a list on the left, one shown at a time (like the torrent-rules app's
   Settings), each reachable directly: openSettings("import") opens Settings, Import and filing, from any view.
   A group is registered with settingsGroup(id, {label, section, html(cur), bind(el, cur)}): cur is GET
   /api/settings ({settings, rules, plugins, data_folder}). The app's own groups are below; each enabled plugin gets
   a group of its own, drawn from the settings it declares (pluginGroup), and a plugin with more to show registers its
   own group the same way from its window script, in place of that one (as Explicit content does). A plugin's group
   shows only while it is on. The section module (devices.js) keeps their html(st) and bind(el) and is
   drawn inside its group. Loaded after app.js. */
"use strict";

const SET = {group: "general", cur: null, drawn: null};
const SET_GROUPS = new Map();      // id -> {label, section, plugin, html(cur), bind(el, cur)}
const SET_SECTIONS = ["Pomona", "Plugins", ""];
function settingsGroup(id, g) { SET_GROUPS.set(id, {section: "Pomona", ...g, plugin: scriptPlugin()}); }
/* Settings, on a group (its id: general, appearance, ipods, import, updates, automation, plugins, about, a plugin's
   own, such as explicit, or plugin:<id>); without one, the group shown last */
function openSettings(group) {
  if (typeof group === "string" && group) SET.group = group;
  SET.drawn = null;
  setView("settings");
}

const THEMES = [["midnight", "Midnight", "#102A43", "#E8A33D"], ["graphite", "Graphite", "#222226", "#0A84FF"], ["daylight", "Daylight", "#FFFFFF", "#FA2D48"],
                ["aurora", "Aurora", "#1E1633", "#C084FC"], ["forest", "Forest", "#15241F", "#34D399"]];
function updLine() {
  const u = (S.status || {}).update; if (!u) return "";
  const when = u.checked ? new Date(u.checked * 1000).toLocaleTimeString([], {hour: "numeric", minute: "2-digit"}) : "not yet";
  const st = u.state === "error" ? `Last check failed: ${esc(u.error)}` : u.latest ? `${esc(u.latest)} found` : "You have the latest";
  return `Pomona ${esc(u.current)}. ${st} (checked ${when}). Automatic: every ${u.channel === "staging" ? "5 minutes" : "4 hours"}.`;
}
function mainLine(st) {      // Settings: the default iPod (pomona/devices/main.py)
  return st.main_device
    ? `${esc(st.main_device_name || "iPod")}. Scripts and the command line use it when they name no iPod${pluginOn("auto_import") ? ", and its sends file albums into the done folder" : ""}. Each iPod keeps its own library; Forget it and the next iPod Pomona reads becomes the main one.`
    : "None yet: the first iPod Pomona reads becomes its main iPod.";
}
const setTog = (ru, k, label, help) => `<label class="set-row"><span>${label}<small>${help}</small></span><input type="checkbox" data-r="${k}" ${ru[k] ? "checked" : ""}></label>`;
const setSave = changes => api("settings", {settings: changes}).then(r => { SET.cur = r; S.settings = r.settings || S.settings; return r; });
function setRules(el) { $$("input[data-r]", el).forEach(x => x.onchange = () => api("settings", {rules: {[x.dataset.r]: x.checked}}).then(r => { SET.cur = r; })); }

/* ---------- the app's own groups ---------- */
settingsGroup("general", {
  label: "General",
  html: ({settings: st}) => `<h2>General</h2>
    <div class="set-row"><span>Check the iPod for changes<small>Re-reads the library only when the iPod's database changed (songs deleted or played on the iPod).</small></span>
      <select id="s-ar">${[[0, "Off"], [1, "Every minute"], [5, "Every 5 minutes"], [15, "Every 15 minutes"]].map(([v, l]) => `<option value="${v}" ${+st.auto_refresh_minutes === v ? "selected" : ""}>${l}</option>`).join("")}</select></div>
    <label class="set-row"><span>Show play counts<small>A Plays column in albums and songs, and "Most played" sorting.</small></span><input type="checkbox" id="s-plays" ${st.show_plays ? "checked" : ""}></label>`,
  bind(el) {
    $("#s-ar", el).onchange = e => setSave({auto_refresh_minutes: +e.target.value});
    $("#s-plays", el).onchange = async e => { S.settings.show_plays = e.target.checked; await setSave({show_plays: e.target.checked}); syncSortOptions(); };
  },
});
settingsGroup("appearance", {
  label: "Appearance",
  html: ({settings: st}) => `<h2>Appearance</h2><p class="set-p">Theme</p><div class="themes">${THEMES.map(([k, n, bg, ac]) => `<div class="sw ${st.theme === k ? "on" : ""}" data-k="${k}"><i style="background:linear-gradient(135deg,${bg} 0 62%,${ac} 62%)"></i>${n}</div>`).join("")}</div>`,
  bind(el) {
    $$(".sw", el).forEach(x => x.onclick = async () => { $$(".sw", el).forEach(y => y.classList.remove("on")); x.classList.add("on");
      document.documentElement.dataset.theme = x.dataset.k; await setSave({theme: x.dataset.k}); });
  },
});
settingsGroup("ipods", {
  label: "iPods",
  html: ({settings: st}) => `<h2>iPods</h2>
    <div class="set-row"><span>Main iPod<small id="s-main-line">${mainLine(st)}</small></span>${S.shown && S.shown !== st.main_device && S.shown !== "TEST-IPOD" ? '<button id="s-make-main">Make the shown iPod main</button>' : ""}<button id="s-forget" ${st.main_device ? "" : "disabled"}>Forget</button></div>
    <label class="set-row"><span>Use Wi-Fi when an iPod isn't plugged in<small>An iPod Pomona has read before, when it allows Wi-Fi sync (iTunes' "Sync with this iPod over Wi-Fi") and is on the same network as this PC. About six times slower than the cable, which is used whenever it's in.</small></span><input type="checkbox" id="s-wifi" ${st.wifi_sync ? "checked" : ""}></label>
    ${typeof deviceSettings === "object" ? deviceSettings.html(st) : ""}`,
  bind(el) {
    $("#s-wifi", el).onchange = e => setSave({wifi_sync: e.target.checked});
    const mk = $("#s-make-main", el);
    if (mk) mk.onclick = async () => {     // the iPod shown in the window becomes the default one
      const d = ((S.status || {}).devices || []).find(x => x.udid === S.shown) || {};
      const r = await setSave({main_device: S.shown, main_device_name: d.name || "iPod"});
      $("#s-main-line", el).textContent = mainLine(r && r.settings ? r.settings : {}); mk.remove(); poll();
    };
    $("#s-forget", el).onclick = async e => {     // two clicks: the first asks, the second forgets
      const b = e.currentTarget;
      if (!b.classList.contains("armed")) { b.classList.add("armed", "danger"); b.textContent = "Forget it?"; return; }
      const r = await setSave({main_device: "", main_device_name: ""});
      b.classList.remove("armed", "danger"); b.textContent = "Forget"; b.disabled = true;
      $("#s-main-line", el).textContent = mainLine(r && r.settings ? r.settings : {});
    };
    if (typeof deviceSettings === "object") deviceSettings.bind(el);
  },
});
settingsGroup("import", {
  label: "Import and filing",
  html: ({settings: st, rules: ru}) => `<h2>Import and filing</h2>
    <label class="set-row"><span>Import without review<small>Drops and Import go straight onto the iPod, unless something needs a look. Off: every import opens the review first.</small></span><input type="checkbox" id="s-imp" ${st.import_without_review !== false ? "checked" : ""}></label>
    <label class="set-row"><span>Remove store purchases once their MP3 copy is on the iPod<small>For music you buy, download and convert to MP3: after each library read, a store song with an MP3 song of the same title by the same artist on that iPod is removed. Songs the iPod added itself from your account can't be removed by a computer; Cleanup, Can't play, says how.</small></span><input type="checkbox" id="s-store" ${st.remove_converted_store ? "checked" : ""}></label>
    ${setTog(ru, "write_back", "Write cleaned tags back to my files", "After a verified send; the old tags are kept for an exact restore.")}
    ${setTog(ru, "catalog", "Check albums against Apple's catalogue", "Official titles, explicit flags, missing tracks.")}
    ${setTog(ru, "fetch_cover", "Use Apple's cover when an album has none", "Exact album matches only.")}
    <h3 class="set-h">Archive</h3>
    <div class="set-row xp-path"><span>Archive folder<small>Where every album ends up (your NAS, say). Pomona looks there for a song's MP3 when you ask for a scan and it has no copy on this PC, and reads it there; only the Archive plugin, when you switch it on, copies albums there.</small><span class="fl-pick"><input type="text" id="fl-arch" value="${esc(st.archive_folder || "")}" placeholder="M:\\Music" spellcheck="false"><button class="fl-browse" data-for="fl-arch">Browse</button></span></span></div>
    <p class="xs-own" id="fl-line"></p>
    <p class="xs-own">Zips you drop are extracted into Pomona's own unzipped folder (into the incoming folder, when you switch on the Auto-import plugin and set one), then imported. The zip itself is kept.</p>`,
  bind(el) {
    $("#s-imp", el).onchange = e => { S.settings.import_without_review = e.target.checked; setSave({import_without_review: e.target.checked}); };
    $("#s-store", el).onchange = e => { S.settings.remove_converted_store = e.target.checked; setSave({remove_converted_store: e.target.checked}); };
    setRules(el);
    const line = $("#fl-line", el);
    $("#fl-arch", el).onchange = async e => {
      try { await setSave({archive_folder: e.target.value.trim()}); line.textContent = ""; } catch (err) { line.textContent = err.message; }
    };
    $$(".fl-browse", el).forEach(b => b.onclick = async e => {
      e.preventDefault();
      const p = await pick("folder");
      if (!p) return;
      const f = $(`#${b.dataset.for}`, el);
      f.value = p;
      f.onchange({target: f});
    });
  },
});
settingsGroup("updates", {
  label: "Updates",
  html: ({settings: st}) => `<h2>Updates</h2>
    <div class="set-row"><span>Release channel<small>Production gets full releases. Staging also gets test builds before they are released.</small></span>
      <select id="s-ch">${[["production", "Production"], ["staging", "Staging (test builds)"]].map(([v, l]) => `<option value="${v}" ${(st.update_channel || "production") === v ? "selected" : ""}>${l}</option>`).join("")}</select></div>
    <div class="set-row"><span>Check for updates<small id="s-upd-line">${updLine()}</small></span>
      <span class="row2" style="gap:8px;flex:0 0 auto"><select id="s-um">${[[0, "Automatic"], [5, "Every 5 minutes"], [60, "Every hour"], [240, "Every 4 hours"], [1440, "Once a day"]].map(([v, l]) => `<option value="${v}" ${+(st.update_minutes || 0) === v ? "selected" : ""}>${l}</option>`).join("")}</select>
      <button id="s-chk">Check now</button></span></div>`,
  bind(el) {
    $("#s-ch", el).onchange = e => setSave({update_channel: e.target.value});
    $("#s-um", el).onchange = e => setSave({update_minutes: +e.target.value});
    $("#s-chk", el).onclick = async () => { await api("update", {action: "check"}); $("#s-upd-line", el).textContent = "Checking…";
      setTimeout(() => { const l = $("#s-upd-line", el); if (l) l.innerHTML = updLine(); }, 4000); };
  },
});
settingsGroup("automation", {
  label: "Automation",
  html: ({settings: st}) => `<h2>Automation</h2>
    <label class="set-row"><span>Accept automation requests<small>Lets scripts and Claude on this PC send jobs as files in Pomona's automation folder. Each is checked like the window's own (this run's token, your music folders only) and shows in Activity.</small></span><input type="checkbox" id="s-auto" ${st.automation_inbox ? "checked" : ""}></label>`,
  bind(el) { $("#s-auto", el).onchange = e => setSave({automation_inbox: e.target.checked}); },
});
settingsGroup("plugins", {
  label: "Plugins", section: "Plugins",
  html: ({plugins, plugin_folders: folders}) => `<h2>Plugins</h2><p class="set-p">Features only some people need. Each is off until you switch it on; once on, it has its own group here, and what it does shows in Activity.</p>
    ${(plugins || []).length ? plugins.map(p => `<label class="set-row"><span>${esc(p.name)}<small>${esc(p.description)}</small>${plSource(p)}${p.off ? `<small class="pl-off">Switched off for this run: ${esc(p.off)}</small>` : ""}</span><input type="checkbox" class="pl-on" data-p="${esc(p.id)}" ${p.enabled ? "checked" : ""}></label>`).join("")
      : '<div class="empty-line">No plugins yet.</div>'}
    <h3 class="set-h">Plugin folders</h3>
    <p class="set-p">A plugin that isn't part of Pomona, in a folder of its own with a pomona_plugin.json. Pomona shows you its files first and loads it only after you trust them; if they change, it waits until you trust them again.</p>
    ${(folders || []).map(f => `<div class="set-row pl-folder" data-f="${esc(f.folder)}"><span>${esc(f.name)}${f.version ? ` <span class="dim small">${esc(f.version)}</span>` : ""}<small class="path">${esc(f.folder)}</small>${f.why ? `<small class="pl-off">${esc(f.why)}</small>` : ""}</span>
      <span class="chip ${PL_FOLDER[f.state] ? PL_FOLDER[f.state][1] : ""}">${esc(PL_FOLDER[f.state] ? PL_FOLDER[f.state][0] : f.state)}</span>
      ${f.state === "loaded" ? "" : '<button class="pl-again">Look again</button>'}<button class="pl-forget">Remove</button></div>`).join("")}
    <div class="set-row"><span>Add a plugin folder<small>Pick the folder that holds its pomona_plugin.json.</small></span><button id="pl-add">Add a plugin folder</button></div>`,
  bind(el) {
    $$(".pl-on", el).forEach(x => x.onchange = async () => {
      try { await setSave({plugins: {[x.dataset.p]: {enabled: x.checked}}}); }
      catch (e) { x.checked = !x.checked; return toast(e.message, "bad"); }
      SET.drawn = null; renderSettings($("#view")); poll();
    });
    $("#pl-add", el).onclick = async () => { const f = await pick("folder"); if (f) plTrust(f); };
    $$(".pl-folder", el).forEach(row => {
      const again = $(".pl-again", row); if (again) again.onclick = () => plTrust(row.dataset.f);
      $(".pl-forget", row).onclick = async e => {     // two clicks: the first asks
        const b = e.currentTarget;
        if (!b.classList.contains("armed")) { b.classList.add("armed", "danger"); b.textContent = "Remove it?"; return; }
        try { await api("plugin_folder", {action: "forget", folder: row.dataset.f}); toast("Removed. Pomona won't load it again."); }
        catch (err) { toast(err.message, "bad"); }
        SET.drawn = null; renderSettings($("#view")); poll();
      };
    });
  },
});
const PL_FOLDER = {loaded: ["Trusted", "green"], changed: ["Changed since you trusted it", "amber"], refused: ["Not loaded", "red"],
                   failed: ["Failed while loading", "red"], missing: ["Folder not found", "amber"]};
function plSource(p) {
  if (!p.source) return "";
  const f = ((SET.cur || {}).plugin_folders || []).find(x => x.id === p.id) || {};
  return `<small class="dim">From a plugin folder${f.version ? `, version ${esc(f.version)}` : ""}: <span class="path">${esc(p.source)}</span></small>`;
}
/* Add a plugin folder (or look at one again): its manifest, every file Pomona would load and the SHA-256 over them,
   then Trust. Nothing in the folder runs until you click Trust (POST /api/plugin_folder, pomona/plugins/external.py). */
async function plTrust(folder) {
  let lk;
  try { lk = await api("plugin_folder", {action: "look", folder}); } catch (e) { return toast(e.message, "bad"); }
  const m = lk.manifest || {}, kb = n => n < 1024 ? `${n} bytes` : `${(n / 1024).toFixed(n < 10240 ? 1 : 0)} KB`;
  const shown = lk.files.slice(0, 200);
  modal(`<h3>Trust this plugin?</h3>
    <p class="dim small path">${esc(lk.folder)}</p>
    ${lk.manifest ? `<div class="pl-man"><div><b>${esc(m.name)}</b> <span class="dim">${esc(m.version)}</span></div>
      <div class="small muted">id ${esc(m.id)} · plugin API ${esc(m.api)} · entry ${esc(m.entry)}</div></div>` : ""}
    ${lk.problem ? `<div class="note red">Pomona can't load it: ${esc(lk.problem)}</div>` : `
    <p class="small">It runs inside Pomona with the same access to your files as Pomona itself. Trust it only if you know where it came from.</p>
    <details class="pl-files"><summary>${plural(lk.files.length, "file")} to load, ${esc(kb(lk.size))}</summary>
      <ul>${shown.map(f => `<li><span class="path">${esc(f.path)}</span> <span class="dim small">${esc(kb(f.size))}</span></li>`).join("")}${lk.files.length > shown.length ? `<li class="dim">and ${lk.files.length - shown.length} more</li>` : ""}</ul></details>
    <div class="small">SHA-256 of all of them</div><code class="pl-sha">${esc(lk.sha256)}</code>`}
    <div class="btns"><button id="pl-cancel">Cancel</button>${lk.problem ? "" : '<button class="primary" id="pl-trust">Trust</button>'}</div>`, md => {
    $("#pl-cancel", md).onclick = closeModal;
    const t = $("#pl-trust", md);
    if (t) t.onclick = async () => {
      t.disabled = true;
      try {
        const r = await api("plugin_folder", {action: "trust", folder: lk.folder, sha256: lk.sha256});
        closeModal();
        const f = r.folder || {};
        toast(f.state === "loaded" ? `${f.name} is trusted and loaded. Switch it on above when you want it.` : `${f.name} is trusted, but not loaded: ${f.why}`, f.state === "loaded" ? "ok" : "bad");
      } catch (e) { t.disabled = false; return toast(e.message, "bad"); }
      SET.group = "plugins"; SET.drawn = null; renderSettings($("#view")); poll();
    };
  });
}
settingsGroup("about", {
  label: "About", section: "",
  html: cur => `<h2>About</h2><div class="set-about">
    <div><b>Pomona Music Sync</b> <span class="muted">${esc((S.status || {}).version || "")}</span></div>
    <div class="muted small">Loads mp3 albums onto an iPod touch's own Music app, no iTunes needed, with your tags cleaned first.</div>
    <div class="muted small">Your settings, reports and backups: <span class="path">${esc(cur.data_folder || "")}</span></div>
    <div class="muted small">Free software under the GNU GPL version 3.</div></div>`,
  bind() {},
});

/* ---------- a plugin's own group, from the settings it declares ---------- */
function pluginField(p, f) {
  const id = `pl-${p.id}-${f.key}`, v = f.value;
  let ctl;
  if (f.kind === "bool") return `<label class="set-row"><span>${esc(f.label)}<small>${esc(f.help)}</small></span><input type="checkbox" id="${id}" data-k="${esc(f.key)}" data-t="bool" ${v ? "checked" : ""}></label>`;
  if (f.kind === "int") ctl = `<input type="number" id="${id}" data-k="${esc(f.key)}" data-t="int" min="${f.lo}" max="${f.hi}" value="${esc(v)}">`;
  else if (f.kind === "choice") ctl = `<select id="${id}" data-k="${esc(f.key)}" data-t="choice">${f.choices.map(([c, l]) => `<option value="${esc(c)}" ${c === v ? "selected" : ""}>${esc(l)}</option>`).join("")}</select>`;
  else if (f.kind === "lines") return `<div class="set-row xp-path"><span>${esc(f.label)}<small>${esc(f.help)}</small><textarea id="${id}" data-k="${esc(f.key)}" data-t="lines" rows="8" spellcheck="false">${esc(v)}</textarea></span></div>`;
  else {
    const folder = ["folder", "path", "music_folder"].includes(f.kind);
    return `<div class="set-row xp-path"><span>${esc(f.label)}<small>${esc(f.help)}</small><span class="fl-pick"><input type="text" id="${id}" data-k="${esc(f.key)}" data-t="text" value="${esc(v)}" spellcheck="false">${folder ? `<button class="pl-browse" data-for="${id}">Browse</button>` : ""}</span></span></div>`;
  }
  return `<div class="set-row"><span>${esc(f.label)}<small>${esc(f.help)}</small></span>${ctl}</div>`;
}
function pluginGroup(p) {
  return {
    label: p.name, section: "Plugins",
    html: () => `<h2>${esc(p.name)}</h2><p class="set-p">${esc(p.description)} <a href="#" class="pl-page">Show it in Activity</a></p>
      ${p.watches ? `<label class="set-row"><span>Hands-off<small>What it finds on its own goes straight through, without waiting for your Go, including plans it found earlier that are still waiting. Bulk work it marks as yours still waits for Go. Off: each plan waits in Activity for your Go.</small></span><input type="checkbox" class="pl-fw" data-k="hands_off" ${p.hands_off ? "checked" : ""}></label>` : ""}
      ${p.claims_drops ? `<label class="set-row"><span>Act on drops without asking<small>A drop of its files goes straight through. Off: a drop shows its plan and waits for your Go.</small></span><input type="checkbox" class="pl-fw" data-k="drop_go" ${p.drop_go ? "checked" : ""}></label>` : ""}
      ${p.settings.map(f => pluginField(p, f)).join("")}<p class="xs-own pl-line"></p>`,
    bind(el) {
      const line = $(".pl-line", el);
      const save = async (ch, input) => {
        try { const r = await setSave({plugins: {[p.id]: ch}}); line.textContent = ""; const fresh = (r.plugins || []).find(x => x.id === p.id); if (fresh) Object.assign(p, fresh); }
        catch (e) { line.textContent = e.message; if (input && input.type === "checkbox") input.checked = !input.checked; }
      };
      $$(".pl-fw", el).forEach(x => x.onchange = () => save({[x.dataset.k]: x.checked}, x));
      $$("[data-t]", el).forEach(x => x.onchange = () => {
        const t = x.dataset.t, v = t === "bool" ? x.checked : t === "int" ? +x.value : x.value.trim();
        save({settings: {[x.dataset.k]: v}}, x);
      });
      $$(".pl-browse", el).forEach(b => b.onclick = async e => {
        e.preventDefault();
        const got = await pick("folder"); if (!got) return;
        const f = $(`#${b.dataset.for}`, el); f.value = got; f.onchange();
      });
      const pg = $(".pl-page", el); if (pg) pg.onclick = e => { e.preventDefault(); openPlugin(p.id); };
    },
  };
}

/* ---------- the view ---------- */
/* The groups shown: the app's own, and a plugin's only while it is on */
function setShown(cur) {
  const on = new Set((cur.plugins || []).filter(p => p.enabled).map(p => p.id));
  return [...SET_GROUPS].filter(([, g]) => !g.plugin || on.has(g.plugin));
}
function settingsNav(cur) {
  const own = new Set([...SET_GROUPS.values()].map(g => g.plugin).filter(Boolean));   // plugins with a group of their own
  for (const p of cur.plugins || []) {
    if (p.enabled && !own.has(p.id)) SET_GROUPS.set("plugin:" + p.id, pluginGroup(p)); else SET_GROUPS.delete("plugin:" + p.id);
  }
  const shown = setShown(cur);
  if (!shown.some(([id]) => id === SET.group)) SET.group = "general";
  return `<nav class="setnav" aria-label="Settings groups">${SET_SECTIONS.map(sec => {
    const ids = shown.filter(([, g]) => g.section === sec);
    return ids.length ? `${sec ? `<div class="grp">${esc(sec)}</div>` : '<div class="grp gap"></div>'}${ids.map(([id, g]) => `<a href="#" data-g="${esc(id)}" class="${id === SET.group ? "on" : ""}"${id === SET.group ? ' aria-current="page"' : ""}>${esc(g.label)}</a>`).join("")}` : "";
  }).join("")}</nav>`;
}
async function renderSettings(el, force) {
  if (!force && SET.drawn === SET.group && $(".set", el)) return;   // a poll or a library read: leave what is being edited
  if (!SET.cur || force !== false) {
    try { SET.cur = await api("settings"); } catch (e) { el.innerHTML = `<div class="empty"><b>Settings can't be read</b><span>${esc(e.message)}</span></div>`; return; }
  }
  if (S.view !== "settings") return;
  const cur = SET.cur, nav = settingsNav(cur), g = SET_GROUPS.get(SET.group);
  el.innerHTML = `<div class="set">${nav}<div class="setbody" data-group="${esc(SET.group)}">${g.html(cur)}</div></div>`;
  SET.drawn = SET.group;
  icons(el);
  $$(".setnav a", el).forEach(a => a.onclick = e => { e.preventDefault(); SET.group = a.dataset.g; SET.drawn = null; renderSettings(el, false); });
  try { history.replaceState(null, "", "#settings/" + SET.group); } catch (e) { /* no history here: no link */ }
  try { g.bind($(".setbody", el), cur); } catch (e) { console.warn(e); }
}

/* A link to a group: #settings/<group id> in the window's address opens it (the address follows the group shown) */
function settingsFromHash() {
  const m = /^#settings\/([a-z0-9_:]+)$/.exec(location.hash || "");
  if (m) openSettings(m[1]);
}
window.addEventListener("hashchange", settingsFromHash);
if (location.hash) setTimeout(settingsFromHash, 0);   // opened with a link to a group
