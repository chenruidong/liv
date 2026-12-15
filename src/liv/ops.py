"""Edits to the deck, applied to the ruamel document so comments and order survive, each checked against ``expect``.

An address is ``"<slide id>/<element id>"``.  ``apply(deck, op)`` mutates ``deck.doc`` and returns a one-line
summary; it raises ``OpError`` (nothing changed) when the address is unknown, the expectation is stale or the op is
malformed.  The server writes the file after a successful apply (model.Deck.save verifies the round trip).
"""
from __future__ import annotations

import copy
import json
import math
import re
from typing import Any

from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.scalarstring import DoubleQuotedScalarString

from . import yamlio
from .model import EXTRA_TYPES, FIGURE_LOOK, OBJECT_KEYS, SHAPE_KEYS, Deck, DeckChanged, WEEKLY_TEMPLATES, _figures as _plain_figures, _to_ruamel, sections_of, weekly_text_path

TEXT_KEYS = ("title", "subtitle", "byline", "cite")
DEFAULT_SLIDE = {"template": "figure", "title": "Claim…", "takeaway": "So what…"}
DEFAULT_WEEKLY_SLIDE = {"template": "point"}


class OpError(Exception):
    pass


def _cm(mapping: dict) -> CommentedMap:
    out = CommentedMap()
    for k, v in mapping.items():
        out[k] = _node(v)
    return out


def _node(value):
    if isinstance(value, dict):
        node = _cm(value)
        if value and len(value) <= 3 and all(not isinstance(v, (dict, list, tuple)) for v in value.values()) \
                and set(value) <= {"id", "text", "step", "kind", "until", "src", "label"}:
            node.fa.set_flow_style()                 # {id: a, text: ...} on one line
        return node
    if isinstance(value, (list, tuple)):
        seq = CommentedSeq()
        for v in value:
            seq.append(_node(v))
        if value and len(value) <= 4 and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value):
            seq.fa.set_flow_style()                  # [x, y, w, h] on one line
        return seq
    return value


def _flow(seq: CommentedSeq) -> CommentedSeq:
    """A short list written on one line: ``[48, 116, 500, 312]``."""
    seq.fa.set_flow_style()
    return seq


def _box(value) -> CommentedSeq:
    if not (isinstance(value, (list, tuple)) and len(value) == 4):
        raise OpError("box must be [x, y, w, h]")
    try:
        nums = [round(float(v), 2) for v in value]
    except (TypeError, ValueError):
        raise OpError("box must be [x, y, w, h] numbers") from None
    out = CommentedSeq([int(n) if n == int(n) else n for n in nums])
    return _flow(out)


def _plain(value):
    from .yamlio import plain
    return plain(value)


class Target:
    """Where an element lives in the document."""

    def __init__(self, deck: Deck, address: str):
        if "/" not in address:
            raise OpError(f"address {address!r} must be slide/element")
        sid, eid = address.split("/", 1)
        self.deck, self.sid, self.eid = deck, sid, eid
        self.slide = slide_node(deck, sid)
        self.index = slide_index(deck, sid)

    # the kinds of element
    @property
    def is_template_key(self) -> bool:
        return self.eid in TEXT_KEYS + ("takeaway", "hero", "body")

    def figure(self) -> tuple[CommentedSeq, int] | None:
        """(figures list, index) for a figure id, converting ``figure:`` shorthand to ``figures:``."""
        figs = _figures_list(self.slide, create=False)
        if figs is None:
            return None
        for k, fig in enumerate(figs):
            fid = fig.get("id") if isinstance(fig, dict) else None
            default = "figure" if len(figs) == 1 else f"figure{k + 1}"
            if str(fid or default) == self.eid:
                return figs, k
        if (len(figs) == 1 and self.eid == "figure1" and not (isinstance(figs[0], dict) and figs[0].get("id"))
                and self.extra() is None):
            return figs, 0          # the first of several without ids, now alone (an op list that removes them last first)
        return None

    def extra(self) -> tuple[CommentedSeq, int] | None:
        extras = self.slide.get("extras")
        if not isinstance(extras, list):
            return None
        for k, ex in enumerate(extras):
            if isinstance(ex, dict) and str(ex.get("id") or f"extra{k + 1}") == self.eid:
                return extras, k
        return None

    def indexed(self, key: str) -> int | None:
        m = re.fullmatch(rf"{key}\.(\d+)", self.eid)
        return int(m.group(1)) if m else None

    def agenda_item(self) -> tuple[CommentedSeq, int] | None:
        m = re.fullmatch(r"items\.(.+)", self.eid)
        if not m:
            return None
        agenda = self.deck.doc.get("agenda")
        if not isinstance(agenda, list):
            raise OpError("the deck has no agenda")
        for k, item in enumerate(agenda):
            if isinstance(item, dict) and str(item.get("id")) == m.group(1):
                return agenda, k
        raise OpError(f"no agenda item {m.group(1)!r}")

    def label(self) -> tuple[CommentedSeq, int] | None:
        m = re.fullmatch(r"label\.(.+)", self.eid)
        if not m:
            return None
        sub = Target(self.deck, f"{self.sid}/{m.group(1)}").figure()
        if sub is None:
            raise OpError(f"no figure {m.group(1)!r} on slide {self.sid}")
        return sub

    def deck_text(self) -> tuple[Any, Any] | None:
        """(container, key) of a weekly slide's text that lives in the deck's ``sections`` (a title from its section,
        a point slide's subtitle, a This week item, an Overview sentence: model.weekly_text_path), or None."""
        path = weekly_text_path(sections_of(_plain(self.deck.doc)), _plain(self.slide), self.slide.get("template"), self.eid)
        if path is None:
            return None
        node = self.deck.doc
        for key in path[:-1]:
            node = node[key]
        return node, path[-1]

    # text access ----------------------------------------------------------------------------------------------
    def get_text(self) -> str:
        eid, slide = self.eid, self.slide
        if (hit := self.extra()) is not None:
            return _text(hit[0][hit[1]].get("text"))
        if (hit := self.deck_text()) is not None:
            return _text(hit[0].get(hit[1]))
        if eid in TEXT_KEYS:
            return _text(slide.get(eid))
        if eid == "takeaway":
            return _text(slide.get("takeaway"))
        if (hit := self.agenda_item()) is not None:
            return _text(hit[0][hit[1]].get("text"))
        if (hit := self.label()) is not None:
            return _text(hit[0][hit[1]].get("label") if isinstance(hit[0][hit[1]], dict) else "")
        if (k := self.indexed("body")) is not None:
            return _text(_lines_list(slide, "body")[k])
        if (k := self.indexed("asides")) is not None:
            return _text(_lines_list(slide, "asides")[k])
        raise OpError(f"{self.sid}/{eid} has no text")

    def set_text(self, text: str) -> None:
        eid, slide = self.eid, self.slide
        text = _lined(_clean(text))
        if (hit := self.extra()) is not None:
            extra = hit[0][hit[1]]
            _follow_paragraphs(extra, _text(extra.get("text")), text)
            extra["text"] = text
            return
        if (hit := self.deck_text()) is not None:
            hit[0][hit[1]] = text
            return
        if eid in TEXT_KEYS:
            _set_ordered(slide, eid, text)
            return
        if eid == "takeaway":
            current = slide.get("takeaway")
            if isinstance(current, dict):
                current["text"] = text
            else:
                _set_ordered(slide, "takeaway", text)
            return
        if (hit := self.agenda_item()) is not None:
            hit[0][hit[1]]["text"] = text
            return
        if (hit := self.label()) is not None:
            figs, k = hit
            fig = _ensure_map(figs, k)
            fig["label"] = text
            return
        for key in ("body", "asides"):
            if (k := self.indexed(key)) is not None:
                lines = _lines_list(slide, key)
                if isinstance(lines[k], dict):
                    lines[k]["text"] = text
                else:
                    lines[k] = text
                return
        raise OpError(f"{self.sid}/{eid} has no text")

    # geometry / steps / style -----------------------------------------------------------------------------------
    def get_box(self):
        if (hit := self.extra()) is not None:
            return _plain(hit[0][hit[1]].get("box"))
        boxes = self.slide.get("boxes")
        return _plain(boxes.get(self.eid)) if isinstance(boxes, dict) else None

    def set_box(self, box) -> None:
        if (hit := self.extra()) is not None:
            hit[0][hit[1]]["box"] = _box(box)
            return
        boxes = self.slide.get("boxes")
        if not isinstance(boxes, dict):
            boxes = CommentedMap()
            _set_ordered(self.slide, "boxes", boxes)
        boxes[self.eid] = _box(box)

    def reset_box(self) -> None:
        boxes = self.slide.get("boxes")
        if isinstance(boxes, dict) and self.eid in boxes:
            del boxes[self.eid]
            if not boxes:
                del self.slide["boxes"]

    def set_style(self, style: dict) -> None:
        if not isinstance(style, dict):
            raise OpError("style must be a mapping")
        if (hit := self.extra()) is not None:
            holder = hit[0][hit[1]]
            key = "style"
        else:
            holder = self.slide
            if not isinstance(holder.get("styles"), dict):
                _set_ordered(holder, "styles", CommentedMap())
            holder = holder["styles"]
            key = self.eid
        current = holder.get(key)
        if not isinstance(current, dict):
            current = CommentedMap()
            holder[key] = current
        for k, v in style.items():
            if v is None:
                current.pop(k, None)
            else:
                current[k] = _node(v) if isinstance(v, (dict, list, tuple)) else v
        if not current:
            del holder[key]
            if key != "style" and not holder:
                del self.slide["styles"]

    def step_holder(self):
        """The mapping that carries ``step``/``until`` for this element, converting scalars to mappings."""
        eid, slide = self.eid, self.slide
        if (hit := self.figure()) is not None:
            return _ensure_map(hit[0], hit[1])
        if (hit := self.extra()) is not None:
            return hit[0][hit[1]]
        if eid == "takeaway":
            if not isinstance(slide.get("takeaway"), dict):
                slide["takeaway"] = _cm({"text": _text(slide.get("takeaway")), "kind": "claim"})
            return slide["takeaway"]
        for key in ("body", "asides"):
            if (k := self.indexed(key)) is not None:
                lines = _lines_list(slide, key)
                if not isinstance(lines[k], dict):
                    lines.fa.set_block_style()
                    lines[k] = _cm({"text": _text(lines[k])})
                    lines[k].fa.set_flow_style()
                return lines[k]
        raise OpError(f"{self.sid}/{eid} cannot have a step")

    def remove(self) -> str:
        eid, slide = self.eid, self.slide
        if (hit := self.extra()) is not None:
            del hit[0][hit[1]]
            if not hit[0]:
                del slide["extras"]
            return "extra removed"
        if slide.get("template") == "this-week" and (m := ITEM.fullmatch(eid)):
            return _remove_item(self.deck, m.group(1), m.group(2))
        if (done := _point_subtitle(self.deck, self, "")) is not None:
            return done.removeprefix("subtitle ")
        if self.deck_text() is not None:
            raise OpError(f"{self.sid}/{eid} is the deck's text (its sections): edit it here, or change the sections "
                          "with set_sections or remove_section")
        if (hit := self.figure()) is not None:
            figs, k = hit
            del figs[k]
            if not figs:
                slide.pop("figures", None)
                slide.pop("figure", None)
            return "figure removed"
        if eid == "title":
            slide["title"] = ""
            return "title cleared"
        if eid == "hint":                                       # the template's guidance (editor only): off for this slide
            _set_ordered(slide, "hint", False)
            return "hint removed"
        if eid == "number":                                     # hide page number on this slide (or set_theme page_numbers: false for all)
            _set_ordered(slide, "page_number", False)
            return "page number hidden on this slide"
        if eid in ("subtitle", "byline", "cite", "hero", "takeaway"):
            slide.pop(eid, None)
            return f"{eid} removed"
        if (hit := self.label()) is not None:
            fig = hit[0][hit[1]]
            if isinstance(fig, dict):
                fig.pop("label", None)
            return "label removed"
        for key in ("body", "asides"):
            if (k := self.indexed(key)) is not None:
                lines = _lines_list(slide, key)
                del lines[k]
                if not lines:
                    del slide[key]
                return f"{key} line removed"
        if eid == "body":
            slide.pop("body", None)
            return "body removed"
        if self.agenda_item() is not None:
            raise OpError("agenda items are removed with set_agenda")
        raise OpError(f"{self.sid}/{eid} cannot be removed")


