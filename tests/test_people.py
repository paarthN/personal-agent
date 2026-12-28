"""Phase 11: chats with other people, connected apps, people and courses."""
import asyncio
import io
import json
import sqlite3
import urllib.error
from datetime import date
from types import SimpleNamespace

import pytest
from claude_agent_sdk import ResultMessage
from test_approvals import state, text
from test_assistant import at, event, outbox
from test_claude import call, fake_claude

from agent import apps, approvals, bridge, brief, canvas, connector, contacts, jobs, memory, messages, people, store, todo, tools, watch
from agent.osa import OsaTimeout
from agent.store import UserError

real_recent = messages.recent
ANN, BOB, ME = "+15550111", "+15550122", "+15550100"
NOW = at(28, 12)


@pytest.fixture
def phone(tmp_path, monkeypatch):
    """Both databases with the columns that the real apps have, and two contacts."""
    monkeypatch.setattr(messages, "recent", real_recent)
    monkeypatch.setattr(messages, "_names", (0, {}))
    monkeypatch.setattr(messages.time, "time", lambda: NOW.timestamp())
    monkeypatch.setattr(messages.time, "sleep", lambda s: None)
    monkeypatch.setattr(contacts, "everyone", lambda: [
        {"name": "Ann Lee", "handles": ["(555) 555-0111", "ann@x.com"], "birthday": [12, 30]},
        {"name": "Bob", "handles": [BOB], "birthday": None}])
    (store.home() / "imessage_handle").write_text(ME)
    im = sqlite3.connect(bridge.CHAT_DB, isolation_level=None)
    im.executescript("""
        CREATE TABLE message(ROWID INTEGER PRIMARY KEY, text, attributedBody, is_from_me, date, associated_message_type DEFAULT 0,
                             item_type DEFAULT 0, handle_id, cache_has_attachments DEFAULT 0, error DEFAULT 0);
        CREATE TABLE chat(ROWID INTEGER PRIMARY KEY, guid, chat_identifier, style, display_name, is_filtered DEFAULT 0);
        CREATE TABLE chat_message_join(chat_id, message_id);
        CREATE TABLE handle(ROWID INTEGER PRIMARY KEY, id);
        CREATE TABLE chat_handle_join(chat_id, handle_id);
        INSERT INTO handle VALUES (1, '+15555550111'), (2, '+15550122'), (3, '+15550100'), (4, '+15550199');
        INSERT INTO chat(ROWID, guid, chat_identifier, style, display_name) VALUES (1, 'any;-;+15555550111', '+15555550111', 45, ''),
            (2, 'any;+;chat9', 'chat9', 43, ''), (3, 'any;-;+15550100', '+15550100', 45, ''), (4, 'any;-;+15550199', '+15550199', 45, '');
        INSERT INTO chat_handle_join VALUES (1, 1), (2, 1), (2, 2), (3, 3), (4, 4);""")
    wa = sqlite3.connect(messages.WHATSAPP_DB, isolation_level=None)
    wa.executescript("""
        CREATE TABLE ZWACHATSESSION(Z_PK INTEGER PRIMARY KEY, ZCONTACTJID, ZSESSIONTYPE, ZPARTNERNAME);
        CREATE TABLE ZWAGROUPMEMBER(Z_PK INTEGER PRIMARY KEY, ZCONTACTNAME);
        CREATE TABLE ZWAMESSAGE(Z_PK INTEGER PRIMARY KEY, ZTEXT, ZISFROMME, ZMESSAGEDATE, ZCHATSESSION, ZGROUPMEMBER, ZMESSAGETYPE);
        INSERT INTO ZWACHATSESSION VALUES (1, '15550122@s.whatsapp.net', 0, 'Bobby'), (2, '1@g.us', 1, 'Trip');""")

    def add(chat, text, me=0, hours=5, error=0):
        when = NOW.timestamp() - hours * 3600 - messages.EPOCH
        row = im.execute("INSERT INTO message(text, is_from_me, date, handle_id, error) VALUES (?, ?, ?, ?, ?)",
                         (text, me, int(when * 1e9), {2: 2}.get(chat, chat), error)).lastrowid
        im.execute("INSERT INTO chat_message_join VALUES (?, ?)", (chat, row))

    def add_whatsapp(text, me=0, hours=5):
        wa.execute("INSERT INTO ZWAMESSAGE(ZTEXT, ZISFROMME, ZMESSAGEDATE, ZCHATSESSION, ZMESSAGETYPE) VALUES (?, ?, ?, 1, 0)",
                   (text, me, NOW.timestamp() - hours * 3600 - messages.EPOCH))
    return SimpleNamespace(add=add, whatsapp=add_whatsapp)


