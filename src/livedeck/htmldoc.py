"""Native ``<html data-livedeck="2">`` document codec: strict parsing, round-trip verification, and atomic saving.

A native ``livedeck`` HTML file carries the authoritative editable deck JSON in ``<script id="livedeck-doc">`` and
content-addressed base64 data URIs in ``<script id="livedeck-assets">``.  ``load_html`` parses only those two blocks
(ignoring the derived ``#livedeck-resolved`` cache), and ``save_html`` re-parses the generated HTML to verify exact
round-trip fidelity before acquiring ``deck_lock`` and writing atomically.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from contextlib import contextmanager
from html.parser import HTMLParser
from pathlib import Path

try:
    import fcntl
except ImportError:                                     # Windows: lock is in-process only
    fcntl = None

HTML_SUFFIXES = (".html", ".htm")
_FALLBACK_LOCKS: dict[str, threading.RLock] = {}
_FALLBACK_GUARD = threading.Lock()


class _LivedeckHTMLParser(HTMLParser):
    """Strict HTML parser extracting ``data-livedeck`` and livedeck JSON/remote script blocks."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.data_livedeck: str | None = None
        self.doc_text: str | None = None
        self.assets_text: str | None = None
        self.resolved_text: str | None = None
        self.remote_js_text: str | None = None
        self.other_scripts: list[str] = []
        self._capture_id: str | None = None
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): v for k, v in attrs}
        if t == "html" and "data-livedeck" in attr_map:
            self.data_livedeck = attr_map["data-livedeck"]
        elif t == "script":
            sid = attr_map.get("id")
            stype = (attr_map.get("type") or "").strip().lower()
            if sid in ("livedeck-doc", "livedeck-assets", "livedeck-resolved"):
                if stype in ("", "application/json"):
                    self._capture_id = sid
                    self._buf = []
            elif sid == "livedeck-remote-js":
                self._capture_id = sid
                self._buf = []
            elif stype in ("", "text/javascript", "application/javascript", "module") and "src" not in attr_map:
                self._capture_id = "__other__"
                self._buf = []

    def handle_data(self, data: str) -> None:
        if self._capture_id is not None:
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script" and self._capture_id is not None:
            text = "".join(self._buf)
            if self._capture_id == "livedeck-doc" and self.doc_text is None:
                self.doc_text = text
            elif self._capture_id == "livedeck-assets" and self.assets_text is None:
                self.assets_text = text
            elif self._capture_id == "livedeck-resolved" and self.resolved_text is None:
                self.resolved_text = text
            elif self._capture_id == "livedeck-remote-js" and self.remote_js_text is None:
                self.remote_js_text = text
            elif self._capture_id == "__other__" and "SLIDE_REMOTE_DEFAULTS" in text:
                self.other_scripts.append(text)
            self._capture_id = None
            self._buf = []


def _deck_error(message: str) -> Exception:
    from .model import DeckError
    return DeckError(message)


def parse_html(html_text: str, name: str = "<html-deck>") -> tuple[dict, dict[str, str]]:
    """Parse ``#livedeck-doc`` and ``#livedeck-assets`` from raw HTML text."""
    parser = _LivedeckHTMLParser()
    parser.feed(html_text)
    parser.close()

    if parser.doc_text is None:
        raise _deck_error(f"{name}: missing <script id=\"livedeck-doc\" type=\"application/json\">")
    try:
        doc = json.loads(parser.doc_text)
    except ValueError as error:
        raise _deck_error(f"{name}: invalid #livedeck-doc JSON: {error}") from None
    if not isinstance(doc, dict):
        raise _deck_error(f"{name}: #livedeck-doc must be a JSON object")

    assets: dict[str, str] = {}
    if parser.assets_text is not None and parser.assets_text.strip():
        try:
            raw_assets = json.loads(parser.assets_text)
        except ValueError as error:
            raise _deck_error(f"{name}: invalid #livedeck-assets JSON: {error}") from None
        if not isinstance(raw_assets, dict):
            raise _deck_error(f"{name}: #livedeck-assets must be a JSON object")
        assets = {str(k): str(v) for k, v in raw_assets.items()}

    return doc, assets


