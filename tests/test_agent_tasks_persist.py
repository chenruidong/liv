"""The agent's task tabs survive a restarted editor: saved to agent-tasks.json, read back by restore()."""
import json
import threading
import time

from liv import agent, server


def _runner(path):
    r = agent.AgentRunner(lambda: None, tasks_path=path)
    r.restore()
    return r


def _make_deck(root, title="Deck"):
    root.mkdir(parents=True, exist_ok=True)
    (root / "deck.yaml").write_text(
        f"liv: 1\nmeta: {{title: {title}}}\nslides:\n  - {{id: s1, template: title, title: {title}}}\n",
        encoding="utf-8",
    )
    return root


def test_tabs_messages_and_sessions_survive_a_restart(tmp_path):
    path = tmp_path / "agent-tasks.json"
    a = _runner(path)
    first = a.snapshot()["active_task_id"]
    with a._lock:
        t = a._tasks[first]
        t.title, t.custom_title = "Redo the table", True
        t.messages += [{"id": "u1", "role": "user", "text": "redo the table"},
                       {"id": "a1", "role": "assistant", "text": "Done.", "status": "done"}]
        t.sessions["claude"] = "46d5cf99-3c3f-4c6c-bdbe-543739763fe3"
        t.status = "done"
    second = a.create_task()["task_id"]
    with a._lock:
        u = a._tasks[second]
        u.messages += [{"id": "u2", "role": "user", "text": "add a slide before"},
                       {"id": "a2", "role": "assistant", "text": "Adding", "status": "running"}]
        u.running, u.status = True, "running"
    a.save_tasks()

    b = _runner(path)
    snap = b.snapshot()
    by_id = {x["id"]: x for x in snap["tasks"]}
    assert set(by_id) == {first, second}
    assert snap["active_task_id"] == second
    assert by_id[first]["title"] == "Redo the table"
    assert by_id[first]["sessions"] == {"claude": "46d5cf99-3c3f-4c6c-bdbe-543739763fe3"}
    assert [m["text"] for m in by_id[first]["messages"]] == ["redo the table", "Done."]
    # the tab that was running comes back stopped, its reply so far kept and marked as cut off
    assert by_id[second]["running"] is False and by_id[second]["status"] == "error"
    cut = by_id[second]["messages"][-1]
    assert cut["text"] == "Adding" and cut["status"] == "error" and "stopped" in cut["error"]
    # new tabs do not reuse a restored id
    assert b.create_task()["task_id"] not in by_id


def test_nothing_is_written_before_restore(tmp_path):
    path = tmp_path / "agent-tasks.json"
    path.write_text(json.dumps({"version": 1, "active": "t1-aaaaaa",
                                "tasks": [{"id": "t1-aaaaaa", "title": "kept", "messages": [{"id": "u", "role": "user", "text": "hi"}]}]}))
    r = agent.AgentRunner(lambda: None, tasks_path=path)
    r.create_task()                      # a change before restore() must not overwrite the saved tabs
    r.save_tasks()
    assert json.loads(path.read_text())["tasks"][0]["title"] == "kept"
    r.restore()
    assert any(t["title"] == "kept" for t in r.snapshot()["tasks"])


def test_a_damaged_file_starts_empty(tmp_path):
    path = tmp_path / "agent-tasks.json"
    path.write_text("[not json")
    r = _runner(path)
    assert len(r.snapshot()["tasks"]) == 1


