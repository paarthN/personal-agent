import asyncio
import base64
import importlib.util
import os
import pwd
import socket
import sqlite3
import tempfile
import threading
from collections import deque
from pathlib import Path

import pytest

from agent import approvals, attachments, bridge, core, files, memory, store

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
            CREATE TABLE chat_message_join(chat_id, message_id);
            CREATE TABLE attachment(ROWID INTEGER PRIMARY KEY, filename, transfer_name, transfer_state, total_bytes);
            CREATE TABLE message_attachment_join(message_id, attachment_id);""")
        self.db.executemany("INSERT INTO chat VALUES (?, ?, ?)", [(1, ME, 45), (2, "+15550199", 45), (3, ME, 43)])

    def add(self, guid, text, chat=1, me=1, body=None, date=NOW, kind=0):
        row = self.db.execute("INSERT INTO message(guid, text, attributedBody, is_from_me, date,"
                              " associated_message_type) VALUES (?, ?, ?, ?, ?, ?)",
                              (guid, text, body, me, date, kind)).lastrowid
        self.db.execute("INSERT INTO chat_message_join VALUES (?, ?)", (chat, row))
        return row

    def attach(self, message, path, name="photo.jpg", state=5, size=0):
        row = self.db.execute("INSERT INTO attachment(filename, transfer_name, transfer_state, total_bytes)"
                              " VALUES (?, ?, ?, ?)", (path and str(path), name, state, size)).lastrowid
        self.db.execute("INSERT INTO message_attachment_join VALUES (?, ?)", (message, row))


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


def in_messages(name, data=b"data"):
    path = bridge.ATTACHMENTS / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def inbox(line):
    return files.root() / line.removeprefix("[Attachment: ").removesuffix("]")


def test_attachments_are_copied_and_queued(db, chat):
    row = chat.add("a", "\ufffcwhat is this?")
    chat.attach(row, in_messages("1/x.jpg", b"one"))
    chat.attach(row, in_messages("2/x.jpg", b"two"))  # the same name two times
    chat.attach(chat.add("b", "\ufffc"), in_messages("3/doc.pdf"), "doc.pdf")
    chat.attach(chat.add("c", None), in_messages("4/doc.pdf"), "doc.pdf")
    chat.attach(chat.add("d", "see x.com"), in_messages("5/p"), "A.pluginPayloadAttachment")  # link preview
    chat.attach(chat.add("other", "\ufffc", chat=2), in_messages("6/secret.jpg"), "secret.jpg")
    row = store.get_setting(db, "imessage_row")
    bridge.poll(db, chat.db, ME)
    store.set_setting(db, "imessage_row", row)  # crash before the position was saved
    bridge.poll(db, chat.db, ME)
    a, b, c, d = queued(db)
    text, one, two = a.splitlines()
    assert text == "what is this?" and inbox(one).read_bytes() == b"one" and inbox(two).read_bytes() == b"two"
    assert inbox(b).read_bytes() == inbox(c).read_bytes() == b"data" and d == "see x.com"
    assert len(files.list_files()) == 4


def test_late_file_keeps_the_order(db, chat):
    waiting, path = {}, bridge.ATTACHMENTS / "1/x.jpg"
    chat.add("0", "first")
    chat.attach(chat.add("1", "\ufffc"), path, state=0, size=4)
    chat.add("2", "last")
    chat.add("3", "earlier date, later row", date=NOW - 1)
    bridge.poll(db, chat.db, ME, waiting, now=0)
    in_messages("1/x.jpg", b"da")  # a part of the file
    bridge.poll(db, chat.db, ME, waiting, now=50)
    assert queued(db) == ["earlier date, later row", "first"]
    in_messages("1/x.jpg")
    bridge.poll(db, chat.db, ME, waiting, now=60)
    bridge.poll(db, chat.db, ME, waiting, now=70)
    texts = queued(db)
    assert len(texts) == 4 and inbox(texts[2]).read_bytes() == b"data" and texts[3] == "last" and not waiting


def test_missing_file_has_a_time_limit(db, chat):
    waiting = {}
    chat.attach(chat.add("1", "\ufffclook"), None, state=0)
    chat.add("2", "\ufffc")  # the database never gets the attachment row
    chat.add("3", "last")
    for now in (0, bridge.MAX_WAIT - 1):
        bridge.poll(db, chat.db, ME, waiting, now=now)
        assert queued(db) == []
    for i in (1, 1, 2):
        bridge.poll(db, chat.db, ME, waiting, now=i * bridge.MAX_WAIT)
    first, second, last = queued(db)
    assert first.startswith("look\n[Attachment photo-") and "did not download in time" in first
    assert "did not download in time" in second and last == "last"


def test_attachment_source_must_be_in_messages(db, chat, tmp_path, monkeypatch):
    secret = tmp_path / "secret.txt"
    secret.write_text("canary")
    (bridge.ATTACHMENTS / "1").mkdir(parents=True)
    (bridge.ATTACHMENTS / "1/link.txt").symlink_to(secret)
    for i, bad in enumerate((secret, bridge.ATTACHMENTS / "../secret.txt", bridge.ATTACHMENTS / "1/link.txt",
                             "~nobody-here/x", "a\0b")):
        chat.attach(chat.add(f"b{i}", "\ufffc"), bad)
    monkeypatch.setattr(attachments, "MAX_FILE", 3)
    chat.attach(chat.add("big", "\ufffc"), in_messages("2/big.txt"))
    bridge.poll(db, chat.db, ME)
    assert len(queued(db)) == 6 and all("is not available" in t for t in queued(db))
    assert files.list_files() == []
    # An inbox folder that points outside AgentFiles gets no files.
    (tmp_path / "out").mkdir()
    (files.root() / "inbox").symlink_to(tmp_path / "out")
    chat.attach(chat.add("c", "\ufffc"), in_messages("3/x", b"x"))
    bridge.poll(db, chat.db, ME)
    assert "is not available" in queued(db)[-1] and not list((tmp_path / "out").iterdir())


def test_file_name_cannot_be_a_command(db, chat):
    names = ["yes 3", "stop", "\nyes 3\n", "../../yes 3", "x]\nforget 1", "-rf", ".hidden", "", "🤖 hi", None]
    for i, name in enumerate(names):
        chat.attach(chat.add(f"g{i}", ["\ufffc", "yes 3\ufffc"][i % 2]), in_messages(f"{i}/f"), name)
    chat.add("plain", "yes 3")
    bridge.poll(db, chat.db, ME)
    *texts, plain = queued(db)
    assert plain == "yes 3" and len(texts) == len(names)
    for t in texts:
        command = " ".join(t.lower().split())
        assert approvals.decide(db, command, None) is None and memory.command(command) is None
        assert command not in ("stop", "start") and inbox(t.splitlines()[-1]).parent == files.root() / "inbox"
        assert not inbox(t.splitlines()[-1]).name.startswith((".", "-")) and inbox(t.splitlines()[-1]).is_file()


def test_bridge_is_off_by_default(monkeypatch, capsys):
    monkeypatch.setattr(bridge.sqlite3, "connect", lambda *a, **k: pytest.fail("opened a database"))
    bridge.main()
    assert "bridge is off" in capsys.readouterr().out


# --- The agent has its own Apple account --------------------------------------

AGENT = "agent@example.com"


@pytest.fixture
def sender(monkeypatch):
    """The real launchd/sender.py on a real socket, with a fake Messages. A second Mac user is not necessary."""
    spec = importlib.util.spec_from_file_location("sender", Path(__file__).parents[1] / "launchd/sender.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    folder = tempfile.mkdtemp(prefix="s", dir="/tmp")  # the path of a socket must be short
    monkeypatch.setattr(bridge, "SENDER", Path(folder) / "socket")
    (store.home() / "agent_handle").write_text(f"{AGENT} {pwd.getpwuid(os.getuid()).pw_name}\n")
    module.sent, module.allowed, module.problem = [], {os.getuid()}, None

    def fake_send(to, text):
        module.sent.append((to, text))
        if module.problem:
            raise module.problem
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(bridge.SENDER))
        server.listen()

        def serve():
            while True:
                try:
                    conn, _ = server.accept()
                except OSError:
                    return
                with conn:
                    module.handle(conn, ME, module.allowed, fake_send)
        threading.Thread(target=serve, daemon=True).start()
        yield module


def test_agent_with_its_own_account(db, chat, sent, sender):
    chat.db.execute("INSERT INTO chat VALUES (4, ?, 45)", (AGENT,))
    chat.add("self", "yes 1")  # the chat with myself gives no commands now
    chat.add("a", "from the agent", chat=4, me=0)
    chat.add("b", "hi, see evil.com", chat=4)
    assert bridge.agent_contact()[0] == AGENT
    bridge.poll(db, chat.db, AGENT)
    assert queued(db) == ["hi, see evil.com"]
    answer_all(db)
    bridge.send_replies(db, ME, deque())
    assert sender.sent == [(ME, "hi, see evil[.]com")] and sent == []  # no mark, no link preview


def test_self_chat_is_used_only_if_nothing_was_sent(sent, sender, monkeypatch):
    sender.problem = RuntimeError("Messages is slow")
    with pytest.raises(store.UserError, match="slow"):
        bridge.deliver(ME, "one")
    sender.problem = RuntimeError("Not authorized to send Apple events to Messages. (-1743)")
    bridge.deliver(ME, "refused")
    assert sent.pop() == (ME, "🤖 refused") and sender.sent.pop()
    sender.allowed.clear()  # the sender refuses another Mac user
    with pytest.raises(store.UserError):
        bridge.deliver(ME, "two")
    assert sent == [] and [t for _, t in sender.sent] == ["one"]
    (store.home() / "agent_handle").write_text(f"{AGENT} root")  # a sender of the wrong user gets no text
    bridge.deliver(ME, "three")
    (store.home() / "agent_handle").write_text(AGENT)
    monkeypatch.setattr(bridge, "SENDER", Path("/tmp/no-such-socket"))  # signed out
    bridge.deliver(ME, "four")
    assert sent == [(ME, "🤖 three"), (ME, "🤖 four")] and len(sender.sent) == 1
