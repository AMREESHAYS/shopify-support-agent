"""Read-only Shopify order lookups through the Admin GraphQL API."""

import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

API_VERSION = "2026-10"

ORDER_QUERY = """
query FindOrder($q: String!) {
  orders(first: 5, query: $q) {
    nodes {
      name
      email
      createdAt
      cancelledAt
      displayFinancialStatus
      displayFulfillmentStatus
      lineItems(first: 50) { nodes { title quantity } }
      fulfillments(first: 10) {
        displayStatus
        estimatedDeliveryAt
        deliveredAt
        trackingInfo(first: 5) { company number url }
      }
    }
  }
}
"""

ORDER_NUMBER = re.compile(r"#?(\d{1,12})", re.ASCII)  # ASCII: Python's \d also matches "１００１"


class ShopifyError(RuntimeError):
    pass


class ShopifyClient:
    def __init__(self, store: str, token: str | Callable[[], str]):
        self.url = f"https://{store}/admin/api/{API_VERSION}/graphql.json"
        self.token = token

    def _post(self, query: str, variables: dict) -> dict:
        req = urllib.request.Request(
            self.url,
            data=json.dumps({"query": query, "variables": variables}).encode(),
            headers={
                "Content-Type": "application/json",
                # A callable token (connect.TokenFile.token) refreshes itself when it expires.
                "X-Shopify-Access-Token": self.token() if callable(self.token) else self.token,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.load(resp)
        except urllib.error.HTTPError as e:
            if e.code == 403:
                raise ShopifyError(
                    "Shopify refused the request (403). Most likely this server's IP address isn't on the "
                    "app's IP allowlist (Dev Dashboard > app > Settings > IP allowlist), or the app was removed "
                    "from the store."
                ) from None
            raise
        if data.get("errors"):
            raise ShopifyError(json.dumps(data["errors"]))
        return data["data"]

    def find_order(self, number: str) -> dict | None:
        """Return the raw order node for an order number like "1001" or "#1001"."""
        m = ORDER_NUMBER.fullmatch(number.strip())
        if not m:  # digits only, so customer text never reaches Shopify's search syntax
            raise ValueError(f"not an order number: {number!r}")
        name = f"#{m.group(1)}"
        nodes = self._post(ORDER_QUERY, {"q": f"name:{name}"})["orders"]["nodes"]
        return next((o for o in nodes if o["name"] == name), None)


class DemoShopify(ShopifyClient):
    """Serves orders from a JSON file shaped like real API responses, for demos and tests."""

    def __init__(self, orders_file: Path):
        self.orders = json.loads(Path(orders_file).read_text())

    def _post(self, query: str, variables: dict) -> dict:
        name = variables["q"].removeprefix("name:")
        return {"orders": {"nodes": [o for o in self.orders if o["name"] == name]}}


def order_for_customer(shop: ShopifyClient, number: str, sender_email: str) -> dict:
    """What the agent may see about an order. Details only go to the email that placed it."""
    try:
        order = shop.find_order(number)
    except ValueError:
        return {"found": False, "error": "That is not a valid order number."}
    if order is None:
        return {"found": False}
    owner, sender = (order.get("email") or "").strip().lower(), sender_email.strip().lower()
    if not owner or owner != sender:  # phone and in-person orders can have no email, which must never match
        return {
            "found": True,
            "verified": False,
            "note": "The sender's email does not match this order. Share no order details; "
            "ask them to write from the email address used at checkout.",
        }
    return {
        "found": True,
        "verified": True,
        "order": order["name"],
        "placed_at": order["createdAt"],
        "cancelled_at": order["cancelledAt"],
        "payment": order["displayFinancialStatus"],
        "fulfillment": order["displayFulfillmentStatus"],
        "items": [f'{li["quantity"]} x {li["title"]}' for li in order["lineItems"]["nodes"]],
        "shipments": [
            {
                "status": f["displayStatus"],
                "estimated_delivery": f["estimatedDeliveryAt"],
                "delivered_at": f["deliveredAt"],
                "tracking": f["trackingInfo"],
            }
            for f in order["fulfillments"]
        ],
    }
