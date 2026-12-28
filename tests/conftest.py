import pytest

from agent import bridge, connector, contacts, messages, newmail, osa, store


@pytest.fixture(autouse=True)
def safe_home(tmp_path, monkeypatch):
    """No test can touch the real state, files, mail or Mac apps."""
    monkeypatch.setenv("AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENT_FILES", str(tmp_path / "files"))

    def no_connector(*a, **k):
        raise AssertionError("A test tried to use the real Gmail connector.")
    monkeypatch.setattr(connector, "fetch", no_connector)

    def no_osascript(*a, **k):
        raise AssertionError("A test tried to run osascript.")
    monkeypatch.setattr(osa.subprocess, "run", no_osascript)
    monkeypatch.setattr(bridge, "CHAT_DB", tmp_path / "chat.db")
    monkeypatch.setattr(messages, "WHATSAPP_DB", tmp_path / "whatsapp.db")
    monkeypatch.setattr(newmail, "ROOT", tmp_path / "mail")
    monkeypatch.setattr(messages, "recent", lambda since: [])
    monkeypatch.setattr(contacts, "everyone", lambda: [])
    monkeypatch.setattr(bridge, "ATTACHMENTS", tmp_path / "messages")


@pytest.fixture
def db():
    return store.open_db()
