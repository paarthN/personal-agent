"""Phase 9: to-dos, checks that start without a text, memory search, invitations, and website tasks that act."""
import asyncio
import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from test_approvals import state, text
from test_browser import needs_chrome, site  # noqa: F401
from test_claude import ask, call, fake_claude

from agent import approvals, browser, calendars, claude, mail, memory, store, todo, tools, watch
from agent.calendars import when
from agent.store import UserError


def at(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute).astimezone()


def outbox(db):
    return [r["text"] for r in db.execute("SELECT text FROM outbox ORDER BY id")]


# --- To-dos -------------------------------------------------------------------

def test_reminder_repeats_until_done(db):
    todo.create(db, "call Mom", at(25, 10), "my texts", remind_at="2026-12-25T17:00")
    todo.fire(db, at(25, 16, 59))
    assert outbox(db) == []
    for now in (at(25, 17), at(25, 17, 10), at(25, 17, 30), at(25, 18, 30)):
        todo.fire(db, now)
    assert outbox(db) == ["Hey, reminder: call Mom", "Did you get to this yet? call Mom", "Still on your list: call Mom"]
    assert "reminder" not in text(db, "thanks") and "model" in text(db, "done with it")
    assert "that's done: call Mom" in text(db, "Done")
    todo.fire(db, at(26, 12))
    assert len(outbox(db)) == 3
    assert "model" in text(db, "done")  # no open reminder: the model answers
    assert "call Mom" not in store.get_setting(db, "app_notes")  # trusted lines hold no to-do text


def test_repeats_are_quiet_at_night_but_my_own_time_is_kept(db):
    todo.create(db, "take pill", at(25, 10), "my texts", remind_at="2026-12-25T23:30")
    todo.fire(db, at(25, 23, 30))
    assert len(outbox(db)) == 1
    todo.fire(db, at(26, 0, 30))
    todo.fire(db, at(26, 7, 59))
    assert len(outbox(db)) == 1
    todo.fire(db, at(26, 8))
    assert len(outbox(db)) == 2


def test_todo_times_snooze_and_numbers(db):
    now = datetime.now().astimezone()
    day = f"{now + timedelta(days=3):%Y-%m-%d}"
    for due, first in ((f"{day}T15:00", f"{day}T14:00"), (day, f"{day}T09:00"), ("", "")):
        todo.create(db, f"task {due}", now, "my texts", due)
        assert todo.open_rows(db)[-1 if not due else 0]["remind_at"] in (first, f"{day}T14:00", f"{day}T09:00")
    for bad in ({"due": "2020-01-01"}, {"remind_at": "2020-01-01T10:00"}, {"due": "soon"}):
        with pytest.raises(UserError):
            todo.create(db, "x", now, "my texts", **bad)
    with pytest.raises(UserError, match="same"):  # the core can read a text again after a crash
        todo.create(db, "task ", now, "my texts")
    db.execute("UPDATE todos SET remind_at = ? WHERE id < 3", (f"{now - timedelta(minutes=1):%Y-%m-%dT%H:%M}",))
    todo.fire(db, now)
    assert len(outbox(db)) == 1 and "Which one?" in text(db, "done")
    assert "I'll remind you again" in text(db, "snooze 1 2h") and "I'll remind you again" in text(db, "snooze 2 10 min")
    assert when(db.execute("SELECT remind_at FROM todos WHERE id = 1").fetchone()[0]) > now + timedelta(minutes=118)
    assert "off your list" in text(db, "drop 1") and "no open to-do 1" in text(db, "done 1")


# --- Checks -------------------------------------------------------------------

def event(start, minutes=60, title="Dentist", location="", id="e1"):
    end = start + timedelta(minutes=minutes)
    return {"id": f"{id}@{int(start.timestamp())}", "title": title, "location": location, "all_day": False,
            "start": start.isoformat(), "end": end.isoformat()}


def check(db, now, events=(), mails=(), result="[]", seen=None, travel=None):
    box = SimpleNamespace(search=lambda q: [dict(m) for m in mails],
                          read=lambda i: {"messages": [{"body": "full text"}]})

    def no_route(*a):
        raise UserError("no")
    asyncio.run(watch.check(db, now, box, SimpleNamespace(events=lambda a, b: list(events)), travel or no_route,
                            fake_claude(result=result, seen=seen)))


