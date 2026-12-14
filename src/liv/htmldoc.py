"""Native ``<html data-liv="2">`` document codec: strict parsing, round-trip verification, and atomic saving.

A native ``liv`` HTML file carries the authoritative editable deck JSON in ``<script id="liv-doc">`` and
content-addressed base64 data URIs in ``<script id="liv-assets">``.  ``load_html`` parses only those two blocks
(ignoring the derived ``#liv-resolved`` cache), and ``save_html`` re-parses the generated HTML to verify exact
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


class _LivHTMLParser(HTMLParser):
    """Strict HTML parser extracting ``data-liv`` and liv JSON/remote script blocks."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.data_liv: str | None = None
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
        if t == "html" and "data-liv" in attr_map:
            self.data_liv = attr_map["data-liv"]
        elif t == "script":
            sid = attr_map.get("id")
            stype = (attr_map.get("type") or "").strip().lower()
            if sid in ("liv-doc", "liv-assets", "liv-resolved"):
                if stype in ("", "application/json"):
                    self._capture_id = sid
                    self._buf = []
            elif sid == "liv-remote-js":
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
            if self._capture_id == "liv-doc" and self.doc_text is None:
                self.doc_text = text
            elif self._capture_id == "liv-assets" and self.assets_text is None:
                self.assets_text = text
            elif self._capture_id == "liv-resolved" and self.resolved_text is None:
                self.resolved_text = text
            elif self._capture_id == "liv-remote-js" and self.remote_js_text is None:
                self.remote_js_text = text
            elif self._capture_id == "__other__" and "SLIDE_REMOTE_DEFAULTS" in text:
                self.other_scripts.append(text)
            self._capture_id = None
            self._buf = []


def _deck_error(message: str) -> Exception:
    from .model import DeckError
    return DeckError(message)


def parse_html(html_text: str, name: str = "<html-deck>") -> tuple[dict, dict[str, str]]:
    """Parse ``#liv-doc`` and ``#liv-assets`` from raw HTML text."""
    parser = _LivHTMLParser()
    parser.feed(html_text)
    parser.close()

    if parser.doc_text is None:
        raise _deck_error(f"{name}: missing <script id=\"liv-doc\" type=\"application/json\">")
    try:
        doc = json.loads(parser.doc_text)
    except ValueError as error:
        raise _deck_error(f"{name}: invalid #liv-doc JSON: {error}") from None
    if not isinstance(doc, dict):
        raise _deck_error(f"{name}: #liv-doc must be a JSON object")

    assets: dict[str, str] = {}
    if parser.assets_text is not None and parser.assets_text.strip():
        try:
            raw_assets = json.loads(parser.assets_text)
        except ValueError as error:
            raise _deck_error(f"{name}: invalid #liv-assets JSON: {error}") from None
        if not isinstance(raw_assets, dict):
            raise _deck_error(f"{name}: #liv-assets must be a JSON object")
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
    """Extract ``window.SLIDE_REMOTE_DEFAULTS`` from ``#liv-remote-js`` (or any inline JS ``<script>``)."""
    parser = _LivHTMLParser()
    parser.feed(html_text)
    parser.close()
    if parser.remote_js_text is not None:
        return _extract_defaults_from_js(parser.remote_js_text)
    for js in parser.other_scripts:
        found = _extract_defaults_from_js(js)
        if found is not None:
            return found
    return None


def is_liv_html(path_or_text: Path | str) -> bool:
    """Return True when ``path_or_text`` is a native liv HTML file or markup containing ``#liv-doc``."""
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

    if "liv-doc" not in text:
        return False
    parser = _LivHTMLParser()
    parser.feed(text)
    parser.close()
    if parser.doc_text is None:
        return False
    try:
        doc = json.loads(parser.doc_text)
    except ValueError:
        return False
    return isinstance(doc, dict)


def has_liv_marker(path_or_text: Path | str) -> bool:
    """Return True when ``path_or_text`` carries a liv container marker (even if its JSON is broken)."""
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
    if "liv-doc" not in text and "data-liv" not in text:
        return False
    parser = _LivHTMLParser()
    parser.feed(text)
    parser.close()
    return parser.data_liv is not None or parser.doc_text is not None


