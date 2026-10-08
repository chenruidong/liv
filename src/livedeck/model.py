"""The deck: load ``deck.yaml``, check it, resolve every slide into positioned elements.

``load`` returns a ``Deck`` whose ``doc`` is the ruamel document (edited in place by ops, written back with comments
intact) and whose ``resolved()`` is the plain JSON the browser, the lint and the CLI read: slides with their elements,
boxes, steps and styles.  Nothing here measures text; that is the browser's job (see lint.py for what is measured).
"""
from __future__ import annotations

import copy
import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import layout, theme as theme_mod, yamlio

TEMPLATES = ("title", "figure", "agenda", "text", "appendix", "free")
EXTRA_TYPES = ("text", "image", "rect", "line", "arrow")
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".svg", ".gif", ".webp")
SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


class DeckError(Exception):
    pass


@dataclass
class Finding:
    level: str              # error | warning
    message: str
    slide: str | None = None
    line: int | None = None

    def as_dict(self) -> dict:
        return {"level": self.level, "message": self.message, "slide": self.slide, "line": self.line}


@dataclass
class Deck:
    dir: Path
    path: Path
    doc: object                       # ruamel CommentedMap
    theme: dict
    text: str = ""
    findings: list[Finding] = field(default_factory=list)

    # ---------------------------------------------------------------------------------------------- loading ---
    @classmethod
    def load(cls, where: Path) -> "Deck":
        where = Path(where)
        path = where / "deck.yaml" if where.is_dir() else where
        if not path.exists():
            raise DeckError(f"no deck.yaml in {where}")
        text = path.read_text(encoding="utf-8")
        return cls.from_text(text, path)

    @classmethod
    def from_text(cls, text: str, path: Path) -> "Deck":
        try:
            doc = yamlio.loads(text)
        except Exception as error:                     # noqa: BLE001 - ruamel's errors carry the line
            mark = getattr(error, "problem_mark", None)
            line = f" line {mark.line + 1}" if mark is not None else ""
            raise DeckError(f"{path.name}{line}: {getattr(error, 'problem', None) or error}") from None
        if doc is None:
            doc = yamlio.loads("livedeck: 1\nslides: []\n")
        if not hasattr(doc, "items"):
            raise DeckError(f"{path.name}: the document must be a mapping")
        deck_dir = path.parent
        theme = theme_mod.load_theme(deck_dir, yamlio.plain(doc.get("theme")))
        deck = cls(dir=deck_dir, path=path, doc=doc, theme=theme, text=text)
        deck.findings = deck.check()
        return deck

    def plain(self) -> dict:
        return yamlio.plain(self.doc)

    def dumps(self) -> str:
        return yamlio.dumps(self.doc)

    def save(self) -> str:
        """Write deck.yaml atomically after checking that the text reloads to the same data; returns the text."""
        text = self.dumps()
        again = yamlio.plain(yamlio.loads(text))
        if again != self.plain():
            raise DeckError("refusing to write deck.yaml: the serialised file would not reload to the same deck")
        yamlio.write_atomic(self.path, text)
        self.text = text
        return text

    def sha1(self) -> str:
        return hashlib.sha1(self.dumps().encode("utf-8")).hexdigest()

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
            for fig in _figures(slide):
                src = fig.get("src")
                if not src:
                    out.append(Finding("error", "a figure needs `src`", sid, _line(fig)))
                elif not (self.dir / str(src)).exists():
                    out.append(Finding("error", f"missing figure file {src}", sid, _line(fig)))
            hero = slide.get("hero")
            if hero and not (self.dir / str(hero)).exists():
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
                if et in ("line", "arrow"):
                    if not (_is_point(extra.get("from")) and _is_point(extra.get("to"))):
                        out.append(Finding("error", f"extra {eid}: a {et} needs `from` and `to` [x, y]", sid, _line(extra)))
                elif not _is_box(extra.get("box")):
                    out.append(Finding("error", f"extra {eid}: needs `box: [x, y, w, h]`", sid, _line(extra)))
                if et == "image" and extra.get("src") and not (self.dir / str(extra["src"])).exists():
                    out.append(Finding("error", f"extra {eid}: missing image {extra['src']}", sid, _line(extra)))
            for key in ("step", "until"):
                for holder in list(_figures(slide)) + list(slide.get("extras") or []):
                    if isinstance(holder, dict) and key in holder and not (isinstance(holder[key], int) and holder[key] >= 1):
                        out.append(Finding("error", f"{key} must be an integer >= 1", sid, _line(holder)))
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

    # --------------------------------------------------------------------------------------------- resolving ---
    def resolved(self) -> dict:
        """The deck as the browser and the lint read it."""
        plain = self.plain()
        slides_raw = [s for s in (plain.get("slides") or []) if isinstance(s, dict)]
        by_id = {str(s.get("id")): s for s in slides_raw}
        agenda = [{"id": str(a["id"]), "text": str(a.get("text", ""))} for a in (plain.get("agenda") or []) if isinstance(a, dict) and "id" in a]
        slides = []
        number = 0
        for index, raw in enumerate(slides_raw):
            merged = _extend(raw, by_id, set())
            hidden = bool(merged.get("hidden"))
            if not hidden:
                number += 1
            slides.append(self._resolve_slide(merged, index, number if not hidden else None, agenda))
        return {
            "livedeck": plain.get("livedeck", 1),
            "meta": plain.get("meta") or {},
            "agenda": agenda,
            "theme": self.theme,
            "slides": slides,
            "dir": str(self.dir),
            "sha1": self.sha1(),
        }

    def _resolve_slide(self, s: dict, index: int, number: int | None, agenda: list[dict]) -> dict:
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
                add("hero", "hero", kind="image", box=tb["hero"], src=str(s["hero"]), path=["hero"],
                    natural=_image_size(self.dir / str(s["hero"])))
            if s.get("byline") is not None:
                add("byline", "byline", text=_text(s.get("byline")), box=tb["byline"], path=["byline"])
        elif template in ("figure", "free"):
            figs = list(_figures(s))
            take = _takeaway(s.get("takeaway"))
            if template == "figure" or has_title:
                add("title", "title", text=title, box=layout.title_box(th), path=["title"])
            top, bottom = layout.content_band(th, has_title, take is not None)
            labels = any(f.get("label") for f in figs)
            for k, (fig, (fbox, lbox)) in enumerate(zip(figs, layout.figure_row(th, max(len(figs), 1), top, bottom, labels))):
                fid = str(fig.get("id") or (f"figure{k + 1}" if len(figs) > 1 else "figure"))
                src = str(fig.get("src", ""))
                add(fid, "figure", kind="image", box=fbox, src=src, natural=_image_size(self.dir / src), version=_image_version(self.dir / src), crop=fig.get("crop"),
                    step=int(fig.get("step") or 1), until=fig.get("until"), source=fig.get("source"), recipe=fig.get("recipe"),
                    sha=fig.get("sha"), path=["figures", k])
                if lbox is not None:
                    add(f"label.{fid}", "label", text=_text(fig.get("label")), box=lbox, step=int(fig.get("step") or 1),
                        until=fig.get("until"), path=["figures", k, "label"])
            if take is not None:
                add("takeaway", "takeaway", text=take["text"], box=layout.takeaway_box(th), tag=take.get("kind", "claim"),
                    step=int(take.get("step") or 1), until=take.get("until"), path=["takeaway"],
                    own_style={"italic": True} if take.get("kind") == "question" else None)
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
        for k, extra in enumerate(s.get("extras") or []):
            if not isinstance(extra, dict):
                continue
            eid = str(extra.get("id") or f"extra{k + 1}")
            et = extra.get("type", "text")
            common = dict(step=int(extra.get("step") or 1), until=extra.get("until"), path=["extras", k], extra=True)
            if et == "text":
                add(eid, "extra", text=_text(extra.get("text")), box=_boxf(extra.get("box")), own_style=extra.get("style"), **common)
            elif et == "image":
                src = str(extra.get("src", ""))
                add(eid, "extra_image", kind="image", box=_boxf(extra.get("box")), src=src, natural=_image_size(self.dir / src),
                    crop=extra.get("crop"), **common)
            elif et == "rect":
                add(eid, "rect", kind="rect", box=_boxf(extra.get("box")), fill=extra.get("fill"), stroke=extra.get("stroke"),
                    own_style=extra.get("style"), **common)
            else:
                add(eid, et, kind=et, box=None, start=[float(v) for v in extra["from"]], end=[float(v) for v in extra["to"]],
                    stroke=extra.get("stroke"), width=extra.get("width", 3), **common)
        if th.get("page_numbers") and number is not None and template != "title":
            add("number", "number", text=str(number), box=layout.number_box(th), path=None, computed=True)
        for el in elements:
            if el.get("pinned") is None:
                el["pinned"] = False
        return {
            "id": str(s.get("id") or f"slide{index + 1}"), "index": index, "number": number, "template": template,
            "hidden": bool(s.get("hidden")), "section": s.get("section"), "focus": s.get("focus"),
            "title": title, "notes": _text(s.get("notes")), "steps": max(steps_seen),
            "sources": [{"id": str(f.get("id") or "figure"), "source": f.get("source"), "recipe": f.get("recipe")} for f in _figures(s)],
            "elements": elements, "extends": s.get("extends"),
        }


