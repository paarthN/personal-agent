"""The day plan: to-dos in the free time between events. The model selects times or code does; code checks them.

At the start of a block I get a text. If the block ends and the to-do is open, or an event takes its time,
code moves it to the next free time of the day."""
import asyncio
import json
from datetime import datetime, timedelta

from agent import calendars, store, todo
from agent.calendars import clock, say, when
from agent.store import UserError

START, END = 9, 21  # hours that code can use by itself. The user can plan at other times
SPARE = timedelta(minutes=10)  # before and after events, when code selects the time
MINUTES = todo.MINUTES
MAX_MINUTES = 480
MAX_MOVES = 2  # then it leaves the plan
MAX_AUTO = 5
SOON = 2  # days. The morning plan takes to-dos that are due in this time


def _end(row) -> datetime:
    return when(row["plan_at"]) + timedelta(minutes=row["minutes"] or MINUTES)


def _day(now: datetime, days: int = 0) -> datetime:
    return todo._at(now, 0, days)


def _busy(events: list[dict]) -> list[tuple]:
    return [(when(e["start"]), when(e["end"])) for e in events if not e["all_day"]]


def _blocks(db, now: datetime, skip=()) -> list[tuple]:
    return [(when(r["plan_at"]), _end(r)) for r in todo.open_rows(db)
            if r["plan_at"] and r["id"] not in skip and _end(r) > now]


def free(busy: list[tuple], start: datetime, end: datetime) -> list[tuple]:
    gaps, t = [], start
    for a, b in sorted(busy):
        if min(a, end) > t:
            gaps.append((t, min(a, end)))
        t = max(t, b)
    return gaps + ([(t, end)] if t < end else [])


def _round(t: datetime) -> datetime:
    """The next full 5 minutes."""
    t = t.astimezone()
    return t.replace(second=0, microsecond=0) + timedelta(minutes=5 - t.minute % 5)


def _find(db, row, busy: list[tuple], now: datetime) -> datetime | None:
    """The first free time today that is long enough and before the deadline."""
    end = todo._at(now, END)
    if len(row["due"]) > 10 and when(row["due"]) > now:
        end = min(end, when(row["due"]))
    padded = [(a - SPARE, b + SPARE) for a, b in busy] + _blocks(db, now, [row["id"]])
    need = timedelta(minutes=row["minutes"] or MINUTES)
    for a, b in free(padded, max(todo._at(now, START), _round(now)), end):
        if b - a >= need:
            return a
    return None


def _set(db, n: int, at: datetime | None, moves: int = 0) -> None:
    db.execute("UPDATE todos SET plan_at = ?, plan_started = 0, moves = ? WHERE id = ?",
               (todo._local(at) if at else "", moves, n))
    store.audit("todo_planned", id=n, at=todo._local(at) if at else "")


async def put(db, items: list[dict], now: datetime, cal=calendars) -> str:
    """Plan the to-dos that the model selected: all of them or none."""
    new, events = [], []
    if starts := [when(x["start"]) for x in items if x.get("start")]:
        events = await asyncio.to_thread(cal.events, _day(min(starts)).isoformat(), _day(max(starts), 2).isoformat())
    for x in items:  # no `await` from here: the list must not change between the check and the save
        row = todo._get(db, x["number"])
        minutes = x.get("minutes") or row["minutes"] or MINUTES
        if not 5 <= minutes <= MAX_MINUTES:
            raise UserError(f"A block has 5 to {MAX_MINUTES} minutes.")
        start = when(x["start"]) if x.get("start") else None
        if start and start < now - timedelta(minutes=5):
            raise UserError(f"The start of to-do {row['id']} is in the past.")
        new.append((row, start, minutes))
    if not new or len({r["id"] for r, _, _ in new}) < len(new):
        raise UserError("Give each to-do one time.")
    taken = _busy(events) + _blocks(db, now, [r["id"] for r, _, _ in new])
    for row, start, minutes in new:
        if not start:
            continue
        end = start + timedelta(minutes=minutes)
        for a, b in taken:
            if a < end and start < b:
                raise UserError(f"To-do {row['id']} does not fit: {a:%a %H:%M} to {b:%H:%M} is not free. "
                                "Nothing is planned. Select other times for it.")
        if len(row["due"]) > 10 and now < when(row["due"]) < end:
            raise UserError(f"To-do {row['id']} would end after its deadline. Nothing is planned.")
        taken.append((start, end))
    db.execute("BEGIN IMMEDIATE")
    with db:
        for row, start, minutes in new:
            db.execute("UPDATE todos SET minutes = ? WHERE id = ?", (minutes, row["id"]))
            _set(db, row["id"], start)
    return "\n".join(["Here's the plan:", *(f"{say(start, now).removeprefix('at ')}: {r['text']}" if start else f"Not planned: {r['text']}"
                                            for r, start, _ in sorted(new, key=lambda x: (x[1] is None, x[1] or now)))])


