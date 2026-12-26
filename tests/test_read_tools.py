import json
import shutil
import subprocess
from types import SimpleNamespace

import pytest
from test_claude import call

from agent import bridge, calendars, files, mail, osa, tools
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


def test_mail_rows_and_filter(monkeypatch):
    rows = ["G\x1f1\x1f2026-12-24T09:00:00\x1ftrue\x1fAnn <a@x.com>\x1fLunch\x1e",
            "UCSD\x1f7\x1f2026-12-25T09:00:00\x1ffalse\x1fDean <d@ucsd.edu>\x1fExam room\x1e"]
    monkeypatch.setattr(mail, "osascript", lambda *a: "".join(rows))
    assert [m["id"] for m in mail.search()] == ["UCSD|7", "G|1"]
    assert [m["id"] for m in mail.search(unread_only=True)] == ["UCSD|7"]
    assert [m["subject"] for m in mail.search("ann lunch")] == ["Lunch"]


def test_data_stays_in_argv(monkeypatch):
    seen = []

    def run(cmd, input, **kw):
        seen.append((cmd, input))
        return SimpleNamespace(returncode=0, stdout="d\x1fs\x1ft\x1fsub\x1fbody\n", stderr="")
    monkeypatch.setattr(osa.subprocess, "run", run)
    hostile = '" & (do shell script "id") & "|5'
    assert mail.read(hostile)["body"] == "body"
    cmd, script = seen[0]
    assert cmd[-2:] == [hostile[:-2], "5"] and script == mail.READ


def test_timeout_and_permission_errors_are_clear(monkeypatch, db):
    def slow(*a, **k):
        raise subprocess.TimeoutExpired("osascript", 60)
    monkeypatch.setattr(osa.subprocess, "run", slow)
    r = call(tools.Context(db), "search_mail")
    assert r["is_error"] and "in time" in r["content"][0]["text"]
    monkeypatch.setattr(osa.subprocess, "run", lambda *a, **k: SimpleNamespace(
        returncode=1, stdout="", stderr="Not authorized (-1743)"))
    assert "Automation" in call(tools.Context(db), "search_mail")["content"][0]["text"]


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
    for script, lang in ((mail.LIST, "AppleScript"), (mail.READ, "AppleScript"),
                         (mail.WRITE, "AppleScript"), (bridge.SEND, "AppleScript"), (calendars.CREATE, "JavaScript"),
                         (calendars.EDIT, "JavaScript"),
                         (calendars.LIST, "JavaScript")):
        r = real_run(["osacompile", "-l", lang, "-o", str(tmp_path / "x.scpt"), "-"],
                     input=script, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
