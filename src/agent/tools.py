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

from agent import (approvals, attachments, calendars, canvas, contacts, executor, files, invite, mail, maps, memory, messages,
                   people, plan, schedule, store, todo, triggers)

SERVER = "agent"
CHAT_LIMIT = 90  # seconds for one web tool in the chat. Longer work must not block the next text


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
    contacts: Any = contacts
    maps: Any = maps
    jobs: Any = None  # the same
    apps: Any = None  # the same
    messages: Any = messages
    canvas: Any = canvas
    execute: Callable[[int, str, dict], str] = executor.run
    now: datetime = field(default_factory=lambda: datetime.now().astimezone())
    scheduled: bool = False  # claude.answer sets it: this text is a scheduled task
    background: bool = False  # jobs.py sets it: there is no chat that waits

    def source(self) -> str:
        return ", ".join(["my texts", *sorted(self.sources)])


def _schema(required: dict, optional: dict | None = None) -> dict:
    return {"type": "object", "properties": {**required, **(optional or {})},
            "required": list(required), "additionalProperties": False}


def _str(description: str) -> dict:
    return {"type": "string", "description": description}


def build(ctx: Context) -> list:
    tools = []

    async def quick(work):
        if ctx.background:
            return await work
        try:
            async with asyncio.timeout(CHAT_LIMIT):
                return await work
        except TimeoutError:
            raise store.UserError("This takes too long for the chat. Give the full task to start_job.")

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

    @add("search_mail", "Search mail in all connected accounts with Gmail search syntax, for example "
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
        return await quick((ctx.web or web).research(question))

    @add("use_website", "Do one read-and-click task on public websites, for example: find the opening hours on a site, "
         "or search a shop and list the prices. It can take some minutes. It sees only the task and the address. "
         "It cannot log in, buy or submit forms.",
         _schema({"task": _str("Full task with all necessary context")},
                 {"url": _str("Start address, if you know it")}), "web")
    async def _(task, url=""):
        from agent import browser
        return await quick((ctx.browser or browser).browse(task, url))

    @add("do_on_website", "Start a task on a website that can fill in and send forms, for example book a table, order, "
         "sign up for an event or cancel a booking. It uses the sites where the user signed in. The user approves each "
         "submit. It returns at once; the app sends the result later. It sees only the task and the address.",
         _schema({"task": _str("Full task with all facts that the site can ask for, and limits such as a maximum price")},
                 {"url": _str("Start address, if you know it")}))
    async def _(task, url=""):
        from agent import browser
        return await (ctx.browser or browser).start(ctx.db, task, url)

    @add("recent_texts", "The user's newest chats with other people (iMessage, SMS, WhatsApp), or the chats with one person. "
         "Gives the chat_id and the last message of each.",
         _schema({}, {"name": _str("Name or a part of it. Empty: all chats")}), "texts")
    async def _(name=""):
        return await asyncio.to_thread(ctx.messages.chats, name)

    @add("read_texts", "Read the newest messages of one chat with another person.",
         _schema({"chat_id": _str("From recent_texts")}), "texts")
    async def _(chat_id):
        return await asyncio.to_thread(ctx.messages.read, chat_id)

    @add("search_texts", "Find words in the user's chats with other people, one year back.",
         _schema({"query": _str("All words must be in the message or the name")}), "texts")
    async def _(query):
        return await asyncio.to_thread(ctx.messages.search, query)

    @add("unanswered_texts", "People who wrote last and wait for an answer from the user.", _schema({}), "texts")
    async def _():
        return await asyncio.to_thread(ctx.messages.waiting, ctx.now.timestamp())

    @add("propose_text", "Send a text message (iMessage, SMS or WhatsApp) to another person. The user must approve it first.",
         _schema({"to": _str("chat_id from recent_texts, or a phone number from find_contact"),
                  "text": _str("Full text, in the style of the user, without a signature")}))
    async def _(to, text):
        return propose("send_text", approvals.text_message(await asyncio.to_thread(ctx.messages.target, to), text))

    @add("about_person", "All that is known about one person: contact, birthday, memories, last mail, last texts, next events "
         "and open to-dos.", _schema({"name": _str("Name")}), "people")
    async def _(name):
        return await people.card(ctx, name)

    @add("canvas", "The user's university courses in Canvas: assignments with deadlines, announcements or grades.",
         _schema({"what": {"type": "string", "enum": ["assignments", "announcements", "grades"]}},
                 {"days": {"type": "integer", "description": "For assignments: days ahead, 14 if empty"}}), "canvas")
    async def _(what, days=14):
        if what == "assignments":
            return await asyncio.to_thread(ctx.canvas.assignments, ctx.now, days)
        return await asyncio.to_thread(*((ctx.canvas.announcements, ctx.now) if what == "announcements" else (ctx.canvas.grades,)))

    @add("use_app", "Do one task in the apps that the user connected to Claude: Google Drive, Docs and Sheets, and others such "
         "as Notion or Slack. "
         + ("It can also change things; the user approves each change." if ctx.background else
            "Here it can only find and read. To change something in an app, give the full task to start_job.")
         + " It sees only the task.", _schema({"task": _str("Full task with all necessary context")}), "apps")
    async def _(task):
        from agent import apps
        return await quick((ctx.apps or apps).use(ctx.db, task, ctx.background))

    @add("start_job", "Start long work in the background, for example research with many sources, a comparison, or a "
         "summary of many emails. It returns at once; the app sends the result later. It sees only the task.",
         _schema({"task": _str("Full task with all necessary facts, and what the result must contain")}))
    async def _(task):
        from agent import jobs
        return (ctx.jobs or jobs).start(ctx.db, task, ctx.sources)

    @add("list_jobs", "List the background jobs that run now.", _schema({}))
    async def _():
        from agent import jobs
        return (ctx.jobs or jobs).show(ctx.db)

    @add("stop_job", "Stop one background job.", _schema({"number": {"type": "integer"}}))
    async def _(number):
        from agent import jobs
        return (ctx.jobs or jobs).stop(number)

    @add("find_contact", "Find a person in the user's Contacts: email addresses, phone numbers and addresses.",
         _schema({"name": _str("Name or a part of it")}), "contacts")
    async def _(name):
        return await asyncio.to_thread(ctx.contacts.find, name)

    mode = {"type": "string", "enum": list(maps.MODES)}

    @add("travel_time", "Travel time and distance for a trip that starts now, from Apple Maps.",
         _schema({"destination": _str("Address, or name of the place with its city")},
                 {"origin": _str("Address. Empty: the user's home"), "mode": mode}), "maps")
    async def _(destination, origin="", mode=""):
        origin = origin or store.get_setting(ctx.db, "home")
        if not origin:
            raise store.UserError("No home address is set. Ask the user for it, then use set_home.")
        return await asyncio.to_thread(ctx.maps.travel, origin, destination,
                                       mode or store.get_setting(ctx.db, "travel_mode", "drive"))

    @add("set_home", "Save the user's home address and usual way to travel. The app uses them to say when to leave "
         "for events. Only if the user gives them.", _schema({"address": _str("Full address")}, {"mode": mode}))
    async def _(address, mode="drive"):
        store.set_setting(ctx.db, "home", approvals._clean("address", address.strip(), one_line=True))
        store.set_setting(ctx.db, "travel_mode", mode)
        ctx.notes.append(f"Home: {address.strip()} ({mode})")
        return "Saved. The app shows this to the user."

    due = _str("Deadline in local time: YYYY-MM-DDTHH:MM, or YYYY-MM-DD if the user gives no time")
    minutes = {"type": "integer", "minimum": 5, "maximum": plan.MAX_MINUTES, "description": "Estimate of the work"}
    remind = _str("First reminder, local time, YYYY-MM-DDTHH:MM. Empty with a due time: the app selects one")

    @add("add_todo", "Add one thing that the user must do. With a time, the app reminds the user until it is done.",
         _schema({"text": _str("What to do, short, without the time")}, {"due": due, "remind_at": remind, "minutes": minutes}))
    async def _(text, due="", remind_at="", minutes=0):
        block = todo.create(ctx.db, text, ctx.now, ctx.source(), due, remind_at, minutes)
        ctx.notes.append(block)
        return f"{block}\nThe app shows this to the user."

    @add("list_todos", "List the open to-dos with their numbers.", _schema({}), "to-do list")
    async def _():
        return todo.show(ctx.db)

    @add("free_time", "The free times of one day between events and planned to-dos.",
         _schema({"date": _str("YYYY-MM-DD")}))
    async def _(date):
        return json.dumps(await plan.gaps(ctx.db, date, ctx.now, ctx.calendars), ensure_ascii=False)

    @add("plan_todos", "Put open to-dos at times in the day plan, move them, or take them out. The times must be free.",
         _schema({"items": {"type": "array", "items": _schema(
             {"number": {"type": "integer", "description": "Number of the to-do"},
              "start": _str("Local time, YYYY-MM-DDTHH:MM. Empty: take it out of the plan")}, {"minutes": minutes})}}))
    async def _(items):
        block = await plan.put(ctx.db, items, ctx.now, ctx.calendars)
        ctx.notes.append(block)
        return f"{block}\nThe app shows this to the user."

    @add("change_todo", "Change the text or the times of one open to-do.",
         _schema({"number": {"type": "integer"}}, {"text": _str("New text"), "due": due, "remind_at": remind}))
    async def _(number, **changes):
        block = todo.update(ctx.db, number, ctx.now, **changes)
        ctx.notes.append(block)
        return f"{block}\nThe app shows this to the user."

    @add("close_todo", "Close one to-do: done, or dropped if it is no longer necessary.",
         _schema({"number": {"type": "integer"}, "state": {"type": "string", "enum": ["done", "dropped"]}}))
    async def _(number, state):
        block = todo.close(ctx.db, number, state)
        ctx.notes.append(block)
        return f"{block}\nThe app shows this to the user."

    @add("search_chats", "Search all old chats with the user, and messages that the app sent, such as reminders, mail "
         "alerts and website results.",
         _schema({"query": _str("One or more words")}, {"days": {"type": "integer", "description": "Only the last N days"}}),
         "old chats")
    async def _(query, days=0):
        return memory.search_chats(ctx.db, query, days)

    @add("search_memory", "Search all saved memories, also those that do not fit in the instructions.",
         _schema({"query": _str("One or more words")}), "memory")
    async def _(query):
        return memory.search(query)

    @add("save_memory", "Save one lasting fact about the user for later sessions.",
         _schema({"text": _str("One short fact"), "kind": {"type": "string", "enum": list(memory.KINDS)}},
                 {"replaces": {"type": "integer", "description": "Number of the old memory that this one corrects"}}))
    async def _(text, kind="fact", replaces=0):
        source = ctx.source()
        n = memory.save(text, source, kind)
        if replaces and memory.forget(replaces):
            ctx.notes.append(f"Memory {replaces} is replaced.")
        ctx.notes.append(f"Saved: {text.strip()}{'' if source == 'my texts' else f' (source: {source})'} (undo: forget {n})")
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

    @add("create_event", "Create a calendar event for the user only. Use invite_guests for an event with other people.",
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
                       "attachments": {"type": "array", "items": {"type": "string"},
                                       "description": "Paths of files in AgentFiles"},
                       "from_address": _str("The user's account to send from, as an address or its domain. Empty: the default account")})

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

    @add("invite_guests", "Create an event in the user's calendar and email an invitation to the guests. The user must "
         "approve the email first. Answers of guests come by email; the event does not show them.",
         _schema({"title": _str("Title"), "start": _str("Local time, YYYY-MM-DDTHH:MM"),
                  "end": _str("Local time. Use one hour if the user gives no end"), "guests": addresses,
                  "message": _str("Short text for the email")}, {"location": _str("Place")}))
    async def _(title, start, end, guests, message, location=""):
        event = approvals.event(title, start, end, location)
        fields = {"to": guests, "subject": f"Invitation: {title}", "body": invite.body(event, message)}
        checked = await email(dict(fields))  # check the addresses before anything changes
        fields["attachments"] = [invite.write(event, checked["from"], checked["to"])]
        payload = await email(fields)
        made = change("create_event", event)
        if not made.startswith("Done"):
            return f"{made}\nNo invitation is ready."
        return f"{made}\n{propose('send_mail', payload)}"

    @add("add_watch", "Text the user immediately, day or night, when a certain email or text message arrives. It works until "
         "it is removed.",
         _schema({"what": _str("What must arrive, complete and clear for a reader who does not see this chat: who, what counts, "
                               "and what does not count"),
                  "label": _str("Name for the user, 2 to 6 words, for example: replies to your emails"),
                  "sources": {"type": "array", "items": {"type": "string", "enum": list(triggers.SOURCES)},
                              "description": "Both, if the user does not say where"},
                  "once": {"type": "boolean", "description": "true only for one awaited thing, such as one answer from one person"}}))
    async def _(what, label, sources, once):
        block = triggers.create(ctx.db, what, sources, once, ctx.source(), label)
        ctx.notes.append(block)
        return f"{block}\nThe app shows this to the user."

    @add("list_watches", "List the active watches with their numbers.", _schema({}))
    async def _():
        return triggers.show(ctx.db)

    @add("remove_watch", "Stop one watch.", _schema({"number": {"type": "integer"}}))
    async def _(number):
        block = triggers.remove(ctx.db, number)
        ctx.notes.append(block)
        return f"{block}\nThe app shows this to the user."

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
