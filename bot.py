# /// script
# requires-python = ">=3.10"
# dependencies = ["alpaca-py"]
# ///
"""MA-crossover bot, paper/simulation only.

  uv run bot.py            # backtest vs buy-and-hold, then live crossover check
  uv run bot.py backtest   # simulate crossover vs buy-and-hold, save runs/*.json
  uv run bot.py trade      # real crossover -> risk gate -> paper order (explicit command)
  uv run bot.py sim        # offline-broker step for every strategy in config (idempotent)
  uv run bot.py status     # paper account dashboard: equity, cash, positions
  uv run bot.py dashboard  # write dashboard.html from sim state + backtest runs
  uv run bot.py selftest   # assert crossover detection logic
  uv run test_bot.py       # test suite (synthetic datasets, costs, edge cases)

Execution model (backtest and sim share it): a crossover detected at a candle's
close fills at the NEXT candle's open, plus slippage and commission. The sim
keeps that pending order in state, so a restart or duplicate run can't
double-fill it and a missed day just fills at the first later open.

`trade` is the only path that touches the broker API, and it still goes
through the trader-risk gate first. `sim` never calls the broker.
"""
import json
import logging
import math
import os
import socket
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

import analysis
from alpaca.data.enums import DataFeed
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame
from alpaca.trading.client import TradingClient

import simbroker

ROOT = Path(__file__).parent
RUNS = ROOT / "runs"
SIM = ROOT / "sim"
CFG_FILE = ROOT / "config.json"
INSTRUMENTS_FILE = ROOT / "instruments.json"
CFG = json.loads(CFG_FILE.read_text())
PAPER_URL = "https://paper-api.alpaca.markets"  # only endpoint this bot will ever trade on

for line in (ROOT / ".env").read_text().splitlines():
    if "=" in line and not line.startswith("#"):
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())

KEY, SECRET = os.environ["ALPACA_API_KEY"], os.environ["ALPACA_SECRET_KEY"]
assert KEY.startswith("PK"), "refusing to run: not an Alpaca paper key (must start with PK)"
socket.setdefaulttimeout(30)  # a hung API call fails fast instead of hanging the bot
DATA = StockHistoricalDataClient(KEY, SECRET)

SIM.mkdir(exist_ok=True)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                    handlers=[logging.FileHandler(SIM / "bot.log"), logging.StreamHandler()])
log = logging.getLogger("bot")


def trading_client() -> TradingClient:
    # paper accepts a URL string -> pins the base URL; a live endpoint can never be reached.
    return TradingClient(KEY, SECRET, paper=PAPER_URL)


def signal(prev_diff: float, cur_diff: float) -> str:
    """Real crossover only: sign of (ma_fast - ma_slow) must change between the two candles."""
    if prev_diff <= 0 < cur_diff:
        return "buy"
    if prev_diff >= 0 > cur_diff:
        return "sell"
    return "hold"


def mas(df, fast=None, slow=None):
    fast, slow = fast or CFG["fast"], slow or CFG["slow"]
    out = df.copy()
    out["ma_fast"] = out["close"].rolling(fast).mean()
    out["ma_slow"] = out["close"].rolling(slow).mean()
    return out.dropna()


def _alpaca_bars(days, symbol):
    req = StockBarsRequest(
        symbol_or_symbols=symbol, timeframe=TimeFrame.Day,
        start=datetime.now(timezone.utc) - timedelta(days=days), feed=DataFeed.IEX)
    return DATA.get_stock_bars(req).df.loc[symbol]


# ------------------------------------------------------------ instruments

def load_instruments():
    data = json.loads(INSTRUMENTS_FILE.read_text())
    return data["instruments"], data.get("providers", {})


def instrument_of(key):
    """Registry lookup by instrument id or symbol; unregistered symbols fall
    back to a synthetic alpaca-stock instrument (preserves stock-only behavior)."""
    if isinstance(key, dict):
        key = key.get("instrument") or key.get("symbol")
    k = str(key or "").lower()
    for inst in load_instruments()[0]:
        if k in (inst["id"].lower(), inst["symbol"].lower()):
            return inst
    sym = str(key or "SPY").upper()
    return {"id": sym.lower(), "symbol": sym, "name": sym, "category": "stock",
            "base": sym, "quote": "USD", "provider": "alpaca", "provider_symbol": sym,
            "precision": 2, "min_qty": 1, "session": "NYSE 09:30-16:00 ET",
            "spread_bps": 0, "active": True}


def _yahoo_normalize(df, intraday=False):
    """Normalize a yfinance frame to lowercase OHLCV with a UTC index.
    Daily bars are normalized to dates; intraday bars keep timestamps."""
    if isinstance(df.columns, pd.MultiIndex):        # yfinance>=1.0 nests under the ticker
        df.columns = df.columns.get_level_values(0)
    df = df.rename(columns=str.lower)
    idx = pd.DatetimeIndex(pd.to_datetime(df.index, utc=True))
    df.index = idx if intraday else idx.normalize()
    return df[["open", "high", "low", "close", "volume"]].dropna()


