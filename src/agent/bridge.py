"""iMessage channel. It reads one chat only: mine with the agent. There is no model here.
It copies the files of that chat into AgentFiles/inbox.

It is off until ~/.agent/imessage_handle contains my phone number or Apple ID.
If the agent has its own Apple account, ~/.agent/agent_handle contains its address and the name of the
Mac user where launchd/sender.py runs: `agent@example.com agent`. If not, I text myself.
"""
import hashlib
import json
import os
import pwd
import re
import shutil
import socket
import sqlite3
import struct
import time
from collections import deque
from pathlib import Path

from agent import attachments, files, store
from agent.osa import osascript

CHANNEL = "imessage"
MARK = "🤖"
MAX_PER_MINUTE = 10
CHAT_DB = Path.home() / "Library/Messages/chat.db"
ATTACHMENTS = Path.home() / "Library/Messages/Attachments"
MAX_WAIT = 120  # seconds for a file to download from iCloud. Later texts wait too, to keep the order
SENDER = Path("/Users/Shared/personal-agent-sender/socket")
HOLE = "\ufffc"  # Messages puts this character where an attachment is

# is_from_me = 1 keeps one row of the two rows that a self-chat can have. It also makes sure
# that no other person can give a command. style 45 is a chat with one person.
QUERY = """
SELECT m.ROWID AS row, m.guid, m.text, m.attributedBody AS body
FROM message m
JOIN chat_message_join j ON j.message_id = m.ROWID
JOIN chat c ON c.ROWID = j.chat_id
WHERE c.chat_identifier = ? AND c.style = 45 AND m.is_from_me = 1
  AND m.associated_message_type = 0 AND m.ROWID > ? AND m.date >= ?
ORDER BY m.date, m.ROWID
"""

# Only for a message that QUERY found. A link preview is also an attachment, but I did not send it.
FILES = """
SELECT a.filename, a.transfer_name AS name, a.transfer_state AS state, a.total_bytes AS size
FROM message_attachment_join j JOIN attachment a ON a.ROWID = j.attachment_id
WHERE j.message_id = ? AND COALESCE(a.transfer_name, '') NOT LIKE '%.pluginPayloadAttachment'
ORDER BY a.ROWID
"""

SEND = """
on run argv
  with timeout of 50 seconds
    tell application "Messages"
      set svc to 1st account whose service type = iMessage
      send (item 2 of argv) to participant (item 1 of argv) of svc
    end tell
  end timeout
end run
"""


def decode(text: str | None, body: bytes | None) -> str:
    """Get the text from `text`, or from the typedstream in `attributedBody`."""
    if text:
        return text
    _, found, rest = (body or b"").partition(b"NSString")
    start = rest.find(b"+", 0, 32)
    if not found or start < 0:
        return ""
    rest = rest[start + 1:]
    if rest[:1] == b"\x81":
        size, rest = int.from_bytes(rest[1:3], "little"), rest[3:]
    elif rest[:1] == b"\x82":
        size, rest = int.from_bytes(rest[1:5], "little"), rest[5:]
    else:
        size, rest = rest[0] if rest else 0, rest[1:]
    return rest[:size].decode("utf-8", errors="replace")


def break_urls(text: str) -> str:
    """Messages opens links to make a preview, and that can send data out. So no text may look like a link."""
    text = re.sub(r"(?<=\w):(?=//)", "[:]", text)
    # Break each dot inside a word, for example evil.com. Email addresses stay.
    return re.sub(r"(?<![\w.+-])[\w.+-]+@[\w.-]+(?![\w/:?#])|(?<=\w)\.(?=[^\W\d_])",
                  lambda m: m[0] if "@" in m[0] else "[.]", text)


def outgoing(text: str) -> str:
    return break_urls(f"{MARK} {text}")


def agent_contact() -> tuple[str, str] | None:
    """(address, Mac user) of the agent's own Apple account, or None."""
    path = store.home() / "agent_handle"
    words = path.read_text().split() if path.exists() else []
    return (words[0], words[1] if len(words) > 1 else "agent") if words else None


