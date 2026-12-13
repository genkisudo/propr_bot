"""ETH EMA-crossover bot for Propr (Hyperliquid perps).

Signals come from Hyperliquid public candles; orders go through the Propr REST API;
position/order/SL/TP updates arrive in real time over the Propr WebSocket.
On each closed candle: if fast EMA crosses slow EMA, flip to that side and attach
exchange-side SL/TP orders. Config comes from env vars (see .env.example).
"""
import json
import logging
import os
import sys
import threading
import time
from decimal import ROUND_DOWN, Decimal

import requests
from dotenv import load_dotenv
from ulid import ULID
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect as ws_connect

load_dotenv()

ENVS = {
    "live": ("https://api.propr.xyz/v1", "wss://api.propr.xyz/ws"),
    "beta": ("https://api.beta.propr.xyz/v1", "wss://api.beta.propr.xyz/ws"),
}
HL_INFO_URL = "https://api.hyperliquid.xyz/info"
INTERVAL_MS = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "1h": 3_600_000, "4h": 14_400_000}


def env(name, default=None):
    value = os.getenv(name, default)
    if value is None:
        sys.exit(f"Missing required env var {name}")
    return value


PROPR_ENV = env("PROPR_ENV", "beta").lower()
API_KEY = env("PROPR_API_KEY")
ASSET = env("ASSET", "ETH")
TIMEFRAME = env("TIMEFRAME", "15m")
EMA_FAST = int(env("EMA_FAST", "9"))
EMA_SLOW = int(env("EMA_SLOW", "21"))
SIZE = Decimal(env("SIZE", "0.01"))
LEVERAGE = int(env("LEVERAGE", "2"))
SL_PCT = Decimal(env("SL_PCT", "1.5")) / 100
TP_PCT = Decimal(env("TP_PCT", "3")) / 100
PRICE_DECIMALS = int(env("PRICE_DECIMALS", "1"))
DRY_RUN = env("DRY_RUN", "true").lower() in ("1", "true", "yes")
# auto = funded first, then challenge; or force "funded" / "challenge".
ACCOUNT_TYPE = env("ACCOUNT_TYPE", "auto").lower()
ACCOUNT_ID = os.getenv("ACCOUNT_ID", "").strip()  # pin an exact account
if ACCOUNT_ID and not ACCOUNT_ID.startswith("urn:"):
    ACCOUNT_ID = f"urn:prp-account:{ACCOUNT_ID}"  # accept the bare ID too
ACCOUNT_SOURCES = {
    "funded": "/book-account-issuances",     # real money; requires KYC
    "challenge": "/challenge-attempts",      # paper account during evaluation
}

if PROPR_ENV not in ENVS:
    sys.exit(f"PROPR_ENV must be one of {list(ENVS)}")
if ACCOUNT_TYPE not in ("auto", *ACCOUNT_SOURCES):
    sys.exit(f"ACCOUNT_TYPE must be auto, funded or challenge")
if TIMEFRAME not in INTERVAL_MS:
    sys.exit(f"TIMEFRAME must be one of {list(INTERVAL_MS)}")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    stream=sys.stdout,
)
log = logging.getLogger("bot")

CONDITIONAL_TYPES = {"stop_market", "stop_limit", "take_profit_market", "take_profit_limit"}


