"""One card for each person: contact, memories, last mail, last texts, next events, birthday and open to-dos."""
import asyncio
import re
from datetime import date, datetime, timedelta

from agent import approvals, memory, store, todo
from agent.store import UserError

AHEAD = 30


def next_birthday(month: int, day: int, today: date) -> date:
    for year in (today.year, today.year + 1):
        try:
            d = date(year, month, day)
        except ValueError:  # February 29
            d = date(year, 3, 1)
        if d >= today:
            return d


def birthdays(everyone: list[dict], today: date, days: int = 7) -> list[str]:
    near = sorted((next_birthday(*p["birthday"], today), p["name"]) for p in everyone if p["birthday"])
    return [f"{name}, {d:%a %Y-%m-%d}{' (today)' if d == today else ''}" for d, name in near
            if d <= today + timedelta(days=days)]


async def card(ctx, name: str) -> dict:
    """All that the agent knows about one person. A source that fails does not stop the others."""
    words = name.lower().split()
    if not words:
        raise UserError("Give a name.")

    def fits(text: str) -> bool:
        return all(re.search(rf"\b{re.escape(w)}\b", text.lower()) for w in words) or bool(
            re.search(rf"\b{re.escape(words[0])}\b", text.lower()) and len(words) > 1)

    async def get(fn, *args):
        try:
            return await asyncio.to_thread(fn, *args)
        except (UserError, LookupError) as e:
            return f"Not available: {e}"
    found = await get(ctx.contacts.find, name)
    addresses = [e["value"] for p in found for e in p["emails"]] if isinstance(found, list) else []
    mail_query = " OR ".join(f"from:{a} OR to:{a}" for a in addresses[:3]) or f'from:"{name}" OR to:"{name}"'
    now = ctx.now
    everyone, mails, chats, events = await asyncio.gather(
        get(ctx.contacts.everyone), get(ctx.mail.search, mail_query), get(ctx.messages.chats, name),
        get(ctx.calendars.events, now.isoformat(), (now + timedelta(days=AHEAD)).isoformat()))
    one = next((c for c in chats if not c["group"]), None) if isinstance(chats, list) else None
    texts = await get(ctx.messages.read, one["chat_id"]) if one else chats if isinstance(chats, str) else {}
    return {"contact": found,
            "birthday": next((f"{next_birthday(*p['birthday'], now.date()):%Y-%m-%d}" for p in everyone
                              if p["birthday"] and set(words) <= set(p["name"].lower().split())), "") if isinstance(everyone, list) else "",
            "memories": [e["text"] for e in memory.list_entries() if fits(e["text"])],
            "last_mail": mails if isinstance(mails, str) else [
                {k: m[k] for k in ("id", "date", "from", "subject", "snippet")} for m in mails[:5]],
            "last_texts": {"chat_id": one["chat_id"], "messages": texts["messages"][-12:]} if one and isinstance(texts, dict) else texts,
            "next_events": events if isinstance(events, str) else [
                {k: e[k] for k in ("title", "start", "location")} for e in events if fits(e["title"])],
            "open_todos": [todo._text(r) for r in todo.open_rows(ctx.db) if fits(r["text"])]}


def before_meeting(guests: list[str], mail, messages) -> str:
    """For an event alert: the last contact with each guest. Code only, no model."""
    lines = []
    for guest in guests[:3]:
        name, _, address = guest.partition("|")
        got = []
        try:
            if approvals.ADDRESS.fullmatch(address) and (rows := mail.search(f"from:{address} OR to:{address}")):
                got.append(f"mail {rows[0]['date'][:10]}: {rows[0]['subject'][:80]}")
        except UserError as e:
            store.audit("guest_brief_failed", error=str(e))
        try:
            if name and "@" not in name and (chats := [c for c in messages.chats(name) if not c["group"]]):
                got.append(f"text {chats[0]['last']['at'][:10]}: {chats[0]['last']['text'][:80]}")
        except UserError as e:
            store.audit("guest_brief_failed", error=str(e))
        if got:
            lines.append(f"{name or address}: {'; '.join(got)}")
    return "\nLast contact:\n" + "\n".join(lines) if lines else ""
