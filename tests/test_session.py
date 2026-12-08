"""The server session without HTTP: apply, undo/redo with external-change protection, state and lint files."""
import datetime as dt
import json
from pathlib import Path

import pytest
from PIL import Image

from liv.httpbase import HttpError
from liv.server import Session, build_app


@pytest.fixture
def deck_dir(tmp_path: Path) -> Path:
    (tmp_path / "figures").mkdir()
    Image.new("RGB", (1200, 800), "white").save(tmp_path / "figures" / "a.png", dpi=(150, 150))
    (tmp_path / "deck.yaml").write_text("liv: 1\nslides:\n  - id: f\n    template: figure\n    title: Claim\n    figure: figures/a.png\n", encoding="utf-8")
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
    lines = (deck_dir / ".liv" / "journal.jsonl").read_text().splitlines()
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
    path.write_text("liv: 1\nslides:\n  - {id: f, title: a: b}\n")
    s.watcher.poll()
    p = s.payload()
    assert p["error"] and "line" in p["error"] and p["deck"]["slides"][0]["title"] == "From disk"   # last good deck stays


def test_state_and_layout_files(deck_dir: Path):
    s = Session(deck_dir)
    s.set_state({"slide": "f", "step": 1, "selection": "title"})
    assert json.loads((deck_dir / ".liv" / "state.json").read_text())["slide"] == "f"
    rev = s.rev.rev
    result = s.set_layout({"slides": {"f": {"steps": 1, "elements": {"title": {"box": [48, 20, 864, 88], "content_h": 200, "lines": 5, "overflow": True}}}}})
    assert any(f["rule"] == "overflow" for f in result["lint"])
    assert s.rev.rev > rev                                   # the new lint was pushed
    assert (deck_dir / ".liv" / "layout.json").exists() and (deck_dir / ".liv" / "lint.json").exists()


def test_the_selection_record_is_the_users_action_in_the_page_they_use(deck_dir: Path):
    """state.json holds what the user selected, in which editor page and when (CONTRACT §3).  A page's re-render, a
    page in the background and a late post never overwrite it; only the page that made it corrects it."""
    s = Session(deck_dir)
    s.page_stream("A", True)
    s.page_stream("B", True)
    out = s.set_state({"slide": "f", "step": 1, "selection": "title", "tab": "A", "ago": 30_000})
    first = json.loads((deck_dir / ".liv" / "state.json").read_text())
    assert out == {"state": first, "open": True}
    assert {k: first[k] for k in ("slide", "step", "selection", "tab", "n")} == {"slide": "f", "step": 1, "selection": "title", "tab": "A", "n": 1}
    age = (dt.datetime.now().astimezone() - dt.datetime.fromisoformat(first["at"])).total_seconds()
    assert 29 <= age <= 32, "the time is the user's action, not the post's"
    # page B re-renders after a deck change (no action there): nothing changes
    assert s.set_state({"slide": "f", "step": 1, "selection": None, "tab": "B"}) == {"state": first, "open": True, "kept": True}
    # B, left in the background, posts an older action late: the newer record stays
    assert s.set_state({"slide": "f", "step": 1, "selection": None, "tab": "B", "ago": 300_000})["kept"]
    # B cannot take over while A is open
    assert s.set_state({"slide": "f", "step": 1, "selection": "title", "tab": "B", "adopt": True})["kept"]
    assert json.loads((deck_dir / ".liv" / "state.json").read_text()) == first
    # A holds the record and corrects it without a user action (its element was removed): accepted, timed now
    fixed = s.set_state({"slide": "f", "step": 1, "selection": None, "tab": "A"})["state"]
    assert fixed["selection"] is None and fixed["tab"] == "A" and fixed["n"] == 2 and fixed["at"] > first["at"]
    # the user moves to B and clicks: B's selection is the record
    took = s.set_state({"slide": "f", "step": 1, "selection": "f", "tab": "B", "ago": 0})["state"]
    assert (took["tab"], took["selection"], took["n"]) == ("B", "f", 3)
    assert s.payload()["state"] == took and s.payload()["state_open"] is True