class ProprClient:
    def __init__(self, base_url, api_key):
        self.base_url = base_url
        self.session = requests.Session()
        self.session.headers.update({"X-API-Key": api_key, "Content-Type": "application/json"})
        self.account_id = None

    def request(self, method, path, **kwargs):
        r = self.session.request(method, f"{self.base_url}{path}", timeout=15, **kwargs)
        return r

    def get_json(self, path, **kwargs):
        r = self.request("GET", path, **kwargs)
        r.raise_for_status()
        return r.json()

    def healthy(self):
        try:
            return self.get_json("/health/services").get("core") == "OK"
        except requests.RequestException as e:
            log.warning("Health check failed: %s", e)
            return False

    def setup(self):
        """Pick the account per ACCOUNT_TYPE (auto: funded first, then challenge).

        A trader can hold both at once, so log every candidate. Funded-account
        orders are rejected until KYC is complete (Settings page).
        """
        kinds = list(ACCOUNT_SOURCES) if ACCOUNT_TYPE == "auto" else [ACCOUNT_TYPE]
        found = []
        for kind in kinds:
            data = self.get_json(ACCOUNT_SOURCES[kind], params={"status": "active"}).get("data", [])
            found += [(kind, d["accountId"]) for d in data]
        if not found:
            raise RuntimeError(f"No active {ACCOUNT_TYPE} account. Purchase a challenge first.")
        if ACCOUNT_ID:
            found = [f for f in found if f[1] == ACCOUNT_ID]
            if not found:
                raise RuntimeError(f"ACCOUNT_ID {ACCOUNT_ID} is not an active {ACCOUNT_TYPE} account")
        elif len(found) > 1:
            log.warning("Multiple active accounts %s; using the first. Set ACCOUNT_ID to choose.", found)
        kind, self.account_id = found[0]
        log.info("Trading %s account %s", kind, self.account_id)
        return self.account_id

    def set_leverage(self, asset, leverage):
        cfg = self.get_json(f"/accounts/{self.account_id}/margin-config/{asset}")
        if Decimal(cfg["leverage"]) == leverage:
            return
        r = self.request(
            "PUT",
            f"/accounts/{self.account_id}/margin-config/{cfg['configId']}",
            json={"exchange": "hyperliquid", "asset": asset,
                  "marginMode": cfg["marginMode"], "leverage": leverage},
        )
        if r.status_code not in (200, 201):
            raise RuntimeError(f"Set leverage failed: {r.status_code} {r.text}")
        log.info("Leverage for %s set to %sx", asset, leverage)

    def position(self, asset):
        """The single open position for the asset, or None."""
        data = self.get_json(f"/accounts/{self.account_id}/positions",
                             params={"base": asset, "status": "open"}).get("data", [])
        live = [p for p in data if Decimal(p["quantity"]) > 0]
        if len(live) > 1:
            log.warning("Multiple open %s positions; using the first: %s",
                        asset, [p["positionId"] for p in live])
        return live[0] if live else None

    def open_orders(self, asset):
        """Working orders. Untriggered SL/TP orders have status 'pending', not 'open'."""
        orders = []
        for status in ("open", "pending"):
            orders += self.get_json(f"/accounts/{self.account_id}/orders",
                                    params={"base": asset, "status": status}).get("data", [])
        return orders

    def cancel(self, order_id):
        r = self.request("POST", f"/accounts/{self.account_id}/orders/{order_id}/cancel")
        # 400 = already filled/cancelled/expired, which is fine.
        if r.status_code not in (200, 201, 400):
            log.error("Cancel %s failed: %s %s", order_id, r.status_code, r.text)

    def submit(self, order):
        order = {
            "accountId": self.account_id,
            "intentId": str(ULID()),
            "exchange": "hyperliquid",
            "productType": "perp",
            "asset": ASSET,
            "base": ASSET,
            "quote": "USDC",
            **order,
        }
        if DRY_RUN:
            log.info("[DRY_RUN] would submit %s", order)
            return None
        r = self.request("POST", f"/accounts/{self.account_id}/orders", json={"orders": [order]})
        if r.status_code not in (200, 201):
            raise RuntimeError(f"Order rejected: {r.status_code} {r.text}")
        result = r.json()["data"][0]
        log.info("Order %s %s %s %s -> %s", result["orderId"], order["type"], order["side"],
                 order["quantity"], result["status"])
        return result


# --- Market data (Hyperliquid public API) ----------------------------------

def closed_candles(asset, timeframe, count):
    step = INTERVAL_MS[timeframe]
    now = int(time.time() * 1000)
    r = requests.post(HL_INFO_URL, timeout=15, json={
        "type": "candleSnapshot",
        "req": {"coin": asset, "interval": timeframe, "startTime": now - step * (count + 2)},
    })
    r.raise_for_status()
    return [c for c in r.json() if c["T"] < now]  # drop the still-forming candle


def ema(values, period):
    k = Decimal(2) / (period + 1)
    result = [values[0]]
    for v in values[1:]:
        result.append(v * k + result[-1] * (1 - k))
    return result


def crossover_signal(candles):
    """Return ('long'|'short', crossed: bool) for the latest closed candle."""
    closes = [Decimal(c["c"]) for c in candles]
    fast, slow = ema(closes, EMA_FAST), ema(closes, EMA_SLOW)
    side_now = "long" if fast[-1] > slow[-1] else "short"
    side_prev = "long" if fast[-2] > slow[-2] else "short"
    log.info("close=%s ema%d=%.2f ema%d=%.2f -> %s", closes[-1], EMA_FAST, fast[-1],
             EMA_SLOW, slow[-1], side_now)
    return side_now, side_now != side_prev


# --- Real-time account events (Propr WebSocket) -------------------------------

