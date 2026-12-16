"""The download page's video tour: Pomona (tools/site/demo.py) driven chapter by chapter in a full-screen Chrome on a
virtual display, recorded by ffmpeg, with the narration (tools/site/voice.py) laid over it.

    python tools/site/demo.py --theme daylight &                 # prints DATA <folder>
    python tools/site/record.py <DATA folder> <voice dir> site/media

Each chapter of tools/site/tour.json stays on screen at least as long as its narration. The pointer is drawn in the
page (synthetic mouse events don't move a real one), with a ring on each click; a drop is shown as a folder carried
in from the window's edge, then handed to the window as a real drop would be (demo.py's drop.txt). Writes
pomona-tour.mp4, its poster (pomona-tour.jpg), captions (pomona-tour.vtt), chapters (pomona-tour-chapters.vtt) and
the chapter times as JSON (pomona-tour.json, which tools/site/page.py writes into the page). Needs Xvfb, ffmpeg and
Google Chrome."""

from __future__ import annotations

import argparse
import asyncio
import glob
import json
import os
import re
import subprocess
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

from shoot import TIDY, until

HERE = Path(__file__).resolve().parent
CSS_W, CSS_H, SCALE = 1320, 860, 1.5  # Pomona's window, at 1.5x
W, H = int(CSS_W * SCALE), int(CSS_H * SCALE)
DISPLAY = ":99"
OUT_W = 1600  # the published video's width

POINTER = r"""
(() => {
  if (document.getElementById("tour-pointer")) return;
  const p = document.createElement("div");
  p.id = "tour-pointer";
  p.innerHTML = '<svg width="26" height="26" viewBox="0 0 26 26">'
    + '<path d="M3 2 L3 21 L8.2 16.4 L11.6 24 L15 22.5 L11.7 15.2 L18.5 15 Z" fill="#111" stroke="#fff"'
    + ' stroke-width="1.6" stroke-linejoin="round"/></svg>';
  Object.assign(p.style, {position: "fixed", left: "0", top: "0", zIndex: 2147483647, pointerEvents: "none",
    transform: "translate(-40px,-40px)", filter: "drop-shadow(0 2px 3px rgba(0,0,0,.35))"});
  document.documentElement.appendChild(p);
  addEventListener("mousemove", e => {
    p.style.transform = `translate(${e.clientX - 3}px,${e.clientY - 2}px)`;
  }, true);
  addEventListener("mousedown", e => {
    const r = document.createElement("div");
    Object.assign(r.style, {position: "fixed", left: e.clientX - 18 + "px", top: e.clientY - 18 + "px",
      width: "36px", height: "36px", borderRadius: "50%", border: "3px solid rgba(232,163,61,.95)",
      zIndex: 2147483646, pointerEvents: "none"});
    document.documentElement.appendChild(r);
    r.animate([{transform: "scale(.4)", opacity: 1}, {transform: "scale(1.4)", opacity: 0}],
      {duration: 520, easing: "ease-out"}).onfinish = () => r.remove();
  }, true);
})();
"""

# Links' href, kept aside while recording: Chrome shows a link's address in a bubble while the pointer is on it. Every
# link the tour uses is handled by the window's own click handlers, not by its href.
NO_BUBBLE = r"""
(() => {
  const f = () => document.querySelectorAll("a[href^='#']").forEach(a => {
    a.dataset.href = a.getAttribute("href");
    a.removeAttribute("href");
  });
  f();
  new MutationObserver(f).observe(document.body, {childList: true, subtree: true});
})();
"""

