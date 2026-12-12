# /// script
# requires-python = ">=3.10"
# dependencies = ["alpaca-py", "pytest"]
# ///
"""Test suite for bot.py — synthetic datasets, no network. Run: uv run test_bot.py"""
import json

import numpy as np
import pandas as pd
import pytest

import bot
import simbroker


def mk(closes):
    """DataFrame in the shape simulate() consumes: open == close, daily index."""
    closes = list(map(float, closes))
    idx = pd.date_range("2025-01-01", periods=len(closes), freq="B", tz="UTC")
    return pd.DataFrame({"open": closes, "close": closes}, index=idx)


CLOSES = [100.0] * 10 + [100 + 2 * i for i in range(1, 21)] + [140 - 3 * j for j in range(1, 31)]


def raw_df():
    return mk(CLOSES)                      # raw bars, as a data feed would return


def crossed_df():
    """flat -> ramp up -> ramp down: one golden cross then one death cross."""
    return bot.mas(raw_df(), fast=3, slow=8)


def buy_signal_index(df):
    d = df["ma_fast"] - df["ma_slow"]
    return next(i for i in range(1, len(d)) if bot.signal(d.iloc[i - 1], d.iloc[i]) == "buy")


def buy_signal_raw_index():
    # mas() drops the first slow-1 (=7) rows, so mas'd index i is raw index i+7
    return buy_signal_index(crossed_df()) + 7


def strat(id="t1", **kw):
    return {"id": id, "symbol": "FAKE", "fast": 3, "slow": 8, "qty": 1,
            "cash": 10_000, "commission": 0, "slippage_bps": 0, **kw}


# ------------------------------------------------------------------- signals

def test_signal_table():
    assert bot.signal(-1, 0.5) == "buy"
    assert bot.signal(0, 0.5) == "buy"      # flat -> above counts as cross up
    assert bot.signal(1, -0.5) == "sell"
    assert bot.signal(0, -0.5) == "sell"
    assert bot.signal(1, 2) == bot.signal(-1, -2) == "hold"
    assert bot.signal(-1, 0) == "hold"      # touching zero is not a cross


def test_known_crossover():
    df = crossed_df()
    d = df["ma_fast"] - df["ma_slow"]
    sigs = [bot.signal(d.iloc[i - 1], d.iloc[i]) for i in range(1, len(d))]
    assert sigs.count("buy") == 1 and sigs.count("sell") == 1
    i_buy, i_sell = sigs.index("buy") + 1, sigs.index("sell") + 1
    assert d.iloc[i_buy - 1] <= 0 < d.iloc[i_buy]        # sign actually flips at the cross
    assert d.iloc[i_sell - 1] >= 0 > d.iloc[i_sell]
    assert i_buy < i_sell                               # golden before death


# ------------------------------------------------------------------ backtest

def test_no_lookahead_fills_next_open():
    df = crossed_df()
    res = bot.simulate(df, 10_000)
    assert [t["side"] for t in res["trades"]] == ["buy", "sell"]
    i_buy = buy_signal_index(df)
    # fill price equals the OPEN of the bar AFTER the signal bar, not the signal close
    assert res["trades"][0]["price"] == round(df["open"].iloc[i_buy + 1], 4)
    assert res["trades"][0]["date"] == str(df.index[i_buy + 1].date())


def test_costs_reduce_return():
    df = crossed_df()
    free = bot.simulate(df, 10_000, commission=0, slippage_bps=0)["final"]
    cost = bot.simulate(df, 10_000, commission=10, slippage_bps=50)["final"]
    assert cost < free


def test_sell_while_flat_is_ignored():
    # flat then straight decline: death cross fires with no position -> zero trades
    df = bot.mas(mk([100.0] * 10 + [100 - i for i in range(1, 40)]), fast=3, slow=8)
    assert bot.simulate(df, 10_000)["trades"] == []


def test_missing_data_is_dropped():
    closes = [100.0] * 10 + [100 + 2 * i for i in range(1, 21)] + [140 - 3 * j for j in range(1, 31)]
    closes[15] = closes[30] = np.nan
    res = bot.simulate(bot.mas(mk(closes), fast=3, slow=8), 10_000)
    assert np.isfinite(res["final"])


