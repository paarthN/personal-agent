"""The to-do list. Code reminds me again and again until I text `done`, `snooze` or `drop`."""
import json
import re
from datetime import datetime, timedelta

from agent import approvals, store
from agent.calendars import clock, day, say, when
from agent.store import UserError

MAX_OPEN = 200
MAX_TEXT = 500
MINUTES = 30  # block in the day plan for a to-do without an estimate
GAPS = (30, 60, 120, 240)  # minutes between reminders. After these: one each day at MORNING
MORNING = 9
QUIET_START, QUIET_END = 23, 8  # only a time that I set myself can break these hours
_UNITS = {"m": 1, "h": 60, "d": 1440}


def quiet(now: datetime) -> bool:
    return now.hour >= QUIET_START or now.hour < QUIET_END


def _local(t: datetime) -> str:
    """Local time without a zone, as in schedule.py."""
    return f"{t.astimezone():%Y-%m-%dT%H:%M}"


def _at(t: datetime, hour: int, days: int = 0) -> datetime:
    return when(f"{t.astimezone().date() + timedelta(days=days)}T{hour:02}:00")


def _times(due: str, remind_at: str, now: datetime) -> tuple[str, str]:
    """Check both times. With a due time and no reminder time, select one."""
    if due and (when(due) < now if len(due) > 10 else when(due).date() < now.date()):
        raise UserError("The due time is in the past.")
    due = due and (_local(when(due)) if len(due) > 10 else f"{when(due):%Y-%m-%d}")
    if remind_at:
        if when(remind_at) <= now:
            raise UserError("The reminder time is in the past.")
        return due, _local(when(remind_at))
    if not due:
        return "", ""
    if len(due) > 10:
        early = when(due) - timedelta(hours=1)
        return due, _local(early if early > now else when(due))
    return due, _local(max(_at(when(due), MORNING), now + timedelta(hours=1)))


def _text(row) -> str:
    due = row["due"]
    due = f" (due {when(due):{'%a %b %-d %H:%M' if len(due) > 10 else '%a %b %-d'}})" if due else ""
    plan = f" (planned {when(row['plan_at']):%a %b %-d %H:%M}, {row['minutes'] or MINUTES} min)" if row["plan_at"] else ""
    return f"{row['id']}: {row['text']}{due}{plan}"


def open_rows(db) -> list:
    return db.execute("SELECT * FROM todos WHERE state = 'open' ORDER BY due = '', due, id").fetchall()


def _get(db, n: int):
    row = db.execute("SELECT * FROM todos WHERE id = ? AND state = 'open'", (n,)).fetchone()
    if not row:
        raise UserError(f"There is no open to-do {n}.")
    return row


def _clean(text: str) -> str:
    text = approvals._clean("to-do", text.strip(), one_line=True)
    if not 0 < len(text) <= MAX_TEXT:
        raise UserError(f"A to-do must have 1 to {MAX_TEXT} characters.")
    return text


def due_text(row, now: datetime) -> str:
    due = row["due"]
    return f" (due {say(when(due), now) if len(due) > 10 else day(when(due), now) or 'today'})" if due else ""


def _saved(row, now: datetime) -> str:
    if row["remind_at"]:
        return f"I'll remind you {say(when(row['remind_at']), now)}: {row['text']}{due_text(row, now)}"
    return f"It's on your list: {row['text']}{due_text(row, now)}"


def create(db, text: str, now: datetime, source: str, due: str = "", remind_at: str = "",
           minutes: int = 0) -> str:
    text = _clean(text)
    due, remind_at = _times(due, remind_at, now)
    rows = open_rows(db)
    # After a crash the core reads the same text again. It must not make a second to-do.
    if same := [r["id"] for r in rows if (r["text"], r["due"]) == (text, due)]:
        raise UserError(f"To-do {same[0]} is the same and is open already.")
    if len(rows) >= MAX_OPEN:
        raise UserError(f"There are {MAX_OPEN} open to-dos already.")
    row = db.execute("INSERT INTO todos(text, due, remind_at, minutes) VALUES (?, ?, ?, ?) RETURNING *",
                     (text, due, remind_at, max(0, minutes))).fetchall()[0]
    store.audit("todo_created", id=row["id"], text=text, due=due, remind_at=remind_at, source=source)
    return _saved(row, now)


