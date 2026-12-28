"""Phase 10: the Mac stays awake, the day plan, and work beside the chat."""
import asyncio
import json
import sqlite3
from types import SimpleNamespace

import pytest
from test_approvals import text
from test_assistant import at, event, outbox
from test_claude import call, fake_claude

from agent import approvals, awake, brief, claude, core, jobs, plan, store, todo, tools, watch
from agent.store import UserError


def cal(*events):
    return SimpleNamespace(events=lambda a, b: list(events))


def put(db, now, *items, events=()):
    return asyncio.run(plan.put(db, [dict(zip(("number", "start", "minutes"), i)) for i in items], now, cal(*events)))


def planned(db):
    return {r["id"]: r["plan_at"][5:] for r in todo.open_rows(db) if r["plan_at"]}


def test_awake_on_power_and_until_the_battery_is_low():
    battery = "Now drawing from 'Battery Power'\n -InternalBattery-0 (id=1)\t{}%; discharging; 1:00 remaining"
    assert awake.allowed(battery.format(54)) and awake.allowed(battery.format(25))
    assert not awake.allowed(battery.format(24))
    assert awake.allowed("Now drawing from 'AC Power'\n -InternalBattery-0 (id=1)\t9%; charging") and awake.allowed("")


def test_plan_uses_only_free_time(db):
    now, lunch = at(28, 10), event(at(28, 13), title="Lunch")
    todo.create(db, "essay", now, "my texts", "2026-12-28T18:00")
    todo.create(db, "stamps", now, "my texts")
    for bad in ([(1, "2026-12-28T12:30", 60)], [(1, "2026-12-28T17:30", 60)], [(1, "2026-12-28T09:00", 30)],
                [(1, "2026-12-28T15:00", 60), (2, "2026-12-28T15:30", 30)], [(9, "2026-12-28T15:00", 30)], [],
                [(2, "2026-12-28T15:00", 900)], [(2, "2026-12-28T15:00", 30), (2, "2026-12-28T16:00", 30)]):
        with pytest.raises(UserError):
            put(db, now, *bad, events=[lunch])
        assert planned(db) == {}
    assert "essay" in put(db, now, (1, "2026-12-28T12:00", 60), (2, "2026-12-28T14:00"), events=[lunch])
    ctx = tools.Context(db, now=now, calendars=cal(lunch))
    out = json.loads(call(ctx, "free_time", date="2026-12-28")["content"][0]["text"])
    assert [f[11:25] for f in out["free"]] == ["10:05 to 12:00", "14:30 to 23:00"] and len(out["planned_to_dos"]) == 2
    call(ctx, "plan_todos", items=[{"number": 2, "start": ""}])
    assert planned(db) == {1: "12-28T12:00"} and "the plan" in ctx.receipts[0]


def test_blocks_start_move_and_leave_the_plan(db):
    now = at(28, 10)
    todo.create(db, "essay", now, "my texts", remind_at="2026-12-28T10:30")
    put(db, now, (1, "2026-12-28T11:00", 60))
    watch.tick(db, at(28, 10, 30))
    watch.tick(db, at(28, 11))
    watch.tick(db, at(28, 11, 5))
    watch.tick(db, at(28, 11, 40))  # no repeat of the reminder while it is in the plan
    assert len(outbox(db)) == 2 and "Time to start: essay. You have until 12 PM." in outbox(db)[1]
    call_ = event(at(28, 12, 15), title="Call")
    check = lambda t, *e: asyncio.run(watch.check_plan(db, t, cal(*e)))  # noqa: E731
    check(at(28, 11, 45), call_)
    assert len(outbox(db)) == 2
    check(at(28, 12), call_)
    assert "Did you finish? If not, I moved it to 1:25 PM." in outbox(db)[2] and planned(db) == {1: "12-28T13:25"}
    check(at(28, 12, 10), call_, event(at(28, 14), title="Dentist", id="e2"))
    assert "Dentist at 2 PM is now" in outbox(db)[3] and planned(db) == {1: "12-28T15:10"}
    check(at(28, 16, 10))
    assert "tell me when you want" in outbox(db)[4] and planned(db) == {} and not plan._late(db, at(28, 16, 10))
    # Without a calendar a late block must leave the plan, or each tick would try again.
    put(db, at(28, 16), (1, "2026-12-28T17:00", 30))

    def broken(*a):
        raise RuntimeError
    asyncio.run(watch.check_plan(db, at(28, 18), SimpleNamespace(events=broken)))
    assert planned(db) == {}
    put(db, at(28, 18), (1, "2026-12-28T19:00", 30))
    assert "that's done: essay" in text(db, "done 1") and not plan._blocks(db, at(28, 18))


