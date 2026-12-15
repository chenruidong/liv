"""The deck: load ``deck.yaml``, check it, resolve every slide into positioned elements.

``load`` returns a ``Deck`` whose ``doc`` is the ruamel document (edited in place by ops, written back with comments
intact) and whose ``resolved()`` is the plain JSON the browser, the lint and the CLI read: slides with their elements,
boxes, steps and styles.  Nothing here measures text; that is the browser's job (see lint.py for what is measured).
"""
from __future__ import annotations

import base64
import copy
import hashlib
import io
import json
import os
import re
import threading
import urllib.parse
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from ruamel.yaml.comments import CommentedMap, CommentedSeq

try:
    import fcntl
except ImportError:                                     # Windows: the lock is this process's only
    fcntl = None

from . import layout, theme as theme_mod, yamlio

#: ``kind: weekly`` decks (the weekly-meeting template): their sections and points live in the deck-level
#: ``sections:`` list; ``this-week`` and ``overview`` slides are drawn from it, ``point`` slides take their title and
#: subtitle from it.
WEEKLY_TEMPLATES = ("last-week", "this-week", "overview", "point", "summary")
TEMPLATES = ("title", "figure", "agenda", "text", "appendix", "free") + WEEKLY_TEMPLATES
EXTRA_TYPES = ("text", "image", "rect", "line", "arrow", "path", "html")
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".svg", ".gif", ".webp")
SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
WEEKLY_TITLES = {"last-week": "Last week", "this-week": "This week"}
WEEKLY_SUBTITLES = {"overview": "Overview", "summary": "Summary"}
#: The template's guidance, shown in the editor where a weekly slide has no bullets yet (never printed or presented).
WEEKLY_HINTS = {
    "last-week": "Review of what we discussed last meeting: last week's agenda, maybe with a couple of its figures.",
    "this-week": "The items of this meeting by section (e.g. neural analysis, human psychophysics, modeling), with "
                 "sub-points. Drawn from the deck's sections: add a section and its points.",
    "overview": "Agenda for this section: each point is a sentence describing a specific result, attempt or question.",
    "point": "Build the result one new thing at a time:\n"
             "1. Text only: what did you do, what would you expect?\n"
             "2. + the figure, and a bullet summarizing the result and interpreting the figure.\n"
             "3. + the next figure or a callout (text and/or a highlight) with its bullet; what is there stays put.\n"
             "A point's first slide may review what was covered, with last meeting's figures as refreshers.",
    "summary": "Wrap up the section: what you found and the proposed next steps.",
}


class DeckError(Exception):
    pass


class DeckChanged(DeckError):
    """deck.yaml changed on disk since this Deck read it (another writer): read it again and redo the change."""


_LOCKS: dict[str, threading.RLock] = {}
_DEPTH: dict[str, int] = {}
_LOCKS_GUARD = threading.Lock()


def cache_dir() -> Path:
    """User-local cache root for liv runtime state, locks, recovery drafts, and server registry."""
    if env := os.environ.get("LIV_CACHE_DIR"):
        return Path(env).expanduser()
    base = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")).expanduser()
    return base / "liv"


def state_dir_for(target: Path) -> Path:
    """Return ``target / '.liv'`` for folder decks or a cache-rooted state dir for standalone ``.html`` files."""
    p = Path(target)
    if p.is_dir():
        return p / ".liv"
    if p.suffix.lower() in (".html", ".htm"):
        digest = hashlib.sha256(os.path.realpath(p).encode("utf-8")).hexdigest()[:16]
        return cache_dir() / "state" / digest
    return p.parent / ".liv"


def _lock_file_for(where: Path) -> Path:
    p = Path(where)
    real = os.path.realpath(p)
    if p.is_dir():
        return Path(real) / ".liv" / "lock"
    digest = hashlib.sha256(real.encode("utf-8")).hexdigest()[:16]
    return cache_dir() / "locks" / f"{digest}.lock"


@contextmanager
def deck_lock(where: Path):
    """The deck's write lock: one writer at a time across threads and processes (an flock on ``.liv/lock`` for
    folder decks, or under ``cache_dir()/locks`` for standalone ``.html`` files).  Re-entrant within a thread."""
    lock_path = _lock_file_for(where)
    key = str(lock_path)
    with _LOCKS_GUARD:
        rlock = _LOCKS.setdefault(key, threading.RLock())
    with rlock:
        depth = _DEPTH.get(key, 0)
        fh = None
        if depth == 0 and fcntl is not None:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            fh = open(lock_path, "a")
            fcntl.flock(fh, fcntl.LOCK_EX)
        _DEPTH[key] = depth + 1
        try:
            yield
        finally:
            _DEPTH[key] = depth
            if fh is not None:
                fh.close()                              # releases the flock


@dataclass
class Finding:
    level: str              # error | warning
    message: str
    slide: str | None = None
    line: int | None = None

    def as_dict(self) -> dict:
        return {"level": self.level, "message": self.message, "slide": self.slide, "line": self.line}


def _format_page_number(fmt: str | None, number: int, total: int) -> str:
    if not fmt or not isinstance(fmt, str):
        return str(number)
    pct = round(100 * number / max(total, 1))
    out = fmt
    for token, val in (
        ("{i}", str(number)),
        ("{page}", str(number)),
        ("{n}", str(total)),
        ("{N}", str(total)),
        ("{total}", str(total)),
        ("{pct}", str(pct)),
    ):
        out = out.replace(token, val)
    return out


