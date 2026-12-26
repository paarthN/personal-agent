"""Read Gmail through the Gmail connectors of my Claude account. No extra sign-in is necessary.

The connectors can also send and delete mail, so the main session never gets them. This separate
session permits only the exact read calls that this code asks for. Code takes the raw results;
the words of the model are not used.
"""
import asyncio
import base64
import json
import os
import re
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient, HookMatcher

from agent import store
from agent.store import UserError

DOWNLOAD = "download_gmail_attachment"
READ_TOOLS = ("search_threads", "get_thread", DOWNLOAD)
PREFIX = "claude.ai Gmail"
TIMEOUT = 50
MAX_MESSAGE = 40_000_000  # a 12 MB attachment (the limit of the tool) is 16 MB in base64
# The CLI saves a binary result to a file and gives this line in its place.
SAVED = re.compile(r"^\[Resource from [^\]\n]*\] Binary content \([^)\n]*\) saved to (/[^\n]+)$", re.M)


def full_name(server: str, tool: str) -> str:
    return f"mcp__{re.sub(r'[^A-Za-z0-9_-]', '_', server)}__{tool}"


class Guard:
    """Permit each wanted call one time, deny all others, and keep the raw results."""
    def __init__(self):
        self.want: dict[str, dict] = {}  # full tool name: exact input
        self.used: set[str] = set()
        self.got: dict[str, object] = {}
        self.done = asyncio.Event()

    async def before(self, data, _id, _context):
        name = data["tool_name"]
        ok = (name.rpartition("__")[2] in READ_TOOLS and name not in self.used
              and self.want.get(name) == data["tool_input"])
        if ok:
            self.used.add(name)
        else:
            store.audit("connector_call_denied", tool=name)
        return {"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "allow" if ok else "deny",
            "permissionDecisionReason": "Only the exact calls in the request are permitted."}}

    async def after(self, data, _id, _context):
        if data["tool_name"] in self.want:
            self.got[data["tool_name"]] = data["tool_response"]
            if len(self.got) == len(self.want):
                self.done.set()
        return {}


def options(guard: Guard) -> ClaudeAgentOptions:
    work = store.home() / "work"
    work.mkdir(exist_ok=True)
    return ClaudeAgentOptions(
        model="claude-haiku-5-5", max_turns=4, cwd=work, tools=[], allowed_tools=[],
        permission_mode="dontAsk", setting_sources=[], max_buffer_size=MAX_MESSAGE,
        system_prompt="Make each tool call in the request exactly as written, all at the same time. Do nothing else.",
        env={"ENABLE_TOOL_SEARCH": "false", "MAX_MCP_OUTPUT_TOKENS": "100000",
             "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"},
        hooks={"PreToolUse": [HookMatcher(hooks=[guard.before])],
               "PostToolUse": [HookMatcher(hooks=[guard.after])]})


async def _servers(client) -> list[str]:
    while True:
        found = [s for s in (await client.get_mcp_status())["mcpServers"] if s["name"].startswith(PREFIX)]
        if found and all(s["status"] != "pending" for s in found):
            break
        await asyncio.sleep(0.3)
    if bad := [s["name"] for s in found if s["status"] != "connected"]:
        raise UserError(f"{', '.join(bad)} is not connected. Open claude.ai/customize/connectors.")
    return [s["name"] for s in found]


async def _fetch(tool: str, args: dict, server: str | None, make_client: Callable) -> dict[str, dict]:
    guard = Guard()
    async with make_client(options(guard)) as client:
        servers = await _servers(client)
        if server is not None:
            servers = [s for s in servers if s == server]
            if not servers:
                raise UserError("The message id is not valid.")
        guard.want = {full_name(s, tool): args for s in servers}
        calls = "\n".join(json.dumps({"tool": n, "input": args}) for n in guard.want)
        # The CLI loads "@path" in a prompt as a file, and a stranger selects the name of an attachment.
        await client.query("Tool calls:\n" + re.sub(r"(?<![\w.+-])@", r"\\u0040", calls))

        async def finish():
            async for _ in client.receive_response():
                pass
        # Stop when the results are here: the model does not have to read them.
        tasks = [asyncio.ensure_future(finish()), asyncio.ensure_future(guard.done.wait())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if not tasks[0].done():
                await client.interrupt()  # without this, the session needs 5 s to close
                await asyncio.wait(tasks[:1], timeout=3)
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    out = {}
    for s in servers:
        try:
            raw = guard.got[full_name(s, tool)]
            if tool == DOWNLOAD:
                out[s] = raw  # the shape is not fixed: _files reads it
                continue
            out[s] = json.loads(raw) if isinstance(raw, str) else raw
            assert isinstance(out[s], dict)
        except (KeyError, ValueError, AssertionError):
            raise UserError("Gmail did not give a result. Try again.")
    return out


def fetch(tool: str, args: dict, server: str | None = None,
          make_client: Callable = ClaudeSDKClient) -> dict[str, dict]:
    """Call one read tool on each Gmail account, or on one. Return {server: result}."""
    async def run():
        return await asyncio.wait_for(_fetch(tool, args, server, make_client), TIMEOUT)
    try:
        return asyncio.run(run())  # the callers use a worker thread
    except TimeoutError:
        raise UserError("Gmail did not answer in time. Is a Gmail connector on at claude.ai/customize/connectors?")


def _saved(path: str, since: float) -> bytes:
    """Read and remove a file that the CLI saved. A stranger can write text that looks like the line
    of the CLI, so permit only a new file in the place where the CLI saves results."""
    root = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude")).resolve() / "projects"
    full = Path(path).resolve()
    if not (full.is_relative_to(root) and full.parent.name == "tool-results" and full.name.startswith("mcp-")
            and full.is_file() and full.stat().st_mtime >= since):
        raise ValueError("not a saved result")
    data = full.read_bytes()
    full.unlink()
    return data


def _files(raw: object, since: float) -> Iterator[bytes]:
    """Find the files in a tool result: MCP content blocks, API content blocks, JSON text or a saved file."""
    if isinstance(raw, str):
        if saved := SAVED.findall(raw):
            yield from (_saved(p, since) for p in saved)
        elif raw.lstrip()[:1] in ("{", "["):
            yield from _files(json.loads(raw), since)
    elif isinstance(raw, list):
        for item in raw:
            yield from _files(item, since)
    elif isinstance(raw, dict):
        for key in ("data", "blob"):
            if isinstance(raw.get(key), str):
                text = raw[key].translate({ord("-"): "+", ord("_"): "/"}).rstrip("=")
                yield base64.b64decode(text + "=" * (-len(text) % 4), validate=True)
        inner = raw.get("resource")
        if isinstance(inner, dict) and isinstance(inner.get("text"), str):
            yield inner["text"].encode()
        for key in ("content", "source", "resource", *(["text"] if raw.get("type") == "text" else [])):
            yield from _files(raw.get(key), since)


def download(server: str, message_id: str, filename: str) -> bytes:
    since = time.time() - 1
    raw = fetch(DOWNLOAD, {"messageId": message_id, "filename": filename}, server)[server]
    try:
        [data] = _files(raw, since)
    except (ValueError, OSError, RecursionError):
        blocks = raw if isinstance(raw, list) else [raw]  # log the form only, not the contents
        store.audit("attachment_form_unknown", form=[
            sorted(b) if isinstance(b, dict) else type(b).__name__ for b in blocks[:10]])
        raise UserError("Gmail did not give this attachment in a form that I can read. Open it in the email.")
    return data