def test_the_brief_plans_near_todos(db):
    now = at(28, 8)
    for t, due in (("tax", "2026-12-28T12:00"), ("gift", "2026-12-29"), ("trip", "2027-01-20"), ("idea", "")):
        todo.create(db, t, now, "my texts", due)
    ctx = tools.Context(db, now=now, calendars=cal(event(at(28, 9), title="Class")),
                        mail=SimpleNamespace(search=lambda *a: []))
    out = asyncio.run(brief.compose(ctx, now, fake_claude()))
    assert "- 10:10–10:40 tax (to-do 1)\n- 10:40–11:10 gift (to-do 2)" in out
    assert planned(db).keys() == {1, 2}


def test_an_old_database_gets_the_plan_columns(tmp_path):
    old = sqlite3.connect(tmp_path / "old.db")
    old.execute("CREATE TABLE todos(id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT NOT NULL, due TEXT NOT NULL DEFAULT '',"
                " remind_at TEXT NOT NULL DEFAULT '', nags INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'open')")
    old.execute("INSERT INTO todos(text) VALUES ('keep me')")
    old.commit()
    old.close()
    for _ in range(2):
        assert "keep me" in todo.show(store.open_db(tmp_path / "old.db"))


def test_commands_work_during_a_slow_answer(db, monkeypatch):
    n, _ = approvals.propose(db, "send_mail", {"from": "me@x.com", "to": ["a@x.com"], "cc": [], "bcc": [],
                                               "subject": "s", "body": "b", "attachments": []})
    ctx = tools.Context(db)

    async def slow():
        ctx.notes.append("changed a file")
        await asyncio.sleep(60)

    async def main():
        answer = lambda t: claude.answer(ctx, t, run=fake_claude(during=slow))  # noqa: E731
        texts = ("research", f"no {n}", "todos", "hello", "todos", "stop")
        for i, t in enumerate(texts[:3]):
            store.add_text(db, "t", str(i), t)
        work = asyncio.create_task(core.step(db, answer))
        await asyncio.sleep(0.5)
        assert len(outbox(db)) == 2 and "Nothing on" in outbox(db)[1]  # both before the answer
        for i, t in enumerate(texts[3:], 3):
            store.add_text(db, "t", str(i), t)
        await asyncio.wait_for(work, 5)
        while await core.step(db, answer):
            pass
    asyncio.run(main())
    assert "Paused" in outbox(db)[2] and outbox(db)[3] == "Stopped.\nchanged a file"
    assert len(outbox(db)) == 6  # one reply for each text


def test_jobs_run_beside_the_chat(db):
    async def main():
        hold, seen = asyncio.Event(), []
        jobs.start(db, "compare", {"email"}, fake_claude(result="Buy B", during=hold.wait, seen=seen))
        jobs.start(db, "slow", run=fake_claude(during=lambda: asyncio.sleep(60)))
        jobs.start(db, "bad", run=fake_claude(is_error=True, during=hold.wait))
        for task in ("compare", "fourth"):  # the same task, and too many tasks
            with pytest.raises(UserError):
                jobs.start(db, task)
        await asyncio.sleep(0.05)
        assert outbox(db) == [] and "2: slow" in core.by_code(db, "jobs")
        assert "stop job 2" in core.by_code(db, "stop 2") and "no running job 9" in core.by_code(db, "stop 9")
        hold.set()
        await asyncio.wait(list(jobs._running.values()))
        names = {t.rpartition("__")[2] for t in seen[0][1].allowed_tools}
        assert not names & jobs.NOT_IN_JOBS and {"research_web", "create_file", "propose_send"} <= names
    asyncio.run(main())
    out = "\n".join(outbox(db))
    assert "Buy B" in out and "Stopped." in out and "Claude gave an error" in out and jobs._rows(db) == []
    assert "Buy B" not in store.get_setting(db, "app_notes")  # it can contain text from strangers
    db.execute("INSERT INTO jobs(task, created_at) VALUES ('lost', 'x')")
    jobs.recover(db)
    jobs.recover(db)
    assert sum("restarted" in m and "lost" in m for m in outbox(db)) == 1


def test_a_slow_web_tool_does_not_block_the_chat(db, monkeypatch):
    monkeypatch.setattr(tools, "CHAT_LIMIT", 0.05)

    async def slow(question):
        await asyncio.sleep(0.2)
        return "found"
    web = SimpleNamespace(research=slow)
    out = call(tools.Context(db, web=web), "research_web", question="q")
    assert out["is_error"] and "start_job" in out["content"][0]["text"]
    assert "found" in call(tools.Context(db, web=web, background=True), "research_web", question="q")["content"][0]["text"]
