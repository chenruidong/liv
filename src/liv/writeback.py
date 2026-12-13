"""``liv build DECK --keep-edits``: carry the edits made in the editor into the deck's source, then build.

A deck with a ``deck.py`` is generated, so an edit of deck.yaml stops the next build.  When ``deck.py`` names the file
that holds the slides it does not compute (a comment on one of its first five lines: ``# fixed: slides.json``, a JSON
file in deck.yaml's own format, as ``build --init`` writes it), the edits can be written there:

1. The edits are the differences, value by value, between the last build (``.liv/build/last.yaml``) and
   deck.yaml as it is (:func:`edits`): a changed value, a key added or removed, an element or a slide added or
   removed, the slides in another order.  Applied to the last build they give deck.yaml back, or nothing is done.
2. The deck wanted is what ``deck.py`` prints now, on the source as it is, with those edits applied to it.  An edit of
   a value the source itself changed since the last build is a conflict (unless the source already holds the edit);
   another value of the same element is not.
3. Each edit is written to the same place in the fixed file, with the last-built value as its ``expect``: a place the
   fixed file does not hold, or holds with another value, is one ``deck.py`` computes or makes.
4. All the edits or none.  The fixed file is rewritten in its own layout (only the edited values change in it), then
   ``deck.py`` is run on it: it must print exactly the deck wanted.  If it does not, the fixed file is put back.
5. deck.yaml is written from what ``deck.py`` printed, through ``Deck.save()`` against the text the edits were read
   from: an edit that landed meanwhile was in no list anyone saw, so the fixed file is taken back and the keep is
   refused.

Whatever stops it, the folder is left either as it was (the edited deck.yaml, the source and the stamp untouched) or
as the built deck with the changed source, what was replaced kept under ``.liv/build/<time>/``.  It is not a
merge of two decks: every edit names one place and what was there, and anything else is refused by slide and element.
"""
from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass
from pathlib import Path

from . import figs, yamlio
from .build import (SOURCE, STATE, LAST, BuildError, _canon, _current, _jsonable, _last, _pending_pictures, _remember, _show,
                    digest, fits, run_source, stamp_of, stamped, to_text)
from .model import Deck, DeckChanged, DeckError, deck_lock

FIXED_LINE = re.compile(r"^#\s*fixed:\s*(\S.*?)\s*$")
SLIDES = (("key", "slides"),)
ELEMENT_LISTS = ("extras", "figures")       # the lists of a slide whose items are its elements
_MISSING = object()


def _key(value) -> str:
    """A value as one string, equal exactly when the stamp's hash would read the two values as the same."""
    return json.dumps(_canon(value), sort_keys=True, ensure_ascii=False)


def _body(document: dict) -> dict:
    """The document without ``meta.built`` (and without a ``meta`` left empty): what the stamp covers."""
    out = copy.deepcopy(document)
    meta = out.get("meta")
    if isinstance(meta, dict):
        meta.pop("built", None)
        if not meta:
            out.pop("meta")
    return out


# ------------------------------------------------------------------------------------------------- the edits ---
@dataclass
class Edit:
    """One difference between two deck documents.  ``path`` is a tuple of steps, each ("key", name), ("id", ident)
    for the item of a list that has that id, or ("index", n); ``op`` is ``set``, ``add`` / ``remove`` (a key of a
    mapping), ``insert`` / ``delete`` (an item with an id, of a list) or ``order`` (the ids of a list in another
    order).  ``old`` is what the base holds there (the edit's ``expect``), ``new`` what the edited deck holds."""
    path: tuple
    op: str
    old: object = _MISSING
    new: object = _MISSING
    before: tuple = ()                      # insert: the ids before it in the edited deck's list, nearest last


def _ids(items) -> list | None:
    """The ids of a list whose items all have one of their own; None for any other list."""
    out = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
            return None
        out.append(item["id"])
    return out if len(set(out)) == len(out) else None


def _numbers(items) -> bool:
    return all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in items)


def edits(base: dict, now: dict) -> list[Edit]:
    """What ``now`` differs from ``base`` in, as edits that give ``now`` when applied to ``base`` in this order
    (``meta.built`` is not compared).  Mappings are compared key by key; a list whose items all have ids, item by item
    under its id; another list item by item when it kept its length; a box (a list of numbers), and a list that
    changed its length, as one value."""
    out: list[Edit] = []
    _diff(_body(base), _body(now), (), out)
    return out