async def gaps(db, day: str, now: datetime, cal=calendars) -> dict:
    """Free times of one day, for the model."""
    start = todo._at(when(day), todo.QUIET_END)
    end = todo._at(when(day), todo.QUIET_START)
    events = await asyncio.to_thread(cal.events, _day(start).isoformat(), _day(start, 1).isoformat())
    found = free(_busy(events) + _blocks(db, now), max(start, _round(now)), end)
    return {"free": [f"{a:%Y-%m-%dT%H:%M} to {b:%H:%M} ({int((b - a).total_seconds() // 60)} min)" for a, b in found],
            "planned_to_dos": [todo._text(r) for r in _on(db, start)]}


def _on(db, day: datetime) -> list:
    return sorted((r for r in todo.open_rows(db) if r["plan_at"][:10] == f"{day.astimezone():%Y-%m-%d}"),
                  key=lambda r: r["plan_at"])


def auto(db, now: datetime, events: list[dict]) -> None:
    """The morning plan: put near to-dos in the free time of today."""
    limit = f"{now + timedelta(days=SOON):%Y-%m-%d}"
    rows = [r for r in todo.open_rows(db) if r["due"] and r["due"][:10] <= limit and not r["plan_at"]]
    for row in rows[:MAX_AUTO]:
        if at := _find(db, row, _busy(events), now):
            _set(db, row["id"], at)


def lines(db, day: datetime) -> list[str]:
    return [f"{when(r['plan_at']):%H:%M}–{_end(r):%H:%M} {r['text']} (to-do {r['id']})" for r in _on(db, day)]


def command(db, text: str, now: datetime) -> str | None:
    """Handle `plan`: my events and blocks of today."""
    if text != "plan":
        return None
    try:
        events = calendars.events(_day(now).isoformat(), _day(now, 1).isoformat())
    except UserError as e:
        return str(e)
    rows = [f"{when(e['start']):%H:%M}–{when(e['end']):%H:%M} {e['title']}" for e in events if not e["all_day"]]
    return "\n".join(sorted([*rows, *lines(db, now)])) or "Nothing planned today. Text: plan my day"


def fire(db, now: datetime) -> None:
    """Tell me when a block starts."""
    for r in todo.open_rows(db):
        if not r["plan_at"] or r["plan_started"] or not when(r["plan_at"]) <= now < _end(r):
            continue
        db.execute("BEGIN IMMEDIATE")
        with db:
            db.execute("UPDATE todos SET plan_started = 1 WHERE id = ?", (r["id"],))
            store.set_setting(db, "reminded", json.dumps([r["id"]]))
            store.note(db, f"The app told the user that the planned time of to-do {r['id']} starts.")
            store.add_out(db, f"Time to start: {r['text']}. You have until {clock(_end(r))}.")


def _late(db, now: datetime) -> list:
    return [r for r in todo.open_rows(db) if r["plan_at"] and _end(r) <= now]


async def tidy(db, now: datetime, events: list[dict] | None) -> None:
    """Move blocks that ended without `done`, and blocks that an event now covers. None: no calendar."""
    late = {r["id"] for r in _late(db, now)}
    busy = _busy(events or [])
    for r in todo.open_rows(db):
        if not r["plan_at"]:
            continue
        a, b = when(r["plan_at"]), _end(r)
        hit = [e for e in events or [] if not e["all_day"] and when(e["start"]) < b and a < when(e["end"])]
        if r["id"] in late:
            why = f"Time's up for: {r['text']}. Did you finish? If not, "
        elif hit and not r["plan_started"]:
            why = f"{hit[0]['title']} at {clock(when(hit[0]['start']))} is now at the same time as: {r['text']}. So "
        else:
            continue
        moves = r["moves"] + 1
        at = _find(db, r, busy, now) if events is not None and moves <= MAX_MOVES else None
        db.execute("BEGIN IMMEDIATE")
        with db:
            _set(db, r["id"], at, moves if at else 0)
            store.set_setting(db, "reminded", json.dumps([r["id"]]))
            store.note(db, f"The app changed the planned time of to-do {r['id']}.")
            store.add_out(db, why + (f"I moved it to {clock(at)}." if at else
                                     "tell me when you want to do it."))