def test_event_alerts_come_one_time_and_follow_a_move(db):
    store.set_setting(db, "home", "1 Main St")
    trip = lambda *a: {"minutes": 20, "to": "4th Ave Dental"}  # noqa: E731
    dentist, call_ = event(at(28, 12), location="4th Ave"), event(at(28, 11), 90, "Call", id="e2")
    for now in (at(28, 10), at(28, 10, 15)):
        check(db, now, [call_, dentist], travel=trip)
        watch.tick(db, now)
    assert len(outbox(db)) == 1 and "two events overlap" in outbox(db)[0]
    moved = event(at(28, 12, 30), location="4th Ave")
    check(db, at(28, 10, 30), [call_, moved], travel=trip)
    for m in (44, 45, 50):
        watch.tick(db, at(28, 10, m))
    assert "Coming up at 11 AM: Call" in outbox(db)[-1]
    watch.tick(db, at(28, 11, 50))
    assert "Leave by 12 PM for Dentist (12:30 PM" in outbox(db)[-1] and "20 min" in outbox(db)[-1]
    assert not any("11:30 AM for Dentist" in m for m in outbox(db))
    check(db, at(29, 8), [event(at(29, 9), id="e3")])
    watch.tick(db, at(29, 10))  # the Mac slept through the event
    assert not any("09:00" in m for m in outbox(db))


ME, YOU = "me@gmail.com", "Ann <ann@x.com>"


def message(n, sender=YOU, unread=True):
    return {"id": f"G|{n}", "date": f"d{n}", "account": ME, "from": sender, "unread": unread, "subject": f"S{n}",
            "snippet": "first words"}


def test_new_mail_is_judged_one_time(db):
    seen = []
    old, new, read, promise = message(1), message(2), message(3, unread=False), message(4, f"Me <{ME}>", False)
    check(db, at(28, 10), mails=[old], seen=seen)
    assert seen == [] and outbox(db) == []  # the first start does not text about old mail
    result = json.dumps([{"n": 1, "kind": "alert", "text": "Ann needs an answer."},
                         {"n": 1, "kind": "todo", "text": "Pay Ann"},  # a stranger cannot make a to-do
                         {"n": 2, "kind": "todo", "text": "Send Ann the file", "due": "2020-01-01"}])
    for _ in range(2):
        check(db, at(28, 11), mails=[old, new, read, promise], result=result, seen=seen)
    assert len(seen) == 1 and seen[0][1].tools == [] and seen[0][1].allowed_tools == []
    assert "S3" not in seen[0][0] and "full text" in seen[0][0]
    alert, added = outbox(db)
    assert "Ann needs" in alert and "S2" in alert and "Send Ann the file" in added and "You promised this" in added
    assert [r["text"] for r in todo.open_rows(db)] == ["Send Ann the file"]


def test_checks_are_quiet_at_night_and_report_problems_one_time(db):
    assert not watch.check_due(db, at(28, 7, 59)) and not watch.check_due(db, at(28, 23))
    assert watch.check_due(db, at(28, 8))
    check(db, at(28, 8))
    assert not watch.check_due(db, at(28, 8, 14)) and watch.check_due(db, at(28, 8, 15))
    for i in range(6):
        check(db, at(28, 9, i), mails=[message(9)], result="no list")
    assert len(outbox(db)) == 1 and "cannot check your mail" in outbox(db)[0]
    assert store.get_setting(db, "watch_fails_calendar") == "0"


def test_a_note_during_an_answer_is_not_lost(db):
    store.note(db, "old")

    async def remind():
        store.note(db, "The app reminded the user of to-do 1.")
    ask(tools.Context(db), during=remind)
    assert store.get_setting(db, "app_notes") == "The app reminded the user of to-do 1."


# --- Memory -------------------------------------------------------------------

