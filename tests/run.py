"""Run the suite as several pytest processes side by side, one group of test files each (stdlib only).

    .venv/bin/python tests/run.py -q                                      # whole suite in 3 processes
    .venv/bin/python tests/run.py -q -x -k selection                      # anything else goes to every pytest as it is
    .venv/bin/python tests/run.py -q tests/test_ui.py tests/test_lint.py  # only these files
    .venv/bin/python tests/run.py -j 4 --groups                           # how 4 processes would split it, and nothing run

Most of the suite's time is spent waiting on browsers (the editor in Playwright's Chromium, headless Chrome for
exports and HTML imports), so processes side by side finish in about the time of the slowest group.  Files are
never split: each one runs whole in one process, so a file's fixtures, fixed ports and order stay as in one plain
`pytest` run, which keeps working as before.  Groups are balanced by WEIGHTS, the seconds each file took in one
process (a new file counts as NEW_FILE seconds until it is added there).

Each group prints one line when it ends, and its whole output when it failed; then a summary.  The exit code is
pytest's: 0 when every group passed, else the worst code of a group.  With `-x` the first group that fails stops the
others.  Each group keeps its own pytest cache (`.pytest_cache/parallel-<n>`), so `--lf` reruns the failures of the
same split.
"""
from __future__ import annotations

import argparse
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"

# Seconds per file in one process (pytest --durations=0, mean of 4 runs, 2026-12-08; test_auto_import_and_agent.py
# timed alone, median of 4, after it grew in e5327ae). Only the balance depends on them.
WEIGHTS = {
    "test_ui.py": 80.3, "test_build.py": 30.5, "test_writeback.py": 21.3, "test_html_import.py": 19.1,
    "test_close_lifecycle.py": 15.2, "test_auto_import_and_agent.py": 15.5, "test_cache.py": 8.4, "test_faithful.py": 7.5,
    "test_refs.py": 7.1, "test_m4_app_import.py": 6.2, "test_handoff.py": 6.1, "test_security_probes.py": 6.0,
    "test_m3_ui.py": 6.0, "test_sel.py": 5.8, "test_guide.py": 5.6, "test_m2_ui.py": 5.3, "test_figs.py": 5.0,
    "test_m2_server_cli.py": 4.8, "test_session.py": 4.4, "test_weekly.py": 2.6, "test_making.py": 2.6,
    "test_pptx.py": 1.8, "test_m3_server_cli.py": 1.6, "test_figs_code.py": 1.3, "test_chrome.py": 1.3,
    "test_remote_export.py": 1.1, "test_ops.py": 0.7, "test_parallel.py": 0.7, "test_htmldoc_bundle.py": 0.4,
    "test_dual_storage.py": 0.4, "test_lint.py": 0.4, "test_importer.py": 0.3, "test_model.py": 0.2, "test_widgets.py": 0.1,
}
NEW_FILE = 5.0
# pytest options whose value is the next argument (so that value is never taken for a file to run)
TAKES_VALUE = {"-k", "-m", "-p", "-o", "-c", "-W", "--rootdir", "--basetemp", "--durations", "--durations-min",
               "--deselect", "--ignore", "--ignore-glob", "--maxfail", "--tb", "--confcutdir", "--log-level",
               "--junit-xml", "--junitxml", "--override-ini", "--capture", "--import-mode", "-r"}
OUTCOMES = ("failed", "passed", "skipped", "deselected", "xfailed", "xpassed", "warnings", "warning", "errors", "error")


def split_args(args: list[str]) -> tuple[list[str], list[str]]:
    """(the files or node ids to run, every other argument for pytest)."""
    targets, rest, value_next = [], [], False
    for arg in args:
        if value_next:
            rest.append(arg)
            value_next = False
        elif arg.startswith("-"):
            rest.append(arg)
            value_next = arg in TAKES_VALUE
        elif (ROOT / arg.split("::")[0]).exists() or Path(arg.split("::")[0]).exists():
            targets.append(arg)
        else:
            rest.append(arg)
    return targets, rest


def units(targets: list[str]) -> dict[str, list[str]]:
    """Test file (relative to the repository) -> what to pass for it: the file itself, or the node ids given in it."""
    found: dict[str, list[str]] = {}
    if not targets:
        targets = ["tests"]
    for target in targets:
        path_part, _, node = target.partition("::")
        path = (Path(path_part) if Path(path_part).exists() else ROOT / path_part).resolve()
        files = sorted(path.rglob("test_*.py")) if path.is_dir() else [path]
        for f in files:
            rel = str(f.relative_to(ROOT)) if f.is_relative_to(ROOT) else str(f)
            if node:
                found.setdefault(rel, []).append(f"{rel}::{node}")
            else:
                found[rel] = [rel]
    return found


def balance(files: dict[str, list[str]], n: int) -> list[list[str]]:
    """Longest first, each file to the lightest group so far."""
    groups: list[tuple[float, list[str]]] = [(0.0, []) for _ in range(max(1, min(n, len(files))))]
    for rel in sorted(files, key=lambda r: (-WEIGHTS.get(Path(r).name, NEW_FILE), r)):
        k = min(range(len(groups)), key=lambda i: groups[i][0])
        weight, members = groups[k]
        groups[k] = (weight + WEIGHTS.get(Path(rel).name, NEW_FILE), members + [rel])
    return [members for _, members in groups if members]


