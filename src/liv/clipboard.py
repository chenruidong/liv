"""Shared user-local clipboard store and slide/asset helpers for cross-deck copy/paste."""
from __future__ import annotations

import base64
import copy
import json
import os
import re
import tempfile
import time
from collections.abc import Iterable
from pathlib import Path

from . import bundle as bundle_mod
from . import model, ops

CLIP_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,80}$")
_SHA256_REF_RE = re.compile(r"sha256:[0-9a-f]{64}")
_MAX_ENTRIES = 12
_MIME_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/svg+xml": ".svg",
    "image/gif": ".gif",
    "application/pdf": ".pdf",
}


def clipboard_dir() -> Path:
    """User-local directory for staged cross-deck clipboard entries (mode 0700)."""
    d = model.cache_dir() / "clipboard"
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def validate_clip_id(clip_id: str) -> str:
    cid = str(clip_id or "").strip()
    if not CLIP_ID_RE.match(cid):
        raise ValueError(f"invalid clipboard id: {clip_id!r}")
    return cid


def _write_json_atomic(path: Path, payload: dict) -> None:
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".clip-", suffix=".tmp", dir=str(parent))
    tmp = Path(tmp_name)
    try:
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _prune(root: Path, keep: int = _MAX_ENTRIES) -> None:
    try:
        entries = [
            p for p in root.iterdir()
            if p.is_file() and p.suffix == ".json" and p.name != "latest.json" and not p.name.startswith(".")
        ]
        if len(entries) <= keep:
            return
        entries.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for old in entries[keep:]:
            try:
                old.unlink(missing_ok=True)
            except OSError:
                pass
    except OSError:
        pass


def save_entry(clip_id: str, payload: dict) -> Path:
    """Atomically save a staged clipboard entry and update ``latest.json``."""
    cid = validate_clip_id(clip_id)
    root = clipboard_dir()
    data = dict(payload)
    data["id"] = cid
    data.setdefault("at", time.time())
    target = root / f"{cid}.json"
    _write_json_atomic(target, data)
    _write_json_atomic(root / "latest.json", {"id": cid, "at": data["at"]})
    _prune(root)
    return target


def load_entry(clip_id: str) -> dict | None:
    """Load a staged clipboard entry by id, returning ``None`` if absent or unreadable."""
    try:
        cid = validate_clip_id(clip_id)
    except ValueError:
        return None
    path = clipboard_dir() / f"{cid}.json"
    try:
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def wait_entry(clip_id: str, *, timeout: float = 2.5, interval: float = 0.025) -> dict | None:
    """Poll briefly for a clipboard entry when Deck B pastes right after Deck A's copy."""
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        entry = load_entry(clip_id)
        if entry is not None:
            return entry
        if time.monotonic() >= deadline:
            return None
        time.sleep(interval)


def load_latest() -> dict | None:
    """Load the most recently staged clipboard entry (fallback when OS clipboard text is unavailable)."""
    latest = clipboard_dir() / "latest.json"
    try:
        if not latest.is_file():
            return None
        meta = json.loads(latest.read_text(encoding="utf-8"))
        if not isinstance(meta, dict) or not meta.get("id"):
            return None
        return load_entry(str(meta["id"]))
    except (OSError, ValueError):
        return None


def collect_slide_refs(slide: dict) -> list[str]:
    """Return every distinct asset/file reference used by ``slide`` (in encounter order)."""
    refs: list[str] = []
    seen: set[str] = set()

    def add(ref) -> None:
        if not isinstance(ref, str):
            return
        s = ref.strip()
        if not s or s.startswith("data:") or s in seen:
            return
        seen.add(s)
        refs.append(s)

    if not isinstance(slide, dict):
        return refs

    add(slide.get("hero"))
    bg = slide.get("background")
    if isinstance(bg, dict):
        add(bg.get("image"))

    fig = slide.get("figure")
    if isinstance(fig, str):
        add(fig)
    elif isinstance(fig, dict):
        add(fig.get("src"))

    for item in slide.get("figures") or []:
        if isinstance(item, str):
            add(item)
        elif isinstance(item, dict):
            add(item.get("src"))

    for ex in slide.get("extras") or []:
        if not isinstance(ex, dict):
            continue
        et = ex.get("type", "text")
        if et == "image":
            add(ex.get("src"))
        elif et == "html":
            add(ex.get("poster"))
            for field in ("html", "css", "js"):
                val = ex.get(field)
                if isinstance(val, str):
                    for m in _SHA256_REF_RE.findall(val):
                        add(m)
    return refs


def rewrite_slide_refs(slide: dict, ref_map: dict[str, str]) -> dict:
    """Return a deep copy of ``slide`` with every asset reference mapped through ``ref_map``."""
    out = copy.deepcopy(slide)
    if not ref_map:
        return out

    def mapped(ref):
        return ref_map.get(ref, ref) if isinstance(ref, str) else ref

    if isinstance(out.get("hero"), str):
        out["hero"] = mapped(out["hero"])

    bg = out.get("background")
    if isinstance(bg, dict) and isinstance(bg.get("image"), str):
        bg["image"] = mapped(bg["image"])

    fig = out.get("figure")
    if isinstance(fig, str):
        out["figure"] = mapped(fig)
    elif isinstance(fig, dict) and isinstance(fig.get("src"), str):
        fig["src"] = mapped(fig["src"])

    figs = out.get("figures")
    if isinstance(figs, list):
        for i, item in enumerate(figs):
            if isinstance(item, str):
                figs[i] = mapped(item)
            elif isinstance(item, dict) and isinstance(item.get("src"), str):
                item["src"] = mapped(item["src"])

    for ex in out.get("extras") or []:
        if not isinstance(ex, dict):
            continue
        et = ex.get("type", "text")
        if et == "image" and isinstance(ex.get("src"), str):
            ex["src"] = mapped(ex["src"])
        elif et == "html":
            if isinstance(ex.get("poster"), str):
                ex["poster"] = mapped(ex["poster"])
            for field in ("html", "css", "js"):
                val = ex.get(field)
                if isinstance(val, str):
                    for old, new in ref_map.items():
                        if old in val and old != new:
                            val = val.replace(old, new)
                    ex[field] = val
    return out