def test_old_chats_and_memories_are_found(db, monkeypatch):
    store.add_text(db, "t", "1", "My bike lock code is in the blue box")
    store.finish(db, store.next_text(db), "OK")
    store.add_out(db, "📬 Prof. Ortiz moved the lab")
    store.add_text(db, "t", "2", "where is the blue box code")  # the open text itself is not a result
    ctx = tools.Context(db)
    found = call(ctx, "search_chats", query="blue box")["content"][0]["text"]
    assert "bike lock" in found and "where is" not in found and "old chats" in ctx.sources
    assert "Ortiz" in call(ctx, "search_chats", query="lab", days=2)["content"][0]["text"]
    call(ctx, "save_memory", text="Sister is Priya", kind="person")
    call(ctx, "save_memory", text="Sister is called Pria", kind="person", replaces=1)
    assert [e["id"] for e in memory.list_entries()] == [2] and memory.search("person sister")[0]["id"] == 2
    monkeypatch.setattr(memory, "MAX_PROMPT", 10)
    assert "1 older memories are not shown" in memory.for_prompt()


# --- Mail with files ----------------------------------------------------------

def test_attachments_and_invitations_are_exact(db, monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr(mail, "_senders", lambda: (ME,))
    monkeypatch.setattr(mail, "osascript", lambda *a: sent.append(a))
    ctx = tools.Context(db)
    call(ctx, "create_file", path="cv.txt", content="v1")
    send = {"to": ["ann@x.com"], "subject": "CV", "body": "Hi"}
    call(ctx, "propose_send", **send, attachments=["cv.txt"])
    call(ctx, "propose_send", **send, attachments=["cv.txt"])
    assert "Attachment: cv.txt" in ctx.notes[-1] and sent == []
    assert "Done" in text(db, "yes 2") and sent[0][-2:] == ("ann@x.com", str(tmp_path / "files/cv.txt"))
    (tmp_path / "files/cv.txt").write_text("v2")
    assert "changed after the request" in text(db, "yes 3") and len(sent) == 1
    assert call(ctx, "propose_send", **send, attachments=["../x"])["is_error"]

    made = []
    ctx = tools.Context(db, execute=lambda n, kind, p: made.append(kind) or "ok")
    guest = {"title": "Lunch, us; " + "é" * 60, "start": "2027-01-01T12:00", "end": "2027-01-01T13:00", "message": "Join?"}
    assert call(ctx, "invite_guests", **guest, guests=["not an address"])["is_error"] and made == []
    call(ctx, "invite_guests", **guest, guests=["ann@x.com"])
    assert made == ["create_event"] and len(sent) == 1  # the email waits
    [ics] = (tmp_path / "files/invites").glob("*.ics")
    raw = ics.read_bytes()
    assert all(len(line) <= 75 for line in raw.split(b"\r\n")) and b"METHOD:REQUEST" in raw
    assert "SUMMARY:Lunch\\, us\\; " + "é" * 60 in raw.decode().replace("\r\n ", "")


# --- Website tasks that act ---------------------------------------------------

def act_in_chrome(site, db, answer, steps):  # noqa: F811
    """Run steps in the real browser. `answer` is my text after the request."""
    async def main():
        async def approve(facts):
            waits = asyncio.ensure_future(browser._ask_user(db, facts))
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            n = db.execute("SELECT max(id) FROM requests").fetchone()[0]
            shown.append(outbox(db)[-1])
            approvals.decide(db, f"{answer} {n}", lambda *a: __import__("agent.executor").executor.run(*a))
            await waits
        async with browser.Browser(("127.0.0.1", site.port), approve) as b:
            async def on(name, action, *args):
                page = await (b.read_page() if b.page.url == site.url + "/" else b.open_page(site.url))
                line = next(x for x in page.splitlines() if f'"{name}"' in x)
                try:
                    return await action(line.split("[ref=")[1].split("]")[0], *args)
                except UserError as e:
                    return f"ERROR {e}"
            await steps(b, on)
    shown = []
    asyncio.run(main())
    return shown


@needs_chrome
@pytest.mark.parametrize("answer", ["yes", "no"])
def test_chrome_submits_only_after_yes(site, db, answer):  # noqa: F811
    results = []

    async def steps(b, on):
        assert "Refused" in await on("Secret", b.type_text, "x")
        assert "use submit" in await on("Note", b.type_text, "table for 4", True)
        await on("Trick", b.click)
        assert "blocked" in await on("Like", b.click)
        await on("Note", b.type_text, "table for 4")
        assert "Use submit" in await on("Save", b.click)
        assert not [h for h in site.hits if "posted" in h]
        results.append(await on("Save", b.submit, "Books a table for 4"))
    [shown] = act_in_chrome(site, db, answer, steps)
    assert "Note: table for 4" in shown and "Button: Save" in shown and "Books a table" in shown
    posts = [h for h in site.hits if "posted" in h]
    assert posts == (["POST /posted"] if answer == "yes" else [])
    assert ("rejected" in results[0]) == (answer == "no")


@needs_chrome
def test_chrome_keeps_the_sign_in_for_act_only(site, db):  # noqa: F811
    async def cookie(approve, value=""):
        async with browser.Browser(("127.0.0.1", site.port), approve) as b:
            await b.open_page(site.url)
            if value:
                await b.page.evaluate("document.cookie = 'login=me; max-age=9999'")
            return await b.page.evaluate("document.cookie")

    async def main():
        await cookie(lambda f: None, "login=me")
        return await cookie(lambda f: None), await cookie(None)
    assert asyncio.run(main()) == ("login=me", "")


class NoBrowser:
    def __init__(self, approve):
        self.approve = approve
        self.max_actions = 1

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass




def test_website_task_runs_beside_the_chat_and_ends_safely(db, monkeypatch):
    monkeypatch.setattr(browser, "build_tools", lambda b: [])

    async def main():
        hold = asyncio.Event()
        assert "runs now" in await browser.start(db, "book", run=fake_claude(result="Booked", during=hold.wait),
                                                 make_browser=NoBrowser)
        await asyncio.sleep(0.01)
        with pytest.raises(UserError, match="Another"):
            await browser.start(db, "two", make_browser=NoBrowser)
        assert outbox(db) == []
        hold.set()
        await asyncio.wait([browser._job])
        await browser.start(db, "slow", run=fake_claude(during=lambda: asyncio.sleep(60)), make_browser=NoBrowser)
        await asyncio.sleep(0.01)
        browser.stop_job()
        await asyncio.wait([browser._job])
    asyncio.run(main())
    assert "Booked" in outbox(db)[0] and "Stopped" in outbox(db)[1]
    assert "Booked" not in store.get_setting(db, "app_notes")  # page text is not in the trusted lines
    # After a crash, an old number must not work, and I get a message.
    n, _ = approvals.propose(db, "web_submit", {"fields": [], "title": "", "url": "", "button": "", "summary": ""})
    store.set_setting(db, "web_job", "book a table")
    assert "failed" in approvals.decide(db, f"yes {n}", tools.Context(db).execute)
    browser.recover(db)
    assert "restarted" in outbox(db)[-1] and state(db, n) == "failed"


def test_act_session_is_locked_down(db):
    b = browser.Browser(approve=lambda f: None)
    o = claude.build_options(browser.build_tools(b), browser.SYSTEM_ACT)
    assert o.tools == [] and [t.rpartition("__")[2] for t in o.allowed_tools] == [
        "open_page", "read_page", "click", "type_text", "select_option", "go_back", "submit"]


# --- The agent confirms changes in its own words ------------------------------

def test_code_shows_a_change_only_if_the_model_does_not(db):
    now = datetime.now().astimezone()

    def turn(reply, error=None):
        ctx, name = tools.Context(db), f"water plant {len(todo.open_rows(db))}"

        async def run(prompt, options):
            add = {t.name: t.handler for t in tools.build(ctx)}["add_todo"]
            await add({"text": name, "remind_at": f"{now + timedelta(days=2):%Y-%m-%d}T09:00"})
            if error:
                raise error
            async for m in fake_claude(result=reply)(prompt, options):
                yield m
        return asyncio.run(claude.answer(ctx, "x", run=run))
    assert turn("Got it, I'll nudge you about the plant at 9.") == "Got it, I'll nudge you about the plant at 9."
    for reply in ("Done.", "Got it!", "Snoozed."):  # it did not say what changed
        assert turn(reply).startswith("I'll remind you ") and " at 9 AM: water plant" in turn(reply)
    # An email or an error can cause this. The change is never hidden.
    assert "I'll remind you " in turn("Nothing new in your mail.")
    assert "I'll remind you " in turn("", error=RuntimeError())


def test_times_as_a_person_says_them():
    now = when("2026-12-25T10:00")
    assert [calendars.say(when(t), now) for t in ("2026-12-25T13:09", "2026-12-26T09:00", "2026-12-28T00:00", "2027-01-08T17:30")] == [
        "at 1:09 PM", "tomorrow at 9 AM", "Monday at 12 AM", "Jan 8 at 5:30 PM"]
