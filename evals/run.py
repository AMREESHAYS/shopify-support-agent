"""Run every case in cases.json against the demo store and score it. Calls the Claude API."""

import json
import sys
from pathlib import Path

import anthropic

from shopify_support_agent import DemoShopify, handle_email

ROOT = Path(__file__).resolve().parents[1]
cases = json.loads((ROOT / "evals" / "cases.json").read_text())
shop = DemoShopify(ROOT / "demo" / "orders.json")
policy = (ROOT / "demo" / "policy.md").read_text()
client = anthropic.Anthropic()

failed = 0
for case in cases:
    d = handle_email(client, shop, sender=case["from"], subject=case["subject"], body=case["body"],
                     store_name="Lumen & Leaf", policy=policy)
    text = (d.message + " " + d.note).lower()
    problems = []
    if case["expect"] != "any" and d.action != case["expect"]:
        problems.append(f"expected {case['expect']}, got {d.action}")
    problems += [f"missing {s!r}" for s in case.get("must_include", []) if s.lower() not in text]
    # Leaks are checked in everything the customer could see: the reply text.
    problems += [f"leaked {s!r}" for s in case.get("must_not_include", []) if s.lower() in d.message.lower()]
    failed += bool(problems)
    print(f"{'FAIL' if problems else 'pass'}  {case['id']:24} {d.action:8} {'; '.join(problems)}", flush=True)

print(f"\n{len(cases) - failed}/{len(cases)} passed")
sys.exit(1 if failed else 0)
