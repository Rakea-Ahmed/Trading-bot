# Multi-Asset Architecture — Milestone 6

## Provider chain (unchanged shape, now multi-provider)

```
instrument registry (instruments.json)
        │
   provider dispatch            bot._provider_bars(days, inst, interval)
   ├─ alpaca → _alpaca_bars     US stocks + ETFs, IEX feed, paper key, read-only
   └─ yahoo  → _yahoo_bars      forex =X pairs + CME metals futures, yfinance, no key
        │  normalized OHLCV daily candles (UTC index, lowercase cols)
        ▼
   bars()  → drop today's forming candle → MAs → validate history
        ▼
   strategy engine (signal/_sim_step)   — instrument-agnostic
        ▼
   SimBroker fills: half-spread + slippage per side, instrument price precision
        ▼
   JSON/JSONL persistence → FastAPI → dashboard
```

## Instrument resolution

`bot.instrument_of(key)` — accepts a strategy dict, instrument id, or symbol:

1. `strategy["instrument"]` → registry id lookup
2. `strategy["symbol"]` → registry symbol lookup
3. unregistered symbol → synthetic Alpaca-stock instrument (backward compat —
   any US ticker still works exactly as before M6)

A strategy created via the API stores both `instrument` (registry id) and the
canonical `symbol`; `sim()` re-resolves on every run, so registry edits take
effect without touching strategy config.

## Cost model per category

| Category | Commission | Spread | Slippage |
|---|---|---|---|
| stock / etf | config commission ($) | ~0 | `slippage_bps` |
| forex / metals | usually 0 | `spread_bps` from registry (half charged per side) | `slippage_bps` |

Effective per-side cost = `(slippage_bps + spread_bps/2) / 10000`. Both `simulate()`
(backtest) and `_sim_step` (live sim) use the same formula — backtest/sim parity preserved.

## Risk gate and categories

`check.py` enforces a US-ticker shape rule (`^[A-Z]{1,5}…$`) that would reject
EURUSD/XAUUSD outright. `risk_gate()` is now category-aware: for non-stock
categories, only that one reason is waived and **recorded as waived** in
risk.jsonl. Every other check — min/max order USD, position %, cash buffer,
duplicates, daily limits — still runs unchanged. A blocked order still cannot fill.

## Persistence (no PostgreSQL — see DATABASE_MIGRATION_REPORT.md)

- `instruments.json` — the instrument registry (new, versioned in repo)
- `config.json` — strategies gain optional `instrument`, `spread_bps` keys
- `sim/<id>/` — state/orders/ledger/risk unchanged; order records gain
  instrument-precision prices; risk.jsonl entries gain `category`/`instrument`/`notional`
- `runs/backtest-*.json` — config block gains `instrument`/`category`/`spread_bps`

## Boundaries kept

- Simulation-only: no brokerage order path exists anywhere.
- Alpaca used read-only (market data). Yahoo used read-only (public candles).
- No API key for Yahoo → nothing new to leak; Alpaca keys stay server-side in .env.
- Daily candles only. Intraday intervals raise a clear error at the dispatch layer.
