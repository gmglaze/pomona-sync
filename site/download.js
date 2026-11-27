// Point the download button at the newest installer. Production offers the latest release; the staging site
// (any host starting with "stage.") offers the newest pre-release. With no release yet, the button opens the
// Releases page and the note says so. No cookies, no tracking.
(function () {
  var REPO = "gmglaze/pomona-sync", ASSET = /^Pomona-Setup.*\.exe$/i;
  var staging = /^stage\./i.test(location.hostname) || /[?&]channel=stage\b/.test(location.search);
  var btn = document.getElementById("download"), note = document.getElementById("dl-note"), chan = document.getElementById("channel");
  if (staging && chan) chan.textContent = "Staging site: pre-release builds for testing";
  fetch("https://api.github.com/repos/" + REPO + "/releases?per_page=20", { headers: { Accept: "application/vnd.github+json" } })
    .then(function (r) { return r.ok ? r.json() : []; })
    .then(function (rels) {
      var pick = null;
      for (var i = 0; i < rels.length && !pick; i++) {
        var r = rels[i];
        if (r.draft || (r.prerelease && !staging)) continue;
        for (var j = 0; j < (r.assets || []).length; j++) if (ASSET.test(r.assets[j].name)) { pick = { rel: r, asset: r.assets[j] }; break; }
      }
      if (!pick) { note.textContent = "The first installer is on its way. Until then you can run Pomona from source."; return; }
      btn.href = pick.asset.browser_download_url;
      btn.textContent = "Download " + pick.rel.tag_name + " for Windows";
      var mb = (pick.asset.size / 1048576).toFixed(0);
      note.textContent = (pick.rel.prerelease ? "Pre-release. " : "") + "Pomona-Setup.exe, " + mb + " MB. Windows 10 or 11. Needs Apple's device driver, which comes with iTunes or the Apple Devices app.";
    })
    .catch(function () {});
})();
