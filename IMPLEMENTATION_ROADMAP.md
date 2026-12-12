# Implementation Roadmap — trader-skill Integration

Sequenced by value-per-risk. Each milestone is independently shippable and testable.
**Do not start M2 until M1's pipeline tests pass.**

## M0 — Prerequisites (before any integration)

- [ ] Set `sec_user_agent` in `trader/config.json` (real name + email — required by SEC tools)
- [ ] Create `trader/config.json` from `trader-budget/config.example.json` with `"paper": true`
- [ ] Add `trader/state/` to `.gitignore` (churn); keep `trader/config.json` out of git if it contains personal info
- [ ] Decide: run everything from project root only (state is cwd-relative)

## M1 — Risk gate + approval (core safeguards)

**Goal:** our crossover order passes through `check.py` before any paper submission.

1. `bot.py trade`: on a signal, write the proposed order to `trader/orders.json`
   (`symbol, side, qty, type=market, time_in_force=day`) instead of submitting directly.
2. Invoke `check.py` as subprocess; parse `trader/state/risk.json`.
   - `BLOCK` → log verdict, stop. `PASS` → continue.
3. Pipe the surviving order through `ticket.py show` → human runs `approve`.
4. Only then `trading_client().submit_order()`; record via `ticket.py result` + `fill`.

Tests: order-too-big → BLOCK; duplicate resubmission same day → BLOCK;
edited order after approval → fingerprint mismatch → not READY;
PASS path → paper order fills and lands in `portfolio.json`.

**Acceptance:** a crafted bad order provably cannot reach `submit_order`.

## M2 — Portfolio-aware sizing (budget)

1. Replace fixed `qty` with `size.py` output: convert our signal to a one-position
   `targets.json` (`{"weights": [{"ticker": SYMBOL, "weight": <max_position_pct>}]}`),
   or keep `qty` mode but validate it through check.py's size rules anyway.
2. Write `trader/prices.json` from Alpaca last-trade (not Yahoo).

Tests: buy exceeds `max_position_pct` → sized down or BLOCK;
insufficient cash → BLOCK; fractional vs whole-share rounding.

**Acceptance:** position sizes derive from `trader/config.json` limits, not `config.json qty`.

## M3 — Rebalance + portfolio ledger

1. Multi-position support: `rebalance.py` drift → orders → same risk/approval pipe.
2. `status` reads `portfolio.json` (their ledger) alongside Alpaca account.

Tests: drift > threshold produces orders; no drift → empty orders; restart mid-day
replays state correctly (JSON files are the recovery mechanism — verify).

## M4 — Research modules (optional, untrusted)

1. `analyst` → `metrics.json`; `screener` → `shortlist.json` (universe selection).
2. `news` per held ticker on dashboard.
3. `copycat` as an *alternative* `targets.json` source feeding the same pipeline.

Rules: research output may only ever write `targets.json`/`shortlist.json` —
the order path is still gated by risk + approval.

## M5 — Alerts + scheduling

1. `alerts.py` for price triggers + market calendar (reuse its NYSE holiday logic —
   better than our "drop today's bar" heuristic for trading-day awareness).
2. Daily driver script: calendar check → `bot.py trade` → risk → approval prompt → report.
   Scheduler = `cron`/`launchd`, not an in-process loop.

## Explicitly deferred

- `trader-pelosi` — needs `pdftotext`, 45-day-lagged data, zero decision value for the strategy.
- `trader-tax` — interesting only if we simulate tax-loss harvesting.
- Web dashboard — terminal `status` + `runs/*.json` until the pipeline stabilizes.

## Risk register

| Risk | Mitigation |
| --- | --- |
| ticket.py emits live-fire Alpaca payload | paper-pinned client + PK assert + human approval; never auto-approve |
| JSON state corruption (no locking) | single-writer discipline; `trader/` is disposable |
| Yahoo data staleness reaching orders | order prices only from Alpaca; Yahoo = advisory only |
| cwd-dependent state paths | always run from project root; tests assert `trader/` exists |
| Upstream drift vs `.devin/skills/` copies | re-copy after `git -C trader-skill pull`; repo is 1-commit, slow-moving |