# yfinance: longest lookback each intraday interval serves. 4h has no native
# interval — fetched as 1h and resampled.
YF_INTRADAY = {"1m": "7d", "5m": "60d", "15m": "60d", "30m": "60d",
               "1h": "730d", "4h": "730d"}
INTERVAL_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800,
                    "1h": 3600, "4h": 14400, "1d": 86400}


def _yahoo_bars(days, symbol, interval="1d"):
    """Yahoo Finance candles via yfinance (unofficial, no key). Lazy import —
    stock-only callers and offline tests never need the dependency installed."""
    import yfinance as yf
    if interval == "1d":
        return _yahoo_normalize(yf.download(
            symbol, start=datetime.now(timezone.utc).date() - timedelta(days=days),
            interval="1d", progress=False, auto_adjust=False))
    tf = "1h" if interval == "4h" else interval
    df = _yahoo_normalize(yf.download(
        symbol, period=YF_INTRADAY[interval], interval=tf,
        progress=False, auto_adjust=False), intraday=True)
    if interval == "4h":
        df = df.resample("4h").agg({"open": "first", "high": "max", "low": "min",
                                    "close": "last", "volume": "sum"}).dropna()
    return df


def _provider_bars(days, inst, interval="1d"):
    """Dispatch one instrument to its market-data provider. Alpaca serves daily
    candles only; Yahoo also serves the intraday intervals in YF_INTRADAY."""
    if interval != "1d" and (inst.get("provider") != "yahoo" or interval not in YF_INTRADAY):
        raise RuntimeError(f"interval {interval!r} not available for {inst['symbol']} "
                           f"(provider {inst.get('provider')!r})")
    if not inst.get("active", True):
        raise RuntimeError(f"{inst['symbol']}: unsupported — {inst.get('note', 'no provider')}")
    p = inst.get("provider")
    if p == "alpaca":
        return _alpaca_bars(days, inst["provider_symbol"])
    if p == "yahoo":
        return _yahoo_bars(days, inst["provider_symbol"], interval)
    raise RuntimeError(f"no market-data provider configured for {inst['symbol']}")


def with_retries(fn, tries=3, delay=2.0):
    last = None
    for attempt in range(tries):
        try:
            return fn()
        except Exception as e:  # API timeouts/5xx/rate limits — retryable
            last = e
            log.warning("fetch attempt %d/%d failed: %s", attempt + 1, tries, e)
            if attempt + 1 < tries:
                time.sleep(delay * (attempt + 1))
    raise RuntimeError(f"data fetch failed after {tries} attempts: {last}") from last


def bars(days, source=None, symbol=None, fast=None, slow=None, instrument=None):
    """Daily bars with MAs; today's still-forming candle dropped (closed candles only).
    `source` is injectable for tests/offline sims; default = the instrument's provider."""
    inst = instrument_of(instrument or symbol or CFG["symbol"])
    fetch = source or (lambda d: _provider_bars(d, inst))
    df = with_retries(lambda: fetch(days))
    if df is None or len(df) == 0:
        raise RuntimeError(f"no bars returned for {inst['symbol']}")
    today = datetime.now(timezone.utc).date()
    df = mas(df[df.index.date < today], fast, slow)
    if len(df) < 2:
        raise RuntimeError(f"not enough history for {inst['symbol']} (need slow MA + 2 closed bars)")
    return df


def fetch_bars(inst, interval="1d", days=400):
    """Closed candles for one instrument at `interval` (analysis paths — the
    sim/backtest engine stays on `bars()`). The still-forming last bar is
    dropped so decisions never use incomplete data."""
    df = with_retries(lambda: _provider_bars(days, inst, interval))
    if df is None or len(df) == 0:
        raise RuntimeError(f"no bars returned for {inst['symbol']} @ {interval}")
    if interval == "1d":
        today = datetime.now(timezone.utc).date()
        df = df[df.index.date < today]
    elif len(df) and df.index[-1] + pd.Timedelta(seconds=INTERVAL_SECONDS[interval]) \
            > pd.Timestamp.now(tz="UTC"):
        df = df.iloc[:-1]
    if len(df) < analysis.RULES["min_bars"]:
        raise RuntimeError(f"not enough {interval} bars for {inst['symbol']} ({len(df)})")
    return df


def instrument_intervals(inst):
    return ["1m", "5m", "15m", "30m", "1h", "4h", "1d"] \
        if inst.get("provider") == "yahoo" else ["1d"]


def _quote_usd(inst):
    """Rate to convert the instrument's quote currency into USD.
    EURUSD → 1.0; EURJPY → 1/USDJPY close; EURGBP → GBPUSD close.
    Fails loudly if no conversion instrument exists — never silently values a
    position in the wrong currency."""
    q = inst.get("quote", "USD")
    if q == "USD":
        return 1.0
    insts, _ = load_instruments()
    for want, invert in ((f"{q}USD", False), (f"USD{q}", True)):
        ci = next((i for i in insts if i["symbol"] == want and i.get("active")), None)
        if ci:
            px = float(fetch_bars(ci, "1d", 40)["close"].iloc[-1])
            return 1.0 / px if invert else px
    raise RuntimeError(f"no USD conversion for quote currency {q} ({inst['symbol']})")


