"""Notice file changes by polling sizes and mtimes: no extra dependency, and it works on every file system
(Dropbox, network shares, editors that replace files).  A change made by Claude Code or any editor shows up within
one poll interval (0.3 s by default)."""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Callable, Iterable

Fingerprint = dict[str, tuple[int, int]]


def fingerprint(paths: Iterable[Path]) -> Fingerprint:
    """path -> (mtime_ns, size) of every existing file given (folders are walked, hidden files skipped)."""
    out: Fingerprint = {}
    for path in paths:
        path = Path(path)
        if path.is_dir():
            for root, dirs, files in os.walk(path):
                dirs[:] = [d for d in dirs if not d.startswith(".") and d != "__pycache__"]
                for name in files:
                    if name.startswith("."):
                        continue
                    _add(out, Path(root) / name)
        else:
            _add(out, path)
    return out


def _add(out: Fingerprint, path: Path) -> None:
    try:
        stat = path.stat()
    except OSError:
        return
    out[str(path)] = (stat.st_mtime_ns, stat.st_size)


def changed(before: Fingerprint, after: Fingerprint) -> list[str]:
    return sorted(p for p in set(before) | set(after) if before.get(p) != after.get(p))


class Watcher:
    """Call ``on_change(changed_paths)`` whenever the fingerprint of ``roots()`` differs from the last poll.
    ``roots`` is a function so the watched set can follow the deck (new figures, new recipe files)."""

    def __init__(self, roots: Callable[[], Iterable[Path]], on_change: Callable[[list[str]], None], interval: float = 0.3):
        self.roots, self.on_change, self.interval = roots, on_change, interval
        self.last = fingerprint(self.roots())
        self.paused = False
        self.stopped = False

    def resync(self) -> None:
        """Take the current state as the baseline (after the server itself wrote a file)."""
        self.last = fingerprint(self.roots())

    def poll(self) -> list[str]:
        now = fingerprint(self.roots())
        diff = changed(self.last, now)
        self.last = now
        if diff and not self.paused:
            self.on_change(diff)
        return diff

    def stop(self) -> None:
        self.stopped = True

    def run(self) -> None:
        while not self.stopped:
            time.sleep(self.interval)
            if self.stopped:
                return
            try:
                self.poll()
            except Exception:                       # noqa: BLE001 - keep watching whatever happens
                import traceback
                traceback.print_exc()
