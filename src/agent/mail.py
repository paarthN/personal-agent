"""Mail. Reads use the Gmail connectors. Drafts and sends use Mail.app, through the executor only."""
import re
from datetime import datetime
from functools import cache

from agent import attachments, connector, files
from agent.osa import osascript
from agent.store import UserError

MAX_BODY = 20_000

SENDERS = """
on run argv
  set out to ""
  with timeout of 50 seconds
    tell application "Mail"
      repeat with a in (get every account whose enabled is true)
        set found to email addresses of a
        repeat with e in found
          set out to out & (contents of e) & linefeed
        end repeat
      end repeat
    end tell
  end timeout
  return out
end run
"""

WRITE = """
on run argv
  set {act, fromAddress, subj, body, nTo, nCc, nBcc} to items 1 thru 7 of argv
  set addresses to {}
  set n to (nTo as integer) + (nCc as integer) + (nBcc as integer)
  if n > 0 then set addresses to items 8 thru (7 + n) of argv
  set attached to {}
  if (count of argv) > 7 + n then
    repeat with p in (items (8 + n) thru -1 of argv)
      set end of attached to (POSIX file (p as text)) as alias
    end repeat
  end if
  with timeout of 50 seconds
    tell application "Mail"
      set m to make new outgoing message with properties {subject:subj, content:body, visible:false}
      try
        set message signature of m to missing value
      end try
      if fromAddress is not "" then set sender of m to fromAddress
      set i to 0
      repeat with a in addresses
        set i to i + 1
        tell m
          if i <= (nTo as integer) then
            make new to recipient at end of to recipients with properties {address:(a as text)}
          else if i <= (nTo as integer) + (nCc as integer) then
            make new cc recipient at end of cc recipients with properties {address:(a as text)}
          else
            make new bcc recipient at end of bcc recipients with properties {address:(a as text)}
          end if
        end tell
      end repeat
      repeat with f in attached
        tell content of m to make new attachment with properties {file name:(contents of f)} at after the last paragraph
      end repeat
      if (count of attached) > 0 then delay 3 -- Mail loads the files after the command returns
      if act is "send" then
        if not (send m) then error "Mail did not send the message."
      else
        save m
      end if
    end tell
  end timeout
end run
"""


def _row(m: dict) -> dict:
    account = re.search(r"authuser=([^#&]+)", m.get("viewUrl", ""))
    names = {n["emailAddress"]: n["displayName"] for n in m.get("addressDisplayNames", [])}
    sender = m.get("sender", "")
    when = datetime.fromisoformat(m["date"]).astimezone().isoformat() if m.get("date") else ""
    return {"account": account[1] if account else "", "date": when,
            "unread": "UNREAD" in m.get("labelIds", []),
            "from": f"{names[sender]} <{sender}>" if names.get(sender) else sender,
            "subject": m.get("subject", "")}


def search(query: str = "", unread_only: bool = False) -> list[dict]:
    """Search both accounts with Gmail search syntax. Each row is the newest message of a thread."""
    q = f"{query.strip() or 'in:inbox'}{' is:unread' if unread_only else ''}"
    out = []
    for server, result in connector.fetch("search_threads", {"query": q, "pageSize": 30}).items():
        for t in result.get("threads", []):
            if t.get("messages"):
                newest = max(t["messages"], key=lambda m: int(m.get("internalDate", 0)))
                out.append({"id": f"{server}|{t['id']}", **_row(newest), "snippet": newest.get("snippet", "")})
    return sorted(out, key=lambda m: m["date"], reverse=True)


def read(message_id: str) -> dict:
    server, _, thread = message_id.rpartition("|")
    if not server or not re.fullmatch(r"[0-9a-f]{8,20}", thread):
        raise UserError("The message id is not valid.")
    result = connector.fetch("get_thread", {"threadId": thread, "messageFormat": "PLAIN_TEXT"}, server)[server]
    size = MAX_BODY // max(1, len(result.get("messages", [])))
    return {"messages": [{**_row(m), "to": m.get("toRecipients", []), "cc": m.get("ccRecipients", []),
                          "body": m.get("plaintextBody", "")[:size], "attachments": _attachments(server, m)}
                         for m in result.get("messages", [])]}


def _attachments(server: str, m: dict) -> list[dict]:
    out = []
    for a in m.get("attachments") or m.get("attachmentIds") or []:
        name = (a.get("filename") or a.get("name")) if isinstance(a, dict) else None
        out.append({"id": f"{server}|{m.get('id', '')}|{name}", "name": name} if name
                   else {"name": "(Gmail did not give a name)"})
    return out


def read_attachment(attachment_id: str) -> attachments.Document:
    server, _, rest = attachment_id.partition("|")
    message, _, name = rest.partition("|")
    if not server or not name or not re.fullmatch(r"[0-9a-f]{8,20}", message):
        raise UserError("The attachment id is not valid.")
    return attachments.convert(connector.download(server, message, name), name)


@cache
def _senders() -> tuple[str, ...]:
    return tuple(a.strip() for a in osascript(SENDERS).splitlines() if a.strip())


def sender(hint: str = "") -> str:
    """The real sender address, so that a request can show it. Gmail is the default."""
    hint = hint.strip().lower() or "@gmail.com"
    for address in _senders():
        if hint in address.lower():
            return address
    raise UserError(f"Mail.app has no account for {hint}. It has: {', '.join(_senders()) or 'none'}.")


def write(action: str, message: dict) -> None:
    """Send or save the exact message. Only the executor calls this."""
    to, cc, bcc = message["to"], message["cc"], message["bcc"]
    osascript(WRITE, action, message["from"], message["subject"], message["body"],
              str(len(to)), str(len(cc)), str(len(bcc)), *to, *cc, *bcc,
              *(str(files.resolve(a["path"])) for a in message.get("attachments", ())))