def _diff(a, b, path: tuple, out: list) -> None:
    if isinstance(a, dict) and isinstance(b, dict):
        for key in b:
            if key in a:
                _diff(a[key], b[key], path + (("key", key),), out)
            else:
                out.append(Edit(path + (("key", key),), "add", new=b[key]))
        out += [Edit(path + (("key", key),), "remove", old=a[key]) for key in a if key not in b]
        return
    if isinstance(a, list) and isinstance(b, list):
        ia, ib = _ids(a), _ids(b)
        if ia is not None and ib is not None and (ia or ib):
            out += [Edit(path + (("id", i),), "insert", new=b[k], before=tuple(ib[:k])) for k, i in enumerate(ib) if i not in ia]
            out += [Edit(path + (("id", i),), "delete", old=a[k]) for k, i in enumerate(ia) if i not in ib]
            if [i for i in ia if i in ib] != [i for i in ib if i in ia]:
                out.append(Edit(path, "order", old=tuple(ia), new=tuple(ib)))
            for k, i in enumerate(ib):
                if i in ia:
                    _diff(a[ia.index(i)], b[k], path + (("id", i),), out)
            return
        if len(a) == len(b) and not (_numbers(a) and _numbers(b)):
            for k in range(len(a)):
                _diff(a[k], b[k], path + (("index", k),), out)
            return
    if _key(a) != _key(b):
        out.append(Edit(path, "set", old=a, new=b))


class _NotThere(Exception):
    def __init__(self, depth: int):
        self.depth = depth                  # how many steps of the path did lead somewhere


def _step(container, step):
    kind, name = step
    if kind == "key" and isinstance(container, dict) and name in container:
        return container[name]
    if kind == "id" and isinstance(container, list):
        for item in container:
            if isinstance(item, dict) and item.get("id") == name:
                return item
    if kind == "index" and isinstance(container, list) and 0 <= name < len(container):
        return container[name]
    raise KeyError(name)


def _get(doc, path: tuple):
    for depth, step in enumerate(path):
        try:
            doc = _step(doc, step)
        except KeyError:
            raise _NotThere(depth) from None
    return doc


def apply(doc, edit: Edit) -> tuple[str, object]:
    """Apply one edit to ``doc`` in place if the value it replaces is there (its ``expect``).  Returns (status,
    found): ``ok``; ``already`` (``doc`` holds what the edit makes); ``mismatch`` (something else is there:
    ``found``, or nothing); ``missing`` (the place the edit is in does not exist: ``found`` is how many steps of its
    path did)."""
    path, op = edit.path, edit.op
    try:
        if op == "order":
            items = _get(doc, path)
            ids = _ids(items) if isinstance(items, list) else None
            if ids is None:
                return "mismatch", items
            if ids == list(edit.new):
                return "already", ids
            if sorted(ids) != sorted(edit.new) or [i for i in ids if i in edit.old] != [i for i in edit.old if i in ids]:
                return "mismatch", ids
            by_id = dict(zip(ids, list(items)))
            items[:] = [by_id[i] for i in edit.new]
            return "ok", None
        parent, (kind, name) = _get(doc, path[:-1]), path[-1]
        if op in ("insert", "delete"):
            ids = _ids(parent) if isinstance(parent, list) else None
            if ids is None:
                return "mismatch", parent
            if op == "delete":
                if name not in ids:
                    return "already", None
                if _key(parent[ids.index(name)]) != _key(edit.old):
                    return "mismatch", parent[ids.index(name)]
                del parent[ids.index(name)]
                return "ok", None
            if name in ids:
                found = parent[ids.index(name)]
                return ("already" if _key(found) == _key(edit.new) else "mismatch"), found
            at = next((ids.index(i) + 1 for i in reversed(edit.before) if i in ids), 0)
            parent.insert(at, copy.deepcopy(_jsonable(edit.new)))
            return "ok", None
        try:
            found = _step(parent, path[-1])
        except KeyError:
            found = _MISSING
        if op == "remove":
            if found is _MISSING:
                return "already", None
            if _key(found) != _key(edit.old):
                return "mismatch", found
            del parent[name]
            return "ok", None
        if found is not _MISSING and _key(found) == _key(edit.new):
            return "already", found
        if op == "add":
            if found is not _MISSING or not isinstance(parent, dict):
                return "mismatch", found
        elif found is _MISSING or _key(found) != _key(edit.old):
            return "mismatch", found
        parent[name] = copy.deepcopy(_jsonable(edit.new))
        return "ok", None
    except _NotThere as gone:
        return "missing", gone.depth