def test_several_selected_elements_are_selections(deck_dir: Path):
    """A drag across the stage or Shift-click selects several elements: their ids are `selections` (two or more, in
    slide order) and `selection` is null; one element is `selection` again with `selections` null."""
    s = Session(deck_dir)
    s.page_stream("A", True)
    many = s.set_state({"slide": "f", "step": 1, "selection": "title", "selections": ["title", "number"], "tab": "A", "ago": 0})["state"]
    assert (many["selection"], many["selections"], many["n"]) == (None, ["title", "number"], 1)
    assert json.loads((deck_dir / ".liv" / "state.json").read_text()) == many
    assert s.set_state({"slide": "f", "step": 1, "selections": ["title", "number"], "tab": "A"})["state"]["at"] == many["at"]   # the same: its time stays
    one = s.set_state({"slide": "f", "step": 1, "selection": "title", "selections": ["title"], "tab": "A", "ago": 0})["state"]
    assert (one["selection"], one["selections"]) == ("title", None)


def test_a_page_takes_over_the_record_of_a_closed_one(deck_dir: Path):
    """A reload: the old page closes, the new one shows the same selection and takes the record over, keeping its time."""
    s = Session(deck_dir)
    s.page_stream("A", True)
    made = s.set_state({"slide": "f", "step": 1, "selection": "title", "tab": "A", "ago": 120_000})["state"]
    seq = s.state_seq
    s.page_stream("A", False)
    assert s.state_seq == seq + 1, "the other pages are told that the record's page closed"
    info = s.state_info()
    assert info["state"] == made and info["open"] is False and info["pages"] == 0 and info["dir"] == str(deck_dir.resolve())
    s.page_stream("A2", True)
    out = s.set_state({"slide": "f", "step": 1, "selection": "title", "tab": "A2", "adopt": True})
    assert out["open"] is True and out["state"]["tab"] == "A2" and out["state"]["at"] == made["at"]
    assert s.wait(s.rev.rev, seq, timeout=0.01)[1] == s.state_seq > seq
    # a record that survives a restart is read back; a post without a page (an older caller) is still taken
    again = Session(deck_dir)
    assert again.state["tab"] == "A2" and again.state_info()["open"] is False
    assert again.set_state({"slide": "f", "step": 1})["state"]["n"] == made["n"] + 2


def test_the_event_stream_carries_the_selection_record(deck_dir: Path):
    """GET /api/state for `liv sel`; /events?tab= registers an editor page and sends `event: state`."""
    import urllib.request

    from liv import server
    with server.Background(deck_dir, port=8930) as bg:
        stream = urllib.request.urlopen(bg.base + "/events?tab=A", timeout=5)
        assert stream.readline().startswith(b"event: deck")
        payload = json.loads(stream.readline()[len(b"data: "):])
        assert payload["state"] == {} and payload["state_open"] is False
        stream.readline()
        req = urllib.request.Request(bg.base + "/api/state", headers={"X-Liv": "1", "Content-Type": "application/json"},
                                     data=json.dumps({"slide": "f", "step": 1, "selection": "title", "tab": "A", "ago": 250}).encode())
        posted = json.loads(urllib.request.urlopen(req, timeout=5).read())
        assert posted["ok"] and posted["open"] is True
        assert stream.readline().startswith(b"event: state")
        event = json.loads(stream.readline()[len(b"data: "):])
        assert event == {"state": posted["state"], "open": True}
        info = json.loads(urllib.request.urlopen(bg.base + "/api/state", timeout=5).read())
        assert info["state"] == posted["state"] and info["open"] is True and info["pages"] == 1
        stream.close()
        import time
        deadline = time.monotonic() + 8
        while bg.session.pages and time.monotonic() < deadline:        # the server notices a closed page within seconds
            time.sleep(0.1)
        assert bg.session.state_info()["open"] is False and not bg.session.pages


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

    from liv.httpbase import Tailnet
    from liv.server import Background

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
        assert status("/api/op", op, **node, **{"Tailscale-User-Login": "me@example.com"}) == 403   # no X-Liv
        assert status("/api/op", op, **node, **{"Tailscale-User-Login": "me@example.com", "X-Liv": "1"}) == 200
        assert "Remote" in (deck_dir / "deck.yaml").read_text()


