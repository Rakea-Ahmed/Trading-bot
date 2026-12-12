# /// script
# requires-python = ">=3.10"
# dependencies = ["alpaca-py", "pytest"]
# ///
"""Decision-engine tests — deterministic synthetic fixtures, no network.
Run: uv run pytest test_analysis.py"""
import json

import numpy as np
import pandas as pd
import pytest

import analysis
import bot


def mk_df(closes):
    """OHLC fixture in the shape fetch_bars() returns."""
    c = np.asarray(closes, dtype=float)
    idx = pd.date_range("2025-01-01", periods=len(c), freq="B", tz="UTC")
    return pd.DataFrame({"open": c, "high": c * 1.0005, "low": c * 0.9995,
                         "close": c, "volume": 0.0}, index=idx)


UP = mk_df([100 + i * 0.1 for i in range(250)])                 # steady uptrend
DOWN = mk_df([130 - i * 0.1 for i in range(250)])               # steady downtrend
FLAT = mk_df([100.0] * 250)                                     # dead flat
PULLBACK = mk_df(list(np.linspace(100, 112, 150)) + list(np.linspace(112, 111, 100)))
SHORT = mk_df([100 + i * 0.1 for i in range(30)])               # < min_bars


# ---------------------------------------------------------------- indicators

def test_indicator_sanity():
    df = analysis.indicators(UP)
    last = df.iloc[-1]
    assert 0 <= last["rsi"] <= 100
    assert last["atr"] > 0 and last["adx"] >= 0
    assert last["bb_u"] > last["bb_mid"] > last["bb_l"]
    assert last["ema9"] > last["ema21"] > last["ema50"]         # uptrend ordering


def test_chart_payload_alignment():
    p = analysis.chart_payload(UP, n=50)
    assert len(p["candles"]) == 50
    assert all(len(s) == 50 for s in p["series"].values())
    assert p["candles"][-1]["c"] == pytest.approx(UP["close"].iloc[-1])


# ------------------------------------------------------------------ decision

def test_decide_buy():
    d = analysis.decide(UP)
    assert d["ok"] and d["decision"] == "buy" and d["score"] >= analysis.RULES["buy_min"]
    assert d["trend"] == "bullish" and d["supporting"]          # evidence listed
    assert "BUY" in d["explanation"] and "risk validation" in d["explanation"]


def test_decide_sell():
    d = analysis.decide(DOWN)
    assert d["decision"] == "sell" and d["trend"] == "bearish" and d["supporting"]


def test_decide_hold_flat_market():
    """No directional separation -> every vote abstains -> HOLD, not a free SELL."""
    d = analysis.decide(FLAT)
    assert d["decision"] == "hold" and d["score"] == 0
    assert not d["supporting"]


def test_decide_conflicting_listed():
    """A steep ramp keeps RSI pinned overbought — buy still wins, but the
    conflict must be disclosed, not hidden."""
    steep = mk_df([100 + i * 0.5 for i in range(250)])
    d = analysis.decide(steep)
    assert d["decision"] == "buy"
    assert any("overbought" in x for x in d["conflicting"])


def test_decide_rules_configurable():
    """Thresholds are config, not hardcoded: raising buy_min flips BUY to HOLD."""
    assert analysis.decide(UP, {"buy_min": 99})["decision"] == "hold"


def test_decide_insufficient_data():
    d = analysis.decide(SHORT)
    assert d["ok"] is False and d["decision"] == "hold"
    assert "insufficient" in d["explanation"]


def test_decide_conflicts_against_longer_trend():
    """Pullback inside an uptrend -> SELL, but the bullish structure must be
    disclosed as conflicting evidence, not hidden."""
    d = analysis.decide(PULLBACK)
    assert d["decision"] == "sell" and d["conflicting"]
    assert any("EMA 200" in x for x in d["conflicting"])


# -------------------------------------------------------------- analysis log

def test_log_analysis_dedupes(tmp_path):
    rec = {"source": "watch", "instrument": "eurusd", "candle_ts": "2026-01-01",
           "decision": "buy"}
    assert bot.log_analysis(dict(rec), tmp_path) is True
    assert bot.log_analysis(dict(rec), tmp_path) is False   # same candle = no duplicate
    lines = (tmp_path / "analysis.jsonl").read_text().splitlines()
    assert len(lines) == 1
    rec2 = dict(rec, candle_ts="2026-01-02")
    assert bot.log_analysis(rec2, tmp_path) is True
    assert len(bot.analysis_history(instrument="eurusd", root=tmp_path)) == 2
    assert bot.analysis_history(instrument="gbpusd", root=tmp_path) == []


def test_market_watch_offline(monkeypatch, tmp_path):
    """Inject a provider frame; the row carries a real decision, not a fake price."""
    monkeypatch.setattr(bot, "SIM", tmp_path)
    monkeypatch.setattr(bot, "fetch_bars", lambda inst, interval, days=400: UP)
    insts, _ = bot.load_instruments()
    monkeypatch.setattr(bot, "load_instruments",
                        lambda: ([i for i in insts if i["provider"] != "yahoo"], {}))
    out = bot.market_watch()
    row = next(r for r in out["rows"] if r["symbol"] == "AAPL")
    assert row["decision"] == "buy" and row["last"] == round(UP["close"].iloc[-1], 2)
    assert row["change_pct"] > 0 and row["trend"] == "bullish"


# --------------------------------------------------------------- server API

def test_watch_and_analysis_endpoints(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    import server
    client = TestClient(server.app)
    monkeypatch.setattr(bot, "market_watch", lambda: {"as_of": "t", "rows": [
        {"id": "eurusd", "symbol": "EURUSD", "name": "Euro / US Dollar",
         "category": "forex", "group": "majors", "decision": "buy", "last": 1.1}]})
    r = client.get("/api/market-watch?category=forex&decision=buy")
    assert r.status_code == 200 and r.json()["rows"][0]["symbol"] == "EURUSD"
    monkeypatch.setattr(bot, "analysis_history", lambda **kw: [{"instrument": "eurusd"}])
    assert client.get("/api/analysis?instrument=eurusd").json()["rows"]
    assert client.get("/api/analysis?instrument=gbpusd").json()["rows"]
