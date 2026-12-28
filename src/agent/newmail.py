"""New mail from the data of Mail.app on this Mac. It costs no plan use, so code can look each few seconds.

Mail.app must have the accounts. mail.py stays the way to search and read all mail."""
import email
import email.policy
import html
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import quote

from agent import mail, store
from agent.osa import osascript
from agent.store import UserError

ROOT = Path.home() / "Library/Mail"
MAX_FILE = 30_000_000
MAX_BODY = 4000
LATE = 120  # seconds for the text of a mail to arrive after its row
OLD = 2 * 86400  # Mail can add old mail as new rows
FETCH = 'with timeout of 20 seconds\ntell application "Mail" to check for new mail\nend timeout'  # it also opens Mail

NEW = """
SELECT m.ROWID AS row, m.date_received AS at, m.global_message_id AS same, m.conversation_id AS thread,
       a.address, a.comment AS name, COALESCE(m.subject_prefix, '') || s.subject AS subject
FROM messages m JOIN mailboxes b ON b.ROWID = m.mailbox LEFT JOIN addresses a ON a.ROWID = m.sender
LEFT JOIN subjects s ON s.ROWID = m.subject
WHERE m.ROWID > ? AND m.date_received > ? AND m.deleted = 0
  AND (b.url LIKE '%/All%20Mail' OR b.url LIKE '%/INBOX') ORDER BY m.ROWID LIMIT 200
"""
FROM_ME = """
SELECT 1 FROM messages m JOIN addresses a ON a.ROWID = m.sender
WHERE m.conversation_id = ? AND m.date_received < ? AND m.conversation_id != 0 AND lower(a.address) IN ({}) LIMIT 1
"""


def _index() -> Path:
    found = sorted(ROOT.glob("V*/MailData/Envelope Index"))
    if not found:
        raise UserError("I cannot read the data of Mail. Open Mail, and give this Python Full Disk Access.")
    return found[-1]


def _open():
    db = sqlite3.connect(f"file:{quote(str(_index()))}?mode=ro", uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    return closing(db)


def position() -> int:
    try:
        with _open() as db:
            return db.execute("SELECT COALESCE(MAX(ROWID), 0) FROM messages").fetchone()[0]
    except sqlite3.Error:
        raise UserError("I cannot read the data of Mail. Give this Python Full Disk Access in System Settings.")


def _file(row: int) -> Path | None:
    """Mail puts message 34028 in the folder Data/4/3/Messages."""
    folder = "/".join(["Data", *reversed(str(row // 1000)), "Messages"]) if row >= 1000 else "Data/Messages"
    for name in (f"{row}.emlx", f"{row}.partial.emlx"):
        # An account has mailboxes in mailboxes, at different depths.
        for depth in ("*/*.mbox/*", "*/*.mbox/*.mbox/*"):
            if found := next(_index().parent.parent.glob(f"{depth}/{folder}/{name}"), None):
                return found
    return None


def _body(path: Path) -> str:
    """The first line of the file is the size of the message."""
    with open(path, "rb") as f:
        size = int(f.readline(40).strip() or 0)
        message = email.message_from_bytes(f.read(min(size, MAX_FILE)), policy=email.policy.default)
    part = message.get_body(("plain", "html"))
    if part is None:
        return ""
    text = part.get_content()
    if part.get_content_type() == "text/html":
        text = html.unescape(re.sub(r"(?is)<(style|script|head)\b.*?</\1>|<[^>]*>", " ", text))
    return re.sub(r"\s*\n\s*", "\n", re.sub(r"[ \t\xa0]+", " ", text)).strip()[:MAX_BODY]


def fetch() -> None:
    osascript(FETCH)


def new(after: int, limit: int = 10, now: float | None = None) -> tuple[list[dict], int]:
    """Mail from other people after a position, oldest first, and the next position."""
    now = now or time.time()
    own = [a.lower() for a in mail._senders()]
    out, seen = [], set()
    try:
        with _open() as db:
            rows = db.execute(NEW, (after, now - OLD)).fetchall()
            for r in rows:
                if len(out) == limit:
                    return out, after
                sender = (r["address"] or "").lower()
                if sender in own or r["same"] in seen:
                    after = r["row"]
                    continue
                path = _file(r["row"])
                if path is None and now - r["at"] < LATE:
                    return out, after  # look again soon
                try:
                    body = _body(path) if path else ""
                except (OSError, ValueError, LookupError, AttributeError) as e:  # strangers write these files
                    store.audit("mail_file_failed", row=r["row"], error=type(e).__name__)
                    body = ""
                seen.add(r["same"])
                after = r["row"]
                out.append({"from": f"{r['name']} <{sender}>" if r["name"] else sender, "subject": r["subject"] or "",
                            "reply": bool(db.execute(FROM_ME.format(",".join("?" * len(own))),
                                                     (r["thread"], r["at"], *own)).fetchone()),
                            "body": body or "(The text of this email is not available.)"})
    except sqlite3.Error:
        raise UserError("I cannot read the data of Mail. Give this Python Full Disk Access in System Settings.")
    return out, after
