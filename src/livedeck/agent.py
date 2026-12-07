"""Built-in editor agent harness: configurable CLI runner (default ``agy``) with warm streaming, fast direct ops, session resume, and live deck context.

Configuration lives in ``~/.config/livedeck/agent.json`` (overridable via ``LIVEDECK_AGENT_CONFIG`` or
``$XDG_CONFIG_HOME/livedeck/agent.json``).  Works out of the box with zero configuration, defaulting to
``agy`` (Antigravity CLI) with built-in adapters for ``claude``, ``codex``, and custom CLI templates.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

ENV_AGENT_CONFIG = "LIVEDECK_AGENT_CONFIG"
DEFAULT_AGENT = "agy"
DEFAULT_AGY_MODEL = "claude-sonnet-5-5-low"
MAX_MESSAGES = 80

_OPS_FENCE_RE = re.compile(r"```(?:livedeck-ops|json)\s*\n?(.*?)```", re.S | re.I)

BUILTIN_AGENTS: dict[str, dict[str, Any]] = {
    "agy": {
        "kind": "agy",
        "label": "Antigravity (agy)",
        "command": "agy",
        "args": ["--dangerously-skip-permissions", "--disable-slash-commands"],
        "model": DEFAULT_AGY_MODEL,
        "effort": None,
        "warm_stream": True,
    },
    "claude": {
        "kind": "claude",
        "label": "Claude Code",
        "command": "claude",
        "args": ["--permission-mode", "acceptEdits"],
        "model": None,
    },
    "codex": {
        "kind": "codex",
        "label": "Codex",
        "command": "codex",
        "args": ["--full-auto"],
        "model": None,
    },
}


def _now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def config_path() -> Path:
    """Resolve the agent configuration file path."""
    override = os.environ.get(ENV_AGENT_CONFIG, "").strip()
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".config")
    return base / "livedeck" / "agent.json"


def augmented_path(base_path: str | None = None) -> str:
    """Ensure user/Homebrew CLI bins are searchable even when launched from macOS Finder (``Livedeck.app``)."""
    current = (base_path if base_path is not None else os.environ.get("PATH", "")) or ""
    parts = [p for p in current.split(os.pathsep) if p]
    home = Path.home()
    extras = [
        str(home / ".local" / "bin"),
        str(Path(sys.executable).resolve().parent),
        "/opt/homebrew/bin",
        "/usr/local/bin",
        str(home / ".npm-global" / "bin"),
        str(home / ".cargo" / "bin"),
    ]
    seen = set(parts)
    for item in extras:
        if item not in seen and Path(item).is_dir():
            parts.append(item)
            seen.add(item)
    return os.pathsep.join(parts)


def resolve_executable(command: str, path_env: str | None = None) -> str | None:
    """Find ``command`` using the augmented PATH."""
    cmd = str(command or "").strip()
    if not cmd:
        return None
    expanded = os.path.expanduser(cmd)
    if os.sep in expanded:
        p = Path(expanded)
        return str(p) if p.is_file() and os.access(p, os.X_OK) else None
    return shutil.which(expanded, path=path_env if path_env is not None else augmented_path())


def load_config() -> dict[str, Any]:
    """Load built-in agent profiles merged with ``~/.config/livedeck/agent.json``."""
    cfg_path = config_path()
    path_env = augmented_path()
    profiles: dict[str, dict[str, Any]] = {k: copy.deepcopy(v) for k, v in BUILTIN_AGENTS.items()}
    default_name = DEFAULT_AGENT
    error: str | None = None
    exists = cfg_path.is_file()

    if exists:
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            error = f"invalid {cfg_path.name}: {exc}"
            raw = None
        if isinstance(raw, dict):
            if isinstance(raw.get("default"), str) and raw["default"].strip():
                default_name = raw["default"].strip()
            raw_agents = raw.get("agents")
            if isinstance(raw_agents, dict):
                for name, spec in raw_agents.items():
                    if not isinstance(name, str) or not name.strip():
                        continue
                    if spec is False or spec is None:
                        profiles.pop(name, None)
                        continue
                    if not isinstance(spec, dict):
                        continue
                    merged = copy.deepcopy(profiles.get(name, {}))
                    merged.update(spec)
                    merged.setdefault("kind", name if name in BUILTIN_AGENTS else "custom")
                    merged.setdefault("label", name)
                    merged.setdefault("command", name)
                    if not isinstance(merged.get("args"), list):
                        merged["args"] = []
                    profiles[name] = merged
        elif raw is not None:
            error = f"{cfg_path.name} must be a JSON object"

    if default_name not in profiles and profiles:
        default_name = next(iter(profiles))

    out_profiles: dict[str, dict[str, Any]] = {}
    for name, spec in profiles.items():
        resolved = resolve_executable(str(spec.get("command") or name), path_env=path_env)
        out_profiles[name] = {
            **spec,
            "name": name,
            "available": bool(resolved),
            "resolved_command": resolved,
        }

    return {
        "default": default_name,
        "config_path": str(cfg_path),
        "config_exists": exists,
        "config_error": error,
        "agents": out_profiles,
    }


def _livedeck_cmd_prefix() -> str:
    src_dir = Path(__file__).resolve().parents[1]
    return f"PYTHONPATH={shlex.quote(str(src_dir))} {shlex.quote(sys.executable)} -m livedeck"


def describe_live_context(session) -> dict[str, Any]:
    """Snapshot the live editor's deck, compact outline, theme, active slide, and current selection."""
    from . import figs, selection

    with session.lock:
        deck = session.deck
        storage = session.storage
        target_path = session.path if storage == "html" else session.dir
        work_dir = session.dir if session.dir.is_dir() else session.path.parent
        port = session.port
        state = copy.deepcopy(session.state or {})
        state_open = session.state_open()
        resolved = deck.resolved() if deck is not None else {"slides": [], "theme": {}, "meta": {}}
        deck_ref = deck

    server_url = f"http://127.0.0.1:{port}" if port else None
    rec = {"state": state, "source": "editor", "editor": server_url, "open": state_open}
    sel_info = selection.resolve(resolved, rec) if deck_ref is not None else {"status": "none", "elements": [], "slide": None}

    all_slides = resolved.get("slides") or []
    outline = [
        {
            "p": s.get("number"),
            "id": s["id"],
            "tpl": s.get("template"),
            "title": " ".join(str(s.get("title") or "").split())[:64],
            **({"hidden": True} if s.get("hidden") else {}),
            **({"notes": str(s.get("notes") or "")[:60]} if s.get("notes") else {}),
        }
        for s in all_slides
    ]

    th = resolved.get("theme") or {}
    theme_summary = {
        "page_numbers": th.get("page_numbers"),
        "page_number_format": th.get("page_number_format") or "{i}",
        "page_number_style": th.get("page_number_style") or "text",
        "page_number_on_title": bool(th.get("page_number_on_title")),
        "number_box": (th.get("boxes") or {}).get("number"),
        "floor": th.get("floor"),
        "colors": th.get("colors"),
        "fonts": th.get("fonts"),
    }

    slide_info = sel_info.get("slide")
    s_obj = None
    if slide_info and all_slides:
        s_obj = next((s for s in all_slides if s["id"] == slide_info["id"]), None)
    elif all_slides:
        s_obj = all_slides[0]

    slide_summary = None
    slide_elements_compact: list[dict[str, Any]] = []
    selected_details: list[dict[str, Any]] = []
    if s_obj:
        slide_summary = {
            "id": s_obj["id"],
            "page": s_obj.get("number"),
            "template": s_obj.get("template"),
            "title": s_obj.get("title") or "",
            "step": sel_info.get("step") or 1,
            "steps": s_obj.get("steps") or 1,
            "background": s_obj.get("original_background"),
            "notes": s_obj.get("notes") or "",
        }
        by_id = {e["id"]: e for e in s_obj.get("elements") or []}
        for el in (s_obj.get("elements") or [])[:48]:
            st = el.get("style") or {}
            compact: dict[str, Any] = {
                "id": el["id"],
                "role": el.get("role"),
                "kind": el.get("kind"),
            }
            if el.get("computed"):
                compact["computed"] = True
            if el.get("kind") == "text":
                compact["text"] = str(el.get("text") or "")[:140]
                compact["style"] = {k: st.get(k) for k in ("family", "size", "weight", "color", "align") if st.get(k) is not None}
            elif el.get("src"):
                compact["src"] = el.get("src")
            if el.get("box"):
                compact["box"] = [int(round(float(v))) for v in el["box"]]
            slide_elements_compact.append(compact)

        for sel_el in sel_info.get("elements") or []:
            full = by_id.get(sel_el["id"]) or {}
            item: dict[str, Any] = {
                "id": sel_el["id"],
                "at": sel_el["at"],
                "kind": full.get("kind") or sel_el.get("kind"),
                "role": full.get("role") or sel_el.get("role"),
                "computed": bool(full.get("computed")),
                "box": full.get("box"),
                "style": full.get("style"),
            }
            if full.get("kind") == "text":
                item["text"] = full.get("text")
            if full.get("src"):
                item["src"] = full.get("src")
            if deck_ref is not None and item.get("role") == "figure":
                try:
                    prov = figs.provider_for(deck_ref, full)
                    if prov:
                        item["figure_cache"] = {
                            "name": figs.provider_name(deck_ref, full),
                            "redraw_cmd": f"{_livedeck_cmd_prefix()} fig {shlex.quote(str(target_path))} {shlex.quote(sel_el['at'])}",
                        }
                except Exception:  # noqa: BLE001
                    pass
            selected_details.append(item)

    selection_chip = "nothing selected"
    if slide_info and slide_summary:
        pno = f"p{slide_summary['page']} " if slide_summary.get("page") is not None else ""
        if len(selected_details) == 1:
            selection_chip = f"{pno}{slide_summary['id']} / {selected_details[0]['id']}"
        elif len(selected_details) > 1:
            selection_chip = f"{pno}{slide_summary['id']} / {len(selected_details)} elements"
        else:
            selection_chip = f"{pno}{slide_summary['id']}"

    return {
        "target": str(target_path),
        "dir": str(work_dir),
        "storage": storage,
        "server_url": server_url,
        "ld": _livedeck_cmd_prefix(),
        "theme": theme_summary,
        "outline": outline,
        "slide": slide_summary,
        "selected": selected_details,
        "slide_elements": slide_elements_compact,
        "selection_chip": selection_chip,
        "slides_count": len(all_slides),
    }


