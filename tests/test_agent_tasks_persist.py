"""The agent's task tabs survive a restarted editor: saved to agent-tasks.json, read back by restore()."""
import json

from liv import agent


def _runner(path):
    r = agent.AgentRunner(lambda: None, tasks_path=path)
    r.restore()
    return r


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
