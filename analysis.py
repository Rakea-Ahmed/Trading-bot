"""Technical-analysis engine: indicators + explainable BUY/SELL/HOLD decisions.

Pure pandas, no network. decide() scores named bull/bear conditions on the last
closed candle and returns the evidence — supporting conditions, conflicting
conditions, indicator snapshot — not just a verdict. Thresholds live in
RULES so they can be overridden from config (CFG["ta_rules"]).

Strength is a vote count, not a probability of profit.
"""
import pandas as pd

RULES = {
    "buy_min": 3,       # net bull-bear score needed for BUY
    "sell_min": -3,     # net score for SELL
    "strong": 5,        # |score| at/above this (with ADX ok) = strong signal
    "adx_trend": 20,    # ADX below this = weak trend (conflict)
    "rsi_bull": 55, "rsi_bear": 45,
    "rsi_hi": 75, "rsi_lo": 25,   # overbought/oversold conflict levels
    "min_bars": 60,     # below this, decide() returns ok=False
    "ema200_bars": 200, # EMA-200 vote only counts with this much history
}
INDICATOR_COLS = ["ema9", "ema21", "ema50", "ema200", "sma20", "rsi", "macd",
                  "macd_sig", "macd_hist", "bb_mid", "bb_u", "bb_l", "atr", "adx"]


def ema(s, n):
    return s.ewm(span=n, adjust=False).mean()


def rsi(close, n=14):
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn)


def macd(close, fast=12, slow=26, sig=9):
    m = ema(close, fast) - ema(close, slow)
    s = m.ewm(span=sig, adjust=False).mean()
    return m, s, m - s


def bollinger(close, n=20, k=2.0):
    mid = close.rolling(n).mean()
    sd = close.rolling(n).std()
    return mid, mid + k * sd, mid - k * sd


