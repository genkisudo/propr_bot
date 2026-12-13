# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Overview

Deploy steps and the to-do list live in `README.md`.

Python trading bots for the Propr prop-firm API (`https://api.propr.xyz/v1`), which trades Hyperliquid perps. API docs: https://www.propr.xyz/developers (Python SDK at github.com/XBorgLabs/propr-docs). Endpoint notes written here live in `*.md` files (e.g. `users_me.md`).

Dependencies are managed with uv (`pyproject.toml` + `uv.lock`); run `uv sync`. There's no test suite or linter.

## Running

- `uv run bot.py`: the main bot. It runs an EMA crossover on ETH (fast/slow periods set by `EMA_FAST`/`EMA_SLOW`) using Hyperliquid public candles (`POST https://api.hyperliquid.xyz/info`, `candleSnapshot`), because Propr has no market-data endpoint. It wakes on each candle close, flips long/short on a cross, and attaches exchange-side `stop_market` and `take_profit_market` orders (reduceOnly, with `positionId`). A background thread (`PositionStream`) listens on the Propr WebSocket (`wss://api[.beta].propr.xyz/ws`, `X-API-Key` header) and keeps a live position cache. It re-syncs from REST on every reconnect, falls back to REST while disconnected, and cancels the leftover SL/TP order when the other one fires. Trading actions take `trade_lock`. On startup it adopts any open position and makes sure SL/TP orders exist for it. Settings come from env vars (see `.env.example`). `DRY_RUN=true` (the default) logs orders without sending them. `PROPR_ENV=beta|live` picks the environment; Beta needs its own key. `ACCOUNT_TYPE` (auto/funded/challenge) and `ACCOUNT_ID` (bare ID or full `urn:prp-account:` form) choose the account; the user has several active challenge accounts, so pin `ACCOUNT_ID` in deployment. Railway runs it via `railway.json`.
- Note: the live `/leverage-limits/effective` response differs from the docs (`defaults` dict; ETH max is 6x).

- `python propr_bot.py`: linear quickstart script. **It places a real limit buy order (0.001 BTC @ 90000) and then cancels the first open order on the live account.** Don't run it just to "test" something; call read-only endpoints with curl instead.
- `propr_bot_angent.py`: defines the reusable `ProprClient` class only (no entry point). It reads `PROPR_API_KEY` from the environment but does **not** call `load_dotenv()`, so callers must load `.env` first.

Auth: `.env` holds `PROPR_API_KEY` (`pk_live_...`), sent as the `X-API-Key` header. Read-only check: `curl -H "X-API-Key: $PROPR_API_KEY" https://api.propr.xyz/v1/users/me`.

## API flow (shared by both files)

1. Resolve a tradeable `accountId`: check funded accounts first (`GET /book-account-issuances?status=active`), then fall back to paper challenge accounts (`GET /challenge-attempts?status=active`).
2. All trading is scoped under `/accounts/{accountId}/...` (`positions`, `orders`, `orders/{orderId}/cancel`).
3. Orders are POSTed as `{"orders": [...]}` batches. Each order needs a fresh ULID `intentId` (idempotency key), and numeric fields (`quantity`, `price`) are sent as **strings**. Market orders use `IOC`, limit orders use `GTC`.
4. List responses wrap results in `data`. Positions can include zero-quantity entries, which `ProprClient.get_positions` filters out using `Decimal`.
5. Errors look like `{"code": <int>, "message": "..."}` (e.g. `401` → `code 10002 unauthorized`). The rate limit is 1,200 req/min.

## Key Rules for AI Agents Building Bots

From the official quickstart (github.com/XBorgLabs/propr-docs, `docs/quickstart.md`):

1. Load the API key from environment variables. Never hardcode it.
2. Use `Decimal` for all monetary math, never `float`. Every monetary value is a string.
3. Generate a new ULID for every order: `str(ULID())`. Reusing an `intentId` won't place a duplicate order, which protects against double sends.
4. Set `reduceOnly: true` on every closing or reducing order. Without it, a sell on a long can open a new short. Per the docs, this is the most common bot mistake.
5. Create and cancel endpoints return `201`, so treat `200` and `201` both as success. A `400` on cancel means the order was already filled or cancelled, which is safe to ignore.
6. Track exposure internally. Positions merge per asset and side, so you can't tell bot fills from manual trades by reading positions.
7. Filter out positions with `quantity == "0"`. Closed positions can linger.
8. Use `timeInForce: "IOC"` for market orders so they never rest on the book.

## Tips for Bot Development

From the Propr developer site (Guides tab):

- Check `GET /health/services` before each trading session. If `core` isn't `"OK"`, don't trade.
- Prefer the WebSocket over REST polling. It sends `order.filled`, `position.updated` and `trade.created` events.
- **REST prices lag the market.** For live per-asset prices, subscribe to the WebSocket `mark.updated` stream and compute uPnL, equity and liquidation prices locally (see "Deriving Live Values" in the site's Integration tab). `position.updated` only fires on fills.
- An `accountId` comes from one of two places: funded accounts (`GET /book-account-issuances`) or paper challenge accounts (`GET /challenge-attempts`). Check both, because a trader can be in either stage or run both in parallel. Each challenge attempt creates a new `accountId`, so resolve it at startup instead of caching it.
- Challenge rules (max drawdown, daily loss limit, leverage) are enforced on the server. Orders that would break them are rejected with `400`.
- One API key per account. If it leaks, regenerate it at app.propr.xyz/settings. In deployment (Railway, Render, etc.), set it as an environment variable instead of shipping `.env`.

## Common Pitfalls

| Pitfall | Solution |
|---|---|
| `GET /orders?status=active` or `?status=triggered` returns `400` | Filters take exact enums: `side` (buy/sell), `positionSide` (long/short), `type` (market/limit/stop_*/take_profit_*), `status` (pending/open/…/expired). |
| Bot tries to cancel already-filled orders | Filter by status and track your own `orderId`s. Untriggered SL/TP orders are `pending`, not `open` (see below). |
| Bot can't find its own positions (merged into an existing one) | Track fills internally; don't rely on position IDs. |
| Funded account, but the bot only checks `/challenge-attempts` | Check `/book-account-issuances` first, then fall back to `/challenge-attempts`. |
| Funded-account orders rejected: KYC not verified | The trader must complete KYC in Settings before a bot can trade a funded account. |

## Verified API behavior (live tests, 2026-12-13)

Things the official docs don't say, or get wrong:

- **Untriggered SL/TP orders have status `pending`, not `open`.** `GET /orders?status=open` doesn't return them; query `status=pending` as well (`ProprClient.open_orders` does both). Missing this causes duplicate SL/TP orders on every candle.
- Closing a position with `closePosition: true` makes the server cancel its attached SL/TP orders (`order.cancelled` events follow).
- Market entries come back `filled` in the 201 response.
- WebSocket events can arrive out of order (`order.filled` before `order.created`). Don't rely on event order.
- Position events carry the full position object (`base`, `quantity`, `positionSide`, `positionId`, `realizedPnl`).
- The margin-config list endpoint doesn't exist; use `GET /accounts/{id}/margin-config/{asset}`, then `PUT .../margin-config/{configId}`.
- Fees on the challenge account were 0.045% (`tradingFeeRate: 0.00045`), not the documented 0.075%.
