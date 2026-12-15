/* Album judge plugin, window script: its Settings group, the declared settings (on/off is the plugin's own switch in
   Settings, Plugins) with the API key, Test key and what this month has used. Loaded from /static/plugins/album_judge/
   while the plugin is on, after Pomona's own scripts, and built on their helpers (api, esc, $, $$, icons, toast,
   settingsGroup, pluginGroup, PL). Its routes are /api/plugin/album_judge/<name>. The key is sent once, to be kept
   (encrypted on Windows); the window only ever gets its last 4 characters back. No inline handlers: the
   Content-Security-Policy allows none. */
"use strict";

const AJ = {state: null};
const ajMoney = n => `$${(+n || 0).toFixed(n < 1 ? 3 : 2)}`;

function ajBox(s) {
  const rows = (s.models || []).map(m => `<tr><td>${esc(m.model)}</td><td>${m.albums}</td><td>${m.tokens_in.toLocaleString()}</td><td>${m.tokens_out.toLocaleString()}</td><td>${ajMoney(m.usd)}</td></tr>`).join("");
  return `<h3 class="set-h">Anthropic API key</h3>
    <div class="set-row xp-path"><span>Key<small>Kept only on this PC, in this plugin's own folder: ${esc(s.kept_as)}. It is sent to api.anthropic.com and nowhere else, and never shown here in full.
      ${s.has_key ? `A key ending ${esc(s.key_hint)} is kept.` : "No key is kept yet."}</small>
      <span class="fl-pick"><input type="password" id="aj-key" autocomplete="off" spellcheck="false" placeholder="${s.has_key ? "Paste a new key to replace it" : "sk-ant-..."}">
      <button id="aj-save">Save key</button><button id="aj-test">Test key</button>${s.has_key ? '<button id="aj-forget">Remove key</button>' : ""}</span></span></div>
    <p class="xs-own" id="aj-line"></p>
    <h3 class="set-h">This month (${esc(s.month)})</h3>
    <p class="set-p">${ajMoney(s.spent)} of ${ajMoney(s.limit)} used.${s.stopped ? ` <b>Stopped: ${esc(s.stopped)}.</b>` : ""} ${s.corrections ? `${s.corrections} of your corrections are kept for scoring a better judge later; nothing is sent anywhere.` : ""}</p>
    ${rows ? `<table class="pl-tab"><thead><tr><th>Model</th><th>Albums judged</th><th>Tokens in</th><th>Tokens out</th><th>Cost</th></tr></thead><tbody>${rows}</tbody></table>` : '<p class="dim small">Nothing judged this month.</p>'}`;
}

settingsGroup("album_judge", {
  label: "Album judge", section: "Plugins",
  html: ({plugins}) => {
    const p = (plugins || []).find(x => x.id === "album_judge");
    return `${pluginGroup(p).html()}<div id="aj-box">${AJ.state ? ajBox(AJ.state) : '<span class="spin"></span>'}</div>`;
  },
  async bind(el, cur) {
    const p = (cur.plugins || []).find(x => x.id === "album_judge");
    pluginGroup(p).bind(el);
    const draw = async () => {
      try { AJ.state = await api("plugin/album_judge/state"); } catch (e) { return toast(e.message, "bad"); }
      const box = $("#aj-box", el); if (!box) return;
      box.innerHTML = ajBox(AJ.state);
      const line = $("#aj-line", box), input = $("#aj-key", box);
      const save = async () => {
        if (!input.value.trim()) return false;
        try { AJ.state = await api("plugin/album_judge/key", {key: input.value.trim()}); input.value = ""; return true; }
        catch (e) { line.textContent = e.message; return false; }
      };
      $("#aj-save", box).onclick = async () => { if (await save()) { toast("Key kept."); draw(); } };
      $("#aj-test", box).onclick = async e => {
        const b = e.currentTarget; b.disabled = true; line.textContent = "Trying the key...";
        try {
          if (input.value.trim() && !(await save())) return;
          const r = await api("plugin/album_judge/test", {});
          line.textContent = r.message;
        } catch (err) { line.textContent = err.message; } finally { b.disabled = false; }
        draw();
      };
      const forget = $("#aj-forget", box);
      if (forget) forget.onclick = async () => { await api("plugin/album_judge/key", {key: ""}); toast("Key removed."); draw(); };
    };
    draw();
  },
});