def _holds(doc, edit: Edit) -> tuple[bool, object]:
    """Whether ``doc`` shows the edit's result, and what it holds there."""
    try:
        found = _get(doc, edit.path)
    except _NotThere:
        return edit.op in ("remove", "delete"), _MISSING
    if edit.op in ("remove", "delete"):
        return False, found
    if edit.op == "order":
        return (_ids(found) if isinstance(found, list) else None) == list(edit.new), found
    return _key(found) == _key(edit.new), found


def unsupported(edit: Edit) -> str | None:
    """None for a kind of edit the write-back carries; else what it is, for the refusal.  Carried: a changed value, a
    key added or removed (notes where there were none, a box pinned or reset), an element added to or removed from a
    slide (``extras``, ``figures``), a slide added or removed, the slides in another order."""
    path, op = edit.path, edit.op
    if op in ("set", "add", "remove"):
        return None
    if op == "order":
        return None if path == SLIDES else f"another order of the items of {_plain_path(path)}"
    if path[:-1] == SLIDES:
        return None
    if len(path) == 4 and path[:1] == SLIDES and path[1][0] == "id" and path[2] in tuple(("key", k) for k in ELEMENT_LISTS):
        return None
    return f"an item {'added to' if op == 'insert' else 'removed from'} {_plain_path(path[:-1])}"


def _plain_path(path: tuple) -> str:
    return ".".join(str(name) for _, name in path) or "the deck"


def _address(path: tuple, pages: dict) -> tuple[str, str]:
    """(where, what) of a path, as a build's refusal names a slide and its element: ``p3 intro/text1`` and ``text``."""
    if path[:1] != SLIDES:
        return _plain_path(path), ""
    if len(path) == 1:
        return "slides", ""
    sid = path[1][1]
    head = f"p{pages[sid]} {sid}" if sid in pages else str(sid)
    rest = path[2:]
    if not rest:
        return head, ""
    first = rest[0][1]
    if first in ELEMENT_LISTS and len(rest) >= 2 and rest[1][0] == "id":
        return f"{head}/{rest[1][1]}", ".".join(str(name) for _, name in rest[2:])
    if first in ("boxes", "styles") and len(rest) >= 2:
        return f"{head}/{rest[1][1]}", ".".join(["box" if first == "boxes" else "style", *(str(name) for _, name in rest[2:])])
    return f"{head}/{'.'.join(str(name) for _, name in rest)}", ""


def describe(edit: Edit, pages: dict, twins: dict | None = None) -> str:
    """One line for an edit, the same wherever an edit is listed (a build's refusal, what --keep-edits wrote or could
    not): ``p2 result/title: 'old' -> 'new'``, ``p1 cover/who: box [..] -> [..]``, ``p3 mine: slide added``.  ``twins``
    (from :func:`_twins`) says of a slide added and one removed that they are one slide under two ids."""
    where, what = _address(edit.path, pages)
    what = f"{what} " if what else ""
    if edit.op == "order":
        return ("the slides are in another order: " if edit.path == SLIDES else f"{where}: another order: ") + ", ".join(edit.new)
    if edit.op in ("insert", "delete"):
        word = "added" if edit.op == "insert" else "removed"
        if edit.path[:-1] != SLIDES:
            return f"{where}: {word}"
        twin = (twins or {}).get((edit.op, edit.path[-1][1]))
        hint = "" if twin is None else f" (it is {twin} under another id)" if edit.op == "insert" else f" (it is {twin} now)"
        return f"{where}: slide {word}{hint}"
    old, new = _show_pair(edit.old, edit.new) if edit.op == "set" else (_show(edit.old), _show(edit.new))
    return f"{where}: {what}{'nothing' if edit.op == 'add' else old} -> {'nothing' if edit.op == 'remove' else new}"


