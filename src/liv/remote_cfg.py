"""Remote relay credential resolution, deterministic key derivation, and public-export leak verification."""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

from .model import DeckError

DEFAULT_PTR_DOTENV_PATH = Path.home() / "code" / "ptr" / ".env"
DEFAULT_DOTENV_PATH = DEFAULT_PTR_DOTENV_PATH
_LEGACY_DOTENV_PATH = Path.home() / "code" / "slides-remote" / ".env"
_PLACEHOLDER_WORKERS_HOST = "slides-remote.you.workers.dev"
_PLACEHOLDER_TSNET_HOST = "machine.tailnet.ts.net"
_WORKERS_RE = re.compile(r"(?:https?|wss?)://([a-z0-9.-]+\.workers\.dev)\b", re.IGNORECASE)
_TSNET_RE = re.compile(r"(?:https?|wss?)://([a-z0-9.-]+\.ts\.net)\b", re.IGNORECASE)


def config_file_path() -> Path:
    """Resolve the user config path, respecting ``LIV_REMOTE_CONFIG`` and ``XDG_CONFIG_HOME``."""
    if env_cfg := os.environ.get("LIV_REMOTE_CONFIG"):
        return Path(env_cfg).expanduser()
    base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")).expanduser()
    return base / "liv" / "remote.json"


def ptr_config_file_path() -> Path:
    """Resolve the ``ptr`` (Phone To Remote) config path, respecting ``PTR_CONFIG`` and ``XDG_CONFIG_HOME``."""
    if env_cfg := os.environ.get("PTR_CONFIG"):
        return Path(env_cfg).expanduser()
    base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")).expanduser()
    return base / "ptr" / "config.json"


def ptr_dotenv_path() -> Path:
    """Resolve the ``ptr`` dotenv path, respecting ``PTR_ENV_FILE`` and ``XDG_CONFIG_HOME``."""
    if env_file := os.environ.get("PTR_ENV_FILE"):
        return Path(env_file).expanduser()
    base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")).expanduser()
    return base / "ptr" / ".env"


def _read_json_config(path: Path) -> dict[str, object]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, object] = {
        "primary_relay": str(data.get("primary_relay") or data.get("primaryRelay") or data.get("relayBase") or "").strip(),
        "backup_relay": str(data.get("backup_relay") or data.get("backupRelay") or "").strip(),
        "presenter_key": str(data.get("presenter_key") or data.get("presenterKey") or "").strip(),
    }
    room = str(data.get("room") or "").strip()
    token = str(data.get("token") or "").strip()
    if room:
        out["room"] = room
    if token:
        out["token"] = token
    if data.get("persistent") and (room or token):
        out["persistent"] = True
    return out


def _read_dotenv(path: Path) -> dict[str, str]:
    if os.environ.get("LIV_DISABLE_DOTENV_FALLBACK") == "1":
        return {}
    if not path.is_file():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    out: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        key = k.strip()
        val = v.strip()
        if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
            val = val[1:-1]
        if key:
            out[key] = val
    return out


def _norm_url(url: str | None) -> str:
    return (url or "").strip().rstrip("/")


