"""The figure cache: every figure of a deck in its own folder, with the code that draws it and the data it reads.

    livedeck add . PATH...            # copy each figure into figures/<id>/ and collect leads to its code and data
    livedeck cache check . ID         # redraw it from the cache with its default settings, compare with the original
    livedeck cache list .             # the cached figures: source, code, data, check
    livedeck py . ID -c "..."         # run python in the figure's folder and environment, against its data/
    livedeck build . --pull           # copy again every table whose source changed, then redraw (build.py; pull below)

A cache folder, ``figures/<id>/`` (docs/CONTRACT.md §8)::

    original.<ext>   the figure as it was found (never changed)
    figure.<ext>     what the slide shows (a redraw replaces it; .livedeck/figs/ keeps the history)
    figure.yaml      where it came from (path, sha256, repo and commit, leads), the code that draws it, the data it reads
                     (origin, sha256, rule), the python, the context (what was done, expected, found), key numbers, the
                     checklist, and the last check of a redraw against the original
    settings.json    its knobs: {name: {value, default, min, max, step, choices, label}}; draw.py reads the values
    draw.py          ``PYTHON draw.py OUT [--set JSON] [--box W_IN H_IN]``: draws from code/ and data/ only
    code/            the drawing code, copied from the repository at the recorded commit
    data/            the tables the drawing reads, plus the tables behind them for quick analyses (never raw NWBs)
    analysis/        analyses run in the chat (``livedeck py``): scripts, their output, RUNS.jsonl

``add`` does the mechanical part in seconds; building code/, data/ and draw.py is Claude's (the deck's CLAUDE.md has
the procedure), and ``check`` says when it is done: with every setting at its default the cache redraws the original.
Cached figures are redrawn by livedeck itself (``livedeck fig``, the editor's figure settings) through the built-in
provider below, with settings kept in settings.json (the figure's code), never in deck.yaml.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import yamlio

CARD = "figure.yaml"
SETTINGS = "settings.json"
DRAW = "draw.py"
RASTER = (".png", ".jpg", ".jpeg", ".gif", ".webp")
ACCEPTED = RASTER + (".svg", ".pdf")
DATA_SUFFIXES = (".csv", ".tsv", ".json", ".parquet", ".feather", ".npz", ".npy", ".pkl", ".pickle", ".h5", ".hdf5",
                 ".mat", ".txt", ".yaml", ".yml")
CODE_ROOTS = "LIVEDECK_CODE"           # folders holding code clones (os.pathsep-separated); default ~/code
SKELETON_MARK = "draw.py is not filled in yet"          # what the skeleton draw.py says when it is run (DRAW_SKELETON)
#: What a pull may replace in a handed-over figure once the word was given for its code (by the file's name): types
#: whose readers only parse (text tables, JSON, raster pictures).  Every other type, one livedeck does not know
#: included, might be run or loaded as code (a .py, a pickle, an array file read with pickling allowed, YAML read
#: with an unsafe loader) and is left for a person's hands.
PLAIN_DATA = (".csv", ".tsv", ".txt", ".json", ".png", ".jpg", ".jpeg", ".gif", ".webp")


class CacheError(Exception):
    pass


def _now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _home(path) -> str:
    """A path with the home folder written as ~ (figure.yaml travels between machines whose homes differ)."""
    text = str(path)
    home = str(Path.home())
    return "~" + text[len(home):] if text == home or text.startswith(home + os.sep) else text


def slug(text: str, n: int = 48) -> str:
    out = re.sub(r"[^A-Za-z0-9]+", "-", str(text)).strip("-").lower()
    return out[:n].strip("-") or "figure"


# ------------------------------------------------------------------------------------------------ the folders ---
def folder_of(deck_dir: Path, src) -> Path | None:
    """The cache folder a figure's ``src`` sits in (it holds figure.yaml), or None."""
    if not src:
        return None
    folder = (Path(deck_dir) / str(src)).parent
    return folder if (folder / CARD).is_file() else None


def folders(deck_dir: Path) -> list[Path]:
    root = Path(deck_dir) / "figures"
    return sorted(p for p in root.iterdir() if (p / CARD).is_file()) if root.is_dir() else []


def resolve(deck_dir: Path, key: str, figure: str | None = None) -> Path:
    """The cache folder a reference names, through the one lookup of every command (figs.resolve): a cache id
    (``figures/<id>``, on a slide or not), a path inside the folder, a page number, a slide id, ``slide/element`` or a
    figure's id on its slide; ``figure`` picks one figure of the slide.  A reference that names several cached figures
    is refused with the list.  A deck.yaml that does not load still finds a cache by its id or path."""
    from . import figs
    from .model import Deck, DeckError
    deck_dir = Path(deck_dir)
    try:
        resolved = Deck.load(deck_dir).resolved()
    except DeckError as error:
        direct = figs.cache_folder(deck_dir, key)
        if direct is None:
            raise CacheError(str(error)) from None
        return direct
    try:
        return figs.resolve(resolved, key, figure, want="cache", deck_dir=deck_dir).folder
    except figs.FigError as error:
        raise CacheError(str(error)) from None


def read_card(folder: Path) -> dict:
    try:
        return yamlio.plain(yamlio.load(Path(folder) / CARD)) or {}
    except Exception as error:                          # noqa: BLE001 - ruamel raises several kinds
        raise CacheError(f"{Path(folder) / CARD} does not parse: {error}") from None


def update_card(folder: Path, **values) -> None:
    """Set top-level keys of figure.yaml, keeping everything else (comments included) as it is."""
    path = Path(folder) / CARD
    doc = yamlio.load(path)
    for key, value in values.items():
        if value is None:
            doc.pop(key, None)
        else:
            doc[key] = value
    yamlio.write_atomic(path, yamlio.dumps(doc))


def read_settings(folder: Path) -> dict:
    path = Path(folder) / SETTINGS
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError as error:
        raise CacheError(f"{path} is not JSON: {error}") from None
    return {k: (v if isinstance(v, dict) else {"value": v}) for k, v in data.items()}


def write_settings(folder: Path, settings: dict) -> None:
    yamlio.write_atomic(Path(folder) / SETTINGS, json.dumps(settings, indent=1, ensure_ascii=False) + "\n")


def python_of(folder: Path, card: dict | None = None) -> str:
    card = read_card(folder) if card is None else card
    py = card.get("python")
    return os.path.expanduser(str(py)) if py else sys.executable


# ------------------------------------------------------------------------------------------------------ add ---
def add(deck_dir: Path, paths: list, ids: list | None = None, leads: bool = True) -> list[dict]:
    """Put each figure into the deck's cache; returns one record per path: {id, dir, src, status, source, leads?}.
    ``status`` is ``added``, ``reused`` (a folder copied from another deck's cache), ``cached`` (already here,
    unchanged), ``refreshed`` (already here, but the file changed: original and figure replaced, check cleared) or
    ``copied`` (already here, asked for under another id: a second view of it, e.g. another panel)."""
    deck_dir = Path(deck_dir).resolve()
    if not (deck_dir / "deck.yaml").is_file():
        raise CacheError(f"no deck.yaml in {deck_dir}")
    out = []
    for k, raw in enumerate(paths):
        path = Path(os.path.expanduser(str(raw)))
        path = path if path.is_absolute() else (Path.cwd() / path)
        if not path.is_file():
            raise CacheError(f"no such file: {raw}")
        if path.suffix.lower() not in ACCEPTED:
            raise CacheError(f"{path.name}: livedeck shows {', '.join(ACCEPTED)} figures")
        wanted = ids[k] if ids and k < len(ids) and ids[k] else None
        out.append(_add_one(deck_dir, path, wanted, leads))
    return out


