import pytest
from test_approvals import state, text
from test_claude import call

from agent import approvals, mail, tools
from agent.osa import OsaTimeout
from agent.store import UserError

BODY = 'Hi Ann,\n\n  "quotes" & $HOME \\n é 🎉\n\nMe\n'


@pytest.fixture
def sent(monkeypatch):
    calls = []
    monkeypatch.setattr(mail, "osascript", lambda *a: calls.append(a))
    return calls


@pytest.fixture(autouse=True)
def accounts(monkeypatch):
    monkeypatch.setattr(mail, "_senders", lambda: ("me@ucsd.edu", "me@gmail.com"))


def propose(db, **more):
    ctx = tools.Context(db)
    call(ctx, "propose_send", **more, to=["ann@x.com"], cc=["c@x.com"], bcc=["b@x.com"], subject="Hé", body=BODY)
    return ctx.notes[0]


def test_sent_text_is_equal_to_the_approved_text(db, sent):
    shown = propose(db)
    assert BODY in shown and sent == []
    assert "✅" in text(db, "yes 1")
    assert sent == [(mail.WRITE, "send", "me@gmail.com", "Hé", BODY, "1", "1", "1", "ann@x.com", "c@x.com", "b@x.com")]
    text(db, "yes 1")
    assert len(sent) == 1


def test_all_recipients_are_shown(db):
    shown = propose(db)
    assert all(x in shown for x in ("SEND EMAIL", "To: ann@x.com", "Cc: c@x.com", "Bcc: b@x.com"))


def test_real_sender_is_shown(db):
    assert "From: me@gmail.com" in propose(db)
    assert "From: me@ucsd.edu" in propose(db, from_address="ucsd.edu")
    with pytest.raises(UserError):
        mail.sender("other.com")


def test_timeout_gives_unknown(db, monkeypatch):
    def slow(*a):
        raise OsaTimeout("The Mac app did not answer in time.")
    monkeypatch.setattr(mail, "osascript", slow)
    propose(db)
    assert "Check it" in text(db, "yes 1") and state(db, 1) == "unknown"


def test_bad_addresses_and_hidden_text_are_rejected():
    for to in ([], ["Ann"], ["a@x.com, b@evil.com"], ["a@x.com\nb@evil.com"], ["a@еvil.com"]):
        with pytest.raises(UserError):
            approvals.message(to, "s", "b", from_address="me@gmail.com")
    for body in ("a\u202eb", "a\u200bb", "a\rb", "a\0b"):
        with pytest.raises(UserError):
            approvals.message(["a@x.com"], "s", body, from_address="me@gmail.com")