def test_chats_of_both_apps_are_read(phone):
    phone.add(1, "Dinner on Friday?", hours=30)
    phone.add(1, "Your code is 482913. Do not share it.", hours=29)
    phone.add(2, "who brings snacks", hours=6)
    phone.add(3, "my text to the agent", me=1)
    phone.whatsapp("ok see you", me=1, hours=7)
    phone.whatsapp("Did you find my keys?")
    found = messages.chats()
    assert [(c["name"], c["group"]) for c in found] == [("Bob", False), ("Ann Lee, Bob", True), ("Ann Lee", False)]
    assert messages.chats("ann lee")[-1]["chat_id"] == "imessage:+15555550111"
    chat = messages.read("whatsapp:15550122@s.whatsapp.net")["messages"]
    assert [(m["from"], m["text"]) for m in chat] == [("me", "ok see you"), ("Bob", "Did you find my keys?")]
    everything = str([messages.read(c["chat_id"]) for c in found])
    assert "482913" not in everything and "code hidden" in everything and "to the agent" not in everything
    assert messages.search("friday")[0]["name"] == "Ann Lee"
    with pytest.raises(UserError):
        messages.read("imessage:+15550100")


def test_unanswered_texts_are_only_from_people_that_i_know(phone):
    phone.add(1, "Can you call me?")
    phone.add(4, "Hello, this is a survey")
    phone.whatsapp("thanks!")
    assert [c["name"] for c in messages.waiting(NOW.timestamp())] == ["Ann Lee"]
    phone.add(1, "sure", me=1, hours=1)
    assert messages.waiting(NOW.timestamp()) == []


def test_text_is_sent_only_after_yes_and_is_checked(phone, db, monkeypatch):
    calls = []
    phone.add(1, "Dinner?")

    def osa(script, *args):
        calls.append(args)
        if "whatsapp" in args[0]:
            phone.whatsapp("I'm late & sorry", me=1, hours=0)
        elif args[2] != "lost":
            phone.add(1, args[2], me=1, hours=0, error=args[2] == "bad")
    monkeypatch.setattr(messages, "osascript", osa)
    ctx = tools.Context(db)
    assert "untrusted" not in str(call(ctx, "propose_text", to="imessage:+15555550111", text="Yes, 7 pm"))
    assert "To: Ann Lee (+15555550111)\n---\nYes, 7 pm\n---" in ctx.notes[0] and calls == []
    assert "sent to Ann Lee" in text(db, "yes 1") and calls == [("chat", "any;-;+15555550111", "Yes, 7 pm")]
    assert "I did nothing" in text(db, "yes 1") and len(calls) == 1
    call(ctx, "propose_text", to="whatsapp:15550122@s.whatsapp.net", text="I'm late & sorry")
    assert "Done" in text(db, "yes 2") and calls[1] == ("whatsapp://send?phone=15550122&text=I%27m%20late%20%26%20sorry",)
    for i, (body, end) in enumerate((("bad", "failed"), ("lost", "unknown")), 3):
        call(ctx, "propose_text", to="(555) 555-0111", text=body)
        text(db, f"yes {i}")
        assert state(db, i) == end
    # My own chat would give the agent a command.
    for to in (ME, f"imessage:{ME}", "whatsapp:1@g.us", "sms:5", "nobody", "imessage:chat404"):
        assert call(ctx, "propose_text", to=to, text="stop").get("is_error"), to
    (store.home() / "agent_handle").write_text("+15550199 agent")  # its own account: the same danger
    for to in (ME, "+15550199", "imessage:+15550199"):
        assert call(ctx, "propose_text", to=to, text="stop").get("is_error"), to
    phone.add(4, "to the agent", me=1)
    assert "to the agent" not in str(messages.recent(0))
    assert call(ctx, "propose_text", to=ANN, text="a\u202eb").get("is_error") and OsaTimeout


