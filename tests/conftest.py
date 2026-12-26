import pytest

from agent import claude, osa, store


@pytest.fixture(autouse=True)
def safe_home(tmp_path, monkeypatch):
    """No test can touch the real state, files, Keychain or Mac apps."""
    monkeypatch.setenv("AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENT_FILES", str(tmp_path / "files"))
    monkeypatch.setattr(claude, "keychain_token", lambda: None)

    def no_osascript(*a, **k):
        raise AssertionError("A test tried to run osascript.")
    monkeypatch.setattr(osa.subprocess, "run", no_osascript)


@pytest.fixture
def db():
    return store.open_db()
