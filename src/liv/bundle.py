"""Self-contained HTML bundler for ``<html data-liv="2">`` decks.

Produces an offline-capable single-file HTML presentation containing:
- ``#liv-fonts``: selective WOFF2 ``@font-face`` rules for only the families, weights, and styles used.
- ``#liv-stage-css``: inlined ``stage.css`` (minus ``/web/fonts/`` server URLs) plus standalone ``present.css``.
- ``#liv-widget-css``: ``@scope``-isolated CSS for every ``type: html`` widget in the deck.
- Standalone stage/HUD DOM matching ``web/present.html`` IDs.
- ``#liv-doc``, ``#liv-resolved``, and SHA-256 deduplicated ``#liv-assets`` JSON payloads.
- Optional ``#liv-remote-js`` (with ``window.SLIDE_REMOTE_DEFAULTS``) and ``#liv-runtime-js`` IIFE.
"""
from __future__ import annotations

import base64
import copy
import datetime as dt
import hashlib
import html as html_mod
import io
import json
import mimetypes
import re
from pathlib import Path

WEB = Path(__file__).resolve().parent / "web"
FONTS_DIR = WEB / "fonts"

VENDORED_FACES: dict[str, dict] = {
    "Liberation Serif": {
        "kind": "static",
        "faces": {
            (400, "normal"): ("LiberationSerif-Regular.woff2", "400", "normal"),
            (700, "normal"): ("LiberationSerif-Bold.woff2", "700", "normal"),
            (400, "italic"): ("LiberationSerif-Italic.woff2", "400", "italic"),
            (700, "italic"): ("LiberationSerif-BoldItalic.woff2", "700", "italic"),
        },
    },
    "Liberation Sans": {
        "kind": "static",
        "faces": {
            (400, "normal"): ("LiberationSans-Regular.woff2", "400", "normal"),
            (700, "normal"): ("LiberationSans-Bold.woff2", "700", "normal"),
            (400, "italic"): ("LiberationSans-Italic.woff2", "400", "italic"),
            (700, "italic"): ("LiberationSans-BoldItalic.woff2", "700", "italic"),
        },
    },
    "Liberation Mono": {
        "kind": "static",
        "faces": {
            (400, "normal"): ("LiberationMono-Regular.woff2", "400", "normal"),
            (700, "normal"): ("LiberationMono-Bold.woff2", "700", "normal"),
            (400, "italic"): ("LiberationMono-Italic.woff2", "400", "italic"),
            (700, "italic"): ("LiberationMono-BoldItalic.woff2", "700", "italic"),
        },
    },
    "Carlito": {
        "kind": "static",
        "faces": {
            (400, "normal"): ("Carlito-Regular.woff2", "400", "normal"),
            (700, "normal"): ("Carlito-Bold.woff2", "700", "normal"),
            (400, "italic"): ("Carlito-Italic.woff2", "400", "italic"),
            (700, "italic"): ("Carlito-BoldItalic.woff2", "700", "italic"),
        },
    },
    "Inter": {
        "kind": "variable",
        "faces": {
            "normal": ("Inter-Variable.woff2", "100 900", "normal"),
            "italic": ("Inter-Italic-Variable.woff2", "100 900", "italic"),
        },
    },
    "Space Grotesk": {
        "kind": "variable",
        "faces": {
            "normal": ("SpaceGrotesk-Variable.woff2", "300 700", "normal"),
        },
    },
}

_EXT_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".bmp": "image/bmp",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
}
_COMPACTABLE_MIMES = {"image/png", "image/jpeg", "image/gif", "image/tiff", "image/bmp"}
_SHA256_REF_RE = re.compile(r"sha256:[0-9a-f]{64}")

_STANDALONE_REMOTE_DOT_CSS = (
    "#remote-dot{display:inline-block;width:8px;height:8px;border-radius:50%;"
    "background:#6b7280;margin-right:5px;vertical-align:middle}"
    "#remote-dot.relay{background:#3b82f6}"
    "#remote-dot.paired{background:#22c55e}"
    ".el-html{overflow:hidden;contain:layout style}"
)


