import os
import requests
from decimal import Decimal
from ulid import ULID

BASE_URL = "https://api.propr.xyz/v1"

class ProprClient:
    def __init__(self, api_key=None):
        self.api_key = api_key or os.getenv("PROPR_API_KEY")
        self.account_id = None
        if not self.api_key:
            raise ValueError("Set PROPR_API_KEY env var or pass api_key")

    def _headers(self):
        return {
            "X-API-Key": self.api_key,
            "Content-Type": "application/json"
        }

    def request(self, method, path, **kwargs):
        """Make an authenticated API request."""
        return requests.request(method, f"{BASE_URL}{path}",
                               headers=self._headers(), **kwargs)

    def get(self, path, **kwargs):
        return self.request("GET", path, **kwargs)

    def post(self, path, **kwargs):
        return self.request("POST", path, **kwargs)

    def put(self, path, **kwargs):
        return self.request("PUT", path, **kwargs)

    def setup(self):
        """Find a tradeable accountId. Funded accounts first, then paper."""
        # 1. Funded accounts (b-book / a-book): real-money, post-challenge.
        r = self.get("/book-account-issuances", params={"status": "active"})
        issuances = r.json().get("data", [])
        if issuances:
            self.account_id = issuances[0]["accountId"]
            return self.account_id

        # 2. Active challenge attempts: paper accounts during evaluation.
        r = self.get("/challenge-attempts", params={"status": "active"})
        attempts = r.json().get("data", [])
        if attempts:
            self.account_id = attempts[0]["accountId"]
            return self.account_id

        raise Exception(
            "No tradeable account. Purchase a challenge first."
        )

    def place_order(self, side, position_side, order_type, quantity,
                    price=None, reduce_only=False, close_position=False):
        """Place a single order. Returns order data or None."""
        order = {
            "accountId": self.account_id,
            "intentId": str(ULID()),
            "exchange": "hyperliquid",
            "type": order_type,
            "side": side,
            "positionSide": position_side,
            "productType": "perp",
            "timeInForce": "IOC" if order_type == "market" else "GTC",
            "asset": "BTC",
            "base": "BTC",
            "quote": "USDC",
            "quantity": str(quantity),
            "reduceOnly": reduce_only,
            "closePosition": close_position,
        }
        if price is not None:
            order["price"] = str(price)

        r = self.post(f"/accounts/{self.account_id}/orders",
                      json={"orders": [order]})
        if r.status_code in (200, 201):
            return r.json()["data"]
        return None

    def get_positions(self, base="BTC", status="open"):
        """Get open positions, filtering out zero-quantity entries."""
        r = self.get(f"/accounts/{self.account_id}/positions",
                    params={"base": base, "status": status})
        if r.status_code == 200:
            return [p for p in r.json()["data"]
                    if Decimal(p["quantity"]) > 0]
        return []

    def cancel_order(self, order_id):
        """Cancel an order. Returns True if cancelled, False if already done."""
        r = self.post(
            f"/accounts/{self.account_id}/orders/{order_id}/cancel")
        return r.status_code in (200, 201)