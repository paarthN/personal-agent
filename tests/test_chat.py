import asyncio
import os
import stat
import subprocess
import sys
import threading

import pytest

from agent import core, store


async def echo(text):
    return text


@pytest.fixture
def db(tmp_path):
    return store.open_db(tmp_path / "q.db")


def drain(db, answer=echo):
    while asyncio.run(core.step(db, answer)):
        pass
    out = []
    while r := store.claim_reply(db, "t"):
        out.append(r["text"])
    return out


def test_replies_in_order(db):
    for i in range(3):
        store.add_text(db, "t", f"g{i}", f"m{i}")
    assert drain(db) == ["m0", "m1", "m2"]


def test_same_guid_gives_one_reply(db):
    assert store.add_text(db, "t", "g", "hi")
    assert not store.add_text(db, "t", "g", "hi")
    assert drain(db) == ["hi"]


def test_crash_before_finish_keeps_the_text(db):
    async def crash(_):
        raise KeyboardInterrupt
    store.add_text(db, "t", "g", "hi")
    with pytest.raises(KeyboardInterrupt):
        asyncio.run(core.step(db, crash))
    assert drain(db) == ["hi"]


def test_crash_during_send_never_sends_twice(tmp_path):
    db = store.open_db(tmp_path / "q.db")
    store.add_text(db, "t", "g", "hi")
    asyncio.run(core.step(db, echo))
    assert store.claim_reply(db, "t")["text"] == "hi"  # crash here: no mark_sent
    db.close()
    assert store.claim_reply(store.open_db(tmp_path / "q.db"), "t") is None


def test_error_does_not_block_queue(db):
    async def fail_on_bad(text):
        if text == "bad":
            raise ValueError("secret detail")
        return text
    store.add_text(db, "t", "1", "bad")
    store.add_text(db, "t", "2", "good")
    first, second = drain(db, fail_on_bad)
    assert "ValueError" in first and "secret" not in first and second == "good"


def test_stop_and_start(db):
    for i, t in enumerate(["stop", "hi", "Start", "hi"]):
        store.add_text(db, "t", str(i), t)
    paused = "Paused. Send start to continue."
    assert drain(db) == [paused, paused, "Started.", "hi"]


def test_two_processes_end_to_end(tmp_path):
    home = tmp_path / "home"
    env = {**os.environ, "AGENT_HOME": str(home), "PYTHONUTF8": "1"}

    fake = ("import agent.claude as c\n"  # the real core process, without the real Claude
            "async def echo(t): return t\n"
            "c.make_answer = lambda db: echo\n"
            "import agent.brief as b\n"  # no brief: it would read the real calendar and mail
            "b.due = lambda *a: False\n"
            "import agent.watch as w\n"  # the same for the checks
            "w.check_due = lambda *a: False\n"
            "import agent.awake as k, asyncio\n"
            "k.loop = lambda db: asyncio.sleep(0)\n")

    def start(module, **kw):
        return subprocess.Popen([sys.executable, "-c", f"{fake}from agent.{module} import main; main()"],
                                env=env, text=True, encoding="utf-8", **kw)
    c = start("core")
    t = start("terminal", stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    timer = threading.Timer(15, t.kill)  # no reply: readline returns "" and the test fails
    timer.start()
    try:
        t.stdin.write("hi\n")
        t.stdin.flush()
        assert t.stdout.readline() == "🤖 hi\n"
        assert stat.S_IMODE(home.stat().st_mode) == 0o700
    finally:
        timer.cancel()
        for p in (c, t):
            p.kill()
            p.wait()
