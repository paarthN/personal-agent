# personal-agent

[![test](https://github.com/paarthN/personal-agent/actions/workflows/test.yml/badge.svg)](https://github.com/paarthN/personal-agent/actions/workflows/test.yml)

You text a friend "yeah ill send it tonight" and then you don't, because no to-do app was reading that conversation. This one is. It runs on your Mac, notices when you promise something in a text or an email, and bugs you about it over iMessage until you say `done`.

![A promise made in a text, the reminder at 7 PM, and the email that goes out after a yes](docs/demo.gif)

The people and messages in the video are fake. The agent's replies come from a real run of [demo.py](demo.py), trimmed to fit ([mp4 version](docs/demo.mp4)).

## Try it

```sh
git clone https://github.com/paarthN/personal-agent && cd personal-agent
uv run python demo.py
```

The demo plays a few scenes with made-up mail, texts and files, then lets you type. It never opens your real data. You need [uv](https://docs.astral.sh/uv/) and either a Claude Code sign-in or an `ANTHROPIC_API_KEY`. Setting it up on your own Mac takes longer because of the macOS permissions, and [docs/SETUP.md](docs/SETUP.md) walks through that.

## What it does with a promise

Every 15 minutes between 8 AM and 11 PM it looks at the chats where you wrote something new (iMessage, SMS and WhatsApp) and at the mail you sent. "I'll bring the charger tomorrow" becomes a to-do with a date. "We should hang out sometime" doesn't. You get a text saying what it saved, so you can tell it to forget the ones it got wrong.

When the reminder comes, you can hand the job back. Tell it to email Maya the list from your notes and it finds the file, writes the email and shows it to you. Nothing goes out until you reply `yes 1`.

You can also just text it things. It handles calendar events, reminders, research, website bookings and "msg me if anyone gives me a job offer". It plans your day around your calendar, tells you who's still waiting on a reply, and emails you a summary each morning. [SPEC.md](SPEC.md) has the whole list.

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
        watches[promises, reminders,<br/>watches, brief] --> queue
    end
    executor --> world([Mail, Messages,<br/>Calendar, websites])
```

The model has no way to send anything to another person. It can only write a request, and ordinary code reads your `yes 1` and sends the exact bytes you were shown ([approvals.py](src/agent/approvals.py)). I set it up this way because the agent reads email from strangers, and some of that email will try to give it orders. The Claude session also has no shell and can't touch files outside one folder. If a tool it doesn't recognize shows up at startup, it refuses to run.

Crashes were the other thing to get right, since sending the same email twice is worse than not sending it. Every message goes through a SQLite queue, and if the process dies halfway through a send, the agent tells you it isn't sure what happened and won't retry by itself ([store.py](src/agent/store.py)).

It can have its own Apple account, in a second user on the same Mac, so it shows up on your phone as a separate contact ([sender.py](launchd/sender.py)).

## Does it catch them?

I tested it on 44 invented conversations and emails, run against real Claude. 21 contain a promise and 23 only look like they might: jokes, vague plans, promises made by the other person, things already done. It found all 21 and flagged none of the 23.

A second test puts 33 of the text conversations through in one go, which is what happens when you open your laptop after a day away. The first run missed every promise. The code only looked at the last eight chats and marked the rest as read. That's fixed. It now gets 32 or 33 right depending on the run, and the one it sometimes misses is "i got the cake", which is a promise only if you squint.

These are small tests with made-up data, so expect real chats to be messier. The cases are in [evals/run.py](evals/run.py) if you want to add harder ones, and `uv run python evals/run.py 13` runs them. Other suites cover things like prompt injection (45 attacks, none got through), dates and picking the right tool. There are also 174 unit tests that run without Claude (`uv run pytest`).

## Before you use it

Your Mac has to be awake. If you close the lid, the agent stops, then catches up when you open it again.

Whatever it reads goes to Claude, and that includes texts other people sent you.

Files, calendar events and drafts change without asking first. It tells you about each change and keeps backups of files, but a cleverly written email could still talk it into a bad edit. The [threat model](SPEC.md#8-threat-model) covers this and the other risks I know about.

It's built for one person. You can run it on your own API key, which is what Anthropic asks for with the Agent SDK, but then it can't read Gmail, because that goes through the connectors in a Claude account. With your own Claude Code sign-in everything works, though Anthropic doesn't clearly allow it for this. [SPEC.md](SPEC.md#sign-in-risk) has the details.

[MIT license](LICENSE)