CLOSING_EVENTS = {"position.closed", "position.liquidated",
                  "position.stop_loss.hit", "position.take_profit.hit"}


class PositionStream:
    """Keeps a live cache of the ASSET position from WebSocket events.

    Runs in a background thread and reconnects automatically. On every
    (re)connect the cache is re-seeded from REST, so events missed while
    disconnected can't leave it stale.
    """

    def __init__(self, ws_url, api_key, client, trade_lock):
        self.ws_url = ws_url
        self.api_key = api_key
        self.client = client
        self.trade_lock = trade_lock
        self.connected = threading.Event()
        self.changed = threading.Condition()
        self._position = None
        self._closed_ids = set()

    def start(self):
        threading.Thread(target=self._run, name="ws", daemon=True).start()
        if not self.connected.wait(15):
            log.warning("WebSocket not connected yet; using REST until it is")

    def position(self):
        """Current open position (or None). Falls back to REST when disconnected."""
        if not self.connected.is_set():
            return self.client.position(ASSET)
        with self.changed:
            return self._position

    def wait_for(self, predicate, timeout):
        """Block until predicate(position) is true or timeout. Returns the position."""
        deadline = time.time() + timeout
        with self.changed:
            while not predicate(self._position):
                remaining = deadline - time.time()
                if remaining <= 0:
                    break
                self.changed.wait(remaining)
            return self._position

    def _set(self, pos):
        with self.changed:
            self._position = pos
            self.changed.notify_all()

    def _run(self):
        while True:
            try:
                with ws_connect(self.ws_url, additional_headers={"X-API-Key": self.api_key},
                                ping_interval=20, ping_timeout=10, open_timeout=15) as ws:
                    self._set(self.client.position(ASSET))  # seed / resync
                    for raw in ws:
                        self._handle(json.loads(raw))
            except (ConnectionClosed, OSError, TimeoutError, json.JSONDecodeError) as e:
                log.warning("WebSocket disconnected: %s", e)
            except Exception:
                log.exception("WebSocket error")
            self.connected.clear()
            time.sleep(5)

    def _handle(self, msg):
        kind = msg.get("type")
        data = msg.get("data") or {}
        if kind == "connected":
            self.connected.set()
            log.info("WebSocket connected")
            return
        if data.get("base") not in (None, ASSET):
            return

        if kind.startswith("order.") and kind != "order.updated":
            log.info("WS %s: %s %s %s qty=%s avg=%s", kind, data.get("type"), data.get("side"),
                     data.get("orderId"), data.get("quantity"), data.get("averageFillPrice"))
        elif kind == "account.updated":
            log.info("WS account.updated: balance=%s", data.get("balance"))

        if kind in ("position.opened", "position.updated"):
            # Events can arrive out of order: drop late updates for closed positions.
            if data.get("positionId") in self._closed_ids:
                return
            live = Decimal(data.get("quantity") or "0") > 0 and data.get("status", "open") == "open"
            self._set(data if live else None)
        elif kind in CLOSING_EVENTS:
            log.info("WS %s: %s realizedPnL=%s", kind, data.get("positionSide"),
                     data.get("realizedPnl"))
            self._closed_ids.add(data.get("positionId"))
            self._set(None)
            # Clean up any orphaned SL/TP leg off the WS thread, so a trade in
            # progress (holding trade_lock) never stalls event processing.
            threading.Thread(target=self._cleanup, daemon=True).start()

    def _cleanup(self):
        try:
            with self.trade_lock:
                if self.client.position(ASSET) is None:
                    cancel_conditionals(self.client)
        except Exception:
            log.exception("SL/TP cleanup failed")


# --- Trading logic -----------------------------------------------------------

def round_price(p):
    return p.quantize(Decimal(1).scaleb(-PRICE_DECIMALS), rounding=ROUND_DOWN)


def exit_side(position_side):
    return "sell" if position_side == "long" else "buy"


def cancel_conditionals(client):
    for o in client.open_orders(ASSET):
        if o["type"] in CONDITIONAL_TYPES:
            log.info("Cancelling %s %s", o["type"], o["orderId"])
            if not DRY_RUN:
                client.cancel(o["orderId"])


