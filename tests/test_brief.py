import asyncio
import plistlib
import subprocess
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from test_claude import fake_claude

from agent import approvals, brief, core, store, tools
from agent.store import UserError

LAUNCHD = Path(__file__).parents[1] / "launchd"


def at(day, hour):
    return datetime(2026, 12, day, hour, 5).astimezone()


def context(db, mails=(), events=()):
    return tools.Context(db, mail=SimpleNamespace(search=lambda q, u: list(mails)),
                         calendars=SimpleNamespace(events=lambda a, b: list(events)))


def test_due_one_time_each_day_also_after_a_late_wake():
    assert not brief.due(at(25, 7), "2026-12-24")
    assert brief.due(at(25, 8), "2026-12-24") and brief.due(at(25, 14), "2026-12-24")
    assert not brief.due(at(25, 14), "2026-12-25") and brief.due(at(28, 11), "2026-12-25")
    assert brief.due(at(25, 9), "")


def test_core_sends_one_brief_after_sleep_and_restart(db, monkeypatch):
    async def compose(*a):
        return "brief"
    monkeypatch.setattr(brief, "compose", compose)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return at(25, 11)
    monkeypatch.setattr(core, "datetime", Clock)
    store.set_setting(db, "last_channel", "imessage")

    async def run_for_a_moment():
        try:
            await asyncio.wait_for(core.run(db, None), 0.5)
        except TimeoutError:
            pass
    asyncio.run(run_for_a_moment())
    asyncio.run(run_for_a_moment())  # restart on the same day
    assert [tuple(r) for r in db.execute("SELECT channel, text FROM outbox")] == [("imessage", "brief")]


def test_brief_has_no_tools_and_only_real_lines(db):
    seen = []
    mails = [{"from": "Ann <a@x>", "subject": "Hi"}, {"from": "Shop <s@x>", "subject": "Sale"}]
    events = [{"title": "Class", "start": "2026-12-25T09:30", "all_day": False, "location": "WLH"}]
    approvals.propose(db, "create_file", {"path": "x", "content": ""})
    text = asyncio.run(brief.compose(context(db, mails, events), at(25, 8),
                                     fake_claude(result="Invented! [1, 9, 0, 1]", seen=seen)))
    assert seen[0][1].allowed_tools == [] and seen[0][1].mcp_servers == {}
    assert "- 09:30 Class (WLH)" in text and "- Ann: Hi" in text and "- 1: NEW FILE x" in text
    assert text.count("Ann") == 1 and "Sale" not in text and "Invented" not in text


def test_brief_survives_failed_sources(db):
    def fail(*a):
        raise UserError("macOS blocks access.")
    ctx = tools.Context(db, mail=SimpleNamespace(search=fail), calendars=SimpleNamespace(events=fail))
    assert asyncio.run(brief.compose(ctx, at(25, 8))).count("Not available: macOS blocks access.") == 2


def test_equal_lines_show_one_time(db):
    day = {"title": "Christmas Day", "start": "2026-12-25T00:00", "all_day": True, "location": ""}
    alert = {"from": "Google <g@x>", "subject": "Security alert"}
    text = asyncio.run(brief.compose(context(db, [alert] * 3, [day] * 3), at(25, 8),
                                     fake_claude(result="[1, 2, 3]")))
    assert text.count("Christmas Day") == 1 and text.count("Security alert") == 1


def test_launchd_files_are_valid():
    data = plistlib.loads((LAUNCHD / "agent.plist").read_bytes())
    assert data["ProgramArguments"] == ["__ROOT__/.venv/bin/agent-__PART__"]
    assert subprocess.Popen(["sh", "-n", str(LAUNCHD / "install.sh")]).wait() == 0
