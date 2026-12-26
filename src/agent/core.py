"""Core process: take a text from the queue, answer it, queue the reply."""
import asyncio
import fcntl
from collections.abc import Awaitable, Callable
from datetime import datetime

from agent import approvals, brief, browser, claude, executor, memory, schedule, store, todo, watch

Answer = Callable[[str], Awaitable[str]]


async def reply_to(db, text: str, answer: Answer) -> str:
    command = " ".join(text.lower().split())
    if command in ("stop", "start"):
        store.set_setting(db, "paused", "1" if command == "stop" else "0")
        if command == "stop":
            browser.stop_job()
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
    store.finish(db, text, await reply_to(db, text["text"], answer))
    return True


async def run(db, answer: Answer) -> None:
    while True:
        now = datetime.now().astimezone()
        if store.get_setting(db, "paused") != "1":
            if brief.due(now, store.get_setting(db, "last_brief")):
                await brief.send(db, now)
            schedule.queue_due(db, now)
        if not await step(db, answer):
            await asyncio.sleep(0.3)


async def serve(db, answer: Answer) -> None:
    await asyncio.gather(run(db, answer), watch.loop(db))


def main() -> None:
    claude.check_env()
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
        asyncio.run(serve(db, claude.make_answer(db)))
    except KeyboardInterrupt:
        pass