def build_prompt(
    ctx: dict[str, Any],
    user_message: str,
    *,
    first_turn: bool = True,
    include_outline: bool = True,
    include_theme: bool = True,
) -> str:
    """Assemble a compact prompt supporting instant zero-tool-call ``livedeck-ops`` JSON edits plus CLI tool escalation."""
    target_q = shlex.quote(ctx["target"])
    ld = ctx["ld"]
    lines: list[str] = []

    if first_turn:
        lines.extend([
            "You are the built-in editing agent inside the Livedeck presentation editor.",
            "",
            "FAST DIRECT MODE (USE THIS FOR ALL DECK/SLIDE/TEXT/STYLE/THEME/NOTES/LAYOUT EDITS — ZERO SHELL COMMANDS):",
            "Do NOT run shell commands or inspect source code when the live deck snapshot below has everything you need.",
            "Instead, reply IMMEDIATELY with ONE fenced ```livedeck-ops JSON block:",
            "```livedeck-ops",
            '{"ops": [ ... ], "reply": "Short 1-sentence summary of what changed."}',
            "```",
            "The editor applies `ops` atomically in 1 ms (one Cmd+Z undo) and shows `reply` to the user.",
            "",
            "VALID OPS (`at` is `\"<slide-id>/<el-id>\"`; `expect` is optional in direct mode):",
            '- `{"op": "set_theme", "theme": {"page_numbers": true|false, "page_number_format": "{i}/{n}", "page_number_style": "text|progress|dots|html", "page_number_color": "#hex", "page_number_track": "rgba(...)", "page_number_radius": 3, "page_number_deco": {"fill":"#hex","radius":8}, "page_number_html": "...", "page_number_css": "...", "page_number_on_title": true|false, "boxes": {"number": [x,y,w,h]}, "roles": {"number": {"align":"center","size":12,"color":"#hex"}}, "colors": {...}, "fonts": {...}, "floor": 14}}`  (canvas is 960x540 pt; `{i}`=slide #, `{n}`=total, `{pct}`=percent; e.g. bottom center: `boxes.number=[430,516,100,18], roles.number.align="center"`; left-to-right progress bar: `page_number_style="progress", boxes.number=[0,535,960,5]`; use `set_box`/`set_style`/`remove_element` on `<slide>/number` for a single slide, or `set_theme` for all slides!)',
            '- `{"op": "set_text", "at": "<slide>/<el>", "text": "..."}`',
            '- `{"op": "set_style", "at": "<slide>/<el>" | "<slide>/*" | "*/*", "role?": "title|body|...", "style": {"family": "sans|serif|mono", "font": "...", "size": 24, "weight": "bold|normal", "italic": true, "underline": true, "color": "#hex", "align": "left|center|right", "leading": 1.3}}`  (`"<slide>/*"` styles all text on a slide in 1 op; `"*/*"` styles all slides; null deletes a key)',
            '- `{"op": "set_box", "at": "<slide>/<el>", "box": [x, y, w, h]}`  (slide canvas is 960x540 pt)',
            '- `{"op": "set_deco", "at": "<slide>/<el>", "deco": {"fill": "#hex", "stroke": "#hex", "width": 2, "radius": 8, "opacity": 0.9, "rotate": 0}}`',
            '- `{"op": "set_background", "slide": "<slide>", "background": "#hex"}`  (or CSS gradient, or null to clear)',
            '- `{"op": "set_notes", "slide": "<slide>", "text": "..."}`',
            '- `{"op": "set_takeaway", "slide": "<slide>", "text": "..."}`, `{"op": "set_cite", "slide": "<slide>", "text": "..."}`',
            '- `{"op": "set_html", "at": "<slide>/<el>", "html": "...", "css": "...", "js": "..."}`',
            '- `{"op": "add_element", "slide": "<slide>", "element": {"id": "...", "type": "text|rect|line|arrow|html", ...}}`, `{"op": "remove_element", "at": "<slide>/<el>"}`',
            '- `{"op": "add_slide", "after": "<slide>", "slide": {...}}`, `{"op": "remove_slide", "slide": "<slide>"}`, `{"op": "move_slide", "slide": "<slide>", "to": 0}`, `{"op": "set_hidden", "slide": "<slide>", "hidden": true}`',
            '- `{"op": "set_meta", "meta": {"title": "..."}}`',
            "",
            "TOOL ESCALATION (ONLY when needed — e.g. editing figure `draw.py` / `settings.json`, redrawing via `livedeck fig`, or inspecting elements on other slides not shown below):",
            f"- Deck: {ctx['target']} (storage: {ctx['storage']}, server: {ctx.get('server_url') or 'local'})",
            f"- CLI: `{ld} show {target_q} <slide-id> --json`, `{ld} op {target_q} '<json>'`, `{ld} fig {target_q} <slide>/<el> ...`",
            "- Never hand-edit a `.html` deck file on disk directly.",
            "",
        ])

    lines.append("LIVE DECK SNAPSHOT:")
    if first_turn or include_theme:
        lines.append("theme: " + json.dumps(ctx.get("theme") or {}, ensure_ascii=False, separators=(",", ":")))
    if first_turn or include_outline:
        lines.append("slides: " + json.dumps(ctx.get("outline") or [], ensure_ascii=False, separators=(",", ":")))

    slide = ctx.get("slide")
    if slide:
        lines.append("current_slide: " + json.dumps(slide, ensure_ascii=False, separators=(",", ":")))
    if ctx.get("selected"):
        lines.append("selected (what 'this'/'these' means): " + json.dumps(ctx["selected"], ensure_ascii=False, separators=(",", ":")))
    if ctx.get("slide_elements"):
        lines.append("current_slide_elements: " + json.dumps(ctx["slide_elements"], ensure_ascii=False, separators=(",", ":")))

    lines.extend(["", "USER REQUEST:", user_message])
    return "\n".join(lines)


