"""The two commands that start the app rather than run a job: `pomona` / `pomona ui` open the window, and
`pomona serve` runs only the local API and the automation inbox, until it is stopped."""

import types

import pytest

from pomona import app as appmod
from pomona import cli, inbox, server


def test_no_command_and_ui_both_open_the_window(monkeypatch):
    opened = []
    monkeypatch.setattr(appmod, "run", lambda paths, fake=False, port=0: opened.append((paths, fake, port)) or 0)
    monkeypatch.delenv("POMONA_FAKE", raising=False)
    assert cli.main([]) == 0
    assert cli.main(["ui", "Album One", "Album Two", "--port", "8123"]) == 0
    monkeypatch.setenv("POMONA_FAKE", "1")
    assert cli.main(["ui"]) == 0
    assert opened == [([], False, 0), (["Album One", "Album Two"], False, 8123), ([], True, 0)]


class Stopped(Exception):
    pass


def test_serve_starts_the_api_and_the_inbox_and_says_where(monkeypatch, capsys):
    seen = {}

    class App:
        def __init__(self, fake=False):
            seen["fake"] = fake

    class Inbox:
        def __init__(self, app):
            seen["inbox_for"] = app

        def start(self):
            seen["inbox_started"] = True
            return self

    def serve(app, port):
        seen["served"] = (app, port)
        return types.SimpleNamespace(server_address=("127.0.0.1", 8124))

    def sleep(s):
        raise Stopped  # the command waits forever; stop it at its first wait

    monkeypatch.setattr(server, "App", App)
    monkeypatch.setattr(server, "serve", serve)
    monkeypatch.setattr(inbox, "Inbox", Inbox)
    monkeypatch.setattr(cli, "time", types.SimpleNamespace(sleep=sleep))
    monkeypatch.delenv("POMONA_FAKE", raising=False)
    with pytest.raises(Stopped):
        cli.main(["serve", "--fake"])
    assert seen["fake"] is True and seen["served"][1] == 0 and seen["inbox_for"] is seen["served"][0]
    assert seen["inbox_started"]
    assert "Pomona API on http://127.0.0.1:8124/ (token in " in capsys.readouterr().out
