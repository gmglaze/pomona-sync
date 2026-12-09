"""Set up a home server (explicit_content/homeserver.py, 8 Dec 2026): the setup folder Pomona makes for the server, and
Find the server, against a real scan service (tools/scan_service.py) on this machine."""

import http.server
import json
import threading

import pytest

from helpers_scanservice import start
from pomona.plugins.explicit_content import homeserver
from pomona.plugins.explicit_content.explicit import service

TOKEN = "t" * 20 + "-home-server-" + "k" * 20


@pytest.fixture
def svc(tmp_path, monkeypatch):
    s = start(tmp_path, monkeypatch)
    yield s
    s.stop()


# ---- the setup folder ----------------------------------------------------------------------------------------------


def test_the_setup_folder_holds_what_the_script_needs_where_it_looks(tmp_path):
    assert service.server_token() == ""
    got = homeserver.make(tmp_path)
    folder = tmp_path / homeserver.KIT_NAME
    assert got == {"folder": str(folder), "token_new": True}
    for where, repo, _ in homeserver.FILES:
        assert (folder / where).is_file(), where
        if not where.endswith(".cmd"):
            assert (folder / where).read_bytes() == (homeserver.ROOT / repo).read_bytes()
    # the token made is saved here and in the folder, for the script to take
    assert (folder / "token.txt").read_text(encoding="ascii") == service.server_token() != ""
    cmd = (folder / "Setup.cmd").read_bytes()
    assert b"\r\n" in cmd and b"\n" not in cmd.replace(b"\r\n", b"") and b"-Kit" in cmd and b"RunAs" in cmd
    assert json.loads((folder / homeserver.MARK).read_text())["pomona"]


def test_a_saved_token_is_kept_so_a_server_set_up_before_keeps_working(tmp_path):
    service.save_server_token(TOKEN)
    got = homeserver.make(tmp_path)
    assert got["token_new"] is False and service.server_token() == TOKEN
    assert (tmp_path / homeserver.KIT_NAME / "token.txt").read_text() == TOKEN


def test_making_it_again_writes_over_pomonas_own_folder_only(tmp_path):
    homeserver.make(tmp_path)
    again = homeserver.make(tmp_path)
    assert again["folder"] == str(tmp_path / homeserver.KIT_NAME)
    other = tmp_path / "other"
    (other / homeserver.KIT_NAME).mkdir(parents=True)  # someone else's folder by that name
    assert homeserver.make(other)["folder"] == str(other / f"{homeserver.KIT_NAME} (2)")
    assert not any((other / homeserver.KIT_NAME).iterdir())  # left as it was


def test_it_goes_in_downloads_when_no_folder_is_named(tmp_path, monkeypatch):
    monkeypatch.setattr(homeserver.Path, "home", lambda: tmp_path)
    (tmp_path / "Downloads").mkdir()
    assert homeserver.make()["folder"] == str(tmp_path / "Downloads" / homeserver.KIT_NAME)
    with pytest.raises(ValueError, match="isn't a folder"):
        homeserver.make(tmp_path / "nowhere")


def test_the_built_apps_copies_win_over_the_repositorys(tmp_path, monkeypatch):
    built = tmp_path / "app"
    (built / "serverkit").mkdir(parents=True)
    (built / "serverkit" / "Setup.cmd").write_bytes(b"@echo built\n")
    monkeypatch.setattr(homeserver, "PKG", built)
    assert homeserver.source("tools/server/kit/Setup.cmd", "serverkit/Setup.cmd") == built / "serverkit" / "Setup.cmd"
    assert (
        homeserver.source("tools/scan_service.py", "serverkit/scan_service.py")
        == homeserver.ROOT / "tools" / "scan_service.py"
    )


def test_the_app_ships_every_file_the_setup_folder_takes():
    from pomona.plugins.explicit_content import ExplicitContent

    shipped = {src: dest for src, dest in ExplicitContent.shipped}
    for _, repo, built in homeserver.FILES:
        assert (homeserver.ROOT / repo).is_file(), repo
        folder, name = built.split("/")
        assert shipped.get(repo) == f"pomona/plugins/explicit_content/{folder}", repo
        assert (homeserver.ROOT / repo).name == name, repo


# ---- where Find the server looks -----------------------------------------------------------------------------------


def test_it_looks_on_this_pcs_home_networks_only():
    nets = homeserver.networks(
        ["192.168.182.20", "100.90.1.2", "8.8.8.8", "10.0.5.9", "192.168.182.30", "x", "172.20.1.1"]
    )
    assert [str(n) for n in nets] == ["192.168.182.0/24", "10.0.5.0/24", "172.20.1.0/24"]
    assert len(homeserver.networks([f"10.{i}.0.1" for i in range(9)])) == homeserver.MAX_NETWORKS


