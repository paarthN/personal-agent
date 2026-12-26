"""Core process: take a text from the queue, answer it, queue the reply."""
import asyncio
import fcntl
from collections.abc import Awaitable, Callable

from agent import claude, memory, store

Answer = Callable[[str], Awaitable[str]]


async def reply_to(db, text: str, answer: Answer) -> str:
    command = " ".join(text.lower().split())
    if command in ("stop", "start"):
        store.set_setting(db, "paused", "1" if command == "stop" else "0")
        return "Paused. Send start to continue." if command == "stop" else "Started."
    if store.get_setting(db, "paused") == "1":
        return "Paused. Send start to continue."
    if (reply := memory.command(command)) is not None:
        claude.reset_session(db)  # an old session could still contain a forgotten memory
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
    store.finish(db, text, await reply_to(db, text["text"], answer))
    return True


async def run(db, answer: Answer) -> None:
    while True:
        if not await step(db, answer):
            await asyncio.sleep(0.3)


def main() -> None:
    claude.check_env()
    lock = open(store.home() / "core.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("The core already runs.")
    try:
        db = store.open_db()
        asyncio.run(run(db, claude.make_answer(db)))
    except KeyboardInterrupt:
        pass