def _existing_for(deck_dir: Path, source: Path) -> Path | None:
    real = os.path.realpath(source)
    for folder in folders(deck_dir):
        try:
            card = read_card(folder)
        except CacheError:
            continue
        path = (card.get("source") or {}).get("path")
        if path and os.path.realpath(os.path.expanduser(str(path))) == real:
            return folder
    return None


def _add_one(deck_dir: Path, path: Path, wanted: str | None, leads: bool) -> dict:
    root = deck_dir / "figures"
    root.mkdir(exist_ok=True)
    other = path.parent if (path.parent / CARD).is_file() else None
    if other is not None and other.parent.resolve() != root.resolve():
        return _reuse(deck_dir, other, wanted)
    found = other if other is not None else _existing_for(deck_dir, path)
    if found is not None and wanted and slug(wanted) != found.name:
        # the same figure again under another id: a second view of it (another panel, other settings), its own folder
        return _copy_view(deck_dir, found, slug(wanted))
    if other is not None:                               # one of this deck's own cache folders
        return _record(deck_dir, other, "cached")
    sha = _sha256(path)
    if found is not None:
        card = read_card(found)
        if (card.get("source") or {}).get("sha256") == sha:
            return _record(deck_dir, found, "cached")
        _copy_images(path, found)
        update_card(found, source=_source(path, sha), check=None,
                    refreshed={"at": _now(), "previous_sha256": (card.get("source") or {}).get("sha256")})
        return _record(deck_dir, found, "refreshed")
    fid = _free_id(root, wanted or path.stem)
    folder = root / fid
    folder.mkdir()
    _copy_images(path, folder)
    card = {"id": fid, "added": _now(), "source": _source(path, sha)}
    parent = path.parent.parent
    if path.parent.name == "analysis" and (parent / CARD).is_file():
        # a plot made in the chat from another cached figure's data (livedeck py): its code is that folder's script
        try:
            other_card = read_card(parent)
        except CacheError:
            other_card = {}
        scripts = sorted(p.name for p in path.parent.glob("*.py"))
        card["derived_from"] = {"figure": parent.name, "folder": _home(parent.resolve()), "scripts": scripts}
        if other_card.get("python"):
            card["python"] = other_card["python"]
        leads = False
    if leads:
        card.update(collect_leads(path))
    _write_new(folder, card)
    return _record(deck_dir, folder, "added")


def add_image(deck_dir: Path, path: Path, wanted: str, source: dict) -> dict:
    """A new cache folder for an image that has no file of its own (a picture inside a presentation, ``livedeck
    import``): ``path`` is a copy of it, ``source`` what the card records about where it was found (it has no
    ``path``, so the figure is never reported stale).  Nothing is searched: there are no leads, and ``code``,
    ``data`` and ``python`` stay empty, ``draw.py`` the skeleton, until a person or an agent who knows the code fills
    them in (``livedeck fig`` then redraws it).  Returns the record of :func:`add` (status ``added``)."""
    deck_dir = Path(deck_dir).resolve()
    root = deck_dir / "figures"
    root.mkdir(exist_ok=True)
    folder = root / _free_id(root, wanted)
    folder.mkdir()
    _copy_images(Path(path), folder)
    _write_new(folder, {"id": folder.name, "added": _now(), "source": source})
    return _record(deck_dir, folder, "added")


def _free_id(root: Path, wanted: str) -> str:
    taken = {p.name for p in root.iterdir()}
    fid = base = slug(wanted)
    n = 2
    while fid in taken:
        fid = f"{base}-{n}"
        n += 1
    return fid


def _write_new(folder: Path, card: dict) -> None:
    """The card (with the parts the cache builder fills, empty), the default settings, the draw.py skeleton and the
    code/ data/ analysis/ folders of a new cache folder."""
    card.update({"code": None, "data": None, "context": None, "numbers": None, "checklist": None, "check": None})
    (folder / CARD).write_text(CARD_HEADER + yamlio.dumps(card), encoding="utf-8")
    write_settings(folder, dict(DEFAULT_SETTINGS))
    (folder / DRAW).write_text(DRAW_SKELETON, encoding="utf-8")
    for sub in ("code", "data", "analysis"):
        (folder / sub).mkdir(exist_ok=True)


def image_info(path: Path) -> dict:
    """``size`` [w, h] px, ``dpi`` and ``metadata`` (PNG text chunks: the software that drew it) of an image."""
    out: dict = {}
    try:
        from PIL import Image
        with Image.open(path) as im:
            out["size"] = [im.width, im.height]
            dpi = im.info.get("dpi")
            if dpi and dpi[0]:
                out["dpi"] = round(float(dpi[0]), 2)
            meta = {k: str(v)[:200] for k, v in im.info.items() if k not in ("dpi", "icc_profile", "exif", "transparency", "gamma")}
            if meta:
                out["metadata"] = meta
    except Exception:                                   # noqa: BLE001 - an SVG or a PDF
        pass
    return out


def _copy_original(path: Path, folder: Path) -> Path:
    """``original.<ext>`` (a PDF also as ``original.png``, a raster the browser can show) from the file as found;
    returns the file a slide can show.  ``figure.*`` is not touched."""
    suffix = path.suffix.lower()
    for old in folder.glob("original.*"):
        if old.suffix.lower() in ACCEPTED:
            old.unlink()
    shutil.copy2(path, folder / f"original{suffix}")
    if suffix != ".pdf":
        return folder / f"original{suffix}"
    raster = folder / "original.png"                    # the browser shows no PDF: a raster of it for the slide
    run = subprocess.run(["sips", "-s", "format", "png", "-Z", "2400", str(path), "--out", str(raster)],
                         capture_output=True, text=True)
    if run.returncode != 0 or not raster.exists():
        raise CacheError(f"could not turn {path.name} into a PNG for the slide (sips: {run.stderr.strip()[-200:]})")
    return raster


def _copy_images(path: Path, folder: Path) -> None:
    for old in folder.glob("figure.*"):
        if old.suffix.lower() in ACCEPTED:
            old.unlink()
    shown = _copy_original(path, folder)
    shutil.copy2(shown, folder / f"figure{shown.suffix}")


def _source(path: Path, sha: str) -> dict:
    stat = path.stat()
    out = {"path": _home(path.resolve()), "sha256": sha, "bytes": stat.st_size, "mtime_ns": stat.st_mtime_ns,
           "modified": dt.datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(timespec="seconds")}
    out.update(image_info(path))
    return out


def _reuse(deck_dir: Path, other: Path, wanted: str | None) -> dict:
    """Copy another deck's cache folder (last week's figure as a refresher): code, data, settings and all."""
    root = deck_dir / "figures"
    try:
        card = read_card(other)
    except CacheError:
        card = {}
    source = (card.get("source") or {}).get("path")
    if source:
        here = _existing_for(deck_dir, Path(os.path.expanduser(str(source))))
        if here is not None:
            return _record(deck_dir, here, "cached")
    taken = {p.name for p in root.iterdir()}
    fid = base = slug(wanted or other.name)
    n = 2
    while fid in taken:
        fid = f"{base}-{n}"
        n += 1
    shutil.copytree(other, root / fid, symlinks=True)
    update_card(root / fid, id=fid, reused_from={"folder": _home(other.resolve()), "at": _now()})
    return _record(deck_dir, root / fid, "reused")


