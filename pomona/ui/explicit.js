/* Pomona UI: the Explicit content tool of the Cleanup view (the explicit-content pipeline's listening queue, and the
   iPod's explicit flags) and its Settings section. Loaded after app.js and cleanup.js and built on their helpers (api, esc, $, $$, icons, toast,
   modal, pick, setView, S, T; cleanupUI, cleanupBody, cleanupRefresh). Words are shown only masked ("f***"); the
   lyrics and the transcript are never in anything the API sends. No inline handlers: the Content-Security-Policy
   allows none. */
"use strict";

ICONS.ear = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M6.5 9a5.5 5.5 0 1 1 11 0c0 2.6-1.6 3.8-2.7 5.1-.9 1-1.2 2.1-1.6 3.4-.5 1.6-1.8 2.5-3.3 2.5a3 3 0 0 1-2.6-1.5"/><path d="M9.5 9a2.5 2.5 0 0 1 5 0c0 1.4-1.3 2-1.3 3.2"/></svg>';
ICONS.play = '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M8 5.5v13l10.5-6.5z"/></svg>';
ICONS.stop = '<svg viewBox="0 0 24 24" fill="currentColor"><rect x="7" y="7" width="10" height="10" rx="1.5"/></svg>';

const XP = {data: null, sig: "", audio: new Audio(), playing: null, busy: false};
const XP_STATE = {review: ["Listen", "amber"], approved: ["Approved", "green"], failed: ["Stopped", "red"],
  needs_worker: ["Apple and lyrics only", ""], referenced: ["Scanning", "teal"], clean: ["Nothing to clean", ""], installed: ["Clean copy made", "green"]};
const XP_STATUS = {confirmed: ["confirmed", "red"], suspect: ["suspect", "amber"], "expected-unlocated": ["expected", "amber"], dropped: ["dropped", ""]};
const XP_TECH = {mute: "Mute", repeat_prev: "Repeat previous", repeat_next: "Repeat next"};
const xpTime = t => { t = +t || 0; const m = Math.floor(t / 60); return `${m}:${(t - 60 * m).toFixed(2).padStart(5, "0")}`; };
const xpSentence = s => { s = String(s || "").trim(); return s ? s.charAt(0).toUpperCase() + s.slice(1) + (/[.!?]$/.test(s) ? "" : ".") : ""; };
const xpOffset = ms => ms ? `${ms > 0 ? "+" : ""}${ms} ms` : "as found";
const xpProbeUrl = (sha, file) => `/api/explicit/probe/${encodeURIComponent(sha)}/${encodeURIComponent(file)}?t=${encodeURIComponent(T)}`;

async function xpLoad() {
  const d = await api("explicit");
  const sig = JSON.stringify(d);
  const changed = sig !== XP.sig;
  XP.data = d; XP.sig = sig;
  return changed;
}

