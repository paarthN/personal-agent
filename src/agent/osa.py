"""One way to run osascript. Data goes in argv, never in the script text."""
import subprocess

from agent.store import UserError

TIMEOUT = 60


class OsaTimeout(UserError):
    """The script did not end in time. A change could be complete or not."""


def osascript(script: str, *args: str, js: bool = False) -> str:
    cmd = ["/usr/bin/osascript", *(["-l", "JavaScript"] if js else []), "-", *args]
    try:
        r = subprocess.run(cmd, input=script, capture_output=True, text=True,
                           encoding="utf-8", timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        raise OsaTimeout("The Mac app did not answer in time.")
    if r.returncode != 0:
        if "-1712" in r.stderr:  # the app itself timed out
            raise OsaTimeout("The Mac app did not answer in time.")
        if "-1743" in r.stderr:
            raise UserError("macOS blocks access. Allow it in System Settings > Privacy & Security > Automation.")
        if "NO_CALENDAR_ACCESS" in r.stderr:
            raise UserError("macOS blocks access. Allow it in System Settings > Privacy & Security > Calendars.")
        raise UserError("The Mac app gave an error: " + r.stderr.strip()[-200:])
    return r.stdout.removesuffix("\n")
