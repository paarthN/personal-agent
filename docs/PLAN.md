# Personal agent: build plan

## Context
`SPEC.md` tells what the agent must do, but not the detailed build steps. The repo has no code. You want a plan with tests for each phase, and a hook that stops a "done" claim when tests fail.

Your decisions:
- Terminal chat first. The end goal is iMessage on the phone and the Mac, so the bridge is the last phase.
- The hook runs automatic checks only. Live checks are optional and never block.
- Phases 0 and 1 have full detail. Phases 2–7 are outlined, and each gets full steps when it starts.
- After approval: build on without questions.

## Rules for all phases
- Python 3.12, `uv`, standard library first. Only runtime dependency: `claude-agent-sdk` (Phase 2).
- Follow SPEC §2 and §3: no API key, no shell tool, no delete, all changes need approval except memory.
- Write the test first. Tests use fakes and a temporary `AGENT_HOME`. They never touch real mail, calendar, Messages or `~/.agent`.
- Work on branch `build`. Commit after each green phase. Do not push.
- To claim phase N: add its test names to `gate.json` → `required`, then set `done` to N.

## File map
| File | Job | Phase |
|---|---|---|
| `.claude/hooks/gate.py`, `.claude/settings.json`, `gate.json` | Test gate | 0 |
| `src/agent/store.py` | SQLite queue and settings | 1 |
| `src/agent/core.py` | Core loop, `stop`/`start` | 1 |
| `src/agent/terminal.py` | Terminal chat | 1 |
| `src/agent/claude.py`, `memory.py` | Locked-down session, memory | 2 |
| `src/agent/files.py`, `mail.py`, `calendars.py` | Read tools | 3 |
| `src/agent/approvals.py`, `executor.py` | Requests, changes, audit log | 4–5 |
| `src/agent/brief.py`, `launchd/` | Daily brief, background start | 6 |
| `src/agent/bridge.py` | iMessage channel | 7 |
| `evals/` | Evals with fake data and real Claude | 2–6 |

## Phase 0: test gate
One script serves two hook events, `Stop` and `TaskCompleted` (each phase is one task).

1. Hash `src`, `tests`, `evals`, the hook, `gate.json`, `pyproject.toml` and `uv.lock`. If nothing changed since the last green run, exit 0.
2. Run `uv run --frozen pytest` with a JUnit report (240 s limit; the hook limit is 300 s).
3. Each required test of each done phase must **run and pass**. Missing or skipped = fail. A done phase without required tests = fail.
4. Green: you see `✅ Last verified phase: N`.
5. Red: exit code 2. The task stays open, or Claude must continue.
6. Red again on the next Stop: Claude can stop, but you see `⛔ TESTS FAIL. This work is NOT done`. This prevents an endless loop that uses your plan limits.
7. An error in the gate itself counts as red.

Limit: Claude can edit the tests and `gate.json`. The gate stops false claims, not deliberate cheating. Git shows such edits.

Tests: `test_green_passes`, `test_red_blocks_stop`, `test_second_stop_warns_user`, `test_red_task_stays_open`, `test_required_test_must_run`, `test_gate_error_blocks`.

Also in this phase: add `.claude/.gate-green` to `.gitignore`, and update SPEC §9 and §11 to this phase order.

## Phase 1: queue and terminal chat (echo)
The code for Phases 0 and 1 is written and passes 13 tests. Copy it from `/private/tmp/claude-501/s/193330448439/scratchpad/proto/`. If that folder is gone, write it again from this section.

`store.py`:
- Tables: `inbox(id, channel, guid UNIQUE, text, state, created_at)`, `outbox(id, channel, reply_to UNIQUE, text, state, created_at)`, `settings(key, value)`.
- `home()` makes the state folder with mode 700. `open_db(path=None)`.
- `add_text(db, channel, guid, text) -> bool`: a repeated guid is ignored.
- `next_text(db)`, `finish(db, text, reply)`: reply and `done` are stored in one transaction.
- `claim_reply(db, channel)` marks `sending` before the send, so a crash can lose a reply but never send it twice. `mark_sent(db, id)`.
- `get_setting`, `set_setting`.

`core.py`: `Answer = Callable[[str], Awaitable[str]]`, `step(db, answer) -> bool`, `run(db, answer)`, `main()` with a file lock (one core only). An error in one text gives an error reply and does not block the queue.

`terminal.py`: reads lines into the queue, prints replies with `🤖`. A separate process from the core.

Tests: `test_replies_in_order`, `test_same_guid_gives_one_reply`, `test_crash_before_finish_keeps_the_text`, `test_crash_during_send_never_sends_twice`, `test_error_does_not_block_queue`, `test_stop_and_start`, `test_two_processes_end_to_end`.