def outcome(text: str) -> str:
    """pytest's last summary line ("3 failed, 120 passed in 81.2s"), without its ===="""
    for line in reversed(text.splitlines()):
        line = line.strip().strip("=").strip()
        if re.search(r"\b(passed|failed|error|errors|no tests ran|skipped|deselected)\b.* in [0-9.]+s", line):
            return line
    return "(no pytest summary)"


def counts(summary: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for number, word in re.findall(r"(\d+) (" + "|".join(OUTCOMES) + r")\b", summary):
        word = {"warning": "warnings", "error": "errors"}.get(word, word)
        out[word] = out.get(word, 0) + int(number)
    return out


def worst(codes: list[int]) -> int:
    """0 when all passed; a group with no tests (5) only counts when no group ran any."""
    real = [c for c in codes if c != 5]
    if not real:
        return 5
    for code in (2, 3, 4, 1):                          # interrupted, internal error, usage error, then test failures
        if code in real:
            return code
    return 0 if not any(real) else 1                   # a process killed by a signal (negative code) is a failure


def exits_first(args: list[str]) -> bool:
    return any(a in ("-x", "--exitfirst") or re.fullmatch(r"-[qvsl]*x[qvsl]*", a) for a in args)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], add_help=False, allow_abbrev=False)
    parser.add_argument("-j", "--jobs", type=int, default=3, help="pytest processes side by side (default 3)")
    parser.add_argument("--groups", action="store_true", help="print the split and run nothing")
    parser.add_argument("--runner-help", action="help", help="this help (pytest's own -h goes to pytest)")
    mine, passthrough = parser.parse_known_args(argv)
    if "--" in passthrough:
        passthrough.remove("--")
    targets, pytest_args = split_args(passthrough)
    files = units(targets)
    groups = balance(files, mine.jobs)
    if mine.groups:
        for i, members in enumerate(groups, 1):
            seconds = sum(WEIGHTS.get(Path(m).name, NEW_FILE) for m in members)
            print(f"group {i}: about {seconds:.0f} s  {' '.join(members)}")
        return 0

    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT / "src"), *([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])])
    print(f"{len(groups)} pytest processes: {', '.join(str(len(g)) for g in groups)} files")
    started = time.monotonic()
    running = []
    cached = not any(a.endswith("no:cacheprovider") for a in pytest_args)
    for i, members in enumerate(groups, 1):
        log = tempfile.TemporaryFile(mode="w+", encoding="utf-8")
        command = [sys.executable, "-m", "pytest", *[node for m in members for node in files[m]],
                   *(["-o", f"cache_dir=.pytest_cache/parallel-{i}"] if cached else []), *pytest_args]
        proc = subprocess.Popen(command, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, text=True)
        running.append((i, members, proc, log, time.monotonic()))
    results, stopped = [], set()
    try:
        pending = list(running)
        while pending:
            for item in list(pending):
                i, members, proc, log, t0 = item
                if proc.poll() is None:
                    continue
                pending.remove(item)
                log.seek(0)
                text = log.read()
                log.close()
                if i in stopped:
                    print(f"group {i}: stopped by -x", flush=True)
                    continue
                summary = outcome(text)
                results.append((i, proc.returncode, summary))
                print(f"group {i} ({len(members)} files, {time.monotonic() - t0:.0f} s): {summary}"
                      f"{'' if proc.returncode in (0, 5) else f'  [exit {proc.returncode}]'}", flush=True)
                if proc.returncode not in (0, 5):
                    print(f"----- group {i}: {' '.join(members)}\n{text.rstrip()}\n----- end of group {i}", flush=True)
                    if exits_first(pytest_args):
                        for j, _, other, _, _ in pending:
                            other.send_signal(signal.SIGINT)    # as Ctrl-C: pytest stops and runs its teardown
                            stopped.add(j)
            time.sleep(0.2)
    except KeyboardInterrupt:                           # Ctrl-C reached every pytest too: let them tear down
        for _, _, proc, _, _ in running:
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                proc.terminate()
        print("interrupted")
        return 2
    total: dict[str, int] = {}
    for _, _, summary in results:
        for word, number in counts(summary).items():
            total[word] = total.get(word, 0) + number
    code = worst([c for _, c, _ in results])
    shown = ", ".join(f"{total[w]} {w[:-1] if total[w] == 1 and w == 'warnings' else w}" for w in ("failed", "errors", "passed", "skipped", "deselected", "xfailed", "xpassed", "warnings") if total.get(w))
    verdict = "all passed" if code in (0,) else f"exit {code}"
    halted = f", {len(stopped)} stopped by -x" if stopped else ""
    print(f"{len(groups)} processes in {time.monotonic() - started:.0f} s{halted}: {shown or 'nothing ran'} ({verdict})")
    return code


if __name__ == "__main__":
    sys.exit(main())