def test_metrics_shape():
    m = bot.metrics(bot.simulate(crossed_df(), 10_000), 10_000)
    for k in ("return_pct", "max_drawdown_pct", "sharpe", "trades", "win_rate_pct", "profit_factor"):
        assert k in m
    assert m["trades"] == 2 and m["max_drawdown_pct"] <= 0


def test_paper_only():
    assert bot.PAPER_URL == "https://paper-api.alpaca.markets"
    assert bot.KEY.startswith("PK")


# ------------------------------------------------------------------ sim engine

def test_sim_pending_fill_next_open(tmp_path):
    raw = raw_df()
    i = buy_signal_raw_index()                                # raw index of the signal bar
    s, root = strat(), tmp_path
    st1 = bot.sim(s, source=lambda d: raw.iloc[: i + 1], sim_root=root)
    assert st1["pending"]["side"] == "buy"                    # signal queued, not filled yet
    st2 = bot.sim(s, source=lambda d: raw.iloc[: i + 2], sim_root=root)
    assert st2["pending"] is None
    assert st2["positions"]["FAKE"]["qty"] == 1
    # fill happened at the OPEN of the first bar after the signal bar
    assert json.loads((root / "t1/orders.jsonl").read_text().strip())["price"] == \
        round(raw["open"].iloc[i + 1], 4)


def test_sim_restart_no_duplicate_fill(tmp_path):
    raw = raw_df()
    i = buy_signal_raw_index()
    s, root = strat(), tmp_path
    bot.sim(s, source=lambda d: raw.iloc[: i + 1], sim_root=root)
    bot.sim(s, source=lambda d: raw.iloc[: i + 2], sim_root=root)  # fills pending
    st3 = bot.sim(s, source=lambda d: raw.iloc[: i + 2], sim_root=root)  # rerun same day
    assert st3["positions"]["FAKE"]["qty"] == 1               # no second fill
    assert len((root / "t1/orders.jsonl").read_text().strip().splitlines()) == 1


def test_sim_state_survives_restart(tmp_path):
    raw = raw_df()
    i = buy_signal_raw_index()
    s, root = strat(), tmp_path
    bot.sim(s, source=lambda d: raw.iloc[: i + 1], sim_root=root)
    reloaded = simbroker.SimBroker(root / "t1")               # simulate process restart
    assert reloaded.s["pending"]["side"] == "buy"             # pending order survived


def test_retry_recovers_then_fails():
    calls = {"n": 0}
    def flaky(days):
        calls["n"] += 1
        if calls["n"] < 3:
            raise TimeoutError("api timeout")
        return crossed_df()
    df = bot.bars(10, source=flaky)
    assert len(df) > 0 and calls["n"] == 3
    with pytest.raises(RuntimeError):
        bot.bars(10, source=lambda d: (_ for _ in ()).throw(TimeoutError("down")))


def test_invalid_and_missing_data():
    with pytest.raises(RuntimeError, match="no bars"):
        bot.bars(10, source=lambda d: pd.DataFrame())
    with pytest.raises(RuntimeError, match="not enough history"):
        bot.bars(10, source=lambda d: mk([1.0, 2.0]))


def test_multi_strategy_isolation(tmp_path):
    raw = raw_df()
    i = buy_signal_raw_index()
    bot.sim(strat(id="a"), source=lambda d: raw.iloc[: i + 1], sim_root=tmp_path)
    bot.sim(strat(id="a"), source=lambda d: raw.iloc[: i + 2], sim_root=tmp_path)  # fills
    bot.sim(strat(id="b", cash=5000), source=lambda d: raw.iloc[:10], sim_root=tmp_path)
    a = json.loads((tmp_path / "a/state.json").read_text())
    b = json.loads((tmp_path / "b/state.json").read_text())
    assert a["positions"]["FAKE"]["qty"] == 1 and b["positions"] == {}
    assert b["cash"] == 5000 and a["cash"] < 10_000


def test_risk_gate_blocks_oversize_order(tmp_path):
    raw = raw_df()
    i = buy_signal_raw_index()
    s = strat(qty=100)  # ~$14k order vs max_order_usd=2000 and max_position_pct=25
    bot.sim(s, source=lambda d: raw.iloc[: i + 1], sim_root=tmp_path)
    st = bot.sim(s, source=lambda d: raw.iloc[: i + 2], sim_root=tmp_path)
    assert st["positions"] == {} and st["cash"] == 10_000     # nothing filled
    last = json.loads((tmp_path / "t1/orders.jsonl").read_text().strip().splitlines()[-1])
    assert last["status"] == "blocked" and "risk_reasons" in last