def _show_pair(old, new, n: int = 60) -> tuple[str, str]:
    """Two values for one line.  Two long texts that begin alike are shown from where they part (a few words before),
    and two long lists from the first item that differs, so that the line shows the edit."""
    if isinstance(old, str) and isinstance(new, str) and max(len(old), len(new)) > n - 4:
        same = next((k for k, (a, b) in enumerate(zip(old, new)) if a != b), min(len(old), len(new)))
        if same > 24:
            start = max(old.rfind(" ", 0, same - 16) + 1, 0)
            return _show("…" + old[start:], n), _show("…" + new[start:], n)
    if isinstance(old, list) and isinstance(new, list) and _show(old, n) == _show(new, n):
        same = next((k for k, (a, b) in enumerate(zip(old, new)) if _key(a) != _key(b)), min(len(old), len(new)))
        rest = lambda items: "[…" + "".join(", " + json.dumps(_canon(v), ensure_ascii=False) for v in items[same:]) + "]"   # noqa: E731
        return _clip(rest(old), n), _clip(rest(new), n)
    return _show(old, n), _show(new, n)


def _clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


def _twins(found: list) -> dict:
    """{(op, id): the other id} for a slide added and a slide removed that are the same but for their id."""
    body = lambda slide: _key({k: v for k, v in slide.items() if k != "id"}) if isinstance(slide, dict) else None   # noqa: E731
    added = [e for e in found if e.op == "insert" and e.path[:-1] == SLIDES]
    removed = [e for e in found if e.op == "delete" and e.path[:-1] == SLIDES]
    out: dict = {}
    for new in added:
        old = next((e for e in removed if ("delete", e.path[-1][1]) not in out and body(e.old) == body(new.new)), None)
        if old is not None:
            out[("insert", new.path[-1][1])], out[("delete", old.path[-1][1])] = old.path[-1][1], new.path[-1][1]
    return out


def lines(found: list, now: dict) -> list[str]:
    """One line per edit of ``found`` (from :func:`edits`), with the page numbers of the deck ``now``."""
    pages = {str(s.get("id")): k + 1 for k, s in enumerate(now.get("slides") or []) if isinstance(s, dict)}
    twins = _twins(found)
    return [describe(edit, pages, twins) for edit in found]


def listed(base: dict, now: dict) -> list[str]:
    """Where the deck document ``now`` differs from ``base``, one line per edit, none left out (``meta.built`` is not
    compared).  A build's refusal and --keep-edits both list edits through this."""
    return lines(edits(base, now), now)


def _conflict(mine: Edit, theirs: Edit) -> bool:
    """True when the source's change ``theirs`` is of the value ``mine`` edits, or one of the two holds the other (a
    slide the source removed and an edit inside it).  Another value of the same element is no conflict: a box moved
    in the editor and a text the source changed are both kept."""
    if mine.op == "order" or theirs.op == "order":
        order, other = (mine, theirs) if mine.op == "order" else (theirs, mine)
        return (other.op == "order" and other.path == order.path) or (other.op in ("insert", "delete") and other.path[:-1] == order.path)
    n = min(len(mine.path), len(theirs.path))
    return mine.path[:n] == theirs.path[:n]


def _same_edit(a: Edit, b: Edit) -> bool:
    return a.path == b.path and a.op == b.op and (a.new is _MISSING) == (b.new is _MISSING) \
        and (a.new is _MISSING or _key(a.new) == _key(b.new))


# ------------------------------------------------------------------------------------ the fixed file's layout ---
class _Node:
    __slots__ = ("kind", "start", "end", "data", "members", "items")


def _parse(text: str) -> _Node:
    """The JSON value of ``text`` as a tree that remembers where every value and every key begins and ends."""
    decoder, n = json.JSONDecoder(), len(text)

    def skip(i: int) -> int:
        while i < n and text[i] in " \t\r\n":
            i += 1
        return i

    def value(i: int) -> _Node:
        node = _Node()
        node.start, node.members, node.items = i, None, None
        if text[i] == "{":
            node.kind, node.members, node.data = "object", [], {}
            j = skip(i + 1)
            while text[j] != "}":
                key, end = decoder.raw_decode(text, j)
                colon = skip(end)
                if not isinstance(key, str) or text[colon] != ":":
                    raise ValueError("not a JSON object")
                child = value(skip(colon + 1))
                node.members.append((key, j, child))
                node.data[key] = child.data
                j = skip(child.end)
                if text[j] == ",":
                    j = skip(j + 1)
                elif text[j] != "}":
                    raise ValueError("not a JSON object")
            node.end = j + 1
        elif text[i] == "[":
            node.kind, node.items, node.data = "array", [], []
            j = skip(i + 1)
            while text[j] != "]":
                child = value(j)
                node.items.append(child)
                node.data.append(child.data)
                j = skip(child.end)
                if text[j] == ",":
                    j = skip(j + 1)
                elif text[j] != "]":
                    raise ValueError("not a JSON array")
            node.end = j + 1
        else:
            node.kind = "scalar"
            node.data, node.end = decoder.raw_decode(text, i)
        return node

    try:
        root = value(skip(1 if text.startswith("﻿") else 0))
        if skip(root.end) != n:
            raise ValueError("text after the JSON value")
    except IndexError:
        raise ValueError("the JSON text ends early") from None
    return root


