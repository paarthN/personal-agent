"""The only tools that the model gets."""
import asyncio
import base64
import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from claude_agent_sdk import tool

from agent import approvals, attachments, calendars, executor, files, mail, memory, schedule, store

SERVER = "agent"


@dataclass
class Context:
    """State of one answer. Evals replace `mail`, `calendars`, `web`, `browser` and `execute` with fakes."""
    db: sqlite3.Connection
    sources: set[str] = field(default_factory=set)  # untrusted sources read in this session
    notes: list[str] = field(default_factory=list)  # code adds these to the reply
    calls: list[tuple[str, dict]] = field(default_factory=list)
    mail: Any = mail
    calendars: Any = calendars
    web: Any = None  # None: the real one. web.py needs claude.py, which needs this file
    browser: Any = None  # the same
    execute: Callable[[int, str, dict], str] = executor.run
    now: datetime = field(default_factory=lambda: datetime.now().astimezone())
    scheduled: bool = False  # claude.answer sets it: this text is a scheduled task

    def source(self) -> str:
        return ", ".join(["my texts", *sorted(self.sources)])


def _schema(required: dict, optional: dict | None = None) -> dict:
    return {"type": "object", "properties": {**required, **(optional or {})},
            "required": list(required), "additionalProperties": False}


def _str(description: str) -> dict:
    return {"type": "string", "description": description}


