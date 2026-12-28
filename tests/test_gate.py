import importlib.util
import io
import json
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "gate", Path(__file__).parents[1] / ".claude/hooks/gate.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


@pytest.fixture
def fire(tmp_path, monkeypatch, capsys):
    """Run the hook in a temporary repo with a fake pytest result."""
    (tmp_path / ".claude").mkdir()
    (tmp_path / "gate.json").write_text('{"done": 0, "required": {"0": ["test_a"]}}')
    monkeypatch.setattr(gate, "ROOT", tmp_path)
    monkeypatch.setattr(gate, "GREEN", tmp_path / ".claude/.gate-green")
    monkeypatch.setattr(gate, "fingerprint", lambda: "f1")

    def run(result, event="Stop", active=False):
        def fake():
            if isinstance(result, Exception):
                raise result
            return result
        monkeypatch.setattr(gate, "run_tests", fake)
        monkeypatch.setattr("sys.stdin", io.StringIO(
            json.dumps({"hook_event_name": event, "stop_hook_active": active})))
        code = gate.main()
        out = capsys.readouterr()
        return code, out.out, out.err
    return run


def test_green_passes(fire):
    code, out, _ = fire((0, "", {"test_a"}))
    assert code == 0 and "tests pass" in json.loads(out)["systemMessage"]
    assert json.loads(gate.GREEN.read_text()) == {"hash": "f1", "done": 0}


def test_red_blocks_stop(fire):
    code, _, err = fire((1, "boom", {"test_a"}))
    assert code == 2 and "boom" in err and not gate.GREEN.exists()


def test_second_stop_warns_user(fire):
    code, out, _ = fire((1, "boom", set()), active=True)
    assert code == 0 and "NOT done" in json.loads(out)["systemMessage"]
    assert not gate.GREEN.exists()


def test_red_task_stays_open(fire):
    assert fire((1, "boom", set()), event="TaskCompleted", active=True)[0] == 2


def test_required_test_must_run(fire):
    code, _, err = fire((0, "", {"test_other"}))
    assert code == 2 and "test_a did not pass" in err


def test_gate_error_blocks(fire):
    code, _, err = fire(OSError("uv is missing"))
    assert code == 2 and "nothing was verified" in err


def test_new_phase_needs_current_evals(fire, tmp_path):
    (tmp_path / "gate.json").write_text('{"done": 0, "required": {"0": ["test_a"]}, "evals": [0]}')
    green = (0, "", {"test_a"})
    assert "no eval result" in fire(green)[2]
    path = tmp_path / "evals/results/0.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"hash": "old", "passed": true}')
    assert "is old" in fire(green)[2]
    path.write_text(json.dumps({"hash": gate.eval_hash(tmp_path), "passed": False}))
    assert "below the target" in fire(green)[2]
    path.write_text(json.dumps({"hash": gate.eval_hash(tmp_path), "passed": True}))
    assert fire(green)[0] == 0