def resolve_source_target(path: Path) -> Path:
    """When ``path`` is a folder-synced native ``.html`` whose ``synced_from`` ``deck.yaml`` still exists on disk,
    return that deck folder so the folder remains the single source of truth.  When the folder/``deck.yaml`` is
    absent (e.g. the ``.html`` was copied or shared elsewhere), return ``path`` so the ``.html`` itself is edited."""
    p = Path(path)
    if p.suffix.lower() not in HTML_SUFFIXES or not p.is_file():
        return p
    if not is_liv_html(p):
        return p
    try:
        doc, _, _ = load_html(p)
    except Exception:                                   # noqa: BLE001
        return p
    raw = doc.get("synced_from")
    if not isinstance(raw, str) or not raw.strip():
        return p
    cand = (p.resolve().parent / raw).resolve()
    if cand.is_file() and cand.name == "deck.yaml":
        return cand.parent
    return p


def load_html(path: Path) -> tuple[dict, dict[str, str], str]:
    """Load a native liv HTML file, returning ``(doc_dict, assets_dict, raw_html_text)``."""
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
    """Re-parse ``html_text`` and raise ``DeckError`` if ``#liv-doc`` or ``#liv-assets`` fail verification."""
    from . import yamlio
    doc, assets = parse_html(html_text, name="<generated>")
    expected = yamlio.plain(expected_doc)
    if doc != expected:
        raise _deck_error("refusing to write html: generated #liv-doc would not reload to the same deck")
    if expected_assets_keys is not None:
        missing = set(expected_assets_keys) - set(assets.keys())
        if missing:
            sample = ", ".join(sorted(missing)[:5])
            raise _deck_error(f"refusing to write html: missing #liv-assets keys ({sample})")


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
            root = Path(os.environ.get("LIV_CACHE_DIR") or os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")) / "liv" / "locks"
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


def _has_same_synced_content(
    raw_text: str,
    expected_doc: dict,
    expected_assets: dict[str, str],
    *,
    public: bool,
    no_remote: bool,
) -> bool:
    """Return True when an existing native liv HTML already carries the exact same ``#liv-doc``, ``#liv-assets``,
    and public/no-remote mode (ignoring machine-local relay URLs or runtime CSS/JS differences)."""
    from . import yamlio
    parser = _LivHTMLParser()
    try:
        parser.feed(raw_text)
        parser.close()
    except Exception:                                   # noqa: BLE001
        return False
    if parser.doc_text is None:
        return False
    try:
        existing_doc = json.loads(parser.doc_text)
    except ValueError:
        return False
    if existing_doc != yamlio.plain(expected_doc):
        return False
    existing_assets: dict[str, str] = {}
    if parser.assets_text is not None and parser.assets_text.strip():
        try:
            raw_assets = json.loads(parser.assets_text)
        except ValueError:
            return False
        if not isinstance(raw_assets, dict):
            return False
        existing_assets = {str(k): str(v) for k, v in raw_assets.items()}
    if existing_assets != expected_assets:
        return False
    has_remote = parser.remote_js_text is not None
    if has_remote != (not no_remote):
        return False
    if has_remote:
        existing_remote = _extract_defaults_from_js(parser.remote_js_text)
        if bool((existing_remote or {}).get("publicMode")) != bool(public):
            return False
    return True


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
    synced_from: str | None = None,
    skip_if_unchanged: bool = False,
    skip_if_content_unchanged: bool = False,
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
        synced_from=synced_from,
    )
    verify_roundtrip(html_text, expected_doc, set(expected_assets.keys()))

    is_inplace = out_path is None or target.resolve() == Path(deck.path).resolve()
    html_bytes = html_text.encode("utf-8")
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
        if (skip_if_unchanged or skip_if_content_unchanged) and target.is_file():
            try:
                existing_bytes = target.read_bytes()
            except OSError:
                existing_bytes = None
            if existing_bytes is not None:
                if existing_bytes == html_bytes:
                    return html_text
                if skip_if_content_unchanged:
                    try:
                        existing_text = existing_bytes.decode("utf-8")
                    except UnicodeDecodeError:
                        existing_text = None
                    if existing_text is not None and _has_same_synced_content(
                        existing_text,
                        expected_doc,
                        expected_assets,
                        public=public,
                        no_remote=no_remote,
                    ):
                        return existing_text
        target.parent.mkdir(parents=True, exist_ok=True)
        yamlio.write_atomic(target, html_text)

    if is_inplace:
        if hasattr(deck, "disk_sha256"):
            deck.disk_sha256 = hashlib.sha256(html_bytes).hexdigest()
        deck.text = html_text
    return html_text
