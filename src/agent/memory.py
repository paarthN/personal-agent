"""Memory: one Markdown file for each entry. Memory is data, not instructions."""
import json
import re
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path

from agent import store

MAX_ENTRY = 1000
MAX_PROMPT = 20_000
KINDS = ("person", "class", "routine", "preference", "place", "fact")
MAX_HITS = 15


def _folder() -> Path:
    path = store.home() / "memory"
    (path / "archive").mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def save(text: str, source: str, kind: str = "fact") -> int:
    if kind not in KINDS:
        raise store.UserError(f"The kind is one of: {', '.join(KINDS)}.")
    text = text.strip()
    if not text or len(text) > MAX_ENTRY:
        raise store.UserError(f"A memory must have 1 to {MAX_ENTRY} characters.")
    ids = [int(p.stem) for p in _folder().rglob("*.md")]  # the archive counts: ids are not reused
    entry_id = max(ids, default=0) + 1
    with open(_folder() / f"{entry_id}.md", "x", encoding="utf-8") as f:
        f.write(f"id: {entry_id}\ndate: {date.today()}\nsource: {source}\nkind: {kind}\n\n{text}\n")
    store.audit("memory_saved", id=entry_id, source=source, text=text)
    return entry_id


def list_entries() -> list[dict]:
    out = []
    for p in sorted(_folder().glob("*.md"), key=lambda p: int(p.stem)):
        head, _, text = p.read_text(encoding="utf-8").partition("\n\n")
        fields = dict(line.split(": ", 1) for line in head.splitlines())
        out.append({"id": int(fields["id"]), "date": fields["date"],
                    "source": fields["source"], "kind": fields.get("kind", "fact"), "text": text.strip()})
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
    lines, size, entries = [], 0, list_entries()
    for e in reversed(entries):
        line = json.dumps(e, ensure_ascii=False)
        size += len(line)
        if size > MAX_PROMPT:
            break
        lines.append(line)
    if len(lines) < len(entries):
        lines.append(f"({len(entries) - len(lines)} older memories are not shown. Use search_memory to find them.)")
    return "\n".join(reversed(lines)) or "(none)"


def _best(rows: list[dict], text: Callable[[dict], str], query: str) -> list[dict]:
    """The rows with the most words of the query. For equal rows, the newest first. `rows` is oldest first."""
    words = set(re.findall(r"\w+", query.lower()))
    if not words:
        raise store.UserError("Give one or more words to find.")
    scored = [(sum(w in text(r).lower() for w in words), i, r) for i, r in enumerate(rows)]
    return [r for n, _, r in sorted(scored, key=lambda x: x[:2], reverse=True) if n][:MAX_HITS]


def search(query: str) -> list[dict]:
    return _best(list_entries(), lambda e: f"{e['kind']} {e['text']}", query)


def search_chats(db, query: str, days: int = 0) -> list[dict]:
    """Find old texts and answers, and messages that the agent started."""
    # ponytail: it reads the full chat each time. Use SQLite FTS5 if this becomes slow.
    rows = db.execute(
        "SELECT i.created_at AS at, i.text AS user, o.text AS agent FROM inbox i LEFT JOIN outbox o ON o.reply_to = i.id"
        " WHERE i.state = 'done' UNION ALL SELECT created_at, '', text FROM outbox WHERE reply_to IS NULL ORDER BY at")
    out = [{"date": f"{datetime.fromisoformat(r['at'] + '+00:00').astimezone():%Y-%m-%d %H:%M}",
            "user": r["user"], "agent": r["agent"] or ""} for r in rows]
    if days:
        first = f"{datetime.now() - timedelta(days=days):%Y-%m-%d}"
        out = [r for r in out if r["date"] >= first]
    return [{k: v[:1500] for k, v in r.items()} for r in _best(out, lambda r: f"{r['user']} {r['agent']}", query)]


def command(text: str) -> str | None:
    """Handle `memories` and `forget N`. Return None for all other texts."""
    if text == "memories":
        rows = [f"{e['id']}. {e['text']} ({e['source']}, {e['date']})" for e in list_entries()]
        return "\n".join(rows) or "No memories."
    if m := re.fullmatch(r"forget ([0-9]{1,9})", text):
        return f"Memory {m[1]} is archived." if forget(int(m[1])) else f"There is no memory {m[1]}."
    return None
