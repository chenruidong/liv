"""The server session without HTTP: apply, undo/redo with external-change protection, state and lint files."""
import json
from pathlib import Path

import pytest
from PIL import Image

from livedeck.httpbase import HttpError
from livedeck.server import Session, build_app


@pytest.fixture
def deck_dir(tmp_path: Path) -> Path:
    (tmp_path / "figures").mkdir()
    Image.new("RGB", (1200, 800), "white").save(tmp_path / "figures" / "a.png", dpi=(150, 150))
    (tmp_path / "deck.yaml").write_text("livedeck: 1\nslides:\n  - id: f\n    template: figure\n    title: Claim\n    figure: figures/a.png\n", encoding="utf-8")
    return tmp_path


def test_apply_undo_redo_and_journal(deck_dir: Path):
    s = Session(deck_dir)
    rev0 = s.rev.rev
    out = s.apply({"op": "set_text", "at": "f/title", "text": "Better", "expect": "Claim"})
    assert out["rev"] > rev0 and "Better" in (deck_dir / "deck.yaml").read_text()
    assert s.payload()["can_undo"] and not s.payload()["can_redo"]
    s.step("undo")
    assert "title: Claim" in (deck_dir / "deck.yaml").read_text()
    s.step("redo")
    assert "Better" in (deck_dir / "deck.yaml").read_text()
    lines = (deck_dir / ".livedeck" / "journal.jsonl").read_text().splitlines()
    assert len(lines) == 3 and json.loads(lines[0])["op"]["op"] == "set_text"


def test_undo_refuses_after_external_edit(deck_dir: Path):
    s = Session(deck_dir)
    s.apply({"op": "set_text", "at": "f/title", "text": "Better"})
    path = deck_dir / "deck.yaml"
    path.write_text(path.read_text().replace("Better", "Edited by hand"))
    with pytest.raises(HttpError):
        s.step("undo")
    assert "Edited by hand" in path.read_text()


def test_stale_expect_is_409(deck_dir: Path):
    s = Session(deck_dir)
    with pytest.raises(HttpError) as info:
        s.apply({"op": "set_text", "at": "f/title", "text": "x", "expect": "not the title"})
    assert info.value.status == 409


def test_watcher_picks_up_disk_edits_and_errors(deck_dir: Path):
    s = Session(deck_dir)
    path = deck_dir / "deck.yaml"
    path.write_text(path.read_text().replace("Claim", "From disk"))
    s.watcher.poll()
    assert s.payload()["deck"]["slides"][0]["title"] == "From disk" and s.payload()["error"] is None
    path.write_text("livedeck: 1\nslides:\n  - {id: f, title: a: b}\n")
    s.watcher.poll()
    p = s.payload()
    assert p["error"] and "line" in p["error"] and p["deck"]["slides"][0]["title"] == "From disk"   # last good deck stays


def test_state_and_layout_files(deck_dir: Path):
    s = Session(deck_dir)
    s.set_state({"slide": "f", "step": 1, "selection": "title"})
    assert json.loads((deck_dir / ".livedeck" / "state.json").read_text())["slide"] == "f"
    rev = s.rev.rev
    result = s.set_layout({"slides": {"f": {"steps": 1, "elements": {"title": {"box": [48, 20, 864, 88], "content_h": 200, "lines": 5, "overflow": True}}}}})
    assert any(f["rule"] == "overflow" for f in result["lint"])
    assert s.rev.rev > rev                                   # the new lint was pushed
    assert (deck_dir / ".livedeck" / "layout.json").exists() and (deck_dir / ".livedeck" / "lint.json").exists()


def test_files_route_serves_a_linked_figures_folder_but_not_escapes(deck_dir: Path, tmp_path_factory):
    """The examples keep their figures in Dropbox and link them in: `figures` is a symlink out of the deck folder."""
    outside = tmp_path_factory.mktemp("dropbox")
    (outside / "b.png").write_bytes((deck_dir / "figures" / "a.png").read_bytes())
    (outside / "secret.txt").write_text("not a deck file")
    (deck_dir / "linked").symlink_to(outside, target_is_directory=True)
    files = build_app(Session(deck_dir)).raw["/files/"]
    assert files("figures/a.png", {})[0] == 200
    status, body, ctype, _ = files("linked/b.png", {})
    assert status == 200 and ctype == "image/png" and body.startswith(b"\x89PNG")
    for rest in ("../secret.txt", "linked/../../secret.txt", "/etc/hosts", "linked/missing.png", "linked"):
        assert files(rest, {})[0] == 404, rest