# ------------------------------------------------------- verification (M3.5)

def test_risk_gate_missing_script(monkeypatch, tmp_path):
    monkeypatch.setattr(simbroker, "CHECK_PY", None)
    v, _ = simbroker.risk_gate({"symbol": "X", "side": "buy", "qty": 1,
                                "type": "market", "time_in_force": "day"},
                               tmp_path, 100.0, {"cash": 1000, "positions": []}, {"orders": []})
    assert v == "BLOCK"


def test_risk_gate_garbage_output(monkeypatch, tmp_path):
    import subprocess
    monkeypatch.setattr(subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, "not json", ""))
    v, reasons = simbroker.risk_gate({"symbol": "X", "side": "buy", "qty": 1,
                                      "type": "market", "time_in_force": "day"},
                                     tmp_path, 100.0, {"cash": 1000, "positions": []}, {"orders": []})
    assert v == "BLOCK" and "unparseable" in reasons[0]


def test_risk_gate_timeout(monkeypatch, tmp_path):
    import subprocess
    def boom(*a, **k):
        raise subprocess.TimeoutExpired("check.py", 30)
    monkeypatch.setattr(subprocess, "run", boom)
    v, reasons = simbroker.risk_gate({"symbol": "X", "side": "buy", "qty": 1,
                                      "type": "market", "time_in_force": "day"},
                                     tmp_path, 100.0, {"cash": 1000, "positions": []}, {"orders": []})
    assert v == "BLOCK" and "timed out" in reasons[0]


def test_corrupt_state_recovers(tmp_path):
    d = tmp_path / "x"
    d.mkdir()
    (d / "state.json").write_text("{not json")
    br = simbroker.SimBroker(d, 7000)
    assert br.s["needs_recovery"] is True                     # halt, don't silently restart
    assert br.s["cash"] == 7000 and br.s["positions"] == {}
    assert (d / "state.corrupt").exists()                     # bad file preserved
    assert "quarantined" in (d / "recovery.log").read_text()  # event recorded
    br.close()


def test_needs_recovery_blocks_sim_until_recover(monkeypatch, tmp_path):
    raw = raw_df()
    d = tmp_path / "t1"
    d.mkdir()
    (d / "state.json").write_text("{corrupt")
    with pytest.raises(RuntimeError, match="recover"):
        bot.sim(strat(), source=lambda x: raw, sim_root=tmp_path)
    monkeypatch.setattr(bot, "SIM", tmp_path)
    bot.recover("t1")                                         # explicit human decision
    st = json.loads((d / "state.json").read_text())
    assert "needs_recovery" not in st
    bot.sim(strat(), source=lambda x: raw.iloc[:15], sim_root=tmp_path)  # runs again


def test_lock_blocks_concurrent_run(tmp_path):
    a = simbroker.SimBroker(tmp_path / "x", 1000)
    with pytest.raises(RuntimeError, match="locked"):
        simbroker.SimBroker(tmp_path / "x")
    a.close()
    b = simbroker.SimBroker(tmp_path / "x")                   # released after close
    b.close()


def test_paused_strategy_skips(tmp_path):
    d = tmp_path / "p"
    br = simbroker.SimBroker(d, 1000)
    br.s["paused"] = True
    br.save()
    br.close()
    s = strat(id="p")
    st = bot.sim(s, source=lambda x: (_ for _ in ()).throw(AssertionError("fetched anyway")),
                 sim_root=tmp_path)
    assert st["paused"] is True                               # skipped before fetching


def test_stale_weekend_gap_still_fills(tmp_path):
    # Fri signal -> Mon next bar is a 3-day gap: within the 4-day bound, fills
    raw, i = raw_df(), buy_signal_raw_index()
    s, root = strat(), tmp_path
    bot.sim(s, source=lambda d: raw.iloc[: i + 1], sim_root=root)
    gap = pd.concat([raw.iloc[: i + 1],
                     pd.DataFrame({"open": [130.0], "close": [130.0]},
                                  index=[raw.index[i] + pd.Timedelta(days=3)])])
    st = bot.sim(s, source=lambda d: gap, sim_root=root)
    assert st["positions"]["FAKE"]["qty"] == 1                # filled at the +3d open