# ---------------------------------------------------------------------------------------------- document helpers ---
def slides_list(deck: Deck) -> CommentedSeq:
    slides = deck.doc.get("slides")
    if slides is None:
        slides = CommentedSeq()
        deck.doc["slides"] = slides
    return slides


def slide_index(deck: Deck, sid: str) -> int:
    for k, slide in enumerate(slides_list(deck)):
        if isinstance(slide, dict) and str(slide.get("id")) == sid:
            return k
    raise OpError(f"no slide {sid!r}")


def slide_node(deck: Deck, sid: str) -> CommentedMap:
    return slides_list(deck)[slide_index(deck, sid)]


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, dict):
        return str(value.get("text", ""))
    return str(value)


def _clean(text) -> str:
    text = str(text if text is not None else "")
    return re.sub(r"[\r  ]", "", text).replace("\t", " ").strip()


def _lined(text: str) -> str:
    """A text with a line break is written double-quoted, the break as ``\n``: ruamel keeps a value's old quotes, and a
    single-quoted text folded over a blank line loses its break to the first hand edit that tidies the blank away."""
    return DoubleQuotedScalarString(text) if "\n" in text else text


def _follow_paragraphs(extra: CommentedMap, old: str, new: str) -> None:
    """A text's ``lines`` (one entry per line of the text: an imported box's bullets, indents and spacing) after its
    text went from ``old`` to ``new``, so each entry stays with its line: the lines kept at the start and at the end
    keep theirs, a line typed in (Enter) or split off takes a copy of the one it came from (between two kept lines: the
    one above it), and lines joined into one keep the first one's.  Nothing changes while the count stays the same."""
    lines = extra.get("lines")
    a, b = old.split("\n"), new.split("\n")
    if not isinstance(lines, list) or len(a) == len(b):
        return
    n = min(len(a), len(b))
    head = 0
    while head < n and a[head] == b[head]:
        head += 1
    tail = 0
    while tail < n - head and a[-1 - tail] == b[-1 - tail]:
        tail += 1
    def entry(i: int):                                                  # a line may have no entry
        return lines[i] if 0 <= i < len(lines) else None

    gone = list(range(head, len(a) - tail))
    born = len(b) - tail - head
    if gone:
        middle = [entry(gone[min(j, len(gone) - 1)]) for j in range(born)]
    else:
        middle = [entry(head - 1 if head else head)] * born
    out: list = []
    for e in [entry(i) for i in range(head)] + middle + [entry(i) for i in range(len(a) - tail, len(a))]:
        out.append(copy.deepcopy(e) if e is not None and any(e is x for x in out) else e)
    out += list(lines[len(a):])
    while out and out[-1] is None:
        out.pop()
    for k, e in enumerate(out):
        if e is None:
            out[k] = CommentedMap()
            out[k].fa.set_flow_style()
    lines[:] = out


def _ensure_map(seq: CommentedSeq, k: int) -> CommentedMap:
    if not isinstance(seq[k], dict):
        seq[k] = _cm({"src": str(seq[k])})
    return seq[k]


def _figures_list(slide: CommentedMap, create: bool) -> CommentedSeq | None:
    if isinstance(slide.get("figures"), list):
        return slide["figures"]
    if "figure" in slide:
        fig = slide["figure"]
        seq = CommentedSeq([fig if isinstance(fig, dict) else _cm({"id": "figure", "src": str(fig)})])
        if isinstance(fig, dict) and "id" not in fig:
            fig.insert(0, "id", "figure")
        _replace_key(slide, "figure", "figures", seq)
        return seq
    if create:
        seq = CommentedSeq()
        _set_ordered(slide, "figures", seq)
        return seq
    return None


def _lines_list(slide: CommentedMap, key: str) -> CommentedSeq:
    value = slide.get(key)
    if isinstance(value, list):
        return value
    if value is None:
        raise OpError(f"the slide has no {key}")
    seq = CommentedSeq([line for line in str(value).split("\n") if line.strip()])
    slide[key] = seq
    return seq


KEY_ORDER = ["id", "template", "extends", "section", "point", "hidden", "hint", "title", "subtitle", "hero", "byline", "figure", "figures",
             "takeaway", "cite", "focus", "asides", "body", "boxes", "styles", "extras", "notes"]


def _set_ordered(mapping: CommentedMap, key: str, value) -> None:
    """Set ``key``, inserting new keys where KEY_ORDER puts them (so a slide reads top to bottom as the schema does)."""
    if key in mapping:
        mapping[key] = value
        return
    rank = {k: r for r, k in enumerate(KEY_ORDER)}
    mine = rank.get(key, len(KEY_ORDER))
    position = len(mapping)
    for pos, existing in enumerate(mapping.keys()):
        if rank.get(existing, len(KEY_ORDER)) > mine:
            position = pos
            break
    mapping.insert(position, key, value)


def _replace_key(mapping: CommentedMap, old: str, new: str, value) -> None:
    keys = list(mapping.keys())
    pos = keys.index(old)
    del mapping[old]
    mapping.insert(pos, new, value)


def unique_id(existing: set[str], wanted: str) -> str:
    base = re.sub(r"[^A-Za-z0-9_.-]+", "-", wanted or "item").strip("-") or "item"
    if base not in existing:
        return base
    n = 2
    while f"{base}-{n}" in existing:
        n += 1
    return f"{base}-{n}"


def _expect(actual, expected, what: str) -> None:
    if expected is None:
        return
    a = _plain(actual)
    if isinstance(a, str) and isinstance(expected, str):
        if a.strip() == expected.strip():
            return
    elif isinstance(a, list) and isinstance(expected, list) and len(a) == len(expected):
        flat = lambda v: [x for item in v for x in (item if isinstance(item, (list, tuple)) else [item])]   # noqa: E731
        fa, fe = flat(a), flat(expected)
        if len(fa) == len(fe) and all(abs(float(x) - float(y)) < 0.51 for x, y in zip(fa, fe)):
            return
    elif a == expected:
        return
    raise OpError(f"{what} changed since you saw it (now {a!r}); reload and try again")


def _short(text: str, n: int = 60) -> str:
    text = str(text)
    return repr(text if len(text) <= n else text[: n - 1] + "…")


# -------------------------------------------------------------------------------------------------------- apply ---
def apply(deck: Deck, op: dict) -> str:
    """Apply one op to ``deck.doc``; returns a summary line.  Raises OpError without changing anything on failure."""
    if not isinstance(op, dict) or "op" not in op:
        raise OpError("an op is a mapping with an `op` key")
    name = str(op["op"])
    fn = OPS.get(name)
    if fn is None:
        raise OpError(f"unknown op {name!r}")
    snapshot = copy.deepcopy(deck.doc)
    try:
        return fn(deck, op)
    except OpError:
        deck.doc = snapshot
        raise
    except Exception as error:                     # noqa: BLE001 - any failure leaves the document as it was
        deck.doc = snapshot
        raise OpError(f"{name}: {type(error).__name__}: {error}") from None


def apply_all(deck: Deck, ops: list[dict]) -> list[str]:
    """Apply ``ops`` in order, all or none: a refused op refuses the list and leaves the document as it was.  An op
    with ``optional: true`` that is refused is left out instead (it writes nothing) and its summary is ``kept <at>:
    <why>``: the editor's Delete with several elements selected keeps what cannot go.  A list in which nothing but
    left-out ops remain is refused."""
    snapshot = copy.deepcopy(deck.doc)
    out, applied = [], 0
    try:
        for op in ops:
            try:
                out.append(apply(deck, op))
                applied += 1
            except OpError as error:
                if not (isinstance(op, dict) and op.get("optional")):
                    raise
                out.append(f"kept {op.get('at') or op.get('slide') or op.get('op')}: {error}")
        if ops and not applied:
            raise OpError("nothing could be done: " + "; ".join(out))
    except OpError:
        deck.doc = snapshot
        raise
    return out


def commit(deck: Deck, ops: list[dict], summaries: list[str] | None = None, tries: int = 20) -> tuple[Deck, list[str]]:
    """Apply ``ops`` to ``deck`` (unless ``summaries`` says they are applied already) and write deck.yaml.  When another
    writer changed the file since ``deck`` was read (several agents on one deck, the editor), read it again and apply
    the ops to that: they carry ``expect``, so an edit of the same text still refuses (OpError).  Returns the deck as
    written and the summaries."""
    for _ in range(tries):
        if summaries is None:
            summaries = apply_all(deck, ops)
        try:
            deck.save()
            if deck.storage == "yaml":
                from . import export as export_mod
                export_mod.sync_folder_html_safe(deck.dir, reload=True)
            return deck, summaries
        except DeckChanged:
            deck, summaries = Deck.load(deck.path), None
    raise DeckChanged(f"{deck.path.name} kept changing while this edit was written ({tries} tries): run it again")


def _page(deck: Deck, sid: str) -> str:
    try:
        return f"p{slide_index(deck, sid) + 1} {sid}"
    except OpError:
        return sid


def op_set_text(deck, op):
    t = Target(deck, str(op.get("at", "")))
    _expect(t.get_text(), op.get("expect"), f"{t.sid}/{t.eid}")
    text = _clean(op.get("text", ""))
    is_extra = t.extra() is not None
    if not is_extra and (done := _point_subtitle(deck, t, text)) is not None:
        return f"{_page(deck, t.sid)}: {done}"
    if not text and (is_extra or (t.eid not in TEXT_KEYS and t.eid != "takeaway" and t.deck_text() is None and t.agenda_item() is None)):
        summary = t.remove()
        return f"{_page(deck, t.sid)}: {t.eid} {summary} (empty text)"
    t.set_text(text)
    merged = ""
    if not is_extra and t.slide.get("template") == "this-week" and (m := ITEM.fullmatch(t.eid)) and m.group(2):
        merged = _merge_same_label(deck, m.group(1), m.group(2))
    return f"{_page(deck, t.sid)}: {t.eid} -> {_short(text)}{merged}"


def op_set_box(deck, op):
    t = Target(deck, str(op.get("at", "")))
    _expect(t.get_box(), op.get("expect"), f"{t.sid}/{t.eid} box")
    t.set_box(op.get("box"))
    return f"{_page(deck, t.sid)}: {t.eid} box -> {[int(round(float(v))) for v in op['box']]}"


def op_set_points(deck, op):
    """Move the endpoints of a line or arrow extra: ``from`` and ``to`` as [x, y]."""
    t = Target(deck, str(op.get("at", "")))
    hit = t.extra()
    if hit is None or hit[0][hit[1]].get("type") not in ("line", "arrow"):
        raise OpError(f"{t.sid}/{t.eid} is not a line or arrow")
    item = hit[0][hit[1]]
    if op.get("expect") is not None:
        _expect([_plain(item.get("from")), _plain(item.get("to"))], op["expect"], f"{t.sid}/{t.eid} points")
    for key in ("from", "to"):
        if key in op:
            pt = op[key]
            if not (isinstance(pt, (list, tuple)) and len(pt) == 2):
                raise OpError(f"{key} must be [x, y]")
            item[key] = _flow(CommentedSeq([round(float(v), 2) for v in pt]))
    return f"{_page(deck, t.sid)}: {t.eid} -> {_plain(item['from'])} to {_plain(item['to'])}"


def op_reset_box(deck, op):
    t = Target(deck, str(op.get("at", "")))
    t.reset_box()
    return f"{_page(deck, t.sid)}: {t.eid} box reset"


def _expand_style_targets(deck, raw_at, role_filter: str | None = None) -> list[str]:
    if isinstance(raw_at, list):
        out: list[str] = []
        for item in raw_at:
            out.extend(_expand_style_targets(deck, item, role_filter=role_filter))
        return out
    at = str(raw_at or "")
    if "/" not in at:
        return [at]
    sid_pat, eid_pat = at.split("/", 1)
    if sid_pat != "*" and eid_pat != "*":
        return [at]
    resolved = deck.resolved()
    matched: list[str] = []
    for slide in resolved.get("slides") or []:
        if sid_pat != "*" and slide["id"] != sid_pat:
            continue
        for el in slide.get("elements") or []:
            if el.get("computed") or el.get("kind") != "text" or el.get("id") == "number":
                continue
            if role_filter and el.get("role") != role_filter:
                continue
            if eid_pat == "*" or el["id"] == eid_pat:
                matched.append(f"{slide['id']}/{el['id']}")
    if not matched:
        raise OpError(f"no text elements matched {at!r}")
    return matched


