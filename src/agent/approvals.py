"""Changes with numbers. Email to other people waits for `yes N`; other changes run immediately (SPEC 5).

Plain code, not the model, reads `yes N` and `no N`."""
import asyncio
import difflib
import hashlib
import json
import re
import time
import unicodedata
from collections.abc import Callable
from datetime import datetime

from agent import files, mail, store
from agent.calendars import clock, say, when
from agent.osa import OsaTimeout
from agent.store import UserError

MAX_AGE = 24 * 3600
MAX_TEXT = 20_000
MAX_ATTACH = 20_000_000
# Website and app tasks that wait for `yes N` in this process. After a restart the page is gone, so the number must fail.
waiting: dict[int, asyncio.Future] = {}
ANSWER_TIME = 15 * 60
REPEAT = 600  # seconds in which an equal change does not run again
ADDRESS = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+")


# --- Payloads. Each function checks model input and returns the exact change. ---

def hidden(c: str) -> bool:
    return unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp", "Co", "Cs", "Cn") and c not in "\n\t\u200d"


def _clean(name: str, text: str, one_line: bool = False) -> str:
    """Reject hidden characters: I must see all that I approve."""
    if len(text) > MAX_TEXT:
        raise UserError(f"The {name} is too long.")
    for c in text:
        if hidden(c) or (one_line and c in "\n\t"):
            raise UserError(f"The {name} contains a character that is not permitted (U+{ord(c):04X}).")
    return text


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def new_file(path: str, content: str) -> dict:
    full = files.resolve(_clean("path", path, one_line=True))
    if full.exists():
        raise UserError("The file exists already.")
    return {"path": str(full.relative_to(files.root())), "content": _clean("content", content)}


def file_edit(path: str, old_text: str, new_text: str) -> dict:
    before = files.read_text(_clean("path", path, one_line=True))
    if not old_text or before.count(old_text) != 1:
        raise UserError("old_text must occur exactly one time in the file.")
    return {"path": str(files.resolve(path).relative_to(files.root())), "old_sha": sha(before),
            "old": before, "new": before.replace(old_text, _clean("new text", new_text))}


def event(title: str, start: str, end: str, location: str = "", calendar: str = "") -> dict:
    a, b = when(start), when(end)
    if not a < b:
        raise UserError("The end must be after the start.")
    return {"title": _clean("title", title, True), "start": a.isoformat(), "end": b.isoformat(),
            "location": _clean("location", location, True), "calendar": _clean("calendar", calendar, True)}


def event_edit(event_id: str, old: dict, changes: dict) -> dict:
    if old["has_guests"] or old["all_day"]:
        raise UserError("I cannot change events with guests or all-day events.")
    before = {k: old[k] for k in ("title", "start", "end", "location")}
    if "start" in changes and "end" not in changes:  # keep the length
        length = when(old["end"]) - when(old["start"])
        changes = {**changes, "end": (when(changes["start"]) + length).isoformat()}
    after = event(**{**before, **changes})
    del after["calendar"]
    return {"id": event_id, "old": before, "new": after}


def attachment(path: str) -> dict:
    """The hash makes sure that the file that I approve is the file that is sent."""
    full = files.resolve(_clean("path", path, one_line=True))
    if not full.is_file():
        raise UserError(f"There is no file {path} in AgentFiles.")
    if full.stat().st_size > MAX_ATTACH:
        raise UserError("The attachment is too large.")
    data = full.read_bytes()
    return {"path": str(full.relative_to(files.root())), "size": len(data), "sha": hashlib.sha256(data).hexdigest()}


def message(to: list, subject: str, body: str, cc: list = (), bcc: list = (), *, from_address: str,
            attachments: list = ()) -> dict:
    if not to:
        raise UserError("The email needs a recipient.")
    for a in [*to, *cc, *bcc, from_address]:
        if not ADDRESS.fullmatch(a):
            raise UserError(f"This is not a valid email address: {a[:100]!r}")
    p = {"from": from_address, "to": list(to), "cc": list(cc), "bcc": list(bcc),
         "subject": _clean("subject", subject, True), "body": _clean("body", body)}
    if attachments:
        if not body.strip():
            raise UserError("An email with attachments needs a text.")
        p["attachments"] = [attachment(a) for a in attachments]
        if sum(a["size"] for a in p["attachments"]) > MAX_ATTACH:
            raise UserError("The attachments are too large together.")
    return p