def test_stray_tmp_file_ignored(tmp_path):
    d = tmp_path / "x"
    d.mkdir()
    (d / "state.json").write_text(json.dumps({"cash": 5, "positions": {}, "equity": []}))
    (d / "state.tmp").write_text("half-written garbage")       # crash mid-save leftover
    assert simbroker.SimBroker(d).s["cash"] == 5               # real state untouched


def test_stale_pending_expires(tmp_path):
    raw = raw_df()
    i = buy_signal_raw_index()
    s, root = strat(), tmp_path
    bot.sim(s, source=lambda d: raw.iloc[: i + 1], sim_root=root)      # pending buy @ signal day
    gap = pd.concat([raw.iloc[: i + 1],
                     pd.DataFrame({"open": [130.0], "close": [130.0]},
                                  index=[raw.index[i] + pd.Timedelta(days=10)])])
    st = bot.sim(s, source=lambda d: gap, sim_root=root)               # next bar is 10 days later
    assert st["pending"] is None and st["positions"] == {}             # expired, not filled
    last = json.loads((root / "t1/orders.jsonl").read_text().strip().splitlines()[-1])
    assert "expired" in last["risk_reasons"][0]


def test_sim_never_touches_broker(monkeypatch, tmp_path):
    monkeypatch.setattr(bot, "trading_client",
                        lambda: (_ for _ in ()).throw(AssertionError("broker API called")))
    raw, i = raw_df(), buy_signal_raw_index()
    bot.sim(strat(), source=lambda d: raw.iloc[: i + 1], sim_root=tmp_path)
    bot.sim(strat(), source=lambda d: raw.iloc[: i + 2], sim_root=tmp_path)  # fill path too


def test_simbroker_has_no_network_imports():
    import inspect
    src = inspect.getsource(simbroker)
    for bad in ("import alpaca", "import requests", "import urllib", "import http"):
        assert bad not in src


def test_sell_fill_capped_at_position(tmp_path):
    br = simbroker.SimBroker(tmp_path / "x", 10_000)
    br.fill("buy", "FAKE", 2, 100.0, "2025-01-01")
    rec = br.fill("sell", "FAKE", 5, 110.0, "2025-01-02")     # ask to sell more than held
    assert rec["qty"] == 2 and rec["status"] == "filled"
    assert br.s["positions"] == {} and br.s["cash"] == 10_000 + 20.0


def test_dashboard_writes_html(tmp_path):
    import dashboard
    raw = raw_df()
    i = buy_signal_raw_index()
    bot.sim(strat(id="a"), source=lambda d: raw.iloc[: i + 1], sim_root=tmp_path)
    bot.sim(strat(id="a"), source=lambda d: raw.iloc[: i + 2], sim_root=tmp_path)
    dashboard.generate(out=str(tmp_path / "dash.html"), sim_dir=tmp_path)
    html = (tmp_path / "dash.html").read_text()
    assert "<h2>a" in html and "equity" in html and "<svg" in html


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))


# ---------------------------------------------------------------- instruments

def test_instrument_registry():
    insts, providers = bot.load_instruments()
    by_id = {i["id"]: i for i in insts}
    assert by_id["eurusd"]["provider_symbol"] == "EURUSD=X"
    assert by_id["xauusd"]["provider_symbol"] == "GC=F"      # futures proxy, documented
    assert by_id["xagusd"]["provider_symbol"] == "SI=F"
    assert by_id["usdjpy"]["precision"] == 3
    assert by_id["eurusd"]["precision"] == 5
    assert by_id["xageur"]["active"] is False                # unsupported, not fabricated
    assert set(providers) == {"alpaca", "yahoo"}


def test_instrument_of_fallback():
    assert bot.instrument_of("eurusd")["provider"] == "yahoo"
    assert bot.instrument_of({"instrument": "xauusd"})["symbol"] == "XAUUSD"
    assert bot.instrument_of({"symbol": "EURUSD"})["id"] == "eurusd"
    fb = bot.instrument_of("TSLA")                           # unregistered -> alpaca stock
    assert fb["provider"] == "alpaca" and fb["category"] == "stock" and fb["precision"] == 2