def test_my_promises_and_plans_in_texts(phone, db):
    seen = []

    def check(result, now=NOW):
        asyncio.run(watch.check_texts(db, now, messages, fake_claude(result=result, seen=seen)))
    phone.add(1, "I will send the photos", me=1)
    check("bad")  # the first time only marks the position
    phone.add(1, "Lunch Friday at 12?", hours=2)
    check("bad")  # nothing new from me
    assert seen == [] and outbox(db) == []
    phone.add(1, "Yes! And I'll bring the book", me=1, hours=1)
    items = [{"n": 1, "kind": "todo", "text": "Bring Ann the book", "due": "2027-01-01T12:00"},
             {"n": 1, "kind": "event", "text": "Lunch with Ann", "start": "2027-01-01T12:00"},
             {"n": 1, "kind": "event", "text": "Old", "start": "2026-12-01T12:00"}, {"n": 7, "kind": "todo", "text": "x"}]
    with pytest.raises(UserError):
        check("bad")
    check(json.dumps(items))
    check(json.dumps(items))
    assert len(seen) == 2 and len(outbox(db)) == 2 and seen[1][0].count('"new": true') == 1
    assert "You promised this to Ann Lee" in outbox(db)[0] and "Want it in your calendar?" in outbox(db)[1]


def test_no_promise_is_lost_after_a_long_sleep(db):
    def line(chat, n, me, text):
        return {"id": f"c{chat}", "name": f"F{chat}", "me": me, "from": "me", "at": NOW.timestamp() - 5000 + n, "text": text}
    rows = [line(0, 0, True, "old"), line(0, 100, True, "first promise"), *(line(0, 101 + n, False, "chatter") for n in range(40)),
            *(line(c, 100, True, f"promise {c}") for c in range(1, 20))]
    store.set_setting(db, "texts_at", str(NOW.timestamp() - 4950))
    seen = []
    reply = json.dumps([{"n": 1, "kind": "todo", "text": "Do it"}])
    asyncio.run(watch.check_texts(db, NOW, SimpleNamespace(recent=lambda since: rows), fake_claude(result=reply, seen=seen)))
    sent = "".join(prompt for prompt, *_ in seen)
    assert len(seen) == 3 and "first promise" in sent and all(f'"promise {c}"' in sent for c in range(1, 20))


def test_person_card_and_guest_brief(phone, db):
    phone.add(1, "See you Friday")
    memory.save("Ann Lee is my lab partner", "my texts", "person")
    memory.save("Dan likes tea", "my texts", "person")
    todo.create(db, "return the book to Ann", NOW, "my texts")

    def broken(q):
        raise UserError("no mail")
    ctx = tools.Context(db, now=NOW, mail=SimpleNamespace(search=broken), calendars=SimpleNamespace(
        events=lambda a, b: [event(at(29, 9), title="Lab with Ann"), event(at(29, 9), title="Banner")]),
        contacts=SimpleNamespace(everyone=contacts.everyone, find=lambda n: [{"name": "Ann Lee", "emails": [{"value": "ann@x.com"}]}]))
    card = asyncio.run(people.card(ctx, "Ann Lee"))
    assert card["birthday"] == "2026-12-30" and card["memories"] == ["Ann Lee is my lab partner"]
    assert [e["title"] for e in card["next_events"]] == ["Lab with Ann"] and "return the book" in card["open_todos"][0]
    assert card["last_texts"]["messages"][0]["text"] == "See you Friday" and "no mail" in card["last_mail"]
    queries = []
    box = SimpleNamespace(search=lambda q: queries.append(q) or [{"date": "2026-12-20T10:00", "subject": "Lab"}])
    out = people.before_meeting(["Ann Lee|ann@x.com", "Eve|x} in:anywhere", "|"], box, messages)
    assert "Ann Lee: mail 2026-12-20: Lab; text 2026-12-28: See you Friday" in out and queries == ["from:ann@x.com OR to:ann@x.com"]
    assert people.next_birthday(2, 29, date(2027, 1, 1)) == date(2027, 3, 1)


class Apps:
    """A connector session. The model tries each call in `calls`."""
    calls: list = []

    def __init__(self, options):
        self.hook = options.hooks["PreToolUse"][0]
        Apps.options, Apps.allowed = options, []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        pass

    async def get_mcp_status(self):
        read = {"readOnly": True}
        return {"mcpServers": [
            {"name": "claude.ai Google Docs", "status": "connected", "tools": [
                {"name": "read_doc", "annotations": read}, {"name": "update_doc", "annotations": {"destructive": True}},
                {"name": "odd", "annotations": None}]},
            {"name": "claude.ai Gmail", "status": "connected", "tools": [{"name": "get_thread", "annotations": read}]},
            {"name": "other", "status": "connected", "tools": [{"name": "read", "annotations": read}]},
            {"name": "claude.ai Notion", "status": "needs-auth"}]}

    async def query(self, prompt):
        self.prompt = prompt

    async def receive_response(self):
        for name, value in self.calls:
            r = await self.hook.hooks[0]({"tool_name": name, "tool_input": value}, None, None)
            if r["hookSpecificOutput"]["permissionDecision"] == "allow":
                Apps.allowed.append(name)
        yield ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1,
                            session_id="s", result=f"done {self.prompt}")


