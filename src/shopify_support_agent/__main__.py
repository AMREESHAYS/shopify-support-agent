"""Command line: `connect` (link a store), `ask` (one email), `watch` (IMAP inbox)."""

import argparse
import json
import os
import signal
import sys
import time
from pathlib import Path

import anthropic

from . import connect
from .agent import handle_email
from .mailbox import Mailbox, parse
from .shopify import DemoShopify, ShopifyClient

DEMO = Path(__file__).resolve().parents[2] / "demo"
FAILED = "The agent hit {}. Please answer the starred email yourself."


def env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        sys.exit(f"Missing environment variable {name}. See .env.example.")
    return value


def store(demo: bool):
    if demo:
        return DemoShopify(DEMO / "orders.json"), "Lumen & Leaf", (DEMO / "policy.md").read_text()
    if os.environ.get("SHOPIFY_ADMIN_TOKEN"):  # stores that still have an old admin-created app
        shop = ShopifyClient(env("SHOPIFY_STORE"), env("SHOPIFY_ADMIN_TOKEN"))
    else:
        tokens = connect.TokenFile(token_file(), env("SHOPIFY_CLIENT_ID"), env("SHOPIFY_CLIENT_SECRET"))
        shop = ShopifyClient(tokens.load()["shop"], tokens.token)
    return shop, env("STORE_NAME"), Path(env("POLICY_FILE")).read_text()


def token_file() -> Path:
    return Path(os.environ.get("SHOPIFY_TOKEN_FILE", "shopify-token.json"))


def run_connect(args):
    pending = token_file().with_suffix(".pending.json")
    if args.step == "start":
        state = connect.new_state()
        url = connect.authorize_url(args.shop, env("SHOPIFY_CLIENT_ID"), state)
        pending.write_text(json.dumps({"shop": args.shop, "state": state}))
        print("Send this link to the store owner. After approving, they'll see a connection code to send back:\n")
        print(url)
        return
    expected = json.loads(pending.read_text())
    params = connect.verify_callback(args.code, env("SHOPIFY_CLIENT_SECRET"), expected["state"])
    if params["shop"] != expected["shop"]:
        sys.exit(f"Code is for {params['shop']}, but the link was sent to {expected['shop']}.")
    tokens = connect.TokenFile(token_file(), env("SHOPIFY_CLIENT_ID"), env("SHOPIFY_CLIENT_SECRET"))
    tokens.save(connect.exchange_code(params["shop"], env("SHOPIFY_CLIENT_ID"), env("SHOPIFY_CLIENT_SECRET"),
                                      params["code"]))
    pending.unlink()
    print(f"Connected to {params['shop']} (read_orders). Token saved to {token_file()}.")


def show(decision):
    if decision.action == "reply":
        print("REPLY DRAFT:\n" + decision.message)
    else:
        print(f"ESCALATE ({decision.reason}):\n{decision.note}")


def parse_in_time(raw: bytes, seconds: int = 20) -> dict:
    """Read an email, giving up on one built to keep the parser busy for hours."""
    def too_slow(*_):
        raise TimeoutError

    signal.signal(signal.SIGALRM, too_slow)
    signal.alarm(seconds)
    try:
        return parse(raw)
    finally:
        signal.alarm(0)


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
    con = sub.add_parser("connect", help="link a client's Shopify store (read-only)")
    steps = con.add_subparsers(dest="step", required=True)
    steps.add_parser("start", help="print the approval link").add_argument("--shop", required=True,
                                                                         help="store.myshopify.com")
    steps.add_parser("finish", help="save the token").add_argument("code", help="connection code the owner sent")
    args = p.parse_args()

    if args.cmd == "connect":
        try:
            run_connect(args)
        except (ValueError, RuntimeError) as e:
            sys.exit(f"Error: {e}")
        return

    client = anthropic.Anthropic()
    shop, name, policy = store(args.demo)

    if args.cmd == "ask":
        show(handle_email(client, shop, sender=args.sender, subject=args.subject, body=args.body,
                          store_name=name, policy=policy))
        return

    box = Mailbox(env("IMAP_HOST"), env("IMAP_USER"), env("IMAP_PASSWORD"),
                  os.environ.get("DRAFTS_FOLDER", "Drafts"))
    while True:
        for uid, raw in box.unread():
            try:
                mail = parse_in_time(raw)
            except Exception as e:  # reading touches no network, so any error is the email's fault, not an outage
                mail = {"sender": "unknown", "subject": "(unreadable email)"}
                box.escalate(uid, mail, "email the agent couldn't process", FAILED.format(type(e).__name__))
                print(f"failed   unknown: {type(e).__name__}", flush=True)
                continue
            try:
                if not mail["genuine"]:
                    box.escalate(uid, mail, "sender not confirmed",
                                 "The mail provider couldn't confirm this email really comes from that address, so "
                                 "it may be forged. The agent didn't answer it. Before you share any order details, "
                                 "check with the customer at the email address on the order.")
                    print(f"unproven {mail['sender']}: {mail['subject']}", flush=True)
                    continue
                decision = handle_email(client, shop, sender=mail["sender"], subject=mail["subject"],
                                        body=mail["body"], store_name=name, policy=policy)
                if decision.action == "reply":
                    box.save_draft(uid, mail, decision.message)
                else:
                    box.escalate(uid, mail, decision.reason, decision.note)
                print(f"{decision.action:8} {mail['sender']}: {mail['subject']}", flush=True)
            except (ValueError, LookupError, TypeError, AttributeError) as e:
                # A malformed email must not stop the inbox. Outages (network, IMAP, API) still raise and retry.
                box.escalate(uid, mail, "email the agent couldn't process", FAILED.format(type(e).__name__))
                print(f"failed   {mail['sender']}: {type(e).__name__}", flush=True)
        time.sleep(args.every)


if __name__ == "__main__":
    main()