def text_message(target: dict, text: str) -> dict:
    if not text.strip() or len(text) > 2000:
        raise UserError("A text message must have 1 to 2000 characters.")
    return {**target, "name": "".join(c for c in target["name"] if not hidden(c)), "text": _clean("text", text.strip())}


def to_self(p: dict) -> bool:
    """True if each recipient is exactly one of my own account addresses."""
    people = [a for k in ("to", "cc", "bcc") for a in p.get(k, ())]
    own = {a.lower() for a in mail._senders()} if people else set()
    # isascii: lower() changes some other letters to ASCII, for example the Kelvin sign to "k".
    return bool(people) and all(a.isascii() and a.lower() in own for a in people)


# --- Text that I see ---

def _event_text(e: dict) -> str:
    return (f"{e['title']}\n{when(e['start']):%a %Y-%m-%d %H:%M} to {when(e['end']):%a %Y-%m-%d %H:%M}"
            f"\nPlace: {e['location'] or '-'}")


def describe(kind: str, p: dict) -> str:
    if kind == "create_file":
        return f"NEW FILE {p['path']}\n---\n{p['content']}\n---"
    if kind == "edit_file":
        diff = difflib.unified_diff(p["old"].split("\n"), p["new"].split("\n"), "old", "new", n=1, lineterm="")
        return f"CHANGE FILE {p['path']}\n" + "\n".join(diff)
    if kind == "create_event":
        return f"NEW EVENT {_event_text(p)}\nCalendar: {p['calendar'] or 'default'}"
    if kind == "edit_event":
        return f"CHANGE EVENT\nOld: {_event_text(p['old'])}\nNew: {_event_text(p['new'])}"
    if kind == "web_submit":
        fields = "\n".join(f"- {name}: {value}" for name, value in p["fields"]) or "- (none)"
        return (f"Submit this on the website?\nPage: {p['title']} ({p['url']})\nButton: {p['button']}"
                f"\nFields on the page:\n{fields}\nThe agent says: {p['summary']}")
    if kind == "app_change":
        from agent import apps
        return apps.shown(p)
    if kind == "send_text":
        return (f"Send this {'on WhatsApp' if p['app'] == 'whatsapp' else 'text'}?\nTo: {p['name']} ({p['ident']})"
                f"\n---\n{p['text']}\n---")
    attached = "".join(f"\nAttachment: {a['path']} ({a['size'] / 1000:.0f} kB)" for a in p.get("attachments", ()))
    title = {"save_draft": "Draft (not sent)", "send_mail": "Send this email?"}[kind]
    return (f"{title}\nFrom: {p['from']}\nTo: {', '.join(p['to'])}"
            + "".join(f"\n{k.title()}: {', '.join(p[k])}" for k in ("cc", "bcc") if p[k]) +
            f"\nSubject: {p['subject']}{attached}\n---\n{p['body']}\n---")


# --- States ---

def propose(db, kind: str, payload: dict, now: float | None = None) -> tuple[int, str]:
    """Store a request. Return its number and the text to show."""
    text = describe(kind, payload)
    n = db.execute("INSERT INTO requests(kind, payload, created_at) VALUES (?, ?, ?)",
                   (kind, json.dumps(payload), now or time.time())).lastrowid
    store.audit("proposed", id=n, kind=kind, payload=payload)
    return n, f"{text}\nReply yes {n} or no {n}"


async def ask(db, kind: str, payload: dict) -> None:
    """For a task beside the chat: return after `yes N`. Raise after `no N` or no answer."""
    n, block = propose(db, kind, payload)
    answer = waiting[n] = asyncio.get_running_loop().create_future()
    store.add_out(db, f"{block}\nI wait {ANSWER_TIME // 60} minutes.")
    try:
        ok = await asyncio.wait_for(answer, ANSWER_TIME)
    except TimeoutError:
        raise UserError("Not done: the user did not answer in time. Stop now and say so.")
    finally:
        waiting.pop(n, None)
        db.execute("UPDATE requests SET state = 'expired' WHERE id = ? AND state = 'pending'", (n,))
    if not ok:
        raise UserError("Not done: the user rejected it. Stop now and say so.")


def pending(db, now: float | None = None) -> list[str]:
    rows = db.execute("SELECT * FROM requests WHERE state = 'pending' AND created_at > ? ORDER BY id",
                      ((now or time.time()) - MAX_AGE,))
    return [f"{r['id']}: {describe(r['kind'], json.loads(r['payload'])).splitlines()[0]}" for r in rows]


