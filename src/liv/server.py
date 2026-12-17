"""The editor server: one deck folder, served to the browser, kept in sync with ``deck.yaml`` in both directions.

    liv serve DIR            # http://127.0.0.1:8781/ (editor), /present (projector), /print (what the PDF prints)

Browser -> file: every edit is one op (ops.py) applied to the ruamel document and written atomically; the op is
journalled and the new resolved deck is pushed to every open page over server-sent events.  File -> browser: a
watcher polls deck.yaml, theme.yaml and the figure folders every 0.3 s, so an edit by Claude Code or any editor
shows up within a second (a YAML error becomes a banner while the last good deck stays on screen).

Access log: ``run()`` attaches ``accesslog.py``, a copy of apps-dashboard's module (keep it verbatim; the dashboard
flags an old copy).  One line per request under ``~/Library/Logs/tailnet-access/liv/`` with the route class from
``ROUTES`` (never the path or query), the Tailscale login and device address; only on a Mac whose apps-dashboard has
made that directory, and only when the editor bound ``DEFAULT_PORT`` (8781, the port published on the tailnet): an
editor moved on to another port, ``Background`` and the tests log nothing.
"""
from __future__ import annotations

import atexit
import base64
import datetime as dt
import hashlib
import html as html_mod
import json
import mimetypes
import os
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import webbrowser
from pathlib import Path

from . import agent as agent_mod
from . import clipboard as clipboard_mod
from . import export as export_mod
from . import htmldoc
from . import model
from . import ops as ops_mod
from . import remote_cfg
from . import trust
from .accesslog import AccessLog, attach
from .httpbase import DEFAULT_PORT, PORT_TRIES, App, HttpError, Revision, serve
from .model import Deck, DeckChanged, DeckError, _to_ruamel, cache_dir, deck_lock, state_dir_for
from .watch import Watcher

WEB = Path(__file__).resolve().parent / "web"
STATE_DIR = ".liv"
DEFAULT_CLOSE_GRACE = 3.0
"""Seconds to wait after the last editor/projector page closes before shutting down (lets a reload reconnect)."""
_UNSET = object()
EARLIER_PORTS = range(8765, DEFAULT_PORT)
"""Where editors ran before 8781 was the default (8765 for ``serve``, 8780 in the weekly decks' launch.json)."""
ROUTES = [("/", "page"), ("/index.html", "page"), ("/present*", "page.present"), ("/print*", "page.print"),
          ("/snapshot*", "page.print"), ("/handout*", "page.handout"), ("/web", "static"), ("/web/*", "static"),
          ("/favicon.ico", "static"), ("/files/*", "files"), ("/events", "events"), ("/api/health", "health"),
          ("/api/deck", "api.deck"), ("/api/state", "api.state"), ("/api/page-close", "api.close"),
          ("/api/layout", "api.layout"), ("/api/op", "api.op"),
          ("/api/ops", "api.op"), ("/api/undo", "api.undo"), ("/api/redo", "api.undo"), ("/api/save", "api.save"),
          ("/api/save-as", "api.save"), ("/api/recover", "api.recover"), ("/api/new", "api.new"),
          ("/api/open", "api.open"), ("/api/dialog/*", "api.dialog"), ("/api/export-html", "api.export"),
          ("/api/trust", "api.trust"), ("/api/remote-info", "api.remote"),
          ("/api/exported-pdf", "api.export"), ("/api/exported-html", "api.export"), ("/api/export", "api.export"), ("/api/reload", "api.reload"),
          ("/api/files", "api.files"), ("/api/upload", "api.upload"), ("/api/clipboard/*", "api.clipboard"),
          ("/api/fig-refresh", "api.figure.redraw"),
          ("/api/figure/set", "api.figure.redraw"),
          ("/api/figure/undo", "api.figure.redraw"), ("/api/figure*", "api.figure"),
          ("/api/agent/log", "api.agent"), ("/api/agent*", "api.agent"), ("/api/*", "api")]
"""Route classes of the access log (exact paths, or prefixes ending in *; first match wins), never the path itself:
``events`` is a page's server-sent event stream (one line when it closes), ``api.state`` the editor's posts of the
selection and ``liv sel`` reading it, ``api.layout`` the editor's own posts after a render, ``health`` other
liv commands asking which deck runs here."""

_ACTIVE_REGISTRIES: set[Path] = set()
_REGISTRY_LOCK = threading.Lock()
_ERR_TLS = threading.local()

_MIME_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/svg+xml": ".svg",
    "image/tiff": ".tiff",
    "image/bmp": ".bmp",
}


class _HttpErrorWithExtra(HttpError):
    def __init__(self, status: int, message: str, **extra):
        super().__init__(status, message)
        self.extra = extra


def _wrap_post_extras(server_obj) -> None:
    cls = server_obj.RequestHandlerClass
    if getattr(cls, "_liv_extra_wrapped", False):
        return
    orig_json = cls._json

    def _json_with_extra(self, obj, status: int = 200):
        extra = getattr(_ERR_TLS, "extra", None)
        if extra and status >= 400 and isinstance(obj, dict):
            obj = {**obj, **extra}
            _ERR_TLS.extra = None
        return orig_json(self, obj, status)

    cls._json = _json_with_extra
    cls._liv_extra_wrapped = True


def _post_wrap(fn):
    def wrapped(body):
        _ERR_TLS.extra = None
        try:
            return fn(body)
        except _HttpErrorWithExtra as error:
            _ERR_TLS.extra = error.extra
            raise
    return wrapped


def _cleanup_registries() -> None:
    with _REGISTRY_LOCK:
        paths = list(_ACTIVE_REGISTRIES)
        _ACTIVE_REGISTRIES.clear()
    for p in paths:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


atexit.register(_cleanup_registries)


def _target_key(path: Path) -> str:
    return hashlib.sha256(os.path.realpath(path).encode("utf-8")).hexdigest()[:16]


def _recovery_dir_for(path: Path) -> Path:
    return cache_dir() / "recovery" / _target_key(path)


def _load_remote_profile(deck: Deck | None) -> dict | None:
    if deck is not None:
        doc = getattr(deck, "doc", None)
        if isinstance(doc, dict):
            remote_opt = doc.get("remote")
            if remote_opt is False or (isinstance(remote_opt, dict) and remote_opt.get("enabled") is False):
                return {}
    defaults = remote_cfg.defaults_for_deck(deck)
    if defaults:
        return defaults
    existing = getattr(deck, "remote_defaults", None)
    if isinstance(existing, dict) and existing and not existing.get("publicMode"):
        return existing
    return None


def _is_remote_configured(deck: Deck | None = None) -> bool:
    if deck is not None:
        doc = getattr(deck, "doc", None)
        if isinstance(doc, dict):
            remote_opt = doc.get("remote")
            if remote_opt is False or (isinstance(remote_opt, dict) and remote_opt.get("enabled") is False):
                return False
    if remote_cfg.is_configured():
        return True
    if deck is not None:
        existing = getattr(deck, "remote_defaults", None)
        if isinstance(existing, dict) and existing and not existing.get("publicMode"):
            return bool(remote_cfg.presenter_defaults(existing))
    return False


def _auto_trust(path: Path, deck: Deck | None) -> None:
    if deck is None:
        return
    trust.allow_file(path, deck)


def create_starter_html(
    target: Path,
    title: str | None = None,
    slides: list[dict] | None = None,
    assets: dict[str, str] | None = None,
    asset_index: dict[str, str] | None = None,
) -> Deck:
    """Create a standalone ``<html data-liv="2">`` deck file directly without creating folders or ``.liv/``."""
    from . import theme as theme_mod
    out = Path(target).resolve()
    deck_title = title or out.stem or "Untitled Deck"
    starter_slides = slides or [
        {"id": "title", "template": "title", "title": deck_title, "subtitle": "", "byline": ""},
        {"id": "first", "template": "figure", "title": "Claim…", "takeaway": "So what…"},
    ]
    doc_dict: dict = {"liv": 2, "meta": {"title": deck_title}, "slides": starter_slides}
    if asset_index:
        doc_dict["asset_index"] = dict(asset_index)
    deck = Deck(
        dir=out.parent,
        path=out,
        doc=_to_ruamel(doc_dict),
        theme=theme_mod.load_theme(out.parent, None),
        storage="html",
        assets=dict(assets or {}),
        asset_index=dict(asset_index or {}),
    )
    htmldoc.save_html(deck, out, remote_profile=_load_remote_profile(deck))
    _auto_trust(out, deck)
    return deck


def _now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _when(text) -> dt.datetime | None:
    """The time in a record's ``at`` (ISO, with its offset), or None."""
    try:
        when = dt.datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return when if when.tzinfo else when.astimezone()


def _lint_partition(resolved: dict, measured: dict | None) -> tuple[list[dict], list[dict]]:
    try:
        from . import lint as lint_mod
    except ImportError:                                 # the lint module is optional while it is being written
        return [], []
    try:
        return lint_mod.partition(resolved, measured)
    except Exception as error:                          # noqa: BLE001 - a lint bug must never take the editor down
        traceback.print_exc()
        return ([{"slide": None, "el": None, "rule": "lint_error", "level": "warning", "value": None,
                  "message": f"lint failed: {type(error).__name__}: {error}", "fix": None}], [])


def _lint(resolved: dict, measured: dict | None) -> list[dict]:
    return _lint_partition(resolved, measured)[0]


def _lint_key(active: list[dict], dismissed: list[dict]) -> str:
    return json.dumps({"lint": active, "dismissed": dismissed}, sort_keys=True)


def _default_close_grace() -> float | None:
    raw = os.environ.get("LIV_CLOSE_GRACE")
    if raw is None or not raw.strip():
        return DEFAULT_CLOSE_GRACE
    low = raw.strip().lower()
    if low in ("off", "none", "false", "disable", "disabled"):
        return None
    try:
        return max(0.0, float(low))
    except ValueError:
        return DEFAULT_CLOSE_GRACE