@dataclass
class Deck:
    dir: Path
    path: Path
    doc: object                       # ruamel CommentedMap
    theme: dict
    text: str = ""
    findings: list[Finding] = field(default_factory=list)
    storage: str = "yaml"             # "yaml" | "html"
    assets: dict[str, str] = field(default_factory=dict)       # sha256:... -> data:...
    asset_index: dict[str, str] = field(default_factory=dict)  # rel_path -> sha256:...
    disk_sha256: str | None = None
    remote_defaults: dict | None = None
    sidecar: Path | None = None

    # ---------------------------------------------------------------------------------------------- loading ---
    @classmethod
    def load(cls, where: Path) -> "Deck":
        where = Path(where)
        if where.is_dir():
            path = where / "deck.yaml"
            if not path.exists():
                raise DeckError(f"no deck.yaml in {where}")
            text = path.read_text(encoding="utf-8")
            return cls.from_text(text, path)
        if where.suffix.lower() in (".html", ".htm"):
            if not where.exists():
                raise DeckError(f"no deck file {where}")
            from . import htmldoc
            try:
                raw_bytes = where.read_bytes()
                raw_html = raw_bytes.decode("utf-8")
            except (OSError, UnicodeDecodeError) as error:
                raise DeckError(f"cannot read {where.name}: {error}") from None
            disk_sha256 = hashlib.sha256(raw_bytes).hexdigest()
            doc_dict, assets_dict = htmldoc.parse_html(raw_html, name=where.name)
            if not isinstance(doc_dict, dict):
                raise DeckError(f"{where.name}: #liv-doc must be a JSON object")
            doc = _to_ruamel(doc_dict)
            raw_idx = doc_dict.get("asset_index")
            asset_index = {str(k): str(v) for k, v in raw_idx.items()} if isinstance(raw_idx, dict) else {}
            sidecar_path: Path | None = None
            sc = doc_dict.get("sidecar")
            sc_dir = sc.get("dir") if isinstance(sc, dict) else sc if isinstance(sc, str) else None
            if sc_dir:
                cand = Path(str(sc_dir)).expanduser()
                if not cand.is_absolute():
                    cand = where.resolve().parent / cand
                sidecar_path = cand.resolve()
            resolved_path = where.resolve()
            deck_dir = sidecar_path or resolved_path.parent
            kind = doc_dict.get("kind")
            raw_theme = doc_dict.get("theme")
            if isinstance(raw_theme, dict):
                theme = theme_mod.load_theme_dict(raw_theme, deck_dir, kind=str(kind) if kind else None,
                                                  asset_index=asset_index)
            else:
                theme = theme_mod.load_theme(deck_dir, raw_theme, str(kind) if kind else None,
                                             asset_index=asset_index)
            remote_defaults = htmldoc.parse_remote_defaults(raw_html) if hasattr(htmldoc, "parse_remote_defaults") else None
            deck = cls(
                dir=deck_dir,
                path=resolved_path,
                doc=doc,
                theme=theme,
                text=raw_html,
                storage="html",
                assets=dict(assets_dict or {}),
                asset_index=asset_index,
                disk_sha256=disk_sha256,
                remote_defaults=remote_defaults,
                sidecar=sidecar_path,
            )
            deck.findings = deck.check()
            return deck
        if not where.exists():
            raise DeckError(f"no deck.yaml in {where}")
        text = where.read_text(encoding="utf-8")
        return cls.from_text(text, where)

    @classmethod
    def from_text(cls, text: str, path: Path) -> "Deck":
        try:
            doc = yamlio.loads(text)
        except Exception as error:                     # noqa: BLE001 - ruamel's errors carry the line
            mark = getattr(error, "problem_mark", None)
            line = f" line {mark.line + 1}" if mark is not None else ""
            raise DeckError(f"{path.name}{line}: {getattr(error, 'problem', None) or error}") from None
        if doc is None:
            doc = yamlio.loads("liv: 1\nslides: []\n")
        if not hasattr(doc, "items"):
            raise DeckError(f"{path.name}: the document must be a mapping")
        deck_dir = path.parent
        kind = doc.get("kind")
        theme = theme_mod.load_theme(deck_dir, yamlio.plain(doc.get("theme")), str(kind) if kind else None)
        deck = cls(dir=deck_dir, path=path, doc=doc, theme=theme, text=text, storage="yaml")
        deck.findings = deck.check()
        return deck

    def plain(self) -> dict:
        return yamlio.plain(self.doc)

    def refresh_theme(self) -> dict:
        """Re-resolve ``self.theme`` from ``self.doc['theme']`` (after ``set_theme`` or HTML undo/redo)."""
        plain = self.plain()
        kind = plain.get("kind")
        raw_theme = plain.get("theme")
        if self.storage == "html" and isinstance(raw_theme, dict):
            self.theme = theme_mod.load_theme_dict(
                raw_theme, self.dir, kind=str(kind) if kind else None, asset_index=self.asset_index
            )
        else:
            self.theme = theme_mod.load_theme(
                self.dir, raw_theme, str(kind) if kind else None, asset_index=self.asset_index
            )
        return self.theme

    def dumps(self) -> str:
        return yamlio.dumps(self.doc)

    def save(self) -> str:
        """Write deck.yaml (or native .html) atomically after checking round-trip equivalence; returns the text.
        Refuses (DeckChanged) when the file changed on disk since this Deck read it: ops.commit reads it again and redoes."""
        if self.storage == "html":
            from . import htmldoc
            html_text = htmldoc.save_html(self, self.path)
            self.disk_sha256 = hashlib.sha256(html_text.encode("utf-8")).hexdigest()
            self.text = html_text
            return html_text
        text = self.dumps()
        again = yamlio.plain(yamlio.loads(text))
        if again != self.plain():
            raise DeckError("refusing to write deck.yaml: the serialised file would not reload to the same deck")
        with deck_lock(self.dir):
            try:
                on_disk = self.path.read_text(encoding="utf-8")
            except FileNotFoundError:
                on_disk = None
            if on_disk is not None and on_disk != self.text:
                raise DeckChanged(f"{self.path.name} changed since it was read (another writer): read it again and "
                                  f"redo the change")
            yamlio.write_atomic(self.path, text)
        self.text = text
        return text

    def sha1(self) -> str:
        return hashlib.sha1(self.dumps().encode("utf-8")).hexdigest()

    def assets_sha(self) -> str:
        h = hashlib.sha256()
        for k, v in sorted(self.assets.items()):
            h.update(k.encode("utf-8"))
            h.update(b"\0")
            h.update(v.encode("utf-8"))
            h.update(b"\0")
        return h.hexdigest()

    # ----------------------------------------------------------------------------------------------- assets ---
    def _asset_id(self, src: str | None) -> str | None:
        if not src:
            return None
        s = str(src)
        if s.startswith("sha256:") and s in self.assets:
            return s
        if s in self.asset_index:
            key = self.asset_index[s]
            if key in self.assets:
                return key
        return None

    def _asset_exists(self, src: str | None) -> bool:
        if not src:
            return False
        s = str(src)
        if s.startswith("data:"):
            return _decode_data_uri(s) is not None
        if s.startswith("sha256:"):
            return s in self.assets
        if s in self.asset_index and self.asset_index[s] in self.assets:
            return True
        return (self.dir / s).exists()

    def read_asset_bytes(self, src: str) -> bytes | None:
        """Read bytes for an asset from ``data:``, ``sha256:...``, ``asset_index``, or ``self.dir / src``."""
        if not src:
            return None
        s = str(src)
        if s.startswith("data:"):
            return _decode_data_uri(s)
        if s.startswith("sha256:"):
            uri = self.assets.get(s)
            return _decode_data_uri(uri) if uri else None
        if s in self.asset_index:
            uri = self.assets.get(self.asset_index[s])
            if uri:
                raw = _decode_data_uri(uri)
                if raw is not None:
                    return raw
        disk = self.dir / s
        try:
            if disk.is_file():
                return disk.read_bytes()
        except OSError:
            return None
        return None

    def add_asset_bytes(self, data: bytes, mime: str, name: str | None = None) -> str:
        """Store ``data`` under its SHA-256 asset key, optionally indexing ``name`` -> key; returns ``sha256:<hex>``."""
        digest = hashlib.sha256(data).hexdigest()
        key = f"sha256:{digest}"
        b64 = base64.b64encode(data).decode("ascii")
        self.assets[key] = f"data:{mime};base64,{b64}"
        if name:
            self.asset_index[str(name)] = key
            if self.storage == "html":
                idx = self.doc.get("asset_index")
                if not isinstance(idx, dict):
                    idx = CommentedMap()
                    self.doc["asset_index"] = idx
                idx[str(name)] = key
        return key

    def _resolve_image_size(self, src: str | None, hint_item: dict | None = None) -> list | None:
        if not src:
            return None
        s = str(src)
        nat: list | None = None
        if not s.startswith(("sha256:", "data:")):
            nat = _image_size(self.dir / s)
        if nat is None:
            raw = self.read_asset_bytes(s)
            if raw is not None:
                nat = _image_size_bytes(raw, suffix_hint=s, cache_key=self._asset_id(s))
        if nat is not None and nat[2] is None and isinstance(hint_item, dict):
            hint_nat = hint_item.get("natural")
            hint_dpi = hint_item.get("dpi") or (
                hint_nat[2] if isinstance(hint_nat, (list, tuple)) and len(hint_nat) >= 3 else None
            )
            if hint_dpi:
                nat[2] = float(hint_dpi)
        return nat

    # ----------------------------------------------------------------------------------------------- checks ---
    def check(self) -> list[Finding]:
        out: list[Finding] = []
        doc = self.doc
        slides = doc.get("slides")
        if slides is None or not isinstance(slides, list):
            return [Finding("error", "deck.yaml needs a `slides:` list", line=1)]
        out.extend(self._check_files_keys())
        agenda = doc.get("agenda") or []
        agenda_ids = []
        for k, item in enumerate(agenda):
            if not isinstance(item, dict) or "id" not in item or "text" not in item:
                out.append(Finding("error", f"agenda item {k + 1} needs `id` and `text`", line=_line(item)))
            else:
                agenda_ids.append(str(item["id"]))
        kind = doc.get("kind")
        if kind is not None and kind not in theme_mod.KINDS:
            out.append(Finding("error", f"unknown kind {kind!r} (one of {', '.join(theme_mod.KINDS)})", line=_key_line(doc, "kind")))
        out.extend(self._check_sections())
        sections = {s["id"]: s for s in sections_of(self.plain())}
        ids: dict[str, int] = {}
        for k, slide in enumerate(slides):
            where = f"slide {k + 1}"
            if not isinstance(slide, dict):
                out.append(Finding("error", f"{where} is not a mapping", line=_line(slide)))
                continue
            sid = str(slide.get("id") or "")
            if not sid or not SLUG.match(sid):
                out.append(Finding("error", f"{where} needs an `id` (letters, digits, - _ .)", line=_line(slide)))
            elif sid in ids:
                out.append(Finding("error", f"duplicate slide id {sid!r} (also slide {ids[sid] + 1})", sid, _line(slide)))
            ids.setdefault(sid, k)
            tpl = slide.get("template")
            if "extends" in slide and str(slide["extends"]) not in ids and str(slide["extends"]) not in {str(s.get("id")) for s in slides if isinstance(s, dict)}:
                out.append(Finding("error", f"extends {slide['extends']!r}: no such slide", sid, _line(slide)))
            if tpl is not None and tpl not in TEMPLATES:
                out.append(Finding("error", f"unknown template {tpl!r} (one of {', '.join(TEMPLATES)})", sid, _line(slide)))
            if "focus" in slide and str(slide["focus"]) not in agenda_ids:
                out.append(Finding("error", f"focus {slide['focus']!r} is not an agenda id", sid, _line(slide)))
            if tpl in WEEKLY_TEMPLATES:
                section = sections.get(str(slide.get("section"))) if slide.get("section") is not None else None
                if slide.get("section") is not None and section is None:
                    out.append(Finding("error", f"section {slide['section']!r} is not in the deck's sections", sid, _line(slide)))
                elif tpl in ("overview", "summary") and section is None and "title" not in slide:
                    out.append(Finding("warning", f"a {tpl} slide needs `section:` (its title comes from the section)", sid, _line(slide)))
                if slide.get("point") is not None:
                    if section is None:
                        out.append(Finding("error", "`point:` needs the slide's `section:`", sid, _line(slide)))
                    elif str(slide["point"]) not in {p["id"] for p in section["points"]}:
                        out.append(Finding("error", f"point {slide['point']!r} is not a point of section {section['id']!r}", sid, _line(slide)))
            for fig in _figures(slide):
                src = fig.get("src")
                if not src:
                    out.append(Finding("error", "a figure needs `src`", sid, _line(fig)))
                elif not self._asset_exists(str(src)):
                    out.append(Finding("error", f"missing figure file {src}", sid, _line(fig)))
            hero = slide.get("hero")
            if hero and not self._asset_exists(str(hero)):
                out.append(Finding("error", f"missing hero image {hero}", sid, _line(slide)))
            boxes = slide.get("boxes") or {}
            if not isinstance(boxes, dict):
                out.append(Finding("error", "`boxes` must map element ids to [x, y, w, h]", sid, _line(slide)))
            else:
                for eid, box in boxes.items():
                    if not _is_box(box):
                        out.append(Finding("error", f"boxes.{eid} must be [x, y, w, h] numbers", sid, _line(box) or _line(slide)))
            seen = set()
            for extra in slide.get("extras") or []:
                if not isinstance(extra, dict):
                    out.append(Finding("error", "an extra must be a mapping", sid, _line(extra)))
                    continue
                eid = str(extra.get("id") or "")
                if not eid:
                    out.append(Finding("error", "an extra needs an `id`", sid, _line(extra)))
                elif eid in seen:
                    out.append(Finding("error", f"duplicate extra id {eid!r}", sid, _line(extra)))
                seen.add(eid)
                et = extra.get("type", "text")
                if et not in EXTRA_TYPES:
                    out.append(Finding("error", f"extra {eid}: unknown type {et!r}", sid, _line(extra)))
                if et == "path" and not extra.get("d"):
                    out.append(Finding("error", f"extra {eid}: a path needs `d` (SVG path data) and `view: [w, h]`", sid, _line(extra)))
                if et in ("line", "arrow"):
                    if not (_is_point(extra.get("from")) and _is_point(extra.get("to"))):
                        out.append(Finding("error", f"extra {eid}: a {et} needs `from` and `to` [x, y]", sid, _line(extra)))
                elif not _is_box(extra.get("box")):
                    out.append(Finding("error", f"extra {eid}: needs `box: [x, y, w, h]`", sid, _line(extra)))
                if et == "image" and extra.get("src") and not self._asset_exists(str(extra["src"])):
                    out.append(Finding("error", f"extra {eid}: missing image {extra['src']}", sid, _line(extra)))
                if et == "html":
                    if "html" in extra and not isinstance(extra["html"], str):
                        out.append(Finding("error", f"extra {eid}: `html` must be a string", sid, _line(extra)))
                    for key in ("css", "js", "poster"):
                        val = extra.get(key)
                        if val is not None and not isinstance(val, str):
                            out.append(Finding("error", f"extra {eid}: `{key}` must be a string", sid, _line(extra)))
                    controls = extra.get("controls")
                    if controls is not None and not isinstance(controls, dict):
                        out.append(Finding("error", f"extra {eid}: `controls` must be a mapping", sid, _line(extra)))
                    poster = extra.get("poster")
                    if isinstance(poster, str) and poster and not poster.startswith(("sha256:", "data:")):
                        if not (self._asset_exists(poster) or poster in self.assets):
                            out.append(Finding("error", f"extra {eid}: missing poster {poster}", sid, _line(extra)))
            for key in ("step", "until"):
                for holder in list(_figures(slide)) + list(slide.get("extras") or []):
                    if isinstance(holder, dict) and key in holder and not (isinstance(holder[key], int) and holder[key] >= 1):
                        out.append(Finding("error", f"{key} must be an integer >= 1", sid, _line(holder)))
            dismissed = slide.get("lint_dismissed")
            if dismissed is not None:
                if not isinstance(dismissed, list):
                    out.append(Finding("error", "`lint_dismissed` must be a list of mappings with `rule`", sid, _line(slide)))
                else:
                    for item in dismissed:
                        if not isinstance(item, dict) or not str(item.get("rule") or "").strip():
                            out.append(Finding("error", "each `lint_dismissed` entry needs a `rule`", sid, _line(item) or _line(slide)))
        return out

    def _check_files_keys(self) -> list[Finding]:
        """``protect`` (folders never written) and ``figure_provider`` (the script that redraws figures; figs.py)."""
        out: list[Finding] = []
        doc = self.doc
        protect = doc.get("protect")
        if protect is not None:
            items = [protect] if isinstance(protect, str) else protect if isinstance(protect, list) else None
            if items is None or not all(isinstance(p, str) for p in items):
                out.append(Finding("error", "`protect` must be a folder or a list of folders", line=_key_line(doc, "protect")))
            else:
                for p in items:
                    if not (self.dir / Path(p).expanduser()).exists():
                        out.append(Finding("warning", f"protect: {p} does not exist", line=_key_line(doc, "protect")))
        provider = doc.get("figure_provider")
        if provider is not None:
            script = provider if isinstance(provider, str) else provider.get("script") if isinstance(provider, dict) else None
            if not script:
                out.append(Finding("error", "`figure_provider` needs `script` (and usually `python`)", line=_key_line(doc, "figure_provider")))
            elif not (self.dir / Path(str(script)).expanduser()).exists():
                out.append(Finding("warning", f"figure_provider script {script} not found", line=_key_line(doc, "figure_provider")))
            python = provider.get("python") if isinstance(provider, dict) else None
            if python and not Path(str(python)).expanduser().exists():
                out.append(Finding("warning", f"figure_provider python {python} not found", line=_key_line(doc, "figure_provider")))
        return out

    def _check_sections(self) -> list[Finding]:
        """``sections:`` (weekly decks): ids unique (point ids across the whole deck, so ``points.<id>`` is one point),
        every section a title, every point a label."""
        out: list[Finding] = []
        sections = self.doc.get("sections")
        if sections is None:
            return out
        if not isinstance(sections, list):
            return [Finding("error", "`sections` must be a list of {id, title, points}", line=_key_line(self.doc, "sections"))]
        seen, points_seen = set(), set()
        for k, section in enumerate(sections):
            if not isinstance(section, dict) or not SLUG.match(str(section.get("id") or "")):
                out.append(Finding("error", f"section {k + 1} needs an `id` (letters, digits, - _ .)", line=_line(section)))
                continue
            sid = str(section["id"])
            if sid in seen:
                out.append(Finding("error", f"duplicate section id {sid!r}", line=_line(section)))
            seen.add(sid)
            if not _text(section.get("title")).strip():
                out.append(Finding("warning", f"section {sid!r} has no `title`", line=_line(section)))
            points = section.get("points") or []
            if not isinstance(points, list):
                out.append(Finding("error", f"section {sid!r}: `points` must be a list of {{id, label, text}}", line=_line(section)))
                continue
            for j, point in enumerate(points):
                if not isinstance(point, dict) or not SLUG.match(str(point.get("id") or "")):
                    out.append(Finding("error", f"section {sid!r}: point {j + 1} needs an `id`", line=_line(point) or _line(section)))
                    continue
                pid = str(point["id"])
                if pid in points_seen:
                    out.append(Finding("error", f"duplicate point id {pid!r} (point ids are unique in the deck)", line=_line(point)))
                points_seen.add(pid)
        return out

    # --------------------------------------------------------------------------------------------- resolving ---
    def resolved(self) -> dict:
        """The deck as the browser and the lint read it."""
        plain = self.plain()
        slides_raw = [s for s in (plain.get("slides") or []) if isinstance(s, dict)]
        by_id = {str(s.get("id")): s for s in slides_raw}
        agenda = [{"id": str(a["id"]), "text": str(a.get("text", ""))} for a in (plain.get("agenda") or []) if isinstance(a, dict) and "id" in a]
        sections = sections_of(plain)
        slides_merged = [_extend(raw, by_id, set()) for raw in slides_raw]
        total_pages = sum(1 for m in slides_merged if not m.get("hidden"))
        slides = []
        number = 0
        for index, merged in enumerate(slides_merged):
            hidden = bool(merged.get("hidden"))
            if not hidden:
                number += 1
            slides.append(self._resolve_slide(merged, index, number if not hidden else None, agenda, sections, total_pages=total_pages))
        theme_out = copy.deepcopy(self.theme)
        for face in theme_out.get("font_faces") or []:
            if isinstance(face, dict):
                aid = self._asset_id(face.get("src"))
                if aid:
                    face["asset_id"] = aid
        return {
            "liv": plain.get("liv", 1),
            "kind": str(plain.get("kind") or "talk"),
            "meta": plain.get("meta") or {},
            "agenda": agenda,
            "sections": [{k: v for k, v in s.items() if k != "index"} for s in sections],
            "theme": theme_out,
            "slides": slides,
            "dir": str(self.dir),
            "sha1": self.sha1(),
        }

    def _resolve_slide(self, s: dict, index: int, number: int | None, agenda: list[dict],
                       sections: list[dict] | None = None, *, total_pages: int = 0) -> dict:
        th = self.theme
        template = s.get("template") or ("figure" if _figures(s) else "text" if s.get("body") else "free")
        styles = s.get("styles") or {}
        boxes = s.get("boxes") or {}
        title = _text(s.get("title"))
        has_title = bool(title.strip())
        elements: list[dict] = []
        steps_seen = [1]

        def add(eid, role, kind="text", box=None, parent=None, **more):
            pinned = eid in boxes and _is_box(boxes[eid])
            el = {"id": eid, "role": role, "kind": kind, "box": [float(v) for v in boxes[eid]] if pinned else box,
                  "pinned": pinned, "step": 1, "until": None, "parent": parent}
            el.update(more)
            style_role = more.get("style_role", role)
            el["style"] = theme_mod.role_style(th, style_role, styles.get(eid), more.pop("own_style", None))
            el.pop("style_role", None)
            if el.get("step"):
                steps_seen.append(int(el["step"]))
            if el.get("until"):
                steps_seen.append(int(el["until"]) - 1)
            elements.append(el)
            return el

        if template == "title":
            tb = layout.title_slide_boxes(th, bool(s.get("hero")))
            add("title", "display", text=title, box=tb["title"], path=["title"])
            if s.get("subtitle") is not None:
                add("subtitle", "subtitle", text=_text(s.get("subtitle")), box=tb["subtitle"], path=["subtitle"])
            if s.get("hero"):
                hsrc = str(s["hero"])
                haid = self._asset_id(hsrc)
                add("hero", "hero", kind="image", box=tb["hero"], src=hsrc, path=["hero"],
                    natural=self._resolve_image_size(hsrc),
                    **({"asset_id": haid} if haid else {}))
            if s.get("byline") is not None:
                add("byline", "byline", text=_text(s.get("byline")), box=tb["byline"], path=["byline"])
        elif template in ("figure", "free"):
            figs = list(_figures(s))
            take = _takeaway(s.get("takeaway"))
            if template == "figure" or has_title:
                add("title", "title", text=title, box=layout.title_box(th), path=["title"])
            top, bottom = layout.content_band(th, has_title, take is not None)
            labels = any(f.get("label") for f in figs)
            self._add_figures(add, figs, layout.figure_row(th, max(len(figs), 1), top, bottom, labels))
            if take is not None:
                take_style = styles.get("takeaway")
                th_take = (th.get("roles") or {}).get("takeaway") or {}
                q_italic = (take.get("kind") == "question"
                            and not (isinstance(take_style, dict) and "italic" in take_style)
                            and "italic" not in th_take)
                add("takeaway", "takeaway", text=take["text"], box=layout.takeaway_box(th), tag=take.get("kind", "claim"),
                    step=int(take.get("step") or 1), until=take.get("until"), path=["takeaway"],
                    own_style={"italic": True} if q_italic else None)
            cite = s.get("cite")
            if cite is None and figs and figs[0].get("source"):
                cite = None                             # the source stays speaker-side unless promoted to cite
            if cite:
                add("cite", "cite", text=_text(cite), box=layout.cite_box(th), path=["cite"])
        elif template == "agenda":
            if has_title:
                add("title", "title", text=title, box=layout.title_box(th), path=["title"])
            top, bottom = layout.content_band(th, has_title, False)
            asides = _lines(s.get("asides"))
            focus = str(s.get("focus")) if s.get("focus") is not None else None
            rows = layout.agenda_rows(th, len(agenda), top, bottom, bool(asides))
            anchor = None
            for k, (item, box) in enumerate(zip(agenda, rows)):
                dim = focus is not None and item["id"] != focus
                add(f"items.{item['id']}", "agenda", text=item["text"], box=box, dim=dim, deck_level=True,
                    path=["agenda", k, "text"], own_style={"color": "muted"} if dim else None)
                if item["id"] == focus:
                    anchor = box
            if asides:
                target = anchor or (rows[0] if rows else layout.title_box(th))
                add("asides", "aside", kind="group", box=layout.aside_box(th, target, top, bottom), path=["asides"],
                    anchor=[target[1] + target[3] / 2])             # centre the block on the focused item's row
                for k, aside in enumerate(asides):
                    add(f"asides.{k}", "aside", text=aside["text"], parent="asides", step=aside["step"], until=aside.get("until"),
                        path=["asides", k])
        elif template in ("text", "appendix"):
            role_t, role_b = ("appendix_title", "appendix") if template == "appendix" else ("title", "body")
            if has_title or template == "text":
                add("title", role_t, text=title, box=layout.title_box(th), path=["title"])
            body = _lines(s.get("body"))
            box = layout.text_body_box(th, has_title or template == "text")
            add("body", role_b, kind="group", box=box, path=["body"])
            for k, line in enumerate(body):
                add(f"body.{k}", role_b, text=line["text"], parent="body", step=line["step"], until=line.get("until"),
                    path=["body", k])
        elif template in WEEKLY_TEMPLATES:
            self._resolve_weekly(s, template, add, sections or [])
        colors = th.get("colors") or {}
        for k, extra in enumerate(s.get("extras") or []):
            if not isinstance(extra, dict):
                continue
            eid = str(extra.get("id") or f"extra{k + 1}")
            et = extra.get("type", "text")
            common = dict(step=int(extra.get("step") or 1), until=extra.get("until"), path=["extras", k], extra=True, original=extra)
            common.update({k: extra[k] for k in OBJECT_KEYS if k in extra})
            look = _shape_fields(colors, extra)
            if et == "text":
                # `style: annotation` (or `role: annotation`): a callout beside a figure, with its own floor (lint)
                role = "annotation" if "annotation" in (extra.get("style"), extra.get("role")) else "extra"
                more = dict(look)
                if extra.get("lines"):
                    more["lines"] = [
                        {**ln, "color": _color(colors, ln["color"])} if isinstance(ln, dict) and ln.get("color") else ln
                        for ln in extra["lines"]
                    ]
                add(eid, role, text=_text(extra.get("text")), box=_boxf(extra.get("box")), own_style=extra.get("style"),
                    **more, **common)
            elif et == "image":
                src = str(extra.get("src", ""))
                aid = self._asset_id(src)
                add(eid, "extra_image", kind="image", box=_boxf(extra.get("box")), src=src,
                    natural=self._resolve_image_size(src, extra), crop=extra.get("crop"),
                    **({"asset_id": aid} if aid else {}),
                    **{k: v for k, v in look.items() if k in ("rotate", "shadow", "radius", "opacity")}, **common)
            elif et == "rect":
                look.pop("width", None)
                add(eid, "rect", kind="rect", box=_boxf(extra.get("box")), width=extra.get("width", 2), own_style=extra.get("style"),
                    **look, **common)
            elif et == "path":
                look.pop("width", None)
                add(eid, "path", kind="path", box=_boxf(extra.get("box")), width=extra.get("width", 0), **look, **common)
            elif et == "html":
                look.pop("width", None)
                poster = extra.get("poster")
                poster_str = str(poster) if poster is not None else None
                paid = self._asset_id(poster_str)
                add(eid, "widget", kind="html", box=_boxf(extra.get("box")),
                    html=str(extra.get("html") or ""),
                    css=str(extra.get("css") or ""),
                    js=str(extra.get("js") or ""),
                    poster=poster_str,
                    controls=extra.get("controls"),
                    width=extra.get("width", 0),
                    own_style=extra.get("style"),
                    **({"poster_asset_id": paid} if paid else {}),
                    **look, **common)
            else:
                add(eid, et, kind=et, box=None, start=[float(v) for v in extra["from"]], end=[float(v) for v in extra["to"]],
                    stroke=_color(colors, extra.get("stroke")), width=extra.get("width", 3),
                    **{k: v for k, v in look.items() if k in ("dash", "shadow", "opacity")}, **common)
        elements.sort(key=lambda el: el.get("z", 0))  # stable among equal layers
        slide_pn = s.get("page_number")
        show_pn = (
            slide_pn is True
            or (
                slide_pn is not False
                and th.get("page_numbers")
                and (template != "title" or bool(th.get("page_number_on_title")))
            )
        )
        if show_pn and number is not None:
            total = total_pages or number
            pn_style = str(th.get("page_number_style") or "text").lower()
            num_text = _format_page_number(th.get("page_number_format"), number, total)
            if pn_style == "html" and th.get("page_number_html"):
                rendered_html = _format_page_number(str(th.get("page_number_html") or ""), number, total)
                add(
                    "number", "number", kind="html", box=layout.number_box(th),
                    html=rendered_html, css=str(th.get("page_number_css") or ""), js="",
                    path=None, computed=True,
                )
            elif pn_style in ("progress", "bar", "dots"):
                num_style = theme_mod.role_style(th, "number", styles.get("number"))
                bar_color = _color(colors, th.get("page_number_color")) or num_style.get("color") or _color(colors, "accent") or "#0b7285"
                track_color = _color(colors, th.get("page_number_track")) or "rgba(0,0,0,0.12)"
                add(
                    "number", "number", kind="progress", box=layout.number_box(th),
                    variant="dots" if pn_style == "dots" else "bar",
                    progress=round(number / max(total, 1), 6),
                    number=number, total=total, text=num_text,
                    color=bar_color, track=track_color,
                    radius=th.get("page_number_radius"),
                    path=None, computed=True,
                )
            else:
                deco_raw = th.get("page_number_deco")
                deco_extra = {}
                if isinstance(deco_raw, dict):
                    for dk in ("fill", "stroke", "width", "radius", "shadow", "rotate", "opacity", "inset"):
                        if dk in deco_raw and deco_raw[dk] is not None:
                            deco_extra[dk] = _color(colors, deco_raw[dk]) if dk in ("fill", "stroke") else deco_raw[dk]
                add("number", "number", text=num_text, box=layout.number_box(th), path=None, computed=True, **deco_extra)
        for el in elements:
            if el.get("pinned") is None:
                el["pinned"] = False
        title_el = next((e for e in elements if e["id"] == "title"), None)
        bg = _background(self.dir, colors, s.get("background"))
        if bg and bg.get("image"):
            bg_aid = self._asset_id(bg["image"])
            if bg_aid:
                bg["asset_id"] = bg_aid
        dismissed_raw = s.get("lint_dismissed")
        lint_dismissed = [dict(d) for d in dismissed_raw if isinstance(d, dict)] if isinstance(dismissed_raw, list) else []
        return {
            "id": str(s.get("id") or f"slide{index + 1}"), "index": index, "number": number, "template": template,
            "hidden": bool(s.get("hidden")), "section": s.get("section"), "point": s.get("point"), "focus": s.get("focus"),
            "original_background": s.get("background"),
            "background": bg,
            "title": title_el["text"] if title_el is not None and template in WEEKLY_TEMPLATES else title,
            "notes": _text(s.get("notes")), "steps": max(steps_seen),
            "sources": [{"id": str(f.get("id") or "figure"), "source": f.get("source"), "recipe": f.get("recipe")} for f in _figures(s)],
            "elements": elements, "extends": s.get("extends"),
            "lint_dismissed": lint_dismissed,
        }

    def _resolve_weekly(self, s: dict, template: str, add, sections: list[dict]) -> None:
        """A weekly slide: title and subtitle (from its section and point unless the slide sets its own), bullets (its
        own, or drawn from the sections on ``this-week`` and ``overview``), figures stacked in the right column, and the
        template's guidance as a ``hint`` while it has no bullets."""
        th = self.theme
        g = th["weekly"]
        section = next((x for x in sections if x["id"] == str(s.get("section"))), None) if s.get("section") is not None else None
        point = next((p for p in section["points"] if p["id"] == str(s.get("point"))), None) if section and s.get("point") is not None else None
        figs = list(_figures(s))
        two = bool(figs)
        for eid in ("title", "subtitle"):
            path = weekly_text_path(sections, s, template, eid)
            if path is not None:
                text = section["title"] if eid == "title" else point["label"]
                add(eid, eid, text=text, box=_weekly_box(th, eid, two), path=path, deck_level=True)
            elif eid in s:
                add(eid, eid, text=_text(s.get(eid)), box=_weekly_box(th, eid, two), path=[eid])
            elif eid == "title" or template in WEEKLY_SUBTITLES or template == "point":
                fallback = WEEKLY_TITLES.get(template, "") if eid == "title" else WEEKLY_SUBTITLES.get(template, "")
                add(eid, eid, text=fallback, box=_weekly_box(th, eid, two), path=[eid])
        lines: list[dict] = []
        if template == "this-week" and s.get("body") is None:
            for sec in sections:
                if sec.get("example"):
                    continue
                lines.append({"id": f"items.{sec['id']}", "text": sec["title"], "level": 1, "step": 1,
                              "path": ["sections", sec["index"], "title"], "deck_level": True})
                for p in sec["points"]:
                    lines.append({"id": f"items.{sec['id']}.{p['id']}", "text": p["label"], "level": 2, "step": 1,
                                  "path": ["sections", sec["index"], "points", p["index"], "label"], "deck_level": True})
        elif template == "overview" and s.get("body") is None and section is not None:
            for p in section["points"]:
                lines.append({"id": f"points.{p['id']}", "text": p["text"] or p["label"], "level": 1, "step": 1,
                              "path": ["sections", section["index"], "points", p["index"], "text"], "deck_level": True})
        else:
            for k, line in enumerate(_lines(s.get("body"))):
                lines.append(dict(line, id=f"body.{k}", path=["body", k]))
        box = layout.weekly_body_box(th, two)
        add("body", "body", kind="group", box=box, path=["body"], gap=g["bullet_gap"])
        for line in lines:
            level = 2 if int(line.get("level") or 1) >= 2 else 1
            add(line["id"], "body" if level == 1 else "body2", text=line["text"], parent="body", step=line.get("step") or 1,
                until=line.get("until"), path=line["path"], bullet=True, level=level, indent=g["indent"],
                margin=g["indent2"] * (level - 1), **({"deck_level": True} if line.get("deck_level") else {}))
        own = s.get("hint")                                     # a slide's own `hint:` replaces the template's; false removes it
        hint = WEEKLY_HINTS.get(template) if own is None else "" if own is False else _text(own)
        if not lines and hint:
            add("hint", "hint", text=hint, box=[box[0], box[1], box[2], min(box[3], 200)], path=None, computed=True, hint=True)
        labels = any(f.get("label") for f in figs)
        self._add_figures(add, figs, layout.weekly_figure_boxes(th, len(figs), labels))

    def _add_figures(self, add, figs: list[dict], boxes: list) -> None:
        """The figures of a slide at their (figure box, label box or None), each with its file's size, version and
        figure cache record, and its label."""
        for k, (fig, (fbox, lbox)) in enumerate(zip(figs, boxes)):
            fid = str(fig.get("id") or (f"figure{k + 1}" if len(figs) > 1 else "figure"))
            src = str(fig.get("src", ""))
            aid = self._asset_id(src)
            add(fid, "figure", kind="image", box=fbox, src=src, natural=self._resolve_image_size(src, fig),
                version=_image_version(self.dir / src), crop=fig.get("crop"), step=int(fig.get("step") or 1),
                until=fig.get("until"), source=fig.get("source"), recipe=fig.get("recipe"), sha=fig.get("sha"),
                path=["figures", k], original=fig, cache=card_info(self.dir, src),
                **({"asset_id": aid} if aid else {}),
                **{key: fig[key] for key in FIGURE_LOOK if key in fig})
            if lbox is not None:
                add(f"label.{fid}", "label", text=_text(fig.get("label")), box=lbox, step=int(fig.get("step") or 1),
                    until=fig.get("until"), path=["figures", k, "label"])


