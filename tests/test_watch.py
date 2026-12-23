"""The watch loop must survive hostile emails: one bad message goes to a human, the next customer is still served."""

import sys
from email import message_from_bytes, policy

import pytest

from shopify_support_agent import __main__ as app
from shopify_support_agent import mailbox
from shopify_support_agent.agent import Decision


GENUINE = "mx.google.com; spf=pass smtp.mailfrom=alice@example.com; dmarc=pass (p=NONE) header.from=example.com"


def raw(subject="Order", charset="utf-8", body="Where is #1001?", auth=GENUINE):
    return (f"Authentication-Results: {auth}\r\nFrom: alice@example.com\r\nSubject: {subject}\r\nContent-Type: text/plain; charset={charset}\r\n\r\n"
            f"{body}").encode()


class FakeImap:
    def __init__(self, emails, refuse=()):
        self.emails, self.flags, self.saved, self.refuse = emails, [set() for _ in emails], [], refuse

    def login(self, *a): pass

    def select(self, folder, readonly=False):
        return ("NO" if f"select {folder}" in self.refuse else "OK"), [b""]

    def uid(self, cmd, uid, *args):
        if cmd == "SEARCH":
            return "OK", [b" ".join(str(i).encode() for i, f in enumerate(self.flags) if not f)]
        if cmd == "FETCH":
            return "OK", [(b"", self.emails[int(uid)])]
        self.flags[int(uid)].add(args[1])
        return "OK", [None]

    def append(self, folder, flags, date, data):
        if folder in self.refuse:
            return "NO", [b"over quota"]
        self.saved.append((folder, message_from_bytes(data, policy=policy.default)))
        return "OK", [None]


class Stop(BaseException):
    pass


def watch(monkeypatch, emails, model=lambda *a, **kw: Decision("reply", message="Hello"), refuse=()):
    imap = FakeImap(emails, refuse)

    def stop(_):
        raise Stop

    monkeypatch.setattr(mailbox.imaplib, "IMAP4_SSL", lambda host: imap)
    monkeypatch.setattr(app, "handle_email", model)
    monkeypatch.setattr(app, "env", lambda name: "help@store.example")
    monkeypatch.setattr(app.time, "sleep", stop)
    monkeypatch.setattr(app.anthropic, "Anthropic", lambda: None)
    monkeypatch.setattr(sys, "argv", ["agent", "watch", "--demo"])
    with pytest.raises(Stop):
        app.main()
    return imap


def test_unreadable_email_goes_to_a_human_and_the_next_is_answered(monkeypatch):
    imap = watch(monkeypatch, [raw(charset="nonsense-1"), raw()])
    assert imap.flags == [{"(\\Flagged)"}, {"(\\Seen)"}]
    assert [folder for folder, _ in imap.saved] == ["INBOX", "Drafts"]
    assert imap.saved[0][1]["Subject"].startswith("[Needs a human]")


def test_subject_that_decodes_to_two_lines_is_answered(monkeypatch):
    imap = watch(monkeypatch, [raw(subject="=?utf-8?q?Order=0ABcc:_x@evil.example?=")])
    assert imap.saved[0][1]["Subject"] == "Re: Order Bcc: x@evil.example"
    assert imap.saved[0][1]["Bcc"] is None


def test_multi_line_escalation_reason(monkeypatch):
    imap = watch(monkeypatch, [raw()], lambda *a, **kw: Decision("escalate", reason="refund\nrequest", note="n"))
    assert imap.saved[0][1]["Subject"] == "[Needs a human] refund request: Order"


def test_outage_still_stops_the_loop_so_the_email_is_retried(monkeypatch):
    def outage(*a, **kw):
        raise ConnectionError

    with pytest.raises(ConnectionError):
        watch(monkeypatch, [raw()], outage)


def test_refused_draft_goes_to_a_human_instead_of_being_lost(monkeypatch):
    imap = watch(monkeypatch, [raw()], refuse=["Drafts"])
    assert imap.flags == [{"(\\Flagged)"}]
    assert imap.saved[0][1]["Subject"].startswith("[Needs a human]")


def test_wrong_drafts_folder_stops_the_agent_before_any_ai_call(monkeypatch):
    calls = []
    with pytest.raises(ValueError, match="DRAFTS_FOLDER"):
        watch(monkeypatch, [raw()], lambda *a, **kw: calls.append(kw), refuse=["select Drafts"])
    assert calls == []


def test_long_body_is_cut():
    assert len(mailbox.parse(raw(body="A" * 5_000_000))["body"]) < 21_000


@pytest.mark.parametrize("hostile", [
    b"From: a@example.com\n" + b"".join(b"Content-Type: multipart/mixed; boundary=b%d\n\n--b%d\n" % (i, i) for i in range(1500)),
    b"From: " + b"(" * 20_000 + b"\n\nhi",
    b"From: a@example.com\nMessage-ID: <a@[\n\nhi",
], ids=["nested parts", "brackets in From", "broken Message-ID"])
def test_email_that_breaks_the_parser_goes_to_a_human(monkeypatch, hostile):
    assert watch(monkeypatch, [hostile, raw()]).flags == [{"(\\Flagged)"}, {"(\\Seen)"}]


def test_email_that_stalls_the_parser_is_given_up_on():
    with pytest.raises(TimeoutError):
        app.parse_in_time(b"From: " + b'"' * 200_000 + b"\n\nhi", seconds=1)


def test_forged_sender_goes_to_a_human_without_calling_the_ai(monkeypatch):
    calls = []
    imap = watch(monkeypatch, [raw(auth="mx.google.com; spf=fail; dmarc=fail header.from=example.com"), raw()],
                 lambda *a, **kw: calls.append(kw) or Decision("reply", message="Hello"))
    assert imap.flags == [{"(\\Flagged)"}, {"(\\Seen)"}] and len(calls) == 1
    assert "sender not confirmed" in imap.saved[0][1]["Subject"]


def test_escalation_note_shows_the_text_the_agent_read(monkeypatch):
    imap = watch(monkeypatch, [raw(body="Broken item")], lambda *a, **kw: Decision("escalate", reason="r", note="n"))
    assert "> Broken item" in imap.saved[0][1].get_content()
