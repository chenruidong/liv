"""Built-in editor agent harness: configurable CLI runner (default ``agy``) with warm streaming, fast direct ops, session resume, and live deck context.

Configuration lives in ``~/.config/liv/agent.json`` (overridable via ``LIV_AGENT_CONFIG`` or
``$XDG_CONFIG_HOME/liv/agent.json``).  Works out of the box with zero configuration, defaulting to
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

from . import yamlio

ENV_AGENT_CONFIG = "LIV_AGENT_CONFIG"
DEFAULT_AGENT = "agy"
DEFAULT_AGY_MODEL = "claude-sonnet-5-5-low"
MAX_MESSAGES = 80
MAX_SLIDE_LINT = 20
CHOICE_FILE = "agent-choice.json"                   # under model.cache_dir(): the panel's model / effort per agent
CATALOG_TTL_S = 1800.0

# `--effort` levels accepted by `claude` (2.1.x) and `agy` (1.5.x); codex takes its levels from its model catalog.
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
_EFFORT_SUFFIX_RE = re.compile(r"^(?P<base>.+)-(?P<effort>low|medium|high|xhigh|max)$")
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@\[\]-]{0,127}$")

# Claude Code `--model` aliases (code.claude.com/docs/en/model-config): each resolves to the latest model of its
# family for the account's provider; all four take every `--effort` level.  `default` (the account's runtime default)
# is what passing nothing does already, so it is the panel's Default; `best`, `opusplan` and `[1m]` add nothing in `-p`.
CLAUDE_MODELS: list[dict[str, Any]] = [
    {"id": "sonnet", "label": "Sonnet", "efforts": list(EFFORT_LEVELS)},
    {"id": "opus", "label": "Opus", "efforts": list(EFFORT_LEVELS)},
    {"id": "haiku", "label": "Haiku", "efforts": list(EFFORT_LEVELS)},
    {"id": "fable", "label": "Fable (may bill usage credits)", "efforts": list(EFFORT_LEVELS)},
]
# `agy models` when it cannot be asked (offline): the families of the built-in default.
AGY_FALLBACK_LISTING = "\n".join(
    f"claude-{fam}-5-5-{lvl}\tClaude {fam.title()} 5.5 ({lvl.title()})"
    for fam in ("sonnet", "opus") for lvl in ("low", "medium", "high")
)

_OPS_FENCE_RE = re.compile(r"```(?:liv-ops|json)\s*\n?(.*?)```", re.S | re.I)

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
        # codex 0.174 removed `--full-auto` (it was this sandbox); both are accepted by `exec` and `exec resume`, and
        # a deck folder need not be a trusted git repository.  The sandbox keeps the network off, so the agent's `liv`
        # commands cannot reach the editor's server on 127.0.0.1: agent.json can add
        # `-c sandbox_workspace_write.network_access=true`.
        "args": ["-c", 'sandbox_mode="workspace-write"', "--skip-git-repo-check"],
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
    return base / "liv" / "agent.json"


def augmented_path(base_path: str | None = None) -> str:
    """Ensure user/Homebrew CLI bins are searchable even when launched from macOS Finder (``Liv.app``)."""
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
    """Load built-in agent profiles merged with ``~/.config/liv/agent.json``."""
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


# --------------------------------------------------------------------------------------- models and effort ---
def parse_agy_models(text: str) -> list[dict[str, Any]]:
    """Group ``agy models`` lines (``<id>\\t<label>``) into families whose levels are the ids' effort suffixes.

    ``claude-sonnet-5-5-low`` and ``claude-sonnet-5-5-high`` become one model ``claude-sonnet-5-5`` with efforts
    ``[low, high]`` and ``variants`` mapping each level to the id agy lists; an id with no level suffix
    (``gemini-pro-orchestrator``) is a model of its own with no efforts.
    """
    fams: dict[str, dict[str, Any]] = {}
    for line in (text or "").splitlines():
        if "\t" not in line:
            continue
        mid, label = (part.strip() for part in line.split("\t", 1))
        if not _SAFE_ID_RE.match(mid):
            continue
        m = _EFFORT_SUFFIX_RE.match(mid)
        base, lvl = (m.group("base"), m.group("effort")) if m else (mid, None)
        fam = fams.setdefault(base, {"id": base, "label": re.sub(r"\s*\([^)]*\)\s*$", "", label) or base,
                                     "efforts": [], "variants": {}, "plain": False})
        if lvl:
            fam["variants"][lvl] = mid
        else:
            fam["plain"] = True
    out = []
    for fam in fams.values():
        fam["efforts"] = [lvl for lvl in EFFORT_LEVELS if lvl in fam["variants"]]
        out.append(fam)
    return out


def parse_codex_models(text: str) -> list[dict[str, Any]]:
    """The listed models of ``codex debug models`` (JSON) with the reasoning levels each one supports."""
    try:
        raw = json.loads(text or "")
    except ValueError:
        return []
    items = raw.get("models") if isinstance(raw, dict) else raw
    out = []
    for m in items if isinstance(items, list) else []:
        if not isinstance(m, dict) or m.get("visibility", "list") != "list":
            continue
        slug = str(m.get("slug") or "")
        if not _SAFE_ID_RE.match(slug):
            continue
        levels = [str(lv.get("effort")) for lv in m.get("supported_reasoning_levels") or []
                  if isinstance(lv, dict) and _SAFE_ID_RE.match(str(lv.get("effort") or ""))]
        out.append({"id": slug, "label": str(m.get("display_name") or slug), "efforts": levels,
                    "default_effort": m.get("default_reasoning_level")})
    return out


def _config_models(spec: Any) -> list[dict[str, Any]] | None:
    """``models`` from agent.json: ``["id", ...]`` or ``[{"id", "label"?, "efforts"?}, ...]``; None when not given."""
    if not isinstance(spec, list):
        return None
    out = []
    for item in spec:
        entry = {"id": item} if isinstance(item, str) else item
        if not isinstance(entry, dict) or not _SAFE_ID_RE.match(str(entry.get("id") or "")):
            continue
        efforts = entry.get("efforts")
        out.append({"id": str(entry["id"]), "label": str(entry.get("label") or entry["id"]),
                    "efforts": [str(e) for e in efforts if _SAFE_ID_RE.match(str(e))] if isinstance(efforts, list) else []})
    return out


def _run_listing(argv: list[str], timeout: float = 15.0) -> tuple[str, str | None]:
    env = dict(os.environ)
    env["PATH"] = augmented_path(env.get("PATH"))
    try:
        res = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env,
                             stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired) as exc:
        return "", f"{' '.join(argv[1:])}: {exc}"
    if res.returncode != 0:
        tail = (res.stderr or res.stdout or "").strip().splitlines()[-1:] or [f"exit {res.returncode}"]
        return res.stdout or "", f"{' '.join(argv[1:])}: {tail[0][:160]}"
    return res.stdout or "", None


def model_catalog(profile: dict[str, Any], *, discover: bool = True) -> dict[str, Any]:
    """The models and effort levels the panel offers for ``profile``.

    ``{"models": [{"id", "label", "efforts", ...}], "source", "error", "complete"}``: from ``models`` in agent.json
    when the profile gives them, Claude Code's aliases for ``claude``, ``agy models`` for ``agy`` and ``codex debug
    models`` for ``codex`` (asked only when ``discover``; otherwise ``complete`` is False and the list is the
    fallback), nothing for a custom CLI.
    """
    kind = str(profile.get("kind") or "custom").lower()
    configured = _config_models(profile.get("models"))
    if configured is not None:
        return {"models": configured, "source": "agent.json", "error": None, "complete": True}
    exe = str(profile.get("resolved_command") or profile.get("command") or "")
    if kind == "claude":
        return {"models": copy.deepcopy(CLAUDE_MODELS), "source": "Claude Code aliases", "error": None, "complete": True}
    if kind == "agy":
        if discover and exe:
            text, err = _run_listing([exe, "models"])
            models = parse_agy_models(text)
            if models:
                return {"models": models, "source": "agy models", "error": None, "complete": True}
            return {"models": parse_agy_models(AGY_FALLBACK_LISTING), "source": "fallback",
                    "error": err or "agy models listed nothing", "complete": True}
        return {"models": parse_agy_models(AGY_FALLBACK_LISTING), "source": "fallback", "error": None, "complete": False}
    if kind == "codex":
        if discover and exe:
            text, err = _run_listing([exe, "debug", "models"], timeout=10.0)
            models = parse_codex_models(text)
            if models:
                return {"models": models, "source": "codex debug models", "error": None, "complete": True}
            return {"models": [], "source": "fallback", "error": err or "codex debug models listed nothing", "complete": True}
        return {"models": [], "source": "fallback", "error": None, "complete": False}
    return {"models": [], "source": "none", "error": None, "complete": True}


def _default_family(profile: dict[str, Any], models: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, str | None]:
    """For agy: the family of the profile's own model and the level its id names (``claude-sonnet-5-5-low``)."""
    pm = str(profile.get("model") or "")
    for fam in models:
        for lvl, mid in (fam.get("variants") or {}).items():
            if mid == pm:
                return fam, lvl
        if fam["id"] == pm:
            return fam, None
    return None, None