# ------------------------------------------------------------------------------------------------------ helpers ---
def _line(node) -> int | None:
    lc = getattr(node, "lc", None)
    line = getattr(lc, "line", None)
    return (line + 1) if isinstance(line, int) else None


def _key_line(mapping, key: str) -> int | None:
    try:
        line = mapping.lc.data[key][0]
        return (line + 1) if isinstance(line, int) else None
    except (AttributeError, KeyError, IndexError, TypeError):
        return None


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, dict):
        return str(value.get("text", ""))
    return str(value)


def _lines(value) -> list[dict]:
    """``body`` / ``asides``: a string (one line per newline), a list of strings or of {text, step, until, level}
    (``level: 2`` is a sub-bullet on weekly slides)."""
    if value is None:
        return []
    if isinstance(value, str):
        return [{"text": line, "step": 1} for line in value.split("\n") if line.strip()] or []
    out = []
    for item in value if isinstance(value, list) else [value]:
        if isinstance(item, dict):
            line = {"text": str(item.get("text", "")), "step": int(item.get("step") or 1), "until": item.get("until")}
            if item.get("level") is not None:
                line["level"] = int(item["level"])
            out.append(line)
        else:
            out.append({"text": str(item), "step": 1})
    return out


def sections_of(plain: dict) -> list[dict]:
    """The deck-level ``sections`` of a weekly deck as plain records: {id, title, example, index, points: [{id,
    label, text, index}]} (``index`` is the position in deck.yaml, for paths)."""
    out = []
    for i, section in enumerate(plain.get("sections") or []):
        if not isinstance(section, dict) or section.get("id") is None:
            continue
        points = []
        for j, point in enumerate(section.get("points") or []):
            if isinstance(point, dict) and point.get("id") is not None:
                points.append({"id": str(point["id"]), "label": _text(point.get("label")), "text": _text(point.get("text")), "index": j})
        out.append({"id": str(section["id"]), "title": _text(section.get("title")), "example": bool(section.get("example")),
                    "points": points, "index": i})
    return out