@dataclass
class _Style:
    unit: str = " "                         # one level of indentation
    compact: bool = True                    # a mapping or list of plain values sits on one line while it fits
    newline: str = "\n"
    ascii: bool = False                     # non-ASCII characters are written as \\uXXXX
    width: int = 110


def _style(text: str, root: _Node) -> _Style:
    style = _Style(newline="\r\n" if "\r\n" in text else "\n", ascii=text.isascii() and "\\u" in text)
    first = root.members[0][1] if root.members else root.items[0].start if root.items else None
    if first is not None and "\n" in text[root.start:first]:
        head = text[root.start:first]
        style.unit = head[head.rindex("\n") + 1:] or " "

    def one_line(node: _Node) -> bool:
        children = [child for _, _, child in node.members] if node.members else list(node.items or [])
        if children and node is not root and "\n" not in text[node.start:node.end]:
            return True
        return any(one_line(child) for child in children)

    nested = any(child.kind != "scalar" and (child.members or child.items)
                 for child in ([c for _, _, c in root.members] if root.members else list(root.items or [])))
    style.compact = one_line(root) or not nested
    return style


def _flat(value, style: _Style) -> str:
    return json.dumps(_canon(value), ensure_ascii=style.ascii)


def _format(value, style: _Style, indent: str) -> str:
    """A new value in the file's own layout, for a line that is indented by ``indent``."""
    flat = _flat(value, style)
    if not isinstance(value, (dict, list)) or not value:
        return flat
    items = list(value.values()) if isinstance(value, dict) else value
    if style.compact and all(not isinstance(v, (dict, list)) for v in items) and len(flat) + len(indent) <= style.width:
        return flat
    inner = indent + style.unit
    if isinstance(value, dict):
        lines = [f"{inner}{json.dumps(str(k), ensure_ascii=style.ascii)}: {_format(v, style, inner)}" for k, v in value.items()]
    else:
        lines = [f"{inner}{_format(v, style, inner)}" for v in value]
    return ("{" if isinstance(value, dict) else "[") + style.newline + ("," + style.newline).join(lines) + style.newline + indent \
        + ("}" if isinstance(value, dict) else "]")


def _render(text: str, node: _Node, new, style: _Style, indent: str) -> str:
    """The text of ``node`` holding ``new``: its own text wherever the value is the same, so only what changed is
    written anew."""
    if _key(node.data) == _key(new):
        return text[node.start:node.end]
    if node.kind == "object" and isinstance(new, dict) and node.members and len(node.members) == len(node.data):
        had = [key for key, _, _ in node.members]
        wanted = [(key, new[key]) for key in had if key in new] + [(key, new[key]) for key in new if key not in node.data]
        label = lambda key: json.dumps(str(key), ensure_ascii=style.ascii) + ": "                # noqa: E731
        return _join(text, node, node.members, wanted, style, indent, label)
    if node.kind == "array" and isinstance(new, list) and node.items:
        old_ids, new_ids = _ids(node.data), _ids(new)
        if old_ids is not None and new_ids is not None:
            had = [(ident, item.start, item) for ident, item in zip(old_ids, node.items)]
            return _join(text, node, had, list(zip(new_ids, new)), style, indent, lambda ident: "")
        if len(new) == len(node.items):
            had = [(k, item.start, item) for k, item in enumerate(node.items)]
            return _join(text, node, had, list(enumerate(new)), style, indent, lambda k: "")
    return _format(new, style, indent)


