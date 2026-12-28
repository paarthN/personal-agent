# personal-agent
A personal agent on my Mac. It reads my files, mail and calendar, searches the web, uses basic websites (it needs Google Chrome), and does tasks on a schedule. It keeps my to-do list, reminds me until a task is done, and puts tasks in the free time of my day. Long work runs beside the chat. Every 15 minutes, from 8:00 to 23:00, it checks new mail and near events and texts me only if something needs me. It changes files, events and drafts when I ask. It sends email to other people only after I text `yes N`. The same is true for each form, booking or order on a website.

`SPEC.md` tells what it does. `docs/PLAN.md` tells how it is built.

## Start
1. `uv sync`
2. Sign in to Claude Code with your plan. `ANTHROPIC_API_KEY` must not be set.
3. `uv run agent-core` in one terminal, `uv run agent-chat` in another.

Reading mail uses the Gmail connectors of your Claude account (claude.ai/customize/connectors), read-only. Sending uses Mail.app, so both accounts must be there. macOS asks for access to Mail, Calendar and Contacts at the first use. After 8:00, the core makes the daily brief when it starts.

## Texts that the code handles, not the model
| Text | Result |
|---|---|
| `yes 3`, `no 3` | Approve or reject email request 3 |
| `memories`, `forget 3` | List memories, archive memory 3 |
| `tasks`, `cancel 3` | List scheduled tasks, cancel task 3 |
| `todos` | List open to-dos |
| `done`, `done 3`, `drop 3` | Close a to-do. No number: the one of the newest reminder |
| `snooze 1h`, `snooze 3 2d` | Remind me later (m, h, d) |
| `watches`, `unwatch 3` | List watches, stop watch 3 |
| `plan` | Events and planned to-dos of today |
| `jobs`, `stop 3` | List background jobs, stop job 3 |
| `stop`, `start` | Pause, continue. `stop` also ends the answer, jobs and website task that run now |

## Sign in to a website (for bookings and orders)
`uv run agent-login https://site.example`. Sign in, then quit that Chrome window. The agent never types passwords, codes or card numbers. It can use a card that the site already saved.

## Chats, apps and courses
- **iMessage and SMS**: the agent reads your chats and sends a text after `yes N`. The core needs Full Disk Access, as the bridge does. macOS asks for access to Contacts and Messages at the first use.
- **WhatsApp**: install WhatsApp from the App Store on this Mac and sign in. To send, WhatsApp comes to the front and the agent presses Return, so the screen must be unlocked, and macOS must permit Accessibility for this Python.
- **Google Drive, Docs, Sheets, Notion, Slack and others**: connect them at claude.ai/customize/connectors. The agent reads them at once. Each change runs in a background job and waits for `yes N`.
- **Canvas**: in Canvas, make a token (Account > Settings > New Access Token) and put it in `~/.agent/canvas_token`. For another university, put its host in `~/.agent/canvas_host`.

## Watches
Say it roughly: "msg me if anyone gives me a job offer". The agent looks for new mail and texts each 10 seconds and texts you at any hour. Mail.app must have both accounts, and the agent opens it again if you quit it. The spam folder is not read.

## Sleep
The core keeps this Mac awake, on battery only from 25% charge. The display still goes dark. **A closed lid still means sleep**, and then reminders come at the next wake.

## Leave-on-time alerts
Text your home address one time. Then alerts for events with a place say when to leave.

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