def weekly_text_path(sections: list[dict], slide: dict, template, eid: str) -> list | None:
    """Where a weekly slide's text lives when it is the deck's, not the slide's: a title taken from the slide's section,
    a point slide's subtitle taken from its point's label, a This week item (``items.<section>`` and
    ``items.<section>.<point>``) and an Overview sentence (``points.<point>``).  None for the slide's own text.  The
    resolver (paths in the resolved deck) and ops (where set_text writes) both ask here."""
    if template not in WEEKLY_TEMPLATES:
        return None
    section = next((x for x in sections if x["id"] == str(slide.get("section"))), None) if slide.get("section") is not None else None

    def point_of(sec, pid):
        return next((p for p in sec["points"] if p["id"] == str(pid)), None) if sec else None

    if eid == "title":
        return ["sections", section["index"], "title"] if section is not None and "title" not in slide else None
    if eid == "subtitle":
        p = point_of(section, slide.get("point")) if template == "point" and "subtitle" not in slide else None
        return ["sections", section["index"], "points", p["index"], "label"] if p else None
    if eid.startswith("items."):
        rest = eid[len("items."):]
        for sec in sections:
            if rest == sec["id"]:
                return ["sections", sec["index"], "title"]
            if rest.startswith(sec["id"] + ".") and (p := point_of(sec, rest[len(sec["id"]) + 1:])) is not None:
                return ["sections", sec["index"], "points", p["index"], "label"]
        return None
    if eid.startswith("points."):
        pid = eid[len("points."):]
        for sec in ([section] if section is not None else []) + sections:
            if (p := point_of(sec, pid)) is not None:
                return ["sections", sec["index"], "points", p["index"], "text"]
    return None