EXIT_KEYS = ("stop_loss_pct", "take_profit_pct", "trailing_pct",
             "max_holding_days", "short")


def _exit_levels(s, entry_px, side, prec=6):
    """Absolute SL/TP prices from a strategy's pct config. long: SL below,
    TP above; short: mirrored. None when unconfigured. Rounded to the
    instrument's precision so exact-level touches compare cleanly."""
    sl = tp = None
    if s.get("stop_loss_pct"):
        sl = round(entry_px * (1 - s["stop_loss_pct"] / 100) if side == "long"
                   else entry_px * (1 + s["stop_loss_pct"] / 100), prec)
    if s.get("take_profit_pct"):
        tp = round(entry_px * (1 + s["take_profit_pct"] / 100) if side == "long"
                   else entry_px * (1 - s["take_profit_pct"] / 100), prec)
    return sl, tp


# ------------------------------------------------------------- analysis log

_an_keys = {}


def _anlog(root=None):
    return Path(root or SIM) / "analysis.jsonl"


def _key(rec):
    return (rec["source"], rec["instrument"], rec.get("candle_ts", ""))


def log_analysis(rec, root=None):
    """Append one analysis record; deduped on (source, instrument, candle_ts)
    so repeated runs of the same candle don't write duplicates."""
    f = _anlog(root)
    keys = _an_keys.setdefault(str(f), None)
    if keys is None:
        keys = _an_keys[str(f)] = set()
        if f.exists():
            for l in f.read_text().splitlines():
                try:
                    r = json.loads(l)
                    keys.add((r["source"], r["instrument"], r.get("candle_ts", "")))
                except (json.JSONDecodeError, KeyError):
                    continue
    if _key(rec) in keys:
        return False
    rec = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), **rec}
    f.parent.mkdir(parents=True, exist_ok=True)
    with f.open("a") as fh:
        fh.write(json.dumps(rec) + "\n")
    keys.add(_key(rec))
    return True


def analysis_history(instrument=None, source=None, limit=100, root=None):
    f = _anlog(root)
    if not f.exists():
        return []
    out = []
    for l in f.read_text().splitlines():
        if not l.strip():
            continue
        r = json.loads(l)
        if instrument and r.get("instrument") != instrument:
            continue
        if source and r.get("source") != source:
            continue
        out.append(r)
    return out[-limit:]


def decide_instrument(inst, interval="1d", days=400):
    """Fetch closed candles, run the decision engine, return the full record."""
    df = fetch_bars(inst, interval, days)
    rec = analysis.decide(df, CFG.get("ta_rules"))
    rec["instrument"], rec["interval"], rec["source"] = inst["id"], interval, "engine"
    return rec, df


# -------------------------------------------------------------- market watch

def _watch_row(inst, df):
    """One Market Watch row: latest price fields + decision-engine summary."""
    rec = analysis.decide(df, CFG.get("ta_rules"))
    c, pc = float(df["close"].iloc[-1]), float(df["close"].iloc[-2])
    age_h = (pd.Timestamp.now(tz="UTC") - df.index[-1]).total_seconds() / 3600
    group = ("majors" if "USD" in inst["symbol"] else "crosses") \
        if inst["category"] == "forex" else inst["category"]
    rec.update(source="watch", instrument=inst["id"])
    log_analysis(rec)
    p = inst.get("precision", 4)
    return {"id": inst["id"], "symbol": inst["symbol"], "name": inst["name"],
            "category": inst["category"], "group": group, "provider": inst.get("provider"),
            "last": round(c, p), "change": round(c - pc, p),
            "change_pct": round((c / pc - 1) * 100, 2),
            "high": round(float(df["high"].iloc[-1]), p), "low": round(float(df["low"].iloc[-1]), p),
            "trend": rec["trend"], "rating": rec["rating"], "decision": rec["decision"],
            "strength": rec["strength"], "score": rec["score"],
            "candle_ts": rec.get("candle_ts"),
            # daily bars: the newest closed candle stays "fresh" across a
            # weekend + Monday-holiday gap (up to 5 days old)
            "fresh": age_h <= 120,
            "note": inst.get("note")}