def _copy_view(deck_dir: Path, folder: Path, fid: str) -> dict:
    """A copy of a cache folder under a new id, for a second view of the same figure (a panel of its own)."""
    target = deck_dir / "figures" / fid
    if target.exists():
        raise CacheError(f"figures/{fid} exists already")
    shutil.copytree(folder, target, symlinks=True, ignore=shutil.ignore_patterns("__pycache__"))
    update_card(target, id=fid, view_of={"figure": folder.name, "at": _now()})
    return _record(deck_dir, target, "copied")


def _record(deck_dir: Path, folder: Path, status: str) -> dict:
    card = read_card(folder)
    figure = next((p for p in sorted(folder.glob("figure.*")) if p.suffix.lower() in RASTER + (".svg",)), None)
    return {"id": folder.name, "dir": os.path.relpath(folder, deck_dir),
            "src": os.path.relpath(figure, deck_dir) if figure else None, "status": status,
            "source": card.get("source"), "repo": card.get("repo"), "python": card.get("python"),
            "leads": card.get("leads"), "built": bool((card.get("code") or {}).get("entry") or (card.get("code") or {}).get("reimplemented")) if isinstance(card.get("code"), dict) else False,
            "check": card.get("check")}


# ---------------------------------------------------------------------------------------------------- leads ---
def collect_leads(path: Path) -> dict:
    """Where to start looking for a figure's code and data, found mechanically: the project and code clone whose
    linked folder holds the file (``~/code/<repo>/output -> <Dropbox>/projects/<p>/data/output``) and its commit,
    code that names the file (git grep for its name, then for shorter prefixes of its stem), modules named like its
    stage folder, READMEs above it, data tables and provenance files beside it, the threads that mention it, and the
    repository's python.  Everything here is a lead, to be confirmed by reading the code."""
    real = Path(os.path.realpath(path))
    out: dict = {}
    project_root = _project_root(real)
    if project_root is not None:
        out["project"] = project_root.name
    hit = _repo_for(real)
    leads: dict = {}
    if hit is not None:
        repo, inside = hit
        out["repo"] = _git_info(repo)
        out["repo"]["figure_path"] = inside
        terms = _terms(real)
        code, term = _grep(repo, terms)
        if code:
            leads["code"] = code
            leads["code_term"] = term
        stage = _stage(inside)
        if stage:
            modules = _modules_named(repo, stage)
            if modules:
                leads["modules"] = modules
        py = _python_for(repo)
        if py:
            out["python"] = _home(py)
    readmes = _readmes(real, hit[0] if hit else None, project_root)
    scripts = _scripts_beside(real, project_root)
    if readmes:
        leads["readme"] = readmes
        named = {}
        for r in readmes:
            for f in r.pop("code_files", []):
                named.setdefault(f, Path(os.path.expanduser(r["path"])).parent)
        missing = []
        for f, folder in sorted(named.items()):
            beside = folder / f
            if beside.is_file():                      # a script kept with the outputs, often in no commit
                scripts.setdefault(str(beside), _script_lead(beside, real))
            elif hit is None or not ((hit[0] / f).exists() or _git(hit[0], "log", "--all", "-1", "--format=%h", "--", f)):
                missing.append(f)
        if missing:
            leads["missing_code"] = missing          # named by a README, nowhere here: another machine?
    if scripts:
        leads["scripts"] = sorted(scripts.values(), key=lambda s: (not s["names_figure"], s["path"]))[:12]
    tables = _tables(real)
    if tables:
        leads["tables"] = tables
    if project_root is not None:
        threads = _threads(project_root / "threads", real)
        if threads:
            leads["threads"] = threads
    out["leads"] = leads
    return out


def _project_root(real: Path) -> Path | None:
    parts = real.parts
    for i in range(len(parts) - 2, 0, -1):
        if parts[i] == "projects":
            return Path(*parts[: i + 2])
    return None


def _code_roots() -> list[Path]:
    raw = os.environ.get(CODE_ROOTS)
    roots = [Path(os.path.expanduser(p)) for p in raw.split(os.pathsep)] if raw else [Path.home() / "code"]
    return [r for r in roots if r.is_dir()]


def _repo_for(real: Path) -> tuple[Path, str] | None:
    """(clone, the figure's path inside it): the git repository the file is in, else the clone with the longest
    top-level link whose target holds the file (main clones before worktrees)."""
    run = subprocess.run(["git", "-C", str(real.parent), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    if run.returncode == 0 and run.stdout.strip():
        top = Path(run.stdout.strip())
        return top, os.path.relpath(real, top)
    best = None
    for root in _code_roots():
        try:
            repos = [p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".") and (p / ".git").exists()]
        except OSError:
            continue
        for repo in repos:
            try:
                entries = list(repo.iterdir())
            except OSError:
                continue
            for entry in entries:
                if not entry.is_symlink():
                    continue
                target = Path(os.path.realpath(entry))
                if target == real or target in real.parents:
                    score = (len(target.parts), (repo / ".git").is_dir())
                    if best is None or score > best[0]:
                        best = (score, repo, str(Path(entry.name) / real.relative_to(target)))
    return (best[1], best[2]) if best else None


def _git(repo: Path, *args: str) -> str:
    run = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=30)
    return run.stdout.strip() if run.returncode == 0 else ""


def _git_info(repo: Path) -> dict:
    dirty = _git(repo, "status", "--porcelain", "--untracked-files=no")
    return {"path": _home(repo), "commit": _git(repo, "rev-parse", "HEAD"), "branch": _git(repo, "rev-parse", "--abbrev-ref", "HEAD"),
            "dirty": bool(dirty), "remote": _git(repo, "remote", "get-url", "origin") or None}


def _terms(real: Path) -> list[str]:
    """The file name, its stem, then shorter and shorter prefixes of the stem (``user_spec_decoder_0915_ACC`` ->
    ``user_spec_decoder_0915`` -> ``user_spec_decoder``), for code that builds the name with an f-string."""
    terms = [real.name, real.stem]
    tokens = re.split(r"([_\-.])", real.stem)
    words = tokens[0::2]
    for n in range(len(words) - 1, 1, -1):
        prefix = "".join(tokens[: 2 * n - 1])
        if len(prefix) >= 6:
            terms.append(prefix)
    if len(words) >= 2 and len(words[0]) >= 6:
        terms.append(words[0])
    seen, out = set(), []
    for t in terms:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out


EXCLUDE = (":(exclude)*.ipynb", ":(exclude)*.html", ":(exclude)*.svg", ":(exclude)*.csv", ":(exclude)*.json",
           ":(exclude)*.log", ":(exclude)*.md")


