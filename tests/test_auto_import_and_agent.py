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

from liv import agent as agent_mod
from liv import htmldoc, importer
from liv.server import Background, create_starter_html


def _http(base: str, path: str, body: dict | None = None, timeout: float = 15.0) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"X-Liv": "1"}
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
    """Write a minimal standalone multi-slide JS presentation (no liv markers)."""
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
def test_has_liv_marker(tmp_path: Path):
    native = tmp_path / "native.html"
    create_starter_html(native, title="Native")
    assert htmldoc.has_liv_marker(native) is True

    broken_native = tmp_path / "broken.html"
    broken_native.write_text('<html><script id="liv-doc" type="application/json">{bad</script></html>', encoding="utf-8")
    assert htmldoc.has_liv_marker(broken_native) is True
    assert htmldoc.is_liv_html(broken_native) is False

    foreign = tmp_path / "foreign.html"
    foreign.write_text("<!doctype html><html><body><h1>Hello</h1></body></html>", encoding="utf-8")
    assert htmldoc.has_liv_marker(foreign) is False


def test_sibling_liv_html_path_strips_standalone_and_avoids_collisions(tmp_path: Path):
    src = tmp_path / "Making_slides.v12b.standalone.html"
    src.write_text("<html></html>", encoding="utf-8")
    p1 = importer.sibling_liv_html_path(src)
    assert p1 == tmp_path / "Making_slides.v12b.liv.html"

    p1.write_text("taken", encoding="utf-8")
    p2 = importer.sibling_liv_html_path(src)
    assert p2 == tmp_path / "Making_slides.v12b.liv-2.html"

    p2.write_text("taken", encoding="utf-8")
    p3 = importer.sibling_liv_html_path(src)
    assert p3 == tmp_path / "Making_slides.v12b.liv-3.html"

    plain = tmp_path / "my-talk.html"
    plain.write_text("<html></html>", encoding="utf-8")
    assert importer.sibling_liv_html_path(plain) == tmp_path / "my-talk.liv.html"


