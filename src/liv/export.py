"""PDF and standalone HTML export, page snapshots and the measured page model.

``export_pdf`` prints ``/print`` (a static page: the deck JSON is inlined, nothing stays connected, waiting for
fonts/images/widgets to settle and mark ``document.documentElement.dataset.ready = "1"``) and rewrites the two PDF
dates so the same deck exports byte-identically on the same machine.  ``export_html`` bundles a folder or ``.html`` deck
into a self-contained ``<html data-liv="2">`` file with optional ``--public`` leak enforcement.  ``snapshot_layout``
loads ``/snapshot`` with ``--dump-dom`` and reads the measured page model out of ``<pre id="layout">``.  ``shot``
screenshots one slide.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from urllib.parse import urlencode

from . import chrome

FIXED_DATE = b"D:20260101000000Z"


def fix_dates(pdf: Path) -> int:
    """Replace Chrome's CreationDate/ModDate with a constant (same length, so offsets stay valid); returns the count."""
    data = pdf.read_bytes()
    pattern = re.compile(rb"/(CreationDate|ModDate)\s*\(D:\d{14}[^)]*\)")
    count = 0

    def sub(m):
        nonlocal count
        count += 1
        original = m.group(0)
        replacement = b"/" + m.group(1) + b" (" + FIXED_DATE + b")"
        return replacement.ljust(len(original), b" ") if len(replacement) <= len(original) else original

    out = pattern.sub(sub, data)
    if count:
        pdf.write_bytes(out)
    return count


def print_url(base: str, steps: str = "all", appendix: bool = True, slides: list[str] | None = None, handout: bool = False) -> str:
    params = {"steps": steps, "appendix": "1" if appendix else "0"}
    if slides:
        params["slides"] = ",".join(slides)
    return f"{base}/{'handout' if handout else 'print'}?{urlencode(params)}"


def export_pdf(base: str | Path, out: Path, steps: str = "all", appendix: bool = True, slides: list[str] | None = None,
               handout: bool = False) -> dict:
    """Print the deck at ``base`` (``http://127.0.0.1:PORT`` or a folder / ``.html`` Path) to ``out``; returns {pdf, seconds, pages?}."""
    out = Path(out)
    started = time.time()
    bg = None
    if isinstance(base, str) and base.startswith(("http://", "https://")):
        server_base = base
    else:
        from . import server
        bg = server.Background(Path(base).resolve(), port=0)
        server_base = bg.base
    try:
        chrome.print_pdf(print_url(server_base, steps, appendix, slides, handout), out)
    finally:
        if bg is not None:
            bg.close()
    fix_dates(out)
    result = {"pdf": str(out), "seconds": round(time.time() - started, 2), "bytes": out.stat().st_size}
    try:
        result["pages"] = len(chrome.page_sizes(out))
    except Exception:                                   # noqa: BLE001 - pypdf is optional
        try:
            import re
            pages = len(re.findall(rb"/Type\s*/Page(?![a-zA-Z])", out.read_bytes()))
            if pages > 0:
                result["pages"] = pages
        except OSError:
            pass
    return result


def export_html(
    target: Path | object,
    out: Path,
    *,
    public: bool = False,
    no_remote: bool = False,
    strip_notes: bool = False,
    compact: bool = False,
    system_fonts: bool = False,
    remote_profile: dict | None = None,
) -> dict:
    """Export a folder or ``.html`` deck (or ``Deck`` instance) to a standalone ``<html data-liv="2">`` file."""
    from . import htmldoc, remote_cfg
    from .model import Deck

    if hasattr(target, "plain") and hasattr(target, "resolved"):
        deck = target
    else:
        deck = Deck.load(Path(target))

    out_path = Path(out).resolve()
    if public or no_remote:
        eff_remote = None
    elif remote_profile is not None:
        eff_remote = remote_cfg.presenter_defaults(remote_profile)
    else:
        doc = getattr(deck, "doc", None)
        remote_opt = doc.get("remote") if isinstance(doc, dict) else None
        explicit_disabled = remote_opt is False or (isinstance(remote_opt, dict) and remote_opt.get("enabled") is False)
        if explicit_disabled:
            eff_remote = {}
        else:
            eff_remote = remote_cfg.defaults_for_deck(deck) or getattr(deck, "remote_defaults", None)

    html_text = htmldoc.save_html(
        deck,
        out_path,
        remote_profile=eff_remote,
        public=public,
        no_remote=no_remote,
        strip_notes=strip_notes,
        compact=compact,
        system_fonts=system_fonts,
    )
    return {
        "ok": True,
        "file": str(out_path),
        "bytes": len(html_text.encode("utf-8")),
        "leaks_checked": bool(public),
    }