def market_watch():
    """All active instruments: one batched Yahoo call + one Alpaca call per
    equity symbol, then the decision engine on each. Errors are per-row —
    one dead symbol never fabricates a price or sinks the table."""
    insts, _ = load_instruments()
    insts = [i for i in insts if i.get("active")]
    rows, yahoo = [], {i["provider_symbol"]: i for i in insts if i.get("provider") == "yahoo"}
    if yahoo:
        import yfinance as yf
        try:
            batch = with_retries(lambda: yf.download(
                " ".join(yahoo), period="1y", interval="1d", group_by="ticker",
                auto_adjust=False, progress=False))
        except RuntimeError as e:
            batch, batch_err = None, str(e)
        else:
            batch_err = None
        for psym, inst in yahoo.items():
            try:
                if batch is None:
                    raise RuntimeError(batch_err)
                sub = batch[psym] if isinstance(batch.columns, pd.MultiIndex) else batch
                df = _yahoo_normalize(sub)
                df = df[df.index.date < datetime.now(timezone.utc).date()]
                if len(df) < 2:
                    raise RuntimeError("no closed bars")
                rows.append(_watch_row(inst, df))
            except Exception as e:
                rows.append({"id": inst["id"], "symbol": inst["symbol"],
                             "name": inst["name"], "category": inst["category"],
                             "error": str(e)})
    for inst in insts:
        if inst.get("provider") == "yahoo":
            continue
        try:
            rows.append(_watch_row(inst, fetch_bars(inst, "1d")))
        except Exception as e:
            rows.append({"id": inst["id"], "symbol": inst["symbol"],
                         "name": inst["name"], "category": inst["category"], "error": str(e)})
    return {"as_of": datetime.now(timezone.utc).isoformat(timespec="seconds"), "rows": rows}


# ---------------------------------------------------------------- strategies

def load_strategies():
    """config.strategies (optional list) overrides the single top-level strategy."""
    base = {"symbol": CFG["symbol"], "fast": CFG["fast"], "slow": CFG["slow"],
            "qty": CFG["qty"], "cash": CFG["starting_cash"],
            "commission": CFG.get("commission", 0), "slippage_bps": CFG.get("slippage_bps", 0)}
    return [{**base, "id": f"strategy-{i}", **s}
            for i, s in enumerate(CFG.get("strategies") or [{"id": "main"}])]


def sim(strategy, source=None, sim_root=None):
    """One idempotent simulation step for a strategy. Never calls the broker API.

    Order: fill yesterday's pending order at the latest bar's open (risk-gated) ->
    skip if this bar was already processed -> detect a new crossover -> queue it.
    """
    s = strategy
    broker = simbroker.SimBroker((sim_root or SIM) / s["id"], s["cash"])
    state = broker.s
    try:
        if state.get("needs_recovery"):
            raise RuntimeError(f"corrupt state quarantined for '{s['id']}'; "
                               f"inspect sim/{s['id']}/state.corrupt then run `bot.py recover {s['id']}`")
        if state.get("paused"):
            log.info("%s: paused; skipping", s["id"])
            return state
        inst = instrument_of(s)
        s = {**s, "symbol": inst["symbol"]}          # instrument is the symbol source of truth
        df = bars(s["slow"] * 4, source=source, instrument=inst, fast=s["fast"], slow=s["slow"])
        sig = _sim_step(s, broker, df, latest=df.index[-1], inst=inst)
        try:                                          # analysis log never breaks the sim
            rec = analysis.decide(df, CFG.get("ta_rules"))
            rec.update(source=s["id"], instrument=inst["id"], interval="1d",
                       strategy_signal=sig)
            log_analysis(rec, sim_root or SIM)
        except Exception as e:
            log.warning("%s: analysis record failed: %s", s["id"], e)
        return state
    finally:
        broker.close()


def _queue(state, side, qty, date, reason):
    state["pending"] = {"id": uuid.uuid4().hex[:10], "side": side, "qty": qty,
                        "signal_date": str(date), "reason": reason}