# ---------------------------------------------------------------------------------- dropped connections ---
def _connections(bg):
    """A semaphore released as each connection to ``bg`` ends (every one ends in ``shutdown_request``)."""
    import threading
    ended, shutdown = threading.Semaphore(0), bg.server.shutdown_request
    bg.server.shutdown_request = lambda request: (shutdown(request), ended.release())
    return ended


def _reset(sock) -> None:
    """Close with a reset, as a browser drops a connection it opened around a page load."""
    import socket
    import struct
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    sock.close()


def test_a_dropped_connection_prints_nothing(deck_dir: Path, capfd):
    """Reset before a request (the user's `ConnectionResetError ... readline`), an event stream reset at once, and a
    reset while the server writes its answer: no traceback, and no `: 500` line for an answer nobody gets."""
    import socket
    import threading
    import time

    from liv.server import Background
    with Background(deck_dir) as bg:
        ended, entered, release = _connections(bg), threading.Event(), threading.Event()
        bg.app.get["/slow"] = lambda q: (entered.set(), release.wait(5), {"pad": "x" * 2_000_000})[2]
        addr = ("127.0.0.1", bg.server.server_port)
        _reset(socket.create_connection(addr))
        for path in ("/events", "/slow"):
            s = socket.create_connection(addr)
            s.sendall(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode())
            if path == "/slow":
                assert entered.wait(5)
            _reset(s)
        time.sleep(0.2)                                                   # the reset reaches the server first
        release.set()
        assert all(ended.acquire(timeout=10) for _ in range(3))
        assert capfd.readouterr().err == ""


def test_favicon_is_answered_quietly(deck_dir: Path, capfd):
    """A browser asks for /favicon.ico once per origin (headless Chrome too, in `lint --measure`, `export` and `shot`):
    there is no icon, the answer is 204 and nothing reaches stderr.  Other missing paths still print their 404."""
    import urllib.error
    import urllib.request

    from liv.server import ROUTES, Background
    assert ("/favicon.ico", "static") in ROUTES                           # the access log's class for it, not `other`
    with Background(deck_dir) as bg:
        ended = _connections(bg)
        for method in ("GET", "HEAD"):
            with urllib.request.urlopen(urllib.request.Request(bg.base + "/favicon.ico", method=method), timeout=5) as r:
                assert r.status == 204 and r.read() == b""
        for path in ("/favicon.icoX", "/favicon.ico/x"):                  # only the icon itself, not its prefix
            with pytest.raises(urllib.error.HTTPError) as answer:
                urllib.request.urlopen(bg.base + path, timeout=5)
            assert answer.value.code == 404
        assert all(ended.acquire(timeout=10) for _ in range(4))
        err = capfd.readouterr().err
    assert err.splitlines() == ["GET /favicon.icoX: 404", "GET /favicon.ico/x: 404"]


def test_other_errors_in_a_request_still_print_their_traceback(deck_dir: Path, capfd):
    """A route's own error (even a BrokenPipeError of its own, a provider's pipe) prints and answers 500; an error
    outside the routes (a bad Content-Length) prints socketserver's `Exception occurred` block as before."""
    import socket
    import urllib.error
    import urllib.request

    from liv.server import Background
    with Background(deck_dir) as bg:
        ended = _connections(bg)

        def provider(query):
            raise BrokenPipeError("the provider's pipe")
        bg.app.get["/provider"] = provider
        with pytest.raises(urllib.error.HTTPError) as answer:
            urllib.request.urlopen(bg.base + "/provider", timeout=5)
        assert answer.value.code == 500
        s = socket.create_connection(("127.0.0.1", bg.server.server_port))
        s.sendall(b"POST /api/op HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Liv: 1\r\nContent-Length: abc\r\n\r\n")
        assert s.recv(100) == b""                                         # no answer: the request failed outside the routes
        s.close()
        assert all(ended.acquire(timeout=10) for _ in range(2))
        err = capfd.readouterr().err
        assert "Traceback" in err and "BrokenPipeError: the provider's pipe" in err and "GET /provider: 500" in err
        assert "Exception occurred during processing of request from" in err and "ValueError: invalid literal" in err


