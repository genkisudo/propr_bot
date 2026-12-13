import os
import requests
from ulid import ULID
from dotenv import load_dotenv

load_dotenv()

BASE_URL = "https://api.propr.xyz/v1"

# Step 1: Load your API key from environment
# Get your key at https://app.propr.xyz/settings
API_KEY = os.getenv("PROPR_API_KEY")

headers = {
    "X-API-Key": API_KEY,
    "Content-Type": "application/json"
}

# Step 2: Check health
r = requests.get(f"{BASE_URL}/health")
print(r.json())  # {"status": "OK"}

# Step 3: Get your user profile
r = requests.get(f"{BASE_URL}/users/me", headers=headers)
print(r.json())

# Step 4: Get your tradeable accountId.
# Funded accounts (b-book / a-book) live under /book-account-issuances.
# Paper accounts (during a challenge) live under /challenge-attempts.
# Check funded first, then fall back to active challenges.
r = requests.get(
    f"{BASE_URL}/book-account-issuances",
    params={"status": "active"}, headers=headers
)
issuances = r.json().get("data", [])

if issuances:
    ACCOUNT_ID = issuances[0]["accountId"]
else:
    r = requests.get(
        f"{BASE_URL}/challenge-attempts",
        params={"status": "active"}, headers=headers
    )
    attempts = r.json().get("data", [])
    if not attempts:
        raise Exception("No tradeable account. Purchase a challenge first.")
    ACCOUNT_ID = attempts[0]["accountId"]

# Step 5: Check positions
r = requests.get(
    f"{BASE_URL}/accounts/{ACCOUNT_ID}/positions",
    headers=headers
)
print(r.json())

# Step 6: Place a limit buy order
order = {
    "orders": [{
        "accountId": ACCOUNT_ID,
        "intentId": str(ULID()),
        "exchange": "hyperliquid",
        "type": "limit",
        "side": "buy",
        "positionSide": "long",
        "productType": "perp",
        "timeInForce": "GTC",
        "asset": "BTC",
        "base": "BTC",
        "quote": "USDC",
        "quantity": "0.001",
        "price": "90000"
    }]
}
r = requests.post(
    f"{BASE_URL}/accounts/{ACCOUNT_ID}/orders",
    json=order, headers=headers
)
print(r.json())

# Step 7: List and cancel open orders
r = requests.get(
    f"{BASE_URL}/accounts/{ACCOUNT_ID}/orders?status=open",
    headers=headers
)
open_orders = r.json()

if open_orders["data"]:
    order_id = open_orders["data"][0]["orderId"]
    r = requests.post(
        f"{BASE_URL}/accounts/{ACCOUNT_ID}/orders/{order_id}/cancel",
        headers=headers
    )
    print(r.json())