def _sim_step(s, broker, df, latest, inst=None):
    """Returns the fresh crossover signal for this bar ("buy"/"sell"/"hold")."""
    inst = inst or instrument_of(s)
    state = broker.s
    fresh_sig = "hold"
    q2u = _quote_usd(inst)
    state.setdefault("q2u", {})[s["symbol"]] = q2u
    prec = inst.get("precision", 4)

    # ---- 1. fill yesterday's pending order at this bar's open (risk-gated)
    if state.get("pending") and str(latest.date()) > state["pending"]["signal_date"]:
        p, state["pending"] = state["pending"], None
        stale = (latest.date() - datetime.strptime(p["signal_date"], "%Y-%m-%d").date()).days > 4
        if stale:  # a "next open" order is only meaningful for ~one trading day; don't fill at stale prices
            broker.fill(p["side"], s["symbol"], 0, 0, latest.date(), oid=p.get("id"),
                        reasons=[f"expired: signal {p['signal_date']} is {latest.date() - datetime.strptime(p['signal_date'], '%Y-%m-%d').date()}d old"])
            log.warning("%s: pending %s order expired (stale > 4d)", s["id"], p["side"])
        else:
            qty = p.get("qty", s["qty"])
            if p.get("reason") != "signal":
                # queued exits must never overshoot into a reversal: if the
                # position is gone (manual close) drop the order; if it shrank,
                # cap the exit at what remains
                held = (state["positions"].get(s["symbol"]) or {}).get("qty", 0)
                if (p["side"] == "sell" and held <= 0) or (p["side"] == "buy" and held >= 0):
                    log.info("%s: %s exit dropped — position already closed", s["id"], p["reason"])
                    qty = None
                else:
                    qty = min(qty, abs(held))
            if qty is not None:
                order = {"symbol": s["symbol"], "side": p["side"], "qty": qty,
                         "type": "market", "time_in_force": "day"}
                verdict, reasons = simbroker.risk_gate(
                    order, broker.dir, df["open"].iloc[-1], broker.portfolio_json(),
                    broker.placed_today(latest.date()),
                    category=inst["category"],
                    meta={"instrument": inst["id"],
                          "notional": round(qty * float(df["open"].iloc[-1]) * q2u, 2)})
                if verdict == "PASS":
                    # half-spread + slippage is charged on each side of the fill
                    cost = (s["slippage_bps"] + s.get("spread_bps", inst.get("spread_bps", 0)) / 2) / 10_000
                    px = df["open"].iloc[-1] * (1 + cost if p["side"] == "buy" else 1 - cost)
                    sl, tp = _exit_levels(s, px, "long" if p["side"] == "buy" else "short", prec)
                    rec = broker.fill(p["side"], s["symbol"], qty, px, latest.date(),
                                      s["commission"], oid=p.get("id"), precision=prec,
                                      q2u=q2u, short_ok=bool(s.get("short")),
                                      sl=sl, tp=tp, reason=p.get("reason"))
                    log.info("%s: %s %s -> %s @ %s (%s)", s["id"], p["side"], s["symbol"],
                             rec["status"], round(px, prec), p.get("reason") or "signal")
                else:
                    broker.fill(p["side"], s["symbol"], 0, 0, latest.date(), oid=p.get("id"),
                                reasons=["BLOCKED: " + "; ".join(reasons)])
                    log.warning("%s: pending %s order BLOCKED by risk gate: %s", s["id"], p["side"], reasons)

    # ---- 2. new bar: exits on the open position, then the crossover signal
    if state["last_bar"] == str(latest.date()):
        log.info("%s: bar %s already processed; nothing to do", s["id"], latest.date())
    else:
        state["last_bar"] = str(latest.date())
        bar = df.iloc[-1]
        pos = state["positions"].get(s["symbol"])
        if pos and abs(pos["qty"]) > 1e-9:
            pside = pos.get("side") or ("long" if pos["qty"] > 0 else "short")
            if pos.get("sl") is None and pos.get("tp") is None:   # legacy record: apply current config
                sl, tp = _exit_levels(s, pos.get("entry_price", pos["avg_cost"]), pside, prec)
                pos.setdefault("sl", sl)
                pos.setdefault("tp", tp)
            eside = "sell" if pside == "long" else "buy"
            # intrabar protective exits at the stop/target price; if a bar hits
            # both, the stop wins — pessimistic on purpose
            hit_px, hit = None, None
            if pside == "long":
                if pos.get("sl") is not None and bar["low"] <= pos["sl"]:
                    hit_px, hit = pos["sl"], "stop_loss"
                elif pos.get("tp") is not None and bar["high"] >= pos["tp"]:
                    hit_px, hit = pos["tp"], "take_profit"
            else:
                if pos.get("sl") is not None and bar["high"] >= pos["sl"]:
                    hit_px, hit = pos["sl"], "stop_loss"
                elif pos.get("tp") is not None and bar["low"] <= pos["tp"]:
                    hit_px, hit = pos["tp"], "take_profit"
            if hit:
                rec = broker.fill(eside, s["symbol"], abs(pos["qty"]), hit_px, latest.date(),
                                  s["commission"], precision=prec, q2u=q2u, reason=hit)
                log.info("%s: %s -> %s %s @ %s", s["id"], hit, eside, s["symbol"],
                         rec.get("price"))
                if state.get("pending") and state["pending"]["side"] == eside:
                    state["pending"] = None   # that order existed to close this position
                pos = None
            if pos:
                close_px = float(bar["close"])
                pk = pos.get("peak") or pos.get("entry_price") or pos["avg_cost"]
                pos["peak"] = max(pk, close_px) if pside == "long" else min(pk, close_px)
                if s.get("trailing_pct") and not state.get("pending"):
                    trail = pos["peak"] * (1 - s["trailing_pct"] / 100) if pside == "long" \
                        else pos["peak"] * (1 + s["trailing_pct"] / 100)
                    if (pside == "long" and close_px <= trail) or \
                       (pside == "short" and close_px >= trail):
                        _queue(state, eside, abs(pos["qty"]), latest.date(), "trailing_stop")
                mh = s.get("max_holding_days")
                if mh and not state.get("pending"):
                    ent = pos.get("entry_date") or str(latest.date())
                    if (latest.date() - datetime.strptime(ent, "%Y-%m-%d").date()).days >= mh:
                        _queue(state, eside, abs(pos["qty"]), latest.date(), "max_holding")
        # crossover signal — never overwrites a queued exit
        d = df["ma_fast"] - df["ma_slow"]
        sig = signal(d.iloc[-2], d.iloc[-1])
        fresh_sig = sig
        if sig != "hold" and not state.get("pending"):
            held = (state["positions"].get(s["symbol"]) or {}).get("qty", 0.0)
            closing = (held > 0 and sig == "sell") or (held < 0 and sig == "buy")
            _queue(state, sig, abs(held) if closing else s["qty"], latest.date(), "signal")
            log.info("%s: %s crossover on %s -> pending %s order", s["id"], sig, latest.date(), sig)
    eq_date = str(latest.date())
    state["prices"] = {s["symbol"]: round(float(df["close"].iloc[-1]), prec)}  # last mark for positions
    if not state["equity"] or state["equity"][-1]["date"] != eq_date:
        state["equity"].append({"date": eq_date,
                                "equity": round(broker.equity({s["symbol"]: df["close"].iloc[-1]}), 2)})
    broker.save()
    return fresh_sig