def ensure_protection(client, pos):
    """Make sure the position has a stop-loss and take-profit order sized to it."""
    qty = Decimal(pos["quantity"])
    existing = {o["type"]: o for o in client.open_orders(ASSET)
                if o["type"] in CONDITIONAL_TYPES and o.get("positionId") == pos["positionId"]}
    sl_ok = "stop_market" in existing and Decimal(existing["stop_market"]["quantity"]) == qty
    tp_ok = "take_profit_market" in existing and Decimal(existing["take_profit_market"]["quantity"]) == qty
    if sl_ok and tp_ok:
        return
    cancel_conditionals(client)

    entry = Decimal(pos["entryPrice"])
    sign = 1 if pos["positionSide"] == "long" else -1
    sl = round_price(entry * (1 - sign * SL_PCT))
    tp = round_price(entry * (1 + sign * TP_PCT))
    log.info("Protecting %s %s @ %s: SL %s TP %s", pos["positionSide"], qty, entry, sl, tp)
    for order_type, trigger in (("stop_market", sl), ("take_profit_market", tp)):
        client.submit({
            "positionId": pos["positionId"],
            "type": order_type,
            "side": exit_side(pos["positionSide"]),
            "positionSide": pos["positionSide"],
            "quantity": str(qty),
            "triggerPrice": str(trigger),
            "timeInForce": "GTC",
            "reduceOnly": True,
        })


def close_position(client, pos):
    cancel_conditionals(client)
    log.info("Closing %s %s", pos["positionSide"], pos["quantity"])
    client.submit({
        "type": "market",
        "side": exit_side(pos["positionSide"]),
        "positionSide": pos["positionSide"],
        "quantity": pos["quantity"],
        "timeInForce": "IOC",
        "reduceOnly": True,
        "closePosition": True,
    })


def open_position(client, stream, side):
    log.info("Opening %s %s %s", side, SIZE, ASSET)
    client.submit({
        "type": "market",
        "side": "buy" if side == "long" else "sell",
        "positionSide": side,
        "quantity": str(SIZE),
        "timeInForce": "IOC",
        "reduceOnly": False,
    })
    if DRY_RUN:
        return
    is_open = lambda p: p is not None and p["positionSide"] == side
    pos = stream.wait_for(is_open, timeout=10)
    if not is_open(pos):
        pos = client.position(ASSET)  # WS missed it; ask REST
    if is_open(pos):
        ensure_protection(client, pos)
    else:
        log.error("Entry submitted but no %s position appeared; check the account", side)


def tick(client, stream):
    if not client.healthy():
        log.warning("Propr core not OK; skipping this candle")
        return
    candles = closed_candles(ASSET, TIMEFRAME, EMA_SLOW * 5)
    if len(candles) < EMA_SLOW + 2:
        log.warning("Not enough candles (%d)", len(candles))
        return
    signal, crossed = crossover_signal(candles)
    pos = stream.position()

    if pos:
        log.info("Position: %s %s entry=%s uPnL=%s", pos["positionSide"], pos["quantity"],
                 pos["entryPrice"], pos["unrealizedPnl"])
    if crossed and (pos is None or pos["positionSide"] != signal):
        if pos:
            close_position(client, pos)
            stream.wait_for(lambda p: p is None, timeout=10)
        open_position(client, stream, signal)
    elif pos:
        ensure_protection(client, pos)


def sleep_until_next_candle():
    step = INTERVAL_MS[TIMEFRAME] / 1000
    wait = step - (time.time() % step) + 5  # small buffer so the candle is final
    log.info("Sleeping %.0fs until next %s candle", wait, TIMEFRAME)
    time.sleep(wait)


def main():
    rest_url, ws_url = ENVS[PROPR_ENV]
    client = ProprClient(rest_url, API_KEY)
    log.info("Starting: env=%s asset=%s tf=%s ema=%d/%d size=%s lev=%sx SL=%s TP=%s dry_run=%s",
             PROPR_ENV, ASSET, TIMEFRAME, EMA_FAST, EMA_SLOW, SIZE, LEVERAGE,
             SL_PCT, TP_PCT, DRY_RUN)
    while not client.healthy():
        log.warning("Propr core not OK; retrying in 30s")
        time.sleep(30)
    client.setup()
    if not DRY_RUN:
        client.set_leverage(ASSET, LEVERAGE)

    trade_lock = threading.Lock()
    stream = PositionStream(ws_url, API_KEY, client, trade_lock)
    stream.start()

    pos = stream.position()
    if pos:
        log.info("Adopting existing %s position", ASSET)
        ensure_protection(client, pos)

    while True:
        try:
            with trade_lock:
                tick(client, stream)
        except Exception:
            log.exception("Tick failed; will retry next candle")
        sleep_until_next_candle()


if __name__ == "__main__":
    main()
