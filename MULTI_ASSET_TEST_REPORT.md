# Multi-Asset Test Report — executed, not asserted

## Automated tests (all executed, all passing)

`uv run test_bot.py` → **37 passed**
`pytest test_server.py` → **19 passed** (total suite 56)
Repo suite (trader-skill) unchanged.

New engine tests (test_bot.py):
- `test_instrument_registry` — all expected ids, providers, precisions; xageur inactive
- `test_instrument_of_fallback` — id/symbol/dict resolution + alpaca fallback
- `test_yahoo_normalization` — MultiIndex flatten, lowercase cols, UTC index
- `test_provider_dispatch_errors` — inactive instrument and non-daily interval raise
- `test_risk_gate_forex_ticker_waiver` — real check.py subprocess: EURUSD blocked as
  "stock", PASS as "forex", waiver recorded in risk.jsonl
- `test_sim_forex_fill` — end-to-end offline sim: pending buy → next-open fill at
  half-spread, 5-decimal precision, mark price in state
- `test_simulate_spread_costs_money` — 200bps spread strictly lowers final equity
- `test_run_backtest_instrument` — instrument cfg → category/spread recorded in artifact

New API tests (test_server.py):
- `test_instruments_endpoint` — listing, category filter, symbol search
- `test_create_forex_strategy` — eurusd strategy persisted with category/instrument
- `test_unsupported_instrument_rejected` — xageur → HTTP 422 (not fabricated)
- `test_backtest_instrument_offline` — instrument backtest records category+spread
- `test_orders_carry_category` — orders tagged with instrument category

## Live verification (actually executed against real providers)

```
POST /api/strategies instrument=eurusd → {"created":"eurusd-10-30","category":"forex"}
POST /api/strategies instrument=xauusd → {"created":"xauusd-10-30","category":"metals"}
POST /api/strategies instrument=xagusd → {"created":"xagusd-10-30","category":"metals"}
POST /api/run-all → all 5 strategies ok:true
```

Persisted marks after the run (sim/<id>/state.json):
- eurusd-10-30: last_bar 2026-11-20, EURUSD 1.09697 (5-decimal precision)
- xauusd-10-30: last_bar 2026-11-20, XAUUSD 3515.40 (GC=F proxy)
- xagusd-10-30: last_bar 2026-11-20, XAGUSD 41.070 (SI=F proxy)

Real Yahoo backtest via API: `POST /api/backtests instrument=xauusd` →
2026-01-07 → 2026-11-20, return −1.75%, 4 trades, spread modelled.

## Explicitly NOT verified

- Intraday intervals — deliberately unsupported (clear error at dispatch).
- XAUEUR/XAGEUR — unsupported, marked inactive; creation attempts return 422.
- Yahoo's long-term endpoint stability — unofficial provider, documented risk.
