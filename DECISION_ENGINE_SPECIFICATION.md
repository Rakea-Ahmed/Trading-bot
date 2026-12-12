# Decision Engine Specification — Milestone 7

## Output contract (per analysis.decide record)

```json
{
  "ok": true,
  "instrument": "eurusd",          // added by caller (watch/sim/detail)
  "source": "watch | <strategy-id> | engine",
  "interval": "1d",
  "candle_ts": "2026-11-20 00:00:00+00:00",
  "ts": "2026-11-22T13:32:50+00:00",           // analysis time (log adds this)
  "decision": "buy | sell | hold",
  "rating": "strong_buy | buy | neutral | sell | strong_sell",
  "trend": "bullish | bearish | neutral",
  "strength": "weak | moderate | strong",       // vote count, NOT a probability
  "score": 5,
  "prev_close": 1.0972,
  "indicators": {"ema9": …, "ema21": …, "ema50": …, "ema200": …, "sma20": …,
                 "rsi": …, "macd": …, "macd_sig": …, "macd_hist": …,
                 "bb_mid": …, "bb_u": …, "bb_l": …, "atr": …, "adx": …, "close": …},
  "supporting": ["EMA 9 above EMA 21", …],
  "conflicting": ["ADX 13 — weak trend strength", …],
  "explanation": "BUY: … Conflicting: … Subject to risk validation…",
  "strategy_signal": "buy | sell | hold"        // sim-sourced records only
}
```

`ok:false` (insufficient data) returns `decision:"hold"` + an explanation —
callers show it, nothing trades on it.

## The pipeline (spec §9 as built)

1. **Retrieve** — provider dispatch, `with_retries`, per-instrument.
2. **Validate** — closed-candle enforcement in `fetch_bars`; `min_bars` gate in
   `decide()`; per-row errors in `market_watch`.
3. **Calculate** — `analysis.indicators`.
4. **Timeframes** — `interval` parameter end-to-end (see MARKET_DATA_INTEGRATION
   for per-provider availability).
5. **Decide** — BUY/SELL/HOLD via the voting model (TECHNICAL_ANALYSIS_SPEC).
   Weak/conflicting outcomes resolve to HOLD by threshold, or stay
   BUY/SELL **with the conflicts disclosed** — the engine does not suppress
   evidence to look confident.
6. **Record** — `log_analysis` → `sim/analysis.jsonl`, deduped on
   (source, instrument, candle_ts). Re-running the same candle writes nothing.
7. **Risk validation** — unchanged M6 path: pending orders → `risk_gate()` →
   check.py; the ticker-shape waiver stays auditable in `risk.jsonl`. A
   `decide()` output itself never orders anything — the explanation text says
   "subject to risk validation" because it literally is.
8. **Execute** — `SimBroker.fill()` at next open + half-spread + slippage +
   instrument precision (unchanged).
9–12. **Account/history** — `orders.jsonl`, `ledger.jsonl`, equity points,
    per-strategy metrics — all unchanged.

## What a record does NOT contain

- No win-probability (spec: strength must not claim profit probability — it is
  a vote count labeled `weak|moderate|strong`).
- No bid/ask (unavailable from providers — see data report).
- No live-order path (simulation-only, enforced by architecture not config).

## Multi-timeframe posture

`decide()` is single-frame by design; the same function runs per interval.
A higher-timeframe-confirmed composite (D direction + 4H trend + 1H setup +
15m trigger) is one AND of four records — deliberately not built until a
strategy actually needs it (documented shortcut in the TA spec).