def _suggest_asset_name(deck: model.Deck, ref: str, mime: str) -> str:
    if not ref.startswith("sha256:"):
        base = Path(ref).name
        if base:
            return base
    else:
        for rel_path, key in (deck.asset_index or {}).items():
            if key == ref:
                base = Path(rel_path).name
                if base:
                    return base
        short = ref.split(":", 1)[1][:10]
        ext = _MIME_EXT.get(mime, ".bin")
        return f"figure-{short}{ext}"
    ext = _MIME_EXT.get(mime, ".bin")
    return f"figure{ext}"


def extract_assets(deck: model.Deck, refs: Iterable[str]) -> dict[str, dict]:
    """Read and base64-encode all unique asset references from ``deck``."""
    out: dict[str, dict] = {}
    for ref in refs:
        if not isinstance(ref, str) or not ref or ref.startswith("data:") or ref in out:
            continue
        raw = deck.read_asset_bytes(ref)
        if raw is None:
            continue
        mime = None
        if ref.startswith("sha256:") and ref in deck.assets:
            uri = deck.assets[ref]
            if uri.startswith("data:") and ";" in uri:
                mime = uri[5:].split(";", 1)[0] or None
        elif ref in deck.asset_index and deck.asset_index[ref] in deck.assets:
            uri = deck.assets[deck.asset_index[ref]]
            if uri.startswith("data:") and ";" in uri:
                mime = uri[5:].split(";", 1)[0] or None
        if not mime:
            path_hint = None if ref.startswith("sha256:") else Path(ref)
            mime = bundle_mod._guess_mime(path_hint, raw)
        name = _suggest_asset_name(deck, ref, mime)
        out[ref] = {
            "name": name,
            "mime": mime,
            "data": base64.b64encode(raw).decode("ascii"),
        }
    return out


def serialize_slides(deck: model.Deck, slide_ids: list[str]) -> tuple[list[dict], dict[str, dict]]:
    """Serialize slides (raw + ``extends``-resolved fallback + resolved title) and their referenced assets."""
    plain = deck.plain()
    slides_raw = [s for s in (plain.get("slides") or []) if isinstance(s, dict)]
    by_id = {str(s.get("id")): s for s in slides_raw}
    resolved_by_id = {s["id"]: s for s in deck.resolved().get("slides") or []}

    serialized: list[dict] = []
    all_refs: list[str] = []
    for sid in slide_ids:
        raw = by_id.get(str(sid))
        if raw is None:
            continue
        merged = model._extend(raw, by_id, set()) if raw.get("extends") is not None else copy.deepcopy(raw)
        merged.pop("extends", None)
        res = resolved_by_id.get(str(sid)) or {}
        serialized.append({
            "raw": copy.deepcopy(raw),
            "merged": merged,
            "title": res.get("title") or "",
        })
        all_refs.extend(collect_slide_refs(raw))
        all_refs.extend(collect_slide_refs(merged))

    assets = extract_assets(deck, all_refs)
    return serialized, assets


def adapt_slide_for_deck(
    item: dict,
    target_deck: model.Deck,
    *,
    same_deck: bool,
    taken_ids: set[str],
) -> tuple[dict, str]:
    """Choose raw vs merged spec, strip refs invalid in ``target_deck``, and pick a unique slide id."""
    raw = item.get("raw") if isinstance(item.get("raw"), dict) else {}
    merged = item.get("merged") if isinstance(item.get("merged"), dict) else raw

    base_ref = raw.get("extends")
    if base_ref is not None and same_deck and str(base_ref) in taken_ids:
        spec = copy.deepcopy(raw)
    else:
        spec = copy.deepcopy(merged)
        spec.pop("extends", None)

    plain = target_deck.plain()
    agenda_ids = {str(a["id"]) for a in (plain.get("agenda") or []) if isinstance(a, dict) and "id" in a}
    if "focus" in spec and str(spec["focus"]) not in agenda_ids:
        spec.pop("focus", None)

    sections = {s["id"]: s for s in model.sections_of(plain)}
    if spec.get("section") is not None:
        sec_id = str(spec["section"])
        sec = sections.get(sec_id)
        if sec is None:
            spec.pop("section", None)
            spec.pop("point", None)
            if spec.get("template") in ("overview", "summary") and not spec.get("title") and item.get("title"):
                spec["title"] = item["title"]
        elif spec.get("point") is not None:
            pts = {p["id"] for p in sec.get("points") or []}
            if str(spec["point"]) not in pts:
                spec.pop("point", None)
    elif spec.get("point") is not None:
        spec.pop("point", None)

    orig_id = str(spec.get("id") or spec.get("template") or "slide")
    if not model.SLUG.match(orig_id):
        orig_id = re.sub(r"[^A-Za-z0-9._-]+", "-", orig_id).strip("-") or "slide"
    if orig_id not in taken_ids:
        sid = orig_id
    else:
        sid = ops.unique_id(taken_ids, f"{orig_id}-copy")
    taken_ids.add(sid)
    spec["id"] = sid
    return spec, sid
