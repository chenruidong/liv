"""Tests for Liv editor agent prompt defaults, live slide lint context, and per-deck agent request logging."""
from __future__ import annotations

import json
import stat
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from liv import agent as agent_mod
from liv import server as server_mod
from liv.server import Background, Session, create_starter_html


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


def _wait_for(predicate, timeout: float = 15.0, interval: float = 0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        val = predicate()
        if val:
            return val
        time.sleep(interval)
    return predicate()


def _base_ctx(**overrides) -> dict:
    ctx = {
        "target": "/tmp/demo.html",
        "dir": "/tmp",
        "storage": "html",
        "server_url": "http://127.0.0.1:8781",
        "ld": "python3 -m liv",
        "theme": {"floor": 18},
        "outline": [{"p": 1, "id": "title", "tpl": "title", "title": "Demo"}],
        "slide": {"id": "title", "page": 1, "template": "title", "title": "Demo", "step": 1, "steps": 1},
        "selected": [],
        "slide_elements": [],
        "selection_chip": "p1 title",
        "slides_count": 1,
    }
    ctx.update(overrides)
    return ctx


def test_build_prompt_contains_all_valid_ops_and_slide_defaults():
    prompt = agent_mod.build_prompt(_base_ctx(), "Add a two-panel comparison slide", first_turn=True)

    # All newly added VALID OPS must be documented in first_turn prompt
    required_ops = [
        "set_step",
        "set_figure",
        "add_figure",
        "set_agenda",
        "set_focus",
        "insert_section_slide",
        "ensure_section_slides",
        "sync_agenda_layout",
        "reset_box",
        "reorder_element",
        "duplicate_slide",
        "set_body",
        "split_steps",
    ]
    for op_name in required_ops:
        assert f'"op": "{op_name}"' in prompt, f"missing op {op_name!r} in build_prompt"

    # Slide & visual defaults
    assert "SLIDE & VISUAL DEFAULTS" in prompt
    assert "transparent-background" in prompt
    assert "rotate: -90" in prompt
    assert "multi-panel" in prompt.lower()
    assert "max_content_step + 1" in prompt
    assert "focus:" in prompt
    assert "ensure_section_slides" in prompt
    assert "Do NOT populate `notes`" in prompt
    assert "Declutter" in prompt

    # Follow-up turns stay compact (omit system instructions & defaults block)
    followup = agent_mod.build_prompt(_base_ctx(), "Make it bigger", first_turn=False)
    assert "VALID OPS" not in followup
    assert "SLIDE & VISUAL DEFAULTS" not in followup
    assert "current_slide_lint:" not in followup


def test_build_prompt_includes_current_slide_lint_only_when_non_empty():
    clean_prompt = agent_mod.build_prompt(_base_ctx(), "Check slide", first_turn=True)
    assert "current_slide_lint:" not in clean_prompt

    lint_items = [
        {"el": "title", "rule": "label_not_claim", "level": "warning", "message": "title has 2 words", "step": None},
        {"el": "note1", "rule": "min_pt", "level": "error", "message": "12 pt is below 18 pt floor", "step": None},
    ]
    lint_prompt = agent_mod.build_prompt(_base_ctx(slide_lint=lint_items), "Fix lint", first_turn=False)
    assert "current_slide_lint:" in lint_prompt
    assert "label_not_claim" in lint_prompt
    assert "min_pt" in lint_prompt


def test_session_agent_context_includes_live_slide_lint_and_bounds_it(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIV_TRUST_FILE", str(tmp_path / "trusted.json"))

    # Slide 1 (clean title slide), Slide 2 (label_not_claim + many min_pt violations to verify bounding)
    tiny_extras = [
        {"id": f"t{i}", "type": "text", "text": f"tiny {i}", "box": [40, 120 + i * 10, 120, 20], "style": {"size": 10}}
        for i in range(25)
    ]
    deck_html = tmp_path / "lint_ctx.html"
    create_starter_html(
        deck_html,
        title="Clean Title Slide",
        slides=[
            {"id": "title", "template": "title", "title": "Clean Title Slide", "subtitle": "", "byline": ""},
            {"id": "messy", "template": "figure", "title": "Results", "extras": tiny_extras},
        ],
    )

    session = Session(deck_html)
    try:
        # On clean title slide -> no slide_lint key
        session.page_stream("T1", True)
        session.set_state({"slide": "title", "step": 1, "selection": "title", "tab": "T1", "ago": 0})
        ctx_clean = session.agent_context()
        assert ctx_clean["slide"]["id"] == "title"
        assert ctx_clean["selection"] == "title"
        assert ctx_clean["selections"] is None
        assert "slide_lint" not in ctx_clean

        # Switch to messy slide -> slide_lint present, structured, and bounded
        session.set_state({"slide": "messy", "step": 1, "selection": None, "selections": ["t0", "t1"], "tab": "T1", "ago": 0})
        ctx_messy = session.agent_context()
        assert ctx_messy["slide"]["id"] == "messy"
        assert ctx_messy["selection"] is None
        assert ctx_messy["selections"] == ["t0", "t1"]
        assert "slide_lint" in ctx_messy
        findings = ctx_messy["slide_lint"]
        assert 1 <= len(findings) <= agent_mod.MAX_SLIDE_LINT
        rules = {f["rule"] for f in findings}
        assert "min_pt" in rules
        for item in findings:
            assert set(item.keys()) == {"el", "rule", "level", "message", "step"}

        prompt = agent_mod.build_prompt(ctx_messy, "Clean up this slide", first_turn=True)
        assert "current_slide_lint:" in prompt
        assert '"rule":"min_pt"' in prompt
    finally:
        session.close()


def test_starter_html_has_no_default_speaker_notes(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIV_TRUST_FILE", str(tmp_path / "trusted.json"))

    deck_html = tmp_path / "starter_notes.html"
    deck = create_starter_html(deck_html, title="No Default Notes")
    for slide in deck.plain()["slides"]:
        assert not slide.get("notes"), f"unexpected default notes on starter slide {slide.get('id')}"


def _write_mock_agent_cli(script_path: Path) -> Path:
    code = f"""#!{sys.executable}
import json, sys, time

argv = sys.argv[1:]
prompt = ""
for i, tok in enumerate(argv):
    if tok == "-p" and i + 1 < len(argv):
        prompt = argv[i + 1]

cid = "conv-log-test"
print(json.dumps({{"event": "init", "conversation_id": cid, "init": {{"model": "mock-sonnet-low"}}}}), flush=True)

if "TRIGGER_CLI_ERROR" in prompt:
    print(json.dumps({{"event": "result", "result": {{"conversation_id": cid, "status": "ERROR", "error": "boom from cli"}}}}), flush=True)
    sys.exit(1)

if "TRIGGER_BAD_OP" in prompt:
    payload = '```liv-ops\\n' + json.dumps({{"ops": [{{"op": "nonexistent_op_xyz"}}], "reply": "Tried bad op."}}) + '\\n```'
    print(json.dumps({{"event": "step_update", "step_update": {{"conversation_id": cid, "step_type": "agent_response", "text_delta": payload}}}}), flush=True)
    print(json.dumps({{"event": "result", "result": {{"conversation_id": cid, "status": "SUCCESS", "response": payload}}}}), flush=True)
    sys.exit(0)

if "TRIGGER_SLEEP" in prompt:
    time.sleep(30)
    sys.exit(0)

payload = '```liv-ops\\n' + json.dumps({{
    "ops": [{{"op": "set_text", "at": "title/title", "text": "Logged Title"}}],
    "reply": "Updated title to Logged Title.",
}}) + '\\n```'
print(json.dumps({{"event": "step_update", "step_update": {{"conversation_id": cid, "step_type": "agent_response", "text_delta": payload}}}}), flush=True)
print(json.dumps({{"event": "result", "result": {{"conversation_id": cid, "status": "SUCCESS", "response": payload}}}}), flush=True)
"""
    script_path.write_text(code, encoding="utf-8")
    script_path.chmod(script_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return script_path


def test_agent_request_log_and_http_endpoint(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LIV_TRUST_FILE", str(tmp_path / "trusted.json"))

    assert ("/api/agent/log", "api.agent") in server_mod.ROUTES

    mock_cli = _write_mock_agent_cli(tmp_path / "mock_agy.py")
    cfg_file = tmp_path / "agent.json"
    cfg_file.write_text(
        json.dumps({
            "default": "agy",
            "agents": {
                "agy": {
                    "kind": "agy",
                    "label": "Mock Agy",
                    "command": str(mock_cli),
                    "args": [],
                    "warm_stream": False,
                },
            },
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("LIV_AGENT_CONFIG", str(cfg_file))

    deck_html = tmp_path / "logged_deck.html"
    create_starter_html(deck_html, title="Initial Title")

    with Background(deck_html, port=8985) as bg:
        expected_log = bg.session.state_dir / "agent-log.jsonl"

        # Empty log initially
        st, initial_log = _http(bg.base, "/api/agent/log")
        assert st == 200
        assert initial_log == {"ok": True, "path": str(expected_log), "entries": []}

        # Select title on slide 1
        bg.session.page_stream("T1", True)
        bg.session.set_state({"slide": "title", "step": 1, "selection": "title", "tab": "T1", "ago": 0})

        # 1. Successful direct liv-ops turn
        st1, resp1 = _http(bg.base, "/api/agent/send", {"prompt": "Rename title"})
        assert st1 == 200 and resp1["ok"] is True
        assert _wait_for(lambda: not _http(bg.base, "/api/agent/state")[1]["running"], timeout=10.0)
        assert bg.session.deck.plain()["slides"][0]["title"] == "Logged Title"

        # 2. Rejected liv-ops error turn
        st2, _ = _http(bg.base, "/api/agent/send", {"prompt": "TRIGGER_BAD_OP"})
        assert st2 == 200
        assert _wait_for(lambda: not _http(bg.base, "/api/agent/state")[1]["running"], timeout=10.0)

        # 3. CLI error turn
        st3, _ = _http(bg.base, "/api/agent/send", {"prompt": "TRIGGER_CLI_ERROR"})
        assert st3 == 200
        assert _wait_for(lambda: not _http(bg.base, "/api/agent/state")[1]["running"], timeout=10.0)

        # 4. Cancelled turn
        st4, _ = _http(bg.base, "/api/agent/send", {"prompt": "TRIGGER_SLEEP"})
        assert st4 == 200
        assert _wait_for(lambda: _http(bg.base, "/api/agent/state")[1]["running"], timeout=5.0)
        st_c, _ = _http(bg.base, "/api/agent/cancel", {})
        assert st_c == 200
        assert _wait_for(lambda: not _http(bg.base, "/api/agent/state")[1]["running"], timeout=5.0)

        # Verify JSONL file on disk
        assert expected_log.is_file()
        disk_entries = [json.loads(ln) for ln in expected_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
        assert len(disk_entries) == 4

        # Verify GET /api/agent/log returns all 4 entries with complete schema
        st_log, log_data = _http(bg.base, "/api/agent/log")
        assert st_log == 200 and log_data["ok"] is True
        assert log_data["path"] == str(expected_log)
        entries = log_data["entries"]
        assert len(entries) == 4

        required_keys = {
            "at", "task_id", "agent", "model", "effort", "slide", "step",
            "selection", "selections", "prompt", "reply", "ops_applied",
            "status", "error", "duration_ms",
        }
        for e in entries:
            assert required_keys <= set(e.keys())
            assert isinstance(e["duration_ms"], int) and e["duration_ms"] >= 0
            assert e["agent"] == "agy"
            assert e["slide"] == "title"
            assert e["step"] == 1
            assert e["selection"] == "title"
            assert e["selections"] is None

        # Entry 0: direct liv-ops success
        assert entries[0]["prompt"] == "Rename title"
        assert entries[0]["reply"] == "Updated title to Logged Title."
        assert entries[0]["ops_applied"] == 1
        assert entries[0]["status"] == "done"
        assert entries[0]["error"] is None
        assert entries[0]["model"] == "mock-sonnet-low"

        # Entry 1: rejected liv-ops
        assert entries[1]["prompt"] == "TRIGGER_BAD_OP"
        assert entries[1]["ops_applied"] == 0
        assert entries[1]["status"] == "error"
        assert "nonexistent_op_xyz" in (entries[1]["error"] or "")

        # Entry 2: CLI error
        assert entries[2]["prompt"] == "TRIGGER_CLI_ERROR"
        assert entries[2]["ops_applied"] == 0
        assert entries[2]["status"] == "error"
        assert "boom from cli" in (entries[2]["error"] or "")

        # Entry 3: cancelled
        assert entries[3]["prompt"] == "TRIGGER_SLEEP"
        assert entries[3]["ops_applied"] == 0
        assert entries[3]["status"] == "cancelled"
        assert entries[3]["error"] is None

        # Verify ?limit=N slices most recent entries
        st_lim, lim_data = _http(bg.base, "/api/agent/log?limit=2")
        assert st_lim == 200 and len(lim_data["entries"]) == 2
        assert [e["prompt"] for e in lim_data["entries"]] == ["TRIGGER_CLI_ERROR", "TRIGGER_SLEEP"]

        # Invalid limit returns 400
        st_bad, _ = _http(bg.base, "/api/agent/log?limit=notanumber")
        assert st_bad == 400


def test_agent_runner_read_log_without_path_or_with_direct_path(tmp_path: Path):
    runner_none = agent_mod.AgentRunner(lambda: None)
    assert runner_none.read_log() == {"ok": True, "path": None, "entries": []}

    log_file = tmp_path / "direct-agent-log.jsonl"
    runner = agent_mod.AgentRunner(lambda: None, log_path=log_file)
    runner._append_log({"prompt": "one", "status": "done"})
    runner._append_log({"prompt": "two", "status": "done"})
    runner._append_log({"prompt": "three", "status": "error"})
    res = runner.read_log(limit=2)
    assert res["ok"] is True
    assert res["path"] == str(log_file)
    assert [e["prompt"] for e in res["entries"]] == ["two", "three"]
