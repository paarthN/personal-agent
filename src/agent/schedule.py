"""Tasks that run at a set time. Code puts a due task in the queue as a text on my channel."""
import json
import re
from calendar import monthrange
from datetime import date as Date
from datetime import datetime, timedelta

from agent import approvals, calendars, store
from agent.calendars import when
from agent.store import UserError

MAX_ACTIVE = 30
MAX_TASK = 1000
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MARK = "[Scheduled task "


def make_rule(repeat: str, time: str, date: str = "", weekdays: list = (), day_of_month: int = 0) -> dict:
    """Check model input. The shortest interval is one day, because a rule has one time."""
    if not re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", time):
        raise UserError("Write the time as HH:MM, from 00:00 to 23:59.")
    given = {k: v for k, v in (("date", date), ("weekdays", weekdays), ("day_of_month", day_of_month)) if v}
    needs = {"once": ["date"], "daily": [], "weekly": ["weekdays"], "monthly": ["day_of_month"]}
    if list(given) != needs.get(repeat):
        raise UserError("once needs only date, weekly only weekdays, monthly only day_of_month, daily none of them.")
    if date:
        try:
            given["date"] = Date.fromisoformat(date).isoformat()
        except ValueError:
            raise UserError("Write the date as YYYY-MM-DD.")
    if weekdays:
        if set(weekdays) - set(DAYS):
            raise UserError(f"Weekdays are {', '.join(DAYS)}.")
        given["weekdays"] = [d for d in DAYS if d in weekdays]
    if day_of_month and day_of_month not in range(1, 32):
        raise UserError("day_of_month is 1 to 31.")
    return {"repeat": repeat, "time": time, **given}


def next_run(rule: dict, after: datetime) -> str | None:
    """The first run later than `after`, or None. It is local time without a zone,
    so a task keeps its hour when daylight saving time or the zone of this Mac changes."""
    today = after.astimezone().date()
    days = ([Date.fromisoformat(rule["date"])] if rule["repeat"] == "once"
            else [today + timedelta(days=n) for n in range(63)])  # two months contain each monthly day
    for day in days:
        fits = (rule["repeat"] in ("once", "daily") or DAYS[day.weekday()] in rule.get("weekdays", ())
                # Day 31 in a short month: the last day of that month.
                or day.day == min(rule.get("day_of_month", 0), monthrange(day.year, day.month)[1]))
        if fits and when(run := f"{day}T{rule['time']}") > after:
            return run
    return None


def _active(db) -> list:
    return db.execute("SELECT * FROM schedules WHERE state = 'active' ORDER BY id").fetchall()


def _text(row) -> str:
    rule = json.loads(row["rule"])
    repeat = {"once": "One time", "daily": "Every day", "weekly": f"Every {', '.join(rule.get('weekdays', []))}",
              "monthly": f"Every month on day {rule.get('day_of_month')} (or the last day of a shorter month)",
              }[rule["repeat"]]
    return f"{row['id']}: {row['task']}\n{repeat} at {rule['time']}. Next run: {when(row['next_run']):%a %b %-d %H:%M}"


def create(db, task: str, rule: dict, now: datetime, source: str) -> str:
    """Store a task. Return the text to show."""
    task = approvals._clean("task", task.strip(), one_line=True)
    if not 0 < len(task) <= MAX_TASK:
        raise UserError(f"A task must have 1 to {MAX_TASK} characters.")
    first = next_run(rule, now)
    if first is None:
        raise UserError("This time is in the past.")
    rows = _active(db)
    # After a crash the core reads the same text again. It must not make a second task.
    if same := [r["id"] for r in rows if r["task"] == task and json.loads(r["rule"]) == rule]:
        raise UserError(f"Task {same[0]} is the same and is active already.")
    if len(rows) >= MAX_ACTIVE:
        raise UserError(f"There are {MAX_ACTIVE} active tasks already. Cancel one first.")
    row = db.execute("INSERT INTO schedules(task, rule, next_run, created_on) VALUES (?, ?, ?, ?) RETURNING *",
                     (task, json.dumps(rule), first, f"{now.astimezone():%Y-%m-%d}")).fetchall()[0]
    store.audit("schedule_created", id=row["id"], task=task, rule=rule, next_run=first, source=source)
    repeat = {"once": "", "daily": "every day ", "weekly": f"every {', '.join(rule.get('weekdays', []))} ",
              "monthly": f"every month on day {rule.get('day_of_month')} "}[rule["repeat"]]
    time = calendars.clock(when(first)) if repeat else calendars.say(when(first), now)
    start = f" (starting {calendars.day(when(first), now) or 'today'})" if repeat else ""
    return f"I'll do this {repeat}{'at ' if repeat else ''}{time}{start}: {task}"


def cancel(db, n: int) -> str:
    rows = db.execute("UPDATE schedules SET state = 'cancelled' WHERE id = ? AND state = 'active' RETURNING *",
                      (n,)).fetchall()
    if not rows:
        raise UserError(f"There is no active task {n}.")
    store.audit("schedule_cancelled", id=n, task=rows[0]["task"])
    return f"Okay, I cancelled this: {rows[0]['task']}"


def show(db) -> str:
    return "\n\n".join(_text(r) for r in _active(db)) or "No scheduled tasks."


def command(db, text: str) -> str | None:
    """Handle `tasks` and `cancel N`. Return None for all other texts."""
    if text == "tasks":
        return show(db) + ("\n\nTo cancel one: cancel N" if _active(db) else "")
    if m := re.fullmatch(r"cancel ([0-9]{1,9})", text):
        try:
            return cancel(db, int(m[1]))
        except UserError as e:
            return str(e)
    return None


def is_run(text: str) -> bool:
    return text.startswith(MARK)


def queue_due(db, now: datetime) -> None:
    """Queue each due task one time, also if this Mac slept through more runs."""
    due = [r for r in _active(db) if when(r["next_run"]) <= now]
    if not due:
        return
    db.execute("BEGIN IMMEDIATE")
    with db:  # the text and the next time are saved together: a crash keeps both or neither
        if store.next_text(db):
            return  # an older text can be `stop` or `cancel N`: handle it first
        for r in due:
            # The mark makes sure that a task such as "yes 4" or "stop" is never a command.
            text = f"{MARK}{r['id']}, set by the user on {r['created_on']}, due {r['next_run']}] {r['task']}"
            store.add_text(db, store.get_setting(db, "last_channel", "terminal"),
                           f"schedule:{r['id']}:{r['next_run']}", text)
            following = next_run(json.loads(r["rule"]), now)
            db.execute("UPDATE schedules SET next_run = ?, state = ? WHERE id = ?",
                       (following or r["next_run"], "active" if following else "done", r["id"]))
            store.audit("schedule_queued", id=r["id"], due=r["next_run"], next_run=following)
