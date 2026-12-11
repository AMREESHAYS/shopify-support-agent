"""Connect to a client's store with Shopify's authorization code grant, and keep the token fresh.

Flow (no web server needed):
1. `connect start --shop X` prints an approval link for the store owner and remembers a random `state`.
2. The owner approves; Shopify sends them to the static page docs/connect/, which shows the
   callback's query string as a "connection code" they paste back in chat.
3. `connect finish CODE` checks Shopify's signature, the state and the shop name, then trades the
   one-time code for an expiring offline token (1 h) plus a refresh token (90 days, rotates).
"""

import hashlib
import hmac
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SCOPES = "read_orders"
REDIRECT_URI = "https://amreeshays.github.io/shopify-support-agent/connect/"
# Shopify's documented pattern; anything else could send the client secret to another host.
SHOP_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9\-]*\.myshopify\.com")


def check_shop(shop: str) -> str:
    if not SHOP_RE.fullmatch(shop):
        raise ValueError(f"not a myshopify.com store domain: {shop!r}")
    return shop


def authorize_url(shop: str, client_id: str, state: str, redirect_uri: str = REDIRECT_URI) -> str:
    query = urllib.parse.urlencode(
        {"client_id": client_id, "scope": SCOPES, "redirect_uri": redirect_uri, "state": state}
    )
    return f"https://{check_shop(shop)}/admin/oauth/authorize?{query}"


def verify_callback(query: str, client_secret: str, expected_state: str) -> dict:
    """Validate the pasted callback query string. Returns its parameters."""
    params = dict(urllib.parse.parse_qsl(query.strip().lstrip("?"), keep_blank_values=True))
    given = params.pop("hmac", "")
    message = "&".join(f"{k}={v}" for k, v in sorted(params.items()))
    expected = hmac.new(client_secret.encode(), message.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(given, expected):
        raise ValueError("signature check failed: this code didn't come from Shopify for this app")
    if not hmac.compare_digest(params.get("state", ""), expected_state):
        raise ValueError("state doesn't match the approval link that was sent")
    check_shop(params.get("shop", ""))
    if not params.get("code"):
        raise ValueError("no authorization code in the pasted text")
    return params


def _post_form(url: str, fields: dict) -> dict:
    req = urllib.request.Request(
        url,
        data=urllib.parse.urlencode(fields).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as e:
        # Shopify explains the refusal in the body (e.g. an expired or already-used code)
        raise RuntimeError(f"Shopify refused ({e.code}): {e.read().decode(errors='replace')[:300]}") from None


def _saved(shop: str, resp: dict) -> dict:
    granted = set(resp.get("scope", "").split(","))
    if "read_orders" not in granted:
        raise ValueError(f"store didn't grant read_orders (granted: {resp.get('scope')!r})")
    now = time.time()
    return {
        "shop": shop,
        "access_token": resp["access_token"],
        "expires_at": now + resp["expires_in"],
        "refresh_token": resp["refresh_token"],
        "refresh_expires_at": now + resp["refresh_token_expires_in"],
    }


def exchange_code(shop: str, client_id: str, client_secret: str, code: str) -> dict:
    resp = _post_form(
        f"https://{check_shop(shop)}/admin/oauth/access_token",
        {"client_id": client_id, "client_secret": client_secret, "code": code, "expiring": "1"},
    )
    return _saved(shop, resp)


class TokenFile:
    """Expiring offline token on disk. `token()` refreshes it shortly before it expires."""

    def __init__(self, path: Path, client_id: str, client_secret: str):
        self.path, self.client_id, self.client_secret = Path(path), client_id, client_secret

    def load(self) -> dict:
        return json.loads(self.path.read_text())

    def save(self, data: dict) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)  # atomic, so a crash never leaves half a refresh token

    def token(self) -> str:
        data = self.load()
        if time.time() < data["expires_at"] - 120:
            return data["access_token"]
        if time.time() >= data["refresh_expires_at"]:
            raise RuntimeError("Shopify refresh token expired (90 days unused). Run `connect start` again.")
        resp = _post_form(
            f"https://{check_shop(data['shop'])}/admin/oauth/access_token",
            {
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "grant_type": "refresh_token",
                "refresh_token": data["refresh_token"],
            },
        )
        data = _saved(data["shop"], resp)  # refresh tokens rotate: keep the new one
        self.save(data)
        return data["access_token"]


def new_state() -> str:
    return secrets.token_urlsafe(24)