# ------------------------------------------------------------------------------------------------- ports ---
def _other_deck(root: Path) -> Path:
    root.mkdir()
    (root / "deck.yaml").write_text("liv: 1\nslides:\n  - id: t\n    template: title\n    title: Other\n", encoding="utf-8")
    return root


def test_the_editor_defaults_to_8781(tmp_path: Path, capsys):
    """8781 is the port this Mac publishes on the tailnet: `serve` and the weekly launch.json default to it."""
    import inspect

    from liv import cli, server, weekly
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

    from liv import server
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
    from liv import server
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
    from liv import server
    with server.Background(deck_dir, port=8930) as bg:
        port = bg.server.server_port
        assert server.find_running(deck_dir) is None                    # 8930 is none of the editor ports
        (deck_dir / ".claude").mkdir()
        (deck_dir / ".claude" / "launch.json").write_text(json.dumps({"configurations": [{"name": "x", "port": port}]}))
        assert server.editor_ports(deck_dir)[0] == port
        assert server.find_running(deck_dir) == bg.base
        assert server.health(port)["dir"] == str(deck_dir.resolve())


def test_stale_server_with_missing_web_assets_is_not_reused_and_gets_replaced(deck_dir: Path, tmp_path: Path, monkeypatch):
    """After a brew upgrade deletes an older Cellar version's web/ folder, an already-running server must not be
    reused by find_running/bind_editor (including older 0.1.0 servers whose /api/health omits web_ok), and a clean
    separate-process stale server is stopped and cleanly replaced on the same port."""
    import os
    import shutil
    import subprocess
    import sys
    import threading
    import time
    import urllib.error
    import urllib.request

    from liv import server
    from liv.httpbase import App, serve

    # 1. Legacy 0.1.0-style server: /api/health returns {ok: True, ...} without web_ok, while HEAD /web/index.html is 404
    legacy_app = App()
    legacy_app.static["/web/"] = tmp_path / "deleted-0.1.0-web"
    legacy_app.get["/api/health"] = lambda _q: {
        "ok": True,
        "rev": 1,
        "dir": str(deck_dir.resolve()),
        "file": str((deck_dir / "deck.yaml").resolve()),
        "storage": "yaml",
        "dirty": False,
        "pid": os.getpid(),
    }
    legacy_srv = serve(legacy_app, 8940)
    legacy_port = legacy_srv.server_port
    t = threading.Thread(target=legacy_srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    try:
        info = server.health(legacy_port)
        assert info is not None and info["web_ok"] is False and info["ok"] is False
        assert server.find_running(deck_dir, ports=[legacy_port]) is None
        # Same-PID or dirty stale server is never killed; bind_editor moves to a fresh port with a note
        srv_alt, alt_notes = server.bind_editor(Session(deck_dir), legacy_port)
        try:
            assert srv_alt is not None and srv_alt.server_port != legacy_port
            assert any("stale liv server" in n for n in alt_notes)
        finally:
            if srv_alt is not None:
                srv_alt.server_close()
    finally:
        legacy_srv.shutdown()
        t.join(timeout=5)
        legacy_srv.server_close()

    # 2. Real separate-process server whose WEB folder is deleted while running (reproducing `brew upgrade liv`)
    fake_web = tmp_path / "cellar-0.1.0-web"
    shutil.copytree(server.WEB, fake_web)
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("LIV_CACHE_DIR", str(cache_dir))

    helper = (
        "import sys; from pathlib import Path; from liv import server; "
        f"server.WEB = Path({str(fake_web)!r}); "
        f"server.run(Path({str(deck_dir)!r}), port=8945, open_browser=False, keep_alive=True)"
    )
    env = {
        **os.environ,
        "PYTHONPATH": str(Path(server.__file__).resolve().parents[1]),
        "LIV_CACHE_DIR": str(cache_dir),
    }
    proc = subprocess.Popen([sys.executable, "-c", helper], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        stale_port = None
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            regs = list((cache_dir / "servers").glob("*.json")) if (cache_dir / "servers").is_dir() else []
            if regs:
                stale_port = json.loads(regs[0].read_text(encoding="utf-8"))["port"]
                if server.health(stale_port):
                    break
            time.sleep(0.05)
        assert stale_port is not None
        assert server.find_running(deck_dir) == f"http://127.0.0.1:{stale_port}"

        # Delete the old server's web/ folder (exact effect of `brew upgrade liv`)
        shutil.rmtree(fake_web)

        # Reproduce the exact user-reported HTTP 500 FileNotFoundError on the old server
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(f"http://127.0.0.1:{stale_port}/", timeout=5)
        assert exc.value.code == 500
        err_payload = json.loads(exc.value.read().decode("utf-8"))
        assert err_payload["ok"] is False and "FileNotFoundError" in err_payload["error"]

        # New client detects the broken server, refuses to reuse it, stops it, and binds cleanly on the same port
        info = server.health(stale_port)
        assert info is not None and info["ok"] is False and info["web_ok"] is False
        assert server.find_running(deck_dir) is None

        srv, notes = server.bind_editor(Session(deck_dir), stale_port)
        try:
            assert srv is not None and srv.server_port == stale_port
            assert any("restarted stale liv server" in n for n in notes)
            t2 = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            t2.start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{stale_port}/", timeout=5) as resp:
                    assert resp.status == 200 and b"<!doctype html>" in resp.read().lower()
            finally:
                srv.shutdown()
                t2.join(timeout=5)
        finally:
            if srv is not None:
                srv.server_close()
        assert proc.wait(timeout=5) is not None
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=5)


# -------------------------------------------------------------------------------------------- access log ---
def test_the_access_log_is_attached_on_8781_only(deck_dir: Path, tmp_path_factory, monkeypatch):
    """run() attaches the tailnet access log (accesslog.py, apps-dashboard's) only to an editor bound on 8781, the port
    the tailnet reaches; a line names the route class, never the path; requests work as before.  The log folder is a
    temporary one: no test writes ~/Library/Logs/tailnet-access."""
    import time
    import types
    import urllib.error
    import urllib.request

    from liv import server
    from liv.httpbase import App, make_handler
    logs = tmp_path_factory.mktemp("tailnet-access")
    monkeypatch.setenv("TAILNET_ACCESS_LOG_DIR", str(logs))
    monkeypatch.delenv("TAILNET_ACCESS_LOG", raising=False)
    published = types.SimpleNamespace(server_port=8781, RequestHandlerClass=make_handler(App()))
    assert server.log_access(published)
    log = published.RequestHandlerClass._access_log
    assert (log.app_id, log.root) == ("liv", logs)
    with server.Background(deck_dir, port=8930) as bg:
        assert not server.log_access(bg.server)                          # any other port: no log
        assert getattr(bg.server.RequestHandlerClass, "_access_log", None) is None
        monkeypatch.setattr(server, "DEFAULT_PORT", bg.server.server_port)   # this editor stands in for 8781
        assert server.log_access(bg.server)

        def call(path, body=None):
            data = None if body is None else json.dumps(body).encode()
            req = urllib.request.Request(bg.base + path, data=data, headers={"X-Liv": "1"} if data else {})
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
    text = "".join(f.read_text() for f in (logs / "liv").glob("*.jsonl"))
    events = [json.loads(line) for line in text.splitlines()]
    assert sorted((e["method"], e["route"], e["status"]) for e in events) == [
        ("GET", "health", 200), ("GET", "other", 404), ("GET", "page.present", 200), ("POST", "api.state", 200)]
    assert "secret" not in text and "/present" not in text and "no-such-page" not in text