CHIP = r"""
(name => {
  const c = document.createElement("div");
  c.id = "tour-chip";
  c.textContent = name;
  Object.assign(c.style, {position: "fixed", left: "0", top: "0", zIndex: 2147483645, pointerEvents: "none",
    padding: "10px 14px 10px 40px", borderRadius: "10px", background: "#fff", color: "#1d1d1f",
    font: "600 13px system-ui, sans-serif", boxShadow: "0 10px 30px rgba(0,0,0,.25)", whiteSpace: "nowrap",
    backgroundImage: "linear-gradient(#f2b64c,#e8a33d)", backgroundSize: "20px 15px", backgroundRepeat: "no-repeat",
    backgroundPosition: "12px 50%", transform: "translate(-400px,-400px)"});
  document.documentElement.appendChild(c);
  addEventListener("mousemove", e => {
    c.style.transform = `translate(${e.clientX + 14}px,${e.clientY + 10}px)`;
  }, true);
})
"""


class Tour:
    """The pointer and the chapters' clock. marks: (chapter id, seconds since the recording started)."""

    def __init__(self, pg, data: Path, t0: float) -> None:
        self.pg, self.data, self.t0 = pg, data, t0
        self.x, self.y = CSS_W / 2, CSS_H / 2
        self.marks: list[tuple[str, float]] = []

    async def move(self, x: float, y: float, ms: int = 650) -> None:
        await self.pg.mouse.move(x, y, steps=max(8, int(ms / 16)))
        self.x, self.y = x, y

    async def to(self, selector: str, ms: int = 650, dx: float = 0, dy: float = 0) -> None:
        box = await self.pg.locator(selector).first.bounding_box()
        if box is None:
            raise LookupError(selector)
        await self.move(box["x"] + box["width"] / 2 + dx, box["y"] + box["height"] / 2 + dy, ms)

    async def click(self, selector: str, ms: int = 650, after: int = 700) -> None:
        await self.to(selector, ms)
        await self.pg.wait_for_timeout(180)
        await self.pg.mouse.down()
        await self.pg.wait_for_timeout(90)
        await self.pg.mouse.up()
        await self.pg.wait_for_timeout(after)

    async def wait(self, ms: int) -> None:
        await self.pg.wait_for_timeout(ms)

    async def chapter(self, cid: str, seconds: float, body: Callable[[], Awaitable[None]]) -> None:
        start = time.time()
        self.marks.append((cid, start - self.t0))
        await body()
        left = seconds + 0.7 - (time.time() - start)
        if left > 0:
            await self.pg.wait_for_timeout(int(left * 1000))


async def open_done_row(t: Tour, row: str) -> None:
    """Activity's Done group opened, then the row (row: its selector) and its changes loaded. A click landing as
    Activity redraws a changed row can be lost, so each is looked at, and clicked again if need be."""
    if not await t.pg.evaluate("!!document.querySelector('details.act-sec.done')?.open"):
        await t.click("details.act-sec.done > summary", 700, 700)
    for _ in range(3):
        if await t.pg.locator(f"{row} .hd").first.get_attribute("aria-expanded") == "true":
            break
        await t.click(f"{row} .hd >> nth=0", 700, 900)
        await t.wait(600)
    await t.pg.wait_for_selector(f"{row} details > summary:text-is('Log')", timeout=15_000)