def _grep(repo: Path, terms: list[str]) -> tuple[list[dict], str | None]:
    """Code lines naming the figure: the checked-out tree first, then every local and remote branch (the code that
    made a figure may sit on a task branch); each hit {file, line, text, ref?}."""
    refs = [r for r in _git(repo, "for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes").splitlines()
            if r and not r.endswith("/HEAD")]
    for scope in ([], refs):
        if scope is refs and not refs:
            break
        for term in terms:
            run = subprocess.run(["git", "-C", str(repo), "grep", "-n", "-I", "-F", "--full-name", "-e", term, *scope, "--", *EXCLUDE],
                                 capture_output=True, text=True, timeout=120)
            lines = [line for line in run.stdout.splitlines() if line.strip()]
            if not lines:
                continue
            out, seen = [], set()
            for line in lines:
                ref = None
                if scope:
                    ref, _, line = line.partition(":")
                file, _, rest = line.partition(":")
                number, _, text = rest.partition(":")
                if (file, number) in seen:                     # the same line on several branches: once
                    continue
                seen.add((file, number))
                hit = {"file": file, "line": int(number) if number.isdigit() else None, "text": " ".join(text.split())[:160]}
                if ref:
                    hit["ref"] = ref.replace("refs/heads/", "").replace("refs/remotes/", "")
                out.append(hit)
                if len(out) >= 25:
                    break
            return out, term
    return [], None


def _stage(inside: str) -> str | None:
    parts = Path(inside).parts
    return parts[1] if len(parts) > 2 and parts[0] in ("output", "outputs", "results", "data") else None


def _modules_named(repo: Path, stage: str) -> list[str]:
    files = _git(repo, "ls-files", "*.py").splitlines()
    key = stage.lower().replace("-", "_")
    return [f for f in files if key in Path(f).stem.lower()][:10]


def _python_for(repo: Path) -> Path | None:
    env = repo / "environment.yml"
    if env.is_file():
        m = re.search(r"^name:\s*(\S+)", env.read_text(encoding="utf-8", errors="replace"), re.M)
        if m:
            for base in ("~/miniconda", "~/miniconda3", "~/anaconda3", "~/mambaforge", "~/miniforge3", "/opt/miniconda3",
                         "/opt/homebrew/Caskroom/miniconda/base"):
                py = Path(os.path.expanduser(base)) / "envs" / m.group(1) / "bin" / "python"
                if py.exists():
                    return py
    for venv in (".venv", "venv"):
        py = repo / venv / "bin" / "python"
        if py.exists():
            return py
    return None


def _readmes(real: Path, repo: Path | None, project_root: Path | None) -> list[dict]:
    out = []
    folder = real.parent
    for _ in range(5):
        readme = folder / "README.md"
        if readme.is_file():
            text = readme.read_text(encoding="utf-8", errors="replace")
            lines = text.splitlines()
            heading = next((line.strip("# ").strip() for line in lines if line.startswith("#")), "")
            names = {real.name, real.stem, real.parent.name}
            mentions = [" ".join(line.split())[:200] for line in lines if any(n in line for n in names)][:6]
            commands = [" ".join(line.split())[:200] for line in lines if re.search(r"\bpython\b.*-m\b|\bsh\b .*\.sh|\bsbatch\b", line)][:6]
            code_files = sorted(set(re.findall(r"\b[\w./-]+\.py\b", text)))[:20]
            out.append({"path": _home(readme), "heading": heading[:160], "mentions": mentions, "commands": commands,
                        "code_files": code_files})
        if folder.parent == folder or (project_root is not None and folder == project_root) or len(out) >= 3:
            break
        folder = folder.parent
    return out


def _script_lead(path: Path, real: Path) -> dict:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    lines = [n for n, line in enumerate(text.splitlines(), 1) if any(t in line for t in _terms(real)[:4])]
    return {"path": _home(path), "names_figure": bool(lines), "lines": lines[:5]}


def _scripts_beside(real: Path, project_root: Path | None) -> dict:
    """Python scripts kept next to the outputs (the figure's folder and the two above it, not past the project):
    an analysis run from the output folder is often in no repository.  Those naming the figure first."""
    out: dict = {}
    folder = real.parent
    for _ in range(3):
        try:
            for p in sorted(folder.glob("*.py")):
                out[str(p)] = _script_lead(p, real)
        except OSError:
            pass
        if folder.parent == folder or (project_root is not None and folder == project_root):
            break
        folder = folder.parent
    return out


def _tables(real: Path) -> list[dict]:
    """Data files beside the figure: its folder, its parent, and their tables/ data/ summary/ subfolders."""
    candidates, seen = [], set()
    for folder in (real.parent, real.parent.parent):
        for sub in (folder, folder / "tables", folder / "data", folder / "summary"):
            if not sub.is_dir() or sub in seen:
                continue
            seen.add(sub)
            try:
                for p in sorted(sub.iterdir()):
                    if p.is_file() and p.suffix.lower() in DATA_SUFFIXES:
                        candidates.append(p)
            except OSError:
                continue
    stem = real.stem.lower()

    def rank(p: Path):
        """The figure's own tables first (their name starts with its stem), then provenance files, then by how long a
        prefix they share with the stem (the same stage's other figures share less)."""
        name = p.name.lower()
        shared = len(os.path.commonprefix([name, stem]))
        return (0 if name.startswith(stem) else 1 if "provenance" in name else 2, -shared, name)

    return [{"path": _home(p), "bytes": p.stat().st_size} for p in sorted(candidates, key=rank)[:30]]


def _threads(store: Path, real: Path) -> list[dict]:
    """Threads (append-only records of the conversations that did the work) mentioning the figure: by its file name
    or stem, else by the longest prefix of its stem any thread names (``user_spec_decoder``), else by its folder
    (``world_decoding/audit``).  Most mentions first, with the newest mentioning line and the term that matched."""
    if not store.is_dir():
        return []
    texts = []
    for thread in sorted(p for p in store.iterdir() if p.is_dir()):
        for f in sorted(list(thread.glob("entries/*.md")) + list(thread.glob("*.md"))):
            try:
                texts.append((thread.name, f.name, f.read_text(encoding="utf-8", errors="replace").splitlines()))
            except OSError:
                continue
    folder = "/".join(real.parts[-3:-1])
    groups = [[real.name, real.stem]] + [[t] for t in _terms(real)[2:] if len(t) >= 10] + [[folder]]
    for terms in groups:
        counts: dict[str, list] = {}
        for thread, name, lines in texts:
            for line in lines:
                if any(term in line for term in terms):
                    row = counts.setdefault(thread, [0, None, None])
                    row[0] += 1
                    row[1], row[2] = name, " ".join(line.split())[:220]
        if counts:
            rows = [{"id": k, "mentions": v[0], "latest": v[2], "entry": v[1], "term": terms[-1]} for k, v in counts.items()]
            rows.sort(key=lambda r: (-r["mentions"], r["id"]))
            return rows[:8]
    return []


# ------------------------------------------------------------------------ handed-over code waits for a person's word ---
def waits(folder: Path) -> bool:
    """True while a figure folder that ``livedeck fill`` filled from a handoff has not been allowed to run its code:
    its card carries a ``handoff`` record and no ``handoff.allowed``.  Only such folders ever wait: one made by
    ``livedeck add`` and a cache builder, or filled by hand, has no ``handoff`` record."""
    try:
        record = read_card(folder).get("handoff")
    except CacheError:
        return False
    return isinstance(record, dict) and not record.get("allowed")


def allow_command(deck_dir: Path, ids: list) -> str:
    """The command that gives the word, as the user types it: through the deck's own ``ld`` where it has one
    (``livedeck`` need not be on the PATH), else ``livedeck``."""
    deck_dir = Path(deck_dir).resolve()                 # absolute: `ld allow . ID` would be the system's linker
    program = shlex.quote(str(deck_dir / "ld")) if (deck_dir / "ld").is_file() else "livedeck"
    return f"{program} allow {shlex.quote(str(deck_dir))} {' '.join(ids)}"