_CLOUD_ANCESTOR_MARKERS = (".dropbox", ".dropbox.attr", ".stfolder")


def _parse_bool_env(name: str) -> bool | None:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return None
    low = raw.strip().lower()
    if low in ("1", "true", "yes", "on"):
        return True
    if low in ("0", "false", "no", "off"):
        return False
    return None


def is_cloud_synced_path(path: Path) -> bool:
    """Return True when ``path`` lives inside a cloud-synced folder (Dropbox, iCloud Drive, Google Drive,
    OneDrive, Syncthing, or macOS CloudStorage).  Used to keep passive watchers read-only so two machines running
    ``liv`` on the same synced folder never race and create conflicted HTML copies."""
    try:
        resolved = Path(path).expanduser().resolve()
    except OSError:
        resolved = Path(path).expanduser()

    parts_low = [p.lower() for p in resolved.parts]
    for i, part in enumerate(parts_low):
        if part == "dropbox" or part.endswith(" dropbox") or part.startswith("dropbox ("):
            return True
        if part in ("google drive", "icloud drive", "onedrive") or part.startswith("onedrive - "):
            return True
        if part == "library" and i + 1 < len(parts_low) and parts_low[i + 1] in ("cloudstorage", "mobile documents"):
            return True

    cur = resolved if resolved.is_dir() else resolved.parent
    for parent in (cur, *cur.parents):
        for marker in _CLOUD_ANCESTOR_MARKERS:
            try:
                if (parent / marker).exists():
                    return True
            except OSError:
                continue
    return False


def sync_html_config(deck) -> dict | None:
    """Return auto-sync HTML settings for a folder deck, or ``None`` when not a folder deck or explicitly disabled.

    Defaults to presenter copy (``public=False``) at the deck root: ``<deck.dir>/<deck.dir.name>.html``.
    Opt out in ``deck.yaml`` with ``sync_html: false`` (or ``{enabled: false}``), or customize the filename/options
    with ``sync_html: custom.html`` or ``sync_html: {path: custom.html, public: false, compact: false, watch: false}``.
    """
    if getattr(deck, "storage", "yaml") != "yaml":
        return None
    deck_dir = Path(deck.dir).resolve()
    raw_doc = getattr(deck, "doc", None)
    opt = raw_doc.get("sync_html") if isinstance(raw_doc, dict) else None
    if opt is False or opt == "":
        return None
    public = False
    no_remote = False
    strip_notes = False
    compact = False
    system_fonts = False
    watch_opt: bool | None = None
    raw_path: str | None = None
    if isinstance(opt, dict):
        if opt.get("enabled") is False:
            return None
        if opt.get("path") or opt.get("file"):
            raw_path = str(opt.get("path") or opt.get("file")).strip()
        public = bool(opt.get("public", False))
        no_remote = bool(opt.get("no_remote", False))
        strip_notes = bool(opt.get("strip_notes", False))
        compact = bool(opt.get("compact", False))
        system_fonts = bool(opt.get("system_fonts", False))
        if "watch" in opt and opt["watch"] is not None:
            watch_opt = bool(opt["watch"])
    elif isinstance(opt, str):
        raw_path = opt.strip()

    if raw_path:
        p = Path(raw_path).expanduser()
        out_path = p if p.is_absolute() else (deck_dir / p)
        if out_path.suffix.lower() not in (".html", ".htm"):
            out_path = out_path.with_suffix(".html")
    else:
        stem = deck_dir.name or "deck"
        out_path = deck_dir / f"{stem}.html"
    resolved_out = out_path.resolve()
    cloud = is_cloud_synced_path(deck_dir) or is_cloud_synced_path(resolved_out)
    if watch_opt is not None:
        watch = watch_opt
    else:
        env_watch = _parse_bool_env("LIV_SYNC_HTML_ON_WATCH")
        watch = env_watch if env_watch is not None else (not cloud)
    return {
        "path": resolved_out,
        "public": public,
        "no_remote": no_remote,
        "strip_notes": strip_notes,
        "compact": compact,
        "system_fonts": system_fonts,
        "cloud": cloud,
        "watch": watch,
    }


def sync_html_path(deck) -> Path | None:
    """Return the auto-synced root ``.html`` path for a folder deck, or ``None``."""
    cfg = sync_html_config(deck)
    return cfg["path"] if cfg else None