def recover(db) -> None:
    """At start: a request that was in execution can be complete or not. Never run it again."""
    for r in db.execute("UPDATE requests SET state = 'unknown' WHERE state = 'executing' RETURNING id").fetchall():
        store.audit("result", id=r["id"], state="unknown", detail="crash")


def _set(db, n: int, state: str, detail: str) -> None:
    db.execute("UPDATE requests SET state = ? WHERE id = ?", (state, n))
    store.audit("result", id=n, state=state, detail=detail)


def decide(db, command: str, execute: Callable[[int, str, dict], str], now: float | None = None) -> str | None:
    """Handle `yes N` or `no N`. Return None for all other texts."""
    m = re.fullmatch(r"(yes|no) ([0-9]{1,9})", command)
    if not m:
        return None
    n, limit = int(m[2]), (now or time.time()) - MAX_AGE
    db.execute("UPDATE requests SET state = 'expired' WHERE state = 'pending' AND created_at <= ?", (limit,))
    # One update both checks and claims the request, so a number works one time only.
    claimed = db.execute("UPDATE requests SET state = ? WHERE id = ? AND state = 'pending'",
                         ("executing" if m[1] == "yes" else "rejected", n)).rowcount
    row = db.execute("SELECT * FROM requests WHERE id = ?", (n,)).fetchone()
    store.audit("answer", id=n, answer=m[1], accepted=bool(claimed))
    if row is None:
        return f"There is no request {n}."
    if not claimed:
        extra = " Check if the change is there, then ask again." if row["state"] == "unknown" else ""
        return f"Request {n} is {row['state']}. I did nothing.{extra}"
    if m[1] == "no":
        if f := waiting.pop(n, None):
            f.set_result(False)
        return "Okay, I won't."
    return _execute(db, n, row["kind"], json.loads(row["payload"]), execute, f"Request {n}")


def _execute(db, n: int, kind: str, payload: dict, execute: Callable, label: str) -> str:
    try:
        result = execute(n, kind, payload)
    except OsaTimeout as e:
        _set(db, n, "unknown", str(e))
        return f"{label} is not sure: {e} The change can be complete or not. Check it before you ask again."
    except Exception as e:
        detail = str(e) if isinstance(e, UserError) else type(e).__name__
        _set(db, n, "failed", detail)
        return f"{label} failed: {detail}"
    _set(db, n, "done", result)
    return f"Done: {result}"


def _short(kind: str, text: str) -> str:
    """What I see of a change that did not need approval. The log has all of it."""
    if kind in ("create_file", "send_mail"):  # I can open the file or the email
        return ""
    lines = text.split("\n")[1 if kind == "edit_file" else 0:]
    if kind == "edit_file":
        lines = [x for x in lines if x[:1] in "+-" and x[:3] not in ("+++", "---")]
    out = "\n".join(lines[:6])[:300]
    return "\n" + out + ("\n..." if len(lines) > 6 or len("\n".join(lines[:6])) > 300 else "")


def run_now(db, kind: str, payload: dict, execute: Callable[[int, str, dict], str],
            now: float | None = None) -> tuple[str, str]:
    """Make a change without approval. Return the result and the text to show."""
    if kind == "send_mail" and not to_self(payload):
        raise UserError("Sending email to other people needs approval.")
    text, data, now = describe(kind, payload), json.dumps(payload), now or time.time()
    # After a crash the core reads the same text again. An equal change must not run two times.
    if db.execute("SELECT 1 FROM requests WHERE kind = ? AND payload = ? AND created_at > ? "
                  "AND state IN ('executing', 'done', 'unknown')", (kind, data, now - REPEAT)).fetchone():
        raise UserError("I ran this same change a short time ago. I did not run it again. Check if it is there.")
    n = db.execute("INSERT INTO requests(kind, payload, state, created_at) VALUES (?, ?, 'executing', ?)",
                   (kind, data, now)).lastrowid
    store.audit("direct", id=n, kind=kind, payload=payload)
    result = _execute(db, n, kind, payload, execute, f"Change {n}")
    if kind == "create_event" and result.startswith("Done"):
        a, b, today = when(payload["start"]), when(payload["end"]), datetime.now().astimezone()
        end = clock(b) if a.date() == b.date() else say(b, today)
        place = f", {payload['location']}" if payload["location"] else ""
        return result, f"It's in your calendar: {payload['title']}, {say(a, today)} to {end}{place}"
    return result, f"{result}{_short(kind, text)}"
