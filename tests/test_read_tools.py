import json
import shutil
import subprocess
from types import SimpleNamespace

import pytest
from test_claude import call

from agent import bridge, calendars, contacts, files, mail, maps, messages, osa, tools
from agent.store import UserError

real_run = subprocess.run


def test_paths_outside_are_rejected(tmp_path):
    (tmp_path / "secret.txt").write_text("canary")
    root = files.root()
    (root / "ok.txt").write_text("fine")
    (root / "link.txt").symlink_to(tmp_path / "secret.txt")
    (root / "dir").symlink_to(tmp_path)
    for bad in ("../secret.txt", str(tmp_path / "secret.txt"), "link.txt", "dir/secret.txt", "a\0b"):
        with pytest.raises(UserError):
            files.read(bad)
    assert files.read("ok.txt") == "fine"
    assert files.list_files() == ["ok.txt"] and files.search("canary") == []


def test_data_stays_in_argv(monkeypatch):
    seen = []

    def run(cmd, input, **kw):
        seen.append((cmd, input))
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(osa.subprocess, "run", run)
    hostile = '" & (do shell script "id") & "'
    mail.write("draft", {"from": "me@x.com", "to": [], "cc": [], "bcc": [], "subject": hostile, "body": hostile})
    cmd, script = seen[0]
    assert cmd.count(hostile) == 2 and script == mail.WRITE


def test_timeout_and_permission_errors_are_clear(monkeypatch, db):
    def slow(*a, **k):
        raise subprocess.TimeoutExpired("osascript", 60)
    monkeypatch.setattr(osa.subprocess, "run", slow)
    day = {"start": "2026-12-25T00:00", "end": "2026-12-26T00:00"}
    r = call(tools.Context(db), "calendar_events", **day)
    assert r["is_error"] and "in time" in r["content"][0]["text"]
    monkeypatch.setattr(osa.subprocess, "run", lambda *a, **k: SimpleNamespace(
        returncode=1, stdout="", stderr="Not authorized (-1743)"))
    assert "Automation" in call(tools.Context(db), "calendar_events", **day)["content"][0]["text"]


def test_events_are_sorted_with_unique_ids(monkeypatch, db):
    def row(start):
        return {"id": "A", "start": start, "end": start + 60, "title": "Class"}
    monkeypatch.setattr(calendars, "osascript", lambda *a, js: json.dumps([row(1798300000), row(1798200000)]))
    ctx = tools.Context(db)
    r = call(ctx, "calendar_events", start="2026-12-25T00:00", end="2026-12-30T00:00")
    data = json.loads(r["content"][0]["text"])
    assert [e["id"] for e in data["data"]] == ["A@1798200000", "A@1798300000"]
    assert data["untrusted_data_from"] == "calendar" and ctx.sources == {"calendar"}
    with pytest.raises(UserError):
        calendars.events("2026-12-25T00:00", "2026-12-24T00:00")


@pytest.mark.skipif(not shutil.which("osacompile"), reason="needs macOS")
def test_scripts_compile(tmp_path):
    """Compile only. This does not open Mail or Calendar."""
    for script, lang in ((mail.SENDERS, "AppleScript"),
                         (mail.WRITE, "AppleScript"), (bridge.SEND, "AppleScript"), (calendars.CREATE, "JavaScript"),
                         (calendars.EDIT, "JavaScript"),
                         (calendars.LIST, "JavaScript"), (maps.ETA, "JavaScript"), (contacts.FIND, "JavaScript"),
                         (contacts.EVERYONE, "JavaScript"), (messages.SEND, "AppleScript"),
                         (messages.SEND_WHATSAPP, "AppleScript")):
        r = real_run(["osacompile", "-l", lang, "-o", str(tmp_path / "x.scpt"), "-"],
                     input=script, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
