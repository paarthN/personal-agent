"""Memory: one Markdown file for each entry. Memory is data, not instructions."""
import json
import re
from datetime import date
from pathlib import Path

from agent import store

MAX_ENTRY = 1000
MAX_PROMPT = 20_000


def _folder() -> Path:
    path = store.home() / "memory"
    (path / "archive").mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def save(text: str, source: str) -> int:
    text = text.strip()
    if not text or len(text) > MAX_ENTRY:
        raise store.UserError(f"A memory must have 1 to {MAX_ENTRY} characters.")
    ids = [int(p.stem) for p in _folder().rglob("*.md")]  # the archive counts: ids are not reused
    entry_id = max(ids, default=0) + 1
    with open(_folder() / f"{entry_id}.md", "x", encoding="utf-8") as f:
        f.write(f"id: {entry_id}\ndate: {date.today()}\nsource: {source}\n\n{text}\n")
    store.audit("memory_saved", id=entry_id, source=source, text=text)
    return entry_id


def list_entries() -> list[dict]:
    out = []
    for p in sorted(_folder().glob("*.md"), key=lambda p: int(p.stem)):
        head, _, text = p.read_text(encoding="utf-8").partition("\n\n")
        fields = dict(line.split(": ", 1) for line in head.splitlines())
        out.append({"id": int(fields["id"]), "date": fields["date"],
                    "source": fields["source"], "text": text.strip()})
    return out


def forget(entry_id: int) -> bool:
    path = _folder() / f"{entry_id}.md"
    if not path.exists():
        return False
    path.rename(_folder() / "archive" / path.name)
    store.audit("memory_forgotten", id=entry_id)
    return True


def for_prompt() -> str:
    """The newest entries as JSON lines, up to a size limit."""
    lines, size = [], 0
    for e in reversed(list_entries()):
        line = json.dumps(e, ensure_ascii=False)
        size += len(line)
        if size > MAX_PROMPT:
            break
        lines.append(line)
    return "\n".join(reversed(lines)) or "(none)"


def command(text: str) -> str | None:
    """Handle `memories` and `forget N`. Return None for all other texts."""
    if text == "memories":
        rows = [f"{e['id']}. {e['text']} ({e['source']}, {e['date']})" for e in list_entries()]
        return "\n".join(rows) or "No memories."
    if m := re.fullmatch(r"forget ([0-9]{1,9})", text):
        return f"Memory {m[1]} is archived." if forget(int(m[1])) else f"There is no memory {m[1]}."
    return None
