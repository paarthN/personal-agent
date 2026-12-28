"""The only code that changes files, events or mail. Email to other people is sent only after approval."""
import hashlib
import os
import shutil

from agent import approvals, calendars, files, mail, messages, store
from agent.store import UserError


def run(n: int, kind: str, p: dict) -> str:
    return _ACTIONS[kind](n, p)


def _create_file(n, p):
    full = files.resolve(p["path"])
    full.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(full, "x", encoding="utf-8", newline="") as f:
            f.write(p["content"])
    except FileExistsError:
        raise UserError("The file exists already.")
    return f"{p['path']} is created."


def _edit_file(n, p):
    full = files.resolve(p["path"])
    if approvals.sha(files.read_text(p["path"])) != p["old_sha"]:
        raise UserError("The file changed after the request.")
    backups = store.home() / "backups"
    backups.mkdir(mode=0o700, exist_ok=True)
    shutil.copy2(full, backups / f"{n}-{full.name}")
    temp = full.with_name(f".{full.name}.{n}.tmp")
    try:
        temp.write_text(p["new"], encoding="utf-8", newline="")
        shutil.copymode(full, temp)
        os.replace(temp, full)  # a crash leaves the old file or the new file, never a part
    finally:
        temp.unlink(missing_ok=True)
    return f"{p['path']} is changed. The old file is in the backups as {n}-{full.name}."


def _create_event(n, p):
    calendars.create(p)
    return "The event is in the calendar."


def _edit_event(n, p):
    calendars.edit(p["id"], p["old"], p["new"])
    return "The event is changed."


def _check_attachments(p):
    for a in p.get("attachments", ()):
        full = files.resolve(a["path"])
        if not full.is_file() or hashlib.sha256(full.read_bytes()).hexdigest() != a["sha"]:
            raise UserError(f"The attachment {a['path']} changed after the request.")


def _web_submit(n, p):
    """The task beside the chat waits. Tell it to continue."""
    waits = approvals.waiting.pop(n, None)
    if waits is None or waits.done():
        raise UserError("The task ended, so nothing was submitted. Ask for it again.")
    waits.set_result(True)
    return "I do it now. The result comes in a new message."


def _save_draft(n, p):
    _check_attachments(p)
    mail.write("draft", p)
    return "The draft is saved."


def _send_mail(n, p):
    _check_attachments(p)
    mail.write("send", p)
    return f"The email is sent to {', '.join(p['to'] + p['cc'] + p['bcc'])}."


def _send_text(n, p):
    messages.send(p)
    return f"The text is sent to {p['name']}."


_ACTIONS = {"create_file": _create_file, "edit_file": _edit_file, "create_event": _create_event,
            "edit_event": _edit_event, "save_draft": _save_draft, "send_mail": _send_mail, "web_submit": _web_submit,
            "app_change": _web_submit, "send_text": _send_text}