def _json_normalize(obj):
    if isinstance(obj, (dt.date, dt.datetime)):
        return obj.isoformat()
    if isinstance(obj, dict):
        return {k: _json_normalize(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_json_normalize(v) for v in obj]
    return obj


def _escape_json_for_script(obj) -> str:
    s = json.dumps(_json_normalize(obj), ensure_ascii=False, separators=(",", ":"))
    return (
        s.replace("</", "<\\/")
        .replace("<!--", "\\u003c!--")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _escape_style(css: str) -> str:
    return re.sub(r"</style", r"<\/style", css, flags=re.IGNORECASE)


def _escape_script(js: str) -> str:
    out = re.sub(r"</script", r"<\/script", js, flags=re.IGNORECASE)
    return out.replace("<!--", "<\\!--")


def _norm_weight(w) -> int:
    if isinstance(w, str):
        wl = w.strip().lower()
        if wl == "bold":
            return 700
        if wl == "normal":
            return 400
        try:
            w = float(wl)
        except ValueError:
            return 400
    if isinstance(w, (int, float)):
        return 700 if float(w) >= 600 else 400
    return 400


def used_font_faces(resolved_deck: dict, *, system_fonts: bool = False) -> list[dict]:
    """Discover only the font faces actually used across elements, ``lines[*]``, ``type: html`` widgets, and roles."""
    if system_fonts:
        return []

    theme = resolved_deck.get("theme") or {}
    theme_fonts = theme.get("fonts") or {}
    custom_faces = [f for f in (theme.get("font_faces") or []) if isinstance(f, dict) and f.get("family")]
    custom_families = {str(f["family"]) for f in custom_faces}

    used_specs: set[tuple[str, int, str]] = set()
    used_families: set[str] = set()

    def record(fam: str, weight, italic: bool) -> None:
        if not fam:
            return
        fam_name = str(theme_fonts.get(fam, fam) if fam in ("serif", "sans", "mono") else fam)
        used_specs.add((fam_name, _norm_weight(weight), "italic" if italic else "normal"))
        used_families.add(fam_name)

    all_known = list(VENDORED_FACES) + sorted(custom_families - set(VENDORED_FACES))

    for slide in resolved_deck.get("slides") or []:
        if not isinstance(slide, dict):
            continue
        for el in slide.get("elements") or []:
            if not isinstance(el, dict):
                continue
            kind = el.get("kind")
            if kind == "html":
                blob = f"{el.get('css') or ''}\n{el.get('html') or ''}"
                has_italic = bool(re.search(r"\bitalic\b", str(el.get("css") or ""), re.IGNORECASE))
                for fam in all_known:
                    if re.search(rf"(?<![A-Za-z0-9_-]){re.escape(fam)}(?![A-Za-z0-9_-])", blob, re.IGNORECASE):
                        record(fam, 400, False)
                        record(fam, 700, False)
                        if has_italic:
                            record(fam, 400, True)
                            record(fam, 700, True)
                continue

            if kind in ("image", "rect", "line", "arrow", "path", "group") or el.get("hint"):
                continue

            st = el.get("style") or {}
            has_text = bool(str(el.get("text") or "").strip()) or any(
                isinstance(l, dict) and str(l.get("text") or "").strip() for l in (el.get("lines") or [])
            )
            if not has_text:
                continue

            fam = st.get("font") or theme_fonts.get(st.get("family", "sans"), st.get("family", "sans"))
            base_weight = st.get("weight", "normal")
            base_italic = bool(st.get("italic", False))
            record(fam, base_weight, base_italic)

            for line in el.get("lines") or []:
                if not isinstance(line, dict):
                    continue
                lfam = line.get("family")
                lfam = theme_fonts.get(lfam, lfam) if lfam else fam
                lw = line.get("weight", base_weight)
                lit = line.get("italic") if line.get("italic") is not None else base_italic
                record(lfam, lw, bool(lit))

    faces: list[dict] = []
    for fam, spec in VENDORED_FACES.items():
        if spec["kind"] == "static":
            for (w, st), (fname, wstr, sstr) in spec["faces"].items():
                if (fam, w, st) in used_specs:
                    faces.append({"family": fam, "file": fname, "weight": wstr, "style": sstr, "vendored": True})
        else:
            if fam == "Inter":
                for st_key in ("normal", "italic"):
                    if any(f == fam and st == st_key for f, _, st in used_specs):
                        fname, wstr, sstr = spec["faces"][st_key]
                        faces.append({"family": fam, "file": fname, "weight": wstr, "style": sstr, "vendored": True})
            elif fam in used_families:
                fname, wstr, sstr = spec["faces"]["normal"]
                faces.append({"family": fam, "file": fname, "weight": wstr, "style": sstr, "vendored": True})

    for cf in custom_faces:
        fam = str(cf["family"])
        if fam not in used_families:
            continue
        entry = {
            "family": fam,
            "src": str(cf.get("src") or ""),
            "weight": cf.get("weight", 400),
            "style": cf.get("style", "normal"),
            "vendored": False,
        }
        if cf.get("asset_id"):
            entry["asset_id"] = str(cf["asset_id"])
        faces.append(entry)
    return faces


def _guess_mime(path: Path | None, data: bytes) -> str:
    if path is not None:
        ext = path.suffix.lower()
        if ext in _EXT_MIME:
            return _EXT_MIME[ext]
        guessed, _ = mimetypes.guess_type(str(path))
        if guessed:
            return guessed
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"wOF2"):
        return "font/woff2"
    if data.startswith(b"OTTO"):
        return "font/otf"
    if data.startswith(b"\x00\x01\x00\x00"):
        return "font/ttf"
    head = data[:512].lstrip()
    if head.startswith(b"<svg") or b"<svg" in head:
        return "image/svg+xml"
    return "application/octet-stream"


def _decode_data_uri(uri: str) -> tuple[str, bytes]:
    m = re.match(r"^data:([^;,]+)(?:;[^,]*)?;base64,(.*)$", uri, re.DOTALL | re.IGNORECASE)
    if not m:
        raise ValueError("not a base64 data URI")
    mime = m.group(1).strip().lower()
    raw = base64.b64decode(m.group(2))
    return mime, raw


def _encode_data_uri(mime: str, data: bytes) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def _maybe_compact_image(mime: str, raw: bytes) -> tuple[str, bytes, tuple[int, int, float | None] | None]:
    """Encode static rasters to WebP (quality=85, method=6) only when strictly smaller; preserve DPI metadata."""
    if mime not in _COMPACTABLE_MIMES:
        return mime, raw, None
    try:
        from PIL import Image
        with Image.open(io.BytesIO(raw)) as im:
            if getattr(im, "is_animated", False) or getattr(im, "n_frames", 1) > 1:
                return mime, raw, None
            w, h = im.size
            dpi = im.info.get("dpi")
            d = float(dpi[0]) if dpi and dpi[0] else None
            work = im
            if work.mode == "P":
                work = work.convert("RGBA" if "transparency" in work.info else "RGB")
            elif work.mode not in ("RGB", "RGBA", "L", "LA"):
                work = work.convert("RGB")
            buf = io.BytesIO()
            work.save(buf, format="WEBP", quality=85, method=6)
            webp_bytes = buf.getvalue()
    except Exception:                                   # noqa: BLE001
        return mime, raw, None

    if len(webp_bytes) < len(raw):
        return "image/webp", webp_bytes, (w, h, d)
    return mime, raw, None


def _collect_assets(
    deck,
    doc_payload: dict,
    existing_assets: dict[str, str],
    compact: bool,
) -> tuple[dict[str, str], dict[str, str], dict[str, list]]:
    """Collect, deduplicate (by SHA-256), and optionally WebP-compact all assets referenced by ``doc_payload``."""
    deck_dir: Path | None = getattr(deck, "sidecar", None) or getattr(deck, "dir", None)
    if deck_dir is not None:
        deck_dir = Path(deck_dir)
        if not deck_dir.is_dir():
            deck_dir = None

    out_assets: dict[str, str] = {}
    asset_index: dict[str, str] = dict(doc_payload.get("asset_index") or getattr(deck, "asset_index", None) or {})
    rekey_map: dict[str, str] = {}
    nat_by_key: dict[str, list] = {}

    sidecar = getattr(deck, "sidecar", None)
    has_sidecar = sidecar is not None and Path(sidecar).is_dir()
    is_standalone_html = getattr(deck, "storage", "yaml") == "html" and not has_sidecar

    def _decode_from_existing(ref: str) -> tuple[str | None, bytes | None]:
        mapped = asset_index.get(ref)
        if mapped and mapped in existing_assets:
            try:
                return _decode_data_uri(existing_assets[mapped])
            except ValueError:
                return None, None
        return None, None

    def _read_from_disk(ref: str) -> tuple[str | None, bytes | None]:
        candidate = (deck_dir / ref) if deck_dir is not None else None
        if candidate is not None and candidate.is_file():
            data = candidate.read_bytes()
            return _guess_mime(candidate, data), data
        return None, None

    def ingest_ref(ref: str, *, is_image: bool = True) -> tuple[str | None, list | None]:
        if not ref or ref.startswith("data:"):
            return None, None
        mime: str | None = None
        raw: bytes | None = None

        if ref.startswith("sha256:"):
            uri = existing_assets.get(ref) or out_assets.get(ref)
            if not uri:
                return None, None
            try:
                mime, raw = _decode_data_uri(uri)
            except ValueError:
                return None, None
        elif is_standalone_html:
            mime, raw = _decode_from_existing(ref)
            if raw is None:
                mime, raw = _read_from_disk(ref)
            if raw is None:
                return None, None
        else:
            mime, raw = _read_from_disk(ref)
            if raw is None:
                mime, raw = _decode_from_existing(ref)
            if raw is None:
                return None, None

        if compact and is_image:
            new_mime, new_bytes, nat = _maybe_compact_image(mime, raw)
        else:
            new_mime, new_bytes, nat = mime, raw, None

        key = "sha256:" + hashlib.sha256(new_bytes).hexdigest()
        out_assets[key] = _encode_data_uri(new_mime, new_bytes)
        if ref.startswith("sha256:") and key != ref:
            rekey_map[ref] = key
        elif not ref.startswith("sha256:"):
            old_mapped = asset_index.get(ref)
            if old_mapped and old_mapped != key:
                rekey_map[old_mapped] = key
            asset_index[ref] = key

        nat_list: list | None = None
        if nat is not None and nat[2] is not None:
            nat_list = [nat[0], nat[1], nat[2]]
            nat_by_key[key] = nat_list
        return key, nat_list

    theme = doc_payload.get("theme")
    if isinstance(theme, dict):
        for cf in theme.get("font_faces") or []:
            if isinstance(cf, dict) and cf.get("src"):
                src = str(cf["src"])
                key, _ = ingest_ref(src, is_image=False)
                if key:
                    cf["src"] = key

    for slide in doc_payload.get("slides") or []:
        if not isinstance(slide, dict):
            continue
        if slide.get("hero"):
            href = str(slide["hero"])
            key, _ = ingest_ref(href, is_image=True)
            if href.startswith("sha256:") and key:
                slide["hero"] = key

        bg = slide.get("background")
        if isinstance(bg, dict) and bg.get("image"):
            iref = str(bg["image"])
            key, _ = ingest_ref(iref, is_image=True)
            if iref.startswith("sha256:") and key:
                bg["image"] = key

        if isinstance(slide.get("figure"), str):
            ingest_ref(slide["figure"], is_image=True)
        elif isinstance(slide.get("figure"), dict) and slide["figure"].get("src"):
            src = str(slide["figure"]["src"])
            key, nat = ingest_ref(src, is_image=True)
            if src.startswith("sha256:") and key:
                slide["figure"]["src"] = key
            if nat:
                slide["figure"]["natural"] = nat

        for fig in slide.get("figures") or []:
            if isinstance(fig, str):
                ingest_ref(fig, is_image=True)
            elif isinstance(fig, dict) and fig.get("src"):
                src = str(fig["src"])
                key, nat = ingest_ref(src, is_image=True)
                if src.startswith("sha256:") and key:
                    fig["src"] = key
                if nat:
                    fig["natural"] = nat

        for ex in slide.get("extras") or []:
            if not isinstance(ex, dict):
                continue
            et = ex.get("type", "text")
            if et == "image" and ex.get("src"):
                src = str(ex["src"])
                key, nat = ingest_ref(src, is_image=True)
                if src.startswith("sha256:") and key:
                    ex["src"] = key
                if nat:
                    ex["natural"] = nat
            elif et == "html":
                if ex.get("poster"):
                    pref = str(ex["poster"])
                    key, _ = ingest_ref(pref, is_image=True)
                    if pref.startswith("sha256:") and key:
                        ex["poster"] = key
                for field_name in ("html", "css", "js"):
                    val = ex.get(field_name)
                    if not isinstance(val, str):
                        continue
                    for m in set(_SHA256_REF_RE.findall(val)):
                        key, _ = ingest_ref(m, is_image=True)
                        if key and key != m:
                            val = val.replace(m, key)
                    ex[field_name] = val

    for rel_path, old_key in list(asset_index.items()):
        if old_key in out_assets:
            continue
        if old_key in existing_assets:
            key, _ = ingest_ref(old_key, is_image=not rel_path.lower().endswith((".ttf", ".woff2", ".otf")))
            if key:
                asset_index[rel_path] = key
        else:
            ingest_ref(rel_path, is_image=not rel_path.lower().endswith((".ttf", ".woff2", ".otf")))

    if asset_index:
        doc_payload["asset_index"] = asset_index
    if nat_by_key:
        existing_meta = dict(doc_payload.get("asset_meta") or {})
        for k, nat in nat_by_key.items():
            existing_meta[k] = {"natural": nat}
        doc_payload["asset_meta"] = existing_meta

    return out_assets, rekey_map, nat_by_key


def _font_format_for_uri(uri: str) -> str:
    head = uri[:40].lower()
    if "font/woff2" in head:
        return ' format("woff2")'
    if "font/ttf" in head:
        return ' format("truetype")'
    if "font/otf" in head:
        return ' format("opentype")'
    return ""


def _fonts_css(
    resolved_deck: dict,
    assets: dict[str, str],
    *,
    deck_dir: Path | None,
    system_fonts: bool,
    asset_index: dict[str, str] | None = None,
) -> str:
    faces = used_font_faces(resolved_deck, system_fonts=system_fonts)
    rules: list[str] = []
    idx = asset_index or {}
    for face in faces:
        fam = str(face["family"]).replace('"', "")
        weight = face["weight"]
        style = face["style"]
        if face.get("vendored"):
            fpath = FONTS_DIR / str(face["file"])
            if not fpath.is_file():
                continue
            uri = _encode_data_uri("font/woff2", fpath.read_bytes())
            fmt = ' format("woff2")'
        else:
            src = str(face.get("src") or "")
            asset_key = str(face.get("asset_id") or "")
            if not asset_key:
                asset_key = src if src in assets else str(idx.get(src) or "")
            if src.startswith("data:"):
                uri = src
                fmt = _font_format_for_uri(uri)
            elif asset_key and asset_key in assets:
                uri = assets[asset_key]
                fmt = _font_format_for_uri(uri)
            elif src in assets:
                uri = assets[src]
                fmt = _font_format_for_uri(uri)
            elif deck_dir is not None and (deck_dir / src).is_file():
                raw = (deck_dir / src).read_bytes()
                mime = _guess_mime(Path(src), raw)
                uri = _encode_data_uri(mime, raw)
                fmt = _font_format_for_uri(uri)
            else:
                continue
        rules.append(
            f'@font-face{{font-family:"{fam}";src:url("{uri}"){fmt};font-weight:{weight};font-style:{style};font-display:block;}}'
        )
    return _escape_style("\n".join(rules))


def _stage_and_present_css() -> str:
    stage_css = (WEB / "css" / "stage.css").read_text(encoding="utf-8")
    stage_css = re.sub(r'@font-face\s*\{[^}]*/web/fonts/[^}]*\}\s*', "", stage_css)
    stage_css = re.sub(r"/\*[^*]*Inter and Space Grotesk[^*]*\*/\s*", "", stage_css)

    present_html = (WEB / "present.html").read_text(encoding="utf-8")
    present_styles = [
        body.strip()
        for body in re.findall(r"<style[^>]*>(.*?)</style>", present_html, re.DOTALL | re.IGNORECASE)
        if "/*LIV_FONTS*/" not in body
    ]
    combined = "\n".join([stage_css.strip(), *present_styles, _STANDALONE_REMOTE_DOT_CSS]).strip()
    return _escape_style(combined)


def _widget_css(resolved_deck: dict) -> str:
    blocks: list[str] = []
    for slide in resolved_deck.get("slides") or []:
        if not isinstance(slide, dict):
            continue
        sid = str(slide.get("id") or "").replace("\\", "\\\\").replace('"', '\\"')
        for el in slide.get("elements") or []:
            if not isinstance(el, dict) or el.get("kind") != "html":
                continue
            css = str(el.get("css") or "").strip()
            if not css:
                continue
            eid = str(el.get("id") or "").replace("\\", "\\\\").replace('"', '\\"')
            scoped = re.sub(
                r"(?<![/.#A-Za-z0-9_-])(?::root|html|body)(?![A-Za-z0-9_-])",
                ":scope",
                css,
                flags=re.IGNORECASE,
            )
            blocks.append(f'@scope ([data-slide="{sid}"] [data-el="{eid}"] > .widget-root) {{\n{scoped}\n}}')
    return _escape_style("\n".join(blocks))


def _extract_exports(js_text: str) -> list[str]:
    names: list[str] = []
    for m in re.finditer(r"^[ \t]*export\s+(?:async\s+)?function\s+([A-Za-z_$][\w$]*)", js_text, re.MULTILINE):
        names.append(m.group(1))
    for m in re.finditer(r"^[ \t]*export\s+class\s+([A-Za-z_$][\w$]*)", js_text, re.MULTILINE):
        names.append(m.group(1))
    for m in re.finditer(r"^[ \t]*export\s+(?:const|let|var)\s+([^\n;]+)", js_text, re.MULTILINE):
        decl = m.group(1)
        # Collect identifiers at brace/paren/bracket depth 0 (handles `export const A = 1, B = 2;` and `export const fn = (...) => ...`)
        depth = 0
        in_str: str | None = None
        buf: list[str] = []
        parts: list[str] = []
        i = 0
        while i < len(decl):
            ch = decl[i]
            if in_str:
                buf.append(ch)
                if ch == "\\" and i + 1 < len(decl):
                    buf.append(decl[i + 1])
                    i += 2
                    continue
                if ch == in_str:
                    in_str = None
            else:
                if ch in ("'", '"', "`"):
                    in_str = ch
                    buf.append(ch)
                elif ch in ("(", "[", "{"):
                    depth += 1
                    buf.append(ch)
                elif ch in (")", "]", "}"):
                    depth = max(0, depth - 1)
                    buf.append(ch)
                elif ch == "," and depth == 0:
                    parts.append("".join(buf))
                    buf = []
                else:
                    buf.append(ch)
            i += 1
        if buf:
            parts.append("".join(buf))
        for part in parts:
            ident = re.match(r"^\s*([A-Za-z_$][\w$]*)", part)
            if ident:
                names.append(ident.group(1))
    for m in re.finditer(r"^[ \t]*export\s*\{([^}]*)\}", js_text, re.MULTILINE):
        for item in m.group(1).split(","):
            item = item.strip()
            if not item:
                continue
            as_m = re.match(r"^([A-Za-z_$][\w$]*)\s+as\s+([A-Za-z_$][\w$]*)$", item)
            names.append(as_m.group(2) if as_m else item.split()[0])
    seen: set[str] = set()
    ordered: list[str] = []
    for n in names:
        if n not in seen:
            seen.add(n)
            ordered.append(n)
    return ordered


def _strip_esm(js_text: str) -> str:
    """Strip static ES module ``import``/``export`` statements while leaving dynamic ``import(...)`` untouched."""
    out = re.sub(
        r'^[ \t]*import\s+["\'][^"\']+["\']\s*;?[ \t]*\r?\n?',
        "",
        js_text,
        flags=re.MULTILINE,
    )
    out = re.sub(
        r'^[ \t]*import\s+(?:[A-Za-z_$][\w$]*|\*\s+as\s+[A-Za-z_$][\w$]*|\{[^}]*\})'
        r'(?:\s*,\s*(?:\{[^}]*\}|\*\s+as\s+[A-Za-z_$][\w$]*))?\s+from\s+["\'][^"\']+["\']\s*;?[ \t]*\r?\n?',
        "",
        out,
        flags=re.MULTILINE,
    )
    out = re.sub(r"^[ \t]*export\s*\{[^}]*\}\s*(?:from\s*[\"'][^\"']+[\"'])?\s*;?[ \t]*\r?\n?", "", out, flags=re.MULTILINE)
    out = re.sub(r"^[ \t]*export\s+default\s+", "", out, flags=re.MULTILINE)
    out = re.sub(
        r"^[ \t]*export\s+(?=(?:async\s+)?function\b|const\b|let\b|var\b|class\b)",
        "",
        out,
        flags=re.MULTILINE,
    )
    return out


def _runtime_js() -> str:
    render_src = (WEB / "js" / "render.js").read_text(encoding="utf-8")
    widgets_path = WEB / "js" / "widgets.js"
    widgets_src = widgets_path.read_text(encoding="utf-8") if widgets_path.is_file() else ""
    present_src = (WEB / "js" / "present.js").read_text(encoding="utf-8")

    render_exports = _extract_exports(render_src)
    render_body = _strip_esm(render_src)

    parts = [
        "(() => {",
        '"use strict";',
        "window.__LIV_STANDALONE__ = true;",
        'window.__LIV_ASSETS__ = JSON.parse((document.getElementById("liv-assets") || {}).textContent || "{}");',
        'window.__LIV_ASSET_INDEX__ = (JSON.parse((document.getElementById("liv-doc") || {}).textContent || "{}").asset_index) || {};',
        "const __mod_render = (() => {",
        render_body,
        f"return {{ {', '.join(render_exports)} }};",
        "})();",
        f"const {{ {', '.join(render_exports)} }} = __mod_render;",
    ]

    if widgets_src:
        widgets_exports = _extract_exports(widgets_src)
        widgets_body = _strip_esm(widgets_src)
        parts.extend([
            "const __mod_widgets = (() => {",
            widgets_body,
            f"return {{ {', '.join(widgets_exports)} }};",
            "})();",
        ])
        non_colliding = [n for n in widgets_exports if n not in set(render_exports)]
        if non_colliding:
            parts.append(f"const {{ {', '.join(non_colliding)} }} = __mod_widgets;")

    parts.extend([
        "(() => {",
        _strip_esm(present_src),
        "})();",
        "})();",
    ])
    return _escape_script("\n".join(parts))


def _strip_notes_from_doc(doc_payload: dict) -> None:
    for slide in doc_payload.get("slides") or []:
        if not isinstance(slide, dict):
            continue
        slide.pop("notes", None)
        slide.pop("source", None)
        slide.pop("recipe", None)
        slide.pop("lint_dismissed", None)
        if isinstance(slide.get("figure"), dict):
            slide["figure"].pop("source", None)
            slide["figure"].pop("recipe", None)
        for fig in slide.get("figures") or []:
            if isinstance(fig, dict):
                fig.pop("source", None)
                fig.pop("recipe", None)
        for ex in slide.get("extras") or []:
            if isinstance(ex, dict):
                ex.pop("source", None)
                ex.pop("recipe", None)


def _strip_notes_from_resolved(resolved_payload: dict) -> None:
    for slide in resolved_payload.get("slides") or []:
        if not isinstance(slide, dict):
            continue
        slide["notes"] = ""
        slide["sources"] = []
        slide["lint_dismissed"] = []
        for el in slide.get("elements") or []:
            if not isinstance(el, dict):
                continue
            el.pop("source", None)
            el.pop("recipe", None)
            if isinstance(el.get("original"), dict):
                el["original"].pop("source", None)
                el["original"].pop("recipe", None)
            if isinstance(el.get("cache"), dict):
                el["cache"].pop("source", None)


def assert_no_public_leaks(html_text: str, cfg: dict | None = None) -> None:
    """Enforce zero relay URL / token / presenter-key leaks in ``--public`` HTML exports."""
    from . import remote_cfg as remote_cfg_mod

    remote_cfg_mod.assert_no_public_leaks(html_text, cfg)


def _remote_script_tag(remote_cfg: dict | None, *, public: bool, no_remote: bool) -> str:
    if no_remote:
        return ""
    from . import remote_cfg as remote_cfg_mod

    if public:
        defaults: dict = remote_cfg_mod.public_defaults()
    elif isinstance(remote_cfg, dict) and remote_cfg:
        if remote_cfg.get("publicMode"):
            defaults = remote_cfg_mod.public_defaults()
        else:
            defaults = remote_cfg_mod.presenter_defaults(remote_cfg)
            if remote_cfg.get("claimRelay") and "claimRelay" not in defaults:
                defaults["claimRelay"] = str(remote_cfg["claimRelay"]).strip().rstrip("/")
    else:
        defaults = {}

    remote_js_path = WEB / "remote" / "remote.js"
    if remote_js_path.is_file():
        remote_js = _escape_script(remote_js_path.read_text(encoding="utf-8"))
    else:
        remote_js = "/* remote.js not yet vendored */"

    return (
        f'<script id="liv-remote-js">window.SLIDE_REMOTE_DEFAULTS={_escape_json_for_script(defaults)};\n'
        f"{remote_js}</script>"
    )


def build_bundle(
    deck,
    assets: dict[str, str] | None = None,
    *,
    remote_cfg: dict | None = None,
    public: bool = False,
    no_remote: bool = False,
    strip_notes: bool = False,
    compact: bool = False,
    system_fonts: bool = False,
    standalone_title: str | None = None,
    synced_from: str | None = None,
) -> tuple[str, dict, dict[str, str]]:
    """Build standalone HTML and return ``(html_text, expected_doc_dict, expected_assets_dict)``."""
    from . import yamlio

    doc_payload = _json_normalize(copy.deepcopy(deck.plain()))
    doc_payload["liv"] = 2
    if synced_from:
        doc_payload["synced_from"] = str(synced_from)
    else:
        doc_payload.pop("synced_from", None)

    deck_dir: Path | None = getattr(deck, "sidecar", None) or getattr(deck, "dir", None)
    if deck_dir is not None:
        deck_dir = Path(deck_dir)

    if isinstance(doc_payload.get("theme"), str):
        theme_rel = doc_payload["theme"]
        if deck_dir is not None and (deck_dir / theme_rel).is_file():
            doc_payload["theme"] = yamlio.plain(yamlio.load(deck_dir / theme_rel)) or {}
        else:
            doc_payload["theme"] = {}

    existing_assets = dict(assets if assets is not None else (getattr(deck, "assets", None) or {}))
    out_assets, rekey_map, nat_by_key = _collect_assets(deck, doc_payload, existing_assets, compact=compact)

    if strip_notes:
        _strip_notes_from_doc(doc_payload)

    resolved_payload = _json_normalize(copy.deepcopy(deck.resolved()))
    resolved_payload["liv"] = 2
    resolved_payload.pop("dir", None)
    if strip_notes:
        _strip_notes_from_resolved(resolved_payload)

    asset_index = doc_payload.get("asset_index") or {}
    for slide in resolved_payload.get("slides") or []:
        if not isinstance(slide, dict):
            continue
        bg = slide.get("background")
        if isinstance(bg, dict):
            if bg.get("image"):
                img = str(bg["image"])
                if img in rekey_map:
                    bg["image"] = rekey_map[img]
            bg_aid = bg.get("asset_id")
            if bg_aid in rekey_map:
                bg["asset_id"] = rekey_map[bg_aid]
            elif not bg_aid and bg.get("image"):
                img = str(bg["image"])
                inferred = img if img.startswith("sha256:") else asset_index.get(img)
                if inferred:
                    bg["asset_id"] = inferred
        obg = slide.get("original_background")
        if isinstance(obg, dict) and obg.get("image"):
            oimg = str(obg["image"])
            if oimg in rekey_map:
                obg["image"] = rekey_map[oimg]
        for el in slide.get("elements") or []:
            if not isinstance(el, dict):
                continue
            if el.get("kind") == "image" and el.get("src"):
                src = str(el["src"])
                if src in rekey_map:
                    src = rekey_map[src]
                    el["src"] = src
                aid = el.get("asset_id")
                if aid in rekey_map:
                    aid = rekey_map[aid]
                if not aid:
                    aid = src if src.startswith("sha256:") else asset_index.get(src)
                if aid:
                    el["asset_id"] = aid
                if aid in nat_by_key:
                    el["natural"] = nat_by_key[aid]
            elif el.get("kind") == "html":
                if el.get("poster"):
                    p = str(el["poster"])
                    if p in rekey_map:
                        p = rekey_map[p]
                        el["poster"] = p
                paid = el.get("poster_asset_id")
                if paid in rekey_map:
                    paid = rekey_map[paid]
                elif not paid and el.get("poster"):
                    p = str(el["poster"])
                    paid = p if p.startswith("sha256:") else asset_index.get(p)
                if paid:
                    el["poster_asset_id"] = paid
                if rekey_map:
                    for field_name in ("html", "css", "js"):
                        val = el.get(field_name)
                        if isinstance(val, str) and "sha256:" in val:
                            for old_k, new_k in rekey_map.items():
                                if old_k in val:
                                    val = val.replace(old_k, new_k)
                            el[field_name] = val

    meta = doc_payload.get("meta") if isinstance(doc_payload.get("meta"), dict) else {}
    raw_title = standalone_title or meta.get("title") or (getattr(deck, "path", None) and Path(deck.path).stem) or "liv"
    escaped_title = html_mod.escape(str(raw_title), quote=False)

    fonts_css = _fonts_css(
        resolved_payload,
        out_assets,
        deck_dir=deck_dir,
        system_fonts=system_fonts,
        asset_index=asset_index,
    )
    stage_css = _stage_and_present_css()
    widget_css = _widget_css(resolved_payload)
    remote_tag = _remote_script_tag(remote_cfg, public=public, no_remote=no_remote)
    runtime_js = _runtime_js()

    remote_btn_hidden = " hidden" if no_remote else ""
    remote_line = f"  {remote_tag}\n" if remote_tag else ""

    html_text = (
        "<!doctype html>\n"
        '<html lang="en" data-liv="2">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{escaped_title}</title>\n"
        f'<style id="liv-fonts">{fonts_css}</style>\n'
        f'<style id="liv-stage-css">{stage_css}</style>\n'
        f'<style id="liv-widget-css">{widget_css}</style>\n'
        "</head>\n"
        '<body class="standalone">\n'
        '  <div id="wrap"><div id="frame"><div class="stage" id="stage"></div></div></div>\n'
        '  <aside id="presenter-panel" hidden>\n'
        '    <h2>Next</h2><div id="pres-next" class="preview"></div>\n'
        '    <h2>Speaker notes</h2><div id="pres-notes"></div>\n'
        '    <h2>Elapsed</h2><output id="pres-timer"></output>\n'
        '    <button id="pause-timer">Pause</button> <button id="reset-timer">Reset</button>\n'
        '    <p>Local time <time id="pres-clock"></time></p>\n'
        "  </aside>\n"
        '  <div id="controls"><nav aria-label="Presentation controls">\n'
        '    <button id="btn-prev" aria-label="Previous">◀</button>'
        '<button id="hud" title="Slide overview (O)"></button>'
        '<button id="btn-next" aria-label="Next">▶</button>\n'
        '    <button id="btn-laser" title="Laser pointer (P)">Laser</button>'
        '<button id="btn-presenter" title="Presenter display (N)">Presenter</button>\n'
        f'    <button id="btn-remote" title="Phone remote (R)"{remote_btn_hidden}><span id="remote-dot"></span>Remote</button>\n'
        '    <button id="btn-black">Black</button>'
        '<button id="btn-white">White</button>'
        '<button id="btn-full">Fullscreen</button>\n'
        "  </nav></div>\n"
        '  <div id="laser" hidden></div><div id="black"></div><div id="white"></div>\n'
        '  <dialog id="goto-dialog"><form method="dialog"><label>Go to slide '
        '<input type="number" min="1" step="1" required id="goto-input"></label> '
        "<button>Go</button></form></dialog>\n"
        '  <dialog id="slide-overview" aria-label="Slide overview"><div id="overview-cards"></div></dialog>\n'
        f'  <script id="liv-doc" type="application/json">{_escape_json_for_script(doc_payload)}</script>\n'
        f'  <script id="liv-resolved" type="application/json">{_escape_json_for_script(resolved_payload)}</script>\n'
        f'  <script id="liv-assets" type="application/json">{_escape_json_for_script(out_assets)}</script>\n'
        f"{remote_line}"
        f'  <script id="liv-runtime-js">{runtime_js}</script>\n'
        "</body>\n"
        "</html>\n"
    )

    if public:
        assert_no_public_leaks(html_text, remote_cfg)

    return html_text, doc_payload, out_assets


def bundle_html(
    deck,
    assets: dict[str, str] | None = None,
    *,
    remote_cfg: dict | None = None,
    public: bool = False,
    no_remote: bool = False,
    strip_notes: bool = False,
    compact: bool = False,
    system_fonts: bool = False,
    standalone_title: str | None = None,
) -> str:
    """Return a standalone ``<html data-liv="2">`` string for ``deck``."""
    html_text, _, _ = build_bundle(
        deck,
        assets,
        remote_cfg=remote_cfg,
        public=public,
        no_remote=no_remote,
        strip_notes=strip_notes,
        compact=compact,
        system_fonts=system_fonts,
        standalone_title=standalone_title,
    )
    return html_text
