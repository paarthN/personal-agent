"""Core process: take a text from the queue, answer it, queue the reply."""
import asyncio
import fcntl
from collections.abc import Awaitable, Callable
from datetime import datetime

from agent import (approvals, awake, brief, browser, claude, executor, jobs, memory, plan, schedule, store, todo,
                   triggers, watch)

Answer = Callable[[str], Awaitable[str]]


def _command(text: str) -> str:
    return " ".join(text.lower().split())


def by_code(db, command: str) -> str | None:
    """Handle a text that needs no model. Return None for all other texts."""
    if command in ("stop", "start"):
        store.set_setting(db, "paused", "1" if command == "stop" else "0")
        if command == "stop":
            browser.stop_job()
            jobs.stop_all()
        return "Paused. Send start to continue." if command == "stop" else "Started."
    if store.get_setting(db, "paused") == "1":
        return "Paused. Send start to continue."
    if (reply := approvals.decide(db, command, executor.run)) is not None:
        # The model does not see `yes N`, so tell it the result with the next text.
        store.note(db, reply)
        return reply
    if (reply := memory.command(command)) is not None:
        claude.reset_session(db)  # an old session could still contain a forgotten memory
        return reply
    if (reply := schedule.command(db, command)) is not None:
        return reply
    if (reply := todo.command(db, command, datetime.now().astimezone())) is not None:
        store.note(db, "The user changed the to-do list with a text command.")
        return reply
    if (reply := jobs.command(db, command)) is not None:
        return reply
    if (reply := triggers.command(db, command)) is not None:
        store.note(db, "The user used a text command for the watches.")
        return reply
    return plan.command(db, command, datetime.now().astimezone())


async def reply_to(db, text: str, answer: Answer) -> str:
    if (reply := by_code(db, _command(text))) is not None:
        return reply
    try:
        return await answer(text)
    except Exception as e:  # one bad text must not block the queue
        return f"Error: {type(e).__name__}. I did not answer this text."


async def step(db, answer: Answer) -> bool:
    """Handle one text. Return False if the queue is empty."""
    text = store.next_text(db)
    if text is None:
        return False
    store.set_setting(db, "last_channel", text["channel"])
    work = asyncio.create_task(reply_to(db, text["text"], answer))
    while not (await asyncio.wait({work}, timeout=0.3))[0]:
        if commands_now(db, text["id"]):
            work.cancel()
    store.finish(db, text, "Stopped." if work.cancelled() else work.result())
    return True


def commands_now(db, busy: int) -> bool:
    """Handle commands that come during a slow answer. Return True for `stop`.

    A command does not go before an older text that needs the model. Only `stop` does."""
    first = True
    for t in db.execute("SELECT * FROM inbox WHERE state = 'new' AND id > ? ORDER BY id", (busy,)).fetchall():
        command = _command(t["text"])
        # `forget` starts a new session, but the answer that runs now would save the old one.
        first = first and not command.startswith("forget")
        reply = by_code(db, command) if first or command == "stop" else None
        if reply is None:
            first = False
            continue
        store.set_setting(db, "last_channel", t["channel"])
        store.finish(db, t, reply)
        if command == "stop":
            return True
    return False


async def run(db, answer: Answer) -> None:
    morning = None  # the brief reads mail, so it runs beside the chat
    while True:
        now = datetime.now().astimezone()
        if store.get_setting(db, "paused") != "1":
            if morning and morning.done():
                morning.result()
                morning = None
            if not morning and brief.due(now, store.get_setting(db, "last_brief")):
                morning = asyncio.create_task(brief.send(db, now))
            schedule.queue_due(db, now)
        if not await step(db, answer):
            await asyncio.sleep(0.3)


async def serve(db, answer: Answer) -> None:
    await asyncio.gather(run(db, answer), watch.loop(db), triggers.loop(db), awake.loop(db))


def main() -> None:
    print(claude.check_env(), flush=True)
    lock = open(store.home() / "core.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("The core already runs.")
    try:
        db = store.open_db()
        approvals.recover(db)
        brief.recover(db)
        browser.recover(db)
        jobs.recover(db)
        asyncio.run(serve(db, claude.make_answer(db)))
    except KeyboardInterrupt:
        pass
