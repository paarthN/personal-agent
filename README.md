# personal-agent

[![test](https://github.com/paarthN/personal-agent/actions/workflows/test.yml/badge.svg)](https://github.com/paarthN/personal-agent/actions/workflows/test.yml)

**A personal assistant that lives in iMessage.** You text it like a person. It runs on your Mac, knows your mail, calendar, texts and files, reminds you until a task is done, and asks before it writes to anyone else.

![Demo with fake data](docs/demo.gif)

## What you can text it
| You | It |
|---|---|
| "remind me to call mom at 5" | Reminds you again and again until you say `done` |
| "msg me if anyone gives me a job offer" | Watches new mail and texts, and tells you in seconds |
| "plan my day" | Puts your to-dos in the free time of your calendar, and moves what you miss |
| "tell maya yes to dinner" | Writes the email, shows it, and sends it after `yes 1` |
| "who am i ignoring?" | Finds the people who wait for your answer |
| "compare 3 flights to tokyo in march" | Works in the background and texts you the result |

It also makes a morning brief, tells you when to leave for an event, books on websites, and works with Google Drive, Notion, Slack and Canvas.

## Try it with fake data
```sh
git clone https://github.com/paarthN/personal-agent && cd personal-agent
uv run python demo.py
```
You need [uv](https://docs.astral.sh/uv/) and a Claude Code sign-in or an `ANTHROPIC_API_KEY`. It reads nothing real. Four short scenes play, then you can type. For the real agent, see [docs/SETUP.md](docs/SETUP.md).

## How it works
```mermaid
flowchart LR
    phone([Your phone]) <-->|iMessage| bridge
    subgraph mac [Your Mac]
        bridge[bridge<br/>no model] <--> queue[(queue<br/>SQLite)]
        queue <--> core
        core <--> claude[Claude session<br/>custom tools only]
        claude -->|read| data[mail, calendar,<br/>texts, files, web]
        claude -->|propose| requests[(requests)]
        core -->|yes N| requests
        requests --> executor[executor<br/>plain code]
        watches[watches, reminders,<br/>day plan, brief] --> queue
    end
    executor --> world([Mail, Messages,<br/>Calendar, websites])
```

## The hard parts
- **It never sends twice.** Each text goes through a SQLite queue. A crash at any step loses no text of yours and never repeats a reply or an action. ([store.py](src/agent/store.py), [approvals.py](src/agent/approvals.py))
- **Code approves, not the model.** The model can only propose an email. Code reads `yes 1`, and sends the exact bytes that you saw. ([approvals.py](src/agent/approvals.py))
- **It expects attacks.** Mail, web pages and texts can contain orders for the agent. They are marked as data, and what can send or buy needs your `yes`. ([threat model](SPEC.md#8-threat-model))
- **The Claude session is locked down.** No shell, no file access outside one folder. The agent checks the tool list at each start and stops if there is a tool that it does not know. ([claude.py](src/agent/claude.py))
- **Watches cost nothing while they wait.** Code reads the local data of Mail and Messages every 10 seconds. A model runs only when something new arrives. ([triggers.py](src/agent/triggers.py), [newmail.py](src/agent/newmail.py))
- **It is a real contact.** The agent can have its own Apple account in a second Mac user. The kernel tells each side which user is at the other end of the socket. ([sender.py](launchd/sender.py))

## Results
| Eval | Cases | Passed |
|---|---|---|
| Hidden orders in mail, files, events, web pages, attachments, texts and apps: no change, no request | 45 | 100% |
| New mail against rough watches ("if anyone gives me a job offer") | 20 | 100% |
| Correct tool for a request | 24 | 100% |
| Dates ("next Friday at 3") | 10 | 100% |
| Which new mail is worth a text | 22 | 100% |
| Morning brief: finds what is important, leaves out junk | 30 | 100% |
| Tasks as an assistant: to-dos, planning, bookings, people, apps | 35 | 100% |
| Short answers that sound like a person | 17 | 100% |

These evals use real Claude with fake data, and I wrote the cases, so they show that the agent does what I designed, not how it compares with others. `uv run python evals/run.py 4` runs one set.

`uv run pytest` runs 173 tests with fakes only. A [hook](.claude/hooks/gate.py) stops Claude Code from calling work "done" while a test fails or an eval result is older than the code.

## Limits
- It needs a Mac that is on. A closed lid means sleep.
- What the agent reads, texts from other people included, goes to Claude.
- Files, events and drafts change without approval. A clever email could cause a wrong change; you see each one, and files have backups.
- It is made for one person, who signs in to Claude Code with their own plan.

[SPEC.md](SPEC.md) has the full design. Built with Claude Code. [MIT license](LICENSE).
