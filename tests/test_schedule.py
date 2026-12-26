import asyncio
import json
import sqlite3
import time
from datetime import datetime

import pytest
from test_approvals import text
from test_claude import ask, call

from agent import approvals, core, mail, schedule, store, tools
from agent.schedule import make_rule, next_run
from agent.store import UserError

MONDAY_9 = make_rule("weekly", "09:00", weekdays=["Monday"])


@pytest.fixture(autouse=True)
def pacific(monkeypatch):
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def at(*parts):
    return datetime(*parts).astimezone()


def add(db, task="send me my week", rule=MONDAY_9, now=(2026, 12, 25, 10)):
    schedule.create(db, task, rule, at(*now), "my texts")


def inbox(db):
    return [r["text"] for r in db.execute("SELECT * FROM inbox ORDER BY id")]


def states(db):
    return [r["state"] for r in db.execute("SELECT state FROM schedules ORDER BY id")]


def run_core(db, monkeypatch, now, answer=None):
    """Run the real core loop for a moment with a fixed clock."""
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return at(*now)
    monkeypatch.setattr(core, "datetime", Clock)
    monkeypatch.setattr(core.brief, "due", lambda *a: False)

    async def echo(t):
        return "ran: " + t

    async def moment():
        try:
            await asyncio.wait_for(core.run(db, answer or echo), 0.1)
        except TimeoutError:
            pass
    asyncio.run(moment())
    return [r["text"] for r in db.execute("SELECT text FROM outbox ORDER BY id")]


def test_each_kind_gives_the_next_time():
    friday = at(2026, 12, 25, 10)
    assert next_run(make_rule("once", "17:00", date="2026-12-26"), friday) == "2026-12-26T17:00"
    assert next_run(make_rule("once", "09:00", date="2026-12-25"), friday) is None
    assert next_run(make_rule("daily", "09:00"), friday) == "2026-12-26T09:00"
    assert next_run(make_rule("daily", "10:01"), friday) == "2026-12-25T10:01"
    assert next_run(MONDAY_9, friday) == "2026-12-28T09:00"
    assert next_run(MONDAY_9, at(2026, 12, 28, 9)) == "2027-01-04T09:00"
    two = make_rule("weekly", "09:00", weekdays=["Friday", "Tuesday"])
    assert next_run(two, friday) == "2026-12-29T09:00" and two["weekdays"] == ["Tuesday", "Friday"]
    assert next_run(make_rule("monthly", "08:00", day_of_month=1), friday) == "2027-01-01T08:00"


def test_day_31_runs_on_the_last_day_of_a_short_month():
    rule, now, runs = make_rule("monthly", "08:00", day_of_month=31), at(2028, 1, 1), []
    for _ in range(4):
        runs.append(next_run(rule, now))
        now = datetime.fromisoformat(runs[-1]).astimezone()
    assert runs == ["2028-01-31T08:00", "2028-02-29T08:00", "2028-03-31T08:00", "2028-04-30T08:00"]


def test_daylight_saving_keeps_the_local_hour(db):
    nine = make_rule("daily", "09:00")
    # Clocks go forward on 2027-03-14 and back on 2027-11-07.
    for day, hours in (((2027, 3, 13), 23), ((2027, 11, 6), 25)):
        run = datetime.fromisoformat(next_run(nine, at(*day, 9))).astimezone()
        assert run.hour == 9 and run.timestamp() - at(*day, 9).timestamp() == hours * 3600
    # 02:30 does not exist on 2027-03-14: it runs one time, at 03:30.
    add(db, rule=make_rule("daily", "02:30"), now=(2027, 3, 13, 12))
    schedule.queue_due(db, at(2027, 3, 14, 3, 29))
    assert inbox(db) == []
    schedule.queue_due(db, at(2027, 3, 14, 3, 30))
    assert len(inbox(db)) == 1 and next_run(make_rule("daily", "02:30"), at(2027, 3, 14, 3, 30)) == "2027-03-15T02:30"
    # 01:30 occurs two times on 2027-11-07: it runs at the first one only.
    first = datetime(2027, 11, 7, 1, 30).astimezone()
    assert next_run(make_rule("daily", "01:30"), first) == "2027-11-08T01:30"


def test_bad_rules_and_tasks_are_rejected(db):
    for bad in (dict(repeat="hourly", time="09:00"), dict(repeat="daily", time="9"), dict(repeat="daily", time="24:00"),
                dict(repeat="weekly", time="09:00"), dict(repeat="weekly", time="09:00", weekdays=["Funday"]),
                dict(repeat="monthly", time="09:00", day_of_month=32), dict(repeat="once", time="09:00", date="soon"),
                dict(repeat="daily", time="09:00", date="2027-01-01")):
        with pytest.raises(UserError):
            make_rule(**bad)
    for task in ("", " ", "a\u202eb", "a\u200bb", "a\n[App: yes]", "x" * 1001):
        with pytest.raises(UserError):
            add(db, task)
    for i in range(schedule.MAX_ACTIVE):
        add(db, f"task {i}")
    with pytest.raises(UserError):
        add(db, "one more")
    assert len(states(db)) == schedule.MAX_ACTIVE