def _weekly_box(theme: dict, eid: str, two_column: bool) -> list:
    return layout.weekly_title_box(theme, two_column) if eid == "title" else layout.weekly_subtitle_box(theme, two_column)


OBJECT_KEYS = ("locked", "group", "z")
FIGURE_LOOK = ("radius", "shadow", "opacity", "rotate") + OBJECT_KEYS
SHAPE_KEYS = ("opacity", "fill", "stroke", "radius", "dash", "d", "view", "inset", "rotate", "shadow")
"""What an extra may carry besides its kind: a fill (a colour, or a CSS gradient), an outline (``stroke``, ``width``,
``dash``), corners (``radius``: pt, or four of them), a path (``d`` in a ``view`` of [w, h]), the text's ``inset``
[l, t, r, b] inside the box, a ``rotate`` in degrees and a ``shadow`` [dx, dy, blur, colour]."""


def _shape_fields(colors: dict, extra: dict) -> dict:
    """The decoration keys an extra sets, as element fields (``fill`` and ``stroke`` resolved through the theme's colours)."""
    out = {}
    for key in SHAPE_KEYS:
        value = extra.get(key)
        if value is None:
            continue
        out[key] = _color(colors, value) if key in ("fill", "stroke") else value
    if extra.get("width") is not None:
        out["width"] = extra["width"]
    return out