def _extract_defaults_from_js(js: str | None) -> dict | None:
    if not js:
        return None
    m = re.search(r"window\.SLIDE_REMOTE_DEFAULTS\s*=\s*", js)
    if not m:
        return None
    tail = js[m.end():].lstrip()
    try:
        obj, _ = json.JSONDecoder().raw_decode(tail)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def parse_remote_defaults(html_text: str) -> dict | None:
    """Extract ``window.SLIDE_REMOTE_DEFAULTS`` from ``#livedeck-remote-js`` (or any inline JS ``<script>``)."""
    parser = _LivedeckHTMLParser()
    parser.feed(html_text)
    parser.close()
    if parser.remote_js_text is not None:
        return _extract_defaults_from_js(parser.remote_js_text)
    for js in parser.other_scripts:
        found = _extract_defaults_from_js(js)
        if found is not None:
            return found
    return None


def is_livedeck_html(path_or_text: Path | str) -> bool:
    """Return True when ``path_or_text`` is a native livedeck HTML file or markup containing ``#livedeck-doc``."""
    if isinstance(path_or_text, Path):
        if not path_or_text.is_file():
            return False
        try:
            text = path_or_text.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return False
    elif isinstance(path_or_text, str):
        if "<" not in path_or_text and "\n" not in path_or_text:
            candidate = Path(path_or_text)
            if not candidate.is_file():
                return False
            try:
                text = candidate.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                return False
        else:
            text = path_or_text
    else:
        return False

    if "livedeck-doc" not in text:
        return False
    parser = _LivedeckHTMLParser()
    parser.feed(text)
    parser.close()
    if parser.doc_text is None:
        return False
    try:
        doc = json.loads(parser.doc_text)
    except ValueError:
        return False
    return isinstance(doc, dict)


def has_livedeck_marker(path_or_text: Path | str) -> bool:
    """Return True when ``path_or_text`` carries a livedeck container marker (even if its JSON is broken)."""
    if isinstance(path_or_text, Path):
        if not path_or_text.is_file():
            return False
        try:
            text = path_or_text.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return False
    elif isinstance(path_or_text, str):
        if "<" not in path_or_text and "\n" not in path_or_text:
            candidate = Path(path_or_text)
            if not candidate.is_file():
                return False
            try:
                text = candidate.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                return False
        else:
            text = path_or_text
    else:
        return False
    if "livedeck-doc" not in text and "data-livedeck" not in text:
        return False
    parser = _LivedeckHTMLParser()
    parser.feed(text)
    parser.close()
    return parser.data_livedeck is not None or parser.doc_text is not None


def load_html(path: Path) -> tuple[dict, dict[str, str], str]:
    """Load a native livedeck HTML file, returning ``(doc_dict, assets_dict, raw_html_text)``."""
    path = Path(path)
    if not path.is_file():
        raise _deck_error(f"no such html deck: {path}")
    try:
        raw_html = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise _deck_error(f"cannot read {path.name}: {error}") from None
    doc, assets = parse_html(raw_html, name=path.name)
    return doc, assets, raw_html


def verify_roundtrip(html_text: str, expected_doc: dict, expected_assets_keys: set[str] | None = None) -> None:
    """Re-parse ``html_text`` and raise ``DeckError`` if ``#livedeck-doc`` or ``#livedeck-assets`` fail verification."""
    from . import yamlio
    doc, assets = parse_html(html_text, name="<generated>")
    expected = yamlio.plain(expected_doc)
    if doc != expected:
        raise _deck_error("refusing to write html: generated #livedeck-doc would not reload to the same deck")
    if expected_assets_keys is not None:
        missing = set(expected_assets_keys) - set(assets.keys())
        if missing:
            sample = ", ".join(sorted(missing)[:5])
            raise _deck_error(f"refusing to write html: missing #livedeck-assets keys ({sample})")