def test_auto_import_on_open_creates_sibling_and_switches_live_session(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIV_TRUST_FILE", str(tmp_path / "trusted.json"))

    foreign = _make_foreign_deck_html(
        tmp_path / "demo.v1.standalone.html",
        [
            ("First slide headline", "Body copy on slide one."),
            ("Second slide headline", "Body copy on slide two."),
            ("Third slide headline", "Body copy on slide three."),
        ],
    )
    expected_out = tmp_path / "demo.v1.liv.html"

    with Background(foreign, port=8971, register=True, auto_import=True) as bg:
        done = _wait_for(lambda: bg.session.importing is None and bg.session.deck is not None, timeout=30.0)
        assert done, f"auto-import did not finish; error={bg.session.error!r}"
        assert bg.session.error is None
        assert expected_out.is_file()
        assert htmldoc.is_liv_html(expected_out)
        assert bg.session.path.resolve() == expected_out.resolve()
        assert len(bg.session.deck.plain()["slides"]) == 3

        # Verify live session serves the newly imported file and accepts ops
        st, payload = _http(bg.base, "/api/deck")
        assert st == 200
        assert payload["filename"] == expected_out.name
        assert payload["importing"] is None
        assert len(payload["deck"]["slides"]) == 3


def test_auto_import_via_api_open_and_rejects_single_slide_non_deck(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIV_TRUST_FILE", str(tmp_path / "trusted.json"))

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
        assert not (tmp_path / "compare.liv.html").exists()

        # 2. Opening an eligible multi-slide HTML deck via /api/open imports and switches directly into it
        st2, res2 = _http(bg.base, "/api/open", {"path": str(foreign_deck), "discard": True})
        assert st2 == 200 and res2.get("importing") is True
        switched = _wait_for(
            lambda: bg.session.importing is None and bg.session.path.name == "slides.liv.html",
            timeout=30.0,
        )
        assert switched, f"did not switch; error={bg.session.error!r}"
        assert (tmp_path / "slides.liv.html").is_file()
        assert len(bg.session.deck.plain()["slides"]) == 2


# ------------------------------------------------------------------------------------ Feature 2: Agent harness ---
def test_agent_config_defaults_and_overrides(tmp_path: Path, monkeypatch):
    cfg_file = tmp_path / "agent.json"
    monkeypatch.setenv("LIV_AGENT_CONFIG", str(cfg_file))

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

    # Direct liv-ops block extraction
    extracted = agent_mod.extract_liv_ops(
        '```liv-ops\n{"ops":[{"op":"set_theme","theme":{"page_number_format":"{i}/{n}"}}],"reply":"Updated page numbers."}\n```'
    )
    assert extracted == ([{"op": "set_theme", "theme": {"page_number_format": "{i}/{n}"}}], "Updated page numbers.")


def _write_fake_agy(script_path: Path, log_path: Path) -> Path:
    """Create an executable fake `agy` script that logs args, runs a live `liv op`, and streams agy NDJSON."""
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
    fh.write(json.dumps({{"resume": resume, "prompt": prompt, "deck": os.environ.get("LIV_DECK")}}) + "\\n")

if "SLEEP_FOREVER" in prompt:
    print(json.dumps({{"event": "init", "conversation_id": "conv-slow"}}), flush=True)
    time.sleep(30)
    sys.exit(0)

cid = resume or "conv-fake-42"
print(json.dumps({{"event": "init", "conversation_id": cid}}), flush=True)
print(json.dumps({{"event": "step_update", "step_update": {{"conversation_id": cid, "step_type": "run_command"}}}}), flush=True)

if "RENAME_TITLE" in prompt:
    deck = os.environ["LIV_DECK"]
    env = dict(os.environ)
    env["PYTHONPATH"] = {str(src_dir)!r}
    op_json = json.dumps({{"op": "set_text", "at": "title/title", "text": "Edited By Agent", "expect": "Original Title"}})
    res = subprocess.run([{sys.executable!r}, "-m", "liv", "op", deck, op_json], capture_output=True, text=True, env=env)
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
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIV_TRUST_FILE", str(tmp_path / "trusted.json"))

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
    monkeypatch.setenv("LIV_AGENT_CONFIG", str(cfg_file))

    deck_html = tmp_path / "talk.html"
    create_starter_html(deck_html, title="Original Title")

    with Background(deck_html, port=8973, register=True) as bg:
        # Select title element on slide 1 so context carries selection
        bg.session.page_stream("T1", True)
        bg.session.set_state({"slide": "title", "step": 1, "selection": "title", "tab": "T1", "ago": 0})

        st, cfg = _http(bg.base, "/api/agent/config")
        assert st == 200 and cfg["default"] == "agy" and cfg["agents"][0]["available"] is True

        # Turn 1: agent edits the live deck via `liv op`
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
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIV_TRUST_FILE", str(tmp_path / "trusted.json"))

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
    monkeypatch.setenv("LIV_AGENT_CONFIG", str(cfg_file))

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
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIV_TRUST_FILE", str(tmp_path / "trusted.json"))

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


def test_direct_liv_ops_fast_path(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIV_TRUST_FILE", str(tmp_path / "trusted.json"))

    script = tmp_path / "fast_ops_cli.py"
    script.write_text(
        f"""#!{sys.executable}
import json
reply_block = '```liv-ops\\n' + json.dumps({{"ops": [{{"op": "set_theme", "theme": {{"page_number_format": "{{i}}/{{n}}"}}}}], "reply": "Changed page numbers to i/N."}}) + '\\n```'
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
    monkeypatch.setenv("LIV_AGENT_CONFIG", str(cfg_file))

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
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIV_TRUST_FILE", str(tmp_path / "trusted.json"))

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
        from liv import trust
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


# ------------------------------------------------------------------------------- Feature 3: model and effort ---
AGY_LISTING = (
    "gemini-4-neon-low\tGemini 4 Neon (Low)\ngemini-4-neon-high\tGemini 4 Neon (High)\n"
    "gemini-pro-orchestrator\tOrchestrator (Carbon)\n"
    "claude-opus-5-5-low\tClaude Opus 5.5 (Low)\nclaude-opus-5-5-high\tClaude Opus 5.5 (High)\n"
    "claude-sonnet-5-5-low\tClaude Sonnet 5.5 (Low)\nclaude-sonnet-5-5-medium\tClaude Sonnet 5.5 (Medium)\n"
    "claude-sonnet-5-5-high\tClaude Sonnet 5.5 (High)\n"
)
CODEX_CATALOG = json.dumps({"models": [
    {"slug": "gpt-a", "display_name": "GPT-A", "visibility": "list",
     "supported_reasoning_levels": [{"effort": e} for e in ("low", "medium", "high", "ultra")]},
    {"slug": "gpt-b", "display_name": "GPT-B", "visibility": "list",
     "supported_reasoning_levels": [{"effort": e} for e in ("low", "medium", "high")]},
    {"slug": "gpt-hidden", "display_name": "Hidden", "visibility": "hide", "supported_reasoning_levels": []},
]})


def _write_fake_agy_models(script_path: Path, log_path: Path) -> Path:
    """A fake `agy` that answers `agy models`, one-shot `-p` turns and the warm stream-json worker, logging argv."""
    code = f"""#!{sys.executable}
import json, sys
argv = sys.argv[1:]
with open({str(log_path)!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"argv": argv}}) + "\\n")
if argv[:1] == ["models"]:
    sys.stdout.write({AGY_LISTING!r})
    sys.exit(0)
def opt(flag):
    return argv[argv.index(flag) + 1] if flag in argv and argv.index(flag) + 1 < len(argv) else None
model, resume = opt("--model"), opt("-r")
cid = resume or "conv-m1"
def turn(reply):
    print(json.dumps({{"event": "step_update", "step_update": {{"conversation_id": cid, "step_type": "agent_response", "text_delta": reply}}}}), flush=True)
    print(json.dumps({{"event": "result", "result": {{"conversation_id": cid, "status": "SUCCESS", "response": reply}}}}), flush=True)
print(json.dumps({{"event": "init", "conversation_id": cid, "init": {{"model": model}}}}), flush=True)
if "--input-format" in argv:
    for line in sys.stdin:
        if line.strip():
            turn(f"warm {{model}} resumed={{resume}}")
    sys.exit(0)
turn(f"ran {{model}}")
"""
    script_path.write_text(code, encoding="utf-8")
    script_path.chmod(script_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return script_path


def test_model_catalog_parsers_and_selection_argv(monkeypatch):
    fams = {f["id"]: f for f in agent_mod.parse_agy_models(AGY_LISTING + "garbage line\n{\"event\": 1}\n")}
    assert list(fams) == ["gemini-4-neon", "gemini-pro-orchestrator", "claude-opus-5-5", "claude-sonnet-5-5"]
    assert fams["claude-sonnet-5-5"]["efforts"] == ["low", "medium", "high"]
    assert fams["claude-sonnet-5-5"]["label"] == "Claude Sonnet 5.5"
    assert fams["gemini-pro-orchestrator"]["efforts"] == [] and fams["gemini-pro-orchestrator"]["plain"] is True
    codex_models = agent_mod.parse_codex_models(CODEX_CATALOG)
    assert [m["id"] for m in codex_models] == ["gpt-a", "gpt-b"]
    assert agent_mod.parse_codex_models("not json") == []

    agy = {**agent_mod.BUILTIN_AGENTS["agy"], "name": "agy"}
    claude = {**agent_mod.BUILTIN_AGENTS["claude"], "name": "claude"}
    codex = {**agent_mod.BUILTIN_AGENTS["codex"], "name": "codex"}
    agy_cat = {"models": agent_mod.parse_agy_models(AGY_LISTING), "complete": True}
    codex_cat = {"models": codex_models, "complete": True}
    claude_cat = agent_mod.model_catalog(claude)
    assert [m["id"] for m in claude_cat["models"]] == ["sonnet", "opus", "haiku", "fable"]

    # Default adds nothing: the command is the one the profile alone builds
    for prof, cat in ((agy, agy_cat), (claude, claude_cat), (codex, codex_cat)):
        assert agent_mod.effective_profile(prof, None, None, cat) is prof
        assert agent_mod.build_command(agent_mod.effective_profile(prof, "", "", cat), "hi") == agent_mod.build_command(prof, "hi")
    assert agent_mod.build_warm_agy_command(agy)[-4:] == ["--model", "claude-sonnet-5-5-low", "--dangerously-skip-permissions", "--disable-slash-commands"]

    # agy: the level goes into the id agy lists for it, never as a conflicting --effort
    def agy_argv(model, effort):
        argv, _ = agent_mod.build_command(agent_mod.effective_profile(agy, model, effort, agy_cat), "hi")
        return argv
    a = agy_argv(None, "high")                              # Default model (claude-sonnet-5-5-low) at high
    assert a[a.index("--model") + 1] == "claude-sonnet-5-5-high" and "--effort" not in a
    a = agy_argv("claude-opus-5-5", "low")
    assert a[a.index("--model") + 1] == "claude-opus-5-5-low" and "--effort" not in a
    a = agy_argv("claude-opus-5-5", None)                   # Default effort: the bare family id
    assert a[a.index("--model") + 1] == "claude-opus-5-5" and "--effort" not in a
    a = agy_argv("claude-opus-5-5-high", None)              # a full listed id names its family and level
    assert a[a.index("--model") + 1] == "claude-opus-5-5-high"
    assert agy_argv("gemini-pro-orchestrator", None)[-3] == "gemini-pro-orchestrator"
    with pytest.raises(ValueError, match="takes no effort"):
        agy_argv("gemini-pro-orchestrator", "high")
    with pytest.raises(ValueError, match="does not take effort 'max'"):
        agy_argv("claude-opus-5-5", "max")
    with pytest.raises(ValueError, match="does not offer model"):
        agy_argv("bogus-model", None)
    with pytest.raises(ValueError, match="invalid model"):
        agy_argv("--dangerously-skip-permissions", None)
    warm = agent_mod.build_warm_agy_command(agent_mod.effective_profile(agy, None, "medium", agy_cat), resume="conv-9")
    assert warm[warm.index("-r") + 1] == "conv-9" and warm[warm.index("--model") + 1] == "claude-sonnet-5-5-medium"

    # claude: --model alias and --effort; an unknown level is refused (the CLI would warn and use its default)
    e = agent_mod.effective_profile(claude, "opus", "max", claude_cat)
    argv, _ = agent_mod.build_command(e, "hi", session_id="s-1")
    assert argv[argv.index("--model") + 1] == "opus" and argv[argv.index("--effort") + 1] == "max"
    assert argv[argv.index("--resume") + 1] == "s-1"
    with pytest.raises(ValueError, match="does not take effort 'ultra'"):
        agent_mod.effective_profile(claude, "haiku", "ultra", claude_cat)
    monkeypatch.setenv("CLAUDE_CODE_EFFORT_LEVEL", "low")   # it outranks --effort, so a chosen level drops it
    runner = agent_mod.AgentRunner(lambda: None)
    ctx = {"target": "/tmp/x.html", "server_url": None}
    assert "CLAUDE_CODE_EFFORT_LEVEL" not in runner._make_env(e, ctx)
    assert runner._make_env(claude, ctx)["CLAUDE_CODE_EFFORT_LEVEL"] == "low"

    # codex: -m and -c model_reasoning_effort, checked against the model's own levels (codex runs others silently)
    argv, _ = agent_mod.build_command(agent_mod.effective_profile(codex, "gpt-a", "ultra", codex_cat), "do x", session_id="thr-1")
    assert argv[1:5] == ["exec", "resume", "thr-1", "--json"]
    assert argv[argv.index("-m") + 1] == "gpt-a" and 'model_reasoning_effort="ultra"' in argv and argv[-1] == "do x"
    assert "--full-auto" not in argv and 'sandbox_mode="workspace-write"' in argv and "--skip-git-repo-check" in argv
    assert not any("network_access" in a for a in argv)
    with pytest.raises(ValueError, match="does not take effort 'ultra'"):
        agent_mod.effective_profile(codex, "gpt-b", "ultra", codex_cat)
    assert agent_mod.selection_options(codex, codex_cat)["default_efforts"] == ["low", "medium", "high"]

    # a custom CLI takes no model or effort from the panel
    custom = {"name": "bot", "kind": "custom", "command": "bot", "args": []}
    assert agent_mod.selection_options(custom, agent_mod.model_catalog(custom))["supports_selection"] is False
    with pytest.raises(ValueError, match="custom CLI"):
        agent_mod.effective_profile(custom, "x", None, {"models": []})

    # the model the CLI reports it runs
    assert agent_mod.parse_stream_line("claude", json.dumps({"type": "system", "subtype": "init", "session_id": "s", "model": "claude-opus-5-5"}))["model"] == "claude-opus-5-5"
    assert agent_mod.parse_stream_line("agy", json.dumps({"event": "init", "conversation_id": "c", "init": {"model": "claude-opus-5-5-high"}}))["model"] == "claude-opus-5-5-high"
    two = [agent_mod.parse_stream_line("codex", json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": t}}))
           for t in ("I'll check the outline.", "2")]
    assert "".join(d["text_delta"] for d in two).strip() == "I'll check the outline.\n\n2"
    retry = agent_mod.parse_stream_line("codex", json.dumps({"type": "error", "message": "Reconnecting... 2/5 (503)"}))
    assert "error" not in retry and retry["activity"].startswith("Reconnecting")


def test_agent_model_effort_choice_persists_and_reaches_cli(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIV_TRUST_FILE", str(tmp_path / "trusted.json"))
    log_path = tmp_path / "agy_models.jsonl"
    fake = _write_fake_agy_models(tmp_path / "fake_agy_models.py", log_path)
    cfg_file = tmp_path / "agent.json"
    cfg_file.write_text(json.dumps({"default": "agy", "agents": {
        "agy": {"kind": "agy", "label": "Fake Agy", "command": str(fake), "args": [], "warm_stream": False}}}), encoding="utf-8")
    monkeypatch.setenv("LIV_AGENT_CONFIG", str(cfg_file))
    calls = lambda: [json.loads(ln)["argv"] for ln in log_path.read_text(encoding="utf-8").splitlines() if ln.strip()]  # noqa: E731
    deck_html = tmp_path / "models.html"
    create_starter_html(deck_html, title="Model Deck")

    with Background(deck_html, port=8977) as bg:
        st, cfg = _http(bg.base, "/api/agent/config")      # the config never asks the CLI
        agy_entry = cfg["agents"][0]
        assert st == 200 and agy_entry["supports_selection"] is True and agy_entry["models_complete"] is False
        assert agy_entry["default_model_label"] == "claude-sonnet-5-5-low" and agy_entry["default_effort_label"] == "low"
        assert not log_path.exists()

        st, info = _http(bg.base, "/api/agent/models?agent=agy")
        assert st == 200 and info["models_source"] == "agy models"
        assert [m["id"] for m in info["models"]][:2] == ["gemini-4-neon", "gemini-pro-orchestrator"]
        _http(bg.base, "/api/agent/models?agent=agy")      # cached: asked once
        assert calls() == [["models"]]

        st, bad = _http(bg.base, "/api/agent/choose", {"agent": "agy", "model": "claude-opus-5-5", "effort": "max"})
        assert st == 400 and "does not take effort 'max'" in bad["error"]
        st, ok = _http(bg.base, "/api/agent/choose", {"agent": "agy", "model": "claude-opus-5-5", "effort": "high"})
        assert st == 200 and ok["choice"] == {"model": "claude-opus-5-5", "effort": "high"}
        assert ok["cli"] == {"model": "claude-opus-5-5-high", "effort": None}
        stored = json.loads((tmp_path / "cache" / "agent-choice.json").read_text(encoding="utf-8"))
        assert stored == {"agent": "agy", "agents": {"agy": {"model": "claude-opus-5-5", "effort": "high"}}}

        st, _ = _http(bg.base, "/api/agent/send", {"prompt": "hello"})   # the stored choice applies
        assert st == 200
        assert _wait_for(lambda: not _http(bg.base, "/api/agent/state")[1]["running"], timeout=10.0)
        msg = _http(bg.base, "/api/agent/state")[1]["messages"][-1]
        assert msg["status"] == "done" and msg["text"] == "ran claude-opus-5-5-high"
        assert (msg["model"], msg["effort"], msg["args_model"], msg["cli_model"]) == ("claude-opus-5-5", "high", "claude-opus-5-5-high", "claude-opus-5-5-high")
        assert msg["first_output_s"] is not None
        argv = calls()[-1]
        assert argv[argv.index("--model") + 1] == "claude-opus-5-5-high" and "--effort" not in argv

        # send with an explicit Default goes back to the profile's own model and stores that
        st, _ = _http(bg.base, "/api/agent/send", {"prompt": "again", "model": None, "effort": None})
        assert st == 200
        assert _wait_for(lambda: not _http(bg.base, "/api/agent/state")[1]["running"], timeout=10.0)
        argv = calls()[-1]
        assert argv[argv.index("--model") + 1] == "claude-sonnet-5-5-low" and argv[argv.index("-r") + 1] == "conv-m1"
        assert _http(bg.base, "/api/agent/state")[1]["messages"][-1]["model"] is None

        st, bad = _http(bg.base, "/api/agent/send", {"prompt": "x", "effort": "bogus"})
        assert st == 400 and "bogus" in bad["error"]
        n = len(calls())
        assert _http(bg.base, "/api/agent/state")[1]["running"] is False and len(calls()) == n

    # a new server (the editor opened again) reads the stored choice
    _http_runner = agent_mod.AgentRunner(lambda: None)
    assert _http_runner.choice_for("agy") == {"model": None, "effort": None} and _http_runner.active_agent == "agy"
    agent_mod.save_choices({"agent": "agy", "agents": {"agy": {"model": "claude-sonnet-5-5", "effort": "medium"}}})
    assert agent_mod.AgentRunner(lambda: None).choice_for("agy") == {"model": "claude-sonnet-5-5", "effort": "medium"}


def test_warm_agy_restarts_with_new_model_and_keeps_conversation(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIV_TRUST_FILE", str(tmp_path / "trusted.json"))
    log_path = tmp_path / "agy_warm.jsonl"
    fake = _write_fake_agy_models(tmp_path / "fake_agy_warm.py", log_path)
    cfg_file = tmp_path / "agent.json"
    cfg_file.write_text(json.dumps({"default": "agy", "agents": {
        "agy": {"kind": "agy", "command": str(fake), "args": [], "warm_stream": True}}}), encoding="utf-8")
    monkeypatch.setenv("LIV_AGENT_CONFIG", str(cfg_file))
    calls = lambda: [json.loads(ln)["argv"] for ln in log_path.read_text(encoding="utf-8").splitlines() if ln.strip()]  # noqa: E731
    deck_html = tmp_path / "warm.html"
    create_starter_html(deck_html, title="Warm Deck")

    with Background(deck_html, port=8978) as bg:
        def turn(prompt: str) -> dict:
            st, _ = _http(bg.base, "/api/agent/send", {"prompt": prompt})
            assert st == 200
            assert _wait_for(lambda: not _http(bg.base, "/api/agent/state")[1]["running"], timeout=10.0)
            return _http(bg.base, "/api/agent/state")[1]["messages"][-1]

        m1 = turn("first")
        assert m1["text"] == "warm claude-sonnet-5-5-low resumed=None" and m1["cli_model"] == "claude-sonnet-5-5-low"
        st, _ = _http(bg.base, "/api/agent/choose", {"agent": "agy", "effort": "high"})
        assert st == 200
        m2 = turn("second")
        assert m2["text"] == "warm claude-sonnet-5-5-high resumed=conv-m1" and m2["cli_model"] == "claude-sonnet-5-5-high"
        starts = [a for a in calls() if "--input-format" in a]
        assert len(starts) == 2 and "-r" not in starts[0] and starts[1][starts[1].index("-r") + 1] == "conv-m1"
        m3 = turn("third")                                  # same choice: the same warm worker
        assert m3["text"].startswith("warm claude-sonnet-5-5-high")
        assert len([a for a in calls() if "--input-format" in a]) == 2


def test_agent_model_effort_selectors_in_browser(chromium, tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIV_TRUST_FILE", str(tmp_path / "trusted.json"))
    log_path = tmp_path / "agy_ui_models.jsonl"
    fake = _write_fake_agy_models(tmp_path / "fake_agy_ui_models.py", log_path)
    cfg_file = tmp_path / "agent.json"
    cfg_file.write_text(json.dumps({"default": "agy", "agents": {
        "agy": {"kind": "agy", "label": "Fake Agy", "command": str(fake), "args": [], "warm_stream": False},
        "bot": {"kind": "custom", "label": "Bot", "command": str(fake), "args": ["{prompt}"]}}}), encoding="utf-8")
    monkeypatch.setenv("LIV_AGENT_CONFIG", str(cfg_file))
    deck_html = tmp_path / "ui_models.html"
    create_starter_html(deck_html, title="UI Models")

    with Background(deck_html, port=8979) as bg:
        page = chromium.new_page(viewport={"width": 1440, "height": 900})
        page_errors: list[str] = []
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        try:
            page.goto(bg.base + "/", wait_until="networkidle")
            page.locator("#agent-btn").click()
            opts = page.locator("#agent-opts")
            opts.wait_for(state="visible", timeout=5000)
            model, effort = page.locator("#agent-model"), page.locator("#agent-effort")
            expect_text = lambda loc, text: loc.locator("option", has_text=text).first.wait_for(state="attached", timeout=5000)  # noqa: E731
            expect_text(model, "Default · Claude Sonnet 5.5")    # the profile's claude-sonnet-5-5-low, by family
            expect_text(model, "Gemini 4 Neon")                # from `agy models`, asked when the panel opened
            assert effort.locator("option").all_inner_texts() == ["Default · low", "low", "medium", "high"]

            model.select_option("claude-opus-5-5")
            page.wait_for_function("() => [...document.querySelectorAll('#agent-effort option')].map(o => o.value).join() === ',low,high'")
            effort.select_option("high")
            assert _wait_for(lambda: bg.session.agent.choice_for("agy") == {"model": "claude-opus-5-5", "effort": "high"}, timeout=5.0)

            page.locator("#agent-input").fill("hello")
            page.locator("#agent-send").click()
            page.locator(".msg-asst .msg-body", has_text="ran claude-opus-5-5-high").wait_for(timeout=10000)
            chip = page.locator(".msg-asst .msg-model").last
            assert chip.inner_text() == "claude-opus-5-5-high"
            assert "the CLI reported claude-opus-5-5-high" in (chip.get_attribute("title") or "")

            # the choice survives a reload; a custom CLI shows no selectors
            page.reload(wait_until="networkidle")
            page.locator("#agent-btn").click()
            page.wait_for_function("() => document.querySelector('#agent-model').value === 'claude-opus-5-5' && document.querySelector('#agent-effort').value === 'high'")
            page.locator("#agent-select").select_option("bot")
            page.wait_for_function("() => document.querySelector('#agent-opts').hidden")
            assert _wait_for(lambda: bg.session.agent.active_agent == "bot", timeout=5.0)
            assert page_errors == [], f"JS page errors: {page_errors}"
        finally:
            page.close()


# ----------------------------------------------------------------- Feature 4: Concurrent background jobs & tabs ---
def _write_gated_fake_agy(script_path: Path, gates_dir: Path) -> Path:
    """Fake `agy` supporting deterministic file gates (`WAIT:<name>`), live `liv-ops`, and warm stream-json."""
    code = f"""#!{sys.executable}
import json, os, re, sys, time
from pathlib import Path

GATES = Path({str(gates_dir)!r})
argv = sys.argv[1:]
def opt(flag):
    return argv[argv.index(flag) + 1] if flag in argv and argv.index(flag) + 1 < len(argv) else None

resume = opt("-r")
cid = resume or f"conv-{{os.getpid()}}"

def handle(prompt):
    m = re.search(r"WAIT:([A-Za-z0-9_-]+)", prompt)
    if m:
        gate = GATES / m.group(1)
        print(json.dumps({{"event": "step_update", "step_update": {{"conversation_id": cid, "step_type": "run_command", "tool_summary": f"waiting on {{m.group(1)}}"}}}}), flush=True)
        deadline = time.monotonic() + 30.0
        while not gate.exists() and time.monotonic() < deadline:
            time.sleep(0.04)
    if "EDIT_SLIDE_1:" in prompt:
        new_title = prompt.split("EDIT_SLIDE_1:", 1)[1].strip().splitlines()[0]
        reply = '```liv-ops\\n' + json.dumps({{"ops": [{{"op": "set_text", "at": "title/title", "text": new_title}}], "reply": f"Set title to {{new_title}}."}}) + '\\n```'
    elif "EDIT_SLIDE_2:" in prompt:
        new_title = prompt.split("EDIT_SLIDE_2:", 1)[1].strip().splitlines()[0]
        reply = '```liv-ops\\n' + json.dumps({{"ops": [{{"op": "set_text", "at": "first/title", "text": new_title}}], "reply": f"Set slide 2 title to {{new_title}}."}}) + '\\n```'
    else:
        reply = f"Completed ({{cid}}): {{prompt.splitlines()[-1][:60]}}"
    print(json.dumps({{"event": "step_update", "step_update": {{"conversation_id": cid, "step_type": "agent_response", "text_delta": reply}}}}), flush=True)
    print(json.dumps({{"event": "result", "result": {{"conversation_id": cid, "status": "SUCCESS", "response": reply}}}}), flush=True)

print(json.dumps({{"event": "init", "conversation_id": cid}}), flush=True)
if "--input-format" in argv:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        obj = json.loads(line)
        content = ((obj.get("message") or {{}}).get("content") or "")
        handle(content)
    sys.exit(0)

handle(opt("-p") or "")
"""
    script_path.write_text(code, encoding="utf-8")
    script_path.chmod(script_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return script_path


def test_agent_concurrent_background_jobs_tabs_and_targeted_cancel(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIV_TRUST_FILE", str(tmp_path / "trusted.json"))

    gates = tmp_path / "gates"
    gates.mkdir()
    fake = _write_gated_fake_agy(tmp_path / "gated_agy.py", gates)
    cfg_file = tmp_path / "agent.json"
    cfg_file.write_text(
        json.dumps({"default": "agy", "agents": {
            "agy": {"kind": "agy", "label": "Gated Agy", "command": str(fake), "args": [], "warm_stream": False},
        }}),
        encoding="utf-8",
    )
    monkeypatch.setenv("LIV_AGENT_CONFIG", str(cfg_file))

    deck_html = tmp_path / "concurrent.html"
    create_starter_html(deck_html, title="Slide One Original")

    with Background(deck_html, port=8980) as bg:
        _, s0 = _http(bg.base, "/api/agent/state")
        assert s0["running_count"] == 0 and s0["any_running"] is False and len(s0["tasks"]) == 1
        t1 = s0["active_task_id"]

        # 1. Start slow Job A in Task 1
        st, r1 = _http(bg.base, "/api/agent/send", {"prompt": "WAIT:job_a EDIT_SLIDE_1:Updated By Job A", "task_id": t1})
        assert st == 200 and r1["task_id"] == t1
        assert _wait_for(lambda: _http(bg.base, "/api/agent/state")[1]["running_count"] == 1, timeout=5.0)

        # Sending to the SAME running task is refused (409), and closing a running tab is ALSO refused (409)
        st_dup, _ = _http(bg.base, "/api/agent/send", {"prompt": "collide", "task_id": t1})
        assert st_dup == 409
        st_cls, err_cls = _http(bg.base, "/api/agent/task/close", {"task_id": t1})
        assert st_cls == 409 and "still running" in err_cls["error"]

        # 2. Create Task 2 without stopping Task 1, edit slide 2 manually, and start concurrent Job B in Task 2
        st_new, r_new = _http(bg.base, "/api/agent/task/new", {})
        assert st_new == 200
        t2 = r_new["task_id"]
        assert t2 != t1

        # Manual slide edit while Job A is running works immediately
        st_op, _ = _http(bg.base, "/api/op", {"op": "set_notes", "slide": "first", "text": "Edited manually while agent works"})
        assert st_op == 200

        # Launch Job B concurrently on Task 2
        st2, r2 = _http(bg.base, "/api/agent/send", {"prompt": "WAIT:job_b EDIT_SLIDE_2:Updated By Job B", "task_id": t2})
        assert st2 == 200 and r2["task_id"] == t2
        assert _wait_for(lambda: _http(bg.base, "/api/agent/state")[1]["running_count"] == 2, timeout=5.0)
        _, both = _http(bg.base, "/api/agent/state")
        assert both["any_running"] is True and len(both["tasks"]) == 2
        assert all(t["running"] for t in both["tasks"])

        # 3. Release Job B first while Job A keeps running
        (gates / "job_b").write_text("go", encoding="utf-8")
        assert _wait_for(lambda: _http(bg.base, "/api/agent/state")[1]["running_count"] == 1, timeout=10.0)
        _, mid = _http(bg.base, "/api/agent/state")
        by_id = {t["id"]: t for t in mid["tasks"]}
        assert by_id[t2]["status"] == "done" and by_id[t1]["running"] is True
        assert bg.session.deck.plain()["slides"][1]["title"] == "Updated By Job B"

        # 4. Because active_task_id is t2, releasing Job A marks t1 as unread until selected
        (gates / "job_a").write_text("go", encoding="utf-8")
        assert _wait_for(lambda: _http(bg.base, "/api/agent/state")[1]["running_count"] == 0, timeout=10.0)
        _, done_state = _http(bg.base, "/api/agent/state")
        by_id = {t["id"]: t for t in done_state["tasks"]}
        assert by_id[t1]["status"] == "done" and by_id[t1]["unread"] is True
        assert done_state["unread_count"] == 1
        assert bg.session.deck.plain()["slides"][0]["title"] == "Updated By Job A"

        st_sel, _ = _http(bg.base, "/api/agent/task/select", {"task_id": t1})
        assert st_sel == 200
        _, read_state = _http(bg.base, "/api/agent/state")
        assert read_state["unread_count"] == 0
        assert next(t for t in read_state["tasks"] if t["id"] == t1)["unread"] is False

        # 5. Targeted cancel stops ONLY the selected task, leaving sibling running tasks untouched
        t3 = _http(bg.base, "/api/agent/task/new", {})[1]["task_id"]
        t4 = _http(bg.base, "/api/agent/task/new", {})[1]["task_id"]
        assert _http(bg.base, "/api/agent/send", {"prompt": "WAIT:job_c slow one", "task_id": t3})[0] == 200
        assert _http(bg.base, "/api/agent/send", {"prompt": "WAIT:job_d slow two", "task_id": t4})[0] == 200
        assert _wait_for(lambda: _http(bg.base, "/api/agent/state")[1]["running_count"] == 2, timeout=5.0)

        st_c3, res_c3 = _http(bg.base, "/api/agent/cancel", {"task_id": t3})
        assert st_c3 == 200 and res_c3["cancelled"] is True and res_c3["task_id"] == t3
        assert _wait_for(lambda: _http(bg.base, "/api/agent/state")[1]["running_count"] == 1, timeout=5.0)
        by_id = {t["id"]: t for t in _http(bg.base, "/api/agent/state")[1]["tasks"]}
        assert by_id[t3]["status"] == "cancelled" and by_id[t4]["running"] is True

        # Clean up t4 and dismiss finished tabs
        assert _http(bg.base, "/api/agent/cancel", {"task_id": t4})[0] == 200
        assert _wait_for(lambda: _http(bg.base, "/api/agent/state")[1]["running_count"] == 0, timeout=5.0)
        st_close, _ = _http(bg.base, "/api/agent/task/close", {"task_id": t3})
        assert st_close == 200
        assert all(t["id"] != t3 for t in _http(bg.base, "/api/agent/state")[1]["tasks"])


def test_agent_warm_workers_run_concurrently_with_isolated_sessions(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIV_TRUST_FILE", str(tmp_path / "trusted.json"))

    gates = tmp_path / "warm_gates"
    gates.mkdir()
    fake = _write_gated_fake_agy(tmp_path / "gated_warm_agy.py", gates)
    cfg_file = tmp_path / "agent.json"
    cfg_file.write_text(
        json.dumps({"default": "agy", "agents": {
            "agy": {"kind": "agy", "label": "Warm Gated Agy", "command": str(fake), "args": [], "warm_stream": True},
        }}),
        encoding="utf-8",
    )
    monkeypatch.setenv("LIV_AGENT_CONFIG", str(cfg_file))

    deck_html = tmp_path / "warm_concurrent.html"
    create_starter_html(deck_html, title="Warm Parallel")

    with Background(deck_html, port=8981) as bg:
        t1 = _http(bg.base, "/api/agent/state")[1]["active_task_id"]
        t2 = _http(bg.base, "/api/agent/task/new", {})[1]["task_id"]

        assert _http(bg.base, "/api/agent/send", {"prompt": "WAIT:w1 first warm job", "task_id": t1})[0] == 200
        assert _http(bg.base, "/api/agent/send", {"prompt": "WAIT:w2 second warm job", "task_id": t2})[0] == 200
        assert _wait_for(lambda: _http(bg.base, "/api/agent/state")[1]["running_count"] == 2, timeout=8.0)

        (gates / "w1").write_text("go", encoding="utf-8")
        (gates / "w2").write_text("go", encoding="utf-8")
        assert _wait_for(lambda: _http(bg.base, "/api/agent/state")[1]["running_count"] == 0, timeout=10.0)

        by_id = {t["id"]: t for t in _http(bg.base, "/api/agent/state")[1]["tasks"]}
        assert by_id[t1]["status"] == "done" and by_id[t2]["status"] == "done"
        assert by_id[t1]["sessions"]["agy"] != by_id[t2]["sessions"]["agy"]


def test_agent_background_jobs_tabs_and_jobs_view_in_browser(chromium, tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIV_TRUST_FILE", str(tmp_path / "trusted.json"))

    gates = tmp_path / "ui_gates"
    gates.mkdir()
    fake = _write_gated_fake_agy(tmp_path / "gated_ui_agy.py", gates)
    cfg_file = tmp_path / "agent.json"
    cfg_file.write_text(
        json.dumps({"default": "agy", "agents": {
            "agy": {"kind": "agy", "label": "Gated UI Agy", "command": str(fake), "args": [], "warm_stream": False},
        }}),
        encoding="utf-8",
    )
    monkeypatch.setenv("LIV_AGENT_CONFIG", str(cfg_file))

    deck_html = tmp_path / "ui_jobs.html"
    create_starter_html(deck_html, title="Jobs UI Deck")

    with Background(deck_html, port=8982) as bg:
        page = chromium.new_page(viewport={"width": 1440, "height": 900})
        page_errors: list[str] = []
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        try:
            page.goto(bg.base + "/", wait_until="networkidle")
            assert page.locator("#agent-jobs-btn").is_hidden()

            # Start slow Job 1
            page.locator("#agent-btn").click()
            page.locator("#agent-input").fill("WAIT:ui_a EDIT_SLIDE_1:Job One Title")
            page.locator("#agent-send").click()

            # Top-bar status symbol lights up with "1 running", running tab has NO close button
            page.locator("#agent-jobs-btn", has_text="1 running").wait_for(state="visible", timeout=5000)
            page.locator("#agent-tabs .agent-tab.is-running").wait_for(state="visible", timeout=5000)
            assert page.locator("#agent-tabs .agent-tab.is-running .tab-close").count() == 0

            # Leave Job 1 running and open a new task tab; switch to slide 2 and launch Job 2 concurrently
            page.locator("#agent-detach").click()
            page.locator("#thumbs .thumb").nth(1).click()
            page.locator("#agent-input").fill("WAIT:ui_b EDIT_SLIDE_2:Job Two Title")
            page.locator("#agent-send").click()
            page.locator("#agent-jobs-btn", has_text="2 running").wait_for(state="visible", timeout=5000)

            # Close agent panel: status symbol stays visible and both jobs stay running
            page.locator("#agent-close").click()
            assert page.locator("#agent-panel").is_hidden()
            assert page.locator("#agent-jobs-btn").is_visible()

            # Click top-bar status symbol -> opens Jobs view showing both running cards
            page.locator("#agent-jobs-btn").click()
            page.locator("#agent-jobs-view").wait_for(state="visible", timeout=5000)
            assert page.locator("#agent-jobs-view .job-card.is-running").count() == 2

            # Stop only the first job from Jobs view -> second job stays running ("1 running")
            page.locator("#agent-jobs-view .job-card.is-running [data-job-stop]").first.click()
            page.locator("#agent-jobs-btn", has_text="1 running").wait_for(state="visible", timeout=5000)

            # Open the remaining running job's tab to wait it out, then release its gate
            page.locator("#agent-jobs-view .job-card.is-running [data-job-open]").first.click()
            page.locator("#agent-task-view").wait_for(state="visible", timeout=5000)
            (gates / "ui_b").write_text("go", encoding="utf-8")
            page.locator(".msg-asst .msg-body", has_text="Set slide 2 title to Job Two Title.").wait_for(timeout=10000)
            page.locator('#stage .el[data-el="title"] .txt', has_text="Job Two Title").wait_for(timeout=10000)

            assert page_errors == [], f"JS page errors: {page_errors}"
        finally:
            page.close()
