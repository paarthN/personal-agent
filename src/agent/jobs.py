"""Long tasks that run beside the chat, each in its own Claude session. The result comes as a new message."""
import asyncio
import re
from collections.abc import Callable
from datetime import datetime

from claude_agent_sdk import query

from agent import claude, store, tools
from agent.store import UserError

MAX = 3  # each job starts one Claude process
MAX_TASK = 4000
TIMEOUT = 60 * 60
TURNS = 150
# A job cannot start more work: one text from me must not become an endless chain.
NOT_IN_JOBS = {"start_job", "list_jobs", "stop_job", "create_schedule", "do_on_website", "add_watch"}

EXTRA = """
This message is a background task that the user asked for. You cannot ask the user a question. Work until the full task is done, with as many tool calls as necessary, and check important facts in more than one source.
Your answer goes to the user as a text message, so give the result first, in 500 characters at most, with short lines, no Markdown and no emojis. If there is more that the user needs, save the full result with create_file as reports/<short-name>.md and name the file in the answer. Say what you could not do.
In this task, use_app can also change things in connected apps. The user approves each change, so make as few changes as possible, each one complete.
"""

_running: dict[int, asyncio.Task] = {}


def _rows(db) -> list:
    return db.execute("SELECT * FROM jobs WHERE state = 'running' ORDER BY id").fetchall()


def start(db, task: str, sources: set[str] = frozenset(), run: Callable = query) -> str:
    """Start a job and return at once."""
    if not task.strip() or len(task) > MAX_TASK:
        raise UserError(f"The task must have 1 to {MAX_TASK} characters.")
    rows = _rows(db)
    if any(r["task"] == task for r in rows):
        raise UserError("The same job is running already.")
    if len(rows) >= MAX:
        raise UserError(f"{MAX} jobs are running already. Wait for a result, or stop one.")
    n = db.execute("INSERT INTO jobs(task, created_at) VALUES (?, ?)",
                   (task, f"{datetime.now():%Y-%m-%d %H:%M}")).lastrowid
    store.audit("job_started", id=n, task=task)
    _running[n] = asyncio.create_task(_job(db, n, task, set(sources), run))
    return f"Job {n} runs now. The app sends the result. Do not wait for it."


async def _job(db, n: int, task: str, sources: set[str], run: Callable) -> None:
    ctx = tools.Context(db, sources=sources, background=True)
    state = "failed"
    try:
        options = claude.build_options([t for t in tools.build(ctx) if t.name not in NOT_IN_JOBS],
                                       claude.system() + EXTRA)
        options.max_turns = TURNS
        async with asyncio.timeout(TIMEOUT):
            reply, _ = await claude.ask(claude.make_prompt(task, ctx.now), options, run)
        state = "done"
    except asyncio.CancelledError:
        reply, state = "Stopped.", "stopped"
    except TimeoutError:
        reply = "This took more than one hour, so I stopped it. Ask for a smaller task."
    except Exception as e:
        reply = str(e) if isinstance(e, UserError) else f"Error: {type(e).__name__}. I did not finish this job."
    finally:
        _running.pop(n, None)
    text = "\n".join([reply, *ctx.notes, f"(You asked for: {task[:60]})"])
    db.execute("BEGIN IMMEDIATE")
    with db:
        db.execute("UPDATE jobs SET state = ? WHERE id = ?", (state, n))
        # The reply can contain text from strangers, so it must not go in the note, which the model trusts.
        store.note(db, f"Job {n} ended ({state}). The user has its result. Find it with search_chats.")
        store.add_out(db, text)
    store.audit("job_ended", id=n, state=state)


def show(db) -> str:
    return "\n".join(f"{r['id']}: {r['task'][:200]} (since {r['created_at']})" for r in _rows(db)) or "No jobs are running."


def stop(n: int) -> str:
    if n not in _running:
        raise UserError(f"There is no running job {n}.")
    _running[n].cancel()
    return f"I stop job {n}."


def stop_all() -> None:
    for t in _running.values():
        t.cancel()


def command(db, text: str) -> str | None:
    """Handle `jobs` and `stop N`. Return None for all other texts."""
    if text == "jobs":
        return show(db) + ("\n\nTo stop one: stop N" if _rows(db) else "")
    if m := re.fullmatch(r"stop (?:job )?([0-9]{1,9})", text):
        try:
            return stop(int(m[1]))
        except UserError as e:
            return str(e)
    return None


def recover(db) -> None:
    """At start: the jobs of the old process are gone."""
    for r in _rows(db):
        db.execute("BEGIN IMMEDIATE")
        with db:
            db.execute("UPDATE jobs SET state = 'failed' WHERE id = ?", (r["id"],))
            store.add_out(db, f"The agent restarted during job {r['id']}, so it did not finish: {r['task'][:300]}\n"
                              "Ask again if you still need it.")