def extract_livedeck_ops(text: str) -> tuple[list[dict[str, Any]], str | None] | None:
    """Extract ``(ops_list, reply_text)`` from a ```` ```livedeck-ops ```` (or raw JSON) agent response."""
    if not text:
        return None
    candidates: list[str] = []
    for m in _OPS_FENCE_RE.finditer(text):
        candidates.append(m.group(1).strip())
    stripped = text.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        candidates.append(stripped)

    for raw in candidates:
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("ops"), list):
            ops_list = [o for o in obj["ops"] if isinstance(o, dict) and o.get("op")]
            reply = obj.get("reply")
            reply_str = str(reply).strip() if isinstance(reply, str) and reply.strip() else None
            return ops_list, reply_str
    return None


def _looks_like_ops_payload(text: str) -> bool:
    s = text.lstrip()
    return s.startswith("```livedeck-ops") or s.startswith("```json") or s.startswith('{"ops"') or s.startswith("{\n")


def build_command(
    profile: dict[str, Any],
    prompt: str,
    *,
    session_id: str | None = None,
    ctx: dict[str, Any] | None = None,
    path_env: str | None = None,
) -> tuple[list[str], str | None]:
    """Return ``(argv, stdin_text)`` for invoking ``profile`` non-interactively (one-shot mode)."""
    kind = str(profile.get("kind") or "custom").lower()
    raw_cmd = str(profile.get("command") or profile.get("name") or "")
    exe = resolve_executable(raw_cmd, path_env=path_env) or raw_cmd
    extra = [str(a) for a in (profile.get("args") or [])]
    model = profile.get("model")
    effort = profile.get("effort")

    if kind == "agy":
        argv = [exe, "-p", prompt, "--output-format", "stream-json"]
        if session_id:
            argv.extend(["-r", session_id])
        if model:
            argv.extend(["--model", str(model)])
        if effort:
            argv.extend(["--effort", str(effort)])
        argv.extend(extra)
        return argv, None

    if kind == "claude":
        argv = [exe, "-p", prompt, "--output-format", "stream-json", "--verbose"]
        if session_id:
            argv.extend(["--resume", session_id])
        if model:
            argv.extend(["--model", str(model)])
        argv.extend(extra)
        return argv, None

    if kind == "codex":
        if session_id:
            argv = [exe, "exec", "resume", session_id, "--json"]
        else:
            argv = [exe, "exec", "--json"]
        if model:
            argv.extend(["-m", str(model)])
        argv.extend(extra)
        argv.append(prompt)
        return argv, None

    # Custom CLI adapter: supports placeholders in args / resume_args or stdin
    template = profile.get("resume_args") if (session_id and isinstance(profile.get("resume_args"), list)) else extra
    mapping = {
        "prompt": prompt,
        "session_id": session_id or "",
        "deck": (ctx or {}).get("target", ""),
        "dir": (ctx or {}).get("dir", ""),
        "server": (ctx or {}).get("server_url") or "",
    }
    used_prompt = False
    argv = [exe]
    for item in template:
        s = str(item)
        if "{prompt}" in s:
            used_prompt = True
        for k, v in mapping.items():
            s = s.replace("{" + k + "}", str(v))
        argv.append(s)
    stdin_text: str | None = None
    if profile.get("stdin"):
        stdin_text = prompt
    elif not used_prompt:
        argv.append(prompt)
    return argv, stdin_text


