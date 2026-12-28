"""Keep this Mac awake while the core runs, so reminders and texts are on time.

It stops only the idle sleep: the display still goes dark. A closed lid still means sleep."""
import asyncio
import os
import re
import subprocess

from agent import store

EVERY = 60
FLOOR = 25  # percent. Below it, on battery, the Mac can sleep


def allowed(text: str) -> bool:
    """Read `pmset -g batt`. A Mac without a battery shows no percentage."""
    charge = re.search(r"(\d+)%", text)
    return "'AC Power'" in text or not charge or int(charge[1]) >= FLOOR


def _power() -> str:
    try:
        return subprocess.run(["/usr/bin/pmset", "-g", "batt"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


async def loop(db) -> None:
    holder = None
    while True:
        on = allowed(await asyncio.to_thread(_power))
        if on and (holder is None or holder.poll() is not None):
            # -w: it ends with this process, also after a crash
            holder = subprocess.Popen(["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())])
        elif not on and holder:
            holder.terminate()
            holder.wait()
            holder = None
            store.add_out(db, f"🔋 The battery is below {FLOOR}%, so this Mac can sleep now. "
                              "Reminders can be late until you connect the power.")
        await asyncio.sleep(EVERY)