def chapters(t: Tour, folder: str) -> list[tuple[str, Callable[[], Awaitable[None]]]]:
    """What happens on screen in each chapter of tour.json, in order. folder: the album the drop chapter brings in."""
    pg = t.pg

    async def library() -> None:
        await t.wait(600)
        await t.to(".alb >> nth=3", 900)
        await t.to(".alb >> nth=7", 700)
        await pg.mouse.wheel(0, 380)
        await t.wait(1300)
        await pg.mouse.wheel(0, -380)
        await t.wait(700)
        await t.click('.alb:has-text("Big Buck Bunny")', 900, 1500)
        for n in (2, 4, 6):
            await t.to(f"tr >> nth={n}", 380)
            await t.wait(250)
        await t.click("#back", 800, 600)

    async def new() -> None:  # Activity's Ready to import (New before 1.14)
        await t.click('a[data-view="activity"]', 800, 900)
        await t.to(".act-sec.ready .act-row >> nth=0", 700, dx=-300)
        await t.to(".act-sec.ready .act-b >> nth=0", 900)

    async def drop() -> None:
        await t.click('a[data-view="albums"]', 700, 400)
        await t.move(CSS_W - 30, CSS_H * 0.82, 300)
        await pg.evaluate(CHIP + f"({json.dumps(Path(folder).name)})")
        await t.move(CSS_W - 60, CSS_H * 0.8, 200)
        await t.move(CSS_W * 0.6, 62, 1500)  # over the window's top bar: nothing there to click
        await t.wait(300)
        await pg.evaluate("document.getElementById('tour-chip')?.remove()")
        await asyncio.to_thread((t.data / "drop.txt").write_text, folder, "utf-8")
        await t.wait(1200)
        await t.to("text=/Importing/ >> nth=-1", 900)
        await until(pg, "!document.body.innerText.includes('Importing')", 120)
        await t.wait(500)
        await t.click('a[data-view="recent"]', 700, 1400)
        await t.to(".alb >> nth=0", 700)

    async def checked() -> None:  # the import's row in Activity's Done, opened, and its log's end: the iPod read back
        await t.click('a[data-view="activity"]', 800, 900)
        await until(pg, "!document.querySelector('.act-sec.running')", 60)
        row = '.act-row:has-text("Relaxing Ukulele")'
        await open_done_row(t, row)
        log = f"{row} details > summary:text-is('Log')"
        await pg.locator(log).first.evaluate("s => s.scrollIntoView({block: 'center', behavior: 'smooth'})")
        await t.wait(1000)
        await t.click(log, 600, 500)
        await pg.locator(f"{row} details pre").first.evaluate(
            "p => { p.scrollTop = p.scrollHeight; p.scrollIntoView({block: 'end', behavior: 'smooth'}); }"
        )
        await t.wait(900)
        await t.to(f"{row} details pre", 900, dy=60)
        await t.wait(600)
        await t.move(t.x + 160, t.y + 40, 1200)

    async def history() -> None:  # the same row's songs: what the import changed (History before 1.14)
        await pg.locator('.act-row:has-text("Relaxing Ukulele")').first.evaluate(
            "r => r.scrollIntoView({block: 'start', behavior: 'smooth'})"
        )
        await t.wait(1200)
        await t.to('.act-row:has-text("Relaxing Ukulele") .why >> nth=0', 900)
        for _ in range(3):
            await pg.mouse.wheel(0, 260)
            await t.wait(1400)
        await pg.mouse.wheel(0, -900)

    async def cleanup() -> None:
        await t.click('a[data-view="cleanup"]', 800, 900)
        await t.click('button:has-text("Covers")', 700, 1200)
        await t.to('button:has-text("Find covers")', 800)

    async def settings() -> None:
        await t.click("#btn-settings", 900, 900)
        await t.click('a[data-g]:text-is("Import and filing")', 700, 900)
        await t.to("label.set-row >> nth=0", 700, dx=260)
        await t.to("label.set-row >> nth=3", 900, dx=260)

    async def themes() -> None:
        await t.click('a[data-g]:text-is("Appearance")', 700, 600)
        for key in ("midnight", "aurora", "forest", "graphite", "daylight"):
            await t.click(f'.themes .sw[data-k="{key}"]', 450, 750)

    async def plugins() -> None:
        await t.click('a[data-g]:text-is("Plugins")', 700, 900)
        for n in range(3):
            await t.to(f"label.set-row >> nth={n}", 600, dx=280)
            await t.wait(500)

    async def outro() -> None:
        await t.click('a[data-view="albums"]', 900, 900)
        await t.move(CSS_W * 0.6, CSS_H * 0.42, 1400)

    return [
        ("library", library),
        ("new", new),
        ("drop", drop),
        ("checked", checked),
        ("history", history),
        ("cleanup", cleanup),
        ("settings", settings),
        ("themes", themes),
        ("plugins", plugins),
        ("outro", outro),
    ]


