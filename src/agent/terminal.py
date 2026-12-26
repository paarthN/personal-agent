"""Terminal chat channel. It only touches the queue."""
import sys
import threading
import time
import uuid

from agent import store

CHANNEL = "terminal"


def print_replies(db) -> None:
    while reply := store.claim_reply(db, CHANNEL):
        print(f"🤖 {reply['text']}", flush=True)
        store.mark_sent(db, reply["id"])


def _printer() -> None:
    db = store.open_db()  # SQLite connections stay in one thread
    while True:
        print_replies(db)
        time.sleep(0.2)


def main() -> None:
    db = store.open_db()
    threading.Thread(target=_printer, daemon=True).start()
    try:
        for line in sys.stdin:
            if line.strip():
                store.add_text(db, CHANNEL, str(uuid.uuid4()), line.strip())
    except KeyboardInterrupt:
        pass
