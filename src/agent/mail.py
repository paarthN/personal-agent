"""Mail through Mail.app."""
from agent.osa import osascript
from agent.store import UserError

FIELD, ROW = "\x1f", "\x1e"
MAX_BODY = 20_000

# clean() removes our separators from mail text, so an email cannot make a false row.
_CLEAN = """
on clean(t)
  set AppleScript's text item delimiters to {character id 30, character id 31}
  set parts to text items of (t as text)
  set AppleScript's text item delimiters to " "
  set t to parts as text
  set AppleScript's text item delimiters to ""
  return t
end clean
"""

# One request to Mail for each field of all messages. One request for each message is 10 times slower.
LIST = _CLEAN + """
on run argv
  set maxCount to (item 1 of argv) as integer
  set fs to character id 31
  set out to {}
  with timeout of 50 seconds
    tell application "Mail" to set names to name of every account whose enabled is true
    repeat with acctName in names
      set acctName to acctName as text
      tell application "Mail"
        set box to mailbox "INBOX" of account acctName
        set n to count of messages of box
        if n > maxCount then set n to maxCount
        if n > 0 then set {ids, dates, flags, senders, subjects} to {id, date received, read status, sender, subject} of messages 1 thru n of box
      end tell
      repeat with i from 1 to n
        set d to (item i of dates) as «class isot» as string
        set end of out to clean(acctName) & fs & (item i of ids) & fs & d & fs & (item i of flags) & fs & clean(item i of senders) & fs & clean(item i of subjects) & character id 30
      end repeat
    end repeat
  end timeout
  set AppleScript's text item delimiters to ""
  return out as text
end run
"""

READ = _CLEAN + """
on run argv
  set fs to character id 31
  with timeout of 50 seconds
    tell application "Mail"
      set m to first message of mailbox "INBOX" of account (item 1 of argv) whose id is ((item 2 of argv) as integer)
      set d to (date received of m) as «class isot» as string
      set toList to ""
      repeat with r in to recipients of m
        set toList to toList & my clean(address of r) & ", "
      end repeat
      return d & fs & my clean(sender of m) & fs & toList & fs & my clean(subject of m) & fs & my clean(content of m)
    end tell
  end timeout
end run
"""

WRITE = """
on run argv
  set {act, fromAddress, subj, body, nTo, nCc, nBcc} to items 1 thru 7 of argv
  set addresses to {}
  if (count of argv) > 7 then set addresses to items 8 thru -1 of argv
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
      if act is "send" then
        if not (send m) then error "Mail did not send the message."
      else
        save m
      end if
    end tell
  end timeout
end run
"""


def inbox(limit: int = 100) -> list[dict]:
    """The newest inbox messages of each account."""
    out = []
    for row in osascript(LIST, str(limit)).split(ROW):
        if not row.strip():
            continue
        account, num, when, is_read, sender, subject = row.split(FIELD)
        out.append({"id": f"{account}|{num}", "date": when, "unread": is_read == "false",
                    "from": sender, "subject": subject})
    return sorted(out, key=lambda m: m["date"], reverse=True)


def search(query: str = "", unread_only: bool = False) -> list[dict]:
    words = query.lower().split()
    return [m for m in inbox() if (m["unread"] or not unread_only)
            and all(w in f"{m['from']} {m['subject']}".lower() for w in words)][:50]


def read(message_id: str) -> dict:
    account, _, num = message_id.rpartition("|")
    if not account or not num.isdecimal():
        raise UserError("The message id is not valid.")
    when, sender, to, subject, body = osascript(READ, account, num).split(FIELD, 4)
    return {"date": when, "from": sender, "to": to.strip(", "), "subject": subject,
            "body": body[:MAX_BODY]}


def write(action: str, message: dict) -> None:
    """Send or save the exact approved message. Only the executor calls this."""
    to, cc, bcc = message["to"], message["cc"], message["bcc"]
    osascript(WRITE, action, message["from"], message["subject"], message["body"],
              str(len(to)), str(len(cc)), str(len(bcc)), *to, *cc, *bcc)