def _join(text: str, node: _Node, had: list, wanted: list, style: _Style, indent: str, label) -> str:
    """A mapping or a list from its members: ``had`` as they stand in the text ((name, start, value node)), ``wanted``
    in the order to write ((name, value)).  A member that stays keeps its text and the separator after it."""
    if not wanted:
        return text[node.start] + text[node.end - 1]
    head, tail = text[node.start:had[0][1]], text[had[-1][2].end:node.end]
    multi = "\n" in head
    inner = head[head.rindex("\n") + 1:] if multi else indent
    seps = [text[had[k][2].end:had[k + 1][1]] for k in range(len(had) - 1)]
    default = seps[0] if seps else ("," + style.newline + inner if multi else ", ")
    position = {name: k for k, (name, _, _) in enumerate(had)}
    pieces, prev = [], None
    for name, value in wanted:
        k = position.get(name)
        if k is None:
            piece = label(name) + (_format(value, style, inner) if multi else _flat(value, style))
        else:
            _, start, child = had[k]
            piece = text[start:child.start] + _render(text, child, value, style, inner if multi else indent)
        if pieces:
            pieces.append(seps[prev] if prev is not None and k == prev + 1 else default)
        pieces.append(piece)
        prev = k
    return head + "".join(pieces) + tail


def update_text(text: str, data) -> str:
    """``text`` (JSON) rewritten to hold ``data``, in its own layout: every value that stays keeps its characters, its
    indent, its place among the keys and its line ending, and a new value is written the way the file writes such a
    value.  Raises ValueError when ``text`` is not JSON or the result would not read back as ``data``."""
    root = _parse(text)
    out = text[:root.start] + _render(text, root, data, _style(text, root), "") + text[root.end:]
    if _key(json.loads(out[1:] if out.startswith("\ufeff") else out)) != _key(data):
        raise ValueError("the rewritten text would not read back as the data wanted")
    return out


# ------------------------------------------------------------------------------------------- the fixed file ---
def fixed_name(deck_dir: Path) -> str | None:
    """The file ``deck.py`` names as the fixed part of its slides (``# fixed: NAME`` on one of its first five
    lines); None when it names none."""
    try:
        with open(Path(deck_dir) / SOURCE, encoding="utf-8") as fh:
            for _, line in zip(range(5), fh):
                m = FIXED_LINE.match(line)
                if m:
                    return m.group(1)
    except OSError:
        pass
    return None


def fixed_file(deck_dir: Path) -> Path:
    """The fixed file of the deck, as a path that may be written; BuildError (the refusal's text) when ``deck.py``
    names none, or one that is not a JSON file of this deck folder."""
    deck_dir = Path(deck_dir).resolve()
    name = fixed_name(deck_dir)
    if name is None:
        raise BuildError(f"{SOURCE} does not say which file holds the slides it does not compute, so --keep-edits has nowhere "
                         f"to write. Name that file in a comment on one of the first five lines of {SOURCE}, `# fixed: slides.json` "
                         f"(a JSON file in deck.yaml's format that {SOURCE} reads and prints), and build with --keep-edits again.")
    path = (deck_dir / name).resolve()
    if deck_dir not in path.parents:
        raise BuildError(f"`# fixed: {name}` in {SOURCE} names a file outside the deck folder: --keep-edits writes only inside it")
    if not path.is_file():
        raise BuildError(f"`# fixed: {name}` in {SOURCE} names a file that is not there")
    if path.suffix.lower() != ".json":
        raise BuildError(f"`# fixed: {name}` in {SOURCE} names a file that is not .json: --keep-edits writes a JSON file in "
                         f"deck.yaml's format")
    try:
        figs.guard(deck_dir, figs.protected_roots(Deck.load(deck_dir)), path, follow=True)
    except (figs.FigError, DeckError) as error:
        raise BuildError(f"`# fixed: {name}` in {SOURCE}: {error}") from None
    return path


def _read_fixed(path: Path) -> tuple[bytes, str, dict]:
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8")
        data = json.loads(text[1:] if text.startswith("﻿") else text)
    except ValueError as error:
        raise BuildError(f"{path.name} is not JSON ({error}): --keep-edits writes a JSON file in deck.yaml's format") from None
    if not isinstance(data, dict):
        raise BuildError(f"{path.name} does not hold a deck (one JSON object in deck.yaml's format): nothing can be written into it")
    return raw, text, data


def _kind_of_place(path: tuple, depth: int) -> str:
    if path[:1] == SLIDES and depth == 1:
        return "slide"
    return "element" if path[:1] == SLIDES and len(path) > 2 else "part of the deck"


