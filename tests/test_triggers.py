"""Phase 12: watches. New mail and texts that I wait for."""
import asyncio
import json
import sqlite3
from types import SimpleNamespace

import pytest
from test_approvals import text
from test_assistant import at, check as normal_check, message, outbox
from test_claude import call, fake_claude

from agent import jobs, mail, messages, newmail, store, tools, triggers
from agent.store import UserError

NOW = at(28, 12)
HIT = json.dumps([{"item": 1, "watch": 1, "text": "Acme offers you the job."}])


def item(sender="Ann <ann@x.com>", subject="Offer"):
    return {"from": sender, "subject": subject, "reply": False, "body": "b"}


class Box:
    """Mail with a position, as newmail.py."""
    def __init__(self):
        self.mails = []

    def position(self):
        return len(self.mails)

    def new(self, after, limit):
        found = self.mails[after:after + limit]
        return found, after + len(found)


def run(db, box=None, result="[]", seen=None, texts=(), **kw):
    fake = SimpleNamespace(recent=lambda since: [m for m in texts if m["at"] > since], by_chat=messages.by_chat)
    asyncio.run(triggers.check(db, NOW, box or Box(), fake, fake_claude(result=result, seen=seen, **kw)))


def test_a_watch_texts_me_one_time_for_each_new_mail(db):
    ctx, box, seen = tools.Context(db), Box(), []
    box.mails.append(item(subject="old"))
    call(ctx, "add_watch", what="A job offer", label="job offers", sources=["mail"], once=False)
    assert "I'll text you about: " in ctx.receipts[0] and call(ctx, "add_watch", what="A job offer", label="job offers", sources=["mail"], once=False).get("is_error")
    run(db, box, HIT, seen)  # the first time only marks the position
    run(db, box, HIT, seen)
    assert seen == [] and outbox(db) == []  # no new mail: no use of the plan
    box.mails.append(item())
    with pytest.raises(UserError):
        run(db, box, "no list", seen)
    run(db, box, HIT, seen)  # after a failure the mail is still new
    run(db, box, HIT, seen)
    assert len(seen) == 2 and len(outbox(db)) == 1 and seen[0][1].tools == [] and seen[0][1].allowed_tools == []
    assert "Acme offers you the job.\nFrom: Ann <ann@x.com>\nSubject: Offer" in outbox(db)[0]
    assert "Acme" not in store.get_setting(db, "app_notes")
    store.set_setting(db, "watch_started", "1")
    alert = json.dumps([{"n": 1, "kind": "alert", "text": "Ann needs an answer"}])
    same = {**message(1), "from": "Ann Lee <ann@x.com>", "subject": "Offer"}
    normal_check(db, NOW, mails=[same], result=alert)
    assert len(outbox(db)) == 1  # the normal check does not tell me again
    assert "job offers" in text(db, "watches") and "off" in text(db, "unwatch 1") and "No watches" in text(db, "Watches")
    assert "add_watch" in jobs.NOT_IN_JOBS


def test_once_removed_and_wrong_answers(db):
    box = Box()
    triggers.create(db, "Sam answers", ["mail"], True, "t")
    triggers.create(db, "texts only", ["texts"], False, "t")
    run(db, box)
    box.mails += [item(), item()]
    wrong = [{"item": 9, "watch": 1, "text": "x"}, {"item": 1, "watch": 2, "text": "x"}, {"item": 1, "watch": 7, "text": "x"}]
    both = [{"item": 1, "watch": 1, "text": "Sam says yes"}, {"item": 2, "watch": 1, "text": "again"}]
    run(db, box, json.dumps(wrong + both))
    assert len(outbox(db)) == 1 and "Sam" not in triggers.show(db)
    triggers.create(db, "Kim answers", ["mail"], False, "t")
    run(db, box)
    box.mails.append(item())

    async def removed():
        triggers.remove(db, 3)
    run(db, box, json.dumps([{"item": 1, "watch": 3, "text": "Kim"}]), during=removed)
    assert len(outbox(db)) == 1


