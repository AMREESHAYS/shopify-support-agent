"""IMAP inbox: read unread emails, save reply drafts, flag escalations. Never sends anything."""

import imaplib
import time
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import parseaddr

MAX_BODY = 20_000  # characters; a stranger must not be able to run up the AI bill with one huge email


def parse(raw: bytes) -> dict:
    msg = message_from_bytes(raw, policy=policy.default)
    part = msg.get_body(preferencelist=("plain", "html"))
    body = part.get_content() if part else ""
    if len(body) > MAX_BODY:
        body = body[:MAX_BODY] + "\n[The rest of this long email was cut.]"
    return {
        "sender": parseaddr(msg["From"])[1],
        # An encoded subject can decode to several lines, which no reply header may contain.
        "subject": " ".join((msg["Subject"] or "").split()),
        "message_id": msg["Message-ID"] or "",
        "body": body,
    }


def draft_reply(original: dict, from_addr: str, text: str) -> bytes:
    draft = EmailMessage()
    draft["From"] = from_addr
    draft["To"] = original["sender"]
    subject = original["subject"]
    draft["Subject"] = subject if subject.lower().startswith("re:") else f"Re: {subject}"
    if original["message_id"]:
        draft["In-Reply-To"] = original["message_id"]
        draft["References"] = original["message_id"]
    draft.set_content(text)
    return draft.as_bytes()


class Mailbox:
    def __init__(self, host: str, user: str, password: str, drafts_folder: str):
        self.imap = imaplib.IMAP4_SSL(host)
        self.imap.login(user, password)
        self.user = user
        self.drafts = drafts_folder

    def unread(self):
        """Yield (uid, raw email) for unread, unstarred inbox messages without marking them read."""
        self.imap.select("INBOX")
        _, data = self.imap.uid("SEARCH", None, "UNSEEN", "UNFLAGGED")
        for uid in data[0].split():
            _, parts = self.imap.uid("FETCH", uid, "(BODY.PEEK[])")
            yield uid, parts[0][1]

    def save_draft(self, uid: bytes, original: dict, text: str):
        self.imap.append(self.drafts, "\\Draft", imaplib.Time2Internaldate(time.time()),
                         draft_reply(original, self.user, text))
        self.imap.uid("STORE", uid, "+FLAGS", "(\\Seen)")

    def escalate(self, uid: bytes, original: dict, reason: str, note: str):
        """Star the email and put the agent's note next to it, both unread, for a human."""
        self.imap.uid("STORE", uid, "+FLAGS", "(\\Flagged)")
        memo = EmailMessage()
        memo["From"] = self.user
        memo["To"] = self.user
        memo["Subject"] = " ".join(f"[Needs a human] {reason}: {original['subject']}".split())
        memo.set_content(f"Customer: {original['sender']}\n\n{note}")
        # Starred, so the agent's own UNFLAGGED search skips it.
        self.imap.append("INBOX", "\\Flagged", imaplib.Time2Internaldate(time.time()), memo.as_bytes())
