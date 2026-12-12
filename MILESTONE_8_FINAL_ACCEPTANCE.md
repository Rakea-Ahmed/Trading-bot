# MILESTONE_8_FINAL_ACCEPTANCE.md — Independent Audit

Audit performed against the running code, not the milestone report. Suite:
**94 tests, all passing** (`pytest test_bot.py test_server.py test_analysis.py
test_lifecycle.py`, 17.7s). Live verified on the dev server.

## 1. Position management — verified

| claim | evidence | verdict |
|---|---|---|
| BUY accounting | `test_long_open_close_pnl`, `test_entry_fills_next_open_with_levels` | ✅ |
| SELL accounting | `test_short_open_cover_pnl`, `test_sell_beyond_position_capped_not_shorted` | ✅ |
| Entry at next open | `test_sim_pending_fill_next_open` (M6) + M8 entry test | ✅ |
| SL intrabar at stop | `test_stop_loss_fills_intrabar_at_stop` (fill @95.00, pnl −50) | ✅ |
| TP intrabar at target | `test_take_profit_fills_intrabar_at_target` (fill @110, pnl +100) | ✅ |
| Trailing stop | `test_trailing_stop_queues_next_open_exit` | ✅ |
| Max holding | `test_max_holding_days_exit` | ✅ |
| Restart recovery | `test_position_metadata_survives_restart`, `test_pending_exit_survives_restart`, `test_sim_restart_no_duplicate_fill` | ✅ |
| Duplicate exit prevention | `test_exit_idempotent_same_bar_recheck` | ✅ |

## 2. Forex accounting — verified

- `q2u` conversion on every cash/P&L path; `test_quote_currency_pnl_converted`
  (10u EURJPY @150 costs $10, not $1500).
- `_quote_usd` resolves every registered quote currency: JPY→1/USDJPY,
  CHF→1/USDCHF, CAD→1/USDCAD, GBP→GBPUSD, USD→1.0 — all conversion pairs are
  registered and active. Missing conversions raise; no silent mis-valuation.
- Spread+slippage charged per side on entry *and* exit
  (`test_spread_and_slippage_on_entry`, `test_commission_reduces_realized_pnl`).
- Levels rounded to instrument precision — `110.00000000000001` dust made
  exact-level take-profits unreachable before the fix.
- Unrealized = `(mark − avg)·qty·q2u` signed; realized on the closing fill.
- Limit: backtest `simulate()` computes in quote currency (documented).

## 3. Risk management — verified, with one documented exception

- Every **entry** and every **queued exit** (trailing, max-holding, signal
  closes) passes `risk_gate` before filling; blocks are recorded.
- **Intrabar protective exits and manual closes bypass the gate — deliberate.**
  A stop-loss or a user close must never be vetoable: gating a stop could
  strand a losing position. These fills reduce exposure, so the gate has
  nothing to reject anyway.
- Shorts require `strategy.short` **and** `allow_short` in risk config;
  default config keeps them blocked (`test_short_blocked_without_short_ok`).
- Rejected fills leave no position records (`test_short_blocked_without_short_ok`
  asserts clean state).

## Bugs found by this audit (fixed, regression-tested)

1. **Stale queued exit → reversal.** A trailing/max-hold order queued before a
   manual close survived it; with `short` enabled it opened an unintended
   short the next bar. Exit pendings are now dropped when the position is
   already gone (`test_queued_exit_dropped_after_manual_close`).
2. **Exit overshoot.** A queued exit larger than the position overshot into a
   reversal (cover-buy leftover opened a long; sell leftover shorted). Exits
   now cap at remaining qty (`test_queued_exit_capped_at_remaining_position`).

## 4. Persistence — honest status

PostgreSQL does not exist in this repository. It was never built; the file
store (`state.json`, `orders.jsonl`, `ledger.jsonl`, `risk.jsonl` under
`sim/<id>/`, plus shared `sim/analysis.jsonl`) is the standing deliberate
design since M6 — not an M8 regression, but it **does diverge from the
original architecture brief** and is the remaining acceptance blocker.

Current-store properties:

- **Concurrent writes**: per-strategy state is safe — `state.lock` flock
  (exclusive, non-blocking) + atomic `state.tmp → state.json` rename. The
  shared `sim/analysis.jsonl` is **not** locked and its dedupe cache is
  per-process — concurrent bot + server writers could interleave or
  duplicate. Low-impact (append-only log) but real.
- **Recovery**: corrupt state quarantines to `state.corrupt`, sets
  `needs_recovery`, blocks sims until recovered (existing tests).
- **Backup**: plain files under `sim/` — trivially copyable; no snapshots.
- **Limitations**: no atomic multi-record transactions, no cross-strategy
  queries without file scans, no constraints/indexes, append-logs grow
  unboundedly, dedupe cache is per-process.

Recommended migration (plan only — do not execute without approval):

1. `sim_orders` (fill id, strategy, symbol, side, qty, price, commission,
   pnl, reason, q2u, ts) — from orders.jsonl.
2. `sim_positions` (strategy, symbol, side, qty, avg_cost, entry ts, sl, tp,
   peak, status) — from state.json.
3. `sim_equity` (strategy, date, equity), `risk_checks` — from state/risk logs.
4. `analysis_results` — from sim/analysis.jsonl.
5. Migrate via a one-off importer script; run dual-write behind a flag, then
   cut reads over. Complexity: medium — schema is simple, but every
   reader/writer in `simbroker.py`, `bot.py`, `server.py` must be touched;
   estimate ~1 milestone of work. SQLite is a credible intermediate step
   (same SQL surface, no server to manage) if the PostgreSQL requirement is
   about durability/querying rather than the server itself.

## 5. Outstanding limitations (accepted, documented)

- Daily-bar exits: within-bar fill order is pessimistic-by-convention
  (stop before target); tick order is unknowable from OHLC.
- Trailing stop references best close, not intraday extreme.
- Net position per symbol per strategy — no per-lot/partial-close accounting.
- `analysis.jsonl` unprotected cross-process append (above).
- Short strategies still fail the gate while `allow_short:false` — intended.

## 6. Recommendation

**Conditionally accept.** The lifecycle engine is correct, tested, and
honestly bounded — including two edge bugs found and fixed during this audit.
Final acceptance should follow the explicit persistence decision: approve a
PostgreSQL (or SQLite) migration plan for Milestone 9, or formally amend the
architecture to accept file persistence.
