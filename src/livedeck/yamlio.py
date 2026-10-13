"""Read and write YAML keeping comments, key order and quoting (ruamel round-trip), with atomic writes."""
from __future__ import annotations

import io
import os
import threading
from pathlib import Path

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq


def yaml() -> YAML:
    y = YAML(typ="rt")
    y.preserve_quotes = True
    y.width = 110
    y.indent(mapping=2, sequence=4, offset=2)
    y.default_flow_style = False
    return y


def load(path: Path):
    """The document (a CommentedMap for a mapping); None for an empty file."""
    return yaml().load(Path(path).read_text(encoding="utf-8"))


def loads(text: str):
    return yaml().load(text)


def dumps(doc) -> str:
    buffer = io.StringIO()
    yaml().dump(doc, buffer)
    return buffer.getvalue()


def write_atomic(path: Path, data: str | bytes) -> None:
    """Write through a temporary file in the same folder, so no reader (the watcher, Claude, git) sees half a file.
    The temporary name is this writer's own, so two writers of one file never write into each other's."""
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{os.getpid()}-{threading.get_ident()}.livedeck-tmp")
    if isinstance(data, str):
        tmp.write_text(data, encoding="utf-8")
    else:
        tmp.write_bytes(data)
    os.replace(tmp, path)


def dump(doc, path: Path) -> None:
    write_atomic(path, dumps(doc))


def plain(node):
    """A ruamel node as plain Python (dicts, lists, scalars), for JSON and comparisons."""
    if isinstance(node, (CommentedMap, dict)):
        return {str(k): plain(v) for k, v in node.items()}
    if isinstance(node, (CommentedSeq, list, tuple)):
        return [plain(v) for v in node]
    if hasattr(node, "__float__") and not isinstance(node, (bool, int, float)):
        return float(node)
    if isinstance(node, str) and type(node) is not str:
        return str(node)
    return node