def sync_folder_html(target: Path | object, *, reload: bool = False, only_if_missing: bool = False) -> Path | None:
    """Refresh the auto-synced standalone ``.html`` mirror at the folder root (presenter copy by default).

    Runs under ``model.deck_lock(deck_dir)`` so concurrent writers never overwrite newer edits with stale state,
    skips writing when the file already carries the same deck content and assets (ignoring machine-local remote
    defaults or runtime styling differences), and never overwrites an unrelated non-liv ``.html`` file.
    """
    from . import figs, htmldoc, model, remote_cfg

    if hasattr(target, "plain") and hasattr(target, "dir"):
        if getattr(target, "storage", "yaml") != "yaml":
            return None
        deck_dir = Path(target.dir).resolve()
        given_deck = None if reload else target
    else:
        p = Path(target).resolve()
        deck_dir = p.parent if p.is_file() and p.name == "deck.yaml" else p
        given_deck = None

    if not (deck_dir / "deck.yaml").is_file():
        return None

    with model.deck_lock(deck_dir):
        deck = given_deck if given_deck is not None else model.Deck.load(deck_dir)
        cfg = sync_html_config(deck)
        if cfg is None:
            return None
        out_path: Path = cfg["path"]
        figs.guard(deck.dir, figs.protected_roots(deck), out_path, follow=True)
        if out_path.is_file():
            if not htmldoc.has_liv_marker(out_path):
                return None
            if only_if_missing:
                return out_path

        public = cfg["public"]
        no_remote = cfg["no_remote"]
        if public or no_remote:
            eff_remote = None
        else:
            doc = getattr(deck, "doc", None)
            remote_opt = doc.get("remote") if isinstance(doc, dict) else None
            explicit_disabled = remote_opt is False or (isinstance(remote_opt, dict) and remote_opt.get("enabled") is False)
            eff_remote = {} if explicit_disabled else (remote_cfg.defaults_for_deck(deck) or getattr(deck, "remote_defaults", None))

        rel_src = os.path.relpath(deck.path.resolve(), out_path.parent)
        htmldoc.save_html(
            deck,
            out_path,
            remote_profile=eff_remote,
            public=public,
            no_remote=no_remote,
            strip_notes=cfg["strip_notes"],
            compact=cfg["compact"],
            system_fonts=cfg["system_fonts"],
            synced_from=rel_src,
            skip_if_unchanged=True,
            skip_if_content_unchanged=True,
        )
        return out_path


def sync_folder_html_safe(target: Path | object, *, reload: bool = False, only_if_missing: bool = False) -> Path | None:
    """Best-effort wrapper around :func:`sync_folder_html` that never aborts normal deck edits on non-fatal errors."""
    from . import figs, model

    try:
        return sync_folder_html(target, reload=reload, only_if_missing=only_if_missing)
    except (model.DeckError, figs.FigError, OSError):
        return None


def dump_dom(url: str, timeout: float = 120.0) -> str:
    exe = chrome.find_browser()
    command = [exe, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check", "--hide-scrollbars",
               "--virtual-time-budget=10000", "--dump-dom", url]
    run = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    if run.returncode != 0:
        raise RuntimeError(f"Chrome --dump-dom failed (exit {run.returncode}): {run.stderr.strip()[-400:]}")
    return run.stdout


def snapshot_layout(base: str) -> dict:
    """The measured page model of every slide at scale 1 (see docs/CONTRACT.md §4)."""
    html = dump_dom(f"{base}/snapshot")
    m = re.search(r'<pre id="layout"[^>]*>(.*?)</pre>', html, re.S)
    if not m:
        raise RuntimeError("the snapshot page produced no layout block")
    text = m.group(1)
    text = text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
    return json.loads(text)


def shot(base: str, out: Path, slide: str, step: int = 1, scale: float = 2.0, timeout: float = 120.0) -> Path:
    """Screenshot one slide at one step into ``out`` (PNG), ``scale`` x 960 by ``scale`` x 540 pixels."""
    exe = chrome.find_browser()
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    w, h = int(round(1280 * scale)), int(round(720 * scale))
    url = f"{base}/print?{urlencode({'slides': slide, 'steps': 'one', 'step': step, 'fit': '1', 'scale': scale})}"
    command = [exe, "--headless=new", "--disable-gpu", "--no-first-run", "--hide-scrollbars", "--virtual-time-budget=10000",
               f"--window-size={w},{h}", f"--screenshot={out}", url]
    run = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    if run.returncode != 0 or not out.exists():
        raise RuntimeError(f"Chrome screenshot failed (exit {run.returncode}): {run.stderr.strip()[-400:]}")
    return out
