# Forex Market Architecture — Milestone 7

## The three independent components (as specced)

```
┌─────────────────────┐   ┌──────────────────────┐   ┌─────────────────────┐
│  Market Data Engine │   │   Analysis Engine    │   │  Simulation Engine  │
│  bot._provider_bars │──▶│  analysis.py         │──▶│  simbroker.py       │
│  fetch_bars()       │   │  decide()            │   │  risk_gate → fill   │
│  market_watch()     │   │  (pure pandas)       │   │  (unchanged M6)     │
└─────────────────────┘   └──────────────────────┘   └─────────────────────┘
         │                         │                          │
         ▼                         ▼                          ▼
   candles (closed only)    sim/analysis.jsonl          orders/risk/ledger.jsonl
```

The analysis engine can change without touching the data or sim layers — it is
one pure module (`analysis.py`, no network, no I/O).

## Request flows

- **Market Watch** — `GET /api/market-watch` → one batched Yahoo `yf.download`
  for all 12 Yahoo instruments + one Alpaca call per equity → `decide()` per
  instrument → cached 10 min server-side → each instrument's record appended to
  `sim/analysis.jsonl` (deduped by source+instrument+candle).
- **Instrument detail** — `GET /api/instruments/{id}/detail?interval=` →
  `fetch_bars` (closed candles only) → candles + indicator series
  (`analysis.chart_payload`) + decision record + strategies on the instrument +
  last 50 history rows.
- **Sim step** (unchanged execution path) — `sim()` → `bars()` (daily) →
  MA-crossover signal → next-open fill → `risk_gate()` → `SimBroker.fill()`.
  After the step, `decide()` on the same frame is logged to `analysis.jsonl`
  with `strategy_signal` — the TA verdict is recorded for evaluation, the
  configured strategy remains the thing that trades.

## Where each spec section landed

| Spec | Implementation |
|---|---|
| §2 Market Watch | `v-markets` view: search, majors/crosses/metals/stocks/ETF tabs, decision filter, sortable columns (pair, price, change, rating…) |
| §3 Instruments | Registry from M6 already covers all 10 pairs + XAU/XAG proxies |
| §4–6 Analysis/Decision | `analysis.py`: EMA 9/21/50/200, SMA 20, RSI 14, MACD 12/26/9, Bollinger 20/2, ATR 14, ADX 14 → BUY/SELL/HOLD + evidence |
| §5 Multi-timeframe | `YF_INTRADAY` 1m/5m/15m/30m/1h/4h(resampled)/1d — analysis + detail page only; the sim engine stays daily (documented divergence) |
| §7 Explanation | `supporting[]`, `conflicting[]`, `explanation` in every record, rendered in the decision card |
| §8 Strategies | Existing strategy model (instrument/qty/cash per strategy, separate sim dirs) unchanged |
| §9 Workflow | Existing step engine: data → validate → signal → risk gate → fill → ledger. `decide()` records the TA verdict per step |
| §10 Forex risk | `spread_bps`/`precision`/`min_qty` per instrument (M6); check.py limits unchanged |
| §11 Detail page | `v-instrument`: candlestick + EMA/BB overlays, RSI + MACD panels, decision card, strategies, history |
| §12 History | `sim/analysis.jsonl` — one deduped record per (source, instrument, candle) |
| §13 PostgreSQL | **Does not exist in this project** — M6 divergence stands; JSON/JSONL by design (DATABASE_MIGRATION_REPORT.md) |
| §14 Provider audit | MARKET_DATA_INTEGRATION.md |

## Divergences (flagged, not hidden)

1. **No PostgreSQL** — spec table → file mapping in DATABASE_MIGRATION_REPORT.md;
   `analysis.jsonl` follows the same pattern.
2. **Intraday = analysis only.** The execution model (signal at close → fill at
   next open) is daily-bar based; intraday intervals feed the chart and
   `decide()` but do not place orders. `bot.py trade`/`sim`/`backtest` unchanged.
3. **The TA engine advises; the configured strategy trades.** `decide()` is the
   explainable "bot decision" shown in Markets/detail and logged per run. Wiring
   it as the live signal source is a config-level change for a later milestone —
   deliberately not done here so M6 backtest/sim parity stays intact.
4. **Bid/Ask columns omitted** — Yahoo daily/intraday candles carry no quotes;
   nothing is shown rather than a column of "—". Documented in data report.
5. **Exotic/regional groups** — registry has none; majors = pair containing USD,
   crosses = the rest (derived, no new fields).
