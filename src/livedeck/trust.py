"""Trust store for native ``.html`` decks containing ``type: html`` widgets (SPEC §4.5).

Untrusted ``.html`` files containing widget markup or scripts are gated before rendering raw
``el.html`` or executing ``el.js`` in the browser editor.  Trust is keyed by a deterministic
SHA-256 digest over all active widgets' ``(slide_id, el_id, html, css, js)`` combined with the
canonical real path of the approved ``.html`` file, so both content changes and moving/copying a
file to a new path require fresh approval.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import threading
from pathlib import Path

from . import yamlio

_STORE_LOCK = threading.Lock()


def _now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def trust_file() -> Path:
    """Path to ``trusted.json`` (respecting ``LIVEDECK_TRUST_FILE`` and ``XDG_CONFIG_HOME``)."""
    if env := os.environ.get("LIVEDECK_TRUST_FILE"):
        return Path(env).expanduser()
    cfg = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")).expanduser()
    return cfg / "livedeck" / "trusted.json"


def _load_store() -> dict:
    path = trust_file()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"version": 1, "entries": {}}
    if not isinstance(data, dict) or not isinstance(data.get("entries"), dict):
        return {"version": 1, "entries": {}}
    return {"version": int(data.get("version") or 1), "entries": dict(data["entries"])}


def _save_store(store: dict) -> None:
    path = trust_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    yamlio.write_atomic(path, json.dumps(store, indent=2, ensure_ascii=False) + "\n")


def scripts_digest(deck) -> str | None:
    """Deterministic SHA-256 over canonical JSON of all ``type: html`` widgets with non-empty ``js`` or ``html``.

    Returns ``None`` only when zero ``type: html`` elements have ``js`` or ``html`` (hashing ``html``,
    ``css``, and ``js`` together prevents HTML5 event-handler XSS like ``<img onerror=...>`` from
    bypassing the trust gate when ``js`` is empty).
    """
    plain = deck.plain() if hasattr(deck, "plain") else deck
    if not isinstance(plain, dict):
        return None
    items: list[list[str]] = []
    for slide in plain.get("slides") or []:
        if not isinstance(slide, dict):
            continue
        sid = str(slide.get("id") or "")
        for k, extra in enumerate(slide.get("extras") or []):
            if not isinstance(extra, dict):
                continue
            et = extra.get("type") if "type" in extra else extra.get("kind")
            if et != "html":
                continue
            eid = str(extra.get("id") or f"extra{k + 1}")
            html = str(extra.get("html") or "")
            css = str(extra.get("css") or "")
            js = str(extra.get("js") or "")
            if js or html:
                items.append([sid, eid, html, css, js])
    th = plain.get("theme")
    if isinstance(th, dict) and th.get("page_number_html"):
        items.append(["__theme__", "number", str(th.get("page_number_html") or ""), str(th.get("page_number_css") or ""), ""])
    if not items:
        return None
    canonical = json.dumps(items, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def has_active_widget_content(deck) -> bool:
    """True when ``deck`` has at least one ``type: html`` widget with non-empty ``html`` or ``js``."""
    return scripts_digest(deck) is not None


def is_trusted(path: Path, deck) -> bool:
    """True if ``deck`` has no active widget content or ``(realpath(path), scripts_digest(deck))`` is approved."""
    digest = scripts_digest(deck)
    if digest is None:
        return True
    real = os.path.realpath(path)
    with _STORE_LOCK:
        store = _load_store()
    entry = store["entries"].get(digest)
    if not isinstance(entry, dict):
        return False
    paths = entry.get("paths") or []
    return any(isinstance(p, str) and os.path.realpath(p) == real for p in paths)


def allow_file(path: Path, deck, *, by: str = "user") -> str | None:
    """Record ``(realpath(path), scripts_digest(deck))`` in ``trusted.json``; returns the digest or ``None``."""
    digest = scripts_digest(deck)
    if digest is None:
        return None
    real = os.path.realpath(path)
    with _STORE_LOCK:
        store = _load_store()
        entries = store["entries"]
        entry = entries.get(digest)
        if not isinstance(entry, dict):
            entry = {"paths": [], "allowed_at": _now(), "by": by}
            entries[digest] = entry
        paths = entry.get("paths")
        if not isinstance(paths, list):
            paths = []
            entry["paths"] = paths
        if not any(isinstance(p, str) and os.path.realpath(p) == real for p in paths):
            paths.append(real)
        entry["allowed_at"] = _now()
        entry["by"] = by
        _save_store(store)
    return digest


#: Alias for callers such as ``server._auto_trust`` expecting ``trust.allow(...)``.
allow = allow_file


def revoke_file(path: Path) -> bool:
    """Remove all trust entries associated with ``realpath(path)``; returns True if any entry changed."""
    real = os.path.realpath(path)
    with _STORE_LOCK:
        store = _load_store()
        entries = store["entries"]
        changed = False
        to_delete: list[str] = []
        for digest, entry in entries.items():
            if not isinstance(entry, dict):
                continue
            paths = entry.get("paths")
            if not isinstance(paths, list):
                continue
            kept = [p for p in paths if not (isinstance(p, str) and os.path.realpath(p) == real)]
            if len(kept) != len(paths):
                changed = True
                if kept:
                    entry["paths"] = kept
                else:
                    to_delete.append(digest)
        for digest in to_delete:
            del entries[digest]
        if changed:
            _save_store(store)
        return changed


def list_trusted() -> dict[str, dict]:
    """Return a copy of the trusted digest entries mapping ``digest -> {paths, allowed_at, by}``."""
    with _STORE_LOCK:
        return dict(_load_store()["entries"])