def op_set_style(deck, op):
    style = op.get("style") or {}
    raw_at = op.get("at", "")
    role_filter = str(op["role"]) if op.get("role") else None
    if isinstance(raw_at, list) or (isinstance(raw_at, str) and "*" in raw_at):
        targets = _expand_style_targets(deck, raw_at, role_filter=role_filter)
        for addr in targets:
            Target(deck, addr).set_style(style)
        return f"{len(targets)} elements style {_plain(style)}"
    t = Target(deck, str(raw_at))
    t.set_style(style)
    return f"{_page(deck, t.sid)}: {t.eid} style {_plain(style)}"


def _number(v):
    return type(v) in (int, float) and math.isfinite(v)


def _deco_values(item, values, figure=False):
    allowed = set(FIGURE_LOOK if figure else SHAPE_KEYS + OBJECT_KEYS + ("type", "width"))
    if figure or item.get("type") == "image":
        allowed.add("crop")
    if not isinstance(values, dict) or values.keys() - allowed:
        raise OpError("unknown appearance property")
    for key, v in values.items():
        if key == "type" and (item.get("type") not in ("line", "arrow") or v not in ("line", "arrow")):
            raise OpError("only a line or arrow can change its type")
        if v is None:
            continue
        if key in ("opacity", "rotate", "width", "z") and not _number(v):
            raise OpError(f"{key} must be a finite number")
        if key == "opacity" and not 0 <= v <= 1:
            raise OpError("opacity must be between 0 and 1")
        if key == "width" and v < 0:
            raise OpError("width must be nonnegative")
        if key in ("crop", "inset", "view") and not (
                isinstance(v, list) and len(v) == (2 if key == "view" else 4) and all(_number(x) for x in v)):
            raise OpError(f"invalid {key}")
        if key == "crop" and not (0 <= v[0] < v[2] <= 1 and 0 <= v[1] < v[3] <= 1):
            raise OpError("crop must enclose a nonempty rectangle in the unit square")
        if key == "radius" and not (_number(v) and v >= 0 or isinstance(v, list) and len(v) == 4
                                    and all(_number(x) and x >= 0 for x in v)):
            raise OpError("radius must be a nonnegative length or four lengths")
        if key == "shadow" and not (isinstance(v, list) and len(v) == 4 and all(_number(x) for x in v[:3])
                                    and v[2] >= 0 and isinstance(v[3], str)):
            raise OpError("shadow must be [dx, dy, blur, colour]")
        if key == "locked" and not isinstance(v, bool):
            raise OpError("locked must be boolean")
        if key in ("fill", "stroke", "group", "d") and not isinstance(v, str):
            raise OpError(f"{key} must be text")
        if key == "dash" and v not in ("solid", "dashed", "dotted"):
            raise OpError("unknown dash pattern")
    for key, v in values.items():
        if v is None or (key == "dash" and v == "solid"):
            item.pop(key, None)
        else:
            item[key] = _node(v)


def op_set_deco(deck, op):
    t = Target(deck, str(op.get("at", "")))
    extra = t.extra()
    hit = extra or t.figure()
    if not hit:
        raise OpError("appearance needs an extra or figure")
    item = _ensure_map(*hit)
    expected = op.get("expect", {})
    if any(item.get(k) != v for k, v in expected.items()):
        raise OpError(f"{t.sid}/{t.eid} appearance changed since you saw it")
    _deco_values(item, op.get("deco"), figure=not extra)
    return f"{_page(deck, t.sid)}: {t.eid} appearance changed"


def op_set_background(deck, op):
    sid = str(op.get("slide", ""))
    slide = slide_node(deck, sid)
    value = op.get("background")
    if "expect" in op and slide.get("background") != op["expect"]:
        raise OpError("background changed since you saw it")
    if value is None:
        slide.pop("background", None)
    elif isinstance(value, str) or (isinstance(value, dict) and value.keys() <= {"color", "image", "fit"}
            and all(isinstance(v, str) for v in value.values()) and value.get("fit", "cover") in ("cover", "contain")):
        slide["background"] = _node(value)
    else:
        raise OpError("background needs a colour, gradient or image mapping")
    return f"{_page(deck, sid)}: background changed"


def op_reorder_element(deck, op):
    t = Target(deck, str(op.get("at", "")))
    layers = []
    for field, collection in (("figure", _figures_list(t.slide, False)), ("extra", t.slide.get("extras"))):
        for k in range(len(collection or [])):
            item = _ensure_map(collection, k)
            fallback = "figure" if field == "figure" and len(collection) == 1 else f"{field}{k + 1}"
            layers.append((str(item.get("id", fallback)), field, item))
    layers.sort(key=lambda layer: layer[2].get("z", 0))
    index = next((i for i, layer in enumerate(layers) if layer[0] == t.eid), None)
    if index is None:
        raise OpError("only figures and extras can change stacking order")
    to = op.get("to")
    if isinstance(to, str):
        to = {"front": len(layers)-1, "back": 0, "forward": index+1, "backward": index-1}.get(to)
    if type(to) is not int:
        raise OpError("unknown layer destination")
    layers.insert(max(0, min(to, len(layers)-1)), layers.pop(index))
    extras = []
    for rank, (eid, field, item) in enumerate(layers, 1):
        item.setdefault("id", eid)
        item["z"] = rank
        if field == "extra":
            extras.append(item)
    if extras:
        t.slide["extras"][:] = extras
    return f"{_page(deck, t.sid)}: {t.eid} layer changed"


def op_set_step(deck, op):
    t = Target(deck, str(op.get("at", "")))
    holder = t.step_holder()
    step = op.get("step")
    if step is not None:
        step = int(step)
        if step < 1:
            raise OpError("step must be >= 1")
        if step == 1:
            holder.pop("step", None)
        else:
            holder["step"] = step
    if "until" in op:
        until = op.get("until")
        if until is None:
            holder.pop("until", None)
        else:
            holder["until"] = int(until)
    return f"{_page(deck, t.sid)}: {t.eid} step {holder.get('step', 1)}" + (f" until {holder['until']}" if holder.get("until") else "")


def op_set_notes(deck, op):
    sid = str(op.get("slide", ""))
    slide = slide_node(deck, sid)
    _expect(_text(slide.get("notes")), op.get("expect"), "notes")
    text = str(op.get("text") or "").replace("\r", "").rstrip()
    if text:
        from ruamel.yaml.scalarstring import LiteralScalarString
        _set_ordered(slide, "notes", LiteralScalarString(text + "\n") if "\n" in text else text)
    else:
        slide.pop("notes", None)
    return f"{_page(deck, sid)}: notes edited"


def _max_content_step(slide) -> int:
    """Highest build step (max of ``step`` and ``until - 1``) among a slide's content elements, excluding ``takeaway``."""
    mx = 1

    def _bump(item) -> None:
        nonlocal mx
        if not isinstance(item, dict):
            return
        step = item.get("step")
        if step is not None and not isinstance(step, bool):
            try:
                mx = max(mx, int(step))
            except (TypeError, ValueError):
                pass
        until = item.get("until")
        if until is not None and not isinstance(until, bool):
            try:
                mx = max(mx, int(until) - 1)
            except (TypeError, ValueError):
                pass

    fig = slide.get("figure")
    if isinstance(fig, dict):
        _bump(fig)
    for key in ("figures", "extras", "body", "asides"):
        items = slide.get(key)
        if isinstance(items, list):
            for item in items:
                _bump(item)
    return mx


def _keep_takeaway_last(slide) -> None:
    """Ensure a non-empty ``takeaway`` on a multi-step slide appears after the last content step."""
    take = slide.get("takeaway")
    if not _text(take).strip():
        return
    max_step = _max_content_step(slide)
    if max_step <= 1:
        return
    target_step = max_step + 1
    if isinstance(take, dict):
        cur_step = int(take.get("step") or 1)
        if cur_step < target_step:
            take["step"] = target_step
    else:
        node = _cm({"text": _text(take), "step": target_step})
        node.fa.set_flow_style()
        _set_ordered(slide, "takeaway", node)


def op_set_takeaway(deck, op):
    sid = str(op.get("slide", ""))
    slide = slide_node(deck, sid)
    _no_takeaway(slide, sid)
    _expect(_text(slide.get("takeaway")), op.get("expect"), "takeaway")
    text = _lined(_clean(op.get("text", "")))
    if not text:
        slide.pop("takeaway", None)
        return f"{_page(deck, sid)}: takeaway removed"
    kind = op.get("kind")
    explicit_step = op.get("step")
    if explicit_step is not None:
        step_val = int(explicit_step)
        if step_val < 1:
            raise OpError("step must be >= 1")
        if kind or step_val > 1:
            value = _cm({"text": text, **({"kind": kind} if kind else {}), **({"step": step_val} if step_val > 1 else {})})
            value.fa.set_flow_style()
        else:
            value = text
        _set_ordered(slide, "takeaway", value)
        return f"{_page(deck, sid)}: takeaway -> {_short(text)}"
    current = slide.get("takeaway")
    max_step = _max_content_step(slide)
    if kind:
        cur_step = current.get("step") if isinstance(current, dict) else None
        step_val = int(cur_step) if cur_step is not None else (max_step + 1 if max_step > 1 else 1)
        value = _cm({"text": text, "kind": kind, **({"step": step_val} if step_val > 1 else {})})
        value.fa.set_flow_style()
        _set_ordered(slide, "takeaway", value)
        return f"{_page(deck, sid)}: takeaway -> {_short(text)}"
    if isinstance(current, dict):
        current["text"] = text
        if current.get("step") is None and max_step > 1:
            current["step"] = max_step + 1
        return f"{_page(deck, sid)}: takeaway -> {_short(text)}"
    if max_step > 1:
        value = _cm({"text": text, "step": max_step + 1})
        value.fa.set_flow_style()
        _set_ordered(slide, "takeaway", value)
    else:
        _set_ordered(slide, "takeaway", text)
    return f"{_page(deck, sid)}: takeaway -> {_short(text)}"


def op_set_cite(deck, op):
    sid = str(op.get("slide", ""))
    slide = slide_node(deck, sid)
    text = _clean(op.get("text", ""))
    if text:
        _set_ordered(slide, "cite", text)
    else:
        slide.pop("cite", None)
    return f"{_page(deck, sid)}: cite -> {_short(text)}"


def op_set_figure(deck, op):
    t = Target(deck, str(op.get("at", "")))
    hit = t.figure()
    if hit is None:
        raise OpError(f"no figure {t.eid!r} on slide {t.sid}")
    fig = _ensure_map(hit[0], hit[1])
    for key in ("src", "label", "source", "crop"):
        if key in op:
            if op[key] is None:
                fig.pop(key, None)
            else:
                fig[key] = _box(op[key]) if key == "crop" and op[key] else op[key]
    if "sha" in fig and "src" in op:
        del fig["sha"]
    return f"{_page(deck, t.sid)}: figure {t.eid} -> {fig.get('src')}"


def op_set_recipe(deck, op):
    """The figure's ``recipe`` (how it is drawn: ``set`` holds the provider settings); null or {} removes it.
    ``expect`` is the recipe the caller saw, null or {} for none."""
    t = Target(deck, str(op.get("at", "")))
    hit = t.figure()
    if hit is None:
        raise OpError(f"no figure {t.eid!r} on slide {t.sid}")
    fig = _ensure_map(hit[0], hit[1])
    if "expect" in op and (_plain(fig.get("recipe")) or None) != (op["expect"] or None):
        raise OpError(f"{t.sid}/{t.eid} recipe changed since you saw it (now {_plain(fig.get('recipe'))!r}); reload and try again")
    recipe = op.get("recipe")
    if not recipe:
        fig.pop("recipe", None)
        return f"{_page(deck, t.sid)}: figure {t.eid} recipe removed"
    if isinstance(recipe, str):                       # a free-text recipe (older decks) is kept as it was
        _set_ordered(fig, "recipe", recipe)
        return f"{_page(deck, t.sid)}: figure {t.eid} recipe -> {_short(recipe)}"
    if not isinstance(recipe, dict):
        raise OpError("recipe must be a mapping or a string")
    node = _cm(recipe)
    for key, value in node.items():
        if isinstance(value, CommentedMap):
            value.fa.set_flow_style()                # recipe: {set: {tick_w_scale: 2}} reads on one line
    node.fa.set_flow_style()
    _set_ordered(fig, "recipe", node)
    return f"{_page(deck, t.sid)}: figure {t.eid} recipe -> {_json_short(recipe)}"