def test_tailnet_requests_need_this_nodes_name_and_its_owner(deck_dir: Path):
    """``tailscale serve`` passes requests on with Host = the node's MagicDNS name and Tailscale-User-Login; only the
    node's owner gets in, and a local request carrying a Tailscale identity is held to the same check."""
    import urllib.error
    import urllib.request

    from livedeck.httpbase import Tailnet
    from livedeck.server import Background

    with Background(deck_dir) as bg:
        bg.app.tailnet = Tailnet(owner="me@example.com", names=["node.tail1.ts.net."])

        def status(path="/api/health", body=None, **headers):
            data = None if body is None else json.dumps(body).encode()
            hdrs = {"Content-Type": "application/json", **headers} if body is not None else dict(headers)
            try:
                with urllib.request.urlopen(urllib.request.Request(bg.base + path, data=data, headers=hdrs), timeout=5) as r:
                    return r.status
            except urllib.error.HTTPError as error:
                return error.code

        node = {"Host": "node.tail1.ts.net:8781"}
        assert status() == 200                                            # local
        assert status(**node, **{"Tailscale-User-Login": "me@example.com"}) == 200
        assert status(**node, **{"Tailscale-User-Login": "someone@example.com"}) == 403
        assert status(**node) == 403                                     # no identity
        assert status(**{"Host": "evil.example:8781", "Tailscale-User-Login": "me@example.com"}) == 403
        assert status(**{"Tailscale-User-Login": "someone@example.com"}) == 403   # loopback Host, foreign login
        op = {"op": "set_text", "at": "f/title", "text": "Remote", "expect": "Claim"}
        assert status("/api/op", op, **node, **{"Tailscale-User-Login": "me@example.com"}) == 403   # no X-Livedeck
        assert status("/api/op", op, **node, **{"Tailscale-User-Login": "me@example.com", "X-Livedeck": "1"}) == 200
        assert "Remote" in (deck_dir / "deck.yaml").read_text()


# ------------------------------------------------------------------------------------------------- ports ---
def _other_deck(root: Path) -> Path:
    root.mkdir()
    (root / "deck.yaml").write_text("livedeck: 1\nslides:\n  - id: t\n    template: title\n    title: Other\n", encoding="utf-8")
    return root


def test_the_editor_defaults_to_8781(tmp_path: Path, capsys):
    """8781 is the port this Mac publishes on the tailnet: `serve` and the weekly launch.json default to it."""
    import inspect

    from livedeck import cli, server, weekly
    assert server.DEFAULT_PORT == 8781
    assert inspect.signature(server.run).parameters["port"].default == 8781
    assert inspect.signature(weekly.write_launch).parameters["port"].default == 8781
    for argv in (["serve", "--help"], ["new", "--help"]):
        with pytest.raises(SystemExit):
            cli.main(argv)
        assert "default 8781" in " ".join(capsys.readouterr().out.split())
    ports = server.editor_ports(tmp_path)
    assert ports[0] == 8781 and 8800 in ports and {8765, 8780} <= set(ports) and len(ports) == len(set(ports))


def test_a_busy_port_moves_the_editor_on_and_says_what_holds_it(deck_dir: Path, tmp_path_factory, monkeypatch):
    import socket

    from livedeck import server
    other = _other_deck(tmp_path_factory.mktemp("o") / "other")
    with server.Background(other, port=8930) as bg:                    # another deck's editor holds the port
        port = bg.server.server_port
        session = Session(deck_dir)
        srv, notes = server.bind_editor(session, port)
        try:
            assert srv.server_port != port and session.port == srv.server_port
            assert notes[0] == (f"port {port} is busy (the editor of {bg.session.dir} runs there); "
                                f"serving this deck on {srv.server_port} instead")
        finally:
            srv.server_close()
    with socket.socket() as sock:                                       # something else holds it: the default port
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        port = sock.getsockname()[1]
        monkeypatch.setattr(server, "DEFAULT_PORT", port)
        srv, notes = server.bind_editor(Session(deck_dir), port)
        srv.server_close()
        assert notes[0].startswith(f"port {port} is busy (another program listens there); serving this deck on ")
        assert notes[0].endswith(f"the tailnet address for {port} still reaches that one: stop it to put this deck there")


