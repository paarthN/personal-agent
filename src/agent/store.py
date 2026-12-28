"""SQLite queue between the chat channels and the core."""
import fcntl
import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS inbox(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  channel TEXT NOT NULL,
  guid TEXT NOT NULL UNIQUE,
  text TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'new',            -- new, done
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS outbox(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  channel TEXT NOT NULL,
  reply_to INTEGER UNIQUE REFERENCES inbox(id), -- NULL: the agent starts the message
  text TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'new',            -- new, sending, sent
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS requests(
  id INTEGER PRIMARY KEY AUTOINCREMENT,         -- AUTOINCREMENT: numbers are never used again
  kind TEXT NOT NULL,
  payload TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'pending',        -- pending, executing, done, failed, unknown, expired, rejected
  created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS schedules(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task TEXT NOT NULL,
  rule TEXT NOT NULL,                           -- JSON from schedule.make_rule
  next_run TEXT NOT NULL,                       -- local time without a zone
  state TEXT NOT NULL DEFAULT 'active',         -- active, done, cancelled
  created_on TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS todos(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  text TEXT NOT NULL,
  due TEXT NOT NULL DEFAULT '',                 -- local date, or date and time, or empty
  remind_at TEXT NOT NULL DEFAULT '',           -- local time without a zone, or empty: no reminder
  nags INTEGER NOT NULL DEFAULT 0,              -- reminders sent since I set the time
  state TEXT NOT NULL DEFAULT 'open');          -- open, done, dropped
CREATE TABLE IF NOT EXISTS jobs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'running',        -- running, done, failed, stopped
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS watches(             -- "text me when ..."
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  what TEXT NOT NULL,
  sources TEXT NOT NULL,                        -- JSON list: mail, texts
  once INTEGER NOT NULL,
  state TEXT NOT NULL DEFAULT 'active');        -- active, done, removed
CREATE TABLE IF NOT EXISTS alerts(              -- one for each near event
  key TEXT PRIMARY KEY, at TEXT NOT NULL, start TEXT NOT NULL, text TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'new');           -- new, sent
CREATE TABLE IF NOT EXISTS seen(key TEXT PRIMARY KEY, at REAL NOT NULL);  -- mail that watch.py judged
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

# Columns that an older database does not have.
WATCH = {"label": "TEXT NOT NULL DEFAULT ''"}          # short name that I see
PLAN = {"minutes": "INTEGER NOT NULL DEFAULT 0",       # estimate; 0: not known
        "plan_at": "TEXT NOT NULL DEFAULT ''",         # start of the block in the day plan, local time
        "plan_started": "INTEGER NOT NULL DEFAULT 0",  # 1: I got the text at the start
        "moves": "INTEGER NOT NULL DEFAULT 0"}         # times that code moved the block


def home() -> Path:
    path = Path(os.environ.get("AGENT_HOME", Path.home() / ".agent"))
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def open_db(path: Path | None = None) -> sqlite3.Connection:
    db = sqlite3.connect(path or home() / "queue.db", isolation_level=None, timeout=10)
    db.row_factory = sqlite3.Row
    with open(home() / "setup.lock", "w") as lock:
        # SQLite does not wait if two processes change to WAL at the same time.
        fcntl.flock(lock, fcntl.LOCK_EX)
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA)
        for table, columns in (("todos", PLAN), ("watches", WATCH)):
            for name in columns.keys() - {r["name"] for r in db.execute(f"PRAGMA table_info({table})")}:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {columns[name]}")
    return db


def add_text(db, channel: str, guid: str, text: str) -> bool:
    """Queue my text. Return False if this guid is already in the queue."""
    return db.execute("INSERT OR IGNORE INTO inbox(channel, guid, text) VALUES (?, ?, ?)",
                      (channel, guid, text)).rowcount == 1


def next_text(db) -> sqlite3.Row | None:
    return db.execute("SELECT * FROM inbox WHERE state = 'new' ORDER BY id LIMIT 1").fetchone()


def finish(db, text: sqlite3.Row, reply: str) -> None:
    """Store the reply and close the text together. A crash keeps both or neither."""
    db.execute("BEGIN IMMEDIATE")
    with db:
        db.execute("INSERT OR IGNORE INTO outbox(channel, reply_to, text) VALUES (?, ?, ?)",
                   (text["channel"], text["id"], reply))
        db.execute("UPDATE inbox SET state = 'done' WHERE id = ?", (text["id"],))


def claim_reply(db, channel: str) -> sqlite3.Row | None:
    """Mark a reply 'sending' before the send. A crash can lose it, but never send it twice."""
    rows = db.execute(
        "UPDATE outbox SET state = 'sending' WHERE id = (SELECT id FROM outbox"
        " WHERE channel = ? AND state = 'new' ORDER BY id LIMIT 1) RETURNING id, text",
        (channel,)).fetchall()
    return rows[0] if rows else None


def mark_sent(db, reply_id: int) -> None:
    db.execute("UPDATE outbox SET state = 'sent' WHERE id = ?", (reply_id,))


def get_setting(db, key: str, default: str = "") -> str:
    row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(db, key: str, value: str) -> None:
    db.execute("INSERT INTO settings VALUES (?, ?)"
               " ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))


def push(db, text: str, key: str, value: str) -> None:
    """Queue a message that the agent starts, and save a setting with it."""
    db.execute("BEGIN IMMEDIATE")
    with db:
        add_out(db, text)
        set_setting(db, key, value)


def add_out(db, text: str) -> None:
    db.execute("INSERT INTO outbox(channel, text) VALUES (?, ?)", (get_setting(db, "last_channel", "terminal"), text))


def note(db, line: str) -> None:
    """Tell the model with the next text what the app did. It trusts these lines: put no text from strangers in them."""
    notes = [*get_setting(db, "app_notes").splitlines(), " ".join(line.split())]
    set_setting(db, "app_notes", "\n".join(notes[-10:]))


class UserError(Exception):
    """An error with a message that is safe to show."""


def audit(event: str, **fields) -> None:
    """Append one line to the log."""
    line = json.dumps({"time": datetime.now().astimezone().isoformat(), "event": event, **fields},
                      ensure_ascii=False)
    fd = os.open(home() / "audit.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as f:
        f.write(line + "\n")
