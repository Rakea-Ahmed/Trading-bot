# POSITION_MANAGEMENT_REPORT.md — Milestone 8

## Position lifecycle

1. **Signal** — crossover or queued exit creates a pending order
   `{id, side, qty, signal_date, reason}` persisted in `state.json`.
2. **Entry** — next bar's open fills the pending order through the risk gate;
   the position records side, entry price/date, SL, TP, peak.
3. **Monitoring** — every `_sim_step` marks the position at the bar close,
   updates `peak`, and evaluates exits (intrabar SL/TP, queued trailing /
   max-holding).
4. **Exit** — fills carry `reason` (`stop_loss`, `take_profit`,
   `trailing_stop`, `max_holding`, `manual_close`, `signal`) and realized
   `pnl`; the position record is deleted when flat.
5. **Manual close** — `POST /api/strategies/{id}/close` exits at the last
   mark; second call returns 409 (no duplicate close).

## Configurability (per strategy)

`stop_loss_pct`, `take_profit_pct`, `trailing_pct`, `max_holding_days`,
`short` — accepted by `POST /api/strategies`, editable via `EditStrategy`,
exposed in the create form, and mirrored into `run_backtest`/`simulate()`.
Nothing is forced: absent keys mean no protective exits, as before.

## Multi-strategy isolation

Each strategy owns `sim/<id>/` — separate cash, positions, orders, equity.
Two strategies may hold opposite sides on the same symbol; verified by
`test_multiple_strategy_isolation`.

## Idempotence & restart safety

- `last_bar` dedupe: reprocessing a bar does nothing (no duplicate fills or
  closes).
- Pending orders persist across restarts and fill once, at the next open.
- SL/TP exits are evaluated only on fresh bars, so a stop can't fire twice.
- A queued exit can't be displaced by a new signal.
- Queued exits are dropped if the position is already closed (manual close)
  and capped at the remaining quantity — they can never open a reversal.
- State writes go through the existing lock + atomic `state.json` rewrite;
  corrupt state still quarantines to `state.corrupt`.

## Shorts

Full signed-position accounting exists (open, add, cover, P&L) but is gated
twice: `strategy.short` and risk config `allow_short:false` (default). A sell
beyond held quantity without `short_ok` is capped at the position — the M6
behavior — never silently a short.

## Known limits

- Daily bars: intrabar SL/TP ordering inside one bar assumes the stop fills
  before a conflicting target on the same bar (pessimistic); true tick order
  is unknowable from OHLC.
- Trailing stop references the best **close**, not the intraday extreme —
  deliberate, simpler and matches daily-bar granularity.
- Backtest `simulate()` computes in quote currency (no USD conversion), same
  as before M8.
- Partial closes and reversals are represented as close+open fills, not as
  split lots — no per-lot cost-basis tracking.
