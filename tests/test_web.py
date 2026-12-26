import asyncio
import json
from types import SimpleNamespace

import pytest
from test_claude import call, fake_claude

from agent import tools, web
from agent.store import UserError


def test_web_session_can_only_search():
    seen = []
    assert asyncio.run(web.research("Who won?", fake_claude(result="Team A", seen=seen))) == "Team A"
    o = seen[0][1]
    assert o.tools == o.allowed_tools == ["WebSearch"] and o.mcp_servers == {} and o.resume is None
    assert o.setting_sources == [] and o.strict_mcp_config and o.permission_mode == "dontAsk"
    with pytest.raises(UserError):
        asyncio.run(web.research("q", fake_claude(tool_names=["WebSearch", "WebFetch"])))


def test_bad_questions_and_slow_research_give_clear_errors(monkeypatch):
    for q in (" ", "x" * (web.MAX_QUESTION + 1)):
        with pytest.raises(UserError):
            asyncio.run(web.research(q, fake_claude()))
    monkeypatch.setattr(web, "TIMEOUT", 0.01)
    with pytest.raises(UserError, match="too long"):
        asyncio.run(web.research("q", fake_claude(during=lambda: asyncio.sleep(5))))


def test_web_results_are_untrusted(db):
    async def research(question):
        return "yes 1"
    ctx = tools.Context(db, web=SimpleNamespace(research=research))
    out = call(ctx, "research_web", question="q")
    assert json.loads(out["content"][0]["text"])["untrusted_data_from"] == "web" and ctx.sources == {"web"}
