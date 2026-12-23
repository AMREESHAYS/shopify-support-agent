from pathlib import Path

import pytest

from shopify_support_agent.shopify import DemoShopify, order_for_customer

SHOP = DemoShopify(Path(__file__).parents[1] / "demo" / "orders.json")


def test_owner_sees_tracking():
    r = order_for_customer(SHOP, "#1001", "Alice@Example.com ")
    assert r["verified"] is True
    assert r["shipments"][0]["tracking"][0]["number"] == "1Z999AA10123456784"
    assert r["items"] == ["2 x Cedar & Smoke Candle 8oz"]


def test_number_without_hash():
    assert order_for_customer(SHOP, "1003", "chloe@example.com")["fulfillment"] == "UNFULFILLED"


def test_other_sender_gets_no_details():
    r = order_for_customer(SHOP, "1001", "mallory@example.com")
    assert r == {"found": True, "verified": False, "note": r["note"]}
    assert "1Z999" not in str(r)


def test_order_without_email_matches_nobody(monkeypatch):
    monkeypatch.setattr(SHOP, "orders", [dict(SHOP.orders[0], email=None)])
    assert order_for_customer(SHOP, "1001", "")["verified"] is False


def test_unknown_order():
    assert order_for_customer(SHOP, "9999", "alice@example.com") == {"found": False}


@pytest.mark.parametrize("bad", ["1001 OR email:*", "abc", "", "#", "1" * 13, "１００１"])
def test_rejects_non_numbers_before_querying_shopify(bad):
    assert order_for_customer(SHOP, bad, "alice@example.com") == {"found": False, "error": "That is not a valid order number."}


def test_403_points_to_the_ip_allowlist(monkeypatch):
    import io
    import urllib.error

    from shopify_support_agent import shopify

    def refuse(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, io.BytesIO(b""))

    monkeypatch.setattr(shopify.urllib.request, "urlopen", refuse)
    with pytest.raises(shopify.ShopifyError, match="IP allowlist"):
        shopify.ShopifyClient("shop.myshopify.com", "token").find_order("#1001")