def test_malformed_json_shapes_do_not_crash_restore(tmp_path):
    path = tmp_path / "agent-tasks.json"
    # Non-list tasks and non-int seq
    path.write_text(json.dumps({"version": 1, "seq": "bad", "tasks": 123}), encoding="utf-8")
    r = _runner(path)
    assert len(r.snapshot()["tasks"]) == 1

    # Bad field types inside task records + exceeding MAX_MESSAGES / MAX_TASKS
    bad_tasks = [
        {"id": "t1-bad", "title": "Partial", "agent": 99, "messages": 42, "sessions": ["nope"], "error": 7},
        {"id": "t2-ok", "title": "Valid", "messages": [{"id": f"m{i}", "role": "user", "text": f"m{i}"} for i in range(agent.MAX_MESSAGES + 5)],
         "sessions": {"claude": "sid-1", "empty": "", "bad": 123}},
    ]
    path.write_text(json.dumps({"version": 1, "seq": "nope", "tasks": bad_tasks}), encoding="utf-8")
    r2 = _runner(path)
    by_id = {t["id"]: t for t in r2.snapshot()["tasks"]}
    assert set(by_id) == {"t1-bad", "t2-ok"}
    assert by_id["t1-bad"]["messages"] == [] and by_id["t1-bad"]["sessions"] == {}
    assert by_id["t1-bad"]["error"] == "7"
    assert len(by_id["t2-ok"]["messages"]) == agent.MAX_MESSAGES
    assert by_id["t2-ok"]["sessions"] == {"claude": "sid-1"}


def test_switching_decks_preserves_both_decks_and_loads_target_tabs(tmp_path):
    deck_a = _make_deck(tmp_path / "deck_a", "Deck A")
    deck_b = _make_deck(tmp_path / "deck_b", "Deck B")
    deck_c = _make_deck(tmp_path / "deck_c", "Deck C")

    # Pre-seed Deck B with a saved chat tab
    b_tasks = deck_b / ".liv" / "agent-tasks.json"
    b_tasks.parent.mkdir(parents=True, exist_ok=True)
    b_tasks.write_text(json.dumps({
        "version": 1, "seq": 3, "active": "t3-bbbbbb",
        "tasks": [{"id": "t3-bbbbbb", "title": "Deck B chat",
                   "messages": [{"id": "ub", "role": "user", "text": "hello B"}],
                   "sessions": {"claude": "sid-deck-b"}, "status": "done"}],
    }), encoding="utf-8")

    sess = server.Session(deck_a)
    try:
        # Mutate Deck A's tab and trigger a debounced save (not yet flushed!)
        a_tid = sess.agent.snapshot()["active_task_id"]
        with sess.agent._lock:
            t = sess.agent._tasks[a_tid]
            t.title, t.custom_title = "Deck A chat", True
            t.messages.append({"id": "ua", "role": "user", "text": "hello A"})
            t.sessions["claude"] = "sid-deck-a"
            t.status = "done"
        sess.agent._notify()

        # Immediately switch to Deck B while Deck A's 0.5 s debounce timer is pending
        sess.open_deck({"path": str(deck_b)})
        time.sleep(0.65)  # give any stray timer time to fire

        # Deck A was flushed to Deck A's state dir; Deck B was NOT overwritten and IS loaded
        a_saved = json.loads((deck_a / ".liv" / "agent-tasks.json").read_text(encoding="utf-8"))
        assert [x["title"] for x in a_saved["tasks"]] == ["Deck A chat"]
        b_saved = json.loads(b_tasks.read_text(encoding="utf-8"))
        assert [x["title"] for x in b_saved["tasks"]] == ["Deck B chat"]
        snap_b = sess.agent.snapshot()
        assert snap_b["active_task_id"] == "t3-bbbbbb"
        assert [x["title"] for x in snap_b["tasks"]] == ["Deck B chat"]

        # Switch to fresh Deck C (never used agent): should not create an empty agent-tasks.json there
        sess.open_deck({"path": str(deck_c)})
        time.sleep(0.65)
        assert not (deck_c / ".liv" / "agent-tasks.json").exists()
        assert len(sess.agent.snapshot()["tasks"]) == 1
        assert sess.agent.snapshot()["tasks"][0]["messages"] == []
    finally:
        sess.close()


def test_concurrent_save_tasks_uses_atomic_writes_cleanly(tmp_path):
    path = tmp_path / "agent-tasks.json"
    r = _runner(path)
    tid = r.snapshot()["active_task_id"]
    errors = []

    def writer(n):
        try:
            for i in range(15):
                with r._lock:
                    r._tasks[tid].messages = [{"id": f"m-{n}-{i}", "role": "user", "text": f"msg {n}:{i}"}]
                r.save_tasks()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(k,)) for k in range(4)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

    assert errors == []
    parsed = json.loads(path.read_text(encoding="utf-8"))
    assert len(parsed["tasks"]) == 1
    assert not list(tmp_path.glob("*.tmp")) and not list(tmp_path.glob("*.liv-tmp"))


