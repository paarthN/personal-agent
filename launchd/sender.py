"""Sends the agent's texts from its own Apple account, so that the agent is a real contact.

It runs in a second Mac user that is signed in to that account in Messages. That user cannot read
the repo, so this is one file for /usr/bin/python3 with the standard library only.

    python3 sender.py install +15550100   the only address that can get texts (your own)
    python3 sender.py test                send a test text in 30 seconds
"""
import json
import os
import plistlib
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

FOLDER = Path("/Users/Shared/personal-agent-sender")
CONFIG = Path.home() / ".personal-agent-sender"
LABEL = "local.personal-agent.sender"
MAX_TEXT = 100_000
SEND = """
on run argv
  with timeout of 50 seconds
    tell application "Messages"
      set svc to 1st account whose service type = iMessage
      send (item 2 of argv) to participant (item 1 of argv) of svc
    end tell
  end timeout
end run
"""


def peer(conn):
    """The user id at the other end. macOS gives it, so a program cannot lie about it."""
    return struct.unpack_from("=II", conn.getsockopt(0, 1, 76))[1]  # SOL_LOCAL, LOCAL_PEERCRED


def send(to, text):
    done = subprocess.run(["/usr/bin/osascript", "-", to, text], input=SEND, capture_output=True, text=True, timeout=60)
    if done.returncode:
        raise RuntimeError(done.stderr.strip()[:300])


def handle(conn, to, allowed, send=send):
    """Answer one connection: {"text": ...} gives {"ok": true} or {"error": ...}."""
    if peer(conn) not in allowed:
        return
    conn.settimeout(10)
    try:
        data = b""
        while not data.endswith(b"\n"):
            part = conn.recv(65536)
            if not part or len(data) > MAX_TEXT:
                raise ValueError("the text is not complete or is too long")
            data += part
        send(to, json.loads(data)["text"])
        reply = {"ok": True}
    except Exception as e:  # one bad text must not stop the sender
        reply = {"error": "%s: %s" % (type(e).__name__, e), "refused": "(-1743)" in str(e)}  # refused: nothing was sent
        print(reply["error"], flush=True)
    try:
        conn.sendall(json.dumps(reply).encode() + b"\n")
    except OSError:
        pass


def serve():
    to = CONFIG.read_text().strip()
    # The owner of this file is the user who runs the agent. My own id is for `test`.
    allowed = {os.stat(__file__).st_uid, os.getuid()}
    FOLDER.mkdir(mode=0o755, exist_ok=True)
    path = FOLDER / "socket"
    if path.exists():
        path.unlink()
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(path))
        os.chmod(path, 0o666)  # `peer` decides who can use it
        server.listen()
        while True:
            conn, _ = server.accept()
            with conn:
                try:
                    handle(conn, to, allowed)
                except OSError as e:
                    print(e, flush=True)


def ask(text):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(70)
        conn.connect(str(FOLDER / "socket"))
        conn.sendall(json.dumps({"text": text}).encode() + b"\n")
        return conn.makefile().readline().strip()


def install(to):
    CONFIG.write_text(to + "\n")
    plist = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
    plist.parent.mkdir(parents=True, exist_ok=True)
    log = str(Path.home() / "Library/Logs/personal-agent-sender.log")
    # /usr/bin/python3 is the same file as /usr/bin/git and others, and macOS mixes up their permissions.
    python = os.path.realpath(sys.executable)
    plist.write_bytes(plistlib.dumps({
        "Label": LABEL, "ProgramArguments": [python, os.path.abspath(__file__), "serve"],
        "RunAtLoad": True, "KeepAlive": True, "StandardOutPath": log, "StandardErrorPath": log}))
    domain = "gui/%d" % os.getuid()
    subprocess.run(["launchctl", "bootout", domain + "/" + LABEL], capture_output=True)
    time.sleep(1)
    subprocess.run(["launchctl", "bootstrap", domain, str(plist)], check=True)
    time.sleep(2)
    print("If macOS asks for access to Messages, click Allow.")
    print(ask("Hi! I am your agent. This is my own number now."))


if __name__ == "__main__":
    command = sys.argv[1:]
    if command == ["serve"]:
        serve()
    elif command[:1] == ["install"] and len(command) == 2:
        install(command[1])
    elif command == ["test"]:
        print("Switch to your own Mac user now and lock your phone. The text goes out in 30 seconds.", flush=True)
        time.sleep(30)
        print(ask("Test: do you get an alert for this?"))
    else:
        sys.exit(__doc__)
