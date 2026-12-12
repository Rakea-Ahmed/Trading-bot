# Architecture — Trading_Bot + trader-skill

> **Status (2026-11-19, post-M3):** risk gate, offline sim broker, persistent state,
> multi-strategy, retries and the HTML dashboard are **implemented**. `ticket.py`
> approval workflow remains deliberately unwired (milestone constraint: no brokerage
> execution workflow). Budget sizing, rebalance, research modules and alerts are pending.

Principle: **integrate through the `trader/*.json` file contract, not code imports.**
Our bot stays the strategy engine; trader-skill tools stay self-contained CLIs invoked
as pipeline stages. Nothing is copied into `bot.py`.

## Layer diagram

```text
┌─────────────────────────────────────────────────────────────────┐
│ DASHBOARD & REPORTING                                           │
│  bot.py status · runs/*.json · trader/state/*.json · alerts     │
├─────────────────────────────────────────────────────────────────┤
│ PAPER EXECUTION ADAPTER  (simulation-only boundary)             │
│  trading_client() — paper=PAPER_URL pinned, PK-key assert       │
│  human approval gate (ticket.py approve) before ANY submit      │
├─────────────────────────────────────────────────────────────────┤
│ RISK ENGINE          │ SIMULATION & PORTFOLIO                   │
│  trader-risk/check.py│ trader/portfolio.json (broker fills)     │
│  orders→verdicts     │ trader-budget/size.py (sizing)           │
│  fingerprints        │ trader-rebalance, trader-tax (later)     │
├─────────────────────────────────────────────────────────────────┤
│ STRATEGY ENGINE      │ RESEARCH (optional, untrusted data)      │
│  bot.py signal()     │ news · analyst · screener · copycat      │
│  bot.py backtest()   │ pelosi (excluded)                        │
├─────────────────────────────────────────────────────────────────┤
│ MARKET DATA LAYER                                                │
│  Alpaca (authoritative, keyed) → bars/quotes + writes            │
│  trader/prices.json · Yahoo/stooq = optional fallback only       │
└─────────────────────────────────────────────────────────────────┘
```

## The pipeline, as built (sim) and as planned (paper)

```text
bot.py sim (per strategy)                implemented in simbroker.py
  │ signal at close D → pending order            │
  ▼                                              ▼
┌──────────┐  sim/<id>/orders.json  ┌──────────┐  verdict  ┌─────────────┐
│ signal() │ ─────────────────────► │ check.py │ ────────► │ SimBroker   │
└──────────┘  prices/portfolio     └──────────┘  PASS     │ fill @ open │
                  state                │                  │ state.json  │
                                       └─ BLOCK → orders.jsonl "blocked"

bot.py trade (explicit command only — paper orders)
  signal → same risk gate → trading_client().submit_order() [PAPER_URL pinned]

future, optional: ticket.py human-approval step between gate and submit
```

## Component decisions

| Layer | Implementation | Why |
| --- | --- | --- |
| Market data | `bot.py bars()` via alpaca-py, IEX feed | keyed, authoritative, already proven |
| prices.json writer | thin adapter in our code (or alerts.py) | feeds their budget/risk/screener without Yahoo dependency |
| Strategy | unchanged `signal()`/`simulate()` | works, tested |
| Sizing | `size.py` reads `targets.json`+`config.json` | budget-aware vs our flat qty |
| Order proposal | our bot writes `orders.json` in their format (`symbol/side/qty/type/time_in_force`) | already compatible |
| Risk gate | `check.py` subprocess, read `state/risk.json` verdict | file contract = zero coupling |
| Approval | `ticket.py show/approve` — mandatory human step | designed safety gate; keeps us honest |
| Execution | `submit_order` via pinned paper client | never reachable to live endpoint |
| Portfolio | `portfolio.json` via `ticket.py fill` | their ledger becomes our sim account |
| Backtest | unchanged `simulate()` + `runs/*.json` | already reproducible |
| Tests | `test_bot.py` + repo's 175 fixtures + new pipeline tests | deterministic |

## Isolation guarantees (simulation boundary)

1. `PAPER_URL` constant pins the only reachable endpoint; `PK` key assert at import.
2. Approval can never be bypassed silently — `ticket.py` requires an exact-order,
   same-day, per-order human yes. We will NOT add auto-approve.
3. `trader/config.json` keeps `"paper": true`; `check.py` blocked-list adds a
   belt for symbols we never want.
4. All shared state lives in `trader/` — deletable, inspectable, version-controllable
   (consider gitignoring `trader/state/` if it's churn).
5. Research-module output (news/analyst/copycat) is advisory text — it can propose
   `targets.json` but cannot reach the order path without going through risk + approval.

## Web layer (Milestone 4, implemented)

`server.py` (FastAPI, localhost-bound) is the management API over the sim engine;
`web/index.html` is a dependency-free SPA talking to it via `fetch`. POST routes
require `X-Sim-Token` when `SIM_TOKEN` is set. OpenAPI docs auto-generate at `/docs`.
The web layer *reads* `sim/*/state.json`/`orders.jsonl` and *writes* only through
`bot.sim()` / `SimBroker` — it adds no new execution surface.

## Non-goals (explicitly out)

- No order execution path, ever — `trade` verifies signal+risk and prints a verdict;
  `submit_order`/`MarketOrderRequest` were removed in M4, not hidden behind a flag.
- No multi-user concurrent state — `flock` on `state.lock` enforces single-writer
  per strategy dir (second run fails fast). Cross-strategy runs remain independent.
- No real-money P&L; `trader-tax` lot accounting is simulation flavor only.