# ------------------------------------------------------------------------------------------------------ helpers ---
def _line(node) -> int | None:
    lc = getattr(node, "lc", None)
    return (lc.line + 1) if lc is not None else None


def _key_line(mapping, key: str) -> int | None:
    try:
        return mapping.lc.data[key][0] + 1
    except (AttributeError, KeyError, IndexError, TypeError):
        return None


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, dict):
        return str(value.get("text", ""))
    return str(value)


def _lines(value) -> list[dict]:
    """``body`` / ``asides``: a string (one line per newline), a list of strings or of {text, step, until}."""
    if value is None:
        return []
    if isinstance(value, str):
        return [{"text": line, "step": 1} for line in value.split("\n") if line.strip()] or []
    out = []
    for item in value if isinstance(value, list) else [value]:
        if isinstance(item, dict):
            out.append({"text": str(item.get("text", "")), "step": int(item.get("step") or 1), "until": item.get("until")})
        else:
            out.append({"text": str(item), "step": 1})
    return out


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
    return isinstance(value, (list, tuple)) and len(value) == 4 and all(isinstance(v, (int, float)) for v in value)


def _is_point(value) -> bool:
    return isinstance(value, (list, tuple)) and len(value) == 2 and all(isinstance(v, (int, float)) for v in value)


def _boxf(value):
    return [float(v) for v in value] if _is_box(value) else None


_size_cache: dict[tuple, tuple | None] = {}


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