def wait_text(folder: Path) -> str:
    """What every refusal says: which figure waits, where its code is to read, and that the word is the user's (the
    one who ran the command that was refused is often an agent, and the word is never an agent's)."""
    folder = Path(folder)
    code = sorted(p.name for p in (folder / "code").iterdir() if p.is_file()) if (folder / "code").is_dir() else []
    deck_dir = folder.parent.parent
    return (f"{folder.name} waits for the user's word: its code was handed over with the deck (livedeck fill) and nothing of "
            f"it has been run. The word is the user's to give, after reading figures/{folder.name}/draw.py and "
            f"figures/{folder.name}/code/ ({', '.join(code) or 'empty'}): {allow_command(deck_dir, [folder.name])} "
            f"(an agent never runs it)")


def require_word(folder: Path) -> None:
    """Refuse (CacheError) to run anything in a figure folder that waits.  Called where a figure's code is started:
    :func:`draw` (every redraw: ``fig``, the editor's figure settings, ``build``, ``cache check``) and
    :func:`run_python` (``livedeck py``), before any process is made, so nothing of a waiting script runs, not even
    up to an import."""
    if waits(folder):
        raise CacheError(wait_text(folder))


def waiting_folders(deck_dir: Path) -> list[Path]:
    """Return every figure-cache folder in ``deck_dir`` waiting for user approval (``handoff`` without ``allowed``)."""
    return [f for f in folders(Path(deck_dir).resolve()) if waits(f)]


def allow_figure(deck_dir: Path, keys: list, everything: bool = False) -> list[dict]:
    """Give the word for figures that wait (``livedeck allow``): ``handoff.allowed: {at, by}`` in each card, after
    which their code runs like any other figure's.  ``keys`` name figures as every command does (a cache id, a page,
    ``slide/element`` ...); ``everything`` takes every figure of the deck that waits.  A figure that never waited (no
    ``handoff`` record) is refused, and then nothing is written.  Returns [{figure, status: allowed | already
    allowed, at?, by?}]."""
    deck_dir = Path(deck_dir).resolve()
    if everything and keys:
        raise CacheError("name the figures, or take --all: not both")
    targets = waiting_folders(deck_dir) if everything else [resolve(deck_dir, str(key)) for key in keys]
    seen, records = [], {}
    for folder in targets:
        if folder in seen:
            continue
        record = read_card(folder).get("handoff")
        if not isinstance(record, dict):
            raise CacheError(f"{folder.name} was not filled from a handoff folder: it never waited, and its code runs as it is")
        seen.append(folder)
        records[folder] = record
    try:
        import getpass
        who = getpass.getuser()
    except Exception:                                   # noqa: BLE001 - no user name in this environment
        who = "unknown"
    out = []
    for folder in seen:
        record = records[folder]
        if record.get("allowed"):
            out.append({"figure": folder.name, "status": "already allowed", **dict(record["allowed"])})
            continue
        word = {"at": _now(), "by": who}
        update_card(folder, handoff=dict(record, allowed=word))
        out.append({"figure": folder.name, "status": "allowed", **word})
    return out


#: Backward-compatible entry point for figure-cache approval.
allow = allow_figure


# ---------------------------------------------------------------------------------------------- drawing it ---
def draw(folder: Path, out: Path, settings: dict | None = None, box=None, env: dict | None = None,
         timeout: float = 900) -> float:
    """Run the folder's draw.py with its python: OUT, ``--set`` the settings, ``--box`` the slot in inches."""
    folder = Path(folder)
    require_word(folder)
    if not (folder / DRAW).is_file():
        raise CacheError(f"{folder.name} has no {DRAW} yet: build the cache (its brief: `livedeck guide --print cache-brief`)")
    py = python_of(folder)
    cmd = [py, str(folder / DRAW), str(Path(out).resolve())]
    if settings:
        cmd += ["--set", json.dumps(settings)]
    if box:
        cmd += ["--box", *[str(v) for v in box]]
    started = time.time()
    try:
        run = subprocess.run(cmd, cwd=folder, capture_output=True, text=True, timeout=timeout,
                             env={**os.environ, "MPLBACKEND": "Agg", "PYTHONDONTWRITEBYTECODE": "1", **(env or {})})
    except FileNotFoundError:
        raise CacheError(f"{folder.name}: python not found: {py} (figure.yaml `python`)") from None
    except subprocess.TimeoutExpired:
        raise CacheError(f"{folder.name}: draw.py took longer than {timeout:.0f} s") from None
    if run.returncode != 0 or not Path(out).exists():
        tail = "\n".join((run.stderr or run.stdout).strip().splitlines()[-14:])
        raise CacheError(f"{folder.name}: draw.py failed (exit {run.returncode}):\n{tail}")
    return round(time.time() - started, 2)


def defaults(folder: Path) -> dict:
    return {k: v["default"] for k, v in read_settings(folder).items() if "default" in v}


def check(deck_dir: Path, key: str, figure: str | None = None) -> dict:
    """Redraw the figure from its cache with every setting at its default and compare it with the original, pixel
    by pixel; the result is kept as ``check`` in figure.yaml (``ok`` when no pixel differs)."""
    deck_dir = Path(deck_dir).resolve()
    return check_folder(deck_dir, resolve(deck_dir, key, figure))


def check_folder(deck_dir: Path, folder: Path) -> dict:
    """:func:`check` for a cache folder that is already known (``livedeck build --pull`` after it brought new data)."""
    from . import figs
    deck_dir = Path(deck_dir).resolve()
    require_word(folder)                                # before anything is recorded in the card
    original = next((p for p in sorted(folder.glob("original.*")) if p.suffix.lower() in RASTER), None)
    if original is None:
        raise CacheError(f"{folder.name} has no raster original to compare with")
    work = deck_dir / ".livedeck" / "figs"
    work.mkdir(parents=True, exist_ok=True)
    out = work / f".check-{folder.name}-{os.getpid()}{original.suffix}"
    record: dict = {"at": _now(), "python": _home(python_of(folder))}
    try:
        record["seconds"] = draw(folder, out, defaults(folder))
        diff = figs.compare(original, out)
        record.update(pixels_changed=diff.get("changed"), of=diff.get("pixels"), bbox=diff.get("bbox"), size=diff.get("size"),
                      size_original=diff.get("size_before"))
        record["ok"] = diff.get("changed") == 0
        if not record["ok"]:
            sheet = figs.before_after(original, out, diff.get("bbox"), work / f"check-{folder.name}.png")
            record["diff_png"] = os.path.relpath(sheet, deck_dir)
    except CacheError as error:
        record.update(ok=False, error=str(error)[-600:])
    finally:
        out.unlink(missing_ok=True)
    versions = _versions(python_of(folder))
    if versions:
        record["versions"] = versions
    software = str(((read_card(folder).get("source") or {}).get("metadata") or {}).get("Software") or "")
    drawn = re.search(r"Matplotlib version\s*([\d.]+)", software)
    if drawn and versions and versions.get("matplotlib") and drawn.group(1) != versions["matplotlib"]:
        record["note"] = (f"the original was drawn with matplotlib {drawn.group(1)}, this python has {versions['matplotlib']}: "
                          "text is placed and antialiased differently, so text pixels differ even when the code is the same")
    update_card(folder, check=record)
    return dict(record, id=folder.name)


