# Milestone 7 Report — Forex Market Intelligence & Automated Simulation

## What changed

| Layer | Change |
|---|---|
| `analysis.py` | NEW — indicators (EMA 9/21/50/200, SMA 20, RSI 14, MACD, Bollinger, ATR 14, ADX 14) + explainable `decide()` → BUY/SELL/HOLD with supporting/conflicting evidence; `chart_payload()` for the UI |
| `bot.py` | intraday Yahoo intervals (1m/5m/15m/30m/1h/4h-resampled) in `_provider_bars`; `fetch_bars()` closed-candle enforcement per interval; `market_watch()` batched fetch + per-instrument decisions; `log_analysis()`/`analysis_history()` → `sim/analysis.jsonl`; `sim()` logs a TA record + `strategy_signal` per step; `_sim_step` returns the fresh signal |
| `server.py` | `GET /api/market-watch` (cached 10 min, category/decision/q filters), `POST /api/market-watch/refresh`, `GET /api/instruments/{id}/detail?interval=`, `GET /api/analysis` |
| `web/index.html` | Markets view: TradingView-style sortable/filterable watch table → instrument detail: candlesticks + EMA/BB overlays, RSI + MACD panels, decision card (verdict, evidence, conflicts, indicators), per-instrument strategies, analysis history, timeframe switcher (1m–1d where provider allows) |
| `test_analysis.py` | NEW — 12 deterministic tests (fixtures, no network) + endpoint smoke tests |
| `test_bot.py` | dispatch-error test updated: `1h` is now valid for Yahoo — asserts `7m` and Alpaca-`1h` still reject |

## Acceptance criteria — status

1. TradingView-inspired market directory — yes: real prices, sortable, filterable
2. Genuine market data — yes: live-verified 2026-11-22, per-row errors, nothing fabricated
3. Multi-instrument analysis — yes: all 17 active instruments, one batched Yahoo call
4. Explainable BUY/SELL/HOLD — yes: all three outcomes observed live (SELL EURUSD, BUY USDJPY, HOLD EURGBP)
5. "Why" per decision — yes: supporting/conflicting lists + prose explanation + indicator snapshot
6. Multiple strategies/timeframes — strategies unchanged; analysis runs 1m→1d
7. Risk validation — unchanged: every sim order still passes check.py gate
8. Simulated execution — unchanged: SimBroker fills at next open + costs
9. Analysis persistence — yes: `sim/analysis.jsonl`, deduped (verified live)
10. Stock functionality preserved — yes: 68 tests green incl. all prior suites
11. Simulation-only — yes: no order path exists anywhere (unchanged invariant)

## Divergences from the spec (flagged, not hidden)

1. **No PostgreSQL** — M6 divergence stands; `analysis.jsonl` follows the same
   file-per-domain pattern (mapping in DATABASE_MIGRATION_REPORT.md).
2. **Intraday analysis only — sim stays daily.** The fill model
   (signal@close → next open) is daily-bar based; multi-timeframe feeds the
   chart and `decide()`, not orders.
3. **TA engine advises; configured strategy trades.** `decide()` is the
   explainable bot decision + logged verdict; wiring it as a live signal source
   is a deliberate later change (keeps M6 backtest/sim parity).
4. **No bid/ask columns** — providers don't serve quotes; spreads stay
   `spread_bps` assumptions, clearly estimates.
5. **No exotic/regional categories** — registry has none; majors/crosses derived
   from "USD in symbol".
6. **1m timeframe** — included (7-day Yahoo limit noted); spec §5 didn't require
   it but §3's mockup did.

## Known limits

- Yahoo is unofficial — the same documented risk as M6; failures show as
  per-row errors + Monitoring provider health, never silent fake data.
- `analysis.jsonl` is append-only; at ~17 watch rows/refresh it stays small for
  a single operator — truncate or rotate if it ever becomes hot.
- EWM indicators have warmup bias inside the first ~2×span bars (EMA-200 vote
  is gated at 200 bars; shorter warmups accepted).
