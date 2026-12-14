"""The download page's screenshots, taken from Pomona itself: tools/site/demo.py runs it against a pretend iPod with
the demo library, and this drives its window in Chrome (Playwright) as a person would, saving each view.

    python tools/site/demo.py --theme daylight &      # prints DATA <folder>
    python tools/site/shoot.py <that DATA folder> site/img/shots [--theme daylight]

Shots are taken at twice the window's size (crisp on high-density screens) and saved as PNG; the page uses WebP
copies made from them (tools/site/webp.py). Test mode shows a few things a real install never does: they are tidied
on screen only (TIDY), so each shot reads as Pomona does on a PC with an iPod plugged in."""

from __future__ import annotations

import argparse
import asyncio
import glob
from pathlib import Path

WINDOW = {"width": 1320, "height": 860}  # Pomona's own window size (app.py)
SCALE = 2

# Test mode's own words, and the demo's temp folders, as a real install on Windows shows them. Run in the page after
# every change, so they hold through redraws.
TIDY = r"""
(() => {
  const data = %DATA%;
  const home = ["C:", "Users", "Alex"].join("\\");  // a made-up user, as a real install shows its folders
  const rules = [
    [/ · test mode/g, ""],
    [/\(test iPod\) simulated iPod with \d+ songs; changes apply, nothing leaves this computer/g,
     "iPod Alex's iPod: anchor 1400 / iTunes copy 1400"],
    [new RegExp(data.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "/Music/([^\\s·]*)", "g"),
     (m, rest) => home + "\\Music\\" + rest.replace(/\//g, "\\")],
    [new RegExp(data.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "/?([^\\s·]*)", "g"),
     (m, rest) => home + "\\AppData\\Local\\Pomona\\" + rest.replace(/\//g, "\\")],
  ];
  const fix = root => {
    const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    for (let n = w.nextNode(); n; n = w.nextNode()) {
      let t = n.nodeValue, u = t;
      for (const [re, to] of rules) u = u.replace(re, to);
      if (u !== t) n.nodeValue = u;
    }
  };
  const fixInputs = () => document.querySelectorAll("input[type=text]").forEach(i => {
    let u = i.value;
    for (const [re, to] of rules) u = u.replace(re, to);
    if (u !== i.value) i.value = u;
  });
  fix(document.body); fixInputs();
  setInterval(fixInputs, 200);
  new MutationObserver(ms => ms.forEach(m => m.addedNodes.forEach(x => {
    if (x.nodeType === 1) fix(x);
    else if (x.nodeType === 3) fix(x.parentNode || document.body);
  }))).observe(document.body, {childList: true, subtree: true, characterData: true});
})();
"""


async def until(pg, expr: str, seconds: float = 120.0) -> None:
    """Wait for expr to be true in the page (polled from here: the window's content policy forbids in-page eval)."""
    for _ in range(int(seconds * 4)):
        if await pg.evaluate(expr):
            return
        await pg.wait_for_timeout(250)
    raise TimeoutError(expr)


class Shooter:
    def __init__(self, page, out: Path, prefix: str = "") -> None:
        self.pg, self.out, self.prefix = page, out, prefix

    async def snap(self, name: str, wait: int = 900) -> None:
        await self.pg.mouse.move(-10, -10)  # no hover highlights
        await self.pg.wait_for_timeout(wait)
        await self.pg.screenshot(path=str(self.out / f"{self.prefix}{name}.png"))
        print("shot", name, flush=True)

    async def view(self, v: str, wait: int = 1500) -> None:
        await self.pg.click(f'a[data-view="{v}"]')
        await self.pg.wait_for_timeout(wait)


async def shoot(data: Path, url: str, out: Path, prefix: str, only: set[str]) -> None:
    from playwright.async_api import async_playwright

    def want(name: str) -> bool:
        return not only or name in only

    async with async_playwright() as p:
        b = await p.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
        pg = await b.new_page(viewport=WINDOW, device_scale_factor=SCALE)
        await pg.goto(url)
        await pg.wait_for_selector(".alb img", timeout=60_000)
        await pg.evaluate(TIDY.replace("%DATA%", repr(str(data))))
        s = Shooter(pg, out, prefix)
        await pg.wait_for_timeout(2500)
        if want("albums"):
            await s.snap("albums", 1500)
        if want("album"):
            await pg.click('.alb:has-text("Big Buck Bunny")')
            await s.snap("album")
            await pg.click("#back")
        await s.view("songs")
        if want("songs"):
            await s.snap("songs")
        await s.view("activity")
        if want("ready"):  # Activity's Ready to import: the albums waiting in the incoming folder (New before 1.14)
            await s.snap("ready")
        folder = glob.glob(str(data / "Music" / "New" / "*Ukulele*"))[0]
        await asyncio.to_thread((data / "drop.txt").write_text, folder, "utf-8")  # dropped on the window
        await s.view("albums", 2500)
        if want("importing"):
            await s.snap("importing", 300)
        await until(pg, "!document.body.innerText.includes('Importing')")
        # the import's row in Activity's Done group, opened: what changed, song by song (History before 1.14), then
        # its log, which ends with the iPod read back
        await s.view("activity")
        await until(pg, "!document.querySelector('.act-sec.running')")
        await pg.click("details.act-sec.done > summary")
        row = pg.locator(".act-row", has_text="Relaxing Ukulele").first
        await row.locator(".hd").first.click()
        await pg.wait_for_timeout(1500)
        await row.evaluate("r => r.scrollIntoView({block: 'start'})")
        if want("changes"):
            await s.snap("changes", 1200)
        await row.locator("details > summary:text-is('Log')").click()
        # the log's end: the songs uploaded with their covers, the iPod read back (covers 8/8) and the tags written back
        await row.locator("details pre").evaluate(
            "p => { p.scrollTop = p.scrollHeight; p.scrollIntoView({block: 'end'}); }"
        )
        if want("activity"):
            await s.snap("activity", 1200)
        await s.view("cleanup")
        if want("cleanup"):
            await pg.click('button:has-text("Covers"), a:has-text("Covers")')
            await s.snap("cleanup", 1500)
        await pg.click("#btn-settings")
        await pg.wait_for_timeout(1200)
        for sec, name in (("Import and filing", "settings"), ("Appearance", "appearance"), ("Plugins", "plugins")):
            if want(name):
                await pg.click(f'a[data-g]:text-is("{sec}")')
                await s.snap(name, 1200)
        await b.close()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("data", type=Path, help="the demo's data folder (demo.py prints it)")
    ap.add_argument("out", type=Path)
    ap.add_argument("--prefix", default="")
    ap.add_argument("--only", nargs="*", default=[])
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    url = (a.data / "url.txt").read_text(encoding="utf-8").strip()
    asyncio.run(shoot(a.data, url, a.out, a.prefix, set(a.only)))


if __name__ == "__main__":
    main()
