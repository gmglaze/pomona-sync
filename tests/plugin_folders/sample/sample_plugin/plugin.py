"""Sample: a plugin from a folder, written only against pomona.plugins (its contract), as an outside plugin would be.

It owns album folders named SAMPLE: one dropped on the window, or settling in its watched folder, is planned (copy
into its music folder, keep its tags its own way, send), and on Go copied and sent. Albums by its album artist get
its album policy. Its setting fail_in makes one hook or its job raise, so the tests can see Pomona carry on."""

import shutil
from pathlib import Path

from tinylib import shout  # from the plugin folder's vendor folder

from pomona.core.albumpolicy import AlbumPolicy
from pomona.plugins import JobKind, Plugin, Proposal, Setting, Status, Step

PREFIX = "SAMPLE"
POLICY = AlbumPolicy(
    catalog=False,
    lyrics=False,
    keep_titles=True,
    keep_track_numbers=True,
    keep_frames=("TIT3", "COMM:iTunNORM"),
    marker="bracket",
    rename_marked=False,
)
FAIL = (("", "Nowhere"), ("claim", "claim"), ("watch", "watch"), ("job", "its job"), ("policy", "album_policy"))


class Boom(RuntimeError):
    """What the sample raises where fail_in says: a mistake in a plugin, not a refusal."""


def _fail(settings, where):
    if settings.get("fail_in") == where:
        raise Boom(f"the sample fails in {where}")


def _file(ctx):
    _fail(ctx.settings, "job")
    music = str(ctx.settings.get("music") or "")
    if not music:
        raise ValueError("set Sample's music folder in Settings first")
    src = Path(str(ctx.params["src"]))
    dest = Path(music) / src.name
    if dest.exists():
        raise ValueError(f"{dest.name} is there already")
    ctx.check()
    shutil.copytree(src, dest)
    ctx.say(f"copied {src.name}")
    sent = ctx.send(dest)
    return {"folder": str(dest), "send": sent["id"]}


class Sample(Plugin):
    id = "sample"
    name = "Sample"
    description = "Files album folders named SAMPLE into its own music folder and sends them (a plugin for tests)."
    settings = (
        Setting("watch", "Folder to watch", "Album folders named SAMPLE that settle here are planned.", "folder", ""),
        Setting("music", "Music folder", "Where its albums go: inside your music folders.", "music_folder", ""),
        Setting("album_artist", "Album artist", "Albums by this album artist are its own.", "text", "Sample Artist"),
        Setting("fail_in", "Fail in", "For tests: the hook that raises.", "choice", "", choices=FAIL),
    )
    jobs = (JobKind("file", "File and send", _file),)
    watch_every = 30.0
    claims_drops = True

    def _plan(self, host, path, key):
        name = Path(path).name
        music = str(host.settings.get("music") or "its music folder")
        return Proposal(
            key=key,
            title=shout(name),
            summary=f"{name}: copied into {music} and sent",
            steps=[
                Step("copy", f"Copy the folder {name}", path, str(Path(music) / name)),
                Step("tag", "Keep its titles and track numbers; explicit songs get (Explicit)"),
                Step("send", "Send it to the iPod"),
            ],
            kind="file",
            params={"src": path},
        )

    def claim(self, host, drop):
        _fail(host.settings, "claim")
        return [
            (it, self._plan(host, it.path, f"drop|{it.path}"))
            for it in drop.items
            if it.kind == "folder" and it.name.upper().startswith(PREFIX)
        ]

    def watch(self, host):
        _fail(host.settings, "watch")
        folder = str(host.settings.get("watch") or "")
        if not folder:
            return []
        return [
            self._plan(host, seen.path, seen.key)
            for seen in host.folder_watch("watch", folder, ("sample*",)).look()
            if seen.is_dir and not host.known(seen.key)
        ]

    def album_policy(self, folder, album_artist, settings):
        _fail(settings, "policy")
        return POLICY if album_artist and album_artist == settings.get("album_artist") else None

    def status(self, host):
        folder = str(host.settings.get("watch") or "")
        needs = () if host.settings.get("music") else ("Set its music folder in Settings, Sample.",)
        return Status(line=f"Watching {folder}" if folder else "Not watching a folder", needs=needs)


PLUGIN = Sample()