def test_no_second_editor_where_this_deck_is_served(deck_dir: Path, capsys):
    from livedeck import server
    with server.Background(deck_dir, port=8930) as bg:
        port = bg.server.server_port
        srv, notes = server.bind_editor(Session(deck_dir), port)
        assert srv is None and notes == [f"{deck_dir.resolve().name} is already served at http://127.0.0.1:{port}/ "
                                         f"(projector at http://127.0.0.1:{port}/present); not starting a second "
                                         "editor (stop that one to restart it)"]
        server.run(deck_dir, port=port, open_browser=False)             # returns at once, saying so
        assert "already served at" in capsys.readouterr().out


def test_find_running_asks_the_ports_launch_json_names_first(deck_dir: Path):
    """The CLI reuses a running editor: on the port the deck's .claude/launch.json names (8780 in earlier weekly
    decks), on 8781 and the ports serve moves on to, or on the earlier defaults."""
    from livedeck import server
    with server.Background(deck_dir, port=8930) as bg:
        port = bg.server.server_port
        assert server.find_running(deck_dir) is None                    # 8930 is none of the editor ports
        (deck_dir / ".claude").mkdir()
        (deck_dir / ".claude" / "launch.json").write_text(json.dumps({"configurations": [{"name": "x", "port": port}]}))
        assert server.editor_ports(deck_dir)[0] == port
        assert server.find_running(deck_dir) == bg.base
        assert server.health(port)["dir"] == str(deck_dir.resolve())


# -------------------------------------------------------------------------------------------- access log ---
def test_the_access_log_is_attached_on_8781_only(deck_dir: Path, tmp_path_factory, monkeypatch):
    """run() attaches the tailnet access log (accesslog.py, apps-dashboard's) only to an editor bound on 8781, the port
    the tailnet reaches; a line names the route class, never the path; requests work as before.  The log folder is a
    temporary one: no test writes ~/Library/Logs/tailnet-access."""
    import time
    import types
    import urllib.error
    import urllib.request

    from livedeck import server
    from livedeck.httpbase import App, make_handler
    logs = tmp_path_factory.mktemp("tailnet-access")
    monkeypatch.setenv("TAILNET_ACCESS_LOG_DIR", str(logs))
    monkeypatch.delenv("TAILNET_ACCESS_LOG", raising=False)
    published = types.SimpleNamespace(server_port=8781, RequestHandlerClass=make_handler(App()))
    assert server.log_access(published)
    log = published.RequestHandlerClass._access_log
    assert (log.app_id, log.root) == ("livedeck", logs)
    with server.Background(deck_dir, port=8930) as bg:
        assert not server.log_access(bg.server)                          # any other port: no log
        assert getattr(bg.server.RequestHandlerClass, "_access_log", None) is None
        monkeypatch.setattr(server, "DEFAULT_PORT", bg.server.server_port)   # this editor stands in for 8781
        assert server.log_access(bg.server)

        def call(path, body=None):
            data = None if body is None else json.dumps(body).encode()
            req = urllib.request.Request(bg.base + path, data=data, headers={"X-Livedeck": "1"} if data else {})
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, r.read()
            except urllib.error.HTTPError as error:
                return error.code, b""

        status, body = call("/api/health?token=secret")
        assert status == 200 and json.loads(body)["dir"] == str(deck_dir.resolve())
        assert call("/present")[0] == 200 and call("/no-such-page")[0] == 404
        assert call("/api/state", {"slide": "f", "step": 1})[0] == 200
        stats, deadline = bg.server.RequestHandlerClass._access_log.stats, time.monotonic() + 5
        while stats()["written"] < 4 and time.monotonic() < deadline:   # each line is written after its response
            time.sleep(0.05)
    text = "".join(f.read_text() for f in (logs / "livedeck").glob("*.jsonl"))
    events = [json.loads(line) for line in text.splitlines()]
    assert sorted((e["method"], e["route"], e["status"]) for e in events) == [
        ("GET", "health", 200), ("GET", "other", 404), ("GET", "page.present", 200), ("POST", "api.state", 200)]
    assert "secret" not in text and "/present" not in text and "no-such-page" not in text