class Session:
    """One deck (folder or native ``.html``): the document, its file, the undo stacks, recovery draft, and revision counter."""

    def __init__(
        self,
        deck_dir: Path,
        *,
        register: bool = False,
        auto_import: bool = False,
        save_on_close: bool = False,
        close_grace: float | None = None,
    ):
        raw_target = htmldoc.resolve_source_target(Path(deck_dir))
        self.lock = threading.RLock()
        self.fig_lock = threading.Lock()                 # one figure redraw at a time
        self.rev = Revision()
        self.deck: Deck | None = None
        self.error: str | None = None
        self.undo: list[dict] = []
        self.redo: list[dict] = []
        self.written_sha: str | None = None
        self.bad_text: str | None = None                # the file text behind `error`, so catch_up reads it once
        self.pages: dict[str, int] = {}                 # editor pages with an open event stream, by their tab id
        self._present_streams: int = 0                  # projector pages (/present) with an open event stream
        self._had_client: bool = False                  # becomes True once any editor or projector page connects
        self._closing_tabs: set[str] = set()            # tabs that sent POST /api/page-close
        self._last_page_load: float = 0.0               # monotonic timestamp of most recent GET / or /present
        self.save_on_close: bool = bool(save_on_close)
        self.close_grace: float | None = None if close_grace is None else max(0.0, float(close_grace))
        self._on_shutdown = None
        self._shutdown_timer: threading.Timer | None = None
        self._shutdown_triggered: bool = False
        self._saved_on_close: bool = False
        self._closed: bool = False
        self.state_seq = 0                              # moves when the record or its page's being open does (wait)
        self.agent_seq = 0                              # moves when the built-in agent chat streams or finishes
        self.agent = agent_mod.AgentRunner(self._agent_moved, apply_ops=self.apply, log_path=self._agent_log_path,
                                           tasks_path=self._agent_tasks_path)
        self.measured = None                            # a browser posts the measured layout after its first render
        self.last_lint: str | None = None
        self.port: int | None = None
        self.register_server = bool(register)
        self._registry_path: Path | None = None
        self.exported_pdf: Path | None = None
        self.exported_html: Path | None = None
        self.synced_html_path: Path | None = None
        self._html_sync_lock = threading.Lock()
        self._html_sync_timer: threading.Timer | None = None
        self._html_sync_dirty: bool = False
        self.clean_doc_sha: str | None = None
        self.clean_assets_sha: str | None = None
        self.dirty: bool = False
        self.external_conflict: bool = False
        self.recovery_draft: dict | None = None
        self.untrusted: bool = False
        self._draft_ops: int = 0
        self._pending_asset_refs: dict[str, dict] = {}
        self.sidecar: Path | None = None
        self.importing: dict | None = None
        self._import_thread: threading.Thread | None = None

        if raw_target.suffix.lower() in (".html", ".htm"):
            self.path = raw_target.resolve()
            if not self.path.is_file():
                raise DeckError(f"no deck file {raw_target}")
            self.storage = "html"
            self.dir = self.path.parent
            self.state_dir = state_dir_for(self.path)
            self.state_dir.mkdir(parents=True, exist_ok=True)
            self.recovery_dir: Path | None = _recovery_dir_for(self.path)
        else:
            d = raw_target.resolve()
            if d.is_file() and d.name == "deck.yaml":
                self.dir = d.parent
                self.path = d
            else:
                self.dir = d
                self.path = self.dir / "deck.yaml"
            if not self.path.exists():
                raise DeckError(f"no deck.yaml in {self.dir}")
            self.storage = "yaml"
            self.state_dir = self.dir / STATE_DIR
            self.state_dir.mkdir(exist_ok=True)
            self.recovery_dir = None

        self.state = self._read_json("state.json") or {}   # what the editor has selected (set_state, `liv sel`)
        self.agent.restore()                                # the agent's chat tabs from the last run (agent-tasks.json)
        self.watcher = Watcher(self.roots, self.on_files_changed, interval=0.3)
        if self.storage == "html" and auto_import and not htmldoc.has_liv_marker(self.path):
            self._start_auto_import(self.path)
        else:
            self.reload("start")
            self.watcher.resync()

    # ------------------------------------------------------------------------------------------------ files ---
    def _read_json(self, name: str):
        try:
            return json.loads((self.state_dir / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _write_json(self, name: str, data) -> None:
        from .yamlio import write_atomic
        self.state_dir.mkdir(parents=True, exist_ok=True)
        target = self.state_dir / name
        text = json.dumps(data, ensure_ascii=False, indent=1)
        try:
            if target.is_file() and target.read_text(encoding="utf-8") == text:
                return
        except OSError:
            pass
        write_atomic(target, text)

    def _journal_path(self) -> Path:
        if self.storage == "html" and self.recovery_dir is not None:
            return self.recovery_dir / "journal.jsonl"
        return self.state_dir / "journal.jsonl"

    def _recompute_dirty(self) -> bool:
        if self.storage != "html" or self.deck is None:
            self.dirty = False
            return False
        self.dirty = (self.deck.sha1() != self.clean_doc_sha) or (self.deck.assets_sha() != self.clean_assets_sha)
        return self.dirty

    def _read_recovery_draft_file(self) -> dict | None:
        if self.recovery_dir is None:
            return None
        try:
            data = json.loads((self.recovery_dir / "draft.json").read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    def _load_recovery_draft(self) -> None:
        self.recovery_draft = None
        if self.storage != "html" or self.deck is None:
            return
        draft = self._read_recovery_draft_file()
        if not draft or not isinstance(draft.get("doc"), dict):
            return
        differs = (
            draft["doc"] != self.deck.plain()
            or (draft.get("assets_sha") is not None and draft.get("assets_sha") != self.deck.assets_sha())
            or any(k not in self.deck.assets for k in (draft.get("assets_refs") or {}))
        )
        if differs:
            self.recovery_draft = draft

    def _sync_recovery_draft(self, ops_delta: int = 0) -> None:
        if self.storage != "html" or self.deck is None or self.recovery_dir is None:
            return
        self._draft_ops = max(0, self._draft_ops + ops_delta)
        if not self.dirty:
            self._clear_recovery_draft(clear_assets=not bool(self.redo))
            return
        from .yamlio import write_atomic
        self.recovery_dir.mkdir(parents=True, exist_ok=True)
        draft = {
            "version": 1,
            "at": _now(),
            "ops": self._draft_ops,
            "disk_sha256": self.deck.disk_sha256,
            "doc": self.deck.plain(),
            "asset_index": dict(self.deck.asset_index),
            "assets_sha": self.deck.assets_sha(),
            "assets_refs": dict(self._pending_asset_refs),
        }
        write_atomic(self.recovery_dir / "draft.json", json.dumps(draft, ensure_ascii=False))

    def _has_sidecar(self) -> bool:
        return self.sidecar is not None and self.sidecar.is_dir()

    def _clear_recovery_draft(self, *, clear_assets: bool = False, recovery_dir: Path | None = None) -> None:
        rdir = recovery_dir if recovery_dir is not None else self.recovery_dir
        if rdir is None:
            return
        try:
            (rdir / "draft.json").unlink(missing_ok=True)
        except OSError:
            pass
        if clear_assets:
            assets_dir = rdir / "assets"
            if assets_dir.is_dir():
                shutil.rmtree(assets_dir, ignore_errors=True)

    def _recovery_summary(self) -> dict | None:
        if not self.recovery_draft:
            return None
        return {
            "at": self.recovery_draft.get("at"),
            "ops": int(self.recovery_draft.get("ops") or 0),
            "matches_disk": self.recovery_draft.get("disk_sha256") == (self.deck.disk_sha256 if self.deck else None),
        }

    def roots(self) -> list[Path]:
        if self.storage == "html":
            paths = [self.path]
            if self.sidecar is None or not self.sidecar.is_dir():
                return paths
            watch_dir = self.sidecar
        else:
            paths = [self.path]
            theme = self.dir / "theme.yaml"
            if theme.exists():
                paths.append(theme)
            watch_dir = self.dir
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
                    if not src or str(src).startswith(("sha256:", "data:")):
                        continue
                    folder = (watch_dir / str(src)).parent
                    if (folder / "figure.yaml").is_file():   # a figure cache folder: its image and card, not its data
                        files.update({watch_dir / str(src), folder / "figure.yaml", folder / "settings.json"})
                    else:
                        dirs.add(folder)
        if not dirs and not files and (watch_dir / "figures").is_dir():
            dirs.add(watch_dir / "figures")
        return paths + sorted(dirs) + sorted(files)

    def file_text(self) -> str:
        return self.path.read_text(encoding="utf-8")

    def _cancel_html_sync_timer(self) -> None:
        with self._html_sync_lock:
            timer = self._html_sync_timer
            self._html_sync_timer = None
        if timer is not None:
            timer.cancel()

    def _html_sync_cfg(self) -> dict | None:
        with self.lock:
            if self.storage != "yaml" or self.deck is None or self.error:
                return None
            return export_mod.sync_html_config(self.deck)

    def _should_sync_html_on_watch(self) -> bool:
        cfg = self._html_sync_cfg()
        return bool(cfg and cfg.get("watch"))

    def _sync_folder_html_now(self, *, only_if_missing: bool = False) -> Path | None:
        with self.lock:
            if self.storage != "yaml" or self.deck is None or self.error:
                self.synced_html_path = None
                return None
            deck_dir = self.dir
        with self._html_sync_lock:
            if not only_if_missing:
                self._html_sync_dirty = False
            synced = export_mod.sync_folder_html_safe(deck_dir, reload=True, only_if_missing=only_if_missing)
        with self.lock:
            if self.storage == "yaml" and self.dir == deck_dir:
                self.synced_html_path = synced
        return synced

    def _sync_folder_html_on_open(self) -> Path | None:
        """Create a missing root HTML on open; on cloud-synced folders leave an existing HTML untouched on read-only open."""
        cfg = self._html_sync_cfg()
        if cfg is None:
            with self.lock:
                self.synced_html_path = None
            return None
        return self._sync_folder_html_now(only_if_missing=not cfg.get("watch"))

    def _schedule_html_sync(self, delay: float | None = None) -> None:
        with self.lock:
            if self.storage != "yaml" or self._closed:
                return
            cfg = export_mod.sync_html_config(self.deck) if (self.deck is not None and not self.error) else None
        if delay is None:
            delay = 1.5 if (cfg and cfg.get("cloud")) else 0.25
        with self._html_sync_lock:
            self._html_sync_dirty = True
            prev = self._html_sync_timer
            if prev is not None:
                prev.cancel()
            timer = threading.Timer(delay, self._run_scheduled_html_sync)
            timer.daemon = True
            self._html_sync_timer = timer
            timer.start()

    def _run_scheduled_html_sync(self) -> None:
        with self._html_sync_lock:
            self._html_sync_timer = None
        with self.lock:
            if self._closed:
                return
        self._sync_folder_html_now()

    def _flush_html_sync(self) -> None:
        self._cancel_html_sync_timer()
        with self._html_sync_lock:
            dirty = self._html_sync_dirty
        if dirty:
            self._sync_folder_html_now()

    def reload(self, reason: str) -> None:
        with self.lock:
            if self.storage == "html":
                try:
                    self.deck = Deck.load(self.path)
                    self.sidecar = self.deck.sidecar
                    self.dir = self.sidecar if self._has_sidecar() else self.path.parent
                    self.error = None
                    self.clean_doc_sha = self.deck.sha1()
                    self.clean_assets_sha = self.deck.assets_sha()
                    self.dirty = False
                    self.external_conflict = False
                    self.written_sha = self.deck.disk_sha256
                    self.untrusted = not trust.is_trusted(self.path, self.deck)
                    self._draft_ops = 0
                    self._pending_asset_refs.clear()
                    if reason == "start":
                        self._load_recovery_draft()
                    else:
                        self.undo.clear()
                        self.redo.clear()
                        self.recovery_draft = None
                        self._clear_recovery_draft(clear_assets=True)
                    if self.measured is None:
                        self.last_lint = _lint_key(*_lint_partition(self.deck.resolved(), None))
                except DeckError as error:
                    self.error = str(error)
                except OSError as error:
                    self.error = f"cannot read {self.path.name}: {error}"
                self.rev.bump(None if reason == "start" else reason)
                return

            text = ""
            try:
                text = self.file_text()
                self.deck = Deck.from_text(text, self.path)
                self.error = None
                self.dirty = False
                self.external_conflict = False
                self.recovery_draft = None
                self.untrusted = False
                if self.measured is None:                   # the lint before any measurement: the first layout post
                    self.last_lint = _lint_key(*_lint_partition(self.deck.resolved(), None))   # bumps only if it adds
            except DeckError as error:
                self.error, self.bad_text = str(error), text
            except OSError as error:
                self.error = f"cannot read deck.yaml: {error}"
            if reason == "start" and self.error is None:
                self._sync_folder_html_on_open()
            self.rev.bump(None if reason == "start" else reason)

    def on_files_changed(self, changed: list[str]) -> None:
        names = [Path(p).name for p in changed]
        with self.lock:
            if self.importing is not None:
                return
            if self.storage == "html":
                if str(self.path) in changed:
                    try:
                        sha = hashlib.sha256(self.path.read_bytes()).hexdigest()
                    except OSError:
                        sha = None
                    expected = self.deck.disk_sha256 if self.deck is not None else self.written_sha
                    if sha is not None and sha == expected:
                        changed = [p for p in changed if p != str(self.path)]
                        if not changed:
                            return
                    else:
                        if not self.dirty:
                            self.reload(f"{self.path.name} changed on disk")
                        else:
                            self.external_conflict = True
                            self.watcher.resync()
                            self.rev.bump(f"{self.path.name} changed on disk")
                        return
                if changed:
                    if self.sidecar is not None and self.sidecar.is_dir() and self.deck is not None:
                        from . import figs
                        updated = figs.refresh_html_assets(self.deck, base_dir=self.sidecar)
                        if updated:
                            self.deck.findings = self.deck.check()
                            self._recompute_dirty()
                            self._sync_recovery_draft(ops_delta=0)
                            self.watcher.resync()
                            self.rev.bump(f"updated: {', '.join(names[:4])}{' …' if len(names) > 4 else ''}")
                    elif not self.dirty:
                        self.reload(f"updated: {', '.join(names[:4])}{' …' if len(names) > 4 else ''}")
                return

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
                    self.reload("deck.yaml changed on disk")
                    if self._should_sync_html_on_watch():
                        self._schedule_html_sync()
                    return
            if any(n == "theme.yaml" for n in names) or any(p for p in changed if p != str(self.path)):
                self.reload(f"updated: {', '.join(names[:4])}{' …' if len(names) > 4 else ''}")
                if self._should_sync_html_on_watch():
                    self._schedule_html_sync()

    # ---------------------------------------------------------------------------------------------- payload ---
    def git_info(self) -> dict | None:
        if self.storage == "html" and not self._has_sidecar():
            return None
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
            active_lint, dismissed_lint = _lint_partition(resolved, self.measured) if self.deck else ([], [])
            return {
                "rev": self.rev.rev, "deck": resolved, "lint": active_lint, "lint_dismissed": dismissed_lint,
                "findings": findings, "error": self.error, "state": self.state, "state_open": self.state_open(),
                "can_undo": bool(self.undo), "can_redo": bool(self.redo), "git": self.git_info(),
                "messages": self.rev.messages[-12:], "dir": str(self.dir), "file": str(self.path),
                "deck_key": self._deck_key(),
                "filename": self.path.name, "storage": self.storage, "dirty": self.dirty,
                "external_conflict": self.external_conflict, "recovery": self._recovery_summary(),
                "untrusted": self.untrusted, "remote_configured": _is_remote_configured(self.deck),
                "sidecar": str(self.sidecar) if self.sidecar else None,
                "synced_html": str(sync_p) if (sync_p := (export_mod.sync_html_path(self.deck) if self.storage == "yaml" and self.deck is not None else None)) else None,
                "synced_html_name": sync_p.name if sync_p else None,
                "importing": dict(self.importing) if self.importing else None,
                "journal": self._journal_tail(8),
            }

    def health_info(self) -> dict:
        from . import __version__
        web_ok = (WEB / "index.html").is_file()
        with self.lock:
            return {
                "ok": web_ok,
                "web_ok": web_ok,
                "version": __version__,
                "rev": self.rev.rev,
                "dir": str(self.dir),
                "file": str(self.path),
                "storage": self.storage,
                "dirty": self.dirty,
                "pid": os.getpid(),
            }

    def _journal_tail(self, n: int) -> list[dict]:
        try:
            lines = self._journal_path().read_text(encoding="utf-8").splitlines()[-n:]
            return [json.loads(line) for line in lines if line.strip()]
        except (OSError, ValueError):
            return []

    # ------------------------------------------------------------------------------------------------- ops ---
    def catch_up(self) -> None:
        """Read deck.yaml again when it is not the text in memory: another writer (an agent's `liv op`, a redraw)
        wrote it less than one watcher poll ago, and an op applied to the old copy would undo their edit."""
        if self.storage == "html":
            return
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
            if self.storage == "html":
                if self.deck is None or self.error:
                    raise HttpError(409, f"{self.path.name} does not load: {self.error}")
                before_doc = json.dumps(self.deck.plain(), ensure_ascii=False)
                before_assets = dict(self.deck.assets)
                exec_ops = [
                    ({**o, "_measured": self.measured} if isinstance(o, dict) and o.get("op") == "dismiss_lint" and self.measured else o)
                    for o in ops_list
                ]
                try:
                    summaries = ops_mod.apply_all(self.deck, exec_ops)
                except ops_mod.OpError as error:
                    self.deck.doc = _to_ruamel(json.loads(before_doc))
                    self.deck.assets = dict(before_assets)
                    self.deck.refresh_theme()
                    raise HttpError(409, str(error)) from None
                self.deck.findings = self.deck.check()
                after_doc = json.dumps(self.deck.plain(), ensure_ascii=False)
                after_assets = dict(self.deck.assets)
                summary = "; ".join(summaries)
                self.undo.append({
                    "before_doc": before_doc, "before_assets": before_assets,
                    "after_doc": after_doc, "after_assets": after_assets,
                    "summary": summary,
                })
                self.undo = self.undo[-200:]
                self.redo.clear()
                self._recompute_dirty()
                self._sync_recovery_draft(ops_delta=len(ops_list))
                self._journal(ops_list, summaries)
                self.error = None
                self.rev.bump(summary)
                return {"rev": self.rev.rev, "summary": summary, "dirty": self.dirty}

            for _ in range(20):
                self.catch_up()
                if self.deck is None or self.error:
                    raise HttpError(409, f"deck.yaml does not load, so nothing is written until it is fixed: {self.error}")
                before = self.deck.text
                exec_ops = [
                    ({**o, "_measured": self.measured} if isinstance(o, dict) and o.get("op") == "dismiss_lint" and self.measured else o)
                    for o in ops_list
                ]
                try:
                    summaries = ops_mod.apply_all(self.deck, exec_ops)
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
            self._schedule_html_sync()
            self.rev.bump(summary)
            return {"rev": self.rev.rev, "summary": summary}

    def _journal(self, ops_list: list[dict], summaries: list[str]) -> None:
        try:
            jpath = self._journal_path()
            jpath.parent.mkdir(parents=True, exist_ok=True)
            with jpath.open("a", encoding="utf-8") as fh:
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
            if self.storage == "html":
                doc_json, assets_dict = (
                    (entry["before_doc"], entry["before_assets"]) if direction == "undo"
                    else (entry["after_doc"], entry["after_assets"])
                )
                other.append(stack.pop())
                self.deck.doc = _to_ruamel(json.loads(doc_json))
                self.deck.assets = dict(assets_dict)
                raw_idx = self.deck.plain().get("asset_index")
                self.deck.asset_index = {str(k): str(v) for k, v in raw_idx.items()} if isinstance(raw_idx, dict) else {}
                self.deck.refresh_theme()
                self.deck.findings = self.deck.check()
                self.error = None
                self._recompute_dirty()
                self._sync_recovery_draft(ops_delta=-1 if direction == "undo" else 1)
                summary = f"{direction}: {entry['summary']}"
                self._journal([{"op": direction}], [summary])
                self.rev.bump(summary)
                return {"rev": self.rev.rev, "summary": summary, "dirty": self.dirty}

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
            self._schedule_html_sync()
            self.rev.bump(summary)
            return {"rev": self.rev.rev, "summary": summary}

    def set_state(self, body: dict) -> dict:
        """Record what the user has selected in the editor (``.liv/state.json``; ``liv sel`` and the prompt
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
                    "dir": str(self.dir), "file": str(self.path)}

    def set_shutdown_callback(self, callback) -> None:
        with self.lock:
            self._on_shutdown = callback

    def _wake_streams(self) -> None:
        with self.rev.cond:
            self.rev.cond.notify_all()

    def _active_editor_count(self, *, exclude: str | None = None) -> int:
        return sum(
            1 for t, n in self.pages.items()
            if n > 0 and t != exclude and t not in self._closing_tabs
        )

    def _cancel_shutdown_locked(self) -> None:
        timer = self._shutdown_timer
        if timer is not None:
            timer.cancel()
            self._shutdown_timer = None

    def note_page_load(self) -> None:
        """Record an interactive page load (``/`` or ``/present``) so a reload cancels any pending close shutdown."""
        with self.lock:
            self._last_page_load = time.monotonic()
            self._cancel_shutdown_locked()

    def _schedule_shutdown_locked(self, delay: float | None = None) -> bool:
        if self._closed or self._shutdown_triggered or self.close_grace is None or self._on_shutdown is None:
            return False
        if self._shutdown_timer is not None:
            return True
        wait_s = self.close_grace if delay is None else max(0.0, float(delay))
        timer = threading.Timer(wait_s, self._finish_shutdown)
        timer.daemon = True
        self._shutdown_timer = timer
        timer.start()
        return True

    def _autosave_to_disk(self) -> bool:
        """Persist any unsaved HTML edits to disk on editor close, preserving conflicts and untrusted state."""
        with self.lock:
            if not self.save_on_close or self.storage != "html":
                return False
            if not self.dirty or self.deck is None or self.error or self.importing is not None:
                return False
            if self.external_conflict:
                sys.stderr.write(
                    f"liv: {self.path.name} changed on disk outside the editor; "
                    "skipped auto-save on close (recovery draft kept)\n"
                )
                return False
            try:
                self.save_html_file({}, auto_trust=not self.untrusted)
                self._saved_on_close = True
                return True
            except HttpError as error:
                if getattr(error, "extra", {}).get("conflict"):
                    self.external_conflict = True
                sys.stderr.write(
                    f"liv: could not auto-save {self.path.name} on close ({error}); recovery draft kept\n"
                )
                return False
            except Exception as error:                  # noqa: BLE001
                sys.stderr.write(
                    f"liv: could not auto-save {self.path.name} on close ({type(error).__name__}: {error}); "
                    "recovery draft kept\n"
                )
                return False

    def _finish_shutdown(self) -> None:
        cb = None
        with self.lock:
            self._shutdown_timer = None
            if self._closed or self._shutdown_triggered or self.close_grace is None:
                return
            if self._active_editor_count() > 0 or self._present_streams > 0:
                return
            if not self._had_client:
                return
            since_load = time.monotonic() - self._last_page_load
            if self._last_page_load > 0 and since_load < self.close_grace:
                self._schedule_shutdown_locked(delay=max(0.05, self.close_grace - since_load))
                return
            self._autosave_to_disk()
            self._shutdown_triggered = True
            cb = self._on_shutdown
        if cb is not None:
            try:
                cb()
            except Exception:                           # noqa: BLE001
                pass

    def close(self) -> None:
        """Stop timers, background agent, and file watcher (idempotent)."""
        self._flush_html_sync()
        with self.lock:
            if self._closed:
                return
            self._closed = True
            self._cancel_shutdown_locked()
        self._cancel_html_sync_timer()
        self._wake_streams()
        self.agent.close()
        self.watcher.stop()

    def page_close(self, body: dict) -> dict:
        """``POST /api/page-close``: flush pending browser edits, save latest changes to disk, and arm close shutdown."""
        tab = str(body.get("tab") or "")[:40]
        raw_ops = body.get("ops")
        ops_list = [o for o in raw_ops if isinstance(o, dict)] if isinstance(raw_ops, list) else []
        applied = 0
        saved = False
        scheduled = False
        with self.lock:
            if tab:
                self._had_client = True
                self._closing_tabs.add(tab)
            if self.save_on_close and ops_list and self.deck is not None and not self.error and self.importing is None:
                for op_item in ops_list:
                    try:
                        self.apply(op_item)
                        applied += 1
                    except HttpError:
                        pass
            remaining_editors = self._active_editor_count(exclude=tab or None)
            if remaining_editors == 0:
                if self.save_on_close:
                    saved = self._autosave_to_disk()
                if self.storage == "yaml":
                    self._flush_html_sync()
                if self._present_streams == 0 and self._had_client:
                    scheduled = self._schedule_shutdown_locked()
        if tab:
            self._wake_streams()
        return {"applied": applied, "saved": saved, "shutdown_scheduled": scheduled}

    def present_stream(self, opened: bool) -> None:
        """A projector page (``/present``) opened or closed its event stream."""
        with self.lock:
            if opened:
                self._had_client = True
                self._present_streams += 1
                self._cancel_shutdown_locked()
            else:
                self._present_streams = max(0, self._present_streams - 1)
                if self._had_client and self._active_editor_count() == 0 and self._present_streams == 0:
                    self._schedule_shutdown_locked()

    def page_stream(self, tab: str, opened: bool) -> None:
        """An editor page opened or closed its event stream (a page that reconnects holds two for a moment)."""
        if not tab:
            return
        with self.lock:
            was = self.state_open()
            if opened:
                self._had_client = True
                self._closing_tabs.discard(tab)
                self._cancel_shutdown_locked()
            n = self.pages.get(tab, 0) + (1 if opened else -1)
            if n > 0:
                self.pages[tab] = n
            else:
                self.pages.pop(tab, None)
                self._closing_tabs.discard(tab)
            if was != self.state_open():                       # the other pages hear that the record's page closed
                self._state_moved()
            if not opened and self._had_client and self._active_editor_count() == 0 and self._present_streams == 0:
                self._schedule_shutdown_locked()

        if opened and self.register_server and self.deck is not None and self.importing is None:
            try:
                self.agent.prewarm(self.agent_context())
            except Exception:                           # noqa: BLE001
                pass

    def _state_moved(self) -> None:
        with self.rev.cond:                                  # every open page hears of it (`event: state`)
            self.state_seq += 1
            self.rev.cond.notify_all()

    def _agent_moved(self) -> None:
        with self.rev.cond:                                  # every open page hears of it (`event: agent`)
            self.agent_seq += 1
            self.rev.cond.notify_all()

    def wait(self, rev: int, seq: int, timeout: float = 15.0) -> tuple[int, int]:
        """Block until the revision or the selection record (``state_seq``) moves; returns both as they are now."""
        with self.rev.cond:
            self.rev.cond.wait_for(lambda: self.rev.rev != rev or self.state_seq != seq, timeout=timeout)
            return self.rev.rev, self.state_seq

    def wait_all(self, rev: int, seq: int, agent_seq: int, timeout: float = 15.0) -> tuple[int, int, int]:
        """Block until revision, selection state, or agent chat state moves."""
        with self.rev.cond:
            self.rev.cond.wait_for(
                lambda: self.rev.rev != rev or self.state_seq != seq or self.agent_seq != agent_seq,
                timeout=timeout,
            )
            return self.rev.rev, self.state_seq, self.agent_seq

    def wait_stream(self, rev: int, seq: int, agent_seq: int, tab: str = "", timeout: float = 2.0) -> tuple[int, int, int, bool]:
        """Block until revision, selection state, agent state, or tab/server close occurs."""
        with self.rev.cond:
            self.rev.cond.wait_for(
                lambda: (
                    self.rev.rev != rev
                    or self.state_seq != seq
                    or self.agent_seq != agent_seq
                    or self._closed
                    or (bool(tab) and tab in self._closing_tabs)
                ),
                timeout=timeout,
            )
            closing = self._closed or (bool(tab) and tab in self._closing_tabs)
            return self.rev.rev, self.state_seq, self.agent_seq, closing

    # ------------------------------------------------------------------------------------------- agent chat ---
    def _agent_log_path(self) -> Path | None:
        state_dir = getattr(self, "state_dir", None)
        return (state_dir / "agent-log.jsonl") if state_dir is not None else None

    def _agent_tasks_path(self) -> Path | None:
        state_dir = getattr(self, "state_dir", None)
        return (state_dir / "agent-tasks.json") if state_dir is not None else None

    def agent_context(self) -> dict:
        return agent_mod.describe_live_context(self)

    def agent_log(self, query: dict | None = None) -> dict:
        raw_limit = (query or {}).get("limit")
        if raw_limit is None or str(raw_limit).strip() == "":
            limit = 50
        else:
            try:
                limit = int(str(raw_limit).strip())
            except ValueError:
                raise HttpError(400, f"invalid limit {raw_limit!r}") from None
        return self.agent.read_log(limit=limit)

    def agent_config(self) -> dict:
        return self.agent.config_info()

    def agent_state(self) -> dict:
        return self.agent.snapshot()

    def agent_send(self, body: dict) -> dict:
        with self.lock:
            if self.importing is not None:
                raise HttpError(409, "wait for the deck import to finish first")
            if self.deck is None or self.error:
                raise HttpError(409, f"cannot run agent: {self.error or 'no deck loaded'}")
        ctx = self.agent_context()
        prompt = str(body.get("prompt") or "")
        chosen = body.get("agent")
        chosen_str = str(chosen).strip() if isinstance(chosen, str) and chosen.strip() else None
        new_chat = bool(body.get("new_chat"))
        new_task = bool(body.get("new_task"))
        task_id = body.get("task_id")
        task_id_str = str(task_id).strip() if isinstance(task_id, str) and task_id.strip() else None
        choice = {k: body[k] for k in ("model", "effort") if k in body}   # null or "" = Default
        try:
            return self.agent.send(
                prompt,
                ctx=ctx,
                agent_name=chosen_str,
                new_chat=new_chat,
                task_id=task_id_str,
                new_task=new_task,
                **choice,
            )
        except RuntimeError as error:
            raise HttpError(409, str(error)) from None
        except ValueError as error:
            raise HttpError(400, str(error)) from None

    def agent_choose(self, body: dict) -> dict:
        """Store the panel's agent and its model / effort (`null` or `""` = Default) and warm the agent with them."""
        chosen = body.get("agent")
        chosen_str = str(chosen).strip() if isinstance(chosen, str) and chosen.strip() else None
        choice = {k: body[k] for k in ("model", "effort") if k in body}
        try:
            out = self.agent.choose(chosen_str, **choice)
        except RuntimeError as error:
            raise HttpError(409, str(error)) from None
        except ValueError as error:
            raise HttpError(400, str(error)) from None
        self.agent_warm({"agent": out["agent"]})
        return out

    def agent_models(self, query: dict) -> dict:
        """The models and effort levels an agent's CLI offers (asked once, then cached)."""
        chosen = query.get("agent")
        chosen_str = str(chosen).strip() if isinstance(chosen, str) and chosen.strip() else None
        try:
            return self.agent.models_info(chosen_str)
        except ValueError as error:
            raise HttpError(400, str(error)) from None

    def agent_cancel(self, body: dict) -> dict:
        task_id = body.get("task_id") if isinstance(body, dict) else None
        task_id_str = str(task_id).strip() if isinstance(task_id, str) and task_id.strip() else None
        all_tasks = bool(body.get("all")) if isinstance(body, dict) else False
        try:
            return self.agent.cancel(task_id=task_id_str, all_tasks=all_tasks)
        except ValueError as error:
            raise HttpError(400, str(error)) from None

    def agent_reset(self, body: dict) -> dict:
        task_id = body.get("task_id") if isinstance(body, dict) else None
        task_id_str = str(task_id).strip() if isinstance(task_id, str) and task_id.strip() else None
        try:
            return self.agent.reset(task_id=task_id_str)
        except ValueError as error:
            raise HttpError(400, str(error)) from None

    def agent_task_new(self, body: dict) -> dict:
        title = body.get("title") if isinstance(body, dict) else None
        select = bool(body.get("select", True)) if isinstance(body, dict) else True
        out = self.agent.create_task(title=title if isinstance(title, str) else None, select=select)
        self.agent_warm({})
        return out

    def agent_task_select(self, body: dict) -> dict:
        task_id = body.get("task_id") if isinstance(body, dict) else None
        try:
            return self.agent.select_task(str(task_id or ""))
        except ValueError as error:
            raise HttpError(400, str(error)) from None

    def agent_task_close(self, body: dict) -> dict:
        task_id = body.get("task_id") if isinstance(body, dict) else None
        force = bool(body.get("force")) if isinstance(body, dict) else False
        try:
            return self.agent.close_task(str(task_id or ""), force=force)
        except RuntimeError as error:
            raise HttpError(409, str(error)) from None
        except ValueError as error:
            raise HttpError(400, str(error)) from None

    def agent_warm(self, body: dict) -> dict:
        with self.lock:
            if self.deck is None or self.error or self.importing is not None:
                return {"warmed": False}
        ctx = self.agent_context()
        chosen = body.get("agent")
        chosen_str = str(chosen).strip() if isinstance(chosen, str) and chosen.strip() else None
        return {"warmed": self.agent.prewarm(ctx, agent_name=chosen_str)}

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
            findings, dismissed = _lint_partition(self.deck.resolved(), self.measured) if self.deck else ([], [])
            self._write_json("lint.json", findings)
            key = _lint_key(findings, dismissed)
            if key != self.last_lint:
                self.last_lint = key
                self.rev.bump()
            return {"lint": findings, "lint_dismissed": dismissed}

    def remote_info(self) -> dict:
        with self.lock:
            deck = self.deck
        profile = _load_remote_profile(deck)
        if profile == {}:
            return {"configured": False, "room": None, "has_backup": False, "persistent": False}
        cfg = remote_cfg.load_config()
        defaults = remote_cfg.presenter_defaults(profile) if profile else remote_cfg.presenter_defaults(cfg)
        configured = _is_remote_configured(deck)
        return {
            "configured": configured,
            "room": defaults.get("room") or None,
            "has_backup": bool(cfg.get("backup_relay") or defaults.get("backupRelay")),
            "persistent": bool(defaults.get("persistent")),
        }

    def present_remote_defaults(self) -> dict:
        with self.lock:
            deck = self.deck
        profile = _load_remote_profile(deck)
        if not profile:
            return {}
        return remote_cfg.presenter_defaults(profile)

    def trust_deck(self, body: dict | None = None) -> dict:
        with self.lock:
            if self.deck is None or self.error:
                raise HttpError(409, f"cannot trust {self.path.name}: {self.error}")
            if self.storage == "html":
                trust.allow_file(self.path, self.deck)
            self.untrusted = False
            self.rev.bump("trusted")
            return {"trusted": True}

    def save(self, body: dict) -> dict:
        if self.storage == "html":
            return self.save_html_file(body)
        return self.save_git(str(body.get("message", "")))

    def save_html_file(self, body: dict, *, auto_trust: bool = True) -> dict:
        with self.lock:
            if self.deck is None or self.error:
                raise HttpError(409, f"cannot save {self.path.name}: {self.error}")
            remote_profile = _load_remote_profile(self.deck)
            if body.get("force"):
                try:
                    self.deck.disk_sha256 = hashlib.sha256(self.path.read_bytes()).hexdigest()
                except FileNotFoundError:
                    self.deck.disk_sha256 = None
            try:
                html_text = htmldoc.save_html(self.deck, self.path, remote_profile=remote_profile)
            except DeckChanged as error:
                raise _HttpErrorWithExtra(409, str(error), conflict=True) from None
            except DeckError as error:
                raise HttpError(409, str(error)) from None
            self.deck.remote_defaults = htmldoc.parse_remote_defaults(html_text)
            self.written_sha = self.deck.disk_sha256
            self.clean_doc_sha = self.deck.sha1()
            self.clean_assets_sha = self.deck.assets_sha()
            self.dirty = False
            self.external_conflict = False
            self.recovery_draft = None
            self._draft_ops = 0
            self._pending_asset_refs.clear()
            self._clear_recovery_draft(clear_assets=True)
            if auto_trust:
                trust.allow_file(self.path, self.deck)
                self.untrusted = False
            self.watcher.resync()
            self.rev.bump(f"saved {self.path.name}")
            return {"file": str(self.path), "bytes": len(html_text.encode("utf-8")), "dirty": False}

    def save_as(self, body: dict) -> dict:
        with self.lock:
            if self.deck is None or self.error:
                raise HttpError(409, f"cannot save: {self.error}")
            raw = str(body.get("path") or "").strip()
            if not raw:
                raise HttpError(400, "path is required")
            target = Path(raw).expanduser()
            if not target.is_absolute():
                target = self.path.parent / target
            if not target.suffix:
                target = target.with_suffix(".html")
            if target.suffix.lower() not in (".html", ".htm"):
                raise HttpError(400, "save-as path must end in .html")
            target = target.resolve()
            public = bool(body.get("public"))
            no_remote = bool(body.get("no_remote"))
            strip_notes = bool(body.get("strip_notes"))
            compact = bool(body.get("compact"))
            system_fonts = bool(body.get("system_fonts"))
            remote_profile = None if (public or no_remote) else _load_remote_profile(self.deck)
            try:
                html_text = htmldoc.save_html(
                    self.deck,
                    target,
                    remote_profile=remote_profile,
                    public=public,
                    no_remote=no_remote,
                    strip_notes=strip_notes,
                    compact=compact,
                    system_fonts=system_fonts,
                )
            except DeckError as error:
                raise HttpError(409, str(error)) from None
            saved_doc, _ = htmldoc.parse_html(html_text, name=target.name)
            trust.allow_file(target, saved_doc)
            self._clear_recovery_draft(clear_assets=True)
            self._clear_recovery_draft(clear_assets=True, recovery_dir=_recovery_dir_for(target))
            self._switch_to(target, bump_reason=f"saved as {target.name}")
            self.untrusted = False
            return {"file": str(self.path), "bytes": len(html_text.encode("utf-8")), "dirty": False}

    def export_html(self, body: dict) -> dict:
        self._flush_html_sync()
        with self.lock:
            if self.deck is None or self.error:
                raise HttpError(409, f"cannot export: {self.error}")
            public = bool(body.get("public"))
            no_remote = bool(body.get("no_remote"))
            strip_notes = bool(body.get("strip_notes"))
            compact = bool(body.get("compact"))
            system_fonts = bool(body.get("system_fonts"))
            raw_out = str(body.get("out") or "").strip()
            if raw_out:
                p = Path(raw_out).expanduser()
                out_path = p if p.is_absolute() else (self.path.parent / p)
            else:
                stem = self.path.stem if self.storage == "html" else self.dir.name
                suffix = "-public.html" if public else ("-export.html" if self.storage == "html" else ".html")
                base_dir = self.path.parent if self.storage == "html" else (self.dir / "build")
                out_path = base_dir / f"{stem}{suffix}"
            out_path = out_path.resolve()
            self._guard(out_path)
            sync_target = export_mod.sync_html_path(self.deck) if self.storage == "yaml" else None
            is_sync_target = (
                sync_target is not None
                and out_path == sync_target.resolve()
                and not public
                and not no_remote
                and not strip_notes
                and not compact
                and not system_fonts
            )
            try:
                if is_sync_target:
                    synced = export_mod.sync_folder_html(self.deck, reload=False)
                    if synced is None:
                        result = export_mod.export_html(
                            self.deck,
                            out_path,
                            public=public,
                            no_remote=no_remote,
                            strip_notes=strip_notes,
                            compact=compact,
                            system_fonts=system_fonts,
                        )
                    else:
                        result = {
                            "ok": True,
                            "file": str(synced),
                            "bytes": synced.stat().st_size,
                            "leaks_checked": False,
                        }
                else:
                    result = export_mod.export_html(
                        self.deck,
                        out_path,
                        public=public,
                        no_remote=no_remote,
                        strip_notes=strip_notes,
                        compact=compact,
                        system_fonts=system_fonts,
                    )
            except DeckError as error:
                raise HttpError(409, str(error)) from None
            self.exported_html = Path(result["file"]).resolve()
            self.rev.bump(f"exported {out_path.name}")
            return {
                "file": result["file"],
                "html": result["file"],
                "bytes": result["bytes"],
                "leaks_checked": result["leaks_checked"],
                "url": "/api/exported-html",
                "download_url": "/api/exported-html?download=1",
            }

    def recover(self, body: dict) -> dict:
        with self.lock:
            if self.storage != "html":
                raise HttpError(400, "recovery is only available for HTML decks")
            action = str(body.get("action") or "")
            if action == "discard":
                self._clear_recovery_draft(clear_assets=True)
                self.recovery_draft = None
                self._draft_ops = 0
                self._pending_asset_refs.clear()
                self.rev.bump("discarded recovery draft")
                return {"recovered": False, "discarded": True, "dirty": self.dirty}
            if action == "apply":
                draft = self.recovery_draft or self._read_recovery_draft_file()
                if not draft or not isinstance(draft.get("doc"), dict):
                    raise HttpError(404, "no recovery draft available")
                self.deck.doc = _to_ruamel(draft["doc"])
                raw_idx = draft.get("asset_index") or {}
                self.deck.asset_index = {str(k): str(v) for k, v in raw_idx.items()}
                assets_refs = draft.get("assets_refs") or {}
                if isinstance(assets_refs, dict) and self.recovery_dir is not None:
                    for key, info in assets_refs.items():
                        if key not in self.deck.assets and isinstance(info, dict) and info.get("file"):
                            blob_path = self.recovery_dir / "assets" / str(info["file"])
                            if blob_path.is_file():
                                mime = str(info.get("mime") or "application/octet-stream")
                                b64 = base64.b64encode(blob_path.read_bytes()).decode("ascii")
                                self.deck.assets[key] = f"data:{mime};base64,{b64}"
                                self._pending_asset_refs[key] = info
                self.deck.findings = self.deck.check()
                self.error = None
                self.undo.clear()
                self.redo.clear()
                self.recovery_draft = None
                self._draft_ops = int(draft.get("ops") or 0)
                self._recompute_dirty()
                self.rev.bump("recovered unsaved edits")
                return {"recovered": True, "dirty": self.dirty}
            raise HttpError(400, "action must be 'apply' or 'discard'")

    def _start_auto_import(self, source: Path) -> None:
        """Import an eligible foreign ``.html`` deck in the background and switch the live session to the new file."""
        src = Path(source).expanduser().resolve()
        with self.lock:
            self.importing = {
                "source": str(src),
                "filename": src.name,
                "status": f"Importing {src.name} into Liv format…",
            }
            self.error = None
            self.rev.bump(f"importing {src.name}…")

        def on_log(msg: str) -> None:
            with self.lock:
                if self.importing is None:
                    return
                self.importing["status"] = f"Importing {src.name} ({msg})…"
                self.rev.bump()

        def worker() -> None:
            from . import importer
            try:
                out_path, report = importer.auto_import_html(src, log=on_log)
            except Exception as error:                  # noqa: BLE001
                with self.lock:
                    self.importing = None
                    self.error = str(error)
                    self.rev.bump(f"import failed: {error}", kind="error")
                return
            with self.lock:
                self.importing = None
                n_slides = report.get("slides")
                detail = f" ({n_slides} slides)" if n_slides else ""
                try:
                    self._switch_to(
                        out_path,
                        bump_reason=f"Imported {src.name} → {out_path.name}{detail}",
                        bump_kind="notice",
                    )
                except HttpError as error:
                    self.error = error.message
                    self.rev.bump(f"import failed: {error.message}", kind="error")

        thread = threading.Thread(target=worker, daemon=True)
        self._import_thread = thread
        thread.start()

    def _switch_to(self, target: Path, *, bump_reason: str | None = None, bump_kind: str = "info") -> None:
        """Atomically switch this live session to ``target`` (a ``.html`` file or deck folder) under ``self.lock``."""
        self._cancel_html_sync_timer()
        target = htmldoc.resolve_source_target(Path(target)).resolve()
        if target.is_file() and target.name == "deck.yaml":
            load_target = target.parent
        else:
            load_target = target
        try:
            new_deck = Deck.load(load_target)
        except DeckError as error:
            raise HttpError(400, str(error)) from None

        prev_path = self.path.resolve() if getattr(self, "path", None) else None
        self.deck = new_deck
        self.storage = new_deck.storage
        self.path = new_deck.path.resolve()
        switched_deck = prev_path is not None and self.path != prev_path
        if switched_deck:
            self.agent.reset(persist=False)
        self.sidecar = new_deck.sidecar
        self.dir = (self.sidecar if self._has_sidecar() else self.path.parent) if self.storage == "html" else new_deck.dir.resolve()
        self.state_dir = state_dir_for(self.path if self.storage == "html" else self.dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        if switched_deck:
            self.agent.restore(force=True)
        self.recovery_dir = _recovery_dir_for(self.path) if self.storage == "html" else None
        self.state = self._read_json("state.json") or {}
        self.measured = None
        self.undo.clear()
        self.redo.clear()
        self.error = None
        self.bad_text = None
        self.exported_pdf = None
        self.exported_html = None
        self.synced_html_path = None
        self.external_conflict = False
        self.dirty = False
        self._draft_ops = 0
        self._pending_asset_refs.clear()
        self.recovery_draft = None
        self.untrusted = False
        if self.storage == "html":
            self.clean_doc_sha = self.deck.sha1()
            self.clean_assets_sha = self.deck.assets_sha()
            self.written_sha = self.deck.disk_sha256
            self.untrusted = not trust.is_trusted(self.path, self.deck)
            self._load_recovery_draft()
        else:
            self.clean_doc_sha = None
            self.clean_assets_sha = None
            self.written_sha = hashlib.sha1(self.deck.text.encode("utf-8")).hexdigest()
            self.untrusted = False
            self._sync_folder_html_on_open()
        self.last_lint = _lint_key(*_lint_partition(self.deck.resolved(), None))
        self.watcher.resync()
        _update_registry(self)
        self.rev.bump(bump_reason or f"opened {self.path.name}", kind=bump_kind)

    def new_deck(self, body: dict) -> dict:
        with self.lock:
            if self.dirty and not body.get("discard"):
                raise _HttpErrorWithExtra(409, "unsaved edits in current deck; save or discard first", conflict=True, dirty=True)
            raw = str(body.get("path") or "").strip()
            if not raw:
                raise HttpError(400, "path is required")
            target = Path(raw).expanduser()
            if not target.is_absolute():
                target = self.path.parent / target
            target = htmldoc.resolve_source_target(target).resolve()
            title = str(body.get("title") or target.stem or "Untitled Deck")
            if target.suffix.lower() in (".html", ".htm"):
                self._clear_recovery_draft(clear_assets=True, recovery_dir=_recovery_dir_for(target))
                create_starter_html(target, title=title)
            else:
                from . import guide, weekly, yamlio
                target.mkdir(parents=True, exist_ok=True)
                (target / "figures").mkdir(exist_ok=True)
                slides = [
                    {"id": "title", "template": "title", "title": title, "subtitle": "", "byline": ""},
                    {"id": "first", "template": "figure", "title": "Claim…", "takeaway": "So what…"},
                ]
                doc = {"liv": 1, "meta": {"title": title}, "slides": slides}
                (target / "deck.yaml").write_text(yamlio.dumps(doc), encoding="utf-8")
                guide.install(target, weekly=False)
                weekly.write_wrapper(target, made_by="liv new")
            self._switch_to(target, bump_reason=f"created {target.name}")
            return {"file": str(self.path), "dir": str(self.dir), "storage": self.storage}

    def open_deck(self, body: dict) -> dict:
        with self.lock:
            if body.get("action") == "reload":
                if self.dirty and not body.get("discard"):
                    raise _HttpErrorWithExtra(409, "unsaved edits in current deck; discard to reload", conflict=True, dirty=True)
                self._switch_to(self.path, bump_reason=f"reloaded {self.path.name}")
                return {"file": str(self.path), "dir": str(self.dir), "storage": self.storage}

            raw = str(body.get("path") or "").strip()
            if not raw:
                raise HttpError(400, "path is required")
            target = Path(raw).expanduser()
            if not target.is_absolute():
                target = self.path.parent / target
            target = htmldoc.resolve_source_target(target).resolve()
            if target == self.path.resolve() and not self.dirty:
                self._switch_to(target, bump_reason=f"reloaded {target.name}")
                return {"file": str(self.path), "dir": str(self.dir), "storage": self.storage}
            if self.dirty and not body.get("discard"):
                raise _HttpErrorWithExtra(409, "unsaved edits in current deck; save or discard before opening another deck", conflict=True, dirty=True)
            if not target.exists():
                raise HttpError(404, f"not found: {target}")
            if self.importing is not None:
                raise HttpError(409, "an import is already in progress")
            if (
                target.is_file()
                and target.suffix.lower() in (".html", ".htm")
                and not htmldoc.has_liv_marker(target)
            ):
                self._start_auto_import(target)
                return {"importing": True, "source": str(target), "filename": target.name}
            self._switch_to(target, bump_reason=f"opened {target.name}")
            return {"file": str(self.path), "dir": str(self.dir), "storage": self.storage}

    def dialog_open(self, body: dict) -> dict:
        if sys.platform != "darwin" or os.environ.get("LIV_NO_NATIVE_DIALOG") == "1":
            return {"fallback": True}
        script = 'POSIX path of (choose file with prompt "Open liv presentation")'
        try:
            run = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            return {"fallback": True}
        if run.returncode == 0 and run.stdout.strip():
            return {"path": run.stdout.strip()}
        err = run.stderr or ""
        if "User canceled" in err or "-128" in err:
            return {"cancelled": True}
        return {"fallback": True}

    def dialog_save(self, body: dict) -> dict:
        if sys.platform != "darwin" or os.environ.get("LIV_NO_NATIVE_DIALOG") == "1":
            return {"fallback": True}
        default_name = str(body.get("defaultName") or (self.path.with_suffix(".html").name))
        script = (
            "on run argv\n"
            '  POSIX path of (choose file name with prompt "Save presentation as" default name (item 1 of argv))\n'
            "end run"
        )
        try:
            run = subprocess.run(["osascript", "-e", script, "--", default_name], capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            return {"fallback": True}
        if run.returncode == 0 and run.stdout.strip():
            return {"path": run.stdout.strip()}
        err = run.stderr or ""
        if "User canceled" in err or "-128" in err:
            return {"cancelled": True}
        return {"fallback": True}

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
        if out:
            p = Path(out)
            if p.is_absolute():
                target = p
            elif self.storage == "html" and not self._has_sidecar():
                target = self.path.parent / p
            else:
                target = self.dir / "build" / p
        elif self.storage == "html" and not self._has_sidecar():
            target = self.path.with_name(f"{self.path.stem}-handout.pdf") if handout else self.path.with_suffix(".pdf")
        else:
            name = self._default_pdf_name(handout)
            target = self.dir / "build" / name
        self._guard(target)
        self._flush_html_sync()
        result = export_mod.export_pdf(f"http://127.0.0.1:{self.port}", target, steps="final" if final else "all", handout=handout)
        self.exported_pdf = target.resolve()
        result["url"] = "/api/exported-pdf"
        result["download_url"] = "/api/exported-pdf?download=1"
        self.rev.bump(f"exported {target.name} ({result.get('pages', '?')} pages, {result['seconds']} s)")
        return result

    def list_files(self) -> dict:
        """Image files under the deck folder (for the figure picker), newest first."""
        from .model import IMAGE_SUFFIXES
        out = []
        if self.storage == "html" and not self._has_sidecar():
            for key, uri in sorted(self.deck.assets.items()) if self.deck else []:
                out.append({"path": key, "bytes": len(uri), "mtime": 0})
            return {"files": out[:500]}
        for path in self.dir.rglob("*"):
            rel = path.relative_to(self.dir)
            if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES and not any(part.startswith(".") or part == "build" for part in rel.parts):
                stat = path.stat()
                out.append({"path": rel.as_posix(), "bytes": stat.st_size, "mtime": stat.st_mtime})
        out.sort(key=lambda f: -f["mtime"])
        return {"files": out[:500]}

    def upload(self, body: dict) -> dict:
        """Save a dropped image (base64) under figures/ (YAML/sidecar) or recovery assets (HTML); returns path / asset_id."""
        name = re.sub(r"[^A-Za-z0-9._-]+", "-", str(body.get("name") or "figure.png")).strip("-") or "figure.png"
        data = base64.b64decode(str(body.get("data", "")).split(",")[-1])
        if not data:
            raise HttpError(400, "no file data")

        if self.storage == "html" and not self._has_sidecar():
            with self.lock:
                if self.deck is None:
                    raise HttpError(409, f"{self.path.name} does not load")
                from . import bundle as bundle_mod
                mime = bundle_mod._guess_mime(Path(name), data)
                ext = _MIME_EXT.get(mime) or (Path(name).suffix.lower() or ".bin")
                key = self.deck.add_asset_bytes(data, mime, name=name)
                digest = key.split(":", 1)[1]
                if self.recovery_dir is not None:
                    assets_dir = self.recovery_dir / "assets"
                    assets_dir.mkdir(parents=True, exist_ok=True)
                    blob_name = f"{digest}{ext}"
                    (assets_dir / blob_name).write_bytes(data)
                    self._pending_asset_refs[key] = {"file": blob_name, "mime": mime, "name": name}
                self._draft_ops += 1
                self._recompute_dirty()
                self._sync_recovery_draft(ops_delta=0)
                self.rev.bump(f"uploaded {name}")
                return {"path": key, "asset_id": key}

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
        rel_path = target.relative_to(self.dir).as_posix()
        if self.storage == "html" and self.deck is not None:
            from . import bundle as bundle_mod
            mime = bundle_mod._guess_mime(target, data)
            self.deck.add_asset_bytes(data, mime, name=rel_path)
            self._recompute_dirty()
            self._sync_recovery_draft(ops_delta=1)
        self.watcher.resync()
        if self.storage == "yaml":
            self._schedule_html_sync()
        return {"path": rel_path}

    # ------------------------------------------------------------------------------------------- clipboard ---
    def _deck_key(self) -> str:
        return os.path.realpath(str(self.path))

    def _ingest_asset_bytes(self, name: str, data: bytes, mime: str | None = None) -> tuple[str, bool]:
        """Store ``data`` into this deck (HTML embedded asset or figures/ file). Caller holds ``self.lock``.
        Returns ``(ref, wrote_disk)``."""
        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-", str(name or "figure.png")).strip("-") or "figure.png"
        from . import bundle as bundle_mod
        eff_mime = mime or bundle_mod._guess_mime(Path(safe_name), data)
        ext = _MIME_EXT.get(eff_mime) or (Path(safe_name).suffix.lower() or ".bin")
        if not Path(safe_name).suffix and ext:
            safe_name = f"{safe_name}{ext}"

        if self.storage == "html" and not self._has_sidecar():
            key = self.deck.add_asset_bytes(data, eff_mime, name=safe_name)
            digest = key.split(":", 1)[1]
            if self.recovery_dir is not None:
                assets_dir = self.recovery_dir / "assets"
                assets_dir.mkdir(parents=True, exist_ok=True)
                blob_name = f"{digest}{ext}"
                (assets_dir / blob_name).write_bytes(data)
                self._pending_asset_refs[key] = {"file": blob_name, "mime": eff_mime, "name": safe_name}
            return key, False

        folder = self.dir / "figures"
        self._guard(folder / safe_name, follow=False)
        folder.mkdir(exist_ok=True)
        target = folder / safe_name
        stem, suffix = target.stem, target.suffix
        n = 2
        while target.exists() and target.read_bytes() != data:
            target = folder / f"{stem}-{n}{suffix}"
            n += 1
        wrote_disk = False
        if not target.exists():
            self._guard(target)
            target.write_bytes(data)
            wrote_disk = True
        rel_path = target.relative_to(self.dir).as_posix()
        if self.storage == "html" and self.deck is not None:
            self.deck.add_asset_bytes(data, eff_mime, name=rel_path)
        return rel_path, wrote_disk

    def _import_clipboard_assets(self, assets: dict[str, dict], *, same_deck: bool) -> dict[str, str]:
        """Bring staged clipboard asset bytes into this deck; caller holds ``self.lock``."""
        ref_map: dict[str, str] = {}
        wrote_any = False
        for old_ref, info in (assets or {}).items():
            if not isinstance(old_ref, str) or not isinstance(info, dict):
                continue
            if same_deck and self.deck is not None and self.deck._asset_exists(old_ref):
                ref_map[old_ref] = old_ref
                continue
            raw_b64 = info.get("data")
            if not isinstance(raw_b64, str) or not raw_b64:
                continue
            try:
                raw = base64.b64decode(raw_b64)
            except ValueError:
                continue
            if not raw:
                continue
            new_ref, wrote_disk = self._ingest_asset_bytes(
                str(info.get("name") or "figure.png"),
                raw,
                str(info.get("mime")) if info.get("mime") else None,
            )
            ref_map[old_ref] = new_ref
            wrote_any = wrote_any or wrote_disk
        if wrote_any:
            self.watcher.resync()
        return ref_map

    def clipboard_copy(self, body: dict) -> dict:
        """Stage copied slides or elements (plus referenced assets) in the user-local clipboard store."""
        try:
            clip_id = clipboard_mod.validate_clip_id(body.get("id"))
        except ValueError as error:
            raise HttpError(400, str(error)) from None
        kind = str(body.get("kind") or "")
        if kind not in ("slides", "elements"):
            raise HttpError(400, f"unknown clipboard kind: {kind!r}")

        with self.lock:
            if self.storage != "html":
                self.catch_up()
            if self.deck is None or self.error:
                raise HttpError(409, f"{self.path.name} does not load: {self.error}")
            deck_key = self._deck_key()
            if kind == "slides":
                slide_ids = [str(s) for s in (body.get("slide_ids") or []) if s]
                slides, assets = clipboard_mod.serialize_slides(self.deck, slide_ids)
                if not slides:
                    raise HttpError(400, "no matching slides to copy")
                entry = {
                    "kind": "slides",
                    "deck_key": deck_key,
                    "was_cut": bool(body.get("was_cut")),
                    "slides": slides,
                    "assets": assets,
                }
                count = len(slides)
            else:
                items = body.get("items") or []
                refs: list[str] = [str(r) for r in (body.get("assets") or []) if isinstance(r, str)]
                for it in items:
                    if not isinstance(it, dict):
                        continue
                    for src_val in (it.get("src"), (it.get("original") or {}).get("src") if isinstance(it.get("original"), dict) else None):
                        if isinstance(src_val, str) and src_val:
                            refs.append(src_val)
                    orig = it.get("original") if isinstance(it.get("original"), dict) else {}
                    if isinstance(orig.get("poster"), str) and orig["poster"]:
                        refs.append(orig["poster"])
                    for field in ("html", "css", "js"):
                        val = orig.get(field)
                        if isinstance(val, str):
                            refs.extend(clipboard_mod._SHA256_REF_RE.findall(val))
                assets = clipboard_mod.extract_assets(self.deck, refs)
                entry = {
                    "kind": "elements",
                    "deck_key": deck_key,
                    "source_slide_id": body.get("source_slide_id"),
                    "was_cut": bool(body.get("was_cut")),
                    "items": items,
                    "assets": assets,
                }
                count = len(items)

        clipboard_mod.save_entry(clip_id, entry)
        return {"id": clip_id, "kind": kind, "count": count, "assets": len(assets)}

    def clipboard_import_assets(self, body: dict) -> dict:
        """Import assets from a staged clipboard entry into this deck (used by cross-deck element paste)."""
        clip_id = body.get("clip_id")
        if not clip_id:
            return {"map": {}}
        entry = clipboard_mod.wait_entry(str(clip_id))
        if entry is None:
            return {"map": {}}
        with self.lock:
            if self.storage != "html":
                self.catch_up()
            if self.deck is None or self.error:
                raise HttpError(409, f"{self.path.name} does not load: {self.error}")
            same_deck = entry.get("deck_key") == self._deck_key()
            ref_map = self._import_clipboard_assets(entry.get("assets") or {}, same_deck=same_deck)
            if self.storage == "html" and ref_map:
                self._recompute_dirty()
                self._sync_recovery_draft(ops_delta=0)
            return {"map": ref_map}

    def clipboard_paste(self, body: dict) -> dict:
        """Paste slides (applied atomically as one undo step) or return staged elements with imported assets."""
        clip_id = body.get("clip_id")
        entry = clipboard_mod.wait_entry(str(clip_id)) if clip_id else clipboard_mod.load_latest()
        if entry is None:
            raise HttpError(404, "nothing on the liv clipboard to paste")
        kind = entry.get("kind")

        if kind == "elements":
            with self.lock:
                if self.storage != "html":
                    self.catch_up()
                if self.deck is None or self.error:
                    raise HttpError(409, f"{self.path.name} does not load: {self.error}")
                same_deck = entry.get("deck_key") == self._deck_key()
                ref_map = self._import_clipboard_assets(entry.get("assets") or {}, same_deck=same_deck)
                if self.storage == "html" and ref_map:
                    self._recompute_dirty()
                    self._sync_recovery_draft(ops_delta=0)
            return {
                "kind": "elements",
                "id": entry.get("id"),
                "items": entry.get("items") or [],
                "map": ref_map,
                "source_deck_key": entry.get("deck_key"),
                "source_slide_id": entry.get("source_slide_id"),
                "was_cut": bool(entry.get("was_cut")),
            }

        if kind != "slides":
            raise HttpError(400, f"unsupported clipboard kind: {kind!r}")
        slides_in = entry.get("slides") or []
        if not slides_in:
            raise HttpError(400, "clipboard has no slides")
        after_req = body.get("after")

        def _build_ops(same_deck: bool, ref_map: dict[str, str]) -> tuple[list[dict], list[str]]:
            taken = {str(s.get("id")) for s in ops_mod.slides_list(self.deck) if isinstance(s, dict)}
            cursor = str(after_req) if after_req and str(after_req) in taken else None
            ops_list: list[dict] = []
            pasted_ids: list[str] = []
            for item in slides_in:
                spec, sid = clipboard_mod.adapt_slide_for_deck(item, self.deck, same_deck=same_deck, taken_ids=taken)
                spec = clipboard_mod.rewrite_slide_refs(spec, ref_map)
                ops_list.append({"op": "add_slide", "id": sid, "after": cursor, "slide": spec})
                cursor = sid
                pasted_ids.append(sid)
            return ops_list, pasted_ids

        with self.lock:
            if self.storage == "html":
                if self.deck is None or self.error:
                    raise HttpError(409, f"{self.path.name} does not load: {self.error}")
                before_doc = json.dumps(self.deck.plain(), ensure_ascii=False)
                before_assets = dict(self.deck.assets)
                same_deck = entry.get("deck_key") == self._deck_key()
                try:
                    ref_map = self._import_clipboard_assets(entry.get("assets") or {}, same_deck=same_deck)
                    ops_list, pasted_ids = _build_ops(same_deck, ref_map)
                    summaries = ops_mod.apply_all(self.deck, ops_list)
                except (ops_mod.OpError, HttpError) as error:
                    self.deck.doc = _to_ruamel(json.loads(before_doc))
                    self.deck.assets = dict(before_assets)
                    raw_idx = self.deck.plain().get("asset_index")
                    self.deck.asset_index = {str(k): str(v) for k, v in raw_idx.items()} if isinstance(raw_idx, dict) else {}
                    self.deck.refresh_theme()
                    if isinstance(error, HttpError):
                        raise
                    raise HttpError(409, str(error)) from None
                self.deck.findings = self.deck.check()
                after_doc = json.dumps(self.deck.plain(), ensure_ascii=False)
                after_assets = dict(self.deck.assets)
                summary = "; ".join(summaries)
                self.undo.append({
                    "before_doc": before_doc, "before_assets": before_assets,
                    "after_doc": after_doc, "after_assets": after_assets,
                    "summary": summary,
                })
                self.undo = self.undo[-200:]
                self.redo.clear()
                self._recompute_dirty()
                self._sync_recovery_draft(ops_delta=len(ops_list))
                self._journal(ops_list, summaries)
                self.error = None
                self.rev.bump(summary)
                return {
                    "kind": "slides", "slide_ids": pasted_ids,
                    "rev": self.rev.rev, "summary": summary, "dirty": self.dirty,
                }

            ref_map_cache: dict[str, str] | None = None
            for _ in range(20):
                self.catch_up()
                if self.deck is None or self.error:
                    raise HttpError(409, f"deck.yaml does not load, so nothing is written until it is fixed: {self.error}")
                before = self.deck.text
                same_deck = entry.get("deck_key") == self._deck_key()
                if ref_map_cache is None:
                    ref_map_cache = self._import_clipboard_assets(entry.get("assets") or {}, same_deck=same_deck)
                ops_list, pasted_ids = _build_ops(same_deck, ref_map_cache)
                try:
                    summaries = ops_mod.apply_all(self.deck, ops_list)
                except ops_mod.OpError as error:
                    raise HttpError(409, str(error)) from None
                try:
                    after = self.deck.save()
                    break
                except DeckChanged:
                    continue
                except DeckError as error:
                    self.deck = Deck.from_text(before, self.path)
                    raise HttpError(500, str(error)) from None
            else:
                raise HttpError(409, "deck.yaml kept changing while this edit was written: try again")
            self.deck.findings = self.deck.check()
            self.written_sha = hashlib.sha1(after.encode("utf-8")).hexdigest()
            summary = "; ".join(summaries)
            self.undo.append({"before": before, "after": after, "summary": summary})
            self.undo = self.undo[-200:]
            self.redo.clear()
            self._journal(ops_list, summaries)
            self.watcher.resync()
            self.error = None
            self.rev.bump(summary)
            return {"kind": "slides", "slide_ids": pasted_ids, "rev": self.rev.rev, "summary": summary}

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
            raise HttpError(409, f"deck does not load: {self.error}")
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
        if self.storage == "html":
            self.fig_refresh({"message": message})
            return
        with self.lock:
            self.reload(message)
            self.watcher.resync()
            self._schedule_html_sync()

    def fig_refresh(self, body: dict | None = None) -> dict:
        """Refresh embedded asset bytes from ``self.sidecar`` (or ``self.dir``) in memory, update dirty & recovery, bump SSE."""
        from . import figs
        with self.lock:
            if self.deck is None or self.error:
                raise HttpError(409, f"{self.path.name} does not load: {self.error}")
            if self.storage != "html":
                self.reload("fig-refresh")
                return {"updated": [], "dirty": False, "rev": self.rev.rev}
            body = body or {}
            base_dir = (self.sidecar if self._has_sidecar() else (self.path.parent if self.storage == "html" else self.dir)).resolve()
            if not base_dir.is_dir():
                raise HttpError(409, f"no sidecar or deck directory found: {base_dir}")
            raw_srcs: list[str] = []
            if body.get("src"):
                raw_srcs.append(str(body["src"]))
            if isinstance(body.get("srcs"), list):
                raw_srcs.extend(str(s) for s in body["srcs"] if s)
            srcs = raw_srcs if raw_srcs else None
            updated = figs.refresh_html_assets(self.deck, srcs, base_dir=base_dir)
            if self.recovery_dir is not None and updated:
                assets_dir = self.recovery_dir / "assets"
                assets_dir.mkdir(parents=True, exist_ok=True)
                for rel in updated:
                    key = self.deck.asset_index.get(rel)
                    if key and key in self.deck.assets:
                        raw = self.deck.read_asset_bytes(key)
                        if raw is not None:
                            mime = _asset_mime(self.deck, key, raw)
                            ext = _MIME_EXT.get(mime) or (Path(rel).suffix.lower() or ".bin")
                            digest = key.split(":", 1)[1]
                            blob_name = f"{digest}{ext}"
                            (assets_dir / blob_name).write_bytes(raw)
                            self._pending_asset_refs[key] = {"file": blob_name, "mime": mime, "name": rel}
            if body.get("slide") and body.get("figure") and "recipe" in body and body.get("kept_in") == "recipe":
                figs._sync_html_recipe(self.deck, str(body["slide"]), str(body["figure"]), body.get("recipe"))
            self.deck.findings = self.deck.check()
            self._recompute_dirty()
            self._sync_recovery_draft(ops_delta=1 if updated else 0)
            msg = str(body.get("message") or (f"refreshed {', '.join(updated[:4])}" if updated else "refreshed figures"))
            self.watcher.resync()
            self.rev.bump(msg)
            return {
                "rev": self.rev.rev,
                "updated": updated,
                "dirty": self.dirty,
                "asset_index": dict(self.deck.asset_index),
            }

    def figure_before(self, query: dict):
        """The file the last redraw of a figure replaced, for the before/after toggle."""
        from . import figs
        with self.lock:
            _, el = self._figure_el(query.get("slide"), query.get("figure"))
            path = figs.previous_file(self.deck, el)
        if path is None:
            return 404, b"no earlier drawing", "text/plain", {}
        return 200, path.read_bytes(), mimetypes.guess_type(str(path))[0] or "application/octet-stream", {}

    def _default_pdf_name(self, handout: bool) -> str:
        meta = (self.deck.plain().get("meta") or {}) if self.deck else {}
        title = str(meta.get("title") or (self.path.stem if self.storage == "html" else self.dir.name))
        slug = re.sub(r"[^A-Za-z0-9]+", "-", title).strip("-").lower() or "deck"
        return f"{slug}{'-handout' if handout else ''}.pdf"


# ---------------------------------------------------------------------------------------------------------- app ---
def _editor_tab_title(data: dict) -> str:
    slides = (data.get("deck") or {}).get("slides") or []
    first = slides[0] if slides and isinstance(slides[0], dict) else None
    raw = first.get("title") if first is not None else None
    title = "" if raw is None else " ".join(str(raw).split())
    return f"{title} - Liv" if title else "Liv"


def _inline_page(name: str, data: dict, extra: dict | None = None, *, remote_defaults: dict | None = None) -> bytes:
    html = (WEB / name).read_text(encoding="utf-8")
    if name == "index.html":
        tab_title = html_mod.escape(_editor_tab_title(data), quote=False)
        html = html.replace("<title>Liv</title>", f"<title>{tab_title}</title>", 1)
    payload = json.dumps({**data, **(extra or {})}, ensure_ascii=False).replace("</", "<\\/")
    faces = "\n".join(
        '@font-face{font-family:"%s";src:url("/files/%s");font-weight:%s;font-style:%s;font-display:block}'
        % (str(f.get("family", "")).replace('"', ""), urllib.parse.quote(str(f.get("src", ""))), f.get("weight", 400), f.get("style", "normal"))
        for f in (((data.get("deck") or {}).get("theme") or {}).get("font_faces") or []) if isinstance(f, dict))
    out = html.replace("/*LIV_FONTS*/", faces).replace("/*LIV_DATA*/null", payload)
    if "/*LIV_REMOTE_DEFAULTS*/{}" in out:
        rem = json.dumps(remote_defaults or {}, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
        out = out.replace("/*LIV_REMOTE_DEFAULTS*/{}", rem)
    return out.encode("utf-8")


def _asset_mime(deck: Deck, key_or_rest: str, raw: bytes) -> str:
    uri_key = key_or_rest if key_or_rest.startswith("sha256:") else deck.asset_index.get(key_or_rest, "")
    uri = deck.assets.get(uri_key, "")
    m = re.match(r"^data:([^;,]+)", uri, re.IGNORECASE)
    if m:
        return m.group(1).strip().lower()
    from . import bundle as bundle_mod
    return bundle_mod._guess_mime(Path(key_or_rest) if not key_or_rest.startswith("sha256:") else None, raw)


def build_app(session: Session) -> App:
    app = App()
    app.static["/web/"] = WEB

    def page(name: str, inline: bool, *, with_remote: bool = False, interactive: bool = False):
        def handler(rest: str, query: dict):
            if interactive:
                session.note_page_load()
            data = session.payload() if inline else {}
            rem = session.present_remote_defaults() if with_remote else None
            return 200, _inline_page(name, data, {"query": query}, remote_defaults=rem), "text/html; charset=utf-8", {}
        return handler

    app.raw["/print"] = page("print.html", inline=True)
    app.raw["/snapshot"] = page("print.html", inline=True)
    app.raw["/handout"] = page("handout.html", inline=True)
    app.raw["/present"] = page("present.html", inline=True, with_remote=True, interactive=True)

    def index(rest: str, query: dict):
        if rest not in ("", "/", "index.html"):
            return 404, b"not found", "text/plain", {}
        session.note_page_load()
        return 200, _inline_page("index.html", session.payload(), {"query": query}), "text/html; charset=utf-8", {}

    def files(rest: str, query: dict):
        with session.lock:
            base_dir = session.dir
            deck = session.deck
            if session.storage == "yaml" or session._has_sidecar():
                target = Path(os.path.abspath(base_dir / rest))     # collapses ".." but keeps links: figures/ may be one
                if base_dir in target.parents and target.is_file():
                    ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
                    stat = target.stat()
                    etag = f'"{stat.st_mtime_ns}-{stat.st_size}"'
                    return 200, target.read_bytes(), ctype, {"Cache-Control": "no-cache", "ETag": etag}
            if deck is not None and (rest.startswith("sha256:") or rest in deck.asset_index):
                raw = deck.read_asset_bytes(rest)
                if raw is not None:
                    ctype = _asset_mime(deck, rest, raw)
                    etag = f'"{hashlib.sha256(raw).hexdigest()}"'
                    return 200, raw, ctype, {"Cache-Control": "no-cache", "ETag": etag}
        return 404, b"no such file", "text/plain", {}

    app.raw["/files/"] = files

    def exported_pdf(rest: str, query: dict):
        with session.lock:
            pdf = session.exported_pdf
        if pdf and pdf.is_file():
            disp = "attachment" if (query.get("download") or [""])[0] == "1" else "inline"
            return 200, pdf.read_bytes(), "application/pdf", {
                "Cache-Control": "no-store",
                "Content-Disposition": f'{disp}; filename="{pdf.name}"',
            }
        return 404, b"no exported pdf", "text/plain", {}

    app.raw["/api/exported-pdf"] = exported_pdf

    def exported_html(rest: str, query: dict):
        want_synced = (query.get("synced") or [""])[0] == "1"
        if want_synced:
            session._cancel_html_sync_timer()
            if session.storage == "yaml":
                session._sync_folder_html_now()
            else:
                session._flush_html_sync()
        with session.lock:
            html_file = session.synced_html_path if want_synced else session.exported_html
            if html_file is None and want_synced and session.storage == "yaml" and session.deck is not None:
                html_file = export_mod.sync_html_path(session.deck)
        if html_file and html_file.is_file():
            disp = "attachment" if (query.get("download") or [""])[0] == "1" else "inline"
            return 200, html_file.read_bytes(), "text/html; charset=utf-8", {
                "Cache-Control": "no-store",
                "Content-Disposition": f'{disp}; filename="{html_file.name}"',
            }
        return 404, b"no exported html", "text/plain", {}

    app.raw["/api/exported-html"] = exported_html

    def favicon(rest: str, query: dict):
        """A browser (headless Chrome too) asks for the page's icon once: there is none, and no 404 line for it."""
        if rest:
            return 404, b"not found", "text/plain", {}
        return 204, b"", "image/x-icon", {"Cache-Control": "max-age=86400"}

    app.raw["/favicon.ico"] = favicon
    app.get["/api/deck"] = lambda q: session.payload()
    app.get["/api/health"] = lambda q: session.health_info()
    app.get["/api/remote-info"] = lambda q: session.remote_info()
    app.post["/api/trust"] = _post_wrap(session.trust_deck)
    app.post["/api/op"] = _post_wrap(session.apply)
    app.post["/api/ops"] = _post_wrap(session.apply)
    app.post["/api/undo"] = _post_wrap(lambda b: session.step("undo"))
    app.post["/api/redo"] = _post_wrap(lambda b: session.step("redo"))
    app.post["/api/state"] = _post_wrap(session.set_state)
    app.get["/api/state"] = lambda q: session.state_info()
    app.post["/api/page-close"] = _post_wrap(session.page_close)
    app.post["/api/layout"] = _post_wrap(session.set_layout)
    app.post["/api/save"] = _post_wrap(session.save)
    app.post["/api/save-as"] = _post_wrap(session.save_as)
    app.post["/api/recover"] = _post_wrap(session.recover)
    app.post["/api/new"] = _post_wrap(session.new_deck)
    app.post["/api/open"] = _post_wrap(session.open_deck)
    app.post["/api/dialog/open"] = _post_wrap(session.dialog_open)
    app.post["/api/dialog/save"] = _post_wrap(session.dialog_save)
    app.post["/api/export-html"] = _post_wrap(session.export_html)
    app.post["/api/export"] = _post_wrap(lambda b: session.export(bool(b.get("final")), bool(b.get("handout")), b.get("out")))
    app.post["/api/reload"] = _post_wrap(lambda b: (session.reload("reloaded"), {})[1])
    app.get["/api/files"] = lambda q: session.list_files()
    app.post["/api/upload"] = _post_wrap(session.upload)
    app.post["/api/clipboard/copy"] = _post_wrap(session.clipboard_copy)
    app.post["/api/clipboard/paste"] = _post_wrap(session.clipboard_paste)
    app.post["/api/clipboard/import-assets"] = _post_wrap(session.clipboard_import_assets)
    app.get["/api/figure"] = session.figure_info
    app.post["/api/fig-refresh"] = _post_wrap(session.fig_refresh)
    app.post["/api/figure/set"] = _post_wrap(session.figure_set)
    app.post["/api/figure/undo"] = _post_wrap(session.figure_undo)
    app.raw["/api/figure/before"] = lambda rest, query: session.figure_before(query)
    app.get["/api/agent/config"] = lambda q: session.agent_config()
    app.get["/api/agent/state"] = lambda q: session.agent_state()
    app.post["/api/agent/send"] = _post_wrap(session.agent_send)
    app.post["/api/agent/cancel"] = _post_wrap(session.agent_cancel)
    app.post["/api/agent/reset"] = _post_wrap(session.agent_reset)
    app.post["/api/agent/warm"] = _post_wrap(session.agent_warm)
    app.post["/api/agent/choose"] = _post_wrap(session.agent_choose)
    app.post["/api/agent/task/new"] = _post_wrap(session.agent_task_new)
    app.post["/api/agent/task/select"] = _post_wrap(session.agent_task_select)
    app.post["/api/agent/task/close"] = _post_wrap(session.agent_task_close)
    app.get["/api/agent/models"] = session.agent_models
    app.get["/api/agent/log"] = session.agent_log

    def events(handler, query):
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Connection", "keep-alive")
        handler.send_header("X-Accel-Buffering", "no")
        handler.end_headers()
        tab = str(query.get("tab") or "")[:40]            # an editor page names itself; the projector does not
        if tab:
            session.page_stream(tab, True)
        else:
            session.present_stream(True)

        def closed() -> bool:                               # the page went away: its end of the stream reads as empty
            try:
                ready, _, _ = select.select([handler.connection], [], [], 0)
                return bool(ready) and handler.connection.recv(1, socket.MSG_PEEK) == b""
            except (OSError, ValueError):
                return True

        rev, seq, aseq, quiet = -1, -1, session.agent_seq, 0.0
        try:
            while True:
                new, moved, amoved, closing = session.wait_stream(rev, seq, aseq, tab, timeout=2.0)
                if closing:
                    return
                if new != rev:
                    rev, seq, quiet = new, moved, 0.0
                    body = json.dumps(session.payload(), ensure_ascii=False)   # carries the selection record too
                    handler.wfile.write(b"event: deck\ndata: " + body.encode("utf-8") + b"\n\n")
                elif moved != seq:
                    seq, quiet = moved, 0.0
                    body = json.dumps({"state": session.state, "open": session.state_open()}, ensure_ascii=False)
                    handler.wfile.write(b"event: state\ndata: " + body.encode("utf-8") + b"\n\n")
                elif amoved != aseq:
                    aseq, quiet = amoved, 0.0
                    body = json.dumps(session.agent_state(), ensure_ascii=False)
                    handler.wfile.write(b"event: agent\ndata: " + body.encode("utf-8") + b"\n\n")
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
            handler.close_connection = True                 # an SSE stream ends at EOF; close the socket on return
            if tab:
                session.page_stream(tab, False)
            else:
                session.present_stream(False)

    app.stream["/events"] = events
    # the editor at the root must come last among raw prefixes: "/" matches everything
    app.raw["/"] = index
    return app


# --------------------------------------------------------------------------------------------- server registry ---
def _servers_dir() -> Path:
    return cache_dir() / "servers"


def _registry_payload(session: Session, port: int) -> dict:
    return {
        "pid": os.getpid(),
        "port": port,
        "file": str(session.path.resolve()),
        "dir": str(session.dir.resolve()),
        "storage": session.storage,
        "started_at": _now(),
    }


def _register_server(session: Session, port: int) -> Path:
    from .yamlio import write_atomic
    sdir = _servers_dir()
    sdir.mkdir(parents=True, exist_ok=True)
    reg = sdir / f"{os.getpid()}-{port}.json"
    write_atomic(reg, json.dumps(_registry_payload(session, port), ensure_ascii=False))
    session._registry_path = reg
    with _REGISTRY_LOCK:
        _ACTIVE_REGISTRIES.add(reg)
    return reg


def _update_registry(session: Session) -> None:
    if session._registry_path is None or session.port is None:
        return
    from .yamlio import write_atomic
    try:
        write_atomic(session._registry_path, json.dumps(_registry_payload(session, session.port), ensure_ascii=False))
    except OSError:
        pass


def _unregister_server(session: Session) -> None:
    reg = session._registry_path
    session._registry_path = None
    if reg is None:
        return
    with _REGISTRY_LOCK:
        _ACTIVE_REGISTRIES.discard(reg)
    try:
        reg.unlink(missing_ok=True)
    except OSError:
        pass


def _pid_alive(pid) -> bool:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def bind_editor(session: Session, port: int = DEFAULT_PORT):
    """(server or None, notes): bind this deck's editor on ``port``, or on the next free port when it is busy, with a
    note saying what holds it.  None when this deck's own editor already answers on ``port`` (no second one there);
    a note too when an editor of this deck runs on another port."""
    here_dir = str(session.dir)
    here_file = str(session.path)
    notes = []
    holder = health(port)
    same_holder = bool(holder) and (
        holder.get("file") == here_file if session.storage == "html" else holder.get("dir") == here_dir
    )
    if same_holder:
        if holder.get("ok"):
            url = f"http://127.0.0.1:{port}/"
            label = session.path.name if session.storage == "html" else session.dir.name
            return None, [f"{label} is already served at {url} (projector at {url}present); "
                          "not starting a second editor (stop that one to restart it)"]
        if _stop_stale_server(port, holder):
            notes.append(f"restarted stale liv server on port {port} (web assets missing after upgrade)")
            holder = None
        else:
            reason = "it has unsaved edits" if holder.get("dirty") else "it did not stop"
            notes.append(f"port {port} holds a stale liv server whose web assets are missing ({reason})")
    target_for_find = session.path if session.storage == "html" else session.dir
    nearby = [*range(port + 1, port + PORT_TRIES), *editor_ports(session.dir)]
    other = find_running(target_for_find, [p for p in dict.fromkeys(nearby) if p != port])
    if not other:
        other_reg = find_running(target_for_find)
        if other_reg and not other_reg.endswith(f":{port}"):
            other = other_reg
    if other:
        notes.append(f"this deck is also served at {other}/: two editors, each with its own undo")
    server = serve(build_app(session), port)
    _wrap_post_extras(server)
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
    attach(server.RequestHandlerClass, AccessLog("liv", routes=ROUTES))
    return True


def run(deck_dir: Path, port: int = DEFAULT_PORT, open_browser: bool = True, present: bool = False,
        *, auto_import: bool = False, keep_alive: bool = False, close_grace=_UNSET) -> None:
    grace = None if keep_alive else (_default_close_grace() if close_grace is _UNSET else close_grace)
    session = Session(deck_dir, register=True, auto_import=auto_import, save_on_close=True, close_grace=grace)
    server, notes = bind_editor(session, port)
    for note in notes:
        print(f"liv: {note}", flush=True)
    if server is None:
        if open_browser:
            webbrowser.open(f"http://127.0.0.1:{port}/" + ("present" if present else ""))
        return
    session.set_shutdown_callback(server.shutdown)
    log_access(server)                                  # the published editor only: one on another port logs nothing
    _register_server(session, server.server_port)
    url = f"http://127.0.0.1:{server.server_port}/"
    threading.Thread(target=session.watcher.run, daemon=True).start()
    n = len(session.deck.plain().get("slides") or []) if session.deck else 0
    label = session.path.name if session.storage == "html" else session.dir.name
    stop_hint = "Ctrl-C stops" if grace is None else "closes with editor, or Ctrl-C"
    if session.importing:
        print(f"liv: {url}  (importing {label}…; {stop_hint})", flush=True)
    else:
        print(f"liv: {url}  ({label}: {n} slides; projector at {url}present; {stop_hint})", flush=True)
    if session.error:
        print(f"  {session.path.name} does not load yet: {session.error}", flush=True)
    if open_browser:
        webbrowser.open(url + ("present" if present else ""))
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        if session._shutdown_triggered:
            saved_note = f" (saved {session.path.name})" if session._saved_on_close else ""
            print(f"liv: editor closed{saved_note} — server stopped", flush=True)
        session.close()
        _unregister_server(session)
        server.server_close()


class Background:
    """A server on a free port in a daemon thread, for exports and tests without a running editor."""

    def __init__(
        self,
        deck_dir: Path,
        port: int = 8900,
        *,
        register: bool = False,
        auto_import: bool = False,
        save_on_close: bool | None = None,
        close_grace: float | None = None,
    ):
        effective_save = (close_grace is not None) if save_on_close is None else bool(save_on_close)
        self.session = Session(
            deck_dir,
            register=register,
            auto_import=auto_import,
            save_on_close=effective_save,
            close_grace=close_grace,
        )
        self.app = build_app(self.session)
        self.server = serve(self.app, port)
        _wrap_post_extras(self.server)
        self.session.port = self.server.server_port
        if close_grace is not None:
            self.session.set_shutdown_callback(self.server.shutdown)
        if register:
            _register_server(self.session, self.server.server_port)
        self.base = f"http://127.0.0.1:{self.server.server_port}"

        def _serve_loop() -> None:
            try:
                self.server.serve_forever(poll_interval=0.1)
            finally:
                self.session.close()
                _unregister_server(self.session)
                self.server.server_close()

        self.thread = threading.Thread(target=_serve_loop, daemon=True)
        self.thread.start()
        threading.Thread(target=self.session.watcher.run, daemon=True).start()     # file edits reach the pages here too

    def close(self) -> None:
        self.session.close()
        self.server.shutdown()
        self.thread.join(timeout=5.0)
        _unregister_server(self.session)
        self.server.server_close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _probe_web_index(port: int, timeout: float = 0.3) -> bool:
    """Check whether a running liv server's ``/web/index.html`` is still on disk (detects pre-upgrade zombies)."""
    import urllib.request
    req = urllib.request.Request(f"http://127.0.0.1:{port}/web/index.html", method="HEAD")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= resp.status < 300
    except Exception:                                   # noqa: BLE001
        return False


def _stop_stale_server(port: int, info: dict, reg_file: Path | None = None, timeout: float = 2.0) -> bool:
    """Stop a clean pre-upgrade server whose web assets disappeared on disk; returns True once the port is clear."""
    if info.get("web_ok") is not False or info.get("dirty"):
        return False
    pid = info.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0 or pid == os.getpid():
        return False
    if not _pid_alive(pid):
        return True
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    except OSError:
        return False
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _pid_alive(pid) or health(port, timeout=0.15) is None:
            break
        time.sleep(0.05)
    if health(port, timeout=0.15) is not None:
        return False
    for candidate in (reg_file, _servers_dir() / f"{pid}-{port}.json"):
        if candidate is not None:
            try:
                candidate.unlink(missing_ok=True)
            except OSError:
                pass
    return True


def retire_stale_servers(deck_dir: Path) -> list[str]:
    """Stop any registered clean server for ``deck_dir`` whose web assets vanished after an upgrade."""
    target_path = htmldoc.resolve_source_target(Path(deck_dir))
    target_real = str(target_path.resolve())
    target_yaml = str((target_path / "deck.yaml").resolve()) if target_path.is_dir() else None
    notes: list[str] = []
    sdir = _servers_dir()
    if not sdir.is_dir():
        return notes
    for reg_file in sorted(sdir.glob("*.json")):
        try:
            entry = json.loads(reg_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(entry, dict):
            continue
        pid = entry.get("pid")
        port = entry.get("port")
        if not _pid_alive(pid):
            try:
                reg_file.unlink(missing_ok=True)
            except OSError:
                pass
            continue
        if not _matches_target(entry, target_path, target_real, target_yaml):
            continue
        if isinstance(port, int) and not isinstance(port, bool):
            info = health(port)
            if info and info.get("web_ok") is False and _matches_target(info, target_path, target_real, target_yaml):
                if _stop_stale_server(port, info, reg_file=reg_file):
                    notes.append(f"stopped stale liv server on port {port} (web assets missing after upgrade)")
    return notes


def health(port: int, timeout: float = 0.3) -> dict | None:
    """What a liv editor on 127.0.0.1:``port`` says of itself (``{ok, web_ok, version, rev, dir, file, storage, dirty, pid}``); None when none answers."""
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=timeout) as resp:
            info = json.loads(resp.read().decode("utf-8"))
    except Exception:                                   # noqa: BLE001
        return None
    if not (isinstance(info, dict) and isinstance(info.get("dir"), str)):
        return None
    if "web_ok" not in info:
        web_ok = _probe_web_index(port, timeout=timeout)
        info["web_ok"] = web_ok
        if not web_ok:
            info["ok"] = False
    return info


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


def _matches_target(info: dict, target_path: Path, target_real: str, target_yaml: str | None) -> bool:
    if not isinstance(info, dict):
        return False
    info_file = info.get("file")
    info_dir = info.get("dir")
    if target_path.suffix.lower() in (".html", ".htm"):
        return info_file == target_real
    return (
        info_dir == target_real
        or info_file == target_real
        or (target_yaml is not None and info_file == target_yaml)
    )


def find_running(deck_dir: Path, ports=None) -> str | None:
    """The base URL of an editor already serving ``deck_dir`` (folder or ``.html``), if any.
    When ``ports`` is None, scans ``<cache_dir>/servers/*.json`` first, then falls back to ``editor_ports`` for folders."""
    target_path = htmldoc.resolve_source_target(Path(deck_dir))
    target_real = str(target_path.resolve())
    target_yaml = str((target_path / "deck.yaml").resolve()) if target_path.is_dir() else None

    if ports is None:
        sdir = _servers_dir()
        if sdir.is_dir():
            for reg_file in sorted(sdir.glob("*.json")):
                try:
                    entry = json.loads(reg_file.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if not isinstance(entry, dict):
                    continue
                pid = entry.get("pid")
                port = entry.get("port")
                if not _pid_alive(pid):
                    try:
                        reg_file.unlink(missing_ok=True)
                    except OSError:
                        pass
                    continue
                if not _matches_target(entry, target_path, target_real, target_yaml):
                    continue
                if isinstance(port, int) and not isinstance(port, bool):
                    info = health(port)
                    if info and info.get("ok") and _matches_target(info, target_path, target_real, target_yaml):
                        return f"http://127.0.0.1:{port}"
        if target_path.suffix.lower() in (".html", ".htm"):
            return None

    probe_ports = editor_ports(target_path if target_path.is_dir() else target_path.parent) if ports is None else ports
    for port in probe_ports:
        info = health(port)
        if info and info.get("ok") and _matches_target(info, target_path, target_real, target_yaml):
            return f"http://127.0.0.1:{port}"
    return None