/* ---------- the tool's screen, under the Cleanup view's tabs (cleanup.js mounts it) ---------- */
function renderExplicit(el) {
  if (!XP.data) {
    el.innerHTML = `<div class="empty"><span class="spin"></span></div>`;
    xpLoad().then(() => { const at = cleanupBody("explicit"); if (at) renderExplicit(at); }).catch(e => toast(e.message, "bad"));
    return;
  }
  const d = XP.data, setup = d.setup || {};
  const groups = [["To listen to", t => t.state === "review"], ["Approved, ready for clean copies", t => t.state === "approved"],
    ["Stopped or waiting for the audio scan", t => ["failed", "needs_worker", "referenced"].includes(t.state)],
    ["Done", t => ["clean", "installed"].includes(t.state)]];
  const approved = d.tracks.filter(t => t.state === "approved").length;
  el.innerHTML = `
    <div class="xp-top">
      <div class="xp-intro"><b>Explicit words</b><span class="muted">Scan a folder; listen to each word the scan found; approve an edit or say it isn't explicit. Clean copies go beside the originals, which move to _to_delete.</span></div>
      <button id="xp-scan"><i data-i="folder"></i>Scan a folder...</button>
      <button class="primary" id="xp-clean" ${approved && setup.ready ? "" : "disabled"}><i data-i="check"></i>Make clean versions${approved ? ` (${approved})` : ""}</button>
    </div>
    ${setup.ready ? "" : `<div class="note amber xp-setup">${esc(xpSentence(setup.note || "the audio scan isn't set up"))} Without it a scan checks Apple's flag and the lyrics only. <a href="#" id="xp-setup">Open Settings</a></div>`}
    ${xpFlags()}
    ${d.tracks.length ? groups.map(([title, f]) => { const ts = d.tracks.filter(f); return ts.length ? `<h3 class="xp-group">${esc(title)} <span class="dim small">${ts.length}</span></h3>${ts.map(xpTrack).join("")}` : ""; }).join("")
      : `<div class="empty"><i data-i="ear" style="width:44px;height:44px"></i><b>Nothing scanned yet</b><span>Scan an album folder to check its songs for explicit words.</span></div>`}`;
  icons(el);
  xpMarkPlaying(el);
}
/* The iPod's side, from the library the window has: songs whose title says EXPLICIT or CLEAN while the iPod's own
   flag doesn't, and the flag_explicit job that sets it */
function xpFlags() {
  if (!S.lib.albums.length) return "";
  const n = S.lib.songs.filter(s => s.flag).length;
  return `<div class="xp-flags${n ? "" : " quiet"}"><div class="xp-intro"><b>Explicit flags on the iPod</b><span class="muted">${n ? `${n} song${n > 1 ? "s say" : " says"} EXPLICIT or CLEAN in the title but the iPod's own flag isn't set, so the Music app shows no E.` : "Every EXPLICIT / CLEAN song is flagged on the iPod."}</span></div>
    ${n ? `<button class="primary" id="xp-flag" ${canSend() ? "" : "disabled"}>Flag them on the iPod</button>` : ""}</div>`;
}
function xpTrack(t) {
  const [st, col] = XP_STATE[t.state] || [t.state, ""];
  const s = t.song || {}, l = t.lyrics || {};
  const live = t.candidates.filter(c => c.action === "clean" && (c.status !== "dropped" || c.decision));
  const quiet = t.candidates.filter(c => !live.includes(c));
  const facts = [s.artist, s.version, s.apple ? `Apple: ${s.apple}` : (s.apple_note ? "no Apple match" : ""),
    l.found ? `lyrics: ${l.totals.strong} strong, ${l.totals.mild_clean} to clean, ${l.totals.mild_keep} kept` : (l.note || "")].filter(Boolean);
  return `<div class="xp-track" data-sha="${esc(t.sha)}">
    <div class="xp-hd"><b title="${esc(t.file)}">${esc(t.name)}</b><span class="chip ${col}">${esc(st)}</span>${t.pending ? `<span class="chip amber">${t.pending} to listen to</span>` : ""}</div>
    <div class="dim small">${facts.map(esc).join(" · ")}</div>
    ${t.note ? `<div class="note ${t.state === "failed" ? "red" : ""}">${esc(xpSentence(t.note))}</div>` : ""}
    ${(l.unplaced || []).length ? `<div class="note amber">The lyrics have ${l.unplaced.map(u => `${esc(u.masked)} (stanza ${u.stanza})`).join(", ")} that the scan couldn't place in time.</div>` : ""}
    ${t.output ? `<div class="note">Clean copy: ${esc(t.output.file)}<br>Original moved to: ${esc(t.output.moved_to)}</div>` : ""}
    ${live.length ? `<div class="xp-words">${live.map(c => xpWord(t, c)).join("")}</div>` : ""}
    ${quiet.length ? `<details><summary>${quiet.length} more the rules dropped or your policy keeps</summary><div class="xp-words">${quiet.map(c => xpWord(t, c, true)).join("")}</div></details>` : ""}
  </div>`;
}
function xpWord(t, c, quiet) {
  const [st, col] = XP_STATUS[c.status] || [c.status, ""];
  const d = c.decision, done = t.state === "installed";
  const offsets = [...new Set([0, ...c.probes.filter(p => p.tech === "mute").map(p => p.offset_ms)])].sort((a, b) => b - a);
  const tech = (d && d.technique) || c.technique || "mute";
  const ev = [c.status === "expected-unlocated" ? "not heard" : `${c.reads} reads`, c.p_max !== null && c.p_max !== undefined ? `p ${c.p_max}` : "",
    c.lyric === "no lyrics" ? "no lyrics" : `lyrics: ${c.lyric}`, c.vocal_share !== null && c.vocal_share !== undefined ? `vocals ${Math.round(c.vocal_share * 100)}%` : "",
    c.onset_shift_ms ? `start ${c.onset_shift_ms} ms` : ""].filter(Boolean).join(" · ");
  const probes = c.probes.map(p => `<button class="xp-play" data-act="play" data-file="${esc(p.file)}" title="${esc(xpProbeTitle(p))}"><i data-i="play"></i>${esc(xpProbeLabel(p))}${p.over ? ' <span class="chip red">loud</span>' : ""}</button>`).join("");
  const pick = c.action === "clean" && !done && c.techniques.length ? `
      <select data-pick="tech" title="Technique">${c.techniques.map(x => `<option value="${esc(x)}" ${x === tech ? "selected" : ""}>${esc(XP_TECH[x] || x)}</option>`).join("")}</select>
      <select data-pick="offset" title="Start">${offsets.map(o => `<option value="${o}" ${d && d.offset_ms === o ? "selected" : ""}>${esc(xpOffset(o))}</option>`).join("")}</select>
      <button data-act="approve" ${d && d.action === "approve" ? "class=on" : ""}>Approve</button>` : "";
  const decision = d ? `<span class="chip ${d.action === "approve" ? "green" : ""}">${d.action === "approve" ? `${d.by === "auto" ? "auto-approved" : "approved"}: ${esc(XP_TECH[d.technique] || d.technique)}, ${esc(xpOffset(d.offset_ms))}${d.spot_check ? ", spot-check" : ""}` : "not explicit"}</span>` : "";
  return `<div class="xp-word${quiet ? " quiet" : ""}" data-id="${esc(c.id)}">
    <div class="xp-w"><b>${esc(c.masked)}</b><span class="xp-t">${esc(xpTime(c.start))}</span><span class="chip ${col}">${esc(st)}</span>${c.action === "keep" ? '<span class="chip">kept by your policy</span>' : ""}${c.auto && c.auto.eligible && !d ? '<span class="chip teal" title="Meets the auto-approve bar">mute looks safe</span>' : ""}${decision}</div>
    <div class="dim small">${esc(c.reason)}${ev ? " · " + esc(ev) : ""}</div>
    ${probes ? `<div class="xp-probes">${probes}</div>` : ""}
    ${done ? "" : `<div class="xp-acts">${pick}${c.action === "clean" || d ? `<button data-act="not_explicit" ${d && d.action === "not_explicit" ? "class=on" : ""}>Not explicit</button>` : ""}${d ? '<button class="ghost" data-act="undo">Undo</button>' : ""}</div>`}
  </div>`;
}
function xpProbeLabel(p) {
  if (p.tech === "original") return "Original";
  const name = {winchk: "Window", mute: "Mute", repeat_prev: "Repeat previous", repeat_next: "Repeat next"}[p.tech] || p.tech;
  return p.offset_ms ? `${name} ${p.offset_ms > 0 ? "+" : ""}${p.offset_ms}` : name;
}
function xpProbeTitle(p) {
  return {original: "The excerpt as it is", winchk: "The whole mix silenced over the edit window: where the edit starts and ends",
    mute: "The vocal muted over the window", repeat_prev: "The vocal replaced by the one just before it",
    repeat_next: "The vocal replaced by the one just after it"}[p.tech] || "";
}
function xpMarkPlaying(root) {
  $$(".xp-play", root).forEach(b => { const on = XP.playing && b.dataset.file === XP.playing.file && b.closest(".xp-track").dataset.sha === XP.playing.sha;
    b.classList.toggle("on", !!on); const i = $("i", b); if (i) { i.dataset.i = on ? "stop" : "play"; i.innerHTML = ""; } });
  icons(root);
}
XP.audio.addEventListener("ended", () => { XP.playing = null; xpMarkPlaying($("#view")); });
XP.audio.addEventListener("error", () => { if (XP.playing) toast("That excerpt can't be played.", "bad"); XP.playing = null; xpMarkPlaying($("#view")); });

async function xpDecide(sha, id, action, row) {
  const body = {sha, id, action};
  if (action === "approve") {
    body.technique = $('[data-pick="tech"]', row).value;
    body.offset_ms = +$('[data-pick="offset"]', row).value;
  }
  try {
    const view = await api("explicit_decide", body);
    const i = XP.data.tracks.findIndex(t => t.sha === sha);
    if (i >= 0) XP.data.tracks[i] = view;
    const at = cleanupBody("explicit"); if (at) renderExplicit(at);
    cleanupRefresh();
  } catch (e) { toast(e.message, "bad"); }
}
document.addEventListener("click", async e => {
  const root = cleanupBody("explicit"); if (!root) return;
  const b = e.target.closest("button, #xp-setup"); if (!b || !root.contains(b)) return;
  if (b.id === "xp-setup") { e.preventDefault(); return openSettings(); }
  if (b.id === "xp-scan") {
    const folder = await pick("folder"); if (!folder) return;
    try { const j = await api("explicit_scan", {folder}); S.watching.add(j.id); toast(`${j.title}…`); poll(); } catch (err) { toast(err.message, "bad"); }
    return;
  }
  if (b.id === "xp-clean") return xpConfirmClean();
  if (b.id === "xp-flag") {
    try { const j = await api("flag_explicit", {}); S.watching.add(j.id); toast(j.title + "…"); poll(); } catch (err) { toast(err.message, "bad"); }
    return;
  }
  const row = b.closest(".xp-word"), track = b.closest(".xp-track"); if (!row || !track) return;
  const sha = track.dataset.sha, id = row.dataset.id;
  if (b.dataset.act === "play") {
    const file = b.dataset.file;
    if (XP.playing && XP.playing.sha === sha && XP.playing.file === file) { XP.audio.pause(); XP.playing = null; }
    else { XP.audio.src = xpProbeUrl(sha, file); XP.playing = {sha, file}; XP.audio.play().catch(() => {}); }
    return xpMarkPlaying(root);
  }
  if (["approve", "not_explicit", "undo"].includes(b.dataset.act)) xpDecide(sha, id, b.dataset.act, row);
});
function xpConfirmClean() {
  const n = XP.data.tracks.filter(t => t.state === "approved").length;
  modal(`<h3>Make ${n} clean version${n > 1 ? "s" : ""}?</h3>
    <p>Each approved song gets a clean copy beside it, named and titled CLEAN (ITUNESADVISORY 2), with only the approved words changed. The original moves to a _to_delete folder; nothing is deleted, and its tags are kept so it can be put back.</p>
    <div class="btns"><button id="mc">Cancel</button><button class="primary" id="mo">Make clean versions</button></div>`, m => {
    $("#mc", m).onclick = closeModal;
    $("#mo", m).onclick = async () => { closeModal();
      try { const j = await api("explicit_clean", {}); S.watching.add(j.id); toast(`${j.title}…`); setView("activity"); poll(); } catch (e) { toast(e.message, "bad"); } };
  });
}
/* While the tool is open it follows the scan: re-drawn only when something changed and nothing is being picked.
   Elsewhere its data is kept fresh while an explicit job runs (cleanup.js keeps the sidebar's count). */
setInterval(async () => {
  const open = !!cleanupBody("explicit");
  const running = ((S.status || {}).active || []).some(j => String(j.kind).startsWith("explicit_"));
  if (XP.busy || !T || !(open || running)) return;
  XP.busy = true;
  try {
    const changed = await xpLoad(), at = cleanupBody("explicit");
    if (at && changed && !(document.activeElement && document.activeElement.tagName === "SELECT")) renderExplicit(at);
  } catch (e) { console.warn(e); } finally { XP.busy = false; }
}, 4000);
if (T) xpLoad().catch(() => {});
cleanupUI("explicit", {icon: "ear", render: renderExplicit});

/* ---------- Settings: the Explicit-content scan section ---------- */
const explicitSettings = {
  html(st) {
    const path = (id, label, help, value, ph) => `<div class="set-row xp-path"><span>${label}<small>${help}</small><input type="text" id="${id}" value="${esc(value || "")}" placeholder="${esc(ph)}" spellcheck="false"></span></div>`;
    return `<details class="xp-set" ${st.explicit_scan ? "open" : ""}><summary>Explicit-content scan<small>${st.explicit_scan ? "on" : "off"}</small></summary>
      <label class="set-row"><span>Scan the audio for explicit words<small>Off by default. Needs the audio worker: a Python of its own with faster-whisper and Demucs (tools/explicit_worker.py says how to install it). Without it a scan checks Apple's flag and the lyrics only.</small></span><input type="checkbox" id="xp-on" ${st.explicit_scan ? "checked" : ""}></label>
      ${path("xp-py", "Worker's Python", "The python.exe of the worker's own install.", st.explicit_python, "C:\\PomonaWorker\\Scripts\\python.exe")}
      ${path("xp-script", "Worker script", "explicit_worker.py, wherever you keep it.", st.explicit_worker, "C:\\PomonaWorker\\explicit_worker.py")}
      ${path("xp-models", "Model folder", "Holds faster-whisper-base, faster-whisper-small and demucs.", st.explicit_models, "C:\\PomonaWorker\\models")}
      ${path("xp-ffmpeg", "ffmpeg folder", "Holds ffmpeg.exe and ffprobe.exe. Leave it empty to use the ffmpeg on PATH.", st.explicit_ffmpeg, "C:\\ffmpeg\\bin")}
      <div class="set-row"><span>Test the worker<small id="xp-test-line">Runs it once and lists what it found.</small></span><button id="xp-test">Test worker</button></div></details>`;
  },
  bind(m) {
    const save = async changes => { try { await api("settings", {settings: changes}); XP.data = null; } catch (e) { toast(e.message, "bad"); } };
    $("#xp-on", m).onchange = e => save({explicit_scan: e.target.checked});
    [["xp-py", "explicit_python"], ["xp-script", "explicit_worker"], ["xp-models", "explicit_models"], ["xp-ffmpeg", "explicit_ffmpeg"]].forEach(([id, key]) => {
      $(`#${id}`, m).onchange = e => save({[key]: e.target.value.trim()});
    });
    $("#xp-test", m).onclick = async () => {
      const line = $("#xp-test-line", m), b = $("#xp-test", m);
      line.textContent = "Starting the worker…"; b.disabled = true;
      try {
        const r = await api("explicit_ping", {});
        if (!r.ok) line.textContent = r.error;
        else {
          const pk = Object.entries(r.packages || {}).map(([k, v]) => `${k} ${v || "missing"}`).join(", ");
          line.textContent = `${r.ready ? "Ready" : "Not ready"}: Python ${r.python}; ${pk}${r.missing.length ? `. Missing: ${r.missing.join(", ")}` : ""}.`;
        }
      } catch (e) { line.textContent = e.message; } finally { b.disabled = false; }
    };
  },
};