def _background(deck_dir: Path, colors: dict, value) -> dict | None:
    """A slide's ``background``: a colour or CSS gradient, or ``{color, image, fit}`` (an image file of the deck, drawn
    ``cover`` unless ``fit: contain``); None when the slide has none (the theme's paper shows)."""
    if value is None:
        return None
    if isinstance(value, str):
        return {"color": _color(colors, value)}
    out = {}
    if value.get("color") is not None:
        out["color"] = _color(colors, value["color"])
    if value.get("image"):
        out["image"] = str(value["image"])
        out["fit"] = "contain" if value.get("fit") == "contain" else "cover"
    return out or None


def _color(colors: dict, value):
    """A colour token of the theme (``callout``, ``accent``, ``muted`` ...) as its CSS value; anything else as is."""
    return colors.get(value, value) if isinstance(value, str) else value


_card_cache: dict[tuple, dict] = {}


def _cached_file(path: Path, read) -> dict | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    if key not in _card_cache:
        try:
            _card_cache[key] = read(path) or {}
        except Exception as error:                      # noqa: BLE001 - a broken card must not break the deck
            _card_cache[key] = {"error": f"{path.name} does not parse: {error}"}
    return _card_cache[key]


def card_info(deck_dir: Path, src: str) -> dict | None:
    """What the figure cache records about a figure whose file sits in a cache folder (``figures/<id>/`` with a
    ``figure.yaml``; cache.py): its id and folder, where it came from and whether that file changed since it was
    cached (None when it cannot be reached from here), whether its drawing code is in (``built``), the last check of a
    redraw against the original, the checklist, and ``min_font`` when it was drawn for its slot.  None for a figure
    that is not cached."""
    if not src:
        return None
    folder = (Path(deck_dir) / src).parent
    card = _cached_file(folder / "figure.yaml", lambda p: yamlio.plain(yamlio.load(p)))
    if card is None:
        return None
    settings = _cached_file(folder / "settings.json", lambda p: json.loads(p.read_text(encoding="utf-8"))) or {}
    value = lambda name: (settings.get(name) or {}).get("value") if isinstance(settings.get(name), dict) else settings.get(name)  # noqa: E731
    source = card.get("source") if isinstance(card.get("source"), dict) else {}
    stale = None
    if source.get("path"):
        try:
            st = Path(os.path.expanduser(str(source["path"]))).stat()
            stale = (source.get("bytes") is not None and st.st_size != source.get("bytes")) or \
                (source.get("mtime_ns") is not None and st.st_mtime_ns != source.get("mtime_ns"))
        except OSError:
            stale = None
    code = card.get("code") if isinstance(card.get("code"), dict) else {}
    return {"id": folder.name, "dir": os.path.relpath(folder, deck_dir), "source": source.get("path"), "stale": stale,
            "built": bool(code.get("entry") or code.get("reimplemented")), "check": card.get("check"), "checklist": card.get("checklist"),
            "min_font": value("font_pt") if value("fit_slot") else None, "error": card.get("error")}