def test_the_address_settings_have_is_asked_first():
    got = homeserver.candidates("192.168.9.9:5000, 100.90.1.2", ["192.168.182.20"])
    assert got[:2] == [("192.168.9.9", 5000), ("100.90.1.2", 47811)]
    assert len(got) == 2 + 254 and ("192.168.182.1", 47811) in got and ("192.168.182.254", 47811) in got
    assert homeserver.candidates("not an address!", []) == []


def test_the_meshnet_address_it_lists_is_kept_beside_the_one_that_answered():
    hit = {"address": "192.168.182.137:47811", "addresses": ["192.168.182.137", "100.90.145.157", "10.5.0.2", "bad"]}
    assert homeserver.suggest(hit) == "192.168.182.137:47811, 100.90.145.157:47811"
    assert homeserver.suggest({"address": "192.168.1.5:47811", "addresses": []}) == "192.168.1.5:47811"


# ---- asking -------------------------------------------------------------------------------------------------------


def test_the_scan_service_is_found_with_this_pcs_token(svc):
    host, port = svc.address.rsplit(":", 1)
    hit = homeserver.probe(host, int(port), svc.token)
    assert hit is not None and hit["address"] == svc.address and hit["service"] and hit["worker"]
    assert homeserver.probe(host, int(port), TOKEN) == {"address": svc.address, "wrong_token": True}


def test_nothing_there_is_nothing_found(tmp_path):
    import socket

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    assert homeserver.probe("127.0.0.1", port, TOKEN) is None


def test_the_token_goes_only_to_something_that_answers_as_the_service_does():
    seen = []

    class Other(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.headers.get("Authorization"))
            self.send_response(401)
            self.end_headers()
            self.wfile.write(b"who are you?")

        def log_message(self, *a):
            pass

    httpd = http.server.HTTPServer(("127.0.0.1", 0), Other)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        assert homeserver.probe("127.0.0.1", httpd.server_address[1], TOKEN) is None
    finally:
        httpd.shutdown()
    assert seen == [None]  # asked once, without the token


def test_find_offers_the_address_to_keep(svc, monkeypatch):
    service.save_server_token(svc.token)
    got = homeserver.find(configured=svc.address, ips=[])
    assert got["suggested"].startswith(svc.address) and got["searched"] == 1 and got["networks"] == []
    assert [f["address"] for f in got["found"]] == [svc.address]
    service.save_server_token("")
    with pytest.raises(ValueError, match="no token"):
        homeserver.find(configured=svc.address, ips=[])


def test_find_asks_every_address_of_the_home_network_at_once():
    asked = []
    got = homeserver.find(configured="", token=TOKEN, ips=["192.168.50.7"], look=lambda h, p, t: asked.append(h))
    assert len(asked) == 254 and got == {"found": [], "suggested": "", "searched": 254, "networks": ["192.168.50.0/24"]}


# ---- the routes ----------------------------------------------------------------------------------------------------


def test_the_window_makes_the_folder_and_finds_the_server(api, svc, tmp_path, monkeypatch):
    monkeypatch.setattr(homeserver, "own_ipv4", list)  # Settings' address only: no network swept in a test
    app, _port, req = api
    headers = {"X-Token": app.token, "Content-Type": "application/json"}

    def post(path, body):
        code, _, text = req(path, data=json.dumps(body).encode(), headers=headers)
        return code, json.loads(text)

    monkeypatch.setattr(homeserver.Path, "home", lambda: tmp_path)
    (tmp_path / "Downloads").mkdir()
    code, got = post("/api/plugin/explicit/server_kit", {})
    assert code == 200 and got["folder"] == str(tmp_path / "Downloads" / homeserver.KIT_NAME) and got["token_new"]
    assert service.server_token() not in json.dumps(got)  # the token never comes back to the window
    # a folder the window names is checked like every path: one not picked this run is refused
    assert post("/api/plugin/explicit/server_kit", {"folder": str(tmp_path)})[0] == 403
    assert post("/api/plugin/explicit/server_kit", {"folder": 5})[0] == 400
    service.save_server_token(svc.token)
    post("/api/settings", {"settings": {"explicit_server": svc.address}})
    code, got = post("/api/plugin/explicit/find_server", {})
    assert code == 200 and got["suggested"].startswith(svc.address)