def _json_short(value) -> str:
    return _short(json.dumps(value, ensure_ascii=False, separators=(", ", ": ")), 80)


def op_add_figure(deck, op):
    sid = str(op.get("slide", ""))
    slide = slide_node(deck, sid)
    figs = _figures_list(slide, create=True)
    ids = {str(f.get("id") or f"figure{k + 1}") for k, f in enumerate(figs) if isinstance(f, dict)}
    if len(figs) == 1 and isinstance(figs[0], dict) and "id" not in figs[0]:
        figs[0].insert(0, "id", "figure")
        ids = {"figure"}
    fid = unique_id(ids, str(op.get("id") or "figure"))
    fig = _cm({"id": fid, "src": str(op.get("src", ""))})
    for key in ("label", "source", "step", "until", "recipe", "sha", "crop") + FIGURE_LOOK:
        if op.get(key) is not None:
            fig[key] = _node(op[key])
    figs.append(fig)
    if op.get("box"):
        Target(deck, f"{sid}/{fid}").set_box(op["box"])
    if slide.get("template") not in ("figure", "free") + WEEKLY_TEMPLATES:
        _set_ordered(slide, "template", "figure")
    return f"{_page(deck, sid)}: figure {fid} added ({fig['src']})"


def op_add_element(deck, op):
    sid = str(op.get("slide", ""))
    slide = slide_node(deck, sid)
    element = op.get("element") or {}
    if not isinstance(element, dict):
        raise OpError("element must be a mapping")
    et = element.get("type", "text")
    if et not in EXTRA_TYPES:
        raise OpError(f"unknown element type {et!r}")
    existing_extras = slide.get("extras") if isinstance(slide.get("extras"), list) else []
    if op.get("expect") is not None:
        exp = op["expect"]
        cur_ids = [str(e.get("id") or f"extra{k + 1}") for k, e in enumerate(existing_extras) if isinstance(e, dict)]
        if isinstance(exp, list):
            _expect(cur_ids, exp, f"{sid}/extras")
        elif isinstance(exp, int) and not isinstance(exp, bool):
            _expect(len(existing_extras), exp, f"{sid}/extras count")
        else:
            _expect(_plain(existing_extras), _plain(exp), f"{sid}/extras")
    extras = slide.get("extras")
    if not isinstance(extras, list):
        extras = CommentedSeq()
        _set_ordered(slide, "extras", extras)
    ids = {str(e.get("id") or f"extra{k + 1}") for k, e in enumerate(extras) if isinstance(e, dict)}
    eid = unique_id(ids, str(element.get("id") or et))
    item = CommentedMap()
    item["id"] = eid
    item["type"] = et
    if et == "text":
        item["text"] = _clean(element.get("text", "Text"))
    if et == "image":
        item["src"] = str(element.get("src", ""))
    if et == "html":
        html_val = "" if element.get("html") is None else element.get("html")
        if not isinstance(html_val, str):
            raise OpError("html must be a string")
        item["html"] = html_val
        for key in ("css", "js", "poster"):
            if element.get(key) is not None:
                if not isinstance(element[key], str):
                    raise OpError(f"{key} must be a string")
                item[key] = element[key]
        if element.get("controls") is not None:
            if not isinstance(element["controls"], dict):
                raise OpError("controls must be a mapping")
            item["controls"] = _node(element["controls"])
    if et in ("line", "arrow"):
        item["from"] = _flow(CommentedSeq([float(v) for v in element.get("from", [100, 100])]))
        item["to"] = _flow(CommentedSeq([float(v) for v in element.get("to", [300, 200])]))
    else:
        default_box = [48, 110, 864, 370] if et == "html" else [360, 240, 240, 60]
        item["box"] = _box(element.get("box") or default_box)
    for key in ("role", "style", "step", "until", "width", "crop", "lines") + SHAPE_KEYS + OBJECT_KEYS:
        if element.get(key) is not None:
            item[key] = _node(element[key])
    extras.append(item)
    return f"{_page(deck, sid)}: {et} {eid} added"


def op_set_html(deck, op):
    """Update ``html``, ``css``, ``js``, ``poster``, and/or ``controls`` on a ``type: html`` widget extra."""
    t = Target(deck, str(op.get("at", "")))
    hit = t.extra()
    if hit is None or hit[0][hit[1]].get("type") != "html":
        raise OpError(f"{t.sid}/{t.eid} is not an html widget")
    item = hit[0][hit[1]]
    if "expect" in op and op["expect"] is not None:
        exp = op["expect"]
        if isinstance(exp, str):
            _expect(str(item.get("html") or ""), exp, f"{t.sid}/{t.eid} html")
        elif isinstance(exp, dict):
            for key, val in exp.items():
                if key not in ("html", "css", "js", "poster", "controls"):
                    raise OpError(f"unknown html field {key!r} in expect")
                cur = item.get(key)
                if key in ("html", "css", "js"):
                    cur_cmp = "" if cur is None else str(cur)
                    exp_cmp = "" if val is None else str(val)
                    if cur_cmp != exp_cmp:
                        raise OpError(f"{t.sid}/{t.eid} {key} changed since you saw it; reload and try again")
                else:
                    if _plain(cur) != _plain(val):
                        raise OpError(f"{t.sid}/{t.eid} {key} changed since you saw it; reload and try again")
        else:
            raise OpError("expect must be a string or a mapping")
    for key in ("html", "css", "js", "poster"):
        if key not in op:
            continue
        val = op[key]
        if val is None:
            if key == "html":
                item["html"] = ""
            else:
                item.pop(key, None)
        elif isinstance(val, str):
            item[key] = val
        else:
            raise OpError(f"{key} must be a string")
    if "controls" in op:
        controls = op["controls"]
        if controls is None:
            item.pop("controls", None)
        elif isinstance(controls, dict):
            item["controls"] = _node(controls)
        else:
            raise OpError("controls must be a mapping")
    return f"{_page(deck, t.sid)}: {t.eid} html updated"


def op_remove_element(deck, op):
    t = Target(deck, str(op.get("at", "")))
    if op.get("expect") is not None:
        _expect(t.get_text(), op.get("expect"), f"{t.sid}/{t.eid}")
    summary = t.remove()
    _prune_dismissed_for_element(t.slide, t.eid)
    return f"{_page(deck, t.sid)}: {t.eid} {summary}"


def _dismissal_key(item: dict) -> tuple[str, str | None, int | None]:
    rule = str(item.get("rule") or "")
    el = str(item["el"]) if item.get("el") is not None and str(item["el"]) != "" else None
    step = item.get("step")
    step_n = int(step) if step is not None else None
    return (rule, el, step_n)


def _prune_dismissed_for_element(slide, eid: str) -> None:
    items = slide.get("lint_dismissed")
    if not isinstance(items, list):
        return
    for idx in range(len(items) - 1, -1, -1):
        entry = items[idx]
        if isinstance(entry, dict) and str(entry.get("el") or "") == eid:
            del items[idx]
    if not items:
        slide.pop("lint_dismissed", None)


def op_dismiss_lint(deck, op):
    """Dismiss a lint finding on a slide: ``{slide, rule, el?, step?, level?, value?, src?, built?, count?, measured?}``.

    Records the rule-specific baseline from the resolved deck (and ``_measured`` when supplied by the server) so
    non-worsening edits keep the dismissal valid while worse or materially different errors re-surface.
    """
    from . import lint as lint_mod

    sid = str(op.get("slide", ""))
    slide = slide_node(deck, sid)
    rule = str(op.get("rule") or "").strip()
    if rule not in lint_mod.ALL_RULES:
        raise OpError(f"unknown lint rule {rule!r}")
    raw_el = op.get("el")
    el = str(raw_el) if raw_el is not None and str(raw_el) != "" else None
    raw_step = op.get("step")
    if raw_step is not None:
        try:
            step = int(raw_step)
        except (TypeError, ValueError):
            raise OpError("step must be an integer >= 1") from None
        if step < 1:
            raise OpError("step must be an integer >= 1")
    else:
        step = None
    overrides = {k: op[k] for k in ("level", "value", "src", "built", "count", "measured") if k in op and op[k] is not None}
    measured = op.get("_measured") if isinstance(op.get("_measured"), dict) else None
    entry_data = lint_mod.dismissal_entry(deck.resolved(), sid, rule, el, step, measured=measured, overrides=overrides)
    node = _cm(entry_data)
    node.fa.set_flow_style()
    items = slide.get("lint_dismissed")
    if not isinstance(items, list):
        items = CommentedSeq()
        slide["lint_dismissed"] = items
    want = (rule, el, step)
    for idx, existing in enumerate(items):
        if isinstance(existing, dict) and _dismissal_key(existing) == want:
            items[idx] = node
            break
    else:
        items.append(node)
    suffix = (f" on {el}" if el else "") + (f" (step {step})" if step is not None else "")
    return f"{_page(deck, sid)}: dismissed {rule}{suffix}"


def op_restore_lint(deck, op):
    """Restore a previously dismissed lint finding on a slide: ``{slide, rule, el?, step?}``."""
    sid = str(op.get("slide", ""))
    slide = slide_node(deck, sid)
    rule = str(op.get("rule") or "").strip()
    if not rule:
        raise OpError("restore_lint needs `rule`")
    raw_el = op.get("el")
    el = str(raw_el) if raw_el is not None and str(raw_el) != "" else None
    raw_step = op.get("step")
    if raw_step is not None:
        try:
            step = int(raw_step)
        except (TypeError, ValueError):
            raise OpError("step must be an integer >= 1") from None
    else:
        step = None
    items = slide.get("lint_dismissed")
    if not isinstance(items, list):
        raise OpError(f"no dismissed {rule} finding on {sid}")
    want = (rule, el, step)
    removed = False
    for idx in range(len(items) - 1, -1, -1):
        entry = items[idx]
        if isinstance(entry, dict) and _dismissal_key(entry) == want:
            del items[idx]
            removed = True
    if not removed:
        raise OpError(f"no dismissed {rule} finding on {sid}")
    if not items:
        slide.pop("lint_dismissed", None)
    suffix = (f" on {el}" if el else "") + (f" (step {step})" if step is not None else "")
    return f"{_page(deck, sid)}: restored {rule}{suffix}"


def op_set_template(deck, op):
    sid = str(op.get("slide", ""))
    slide = slide_node(deck, sid)
    template = str(op.get("template", ""))
    from .model import TEMPLATES
    if template not in TEMPLATES:
        raise OpError(f"unknown template {template!r}")
    _set_ordered(slide, "template", template)
    return f"{_page(deck, sid)}: template -> {template}"


def op_set_focus(deck, op):
    sid = str(op.get("slide", ""))
    slide = slide_node(deck, sid)
    focus = op.get("focus")
    agenda = deck.doc.get("agenda") or []
    if focus is not None and str(focus) not in {str(a.get("id")) for a in agenda if isinstance(a, dict)}:
        raise OpError(f"{focus!r} is not an agenda id")
    if focus is None:
        slide.pop("focus", None)
    else:
        _set_ordered(slide, "focus", str(focus))
    return f"{_page(deck, sid)}: focus -> {focus}"


