# Milestone 6 Report — Multi-Asset Market Support

## What changed

| Layer | Change |
|---|---|
| `instruments.json` | NEW — 19 instruments: 3 stocks, 3 ETFs, 10 forex pairs, 4 metals (2 active, 2 unsupported) |
| `bot.py` | `instrument_of()` resolution, `_yahoo_bars`/`_yahoo_normalize`, `_provider_bars` dispatch, instrument-aware `bars()`, half-spread + precision in `simulate`/`buy_and_hold`/`_sim_step`/`run_backtest`, canonical symbol from instrument |
| `simbroker.py` | `fill(precision=…)`, `risk_gate(category, meta)` — waives only the US-ticker-shape reason for non-stock categories, recorded in risk.jsonl |
| `server.py` | `GET /api/instruments` (+category/q filters), `instrument` on create/edit/backtest, `spread_bps`/`interval` on backtests, `category` on summaries/orders/analytics/run-summaries, `providers` health in monitoring |
| `web/index.html` | instrument selectors in create + backtest forms (optgroups by market), category filter on Strategies and Analytics, category tags on cards/orders/backtests, Market-data providers table in Monitoring, per-category counts in status |
| `config.json` | live: +3 strategies (eurusd-10-30, xauusd-10-30, xagusd-10-30) with instrument + spread_bps |

## Acceptance criteria — status

- Stock functionality preserved — yes: fallback instrument keeps old behavior; 56 tests green
- Forex discoverable/selectable — yes: 10 pairs, live-run verified (EURUSD 1.09697 @ 2026-11-20)
- Gold/silver discoverable — yes via GC=F/SI=F futures proxies (documented approximation)
- Historical data for supported instruments — yes: real XAUUSD backtest 2026-01-07→11-20
- Strategies configurable per asset class — yes: instrument field on create/edit
- Backtests across instruments — yes: spread-aware costs, category persisted in artifacts
- Correctly recorded virtual orders — yes: precision prices, category tags, risk meta
- Analytics from stored data — yes: category filter added
- Persistence — yes: additive schema changes, old files still valid (see DATABASE_MIGRATION_REPORT.md)
- Risk controls enforced — yes: all check.py checks still run; only the ticker-shape reason waived, auditable
- No brokerage execution — unchanged: none exists

## Divergences from the spec (flagged, not hidden)

1. **No PostgreSQL exists** in this project — persistence is JSON/JSONL by design.
   The proposed schema is documented in DATABASE_MIGRATION_REPORT.md; no DB was added.
2. **No spot metals provider without a key** — Yahoo's GC=F/SI=F futures are used
   as labeled proxies. OANDA practice (free, official, real spot) is the documented
   upgrade path.
3. **Daily candles only** — intraday intervals fail with a clear error. The engine's
   fill model (signal at close → next open) is daily-bar based.
4. Stooq was evaluated and rejected (bot-detection wall), verified live.

## Known limits

- Yahoo is unofficial; if it breaks, `with_retries` fails the run visibly
  (Monitoring shows the strategy/provider degraded — no silent fallback to fake data).
- check.py's `max_order_usd: 2000` will block a ~$3.5k XAUUSD unit order — that is
  correct risk behavior, visible in Risk Center; raise the limit in trader/config.json
  if larger simulated metals positions are wanted.
- qty is now a float (forex needs 1000+ units).
