# TRADE_LIFECYCLE_ARCHITECTURE.md — Milestone 8

Simulation-only automated trade lifecycle. This document describes how a
signal becomes an open virtual position, how that position is monitored, and
how it closes — all inside the existing JSON/JSONL simulation engine.

## Pipeline

```
market data (providers, read-only)          analysis.decide()         strategy signal
        │                                        │                        │
        └────────────► _sim_step ────────────────┴────────────────────────┘
                            │
          1. fill pending order at bar open ──► risk_gate (authoritative)
                            │                         │ BLOCKED → orders.jsonl
                            ▼ PASS
          2. SimBroker.fill ──► signed position {qty±, avg_cost, side,
                            entry_price/date/ts, sl, tp, peak}
                            │
          3. intrabar exits: SL vs low/high, TP vs high/low (stop wins ties)
                            │
          4. queued exits: trailing_stop, max_holding ──► pending order
                            │                           (fills next open, risk-gated)
          5. crossover signal (never overwrites a queued exit)
                            │
                            ▼
               orders.jsonl (reason, pnl, q2u) · state.json · ledger.jsonl
```

## Position record (state.json `positions[symbol]`)

| field | meaning |
|---|---|
| `qty` | signed: `+` long, `−` short |
| `avg_cost` | volume-weighted entry in quote currency |
| `side` | `long` / `short` |
| `entry_price`, `entry_date`, `entry_ts` | entry metadata |
| `sl`, `tp` | absolute stop-loss / take-profit, rounded to instrument precision |
| `peak` | best close since entry (trailing-stop reference) |
| (state `q2u[symbol]`) | quote→USD conversion rate used for P&L |

## Exit model

Exit levels come from **strategy config only** (`stop_loss_pct`,
`take_profit_pct`, `trailing_pct`, `max_holding_days`, `short`). No universal
rules are invented; a strategy with none of these behaves exactly as before.

- **SL / TP**: evaluated intrabar against bar `low`/`high`, filled at the stop
  or target price. If one bar hits both, the stop wins (pessimistic).
- **Trailing stop**: tracks the best close (`peak`); on breach it queues a
  market exit at the next open, reason `trailing_stop`.
- **Max holding**: `entry_date + max_holding_days` queues a next-open exit,
  reason `max_holding`.
- **Manual**: `POST /api/strategies/{id}/close` fills at the last mark,
  reason `manual_close`.
- **Signal**: crossovers still queue next-open orders; a signal that would
  close a position carries its exact held quantity.

Queued exits reuse the pending-order path, so they are risk-gated, persisted
(survive restarts), expire after 4 stale days, and can never be overwritten by
a fresh crossover signal. A queued exit is dropped if the position was already
closed (e.g. manually) and capped at the remaining quantity — it can never
reverse the book. Intrabar protective fills and manual closes bypass the risk
gate deliberately: a stop must never be vetoable.

## Currency handling

`simbroker.fill` takes `q2u` (quote→USD rate). `_quote_usd()` derives it from
the registry: `EURJPY`→`1/USDJPY`, `EURGBP`→`GBPUSD`, USD-quoted → `1.0`.
Missing conversion instruments fail loudly — a position is never valued in
the wrong currency.

## Shorts

Accounting supports shorts (negative qty, mirrored SL/TP, cover P&L), but
execution requires `strategy.short: true` **and** the risk config's
`allow_short` — the risk gate remains authoritative and stays `false` by
default.

## Persistence (documented divergence)

PostgreSQL does not exist in this repo; per M6's standing decision the durable
store is `state.json` + `orders.jsonl` + `ledger.jsonl` + `risk.jsonl` per
strategy under `sim/<id>/`, plus `sim/analysis.jsonl`. Order records now carry
`reason`, `pnl`, `q2u`; positions carry full lifecycle metadata.
