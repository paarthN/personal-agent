"""An invitation file for an email. EventKit cannot add guests to an event, so the guests get this file."""
import uuid
from datetime import UTC, datetime

from agent import files
from agent.calendars import when


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _fold(line: str) -> str:
    """RFC 5545: 75 bytes at most in one line. The next part starts with a space."""
    out, size = "", 0
    for c in line:
        n = len(c.encode())
        if size + n > 74:
            out, size = out + "\r\n ", 1
        out, size = out + c, size + n
    return out


def ics(event: dict, organizer: str, guests: list[str]) -> str:
    def utc(t):
        return f"{t.astimezone(UTC):%Y%m%dT%H%M%SZ}"
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//personal-agent//EN", "METHOD:REQUEST", "BEGIN:VEVENT",
             f"UID:{uuid.uuid4()}", f"DTSTAMP:{utc(datetime.now(UTC))}", f"DTSTART:{utc(when(event['start']))}",
             f"DTEND:{utc(when(event['end']))}", f"SUMMARY:{_escape(event['title'])}",
             *([f"LOCATION:{_escape(event['location'])}"] if event["location"] else []),
             f"ORGANIZER:mailto:{organizer}",
             *(f"ATTENDEE;PARTSTAT=NEEDS-ACTION;RSVP=TRUE:mailto:{g}" for g in guests),
             "END:VEVENT", "END:VCALENDAR", ""]
    return "\r\n".join(map(_fold, lines))


def write(event: dict, organizer: str, guests: list[str]) -> str:
    """Save the file in AgentFiles/invites. Return its path."""
    folder = files.root() / "invites"
    folder.mkdir(exist_ok=True)
    path = folder / f"invite-{when(event['start']):%Y-%m-%d-%H%M}-{uuid.uuid4().hex[:6]}.ics"
    path.write_text(ics(event, organizer, guests), encoding="utf-8", newline="")
    return str(path.relative_to(files.root()))


def body(event: dict, message: str) -> str:
    place = f"\nWhere: {event['location']}" if event["location"] else ""
    return (f"{message.strip()}\n\nWhat: {event['title']}\nWhen: {when(event['start']):%A, %B %-d, %Y, %H:%M} "
            f"to {when(event['end']):%H:%M %Z}{place}\n\nOpen the attached file to add it to your calendar.")
