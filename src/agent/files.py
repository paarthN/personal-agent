"""Read files. Only ~/AgentFiles is visible."""
import os
from pathlib import Path

from agent import attachments
from agent.store import UserError

MAX_HITS = 50


def root() -> Path:
    path = Path(os.environ.get("AGENT_FILES", Path.home() / "AgentFiles"))
    path.mkdir(exist_ok=True)
    return path.resolve()


def resolve(path: str) -> Path:
    """Follow all symlinks, then reject a path outside the root."""
    try:
        full = (root() / path).resolve()
    except (ValueError, OSError, RuntimeError):
        raise UserError("The path is not valid.")
    if not full.is_relative_to(root()):
        raise UserError("The path is outside AgentFiles.")
    return full


def read_text(path: str) -> str:
    """The full text. Edits use this, so it must not change any byte."""
    full = resolve(path)
    if not full.is_file():
        raise UserError("There is no such file.")
    try:
        return full.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise UserError("This is not a text file.")


def read(path: str) -> str | attachments.Document:
    full = resolve(path)
    if full.suffix.lower() not in attachments.TYPES:
        return attachments.cut(read_text(path))
    if not full.is_file():
        raise UserError("There is no such file.")
    with open(full, "rb") as f:
        return attachments.convert(f.read(attachments.MAX_FILE + 1), full.name)


def _visible():
    for p in sorted(root().rglob("*")):
        if p.is_file() and p.resolve().is_relative_to(root()):
            yield p


def list_files() -> list[str]:
    return [str(p.relative_to(root())) for p in _visible()][:1000]


def search(query: str) -> list[str]:
    """Find text in names and contents. Each hit is `path:line: text`."""
    q, hits = query.lower(), []
    for p in _visible():
        name = str(p.relative_to(root()))
        if q in name.lower():
            hits.append(name)
        if p.stat().st_size <= 1_000_000:
            for n, line in enumerate(p.read_text("utf-8", errors="replace").splitlines(), 1):
                if q in line.lower():
                    hits.append(f"{name}:{n}: {line.strip()[:200]}")
        if len(hits) >= MAX_HITS:
            break
    return hits[:MAX_HITS]
