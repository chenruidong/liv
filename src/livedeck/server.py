"""The editor server: one deck folder, served to the browser, kept in sync with ``deck.yaml`` in both directions.

    livedeck serve DIR            # http://127.0.0.1:8781/ (editor), /present (projector), /print (what the PDF prints)

Browser -> file: every edit is one op (ops.py) applied to the ruamel document and written atomically; the op is
journalled and the new resolved deck is pushed to every open page over server-sent events.  File -> browser: a
watcher polls deck.yaml, theme.yaml and the figure folders every 0.3 s, so an edit by Claude Code or any editor
shows up within a second (a YAML error becomes a banner while the last good deck stays on screen).

Access log: ``run()`` attaches ``accesslog.py``, a copy of apps-dashboard's module (keep it verbatim; the dashboard
flags an old copy).  One line per request under ``~/Library/Logs/tailnet-access/livedeck/`` with the route class from
``ROUTES`` (never the path or query), the Tailscale login and device address; only on a Mac whose apps-dashboard has
made that directory, and only when the editor bound ``DEFAULT_PORT`` (8781, the port published on the tailnet): an
editor moved on to another port, ``Background`` and the tests log nothing.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import urllib.parse
import os
import re
import select
import socket
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from pathlib import Path

from . import export as export_mod
from . import ops as ops_mod
from .accesslog import AccessLog, attach
from .httpbase import DEFAULT_PORT, PORT_TRIES, App, HttpError, Revision, serve
from .model import Deck, DeckChanged, DeckError, deck_lock
from .watch import Watcher

WEB = Path(__file__).resolve().parent / "web"
STATE_DIR = ".livedeck"
EARLIER_PORTS = range(8765, DEFAULT_PORT)
"""Where editors ran before 8781 was the default (8765 for ``serve``, 8780 in the weekly decks' launch.json)."""
ROUTES = [("/", "page"), ("/index.html", "page"), ("/present*", "page.present"), ("/print*", "page.print"),
          ("/snapshot*", "page.print"), ("/handout*", "page.handout"), ("/web", "static"), ("/web/*", "static"),
          ("/favicon.ico", "static"), ("/files/*", "files"), ("/events", "events"), ("/api/health", "health"),
          ("/api/deck", "api.deck"), ("/api/state", "api.state"), ("/api/layout", "api.layout"), ("/api/op", "api.op"),
          ("/api/ops", "api.op"), ("/api/undo", "api.undo"), ("/api/redo", "api.undo"), ("/api/save", "api.save"),
          ("/api/export", "api.export"), ("/api/reload", "api.reload"), ("/api/files", "api.files"),
          ("/api/upload", "api.upload"), ("/api/figure/set", "api.figure.redraw"),
          ("/api/figure/undo", "api.figure.redraw"), ("/api/figure*", "api.figure"), ("/api/*", "api")]
"""Route classes of the access log (exact paths, or prefixes ending in *; first match wins), never the path itself:
``events`` is a page's server-sent event stream (one line when it closes), ``api.state`` the editor's posts of the
selection and ``livedeck sel`` reading it, ``api.layout`` the editor's own posts after a render, ``health`` other
livedeck commands asking which deck runs here."""


def _now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _when(text) -> dt.datetime | None:
    """The time in a record's ``at`` (ISO, with its offset), or None."""
    try:
        when = dt.datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return when if when.tzinfo else when.astimezone()


def _lint(resolved: dict, measured: dict | None) -> list[dict]:
    try:
        from . import lint as lint_mod
    except ImportError:                                 # the lint module is optional while it is being written
        return []
    try:
        return lint_mod.lint(resolved, measured)
    except Exception as error:                          # noqa: BLE001 - a lint bug must never take the editor down
        traceback.print_exc()
        return [{"slide": None, "el": None, "rule": "lint_error", "level": "warning", "value": None,
                 "message": f"lint failed: {type(error).__name__}: {error}", "fix": None}]


class Session:
    """One deck folder: the document, its file, the undo stacks, the watcher and the revision counter."""

    def __init__(self, deck_dir: Path):
        self.dir = Path(deck_dir).resolve()
        self.path = self.dir / "deck.yaml"
        if not self.path.exists():
            raise DeckError(f"no deck.yaml in {self.dir}")
        self.lock = threading.RLock()
        self.fig_lock = threading.Lock()                 # one figure redraw at a time
        self.rev = Revision()
        self.deck: Deck | None = None
        self.error: str | None = None
        self.undo: list[dict] = []
        self.redo: list[dict] = []
        self.written_sha: str | None = None
        self.bad_text: str | None = None                # the file text behind `error`, so catch_up reads it once
        self.state_dir = self.dir / STATE_DIR
        self.state_dir.mkdir(exist_ok=True)
        self.state = self._read_json("state.json") or {}   # what the editor has selected (set_state, `livedeck sel`)
        self.pages: dict[str, int] = {}                 # editor pages with an open event stream, by their tab id
        self.state_seq = 0                              # moves when the record or its page's being open does (wait)
        self.measured = None                      # a browser posts the measured layout after its first render
        self.last_lint: str | None = None
        self.port: int | None = None
        self.reload("start")
        self.watcher = Watcher(self.roots, self.on_files_changed, interval=0.3)

    # ------------------------------------------------------------------------------------------------ files ---
    def _read_json(self, name: str):
        try:
            return json.loads((self.state_dir / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _write_json(self, name: str, data) -> None:
        from .yamlio import write_atomic
        write_atomic(self.state_dir / name, json.dumps(data, ensure_ascii=False, indent=1))

    def roots(self) -> list[Path]:
        paths = [self.path]
        theme = self.dir / "theme.yaml"
        if theme.exists():
            paths.append(theme)
        dirs, files = set(), set()
        if self.deck is not None:
            for slide in self.deck.plain().get("slides") or []:
                if not isinstance(slide, dict):
                    continue
                srcs = []
                figs = slide.get("figures") or ([slide["figure"]] if slide.get("figure") else [])
                for fig in figs:
                    srcs.append(fig.get("src") if isinstance(fig, dict) else fig)
                if slide.get("hero"):
                    srcs.append(slide["hero"])
                for extra in slide.get("extras") or []:
                    if isinstance(extra, dict) and extra.get("src"):
                        srcs.append(extra["src"])
                for src in srcs:
                    if not src:
                        continue
                    folder = (self.dir / str(src)).parent
                    if (folder / "figure.yaml").is_file():   # a figure cache folder: its image and card, not its data
                        files.update({self.dir / str(src), folder / "figure.yaml", folder / "settings.json"})
                    else:
                        dirs.add(folder)
        if not dirs and not files and (self.dir / "figures").is_dir():
            dirs.add(self.dir / "figures")
        return paths + sorted(dirs) + sorted(files)

    def file_text(self) -> str:
        return self.path.read_text(encoding="utf-8")

    def reload(self, reason: str) -> None:
        with self.lock:
            try:
                text = self.file_text()
                self.deck = Deck.from_text(text, self.path)
                self.error = None
                if self.measured is None:                   # the lint before any measurement: the first layout post
                    self.last_lint = json.dumps(_lint(self.deck.resolved(), None), sort_keys=True)   # bumps only if it adds
            except DeckError as error:
                self.error, self.bad_text = str(error), text
            except OSError as error:
                self.error = f"cannot read deck.yaml: {error}"
            self.rev.bump(None if reason == "start" else reason)

    def on_files_changed(self, changed: list[str]) -> None:
        names = [Path(p).name for p in changed]
        with self.lock:
            if str(self.path) in changed:
                try:
                    sha = hashlib.sha1(self.file_text().encode("utf-8")).hexdigest()
                except OSError:
                    sha = None
                if sha is not None and sha == self.written_sha:
                    changed = [p for p in changed if p != str(self.path)]
                    if not changed:
                        return
                else:
                    self.reload(f"deck.yaml changed on disk")
                    return
            if any(n == "theme.yaml" for n in names) or any(p for p in changed if p != str(self.path)):
                self.reload(f"updated: {', '.join(names[:4])}{' …' if len(names) > 4 else ''}")

    # ---------------------------------------------------------------------------------------------- payload ---
    def git_info(self) -> dict | None:
        try:
            top = subprocess.run(["git", "-C", str(self.dir), "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=5)
            if top.returncode != 0:
                return None
            branch = subprocess.run(["git", "-C", str(self.dir), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, timeout=5).stdout.strip()
            head = subprocess.run(["git", "-C", str(self.dir), "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=5).stdout.strip()
            status = subprocess.run(["git", "-C", str(self.dir), "status", "--porcelain", "--", "."], capture_output=True, text=True, timeout=5).stdout
            return {"branch": branch, "head": head, "changed": bool(status.strip()), "top": top.stdout.strip()}
        except (OSError, subprocess.SubprocessError):
            return None

    def payload(self) -> dict:
        with self.lock:
            resolved = self.deck.resolved() if self.deck is not None else {"slides": [], "theme": {}, "agenda": [], "meta": {}}
            findings = [f.as_dict() for f in (self.deck.findings if self.deck is not None else [])]
            return {
                "rev": self.rev.rev, "deck": resolved, "lint": _lint(resolved, self.measured) if self.deck else [],
                "findings": findings, "error": self.error, "state": self.state, "state_open": self.state_open(),
                "can_undo": bool(self.undo), "can_redo": bool(self.redo), "git": self.git_info(),
                "messages": self.rev.messages[-12:], "dir": str(self.dir), "file": str(self.path),
                "journal": self._journal_tail(8),
            }

    def _journal_tail(self, n: int) -> list[dict]:
        try:
            lines = (self.state_dir / "journal.jsonl").read_text(encoding="utf-8").splitlines()[-n:]
            return [json.loads(line) for line in lines if line.strip()]
        except (OSError, ValueError):
            return []

    # ------------------------------------------------------------------------------------------------- ops ---
    def catch_up(self) -> None:
        """Read deck.yaml again when it is not the text in memory: another writer (an agent's `livedeck op`, a redraw)
        wrote it less than one watcher poll ago, and an op applied to the old copy would undo their edit."""
        try:
            text = self.file_text()
        except OSError:
            return
        if text == (self.deck.text if self.deck is not None and not self.error else self.bad_text):
            return
        self.reload("deck.yaml changed on disk")
        self.watcher.resync()

    def apply(self, body) -> dict:
        ops_list = body if isinstance(body, list) else [body]
        with self.lock:
            for _ in range(20):
                self.catch_up()
                if self.deck is None or self.error:
                    raise HttpError(409, f"deck.yaml does not load, so nothing is written until it is fixed: {self.error}")
                before = self.deck.text
                try:
                    summaries = ops_mod.apply_all(self.deck, ops_list)
                except ops_mod.OpError as error:
                    raise HttpError(409, str(error)) from None
                try:
                    after = self.deck.save()
                    break
                except DeckChanged:                           # written between the read and the write: again on theirs
                    continue
                except DeckError as error:
                    self.deck = Deck.from_text(before, self.path)
                    raise HttpError(500, str(error)) from None
            else:
                raise HttpError(409, "deck.yaml kept changing while this edit was written: try again")
            self.deck.findings = self.deck.check()
            self.written_sha = hashlib.sha1(after.encode("utf-8")).hexdigest()
            self.undo.append({"before": before, "after": after, "summary": "; ".join(summaries)})
            self.undo = self.undo[-200:]
            self.redo.clear()
            self._journal(ops_list, summaries)
            self.watcher.resync()
            self.error = None
            summary = "; ".join(summaries)
            self.rev.bump(summary)
            return {"rev": self.rev.rev, "summary": summary}

    def _journal(self, ops_list: list[dict], summaries: list[str]) -> None:
        try:
            with (self.state_dir / "journal.jsonl").open("a", encoding="utf-8") as fh:
                for op, summary in zip(ops_list, summaries):
                    fh.write(json.dumps({"t": _now(), "op": op, "summary": summary}, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def step(self, direction: str) -> dict:
        with self.lock:
            stack, other = (self.undo, self.redo) if direction == "undo" else (self.redo, self.undo)
            if not stack:
                raise HttpError(409, f"nothing to {direction}")
            entry = stack[-1]
            expected, restore = (entry["after"], entry["before"]) if direction == "undo" else (entry["before"], entry["after"])
            from .yamlio import write_atomic
            with deck_lock(self.dir):                          # the check and the write as one step
                if self.file_text() != expected:
                    raise HttpError(409, f"deck.yaml changed outside the editor since that edit, so {direction} would overwrite it")
                write_atomic(self.path, restore)
            self.written_sha = hashlib.sha1(restore.encode("utf-8")).hexdigest()
            other.append(stack.pop())
            self.deck = Deck.from_text(restore, self.path)
            self.error = None
            self.watcher.resync()
            summary = f"{direction}: {entry['summary']}"
            self._journal([{"op": direction}], [summary])
            self.rev.bump(summary)
            return {"rev": self.rev.rev, "summary": summary}

    def set_state(self, body: dict) -> dict:
        """Record what the user has selected in the editor (``.livedeck/state.json``; ``livedeck sel`` and the prompt
        hook read it): ``{slide, step, selection, selections, tab, at, n, rev}``; several elements selected at once are
        ``selections`` (their ids, two or more) with ``selection`` null.  Only the page the user is using writes it:

        * ``ago`` (ms): the user's click or key in page ``tab``, that long before the post (the page's own clock
          measures it, so a device whose clock is off records the right time).  It becomes the record, with that
          time, unless another page holds a newer one (a page left in the background posting late);
        * ``adopt``: the page that made the record is closed, and this open page shows the same selection (a reload)
          or the record names a slide or element the deck no longer has: the record moves to it, keeping its time
          when the selection is the same.  Refused while the page that made it is open;
        * neither: the page that holds the record corrects it without a user action (the selected element was
          removed, an op selected the element it made).  From any other page it is a re-render: ignored.

        A re-render or a background page therefore never overwrites the selection.  Returns ``{state, open}`` (and
        ``kept: true`` when the post was ignored)."""
        with self.lock:
            new = {k: body.get(k) for k in ("slide", "step", "selection")}
            many = body.get("selections")
            new["selections"] = [str(x) for x in many] if isinstance(many, list) and len(many) > 1 else None
            if new["selections"]:
                new["selection"] = None
            tab = str(body["tab"])[:40] if body.get("tab") else None
            old = self.state
            same = all(old.get(k) == new[k] for k in new)
            other = tab is not None and tab != old.get("tab")
            now = dt.datetime.now().astimezone()
            before = _when(old.get("at"))
            ago = body.get("ago")
            if isinstance(ago, (int, float)) and not isinstance(ago, bool):
                when = now - dt.timedelta(milliseconds=min(max(float(ago), 0.0), 7 * 86400e3))
                if other and before is not None and when < before:
                    return {"state": old, "open": self.state_open(), "kept": True}
            elif body.get("adopt"):
                if other and self.state_open():
                    return {"state": old, "open": True, "kept": True}
                when = before if same and before is not None else now
            elif other:
                return {"state": old, "open": self.state_open(), "kept": True}
            else:
                when = before if same and before is not None else now
            self.state = {**new, "tab": tab, "at": when.isoformat(timespec="seconds"),
                          "n": int(old.get("n") or 0) + 1, "rev": self.rev.rev}
            self._write_json("state.json", self.state)
            self._state_moved()
            return {"state": self.state, "open": self.state_open()}

    def state_open(self) -> bool:
        """Whether the editor page that made the selection record is open now (its event stream is)."""
        tab = self.state.get("tab")
        return bool(tab) and self.pages.get(tab, 0) > 0

    def state_info(self) -> dict:
        """``GET /api/state``: the record, whether the page that made it is still open, and how many editor pages are."""
        with self.lock:
            return {"state": self.state, "open": self.state_open(), "pages": len(self.pages), "rev": self.rev.rev,
                    "dir": str(self.dir)}

    def page_stream(self, tab: str, opened: bool) -> None:
        """An editor page opened or closed its event stream (a page that reconnects holds two for a moment)."""
        if not tab:
            return
        with self.lock:
            was = self.state_open()
            n = self.pages.get(tab, 0) + (1 if opened else -1)
            if n > 0:
                self.pages[tab] = n
            else:
                self.pages.pop(tab, None)
            if was != self.state_open():                       # the other pages hear that the record's page closed
                self._state_moved()

    def _state_moved(self) -> None:
        with self.rev.cond:                                  # every open page hears of it (`event: state`)
            self.state_seq += 1
            self.rev.cond.notify_all()

    def wait(self, rev: int, seq: int, timeout: float = 15.0) -> tuple[int, int]:
        """Block until the revision or the selection record (``state_seq``) moves; returns both as they are now."""
        with self.rev.cond:
            self.rev.cond.wait_for(lambda: self.rev.rev != rev or self.state_seq != seq, timeout=timeout)
            return self.rev.rev, self.state_seq

    def set_layout(self, measured: dict) -> dict:
        """Store the browser's measured page model; when it changes the lint, push the new findings to every page."""
        with self.lock:
            if not (isinstance(measured, dict) and measured.get("slides")):
                return {}
            merged = dict(self.measured or {})
            merged.update({k: v for k, v in measured.items() if k != "slides"})
            merged["slides"] = {**((self.measured or {}).get("slides") or {}), **measured["slides"]}
            self.measured = merged
            self._write_json("layout.json", merged)
            findings = _lint(self.deck.resolved(), self.measured) if self.deck else []
            self._write_json("lint.json", findings)
            key = json.dumps(findings, sort_keys=True)
            if key != self.last_lint:
                self.last_lint = key
                self.rev.bump()
            return {"lint": findings}

    def save_git(self, message: str) -> dict:
        info = self.git_info()
        if info is None:
            raise HttpError(409, "this deck is not inside a git repository")
        if not message.strip():
            message = "\n".join(e.get("summary", "") for e in self._journal_tail(20) if e.get("summary")) or "deck edited"
            message = "Deck: " + message.splitlines()[0][:60] + ("\n\n" + message if "\n" in message else "")
        files = [p for p in ("deck.yaml", "theme.yaml", "figures", "recipes") if (self.dir / p).exists()]
        add = subprocess.run(["git", "-C", str(self.dir), "add", "--", *files], capture_output=True, text=True)
        if add.returncode != 0:
            raise HttpError(500, add.stderr.strip() or "git add failed")
        commit = subprocess.run(["git", "-C", str(self.dir), "commit", "-q", "-m", message, "--", *files], capture_output=True, text=True)
        if commit.returncode != 0:
            raise HttpError(409, (commit.stdout + commit.stderr).strip() or "nothing to commit")
        head = subprocess.run(["git", "-C", str(self.dir), "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
        self.rev.bump(f"saved as commit {head}")
        return {"commit": head, "message": message}

    def export(self, final: bool = False, handout: bool = False, out: str | None = None) -> dict:
        if self.port is None:
            raise HttpError(500, "the server port is not known yet")
        name = out or self._default_pdf_name(handout)
        target = Path(name) if Path(name).is_absolute() else self.dir / "build" / name
        self._guard(target)
        result = export_mod.export_pdf(f"http://127.0.0.1:{self.port}", target, steps="final" if final else "all", handout=handout)
        self.rev.bump(f"exported {target.name} ({result.get('pages', '?')} pages, {result['seconds']} s)")
        return result

    def list_files(self) -> dict:
        """Image files under the deck folder (for the figure picker), newest first."""
        from .model import IMAGE_SUFFIXES
        out = []
        for path in self.dir.rglob("*"):
            rel = path.relative_to(self.dir)
            if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES and not any(part.startswith(".") or part == "build" for part in rel.parts):
                stat = path.stat()
                out.append({"path": rel.as_posix(), "bytes": stat.st_size, "mtime": stat.st_mtime})
        out.sort(key=lambda f: -f["mtime"])
        return {"files": out[:500]}

    def upload(self, body: dict) -> dict:
        """Save a dropped image (base64) under figures/; returns its relative path."""
        import base64
        name = re.sub(r"[^A-Za-z0-9._-]+", "-", str(body.get("name") or "figure.png")).strip("-") or "figure.png"
        data = base64.b64decode(str(body.get("data", "")).split(",")[-1])
        if not data:
            raise HttpError(400, "no file data")
        folder = self.dir / "figures"
        self._guard(folder / name, follow=False)          # figures/ itself linked into a protected folder
        folder.mkdir(exist_ok=True)
        target = folder / name
        stem, suffix = target.stem, target.suffix
        n = 2
        while target.exists() and target.read_bytes() != data:
            target = folder / f"{stem}-{n}{suffix}"
            n += 1
        if not target.exists():
            self._guard(target)
            target.write_bytes(data)
        self.watcher.resync()
        return {"path": target.relative_to(self.dir).as_posix()}

    def _guard(self, path: Path, follow: bool = True) -> None:
        """409 when the folder ``path`` goes in (and, with ``follow``, ``path`` itself) resolves into a folder that
        deck.yaml lists under ``protect``."""
        from . import figs
        try:
            figs.guard(self.dir, figs.protected_roots(self.deck) if self.deck else [], path, follow=follow)
        except figs.FigError as error:
            raise HttpError(409, str(error)) from None

    # ------------------------------------------------------------------------------------------- figures ---
    def _figure_el(self, key, figure) -> tuple[dict, dict]:
        from . import figs
        if self.deck is None:
            raise HttpError(409, f"deck.yaml does not load: {self.error}")
        try:
            slide = figs.find_slide(self.deck.resolved(), str(key or ""))
            return slide, figs.pick_figure(slide, str(key or ""), figure or None)
        except figs.FigError as error:
            raise HttpError(404, str(error)) from None

    def figure_info(self, query: dict) -> dict:
        """The selected figure's file, history and, from the deck's figure provider, its code and settings."""
        from . import figs
        with self.lock:
            slide, el = self._figure_el(query.get("slide"), query.get("figure"))
            deck = self.deck
        out = {"slide": slide["id"], "page": slide["number"], "figure": el["id"], "src": el.get("src"),
               "file": figs.file_info(deck, str(el.get("src") or "")), "history": figs.history_count(deck, el),
               "kept_in": None, "provider": None}
        try:
            prov = figs.provider_for(deck, el)
            if prov is not None:
                out["kept_in"] = prov["settings"]
                out["provider"] = figs.call(prov, deck.dir, "info", figs.provider_name(el))
        except figs.FigError as error:
            out["provider_error"] = str(error)
        return out

    def figure_set(self, body: dict) -> dict:
        """Redraw a figure with settings changed (figs.redraw, no control draw: speed), swap it in, push the deck."""
        from . import figs
        settings = body.get("set") or {}
        if not isinstance(settings, dict) or not settings:
            raise HttpError(400, "set needs an object of settings")
        report = self._figure_job(lambda: figs.redraw(self.dir, str(body.get("slide") or ""), body.get("figure") or None,
                                                      settings_given=settings, control=False, sheet=False,
                                                      via="editor"))
        what = ", ".join(f"{k}={json.dumps(v)}" for k, v in settings.items())
        self._after_figure(f"p{report['page']} {report['figure']}: {what} · redrawn in {report['seconds']} s")
        return {"report": report}

    def figure_undo(self, body: dict) -> dict:
        from . import figs
        out = self._figure_job(lambda: figs.undo_redraw(self.dir, str(body.get("slide") or ""), body.get("figure") or None,
                                                        via="editor"))
        self._after_figure(f"p{out['page']} {out['figure']}: redraw undone")
        return {"undo": {k: out.get(k) for k in ("slide", "page", "figure", "recipe")}}

    def _figure_job(self, job):
        from . import figs
        if not self.fig_lock.acquire(blocking=False):
            raise HttpError(409, "a redraw is still running; try again when it is done")
        try:
            return job()
        except (figs.FigError, ops_mod.OpError, DeckError, OSError) as error:
            raise HttpError(409, str(error)) from None
        finally:
            self.fig_lock.release()

    def _after_figure(self, message: str) -> None:
        with self.lock:
            self.reload(message)
            self.watcher.resync()

    def figure_before(self, query: dict):
        """The file the last redraw of a figure replaced, for the before/after toggle."""
        from . import figs
        with self.lock:
            _, el = self._figure_el(query.get("slide"), query.get("figure"))
            path = figs.previous_file(self.deck, el)
        if path is None:
            return 404, b"no earlier drawing", "text/plain", {}
        import mimetypes
        return 200, path.read_bytes(), mimetypes.guess_type(str(path))[0] or "application/octet-stream", {}

    def _default_pdf_name(self, handout: bool) -> str:
        meta = (self.deck.plain().get("meta") or {}) if self.deck else {}
        title = str(meta.get("title") or self.dir.name)
        slug = re.sub(r"[^A-Za-z0-9]+", "-", title).strip("-").lower() or "deck"
        return f"{slug}{'-handout' if handout else ''}.pdf"


# ---------------------------------------------------------------------------------------------------------- app ---
def _inline_page(name: str, data: dict, extra: dict | None = None) -> bytes:
    html = (WEB / name).read_text(encoding="utf-8")
    payload = json.dumps({**data, **(extra or {})}, ensure_ascii=False).replace("</", "<\\/")
    faces = "\n".join(
        '@font-face{font-family:"%s";src:url("/files/%s");font-weight:%s;font-style:%s;font-display:block}'
        % (str(f.get("family", "")).replace('"', ""), urllib.parse.quote(str(f.get("src", ""))), f.get("weight", 400), f.get("style", "normal"))
        for f in (((data.get("deck") or {}).get("theme") or {}).get("font_faces") or []) if isinstance(f, dict))
    return html.replace("/*LIVEDECK_FONTS*/", faces).replace("/*LIVEDECK_DATA*/null", payload).encode("utf-8")


def build_app(session: Session) -> App:
    app = App()
    app.static["/web/"] = WEB

    def page(name: str, inline: bool):
        def handler(rest: str, query: dict):
            data = session.payload() if inline else {}
            return 200, _inline_page(name, data, {"query": query}), "text/html; charset=utf-8", {}
        return handler

    app.raw["/print"] = page("print.html", inline=True)
    app.raw["/snapshot"] = page("print.html", inline=True)
    app.raw["/handout"] = page("handout.html", inline=True)
    app.raw["/present"] = page("present.html", inline=True)

    def index(rest: str, query: dict):
        if rest not in ("", "/", "index.html"):
            return 404, b"not found", "text/plain", {}
        return 200, _inline_page("index.html", session.payload(), {"query": query}), "text/html; charset=utf-8", {}

    def files(rest: str, query: dict):
        target = Path(os.path.abspath(session.dir / rest))     # collapses ".." but keeps links: figures/ may be one
        if session.dir not in target.parents or not target.is_file():
            return 404, b"no such file", "text/plain", {}
        import mimetypes
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        stat = target.stat()
        etag = f'"{stat.st_mtime_ns}-{stat.st_size}"'
        return 200, target.read_bytes(), ctype, {"Cache-Control": "no-cache", "ETag": etag}

    app.raw["/files/"] = files

    def favicon(rest: str, query: dict):
        """A browser (headless Chrome too) asks for the page's icon once: there is none, and no 404 line for it."""
        if rest:
            return 404, b"not found", "text/plain", {}
        return 204, b"", "image/x-icon", {"Cache-Control": "max-age=86400"}

    app.raw["/favicon.ico"] = favicon
    app.get["/api/deck"] = lambda q: session.payload()
    app.get["/api/health"] = lambda q: {"ok": True, "rev": session.rev.rev, "dir": str(session.dir)}
    app.post["/api/op"] = session.apply
    app.post["/api/ops"] = session.apply
    app.post["/api/undo"] = lambda b: session.step("undo")
    app.post["/api/redo"] = lambda b: session.step("redo")
    app.post["/api/state"] = session.set_state
    app.get["/api/state"] = lambda q: session.state_info()
    app.post["/api/layout"] = session.set_layout
    app.post["/api/save"] = lambda b: session.save_git(str(b.get("message", "")))
    app.post["/api/export"] = lambda b: session.export(bool(b.get("final")), bool(b.get("handout")), b.get("out"))
    app.post["/api/reload"] = lambda b: (session.reload("reloaded"), {})[1]
    app.get["/api/files"] = lambda q: session.list_files()
    app.post["/api/upload"] = session.upload
    app.get["/api/figure"] = session.figure_info
    app.post["/api/figure/set"] = session.figure_set
    app.post["/api/figure/undo"] = session.figure_undo
    app.raw["/api/figure/before"] = lambda rest, query: session.figure_before(query)

    def events(handler, query):
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Connection", "keep-alive")
        handler.send_header("X-Accel-Buffering", "no")
        handler.end_headers()
        tab = str(query.get("tab") or "")[:40]            # an editor page names itself; the projector does not
        session.page_stream(tab, True)

        def closed() -> bool:                               # the page went away: its end of the stream reads as empty
            try:
                ready, _, _ = select.select([handler.connection], [], [], 0)
                return bool(ready) and handler.connection.recv(1, socket.MSG_PEEK) == b""
            except (OSError, ValueError):
                return True

        rev, seq, quiet = -1, -1, 0.0
        try:
            while True:
                new, moved = session.wait(rev, seq, timeout=2.0)
                if new != rev:
                    rev, seq, quiet = new, moved, 0.0
                    body = json.dumps(session.payload(), ensure_ascii=False)   # carries the selection record too
                    handler.wfile.write(b"event: deck\ndata: " + body.encode("utf-8") + b"\n\n")
                elif moved != seq:
                    seq, quiet = moved, 0.0
                    body = json.dumps({"state": session.state, "open": session.state_open()}, ensure_ascii=False)
                    handler.wfile.write(b"event: state\ndata: " + body.encode("utf-8") + b"\n\n")
                else:
                    quiet += 2.0
                    if closed():
                        return
                    if quiet < 15.0:
                        continue
                    quiet = 0.0
                    handler.wfile.write(b"event: ping\ndata: {}\n\n")
                handler.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            return
        finally:
            session.page_stream(tab, False)

    app.stream["/events"] = events
    # the editor at the root must come last among raw prefixes: "/" matches everything
    app.raw["/"] = index
    return app


def bind_editor(session: Session, port: int = DEFAULT_PORT):
    """(server or None, notes): bind this deck's editor on ``port``, or on the next free port when it is busy, with a
    note saying what holds it.  None when this deck's own editor already answers on ``port`` (no second one there);
    a note too when an editor of this deck runs on another port."""
    here = str(session.dir)
    holder = health(port)
    if holder and holder.get("dir") == here:
        url = f"http://127.0.0.1:{port}/"
        return None, [f"{session.dir.name} is already served at {url} (projector at {url}present); "
                      "not starting a second editor (stop that one to restart it)"]
    notes = []
    nearby = [*range(port + 1, port + PORT_TRIES), *editor_ports(session.dir)]
    other = find_running(session.dir, [p for p in dict.fromkeys(nearby) if p != port])
    if other:
        notes.append(f"this deck is also served at {other}/: two editors, each with its own undo")
    server = serve(build_app(session), port)
    session.port = server.server_port
    if server.server_port != port:
        what = f"the editor of {holder['dir']} runs there" if holder else "another program listens there"
        tail = (f"; the tailnet address for {port} still reaches that one: stop it to put this deck there"
                if port == DEFAULT_PORT else "")
        notes.insert(0, f"port {port} is busy ({what}); serving this deck on {server.server_port} instead{tail}")
    return server, notes


def log_access(server) -> bool:
    """Attach the access log (module docstring) to a bound editor when it listens on ``DEFAULT_PORT``, the port the
    tailnet reaches; True when it did."""
    if server.server_port != DEFAULT_PORT:
        return False
    attach(server.RequestHandlerClass, AccessLog("livedeck", routes=ROUTES))
    return True


def run(deck_dir: Path, port: int = DEFAULT_PORT, open_browser: bool = True, present: bool = False) -> None:
    session = Session(deck_dir)
    server, notes = bind_editor(session, port)
    for note in notes:
        print(f"livedeck: {note}", flush=True)
    if server is None:
        if open_browser:
            webbrowser.open(f"http://127.0.0.1:{port}/" + ("present" if present else ""))
        return
    log_access(server)                                  # the published editor only: one on another port logs nothing
    url = f"http://127.0.0.1:{server.server_port}/"
    threading.Thread(target=session.watcher.run, daemon=True).start()
    n = len(session.deck.plain().get("slides") or []) if session.deck else 0
    print(f"livedeck: {url}  ({session.dir.name}: {n} slides; projector at {url}present; Ctrl-C stops)", flush=True)
    if session.error:
        print(f"  deck.yaml does not load yet: {session.error}", flush=True)
    if open_browser:
        webbrowser.open(url + ("present" if present else ""))
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


class Background:
    """A server on a free port in a daemon thread, for exports and tests without a running editor."""

    def __init__(self, deck_dir: Path, port: int = 8900):
        self.session = Session(deck_dir)
        self.app = build_app(self.session)
        self.server = serve(self.app, port)
        self.session.port = self.server.server_port
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        self.thread.start()
        threading.Thread(target=self.session.watcher.run, daemon=True).start()     # file edits reach the pages here too

    def close(self) -> None:
        self.session.watcher.stop()
        self.server.shutdown()
        self.server.server_close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def health(port: int, timeout: float = 0.3) -> dict | None:
    """What a livedeck editor on 127.0.0.1:``port`` says of itself (``{ok, rev, dir}``); None when none answers."""
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=timeout) as resp:
            info = json.loads(resp.read().decode("utf-8"))
    except Exception:                                   # noqa: BLE001
        return None
    return info if isinstance(info, dict) and isinstance(info.get("dir"), str) else None


def editor_ports(deck_dir: Path) -> list[int]:
    """Where an editor of this deck may run, in the order to look: the ports its ``.claude/launch.json`` names, the
    default and the ports ``serve`` moves on to from it (8781..8800), then the earlier defaults (8765..8780)."""
    named = []
    try:
        config = json.loads((Path(deck_dir) / ".claude" / "launch.json").read_text(encoding="utf-8"))
        named = [c.get("port") for c in config.get("configurations") or []]
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    ports = [p for p in named if isinstance(p, int) and not isinstance(p, bool)]
    ports += [*range(DEFAULT_PORT, DEFAULT_PORT + PORT_TRIES), *EARLIER_PORTS]
    return list(dict.fromkeys(ports))


def find_running(deck_dir: Path, ports=None) -> str | None:
    """The base URL of an editor already serving this deck, if any (so the CLI can talk to it); ``ports`` defaults to
    ``editor_ports``."""
    target = str(Path(deck_dir).resolve())
    for port in editor_ports(deck_dir) if ports is None else ports:
        info = health(port)
        if info and info.get("dir") == target:
            return f"http://127.0.0.1:{port}"
    return None