def _versions(py: str) -> dict | None:
    code = ("import json, sys, importlib.metadata as m\nout = {'python': sys.version.split()[0]}\n"
            "for p in ('matplotlib', 'numpy', 'pandas', 'scipy', 'seaborn', 'figure_style'):\n"
            "    try: out[p] = m.version(p)\n    except Exception: pass\nprint(json.dumps(out))")
    try:
        run = subprocess.run([py, "-c", code], capture_output=True, text=True, timeout=60)
        return json.loads(run.stdout.strip().splitlines()[-1]) if run.returncode == 0 else None
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


def listing(deck_dir: Path) -> list[dict]:
    """One row per cache folder: its id, source, code entry, data, last check, and ``used``: every element that shows
    it, as {page, slide, element, at} (``at`` is ``slide/element``, the name every command takes for exactly that
    figure; the cache id is the folder's name, the element id the figure's name on its slide)."""
    deck_dir = Path(deck_dir).resolve()
    used: dict[str, list[dict]] = {}
    try:
        from .model import Deck
        for s in Deck.load(deck_dir).resolved()["slides"]:
            for el in s["elements"]:
                f = folder_of(deck_dir, el.get("src")) if el.get("kind") == "image" else None
                if f is not None:
                    used.setdefault(f.name, []).append({"page": s["number"], "slide": s["id"], "element": el["id"],
                                                        "at": f"{s['id']}/{el['id']}"})
    except Exception:                                   # noqa: BLE001 - a broken deck still lists its cache
        pass
    rows = []
    for folder in folders(deck_dir):
        try:
            card = read_card(folder)
        except CacheError as error:
            rows.append({"id": folder.name, "error": str(error)})
            continue
        code = card.get("code") if isinstance(card.get("code"), dict) else {}
        data = card.get("data") if isinstance(card.get("data"), list) else []
        size = sum(p.stat().st_size for p in (folder / "data").rglob("*") if p.is_file()) if (folder / "data").is_dir() else 0
        on = used.get(folder.name, [])
        rows.append({"id": folder.name, "source": (card.get("source") or {}).get("path"),
                     "slides": [f"p{u['page'] or '-'} {u['slide']}" for u in on], "used": on,
                     "entry": code.get("entry"), "data_files": len(data), "data_bytes": size, "check": card.get("check"),
                     "python": card.get("python")})
    return rows


# ------------------------------------------------------------------------------ new data (livedeck build --pull) ---
def drawable(folder: Path) -> bool:
    """True when the folder's draw.py is filled in (there, and not the skeleton): livedeck can redraw the figure."""
    try:
        return SKELETON_MARK not in (Path(folder) / DRAW).read_text(encoding="utf-8")
    except OSError:
        return False


def data_source(card: dict, record: dict) -> Path | None:
    """The file a ``data`` record's table was copied from: its ``from`` as a path (``~`` for home; a relative one is
    under the card's ``repo.path``).  None when the record names none."""
    raw = str(record.get("from") or "").strip()
    if not raw:
        return None
    path = Path(os.path.expanduser(raw))
    if not path.is_absolute():
        repo = card.get("repo") if isinstance(card.get("repo"), dict) else {}
        if not repo.get("path"):
            return None
        path = Path(os.path.expanduser(str(repo["path"]))) / path
    return path


def pull(deck_dir: Path, keep: Path) -> list[dict]:
    """Bring changed sources into every figure folder of the deck (``livedeck build --pull``; docs/CONTRACT.md §8).

    A ``data`` record whose ``rule`` begins ``copied`` is copied again from its ``from`` when that file's sha256 is
    no longer the table's (the record's ``sha256`` is updated); any other rule (``extracted: ...``) is only listed.
    In a handed-over figure for whose code the word was given (``handoff.allowed``), only a plain table or a picture
    is copied again (``PLAIN_DATA``, by the file's name): a changed file of any other type could be loaded as code,
    so it is listed as not pulled and stays as it was read.
    When the figure's own file (``source.path``) changed, ``original.*`` and ``source`` are replaced as ``livedeck
    add`` does, but ``figure.*`` stays for the build to redraw from the folder at its settings (a folder without
    drawing code takes the new picture as its figure too).  A folder that got anything new is checked again (``cache
    check``).  Every file replaced is first copied under ``keep`` (``figures/<id>/...``).  Nothing outside the deck
    is written.  Returns one row per table and per refreshed original or check: {figure, what, status, note?,
    from?, kept?}; ``status`` is ``copied``, ``unchanged``, ``not pulled`` (another rule, a ``file`` outside the
    folder, or a file that could be loaded as code after the word was given), ``source missing``, ``failed`` (a copy that went wrong), ``refreshed``, ``ok`` or ``differs``."""
    deck_dir, keep = Path(deck_dir).resolve(), Path(keep)
    rows: list[dict] = []
    for folder in folders(deck_dir):
        try:
            card = read_card(folder)
        except CacheError as error:
            rows.append({"figure": folder.name, "what": CARD, "status": "failed", "note": str(error)})
            continue
        got_new = False
        for k, record in enumerate(card.get("data") if isinstance(card.get("data"), list) else []):
            if isinstance(record, dict) and record.get("file"):
                row = _pull_table(folder, card, k, record, keep)
                rows.append(row)
                got_new = got_new or row["status"] == "copied"
        row = _pull_original(folder, card, keep)
        if row is not None:
            rows.append(row)
            got_new = got_new or row["status"] == "refreshed"
        if got_new and drawable(folder) and not waits(folder) and any(p.suffix.lower() in RASTER for p in folder.glob("original.*")):
            result = check_folder(deck_dir, folder)
            if result.get("ok"):
                rows.append({"figure": folder.name, "what": "check", "status": "ok", "note": "redraws the original exactly"})
            elif result.get("error"):
                rows.append({"figure": folder.name, "what": "check", "status": "failed", "note": str(result["error"]).splitlines()[-1][:200]})
            else:
                rows.append({"figure": folder.name, "what": "check", "status": "differs",
                             "note": f"{result.get('pixels_changed')} of {result.get('of')} px differ from the original"
                                     + (f"; old | new: {result['diff_png']}" if result.get("diff_png") else "")})
    return rows


def _keep(folder: Path, path: Path, keep: Path) -> str:
    """Copy a file of a figure folder under ``keep`` before it is replaced; returns where it is now."""
    target = keep / "figures" / folder.name / path.relative_to(folder)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, target)
    return str(target)


def _pull_table(folder: Path, card: dict, index: int, record: dict, keep: Path) -> dict:
    name = str(record["file"])
    row = {"figure": folder.name, "what": name}
    rule = " ".join(str(record.get("rule") or "").split())
    if not rule.lower().startswith("copied"):
        return dict(row, status="not pulled", note=f"its rule is not `copied` ({rule[:80] or 'none'}): bring it in by hand")
    dest = folder / name
    if folder.resolve() not in dest.resolve().parents:
        return dict(row, status="not pulled", note="its `file` is not inside this figure's folder")
    source = data_source(card, record)
    if source is None or not source.is_file():
        return dict(row, status="source missing", note=f"{record.get('from') or 'no `from`'}: the table in the folder is kept")
    try:
        sha = _sha256(source)
        if dest.is_file() and _sha256(dest) == sha:
            return dict(row, status="unchanged")
        handed = card.get("handoff") if isinstance(card.get("handoff"), dict) else {}
        if handed.get("allowed") and dest.suffix.lower() not in PLAIN_DATA:
            # the word was given for the folder as it was read: after it, a file that could run or be loaded as code
            # changes only by a person's hands
            return dict(row, status="not pulled", **{"from": _home(source)},
                        note=f"the word was given for this figure's code, and {dest.name} is not a plain table or a picture "
                             f"({', '.join(PLAIN_DATA)}): it could be loaded as code, so the copy in the folder stays. To take "
                             f"the new one, read it and copy it in by hand")
        kept = _keep(folder, dest, keep) if dest.is_file() else None
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{dest.name}.{os.getpid()}.livedeck-tmp")
        shutil.copy2(source, tmp)
        os.replace(tmp, dest)
        path = folder / CARD
        doc = yamlio.load(path)
        doc["data"][index]["sha256"] = sha
        yamlio.write_atomic(path, yamlio.dumps(doc))
    except (OSError, KeyError, IndexError, TypeError) as error:
        return dict(row, status="failed", note=f"{error.__class__.__name__}: {error}")
    return dict(row, status="copied", kept=kept, **{"from": _home(source)})


