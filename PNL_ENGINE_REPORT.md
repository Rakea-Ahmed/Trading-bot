# PNL_ENGINE_REPORT.md — Milestone 8

How profit and loss is calculated in the simulation engine.

## Where P&L is computed

`simbroker.SimBroker.fill` — the only place cash and realized P&L change.

| event | cash | realized pnl |
|---|---|---|
| buy (open/add long) | `− qty·price·q2u − commission` | — |
| sell (close long) | `+ qty·price·q2u − commission` | `(price − avg)·qty·q2u − commission` |
| sell (open/add short) | `+ qty·price·q2u − commission` | — |
| buy (cover short) | `− qty·price·q2u − commission` | `(avg − price)·qty·q2u − commission` |

Realized P&L is recorded on the closing order (`pnl` field, USD) and appended
to `orders.jsonl`. Unrealized P&L is derived, never stored:
`(mark − avg)·qty·q2u` (signed qty makes shorts work), marked at the last bar
close in `state.prices` and served by `/api/account`.

## Costs

Per fill: `slippage_bps + spread_bps/2` of the fill price (per side) plus flat
`commission`. The exit fill gets the same cost model — costs are charged on
both legs, so net P&L already includes spread and slippage.

## Forex quote-currency conversion

Stock-style `qty·price` is wrong for pairs quoted in non-USD. Every fill
carries `q2u` (quote→USD):

- `EURUSD` → `1.0`
- `EURJPY` → `1 / USDJPY close`
- `EURGBP` → `GBPUSD close`

`_quote_usd()` looks the conversion pair up in the instrument registry and
fetches its close; if no registered conversion exists it raises — positions
are never silently valued in the wrong currency. Backtests (`simulate()`)
stay in quote currency, consistent with pre-M8 behavior.

Deterministic test: 10 units EURJPY bought at 150 with USDJPY=150 costs
¥1500 = $10, not $1500; closing at 160 realizes ¥100 = $0.67 USD.

## Aggregation

`/api/analytics` (`_metrics_for` + `by_symbol`):

- gross profit / gross loss — sum of positive / negative `pnl`
- net P&L — sum of all `pnl`
- wins / losses / win rate / profit factor — over closing fills
- avg holding days — entry fill paired with the next `pnl`-bearing fill
- per-symbol breakdown — `by_symbol[]` from persisted fills

Equity curve, drawdown, Sharpe and return are unchanged from M4/M6.

## Verified

`test_lifecycle.py`: long open/close P&L, short open/cover P&L, JPY-quote
conversion, commission reduction, spread+slippage fill pricing, per-symbol
aggregation, avg holding. 92/92 suite green.