def load_config(
    *,
    primary: str | None = None,
    backup: str | None = None,
    key: str | None = None,
    config_path: Path | None = None,
    ptr_config_path: Path | None = None,
    dotenv_path: Path | None = DEFAULT_DOTENV_PATH,
) -> dict:
    """Resolve ``primary_relay``, ``backup_relay``, and ``presenter_key`` (plus optional pre-derived ``room``/``token``
    from ``remote.json`` when no ``presenter_key`` is set) in strict precedence order:

    1. Explicit overrides (``primary``, ``backup``, ``key``)
    2. Environment variables (``PRIMARY_RELAY``, ``BACKUP_RELAY``, ``PRESENTER_KEY``)
    3. ``~/.config/liv/remote.json`` (or ``LIV_REMOTE_CONFIG`` / ``XDG_CONFIG_HOME``)
    4. ``~/.config/ptr/config.json`` and ``~/.config/ptr/.env`` (unless ``config_path`` / ``LIV_REMOTE_CONFIG``
       explicitly isolates the config without an explicit ``ptr_config_path`` / ``PTR_CONFIG``)
    5. Optional read-only ``~/code/ptr/.env`` or legacy ``~/code/slides-remote/.env``
       (unless ``LIV_DISABLE_DOTENV_FALLBACK=1``)
    """
    cfg_path = Path(config_path) if config_path is not None else config_file_path()
    file_cfg = _read_json_config(cfg_path)

    explicit_liv_cfg = config_path is not None or bool(os.environ.get("LIV_REMOTE_CONFIG"))
    explicit_ptr_cfg = ptr_config_path is not None or bool(os.environ.get("PTR_CONFIG"))
    if ptr_config_path is not None:
        ptr_cfg = _read_json_config(Path(ptr_config_path))
    elif explicit_ptr_cfg or not explicit_liv_cfg:
        ptr_cfg = _read_json_config(ptr_config_file_path())
    else:
        ptr_cfg = {}

    ptr_env = (
        _read_dotenv(ptr_dotenv_path())
        if (os.environ.get("PTR_ENV_FILE") or not explicit_liv_cfg)
        else {}
    )

    dotenv: dict[str, str] = {}
    if dotenv_path is not None:
        dotenv = _read_dotenv(Path(dotenv_path))
        if not dotenv and dotenv_path == DEFAULT_DOTENV_PATH and _LEGACY_DOTENV_PATH.is_file():
            dotenv = _read_dotenv(_LEGACY_DOTENV_PATH)

    def pick(override: str | None, env_name: str, json_key: str, *, is_url: bool) -> str:
        if override is not None:
            return _norm_url(override) if is_url else override.strip()
        env_val = os.environ.get(env_name)
        if env_val is not None and env_val.strip():
            return _norm_url(env_val) if is_url else env_val.strip()
        json_val = str(file_cfg.get(json_key) or "").strip()
        if json_val:
            return _norm_url(json_val) if is_url else json_val.strip()
        ptr_val = str(ptr_cfg.get(json_key) or "").strip()
        if ptr_val:
            return _norm_url(ptr_val) if is_url else ptr_val.strip()
        ptr_dot = ptr_env.get(env_name)
        if ptr_dot:
            return _norm_url(ptr_dot) if is_url else ptr_dot.strip()
        dot_val = dotenv.get(env_name)
        if dot_val:
            return _norm_url(dot_val) if is_url else dot_val.strip()
        return ""

    out: dict = {
        "primary_relay": pick(primary, "PRIMARY_RELAY", "primary_relay", is_url=True),
        "backup_relay": pick(backup, "BACKUP_RELAY", "backup_relay", is_url=True),
        "presenter_key": pick(key, "PRESENTER_KEY", "presenter_key", is_url=False),
    }
    if not out["presenter_key"]:
        if file_cfg.get("room"):
            out["room"] = str(file_cfg["room"])
        elif ptr_cfg.get("room"):
            out["room"] = str(ptr_cfg["room"])
        if file_cfg.get("token"):
            out["token"] = str(file_cfg["token"])
        elif ptr_cfg.get("token"):
            out["token"] = str(ptr_cfg["token"])
        if (file_cfg.get("persistent") or ptr_cfg.get("persistent")) and (out.get("room") or out.get("token")):
            out["persistent"] = True
    return out


def derive_key_credentials(presenter_key: str) -> dict | None:
    """Derive deterministic ``room`` and ``token`` matching ``ptr`` (``slides-remote/pwa.mjs``)."""
    key = (presenter_key or "").strip()
    if len(key) < 8:
        return None
    return {
        "room": "pk_" + hashlib.sha256(("slides-remote:room:v1:" + key).encode("utf-8")).hexdigest()[:24],
        "token": hashlib.sha256(("slides-remote:token:v1:" + key).encode("utf-8")).hexdigest()[:32],
        "persistent": True,
    }


def presenter_defaults(cfg: dict | None = None) -> dict:
    """Build ``SLIDE_REMOTE_DEFAULTS`` for presenter HTML; never includes raw ``presenter_key``."""
    src = cfg if cfg is not None else load_config()
    if not isinstance(src, dict):
        return {}

    primary = _norm_url(src.get("primary_relay") or src.get("relayBase"))
    backup = _norm_url(src.get("backup_relay") or src.get("backupRelay"))
    key = str(src.get("presenter_key") or "").strip()

    out: dict = {}
    if primary:
        out["relayBase"] = primary
    if backup:
        out["backupRelay"] = backup

    if key:
        creds = derive_key_credentials(key)
        if creds:
            out["room"] = creds["room"]
            out["token"] = creds["token"]
            out["persistent"] = True
    else:
        room = str(src.get("room") or "").strip()
        token = str(src.get("token") or "").strip()
        if room:
            out["room"] = room
        if token:
            out["token"] = token
        if src.get("persistent") and (room or token):
            out["persistent"] = True
    return out