def selection_options(profile: dict[str, Any], catalog: dict[str, Any]) -> dict[str, Any]:
    """What the panel's Default entries mean for ``profile`` and which levels go with the Default model."""
    kind = str(profile.get("kind") or "custom").lower()
    models = catalog.get("models") or []
    pm, pe = profile.get("model"), profile.get("effort")
    default_efforts: list[str] = []
    default_effort_label = str(pe) if pe else None
    default_model_name = str(pm) if pm else None
    if kind == "agy":
        fam, lvl = _default_family(profile, models)
        if fam is not None:
            default_efforts = list(fam.get("efforts") or [])
            default_effort_label = default_effort_label or lvl
            default_model_name = fam.get("label") or default_model_name
        elif not pm:
            default_efforts = list(EFFORT_LEVELS)
    elif kind == "claude":
        default_efforts = list(EFFORT_LEVELS)
    elif kind == "codex":
        known = next((m for m in models if m["id"] == pm), None)
        if known is not None:
            default_efforts = list(known.get("efforts") or [])
        elif models:                                          # the CLI's own model: offer what every model takes
            sets = [set(m.get("efforts") or []) for m in models]
            common = set.intersection(*sets) if sets else set()
            order = [e for m in models for e in m.get("efforts") or []]
            default_efforts = [e for e in dict.fromkeys(order) if e in common]
    return {
        "default_model_label": str(pm) if pm else None,
        "default_model_name": default_model_name,           # how the panel names it (agy: the family's label)
        "default_effort_label": default_effort_label,
        "default_efforts": default_efforts,
        "supports_selection": kind in ("agy", "claude", "codex") and bool(models or default_efforts),
    }


