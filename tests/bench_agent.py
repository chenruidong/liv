"""Check the editor agent's model / effort wiring against the real CLIs and time it.  Not part of the suite: it
runs the CLIs on PATH, needs them signed in, and spends a little of their quota.

    PYTHONPATH=src .venv/bin/python tests/bench_agent.py verify [--agents agy,codex,claude]
    PYTHONPATH=src .venv/bin/python tests/bench_agent.py time [--agents agy,codex] [--repeats 3]

Every run goes through the editor's own server, routes and ``AgentRunner`` (so the CLI gets exactly the arguments the
panel's choice builds) on a throwaway deck; ``LIV_CACHE_DIR`` and ``LIV_AGENT_CONFIG`` point into a temp dir, so the
built-in profiles apply and the user's stored choice is untouched, except that codex gets the opt-in its sandbox needs
here (``network_access=true`` so ``liv outline`` reaches the server).  Claude Code's own session variables are removed from the environment, as for an editor started from a
terminal.

``verify`` runs a one-word reply once per model (Default effort) and once per effort level, then reports the model the
CLI says it ran (claude's and agy's ``init`` event; for codex the ``turn_context`` its session file records) and that
a level the model does not take is refused before anything runs.  ``time`` times a no-tool reply and a reply that runs
``liv outline`` for a few models x levels, interleaved, and prints medians.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import statistics
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

for _k in [k for k in os.environ if k.startswith(("CLAUDE", "CLAUDECODE", "CODEX_COMPANION"))]:
    os.environ.pop(_k, None)
_TMP = Path(tempfile.mkdtemp(prefix="liv-agent-bench-"))
os.environ["LIV_CACHE_DIR"] = str(_TMP / "cache")
os.environ["LIV_AGENT_CONFIG"] = str(_TMP / "agent.json")
(_TMP / "agent.json").write_text(json.dumps({"agents": {"codex": {"args": [
    "-c", 'sandbox_mode="workspace-write"', "-c", "sandbox_workspace_write.network_access=true", "--skip-git-repo-check"]}}}))
os.environ["LIV_TRUST_FILE"] = str(_TMP / "trusted.json")

from liv.server import Background, create_starter_html   # noqa: E402

P_REPLY = "Reply with just the word OK. Do not edit anything."
TIMING = {   # agent -> [(model, effort)]
    "agy": [("claude-sonnet-5-5", lvl) for lvl in ("low", "medium", "high")]
           + [("claude-opus-5-5", lvl) for lvl in ("low", "medium", "high")],
    "codex": [("gpt-6.2-astra", lvl) for lvl in ("low", "medium", "high")]
             + [("gpt-6-luna", lvl) for lvl in ("low", "high")],
    "claude": [(m, lvl) for m in ("sonnet", "opus") for lvl in ("low", "medium", "high")],
}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def http(base: str, path: str, body: dict | None = None, timeout: float = 60.0) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method="POST" if data is not None else "GET",
                                 headers={"X-Liv": "1", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


class Bench:
    def __init__(self, out: Path):
        deck = _TMP / "bench.html"
        create_starter_html(deck, title="Bench Deck")
        self.deck = deck
        self.bg = Background(deck, port=free_port(), register=True).__enter__()
        self.base = self.bg.base
        self.out = out
        self.rows: list[dict] = []

    def close(self) -> None:
        self.bg.__exit__(None, None, None)

    def ld(self) -> str:
        from liv import agent
        return agent._liv_cmd_prefix()

    def tool_prompt(self) -> str:
        return (f"Run this shell command and reply with only the number of slides it lists: "
                f"{self.ld()} outline {self.deck}")

    def turn(self, agent: str, prompt: str, *, choice: tuple | None = None, new_chat=False, timeout=240.0) -> dict:
        """One turn; ``choice`` = (model, effort) sent with it (None: the stored choice applies)."""
        body = {"prompt": prompt, "agent": agent, "new_chat": new_chat}
        if choice is not None:
            body["model"], body["effort"] = choice
        t0 = time.monotonic()
        st, res = http(self.base, "/api/agent/send", body)
        if st != 200:
            return {"status": "refused", "http": st, "error": res.get("error"), "wall_s": 0.0}
        while time.monotonic() - t0 < timeout:
            state = self.bg.session.agent.snapshot()
            if not state["running"]:
                break
            time.sleep(0.05)
        else:
            http(self.base, "/api/agent/cancel", {})
        wall = time.monotonic() - t0
        msg = self.bg.session.agent.snapshot()["messages"][-1]
        sess = self.bg.session.agent.sessions.get(agent)
        return {"status": msg["status"], "wall_s": round(wall, 2), "first_output_s": msg.get("first_output_s"),
                "text": (msg.get("text") or "")[:80], "error": (msg.get("error") or "")[:200] or None,
                "model": msg.get("model"), "effort": msg.get("effort"), "args_model": msg.get("args_model"),
                "args_effort": msg.get("args_effort"), "cli_model": msg.get("cli_model"), "session": sess}

    def record(self, row: dict) -> None:
        self.rows.append(row)
        with self.out.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
        print(json.dumps(row), flush=True)

    def wait_warm(self, timeout: float = 30.0) -> float | None:
        """Seconds until the prewarmed agy worker for the stored choice is up (None if it never came)."""
        runner, t0 = self.bg.session.agent, time.monotonic()
        while time.monotonic() - t0 < timeout:
            w = runner._warm
            if w is not None and w.is_alive():
                return round(time.monotonic() - t0, 2)
            time.sleep(0.05)
        return None


def codex_turn_context(thread_id: str | None) -> dict:
    if not thread_id:
        return {}
    for f in (Path.home() / ".codex" / "sessions").rglob(f"*{thread_id}*.jsonl"):
        ctx = {}
        for ln in f.read_text(encoding="utf-8").splitlines():
            o = json.loads(ln)
            if o.get("type") == "turn_context":
                ctx = {"model": o["payload"].get("model"), "effort": o["payload"].get("effort")}
        return ctx
    return {}


def verify(b: Bench, agents: list[str]) -> None:
    for agent in agents:
        st, info = http(b.base, f"/api/agent/models?agent={agent}")
        if st != 200 or not info.get("available"):
            b.record({"phase": "verify", "agent": agent, "status": "unavailable", "info": info.get("error")})
            continue
        models = info["models"]
        ref = next((m for m in models if len(m["efforts"]) == max(len(x["efforts"]) for x in models)), None)
        cases = [(m["id"], None) for m in models] + [(ref["id"], lvl) for lvl in (ref["efforts"] if ref else [])]
        cases.insert(0, (None, None))
        for model, effort in cases:
            r = b.turn(agent, P_REPLY, choice=(model, effort), new_chat=True)
            if agent == "codex":
                r["codex_turn_context"] = codex_turn_context(r.get("session"))
            b.record({"phase": "verify", "agent": agent, "ask_model": model, "ask_effort": effort, **r})
        # a level the model does not take: refused before any CLI runs
        bad_model = next((m for m in models if len(m["efforts"]) < len(("low", "medium", "high", "xhigh", "max", "ultra"))), models[0] if models else None)
        bad_level = next((lvl for lvl in ("max", "ultra", "xhigh") if bad_model and lvl not in bad_model["efforts"]), "max")
        st, res = http(b.base, "/api/agent/choose", {"agent": agent, "model": bad_model["id"] if bad_model else None, "effort": bad_level})
        b.record({"phase": "verify-bad", "agent": agent, "ask_model": bad_model and bad_model["id"], "ask_effort": bad_level,
                  "http": st, "error": res.get("error")})
        st, res = http(b.base, "/api/agent/choose", {"agent": agent, "model": None, "effort": "bogus"})
        b.record({"phase": "verify-bad", "agent": agent, "ask_model": None, "ask_effort": "bogus", "http": st, "error": res.get("error")})


def timing(b: Bench, agents: list[str], repeats: int) -> None:
    for rnd in range(repeats):
        for agent in agents:
            for model, effort in TIMING.get(agent, []):
                if agent == "agy":                          # the warm worker: start it, then two turns on it
                    http(b.base, "/api/agent/reset", {})
                    st, res = http(b.base, "/api/agent/choose", {"agent": agent, "model": model, "effort": effort})
                    spawn = b.wait_warm() if st == 200 else None
                    r1 = b.turn(agent, P_REPLY)
                    r2 = b.turn(agent, b.tool_prompt())
                    b.record({"phase": "time", "round": rnd, "agent": agent, "ask_model": model, "ask_effort": effort,
                              "prompt": "reply", "warm_start_s": spawn, **r1})
                    b.record({"phase": "time", "round": rnd, "agent": agent, "ask_model": model, "ask_effort": effort,
                              "prompt": "liv outline", **r2})
                else:                                       # one process per turn: a fresh chat each time
                    for name, prompt in (("reply", P_REPLY), ("liv outline", b.tool_prompt())):
                        r = b.turn(agent, prompt, choice=(model, effort), new_chat=True)
                        b.record({"phase": "time", "round": rnd, "agent": agent, "ask_model": model,
                                  "ask_effort": effort, "prompt": name, **r})


def table(rows: list[dict]) -> str:
    groups: dict[tuple, list[dict]] = {}
    for r in rows:
        if r.get("phase") == "time":
            groups.setdefault((r["agent"], r["ask_model"], r["ask_effort"], r["prompt"]), []).append(r)
    lines = ["| agent | model | effort | prompt | n ok | median wall s | median first output s | warm start s |",
             "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for (agent, model, effort, prompt), rs in groups.items():
        ok = [r for r in rs if r["status"] == "done"]
        med = lambda xs: f"{statistics.median(xs):.1f}" if xs else "-"  # noqa: E731
        lines.append(f"| {agent} | {model} | {effort} | {prompt} | {len(ok)}/{len(rs)} | "
                     f"{med([r['wall_s'] for r in ok])} | {med([r['first_output_s'] for r in ok if r.get('first_output_s') is not None])} | "
                     f"{med([r['warm_start_s'] for r in rs if r.get('warm_start_s') is not None])} |")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["verify", "time", "both"])
    ap.add_argument("--agents", default="agy,codex,claude")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--out", default=str(_TMP / "bench.jsonl"))
    a = ap.parse_args()
    agents = [x for x in a.agents.split(",") if x]
    b = Bench(Path(a.out))
    print(f"deck {b.deck}, server {b.base}, results {a.out}", file=sys.stderr)
    try:
        if a.what in ("verify", "both"):
            verify(b, agents)
        if a.what in ("time", "both"):
            timing(b, agents, a.repeats)
            print(table(b.rows))
    finally:
        b.close()


if __name__ == "__main__":
    main()