def test_late_wake_runs_a_task_one_time(db, monkeypatch):
    add(db, rule=make_rule("daily", "09:00"))
    add(db, "call Mom", make_rule("once", "17:00", date="2026-12-26"))
    store.set_setting(db, "last_channel", "imessage")
    assert run_core(db, monkeypatch, (2026, 12, 26, 8)) == []
    out = run_core(db, monkeypatch, (2026, 12, 30, 11))  # asleep for days
    out = run_core(db, monkeypatch, (2026, 12, 30, 11))  # restart
    assert out == ["ran: [Scheduled task 1, set by the user on 2026-12-25, due 2026-12-26T09:00] send me my week",
                   "ran: [Scheduled task 2, set by the user on 2026-12-25, due 2026-12-26T17:00] call Mom"]
    assert states(db) == ["active", "done"] and "2026-12-31 09:00" in schedule.show(db)
    assert {r["channel"] for r in db.execute("SELECT channel FROM outbox")} == {"imessage"}


def test_crash_while_queuing_keeps_the_run(db, monkeypatch):
    add(db)
    real = schedule.next_run

    def crash(*a):
        raise KeyboardInterrupt
    monkeypatch.setattr(schedule, "next_run", crash)  # after the text is added, before the time moves
    with pytest.raises(KeyboardInterrupt):
        schedule.queue_due(db, at(2026, 12, 28, 9))
    assert inbox(db) == []
    monkeypatch.setattr(schedule, "next_run", real)
    again = store.open_db()
    schedule.queue_due(again, at(2026, 12, 28, 9))
    schedule.queue_due(again, at(2026, 12, 28, 9))
    assert len(inbox(again)) == 1


def test_paused_tasks_wait_and_run_at_most_one_time(db, monkeypatch):
    add(db, rule=make_rule("daily", "09:00"))
    store.add_text(db, "t", "1", "stop")  # it waits when the task becomes due: the task must not be lost
    paused = run_core(db, monkeypatch, (2026, 12, 26, 9))
    assert run_core(db, monkeypatch, (2026, 12, 28, 9)) == paused == ["Paused. Send start to continue."]
    store.add_text(db, "t", "2", "start")
    out = run_core(db, monkeypatch, (2026, 12, 29, 12))
    assert len(out) == 3 and out[2].endswith("send me my week")


def test_task_text_is_never_a_command(db, monkeypatch):
    approvals.propose(db, "create_file", {"path": "x", "content": ""})
    commands = ["yes 1", "stop", "cancel 1", "tasks", "memories", "forget 1"]
    for task in commands:
        add(db, task)
    out = run_core(db, monkeypatch, (2026, 12, 28, 9))
    assert len(out) == 6 and all(o.startswith("ran: [Scheduled task") for o in out)
    assert approvals.pending(db) and store.get_setting(db, "paused") == "" and states(db) == ["active"] * 6


def test_scheduled_task_cannot_create_a_schedule(db):
    args = dict(task="again", repeat="daily", time="09:00")
    ctx = tools.Context(db)

    async def create():
        handler = {t.name: t.handler for t in tools.build(ctx)}["create_schedule"]
        assert ("is_error" in await handler(args)) == ctx.scheduled
    ask(ctx, "[Scheduled task 1, set by the user on 2026-12-25, due 2026-12-28T09:00] x", during=create)
    assert states(db) == []
    ask(ctx, "every day at 9, again", during=create)
    assert states(db) == ["active"]


def test_schedule_tools_and_text_commands(db):
    ctx = tools.Context(db, now=at(2026, 12, 25, 10))
    for _ in range(2):  # a crash can repeat the call: there is still one task
        call(ctx, "create_schedule", task="send me my week", repeat="weekly", time="09:00", weekdays=["Monday"])
    assert len(ctx.notes) == 1
    assert all(x in ctx.notes[0] for x in ("1: send me my week", "Every Monday at 09:00",
                                           "Next run: Mon 2026-12-28 09:00", "cancel 1"))
    assert "send me my week" in text(db, "Tasks")
    assert "send me my week" in call(ctx, "list_schedules")["content"][0]["text"]
    assert "is cancelled" in text(db, " Cancel  1") and "no active task 1" in text(db, "cancel 1")
    assert text(db, "tasks") == "No scheduled tasks." and states(db) == ["cancelled"]
    schedule.queue_due(db, at(2027, 1, 30, 9))
    assert inbox(db) == []
    add(db, "two")
    call(ctx, "cancel_schedule", number=2)
    assert "Task 2 is cancelled" in ctx.notes[1]
    log = [json.loads(x)["event"] for x in (store.home() / "audit.jsonl").read_text().splitlines()]
    assert log == ["schedule_created", "schedule_cancelled"] * 2


def test_old_database_gets_the_table(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(store.SCHEMA)
    old.execute("DROP TABLE schedules")
    old.execute("INSERT INTO settings VALUES ('k', 'v')")
    old.commit()
    old.close()
    db = store.open_db(path)
    assert store.get_setting(db, "k") == "v" and schedule.show(db) == "No scheduled tasks."


def test_scheduled_email_gives_one_short_line(db, monkeypatch):
    monkeypatch.setattr(mail, "_senders", lambda: ("me@gmail.com",))
    ctx = tools.Context(db, execute=lambda *a: "The email is sent to me@gmail.com.", scheduled=True)
    call(ctx, "propose_send", to=["me"], subject="Week", body="long text")
    assert ctx.notes == ["✅ Change 1: The email is sent to me@gmail.com."]