def build_warm_agy_command(profile: dict[str, Any], *, path_env: str | None = None) -> list[str]:
    """Build argv for a persistent warm ``agy`` NDJSON stream worker (zero cold start across turns)."""
    raw_cmd = str(profile.get("command") or profile.get("name") or "agy")
    exe = resolve_executable(raw_cmd, path_env=path_env) or raw_cmd
    extra = [str(a) for a in (profile.get("args") or [])]
    model = profile.get("model")
    effort = profile.get("effort")
    argv = [exe, "-p", "", "--input-format", "stream-json", "--output-format", "stream-json"]
    if model:
        argv.extend(["--model", str(model)])
    if effort:
        argv.extend(["--effort", str(effort)])
    argv.extend(extra)
    return argv


def parse_stream_line(kind: str, line: str) -> dict[str, Any]:
    """Parse one stdout line from an agent CLI into normalized delta fields.

    Returned dict may include: ``event``, ``session_id``, ``text_delta``, ``final_text``, ``activity``, ``error``, ``done``.
    """
    raw = line.rstrip("\r\n")
    if not raw.strip():
        return {}
    kind = (kind or "custom").lower()
    if kind not in ("agy", "claude", "codex"):
        return {"text_delta": raw + "\n"}

    try:
        obj = json.loads(raw)
    except ValueError:
        return {}
    if not isinstance(obj, dict):
        return {}

    out: dict[str, Any] = {}

    if kind == "agy":
        ev = obj.get("event")
        if ev:
            out["event"] = str(ev)
        if obj.get("conversation_id"):
            out["session_id"] = str(obj["conversation_id"])
        if ev == "step_update" and isinstance(obj.get("step_update"), dict):
            u = obj["step_update"]
            if u.get("conversation_id"):
                out["session_id"] = str(u["conversation_id"])
            st = str(u.get("step_type") or "")
            if st == "agent_response":
                delta = u.get("text_delta")
                if isinstance(delta, str) and delta:
                    out["text_delta"] = delta
                out["activity"] = ""
            elif st in ("planner_response", "thinking"):
                out["activity"] = "Thinking…"
            elif st == "error_message":
                err_txt = str(u.get("error") or u.get("text") or u.get("message") or "").strip()
                out["activity"] = f"Retrying after API error ({err_txt[:60]})…" if err_txt else "API busy, retrying…"
            elif st and st != "user_input":
                summary = str(u.get("tool_summary") or u.get("toolSummary") or u.get("summary") or "").strip()
                label = summary or st.replace("_", " ").strip()
                out["activity"] = f"Running {label}…"
                out["tool_used"] = True
        elif ev == "result" and isinstance(obj.get("result"), dict):
            r = obj["result"]
            out["done"] = True
            if r.get("conversation_id"):
                out["session_id"] = str(r["conversation_id"])
            if isinstance(r.get("response"), str):
                out["final_text"] = r["response"]
            status = str(r.get("status") or "").upper()
            if status and status not in ("SUCCESS", "OK"):
                out["error"] = str(r.get("error") or r.get("message") or f"agent exited with status {status}")
            out["activity"] = ""
        return out

    if kind == "claude":
        if obj.get("session_id"):
            out["session_id"] = str(obj["session_id"])
        typ = obj.get("type")
        if typ == "assistant" and isinstance(obj.get("message"), dict):
            content = obj["message"].get("content")
            if isinstance(content, list):
                texts: list[str] = []
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "text" and isinstance(block.get("text"), str):
                        texts.append(block["text"])
                    elif block.get("type") == "tool_use":
                        tname = str(block.get("name") or "tool")
                        out["activity"] = f"Running {tname}…"
                        out["tool_used"] = True
                if texts:
                    out["final_text"] = "".join(texts)
        elif typ == "content_block_delta" and isinstance(obj.get("delta"), dict):
            d = obj["delta"]
            if d.get("type") == "text_delta" and isinstance(d.get("text"), str):
                out["text_delta"] = d["text"]
        elif typ == "result":
            out["done"] = True
            if isinstance(obj.get("result"), str):
                out["final_text"] = obj["result"]
            if obj.get("is_error"):
                out["error"] = str(obj.get("result") or "claude returned an error")
            out["activity"] = ""
        return out

    if kind == "codex":
        typ = obj.get("type")
        if typ == "thread.started" and obj.get("thread_id"):
            out["session_id"] = str(obj["thread_id"])
        elif typ in ("item.started", "item.updated", "item.completed") and isinstance(obj.get("item"), dict):
            item = obj["item"]
            itype = item.get("type")
            if itype == "agent_message" and isinstance(item.get("text"), str):
                if typ == "item.completed":
                    out["final_text"] = item["text"]
                    out["activity"] = ""
                else:
                    out["text_delta"] = item["text"]
            elif itype == "command_execution":
                cmd_s = str(item.get("command") or "command")
                out["activity"] = "" if typ == "item.completed" else f"Running {cmd_s[:48]}…"
                out["tool_used"] = True
            elif itype == "reasoning":
                out["activity"] = "Thinking…"
        elif typ in ("error", "turn.failed"):
            err = obj.get("error")
            msg = err.get("message") if isinstance(err, dict) else (obj.get("message") or str(err or "codex failed"))
            out["error"] = str(msg)
            out["activity"] = ""
        return out

    return out