def op_set_agenda(deck, op):
    agenda = op.get("agenda")
    if not isinstance(agenda, list) or not all(isinstance(a, dict) and a.get("id") and "text" in a for a in agenda):
        raise OpError("agenda must be a list of {id, text}")
    seq = CommentedSeq()
    for a in agenda:
        item = _cm({"id": str(a["id"]), "text": _clean(a["text"])})
        item.fa.set_flow_style()
        seq.append(item)
    if "agenda" in deck.doc:
        deck.doc["agenda"] = seq
    else:
        keys = list(deck.doc.keys())
        pos = keys.index("slides") if "slides" in keys else len(keys)
        deck.doc.insert(pos, "agenda", seq)
    return f"agenda -> {len(seq)} items"


def op_set_meta(deck, op):
    meta = op.get("meta") or {}
    if not isinstance(meta, dict):
        raise OpError("meta must be a mapping")
    current = deck.doc.get("meta")
    if not isinstance(current, dict):
        current = CommentedMap()
        deck.doc.insert(1 if "liv" in deck.doc else 0, "meta", current)
    for k, v in meta.items():
        if v is None:
            current.pop(k, None)
        else:
            current[k] = v
    return f"meta {list(meta)}"


def _merge_theme_map(target: CommentedMap, patch: dict) -> None:
    for k, v in patch.items():
        if v is None:
            target.pop(k, None)
        elif isinstance(v, dict):
            existing = target.get(k)
            if not isinstance(existing, dict):
                existing = CommentedMap()
                target[k] = existing
            _merge_theme_map(existing, v)
        else:
            target[k] = _to_ruamel(v) if isinstance(v, list) else v


def op_set_theme(deck, op):
    patch = op.get("theme")
    if not isinstance(patch, dict) or not patch:
        raise OpError("theme must be a non-empty mapping")
    current = deck.doc.get("theme")
    if isinstance(current, str):
        # Preserve existing theme.yaml overrides inline so deck.yaml undo/redo stays atomic
        base_path = deck.dir / current
        loaded = yamlio.plain(yamlio.load(base_path)) if base_path.is_file() else {}
        current = _to_ruamel(loaded if isinstance(loaded, dict) else {})
        deck.doc["theme"] = current
    elif not isinstance(current, dict):
        current = CommentedMap()
        pos = 2 if "meta" in deck.doc else (1 if "liv" in deck.doc else 0)
        deck.doc.insert(min(pos, len(deck.doc)), "theme", current)
    if "expect" in op and isinstance(op["expect"], dict):
        plain_cur = _plain(current)
        for k, exp_v in op["expect"].items():
            if plain_cur.get(k) != exp_v:
                raise OpError(f"theme.{k} changed: expected {exp_v!r}, got {plain_cur.get(k)!r}")
    _merge_theme_map(current, patch)
    deck.refresh_theme()
    return f"theme {list(patch)}"


def op_set_hidden(deck, op):
    sid = str(op.get("slide", ""))
    slide = slide_node(deck, sid)
    if op.get("hidden"):
        _set_ordered(slide, "hidden", True)
    else:
        slide.pop("hidden", None)
    return f"{_page(deck, sid)}: {'hidden' if op.get('hidden') else 'shown'}"


def _new_slide(deck: Deck, spec: dict | None, wanted_id: str | None) -> CommentedMap:
    default = DEFAULT_WEEKLY_SLIDE if deck.doc.get("kind") == "weekly" else DEFAULT_SLIDE
    spec = dict(default if spec is None else spec)
    ids = {str(s.get("id")) for s in slides_list(deck) if isinstance(s, dict)}
    sid = unique_id(ids, wanted_id or spec.get("id") or spec.get("template") or "slide")
    spec.pop("id", None)
    node = CommentedMap()
    node["id"] = sid
    for key in KEY_ORDER:
        if key in spec and key != "id":
            node[key] = _node(spec[key])
    for key, value in spec.items():
        if key not in node:
            node[key] = _node(value)
    return node


def _insert_after(deck: Deck, node: CommentedMap, after: str | None) -> int:
    slides = slides_list(deck)
    pos = len(slides) if after in (None, "") else slide_index(deck, str(after)) + 1
    slides.insert(pos, node)
    return pos


def op_add_slide(deck, op):
    node = _new_slide(deck, op.get("slide"), op.get("id"))
    pos = _insert_after(deck, node, op.get("after"))
    return f"p{pos + 1} {node['id']}: slide added"


def op_duplicate_slide(deck, op):
    sid = str(op.get("slide", ""))
    source = slide_node(deck, sid)
    spec = _plain(source)
    node = _new_slide(deck, spec, op.get("id") or f"{sid}-copy")
    pos = _insert_after(deck, node, sid)
    return f"p{pos + 1} {node['id']}: duplicated from {sid}"


def op_remove_slide(deck, op):
    sid = str(op.get("slide", ""))
    slides = slides_list(deck)
    if len(slides) < 2:
        raise OpError("the deck needs at least one slide")
    k = slide_index(deck, sid)
    node = slides[k]
    del slides[k]
    gone = _drop_empty_point(deck, node) if deck.doc.get("kind") == "weekly" and isinstance(node, dict) else ""
    return f"p{k + 1} {sid}: slide removed{gone}"


def _drop_empty_point(deck: Deck, slide) -> str:
    """After a weekly slide is removed: its point goes too when that was its last slide (This week lists slides), and
    the points before and after it merge when they now stand together with the same label."""
    if slide.get("point") is None:
        return ""
    pid, sec = str(slide.get("point")), str(slide.get("section"))
    if any(isinstance(s, dict) and str(s.get("point")) == pid for s in slides_list(deck)):
        return ""
    try:
        home, points, k = _point_home(deck, pid)
    except OpError:
        return ""
    if str(home.get("id")) != sec:
        return ""
    del points[k]
    out = f"; point {pid} with it (its last slide)"
    if 0 < k < len(points) and _label(points[k - 1]) == _label(points[k]) and _label(points[k]):
        before, after = str(points[k - 1].get("id")), str(points[k].get("id"))
        _absorb(deck, before, after)
        out += f"; points {before} and {after} beside it merged"
    return out


def op_move_slide(deck, op):
    sid = str(op.get("slide", ""))
    slides = slides_list(deck)
    k = slide_index(deck, sid)
    to = int(op.get("to", k))
    if not 0 <= to < len(slides):
        raise OpError(f"cannot move to position {to + 1}: the deck has {len(slides)} slides")
    group = [s for s in slides if isinstance(s, dict) and s.get("point") is not None
             and str(s.get("point")) == str(slides[k].get("point"))] if deck.doc.get("kind") == "weekly" else []
    node = slides.pop(k)
    slides.insert(to, node)
    follow = _follow_slide(deck, node, group) if group else ""
    return f"{sid}: moved from p{k + 1} to p{to + 1}{follow}"


def op_insert_section_slide(deck, op):
    focus = op.get("focus")
    agenda = deck.doc.get("agenda") or []
    ids = [str(a.get("id")) for a in agenda if isinstance(a, dict)]
    if not ids:
        raise OpError("the deck has no agenda; add one with set_agenda first")
    if focus is None or str(focus) not in ids:
        raise OpError(f"focus must be one of {ids}")
    node = _new_slide(deck, {"template": "agenda", "focus": str(focus)}, f"agenda-{focus}")
    pos = _insert_after(deck, node, op.get("after"))
    return f"p{pos + 1} {node['id']}: section slide added (focus {focus})"


def op_sync_agenda_layout(deck, op):
    """Sync pinned ``items.*`` boxes from one agenda slide to every other agenda slide, or reset them across all."""
    agenda_slides = [s for s in slides_list(deck) if isinstance(s, dict) and s.get("template") == "agenda"]
    if not agenda_slides:
        raise OpError("no agenda slides in deck")
    if op.get("reset"):
        cleared = 0
        for s in agenda_slides:
            boxes = s.get("boxes")
            if isinstance(boxes, dict):
                keys = [k for k in list(boxes.keys()) if str(k).startswith("items.")]
                for k in keys:
                    del boxes[k]
                if keys:
                    cleared += 1
                if not boxes:
                    del s["boxes"]
        return f"reset agenda layout across {len(agenda_slides)} slide(s)" + (f" ({cleared} changed)" if cleared else "")
    sid = str(op["slide"]) if op.get("slide") not in (None, "") else str(agenda_slides[0].get("id"))
    src = slide_node(deck, sid)
    if src.get("template") != "agenda":
        raise OpError(f"slide {sid!r} is not an agenda slide")
    src_boxes = src.get("boxes") if isinstance(src.get("boxes"), dict) else {}
    item_boxes = {str(k): _plain(v) for k, v in src_boxes.items() if str(k).startswith("items.")}
    updated = 0
    for s in agenda_slides:
        if s is src:
            continue
        boxes = s.get("boxes")
        if isinstance(boxes, dict):
            for k in [k for k in list(boxes.keys()) if str(k).startswith("items.")]:
                del boxes[k]
        if item_boxes:
            if not isinstance(boxes, dict):
                boxes = CommentedMap()
                _set_ordered(s, "boxes", boxes)
            for k, v in item_boxes.items():
                boxes[k] = _box(v)
        elif isinstance(boxes, dict) and not boxes:
            del s["boxes"]
        updated += 1
    return f"synced agenda layout from {sid} to {updated} slide(s)"


def op_ensure_section_slides(deck, op):
    """Ensure every item in ``agenda`` has a focused ``template: agenda`` section slide."""
    agenda = deck.doc.get("agenda") or []
    ids = [str(a.get("id")) for a in agenda if isinstance(a, dict) and a.get("id")]
    if not ids:
        raise OpError("the deck has no agenda; add one with set_agenda first")
    existing_agenda = [s for s in slides_list(deck) if isinstance(s, dict) and s.get("template") == "agenda"]
    first_title = _text(existing_agenda[0].get("title")) if existing_agenda and _text(existing_agenda[0].get("title")).strip() else None
    focused_slide: dict[str, CommentedMap] = {}
    unfocused: list[CommentedMap] = []
    for s in existing_agenda:
        f = s.get("focus")
        if f in (None, ""):
            unfocused.append(s)
        else:
            fid = str(f)
            if fid in ids and fid not in focused_slide:
                focused_slide[fid] = s
    missing = [aid for aid in ids if aid not in focused_slide]
    if not missing:
        return f"all {len(ids)} agenda items already have section slides"
    assigned: tuple[str, str] | None = None
    if unfocused:
        first_unfocused = unfocused[0]
        first_missing = missing[0]
        _set_ordered(first_unfocused, "focus", first_missing)
        focused_slide[first_missing] = first_unfocused
        assigned = (str(first_unfocused.get("id")), first_missing)
    inserted = 0
    for i, aid in enumerate(ids):
        if aid in focused_slide:
            continue
        after_sid = str(focused_slide[ids[i - 1]].get("id")) if i > 0 and ids[i - 1] in focused_slide else None
        spec: dict[str, Any] = {"template": "agenda", "focus": aid}
        if first_title is not None:
            spec["title"] = first_title
        node = _new_slide(deck, spec, f"agenda-{aid}")
        _insert_after(deck, node, after_sid)
        focused_slide[aid] = node
        inserted += 1
    if assigned and inserted:
        return f"focused {assigned[0]} on {assigned[1]} and inserted {inserted} agenda section slide(s)"
    if assigned:
        return f"focused {assigned[0]} on {assigned[1]}"
    return f"inserted {inserted} agenda section slide(s)"


def op_demote_to_notes(deck, op):
    t = Target(deck, str(op.get("at", "")))
    text = t.get_text()
    _expect(text, op.get("expect"), f"{t.sid}/{t.eid}")
    if not text.strip():
        raise OpError("nothing to demote: the element is empty")
    slide = t.slide
    notes = _text(slide.get("notes")).rstrip()
    from ruamel.yaml.scalarstring import LiteralScalarString
    new = (notes + "\n" if notes else "") + f"- {text.strip()}"
    _set_ordered(slide, "notes", LiteralScalarString(new + "\n"))
    t.remove()
    return f"{_page(deck, t.sid)}: {t.eid} {_short(text, 40)} moved to notes"


def op_promote_to_takeaway(deck, op):
    t = Target(deck, str(op.get("at", "")))
    text = t.get_text()
    _expect(text, op.get("expect"), f"{t.sid}/{t.eid}")
    if not text.strip():
        raise OpError("nothing to promote: the element is empty")
    slide = t.slide
    _no_takeaway(slide, t.sid)
    current = slide.get("takeaway")
    if isinstance(current, dict):
        current["text"] = _clean(text)
    else:
        _set_ordered(slide, "takeaway", _clean(text))
    if t.eid != "takeaway":
        t.remove()
    return f"{_page(deck, t.sid)}: takeaway <- {_short(text, 40)}"


