"""Tests for auto-importing foreign HTML decks on open and the built-in Editor Agent Chat harness."""
from __future__ import annotations

import json
import os
import stat
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from livedeck import agent as agent_mod
from livedeck import htmldoc, importer
from livedeck.server import Background, create_starter_html


def _http(base: str, path: str, body: dict | None = None, timeout: float = 15.0) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"X-Livedeck": "1"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, data=data, headers=headers, method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            return err.code, json.loads(raw)
        except ValueError:
            return err.code, {"error": raw}


def _wait_for(predicate, timeout: float = 25.0, interval: float = 0.1):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        val = predicate()
        if val:
            return val
        time.sleep(interval)
    return predicate()


def _make_foreign_deck_html(path: Path, slides: list[tuple[str, str]]) -> Path:
    """Write a minimal standalone multi-slide JS presentation (no livedeck markers)."""
    slides_json = json.dumps(slides)
    html = f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Foreign Talk</title>
<style>
  html, body {{ margin: 0; width: 100%; height: 100%; background: #f3f1ec; display: flex; align-items: center; justify-content: center; font-family: Arial, sans-serif; }}
  #stage {{ width: 960px; height: 540px; background: #ffffff; padding: 48px; box-sizing: border-box; position: relative; }}
  h1 {{ font-size: 38px; color: #14213d; margin: 0 0 24px; }}
  p {{ font-size: 24px; color: #334155; margin: 0; }}
</style>
</head>
<body>
<div id="stage"><h1 id="t"></h1><p id="b"></p></div>
<script>
const SLIDES = {slides_json};
let idx = 0;
function render() {{
  document.getElementById('t').textContent = SLIDES[idx][0];
  document.getElementById('b').textContent = SLIDES[idx][1];
}}
window.addEventListener('keydown', (e) => {{
  if (e.key === 'ArrowRight' && idx < SLIDES.length - 1) {{ idx++; render(); }}
}});
render();
</script>
</body>
</html>"""
    path.write_text(html, encoding="utf-8")
    return path


# -------------------------------------------------------------------------------------- Feature 1: Auto-import ---
def test_has_livedeck_marker(tmp_path: Path):
    native = tmp_path / "native.html"
    create_starter_html(native, title="Native")
    assert htmldoc.has_livedeck_marker(native) is True

    broken_native = tmp_path / "broken.html"
    broken_native.write_text('<html><script id="livedeck-doc" type="application/json">{bad</script></html>', encoding="utf-8")
    assert htmldoc.has_livedeck_marker(broken_native) is True
    assert htmldoc.is_livedeck_html(broken_native) is False

    foreign = tmp_path / "foreign.html"
    foreign.write_text("<!doctype html><html><body><h1>Hello</h1></body></html>", encoding="utf-8")
    assert htmldoc.has_livedeck_marker(foreign) is False


def test_sibling_livedeck_html_path_strips_standalone_and_avoids_collisions(tmp_path: Path):
    src = tmp_path / "Making_slides.v12b.standalone.html"
    src.write_text("<html></html>", encoding="utf-8")
    p1 = importer.sibling_livedeck_html_path(src)
    assert p1 == tmp_path / "Making_slides.v12b.livedeck.html"

    p1.write_text("taken", encoding="utf-8")
    p2 = importer.sibling_livedeck_html_path(src)
    assert p2 == tmp_path / "Making_slides.v12b.livedeck-2.html"

    p2.write_text("taken", encoding="utf-8")
    p3 = importer.sibling_livedeck_html_path(src)
    assert p3 == tmp_path / "Making_slides.v12b.livedeck-3.html"

    plain = tmp_path / "my-talk.html"
    plain.write_text("<html></html>", encoding="utf-8")
    assert importer.sibling_livedeck_html_path(plain) == tmp_path / "my-talk.livedeck.html"


def test_auto_import_on_open_creates_sibling_and_switches_live_session(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIVEDECK_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIVEDECK_TRUST_FILE", str(tmp_path / "trusted.json"))

    foreign = _make_foreign_deck_html(
        tmp_path / "demo.v1.standalone.html",
        [
            ("First slide headline", "Body copy on slide one."),
            ("Second slide headline", "Body copy on slide two."),
            ("Third slide headline", "Body copy on slide three."),
        ],
    )
    expected_out = tmp_path / "demo.v1.livedeck.html"

    with Background(foreign, port=8971, register=True, auto_import=True) as bg:
        done = _wait_for(lambda: bg.session.importing is None and bg.session.deck is not None, timeout=30.0)
        assert done, f"auto-import did not finish; error={bg.session.error!r}"
        assert bg.session.error is None
        assert expected_out.is_file()
        assert htmldoc.is_livedeck_html(expected_out)
        assert bg.session.path.resolve() == expected_out.resolve()
        assert len(bg.session.deck.plain()["slides"]) == 3

        # Verify live session serves the newly imported file and accepts ops
        st, payload = _http(bg.base, "/api/deck")
        assert st == 200
        assert payload["filename"] == expected_out.name
        assert payload["importing"] is None
        assert len(payload["deck"]["slides"]) == 3


def test_auto_import_via_api_open_and_rejects_single_slide_non_deck(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIVEDECK_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIVEDECK_TRUST_FILE", str(tmp_path / "trusted.json"))

    starter = tmp_path / "start.html"
    create_starter_html(starter, title="Start")

    non_deck = _make_foreign_deck_html(
        tmp_path / "compare.html",
        [("Comparison viewer", "Only one static view")],
    )
    foreign_deck = _make_foreign_deck_html(
        tmp_path / "slides.standalone.html",
        [("Slide A", "Alpha text"), ("Slide B", "Beta text")],
    )

    with Background(starter, port=8972) as bg:
        # 1. Opening a 1-slide non-deck via /api/open refuses cleanly without writing a junk sibling
        st, res = _http(bg.base, "/api/open", {"path": str(non_deck), "discard": True})
        assert st == 200 and res.get("importing") is True
        finished = _wait_for(lambda: bg.session.importing is None, timeout=30.0)
        assert finished
        assert bg.session.error and "multi-slide HTML presentation" in bg.session.error
        assert not (tmp_path / "compare.livedeck.html").exists()

        # 2. Opening an eligible multi-slide HTML deck via /api/open imports and switches directly into it
        st2, res2 = _http(bg.base, "/api/open", {"path": str(foreign_deck), "discard": True})
        assert st2 == 200 and res2.get("importing") is True
        switched = _wait_for(
            lambda: bg.session.importing is None and bg.session.path.name == "slides.livedeck.html",
            timeout=30.0,
        )
        assert switched, f"did not switch; error={bg.session.error!r}"
        assert (tmp_path / "slides.livedeck.html").is_file()
        assert len(bg.session.deck.plain()["slides"]) == 2


# ------------------------------------------------------------------------------------ Feature 2: Agent harness ---
def test_agent_config_defaults_and_overrides(tmp_path: Path, monkeypatch):
    cfg_file = tmp_path / "agent.json"
    monkeypatch.setenv("LIVEDECK_AGENT_CONFIG", str(cfg_file))

    # Default (no file yet): agy is default, claude & codex also present
    cfg = agent_mod.load_config()
    assert cfg["default"] == "agy"
    assert cfg["config_exists"] is False
    assert set(cfg["agents"]) >= {"agy", "claude", "codex"}
    assert "--dangerously-skip-permissions" in cfg["agents"]["agy"]["args"]

    # Custom override file: change default, disable codex, add custom CLI
    custom_bin = tmp_path / "my-cli"
    custom_bin.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    custom_bin.chmod(0o755)
    cfg_file.write_text(
        json.dumps({
            "default": "my-bot",
            "agents": {
                "codex": False,
                "agy": {"model": "gemini-pro"},
                "my-bot": {
                    "kind": "custom",
                    "label": "My Bot",
                    "command": str(custom_bin),
                    "args": ["--ask", "{prompt}"],
                    "resume_args": ["--resume", "{session_id}", "--ask", "{prompt}"],
                },
            },
        }),
        encoding="utf-8",
    )
    cfg2 = agent_mod.load_config()
    assert cfg2["default"] == "my-bot"
    assert "codex" not in cfg2["agents"]
    assert cfg2["agents"]["agy"]["model"] == "gemini-pro"
    assert cfg2["agents"]["my-bot"]["available"] is True

    # Invalid JSON does not crash and reports config_error
    cfg_file.write_text("{not valid json", encoding="utf-8")
    cfg3 = agent_mod.load_config()
    assert cfg3["config_error"] is not None
    assert cfg3["default"] == "agy"


def test_agent_command_and_stream_parsers():
    agy_prof = {"name": "agy", "kind": "agy", "command": "agy", "args": ["--dangerously-skip-permissions"], "model": "fast"}
    argv, stdin = agent_mod.build_command(agy_prof, "hello", session_id="conv-123")
    assert stdin is None
    assert "-p" in argv and "hello" in argv and "-r" in argv and "conv-123" in argv and "--model" in argv and "fast" in argv

    claude_prof = {"name": "claude", "kind": "claude", "command": "claude", "args": ["--permission-mode", "acceptEdits"]}
    argv_c, _ = agent_mod.build_command(claude_prof, "hi", session_id="sess-9")
    assert "--resume" in argv_c and "sess-9" in argv_c and "--output-format" in argv_c

    codex_prof = {"name": "codex", "kind": "codex", "command": "codex", "args": ["--full-auto"]}
    argv_x1, _ = agent_mod.build_command(codex_prof, "do x")
    assert argv_x1[1:3] == ["exec", "--json"] and argv_x1[-1] == "do x"
    argv_x2, _ = agent_mod.build_command(codex_prof, "do y", session_id="thr-7")
    assert argv_x2[1:5] == ["exec", "resume", "thr-7", "--json"]

    # Stream parsing
    assert agent_mod.parse_stream_line("agy", json.dumps({"event": "init", "conversation_id": "c1"})) == {"event": "init", "session_id": "c1"}
    assert agent_mod.parse_stream_line(
        "agy",
        json.dumps({"event": "step_update", "step_update": {"conversation_id": "c1", "step_type": "agent_response", "text_delta": "Done!"}}),
    ) == {"event": "step_update", "session_id": "c1", "text_delta": "Done!", "activity": ""}
    assert agent_mod.parse_stream_line(
        "agy",
        json.dumps({"event": "step_update", "step_update": {"step_type": "run_command"}}),
    )["activity"] == "Running run command…"
    assert "API" in agent_mod.parse_stream_line(
        "agy",
        json.dumps({"event": "step_update", "step_update": {"step_type": "error_message", "error": "HTTP 503"}}),
    )["activity"]
    assert agent_mod.parse_stream_line(
        "claude",
        json.dumps({"type": "result", "session_id": "s1", "result": "All set", "is_error": False}),
    ) == {"done": True, "session_id": "s1", "final_text": "All set", "activity": ""}
    assert agent_mod.parse_stream_line(
        "codex",
        json.dumps({"type": "thread.started", "thread_id": "t1"}),
    ) == {"session_id": "t1"}

    # Direct livedeck-ops block extraction
    extracted = agent_mod.extract_livedeck_ops(
        '```livedeck-ops\n{"ops":[{"op":"set_theme","theme":{"page_number_format":"{i}/{n}"}}],"reply":"Updated page numbers."}\n```'
    )
    assert extracted == ([{"op": "set_theme", "theme": {"page_number_format": "{i}/{n}"}}], "Updated page numbers.")


def _write_fake_agy(script_path: Path, log_path: Path) -> Path:
    """Create an executable fake `agy` script that logs args, runs a live `livedeck op`, and streams agy NDJSON."""
    src_dir = Path(__file__).resolve().parents[1] / "src"
    code = f"""#!{sys.executable}
import json, os, subprocess, sys, time

argv = sys.argv[1:]
prompt = ""
resume = None
for i, tok in enumerate(argv):
    if tok == "-p" and i + 1 < len(argv):
        prompt = argv[i + 1]
    elif tok == "-r" and i + 1 < len(argv):
        resume = argv[i + 1]

with open({str(log_path)!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"resume": resume, "prompt": prompt, "deck": os.environ.get("LIVEDECK_DECK")}}) + "\\n")

if "SLEEP_FOREVER" in prompt:
    print(json.dumps({{"event": "init", "conversation_id": "conv-slow"}}), flush=True)
    time.sleep(30)
    sys.exit(0)

cid = resume or "conv-fake-42"
print(json.dumps({{"event": "init", "conversation_id": cid}}), flush=True)
print(json.dumps({{"event": "step_update", "step_update": {{"conversation_id": cid, "step_type": "run_command"}}}}), flush=True)

if "RENAME_TITLE" in prompt:
    deck = os.environ["LIVEDECK_DECK"]
    env = dict(os.environ)
    env["PYTHONPATH"] = {str(src_dir)!r}
    op_json = json.dumps({{"op": "set_text", "at": "title/title", "text": "Edited By Agent", "expect": "Original Title"}})
    res = subprocess.run([{sys.executable!r}, "-m", "livedeck", "op", deck, op_json], capture_output=True, text=True, env=env)
    assert res.returncode == 0, res.stderr + res.stdout
    reply = "Updated the slide title to 'Edited By Agent'."
else:
    reply = f"Resumed {{cid}}."

print(json.dumps({{"event": "step_update", "step_update": {{"conversation_id": cid, "step_type": "agent_response", "text_delta": reply}}}}), flush=True)
print(json.dumps({{"event": "result", "result": {{"conversation_id": cid, "status": "SUCCESS", "response": reply}}}}), flush=True)
"""
    script_path.write_text(code, encoding="utf-8")
    script_path.chmod(script_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return script_path


def test_agent_chat_live_edit_resume_cancel_and_undo(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIVEDECK_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIVEDECK_TRUST_FILE", str(tmp_path / "trusted.json"))

    log_path = tmp_path / "agy_calls.jsonl"
    fake_agy = _write_fake_agy(tmp_path / "fake_agy.py", log_path)
    cfg_file = tmp_path / "agent.json"
    cfg_file.write_text(
        json.dumps({
            "default": "agy",
            "agents": {
                "agy": {"kind": "agy", "label": "Fake Agy", "command": str(fake_agy), "args": ["--dangerously-skip-permissions"], "warm_stream": False},
            },
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("LIVEDECK_AGENT_CONFIG", str(cfg_file))

    deck_html = tmp_path / "talk.html"
    create_starter_html(deck_html, title="Original Title")

    with Background(deck_html, port=8973, register=True) as bg:
        # Select title element on slide 1 so context carries selection
        bg.session.page_stream("T1", True)
        bg.session.set_state({"slide": "title", "step": 1, "selection": "title", "tab": "T1", "ago": 0})

        st, cfg = _http(bg.base, "/api/agent/config")
        assert st == 200 and cfg["default"] == "agy" and cfg["agents"][0]["available"] is True

        # Turn 1: agent edits the live deck via `livedeck op`
        st, resp = _http(bg.base, "/api/agent/send", {"prompt": "RENAME_TITLE please"})
        assert st == 200 and resp["ok"] is True

        done = _wait_for(lambda: not _http(bg.base, "/api/agent/state")[1]["running"], timeout=15.0)
        assert done
        _, astate = _http(bg.base, "/api/agent/state")
        assert astate["sessions"]["agy"] == "conv-fake-42"
        assert astate["messages"][-1]["status"] == "done"
        assert "Edited By Agent" in astate["messages"][-1]["text"]

        # Verify the live editor deck updated immediately and is undoable!
        assert bg.session.deck.plain()["slides"][0]["title"] == "Edited By Agent"
        assert bg.session.dirty is True
        st_u, _ = _http(bg.base, "/api/undo", {})
        assert st_u == 200
        assert bg.session.deck.plain()["slides"][0]["title"] == "Original Title"

        # Turn 2: resumes conversation_id conv-fake-42
        st2, _ = _http(bg.base, "/api/agent/send", {"prompt": "follow up"})
        assert st2 == 200
        assert _wait_for(lambda: not _http(bg.base, "/api/agent/state")[1]["running"], timeout=15.0)
        calls = [json.loads(ln) for ln in log_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        assert len(calls) == 2
        assert calls[0]["resume"] is None and '"id":"title"' in calls[0]["prompt"]
        assert calls[1]["resume"] == "conv-fake-42"

        # Turn 3: cancel stops a slow agent cleanly
        st3, _ = _http(bg.base, "/api/agent/send", {"prompt": "SLEEP_FOREVER"})
        assert st3 == 200
        assert _wait_for(lambda: _http(bg.base, "/api/agent/state")[1]["running"], timeout=5.0)
        st_c, res_c = _http(bg.base, "/api/agent/cancel", {})
        assert st_c == 200 and res_c["cancelled"] is True
        assert _wait_for(lambda: not _http(bg.base, "/api/agent/state")[1]["running"], timeout=5.0)
        assert _http(bg.base, "/api/agent/state")[1]["messages"][-1]["status"] == "cancelled"

        # Reset clears history and sessions
        st_r, res_r = _http(bg.base, "/api/agent/reset", {})
        assert st_r == 200 and res_r["reset"] is True
        _, cleared = _http(bg.base, "/api/agent/state")
        assert cleared["messages"] == [] and cleared["sessions"] == {}


def test_agent_chat_panel_ui_in_browser(chromium, tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIVEDECK_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIVEDECK_TRUST_FILE", str(tmp_path / "trusted.json"))

    log_path = tmp_path / "agy_ui.jsonl"
    fake_agy = _write_fake_agy(tmp_path / "fake_agy_ui.py", log_path)
    cfg_file = tmp_path / "agent.json"
    cfg_file.write_text(
        json.dumps({
            "default": "agy",
            "agents": {
                "agy": {"kind": "agy", "label": "Fake Agy", "command": str(fake_agy), "args": [], "warm_stream": False},
            },
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("LIVEDECK_AGENT_CONFIG", str(cfg_file))

    deck_html = tmp_path / "ui_talk.html"
    create_starter_html(deck_html, title="Original Title")

    with Background(deck_html, port=8974, register=True) as bg:
        page = chromium.new_page(viewport={"width": 1440, "height": 900})
        page_errors: list[str] = []
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        try:
            page.goto(bg.base + "/", wait_until="networkidle")

            # Panel starts hidden; clicking Agent button opens it
            assert page.locator("#agent-panel").is_hidden()
            page.locator("#agent-btn").click()
            assert page.locator("#agent-panel").is_visible()

            # Click the title on stage so the chat selection chip updates
            page.locator('#stage .el[data-el="title"]').click()
            page.locator("#agent-sel", has_text="title").wait_for(timeout=5000)

            # Send a prompt that edits the live title slide
            page.locator("#agent-input").fill("RENAME_TITLE")
            page.locator("#agent-send").click()

            # Wait for assistant reply and live stage update
            page.locator(".msg-asst .msg-body", has_text="Edited By Agent").wait_for(timeout=15000)
            page.locator('#stage .el[data-el="title"] .txt', has_text="Edited By Agent").wait_for(timeout=15000)
            assert page_errors == [], f"JS page errors: {page_errors}"
        finally:
            page.close()


def test_set_theme_page_number_format_and_wildcard_set_style(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIVEDECK_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIVEDECK_TRUST_FILE", str(tmp_path / "trusted.json"))

    deck_html = tmp_path / "theme_test.html"
    create_starter_html(deck_html, title="Theme Test")
    with Background(deck_html, port=8975) as bg:
        # 1. set_theme changes page_number_format to i/N across all numbered slides and undoes cleanly
        st, res = _http(bg.base, "/api/op", {"op": "set_theme", "theme": {"page_number_format": "{i}/{n}"}})
        assert st == 200 and res["ok"] is True
        nums = [e["text"] for s in bg.session.deck.resolved()["slides"] for e in s["elements"] if e["id"] == "number"]
        assert nums == ["2/2"]

        st_u, _ = _http(bg.base, "/api/undo", {})
        assert st_u == 200
        nums_after_undo = [e["text"] for s in bg.session.deck.resolved()["slides"] for e in s["elements"] if e["id"] == "number"]
        assert nums_after_undo == ["2"]

        # 2. Wildcard set_style styles all text elements on a slide in 1 op
        st2, res2 = _http(bg.base, "/api/op", {"op": "set_style", "at": "first/*", "style": {"family": "mono"}})
        assert st2 == 200 and res2["ok"] is True
        slide_first = bg.session.deck.resolved()["slides"][1]
        text_els = [e for e in slide_first["elements"] if e["kind"] == "text" and e["id"] != "number"]
        assert text_els and all(e["style"]["family"] == "mono" for e in text_els)


def test_direct_livedeck_ops_fast_path(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIVEDECK_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIVEDECK_TRUST_FILE", str(tmp_path / "trusted.json"))

    script = tmp_path / "fast_ops_cli.py"
    script.write_text(
        f"""#!{sys.executable}
import json
reply_block = '```livedeck-ops\\n' + json.dumps({{"ops": [{{"op": "set_theme", "theme": {{"page_number_format": "{{i}}/{{n}}"}}}}], "reply": "Changed page numbers to i/N."}}) + '\\n```'
print(json.dumps({{"event": "init", "conversation_id": "conv-fast"}}), flush=True)
print(json.dumps({{"event": "step_update", "step_update": {{"conversation_id": "conv-fast", "step_type": "agent_response", "text_delta": reply_block}}}}), flush=True)
print(json.dumps({{"event": "result", "result": {{"conversation_id": "conv-fast", "status": "SUCCESS", "response": reply_block}}}}), flush=True)
""",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    cfg_file = tmp_path / "agent.json"
    cfg_file.write_text(
        json.dumps({"default": "agy", "agents": {"agy": {"kind": "agy", "command": str(script), "args": [], "warm_stream": False}}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("LIVEDECK_AGENT_CONFIG", str(cfg_file))

    deck_html = tmp_path / "fast.html"
    create_starter_html(deck_html, title="Fast Deck")
    with Background(deck_html, port=8976) as bg:
        st, _ = _http(bg.base, "/api/agent/send", {"prompt": "change page numbers to i/N"})
        assert st == 200
        assert _wait_for(lambda: not _http(bg.base, "/api/agent/state")[1]["running"], timeout=10.0)
        _, astate = _http(bg.base, "/api/agent/state")
        assert astate["messages"][-1]["status"] == "done"
        assert astate["messages"][-1]["text"] == "Changed page numbers to i/N."
        nums = [e["text"] for s in bg.session.deck.resolved()["slides"] for e in s["elements"] if e["id"] == "number"]
        assert nums == ["2/2"]


def test_free_page_number_move_hide_progress_dots_and_custom_html(chromium, tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIVEDECK_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIVEDECK_TRUST_FILE", str(tmp_path / "trusted.json"))

    deck_html = tmp_path / "pn_free.html"
    create_starter_html(deck_html, title="Free Numbers")

    with Background(deck_html, port=8977) as bg:
        # 1. Move page number on a single slide via set_box (no longer refused!)
        st, res = _http(bg.base, "/api/op", {"op": "set_box", "at": "first/number", "box": [430, 516, 100, 18]})
        assert st == 200 and res["ok"] is True
        num_el = next(e for e in bg.session.deck.resolved()["slides"][1]["elements"] if e["id"] == "number")
        assert num_el["box"] == [430.0, 516.0, 100.0, 18.0] and num_el["pinned"] is True

        # 2. Hide page number on a single slide via remove_element, then undo
        st, _ = _http(bg.base, "/api/op", {"op": "remove_element", "at": "first/number"})
        assert st == 200
        assert all(e["id"] != "number" for e in bg.session.deck.resolved()["slides"][1]["elements"])
        _http(bg.base, "/api/undo", {})
        assert any(e["id"] == "number" for e in bg.session.deck.resolved()["slides"][1]["elements"])

        # 3. Switch to left-to-right progress bar deck-wide via set_theme
        st, _ = _http(bg.base, "/api/op", [
            {"op": "reset_box", "at": "first/number"},
            {"op": "set_theme", "theme": {"page_number_style": "progress", "boxes": {"number": [0, 535, 960, 5]}, "page_number_color": "#0b7285"}},
        ])
        assert st == 200
        bar_el = next(e for e in bg.session.deck.resolved()["slides"][1]["elements"] if e["id"] == "number")
        assert bar_el["kind"] == "progress" and bar_el["variant"] == "bar" and bar_el["progress"] == 1.0
        assert bar_el["box"] == [0.0, 535.0, 960.0, 5.0]

        # Verify renders cleanly in browser and can be selected & switched to dots in Inspector
        page = chromium.new_page(viewport={"width": 1440, "height": 900})
        try:
            page.goto(bg.base + "/", wait_until="networkidle")
            page.locator("#thumbs .thumb").nth(1).click()
            page.locator('#stage .el-progress.is-bar[data-el="number"] .progress-fill').wait_for(timeout=5000)
            page.locator('#stage .el[data-el="number"]').click(force=True)
            page.locator("#ins-pn-style").select_option("dots")
            page.locator('#stage .el-progress.is-dots[data-el="number"] .progress-dot').first.wait_for(timeout=5000)
        finally:
            page.close()

        # 4. Hide across whole deck via set_theme page_numbers: false
        st, _ = _http(bg.base, "/api/op", {"op": "set_theme", "theme": {"page_numbers": False}})
        assert st == 200
        assert all(e["id"] != "number" for s in bg.session.deck.resolved()["slides"] for e in s["elements"])

        # 5. Custom HTML page number design works and is included in trust digest
        from livedeck import trust
        st, _ = _http(bg.base, "/api/op", {"op": "set_theme", "theme": {
            "page_numbers": True,
            "page_number_style": "html",
            "page_number_html": "<div class='pill'>{i} / {n} ({pct}%)</div>",
            "page_number_css": ".pill { font-size: 12pt; }",
        }})
        assert st == 200
        html_el = next(e for e in bg.session.deck.resolved()["slides"][1]["elements"] if e["id"] == "number")
        assert html_el["kind"] == "html" and "2 / 2 (100%)" in html_el["html"]
        assert trust.scripts_digest(bg.session.deck) is not None
