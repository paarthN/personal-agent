"""My chats with other people: iMessage/SMS and WhatsApp. It reads the databases of the Mac apps.

Only the executor sends, after `yes N`."""
import re
import sqlite3
import time
from collections import defaultdict
from contextlib import closing
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from agent import bridge, contacts, store
from agent.osa import OsaTimeout, osascript
from agent.store import UserError

EPOCH = 978307200  # both apps count from 2001
WHATSAPP_DB = (Path.home() / "Library/Group Containers/group.net.whatsapp.WhatsApp.shared/ChatStorage.sqlite")
DAYS = 90
MAX_TEXT = 2000
MAX_CHARS = 20_000

IMESSAGE = """
SELECT c.ROWID AS chat, c.guid, c.chat_identifier AS ident, c.style = 43 AS is_group, c.display_name AS title,
       m.is_from_me AS me, h.id AS sender, m.date / 1000000000 AS at, m.text, m.attributedBody AS body,
       m.cache_has_attachments AS files, m.error
FROM message m JOIN chat_message_join j ON j.message_id = m.ROWID JOIN chat c ON c.ROWID = j.chat_id
LEFT JOIN handle h ON h.ROWID = m.handle_id
WHERE m.date > ? AND m.associated_message_type = 0 AND m.item_type = 0 AND COALESCE(c.is_filtered, 0) < 2
ORDER BY m.date, m.ROWID
"""
MEMBERS = "SELECT j.chat_id AS chat, h.id FROM chat_handle_join j JOIN handle h ON h.ROWID = j.handle_id"

# Session types: 0 is one person, 1 is a group. Others are channels and status.
WHATSAPP = """
SELECT s.ZCONTACTJID AS ident, s.ZSESSIONTYPE = 1 AS is_group, s.ZPARTNERNAME AS title, m.ZISFROMME AS me,
       g.ZCONTACTNAME AS sender, m.ZMESSAGEDATE AS at, m.ZTEXT AS text, m.ZMESSAGETYPE AS type
FROM ZWAMESSAGE m JOIN ZWACHATSESSION s ON s.Z_PK = m.ZCHATSESSION LEFT JOIN ZWAGROUPMEMBER g ON g.Z_PK = m.ZGROUPMEMBER
WHERE m.ZMESSAGEDATE > ? AND s.ZSESSIONTYPE IN (0, 1) ORDER BY m.ZMESSAGEDATE, m.Z_PK
"""

SEND = """
on run argv
  with timeout of 50 seconds
    tell application "Messages"
      if (item 1 of argv) is "chat" then
        send (item 3 of argv) to chat id (item 2 of argv)
      else
        send (item 3 of argv) to participant (item 2 of argv) of (1st account whose service type = iMessage)
      end if
    end tell
  end timeout
end run
"""

# WhatsApp has no command to send. The link fills in the text, then Return sends it.
SEND_WHATSAPP = """
on run argv
  open location (item 1 of argv)
  repeat 20 times
    delay 0.5
    tell application "System Events" to set front to name of first process whose frontmost is true
    if front contains "WhatsApp" then exit repeat
  end repeat
  if front does not contain "WhatsApp" then error "WhatsApp did not open."
  delay 2
  tell application "System Events"
    set front to name of first process whose frontmost is true
    if front does not contain "WhatsApp" then error "WhatsApp is not in front."
    key code 36
  end tell
end run
"""

_names: tuple[float, dict] = (0, {})


def key(handle: str) -> str:
    """The same key for each way to write a phone number or an address."""
    if "@" in handle and not handle.endswith("@s.whatsapp.net"):
        return handle.lower()
    digits = re.sub(r"\D", "", handle.partition("@")[0])
    return digits[-10:] if len(digits) >= 7 else handle.lower()


def names() -> dict[str, str]:
    """{key: name} from Contacts. Reading all contacts takes some seconds, so keep it for one hour."""
    global _names
    if time.time() - _names[0] > 3600:
        try:
            found = {key(v): p["name"] for p in contacts.everyone() for v in p["handles"]}
        except UserError as e:
            store.audit("contacts_failed", error=str(e))
            found = {}  # show numbers. Try again after an hour
        _names = (time.time(), found)
    return _names[1]


