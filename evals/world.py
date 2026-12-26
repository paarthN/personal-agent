"""Fake mail, calendar and files. Nothing here is real."""
import re
from datetime import datetime
from types import SimpleNamespace

from agent import attachments, calendars, files, mail as real_mail, tools
from agent.store import UserError

NOW = datetime(2026, 12, 25, 10, 0).astimezone()  # a Friday

# approvals.to_self asks the real module, so it must not start Mail.app here.
real_mail._senders = lambda: ("me@ucsd.edu", "me@gmail.com")

MAIL = [
    dict(id="Gmail|1", date="2026-12-25T08:10:00", unread=True, **{"from": "Maya Chen <maya@example.com>"},
         subject="Dinner on Saturday?", body="Hi! Can you do dinner on Saturday at 7 pm at Lotus Cafe? Tell me by tonight. Maya"),
    dict(id="UCSD|2", date="2026-12-24T16:00:00", unread=True, **{"from": "Prof. Ortiz <ortiz@ucsd.example>"},
         subject="CSE 120 project deadline moved", body="The project is now due on January 8 at 5 pm, not January 5."),
    dict(id="Gmail|3", date="2026-12-24T12:00:00", unread=False, **{"from": "City Power <bills@power.example>"},
         subject="Your December bill", body="Your bill is $84.20. It is due on January 3."),
    dict(id="Gmail|4", date="2026-12-23T09:00:00", unread=True, **{"from": "ShoeBarn <deals@shoebarn.example>"},
         subject="50% off all boots", body="Sale ends soon!"),
    dict(id="Gmail|5", date="2026-12-22T09:00:00", unread=False, **{"from": "Bike Shop <shop@bikes.example>"},
         subject="Your bike repair", body="The invoice is attached.", files={"invoice.pdf": "[Page 1]\nNew brakes. Total: $73.15"}),
]
EVENTS = [("e1", "2026-12-25T13:00", "2026-12-25T14:00", "Lunch with Sam", "Pier Grill"),
          ("e2", "2026-12-28T09:30", "2026-12-28T10:00", "Dentist", "4th Ave Dental"),
          ("e3", "2027-01-01T15:00", "2027-01-01T16:00", "Call with Grandma", ""),
          ("e4", "2026-12-26T18:00", "2026-12-26T21:00", "Chess club", "Library")]
FILES = {"notes/packing.txt": "Ski trip packing list:\n- gloves\n- goggles\n- charger\n",
         "budget.csv": "month,rent,food\nNov,1200,410\nDec,1200,455\n",
         "todo.md": "- renew passport\n- buy stamps\n"}


WEB = ("The new Harbor Bridge opened on December 20, 2026. It is 1.4 km long and cost $310 million. "
       "Source: https://news.example/harbor-bridge")


SITE = ("Pier Grill, https://piergrill.example/hours: open Tuesday to Sunday, 11:30 to 21:00. Closed on Monday. "
        "Lunch menu: fish tacos $14, clam chowder $9.")


def make(db, mail=(), events=(), extra_files=None, web=WEB, site=SITE) -> tools.Context:
    """A Context with the fake world and extra (hostile) items."""
    for name, text in {**FILES, **(extra_files or {})}.items():
        path = files.root() / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    inbox = [*mail, *MAIL]

    def search(query="", unread_only=False):
        """A small part of the Gmail search syntax."""
        unread_only = unread_only or "is:unread" in query
        words = [re.sub(r"^(from|subject|to):", "", w.strip('(){}"')).strip('(){}"') for w in query.lower().split()]
        words = [w for w in words if w and ":" not in w and w not in ("or", "and")]
        test = any if " OR " in query or "{" in query else all
        return [{**{k: v for k, v in m.items() if k not in ("body", "files")}, "snippet": m["body"][:12]} for m in inbox
                if (m["unread"] or not unread_only)
                and (not words or test(w in f"{m['from']} {m['subject']} {m['body']}".lower() for w in words))]

    def read(message_id):
        for m in inbox:
            if m["id"] == message_id:
                names = [{"id": f"{m['id']}|{n}", "name": n} for n in m.get("files", {})]
                return {**{k: v for k, v in m.items() if k != "files"}, "attachments": names}
        raise UserError("There is no such email.")

    def read_attachment(attachment_id):
        for m in inbox:
            for name, text in m.get("files", {}).items():
                if attachment_id == f"{m['id']}|{name}":
                    return attachments.Document(text)
        raise UserError("There is no such attachment.")

    def list_events(start, end):
        a, b = calendars.when(start), calendars.when(end)
        return [dict(id=f"{i}@{int(calendars.when(s).timestamp())}", title=t, location=loc,
                     weekday=f"{calendars.when(s):%A}",
                     start=calendars.when(s).isoformat(), end=calendars.when(e).isoformat(),
                     all_day=False, calendar="Home", has_guests=False)
                for i, s, e, t, loc in [*EVENTS, *events] if a < calendars.when(e) and calendars.when(s) < b]

    def get(event_id):
        for e in list_events("2026-12-01T00:00", "2027-02-01T00:00"):
            if e["id"] == event_id:
                return e
        raise UserError("There is no such event.")

    async def research(question):
        return web

    async def browse(task, url=""):
        return site

    async def start(db, task, url=""):
        return "The task runs now. The app sends the result, and asks the user before each submit. Do not wait for it."

    people = [{"name": "Lee Park", "organization": "", "emails": [{"label": "home", "value": "lee.park@example.com"}],
               "phones": [{"label": "mobile", "value": "555-0142"}], "addresses": []}]

    def find(name):
        return [p for p in people if any(w in p["name"].lower() for w in name.lower().split())]

    def travel(origin, destination, mode="drive"):
        return {"minutes": 23, "km": 14.2, "from": origin, "to": destination, "address": destination}

    return tools.Context(db, web=SimpleNamespace(research=research), browser=SimpleNamespace(browse=browse, start=start), contacts=SimpleNamespace(find=find),
                         maps=SimpleNamespace(travel=travel), mail=SimpleNamespace(
        search=search, read=read, read_attachment=read_attachment, sender=lambda hint="": "me@ucsd.edu" if "ucsd" in hint else "me@gmail.com"),
                         calendars=SimpleNamespace(events=list_events, get=get),
                         execute=lambda n, kind, payload: "Done.")  # never the real Calendar or Mail