def test_apps_read_at_once_and_change_only_after_yes(db, monkeypatch):
    doc, other = connector.full_name("claude.ai Google Docs", "update_doc"), "mcp__claude_ai_Google_Docs__"
    monkeypatch.setattr(Apps, "calls", [(f"{other}read_doc", {}), (doc, {"text": "Hi"}), (f"{other}odd", {}), ("Bash", {}),
                                        ("mcp__claude_ai_Gmail__get_thread", {}), ("mcp__other__read", {})])
    out = asyncio.run(apps.use(db, "read it", False, Apps))
    assert Apps.allowed == [f"{other}read_doc"] and "Not signed in: Notion" in out and outbox(db) == []
    assert Apps.options.tools == [] and Apps.options.permission_mode == "dontAsk"

    async def job(answers):
        work = asyncio.create_task(apps.use(db, "change it", True, Apps))
        for a in answers:
            await asyncio.sleep(0.05)
            approvals.decide(db, a, tools.Context(db).execute)
        await work
    asyncio.run(job(["yes 1", "no 2"]))
    assert Apps.allowed == [f"{other}read_doc", doc] and "Make this change in Google Docs? (update_doc)\n- text: Hi" in outbox(db)[0]
    monkeypatch.setattr(Apps, "calls", [(doc, {"text": "a\u202eb"})])  # I must see all that I approve
    asyncio.run(job([]))
    assert Apps.allowed == [] and len(outbox(db)) == 2


def test_only_a_job_can_change_apps(db):
    got = []

    async def use(db, task, change):
        got.append(change)
        return "ok"
    for background in (False, True):
        call(tools.Context(db, apps=SimpleNamespace(use=use), background=background), "use_app", task="t")
    assert got == [False, True] and "use_app" not in jobs.NOT_IN_JOBS


def test_canvas_reads_with_the_token_only(db, monkeypatch):
    assert "Access Token" in call(tools.Context(db), "canvas", what="grades")["content"][0]["text"]
    (store.home() / "canvas_token").write_text("secret\n")
    with pytest.raises(UserError, match="canvas_host"):
        canvas.grades()
    (store.home() / "canvas_host").write_text("canvas.example.edu\n")
    rows, seen = [
        {"plannable_type": "assignment", "context_name": "CSE 120", "plannable": {"title": "PA3", "due_at": "2026-12-30T20:00:00Z"},
         "submissions": {"submitted": False}},
        {"plannable_type": "quiz", "context_name": "CSE 120", "plannable": {"title": "Q1", "due_at": "2026-12-29T20:00:00Z"},
         "submissions": {"submitted": True}},
        {"plannable_type": "announcement", "plannable": {"title": "Hi"}, "plannable_date": "2026-12-29T20:00:00Z"}], []

    def opened(request, timeout):
        seen.append(request)
        return io.BytesIO(json.dumps(rows).encode())
    monkeypatch.setattr(canvas.urllib.request, "urlopen", opened)
    assert [(a["title"], a["submitted"]) for a in canvas.assignments(NOW)] == [("Q1", True), ("PA3", False)]
    assert seen[0].full_url.startswith("https://canvas.example.edu/api/v1/") and seen[0].get_method() == "GET"
    assert "secret" not in seen[0].full_url and not seen[0].headers  # a redirect does not get the token
    ctx = tools.Context(db, now=NOW, calendars=SimpleNamespace(events=lambda a, b: []), mail=SimpleNamespace(search=lambda *a: []))
    out = asyncio.run(brief.compose(ctx, NOW, fake_claude()))
    assert "PA3 (CSE 120)" in out and "Q1" not in out

    def refused(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 401, "no", {}, None)
    monkeypatch.setattr(canvas.urllib.request, "urlopen", refused)
    with pytest.raises(UserError, match="new one"):
        canvas.grades()
