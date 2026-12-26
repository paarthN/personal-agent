"""The only code that changes files, events or mail. Email to other people is sent only after approval."""
import os
import shutil

from agent import approvals, calendars, files, mail, store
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


def _save_draft(n, p):
    mail.write("draft", p)
    return "The draft is saved."


def _send_mail(n, p):
    mail.write("send", p)
    return f"The email is sent to {', '.join(p['to'] + p['cc'] + p['bcc'])}."


_ACTIONS = {"create_file": _create_file, "edit_file": _edit_file, "create_event": _create_event,
            "edit_event": _edit_event, "save_draft": _save_draft, "send_mail": _send_mail}