@contextmanager
def _lock_for(target: Path):
    """Acquire ``model.deck_lock(target)`` when available; fall back to cache locks if ``model`` lacks ``cache_dir``."""
    from . import model
    if hasattr(model, "cache_dir"):
        with model.deck_lock(target):
            yield
        return

    real = str(Path(target).resolve())
    with _FALLBACK_GUARD:
        rlock = _FALLBACK_LOCKS.setdefault(real, threading.RLock())
    with rlock:
        fh = None
        if fcntl is not None:
            root = Path(os.environ.get("LIVEDECK_CACHE_DIR") or os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")) / "livedeck" / "locks"
            root.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256(real.encode("utf-8")).hexdigest()[:16]
            fh = open(root / f"{digest}.lock", "a")
            fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fh is not None:
                fh.close()


def _resolve_remote_profile(deck, remote_profile: dict | None, public: bool, no_remote: bool) -> dict | None:
    if public or no_remote:
        return None
    if remote_profile is not None:
        return remote_profile
    doc = getattr(deck, "doc", None)
    if isinstance(doc, dict):
        remote_opt = doc.get("remote")
        if remote_opt is False or (isinstance(remote_opt, dict) and remote_opt.get("enabled") is False):
            return {}
    existing = getattr(deck, "remote_defaults", None)
    if isinstance(existing, dict) and existing and not existing.get("publicMode"):
        return existing
    try:
        from . import remote_cfg
    except ImportError:
        return None
    for fn_name in ("defaults_for_deck", "load_defaults", "load_config"):
        fn = getattr(remote_cfg, fn_name, None)
        if callable(fn):
            try:
                res = fn(deck) if fn_name == "defaults_for_deck" else fn()
            except TypeError:
                res = fn()
            if isinstance(res, dict) and res:
                return res
    return None


def save_html(
    deck,
    out_path: Path | None = None,
    *,
    remote_profile: dict | None = None,
    public: bool = False,
    no_remote: bool = False,
    strip_notes: bool = False,
    compact: bool = False,
    system_fonts: bool = False,
) -> str:
    """Bundle ``deck`` into native HTML, verify round-trip fidelity, lock, check ``disk_sha256``, and write atomically."""
    from . import bundle, model, yamlio

    target = Path(out_path) if out_path is not None else Path(deck.path)
    eff_remote = _resolve_remote_profile(deck, remote_profile, public, no_remote)
    html_text, expected_doc, expected_assets = bundle.build_bundle(
        deck,
        getattr(deck, "assets", None),
        remote_cfg=eff_remote,
        public=public,
        no_remote=no_remote,
        strip_notes=strip_notes,
        compact=compact,
        system_fonts=system_fonts,
    )
    verify_roundtrip(html_text, expected_doc, set(expected_assets.keys()))

    is_inplace = out_path is None or target.resolve() == Path(deck.path).resolve()
    with _lock_for(target):
        expected_sha = getattr(deck, "disk_sha256", None)
        if is_inplace and expected_sha is not None:
            try:
                on_disk = hashlib.sha256(target.read_bytes()).hexdigest()
            except FileNotFoundError:
                on_disk = None
            if on_disk is not None and on_disk != expected_sha:
                raise model.DeckChanged(
                    f"{target.name} changed since it was read (another writer): read it again and redo the change"
                )
        target.parent.mkdir(parents=True, exist_ok=True)
        yamlio.write_atomic(target, html_text)

    if is_inplace:
        if hasattr(deck, "disk_sha256"):
            deck.disk_sha256 = hashlib.sha256(html_text.encode("utf-8")).hexdigest()
        deck.text = html_text
    return html_text
