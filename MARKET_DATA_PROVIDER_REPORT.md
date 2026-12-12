# Market Data Provider Report — Milestone 6 audit (verified live 2026-11-22)

## What Alpaca actually supports

Alpaca `StockHistoricalDataClient` (the integration already in bot.py):
- **US stocks** — yes (IEX free feed; SIP needs paid plan)
- **US ETFs** — yes
- **Forex** — **no**
- **Precious metals** — **no**
- **Crypto** — separate client, out of scope

Alpaca cannot supply forex or metals. A second provider is required.

## Candidates evaluated

| Provider | Forex | Metals | Cost | Verdict |
|---|---|---|---|---|
| Alpaca | no | no | free | stocks/ETFs only — kept |
| Stooq CSV | yes | yes | free | **rejected** — returns a JavaScript proof-of-work page to non-browser clients (verified live); unusable server-side |
| Yahoo via yfinance | yes (=X) | via futures | free, no key | **adopted** — verified live |
| Alpha Vantage | yes | no spot metals | free key, 25 req/day | alternative if a key is added |
| Twelve Data | yes | yes | free key, 800 req/day | best documented official API; needs key |
| OANDA practice | yes | yes (XAU/XAG spot) | free w/ signup | best for true spot metals; needs token |
| Frankfurter (ECB) | yes | no | free | reference rates only, no OHLCV |

## Yahoo — verified live 2026-11-22

Working: `EURUSD=X GBPUSD=X USDJPY=X USDCHF=X AUDUSD=X NZDUSD=X USDCAD=X
EURGBP=X EURJPY=X GBPJPY=X` (all 10 pairs), `GC=F` gold, `SI=F` silver, `SPY`.

Not found (reported unsupported, not fabricated): `XAUUSD=X`, `XAGUSD=X`,
`XAGEUR=X`, `XAU=X`.

**Honest limitations of the adopted provider:**
- Unofficial endpoint; rate limits and schema can change without notice.
- Daily candles only in this integration.
- `GC=F`/`SI=F` are futures proxies for spot gold/silver — near-spot pricing
  with roll/basis effects, clearly labeled in the registry and UI.
- No API key required → nothing to expose; still, yfinance is lazily imported
  so stock-only operation has no extra dependency.

**Upgrade path** (documented, not implemented — needs no code change in engine):
set a `provider` entry for `oanda`/`twelvedata` in instruments.json and add a
`_oanda_bars()`/`_twelvedata_bars()` branch in `bot._provider_bars`. OANDA
practice is the recommended next step for true XAUUSD/XAGUSD spot.

## Missing-data handling

- Empty provider response → `RuntimeError: no bars returned` → run recorded
  failed (visible in Monitoring), state untouched.
- Today's still-forming candle is always dropped (`bars()` filters index < today).
- Stale pending orders (>4 calendar days) expire rather than fill at old prices.
- Inactive registry instruments fail fast with `unsupported: <note>`.
