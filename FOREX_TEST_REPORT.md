# Forex Test Report — Milestone 7

## Result: 68 tests green (`pytest test_bot.py test_server.py test_analysis.py`)

Fixture-based unit tests are synthetic and deterministic — no network.
Live-provider verification was run separately, by hand, against real data.

## Decision engine (test_analysis.py — deterministic fixtures)

| Test | Fixture | Asserts |
|---|---|---|
| `test_indicator_sanity` | 250-bar ramp | RSI∈[0,100], ATR>0, ADX≥0, BB ordering, EMA ordering |
| `test_chart_payload_alignment` | ramp | 50 candles, series aligned, last close exact |
| `test_decide_buy` | steady uptrend | BUY, score ≥ threshold, evidence + "risk validation" in explanation |
| `test_decide_sell` | steady downtrend | SELL, bearish trend, supporting evidence |
| `test_decide_hold_flat_market` | dead-flat 250 bars | HOLD score 0 — **near-ties abstain, no manufactured SELL** |
| `test_decide_conflicting_listed` | steep ramp | BUY with "overbought" disclosed in conflicts |
| `test_decide_conflicts_against_longer_trend` | pullback inside uptrend | SELL with bullish "EMA 200" evidence disclosed |
| `test_decide_rules_configurable` | same uptrend + `buy_min:99` | HOLD — thresholds are config, not hardcoded |
| `test_decide_insufficient_data` | 30 bars | `ok=False`, HOLD, "insufficient" explanation |
| `test_log_analysis_dedupes` | tmp dir | same (source, instrument, candle) writes once |
| `test_market_watch_offline` | injected provider frame | real decision on real candles, no fabricated price |
| `test_watch_and_analysis_endpoints` | stubbed fetch | `/api/market-watch` filters + `/api/analysis` 200s |
| `test_provider_dispatch_errors` (moved) | registry | `7m` rejected; `1h` rejected for Alpaca |

Spec-§15 mapping: BUY/SELL/HOLD generation, conflicting conditions, missing
market data, duplicate signals, and risk rejection are fixture-tested.
"Stale candles" → the still-forming bar is structurally dropped in
`fetch_bars` (covered by the closed-candle rule). "Simulated execution" and
"restart recovery" → unchanged M4/M5 suites still green.

## Live verification (2026-11-22, real provider data)

- `/api/market-watch`: 17 rows — every active instrument; EURUSD SELL
  1.096972, USDJPY/USDCAD BUY, EURGBP HOLD. No fabricated rows.
- `/api/instruments/eurusd/detail?interval=1h`: 180 closed hourly candles,
  SELL −4 with full supporting/conflicting lists; `intervals` offers
  1m/5m/15m/30m/1h/4h/1d.
- `/api/analysis`: records persisted to `sim/analysis.jsonl`; watch recompute
  on the same candle added no duplicates.
- UI (Playwright): Markets table sorts/filters; EURUSD detail renders
  candlesticks + EMA/BB overlays, RSI and MACD panels, decision card,
  timeframe switcher (1h verified), strategies and history sections.
- Weekend freshness: Friday candles correctly `fresh` on Sunday (120h window).

## Known limits

- `decide()` unit-tested on synthetic ramps; no golden-file indicator values
  vs a reference lib (TA-Lib) — formulas are standard Wilder/EWM, risk is low.
- Live provider tests are manual, not in CI — Yahoo has no SLA; Monitoring's
  provider-health table is the runtime tripwire.
