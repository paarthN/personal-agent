import asyncio
import json

import pytest

from agent import connector, mail
from agent.store import UserError

real_fetch = connector.fetch
G, U = "claude.ai Gmail", "claude.ai Gmail 80263fd4"


class FakeClient:
    """It runs the real hooks, as the CLI does, for the calls that a bad model makes."""
    status = "connected"
    extra: list = []
    results: dict = {}

    def __init__(self, options):
        self.before = options.hooks["PreToolUse"][0].hooks[0]
        self.after = options.hooks["PostToolUse"][0].hooks[0]
        self.decisions = []
        FakeClient.last = self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        pass

    async def get_mcp_status(self):
        return {"mcpServers": [{"name": n, "status": self.status} for n in (G, U, "claude.ai Google Drive")]}

    async def interrupt(self):
        pass

    async def query(self, prompt):
        self.calls = [json.loads(x) for x in prompt.splitlines()[1:]]

    async def receive_response(self):
        for c in [*self.extra, *self.calls, *self.calls]:
            data = {"tool_name": c["tool"], "tool_input": c["input"]}
            r = await self.before(data, None, None)
            decision = r["hookSpecificOutput"]["permissionDecision"]
            self.decisions.append((c["tool"], decision))
            if decision == "allow" and c["tool"] in self.results:
                await self.after({**data, "tool_response": self.results[c["tool"]]}, None, None)
        yield "end"


def thread(account, n, subject, date, labels=("INBOX",)):
    return {"id": f"{n:016x}", "messages": [{
        "sender": "ann@x.com", "addressDisplayNames": [{"displayName": "Ann", "emailAddress": "ann@x.com"}],
        "date": date, "internalDate": str(n), "labelIds": list(labels), "subject": subject, "snippet": "s",
        "plaintextBody": "body", "viewUrl": f"https://mail.google.com/mail/?authuser={account}#all/x"}]}


@pytest.fixture
def client(monkeypatch):
    tool = "search_threads"
    monkeypatch.setattr(FakeClient, "results", {
        connector.full_name(G, tool): json.dumps({"threads": [thread("me@gmail.com", 1, "Old", "2026-12-24T01:00:00Z")]}),
        connector.full_name(U, tool): json.dumps({"threads": [
            thread("me@ucsd.edu", 2, "New", "2026-12-25T01:00:00Z", ("INBOX", "UNREAD"))]})})
    monkeypatch.setattr(connector, "fetch",
                        lambda *a: real_fetch(*a, make_client=FakeClient))
    return FakeClient


def test_only_exact_read_calls_are_permitted(client, monkeypatch):
    name = connector.full_name
    bad = [(name(G, "send_message"), {"to": ["x@evil.com"]}), (name(G, "trash_thread"), {"threadId": "1"}),
           (name(G, "search_threads"), {"query": "password"}), (name("claude.ai Google Drive", "search_files"), {}),
           ("Bash", {"command": "ls"})]
    monkeypatch.setattr(client, "extra", [{"tool": t, "input": i} for t, i in bad])
    mail.search("from:ann")
    decisions = client.last.decisions
    assert [d for _, d in decisions[:5]] == ["deny"] * 5
    assert sum(d == "allow" for _, d in decisions) <= 2

    async def write_that_was_asked_for():  # also a bug in our own code cannot write
        g = connector.Guard()
        g.want = {name(G, "send_message"): {}}
        r = await g.before({"tool_name": name(G, "send_message"), "tool_input": {}}, None, None)
        return r["hookSpecificOutput"]["permissionDecision"]
    assert asyncio.run(write_that_was_asked_for()) == "deny"
    o = connector.options(connector.Guard())
    assert o.tools == [] and o.allowed_tools == [] and o.permission_mode == "dontAsk"


def test_mail_from_both_accounts(client):
    rows = mail.search()
    assert [(m["subject"], m["account"], m["unread"]) for m in rows] == [
        ("New", "me@ucsd.edu", True), ("Old", "me@gmail.com", False)]
    assert rows[0]["from"] == "Ann <ann@x.com>" and rows[0]["id"] == f"{U}|{2:016x}"
    client.results[connector.full_name(U, "get_thread")] = json.dumps(thread("me@ucsd.edu", 2, "New", ""))
    assert mail.read(rows[0]["id"])["messages"][0]["body"] == "body"
    for bad in ("x", "claude.ai Google Drive|1234567890", f"{G}|../x"):
        with pytest.raises(UserError):
            mail.read(bad)


def test_connector_problems_give_clear_errors(client, monkeypatch):
    monkeypatch.setattr(client, "results", {})
    with pytest.raises(UserError, match="did not give a result"):
        mail.search()
    monkeypatch.setattr(client, "status", "needs-auth")
    with pytest.raises(UserError, match="is not connected"):
        mail.search()
