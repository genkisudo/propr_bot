# propr_bot

ETH EMA-crossover trading bot for [Propr](https://www.propr.xyz/developers) (Hyperliquid perps).

- **Signal:** EMA 9/21 crossover on 15m ETH candles from Hyperliquid's public API. Flips long/short on each cross.
- **Risk:** 0.01 ETH at 2x leverage. Stop-loss (−1.5%) and take-profit (+3%) are placed as orders on Propr, so they protect the position even if the bot is down.
- **Real time:** the Propr WebSocket keeps the bot's view of the position current and cleans up leftover SL/TP orders.
- **Restarts:** an existing ETH position is adopted and protected.

## Run locally

```bash
uv sync
cp .env.example .env   # then fill in PROPR_API_KEY and ACCOUNT_ID
uv run bot.py          # DRY_RUN=true by default: logs orders, sends nothing
```

## Deploy on Railway

1. New project → **Deploy from GitHub repo** → `genkisudo/propr_bot`. `railway.json` sets the start command (`uv run bot.py`) and restarts the bot if it crashes.
2. In **Variables**, set:

   ```
   PROPR_API_KEY=pk_live_...
   PROPR_ENV=live
   DRY_RUN=false
   ACCOUNT_ID=urn:prp-account:SgdgFaQJRVwx
   ```

   - `ACCOUNT_ID` works with or without the `urn:prp-account:` prefix. Without it, the bot uses the first active account; you have several.
   - Enter values only. Railway doesn't strip the `# comments` that `.env.example` has.
   - `PROPR_ENV` defaults to `beta`. The current key is Live-only, so it must be `live`.
   - All other settings (size, leverage, SL/TP, timeframe) are optional; see `.env.example` for defaults.
3. Deploy, then check the logs for `Trading challenge account urn:prp-account:SgdgFaQJRVwx` and `WebSocket connected`.
4. Run only **one** replica. Two instances would both trade the same account.

## To do later

- [ ] **Deploy to Railway** (steps above) and watch the first few candles in the logs.
- [ ] **Watch the first real SL/TP trigger.** Untested so far: when a stop-loss or take-profit fires, check that the other order gets cancelled (`WS position.stop_loss.hit` / `take_profit.hit`, then `order.cancelled`).
- [ ] **Watch the first real crossover flip** (close + open in one step) in the logs.
- [ ] **Beta testing (optional):** create an account and key at app.beta.propr.xyz, then use `PROPR_ENV=beta`. The current key only works on Live.
- [ ] **Rotate the API key** at app.propr.xyz/settings if it was ever shared or pasted anywhere, then update it on Railway.
- [ ] **Before using a funded account:** complete KYC in Settings; otherwise every order is rejected. Then point `ACCOUNT_ID` at the funded account.
- [ ] **Alerts (optional):** add Telegram or Discord notifications for fills, SL/TP hits and errors. Right now the bot only logs to stdout.
- [ ] **Live prices (optional):** subscribe to the WebSocket `mark.updated` stream if the bot later needs live PnL or bot-managed stops. It isn't needed for candle signals.
- [ ] **Tune the strategy** after a week or two of results: timeframe, EMA periods, SL/TP %, size.
- [ ] **Clean up the old example scripts.** `propr_bot.py` places a real BTC order when run, and `propr_bot_angent.py` is superseded by `bot.py`.

See `CLAUDE.md` for API rules, pitfalls and the API behavior verified in live tests.