class _WarmAgyWorker:
    """Persistent ``agy --input-format stream-json --output-format stream-json`` child process."""

    def __init__(self, key: tuple, argv: list[str], cwd: str, env: dict[str, str]):
        self.key = key
        self.argv = argv
        self.cwd = cwd
        self.env = env
        self.proc: subprocess.Popen | None = None
        self.conversation_id: str | None = None
        self.turns: int = 0
        self.last_outline_sig: str = ""
        self.last_theme_sig: str = ""
        self.stderr_lines: list[str] = []
        self._lock = threading.Lock()
        self.ready = False

    def start(self) -> bool:
        with self._lock:
            if self.proc is not None and self.proc.poll() is None:
                return self.ready
            try:
                proc = subprocess.Popen(
                    self.argv,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    cwd=self.cwd,
                    env=self.env,
                )
            except OSError:
                return False
            self.proc = proc
            self.stderr_lines.clear()

            def drain_err() -> None:
                if proc.stderr is None:
                    return
                try:
                    for ln in proc.stderr:
                        self.stderr_lines.append(ln.rstrip("\r\n"))
                        if len(self.stderr_lines) > 40:
                            del self.stderr_lines[0]
                except OSError:
                    pass

            threading.Thread(target=drain_err, daemon=True).start()

            # Read until the initial `init` event so the worker is truly warm and verify it stays alive
            if proc.stdout is None:
                self.close()
                return False
            for line in proc.stdout:
                parsed = parse_stream_line("agy", line)
                if parsed.get("session_id"):
                    self.conversation_id = parsed["session_id"]
                if parsed.get("event") == "init":
                    # Small yield to verify a mock/incompatible script didn't exit right after init
                    time.sleep(0.05)
                    if proc.poll() is not None:
                        self.close()
                        return False
                    self.ready = True
                    return True
                if parsed.get("done") or parsed.get("error"):
                    self.close()
                    return False
            self.close()
            return False

    def is_alive(self) -> bool:
        return self.ready and self.proc is not None and self.proc.poll() is None

    def send_turn(self, prompt: str, on_event: Callable[[dict[str, Any]], None]) -> tuple[str, str | None, bool]:
        """Send one user turn on stdin and read until ``event == 'result'``.

        Returns ``(text, error, used_tools)``.
        """
        proc = self.proc
        if proc is None or proc.poll() is not None or proc.stdin is None or proc.stdout is None:
            raise RuntimeError("warm worker is not running")
        payload = json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False)
        proc.stdin.write(payload + "\n")
        proc.stdin.flush()

        streamed = ""
        final_text: str | None = None
        err: str | None = None
        used_tools = False
        got_result = False

        for line in proc.stdout:
            parsed = parse_stream_line("agy", line)
            if not parsed:
                continue
            if parsed.get("session_id"):
                self.conversation_id = parsed["session_id"]
            if parsed.get("tool_used"):
                used_tools = True
            if parsed.get("text_delta"):
                streamed += parsed["text_delta"]
            if "final_text" in parsed and parsed["final_text"] is not None:
                final_text = parsed["final_text"]
            if parsed.get("error"):
                err = parsed["error"]
            on_event(parsed)
            if parsed.get("done"):
                got_result = True
                break

        if not got_result:
            rc = proc.wait()
            err_tail = "\n".join(ln for ln in self.stderr_lines[-6:] if ln.strip())
            err = err or err_tail or f"agy stream exited unexpectedly (code {rc})"
            self.ready = False
        else:
            self.turns += 1

        display = (final_text if (final_text and len(final_text) >= len(streamed)) else streamed).strip()
        return display, err, used_tools

    def close(self) -> None:
        proc = self.proc
        self.proc = None
        self.ready = False
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except OSError:
            pass
        if proc.poll() is None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    proc.kill()
            except OSError:
                pass


