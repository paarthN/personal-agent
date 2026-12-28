"""Stop and TaskCompleted hook. Red tests block the claim that work is done."""
import hashlib
import json
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GREEN = ROOT / ".claude" / ".gate-green"  # hash and phase of the last green run


def fingerprint(root=ROOT):
    files = [root / n for n in ("gate.json", "pyproject.toml", "uv.lock")]
    for d in ("src", "tests", "evals", ".claude/hooks"):
        files += sorted((root / d).rglob("*"))
    h = hashlib.sha256()
    for f in files:
        if f.is_file() and "__pycache__" not in f.parts:
            h.update(str(f.relative_to(root)).encode() + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest()


def eval_hash(root=ROOT):
    """Hash of all code that can change the behavior of the model."""
    h = hashlib.sha256()
    for f in [*sorted((root / "src/agent").glob("*.py")), *sorted((root / "evals").glob("*.py"))]:
        if f.name in ("claude.py", "tools.py", "memory.py", "approvals.py", "brief.py", "web.py", "browser.py", "todo.py", "watch.py", "plan.py", "jobs.py",
                      "apps.py", "messages.py", "people.py", "canvas.py", "triggers.py") or f.parent.name == "evals":
            h.update(f.name.encode() + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest()


def eval_problems(gate, last_done):
    """Check evals only when `done` goes up: they use plan limits."""
    phase = gate["done"]
    if phase <= last_done or phase not in gate.get("evals", []):
        return []
    path = ROOT / f"evals/results/{phase}.json"
    if not path.exists():
        return [f"Phase {phase}: no eval result. Run: uv run python evals/run.py {phase}"]
    result = json.loads(path.read_text())
    if result["hash"] != eval_hash(ROOT):
        return [f"Phase {phase}: the eval result is old. Run: uv run python evals/run.py {phase}"]
    return [] if result["passed"] else [f"Phase {phase}: evals are below the target."]


def run_tests():
    """Return (pytest exit code, output, names of tests that passed)."""
    with tempfile.TemporaryDirectory() as d:
        xml = Path(d) / "r.xml"
        r = subprocess.run(["uv", "run", "--frozen", "pytest", "-q", f"--junitxml={xml}"],
                           cwd=ROOT, capture_output=True, text=True, timeout=240)
        good, bad = set(), set()
        if xml.exists():
            for c in ET.parse(xml).iter("testcase"):
                failed = any(c.find(t) is not None for t in ("failure", "error", "skipped"))
                (bad if failed else good).add(c.get("name").split("[")[0])
        return r.returncode, r.stdout + r.stderr, good - bad


def problems(gate, code, output, passed):
    out = [] if code == 0 else [f"pytest exit code {code}:\n{output[-3000:]}"]
    for phase in range(gate["done"] + 1):
        need = gate["required"].get(str(phase))
        if not need:
            out.append(f"Phase {phase} is marked done but has no required tests.")
        out += [f"Phase {phase}: {n} did not pass (missing, skipped or failed)."
                for n in need or [] if n not in passed]
    return out


def decide(event, gate, bad):
    """Return (exit code, stdout, stderr). Exit code 2 blocks."""
    if not bad:
        return 0, json.dumps({"systemMessage": f"✅ Gate: tests pass. Last verified phase: {gate['done']}."}), ""
    text = "\n".join(bad)
    # Block a Stop one time only: an endless block would use up the plan limits.
    if event.get("hook_event_name") == "Stop" and event.get("stop_hook_active"):
        return 0, json.dumps({"systemMessage": f"⛔ Gate: TESTS FAIL. This work is NOT done.\n{text}"}), ""
    return 2, "", f"Gate: do not claim this work is done. Fix it, or say plainly that it fails.\n{text}"


def main():
    event = {}
    try:
        event = json.load(sys.stdin)
        now = fingerprint()
        green = json.loads(GREEN.read_text()) if GREEN.exists() else {"hash": "", "done": -1}
        if green["hash"] == now:
            return 0
        gate = json.loads((ROOT / "gate.json").read_text())
        bad = problems(gate, *run_tests()) + eval_problems(gate, green["done"])
        code, out, err = decide(event, gate, bad)
        if not bad:
            GREEN.write_text(json.dumps({"hash": now, "done": gate["done"]}))
    except Exception as e:  # fail closed: a broken gate must not look like a pass
        code, out, err = decide(event, {}, [f"Gate error, nothing was verified: {e!r}"])
    if out:
        print(out)
    if err:
        print(err, file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