def test_new_texts_come_with_the_question_before(db):
    def m(hours, who, words):
        return {"id": "imessage:+1", "name": "Kim", "group": False, "known": True, "me": who == "me", "from": who, "guid": "",
                "at": NOW.timestamp() - hours * 3600, "text": words, "error": False}
    triggers.create(db, "Kim says if she comes", ["texts"], False, "t")
    store.set_setting(db, "trigger_texts", repr(NOW.timestamp() - 2 * 3600))
    texts, seen = [m(3, "me", "do you come tonight?"), m(1, "Kim", "yes!")], []
    run(db, None, "[]", seen, texts)
    run(db, None, "[]", seen, [*texts, m(0.5, "me", "great")])  # my own text is not new
    assert len(seen) == 1 and '"before": "me: do you come tonight?"' in seen[0][0] and '"reply_to_user": true' in seen[0][0]


def test_new_mail_is_read_from_the_mail_app(tmp_path, monkeypatch):
    monkeypatch.setattr(mail, "_senders", lambda: ("Me@gmail.com",))
    with pytest.raises(UserError, match="Full Disk Access"):
        newmail.position()
    base = newmail.ROOT / "V10"
    (base / "MailData").mkdir(parents=True)
    index = sqlite3.connect(base / "MailData/Envelope Index", isolation_level=None)
    index.executescript("""
        CREATE TABLE messages(ROWID INTEGER PRIMARY KEY, global_message_id, sender, subject_prefix, subject, date_received, mailbox,
                              deleted DEFAULT 0, conversation_id);
        CREATE TABLE mailboxes(ROWID INTEGER PRIMARY KEY, url);
        CREATE TABLE addresses(ROWID INTEGER PRIMARY KEY, address, comment);
        CREATE TABLE subjects(ROWID INTEGER PRIMARY KEY, subject);
        INSERT INTO mailboxes VALUES (1, 'imap://A/%5BGmail%5D/All%20Mail'), (2, 'imap://A/%5BGmail%5D/Spam');
        INSERT INTO addresses VALUES (1, 'me@gmail.com', 'Me'), (2, 'Ann@x.com', 'Ann');
        INSERT INTO subjects VALUES (1, 'Lab');""")
    now = NOW.timestamp()

    def add(row, sender, thread, body=None, box=1, age=300, same=None, kind="plain"):
        index.execute("INSERT INTO messages VALUES (?, ?, ?, 'Re: ', 1, ?, ?, 0, ?)", (row, same or row, sender, now - age, box, thread))
        if body is not None:
            raw = f"Subject: x\nContent-Type: text/{kind}; charset=utf-8\n\n{body}".encode()
            folder = base / "UUID/[Gmail].mbox/All Mail.mbox/UUID/Data/4/3/Messages"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{row}.emlx").write_bytes(f"{len(raw)}\n".encode() + raw + b"<plist/>")
    add(34009, 1, 5, "my question", age=900)
    add(34002, 2, 5, "my answer")
    add(34003, 2, 6, "<style>p{}</style><p>Hello&nbsp;<b>you</b></p>", kind="html")
    add(34004, 2, 6, "same mail", same=34003)
    add(34005, 2, 7, "spam", box=2)
    add(34006, 2, 7, "old", age=5 * 86400)
    add(34007, 2, 7)  # no text on this Mac
    add(34008, 2, 7, age=10)  # its text is not here yet
    found, position = newmail.new(34000, now=now)
    assert [(m["reply"], m["body"]) for m in found] == [
        (True, "my answer"), (False, "Hello you"), (False, "(The text of this email is not available.)")]
    assert found[0]["from"] == "Ann <ann@x.com>" and found[0]["subject"] == "Re: Lab" and position == 34007
    assert newmail.new(34000, 1, now)[1] == 34002 and newmail.position() == 34009