def _takeaway(value) -> dict | None:
    if value is None or value == "" or (isinstance(value, str) and value.strip().lower() == "none"):
        return None
    if isinstance(value, dict):
        return {"text": str(value.get("text", "")), "kind": value.get("kind", "claim"), "step": value.get("step"), "until": value.get("until")}
    return {"text": str(value), "kind": "claim", "step": None, "until": None}


def _figures(slide: dict) -> list[dict]:
    if not isinstance(slide, dict):
        return []
    if slide.get("figures"):
        return [f if isinstance(f, dict) else {"src": str(f)} for f in slide["figures"]]
    if slide.get("figure"):
        fig = slide["figure"]
        return [dict(fig, id=fig.get("id", "figure")) if isinstance(fig, dict) else {"id": "figure", "src": str(fig)}]
    return []


def _is_box(value) -> bool:
    return (isinstance(value, (list, tuple)) and len(value) == 4
            and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value))


def _is_point(value) -> bool:
    return (isinstance(value, (list, tuple)) and len(value) == 2
            and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value))


def _boxf(value):
    return [float(v) for v in value] if _is_box(value) else None


_size_cache: dict[tuple, tuple | None] = {}
_bytes_size_cache: dict[str, tuple | None] = {}


def _to_ruamel(value):
    """Convert plain JSON/Python mappings and sequences into ruamel CommentedMap/CommentedSeq, preserving all keys."""
    if isinstance(value, dict):
        out = CommentedMap()
        for k, v in value.items():
            out[k] = _to_ruamel(v)
        return out
    if isinstance(value, list):
        out = CommentedSeq([_to_ruamel(v) for v in value])
        if value and len(value) <= 4 and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value):
            out.fa.set_flow_style()
        return out
    return value