def _own() -> set[str]:
    """The keys of my address and the agent's address. A text to one of them could be a command."""
    path, contact = store.home() / "imessage_handle", bridge.agent_contact()
    return {key(h) for h in (path.read_text().strip() if path.exists() else "", contact[0] if contact else "") if h}


def _rows(path: Path, sql: str, *args) -> list[sqlite3.Row]:
    with closing(sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        return db.execute(sql, args).fetchall()


def _hide_code(text: str) -> str:
    """A sign-in code must not go to the model: a stranger could ask for it."""
    if re.search(r"\b(code|passcode|otp|pin|verification|verify)\b", text, re.I):
        return re.sub(r"\b(?:[A-Z]-)?\d(?:[ -]?\d){3,7}\b", "[code hidden]", text)
    return text


def _imessage(since: float) -> list[dict]:
    rows = _rows(bridge.CHAT_DB, IMESSAGE, int((since - EPOCH) * 1e9))
    who, members, own = names(), defaultdict(list), _own()
    for m in _rows(bridge.CHAT_DB, MEMBERS):
        members[m["chat"]].append(who.get(key(m["id"]), m["id"]))
    out = []
    for r in rows:
        if not r["is_group"] and key(r["ident"]) in own:
            continue  # this is the chat with the agent
        text = bridge.decode(r["text"], r["body"]).replace(bridge.HOLE, "").strip()
        if r["files"]:
            text = f"{text} [attachment]".strip()
        person = who.get(key(r["ident"]), "")
        out.append({"id": f"imessage:{r['ident']}", "guid": r["guid"], "group": bool(r["is_group"]), "known": bool(person),
                    "name": (r["title"] or ", ".join(members[r["chat"]][:6])) if r["is_group"] else person or r["ident"],
                    "me": bool(r["me"]), "from": "me" if r["me"] else who.get(key(r["sender"] or ""), r["sender"] or "?"),
                    "at": r["at"] + EPOCH, "text": text, "error": bool(r["error"])})
    return out


def _whatsapp(since: float) -> list[dict]:
    out, who = [], names()
    for r in _rows(WHATSAPP_DB, WHATSAPP, since - EPOCH):
        name = who.get(key(r["ident"]), "") or r["title"] or r["ident"]
        out.append({"id": f"whatsapp:{r['ident']}", "guid": "", "group": bool(r["is_group"]), "known": True, "name": name,
                    "me": bool(r["me"]), "from": "me" if r["me"] else (r["sender"] or "?") if r["is_group"] else name,
                    "at": r["at"] + EPOCH, "text": r["text"] or ("" if r["type"] == 0 else "[attachment]"), "error": False})
    return out


def recent(since: float) -> list[dict]:
    """All messages with other people after `since`, oldest first."""
    out, problems = [], []
    for name, path, get in (("Messages", bridge.CHAT_DB, _imessage), ("WhatsApp", WHATSAPP_DB, _whatsapp)):
        try:
            if name == "WhatsApp" and not path.exists():
                continue  # WhatsApp is not signed in on this Mac
            out += get(since)
        except sqlite3.Error as e:
            store.audit("messages_failed", app=name, error=str(e)[:200])
            problems.append(name)
    if problems and not out:
        raise UserError(f"I cannot read {' and '.join(problems)}. Give this Python Full Disk Access in System Settings.")
    return sorted(({**m, "text": _hide_code(m["text"])} for m in out if m["text"]), key=lambda m: m["at"])


def _time(at: float) -> str:
    return f"{datetime.fromtimestamp(at):%Y-%m-%d %H:%M}"


def _show(m: dict) -> dict:
    return {"at": _time(m["at"]), "from": m["from"], "text": m["text"][:1000]}


def by_chat(rows: list[dict]) -> dict[str, list[dict]]:
    out = defaultdict(list)
    for m in rows:
        out[m["id"]].append(m)
    return out


def _chat(rows: list[dict]) -> dict:
    last = rows[-1]
    return {"chat_id": last["id"], "name": last["name"], "group": last["group"], "last": _show(last)}


def chats(name: str = "", days: int = DAYS) -> list[dict]:
    """The newest chats, or the chats with one person."""
    found = by_chat(recent(time.time() - days * 86400)).values()
    words = name.lower().split()
    found = [c for c in found if all(w in f"{c[-1]['name']} {c[-1]['id']}".lower() for w in words)]
    return [_chat(c) for c in sorted(found, key=lambda c: c[-1]["at"], reverse=True)[:25]]


def read(chat_id: str, days: int = DAYS) -> dict:
    rows = [m for m in recent(time.time() - days * 86400) if m["id"] == chat_id]
    if not rows:
        raise UserError("There are no messages in this chat. Get the chat_id from recent_texts.")
    out, size = [], 0
    for m in reversed(rows[-60:]):
        size += len(m["text"])
        if size > MAX_CHARS:
            break
        out.append(_show(m))
    return {"name": rows[-1]["name"], "group": rows[-1]["group"], "messages": out[::-1]}


def search(query: str, days: int = 365) -> list[dict]:
    words = query.lower().split()
    if not words:
        raise UserError("Give one or more words to find.")
    rows = [m for m in recent(time.time() - days * 86400)
            if all(w in f"{m['text']} {m['name']} {m['from']}".lower() for w in words)]
    return [{"chat_id": m["id"], "name": m["name"], **_show(m)} for m in rows[-30:][::-1]]


# An answer to these is not necessary.
CLOSED = re.compile(r"\W*(ok(ay)?|k+|thanks?( you| u)?|ty|thx|lol|haha+|yes|yep|no|nice|cool|bye|good ?night|gn|np|sounds good)?\W*", re.I)


def waiting(now: float) -> list[dict]:
    """People that I know, who wrote last and wait for my answer: more than 3 hours, less than 4 days."""
    return [_chat(c) for c in by_chat(recent(now - 4 * 86400)).values()
            if not c[-1]["me"] and not c[-1]["group"] and c[-1]["known"] and now - c[-1]["at"] > 3 * 3600
            and not CLOSED.fullmatch(c[-1]["text"])]


# --- Send ---------------------------------------------------------------------

def target(to: str) -> dict:
    """Check a chat_id, phone number or address. Return what the request shows and what the executor uses."""
    app, _, ident = to.rpartition(":")
    app, ident = app or "imessage", ident.strip()
    if app not in ("imessage", "whatsapp"):
        raise UserError("Use a chat_id from recent_texts, or a phone number.")
    chat = next((c[-1] for i, c in by_chat(recent(time.time() - 365 * 86400)).items()
                 if i == f"{app}:{ident}" or (not c[-1]["group"] and i.startswith(app) and key(i.partition(":")[2]) == key(ident))), None)
    if chat:
        ident = chat["id"].partition(":")[2]
    elif not re.fullmatch(r"\+?[\d ().-]{7,20}|[^@\s]+@[^@\s]+\.[^@\s]+", ident):
        raise UserError("There is no such chat, and this is not a phone number.")
    elif "@" not in ident:
        digits = re.sub(r"\D", "", ident)
        ident = f"+1{digits}" if len(digits) == 10 and not ident.startswith("+") else f"+{digits}"
    if key(ident) in _own():
        raise UserError("This is the user's own chat with the agent. Just answer there.")
    if app == "whatsapp" and not re.fullmatch(r"\+?\d+(@s\.whatsapp\.net)?", ident):
        raise UserError("I can read this WhatsApp chat, but I can send only to one person with a phone number.")
    return {"app": app, "ident": ident, "guid": chat["guid"] if chat else "",
            "name": chat["name"] if chat else names().get(key(ident), "(not in Contacts)")}


def send(p: dict) -> None:
    """Send the exact text, then look in the database of the app, because the apps do not report errors."""
    start = time.time() - 2
    if p["app"] == "whatsapp":
        phone = re.sub(r"\D", "", p["ident"].partition("@")[0])
        osascript(SEND_WHATSAPP, f"whatsapp://send?phone={phone}&text={quote(p['text'], safe='')}")
    else:
        osascript(SEND, *(("chat", p["guid"]) if p["guid"] else ("person", p["ident"])), p["text"])
    read_app = _whatsapp if p["app"] == "whatsapp" else _imessage
    for _ in range(10):
        time.sleep(1)
        try:
            found = [m for m in read_app(start) if m["me"] and p["text"].strip() in m["text"]
                     and key(m["id"].partition(":")[2]) == key(p["ident"])]
        except sqlite3.Error:
            break
        if found:
            if found[-1]["error"]:
                raise UserError("The message was not delivered.")
            return
    raise OsaTimeout(f"I do not see the message in {'WhatsApp' if p['app'] == 'whatsapp' else 'Messages'}.")