def _connect(user: str) -> socket.socket:
    """Connect to launchd/sender.py. An OSError here means that nothing was sent."""
    conn = socket.socket(socket.AF_UNIX)
    try:
        conn.settimeout(70)
        conn.connect(str(SENDER))
        # Another Mac user must not get my texts. macOS gives the user id: SOL_LOCAL, LOCAL_PEERCRED.
        if struct.unpack_from("=II", conn.getsockopt(0, 1, 76))[1] != pwd.getpwnam(user).pw_uid:
            raise PermissionError("the sender runs as an unexpected Mac user")
        return conn
    except KeyError:
        conn.close()
        raise FileNotFoundError(f"there is no Mac user {user}")
    except OSError:
        conn.close()
        raise


def deliver(me: str, text: str) -> None:
    """Send from the agent's account. If it surely did not send, use the chat with myself."""
    if contact := agent_contact():
        try:
            conn = _connect(contact[1])
        except OSError as e:
            store.audit("bridge_sender_off", error=str(e))
        else:
            try:
                with conn:
                    conn.sendall(json.dumps({"text": break_urls(text)}).encode() + b"\n")
                    answer = json.loads(conn.makefile().readline() or "{}")
            except (OSError, ValueError) as e:  # it can be sent, so do not send it again
                raise store.UserError(f"The sender did not confirm: {e}")
            if answer.get("ok"):
                return
            if not answer.get("refused"):
                raise store.UserError(answer.get("error", "The sender gave no answer."))
            store.audit("bridge_sender_refused", error=answer["error"])  # macOS did not permit it: nothing was sent
    osascript(SEND, me, outgoing(text))


def _source(row) -> Path | None:
    """The file, or None if it is not here yet. State 5: Messages has the full file."""
    if not row["filename"]:
        return None
    try:
        full = Path(row["filename"]).expanduser().resolve()
    except (ValueError, RuntimeError):
        raise store.UserError("its place is not valid")
    if not full.is_relative_to(ATTACHMENTS.resolve()):
        raise store.UserError("its place is not permitted")
    if not full.is_file() or not (row["state"] == 5 or 0 < (row["size"] or 0) <= full.stat().st_size):
        return None
    return full


def _copy(row, unique: str) -> str:
    """Copy one file to AgentFiles/inbox. Return the line for the queued text."""
    # Only these characters: the name comes from a stranger and goes into my text.
    clean = Path(re.sub(r"[^A-Za-z0-9._-]+", "_", row["name"] or Path(row["filename"] or "").name).lstrip("._-"))
    suffix = clean.suffix[:10]
    name = f"{clean.stem[:40] or 'file'}-{hashlib.sha256(unique.encode()).hexdigest()[:8]}{suffix}"
    try:
        source = _source(row)
        if source is None:
            raise store.UserError("it did not download in time")
        if source.stat().st_size > attachments.MAX_FILE:
            raise store.UserError(f"it is larger than {attachments.MAX_FILE // 1_000_000} MB")
        target = files.resolve(f"inbox/{name}")
        target.parent.mkdir(exist_ok=True)
        temp = target.with_name(f".{name}.tmp")
        try:
            shutil.copyfile(source, temp)
            os.replace(temp, target)  # the core never sees a part of a file
        finally:
            temp.unlink(missing_ok=True)
    except (store.UserError, OSError) as e:
        reason = str(e) if isinstance(e, store.UserError) else "I could not copy it"
        store.audit("bridge_attachment_failed", name=name, error=str(e))
        return f"[Attachment {name} is not available: {reason}]"
    return f"[Attachment: inbox/{name}]"


def _complete(rows: list, holes: int) -> bool:
    """False if a file, or its row in the database, can still arrive."""
    try:
        return len(rows) >= holes and all(_source(r) for r in rows)
    except (store.UserError, OSError):
        return True  # it does not help to wait


