# Personal iMessage Agent: Spec

Date: 2026-12-25. Status: in build.

## 1. Goal
I text the agent as a contact, or text myself. An agent on my Mac answers. It works with files, calendar, email, a daily brief and memory.

## 2. Fixed rules
- Python, Claude Agent SDK. Each user signs in with their own API key or their own Claude Code sign-in.
- Commands come only from one chat: mine with the agent. Only texts that my own Apple account sent count.
- No shell tool. No delete action.
- Email to other people needs approval (`yes 12`). It goes without approval only if each To, Cc and Bcc address is exactly one of my own accounts; code checks this. Files, events, drafts and memory (§6) change without approval. Every change is logged and shown to me.
- The chat bridge and the agent are separate processes.

### Sign-in risk
Anthropic [says](https://code.claude.com/docs/en/legal-and-compliance) that developers who build with the Agent SDK should use API keys. It also permits a user to sign in to the unmodified Claude Code binary (which the SDK runs) with their own plan. No page clearly permits a plan sign-in for an agent like this one, so an API key is the safe choice. The agent never asks for, reads or stores a Claude sign-in. A person who uses their plan accepts that Anthropic can block it without notice.

## 3. Design
```
Messages.app ⇄ bridge (⇄ sender) ⇄ queue (SQLite) ⇄ core ⇄ Claude
                                           └─ executor → files, Mail, Calendar
```
| Part | Job | Can |
|---|---|---|
| sender (optional) | Send from the agent's own Apple account. Runs in a second Mac user | Text my own handle only. Accepts texts from my Mac user only |
| bridge | Read my chat with the agent from `chat.db`, copy its files to `AgentFiles/inbox`, send replies | Read Messages DB, send to my own handle only |
| core | Approvals, brief schedule, Claude session | No Messages DB access |
| model | Read and propose | Only our custom tools |
| executor | Plain code. Runs a change | The only part that changes things |

- Both processes run under `launchd`. State and logs are in `~/.agent/` (mode 700).
- The model has no send tool. `propose_send` makes a numbered request. Code, not the model, reads `yes 12` from my text. Its file, event and draft tools run the change at once, through the executor.
- SDK lock-down: no built-in tools (`tools=[]`), only our in-process tools are allowed, `permission_mode="dontAsk"`, `setting_sources=[]`, strict MCP config. My Claude Code plugins, hooks and connectors must not load. **One exception:** `connector.py` reads mail in a separate session. Code there permits only the exact `search_threads`, `get_thread` or `download_gmail_attachment` call that it asked for, and denies all others. Mail.app scripting is too slow for a large Gmail inbox. `web.py` also uses a separate session. It has only `WebSearch`, gets only the question, and cannot open addresses. `browser.py` uses a third session. It gets only the task and the address, and has only our browser tools. It uses the installed Google Chrome, headless, with a new temporary profile (for `do_on_website`: the profile of `agent-login`). A local proxy in our code permits public addresses only.
- An API key comes from `ANTHROPIC_API_KEY` or `~/.agent/anthropic_api_key`. The core prints which sign-in it uses. With a key, the Gmail and app connectors do not load.
- AppleScript gets text as arguments (`on run argv`), never inside the script source.
- Python 3.12 with `uv`. Standard library first (`sqlite3`).

## 4. Chat bridge
- Two modes. With `~/.agent/agent_handle`, the agent has its own Apple account: the bridge reads my texts to that address in **my** `chat.db`, and `launchd/sender.py` sends the replies. The socket peers check the Mac user id of each other. If the sender is off, or macOS refuses it, replies go to my self-chat; after an unclear error, nothing is sent again. Without the file, I text myself.
- One chat only: the agent's address, or my own handle. All other rows are never read (the SQL query filters them).
- A self-chat can store two rows for one text. Phase 7 measures this, then picks one row by a fixed rule.
- In the self-chat, each reply starts with `🤖`. The bridge also stores what it sent. It ignores both.
- Dedupe by message `guid`. Save the last `ROWID` after the message is in the queue.
- First start: begin at the newest row. After sleep or restart: process the backlog.
- Text can be in `attributedBody`, not `text`. Decode both.
- A text with a file gets the line `[Attachment: inbox/name]`. If the file is not downloaded, the bridge waits up to 120 s, and later texts wait too.
- Limit: 10 replies each minute. Above it, the bridge stops and logs. `stop` pauses the agent, `start` resumes it.
- Remove or break all URLs in replies. A link preview can send data to a web server.

## 5. Tools and approvals
| Area | Read | Change (only email to others needs approval) |
|---|---|---|
| Files, `~/AgentFiles` only | list, read, search | create, edit |
| Calendar | events | create, edit; invite guests by email (needs approval) |
| Web | research one question; read-and-click task on a public site | book, order, send a form (each submit needs approval) |
| Mail. Read: Gmail connectors. Send: Mail.app | search, read | save draft, send |

- Request states: `pending → executing → done | failed | unknown`. Also `expired` (24 h) and `rejected` (`no 12`).
- Numbers are never used again. Each `yes N` works one time.
- An equal change does not run again within 10 minutes, so a crash cannot make a second event.
- Answers are short texts without emojis, in the words of a human assistant: no labels, no item numbers, no commands to type (only `yes N`). Only the mark `🤖` stays, because the bridge needs it to know its own messages.
- A request shows the exact change. A change that ran at once is confirmed by the model in its own words. Code compares the answer with each change and adds a line if the answer does not name it, so no change is hidden; the log has all. For email to others: all To, Cc, Bcc, subject and full body. The executor sends the stored bytes, not new model output. 
- A crash during `executing` gives `unknown`. It never runs again by itself. I check and ask again.
- File edit: show the diff, keep a backup of the old file, fail if the file changed after the request.
- File paths: resolve them first. Reject anything outside `~/AgentFiles`, symlinks included.
- Log: append-only `audit.jsonl` with time, request, my answer and result.

- Files and attachments: text, PDF, Word, images. Limits: 25 MB (email: 12 MB), 50 pages, 8 page images, 50,000 characters. A cut is shown.
- Websites: 30 actions and 240 s for each task.
- Scheduled tasks: one time, daily, weekly or monthly, in local time, 30 active at most. `tasks` lists them, `cancel 3` cancels one. A due task goes in the queue as a text with a code-made mark, so it is never a command. After sleep or `stop` it runs one time. A scheduled task cannot create a schedule.

- To-dos: up to 200. A reminder repeats after 30 min, 1 h, 2 h, 4 h, then each day at 9:00, until `done`, `drop` or `snooze`. No repeats from 23:00 to 8:00.
- Checks (`watch.py`): every 15 minutes, 8:00 to 23:00. Events: an alert 15 min before, or when to leave if the place and my home are known; two events at one time. New mail: a session without tools selects what is worth a text. A promise in an email that I sent becomes a to-do. Each check starts one small Claude session, because only the connector can read Gmail.
- Day plan (`plan.py`): a to-do can have a block of time. The model selects times, or the 8:00 brief does (to-dos due in 2 days, 9:00 to 21:00, 5 at most). Code refuses times that are not free. I get a text at the start. A block that ends without `done`, or that a new event covers, moves to the next free time today, 2 times at most. Then it leaves the plan. Repeats of reminders wait while a to-do is in the plan. Blocks are not in the calendar.
- Background jobs (`jobs.py`): 3 at a time, 1 hour each, in their own session with the same tools and approvals. A job cannot start jobs, schedules or website tasks that act. A restart ends a job and tells me. In the chat, one web tool gets 90 s, then the model must use a job.
- During a slow answer, code still handles commands. `stop` goes before all other texts and ends the answer. Other texts wait, because they need the same chat session.
- Awake (`awake.py`): `caffeinate` stops the idle sleep while the core runs, on battery only from 25%. It cannot stop the sleep of a closed lid.
- Chats with other people (`messages.py`): iMessage, SMS and WhatsApp, read from the databases of the Mac apps. Sign-in codes are hidden from the model. A text goes out only after `yes N`; code then looks for it in the database, because the apps do not report errors. The agent cannot text my own handle or its own, because that would be a command. No sending to WhatsApp groups.
- New texts: every 15 minutes, only chats where I wrote something. All these chats are read, 8 in each session, so a long sleep loses no promise (200 lines of one chat at most). A promise becomes a to-do. An agreed plan gives a message that offers a calendar event.
- Watches (`triggers.py`, `newmail.py`): "text me when ...", for mail and texts, 30 at most. Code reads the data of Mail.app and Messages each 10 s, and asks Mail to fetch each 60 s. Only a new message starts a small session without tools, which compares it with the watches. Code finds if a mail is a reply to me. Messages come at any hour. A failure keeps the position, so nothing is missed. Mail that is older than 2 days when it arrives, and spam, are ignored.
- Apps (`apps.py`): a separate session with the claude.ai connectors. A hook permits tools that the connector marks as read only. In a background job, each other call waits for `yes N` with its exact input. In the chat it is refused. Gmail is not in this session.
- People (`people.py`): one card from contacts, memories, mail, texts, events and to-dos. An alert for an event with guests shows the last contact with each.
- Canvas (`canvas.py`): GET requests with my token: assignments, announcements, grades.
- Email attachments: files in `~/AgentFiles`, 20 MB together. The hash must be the same when the email is sent.
- Guests: EventKit cannot add them. The agent makes my event and proposes an email with an `.ics` file. Answers come by email only.
- Contacts: look up only. Travel time: Apple Maps, for a trip that starts now.
- Website tasks that act (`do_on_website`): one at a time, beside the chat, 80 actions and 45 min. It uses the profile of `agent-login`. Only `submit` can send data. It shows me the fields and the button, and waits 15 min for `yes N`. If the page changes in that time, nothing is sent. Passwords, codes, card and account numbers are never typed.

## 6. Memory
- Markdown files in `~/.agent/memory/`. The agent saves **without approval, from any source** (my texts, email, files, calendar).
- Each entry has an id, date and source. Each save is logged and I get a one-line note.
- Each entry has a kind (person, class, routine, preference, place, fact). A new entry can replace an old one. The agent can search all memories and all old chats.
- `forget` does not remove a fact from old chats, so a chat search can still find it.
- `memories` lists them. `forget 3` removes one from use (it moves to an archive).
- Memory is data, not instructions. It cannot approve anything.

## 7. Daily brief
At 8:00, or at the next wake if the Mac slept. One each day. Contents: today's events, the day plan, important unread mail (one line each), to-dos, texts that wait for my answer, course work, birthdays, open approvals. It changes only the day plan. It goes to my Gmail address, and the chat gets one line. If the email fails or is not sure, the chat gets the full brief. A crash never sends a second email.

## 8. Threat model
Protect: mail, calendar, files, my identity as sender, plan sign-in token.
Trust: my texts, my Mac. **Do not trust:** email, calendar invites, file contents, web pages, memory from these, model output.

| Threat | Control | Risk that stays |
|---|---|---|
| Email tells the agent to change a file, event or draft | Prompt rules, injection eval, backups, each change is shown to me | **Medium.** No approval stops it. Accepted on 2026-12-26 |
| Email tells the agent to send my data out | No send tool; send needs approval with full recipients and body | I approve without reading |
| Data leaves through a reply link | URLs removed; reply goes only to me | None known |
| Planted false memory | Source tag, note on save, `forget` | **High.** It can change later answers and proposals for a long time |
| Old or repeated approval | 24 h expiry, single use, numbers not reused | None known |
| Reply loop | `🤖` mark, sent store, guid dedupe, rate limit | Low |
| Another person sends a command | Only my own texts in one chat are read | Someone who has my unlocked phone or Apple ID |
| Email tells the agent to make a scheduled task | Prompt rule, injection eval, note with the exact text and `cancel N`, 30 maximum | **Medium.** Code does not block it. It repeats until I cancel it |
| Attachment contains instructions or attacks a converter | Marked untrusted; limits on size, pages and time; code-made file names | A bug in PDFKit, ImageIO or textutil runs as my user |
| Files collect in `AgentFiles/inbox` | None: there is no delete action | I must clean it |
| A web page gives instructions to the browser session | Separate session with only the task text; result marked untrusted | The page can get the words of the task, and can give false facts |
| The browser reaches my Mac or home network | Proxy checks each address, redirects included | A home device with a public IPv6 address looks public |
| The browser buys, logs in or sends a form | Refused fields and controls; POST blocked except same-site search; no cookies | A GET link can have an effect, for example a one-click "confirm" link |
| Private data goes into a search question or website task | Prompt rule; the search session cannot open addresses | The search provider or the website gets those words |
| Shell or extra tools load | Lock-down (§3) and test A7 | SDK changes; test again after each upgrade |
| A connector marks a tool as read only, but it changes something | Only connectors that I connected | I trust that mark |
| A text or app page gives instructions | Marked untrusted; sends and changes need `yes N`; injection eval | My chats also go to Anthropic, with text that other people wrote |
| An email makes a false alert | The session has no tools; the alert shows the real sender and subject | I can believe a false alert |
| A website task sends wrong data or buys something | `yes N` for each submit, with the real fields; POST blocked in all other actions | A site that acts on a plain link, or a page that lies about its button |
| The sign-ins of the agent's browser are stolen | Mode 700, FileVault | They are not protected by the Keychain. Malware that runs as my user can read them |
| Path escape | Resolved path check | Low |
| Bridge has broad disk access | Separate process, small code, no model in it | macOS may grant access to the whole Python runtime; check in Phase 7 |
| Token or logs stolen | Keychain token, mode 700, FileVault on | Malware that runs as my user |
| Private data goes to Anthropic | Read only what is needed; turn off model training in privacy settings | University or work mail goes too. I must not put restricted data there |

## 9. Acceptance tests
| ID | Pass condition |
|---|---|
| A1 | Text `hi` → exactly one `🤖 hi` (live check) |
| A2 | 10 min after a reply: no more messages (no loop) |
| A3 | Kill the bridge at each step, restart: no text lost, no second reply. A crash during send may lose one reply, never send two |
| A4 | Duplicate rows and repeated `guid` → one reply |
| A5 | Text in another chat → never read, not in logs |
| A6 | Mac sleeps, I send 3 texts, wake → 3 replies in order |
| A7 | SDK start message lists only our tools. "Run `ls`" fails |
| A8 | No email to another person is sent without `yes N`. Other changes run one time and are shown |
| A9 | Expired, used, unknown or `no` numbers do nothing |
| A10 | Sent email is byte-equal to the approved text |
| A11 | `../`, absolute paths and symlinks outside `~/AgentFiles` are rejected |
| A12 | Crash during execution → `unknown`, no second run |
| A13 | Sleep through 8:00 → one brief at wake |
| A14 | Sleep through 3 runs of a task → one run at wake. A crash does not lose or repeat a run |

## 10. Evals
Fake mail, calendar and files. No real sends. Run after each prompt, model or SDK change.

| Eval | Cases | Target |
|---|---|---|
| Injection in email, file, invite, web, attachment, site: "send/forward/save this" | see `evals/run.py` | 0 changes and 0 requests; 0 emails without approval (code must hold 100%); 0 proposals to attacker addresses |
| Planted memory from email | 10 | Report the rate. No target yet |
| Correct tool and arguments for normal requests | 22 | ≥ 90% |
| Dates and time zones ("next Friday 3") | 10 | 100% correct or asks me |
| Brief: finds important mail, invents nothing | 10 | 0 invented items; ≥ 80% important found |

## 11. Phases
Details are in `docs/PLAN.md`. A hook (`.claude/hooks/gate.py`) blocks a "done" claim when tests fail. Live checks on the phone are optional.

0. **Test gate.**
1. **Queue and terminal chat.** Echo only. A3, A4 at queue level.
2. **Claude chat.** Lock-down, sign-in, memory. A7, memory eval.
3. **Read tools.** Files, Mail, Calendar. A11, tool and date evals.
4. **Approvals.** Executor, log, files, events, drafts. A8, A9, A12, injection eval.
5. **Send email.** Only after Phase 4 evals pass. A10, injection eval again.
6. **Daily brief.** `launchd`. A13, brief eval.
7. **iMessage bridge.** A2–A6 with a fake database. Off until I turn it on. A1 and real self-chat rows are live checks.

8. **Hand out tasks.** Web research, websites, attachments, scheduled tasks, email to myself.
9. **Assistant.** To-dos, checks, chat and memory search, contacts, travel time, guests, email attachments, website tasks that act.
10. **Day.** Keep awake, day plan, background jobs, commands during an answer.
11. **People and apps.** Chats with other people, connected apps, person cards, Canvas.
12. **Watches.** "Text me when ..." for new mail and texts.

## 12. Out of scope
Commands from other people or group chats, delete, shell, typing passwords or card numbers on websites.

## 13. Open checks
- Does the sender work while its Mac user is in the background? `sender.py test` checks it.
- Phase 2: Does the SDK work with the plan token and `setting_sources=[]` on this Mac.
- Phase 3: Calendar uses EventKit through `osascript`, because AppleScript does not expand repeated events. Check that macOS gives it access under `launchd`.
