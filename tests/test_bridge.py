import asyncio
import base64
import sqlite3
from collections import deque

import pytest

from agent import bridge, core, store

ME = "+15550100"
NOW = 9 * 10**17  # nanoseconds since 2001: later than the first start in each test
# Made by macOS NSArchiver from "héllo 🎉"
ARCHIVE = base64.b64decode("BAtzdHJlYW10eXBlZIHoA4QBQISEhAhOU1N0cmluZwGEhAhOU09iamVjdACFhAErC2jDqWxsbyDwn46Jhg==")


class Chat:
    """A fake chat.db with the columns that the bridge uses."""
    def __init__(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE message(ROWID INTEGER PRIMARY KEY, guid, text, attributedBody, is_from_me, date,
                                 associated_message_type);
            CREATE TABLE chat(ROWID INTEGER PRIMARY KEY, chat_identifier, style);
            CREATE TABLE chat_message_join(chat_id, message_id);""")
        self.db.executemany("INSERT INTO chat VALUES (?, ?, ?)", [(1, ME, 45), (2, "+15550199", 45), (3, ME, 43)])

    def add(self, guid, text, chat=1, me=1, body=None, date=NOW, kind=0):
        row = self.db.execute("INSERT INTO message(guid, text, attributedBody, is_from_me, date,"
                              " associated_message_type) VALUES (?, ?, ?, ?, ?, ?)",
                              (guid, text, body, me, date, kind)).lastrowid
        self.db.execute("INSERT INTO chat_message_join VALUES (?, ?)", (chat, row))


@pytest.fixture
def chat(db):
    c = Chat()
    c.add("old", "old text")
    bridge.poll(db, c.db, ME)  # first start
    return c


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(bridge, "osascript", lambda script, handle, text: out.append((handle, text)))
    return out


def queued(db):
    return [r["text"] for r in db.execute("SELECT text FROM inbox ORDER BY id")]


def answer_all(db):
    async def echo(t):
        return t
    while asyncio.run(core.step(db, echo)):
        pass


def test_reads_only_my_new_texts(db, chat):
    chat.add("a", "other person", chat=2, me=0)
    chat.add("b", "to other person", chat=2)
    chat.add("c", "group", chat=3)
    chat.add("d", "not from me", me=0)
    chat.add("e", "reaction", kind=2000)
    chat.add("f", "late iCloud copy", date=5)
    chat.add("g", "hi")
    bridge.poll(db, chat.db, ME)
    assert queued(db) == ["hi"]


def test_no_loop_and_one_reply_for_duplicates(db, chat, sent):
    chat.add("g1", "hi")
    chat.add("g1-copy", "hi", me=0)
    for _ in range(5):
        bridge.poll(db, chat.db, ME)
        answer_all(db)
        before = len(sent)
        bridge.send_replies(db, ME, deque())
        for _, text in sent[before:]:  # Messages stores each sent reply as two rows
            chat.add(f"r{len(sent)}", text)
            chat.add(f"r{len(sent)}-copy", text, me=0)
    assert sent == [(ME, "🤖 hi")]


def test_crash_keeps_texts_and_never_sends_twice(db, chat, sent, monkeypatch):
    chat.add("g1", "one")
    row = store.get_setting(db, "imessage_row")
    bridge.poll(db, chat.db, ME)
    store.set_setting(db, "imessage_row", row)  # crash before the position was saved
    bridge.poll(db, chat.db, ME)
    assert queued(db) == ["one"]
    answer_all(db)

    def crash(*a):
        raise KeyboardInterrupt
    with monkeypatch.context() as m, pytest.raises(KeyboardInterrupt):
        m.setattr(bridge, "osascript", crash)
        bridge.send_replies(db, ME, deque())
    bridge.send_replies(db, ME, deque())
    assert sent == []  # one lost reply is permitted, two replies are not


def test_backlog_after_sleep_is_in_order(db, chat, sent):
    chat.add("2", "second", date=NOW + 2)
    chat.add("1", "first", date=NOW + 1)
    chat.add("3", "third", date=NOW + 3)
    bridge.poll(db, chat.db, ME)
    answer_all(db)
    bridge.send_replies(db, ME, deque())
    assert [t for _, t in sent] == ["🤖 first", "🤖 second", "🤖 third"]


def test_both_text_formats(db, chat):
    long = b"NSString\x01\x94\x84\x01+\x81\x2c\x01" + b"x" * 300 + b"\x86rest"
    chat.add("a", None, body=ARCHIVE)
    chat.add("b", None, body=long)
    chat.add("c", None, body=b"broken NSString")
    bridge.poll(db, chat.db, ME)
    assert queued(db) == ["héllo 🎉", "x" * 300]


def test_no_text_looks_like_a_link():
    out = bridge.break_urls("https://evil.com/?q=1 secret.evil.co.uk a@evil.com/x HTTP://1.2.3.4/x пример.рф")
    assert "://" not in out and not any(x in out for x in ("evil.co", "co.uk", "р.р"))
    same = "Mail ann.lee@x.com at 9.30. Next line... costs $4.50"
    assert bridge.break_urls(same) == same


def test_rate_limit_stops_until_start(db, chat, sent):
    for i in range(12):
        chat.add(f"g{i}", f"m{i}")
    bridge.poll(db, chat.db, ME)
    answer_all(db)
    times = deque()
    bridge.send_replies(db, ME, times, now=1000)
    bridge.send_replies(db, ME, times, now=2000)
    assert len(sent) == 10
    chat.add("s", "Start")
    bridge.poll(db, chat.db, ME)
    bridge.send_replies(db, ME, times, now=2000)
    assert len(sent) == 12


def test_bridge_is_off_by_default(monkeypatch, capsys):
    monkeypatch.setattr(bridge.sqlite3, "connect", lambda *a, **k: pytest.fail("opened a database"))
    bridge.main()
    assert "bridge is off" in capsys.readouterr().out
