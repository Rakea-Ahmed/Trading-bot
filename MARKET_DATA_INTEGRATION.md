# Market Data Integration — Milestone 7 (verified live 2026-11-22)

Extends the M6 provider audit (MARKET_DATA_PROVIDER_REPORT.md). Providers
unchanged: Alpaca read-only for US stocks/ETFs, Yahoo via yfinance for
forex `=X` pairs and CME metal futures proxies. No keys beyond the existing
Alpaca paper key; nothing new to leak.

## What was verified live today

- `yf.download("<12 tickers>", period="1y", interval="1d", group_by="ticker")` —
  one call returns all Yahoo instruments; used by `market_watch()`.
- Intraday on `EURUSD=X`: `1m` (7d max), `5m`/`15m`/`30m`/`1h` (60–730d) all
  return real candles. `4h` has no Yahoo interval — fetched as 1h and resampled
  (`bot._yahoo_bars`).
- Weekend data: last daily candles are Friday 2026-11-20 (some pairs show
  Sat 11-21). Freshness threshold = 120h for daily bars to cover the weekend.

## Data-quality rules (unchanged shape, now per-interval)

- **Closed candles only.** `fetch_bars()` drops today's daily candle; for
  intraday it drops the last bar when `bar_start + interval > now`. No signal is
  ever computed on a forming bar (no look-ahead).
- **Insufficient history fails visibly** — `decide()` returns `ok=False`,
  `fetch_bars` raises under `min_bars` (60); the watch table shows the row's
  error, nothing is fabricated.
- **Provider errors are per-row** — one dead symbol shows an error cell in
  Market Watch and never sinks the table or fakes a price.
- **Retries** — provider calls go through `with_retries` (3 attempts); a failed
  batch marks every Yahoo row with the fetch error.
- **Rate limits** — watch results are cached 10 min server-side
  (`_WATCH_TTL`); `/api/market-watch/refresh` forces a fetch (auth'd).
- **Bid/Ask** — not available from either provider's candle APIs. The columns
  are intentionally omitted rather than shown empty; spreads are modeled as
  `spread_bps` assumptions, not quotes (see cost model).
- **Metals are proxies** — `GC=F`/`SI=F` futures, labeled in registry + UI.
  OANDA practice remains the documented upgrade for true spot.
- **Interval availability is per-provider** — `instrument_intervals()`:
  Yahoo gets 1m–1d, Alpaca only `1d`; an unsupported interval raises
  `RuntimeError` (tested).
