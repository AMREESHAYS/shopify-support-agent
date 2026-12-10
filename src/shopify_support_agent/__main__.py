"""Command line: `demo` (sample store), `ask` (one email), `watch` (IMAP inbox)."""

import argparse
import os
import sys
import time
from pathlib import Path

import anthropic

from .agent import handle_email
from .shopify import DemoShopify, ShopifyClient

DEMO = Path(__file__).resolve().parents[2] / "demo"


def env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        sys.exit(f"Missing environment variable {name}. See .env.example.")
    return value


def store(demo: bool):
    if demo:
        return DemoShopify(DEMO / "orders.json"), "Lumen & Leaf", (DEMO / "policy.md").read_text()
    shop = ShopifyClient(env("SHOPIFY_STORE"), env("SHOPIFY_ADMIN_TOKEN"))
    return shop, env("STORE_NAME"), Path(env("POLICY_FILE")).read_text()


def show(decision):
    if decision.action == "reply":
        print("REPLY DRAFT:\n" + decision.message)
    else:
        print(f"ESCALATE ({decision.reason}):\n{decision.note}")


def main():
    p = argparse.ArgumentParser(prog="shopify-support-agent")
    sub = p.add_subparsers(dest="cmd", required=True)
    ask = sub.add_parser("ask", help="answer one email given on the command line")
    ask.add_argument("--from", dest="sender", required=True)
    ask.add_argument("--subject", default="")
    ask.add_argument("--body", required=True)
    ask.add_argument("--demo", action="store_true", help="use the sample store in demo/")
    watch = sub.add_parser("watch", help="draft replies for unread emails in an IMAP inbox")
    watch.add_argument("--every", type=int, default=60, help="seconds between checks")
    watch.add_argument("--demo", action="store_true")
    args = p.parse_args()

    client = anthropic.Anthropic()
    shop, name, policy = store(args.demo)

    if args.cmd == "ask":
        show(handle_email(client, shop, sender=args.sender, subject=args.subject, body=args.body,
                          store_name=name, policy=policy))
        return

    from .mailbox import Mailbox

    box = Mailbox(env("IMAP_HOST"), env("IMAP_USER"), env("IMAP_PASSWORD"),
                  os.environ.get("DRAFTS_FOLDER", "Drafts"))
    while True:
        for uid, mail in box.unread():
            decision = handle_email(client, shop, sender=mail["sender"], subject=mail["subject"],
                                    body=mail["body"], store_name=name, policy=policy)
            if decision.action == "reply":
                box.save_draft(uid, mail, decision.message)
            else:
                box.escalate(uid, mail, decision.reason, decision.note)
            print(f"{decision.action:8} {mail['sender']}: {mail['subject']}", flush=True)
        time.sleep(args.every)


if __name__ == "__main__":
    main()
