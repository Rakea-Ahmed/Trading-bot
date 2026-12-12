# Database Migration Report — Milestone 6

## Reality check: there is no PostgreSQL

The milestone spec assumed a self-managed PostgreSQL database. **This project
does not use one.** Persistence is file-based and deliberately stays that way
per earlier architecture decisions (no unnecessary infrastructure):

| Spec table | Actual storage |
|---|---|
| instruments | `instruments.json` (registry, versioned in repo) |
| market_data_providers | `instruments.json → providers` block |
| market_data_candles | fetched live per run; latest marks in `sim/<id>/state.json → prices` |
| strategies | `config.json → strategies[]` |
| simulation_accounts | `sim/<id>/state.json` (cash, positions, equity) |
| simulated_positions | `sim/<id>/state.json → positions` |
| simulated_orders | `sim/<id>/orders.jsonl` + `state.json → pending` |
| backtest_runs / results | `runs/backtest-*.json` |
| account audit | `sim/<id>/ledger.jsonl` |
| risk audit | `sim/<id>/risk.jsonl` |

Adding PostgreSQL now would be a rewrite of working persistence for zero user
benefit on a single-operator tool. If multi-user access or querying across
thousands of orders is ever needed, the `sim/` directory layout maps 1:1 onto
the tables above.

## "Migration" applied (additive, reversible, existing records preserved)

- `config.json` strategies: new optional keys `instrument`, `spread_bps`
  — absent = stock semantics, exactly the old behavior.
- `sim/<id>/orders.jsonl`: fill records now carry instrument-precision prices;
  schema otherwise unchanged. Old records still parse.
- `sim/<id>/risk.jsonl`: entries gain `category`, `instrument`, `notional`.
- `sim/<id>/state.json`: `prices` map already existed (M5.1).
- `runs/backtest-*.json`: config block gains `instrument`/`category`/`spread_bps`;
  older run files still render (summary falls back to symbol → category).
- New file: `instruments.json`.

No destructive changes, no renamed keys — a `git checkout` of the old code
still runs on today's data files.