def op_spill_to_appendix(deck, op):
    sid = str(op.get("slide", ""))
    slide = slide_node(deck, sid)
    lines: list[str] = []
    what = "notes"
    if op.get("at"):
        t = Target(deck, str(op["at"]))
        text = t.get_text()
        lines = [line.strip() for line in text.split("\n") if line.strip()]
        t.remove()
        what = t.eid
    else:
        notes = _text(slide.get("notes"))
        lines = [re.sub(r"^[-*]\s*", "", line).strip() for line in notes.split("\n") if line.strip()]
    if not lines:
        raise OpError("nothing to spill")
    title = _text(slide.get("title")) or sid
    node = _new_slide(deck, {"template": "appendix", "title": f"Appendix: {title}", "body": lines, "section": None}, f"appendix-{sid}")
    node.pop("section", None)
    pos = _insert_after(deck, node, None)
    return f"p{pos + 1} {node['id']}: {len(lines)} line(s) of {what} spilled to an appendix slide"


def op_split_steps(deck, op):
    t = Target(deck, str(op.get("at", "")))
    key = t.eid if t.eid in ("body", "asides") else None
    if key is None:
        raise OpError("split_steps works on slide/body or slide/asides")
    lines = _lines_list(t.slide, key)
    lines.fa.set_block_style()
    for k in range(len(lines)):
        if k == 0:
            if isinstance(lines[k], dict):
                lines[k].pop("step", None)
            continue
        if not isinstance(lines[k], dict):
            lines[k] = _cm({"text": _text(lines[k])})
            lines[k].fa.set_flow_style()
        lines[k]["step"] = k + 1
    _keep_takeaway_last(t.slide)
    return f"{_page(deck, t.sid)}: {key} split into {len(lines)} steps"


# ------------------------------------------------------------------------------------- weekly: sections, points ---
def _no_takeaway(slide, sid: str) -> None:
    if slide.get("template") in WEEKLY_TEMPLATES:
        raise OpError(f"{sid} is a weekly slide, which has no takeaway bar: add a bullet instead (add_line)")


def _slug(text: str, n: int = 32) -> str:
    words = re.findall(r"[A-Za-z0-9]+", str(text or "").lower())
    out = ""
    for word in words:
        if out and len(out) + len(word) + 1 > n:
            break
        out = f"{out}-{word}" if out else word[:n]
    return out or "item"


def _sections_seq(deck: Deck, create: bool = False) -> CommentedSeq | None:
    seq = deck.doc.get("sections")
    if isinstance(seq, list):
        return seq
    if not create:
        return None
    seq = CommentedSeq()
    keys = list(deck.doc.keys())
    deck.doc.insert(keys.index("slides") if "slides" in keys else len(keys), "sections", seq)
    return seq


def _section_node(deck: Deck, sid: str) -> CommentedMap:
    for node in _sections_seq(deck) or []:
        if isinstance(node, dict) and str(node.get("id")) == sid:
            return node
    names = ", ".join(str(n.get("id")) for n in _sections_seq(deck) or [] if isinstance(n, dict)) or "none"
    raise OpError(f"no section {sid!r} (sections: {names})")


def _point_node(values: dict) -> CommentedMap:
    item = _cm({k: values[k] for k in ("id", "label", "text") if values.get(k) not in (None, "")})
    item.fa.set_flow_style()
    return item


def _slide_rows(deck: Deck) -> list[dict]:
    return [_plain(s) if isinstance(s, dict) else {} for s in slides_list(deck)]


def _after_sections_before(deck: Deck, sid: str) -> int:
    """The index of the slide after which section ``sid``'s slides belong: the last slide of a section listed before
    it, else This week (or Last week), else the end."""
    order = [str(n.get("id")) for n in _sections_seq(deck) or [] if isinstance(n, dict)]
    before = set(order[: order.index(sid)]) if sid in order else set(order)
    rows = _slide_rows(deck)
    anchor = max((k for k, r in enumerate(rows) if str(r.get("section")) in before and not r.get("hidden")), default=None)
    if anchor is None:
        anchor = max((k for k, r in enumerate(rows) if r.get("template") in ("this-week", "last-week")), default=len(rows) - 1)
    return anchor


def op_set_sections(deck, op):
    """Replace the deck's ``sections`` (weekly decks): [{id, title, example?, points: [{id, label, text?}]}];
    ``expect`` is the list the caller saw."""
    sections = op.get("sections")
    if not isinstance(sections, list):
        raise OpError("sections must be a list of {id, title, points}")
    if "expect" in op and (_plain(deck.doc.get("sections")) or []) != (op["expect"] or []):
        raise OpError("the sections changed since you saw them; reload and try again")
    seq, seen, points_seen = CommentedSeq(), set(), set()
    for s in sections:
        if not isinstance(s, dict) or not s.get("id"):
            raise OpError("every section needs an `id` and a `title`")
        sid = str(s["id"])
        if sid in seen:
            raise OpError(f"duplicate section id {sid!r}")
        seen.add(sid)
        node = _cm({"id": sid, "title": _clean(s.get("title", ""))})
        if s.get("example"):
            node["example"] = True
        points = CommentedSeq()
        for p in s.get("points") or []:
            if not isinstance(p, dict) or not p.get("id"):
                raise OpError(f"section {sid}: every point needs an `id` and a `label`")
            if str(p["id"]) in points_seen:
                raise OpError(f"duplicate point id {p['id']!r} (point ids are unique in the deck)")
            points_seen.add(str(p["id"]))
            points.append(_point_node({"id": str(p["id"]), "label": _clean(p.get("label", "")), "text": _clean(p.get("text", ""))}))
        node["points"] = points
        seq.append(node)
    _sections_seq(deck, create=True)
    deck.doc["sections"] = seq
    return f"sections -> {len(seq)} section(s), {len(points_seen)} point(s)"


def op_add_section(deck, op):
    """A section (weekly decks), after section ``after`` (default: the last one), with its overview and summary slides
    after the slides of the sections before it (``slides: false`` adds none)."""
    title = _clean(op.get("title", "")) or "New section"
    seq = _sections_seq(deck, create=True)
    existing = [str(n.get("id")) for n in seq if isinstance(n, dict)]
    sid = unique_id(set(existing), str(op.get("id") or _slug(title)))
    after = op.get("after")
    if after is not None and str(after) not in existing:
        raise OpError(f"no section {after!r}")
    pos = existing.index(str(after)) + 1 if after is not None else len(seq)
    node = _cm({"id": sid, "title": title})
    node["points"] = CommentedSeq()
    seq.insert(pos, node)
    if op.get("slides") is False:
        return f"section {sid} added"
    anchor = _after_sections_before(deck, sid)
    slides = slides_list(deck)
    overview = _new_slide(deck, {"template": "overview", "section": sid}, f"{sid}-overview")
    slides.insert(anchor + 1, overview)
    summary = _new_slide(deck, {"template": "summary", "section": sid}, f"{sid}-summary")
    slides.insert(anchor + 2, summary)
    return f"p{anchor + 2} {overview['id']}: section {sid} added (with {overview['id']} and {summary['id']})"


def op_remove_section(deck, op):
    """Remove a section from ``sections`` and (unless ``slides: false``) every slide of it."""
    sid = str(op.get("section", ""))
    node = _section_node(deck, sid)
    seq = _sections_seq(deck)
    slides = slides_list(deck)
    doomed = [k for k, s in enumerate(slides) if isinstance(s, dict) and str(s.get("section")) == sid] if op.get("slides") is not False else []
    if doomed and len(doomed) == len(slides):
        raise OpError("that would remove every slide of the deck")
    for k in reversed(doomed):
        del slides[k]
    seq.remove(node)
    return f"section {sid} removed" + (f" with {len(doomed)} slide(s)" if doomed else "")


def op_add_point(deck, op):
    """A point of a section (weekly decks): {section, label, text?, id?, after?} and its point slide (``slide``: keys
    for it, e.g. body and figures; false for none), after the slides of the point ``after`` or of the section's last
    point, else after its overview, else before its summary."""
    sid = str(op.get("section", ""))
    section = _section_node(deck, sid)
    label = _clean(op.get("label", "")) or "New point"
    points = section.get("points")
    if not isinstance(points, list):
        points = CommentedSeq()
        section["points"] = points
    taken = {str(p.get("id")) for s in _sections_seq(deck) or [] if isinstance(s, dict)
             for p in (s.get("points") or []) if isinstance(p, dict)}
    pid = unique_id(taken, str(op.get("id") or _slug(label)))
    ids = [str(p.get("id")) for p in points if isinstance(p, dict)]
    after = op.get("after")
    if after is not None and str(after) not in ids:
        raise OpError(f"section {sid} has no point {after!r}")
    points.insert(ids.index(str(after)) + 1 if after is not None else len(points),
                  _point_node({"id": pid, "label": label, "text": _clean(op.get("text", ""))}))
    if op.get("slide") is False:
        return f"point {pid} added to section {sid}"
    extra = dict(op.get("slide") or {}) if isinstance(op.get("slide"), dict) else {}
    node = _new_slide(deck, {"template": "point", "section": sid, "point": pid, **extra}, f"{sid}-{pid}")
    k = ids.index(str(after)) + 1 if after is not None else len(ids)
    pos = _point_slot(deck, sid, ids[:k], ids[k:])
    slides_list(deck).insert(pos, node)
    return f"p{pos + 1} {node['id']}: point {pid} added to section {sid}"


def _point_slot(deck: Deck, sid: str, before: list, later: list) -> int:
    """Where a point's slides go in section ``sid``, between the points ``before`` and ``later`` of it: after the
    slides of the points before it, else after the overview, else before the later points' slides, else before the
    summary, else after the section's slides, else after the sections before it."""
    rows = _slide_rows(deck)
    mine = [k for k, r in enumerate(rows) if str(r.get("section")) == sid]
    previous = [k for k in mine if str(rows[k].get("point")) in set(before)]
    overviews = [k for k in mine if rows[k].get("template") == "overview"]
    following = [k for k in mine if str(rows[k].get("point")) in set(later)]
    summaries = [k for k in mine if rows[k].get("template") == "summary"]
    if previous:
        return max(previous) + 1
    if overviews:
        return max(overviews) + 1
    if following:
        return min(following)
    if summaries:
        return min(summaries)
    if mine:
        return max(mine) + 1
    return _after_sections_before(deck, sid) + 1


def op_set_body(deck, op):
    """A slide's own bullets as one text (a text box edited in the editor): {slide, lines: [{text, level?, step?, until?,
    from?}], expect?: [the texts seen]}.  ``from`` is the index of the line it was, whose other keys it keeps; a line
    without ``from`` is new; lines without text go, and so does ``body`` when none is left.  ``level`` (2: a
    sub-bullet) is for weekly decks."""
    sid = str(op.get("slide", ""))
    slide = slide_node(deck, sid)
    lines = op.get("lines")
    if not isinstance(lines, list):
        raise OpError("lines must be a list of {text, level?, step?, until?, from?}")
    if slide.get("body") is None and slide.get("template") in ("this-week", "overview") and deck.doc.get("kind") == "weekly":
        raise OpError(f"{sid} is drawn from the deck's sections: edit its lines one by one (or This week's)")
    old = _lines_list(slide, "body") if slide.get("body") is not None else CommentedSeq()
    if "expect" in op and op["expect"] is not None and [_text(x) for x in old] != [_text(x) for x in op["expect"]]:
        raise OpError(f"{sid}/body changed since you saw it; reload and try again")
    weekly = deck.doc.get("kind") == "weekly"
    out, used, kept, added = CommentedSeq(), set(), 0, 0
    for line in lines:
        line = line if isinstance(line, dict) else {"text": line}
        text = _lined(_clean(line.get("text", "")))
        if not text:
            continue
        k = line.get("from")
        node = old[k] if isinstance(k, int) and 0 <= k < len(old) and k not in used else None
        if node is not None:
            used.add(k)
            kept += 1
        else:
            added += 1
        item = node if isinstance(node, dict) else _cm({"text": text})
        item["text"] = text
        for key, value in (("level", line.get("level") if weekly else None), ("step", line.get("step")), ("until", line.get("until"))):
            if key not in line and node is not None:
                continue                                          # not sent: the line keeps its own
            default = (None, "") if key == "until" else (None, "", 1)    # step 1 and level 1 are the defaults
            if value in default:
                item.pop(key, None)
            else:
                item[key] = int(value)
        if list(item.keys()) == ["text"]:
            out.append(text)
        else:
            item.fa.set_flow_style()
            out.append(item)
    removed = len(old) - len(used)
    if not out:
        slide.pop("body", None)
    else:
        _set_ordered(slide, "body", out)
    parts = [f"{len(out)} bullet(s)"] + [f"{n} {w}" for n, w in ((added, "new"), (removed, "removed")) if n]
    return f"{_page(deck, sid)}: body -> " + ", ".join(parts)


