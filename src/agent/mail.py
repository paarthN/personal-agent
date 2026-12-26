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

LIST = _CLEAN + """
on run argv
  set maxCount to (item 1 of argv) as integer
  set fs to character id 31
  set out to ""
  with timeout of 50 seconds
    tell application "Mail"
      repeat with acct in accounts
        if enabled of acct then
          set box to mailbox "INBOX" of acct
          set n to count of messages of box
          if n > maxCount then set n to maxCount
          if n > 0 then
            set msgs to messages 1 thru n of box
            repeat with m in msgs
              set d to (date received of m) as «class isot» as string
              set out to out & my clean(name of acct) & fs & (id of m) & fs & d & fs & (read status of m) & fs & my clean(sender of m) & fs & my clean(subject of m) & character id 30
            end repeat
          end if
        end if
      end repeat
    end tell
  end timeout
  return out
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