async def open_window(p, url: str, data: Path):
    """Chrome full screen on the virtual display, with Pomona's window page open and ready to record."""
    b = await p.chromium.launch(
        executable_path="/usr/bin/google-chrome",
        headless=False,
        args=[
            "--no-sandbox",
            f"--window-size={CSS_W},{CSS_H}",
            "--window-position=0,0",
            f"--force-device-scale-factor={SCALE}",
            "--hide-scrollbars",
            "--disable-infobars",
            "--noerrdialogs",
            "--disable-features=Translate",
        ],
        env={**os.environ, "DISPLAY": DISPLAY},
    )
    ctx = await b.new_context(no_viewport=True)
    pg = await ctx.new_page()
    cdp = await ctx.new_cdp_session(pg)  # full screen: no tab strip or address bar in the video
    win = await cdp.send("Browser.getWindowForTarget")
    await cdp.send("Browser.setWindowBounds", {"windowId": win["windowId"], "bounds": {"windowState": "fullscreen"}})
    await pg.wait_for_timeout(800)
    await pg.goto(url)
    await pg.wait_for_selector(".alb img", timeout=60_000)
    await pg.evaluate(TIDY.replace("%DATA%", repr(str(data))))
    await pg.evaluate(POINTER)
    await pg.evaluate(NO_BUBBLE)
    await pg.wait_for_timeout(2500)  # covers settle before the first chapter
    return b, pg


async def run_tour(data: Path, url: str, folder: str, lengths: dict[str, float], t0: float) -> list[tuple[str, float]]:
    from playwright.async_api import async_playwright

    async with async_playwright() as p:
        b, pg = await open_window(p, url, data)
        t = Tour(pg, data, t0)
        await t.move(CSS_W * 0.62, CSS_H * 0.45, 10)
        for cid, body in chapters(t, folder):
            await t.chapter(cid, lengths[cid], body)
            print("chapter", cid, round(t.marks[-1][1], 2), flush=True)
        await pg.wait_for_timeout(1200)
        marks = [*t.marks, ("end", time.time() - t0)]
        await b.close()
        return marks


def cues(text: str, start: float, seconds: float, most: int = 84) -> list[tuple[float, float, str]]:
    """The narration of one chapter as captions: a sentence each (a long one split at a colon, else a comma), each
    shown for its share of the clip's length, by its length in characters."""
    parts: list[str] = []
    for whole in re.split(r"(?<=[.!?])\s+", text.strip()):
        rest = whole
        while len(rest) > most:
            cut = rest.rfind(": ", 0, most)
            if cut < 20:
                cut = rest.rfind(", ", 0, most)
            if cut < 20:
                break
            parts.append(rest[: cut + 1])
            rest = rest[cut + 2 :]
        parts.append(rest)
    total = sum(len(x) for x in parts) or 1
    out, t = [], start
    for x in parts:
        d = seconds * len(x) / total
        out.append((t, t + d, x))
        t += d
    return out


def captions(chaps: list[dict], lengths: dict[str, float], say: dict[str, dict]) -> str:
    """WebVTT captions for the tour: chapters as [{"id", "at"}] in the video's time; each clip starts 0.25 s in."""
    lines = ["WEBVTT", ""]
    for c in chaps:
        for s0, s1, text in cues(say[c["id"]]["say"], c["at"] + 0.25, lengths[c["id"]]):
            lines += [f"{vtt_time(s0)} --> {vtt_time(s1)}", text, ""]
    return "\n".join(lines)


