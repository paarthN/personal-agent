# Setup
macOS only. You need [uv](https://docs.astral.sh/uv/), an Anthropic API key or Claude Code with a plan, and Google Chrome for website tasks.

## Start
1. `uv sync`
2. Choose a sign-in:
   - API key, which is what Anthropic [asks for](https://code.claude.com/docs/en/legal-and-compliance) with the Agent SDK. Put it in `~/.agent/anthropic_api_key` and run `chmod 600` on that file. You pay for each use. The connectors do not load, so the agent cannot search or read Gmail, find promises in sent mail, or use Drive, Notion and Slack. Texts, calendar, files, to-dos and web still work.
   - Your own Claude Code sign-in. All features work, but Anthropic does not clearly permit this use ([details](../SPEC.md#sign-in-risk)).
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
- **Canvas**: in Canvas, make a token (Account > Settings > New Access Token) and put it in `~/.agent/canvas_token`. Put the address of your Canvas site, such as `canvas.example.edu`, in `~/.agent/canvas_host`.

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
3. `uv run agent-bridge`, then text yourself. To start it at login: `launchd/install.sh bridge`.

### Give the agent its own contact
Without this, you text yourself. With it, the agent is a separate person in Messages, and its texts alert your phone.

1. Make a new Apple account for the agent.
2. In System Settings > Users & Groups, add a standard Mac user with the account name `agent`.
3. In your own user, run `launchd/install.sh sender`.
4. Sign in as `agent`, and sign in to Messages with the new Apple account. Then run in Terminal:
   `python3 /Users/Shared/personal-agent/sender.py install <your own number or Apple ID>`.
   Allow access to Messages. You must get a text on your phone.
5. Run `python3 /Users/Shared/personal-agent/sender.py test`, and go back to your own user with fast user switching. Do not log out `agent`. You must get a second text.
6. In your own user, put the new address and the Mac user in `~/.agent/agent_handle`, for example `my.agent@icloud.com agent`. The bridge reads it at once.
7. On your phone, save the address as a contact with a name and a photo, and text it.

After a restart, sign in to `agent` one time. Until then, the agent's texts come in the chat with yourself, and you still text the agent's contact.

## Tests
- `uv run pytest`: fakes only.
- `uv run python evals/run.py 4`: real Claude, fake data. It uses plan limits.
- `.claude/hooks/gate.py` runs the tests when Claude Code stops or completes a task. `gate.json` lists the tests that each phase needs.