def sim_all(source_map=None):
    results = []
    for s in load_strategies():
        try:
            sim(s, source=(source_map or {}).get(s["id"]))
            results.append({"id": s["id"], "ok": True})
        except Exception as e:
            log.error("%s: sim step failed: %s", s["id"], e)
            results.append({"id": s["id"], "ok": False, "error": str(e)})
    with (SIM / "runs.jsonl").open("a") as fh:
        fh.write(json.dumps({"ts": datetime.now(timezone.utc).isoformat(),
                             "strategies": results}) + "\n")
    return results


# ------------------------------------------------------------------ backtest

def simulate(df, cash0, commission=0.0, slippage_bps=0.0, spread_bps=0.0, precision=4,
             exits=None):
    """All-in/all-out crossover sim with the same lifecycle as _sim_step:
    signal at close i fills at open i+1 (no look-ahead); SL/TP fill intrabar at
    the stop/target (stop wins if both hit); trailing stops and max-holding
    queue a next-open exit. `exits` mirrors the strategy keys in EXIT_KEYS —
    backtest values are quote-currency units (no USD conversion, as before)."""
    ex = exits or {}
    cost = (slippage_bps + spread_bps / 2) / 10_000
    cash, pos = float(cash0), None       # pos: {qty±, avg, side, sl, tp, peak, entry}
    pending, trades, equity = None, [], []
    diff = df["ma_fast"] - df["ma_slow"]
    for i in range(1, len(df)):
        o, c = float(df["open"].iloc[i]), float(df["close"].iloc[i])
        # fixtures without OHLC columns have no intrabar range to test stops against
        h, l = (float(df[k].iloc[i]) for k in ("high", "low")) if "high" in df else (o, o)
        dt = str(df.index[i].date())
        # ---- 1. pending order fills at this bar's open
        if pending:
            pside, pqty, reason = pending
            pending = None
            px = o * (1 + cost if pside == "buy" else 1 - cost)
            if pside == "buy":
                if pos and pos["qty"] < 0:                     # cover short
                    cov = -pos["qty"]
                    cash -= cov * px + commission
                    trades.append({"date": dt, "side": "buy", "price": round(px, precision),
                                   "qty": round(cov, 6), "reason": reason,
                                   "pnl": round((pos["avg"] - px) * cov - commission, 2)})
                    pos = None
                qty = pqty or max(cash - commission, 0.0) / px
                if qty > 1e-9 and qty * px + commission <= cash + 1e-9:
                    sl, tp = _exit_levels(ex, px, "long", precision)
                    pos = {"qty": qty, "avg": px, "side": "long", "sl": sl, "tp": tp,
                           "peak": px, "entry": dt}
                    cash -= qty * px + commission
                    trades.append({"date": dt, "side": "buy", "price": round(px, precision),
                                   "qty": round(qty, 6), "reason": reason})
            else:
                if pos and pos["qty"] > 0:                     # close long
                    qty = pqty or pos["qty"]
                    cash += qty * px - commission
                    trades.append({"date": dt, "side": "sell", "price": round(px, precision),
                                   "qty": round(qty, 6), "reason": reason,
                                   "pnl": round((px - pos["avg"]) * qty - commission, 2)})
                    pos = None
                elif ex.get("short") and pos is None:          # open short
                    qty = pqty or max(cash - commission, 0.0) / px
                    sl, tp = _exit_levels(ex, px, "short", precision)
                    pos = {"qty": -qty, "avg": px, "side": "short", "sl": sl, "tp": tp,
                           "peak": px, "entry": dt}
                    cash += qty * px - commission
                    trades.append({"date": dt, "side": "sell", "price": round(px, precision),
                                   "qty": round(qty, 6), "reason": reason})
        # ---- 2. intrabar protective exits (stop wins over target on one bar)
        if pos:
            hit_px, hit = None, None
            if pos["side"] == "long":
                if pos["sl"] is not None and l <= pos["sl"]:
                    hit_px, hit = pos["sl"], "stop_loss"
                elif pos["tp"] is not None and h >= pos["tp"]:
                    hit_px, hit = pos["tp"], "take_profit"
            else:
                if pos["sl"] is not None and h >= pos["sl"]:
                    hit_px, hit = pos["sl"], "stop_loss"
                elif pos["tp"] is not None and l <= pos["tp"]:
                    hit_px, hit = pos["tp"], "take_profit"
            if hit:
                epx = hit_px * (1 - cost if pos["side"] == "long" else 1 + cost)
                if pos["side"] == "long":
                    cash += pos["qty"] * epx - commission
                    pnl = (epx - pos["avg"]) * pos["qty"] - commission
                else:
                    cash -= -pos["qty"] * epx + commission
                    pnl = (pos["avg"] - epx) * -pos["qty"] - commission
                trades.append({"date": dt, "side": "sell" if pos["side"] == "long" else "buy",
                               "price": round(epx, precision), "qty": round(abs(pos["qty"]), 6),
                               "reason": hit, "pnl": round(pnl, 2)})
                pos = None
        # ---- 3. trailing stop + max holding → queued next-open exits
        if pos:
            pk = pos["peak"]
            pos["peak"] = max(pk, c) if pos["side"] == "long" else min(pk, c)
            if ex.get("trailing_pct") and not pending:
                trail = pos["peak"] * (1 - ex["trailing_pct"] / 100) if pos["side"] == "long" \
                    else pos["peak"] * (1 + ex["trailing_pct"] / 100)
                if (pos["side"] == "long" and c <= trail) or \
                   (pos["side"] == "short" and c >= trail):
                    pending = ("sell" if pos["side"] == "long" else "buy",
                               abs(pos["qty"]), "trailing_stop")
            mh = ex.get("max_holding_days")
            if mh and not pending and (df.index[i].date() -
                                       datetime.strptime(pos["entry"], "%Y-%m-%d").date()).days >= mh:
                pending = ("sell" if pos["side"] == "long" else "buy",
                           abs(pos["qty"]), "max_holding")
        equity.append({"date": dt, "equity": round(cash + (pos["qty"] * c if pos else 0), 2)})
        # ---- 4. crossover signal (never overwrites a queued exit)
        s = signal(diff.iloc[i - 1], diff.iloc[i])
        if s != "hold" and not pending:
            closing = pos and ((pos["qty"] > 0 and s == "sell") or (pos["qty"] < 0 and s == "buy"))
            pending = (s, abs(pos["qty"]) if closing else None, "signal")
    fin = cash + (pos["qty"] * float(df["close"].iloc[-1]) if pos else 0)
    return {"trades": trades, "equity": equity, "final": round(fin, 2)}


