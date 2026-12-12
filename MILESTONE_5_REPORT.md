# Milestone 5 — Functional Trading Platform

Status: **complete**. Verified 2026-11-19. Monetra layout and `#A6F432` identity preserved.

## Root causes of the "missing data" (found, not guessed)

| Symptom | Actual cause | Fix |
| --- | --- | --- |
| Backtests table mostly empty | `_run_summary` read `r["metrics"]` — run files never had that key; metrics live under `crossover` | rewritten; also `trades` count was shadowed by the trade *list* → `[object Object]` bug, now `len()`-counted |
| Analytics had no metrics | no endpoint computed sim metrics — only raw equity existed | new `/api/analytics`: per-strategy + portfolio metrics from real equity/fill data |
| Orders had no IDs/detail | `fill()` recorded no `id`, no `ts`, no sell `pnl`; pending orders invisible | fill records get `id`/`ts`/`pnl`; pending merged into `/api/orders` |
| Risk center empty | only latest verdict persisted (`risk.json`) — no history | every gate verdict appended to `risk.jsonl`; `/api/risk` returns history + `trader/config.json` limits |
| No backtest trigger | `backtest()` was print-coupled to global CFG | refactored into `run_backtest(cfg, source)`; `POST /api/backtests` |

## New/changed endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/api/backtests` | run parameterized backtest (symbol, MA, days or start/end, capital, costs) → saved run + metrics |
| GET | `/api/backtests/{file}` | full artifact: config, range, metrics, equity curve, trade log |
| PATCH | `/api/strategies/{id}` | edit symbol/MA/qty/cash (validated fast<slow) |
| DELETE | `/api/strategies/{id}` | removes config entry; sim dir **archived** to `<id>.deleted-<ts>`, never wiped |
| GET | `/api/analytics` | per-strategy + portfolio metrics (return, maxDD, Sharpe, win rate, PF), equity series |
| GET | `/api/orders` | now includes pending orders with signal_date + order id |
| GET | `/api/risk` | adds `history` (risk.jsonl) + `limits` |
| GET | `/api/monitoring` | adds uptime, provider health, failed_runs, recovery events, last_run |

Engine changes: `simbroker.fill` records `id`, `ts`, and realized `pnl` on sells; pending orders carry an `id` linked through the fill; `risk_gate` logs every verdict to `risk.jsonl`. No execution path was added — Alpaca remains read-only market data.

## Frontend (all 7 nav items functional)

- **Overview** — unchanged Monetra layout, live data.
- **Analytics** — strategy/symbol/date-range filters; 8 metric cards; equity curve, daily returns, drawdown, normalized strategy comparison, monthly performance. Thin data → informative empty states, never fake numbers.
- **Strategies** — full stat cards (capital, equity, cash, return, maxDD, fills, W/L, last bar, pending, positions, last-5 orders) + create, edit (PATCH), run step, pause/resume, delete with confirm.
- **Backtests** — run form wired to the real engine, result panel (metrics + equity vs buy&hold overlay + trade log), saved-runs table, checkbox comparison overlaying normalized curves.
- **Orders** — status/strategy/symbol/date filters, expandable detail rows (order id, signal date, fill ts, commission, P&L, cash after, risk verdict).
- **Risk Center** — accepted/rejected counts, enforced limits, full verdict history.
- **Monitoring** — backend/provider/uptime/last-run cards, strategy health with recovery instructions, run history, failed runs + recovery events, log tail.

## Tests (actually executed)

`test_bot.py` 29 + `test_server.py` 12 = **41 passed**; trader-skill **175 passed**.
New API tests: pending-order merge, edit validation + delete archive, offline backtest run + detail + sim-state isolation, analytics metrics shape, monitoring keys, and an end-to-end workflow test (create → backtest → run → persisted state → pause/resume).
Live check: `POST /api/backtests` for MSFT 10/30 returned +6.67% / −18.22% MDD / 14 trades and saved `backtest-20261119-114244.json` — confirmed rendering in the UI.

## Milestone 5.1 — Virtual Account & Simulation Controls

- `GET /api/account` — per-strategy + total balances from persisted state: initial capital, equity, cash, positions MV, realized (Σ sell-fill `pnl`), unrealized (Σ mark − cost), return %, open positions, `recon_ok` flag enforcing **equity = cash + positions MV**. No double counting: realized only from completed sells, unrealized only from open positions.
- `POST /api/pause-all` — pauses every strategy via the same state flag.
- `ledger.jsonl` — new per-strategy audit trail; `init deposit` on account creation, signed cash movement on every fill.
- `state.prices` — sim step records each symbol's last bar close; the positions table marks to it (falls back to entry price pre-first-mark).
- Account view: controls card (step-based disclaimer, run/pause-all, last successful run, per-strategy status), 8 VIRTUAL USD cards, positions table, ledger audit, daily equity history. All "running"/"live" labels renamed to **active** — nothing runs continuously.
- Tests: `test_account_reconciliation` (equity = cash + MV, realized vs unrealized separation), `test_pause_all_and_ledger`. Suite now **43 passed**.

Note: strategies created before the ledger existed show no init-deposit row — new accounts/fills record it going forward.

## Accepted limitations

- Sim "stop" = pause; the step engine has no resident process to kill (documented).
- Backtest POST blocks the request for the data fetch duration (a few seconds) — no job queue.
- Daily-returns/drawdown charts show last 40 points; monthly view needs >1 month of runs to be meaningful.
- One-shot `run` while another run holds the strategy lock returns 500 — intentional, retried safely.
