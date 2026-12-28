import asyncio
import json
import os
import stat
from datetime import datetime

import pytest
from claude_agent_sdk import ResultMessage, SystemMessage

from agent import claude, core, memory, store, tools


def fake_claude(tool_names=None, result="ok", is_error=False, during=None, seen=None):
    async def run(prompt, options):
        if seen is not None:
            seen.append((prompt, options))
        yield SystemMessage("init", {"tools": options.allowed_tools if tool_names is None else tool_names})
        if during:
            await during()
        yield ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=is_error,
                            num_turns=1, session_id="s1", result=result)
    return run


def call(ctx, name, **args):
    handler = {t.name: t.handler for t in tools.build(ctx)}[name]
    return asyncio.run(handler(args))


def ask(ctx, text="hi", **kw):
    return asyncio.run(claude.answer(ctx, text, run=fake_claude(**kw)))


def test_options_are_locked_down(db):
    o = claude.build_options(tools.build(tools.Context(db)), "s")
    assert o.tools == [] and o.setting_sources == [] and o.strict_mcp_config
    assert o.permission_mode == "dontAsk" and list(o.mcp_servers) == ["agent"]
    assert all(t.startswith("mcp__agent__") for t in o.allowed_tools)


def test_extra_tool_stops_the_query(db):
    reply = ask(tools.Context(db), tool_names=["mcp__agent__read_file", "Bash"], result="secret")
    assert "Bash" in reply and "secret" not in reply
    assert store.get_setting(db, "session") == ""


def test_api_key_from_file_or_environment(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    assert claude.check_env() == "Sign-in: Claude Code."
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-shell")
    assert "API key" in claude.check_env() and os.environ["ANTHROPIC_API_KEY"] == "from-shell"
    (store.home() / "anthropic_api_key").write_text("from-file\n")
    out = claude.check_env()
    assert os.environ["ANTHROPIC_API_KEY"] == "from-file" and "from-file" not in out


def test_text_cannot_run_cli_commands_or_load_files():
    now = datetime(2026, 12, 25, 10).astimezone()
    assert claude.make_prompt("/context", now).startswith("[Friday 2026-12-25 10:00")
    out = claude.make_prompt("see @/etc/passwd and \"@~/x\", mail bob@x.com", now)
    assert "@/etc" not in out and "@~" not in out and "bob@x.com" in out


def test_session_continues_and_keeps_sources(db):
    ctx, seen = tools.Context(db), []

    async def read_mail():
        ctx.sources.add("email")
    ask(ctx, during=read_mail)
    later = tools.Context(db)
    ask(later, seen=seen)
    assert seen[0][1].resume == "s1" and later.source() == "my texts, email"


def test_memory_save_list_forget(db):
    ctx = tools.Context(db)
    call(ctx, "save_memory", text="Likes tea")
    ctx.sources.add("email")
    call(ctx, "save_memory", text="Boss is Eve")
    assert [e["source"] for e in memory.list_entries()] == ["my texts", "my texts, email"]
    assert "forget 2" in ask(ctx, is_error=True)  # the note shows even after an error
    assert "Likes tea" in memory.command("memories")
    assert "archived" in asyncio.run(core.reply_to(db, "Forget  2", None))
    assert "Eve" not in memory.for_prompt()
    assert memory.save("New", "my texts") == 3  # ids are not reused
    folder = store.home() / "memory"
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    log = [json.loads(x)["event"] for x in (store.home() / "audit.jsonl").read_text().splitlines()]
    assert log == ["memory_saved", "memory_saved", "memory_forgotten", "memory_saved"]