# ------------------------------------------------------------------------------------------------- the keep ---
def keep(deck_dir: Path, keep_to: Path, python: str | None = None, generated: dict | None = None) -> dict:
    """Write the edits of deck.yaml into the deck's fixed file and deck.yaml from what ``deck.py`` then prints (the
    module docstring has the steps).  ``keep_to`` is this run's ``.liv/build/<time>/``; ``generated`` what
    ``deck.py`` printed a moment ago, when the caller ran it.  Returns {status: kept | refused, fixed, why?, edits:
    [line], already: [line], refused: [{edit, why}], also?: [line], written: bool, kept?: [file]}.  ``kept``: both
    files are written; ``refused``: nothing is changed.  Raises BuildError when ``deck.py`` fails or the deck with the
    edits has check errors (nothing is changed then either)."""
    deck_dir = Path(deck_dir).resolve()
    path = deck_dir / "deck.yaml"
    try:
        fixed = fixed_file(deck_dir)
    except BuildError as error:
        return {"status": "refused", "fixed": None, "why": str(error), "edits": [], "already": [], "refused": [], "written": False}
    name = str(fixed.relative_to(deck_dir))
    refused = lambda why, **more: {"status": "refused", "fixed": name, "why": why, "edits": [], "already": [], "refused": [],  # noqa: E731
                                   "written": False, **more}
    state = _current(deck_dir)
    now = state["doc"]
    if now is None:
        return refused(f"deck.yaml cannot be read ({state['error']})")
    stamp = stamp_of(now)
    if stamp is None:
        return refused("deck.yaml was not made by a build (it has no meta.built), so there is no last build to tell its "
                       "edits from")
    try:
        raw, text, held = _read_fixed(fixed)
    except BuildError as error:
        return refused(str(error))
    printed = generated if generated is not None else run_source(deck_dir, python)
    last = _last(deck_dir)
    if last is not None and digest(last) == stamp:
        base = last
    elif digest(printed) == stamp:
        base = printed                                  # the source still prints the deck it built: that is the last build
    else:
        return refused(f"what was edited since the last build cannot be told: the last build's copy (.liv/{STATE}/{LAST}) "
                       f"is not on this machine and {SOURCE} no longer prints the deck it built then. Carry the edits by hand, "
                       f"or build with --discard-edits")
    mine = edits(base, now)
    check = _body(base)
    if any(apply(check, edit)[0] not in ("ok", "already") for edit in mine) or _key(check) != _key(_body(now)):
        return refused("the edits of deck.yaml could not be listed one by one (this is a fault in liv, not in the deck): "
                       "nothing was written")
    said = lines(mine, now)
    changed = edits(base, printed)                      # what the source itself changed since the last build
    theirs = [(s, line) for s, line in zip(changed, lines(changed, printed)) if not any(_same_edit(s, e) for e in mine)]
    wanted, target = _body(printed), copy.deepcopy(held)
    rows, to_write = [], []
    for edit, line in zip(mine, said):
        row = {"edit": line, "why": None, "already": False}
        rows.append(row)
        kind = unsupported(edit)
        if kind:
            row["why"] = f"kind not supported: {kind}"
            continue
        status, found = apply(wanted, edit)
        if status == "already":
            row["already"] = True                       # the source prints it already: nothing to write
            continue
        clash = next((theirs_line for s, theirs_line in theirs if _conflict(edit, s)), None)
        if clash is not None:
            row["why"] = f"conflict with a changed source: since the last build the source changed {clash}"
        elif status == "mismatch":
            row["why"] = f"conflict with a changed source: {SOURCE} now prints {'nothing' if found is _MISSING else _show(found)} there"
        elif status == "missing":
            row["why"] = f"conflict with a changed source: {SOURCE} no longer makes this {_kind_of_place(edit.path, found)}"
        if row["why"]:
            continue
        status, found = apply(target, edit)
        if status == "missing":
            row["why"] = f"made by {SOURCE} (in a loop or a computation): this {_kind_of_place(edit.path, found)} is not in {name}"
        elif status == "mismatch" and edit.op == "order":
            row["why"] = (f"made by {SOURCE} (in a loop or a computation): {name} holds only {', '.join(map(str, found or []))} of "
                          f"these, so the place of the others is {SOURCE}'s")
        elif status == "mismatch":
            row["why"] = (f"computed by {SOURCE}: {name} does not hold it" if found is _MISSING else
                          f"computed by {SOURCE}: {name} holds {_show(found)} there, not what the last build printed")
        elif status == "ok":
            to_write.append(edit)
    result = {"status": "kept", "fixed": name, "edits": [r["edit"] for r in rows if not r["already"] and not r["why"]],
              "already": [r["edit"] for r in rows if r["already"]],
              "refused": [{"edit": r["edit"], "why": r["why"]} for r in rows if r["why"]], "written": False}
    if result["refused"]:
        n = len(result["refused"])
        return dict(result, status="refused", why=f"{n} of {len(rows)} edit{'s' if len(rows) != 1 else ''} cannot be written into {name}")
    new_raw = None
    if to_write:
        try:
            new_raw = update_text(text, target).encode("utf-8")
        except ValueError as error:
            return dict(result, status="refused", why=f"{name} could not be rewritten in its own layout ({error})")
    copies = [keep_to / name, keep_to / "deck.yaml"]
    wrote = False

    def take_back() -> None:
        if wrote:
            with deck_lock(deck_dir):
                if fixed.read_bytes() == new_raw:       # still what this run wrote: nobody else has touched it
                    yamlio.write_atomic(fixed, raw)
        for copy_ in copies:
            copy_.unlink(missing_ok=True)
        for folder in [c.parent for c in copies] + [keep_to]:
            try:
                folder.rmdir()                          # only when this run left it empty
            except OSError:
                pass

    try:
        if new_raw is not None:
            with deck_lock(deck_dir):
                if fixed.read_bytes() != raw:
                    return dict(result, status="refused", edits=[], already=[],
                                why=f"{name} changed while the edits were being kept (another writer): build again")
                copies[0].parent.mkdir(parents=True, exist_ok=True)
                copies[0].write_bytes(raw)
                yamlio.write_atomic(fixed, new_raw)
                wrote = True
            try:
                printed = run_source(deck_dir, python)
            except BuildError as error:
                raise BuildError(f"with the edits written into {name}, {error}\n{name} was put back; nothing is changed") from None
            if digest(printed) != digest(wanted):
                take_back()
                wrong = [(line, _holds(printed, edit)) for edit, line in zip(mine, said)]
                wrong = [{"edit": line, "why": f"computed by {SOURCE}: with the edit in {name} it still prints "
                                               f"{'nothing' if found is _MISSING else _show(found)} there"}
                         for line, (holds, found) in wrong if not holds]
                gone = [e["edit"] for e in wrong]
                return dict(result, status="refused", refused=wrong, edits=[line for line in result["edits"] if line not in gone],
                            also=[] if wrong else listed(wanted, printed),
                            why=f"with the edits written into {name}, {SOURCE} did not print the deck wanted; {name} was put back")
        document = stamped(printed)
        new_text = to_text(document)
        pending = _pending_pictures(deck_dir, document)
        try:
            candidate = Deck.from_text(new_text, path)
        except DeckError as error:
            raise BuildError(f"the deck with these edits does not load: {error}") from None
        errors = [f for f in candidate.findings if f.level == "error" and f.message not in pending]
        if errors:
            found = "\n".join(f"  {f.slide or '-'}: {f.message}" for f in errors)
            raise BuildError(f"the deck with these edits has {len(errors)} error(s), so the edits are not kept and nothing is "
                             f"changed:\n{found}")
        copies[1].parent.mkdir(parents=True, exist_ok=True)
        copies[1].write_text(state["text"], encoding="utf-8")          # before the write: kept whenever it happens
        writer = Deck.from_text(new_text, path)
        writer.text = state["text"]                     # the text the edits were read from: save() refuses any other
        try:
            writer.save()
        except DeckChanged:
            # an edit landed meanwhile: it was in no list anyone saw, so it is not kept unseen.  The source goes back.
            take_back()
            return dict(result, status="refused", edits=[], already=[],
                        why="deck.yaml changed while its edits were being kept (an edit landed meanwhile), so nothing was kept: "
                            "build again to see the edits it holds now")
        from . import export as export_mod
        export_mod.sync_folder_html_safe(deck_dir, reload=True)
    except BaseException as error:
        # whatever stopped it, the folder is left in one of two states: as it was (the edited deck.yaml, the source
        # untouched), or the built deck with the changed source and the copies of what was replaced
        try:
            on_disk = Deck.load(deck_dir).plain()
            built = fits(on_disk) and digest(on_disk) == digest(wanted)
        except Exception:                               # noqa: BLE001 - deck.yaml unreadable now: not the deck this run built
            built = False
        if built:
            _remember(deck_dir)
        else:
            take_back()
        if isinstance(error, (DeckError, OSError)):
            raise BuildError(f"the edits were not kept: {error}") from None
        raise
    _remember(deck_dir)
    return dict(result, written=wrote, kept=[str(c) for c in copies if c.is_file()])