def effective_profile(
    profile: dict[str, Any],
    model: str | None,
    effort: str | None,
    catalog: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return ``profile`` with the panel's choice applied to ``model`` / ``effort`` as its CLI takes them.

    ``None`` for both returns the profile unchanged (the command is the one the profile alone builds). Raises
    ``ValueError`` for a model the catalog does not list or a level the model does not take: two CLIs would
    carry on silently (``claude`` ignores an unknown ``--effort``, codex runs an unsupported level as its default).
    """
    model = (str(model).strip() or None) if model is not None else None
    effort = (str(effort).strip().lower() or None) if effort is not None else None
    if model is None and effort is None:
        return profile
    kind = str(profile.get("kind") or "custom").lower()
    name = profile.get("name") or kind
    cat = catalog if catalog is not None else model_catalog(profile)
    models = cat.get("models") or []
    opts = selection_options(profile, cat)
    if kind not in ("agy", "claude", "codex"):
        raise ValueError(f"{name} is a custom CLI: liv does not know how to pass it a model or effort")

    entry = None
    if model is not None:
        if not _SAFE_ID_RE.match(model):
            raise ValueError(f"invalid model name {model!r}")
        entry = next((m for m in models if m["id"] == model), None)
        if entry is None:
            if kind == "agy":                               # a full agy id (`claude-opus-5-5-high`) names its family
                entry = next((f for f in models if model in (f.get("variants") or {}).values()), None)
                if entry is not None and effort is None:
                    effort = next(lvl for lvl, mid in entry["variants"].items() if mid == model)
            if entry is None:
                offered = ", ".join(m["id"] for m in models) or "none"
                raise ValueError(f"{name} does not offer model {model!r} (offered: {offered})")
        allowed = list(entry.get("efforts") or [])
    else:
        allowed = list(opts["default_efforts"])

    if effort is not None and effort not in allowed:
        what = f"model {entry['id']}" if entry is not None else f"the default model ({opts['default_model_label'] or 'the CLI default'})"
        if not allowed:
            raise ValueError(f"{name}: {what} takes no effort level")
        raise ValueError(f"{name}: {what} does not take effort {effort!r} (it takes: {', '.join(allowed)})")

    out = dict(profile)
    out["choice"] = {"model": entry["id"] if entry is not None else None, "effort": effort}
    if kind == "agy":
        # agy's ids carry the level (`claude-sonnet-5-5-low`) and `--effort` that disagrees with the id is an error,
        # so a level goes into the id agy lists for it; a family without levels or an agy default model takes `--effort`.
        fam = entry if entry is not None else _default_family(profile, models)[0]
        variants = (fam or {}).get("variants") or {}
        if effort is not None and effort in variants:
            out["model"], out["effort"] = variants[effort], None
            return out
        if entry is not None:                               # the bare family id: agy picks its own level
            out["model"] = entry["id"]
        if effort is not None:                              # a model id that names no level (or agy's own default)
            out["effort"] = effort
        return out
    if entry is not None:
        out["model"] = entry["id"]
    if effort is not None:
        out["effort"] = effort
    return out


def choices_path() -> Path:
    from .model import cache_dir
    return cache_dir() / CHOICE_FILE


def load_choices() -> dict[str, Any]:
    """The panel's last agent and each agent's model / effort: ``{"agent", "agents": {name: {model, effort}}}``."""
    try:
        raw = json.loads(choices_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"agent": None, "agents": {}}
    if not isinstance(raw, dict):
        return {"agent": None, "agents": {}}
    agents = {}
    for name, ch in (raw.get("agents") or {}).items() if isinstance(raw.get("agents"), dict) else []:
        if isinstance(name, str) and isinstance(ch, dict):
            agents[name] = {k: (str(ch[k]) if isinstance(ch.get(k), str) and ch[k].strip() else None) for k in ("model", "effort")}
    agent = raw.get("agent") if isinstance(raw.get("agent"), str) and raw["agent"].strip() else None
    return {"agent": agent, "agents": agents}


def save_choices(choices: dict[str, Any]) -> None:
    path = choices_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(choices, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass                                                # the choice still holds for this server's lifetime


def _liv_cmd_prefix() -> str:
    src_dir = Path(__file__).resolve().parents[1]
    return f"PYTHONPATH={shlex.quote(str(src_dir))} {shlex.quote(sys.executable)} -m liv"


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
        measured = copy.deepcopy(getattr(session, "measured", None))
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
            if el.get("step") and int(el["step"]) > 1:
                compact["step"] = int(el["step"])
            if el.get("until") is not None:
                compact["until"] = int(el["until"])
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
                            "redraw_cmd": f"{_liv_cmd_prefix()} fig {shlex.quote(str(target_path))} {shlex.quote(sel_el['at'])}",
                        }
                except Exception:  # noqa: BLE001
                    pass
            selected_details.append(item)

    slide_lint: list[dict[str, Any]] = []
    if deck_ref is not None and s_obj is not None:
        try:
            from . import lint as lint_mod
            raw_findings = lint_mod.lint(
                {"slides": [s_obj], "theme": resolved.get("theme") or {}, "kind": resolved.get("kind")},
                measured,
            )
            for finding in raw_findings[:MAX_SLIDE_LINT]:
                if not isinstance(finding, dict):
                    continue
                slide_lint.append({
                    "el": finding.get("el"),
                    "rule": finding.get("rule"),
                    "level": finding.get("level"),
                    "message": str(finding.get("message") or "")[:200],
                    "step": finding.get("step"),
                })
        except Exception:  # noqa: BLE001
            pass

    sel_ids = [item["id"] for item in selected_details if item.get("id")]
    sel_one = sel_ids[0] if len(sel_ids) == 1 else None
    sel_many = sel_ids if len(sel_ids) > 1 else None

    selection_chip = "nothing selected"
    if slide_info and slide_summary:
        pno = f"p{slide_summary['page']} " if slide_summary.get("page") is not None else ""
        if len(selected_details) == 1:
            selection_chip = f"{pno}{slide_summary['id']} / {selected_details[0]['id']}"
        elif len(selected_details) > 1:
            selection_chip = f"{pno}{slide_summary['id']} / {len(selected_details)} elements"
        else:
            selection_chip = f"{pno}{slide_summary['id']}"

    out: dict[str, Any] = {
        "target": str(target_path),
        "dir": str(work_dir),
        "storage": storage,
        "server_url": server_url,
        "ld": _liv_cmd_prefix(),
        "theme": theme_summary,
        "outline": outline,
        "slide": slide_summary,
        "selected": selected_details,
        "selection": sel_one,
        "selections": sel_many,
        "slide_elements": slide_elements_compact,
        "selection_chip": selection_chip,
        "slides_count": len(all_slides),
    }
    if slide_lint:
        out["slide_lint"] = slide_lint
    return out


def build_prompt(
    ctx: dict[str, Any],
    user_message: str,
    *,
    first_turn: bool = True,
    include_outline: bool = True,
    include_theme: bool = True,
) -> str:
    """Assemble a compact prompt supporting instant zero-tool-call ``liv-ops`` JSON edits plus CLI tool escalation."""
    target_q = shlex.quote(ctx["target"])
    ld = ctx["ld"]
    lines: list[str] = []

    if first_turn:
        lines.extend([
            "You are the built-in editing agent inside the Liv presentation editor.",
            "",
            "FAST DIRECT MODE (USE THIS FOR ALL DECK/SLIDE/TEXT/STYLE/THEME/NOTES/LAYOUT EDITS — ZERO SHELL COMMANDS):",
            "Do NOT run shell commands or inspect source code when the live deck snapshot below has everything you need.",
            "Instead, reply IMMEDIATELY with ONE fenced ```liv-ops JSON block:",
            "```liv-ops",
            '{"ops": [ ... ], "reply": "Short 1-sentence summary of what changed."}',
            "```",
            "The editor applies `ops` atomically in 1 ms (one Cmd+Z undo) and shows `reply` to the user.",
            "",
            "VALID OPS (`at` is `\"<slide-id>/<el-id>\"`; `expect` is optional in direct mode):",
            '- `{"op": "set_theme", "theme": {"page_numbers": true|false, "page_number_format": "{i}/{n}", "page_number_style": "text|progress|dots|html", "page_number_color": "#hex", "page_number_track": "rgba(...)", "page_number_radius": 3, "page_number_deco": {"fill":"#hex","radius":8}, "page_number_html": "...", "page_number_css": "...", "page_number_on_title": true|false, "boxes": {"number": [x,y,w,h]}, "roles": {"number": {"align":"center","size":12,"color":"#hex"}}, "colors": {...}, "fonts": {...}, "floor": 14}}`  (canvas is 960x540 pt; `{i}`=slide #, `{n}`=total, `{pct}`=percent; e.g. bottom center: `boxes.number=[430,516,100,18], roles.number.align="center"`; left-to-right progress bar: `page_number_style="progress", boxes.number=[0,535,960,5]`; use `set_box`/`set_style`/`remove_element` on `<slide>/number` for a single slide, or `set_theme` for all slides!)',
            '- `{"op": "set_text", "at": "<slide>/<el>", "text": "..."}`',
            '- `{"op": "set_style", "at": "<slide>/<el>" | "<slide>/*" | "*/*", "role?": "title|body|...", "style": {"family": "sans|serif|mono", "font": "...", "size": 24, "weight": "bold|normal", "italic": true, "underline": true, "color": "#hex", "align": "left|center|right", "leading": 1.3}}`  (`"<slide>/*"` styles all text on a slide in 1 op; `"*/*"` styles all slides; null deletes a key)',
            '- `{"op": "set_box", "at": "<slide>/<el>", "box": [x, y, w, h]}`  (slide canvas is 960x540 pt), `{"op": "reset_box", "at": "<slide>/<el>"}`',
            '- `{"op": "set_deco", "at": "<slide>/<el>", "deco": {"fill": "#hex", "stroke": "#hex", "width": 2, "radius": 8, "opacity": 0.9, "rotate": 0}}`, `{"op": "reorder_element", "at": "<slide>/<el>", "to": "front|back|forward|backward"}`',
            '- `{"op": "set_step", "at": "<slide>/<el>", "step": 2, "until": null}`, `{"op": "split_steps", "at": "<slide>/body"}`',
            '- `{"op": "set_body", "slide": "<slide>", "lines": [...]}`',
            '- `{"op": "set_figure", "at": "<slide>/<fig>", "src": "..."}`, `{"op": "add_figure", "slide": "<slide>", "src": "...", "label?": "...", "step?": 2}`',
            '- `{"op": "set_agenda", "agenda": [{"id": "...", "text": "..."}]}`, `{"op": "set_focus", "slide": "<slide>", "focus": "<id>"|null}`, `{"op": "insert_section_slide", "focus": "<id>", "after?": "<slide>"}`, `{"op": "ensure_section_slides"}`, `{"op": "sync_agenda_layout", "slide": "<slide>", "reset?": false}`',
            '- `{"op": "set_background", "slide": "<slide>", "background": "#hex"}`  (or CSS gradient, or null to clear)',
            '- `{"op": "set_notes", "slide": "<slide>", "text": "..."}`',
            '- `{"op": "set_takeaway", "slide": "<slide>", "text": "...", "step?": 3}`, `{"op": "set_cite", "slide": "<slide>", "text": "..."}`',
            '- `{"op": "set_html", "at": "<slide>/<el>", "html": "...", "css": "...", "js": "..."}`',
            '- `{"op": "add_element", "slide": "<slide>", "element": {"id": "...", "type": "text|rect|line|arrow|html", ...}}`, `{"op": "remove_element", "at": "<slide>/<el>"}`',
            '- `{"op": "add_slide", "after": "<slide>", "slide": {...}}`, `{"op": "duplicate_slide", "slide": "<slide>"}`, `{"op": "remove_slide", "slide": "<slide>"}`, `{"op": "move_slide", "slide": "<slide>", "to": 0}`, `{"op": "set_hidden", "slide": "<slide>", "hidden": true}`',
            '- `{"op": "set_meta", "meta": {"title": "..."}}`',
            "",
            "SLIDE & VISUAL DEFAULTS:",
            "- Split editable text & visuals: Never bake panel titles, callouts, cards, or border boxes into raster PNGs; generate titleless transparent-background images and pair them with editable native Liv text/shape elements (use `rotate: -90` for Y-axis labels if needed). Prefer native Liv shapes/text over static PNG cards.",
            "- Multi-panel splitting & stepped builds: Split multi-panel visuals (left/right, etc.) into separate images; when there are 2–3 panels or cards, reveal them in build steps (`step: 1, 2, [3]`).",
            "- Takeaway always last step: On multi-step slides with a takeaway, put `takeaway` on the last step (`max_content_step + 1`).",
            "- Agenda slides: When creating or editing a deck with an agenda, repeat a focused `agenda` slide (`focus: <id>`) before each section with that item highlighted (`ensure_section_slides` / `insert_section_slide`).",
            "- Speaker notes default off: Do NOT populate `notes` on new slides or edits unless the user explicitly asks for speaker notes.",
            "- Declutter: Skip redundant card chrome, status pills, URL badges, and microtext subtitles unless asked.",
            "",
            "TOOL ESCALATION (ONLY when needed — e.g. editing figure `draw.py` / `settings.json`, redrawing via `liv fig`, or inspecting elements on other slides not shown below):",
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
    if ctx.get("slide_lint"):
        lines.append("current_slide_lint: " + json.dumps(ctx["slide_lint"], ensure_ascii=False, separators=(",", ":")))

    lines.extend(["", "USER REQUEST:", user_message])
    return "\n".join(lines)


def extract_liv_ops(text: str) -> tuple[list[dict[str, Any]], str | None] | None:
    """Extract ``(ops_list, reply_text)`` from a ```` ```liv-ops ```` (or raw JSON) agent response."""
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
    return s.startswith("```liv-ops") or s.startswith("```json") or s.startswith('{"ops"') or s.startswith("{\n")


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
            argv.extend(["--resume", session_id])          # a resumed session takes the --model given here
        if model:
            argv.extend(["--model", str(model)])
        if effort:
            argv.extend(["--effort", str(effort)])
        argv.extend(extra)
        return argv, None

    if kind == "codex":
        if session_id:
            argv = [exe, "exec", "resume", session_id, "--json"]
        else:
            argv = [exe, "exec", "--json"]
        if model:                                           # resume without -m goes back to config.toml's model
            argv.extend(["-m", str(model)])
        if effort:
            argv.extend(["-c", f'model_reasoning_effort="{effort}"'])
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


def build_warm_agy_command(
    profile: dict[str, Any], *, path_env: str | None = None, resume: str | None = None
) -> list[str]:
    """Build argv for a persistent warm ``agy`` NDJSON stream worker (zero cold start across turns).

    ``resume`` continues that conversation (``-r``): a worker started again for another model keeps the chat.
    """
    raw_cmd = str(profile.get("command") or profile.get("name") or "agy")
    exe = resolve_executable(raw_cmd, path_env=path_env) or raw_cmd
    extra = [str(a) for a in (profile.get("args") or [])]
    model = profile.get("model")
    effort = profile.get("effort")
    argv = [exe, "-p", "", "--input-format", "stream-json", "--output-format", "stream-json"]
    if resume:
        argv.extend(["-r", str(resume)])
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
        if ev == "init" and isinstance(obj.get("init"), dict) and obj["init"].get("model"):
            out["model"] = str(obj["init"]["model"])          # the model agy runs (its id names the level)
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
        if typ == "system" and obj.get("subtype") == "init" and obj.get("model"):
            out["model"] = str(obj["model"])                  # the alias resolved (`opus` -> `claude-opus-5-5`)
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
                if typ == "item.completed":             # a turn can hold several messages ("I'll check…", "2"): keep all
                    out["text_delta"] = item["text"] + "\n\n"
                    out["activity"] = ""
                else:
                    out["activity"] = "Writing…"
            elif itype == "command_execution":
                cmd_s = str(item.get("command") or "command")
                out["activity"] = "" if typ == "item.completed" else f"Running {cmd_s[:48]}…"
                out["tool_used"] = True
            elif itype == "reasoning":
                out["activity"] = "Thinking…"
        elif typ in ("error", "turn.failed"):
            err = obj.get("error")
            msg = err.get("message") if isinstance(err, dict) else (obj.get("message") or str(err or "codex failed"))
            if typ == "error" and str(msg).startswith("Reconnecting"):
                out["activity"] = str(msg)[:80] + "…"         # codex retries; `turn.failed` reports if it gives up
            else:
                out["error"] = str(msg)
                out["activity"] = ""
        return out

    return out


class _WarmAgyWorker:
    """Persistent ``agy --input-format stream-json --output-format stream-json`` child process."""

    def __init__(self, key: tuple, argv: list[str], cwd: str, env: dict[str, str], *, resumed: bool = False):
        self.key = key
        self.argv = argv
        self.cwd = cwd
        self.env = env
        self.proc: subprocess.Popen | None = None
        self.conversation_id: str | None = None
        self.cli_model: str | None = None                  # what agy's `init` event says it runs
        self.resumed = resumed                              # started with `-r`: the conversation has the instructions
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
                if parsed.get("model"):
                    self.cli_model = parsed["model"]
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


MAX_TASKS = 24
MAX_IDLE_WARM = 3


def _task_title_from_prompt(prompt: str, fallback: str = "New task") -> str:
    clean = " ".join(str(prompt or "").split())
    if not clean:
        return fallback
    if len(clean) <= 44:
        return clean
    cut = clean[:43].rsplit(" ", 1)[0]
    if len(cut) < 20:
        cut = clean[:43]
    return cut.rstrip(" ,.;:-") + "…"


class _AgentTask:
    """One independent agent conversation / job tab managed by :class:`AgentRunner`."""

    def __init__(self, task_id: str, *, title: str = "New task", agent_name: str | None = None):
        self.id = task_id
        self.title = title
        self.custom_title = title != "New task"
        self.created_at = _now()
        self.updated_at = self.created_at
        self.updated_mono = time.monotonic()
        self.started_at: float | None = None
        self.agent_name: str | None = agent_name
        self.selection: str = ""
        self.messages: list[dict[str, Any]] = []
        self.sessions: dict[str, str] = {}
        self.running: bool = False
        self.status: str = "idle"                     # "idle" | "running" | "done" | "error" | "cancelled"
        self.activity: str = ""
        self.error: str | None = None
        self.unread: bool = False
        self._proc: subprocess.Popen | None = None
        self._warm: _WarmAgyWorker | None = None
        self._warm_lock = threading.Lock()
        self._cancelled: bool = False
        self._thread: threading.Thread | None = None


class AgentRunner:
    """Manages one or more concurrent agent task tabs, warm ``agy`` workers, and CLI subprocesses for a Liv :class:`Session`."""

    def __init__(
        self,
        on_change: Callable[[], None],
        apply_ops: Callable[[list[dict[str, Any]]], dict] | None = None,
        log_path: Path | str | Callable[[], Path | str | None] | None = None,
        tasks_path: Path | str | Callable[[], Path | str | None] | None = None,
    ):
        self._lock = threading.RLock()
        self._on_change = on_change
        self._apply_ops = apply_ops
        self._log_path = log_path
        self._log_lock = threading.Lock()
        # The task tabs (each chat, its messages and its CLI session ids) are saved to ``tasks_path`` shortly after
        # every change and on close, and read back by ``restore()``, so a restarted editor keeps its chats. Nothing is
        # saved before ``restore()`` has run, so a fresh runner never overwrites the saved tabs with its empty one.
        self._tasks_path = tasks_path
        self._save_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._save_timer: threading.Timer | None = None
        self._restored = False
        self._choices: dict[str, Any] = load_choices()  # the panel's agent, model and effort (cache dir)
        self.active_agent: str | None = self._choices.get("agent")
        self._tasks: dict[str, _AgentTask] = {}
        self._task_seq: int = 0
        self._active_task_id: str = ""
        self._idle_warm: _WarmAgyWorker | None = None
        self._idle_warm_lock = threading.Lock()
        self._warm_disabled: set[tuple] = set()
        self._catalogs: dict[tuple, tuple[float, dict[str, Any]]] = {}
        self._catalog_lock = threading.Lock()
        initial = self._new_task_locked()
        self._active_task_id = initial.id

    @property
    def running(self) -> bool:
        with self._lock:
            return any(t.running for t in self._tasks.values())

    @property
    def messages(self) -> list[dict[str, Any]]:
        with self._lock:
            return self._active_task_locked().messages

    @property
    def sessions(self) -> dict[str, str]:
        with self._lock:
            return self._active_task_locked().sessions

    def _new_task_locked(self, title: str | None = None) -> _AgentTask:
        self._task_seq += 1
        tid = f"t{self._task_seq}-{uuid.uuid4().hex[:6]}"
        clean_title = title.strip() if isinstance(title, str) and title.strip() else "New task"
        task = _AgentTask(tid, title=clean_title, agent_name=self.active_agent)
        self._tasks[tid] = task
        return task

    def _prune_tasks_locked(self) -> list[_AgentTask]:
        removed: list[_AgentTask] = []
        if len(self._tasks) <= MAX_TASKS:
            return removed
        candidates = [
            t for t in self._tasks.values()
            if not t.running and t.id != self._active_task_id
        ]
        candidates.sort(key=lambda t: t.updated_mono)
        while len(self._tasks) > MAX_TASKS and candidates:
            victim = candidates.pop(0)
            popped = self._tasks.pop(victim.id, None)
            if popped is not None:
                removed.append(popped)
        return removed

    def _active_task_locked(self) -> _AgentTask:
        task = self._tasks.get(self._active_task_id)
        if task is not None:
            return task
        if self._tasks:
            self._active_task_id = next(iter(self._tasks))
            return self._tasks[self._active_task_id]
        fresh = self._new_task_locked()
        self._active_task_id = fresh.id
        return fresh

    def create_task(self, title: str | None = None, *, select: bool = True) -> dict[str, Any]:
        """Create a new idle task tab without disturbing any running jobs."""
        with self._lock:
            task = self._new_task_locked(title=title)
            if select:
                self._active_task_id = task.id
            pruned = self._prune_tasks_locked()
            task_id = task.id
        for old in pruned:
            self._close_task_warm(old)
        self._notify()
        return {"ok": True, "task_id": task_id}

    def select_task(self, task_id: str) -> dict[str, Any]:
        """Switch the active task tab and clear its unread marker."""
        tid = str(task_id or "").strip()
        with self._lock:
            task = self._tasks.get(tid)
            if task is None:
                raise ValueError(f"unknown task {tid!r}")
            self._active_task_id = tid
            task.unread = False
        self._notify()
        return {"ok": True, "task_id": tid}

    def close_task(self, task_id: str, *, force: bool = False) -> dict[str, Any]:
        """Close a task tab. Refuses while the task is running unless ``force=True`` so work is never stopped accidentally."""
        tid = str(task_id or "").strip()
        with self._lock:
            task = self._tasks.get(tid)
            if task is None:
                raise ValueError(f"unknown task {tid!r}")
            if task.running and not force:
                raise RuntimeError("this task is still running; stop it first or keep it running in its tab")
            was_running = task.running
        if was_running and force:
            self.cancel(task_id=tid)
        with self._lock:
            removed = self._tasks.pop(tid, None)
            if not self._tasks:
                fresh = self._new_task_locked()
                self._active_task_id = fresh.id
            elif self._active_task_id == tid or self._active_task_id not in self._tasks:
                self._active_task_id = list(self._tasks.keys())[-1]
                self._tasks[self._active_task_id].unread = False
            active_id = self._active_task_id
        if removed is not None:
            self._close_task_warm(removed)
        self._notify()
        return {"ok": True, "closed": tid, "active_task_id": active_id}

    def _notify(self, *, schedule_save: bool = True) -> None:
        if schedule_save:
            self._schedule_save()
        try:
            self._on_change()
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------------------------- saved task tabs ---
    def _resolve_tasks_path(self) -> Path | None:
        raw = self._tasks_path() if callable(self._tasks_path) else self._tasks_path
        return Path(raw) if raw else None

    def _cancel_save_timer(self) -> None:
        with self._save_lock:
            if self._save_timer is not None:
                self._save_timer.cancel()
                self._save_timer = None

    def _schedule_save(self, delay: float = 0.5) -> None:
        if not self._restored or self._tasks_path is None:
            return
        with self._save_lock:
            if self._save_timer is not None:
                return
            timer = threading.Timer(delay, self._save_scheduled)
            timer.daemon = True
            self._save_timer = timer
        timer.start()

    def _save_scheduled(self) -> None:
        with self._save_lock:
            self._save_timer = None
        self.save_tasks()

    def flush_tasks(self) -> None:
        """Cancel any pending debounced save and write the current task tabs immediately."""
        self._cancel_save_timer()
        self.save_tasks()

    def save_tasks(self) -> None:
        """Write every task tab (title, messages, CLI session ids, status) to the tasks file, atomically."""
        with self._write_lock:
            with self._lock:
                if not self._restored:
                    return
                tasks = [{
                    "id": t.id, "title": t.title, "custom_title": t.custom_title, "created_at": t.created_at,
                    "updated_at": t.updated_at, "agent": t.agent_name, "selection": t.selection,
                    "messages": copy.deepcopy(t.messages[-MAX_MESSAGES:]), "sessions": dict(t.sessions),
                    "status": t.status, "running": t.running, "error": t.error, "unread": t.unread,
                } for t in self._tasks.values() if t.messages]           # an empty tab is not worth keeping
                data = {"version": 1, "seq": self._task_seq, "active": self._active_task_id, "tasks": tasks}
            path = self._resolve_tasks_path()
            if path is None:
                return
            raw = json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8")
            try:
                # write only what changed, and no file for an editor whose agent was never used: opening, building or
                # exporting a deck leaves its folder as it was
                if not path.is_file():
                    if not tasks:
                        return
                elif path.read_bytes() == raw:
                    return
                path.parent.mkdir(parents=True, exist_ok=True)
                yamlio.write_atomic(path, raw)
            except OSError:
                pass

    def restore(self, *, force: bool = False) -> int:
        """Read the saved task tabs back (once, before the first save, or again when ``force=True`` after switching
        decks) and return how many there were.

        A tab that was running when the editor stopped comes back stopped: its reply so far is kept and marked as cut
        off, and its CLI session stays, so the next message continues the same conversation.
        """
        if self._restored and not force:
            return 0
        path = self._resolve_tasks_path()
        loaded: list[_AgentTask] = []
        any_cut = False
        data: dict[str, Any] = {}
        if path is not None and path.is_file():
            try:
                parsed = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    data = parsed
            except (OSError, ValueError):
                data = {}
        cut = "The editor stopped while this was running; send again to continue."
        raw_tasks = data.get("tasks")
        if not isinstance(raw_tasks, list):
            raw_tasks = []
        for raw in raw_tasks:
            if not isinstance(raw, dict):
                continue
            tid = str(raw.get("id") or "").strip()
            if not tid:
                continue
            raw_agent = raw.get("agent")
            agent_name = raw_agent.strip() if isinstance(raw_agent, str) and raw_agent.strip() else None
            t = _AgentTask(tid, title=str(raw.get("title") or "New task"), agent_name=agent_name)
            t.custom_title = bool(raw.get("custom_title"))
            t.created_at = str(raw.get("created_at") or t.created_at)
            t.updated_at = str(raw.get("updated_at") or t.updated_at)
            t.selection = str(raw.get("selection") or "")
            raw_msgs = raw.get("messages")
            t.messages = [m for m in raw_msgs if isinstance(m, dict)][-MAX_MESSAGES:] if isinstance(raw_msgs, list) else []
            raw_sessions = raw.get("sessions")
            t.sessions = (
                {k: v for k, v in raw_sessions.items() if isinstance(k, str) and isinstance(v, str) and v}
                if isinstance(raw_sessions, dict) else {}
            )
            t.status = str(raw.get("status") or "idle")
            raw_err = raw.get("error")
            t.error = str(raw_err) if raw_err is not None else None
            t.unread = bool(raw.get("unread"))
            if raw.get("running") or t.status == "running":
                t.status, t.error = "error", cut
                any_cut = True
            for m in t.messages:
                if m.get("role") == "assistant" and m.get("status") == "running":
                    m.update(status="error", activity="", error=cut)
                    any_cut = True
            loaded.append(t)
        if len(loaded) > MAX_TASKS:
            loaded = loaded[-MAX_TASKS:]
        try:
            saved_seq = int(data.get("seq") or 0)
        except (TypeError, ValueError):
            saved_seq = 0
        with self._lock:
            if loaded:
                now = time.monotonic()
                self._tasks = {}
                for i, t in enumerate(loaded):                 # keep the saved order for pruning (oldest first)
                    t.updated_mono = now - (len(loaded) - i) * 1e-3
                    self._tasks[t.id] = t
                seqs = [int(m.group(1)) for t in loaded if (m := re.match(r"t(\d+)-", t.id))]
                self._task_seq = max([self._task_seq, saved_seq, *seqs])
                active = str(data.get("active") or "")
                self._active_task_id = active if active in self._tasks else loaded[-1].id
            self._restored = True
        if loaded:
            self._notify(schedule_save=any_cut)
        return len(loaded)

    # ------------------------------------------------------------------------------------------- request log ---
    def _resolve_log_path(self) -> Path | None:
        raw = self._log_path() if callable(self._log_path) else self._log_path
        if not raw:
            return None
        return Path(raw)

    def _append_log(self, entry: dict[str, Any]) -> None:
        path = self._resolve_log_path()
        if path is None:
            return
        line = (json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8")
        with self._log_lock:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
                try:
                    os.write(fd, line)
                finally:
                    os.close(fd)
            except OSError:
                pass

    def read_log(self, limit: int = 50) -> dict[str, Any]:
        """Return the most recent ``limit`` entries from the per-deck agent request log."""
        try:
            n = int(limit)
        except (TypeError, ValueError):
            n = 50
        n = max(0, min(n, 1000))
        path = self._resolve_log_path()
        if path is None or n == 0:
            return {"ok": True, "path": str(path) if path else None, "entries": []}
        entries: list[dict[str, Any]] = []
        with self._log_lock:
            try:
                raw_lines = path.read_text(encoding="utf-8").splitlines()
            except OSError:
                return {"ok": True, "path": str(path), "entries": []}
        for ln in raw_lines:
            if not ln.strip():
                continue
            try:
                obj = json.loads(ln)
            except ValueError:
                continue
            if isinstance(obj, dict):
                entries.append(obj)
        return {"ok": True, "path": str(path), "entries": entries[-n:]}

    # ------------------------------------------------------------------------------------ model and effort ---
    def catalog(self, profile: dict[str, Any], *, discover: bool = True) -> dict[str, Any]:
        """The profile's model catalog, asked of its CLI once and only when ``discover``; after ``CATALOG_TTL_S``
        the old list still answers while a background refresh asks again (a send never waits for it)."""
        key = (profile.get("name"), profile.get("resolved_command") or profile.get("command"),
               json.dumps(profile.get("models"), sort_keys=True, default=str))
        with self._catalog_lock:
            hit = self._catalogs.get(key)
            if hit and discover and (time.monotonic() - hit[0]) >= CATALOG_TTL_S:
                self._catalogs[key] = (time.monotonic(), hit[1])

                def refresh() -> None:
                    fresh = model_catalog(profile, discover=True)
                    if fresh.get("complete") and fresh.get("models"):
                        with self._catalog_lock:
                            self._catalogs[key] = (time.monotonic(), fresh)
                threading.Thread(target=refresh, daemon=True).start()
            if hit:
                return hit[1]
        cat = model_catalog(profile, discover=discover)
        if cat.get("complete"):
            with self._catalog_lock:
                self._catalogs[key] = (time.monotonic(), cat)
        return cat

    def choice_for(self, name: str) -> dict[str, Any]:
        with self._lock:
            ch = (self._choices.get("agents") or {}).get(name) or {}
            return {"model": ch.get("model"), "effort": ch.get("effort")}

    def effective(self, profile: dict[str, Any]) -> dict[str, Any]:
        """``profile`` with its stored model / effort choice applied (ValueError when the catalog no longer has it)."""
        ch = self.choice_for(profile["name"])
        if not ch["model"] and not ch["effort"]:
            return profile
        return effective_profile(profile, ch["model"], ch["effort"], self.catalog(profile))

    def choose(self, agent_name: str | None, **choice: Any) -> dict[str, Any]:
        """Store the panel's agent and, when given (``None`` or ``""`` = Default), its model and effort."""
        cfg = load_config()
        name = (agent_name or self.active_agent or cfg["default"]).strip()
        profile = cfg["agents"].get(name)
        if not profile:
            raise ValueError(f"unknown agent profile {name!r}; configured: {', '.join(cfg['agents']) or 'none'}")
        current = self.choice_for(name)
        model = choice["model"] if "model" in choice else current["model"]
        effort = choice["effort"] if "effort" in choice else current["effort"]
        model = (str(model).strip() or None) if model is not None else None
        effort = (str(effort).strip().lower() or None) if effort is not None else None
        eff = effective_profile(profile, model, effort, self.catalog(profile)) if (model or effort) else profile
        with self._lock:
            self.active_agent = name
            agents = dict(self._choices.get("agents") or {})
            agents[name] = {"model": model, "effort": effort}
            self._choices = {"agent": name, "agents": agents}
            save_choices(self._choices)
        self._notify()
        return {"ok": True, "agent": name, "choice": {"model": model, "effort": effort},
                "cli": {"model": eff.get("model"), "effort": eff.get("effort")}}

    def models_info(self, agent_name: str | None = None) -> dict[str, Any]:
        """Ask the agent's CLI for its models (cached), then tell every open page (`event: agent`)."""
        cfg = load_config()
        name = (agent_name or self.active_agent or cfg["default"]).strip()
        profile = cfg["agents"].get(name)
        if not profile:
            raise ValueError(f"unknown agent profile {name!r}")
        cat = self.catalog(profile, discover=bool(profile.get("available")))
        self._notify()
        return {"agent": name, **self._agent_entry(profile, cat)}

    def _agent_entry(self, a: dict[str, Any], cat: dict[str, Any]) -> dict[str, Any]:
        opts = selection_options(a, cat)
        return {
            "name": a["name"],
            "kind": a.get("kind") or "custom",
            "label": a.get("label") or a["name"],
            "command": a.get("command") or a["name"],
            "available": bool(a.get("available")),
            "model": a.get("model"),
            "effort": a.get("effort"),
            "models": [{"id": m["id"], "label": m.get("label") or m["id"], "efforts": list(m.get("efforts") or [])}
                       for m in cat.get("models") or []],
            "models_source": cat.get("source"),
            "models_error": cat.get("error"),
            "models_complete": bool(cat.get("complete")),
            "choice": self.choice_for(a["name"]),
            **opts,
        }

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
            "agents": [self._agent_entry(a, self.catalog(a, discover=False)) for a in cfg["agents"].values()],
        }

    def _task_snapshot_locked(self, task: _AgentTask, default_agent: str) -> dict[str, Any]:
        msgs = copy.deepcopy(task.messages[-MAX_MESSAGES:])
        last_asst = next((m for m in reversed(msgs) if m.get("role") == "assistant"), None)
        last_user = next((m for m in reversed(msgs) if m.get("role") == "user"), None)
        preview = ""
        if last_asst:
            preview = str(last_asst.get("error") or last_asst.get("text") or "").strip()
        return {
            "id": task.id,
            "title": task.title,
            "status": task.status,
            "running": task.running,
            "activity": task.activity,
            "error": task.error,
            "agent": task.agent_name or default_agent,
            "selection": task.selection,
            "created_at": task.created_at,
            "updated_at": task.updated_at,
            "started_at": task.started_at,
            "unread": task.unread,
            "message_count": len(task.messages),
            "last_prompt": str((last_user or {}).get("text") or ""),
            "last_preview": preview[:180],
            "last_duration_s": (last_asst or {}).get("duration_s"),
            "last_model": (last_asst or {}).get("cli_model") or (last_asst or {}).get("args_model") or (last_asst or {}).get("model"),
            "last_effort": (last_asst or {}).get("args_effort") or (last_asst or {}).get("effort"),
            "messages": msgs,
            "sessions": dict(task.sessions),
        }

    def snapshot(self) -> dict[str, Any]:
        cfg = self.config_info()
        with self._lock:
            active = self._active_task_locked()
            tasks = [self._task_snapshot_locked(t, cfg["active"]) for t in self._tasks.values()]
            running_count = sum(1 for t in self._tasks.values() if t.running)
            unread_count = sum(1 for t in self._tasks.values() if t.unread)
            return {
                "running": active.running,
                "any_running": running_count > 0,
                "running_count": running_count,
                "unread_count": unread_count,
                "active_task_id": active.id,
                "active_agent": cfg["active"],
                "default_agent": cfg["default"],
                "config_path": cfg["config_path"],
                "config_exists": cfg["config_exists"],
                "config_error": cfg["config_error"],
                "agents": cfg["agents"],
                "sessions": dict(active.sessions),
                "messages": copy.deepcopy(active.messages[-MAX_MESSAGES:]),
                "tasks": tasks,
            }

    def _warm_key(self, profile: dict[str, Any], ctx: dict[str, Any]) -> tuple[tuple, list[str], str, dict[str, str]]:
        env = self._make_env(profile, ctx)
        argv = build_warm_agy_command(profile, path_env=env["PATH"])
        cwd = str(profile.get("cwd") or ctx.get("dir") or os.getcwd())
        if not Path(cwd).is_dir():
            cwd = os.getcwd()
        return (profile["name"], tuple(argv), cwd, ctx["target"]), argv, cwd, env

    def _should_use_warm(self, profile: dict[str, Any], ctx: dict[str, Any] | None = None) -> bool:
        if str(profile.get("kind") or "").lower() != "agy":
            return False
        if not profile.get("warm_stream", False):
            return False
        if ctx is None:
            return True
        return self._warm_key(profile, ctx)[0] not in self._warm_disabled

    def _make_env(self, profile: dict[str, Any], ctx: dict[str, Any]) -> dict[str, str]:
        env = dict(os.environ)
        env["PATH"] = augmented_path(env.get("PATH"))
        env["LIV_DECK"] = ctx["target"]
        if ctx.get("server_url"):
            env["LIV_SERVER_URL"] = ctx["server_url"]
        if str(profile.get("kind") or "").lower() == "claude" and profile.get("effort"):
            env.pop("CLAUDE_CODE_EFFORT_LEVEL", None)       # it outranks --effort (Claude Code's model-config docs)
        if isinstance(profile.get("env"), dict):
            for k, v in profile["env"].items():
                env[str(k)] = str(v)
        return env

    def _ensure_warm(self, task: _AgentTask, profile: dict[str, Any], ctx: dict[str, Any]) -> _WarmAgyWorker | None:
        if not self._should_use_warm(profile, ctx):
            return None
        key, argv, cwd, env = self._warm_key(profile, ctx)
        with self._lock:                                    # (taken before _warm_lock, never the reverse)
            if task._cancelled:
                return None
            prior = task.sessions.get(profile["name"])
        with task._warm_lock:
            if task._warm is not None and task._warm.key == key and task._warm.is_alive():
                return task._warm
            if not prior:
                with self._idle_warm_lock:
                    if self._idle_warm is not None and self._idle_warm.key == key and self._idle_warm.is_alive():
                        claimed = self._idle_warm
                        self._idle_warm = None
                    else:
                        claimed = None
                if claimed is not None:
                    if task._warm is not None:
                        task._warm.close()
                    task._warm = claimed
                    return claimed
            if task._warm is not None:
                task._warm.close()
                task._warm = None
            if prior:                                       # another model for the same chat: agy -r keeps it
                argv = build_warm_agy_command(profile, path_env=env["PATH"], resume=prior)
            worker = _WarmAgyWorker(key, argv, cwd, env, resumed=bool(prior))
            if worker.start():
                with self._lock:
                    cancelled = task._cancelled
                if cancelled:
                    worker.close()
                    return None
                task._warm = worker
                return worker
            self._warm_disabled.add(key)
            return None

    def _ensure_idle_warm(self, profile: dict[str, Any], ctx: dict[str, Any]) -> _WarmAgyWorker | None:
        if not self._should_use_warm(profile, ctx):
            return None
        key, argv, cwd, env = self._warm_key(profile, ctx)
        with self._idle_warm_lock:
            if self._idle_warm is not None and self._idle_warm.key == key and self._idle_warm.is_alive():
                return self._idle_warm
            if self._idle_warm is not None:
                self._idle_warm.close()
                self._idle_warm = None
            worker = _WarmAgyWorker(key, argv, cwd, env, resumed=False)
            if worker.start():
                self._idle_warm = worker
                return worker
            self._warm_disabled.add(key)
            return None

    def _trim_idle_warm_workers(self) -> None:
        to_close: list[_AgentTask] = []
        with self._lock:
            idle_warm_tasks = [
                t for t in self._tasks.values()
                if not t.running and t._warm is not None and t.id != self._active_task_id
            ]
            if len(idle_warm_tasks) > MAX_IDLE_WARM:
                idle_warm_tasks.sort(key=lambda t: t.updated_mono)
                to_close = idle_warm_tasks[: len(idle_warm_tasks) - MAX_IDLE_WARM]
        for t in to_close:
            self._close_task_warm(t)

    def prewarm(self, ctx: dict[str, Any], agent_name: str | None = None) -> bool:
        """Pre-spawn a warm ``agy`` worker in the background so the next turn or new task finds it ready."""
        cfg = load_config()
        chosen = (agent_name or self.active_agent or cfg["default"]).strip()
        profile = cfg["agents"].get(chosen)
        if not profile or not profile.get("available") or not self._should_use_warm(profile):
            return False

        def bg() -> None:
            try:
                eff = self.effective(profile)
            except ValueError:
                return
            with self._lock:
                active = self._active_task_locked()
                active_has_session = bool(active.sessions.get(eff["name"]))
                active_running = active.running
            if active_has_session and not active_running:
                self._ensure_warm(active, eff, ctx)
            else:
                self._ensure_idle_warm(eff, ctx)

        threading.Thread(target=bg, daemon=True).start()
        return True

    def send(
        self,
        prompt: str,
        *,
        ctx: dict[str, Any],
        agent_name: str | None = None,
        new_chat: bool = False,
        task_id: str | None = None,
        new_task: bool = False,
        **choice: Any,
    ) -> dict[str, Any]:
        """Start one turn in ``task_id`` (or the active task, or a new task when ``new_task=True``).

        Other tasks may continue running concurrently in the background.
        ``model`` / ``effort`` keyword arguments (``None`` = Default) are stored as the panel's choice first;
        without them the stored choice applies.
        """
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
        picked = {k: choice[k] for k in ("model", "effort") if k in choice}
        if picked:
            self.choose(chosen_name, **picked)
        eff = self.effective(profile)
        ch = eff.get("choice") or {"model": None, "effort": None}

        close_old_warm_task: _AgentTask | None = None
        pruned: list[_AgentTask] = []
        with self._lock:
            tid = str(task_id or "").strip() or None
            if new_task:
                task = self._new_task_locked()
                self._active_task_id = task.id
                pruned = self._prune_tasks_locked()
            elif tid is not None:
                task = self._tasks.get(tid)
                if task is None:
                    raise ValueError(f"unknown task {tid!r}")
                if task.running:
                    raise RuntimeError("this task is already running; open a new tab to send another command, or stop this task")
                if new_chat:
                    task.messages.clear()
                    task.sessions.clear()
                    task.title = "New task"
                    task.custom_title = False
                    task.status = "idle"
                    task.error = None
                    close_old_warm_task = task
                self._active_task_id = task.id
                task.unread = False
            else:
                task = self._active_task_locked()
                if new_chat:
                    if task.running:
                        # Never stop a running task when starting a new chat: spin up a fresh tab alongside it
                        task = self._new_task_locked()
                        self._active_task_id = task.id
                        pruned = self._prune_tasks_locked()
                    else:
                        task.messages.clear()
                        task.sessions.clear()
                        task.title = "New task"
                        task.custom_title = False
                        task.status = "idle"
                        task.error = None
                        close_old_warm_task = task
                elif task.running:
                    raise RuntimeError("this task is already running; open a new tab to send another command, or stop this task")

            self.active_agent = chosen_name
            prior_session = task.sessions.get(chosen_name)
            first_turn = not bool(prior_session)

            if not task.custom_title and not any(m.get("role") == "user" for m in task.messages):
                task.title = _task_title_from_prompt(text)

            now_iso = _now()
            user_msg = {
                "id": uuid.uuid4().hex[:10],
                "role": "user",
                "text": text,
                "agent": chosen_name,
                "selection": ctx.get("selection_chip") or "",
                "at": now_iso,
            }
            init_activity = f"Thinking ({profile.get('label') or chosen_name})…"
            asst_msg = {
                "id": uuid.uuid4().hex[:10],
                "role": "assistant",
                "text": "",
                "agent": chosen_name,
                "status": "running",
                "activity": init_activity,
                "error": None,
                "duration_s": None,
                "first_output_s": None,
                # what the panel asked for (None = Default) and what liv passed the CLI; `cli_model` is what the
                # CLI said it runs (claude's and agy's init events; codex reports nothing)
                "model": ch.get("model"),
                "effort": ch.get("effort"),
                "args_model": eff.get("model"),
                "args_effort": eff.get("effort"),
                "cli_model": None,
                "at": now_iso,
            }
            task.messages.append(user_msg)
            task.messages.append(asst_msg)
            task.messages = task.messages[-MAX_MESSAGES:]
            task.agent_name = chosen_name
            task.selection = ctx.get("selection_chip") or ""
            task.running = True
            task.status = "running"
            task.activity = init_activity
            task.error = None
            task.unread = False
            task.started_at = time.time()
            task.updated_at = now_iso
            task.updated_mono = time.monotonic()
            task._cancelled = False
            msg_id = asst_msg["id"]
            out_task_id = task.id

        if close_old_warm_task is not None:
            self._close_task_warm(close_old_warm_task)
        for old in pruned:
            self._close_task_warm(old)

        self._notify()

        t = threading.Thread(
            target=self._run_worker,
            args=(task, msg_id, eff, text, first_turn, prior_session, ctx),
            daemon=True,
        )
        with self._lock:
            task._thread = t
        t.start()
        return {"ok": True, "task_id": out_task_id, "message_id": msg_id, "agent": chosen_name}

    def _update_message(self, task: _AgentTask, msg_id: str, **updates: Any) -> None:
        with self._lock:
            for m in reversed(task.messages):
                if m.get("id") == msg_id:
                    m.update(updates)
                    break
            if "activity" in updates:
                task.activity = str(updates["activity"] or "")
            task.updated_at = _now()
            task.updated_mono = time.monotonic()
        self._notify()

    def _finish_task(
        self,
        task: _AgentTask,
        msg_id: str,
        *,
        text: str,
        status: str,
        error: str | None,
        elapsed: float,
        duration_ms: int | None = None,
        user_text: str = "",
        agent_name: str | None = None,
        profile: dict[str, Any] | None = None,
        ctx: dict[str, Any] | None = None,
        ops_applied: int = 0,
    ) -> None:
        resolved_model = (profile or {}).get("model")
        resolved_effort = (profile or {}).get("effort")
        with self._lock:
            for m in reversed(task.messages):
                if m.get("id") == msg_id:
                    resolved_model = m.get("cli_model") or m.get("args_model") or m.get("model") or resolved_model
                    resolved_effort = m.get("args_effort") or m.get("effort") or resolved_effort
                    break
            chosen = agent_name or (profile or {}).get("name") or task.agent_name or self.active_agent or ""

        ctx_map = ctx if isinstance(ctx, dict) else {}
        slide_obj = ctx_map.get("slide") if isinstance(ctx_map.get("slide"), dict) else {}
        sel_one = ctx_map.get("selection")
        sel_many = ctx_map.get("selections")
        if sel_one is None and sel_many is None and isinstance(ctx_map.get("selected"), list):
            sel_ids = [str(item["id"]) for item in ctx_map["selected"] if isinstance(item, dict) and item.get("id")]
            if len(sel_ids) == 1:
                sel_one = sel_ids[0]
            elif len(sel_ids) > 1:
                sel_many = sel_ids

        self._append_log({
            "at": _now(),
            "task_id": task.id,
            "agent": chosen,
            "model": resolved_model,
            "effort": resolved_effort,
            "slide": slide_obj.get("id"),
            "step": slide_obj.get("step"),
            "selection": sel_one,
            "selections": sel_many,
            "prompt": user_text,
            "reply": text,
            "ops_applied": int(ops_applied or 0),
            "status": status,
            "error": error,
            "duration_ms": int(duration_ms) if duration_ms is not None else max(0, int(round(elapsed * 1000))),
        })

        with self._lock:
            for m in reversed(task.messages):
                if m.get("id") == msg_id:
                    m.update(text=text, status=status, activity="", error=error, duration_s=elapsed)
                    break
            task.running = False
            task.status = status
            task.activity = ""
            task.error = error
            task.started_at = None
            task.updated_at = _now()
            task.updated_mono = time.monotonic()
            if self._active_task_id != task.id and status in ("done", "error"):
                task.unread = True
        self._trim_idle_warm_workers()
        self.flush_tasks()
        self._notify(schedule_save=False)

    def _mark_first_output(self, task: _AgentTask, msg_id: str, t0: float) -> None:
        with self._lock:
            for m in reversed(task.messages):
                if m.get("id") == msg_id:
                    m["first_output_s"] = round(time.monotonic() - t0, 2)
                    break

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
        task: _AgentTask,
        msg_id: str,
        profile: dict[str, Any],
        user_text: str,
        first_turn: bool,
        prior_session: str | None,
        ctx: dict[str, Any],
    ) -> None:
        t0 = time.monotonic()
        with self._lock:
            if task._cancelled:
                cancelled_early = True
            else:
                cancelled_early = False
        if cancelled_early:
            dt_s = time.monotonic() - t0
            self._finish_task(
                task,
                msg_id,
                text="",
                status="cancelled",
                error=None,
                elapsed=round(dt_s, 1),
                duration_ms=max(0, int(round(dt_s * 1000))),
                user_text=user_text,
                agent_name=profile.get("name"),
                profile=profile,
                ctx=ctx,
                ops_applied=0,
            )
            return

        # Fast path: persistent warm `agy` stream-json process (0 ms cold start on turns 2+ or when pre-warmed)
        warm = self._ensure_warm(task, profile, ctx)
        if warm is not None:
            self._run_warm_turn(task, msg_id, profile, warm, user_text, ctx, t0)
            return

        with self._lock:
            if task._cancelled:
                cancelled_early = True
        if cancelled_early:
            dt_s = time.monotonic() - t0
            self._finish_task(
                task,
                msg_id,
                text="",
                status="cancelled",
                error=None,
                elapsed=round(dt_s, 1),
                duration_ms=max(0, int(round(dt_s * 1000))),
                user_text=user_text,
                agent_name=profile.get("name"),
                profile=profile,
                ctx=ctx,
                ops_applied=0,
            )
            return

        # Standard one-shot CLI path (`agy` fallback, `claude`, `codex`, `custom`)
        full_prompt = build_prompt(ctx, user_text, first_turn=first_turn)
        self._run_oneshot_turn(task, msg_id, profile, user_text, full_prompt, prior_session, ctx, t0)

    def _run_warm_turn(
        self,
        task: _AgentTask,
        msg_id: str,
        profile: dict[str, Any],
        warm: _WarmAgyWorker,
        user_text: str,
        ctx: dict[str, Any],
        t0: float,
    ) -> None:
        first_turn = warm.turns == 0 and not warm.resumed
        if warm.cli_model:
            self._update_message(task, msg_id, cli_model=warm.cli_model)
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

        first_out = [False]

        def on_event(parsed: dict[str, Any]) -> None:
            changed = False
            if parsed.get("text_delta"):
                streamed_buf[0] += parsed["text_delta"]
                changed = True
                if not first_out[0]:
                    first_out[0] = True
                    self._mark_first_output(task, msg_id, t0)
            if "activity" in parsed:
                changed = True
            if not changed:
                return
            is_ops = _looks_like_ops_payload(streamed_buf[0])
            with self._lock:
                for m in reversed(task.messages):
                    if m.get("id") == msg_id:
                        if is_ops:
                            m["activity"] = "Preparing edits…"
                            task.activity = "Preparing edits…"
                        else:
                            m["text"] = streamed_buf[0]
                            if "activity" in parsed:
                                m["activity"] = parsed["activity"]
                                task.activity = str(parsed["activity"] or "")
                        break
                task.updated_at = _now()
                task.updated_mono = time.monotonic()
            self._notify()

        display_text = ""
        stream_error: str | None = None
        ops_applied = 0
        try:
            display_text, stream_error, used_tools = warm.send_turn(prompt, on_event)
            # If the agent returned a direct liv-ops block, apply it in-process (1 ms, 1 Cmd+Z undo)
            if not stream_error and not task._cancelled:
                extracted = extract_liv_ops(display_text)
                if extracted is not None:
                    ops_list, reply_text = extracted
                    if ops_list:
                        self._update_message(task, msg_id, activity="Applying edits…")
                        res, apply_err = self._apply_direct_ops(ops_list)
                        if apply_err and warm.is_alive() and not task._cancelled:
                            # One fast self-repair turn inside the same warm session
                            self._update_message(task, msg_id, activity="Fixing op error…")
                            streamed_buf[0] = ""
                            repair_prompt = (
                                f"Applying your liv-ops failed with: {apply_err}\n"
                                "Return ONLY a corrected ```liv-ops JSON block with valid ops and reply."
                            )
                            display_text, stream_error, _ = warm.send_turn(repair_prompt, on_event)
                            if not stream_error:
                                ext2 = extract_liv_ops(display_text)
                                if ext2 is not None:
                                    ops_list, reply_text = ext2
                                    res, apply_err = self._apply_direct_ops(ops_list)
                        if apply_err:
                            stream_error = f"Edit rejected: {apply_err}"
                        else:
                            ops_applied = len(ops_list)
                            if reply_text:
                                display_text = reply_text
                            elif res and res.get("summary"):
                                display_text = f"Applied: {res['summary']}"
                    elif reply_text:
                        display_text = reply_text
        except Exception as exc:  # noqa: BLE001
            display_text, stream_error = "", str(exc)
            self._close_task_warm(task)
        finally:
            with self._lock:
                was_cancelled = task._cancelled
                if warm.conversation_id and not was_cancelled:
                    task.sessions[profile["name"]] = warm.conversation_id

        dt_s = time.monotonic() - t0
        elapsed = round(dt_s, 1)
        duration_ms = max(0, int(round(dt_s * 1000)))
        if was_cancelled:
            self._finish_task(
                task,
                msg_id,
                text=display_text,
                status="cancelled",
                error=None,
                elapsed=elapsed,
                duration_ms=duration_ms,
                user_text=user_text,
                agent_name=profile.get("name"),
                profile=profile,
                ctx=ctx,
                ops_applied=ops_applied,
            )
        elif stream_error:
            self._finish_task(
                task,
                msg_id,
                text=display_text,
                status="error",
                error=stream_error,
                elapsed=elapsed,
                duration_ms=duration_ms,
                user_text=user_text,
                agent_name=profile.get("name"),
                profile=profile,
                ctx=ctx,
                ops_applied=ops_applied,
            )
        else:
            self._finish_task(
                task,
                msg_id,
                text=display_text or "(done)",
                status="done",
                error=None,
                elapsed=elapsed,
                duration_ms=duration_ms,
                user_text=user_text,
                agent_name=profile.get("name"),
                profile=profile,
                ctx=ctx,
                ops_applied=ops_applied,
            )

    def _run_oneshot_turn(
        self,
        task: _AgentTask,
        msg_id: str,
        profile: dict[str, Any],
        user_text: str,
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
        first_out = False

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
                task._proc = proc
                cancelled_now = task._cancelled
            if cancelled_now:
                self._terminate_proc(proc)
        except OSError as exc:
            with self._lock:
                task._proc = None
            dt_s = time.monotonic() - t0
            self._finish_task(
                task,
                msg_id,
                text="",
                status="error",
                error=f"failed to start {argv[0]}: {exc}",
                elapsed=round(dt_s, 1),
                duration_ms=max(0, int(round(dt_s * 1000))),
                user_text=user_text,
                agent_name=profile.get("name"),
                profile=profile,
                ctx=ctx,
                ops_applied=0,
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

        rc = 0
        try:
            if proc.stdout is not None:
                for line in proc.stdout:
                    parsed = parse_stream_line(kind, line)
                    if not parsed:
                        continue
                    changed = False
                    if parsed.get("session_id"):
                        captured_sid = parsed["session_id"]
                    if parsed.get("model"):
                        self._update_message(task, msg_id, cli_model=parsed["model"])
                    if (parsed.get("text_delta") or parsed.get("final_text")) and not first_out:
                        first_out = True
                        self._mark_first_output(task, msg_id, t0)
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
                            for m in reversed(task.messages):
                                if m.get("id") == msg_id:
                                    if is_ops:
                                        m["activity"] = "Preparing edits…"
                                        task.activity = "Preparing edits…"
                                    else:
                                        m["text"] = streamed_text
                                        if "activity" in parsed:
                                            m["activity"] = parsed["activity"]
                                            task.activity = str(parsed["activity"] or "")
                                    break
                            task.updated_at = _now()
                            task.updated_mono = time.monotonic()
                        self._notify()
            rc = proc.wait()
        finally:
            err_thread.join(timeout=1.0)
            with self._lock:
                was_cancelled = task._cancelled
                task._proc = None
                if captured_sid and not was_cancelled:
                    task.sessions[profile["name"]] = captured_sid

        dt_s = time.monotonic() - t0
        elapsed = round(dt_s, 1)
        duration_ms = max(0, int(round(dt_s * 1000)))
        display_text = (final_text if (final_text and len(final_text) >= len(streamed_text)) else streamed_text).strip()

        if was_cancelled:
            self._finish_task(
                task,
                msg_id,
                text=display_text,
                status="cancelled",
                error=None,
                elapsed=elapsed,
                duration_ms=duration_ms,
                user_text=user_text,
                agent_name=profile.get("name"),
                profile=profile,
                ctx=ctx,
                ops_applied=0,
            )
            return

        if stream_error or rc != 0:
            err_tail = "\n".join(ln for ln in stderr_lines[-6:] if ln.strip())
            err_msg = stream_error or err_tail or f"{profile['name']} exited with code {rc}"
            self._finish_task(
                task,
                msg_id,
                text=display_text,
                status="error",
                error=err_msg,
                elapsed=elapsed,
                duration_ms=duration_ms,
                user_text=user_text,
                agent_name=profile.get("name"),
                profile=profile,
                ctx=ctx,
                ops_applied=0,
            )
            return

        # Support fast direct liv-ops from claude / codex / one-shot agy too!
        ops_applied = 0
        extracted = extract_liv_ops(display_text)
        if extracted is not None:
            ops_list, reply_text = extracted
            if ops_list:
                self._update_message(task, msg_id, activity="Applying edits…")
                res, apply_err = self._apply_direct_ops(ops_list)
                if apply_err:
                    self._finish_task(
                        task,
                        msg_id,
                        text=reply_text or "",
                        status="error",
                        error=f"Edit rejected: {apply_err}",
                        elapsed=elapsed,
                        duration_ms=duration_ms,
                        user_text=user_text,
                        agent_name=profile.get("name"),
                        profile=profile,
                        ctx=ctx,
                        ops_applied=0,
                    )
                    return
                ops_applied = len(ops_list)
                if reply_text:
                    display_text = reply_text
                elif res and res.get("summary"):
                    display_text = f"Applied: {res['summary']}"
            elif reply_text:
                display_text = reply_text

        self._finish_task(
            task,
            msg_id,
            text=display_text or "(done)",
            status="done",
            error=None,
            elapsed=elapsed,
            duration_ms=duration_ms,
            user_text=user_text,
            agent_name=profile.get("name"),
            profile=profile,
            ctx=ctx,
            ops_applied=ops_applied,
        )

    @staticmethod
    def _terminate_proc(proc: subprocess.Popen) -> None:
        try:
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
        except OSError:
            pass

    def _close_task_warm(self, task: _AgentTask) -> None:
        with task._warm_lock:
            w = task._warm
            task._warm = None
        if w is not None:
            w.close()

    def _close_idle_warm(self) -> None:
        with self._idle_warm_lock:
            w = self._idle_warm
            self._idle_warm = None
        if w is not None:
            w.close()

    def _cancel_task(self, task: _AgentTask) -> bool:
        with self._lock:
            if not task.running:
                return False
            task._cancelled = True
            proc = task._proc
        if proc is not None:
            self._terminate_proc(proc)
        else:
            # Running inside warm worker: kill the warm worker so the blocked turn aborts cleanly
            self._close_task_warm(task)
        return True

    def cancel(self, task_id: str | None = None, *, all_tasks: bool = False) -> dict[str, Any]:
        if all_tasks:
            with self._lock:
                targets = [t for t in self._tasks.values() if t.running]
            cancelled_ids: list[str] = []
            for t in targets:
                if self._cancel_task(t):
                    cancelled_ids.append(t.id)
            if cancelled_ids:
                self._notify()
            return {"cancelled": bool(cancelled_ids), "task_ids": cancelled_ids}

        tid = str(task_id or "").strip() or None
        with self._lock:
            task = self._tasks.get(tid) if tid is not None else self._active_task_locked()
            if task is None:
                raise ValueError(f"unknown task {tid!r}")
        did = self._cancel_task(task)
        if did:
            self._notify()
        return {"cancelled": did, "task_id": task.id}

    def reset(self, *, task_id: str | None = None, cancel_running: bool = True, persist: bool = True) -> dict[str, Any]:
        tid = str(task_id or "").strip() or None
        if tid is not None:
            with self._lock:
                task = self._tasks.get(tid)
                if task is None:
                    raise ValueError(f"unknown task {tid!r}")
            if cancel_running:
                self._cancel_task(task)
            self._close_task_warm(task)
            with self._lock:
                task.messages.clear()
                task.sessions.clear()
                task.title = "New task"
                task.custom_title = False
                task.status = "idle"
                task.activity = ""
                task.error = None
                task.unread = False
                task.started_at = None
            self._notify()
            return {"reset": True, "task_id": tid}

        if not persist:
            # Switching decks: flush the outgoing deck's tabs first, then pause persistence while state_dir moves so
            # neither cancel() nor reset() can overwrite the incoming deck's agent-tasks.json before restore().
            self.flush_tasks()
            with self._write_lock:
                self._cancel_save_timer()
                with self._lock:
                    self._restored = False
        if cancel_running:
            self.cancel(all_tasks=True)
        with self._lock:
            old_tasks = list(self._tasks.values())
            self._tasks.clear()
            if not persist:
                self._task_seq = 0
            fresh = self._new_task_locked()
            self._active_task_id = fresh.id
        for t in old_tasks:
            self._close_task_warm(t)
        self._close_idle_warm()
        self._notify(schedule_save=persist)
        return {"reset": True}

    def close(self) -> None:
        self.cancel(all_tasks=True)
        with self._lock:
            tasks = list(self._tasks.values())
            threads = [t._thread for t in tasks if t._thread is not None and t._thread.is_alive()]
        for t in tasks:
            self._close_task_warm(t)
        self._close_idle_warm()
        for th in threads:
            th.join(timeout=1.0)
        self.flush_tasks()
