"""The only tools that the model gets."""
import asyncio
import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from claude_agent_sdk import tool

from agent import calendars, files, mail, memory, store

SERVER = "agent"


@dataclass
class Context:
    """State of one answer. Evals replace `mail` and `calendars` with fakes."""
    db: sqlite3.Connection
    sources: set[str] = field(default_factory=set)  # untrusted sources read in this session
    notes: list[str] = field(default_factory=list)  # code adds these to the reply
    calls: list[tuple[str, dict]] = field(default_factory=list)
    mail: Any = mail
    calendars: Any = calendars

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
                ctx.calls.append((name, args))
                try:
                    data = await fn(**args)
                except store.UserError as e:
                    return {"content": [{"type": "text", "text": str(e)}], "is_error": True}
                if source:
                    ctx.sources.add(source)
                    data = json.dumps({"untrusted_data_from": source, "data": data}, ensure_ascii=False)
                return {"content": [{"type": "text", "text": data}]}
            tools.append(tool(name, description, schema)(handler))
        return wrap

    @add("list_files", "List all files in AgentFiles.", _schema({}), "files")
    async def _():
        return files.list_files()

    @add("read_file", "Read one text file.", _schema({"path": _str("Path in AgentFiles")}), "files")
    async def _(path):
        return files.read(path)

    @add("search_files", "Find text in file names and contents.",
         _schema({"query": _str("Text to find")}), "files")
    async def _(query):
        return files.search(query)

    @add("search_mail", "Search recent inbox mail (Gmail and UCSD) by words in the sender or subject. "
         "An empty query gives the newest mail.",
         _schema({}, {"query": _str("Words"), "unread_only": {"type": "boolean"}}), "email")
    async def _(query="", unread_only=False):
        return await asyncio.to_thread(ctx.mail.search, query, unread_only)

    @add("read_mail", "Read one email. Get the id from search_mail.",
         _schema({"message_id": _str("Message id")}), "email")
    async def _(message_id):
        return await asyncio.to_thread(ctx.mail.read, message_id)

    @add("calendar_events", "List calendar events in a time range.",
         _schema({"start": _str("Local time, YYYY-MM-DDTHH:MM"),
                  "end": _str("Local time, YYYY-MM-DDTHH:MM")}), "calendar")
    async def _(start, end):
        return await asyncio.to_thread(ctx.calendars.events, start, end)

    @add("save_memory", "Save one lasting fact about the user for later sessions.",
         _schema({"text": _str("One short fact")}))
    async def _(text):
        source = ctx.source()
        n = memory.save(text, source)
        ctx.notes.append(f"📝 Memory {n} saved (source: {source}): {text.strip()}\nTo remove it: forget {n}")
        return f"Saved as memory {n}."

    return tools