def op_add_line(deck, op):
    """A bullet (a ``body`` line) on a slide: {slide, text, step?, level?, after?} (``after``: the index it follows;
    default: the end).  The summary names its element id, ``body.<k>``."""
    sid = str(op.get("slide", ""))
    slide = slide_node(deck, sid)
    text = _clean(op.get("text", "")) or "…"
    body = slide.get("body")
    if body is None:
        body = CommentedSeq()
        _set_ordered(slide, "body", body)
    elif not isinstance(body, list):
        body = _lines_list(slide, "body")
    item = {"text": text}
    if op.get("step") and int(op["step"]) > 1:
        item["step"] = int(op["step"])
    if op.get("level") and int(op["level"]) > 1:
        item["level"] = int(op["level"])
    after = op.get("after")
    k = len(body) if after is None else max(0, min(len(body), int(after) + 1))
    if len(item) == 1:
        body.insert(k, text)
    else:
        node = _cm(item)
        node.fa.set_flow_style()
        body.insert(k, node)
    return f"{_page(deck, sid)}: bullet body.{k} added ({_short(text, 40)})"


ITEM = re.compile(r"items\.([^.]+)(?:\.(.+))?")
OWN_CONTENT = ("body", "figure", "figures", "extras", "notes", "asides", "takeaway")


def _content_free(slide) -> bool:
    """A weekly slide with nothing of its own (no bullets, figures, extras or notes): what add_point's point slide and
    add_section's overview and summary start as, so going and coming with their point or section loses nothing."""
    return not (isinstance(slide, dict) and any(slide.get(k) for k in OWN_CONTENT))


def _drop(seq: CommentedSeq, node) -> None:
    """Remove ``node`` itself (two slides can be equal mappings)."""
    del seq[next(k for k, x in enumerate(seq) if x is node)]


def _slides_of(deck: Deck, section: str, point: str | None = None, templates=None) -> list:
    return [s for s in slides_list(deck) if isinstance(s, dict) and str(s.get("section")) == section
            and (point is None or str(s.get("point")) == point) and (templates is None or s.get("template") in templates)]


def _refuse_content(slides: list, what: str) -> None:
    full = [str(s.get("id")) for s in slides if not _content_free(s)]
    if full:
        raise OpError(f"{what} has slides with content ({', '.join(full)}): move or remove them first")


def _point_to_section(deck: Deck, sec: str, pt: str) -> str:
    """Point ``pt`` of section ``sec`` becomes a section after ``sec``; the points below it go with it."""
    seq = _sections_seq(deck)
    section = _section_node(deck, sec)
    points = section.get("points") if isinstance(section.get("points"), list) else CommentedSeq()
    ids = [str(p.get("id")) for p in points if isinstance(p, dict)]
    if pt not in ids:
        raise OpError(f"section {sec} has no point {pt!r}")
    k = ids.index(pt)
    point = points[k]
    label, text = _clean(point.get("label", "")), _clean(point.get("text", ""))
    if text and text != label:
        raise OpError(f"point {pt} has an Overview sentence ({_short(text, 40)}), which a section has no place for: "
                      "clear it first, or keep it a point")
    own = _slides_of(deck, sec, pt)
    _refuse_content(own, f"point {pt}")
    moving = list(points[k + 1:])
    moving_ids = {str(p.get("id")) for p in moving if isinstance(p, dict)}
    new = unique_id({str(n.get("id")) for n in seq if isinstance(n, dict)}, pt)
    del points[k:]
    node = _cm({"id": new, "title": label or "New section"})
    node["points"] = CommentedSeq(moving)
    seq.insert(next(i for i, x in enumerate(seq) if x is section) + 1, node)
    slides = slides_list(deck)
    for s in own:
        _drop(slides, s)
    carried = [s for s in slides if isinstance(s, dict) and str(s.get("section")) == sec and str(s.get("point")) in moving_ids]
    for s in carried:
        _drop(slides, s)
        s["section"] = new
    rows = _slide_rows(deck)
    anchor = max((i for i, r in enumerate(rows) if str(r.get("section")) == sec), default=None)
    if anchor is None:
        anchor = _after_sections_before(deck, new)
    overview = _new_slide(deck, {"template": "overview", "section": new}, f"{new}-overview")
    summary = _new_slide(deck, {"template": "summary", "section": new}, f"{new}-summary")
    for j, s in enumerate([overview, *carried, summary]):
        slides.insert(anchor + 1 + j, s)
    moved = f", {len(moving)} point(s) below it with it" if moving else ""
    return f"point {pt} -> section {new} (with {overview['id']} and {summary['id']}{moved}) => items.{new}"


def _section_to_point(deck: Deck, sec: str) -> str:
    """Section ``sec`` becomes the last point of the section before it; its points follow it there."""
    seq = _sections_seq(deck)
    section = _section_node(deck, sec)
    i = next(k for k, x in enumerate(seq) if x is section)
    if i == 0 or not isinstance(seq[i - 1], dict) or seq[i - 1].get("example"):
        raise OpError(f"section {sec} is the first one: there is no section before it to join")
    before = seq[i - 1]
    prev = str(before.get("id"))
    own = _slides_of(deck, sec, templates=("overview", "summary"))
    _refuse_content(own, f"section {sec}")
    taken = {str(p.get("id")) for s in seq if isinstance(s, dict) for p in (s.get("points") or []) if isinstance(p, dict)}
    pid = unique_id(taken, sec)
    if not isinstance(before.get("points"), list):
        before["points"] = CommentedSeq()
    before["points"].append(_point_node({"id": pid, "label": _clean(section.get("title", "")) or "New point"}))
    for p in section.get("points") or []:
        before["points"].append(p)
    del seq[i]
    slides = slides_list(deck)
    for s in own:
        _drop(slides, s)
    carried = _slides_of(deck, sec)
    for s in carried:
        _drop(slides, s)
        s["section"] = prev
    rows = _slide_rows(deck)
    mine = [k for k, r in enumerate(rows) if str(r.get("section")) == prev]
    summaries = [k for k in mine if rows[k].get("template") == "summary"]
    pos = min(summaries) if summaries else (max(mine) + 1 if mine else _after_sections_before(deck, prev) + 1)
    node = _new_slide(deck, {"template": "point", "section": prev, "point": pid}, f"{prev}-{pid}")
    for j, s in enumerate([node, *carried]):
        slides.insert(pos + j, s)
    moved = f", its {len(carried)} slide(s) with it" if carried else ""
    return f"section {sec} -> point {pid} of {prev} (with {node['id']}{moved}) => items.{prev}.{pid}"


def _remove_item(deck: Deck, sec: str, pt: str | None) -> str:
    """Delete on a This week line: a point (or a section without points) and its slides, when they hold nothing."""
    section = _section_node(deck, sec)
    if pt is None:
        if section.get("points"):
            raise OpError(f"section {sec} still has points: remove them first, or use remove_section")
        own = _slides_of(deck, sec)
        _refuse_content(own, f"section {sec}")
        slides = slides_list(deck)
        if len(own) == len(slides):
            raise OpError("that would remove every slide of the deck")
        for s in own:
            _drop(slides, s)
        _drop(_sections_seq(deck), section)
        return f"section {sec} removed" + (f" with {len(own)} empty slide(s)" if own else "")
    points = section.get("points") or []
    hit = [p for p in points if isinstance(p, dict) and str(p.get("id")) == pt]
    if not hit:
        raise OpError(f"section {sec} has no point {pt!r}")
    own = _slides_of(deck, sec, pt)
    _refuse_content(own, f"point {pt}")
    slides = slides_list(deck)
    for s in own:
        _drop(slides, s)
    _drop(points, hit[0])
    return f"point {pt} removed" + (f" with {len(own)} empty slide(s)" if own else "")


def _point_home(deck: Deck, pid: str) -> tuple[CommentedMap, CommentedSeq, int]:
    """(section node, its points list, the point's index) of point ``pid``."""
    for section in _sections_seq(deck) or []:
        points = section.get("points") if isinstance(section, dict) else None
        for k, p in enumerate(points if isinstance(points, list) else []):
            if isinstance(p, dict) and str(p.get("id")) == pid:
                return section, points, k
    raise OpError(f"no point {pid!r} in the deck's sections")


def _place_point(deck: Deck, pid: str, target: str, after: str | None) -> CommentedMap:
    """Point ``pid`` out of its section and into section ``target`` after its point ``after`` (None: first)."""
    section, points, k = _point_home(deck, pid)
    dest = _section_node(deck, target)
    if not isinstance(dest.get("points"), list):
        dest["points"] = CommentedSeq()
    if after is not None and str(after) == pid:
        raise OpError(f"point {pid} cannot go after itself")
    node = points[k]
    del points[k]
    ids = [str(p.get("id")) for p in dest["points"] if isinstance(p, dict)]
    if after is not None and str(after) not in ids:
        points.insert(k, node)
        raise OpError(f"section {target} has no point {after!r}")
    dest["points"].insert(ids.index(str(after)) + 1 if after is not None else 0, node)
    return section


def op_move_point(deck, op):
    """A point to another place on This week (weekly decks; Option-arrows or a drag in the editor): {point, section?
    (default: its own), after? (a point of that section; none: first)}.  Its slides move with it, in their order,
    to where add_point would put a slide of a point there, and take the section; the summary ends ``=> items.<s>.<p>``."""
    if deck.doc.get("kind") != "weekly":
        raise OpError("points are for weekly decks")
    pid = str(op.get("point", ""))
    old, _, _ = _point_home(deck, pid)
    target = str(op.get("section") or old.get("id"))
    after = op.get("after")
    after = None if after in (None, "") else str(after)
    source = str(old.get("id"))
    _place_point(deck, pid, target, after)
    slides = slides_list(deck)
    own = [s for s in slides if isinstance(s, dict) and str(s.get("point")) == pid and str(s.get("section")) == source]
    for s in own:
        _drop(slides, s)
        s["section"] = target
    ids = [str(p.get("id")) for p in _section_node(deck, target)["points"] if isinstance(p, dict)]
    k = ids.index(pid)
    pos = _point_slot(deck, target, ids[:k], ids[k + 1:])
    for j, s in enumerate(own):
        slides.insert(pos + j, s)
    where = f"after {after}" if after else "first"
    moved = f" with its {len(own)} slide(s) (p{pos + 1})" if own else ""
    return f"point {pid} -> section {target}, {where}{moved} => items.{target}.{pid}"


