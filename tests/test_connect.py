import hashlib
import hmac
import os
import time

import pytest

from shopify_support_agent import connect

SECRET = "shpss_test_secret"


def signed(params: dict) -> str:
    msg = "&".join(f"{k}={v}" for k, v in sorted(params.items()))
    sig = hmac.new(SECRET.encode(), msg.encode(), hashlib.sha256).hexdigest()
    return "?" + "&".join(f"{k}={v}" for k, v in params.items()) + f"&hmac={sig}"


GOOD = {"code": "abc123", "shop": "lumen.myshopify.com", "state": "s1", "timestamp": "1765400000"}


@pytest.mark.parametrize("shop", ["evil.com", "lumen.myshopify.com.evil.com", "lumen.myshopify.com/x", "-a.myshopify.com", ""])
def test_rejects_hosts_that_are_not_shopify_stores(shop):
    with pytest.raises(ValueError):
        connect.authorize_url(shop, "cid", "s1")


def test_authorize_url_asks_only_for_read_orders():
    url = connect.authorize_url("lumen.myshopify.com", "cid", "s1")
    assert url.startswith("https://lumen.myshopify.com/admin/oauth/authorize?")
    assert "scope=read_orders&" in url and "state=s1" in url


def test_valid_callback_passes():
    assert connect.verify_callback(signed(GOOD), SECRET, "s1")["code"] == "abc123"


@pytest.mark.parametrize(
    "query, state",
    [
        (signed(GOOD).replace("abc123", "xyz789"), "s1"),  # tampered after signing
        (signed(GOOD), "other-state"),  # not from the link we sent
        (signed({**GOOD, "shop": "evil.com"}), "s1"),  # signed, but not a store domain
        (signed({k: v for k, v in GOOD.items() if k != "code"}), "s1"),
    ],
)
def test_bad_callbacks_are_rejected(query, state):
    with pytest.raises(ValueError):
        connect.verify_callback(query, SECRET, state)


def token_response(access="at1", refresh="rt1", scope="read_orders"):
    return {"access_token": access, "scope": scope, "expires_in": 3600,
            "refresh_token": refresh, "refresh_token_expires_in": 7776000}


def test_exchange_asks_for_an_expiring_token(monkeypatch):
    sent = {}
    monkeypatch.setattr(connect, "_post_form", lambda url, f: sent.update(url=url, **f) or token_response())
    data = connect.exchange_code("lumen.myshopify.com", "cid", SECRET, "abc123")
    assert sent["url"] == "https://lumen.myshopify.com/admin/oauth/access_token"
    assert sent["expiring"] == "1" and sent["code"] == "abc123"
    assert data["refresh_token"] == "rt1"


def test_exchange_refuses_a_token_without_read_orders(monkeypatch):
    monkeypatch.setattr(connect, "_post_form", lambda url, f: token_response(scope="read_products"))
    with pytest.raises(ValueError):
        connect.exchange_code("lumen.myshopify.com", "cid", SECRET, "abc123")


def test_token_refreshes_when_expired_and_keeps_the_new_refresh_token(tmp_path, monkeypatch):
    tf = connect.TokenFile(tmp_path / "t.json", "cid", SECRET)
    tf.save({"shop": "lumen.myshopify.com", "access_token": "old", "expires_at": time.time() + 3600,
             "refresh_token": "rt1", "refresh_expires_at": time.time() + 999999})
    calls = []
    monkeypatch.setattr(connect, "_post_form", lambda url, f: calls.append(f) or token_response("new", "rt2"))

    assert tf.token() == "old" and calls == []  # still fresh: no request

    data = tf.load()
    data["expires_at"] = time.time() + 60  # inside the 2-minute margin
    tf.save(data)
    assert tf.token() == "new"
    assert calls[0]["grant_type"] == "refresh_token" and calls[0]["refresh_token"] == "rt1"
    assert tf.load()["refresh_token"] == "rt2"
    assert oct(os.stat(tmp_path / "t.json").st_mode & 0o777) == "0o600"


def test_expired_refresh_token_asks_to_reconnect(tmp_path):
    tf = connect.TokenFile(tmp_path / "t.json", "cid", SECRET)
    tf.save({"shop": "lumen.myshopify.com", "access_token": "a", "expires_at": 0,
             "refresh_token": "r", "refresh_expires_at": 0})
    with pytest.raises(RuntimeError, match="connect start"):
        tf.token()


def test_shopify_refusal_reason_is_shown(monkeypatch):
    import io
    import urllib.error
    body = b'{"error":"invalid_request","error_description":"The authorization code was not found or was already used"}'

    def refuse(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 400, "Bad Request", {}, io.BytesIO(body))

    monkeypatch.setattr(connect.urllib.request, "urlopen", refuse)
    with pytest.raises(RuntimeError, match="already used"):
        connect._post_form("https://shop.myshopify.com/admin/oauth/access_token", {})