def buy_and_hold(df, cash0, commission=0.0, slippage_bps=0.0, spread_bps=0.0):
    shares = (cash0 - commission) / (df["open"].iloc[0] * (1 + (slippage_bps + spread_bps / 2) / 10_000))
    return {"trades": [], "final": round(shares * df["close"].iloc[-1], 2),
            "equity": [{"date": str(d.date()), "equity": round(shares * c, 2)}
                       for d, c in zip(df.index, df["close"])]}


def metrics(result, cash0):
    vals = [e["equity"] for e in result["equity"]]
    peak, mdd = vals[0], 0.0
    for v in vals:
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1)
    rets = [vals[i] / vals[i - 1] - 1 for i in range(1, len(vals))]
    std = math.sqrt(sum((r - sum(rets) / len(rets)) ** 2 for r in rets) / len(rets)) if rets else 0
    sharpe = (sum(rets) / len(rets)) / std * math.sqrt(252) if std else 0.0
    wins = [t["pnl"] for t in result["trades"] if t.get("pnl", 0) > 0]
    losses = [t["pnl"] for t in result["trades"] if t.get("pnl", 0) < 0]
    closed = len(wins) + len(losses)
    return {
        "return_pct": round((result["final"] / cash0 - 1) * 100, 2),
        "max_drawdown_pct": round(mdd * 100, 2),
        "sharpe": round(sharpe, 2),
        "trades": len(result["trades"]),
        "win_rate_pct": round(len(wins) / closed * 100, 1) if closed else None,
        "profit_factor": round(sum(wins) / -sum(losses), 2) if losses else None,
    }