def update(db, n: int, now: datetime, **changes) -> str:
    old = _get(db, n)
    text = _clean(changes.get("text", old["text"]))
    due, remind_at = old["due"], old["remind_at"]
    if "due" in changes or "remind_at" in changes:
        # An old due time can be in the past. Check it only if it is new.
        new_due, remind_at = _times(changes.get("due", ""), changes.get("remind_at", ""), now)
        due = new_due if "due" in changes else due
    db.execute("UPDATE todos SET text = ?, due = ?, remind_at = ?, nags = 0 WHERE id = ?", (text, due, remind_at, n))
    store.audit("todo_changed", id=n, text=text, due=due, remind_at=remind_at)
    row = _get(db, n)
    return _saved(row, now)


def close(db, n: int, state: str = "done") -> str:
    row = _get(db, n)
    db.execute("UPDATE todos SET state = ? WHERE id = ?", (state, n))
    store.audit("todo_closed", id=n, state=state)
    return f"{"Nice, that's done" if state == 'done' else 'Okay, off your list'}: {row['text']}"


def show(db) -> str:
    return "\n".join(_text(r) for r in open_rows(db)) or "Nothing on your to-do list."


def command(db, text: str, now: datetime) -> str | None:
    """Handle `todos`, `done [N]`, `drop N` and `snooze [N] 1h`. Return None for all other texts."""
    if text in ("todos", "to-dos"):
        return show(db)
    m = (re.fullmatch(r"(done|drop)(?: ([0-9]{1,9}))?", text)
         or re.fullmatch(r"(snooze)(?: ([0-9]{1,9}))?(?: ([0-9]{1,3}) ?(m|h|d)[a-z]*)", text))
    if not m:
        return None
    try:
        if m[2]:
            n = int(m[2])
        else:  # no number: the to-do of the newest reminder
            ids = {r["id"] for r in open_rows(db)} & set(json.loads(store.get_setting(db, "reminded", "[]")))
            if not ids:
                return None  # "done" can be about something else: the model answers
            if len(ids) > 1:
                return f"Which one? Add the number: {', '.join(map(str, sorted(ids)))}"
            n = ids.pop()
        if m[1] != "snooze":
            return close(db, n, "done" if m[1] == "done" else "dropped")
        row = _get(db, n)
        later = _local(now + timedelta(minutes=int(m[3]) * _UNITS[m[4]]))
        db.execute("UPDATE todos SET remind_at = ?, nags = 0, plan_at = '' WHERE id = ?", (later, n))
        return f"Okay, I'll remind you again {say(when(later), now)}: {row['text']}"
    except UserError as e:
        return str(e)


def fire(db, now: datetime) -> None:
    """Send all due reminders in one message and set the next time of each."""
    rows = [r for r in open_rows(db) if r["remind_at"] and when(r["remind_at"]) <= now]
    # A repeat waits for the end of the quiet hours. The first one is at the time that I set.
    # A to-do in the plan gets a text at its planned time, so its repeats wait too.
    if not (rows := [r for r in rows if not (r["nags"] and (quiet(now) or r["plan_at"]))]):
        return
    one = len(rows) == 1
    db.execute("BEGIN IMMEDIATE")
    with db:  # the message and the next time are saved together: a crash keeps both or neither
        for r in rows:
            later = (now + timedelta(minutes=GAPS[r["nags"]]) if r["nags"] < len(GAPS) else _at(now, MORNING, 1))
            if quiet(later):
                later = _at(later, QUIET_END, days=later.astimezone().hour >= QUIET_START)
            db.execute("UPDATE todos SET remind_at = ?, nags = nags + 1 WHERE id = ?", (_local(later), r["id"]))
        ids = [r["id"] for r in rows]
        store.set_setting(db, "reminded", json.dumps(ids))
        store.note(db, f"The app reminded the user of to-do {', '.join(map(str, ids))}.")
        start = ("Hey, reminder: ", "Did you get to this yet? ", "Still on your list: ")[min(rows[0]["nags"], 2)]
        store.add_out(db, f"{start}{rows[0]['text']}{due_text(rows[0], now)}" if one else
                      "\n".join(["Hey, a few reminders:", *(f"{r['id']}. {r['text']}{due_text(r, now)}" for r in rows)]))