def atr(df, n=14):
    pc = df["close"].shift()
    tr = pd.concat([df["high"] - df["low"],
                    (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def adx(df, n=14):
    up, dn = df["high"].diff(), -df["low"].diff()
    pdm = up.where((up > dn) & (up > 0), 0.0)
    ndm = dn.where((dn > up) & (dn > 0), 0.0)
    a = atr(df, n)
    pdi = 100 * pdm.ewm(alpha=1 / n, adjust=False).mean() / a
    ndi = 100 * ndm.ewm(alpha=1 / n, adjust=False).mean() / a
    dx = 100 * (pdi - ndi).abs() / (pdi + ndi)
    return dx.ewm(alpha=1 / n, adjust=False).mean()


def indicators(df):
    """DataFrame with every indicator column appended."""
    out = df.copy()
    c = out["close"]
    for n in (9, 21, 50, 200):
        out[f"ema{n}"] = ema(c, n)
    out["sma20"] = c.rolling(20).mean()
    out["rsi"] = rsi(c)
    out["macd"], out["macd_sig"], out["macd_hist"] = macd(c)
    out["bb_mid"], out["bb_u"], out["bb_l"] = bollinger(c)
    out["atr"] = atr(out)
    out["adx"] = adx(out)
    return out


def _v(x, d=6):
    return None if x is None or pd.isna(x) else round(float(x), d)


def decide(df, rules=None):
    """Score bull/bear conditions on the last row of `df` (must be a closed
    candle). Returns a dict with decision, evidence lists and indicator values."""
    r = {**RULES, **(rules or {})}
    if len(df) < r["min_bars"]:
        return {"ok": False, "decision": "hold", "rating": "neutral", "trend": "neutral",
                "strength": "weak", "score": 0, "supporting": [], "conflicting": [],
                "explanation": f"insufficient data — {len(df)} bars, need {r['min_bars']}",
                "indicators": {}}
    ind = indicators(df)
    last, prev = ind.iloc[-1], ind.iloc[-2]
    c, p = float(last["close"]), ind["close"].iloc[-1]
    f = lambda k: float(last[k]) if not pd.isna(last[k]) else None
    bulls, bears = [], []

    def vote(a, b, bear_text, bull_text, eps):
        """a>b (by more than eps) votes bull, a<b votes bear, near-tie abstains —
        a flat market must not vote bear on every condition."""
        if a is None or b is None or pd.isna(a) or pd.isna(b):
            return
        if a - b > eps:
            bulls.append(bull_text)
        elif b - a > eps:
            bears.append(bear_text)

    rel = lambda x: abs(x) * 1e-6
    if len(df) > r["ema200_bars"]:
        vote(c, last["ema200"], "price below EMA 200", "price above EMA 200", rel(c))
    vote(last["ema9"], last["ema21"], "EMA 9 below EMA 21", "EMA 9 above EMA 21", rel(c))
    vote(last["ema21"], last["ema50"], "EMA 21 below EMA 50", "EMA 21 above EMA 50", rel(c))
    vote(c, last["sma20"], "price below 20-period SMA", "price above 20-period SMA", rel(c))
    if f("rsi") is not None and (f("rsi") > r["rsi_bull"] or f("rsi") < r["rsi_bear"]):
        (bulls if f("rsi") > r["rsi_bull"] else bears).append(
            f"RSI {f('rsi'):.0f} — {'positive' if f('rsi') > r['rsi_bull'] else 'negative'} momentum")
    vote(last["macd"], last["macd_sig"], "MACD below signal line", "MACD above signal line", 1e-9)
    vote(last["macd_hist"], prev["macd_hist"], "MACD momentum fading", "MACD momentum building", 1e-9)

    score = len(bulls) - len(bears)
    decision = "buy" if score >= r["buy_min"] else "sell" if score <= r["sell_min"] else "hold"
    adx_v, rsi_v = f("adx"), f("rsi")

    conflicts = list(bears if decision == "buy" else bulls if decision == "sell" else bulls + bears)
    if adx_v is not None and adx_v < r["adx_trend"]:
        conflicts.append(f"ADX {adx_v:.0f} — weak trend strength")
    if decision == "buy":
        if rsi_v and rsi_v > r["rsi_hi"]:
            conflicts.append(f"RSI {rsi_v:.0f} — overbought")
        if f("bb_u") and c > last["bb_u"]:
            conflicts.append("price above upper Bollinger band — stretched")
    elif decision == "sell":
        if rsi_v and rsi_v < r["rsi_lo"]:
            conflicts.append(f"RSI {rsi_v:.0f} — oversold")
        if f("bb_l") and c < last["bb_l"]:
            conflicts.append("price below lower Bollinger band — stretched")
    if len(df) <= r["ema200_bars"]:
        conflicts.append(f"EMA 200 excluded — only {len(df)} bars")

    trend = "bullish" if c > last["ema50"] and last["ema21"] > last["ema50"] else \
            "bearish" if c < last["ema50"] and last["ema21"] < last["ema50"] else "neutral"
    rating = ("strong_buy" if score >= r["strong"] else "buy" if score >= r["buy_min"]
              else "strong_sell" if score <= -r["strong"] else "sell" if score <= r["sell_min"]
              else "neutral")
    strength = ("strong" if abs(score) >= r["strong"] and (adx_v or 0) >= r["adx_trend"]
                else "moderate" if abs(score) >= r["buy_min"] else "weak")

    supporting = bulls if decision == "buy" else bears if decision == "sell" else []
    why = ("; ".join(supporting) if supporting
           else "no clear directional alignment — mixed or neutral conditions")
    explanation = (f"{decision.upper()}: {why}."
                   + (f" Conflicting: {'; '.join(conflicts)}." if conflicts else "")
                   + " Subject to risk validation before any simulated order.")
    return {
        "ok": True, "decision": decision, "rating": rating, "trend": trend,
        "strength": strength, "score": score,
        "candle_ts": str(ind.index[-1]),
        "prev_close": _v(p),
        "supporting": supporting, "conflicting": conflicts,
        "explanation": explanation,
        "indicators": {k: _v(f(k)) for k in INDICATOR_COLS} | {"close": _v(c)},
    }


def chart_payload(df, n=180):
    """Candles + indicator series (aligned, last n bars) for the detail chart."""
    ind = indicators(df).tail(n)
    def ser(col):
        return [_v(v) for v in ind[col]]
    return {
        "candles": [{"t": str(t), "o": _v(r.open), "h": _v(r.high), "l": _v(r.low),
                     "c": _v(r.close), "v": _v(r.volume, 0)} for t, r in ind.iterrows()],
        "series": {k: ser(k) for k in
                   ["ema9", "ema21", "ema50", "bb_u", "bb_l", "rsi", "macd",
                    "macd_sig", "macd_hist"]},
    }