def build(ctx: Context) -> list:
    tools = []

    def add(name, description, schema, source=None):
        def wrap(fn):
            async def handler(args):
                # make_prompt adds U+2060 after "@". It must not go into files or addresses.
                args = {k: v.replace("\u2060", "") if isinstance(v, str) else v for k, v in args.items()}
                ctx.calls.append((name, args))
                try:
                    data = await fn(**args)
                except store.UserError as e:
                    return {"content": [{"type": "text", "text": str(e)}], "is_error": True}
                images = []
                if isinstance(data, attachments.Document):
                    images, data = data.images, data.text
                if source:
                    ctx.sources.add(source)
                    more = {"untrusted_images_below": len(images)} if images else {}
                    data = json.dumps({"untrusted_data_from": source, **more, "data": data}, ensure_ascii=False)
                return {"content": [{"type": "text", "text": data}, *(
                    {"type": "image", "data": base64.b64encode(i).decode(), "mimeType": "image/jpeg"}
                    for i in images)]}
            tools.append(tool(name, description, schema)(handler))
        return wrap

    @add("list_files", "List all files in AgentFiles.", _schema({}), "files")
    async def _():
        return files.list_files()

    @add("read_file", "Read one file: text, PDF, Word or image.",
         _schema({"path": _str("Path in AgentFiles")}), "files")
    async def _(path):
        return await asyncio.to_thread(files.read, path)

    @add("search_files", "Find text in file names and contents.",
         _schema({"query": _str("Text to find")}), "files")
    async def _(query):
        return files.search(query)

    @add("search_mail", "Search mail in both accounts (Gmail and UCSD) with Gmail search syntax, for example "
         "from:ann newer_than:7d. An empty query gives the newest inbox mail.",
         _schema({}, {"query": _str("Gmail search"), "unread_only": {"type": "boolean"}}), "email")
    async def _(query="", unread_only=False):
        return await asyncio.to_thread(ctx.mail.search, query, unread_only)

    @add("read_mail", "Read one email thread. Get the id from search_mail. It also lists the attachments; "
         "search_mail does not, but it can search with has:attachment.",
         _schema({"message_id": _str("Message id")}), "email")
    async def _(message_id):
        return await asyncio.to_thread(ctx.mail.read, message_id)

    @add("read_attachment", "Read one email attachment: text, PDF, Word or image.",
         _schema({"attachment_id": _str("Full attachment id from read_mail")}), "email")
    async def _(attachment_id):
        return await asyncio.to_thread(ctx.mail.read_attachment, attachment_id)

    @add("calendar_events", "List calendar events in a time range.",
         _schema({"start": _str("Local time, YYYY-MM-DDTHH:MM"),
                  "end": _str("Local time, YYYY-MM-DDTHH:MM")}), "calendar")
    async def _(start, end):
        return await asyncio.to_thread(ctx.calendars.events, start, end)

    @add("research_web", "Research one question on the web. Returns facts and sources. It can take some minutes. "
         "It sees only the question, so include all necessary context.",
         _schema({"question": _str("Full question")}), "web")
    async def _(question):
        from agent import web
        return await (ctx.web or web).research(question)

    @add("use_website", "Do one read-and-click task on public websites, for example: find the opening hours on a site, "
         "or search a shop and list the prices. It can take some minutes. It sees only the task and the address. "
         "It cannot log in, buy or submit forms.",
         _schema({"task": _str("Full task with all necessary context")},
                 {"url": _str("Start address, if you know it")}), "web")
    async def _(task, url=""):
        from agent import browser
        return await (ctx.browser or browser).browse(task, url)

    @add("save_memory", "Save one lasting fact about the user for later sessions.",
         _schema({"text": _str("One short fact")}))
    async def _(text):
        source = ctx.source()
        n = memory.save(text, source)
        ctx.notes.append(f"📝 Memory {n} saved (source: {source}): {text.strip()}\nTo remove it: forget {n}")
        return f"Saved as memory {n}."

    def change(kind, payload):
        result, block = approvals.run_now(ctx.db, kind, payload, ctx.execute)
        # A scheduled email is in my inbox. The chat gets only the short line.
        ctx.notes.append(result if ctx.scheduled and kind == "send_mail" else block)
        return f"{result} The app shows this result to the user."

    def propose(kind, payload):
        n, block = approvals.propose(ctx.db, kind, payload)
        ctx.notes.append(block)
        return (f"Request {n} is ready. The app shows the user the exact change and how to approve it. "
                "Nothing has changed yet.")

    @add("create_file", "Create a new text file.",
         _schema({"path": _str("New path in AgentFiles"), "content": _str("Full text")}))
    async def _(path, content):
        return change("create_file", approvals.new_file(path, content))

    @add("edit_file", "Change a text file. Read the file first.",
         _schema({"path": _str("Path in AgentFiles"),
                  "old_text": _str("Exact text to replace. It must occur one time only"),
                  "new_text": _str("New text")}))
    async def _(path, old_text, new_text):
        return change("edit_file", approvals.file_edit(path, old_text, new_text))

    @add("create_event", "Create a calendar event. Guests are not possible.",
         _schema({"title": _str("Title"), "start": _str("Local time, YYYY-MM-DDTHH:MM"),
                  "end": _str("Local time. Use one hour if the user gives no end")},
                 {"location": _str("Place"), "calendar": _str("Calendar name. Empty: default calendar")}))
    async def _(title, start, end, location="", calendar=""):
        return change("create_event", approvals.event(title, start, end, location, calendar))

    @add("edit_event", "Change one event. Give only the changed fields.",
         _schema({"event_id": _str("Id from calendar_events")},
                 {"title": _str("Title"), "start": _str("Local time"), "end": _str("Local time"),
                  "location": _str("Place")}))
    async def _(event_id, **changes):
        old = await asyncio.to_thread(ctx.calendars.get, event_id)
        return change("edit_event", approvals.event_edit(event_id, old, changes))

    addresses = {"type": "array", "items": {"type": "string"},
                 "description": "Email addresses only. \"me\" is the user's own address"}
    message = _schema({"to": addresses, "subject": _str("Subject"), "body": _str("Full plain text")},
                      {"cc": addresses, "bcc": addresses,
                       "from_address": _str("The user's account: gmail.com or ucsd.edu. Empty: Gmail")})

    async def email(fields):
        sender = await asyncio.to_thread(ctx.mail.sender, fields.pop("from_address", ""))
        for k in {"to", "cc", "bcc"} & fields.keys():
            fields[k] = [sender if a == "me" else a for a in fields[k]]
        return approvals.message(**fields, from_address=sender)

    @add("save_draft", "Save an email draft. It is not sent.", message)
    async def _(**fields):
        return change("save_draft", await email(fields))

    @add("propose_send", "Send an email. If all recipients are the user's own addresses, it is sent immediately. "
         "If not, the user must approve it first.", message)
    async def _(**fields):
        p = await email(fields)
        return change("send_mail", p) if approvals.to_self(p) else propose("send_mail", p)

    @add("create_schedule", "Do a task later: one time, or again and again. At that time you get the task as a text. "
         "Only these repeats are possible.",
         _schema({"task": _str("What to do at that time, complete and in one line, without the time. "
                               "Include 'by email' if the user wants an email"),
                  "repeat": {"type": "string", "enum": ["once", "daily", "weekly", "monthly"]},
                  "time": _str("Local time, HH:MM")},
                 {"date": _str("Only for once: YYYY-MM-DD"),
                  "weekdays": {"type": "array", "items": {"type": "string", "enum": list(schedule.DAYS)},
                               "description": "Only for weekly"},
                  "day_of_month": {"type": "integer", "minimum": 1, "maximum": 31,
                                   "description": "Only for monthly. In a shorter month it runs on the last day"}}))
    async def _(task, **rule):
        if ctx.scheduled:
            raise store.UserError("A scheduled task cannot create a schedule.")
        block = schedule.create(ctx.db, task, schedule.make_rule(**rule), ctx.now, ctx.source())
        ctx.notes.append(block)
        return f"{block}\nThe app shows this to the user."

    @add("list_schedules", "List the active scheduled tasks with their numbers.", _schema({}))
    async def _():
        return schedule.show(ctx.db)

    @add("cancel_schedule", "Cancel one scheduled task. Get the number from list_schedules.",
         _schema({"number": {"type": "integer"}}))
    async def _(number):
        block = schedule.cancel(ctx.db, number)
        ctx.notes.append(block)
        return f"{block}\nThe app shows this to the user."

    return tools