def _pull_original(folder: Path, card: dict, keep: Path) -> dict | None:
    """The figure as found, again, when its file changed (None when it did not, or when it has no file of its own)."""
    source = card.get("source") if isinstance(card.get("source"), dict) else {}
    if not source.get("path"):
        return None
    row = {"figure": folder.name, "what": "original"}
    real = Path(os.path.expanduser(str(source["path"])))
    if not real.is_file():
        return dict(row, status="source missing", note=f"{source['path']}: the original in the folder is kept")
    try:
        sha = _sha256(real)
        if sha == source.get("sha256"):
            return None
        redrawn = drawable(folder)
        old = [p for p in sorted(folder.glob("original.*")) + ([] if redrawn else sorted(folder.glob("figure.*")))
               if p.suffix.lower() in ACCEPTED]
        kept = [_keep(folder, p, keep) for p in old]
        if redrawn:
            _copy_original(real, folder)
        else:
            _copy_images(real, folder)                  # nothing can redraw it: the new picture is its figure too
        update_card(folder, source=_source(real, sha), check=None,
                    refreshed={"at": _now(), "previous_sha256": source.get("sha256")})
    except (OSError, CacheError) as error:
        return dict(row, status="failed", note=f"{error.__class__.__name__}: {error}")
    return dict(row, status="refreshed", kept=os.path.dirname(kept[0]) if kept else None, **{"from": _home(real)},
                note=None if redrawn else "no drawing code in this folder: the new picture is its figure too")


# ---------------------------------------------------------------------------------------------- quick python ---
def run_python(deck_dir: Path, key: str, code: str | None = None, script: str | None = None, args: list | None = None,
               save: str | None = None, figure: str | None = None) -> int:
    """Run python in the figure's folder with its python and code/ on the path, against its data/ (a quick analysis
    in the chat).  A script, or code with ``save``, is kept in analysis/ with its output; every run is logged in
    analysis/RUNS.jsonl.  Returns the exit status."""
    folder = resolve(Path(deck_dir).resolve(), key, figure)
    require_word(folder)
    py = python_of(folder)
    analysis = folder / "analysis"
    analysis.mkdir(exist_ok=True)
    name = None
    if code is not None and save:
        name = slug(save, 40)
        (analysis / f"{name}.py").write_text(code.rstrip() + "\n", encoding="utf-8")
        target = analysis / f"{name}.py"
    elif code is not None:
        target = None
    elif script:
        src = Path(os.path.expanduser(script))
        src = src if src.is_absolute() else Path.cwd() / src
        if not src.is_file():
            raise CacheError(f"no such script: {script}")
        if analysis.resolve() not in src.resolve().parents:
            shutil.copy2(src, analysis / src.name)
        name = Path(src.name).stem
        target = analysis / src.name
    else:
        raise CacheError("give the code (-c) or a script")
    if target is None:
        cmd = [py, "-c", code, *[str(a) for a in args or []]]
    else:
        # through runpy, so the script's own folder is not first on sys.path: analysis/numbers.py must not shadow
        # Python's numbers module (numpy imports it); the folder itself (code/, data/) is the working directory
        rel = os.path.relpath(target, folder)
        cmd = [py, "-c", RUN_SCRIPT, rel, *[str(a) for a in args or []]]
    env = {**os.environ, "MPLBACKEND": "Agg", "PYTHONDONTWRITEBYTECODE": "1", "LIVEDECK_FIG": str(folder),
           "PYTHONPATH": os.pathsep.join([str(folder / "code"), *([os.environ["PYTHONPATH"]] if os.environ.get("PYTHONPATH") else [])])}
    started = time.time()
    run = subprocess.run(cmd, cwd=folder, capture_output=True, text=True, env=env)
    sys.stdout.write(run.stdout)
    sys.stderr.write(run.stderr)
    if name:
        (analysis / f"{name}.out.txt").write_text(run.stdout + (("\n--- stderr\n" + run.stderr) if run.stderr.strip() else ""), encoding="utf-8")
    with (analysis / "RUNS.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"t": _now(), "script": f"analysis/{name}.py" if name else None, "code": code if code and not name else None,
                             "args": [str(a) for a in args or []], "exit": run.returncode, "seconds": round(time.time() - started, 2)},
                            ensure_ascii=False) + "\n")
    return run.returncode


RUN_SCRIPT = "import runpy, sys; sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name='__main__')"


# --------------------------------------------------------------------------------------- the built-in provider ---
def provider_command(deck_dir: Path, args: list[str], env: dict | None = None):
    """The figure provider protocol (docs/CONTRACT.md §8: list, info, draw, set, edit) for cached figures, answered
    in-process; ``NAME`` is the cache id.  Settings live in settings.json (``settings: code``)."""
    deck_dir = Path(deck_dir)
    if not args:
        raise CacheError("no provider command")
    command, rest = args[0], list(args[1:])
    if command == "list":
        return {"figures": [p.name for p in folders(deck_dir)]}
    if not rest:
        raise CacheError(f"{command} needs a figure")
    folder = deck_dir / "figures" / rest[0]
    if not (folder / CARD).is_file():
        raise CacheError(f"no cached figure {rest[0]!r}")
    opts = _options(rest[1:])
    if command == "info":
        return _info(deck_dir, folder)
    if command == "draw":
        if not opts["positional"]:
            raise CacheError("draw needs OUT")
        settings = json.loads(opts["set"]) if opts.get("set") else None
        seconds = draw(folder, Path(opts["positional"][0]), settings, opts.get("box"), env)
        return {"out": opts["positional"][0], "seconds": seconds}
    if command == "set":
        current = read_settings(folder)
        given = json.loads(opts["set"]) if opts.get("set") else {}
        unset = json.loads(opts["unset"]) if opts.get("unset") else []
        before = {k: current[k].get("value") for k in given if k in current}
        for k, v in given.items():
            current.setdefault(k, {})["value"] = v
        for k in unset:
            current.pop(k, None)
        write_settings(folder, current)
        return {"file": str(folder / SETTINGS), "line": None, "code": json.dumps(given, ensure_ascii=False), "before": before}
    if command == "edit":
        target = folder / ("code" if opts["positional"] else "") / (opts["positional"][0] if opts["positional"] else DRAW)
        return {"path": str(target), "line": _def_line(target, "draw") if target.name == DRAW else None, "copied_from": None}
    raise CacheError(f"unknown provider command {command!r}")