def vtt_time(s: float) -> str:
    h, m = int(s // 3600), int(s % 3600 // 60)
    return f"{h:02d}:{m:02d}:{s % 60:06.3f}"


def mix(raw: Path, voice: Path, marks: list[tuple[str, float]], out: Path) -> tuple[float, float]:
    """The published video: the recording from just before the first chapter, at OUT_W wide, with each chapter's
    clip from its chapter's start. Returns (start, end) in the recording's time."""
    start, end = marks[0][1] - 0.4, marks[-1][1]
    total = end - start
    inputs, delays = [], []
    for n, (cid, at) in enumerate(marks[:-1]):
        inputs += ["-i", str(voice / f"{cid}.wav")]
        ms = int(max(0.0, at - start + 0.25) * 1000)
        delays.append(f"[{n + 1}:a]adelay={ms}|{ms}[a{n}]")
    clips = "".join(f"[a{n}]" for n in range(len(marks) - 1))
    graph = (
        ";".join(delays) + f";{clips}amix=inputs={len(marks) - 1}:normalize=0:duration=longest,"
        f"apad=whole_dur={total:.2f},atrim=0:{total:.2f},loudnorm=I=-16:TP=-1.5,aresample=48000[aout]"
        f";[0:v]scale={OUT_W}:-2:flags=lanczos[v]"
    )
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-y",
            "-ss",
            f"{start:.2f}",
            "-to",
            f"{end:.2f}",
            "-i",
            str(raw),
            *inputs,
            "-filter_complex",
            graph,
            "-map",
            "[v]",
            "-map",
            "[aout]",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "26",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-ac",
            "1",
            "-t",
            f"{total:.2f}",
            str(out),
        ],
        check=True,
    )
    return start, end


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("data", type=Path)
    ap.add_argument("voice", type=Path, help="tools/site/voice.py's output folder")
    ap.add_argument("out", type=Path)
    a = ap.parse_args()
    tour = json.loads((HERE / "tour.json").read_text(encoding="utf-8"))
    say = {c["id"]: c for c in tour["chapters"]}
    lengths = json.loads((a.voice / "lengths.json").read_text(encoding="utf-8"))
    url = (a.data / "url.txt").read_text(encoding="utf-8").strip()
    folder = glob.glob(str(a.data / "Music" / "New" / "*Ukulele*"))[0]
    work = a.out / ".work"
    work.mkdir(parents=True, exist_ok=True)
    xvfb = subprocess.Popen(["Xvfb", DISPLAY, "-screen", "0", f"{W}x{H}x24", "-nolisten", "tcp"])
    time.sleep(1.5)
    raw = work / "raw.mp4"
    grab = subprocess.Popen(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "x11grab",
            "-framerate",
            "30",
            "-video_size",
            f"{W}x{H}",
            "-draw_mouse",
            "0",
            "-i",
            DISPLAY,
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "16",
            "-pix_fmt",
            "yuv420p",
            str(raw),
        ],
        stdin=subprocess.PIPE,
    )
    t0 = time.time()
    try:
        marks = asyncio.run(run_tour(a.data, url, folder, lengths, t0))
    finally:
        grab.communicate(b"q", timeout=60)
        xvfb.terminate()
    mp4 = a.out / "pomona-tour.mp4"
    start, end = mix(raw, a.voice, marks, mp4)
    # the poster: the new album first in Recently Added, just before Activity's chapter starts
    poster = next((at for cid, at in marks if cid == "checked"), start + 1.0) - start - 0.8
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-y",
            "-ss",
            f"{poster:.2f}",
            "-i",
            str(mp4),
            "-frames:v",
            "1",
            "-q:v",
            "3",
            str(a.out / "pomona-tour.jpg"),
        ],
        check=True,
    )
    rel = [{"id": cid, "at": round(max(0.0, at - start), 2)} for cid, at in marks[:-1]]
    chap_lines = ["WEBVTT", ""]
    for n, c in enumerate(rel):
        e = rel[n + 1]["at"] if n + 1 < len(rel) else end - start
        chap_lines += [f"{vtt_time(c['at'])} --> {vtt_time(e)}", say[c["id"]]["title"], ""]
    (a.out / "pomona-tour.vtt").write_text(captions(rel, lengths, say), encoding="utf-8")
    (a.out / "pomona-tour-chapters.vtt").write_text("\n".join(chap_lines), encoding="utf-8")
    (a.out / "pomona-tour.json").write_text(
        json.dumps([{**c, "title": say[c["id"]]["title"]} for c in rel], indent=1), encoding="utf-8"
    )
    print("wrote", mp4, round(mp4.stat().st_size / 1e6, 1), "MB,", round(end - start, 1), "s")


if __name__ == "__main__":
    main()