def poll(db, chat, handle: str, waiting: dict[str, float] | None = None, now: float | None = None) -> None:
    """Put my new texts to `handle` in the queue. `waiting` keeps the time when a wait started."""
    waiting = {} if waiting is None else waiting
    now = time.monotonic() if now is None else now  # this clock stops while the Mac sleeps
    last = store.get_setting(db, "imessage_row")
    if not last:  # first start: ignore all old texts
        row = chat.execute("SELECT MAX(ROWID) FROM message").fetchone()[0] or 0
        # Message dates are nanoseconds since 2001. iCloud can add old texts later as new rows.
        store.set_setting(db, "imessage_since", str(int((time.time() - 978307200) * 1e9)))
        store.set_setting(db, "imessage_row", str(row))
        return
    rows = chat.execute(QUERY, (handle, int(last), int(store.get_setting(db, "imessage_since")))).fetchall()
    sent = {outgoing(r["text"]) for r in db.execute(
        "SELECT text FROM outbox WHERE channel = ? AND state != 'new' ORDER BY id DESC LIMIT 100", (CHANNEL,))}
    position = max((r["row"] for r in rows), default=0)
    for i, r in enumerate(rows):
        # After a wait, the query gives the same rows again.
        if db.execute("SELECT 1 FROM inbox WHERE guid = ?", (r["guid"],)).fetchone():
            continue
        raw = decode(r["text"], r["body"])
        text = raw.replace(HOLE, "").strip()
        found = chat.execute(FILES, (r["row"],)).fetchall()
        if text.startswith(MARK) or text in sent or not (text or found or HOLE in raw):
            continue
        if not _complete(found, raw.count(HOLE)) and now - waiting.setdefault(r["guid"], now) < MAX_WAIT:
            position = min(x["row"] for x in rows[i:]) - 1  # read this row and all later texts again
            break
        waiting.pop(r["guid"], None)
        lines = [_copy(f, f"{r['guid']}/{n}") for n, f in enumerate(found)]
        lines += ["[Attachment is not available: it did not download in time]"] * (raw.count(HOLE) - len(found))
        # With an attachment, the text always contains "[Attachment", so it can never be a command.
        text = "\n".join(filter(None, [text, *lines]))
        if text.lower() == "start":
            store.set_setting(db, "imessage_halted", "0")
        store.add_text(db, CHANNEL, r["guid"], text)
    if rows:  # save the position last: a crash reads the rows again, and the guid stops duplicates
        store.set_setting(db, "imessage_row", str(position))


def send_replies(db, handle: str, times: deque, now: float | None = None) -> None:
    now = now or time.time()
    while store.get_setting(db, "imessage_halted") != "1":
        while times and times[0] <= now - 60:
            times.popleft()
        if len(times) >= MAX_PER_MINUTE:
            if db.execute("SELECT 1 FROM outbox WHERE channel = ? AND state = 'new'", (CHANNEL,)).fetchone():
                store.set_setting(db, "imessage_halted", "1")
                store.audit("bridge_halted", reason="more than 10 replies in one minute")
            return
        reply = store.claim_reply(db, CHANNEL)
        if reply is None:
            return
        times.append(now)
        deliver(handle, reply["text"])
        store.mark_sent(db, reply["id"])


def main() -> None:
    config = store.home() / "imessage_handle"
    handle = config.read_text().strip() if config.exists() else ""
    if not handle:
        print(f"The iMessage bridge is off. To turn it on, put your own number or Apple ID in {config}.")
        return
    try:
        chat = sqlite3.connect(f"file:{CHAT_DB}?mode=ro", uri=True)
        chat.row_factory = sqlite3.Row
        chat.execute("SELECT 1 FROM message LIMIT 1")
    except sqlite3.Error:
        raise SystemExit("I cannot read Messages. Give this Python Full Disk Access in System Settings.")
    db, times, waiting = store.open_db(), deque(), {}
    while True:
        contact = agent_contact()
        poll(db, chat, contact[0] if contact else handle, waiting)
        try:
            send_replies(db, handle, times)
        except store.UserError as e:  # the reply stays 'sending': it is lost, never sent twice
            store.audit("bridge_send_failed", error=str(e))
        time.sleep(1)