def _options(rest: list[str]) -> dict:
    out: dict = {"positional": []}
    k = 0
    while k < len(rest):
        if rest[k] == "--set":
            out["set"] = rest[k + 1]
            k += 2
        elif rest[k] == "--unset":
            out["unset"] = rest[k + 1]
            k += 2
        elif rest[k] == "--box":
            out["box"] = (float(rest[k + 1]), float(rest[k + 2]))
            k += 3
        else:
            out["positional"].append(rest[k])
            k += 1
    return out


def _def_line(path: Path, name: str) -> int | None:
    try:
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if line.startswith(f"def {name}("):
                return n
    except OSError:
        pass
    return None


def _info(deck_dir: Path, folder: Path) -> dict:
    card = read_card(folder)
    code = card.get("code") if isinstance(card.get("code"), dict) else {}
    entry = code.get("entry") if isinstance(code.get("entry"), dict) else {}
    repo = card.get("repo") if isinstance(card.get("repo"), dict) else {}
    functions = []
    if entry:
        where = entry.get("file")
        if where:                       # a script kept beside the outputs is ~/... or absolute; only a relative one is in the repo
            where = Path(os.path.expanduser(str(where)))
            if not where.is_absolute() and repo.get("path"):
                where = Path(os.path.expanduser(str(repo["path"]))) / where
        functions.append({"name": entry.get("function") or "?", "file": str(where), "line": entry.get("line")})
    for p in sorted((folder / "code").rglob("*.py")) if (folder / "code").is_dir() else []:
        functions.append({"name": p.stem, "file": str(p), "line": 1})
    draw_line = _def_line(folder / DRAW, "draw")
    settings = [dict({"name": k}, **{f: v[f] for f in ("value", "default", "min", "max", "step", "choices", "label") if f in v})
                for k, v in read_settings(folder).items()]
    source = card.get("source") or {}
    return {"name": folder.name,
            "entry": {"file": str(folder / DRAW), "line": draw_line, "code": "draw(out, settings, box)"} if draw_line else None,
            "functions": functions, "data": str(folder / "data"), "settings": settings, "python": card.get("python"),
            "cache": {"dir": os.path.relpath(folder, deck_dir), "source": source.get("path"), "repo": repo.get("path"),
                      "commit": (repo.get("commit") or "")[:10] or None, "built": bool(entry or code.get("reimplemented")), "check": card.get("check"),
                      "threads": [t.get("id") for t in ((card.get("leads") or {}).get("threads") or [])][:4],
                      "context": card.get("context")}}


# ------------------------------------------------------------------------------------------------ templates ---
CARD_HEADER = """\
# livedeck figure cache card (docs/CONTRACT.md §8).  `livedeck add` wrote source, repo, python and leads; the cache
# builder fills code, data, context, numbers and checklist; `livedeck cache check` writes check.  Edit freely.
#   code:      {entry: {file, function, line}, files: [{path: code/x.py, from: repo file, lines: a-b}], command: ...}
#   data:      [{file: data/x.csv, from: path, sha256: ..., rule: copied | extracted: how}]
#   context:   {what: what was done, expect: what was expected, found: what it shows, caveats: ...}
#   numbers:   {name: {value: ..., from: analysis/slide_numbers.py}} the numbers the bullets quote
#   checklist: {axis_labels: true, legend: true, units: true}         (the template: label your axes, add the legend)
"""

DEFAULT_SETTINGS = {
    "fit_slot": {"value": False, "default": False, "label": "fit the slide (presentation style)"},
    "font_pt": {"value": 20, "default": 20, "min": 15, "max": 28, "step": 1, "label": "text size on the slide (pt)"},
}

DRAW_SKELETON = '''\
"""Draw this figure from code/ and data/ only (livedeck figure cache; the deck's CLAUDE.md has the procedure).

    PYTHON draw.py OUT [--set JSON] [--box W_IN H_IN]

PYTHON is figure.yaml's `python`.  The settings are settings.json's values, with --set on top.  --box is the figure's
box on the slide in inches.  With every setting at its default this must redraw original.* pixel for pixel
(`livedeck cache check . ID`); `fit_slot` redraws it for its slot in the presentation style (slide_style below).
"""
from __future__ import annotations

import argparse
import contextlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
sys.dont_write_bytecode = True                  # no __pycache__ in the cache folder (it lives in Dropbox)
sys.path.insert(0, str(HERE / "code"))


def settings(overrides: dict) -> dict:
    spec = json.loads((HERE / "settings.json").read_text()) if (HERE / "settings.json").exists() else {}
    values = {k: (v.get("value", v.get("default")) if isinstance(v, dict) else v) for k, v in spec.items()}
    values.update(overrides)
    return values


def slide_style(s: dict, box):
    """matplotlib settings for a redraw that fits the slide (`fit_slot`): the presentation profile of figure_style
    (github.com/aidapiccato/figure-style, set_poster_style) when that package is installed in this python, else the
    same values here; text at `font_pt`, the figure the size of its slot, a transparent background so the slide's grey
    shows through.  Without `fit_slot` nothing changes, so the defaults still redraw the original."""
    if not (s.get("fit_slot") and box):
        return contextlib.nullcontext()
    import matplotlib as mpl
    rc = {}
    try:
        from figure_style import set_poster_style
        set_poster_style()
    except ImportError:
        rc.update({"font.family": "sans-serif", "font.sans-serif": ["Arial", "Helvetica", "DejaVu Sans"],
                   "lines.linewidth": 2.5, "lines.markersize": 10, "axes.linewidth": 1.75,
                   "xtick.major.width": 1.75, "ytick.major.width": 1.75, "xtick.major.size": 8, "ytick.major.size": 8,
                   "axes.spines.top": False, "axes.spines.right": False, "axes.grid": False, "axes.edgecolor": "black",
                   "xtick.color": "black", "ytick.color": "black", "text.color": "black", "axes.labelcolor": "black",
                   "pdf.fonttype": 42, "svg.fonttype": "none"})
    size = float(s.get("font_pt", 20))
    rc.update({"font.size": size, "axes.titlesize": size + 1, "axes.labelsize": size, "xtick.labelsize": size - 1,
               "ytick.labelsize": size - 1, "legend.fontsize": size - 1, "figure.figsize": tuple(box),
               "figure.facecolor": "none", "axes.facecolor": "none", "savefig.transparent": True, "savefig.dpi": 200})
    return mpl.rc_context(rc)


def figsize(s: dict, box, default):
    """The figure size to draw at: the slot with `fit_slot`, else the original's (`default`, inches)."""
    return tuple(box) if s.get("fit_slot") and box else tuple(default)


def draw(out: Path, s: dict, box) -> None:
    """Draw the figure into `out` from DATA with the settings `s`.  TODO (the cache builder): call the copied code,
    for example

        import pandas as pd
        from stage_plots import plot_auc                 # code/stage_plots.py, copied from the repository
        table = pd.read_csv(DATA / "auc.csv")
        with slide_style(s, box):
            fig = plot_auc(table, figsize=figsize(s, box, (8.8, 3.8)), linewidth=s["linewidth"])
            fig.savefig(out, dpi=200 if s.get("fit_slot") else 160)
    """
    raise SystemExit("draw.py is not filled in yet: copy the drawing code into code/ and call it here")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out")
    p.add_argument("--set", default="{}")
    p.add_argument("--box", nargs=2, type=float)
    a = p.parse_args()
    draw(Path(a.out), settings(json.loads(a.set)), tuple(a.box) if a.box else None)


if __name__ == "__main__":
    main()
'''