def test_restore_only_schedules_save_when_a_running_tab_was_cut_off(tmp_path):
    path = tmp_path / "agent-tasks.json"
    path.write_text(json.dumps({
        "version": 1, "seq": 1, "active": "t1-aaaaaa",
        "tasks": [{"id": "t1-aaaaaa", "title": "Done", "status": "done",
                   "messages": [{"id": "u1", "role": "user", "text": "hi"}]}],
    }), encoding="utf-8")
    r_clean = _runner(path)
    assert r_clean._save_timer is None

    path.write_text(json.dumps({
        "version": 1, "seq": 1, "active": "t1-aaaaaa",
        "tasks": [{"id": "t1-aaaaaa", "title": "Mid-run", "status": "running", "running": True,
                   "messages": [{"id": "u1", "role": "user", "text": "hi"},
                                {"id": "a1", "role": "assistant", "text": "Working", "status": "running"}]}],
    }), encoding="utf-8")
    r_cut = _runner(path)
    assert r_cut._save_timer is not None
    r_cut.close()


def test_open_editor_page_refreshes_agent_tabs_after_server_restart(chromium, tmp_path):
    deck = _make_deck(tmp_path / "deck", "Restart Test")

    tasks_file = deck / ".liv" / "agent-tasks.json"
    tasks_file.parent.mkdir(parents=True, exist_ok=True)
    tasks_file.write_text(json.dumps({
        "version": 1, "seq": 1, "active": "t1-aaaaaa",
        "tasks": [{"id": "t1-aaaaaa", "title": "Persisted chat", "status": "done",
                   "messages": [{"id": "u1", "role": "user", "text": "remember PERSIMMON"},
                                {"id": "a1", "role": "assistant", "text": "Noted.", "status": "done"}],
                   "sessions": {"claude": "sid-persimmon"}}],
    }), encoding="utf-8")

    bg1 = server.Background(deck, port=8945)
    port = bg1.server.server_port
    # Simulate process exit cleanly: track sockets accepted by bg1 so closing bg1 tears down idle keep-alive sockets
    # the way the OS does when `liv serve` exits (otherwise Chrome reuses pooled keep-alive sockets still tied to bg1).
    bg1_sockets = []
    orig_get_request = bg1.server.get_request

    def _track_get_request():
        sock, addr = orig_get_request()
        bg1_sockets.append(sock)
        return sock, addr

    bg1.server.get_request = _track_get_request

    def _kill_bg1():
        bg1.close()
        for sock in bg1_sockets:
            try:
                sock.shutdown(2)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

    context = chromium.new_context()
    page = context.new_page()
    try:
        page.goto(f"http://127.0.0.1:{port}/")
        page.wait_for_selector("#stage .slide")
        page.click("#agent-btn")
        page.wait_for_selector(".msg-body:has-text('remember PERSIMMON')")

        # Simulate an in-flight turn right before server restart
        with bg1.session.agent._lock:
            t = bg1.session.agent._tasks["t1-aaaaaa"]
            t.messages.append({"id": "a2", "role": "assistant", "text": "Halfway", "status": "running"})
            t.running, t.status = True, "running"
        bg1.session.agent.save_tasks()
        bg1.session.agent._notify(schedule_save=False)
        page.wait_for_selector("#agent-running-bar:not([hidden])")

        # Stop server (simulating crash/SIGTERM: preserve saved running state across restart)
        saved_bytes = tasks_file.read_bytes()
        _kill_bg1()
        tasks_file.write_bytes(saved_bytes)

        # Restart server on the same port while the browser page stays open
        with server.Background(deck, port=port) as bg2:
            assert bg2.server.server_port == port
            # After SSE reconnects, the page must refresh agent state and show the cut-off error
            page.wait_for_selector(".msg-err:has-text('The editor stopped while this was running')", timeout=8000)
            assert page.locator("#agent-running-bar").is_hidden()
            assert not page.locator("#agent-input").is_disabled()
    finally:
        context.close()
        _kill_bg1()