def op_move_section(deck, op):
    """A section to another place on This week (weekly decks): {section, after? (a section; none: first)}.  Its slides
    move with it as a block, after the slides of the sections now before it."""
    if deck.doc.get("kind") != "weekly":
        raise OpError("sections are for weekly decks")
    sid = str(op.get("section", ""))
    node = _section_node(deck, sid)
    seq = _sections_seq(deck)
    after = op.get("after")
    after = None if after in (None, "") else str(after)
    if after == sid:
        raise OpError(f"section {sid} cannot go after itself")
    _drop(seq, node)
    order = [str(n.get("id")) for n in seq if isinstance(n, dict)]
    if after is not None and after not in order:
        seq.insert(0, node)
        raise OpError(f"no section {after!r}")
    k = order.index(after) + 1 if after is not None else 0
    seq.insert(k, node)
    before, later = set(order[:k]), set(order[k:])
    slides = slides_list(deck)
    own = [s for s in slides if isinstance(s, dict) and str(s.get("section")) == sid]
    for s in own:
        _drop(slides, s)
    rows = _slide_rows(deck)
    prev = [i for i, r in enumerate(rows) if str(r.get("section")) in before]
    nxt = [i for i, r in enumerate(rows) if str(r.get("section")) in later]
    tops = [i for i, r in enumerate(rows) if r.get("template") in ("this-week", "last-week")]
    pos = max(prev) + 1 if prev else min(nxt) if nxt else max(tops) + 1 if tops else len(rows)
    for j, s in enumerate(own):
        slides.insert(pos + j, s)
    where = f"after {after}" if after else "first"
    moved = f" with its {len(own)} slide(s) (p{pos + 1})" if own else ""
    return f"section {sid} -> {where}{moved} => items.{sid}"


def _follow_slide(deck: Deck, node, group: list) -> str:
    """After move_slide on a weekly deck: a point slide takes its point to where it now is, into the section of the
    slides around it (the slide before it, unless that is a summary; else the slide after it, unless that is an
    overview; between two sections it keeps its own) and after the point whose slides come before it there.  When the
    point moves, its other slides (``group``: the point's slides before the move, in order) gather around this one."""
    sections = {str(n.get("id")): n for n in _sections_seq(deck) or [] if isinstance(n, dict)}
    pid, source = str(node.get("point")), str(node.get("section"))
    if node.get("point") is None or source not in sections:
        return ""
    try:
        home, points, at = _point_home(deck, pid)
    except OpError:
        return ""
    if str(home.get("id")) != source:
        return ""
    slides = slides_list(deck)
    k = next(i for i, x in enumerate(slides) if x is node)
    known = lambda x: isinstance(x, dict) and x.get("section") is not None and str(x.get("section")) in sections   # noqa: E731
    prev = next((x for x in reversed(slides[:k]) if known(x)), None)
    nxt = next((x for x in slides[k + 1:] if known(x)), None)
    if prev is not None and prev.get("template") != "summary":
        target = str(prev.get("section"))
    elif nxt is not None and nxt.get("template") != "overview":
        target = str(nxt.get("section"))
    else:
        return ""
    ids = [str(p.get("id")) for p in sections[target].get("points") or [] if isinstance(p, dict)]
    after = None
    for x in reversed(slides[:k]):
        if not known(x) or str(x.get("point")) == pid:
            continue
        if str(x.get("section")) != target or x.get("template") == "overview":
            break
        if x.get("point") is not None and str(x.get("point")) in ids:
            after = str(x.get("point"))
            break
    current = str(points[at - 1].get("id")) if at > 0 and isinstance(points[at - 1], dict) else None
    if target == source and after == current:
        return ""
    _place_point(deck, pid, target, after)
    others = [s for s in group if s is not node]
    for s in others:
        _drop(slides, s)
    for s in group:
        s["section"] = target
    rank = next(i for i, s in enumerate(group) if s is node)
    k = next(i for i, x in enumerate(slides) if x is node)
    for j, s in enumerate(group[:rank]):
        slides.insert(k + j, s)
    k += rank
    for j, s in enumerate(group[rank + 1:]):
        slides.insert(k + 1 + j, s)
    where = f"after {after}" if after else "first"
    moved = f", its {len(others)} other slide(s) with it" if others else ""
    return f"; point {pid} -> section {target}, {where}{moved}"


def _label(point) -> str:
    return _clean(point.get("label", "")) if isinstance(point, dict) else ""


def _absorb(deck: Deck, into: str, gone: str) -> None:
    """Point ``gone`` merges into point ``into`` (weekly decks): its slides take ``into``, it leaves its section, and
    its Overview sentence, when ``into`` has another, follows ``into``'s."""
    keep, _, _ = _point_home(deck, into)
    home, points, k = _point_home(deck, gone)
    target = next(p for p in keep["points"] if isinstance(p, dict) and str(p.get("id")) == into)
    text, other = _clean(target.get("text", "")), _clean(points[k].get("text", ""))
    if other and other != text:
        target["text"] = f"{text} {other}" if text else other
    for s in slides_list(deck):
        if isinstance(s, dict) and str(s.get("point")) == gone and str(s.get("section")) == str(home.get("id")):
            s["point"] = into
            s["section"] = keep.get("id")
    del points[k]


def _merge_same_label(deck: Deck, sec: str, pid: str) -> str:
    """After a point is renamed on This week: when the point before or after it in its section has the same label,
    the two are one point (the later one merges into the earlier)."""
    points = _section_node(deck, sec).get("points") or []
    ids = [str(p.get("id")) for p in points if isinstance(p, dict)]
    if pid not in ids:
        return ""
    k = ids.index(pid)
    out = []
    if k + 1 < len(ids) and _label(points[k + 1]) == _label(points[k]):
        out.append(ids[k + 1])
        _absorb(deck, pid, ids[k + 1])
    if k > 0 and _label(points[k - 1]) == _label(points[k]):
        out.append(pid)
        _absorb(deck, ids[k - 1], pid)
        pid = ids[k - 1]
    return f"; merged with the point beside it ({', '.join(out)} -> {pid})" if out else ""


def _point_subtitle(deck: Deck, t: Target, text: str) -> str | None:
    """A point slide's subtitle edited on the slide (weekly decks) changes that slide only: empty, the slide shows
    none (``subtitle: ""``; it stays in its point); else the slide joins the point beside it when that has this label
    (merged on This week), or becomes a point of its own after or before its old point's other slides (split in two
    when it was in the middle), and a point's only slide renames it.  None when ``t`` is not such a subtitle."""
    slide = t.slide
    if t.eid != "subtitle" or deck.doc.get("kind") != "weekly" or slide.get("template") != "point" or slide.get("point") is None:
        return None
    pid, sec = str(slide.get("point")), str(slide.get("section"))
    try:
        home, points, at = _point_home(deck, pid)
    except OpError:
        return None
    if str(home.get("id")) != sec:
        return None
    if not text:
        _set_ordered(slide, "subtitle", "")
        return "subtitle removed from this slide (it stays in its point; type one in again to bring it back)"
    slide.pop("subtitle", None)
    point = points[at]
    if _label(point) == text:
        return f"subtitle -> {_short(text)}"
    slides = slides_list(deck)
    mine = [s for s in slides if isinstance(s, dict) and s.get("template") == "point" and str(s.get("section")) == sec
            and s.get("point") is not None]
    j = next(i for i, s in enumerate(mine) if s is slide)
    run = [s for s in mine if str(s.get("point")) == pid]
    k = next(i for i, s in enumerate(run) if s is slide)
    labels = {str(p.get("id")): _label(p) for p in points if isinstance(p, dict)}
    before = str(mine[j - 1].get("point")) if j > 0 and k == 0 else None
    after = str(mine[j + 1].get("point")) if j + 1 < len(mine) and k == len(run) - 1 else None
    join = before if before and before != pid and labels.get(before) == text else None
    join = join or (after if after and after != pid and labels.get(after) == text else None)
    if join:
        slide["point"] = join
        out = f"subtitle -> {_short(text)}: this slide joins point {join}"
        if len(run) == 1:
            _absorb(deck, join, pid)
            out += f" (point {pid} merged into it)"
        if join == before and after and after not in (pid, join) and labels.get(after) == text:
            _absorb(deck, join, after)
            out += f" (and point {after} after it)"
        return out
    if len(run) == 1:
        point["label"] = text
        return f"subtitle -> {_short(text)} (point {pid} renamed: this was its only slide)"
    taken = {str(p.get("id")) for s in _sections_seq(deck) or [] if isinstance(s, dict)
             for p in (s.get("points") or []) if isinstance(p, dict)}
    new = unique_id(taken, _slug(text))
    points.insert(at if k == 0 else at + 1, _point_node({"id": new, "label": text}))
    slide["point"] = new
    if 0 < k < len(run) - 1:                                  # in the middle: the slides after it keep the old label
        rest = unique_id(taken | {new}, pid)
        points.insert(at + 2, _point_node({"id": rest, "label": _label(point)}))
        for s in run[k + 1:]:
            s["point"] = rest
        return f"subtitle -> {_short(text)}: this slide is a new point {new}; point {pid} split around it ({rest} after)"
    return f"subtitle -> {_short(text)}: this slide is a new point {new} {'before' if k == 0 else 'after'} point {pid}"


def op_set_level(deck, op):
    """A bullet one level in or out (weekly decks; Tab and Shift-Tab in the editor): {at, level: 1 | 2, expect?}.
    A body line gets ``level: 2`` (a sub-bullet) or loses it.  On This week the bullets are the deck's sections: a
    point taken out to level 1 becomes a section after its own (the points below it go with it); a section taken in
    to level 2 becomes the last point of the section before it (its points follow).  Their empty point, overview and
    summary slides go and come with them; slides with content refuse.  The summary ends ``=> <new element id>``."""
    t = Target(deck, str(op.get("at", "")))
    if deck.doc.get("kind") != "weekly":
        raise OpError("bullet levels are for weekly decks")
    try:
        level = int(op.get("level"))
    except (TypeError, ValueError):
        raise OpError("level must be 1 or 2") from None
    if level not in (1, 2):
        raise OpError("level must be 1 or 2 (a bullet or a sub-bullet)")
    if op.get("expect") is not None:
        _expect(t.get_text(), op.get("expect"), f"{t.sid}/{t.eid}")
    m = ITEM.fullmatch(t.eid)
    if t.extra() is None and t.slide.get("template") == "this-week" and m:
        sec, pt = m.group(1), m.group(2)
        if (pt is None) == (level == 1):
            return f"{_page(deck, t.sid)}: {t.eid} is at level {level} already => {t.eid}"
        return f"{_page(deck, t.sid)}: " + (_point_to_section(deck, sec, pt) if level == 1 else _section_to_point(deck, sec))
    k = t.indexed("body")
    if k is None or t.deck_text() is not None:
        raise OpError(f"{t.sid}/{t.eid} is not a bullet of its own (bullets drawn from the sections move on This week)")
    lines = _lines_list(t.slide, "body")
    if k >= len(lines):
        raise OpError(f"{t.sid} has no {t.eid}")
    if level == 2:
        t.step_holder()["level"] = 2
    elif isinstance(lines[k], dict):
        lines[k].pop("level", None)
        if list(lines[k].keys()) == ["text"]:
            lines[k] = str(lines[k]["text"])
    return f"{_page(deck, t.sid)}: {t.eid} at level {level} => {t.eid}"


OPS = {
    "set_deco": op_set_deco, "reorder_element": op_reorder_element, "set_background": op_set_background,
    "set_text": op_set_text, "set_html": op_set_html, "set_box": op_set_box, "set_points": op_set_points, "reset_box": op_reset_box, "set_style": op_set_style,
    "set_step": op_set_step, "set_notes": op_set_notes, "set_takeaway": op_set_takeaway, "set_cite": op_set_cite,
    "set_figure": op_set_figure, "set_recipe": op_set_recipe, "add_figure": op_add_figure, "add_element": op_add_element,
    "remove_element": op_remove_element, "set_template": op_set_template, "set_focus": op_set_focus,
    "set_agenda": op_set_agenda, "set_meta": op_set_meta, "set_theme": op_set_theme, "set_hidden": op_set_hidden, "add_slide": op_add_slide,
    "duplicate_slide": op_duplicate_slide, "remove_slide": op_remove_slide, "move_slide": op_move_slide,
    "insert_section_slide": op_insert_section_slide, "sync_agenda_layout": op_sync_agenda_layout,
    "ensure_section_slides": op_ensure_section_slides, "demote_to_notes": op_demote_to_notes,
    "promote_to_takeaway": op_promote_to_takeaway, "spill_to_appendix": op_spill_to_appendix, "split_steps": op_split_steps,
    "set_sections": op_set_sections, "add_section": op_add_section, "remove_section": op_remove_section,
    "add_point": op_add_point, "add_line": op_add_line, "set_level": op_set_level, "move_point": op_move_point, "set_body": op_set_body,
    "move_section": op_move_section, "dismiss_lint": op_dismiss_lint, "restore_lint": op_restore_lint,
}
