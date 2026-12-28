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
    assert "Done" in text(db, "yes 1")
    assert sent == [(mail.WRITE, "send", "me@gmail.com", "Hé", BODY, "1", "1", "1", "ann@x.com", "c@x.com", "b@x.com")]
    text(db, "yes 1")
    assert len(sent) == 1


def test_all_recipients_are_shown(db):
    shown = propose(db)
    assert all(x in shown for x in ("Send this email?", "To: ann@x.com", "Cc: c@x.com", "Bcc: b@x.com"))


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


def test_email_to_myself_is_sent_immediately(db, sent):
    ctx = tools.Context(db)
    call(ctx, "propose_send", to=["me"], cc=["Me@UCSD.edu"], subject="s", body=BODY)
    assert sent == [(mail.WRITE, "send", "me@gmail.com", "s", BODY, "1", "1", "0", "me@gmail.com", "Me@UCSD.edu")]
    assert "Done" in ctx.receipts[0] and BODY not in ctx.receipts[0] and state(db, 1) == "done"
    assert call(ctx, "propose_send", to=["me"], cc=["Me@UCSD.edu"], subject="s", body=BODY)["is_error"]
    assert len(sent) == 1  # an equal email does not go out again


@pytest.mark.parametrize("more", [
    {"to": ["me@gmail.com", "ann@x.com"]}, {"cc": ["ann@x.com"]}, {"bcc": ["ann@x.com"]},
    {"to": ["me+x@gmail.com"]}, {"to": ["m.e@gmail.com"]}, {"to": ["me@gmail.com.evil.com"]}, {"to": ["xme@gmail.com"]}])
def test_any_other_recipient_needs_approval(db, sent, more):
    ctx = tools.Context(db)
    call(ctx, "propose_send", **{"to": ["me@gmail.com"], "subject": "s", "body": "b", **more})
    assert sent == [] and state(db, 1) == "pending"
    p = approvals.message(**{"to": ["me@gmail.com"], "subject": "s", "body": "b", **more}, from_address="me@gmail.com")
    with pytest.raises(UserError):
        approvals.run_now(db, "send_mail", p, lambda *a: sent.append(a))
    assert sent == []


def test_lookalike_letters_are_not_my_address(monkeypatch):
    monkeypatch.setattr(mail, "_senders", lambda: ("kim@gmail.com",))
    assert approvals.to_self({"to": ["KIM@gmail.com"]})
    assert not approvals.to_self({"to": ["\u212aim@gmail.com"]}) and not approvals.to_self({"to": []})