def spark(vals, width=60):
    ticks = "▁▂▃▄▅▆▇█"
    lo, hi = min(vals), max(vals)
    if hi == lo:
        return ticks[0] * width
    step = max(1, len(vals) // width)
    return "".join(ticks[int((v - lo) / (hi - lo) * 7)] for v in vals[::step][:width])


def run_backtest(cfg=None, source=None):
    """Parameterized backtest. cfg overrides CFG; saves a runs/backtest-*.json
    artifact. Never touches sim state — pure historical engine."""
    c = {**CFG, **(cfg or {})}
    days = c.get("backtest_days", 730)
    if c.get("start"):  # fetch enough history to cover the start date
        days = max(days, (datetime.now(timezone.utc).date()
                          - datetime.strptime(c["start"], "%Y-%m-%d").date()).days + c["slow"])
    inst = instrument_of(c.get("instrument") or c.get("symbol"))
    df = bars(days, source=source, instrument=inst, fast=c["fast"], slow=c["slow"])
    if c.get("start"):
        df = df[df.index >= c["start"]]
    if c.get("end"):
        df = df[df.index <= c["end"]]
    if len(df) < 2:
        raise RuntimeError("backtest: not enough bars in the requested range")
    c["instrument"], c["category"], c["symbol"] = inst["id"], inst["category"], inst["symbol"]
    if c.get("spread_bps") is None:
        c["spread_bps"] = inst.get("spread_bps", 0)
    args = (c["starting_cash"], c.get("commission", 0), c.get("slippage_bps", 0))
    cross = simulate(df, *args, spread_bps=c["spread_bps"], precision=inst.get("precision", 4),
                     exits={k: c.get(k) for k in EXIT_KEYS})
    hold = buy_and_hold(df, *args, spread_bps=c["spread_bps"])
    RUNS.mkdir(exist_ok=True)
    out = RUNS / f"backtest-{datetime.now():%Y%m%d-%H%M%S}.json"
    rec = {"config": c, "range": [str(df.index[0]), str(df.index[-1])],
           "crossover": {**metrics(cross, args[0]), **cross},
           "buy_and_hold": {**metrics(hold, args[0]), **hold}}
    out.write_text(json.dumps(rec, indent=2))
    return rec, out.name


def backtest():
    rec, name = run_backtest()
    c = rec["config"]
    cross = {k: v for k, v in rec["crossover"].items() if k in ("trades", "equity", "final")}
    print(f"{c['symbol']}  {rec['range'][0][:10]} -> {rec['range'][1][:10]}  "
          f"(MA {c['fast']}/{c['slow']}, fill=next open)\n"
          f"  equity (crossover): {spark([e['equity'] for e in cross['equity']])}")
    for nm in ("crossover", "buy_and_hold"):
        m = rec[nm]
        print(f"  {nm:<10} ${m['final']:>10,.2f}  {m['return_pct']:+.1f}%  mdd {m['max_drawdown_pct']}%  "
              f"sharpe {m['sharpe']}  trades {m['trades']}  win {m['win_rate_pct']}%  pf {m['profit_factor']}")
    print(f"  run saved: {name}")


# --------------------------------------------------------------- paper paths

def status():
    a = trading_client().get_account()
    print(f"paper account {a.account_number}  status={a.status}")
    print(f"  equity ${float(a.equity):,.2f}  cash ${float(a.cash):,.2f}  "
          f"buying power ${float(a.buying_power):,.2f}")
    pos = trading_client().get_all_positions()
    if not pos:
        print("  no open positions")
    for p in pos:
        print(f"  {p.symbol}: {p.qty} @ ${float(p.current_price):,.2f}  "
              f"mv ${float(p.market_value):,.2f}  upl ${float(p.unrealized_pl):+,.2f}")


def _paper_portfolio(tc):
    a = tc.get_account()
    return {"cash": float(a.cash),
            "positions": [{"ticker": p.symbol, "shares": float(p.qty)}
                          for p in tc.get_all_positions()]}


def trade():
    df = bars(CFG["slow"] * 4)
    d = df["ma_fast"] - df["ma_slow"]
    s = signal(d.iloc[-2], d.iloc[-1])
    print(f"{CFG['symbol']} close={df['close'].iloc[-1]:.2f} "
          f"ma{CFG['fast']}={df['ma_fast'].iloc[-1]:.2f} ma{CFG['slow']}={df['ma_slow'].iloc[-1]:.2f} "
          f"-> {s.upper()} (diff {d.iloc[-2]:+.3f} -> {d.iloc[-1]:+.3f})")
    if s == "hold":
        return
    tc = trading_client()
    order = {"symbol": CFG["symbol"], "side": s, "qty": CFG["qty"],
             "type": "market", "time_in_force": "day"}
    verdict, reasons = simbroker.risk_gate(order, SIM / "paper", df["close"].iloc[-1],
                                         _paper_portfolio(tc), {"orders": []})
    if verdict != "PASS":
        print(f"risk gate BLOCKED the order: {reasons}")
        return
    print("risk gate PASS. Order execution is disabled in this build "
          "(simulation-only) — nothing was submitted to Alpaca.")


def recover(strategy_id):
    """Explicit recovery decision after a corrupt state was quarantined."""
    d = SIM / strategy_id
    br = simbroker.SimBroker(d)
    if not br.s.get("needs_recovery"):
        br.close()
        print(f"{strategy_id}: no recovery needed")
        return
    br.s.pop("needs_recovery")
    br.save()
    br.close()
    log.warning("%s: recovery accepted — quarantined file kept at %s/state.corrupt", strategy_id, d)
    print(f"{strategy_id}: recovery accepted, starting fresh; original kept at {d}/state.corrupt")


def selftest():
    assert signal(-1, 0.5) == "buy"
    assert signal(0, 0.5) == "buy"
    assert signal(1, -0.5) == "sell"
    assert signal(0, -0.5) == "sell"
    assert signal(1, 2) == signal(-1, -2) == "hold"
    assert "paper" in PAPER_URL and KEY.startswith("PK")
    print("selftest ok")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "all"
    {"backtest": backtest, "trade": trade, "status": status, "selftest": selftest,
     "sim": lambda: sim_all(), "dashboard": lambda: print("wrote", __import__("dashboard").generate()),
     "recover": lambda: recover(sys.argv[2] if len(sys.argv) > 2 else sys.exit("usage: bot.py recover <id>")),
     "all": lambda: (backtest(), trade())}[cmd]()
