// The tour's track list: each track (and each "Play this part") plays the video from that chapter, and the track
// playing now is marked. Chapter times are written into the page by tools/site/page.py. No cookies, no tracking.
(function () {
  var video = document.getElementById("tour-video");
  if (!video) return;
  var tracks = Array.prototype.slice.call(document.querySelectorAll(".tracks button[data-ch]"));
  var at = {};
  tracks.forEach(function (b) { at[b.dataset.ch] = parseFloat(b.dataset.t) || 0; });
  function play(id) {
    if (!(id in at)) return;
    var go = function () {
      try { video.currentTime = at[id]; } catch (e) { /* the video can't seek: it plays from where it is */ }
      var p = video.play();
      if (p && p.catch) p.catch(function () {});
    };
    if (video.readyState >= 1) go();
    else { video.addEventListener("loadedmetadata", go, { once: true }); video.load(); }
  }
  tracks.forEach(function (b) { b.addEventListener("click", function () { play(b.dataset.ch); }); });
  document.querySelectorAll("[data-play]").forEach(function (el) {
    el.addEventListener("click", function (e) {
      e.preventDefault();
      var reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      if (!el.closest(".player")) document.getElementById("tour").scrollIntoView({ behavior: reduce ? "auto" : "smooth", block: "start" });
      play(el.dataset.play);
    });
  });
  var player = video.parentNode;
  video.addEventListener("play", function () { player.classList.add("playing"); });
  video.addEventListener("timeupdate", function () {
    var now = null;
    tracks.forEach(function (b) { if (video.currentTime + 0.05 >= at[b.dataset.ch]) now = b; });
    tracks.forEach(function (b) { b.setAttribute("aria-current", b === now ? "true" : "false"); });
  });
})();