def public_defaults() -> dict:
    """Build ``SLIDE_REMOTE_DEFAULTS`` for ``--public`` HTML exports."""
    return {"publicMode": True}


def load_defaults(*, primary: str | None = None, backup: str | None = None, key: str | None = None) -> dict:
    """Load config and return presenter defaults ready for ``SLIDE_REMOTE_DEFAULTS``."""
    return presenter_defaults(load_config(primary=primary, backup=backup, key=key))


def defaults_for_deck(deck=None) -> dict:
    """Return presenter defaults for ``deck`` unless ``doc.remote`` explicitly disables remote."""
    if deck is not None:
        doc = getattr(deck, "doc", None)
        if isinstance(doc, dict):
            remote_opt = doc.get("remote")
            if remote_opt is False:
                return {}
            if isinstance(remote_opt, dict) and remote_opt.get("enabled") is False:
                return {}
    return load_defaults()


def is_configured() -> bool:
    """Return True when a relay URL, valid presenter key, or derived room/token is configured."""
    cfg = load_config()
    return bool(
        cfg["primary_relay"]
        or cfg["backup_relay"]
        or derive_key_credentials(cfg["presenter_key"])
        or (cfg.get("room") and cfg.get("token"))
    )


def _extract_defaults_from_html(html: str) -> dict | None:
    from . import htmldoc

    parsed = htmldoc.parse_remote_defaults(html)
    if parsed is not None:
        return parsed
    m = re.search(r"window\.SLIDE_REMOTE_DEFAULTS\s*=\s*", html)
    if not m:
        return None
    tail = html[m.end():].lstrip()
    try:
        obj, _ = json.JSONDecoder().raw_decode(tail)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def assert_no_public_leaks(html: str, cfg: dict | None = None) -> None:
    """Raise ``DeckError`` if ``html`` contains any relay URL, token, key, or private endpoint."""
    defaults = _extract_defaults_from_html(html) or {}
    for key in ("relayBase", "backupRelay", "claimRelay"):
        if key in defaults:
            raise DeckError(f"public export leak check failed: found {key!r} in SLIDE_REMOTE_DEFAULTS")
    for key in ("room", "token"):
        if defaults.get(key):
            raise DeckError(f"public export leak check failed: found {key!r} in SLIDE_REMOTE_DEFAULTS")

    for m in _WORKERS_RE.finditer(html):
        if m.group(1).lower() != _PLACEHOLDER_WORKERS_HOST:
            raise DeckError(f"public export leak check failed: found workers.dev relay URL ({m.group(0)})")

    for m in _TSNET_RE.finditer(html):
        if m.group(1).lower() != _PLACEHOLDER_TSNET_HOST:
            raise DeckError(f"public export leak check failed: found tailnet (.ts.net) URL ({m.group(0)})")

    check_cfg = cfg if cfg is not None else load_config()
    if isinstance(check_cfg, dict):
        key_val = str(check_cfg.get("presenter_key") or "").strip()
        if len(key_val) >= 4 and key_val in html:
            raise DeckError("public export leak check failed: found PRESENTER_KEY")
        if key_val:
            derived = derive_key_credentials(key_val)
            if derived:
                if derived["room"] in html:
                    raise DeckError("public export leak check failed: found derived room")
                if derived["token"] in html:
                    raise DeckError("public export leak check failed: found derived token")

        for field in ("room", "token"):
            val = str(check_cfg.get(field) or "").strip()
            if len(val) >= 4 and val in html:
                raise DeckError(f"public export leak check failed: found {field}")

        for field in ("primary_relay", "backup_relay", "relayBase", "backupRelay", "claimRelay"):
            val = _norm_url(check_cfg.get(field))
            if len(val) >= 4 and val in html:
                raise DeckError(f"public export leak check failed: found {field}")
