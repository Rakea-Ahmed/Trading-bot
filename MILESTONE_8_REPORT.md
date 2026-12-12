# MILESTONE_8_REPORT.md — Automated Trade Lifecycle & P&L Engine

## Scope

Complete the simulated trade lifecycle: signal → risk-validated entry →
open position with SL/TP → monitored unrealized P&L → automatic and manual
exits → realized P&L → persisted history and analytics. No real-money path
was added; the risk gate and JSON/JSONL persistence remain authoritative.

## Audit findings (what existed vs. what was missing)

| component | status before M8 |
|---|---|
| Market data (Alpaca stocks/ETFs, Yahoo forex/metals) | working |
| Explainable BUY/SELL/HOLD engine | working (M7) |
| Risk gate (`trader-risk`, `allow_short:false`) | working, authoritative |
| Pending next-open orders, dedupe, restart recovery | working (M6) |
| Long-only fills, basic close P&L | working |
| SL/TP/trailing/max-holding exits | **missing** |
| Position metadata (side, entry, position identity) | **missing** |
| Short accounting | **missing** |
| Quote→USD conversion for JPY/GBP-quoted pairs | **missing (was wrong for EURJPY)** |
| Exit reasons on orders | **missing** |
| Manual close, per-instrument analytics, holding duration | **missing** |
| PostgreSQL | **absent — JSON/JSONL is the designed store; divergence documented, not migrated** |

## What shipped

- **`simbroker.py`** — signed-quantity positions (shorts incl. add/cover),
  position metadata (`side`, `entry_price/date/ts`, `sl`, `tp`, `peak`),
  `q2u` conversion on every cash/P&L path, order `reason` + `pnl`, sell-beyond-
  position capped (not silently shorted), no empty-position leak on rejects.
- **`bot.py`** — `_quote_usd` registry converter; `_exit_levels` (rounded to
  instrument precision — a real fix: `100×1.1` dust made exact TPs untriggerable);
  `_sim_step` exit engine: intrabar SL/TP (stop wins ties), trailing-stop and
  max-holding queued exits, pending carries `qty`/`reason`, exits can't be
  displaced by signals; `simulate()` reached lifecycle parity (same exits,
  shorts when configured).
- **`server.py`** — exit params + `short` on create/edit, `POST
  /strategies/{id}/close`, account positions carry side/entry/SL/TP/held-days/
  mark/unrealized (quote→USD), analytics gains `net_pnl`, `avg_holding_days`,
  `by_symbol`.
- **`web/index.html`** — exit fields in the create form, positions table with
  side/entry/SL/TP/days + Close button, order detail shows exit reason,
  analytics adds net/gross P&L, wins/losses, avg holding, per-instrument table.
- **`test_lifecycle.py`** — 26 deterministic tests: long/short accounting,
  quote-currency conversion, entry, SL/TP/trailing/max-hold exits, stop-beats-
  target pessimism, dedupe and double-close prevention, restart recovery,
  spread/slippage, manual close, strategy isolation, analytics surface.

## Acceptance criteria — status

1. Analyze a supported pair — ✅ (M7, unchanged)
2. Explainable signal — ✅ (`analysis.decide`, logged per step)
3. Risk validation — ✅ gate unchanged, exits routed through it
4. Open virtual position — ✅ tested + live `/run` verified
5. Monitor P&L — ✅ unrealized at last mark, `q2u`-converted
6. Exit triggers — ✅ SL/TP intrabar, trailing, max-hold, manual — all tested
7. Position closes — ✅ tested, idempotent
8. Correct net P&L — ✅ incl. JPY-quote conversion test
9. Persisted records — ✅ `orders.jsonl`/`state.json`/`ledger.jsonl` — **not
   PostgreSQL**: none exists in this repo; the file store is the designed
   persistence (documented divergence, standing since M6)
10. Orders & Analytics display — ✅ new fields served and rendered

## Verification

- `pytest`: **94 passed** (68 pre-existing + 26 lifecycle), no warnings.
- Final audit (`MILESTONE_8_FINAL_ACCEPTANCE.md`): found + fixed 2 edge bugs
  (stale queued exit → reversal after manual close; exit overshoot).
- Live: server restarted; `/strategies/eurusd-10-30/run` stepped cleanly with
  `q2u` recorded; account/analytics endpoints return the new fields.

## Skipped / risks

- No PostgreSQL migration (not authorized; file store is deliberate).
- No multi-pair portfolio netting, per-lot accounting, or partial-close lots —
  positions are net qty per symbol per strategy.
- Intrabar exit order within one daily bar is pessimistic-by-convention
  (stop before target); tick order is unknowable from OHLC.
- Backtest P&L remains in quote currency for non-USD pairs (pre-existing
  convention, documented).
- `short` strategies still fail the risk gate until `allow_short` is enabled —
  intentional; flipping it is a risk-config decision, not a code path.