class AgentRunner:
    """Manages one chat session, optional warm ``agy`` worker, and active CLI subprocess for a Livedeck :class:`Session`."""

    def __init__(self, on_change: Callable[[], None], apply_ops: Callable[[list[dict[str, Any]]], dict] | None = None):
        self._lock = threading.RLock()
        self._on_change = on_change
        self._apply_ops = apply_ops
        self.messages: list[dict[str, Any]] = []
        self.sessions: dict[str, str] = {}              # agent_name -> CLI conversation/session id
        self.active_agent: str | None = None
        self.running: bool = False
        self._proc: subprocess.Popen | None = None
        self._warm: _WarmAgyWorker | None = None
        self._warm_disabled_cmds: set[str] = set()
        self._warm_lock = threading.Lock()
        self._cancelled: bool = False
        self._thread: threading.Thread | None = None

    def _notify(self) -> None:
        try:
            self._on_change()
        except Exception:  # noqa: BLE001
            pass

    def config_info(self) -> dict[str, Any]:
        cfg = load_config()
        with self._lock:
            active = self.active_agent if self.active_agent in cfg["agents"] else cfg["default"]
        return {
            "default": cfg["default"],
            "active": active,
            "config_path": cfg["config_path"],
            "config_exists": cfg["config_exists"],
            "config_error": cfg["config_error"],
            "agents": [
                {
                    "name": a["name"],
                    "kind": a.get("kind") or "custom",
                    "label": a.get("label") or a["name"],
                    "command": a.get("command") or a["name"],
                    "available": bool(a.get("available")),
                    "model": a.get("model"),
                }
                for a in cfg["agents"].values()
            ],
        }

    def snapshot(self) -> dict[str, Any]:
        cfg = self.config_info()
        with self._lock:
            return {
                "running": self.running,
                "active_agent": cfg["active"],
                "default_agent": cfg["default"],
                "config_path": cfg["config_path"],
                "config_exists": cfg["config_exists"],
                "config_error": cfg["config_error"],
                "agents": cfg["agents"],
                "sessions": dict(self.sessions),
                "messages": copy.deepcopy(self.messages[-MAX_MESSAGES:]),
            }

    def _should_use_warm(self, profile: dict[str, Any]) -> bool:
        if str(profile.get("kind") or "").lower() != "agy":
            return False
        if not profile.get("warm_stream", False):
            return False
        cmd = str(profile.get("resolved_command") or profile.get("command") or "")
        return cmd not in self._warm_disabled_cmds

    def _make_env(self, profile: dict[str, Any], ctx: dict[str, Any]) -> dict[str, str]:
        env = dict(os.environ)
        env["PATH"] = augmented_path(env.get("PATH"))
        env["LIVEDECK_DECK"] = ctx["target"]
        if ctx.get("server_url"):
            env["LIVEDECK_SERVER_URL"] = ctx["server_url"]
        if isinstance(profile.get("env"), dict):
            for k, v in profile["env"].items():
                env[str(k)] = str(v)
        return env

    def _ensure_warm(self, profile: dict[str, Any], ctx: dict[str, Any]) -> _WarmAgyWorker | None:
        if not self._should_use_warm(profile):
            return None
        env = self._make_env(profile, ctx)
        argv = build_warm_agy_command(profile, path_env=env["PATH"])
        cwd = str(profile.get("cwd") or ctx.get("dir") or os.getcwd())
        if not Path(cwd).is_dir():
            cwd = os.getcwd()
        key = (profile["name"], tuple(argv), cwd, ctx["target"])
        with self._warm_lock:
            if self._warm is not None and self._warm.key == key and self._warm.is_alive():
                return self._warm
            if self._warm is not None:
                self._warm.close()
                self._warm = None
            worker = _WarmAgyWorker(key, argv, cwd, env)
            if worker.start():
                self._warm = worker
                return worker
            cmd = str(profile.get("resolved_command") or profile.get("command") or "")
            if cmd:
                self._warm_disabled_cmds.add(cmd)
            return None

    def prewarm(self, ctx: dict[str, Any], agent_name: str | None = None) -> bool:
        """Pre-spawn the warm ``agy`` worker in the background (e.g. when the user opens the Agent panel)."""
        cfg = load_config()
        chosen = (agent_name or self.active_agent or cfg["default"]).strip()
        profile = cfg["agents"].get(chosen)
        if not profile or not profile.get("available") or not self._should_use_warm(profile):
            return False

        def bg() -> None:
            if self.running:
                return
            self._ensure_warm(profile, ctx)

        threading.Thread(target=bg, daemon=True).start()
        return True

    def send(
        self,
        prompt: str,
        *,
        ctx: dict[str, Any],
        agent_name: str | None = None,
        new_chat: bool = False,
    ) -> dict[str, Any]:
        text = str(prompt or "").strip()
        if not text:
            raise ValueError("prompt cannot be empty")
        cfg = load_config()
        chosen_name = (agent_name or self.active_agent or cfg["default"]).strip()
        profile = cfg["agents"].get(chosen_name)
        if not profile:
            raise ValueError(f"unknown agent profile {chosen_name!r}; configured: {', '.join(cfg['agents']) or 'none'}")
        if not profile.get("available"):
            raise ValueError(
                f"agent CLI {profile.get('command')!r} was not found on PATH; "
                f"install it or configure another CLI in {cfg['config_path']}"
            )

        with self._lock:
            if self.running:
                raise RuntimeError("an agent turn is already running; wait for it to finish or click Stop")
            if new_chat:
                self.messages.clear()
                self.sessions.clear()
                self._close_warm()
            self.active_agent = chosen_name
            prior_session = self.sessions.get(chosen_name)
            first_turn = not bool(prior_session)

            user_msg = {
                "id": uuid.uuid4().hex[:10],
                "role": "user",
                "text": text,
                "agent": chosen_name,
                "selection": ctx.get("selection_chip") or "",
                "at": _now(),
            }
            asst_msg = {
                "id": uuid.uuid4().hex[:10],
                "role": "assistant",
                "text": "",
                "agent": chosen_name,
                "status": "running",
                "activity": f"Thinking ({profile.get('label') or chosen_name})…",
                "error": None,
                "duration_s": None,
                "at": _now(),
            }
            self.messages.append(user_msg)
            self.messages.append(asst_msg)
            self.messages = self.messages[-MAX_MESSAGES:]
            self.running = True
            self._cancelled = False
            msg_id = asst_msg["id"]

        self._notify()

        t = threading.Thread(
            target=self._run_worker,
            args=(msg_id, profile, text, first_turn, prior_session, ctx),
            daemon=True,
        )
        with self._lock:
            self._thread = t
        t.start()
        return {"ok": True, "message_id": msg_id, "agent": chosen_name}

    def _update_message(self, msg_id: str, **updates: Any) -> None:
        with self._lock:
            for m in reversed(self.messages):
                if m.get("id") == msg_id:
                    m.update(updates)
                    break
        self._notify()

    def _apply_direct_ops(self, ops_list: list[dict[str, Any]]) -> tuple[dict | None, str | None]:
        if not ops_list or self._apply_ops is None:
            return None, None
        try:
            res = self._apply_ops(ops_list)
            return res, None
        except Exception as exc:  # noqa: BLE001
            msg = getattr(exc, "message", None) or str(exc)
            return None, str(msg)

    def _run_worker(
        self,
        msg_id: str,
        profile: dict[str, Any],
        user_text: str,
        first_turn: bool,
        prior_session: str | None,
        ctx: dict[str, Any],
    ) -> None:
        t0 = time.monotonic()

        # Fast path: persistent warm `agy` stream-json process (0 ms cold start on turns 2+ or when pre-warmed)
        warm = self._ensure_warm(profile, ctx)
        if warm is not None:
            self._run_warm_turn(msg_id, profile, warm, user_text, ctx, t0)
            return

        # Standard one-shot CLI path (`agy` fallback, `claude`, `codex`, `custom`)
        full_prompt = build_prompt(ctx, user_text, first_turn=first_turn)
        self._run_oneshot_turn(msg_id, profile, full_prompt, prior_session, ctx, t0)

    def _run_warm_turn(
        self,
        msg_id: str,
        profile: dict[str, Any],
        warm: _WarmAgyWorker,
        user_text: str,
        ctx: dict[str, Any],
        t0: float,
    ) -> None:
        first_turn = warm.turns == 0
        outline_sig = json.dumps(ctx.get("outline") or [], ensure_ascii=False, separators=(",", ":"))
        theme_sig = json.dumps(ctx.get("theme") or {}, ensure_ascii=False, separators=(",", ":"))
        prompt = build_prompt(
            ctx,
            user_text,
            first_turn=first_turn,
            include_outline=first_turn or outline_sig != warm.last_outline_sig,
            include_theme=first_turn or theme_sig != warm.last_theme_sig,
        )
        warm.last_outline_sig = outline_sig
        warm.last_theme_sig = theme_sig
        streamed_buf = [""]

        def on_event(parsed: dict[str, Any]) -> None:
            changed = False
            if parsed.get("text_delta"):
                streamed_buf[0] += parsed["text_delta"]
                changed = True
            if "activity" in parsed:
                changed = True
            if not changed:
                return
            is_ops = _looks_like_ops_payload(streamed_buf[0])
            with self._lock:
                for m in reversed(self.messages):
                    if m.get("id") == msg_id:
                        if is_ops:
                            m["activity"] = "Preparing edits…"
                        else:
                            m["text"] = streamed_buf[0]
                            if "activity" in parsed:
                                m["activity"] = parsed["activity"]
                        break
            self._notify()

        try:
            display_text, stream_error, used_tools = warm.send_turn(prompt, on_event)
            # If the agent returned a direct livedeck-ops block, apply it in-process (1 ms, 1 Cmd+Z undo)
            if not stream_error and not self._cancelled:
                extracted = extract_livedeck_ops(display_text)
                if extracted is not None:
                    ops_list, reply_text = extracted
                    if ops_list:
                        self._update_message(msg_id, activity="Applying edits…")
                        res, apply_err = self._apply_direct_ops(ops_list)
                        if apply_err and warm.is_alive() and not self._cancelled:
                            # One fast self-repair turn inside the same warm session
                            self._update_message(msg_id, activity="Fixing op error…")
                            streamed_buf[0] = ""
                            repair_prompt = (
                                f"Applying your livedeck-ops failed with: {apply_err}\n"
                                "Return ONLY a corrected ```livedeck-ops JSON block with valid ops and reply."
                            )
                            display_text, stream_error, _ = warm.send_turn(repair_prompt, on_event)
                            if not stream_error:
                                ext2 = extract_livedeck_ops(display_text)
                                if ext2 is not None:
                                    ops_list, reply_text = ext2
                                    res, apply_err = self._apply_direct_ops(ops_list)
                        if apply_err:
                            stream_error = f"Edit rejected: {apply_err}"
                        elif reply_text:
                            display_text = reply_text
                        elif res and res.get("summary"):
                            display_text = f"Applied: {res['summary']}"
                    elif reply_text:
                        display_text = reply_text
        except Exception as exc:  # noqa: BLE001
            display_text, stream_error = "", str(exc)
            self._close_warm()
        finally:
            with self._lock:
                was_cancelled = self._cancelled
                self.running = False
                if warm.conversation_id and not was_cancelled:
                    self.sessions[profile["name"]] = warm.conversation_id

        elapsed = round(time.monotonic() - t0, 1)
        if was_cancelled:
            self._update_message(msg_id, text=display_text, status="cancelled", activity="", error=None, duration_s=elapsed)
        elif stream_error:
            self._update_message(msg_id, text=display_text, status="error", activity="", error=stream_error, duration_s=elapsed)
        else:
            self._update_message(msg_id, text=display_text or "(done)", status="done", activity="", error=None, duration_s=elapsed)

    def _run_oneshot_turn(
        self,
        msg_id: str,
        profile: dict[str, Any],
        full_prompt: str,
        prior_session: str | None,
        ctx: dict[str, Any],
        t0: float,
    ) -> None:
        env = self._make_env(profile, ctx)
        kind = str(profile.get("kind") or "custom").lower()
        argv, stdin_text = build_command(
            profile, full_prompt, session_id=prior_session, ctx=ctx, path_env=env["PATH"]
        )
        cwd = str(profile.get("cwd") or ctx.get("dir") or os.getcwd())
        if not Path(cwd).is_dir():
            cwd = os.getcwd()

        stderr_lines: list[str] = []
        streamed_text = ""
        final_text: str | None = None
        stream_error: str | None = None
        captured_sid: str | None = prior_session

        try:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                cwd=cwd,
                env=env,
            )
            with self._lock:
                self._proc = proc
        except OSError as exc:
            with self._lock:
                self.running = False
                self._proc = None
            self._update_message(
                msg_id,
                status="error",
                activity="",
                error=f"failed to start {argv[0]}: {exc}",
                duration_s=round(time.monotonic() - t0, 1),
            )
            return

        if stdin_text is not None and proc.stdin is not None:
            try:
                proc.stdin.write(stdin_text)
                proc.stdin.close()
            except OSError:
                pass

        def drain_stderr() -> None:
            if proc.stderr is None:
                return
            try:
                for ln in proc.stderr:
                    stderr_lines.append(ln.rstrip("\r\n"))
                    if len(stderr_lines) > 40:
                        del stderr_lines[0]
            except OSError:
                pass

        err_thread = threading.Thread(target=drain_stderr, daemon=True)
        err_thread.start()

        try:
            if proc.stdout is not None:
                for line in proc.stdout:
                    parsed = parse_stream_line(kind, line)
                    if not parsed:
                        continue
                    changed = False
                    if parsed.get("session_id"):
                        captured_sid = parsed["session_id"]
                    if parsed.get("text_delta"):
                        streamed_text += parsed["text_delta"]
                        changed = True
                    if "final_text" in parsed and parsed["final_text"] is not None:
                        final_text = parsed["final_text"]
                        if not streamed_text:
                            streamed_text = final_text
                            changed = True
                    if parsed.get("error"):
                        stream_error = parsed["error"]
                        changed = True
                    if "activity" in parsed:
                        changed = True
                    if changed:
                        is_ops = _looks_like_ops_payload(streamed_text)
                        with self._lock:
                            for m in reversed(self.messages):
                                if m.get("id") == msg_id:
                                    if is_ops:
                                        m["activity"] = "Preparing edits…"
                                    else:
                                        m["text"] = streamed_text
                                        if "activity" in parsed:
                                            m["activity"] = parsed["activity"]
                                    break
                        self._notify()
            rc = proc.wait()
        finally:
            err_thread.join(timeout=1.0)
            with self._lock:
                was_cancelled = self._cancelled
                self._proc = None
                self.running = False
                if captured_sid and not was_cancelled:
                    self.sessions[profile["name"]] = captured_sid

        elapsed = round(time.monotonic() - t0, 1)
        display_text = (final_text if (final_text and len(final_text) >= len(streamed_text)) else streamed_text).strip()

        if was_cancelled:
            self._update_message(
                msg_id,
                text=display_text,
                status="cancelled",
                activity="",
                error=None,
                duration_s=elapsed,
            )
            return

        if stream_error or rc != 0:
            err_tail = "\n".join(ln for ln in stderr_lines[-6:] if ln.strip())
            err_msg = stream_error or err_tail or f"{profile['name']} exited with code {rc}"
            self._update_message(
                msg_id,
                text=display_text,
                status="error",
                activity="",
                error=err_msg,
                duration_s=elapsed,
            )
            return

        # Support fast direct livedeck-ops from claude / codex / one-shot agy too!
        extracted = extract_livedeck_ops(display_text)
        if extracted is not None:
            ops_list, reply_text = extracted
            if ops_list:
                res, apply_err = self._apply_direct_ops(ops_list)
                if apply_err:
                    self._update_message(
                        msg_id,
                        text=reply_text or "",
                        status="error",
                        activity="",
                        error=f"Edit rejected: {apply_err}",
                        duration_s=elapsed,
                    )
                    return
                if reply_text:
                    display_text = reply_text
                elif res and res.get("summary"):
                    display_text = f"Applied: {res['summary']}"
            elif reply_text:
                display_text = reply_text

        self._update_message(
            msg_id,
            text=display_text or "(done)",
            status="done",
            activity="",
            error=None,
            duration_s=elapsed,
        )

    def _close_warm(self) -> None:
        with self._warm_lock:
            w = self._warm
            self._warm = None
        if w is not None:
            w.close()

    def cancel(self) -> dict[str, Any]:
        with self._lock:
            proc = self._proc
            running = self.running
            if not running:
                return {"cancelled": False}
            self._cancelled = True
        if proc is not None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
            except OSError:
                pass
        else:
            # Running inside warm worker: kill the warm worker so the blocked turn aborts cleanly
            self._close_warm()
        self._notify()
        return {"cancelled": True}

    def reset(self, *, cancel_running: bool = True) -> dict[str, Any]:
        if cancel_running:
            self.cancel()
        self._close_warm()
        with self._lock:
            self.messages.clear()
            self.sessions.clear()
        self._notify()
        return {"reset": True}

    def close(self) -> None:
        self.cancel()
        self._close_warm()
