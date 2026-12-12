# Technical Analysis Specification — analysis.py

Pure-pandas indicator library. No network, no I/O — same math runs on a
1-minute EURUSD frame or a synthetic test fixture.

## Indicators

| Function | Params | Method |
|---|---|---|
| `ema` | n = 9, 21, 50, 200 | `ewm(span, adjust=False)` |
| `sma20` | 20 | rolling mean |
| `rsi` | 14 | Wilder smoothing via `ewm(alpha=1/n)` |
| `macd` | 12/26/9 | EMA spread, signal = 9-EMA of spread, hist = spread − signal |
| `bollinger` | 20, k=2 | rolling mean ± 2·std |
| `atr` | 14 | true range, Wilder-smoothed |
| `adx` | 14 | +DM/−DM → +DI/−DI → DX → Wilder mean |

`indicators(df)` appends all columns; `chart_payload(df, n=180)` returns the
candles + display series the frontend draws (ema9/21/50, BB, RSI, MACD).

## `decide(df, rules=None)` — the voting model

Seven directional conditions, each votes bull, bear, or abstains. Near-ties
(inside a relative epsilon) abstain — a flat market scores 0, it must not
manufacture bear votes by failing every `>` comparison.

| # | Condition | Bull | Bear |
|---|---|---|---|
| 1 | close vs EMA 200* | above | below |
| 2 | EMA 9 vs EMA 21 | above | below |
| 3 | EMA 21 vs EMA 50 | above | below |
| 4 | close vs SMA 20 | above | below |
| 5 | RSI 14 | > 55 | < 45 |
| 6 | MACD vs signal | above | below |
| 7 | MACD histogram | rising | falling |

\* only counted with > 200 bars of history; otherwise disclosed in conflicts.

`score = bulls − bears` →

- `score ≥ buy_min (3)` → **BUY**; `≤ sell_min (−3)` → **SELL**; else **HOLD**
- rating: `strong_buy/sell` at |score| ≥ 5, else buy/sell/neutral
- strength: `strong` needs |score| ≥ 5 AND ADX ≥ 20; `moderate` at |score| ≥ 3;
  else `weak`. **Strength is a vote count, never a probability of profit.**
- trend (displayed separately): bullish when close > EMA 50 and EMA 21 > EMA 50,
  bearish on the mirror, else neutral.

## Conflicting evidence (always disclosed)

The losing side's conditions are listed verbatim. Plus non-voting flags:

- `ADX < 20` → "weak trend strength"
- BUY + `RSI > 75` → "overbought"; SELL + `RSI < 25` → "oversold"
- BUY + close > upper BB → "stretched"; SELL + close < lower BB → "stretched"
- short history → "EMA 200 excluded — only N bars"

## Configurability

Every threshold lives in `RULES` (`buy_min`, `sell_min`, `strong`, `adx_trend`,
RSI bands, min bars) and is overridable per call (`decide(df, rules)`); the
engine reads `CFG["ta_rules"]` when present. No rule text is hardcoded to a
direction — thresholds decide outcomes, conditions produce the evidence.

## Limits

- Indicators need `min_bars` (60) closed bars; below that `ok=False`, HOLD.
- EWM indicators are less reliable in their first ~2×span bars — the EMA-200
  gate handles the worst case; shorter warmups are accepted as-is.
- shortcut: decisions run on whatever timeframe the caller fetched — there is no
  built-in multi-timeframe aggregator. Upgrade when a strategy needs
  D+4H+1H+15m confirmation: call decide() per timeframe and AND the scores.