def test_yahoo_normalization():
    raw = pd.DataFrame({("Close", "EURUSD=X"): [1.10, 1.11], ("Open", "EURUSD=X"): [1.09, 1.10],
                        ("High", "EURUSD=X"): [1.11, 1.12], ("Low", "EURUSD=X"): [1.08, 1.09],
                        ("Volume", "EURUSD=X"): [0, 0]},
                       index=pd.date_range("2025-01-01", periods=2))
    df = bot._yahoo_normalize(raw)
    assert list(df.columns) == ["open", "high", "low", "close", "volume"]
    assert df["close"].tolist() == [1.10, 1.11] and str(df.index.tz) == "UTC"


def test_provider_dispatch_errors():
    with pytest.raises(RuntimeError, match="unsupported"):
        bot._provider_bars(10, bot.instrument_of("xageur"))
    with pytest.raises(RuntimeError, match="interval"):
        bot._provider_bars(10, bot.instrument_of("eurusd"), interval="7m")   # not a real interval
    with pytest.raises(RuntimeError, match="interval"):
        bot._provider_bars(10, bot.instrument_of("aapl"), interval="1h")     # alpaca: daily only


def test_risk_gate_forex_ticker_waiver(tmp_path):
    """check.py's US-ticker rule would block EURUSD; the forex waiver clears only that."""
    order = {"symbol": "EURUSD", "side": "buy", "qty": 1000,
             "type": "market", "time_in_force": "day"}
    pf = {"cash": 10000, "positions": []}
    (tmp_path / "s").mkdir(); (tmp_path / "f").mkdir()
    v1, r1 = simbroker.risk_gate(order, tmp_path / "s", 1.10, pf, {"orders": []},
                                 category="stock")
    assert v1 != "PASS" and any("US stock or ETF" in x for x in r1)
    v2, r2 = simbroker.risk_gate(order, tmp_path / "f", 1.10, pf, {"orders": []},
                                 category="forex")
    assert v2 == "PASS"
    assert any("waived for forex" in x for x in r2)           # waiver is auditable
    rec = json.loads((tmp_path / "f" / "risk.jsonl").read_text().splitlines()[-1])
    assert rec["category"] == "forex"


def test_sim_forex_fill(tmp_path):
    """EURUSD sim step: fill includes half-spread, price at instrument precision."""
    raw = mk([1.10] * 10 + [1.10 + 0.001 * i for i in range(1, 21)]
             + [1.13 - 0.0015 * j for j in range(1, 31)])
    s = strat(instrument="eurusd", qty=1000, spread_bps=10, slippage_bps=0)
    sig = bot.mas(raw, fast=3, slow=8)
    dd = sig["ma_fast"] - sig["ma_slow"]
    i = next(x for x in range(1, len(dd)) if bot.signal(dd.iloc[x - 1], dd.iloc[x]) == "buy") + 7
    bot.sim(s, source=lambda d: raw.iloc[: i + 1], sim_root=tmp_path)
    st = bot.sim(s, source=lambda d: raw.iloc[: i + 2], sim_root=tmp_path)
    assert st["positions"]["EURUSD"]["qty"] == 1000
    rec = json.loads((tmp_path / "t1" / "orders.jsonl").read_text().strip())
    # half-spread of 10bps = 5bps charged on the buy side, price at 5 decimals
    assert rec["price"] == round(raw["open"].iloc[i + 1] * 1.0005, 5)
    assert rec["status"] == "filled"
    assert st["prices"]["EURUSD"] == round(float(raw["close"].iloc[i + 1]), 5)


def test_simulate_spread_costs_money():
    df = crossed_df()
    tight = bot.simulate(df, 10_000)
    wide = bot.simulate(df, 10_000, spread_bps=200)
    assert wide["final"] < tight["final"]


def test_run_backtest_instrument(monkeypatch, tmp_path):
    monkeypatch.setattr(bot, "_provider_bars", lambda d, inst: raw_df())
    monkeypatch.setattr(bot, "RUNS", tmp_path)
    rec, _ = bot.run_backtest({"instrument": "eurusd", "fast": 3, "slow": 8,
                               "backtest_days": 60, "starting_cash": 5000,
                               "spread_bps": None, "slippage_bps": 0, "commission": 0})
    assert rec["config"]["instrument"] == "eurusd" and rec["config"]["category"] == "forex"
    assert rec["config"]["spread_bps"] == 1.5                 # registry default used
