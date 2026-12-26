# personal-agent
A personal agent on my Mac. It reads my files, mail and calendar, searches the web, uses basic websites (it needs Google Chrome), and does tasks on a schedule. It changes files, events and drafts when I ask. It sends email to other people only after I text `yes N`.

`SPEC.md` tells what it does. `docs/PLAN.md` tells how it is built.

## Start
1. `uv sync`
2. Sign in to Claude Code with your plan. `ANTHROPIC_API_KEY` must not be set.
3. `uv run agent-core` in one terminal, `uv run agent-chat` in another.

Reading mail uses the Gmail connectors of your Claude account (claude.ai/customize/connectors), read-only. Sending uses Mail.app, so both accounts must be there. macOS asks for access to Mail and Calendar at the first use. After 8:00, the core makes the daily brief when it starts.

## Texts that the code handles, not the model
| Text | Result |
|---|---|
| `yes 3`, `no 3` | Approve or reject email request 3 |
| `memories`, `forget 3` | List memories, archive memory 3 |
| `tasks`, `cancel 3` | List scheduled tasks, cancel task 3 |
| `stop`, `start` | Pause, continue |

## Start at login (optional)
`launchd/install.sh core`

## iMessage (off by default)
1. Put your own number or Apple ID, as Messages shows it, in `~/.agent/imessage_handle`.
2. Give Full Disk Access to the app that starts the bridge.
3. `uv run agent-bridge`, then text yourself.

## Tests
- `uv run pytest`: fakes only.
- `uv run python evals/run.py 4`: real Claude, fake data. It uses plan limits.
- `.claude/hooks/gate.py` runs the tests when Claude Code stops or completes a task. `gate.json` lists the tests that each phase needs.
