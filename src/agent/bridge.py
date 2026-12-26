"""iMessage channel. It reads one chat only: my own handle. There is no model here.

It is off until ~/.agent/imessage_handle contains my phone number or Apple ID.
"""
import re
import sqlite3
import time
from collections import deque
from pathlib import Path

from agent import store
from agent.osa import osascript

CHANNEL = "imessage"
MARK = "🤖"
MAX_PER_MINUTE = 10
CHAT_DB = Path.home() / "Library/Messages/chat.db"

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


def poll(db, chat, handle: str) -> None:
    """Put new texts from my self-chat in the queue."""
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
    for r in rows:
        text = decode(r["text"], r["body"]).strip()
        if not text or text.startswith(MARK) or text in sent:
            continue
        if text.lower() == "start":
            store.set_setting(db, "imessage_halted", "0")
        store.add_text(db, CHANNEL, r["guid"], text)
    if rows:  # save the position last: a crash reads the rows again, and the guid stops duplicates
        store.set_setting(db, "imessage_row", str(max(r["row"] for r in rows)))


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
        osascript(SEND, handle, outgoing(reply["text"]))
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
    db, times = store.open_db(), deque()
    while True:
        poll(db, chat, handle)
        try:
            send_replies(db, handle, times)
        except store.UserError as e:  # the reply stays 'sending': it is lost, never sent twice
            store.audit("bridge_send_failed", error=str(e))
        time.sleep(1)
