from email import message_from_bytes, policy

from shopify_support_agent.mailbox import draft_reply, parse

RAW = b"""From: Alice Smith <alice@example.com>
To: help@lumenandleaf.example
Subject: Where is my order?
Message-ID: <abc123@example.com>
Content-Type: text/plain; charset=utf-8

Hi, order #1001 hasn't arrived yet.
"""


def test_parse():
    mail = parse(RAW)
    assert mail["sender"] == "alice@example.com"
    assert mail["subject"] == "Where is my order?"
    assert "#1001" in mail["body"]


def test_draft_threads_the_reply():
    draft = message_from_bytes(draft_reply(parse(RAW), "help@lumenandleaf.example", "On its way!"),
                               policy=policy.default)
    assert draft["To"] == "alice@example.com"
    assert draft["Subject"] == "Re: Where is my order?"
    assert draft["In-Reply-To"] == "<abc123@example.com>"
    assert draft.get_content().strip() == "On its way!"
