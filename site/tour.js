// The tour's track list: each track (and each "Play this part") plays the video from that chapter, and the track
// playing now is marked. Chapter times are written into the page by tools/site/page.py. No cookies, no tracking.
// Captions start off; the button under the player shows or hides them (the player's own menu does too).
//
// The host (Cloudflare Pages) doesn't answer range requests, and without them a browser can't jump into a video it
// hasn't fully read. So the video (under 4 MB) is read whole once the tour comes into view, or on the first play,
// and played from memory, where every jump works, the player's own scrubber included.
(function () {
  var video = document.getElementById("tour-video");
  if (!video) return;
  var tracks = Array.prototype.slice.call(document.querySelectorAll(".tracks button[data-ch]"));
  var at = {};
  tracks.forEach(function (b) { at[b.dataset.ch] = parseFloat(b.dataset.t) || 0; });

  var cc = document.getElementById("tour-cc"), captionsOn = false;
  function captions(on) {
    captionsOn = on;
    Array.prototype.forEach.call(video.textTracks || [], function (t) {
      if (t.kind === "captions" || t.kind === "subtitles") t.mode = on ? "showing" : "hidden";
    });
    if (cc) {
      cc.setAttribute("aria-pressed", on ? "true" : "false");
      cc.querySelector("span").textContent = on ? "Hide captions" : "Show captions";
    }
  }
  if (cc) cc.addEventListener("click", function () { captions(!captionsOn); });
  if (video.textTracks && video.textTracks.addEventListener) {
    video.textTracks.addEventListener("change", function () {  // turned on or off in the player's own menu
      var on = Array.prototype.some.call(video.textTracks, function (t) { return t.kind === "captions" && t.mode === "showing"; });
      if (on !== captionsOn) captions(on);
    });
  }
  captions(false);

  var whole = null;  // a promise: the video read whole and playing from memory (or the attempt given up)
  function loadWhole() {
    if (whole) return whole;
    var src = video.currentSrc || (video.querySelector("source") || {}).src;
    whole = fetch(src)
      .then(function (r) { if (!r.ok) throw new Error(r.status); return r.blob(); })
      .then(function (blob) {
        return new Promise(function (done) {
          var t = video.currentTime, playing = !video.paused;
          video.addEventListener("loadedmetadata", function () {
            captions(captionsOn);  // a new source can reset the track
            try { video.currentTime = t; } catch (e) { /* stays at the start */ }
            if (playing) { var p = video.play(); if (p && p.catch) p.catch(function () {}); }
            done();
          }, { once: true });
          video.src = URL.createObjectURL(blob);
        });
      })
      .catch(function () { /* plays from the network as before: jumps may start from the top */ });
    return whole;
  }

  function play(id) {
    if (!(id in at)) return;
    loadWhole().then(function () {
      try { video.currentTime = at[id]; } catch (e) { /* plays from where it is */ }
      var p = video.play();
      if (p && p.catch) p.catch(function () {});
    });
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
  video.addEventListener("play", function () { player.classList.add("playing"); loadWhole(); });
  video.addEventListener("timeupdate", function () {
    var now = null;
    tracks.forEach(function (b) { if (video.currentTime + 0.05 >= at[b.dataset.ch]) now = b; });
    tracks.forEach(function (b) { b.setAttribute("aria-current", b === now ? "true" : "false"); });
  });
  if ("IntersectionObserver" in window) {
    var seen = new IntersectionObserver(function (es) {
      if (es.some(function (e) { return e.isIntersecting; })) { seen.disconnect(); loadWhole(); }
    }, { rootMargin: "300px" });
    seen.observe(document.getElementById("tour"));
  }
})();
