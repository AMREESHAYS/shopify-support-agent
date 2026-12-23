"""IMAP inbox: read unread emails, save reply drafts, flag escalations. Never sends anything."""

import imaplib
import re
import time
import unicodedata
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import parseaddr
from html.parser import HTMLParser

MAX_BODY = 20_000  # characters; a stranger must not be able to run up the AI bill with one huge email
MAX_RAW = 500_000  # characters of HTML or plain text looked at before that cut


class HtmlText(HTMLParser):
    """Collects the text of an HTML email, including text its styling would hide."""

    BLOCKS = {"br", "p", "div", "tr", "li", "table", "blockquote", "h1", "h2", "h3", "h4", "title"}

    def __init__(self):
        super().__init__()
        self.out, self.skip = [], False

    def handle_starttag(self, tag, attrs):
        self.skip = tag in ("script", "style")
        self.out.append("\n" if tag in self.BLOCKS else " " if tag == "td" else "")

    def handle_endtag(self, tag):
        self.skip = False
        self.out.append("\n" if tag in self.BLOCKS else "")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def visible(text: str) -> str:
    """Drop invisible characters (zero-width, direction, tag, variation selectors), which can hide instructions."""
    return "".join(c for c in text if unicodedata.category(c) != "Cf"
                   and not "\ufe00" <= c <= "\ufe0f" and not "\U000e0100" <= c <= "\U000e01ef")


def read_body(msg) -> str:
    """The email's text exactly as the AI will read it and as staff will see it quoted."""
    part = msg.get_body(preferencelist=("plain", "html"))
    full = part.get_content() if part else ""
    body = full[:MAX_RAW]
    if part and part.get_content_type() == "text/html":
        parser = HtmlText()
        parser.feed(body)
        parser.close()
        body = "".join(parser.out)
    lines = [line.strip() for line in visible(body).splitlines()]
    body = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()  # so text can't be pushed far down out of sight
    if len(full) > MAX_RAW or len(body) > MAX_BODY:
        body = body[:MAX_BODY] + "\n[The rest of this long email was cut.]"
    return body


def is_genuine(msg, sender: str) -> bool:
    """True if the mail provider confirmed (DMARC) that the email really comes from the sender's domain.

    shortcut: trusts the topmost Authentication-Results header, so the provider must add one itself, as Gmail
    does. Check the header's server name before using a provider that doesn't.
    """
    from_headers = msg.get_all("From", [])
    if len(from_headers) != 1 or [a.addr_spec for a in from_headers[0].addresses] != [sender]:
        return False
    # Raw, because decoding the header could turn an attacker's envelope address into a fake result.
    header = next((str(v) for k, v in msg.raw_items() if k.lower() == "authentication-results"), "")
    if len(header) > 5_000:
        return False
    # Quoted strings and comments can hold attacker-chosen text.
    header = re.sub(r"\([^()]*\)", " ", re.sub(r'"(?:\\.|[^"\\])*"', " ", header))
    if re.search(r'["()]', header):
        return False
    results = [r.split() for r in header.lower().split(";")[1:]]
    dmarc = [r for r in results if r and r[0].startswith("dmarc=")]
    if len(dmarc) != 1 or dmarc[0][0] != "dmarc=pass":
        return False
    domain = sender.lower().rpartition("@")[2]
    checked = [r.removeprefix("header.from=") for r in dmarc[0] if r.startswith("header.from=")]
    return len(checked) == 1 and checked[0] != "" and f".{domain}".endswith(f".{checked[0]}")


def parse(raw: bytes) -> dict:
    msg = message_from_bytes(raw, policy=policy.default)
    sender = parseaddr(msg["From"])[1]
    return {
        "sender": sender,
        "genuine": is_genuine(msg, sender),
        # An encoded subject can decode to several lines, which no reply header may contain.
        "subject": " ".join(visible(msg["Subject"] or "").split())[:500],
        "message_id": (msg["Message-ID"] or "").strip(),
        "body": read_body(msg),
    }


def quote(text: str) -> str:
    return "\n".join(f"> {line}" for line in text.splitlines())


def draft_reply(original: dict, from_addr: str, text: str) -> bytes:
    draft = EmailMessage()
    draft["From"] = from_addr
    draft["To"] = original["sender"]
    subject = original["subject"]
    draft["Subject"] = subject if subject.lower().startswith("re:") else f"Re: {subject}"
    # Quote what the AI read, not what the email app shows: the two can differ, and staff must be able to tell.
    draft.set_content(f"{text}\n\n{original['sender']} wrote:\n{quote(original['body'])}\n")
    # Added by hand, because EmailMessage garbles IDs too long for one line, such as Outlook's. No spaces or line
    # breaks allowed, so a stranger's ID can't add headers.
    links = b""
    if re.fullmatch(r"<[!-~]{1,900}>", original["message_id"]):
        links = "In-Reply-To: {0}\nReferences: {0}\n".format(original["message_id"]).encode()
    return links + draft.as_bytes()


def ok(answer):
    """imaplib only returns "NO" when the server refuses something. Raise, so no email is lost silently."""
    if answer[0] != "OK":
        raise ValueError(f"The mail server refused: {answer[1]}")


class Mailbox:
    def __init__(self, host: str, user: str, password: str, drafts_folder: str):
        self.imap = imaplib.IMAP4_SSL(host)
        self.imap.login(user, password)
        self.user = user
        self.drafts = drafts_folder
        if self.imap.select(drafts_folder, readonly=True)[0] != "OK":  # found now, not after paying for a reply
            raise ValueError(f"The mailbox has no folder {drafts_folder!r}. Check DRAFTS_FOLDER.")

    def unread(self):
        """Yield (uid, raw email) for unread, unstarred inbox messages without marking them read."""
        self.imap.select("INBOX")
        _, data = self.imap.uid("SEARCH", None, "UNSEEN", "UNFLAGGED")
        for uid in data[0].split():
            _, parts = self.imap.uid("FETCH", uid, "(BODY.PEEK[])")
            yield uid, parts[0][1]

    def save_draft(self, uid: bytes, original: dict, text: str):
        ok(self.imap.append(self.drafts, "\\Draft", imaplib.Time2Internaldate(time.time()),
                            draft_reply(original, self.user, text)))
        ok(self.imap.uid("STORE", uid, "+FLAGS", "(\\Seen)"))

    def escalate(self, uid: bytes, original: dict, reason: str, note: str):
        """Star the email and put the agent's note next to it, both unread, for a human."""
        ok(self.imap.uid("STORE", uid, "+FLAGS", "(\\Flagged)"))
        memo = EmailMessage()
        memo["From"] = self.user
        memo["To"] = self.user
        memo["Subject"] = " ".join(f"[Needs a human] {reason}: {original['subject']}".split())
        memo.set_content(f"Customer: {original['sender']}\n\n{note}\n\n"
                         f"Full text of the email, including any part your email app hides:\n"
                         f"{quote(original.get('body', '(unreadable)'))}\n")
        # Starred, so the agent's own UNFLAGGED search skips it.
        ok(self.imap.append("INBOX", "\\Flagged", imaplib.Time2Internaldate(time.time()), memo.as_bytes()))