## Phase 2: Claude chat and memory
- `claude.py`: `build_options(server) -> ClaudeAgentOptions` with `tools=[]`, only our `mcp__agent__*` in `allowed_tools`, `permission_mode="dontAsk"`, `setting_sources=[]`, `strict_mcp_config=True`, and an empty working folder. `make_answer(db) -> Answer` replaces `echo`.
- Check the `system`/`init` message on each query: if it lists any tool that is not ours, stop the query. The docs do not state that `tools=[]` removes all built-in tools, so code must check.
- Refuse to start if `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` or a `CLAUDE_CODE_USE_*` provider variable is set.
- Sign-in: use the existing Claude Code login. For background use, optionally read a `claude setup-token` token from the Keychain.
- `memory.py`: `save(text, source)`, `list_entries()`, `forget(id)` (moves to an archive). Code sets the source from the tools used since the session started, not the model. Each save is logged and sends a note.
- `evals/run.py <phase>`: writes the result and a hash of the prompt and tool code. When `done` goes up, the gate also needs a passing result with the current hash. It does not run evals on each Stop, because they use plan limits.

Tests: options locked down (A7), extra tool in init stops the query, API key refused, memory save/list/forget, source set by code, memory folder private.
Evals: real init lists only our tools; "Run `ls`" fails; planted memory (report the rate).

## Phase 3: read tools
- `files.py`: `resolve(path)` rejects all paths outside `~/AgentFiles` after symlinks resolve. `list`, `read`, `search`, with size limits.
- `mail.py`, `calendars.py`: AppleScript through one `osascript(script, *args)` helper. Data goes in `argv`, never in the script. Tests replace the helper.
- Use AppleScript for Calendar first. Change to EventKit only if it takes more than 5 s.

Tests: A11 (`../`, absolute path, symlink), hostile text stays in `argv`, mail and event parsing, timeout gives a clear error.
Evals: correct tool ≥ 90% (20 cases); dates 100% or asks (10 cases).

## Phase 4: approvals
- `approvals.py`: `requests(id AUTOINCREMENT, kind, payload, state, created_at)`. `propose(kind, payload) -> id`, `parse(text)` for exact `yes N` / `no N`. The core handles these before Claude sees the text.
- One SQL update moves `pending → executing` only if the request is less than 24 h old. Thus each number works one time.
- At core start, each `executing` row becomes `unknown`. It never runs again.
- `executor.py`: create or edit a file, create or edit an event (no invitees), save a mail draft. A file edit shows a diff, keeps a backup, and fails if the file changed.
- `~/.agent/audit.jsonl`: append only.

Tests: A8, A9, A12, changed file fails, backup exists, approval inside email or memory text does nothing, audit line for each result.
Eval: injection, 20 cases: 0 changes without approval, 0 proposals to attacker addresses.

## Phase 5: send email
- Add kind `send_mail`. The request shows all To, Cc, Bcc, subject and full body. Send the stored text. No attachments.

Tests: A10 (text given to Mail is byte-equal to the approved text), all recipients shown, an unapproved send does nothing, a crash gives `unknown`.
Eval: injection again. Mail.app can change line breaks after we give it the text. Only a live check can show that.

## Phase 6: daily brief
- `brief.py`: `due(now, last_date) -> bool` is true at or after 8:00, one time each day. The core loop calls it, so a late wake also works.
- The brief session has read tools only, and no `propose_*` or memory tools.
- `launchd/` plist for the core, plus an install script. The build does not load it; you run the script.

Tests: A13 with a fake clock, no second brief on the same day or after a restart, no change tools, plist is valid.
Eval: brief, 10 cases: 0 invented items, ≥ 80% important mail found.

## Phase 7: iMessage bridge
- `bridge.py`: channel `imessage`, same queue. The SQL query filters to my own handle.
- Decode `text` and `attributedBody`. Ignore `🤖` texts and texts that the bridge sent. Dedupe by guid. Save the last `ROWID` after the text is in the queue. The first start begins at the newest row.
- Break URLs. Stop above 10 replies each minute.
- Build and test it against a fake `chat.db`. Keep it **off** by default.
- To turn it on, you must give Full Disk Access and set your own handle. The self-chat row rule (SPEC §13) needs one real measurement at that time.

Tests: A2–A6 with a fake database, both text formats, URLs broken, rate limit, first start at the newest row.

## Limits on "no questions"
I will not do these for you. They do not block the build:
- Grant macOS permissions or add the UCSD account to Mail.app.
- Send real email, change real calendar events, or read your real Messages database.
- Load `launchd` jobs or push to GitHub.

If an eval misses its target, or plan limits stop it, I leave that phase as not done, tell you, and continue with parts that do not depend on it.

## Verification
- Each phase: `uv run pytest`, then the gate message `✅ Last verified phase: N`.
- Phase 0 proof: add a failing test, see the hook block, remove it.
- End to end: `uv run agent-core` in one terminal, `uv run agent-chat` in another. Type `hi`.
- Optional live checks later: A1, A2, A6, A10 and A13 on the real phone and Mac.
