/* AI album matching plugin, window script: its Settings group, the declared settings (on/off is the plugin's own switch in
   Settings, Plugins) with what is sent and the owner's agreement to it, the API key, Test key and what this month has
   used. Loaded from /static/plugins/ai_matching/ while the plugin is on, after Pomona's own scripts, and built on their helpers (api, esc, $, $$, icons, toast,
   settingsGroup, pluginGroup, PL). Its routes are /api/plugin/ai_matching/<name>. The key is sent once, to be kept
   (encrypted on Windows); the window only ever gets its last 4 characters back. No inline handlers: the
   Content-Security-Policy allows none. */
"use strict";

const AJ = {state: null};   // AJ: the plugin's state, as its route gives it
const ajMoney = n => `$${(+n || 0).toFixed(n < 1 ? 3 : 2)}`;

/* What is sent, and the owner's agreement to it: asked once; without it nothing is sent (plugins/ai_matching/consent.py) */
function ajConsent(s) {
  const when = s.agreed_at ? new Date(s.agreed_at * 1000).toLocaleString() : "";
  return `<h3 class="set-h">What is sent</h3>
    <p class="set-p">${esc(s.statement)}</p>
    <p class="set-p">${s.agreed ? `You agreed on ${esc(when)}.` : "<b>You haven't agreed yet, so nothing is sent.</b>"}
      <span class="fl-pick">${s.agreed ? '<button id="aj-stop">Stop sending</button>' : '<button class="primary" id="aj-agree">I agree to this</button>'}</span></p>`;
}
function ajBox(s) {
  const rows = (s.models || []).map(m => `<tr><td>${esc(m.model)}</td><td>${m.albums}</td><td>${m.tokens_in.toLocaleString()}</td><td>${m.tokens_out.toLocaleString()}</td><td>${ajMoney(m.usd)}</td></tr>`).join("");
  return `${ajConsent(s)}<h3 class="set-h">Anthropic API key</h3>
    <div class="set-row xp-path"><span>Key<small>Kept only on this PC, in this plugin's own folder: ${esc(s.kept_as)}. It is sent to api.anthropic.com and nowhere else, and never shown here in full.
      ${s.has_key ? `A key ending ${esc(s.key_hint)} is kept.` : "No key is kept yet."}</small>
      <span class="fl-pick"><input type="password" id="aj-key" autocomplete="off" spellcheck="false" placeholder="${s.has_key ? "Paste a new key to replace it" : "sk-ant-..."}">
      <button id="aj-save">Save key</button><button id="aj-test">Test key</button>${s.has_key ? '<button id="aj-forget">Remove key</button>' : ""}</span></span></div>
    <p class="xs-own" id="aj-line"></p>
    <h3 class="set-h">This month (${esc(s.month)})</h3>
    <p class="set-p">${ajMoney(s.spent)} of ${ajMoney(s.limit)} used.${s.stopped ? ` <b>Stopped: ${esc(s.stopped)}.</b>` : ""} ${s.corrections ? `${s.corrections} of your corrections are kept for scoring a better matcher later; nothing is sent anywhere.` : ""}</p>
    ${rows ? `<table class="pl-tab"><thead><tr><th>Model</th><th>Albums matched</th><th>Tokens in</th><th>Tokens out</th><th>Cost</th></tr></thead><tbody>${rows}</tbody></table>` : '<p class="dim small">Nothing matched this month.</p>'}`;
}

settingsGroup("ai_matching", {
  label: "AI album matching", section: "Plugins",
  html: ({plugins}) => {
    const p = (plugins || []).find(x => x.id === "ai_matching");
    return `${pluginGroup(p).html()}<div id="aj-box">${AJ.state ? ajBox(AJ.state) : '<span class="spin"></span>'}</div>`;
  },
  async bind(el, cur) {
    const p = (cur.plugins || []).find(x => x.id === "ai_matching");
    pluginGroup(p).bind(el);
    const draw = async () => {
      try { AJ.state = await api("plugin/ai_matching/state"); } catch (e) { return toast(e.message, "bad"); }
      const box = $("#aj-box", el); if (!box) return;
      box.innerHTML = ajBox(AJ.state);
      const line = $("#aj-line", box), input = $("#aj-key", box);
      const save = async () => {
        if (!input.value.trim()) return false;
        try { AJ.state = await api("plugin/ai_matching/key", {key: input.value.trim()}); input.value = ""; return true; }
        catch (e) { line.textContent = e.message; return false; }
      };
      $("#aj-save", box).onclick = async () => { if (await save()) { toast("Key kept."); draw(); } };
      $("#aj-test", box).onclick = async e => {
        const b = e.currentTarget; b.disabled = true; line.textContent = "Trying the key...";
        try {
          if (input.value.trim() && !(await save())) return;
          const r = await api("plugin/ai_matching/test", {});
          line.textContent = r.message;
        } catch (err) { line.textContent = err.message; } finally { b.disabled = false; }
        draw();
      };
      const agree = $("#aj-agree", box), stop = $("#aj-stop", box);
      if (agree) agree.onclick = async () => {
        try { await api("plugin/ai_matching/consent", {agree: true, version: AJ.state.version}); toast("Agreed: Pomona may send what is listed above."); draw(); }
        catch (e) { toast(e.message, "bad"); }
      };
      if (stop) stop.onclick = async () => { await api("plugin/ai_matching/consent", {agree: false}); toast("Stopped: nothing is sent now."); draw(); };
      const forget = $("#aj-forget", box);
      if (forget) forget.onclick = async () => { await api("plugin/ai_matching/key", {key: ""}); toast("Key removed."); draw(); };
    };
    draw();
  },
});