def _decode_data_uri(uri: str) -> bytes | None:
    if not isinstance(uri, str) or not uri.startswith("data:") or "," not in uri:
        return None
    header, payload = uri.split(",", 1)
    try:
        if ";base64" in header:
            return base64.b64decode(payload)
        return urllib.parse.unquote_to_bytes(payload)
    except Exception:                                   # noqa: BLE001
        return None


def _image_size_bytes(data: bytes, suffix_hint: str = "", cache_key: str | None = None) -> list | None:
    key = cache_key or hashlib.sha256(data).hexdigest()
    if key not in _bytes_size_cache:
        _bytes_size_cache[key] = _read_image_size_bytes(data, suffix_hint=suffix_hint)
    value = _bytes_size_cache[key]
    return list(value) if value else None


def _read_image_size_bytes(data: bytes, suffix_hint: str = ""):
    is_svg = suffix_hint.lower().endswith(".svg")
    if not is_svg:
        head = data[:1024].lstrip()
        if head.startswith((b"<svg", b"<?xml")) and b"<svg" in head:
            is_svg = True
    if is_svg:
        text = data[:4000].decode("utf-8", errors="replace")
        m = re.search(r'viewBox="\s*[-\d.]+[\s,]+[-\d.]+[\s,]+([\d.]+)[\s,]+([\d.]+)', text)
        if m:
            return (float(m.group(1)), float(m.group(2)), 72)
        w = re.search(r'\swidth="([\d.]+)', text)
        h = re.search(r'\sheight="([\d.]+)', text)
        return (float(w.group(1)), float(h.group(1)), 72) if w and h else None
    try:
        from PIL import Image
        with Image.open(io.BytesIO(data)) as im:
            dpi = im.info.get("dpi")
            d = float(dpi[0]) if dpi and dpi[0] else None
            return (im.width, im.height, d)
    except Exception:                                   # noqa: BLE001
        return None


def _image_size(path: Path) -> list | None:
    """[width px, height px, dpi] of an image file (SVG: viewBox or width/height, dpi 72); None if unreadable."""
    try:
        stat = path.stat()
    except OSError:
        return None
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    if key not in _size_cache:
        _size_cache[key] = _read_image_size(path)
    value = _size_cache[key]
    return list(value) if value else None


def _image_version(path: Path) -> str | None:
    """Changes whenever the file does (a redraw, a swapped link): the page asks for ``?v=`` this, so it never shows a
    cached old drawing."""
    try:
        stat = path.stat()
    except OSError:
        return None
    return f"{stat.st_mtime_ns:x}-{stat.st_size:x}"


def _read_image_size(path: Path):
    if path.suffix.lower() == ".svg":
        text = path.read_text(encoding="utf-8", errors="replace")[:4000]
        m = re.search(r'viewBox="\s*[-\d.]+[\s,]+[-\d.]+[\s,]+([\d.]+)[\s,]+([\d.]+)', text)
        if m:
            return (float(m.group(1)), float(m.group(2)), 72)
        w = re.search(r'\swidth="([\d.]+)', text)
        h = re.search(r'\sheight="([\d.]+)', text)
        return (float(w.group(1)), float(h.group(1)), 72) if w and h else None
    try:
        from PIL import Image
        with Image.open(path) as im:
            dpi = im.info.get("dpi")
            d = float(dpi[0]) if dpi and dpi[0] else None
            return (im.width, im.height, d)
    except Exception:                                   # noqa: BLE001
        return None


def _extend(raw: dict, by_id: dict, seen: set) -> dict:
    """A slide with ``extends`` applied: the base slide (recursively), then this slide's keys; null deletes a key."""
    base_id = raw.get("extends")
    if base_id is None or str(base_id) not in by_id or str(base_id) in seen:
        return {k: v for k, v in raw.items() if v is not None or k == "takeaway"}
    merged = copy.deepcopy(_extend(by_id[str(base_id)], by_id, seen | {str(base_id)}))
    merged.pop("lint_dismissed", None)
    for key, value in raw.items():
        if key == "extends":
            continue
        if value is None:
            merged.pop(key, None)
        else:
            merged[key] = copy.deepcopy(value)
    merged["id"] = raw.get("id")
    return merged


def words(text: str) -> int:
    return len([w for w in re.split(r"\s+", text.strip()) if w]) if text else 0
