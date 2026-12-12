# /// script
# requires-python = ">=3.10"
# dependencies = ["alpaca-py", "fastapi", "httpx", "pytest", "pandas", "numpy"]
# ///
"""Trade-lifecycle tests: entries, SL/TP/trailing/max-hold exits, shorts,
quote-currency P&L, dedupe and restart recovery. All synthetic, no network."""
import json

import pandas as pd
import pytest
from fastapi.testclient import TestClient

import bot
import server
import simbroker

client = TestClient(server.app)


def strat(id="t1", **kw):
    return {"id": id, "symbol": "FAKE", "fast": 3, "slow": 8, "qty": 10,
            "cash": 10_000, "commission": 0, "slippage_bps": 0, **kw}


def mkdf(bars, start="2025-01-01"):
    """bars = [(open, high, low, close), ...]; a leading base bar is prepended so
    the signal read at iloc[-2] always exists; flat MAs -> HOLD every bar."""
    bars = [(100, 100, 100, 100)] + list(bars)
    idx = pd.date_range(start, periods=len(bars), freq="D", tz="UTC")
    df = pd.DataFrame([[float(x) for x in b] for b in bars],
                      columns=["open", "high", "low", "close"], index=idx)
    df["ma_fast"] = df["ma_slow"] = 1.0
    return df


INST = bot.instrument_of("FAKE")          # synthetic USD-quoted stock, precision 2


def step(s, br, bars):
    df = mkdf(bars)
    bot._sim_step(s, br, df, df.index[-1], INST)


def open_long(br, s, qty=10, price=100.0, date="2025-01-01", **kw):
    return br.fill("buy", s["symbol"], qty, price, date, **kw)


def orders(br):
    return [json.loads(x) for x in br.orders_file.read_text().splitlines() if x.strip()]


# ------------------------------------------------------------ broker accounting

def test_long_open_close_pnl(tmp_path):
    br = simbroker.SimBroker(tmp_path / "x", 10_000)
    open_long(br, strat(), sl=95.0, tp=110.0)
    p = br.s["positions"]["FAKE"]
    assert (p["qty"], p["side"], p["entry_price"]) == (10, "long", 100.0)
    assert (p["sl"], p["tp"], p["entry_date"]) == (95.0, 110.0, "2025-01-01")
    assert br.s["cash"] == 9_000
    rec = br.fill("sell", "FAKE", 10, 110.0, "2025-01-05")
    assert rec["status"] == "filled" and rec["pnl"] == 100.0
    assert br.s["cash"] == 10_100 and "FAKE" not in br.s["positions"]


def test_short_open_cover_pnl(tmp_path):
    br = simbroker.SimBroker(tmp_path / "x", 10_000)
    rec = br.fill("sell", "FAKE", 10, 100.0, "2025-01-01", short_ok=True)
    assert rec["status"] == "filled"
    p = br.s["positions"]["FAKE"]
    assert (p["qty"], p["side"]) == (-10, "short")
    assert br.s["cash"] == 11_000                       # proceeds credited
    rec = br.fill("buy", "FAKE", 10, 90.0, "2025-01-05")
    assert rec["pnl"] == 100.0 and br.s["cash"] == 10_100
    assert "FAKE" not in br.s["positions"]


def test_short_blocked_without_short_ok(tmp_path):
    br = simbroker.SimBroker(tmp_path / "x", 10_000)
    rec = br.fill("sell", "FAKE", 10, 100.0, "2025-01-01")
    assert rec["status"] == "rejected: no position"
    assert br.s["positions"] == {} and br.s["cash"] == 10_000


def test_sell_beyond_position_capped_not_shorted(tmp_path):
    br = simbroker.SimBroker(tmp_path / "x", 10_000)
    open_long(br, strat())
    rec = br.fill("sell", "FAKE", 25, 110.0, "2025-01-02")   # sell 25, hold 10
    assert rec["status"] == "filled" and rec["qty"] == 10
    assert "FAKE" not in br.s["positions"]                  # no short opened


def test_quote_currency_pnl_converted(tmp_path):
    """EURJPY-style: quote JPY, USDJPY=150 -> q2u = 1/150. 10 units @150 costs
    ¥1500 = $10; closing @160 earns ¥100 = $0.67 USD, not $100."""
    br = simbroker.SimBroker(tmp_path / "x", 10_000)
    br.fill("buy", "EURJPY", 10, 150.0, "2025-01-01", q2u=1 / 150)
    assert br.s["cash"] == pytest.approx(10_000 - 10)
    rec = br.fill("sell", "EURJPY", 10, 160.0, "2025-01-05", q2u=1 / 150)
    assert rec["pnl"] == pytest.approx((160 - 150) * 10 / 150, abs=0.01)
    assert br.s["cash"] == pytest.approx(10_000 + (160 - 150) * 10 / 150)


def test_quote_usd_usd_quote_is_one():
    assert bot._quote_usd({"quote": "USD"}) == 1.0          # never fetches


def test_quote_usd_non_usd_uses_registry(monkeypatch):
    fake = pd.DataFrame({"close": [150.0]}, index=pd.date_range("2025-01-01", periods=1))
    monkeypatch.setattr(bot, "fetch_bars", lambda *a, **k: fake)
    assert bot._quote_usd({"quote": "JPY"}) == pytest.approx(1 / 150)      # USDJPY
    assert bot._quote_usd({"quote": "GBP"}) == pytest.approx(150)          # GBPUSD direct


# ------------------------------------------------------------- engine exits

def seeded_buy(br, s, qty=None, signal_date="2025-01-01"):
    br.s["pending"] = {"id": "p1", "side": "buy", "qty": qty or s["qty"],
                       "signal_date": signal_date, "reason": "signal"}


def test_entry_fills_next_open_with_levels(tmp_path):
    s = strat(stop_loss_pct=5.0, take_profit_pct=10.0)
    br = simbroker.SimBroker(tmp_path / "t1", s["cash"])
    seeded_buy(br, s)
    step(s, br, [(100, 101, 99, 100)])
    p = br.s["positions"]["FAKE"]
    assert p["qty"] == 10 and p["side"] == "long"
    assert p["entry_price"] == 100.0 and p["sl"] == 95.0 and p["tp"] == 110.0


def test_stop_loss_fills_intrabar_at_stop(tmp_path):
    s = strat(stop_loss_pct=5.0)
    br = simbroker.SimBroker(tmp_path / "t1", s["cash"])
    seeded_buy(br, s)
    step(s, br, [(100, 101, 99, 100)])
    step(s, br, [(100, 101, 99, 100), (99, 100, 94, 96)])     # low pierces 95
    assert "FAKE" not in br.s["positions"]
    o = orders(br)[-1]
    assert o["reason"] == "stop_loss" and o["price"] == 95.0 and o["pnl"] == -50.0


def test_take_profit_fills_intrabar_at_target(tmp_path):
    s = strat(take_profit_pct=10.0)
    br = simbroker.SimBroker(tmp_path / "t1", s["cash"])
    seeded_buy(br, s)
    step(s, br, [(100, 101, 99, 100)])
    step(s, br, [(100, 101, 99, 100), (105, 112, 104, 111)])  # high hits 110
    o = orders(br)[-1]
    assert o["reason"] == "take_profit" and o["price"] == 110.0 and o["pnl"] == 100.0


def test_stop_beats_target_on_same_bar(tmp_path):
    s = strat(stop_loss_pct=5.0, take_profit_pct=10.0)
    br = simbroker.SimBroker(tmp_path / "t1", s["cash"])
    seeded_buy(br, s)
    step(s, br, [(100, 101, 99, 100)])
    step(s, br, [(100, 101, 99, 100), (99, 112, 94, 100)])    # both levels hit
    assert orders(br)[-1]["reason"] == "stop_loss"


def test_trailing_stop_queues_next_open_exit(tmp_path):
    s = strat(trailing_pct=5.0)
    br = simbroker.SimBroker(tmp_path / "t1", s["cash"])
    seeded_buy(br, s)
    step(s, br, [(100, 101, 99, 100)])
    step(s, br, [(100, 101, 99, 100), (110, 111, 109, 110)])  # peak 110, trail 104.5
    assert br.s["pending"] is None
    step(s, br, [(100, 101, 99, 100), (110, 111, 109, 110), (105, 106, 103, 104)])
    p = br.s["pending"]
    assert p["reason"] == "trailing_stop" and p["side"] == "sell" and p["qty"] == 10
    step(s, br, [(100, 101, 99, 100), (110, 111, 109, 110), (105, 106, 103, 104),
                 (103, 104, 102, 103)])
    o = orders(br)[-1]
    assert o["reason"] == "trailing_stop" and o["price"] == 103.0
    assert "FAKE" not in br.s["positions"]


def test_max_holding_days_exit(tmp_path):
    s = strat(max_holding_days=2)
    br = simbroker.SimBroker(tmp_path / "t1", s["cash"])
    seeded_buy(br, s)
    step(s, br, [(100, 101, 99, 100)])                        # entry 01-01+1d
    bars = [(100, 101, 99, 100), (100, 101, 99, 100), (100, 101, 99, 100)]
    step(s, br, bars[:2])                                     # held 1 day
    assert br.s["pending"] is None
    step(s, br, bars)                                         # held 2 days -> queue
    assert br.s["pending"]["reason"] == "max_holding"


def test_exit_idempotent_same_bar_recheck(tmp_path):
    """Reprocessing the same bar (dedupe by last_bar) never double-closes."""
    s = strat(stop_loss_pct=5.0)
    br = simbroker.SimBroker(tmp_path / "t1", s["cash"])
    seeded_buy(br, s)
    step(s, br, [(100, 101, 99, 100)])
    bars = [(100, 101, 99, 100), (99, 100, 94, 96)]
    step(s, br, bars)
    step(s, br, bars)                                         # same bar again
    assert len(orders(br)) == 2                               # entry + one exit only


def test_queued_exit_dropped_after_manual_close(tmp_path):
    """Audit fix: a trailing exit queued before a manual close must not fire
    into a flat book — and with short enabled must not open a reversal."""
    s = strat(trailing_pct=5.0, short=True)
    br = simbroker.SimBroker(tmp_path / "t1", s["cash"])
    seeded_buy(br, s)
    step(s, br, [(100, 101, 99, 100)])
    bars = [(100, 101, 99, 100), (110, 111, 109, 110), (105, 106, 103, 104)]
    step(s, br, bars[:2])
    step(s, br, bars)                                         # trailing queued
    br.fill("sell", "FAKE", 10, 104.0, "2025-01-05", reason="manual_close")
    assert "FAKE" not in br.s["positions"]
    step(s, br, bars + [(103, 104, 102, 103)])                # stale exit bar
    assert "FAKE" not in br.s["positions"]                    # no reversal short
    assert len(orders(br)) == 2                               # entry + manual close


def test_queued_exit_capped_at_remaining_position(tmp_path):
    """A queued exit larger than the current position caps at what remains —
    with short enabled the excess must not flip the book."""
    s = strat(short=True)
    br = simbroker.SimBroker(tmp_path / "t1", s["cash"])
    br.fill("buy", "FAKE", 10, 100.0, "2025-01-01")
    br.fill("sell", "FAKE", 4, 105.0, "2025-01-03")           # partial: 6 left
    br.s["pending"] = {"id": "x1", "side": "sell", "qty": 10,
                       "signal_date": "2025-01-04", "reason": "trailing_stop"}
    df = mkdf([(104, 105, 103, 104)], start="2025-01-04")
    bot._sim_step(s, br, df, df.index[-1], INST)
    o = orders(br)[-1]
    assert o["qty"] == 6 and o["reason"] == "trailing_stop"
    assert br.s["positions"] == {}                            # not -4 short


def test_signal_does_not_overwrite_queued_exit(tmp_path):
    """A crossover firing while an exit is queued must not replace it."""
    s = strat(trailing_pct=5.0)
    br = simbroker.SimBroker(tmp_path / "t1", s["cash"])
    seeded_buy(br, s)
    step(s, br, [(100, 101, 99, 100)])
    bars = [(100, 101, 99, 100), (110, 111, 109, 110), (105, 106, 103, 104)]
    step(s, br, bars[:2])
    step(s, br, bars)                                         # queues trailing exit
    df = mkdf(bars)
    df.loc[df.index[-1], "ma_fast"] = 0.5                     # force a SELL crossover
    bot._sim_step(s, br, df, df.index[-1], INST)
    assert br.s["pending"]["reason"] == "trailing_stop"       # still the exit


def test_spread_and_slippage_on_entry(tmp_path):
    """Half-spread + slippage is charged on top of the open: buy pays more,
    and the recorded fill price carries it."""
    s = strat(slippage_bps=10, spread_bps=10)                 # 15bps total per side
    br = simbroker.SimBroker(tmp_path / "t1", s["cash"])
    seeded_buy(br, s)
    step(s, br, [(100, 101, 99, 100)])
    o = orders(br)[-1]
    assert o["price"] == pytest.approx(100 * 1.0015)          # 15bps on the open
    assert br.s["cash"] == pytest.approx(10_000 - 10 * 100 * 1.0015)


def test_commission_reduces_realized_pnl(tmp_path):
    br = simbroker.SimBroker(tmp_path / "x", 10_000)
    br.fill("buy", "FAKE", 10, 100.0, "2025-01-01", commission=1.0)
    rec = br.fill("sell", "FAKE", 10, 110.0, "2025-01-02", commission=1.0)
    assert rec["pnl"] == 99.0                                 # gross 100 - exit fee


# ------------------------------------------------------------- persistence

def test_position_metadata_survives_restart(tmp_path):
    s = strat(stop_loss_pct=5.0)
    br = simbroker.SimBroker(tmp_path / "t1", s["cash"])
    seeded_buy(br, s)
    step(s, br, [(100, 101, 99, 100)])
    br.close()
    br2 = simbroker.SimBroker(tmp_path / "t1")                # process restart
    p = br2.s["positions"]["FAKE"]
    assert (p["side"], p["sl"], p["entry_date"]) == ("long", 95.0, "2025-01-02")
    br2.close()


def test_pending_exit_survives_restart(tmp_path):
    s = strat(trailing_pct=5.0)
    br = simbroker.SimBroker(tmp_path / "t1", s["cash"])
    seeded_buy(br, s)
    step(s, br, [(100, 101, 99, 100)])
    bars = [(100, 101, 99, 100), (110, 111, 109, 110), (105, 106, 103, 104)]
    step(s, br, bars[:2])
    step(s, br, bars)
    br.close()
    br2 = simbroker.SimBroker(tmp_path / "t1")
    step(s, br2, bars + [(103, 104, 102, 103)])               # fill next open
    assert orders(br2)[-1]["reason"] == "trailing_stop"
    br2.close()


def test_multiple_strategy_isolation(tmp_path):
    s1, s2 = strat("t1"), strat("t2", cash=5_000)
    b1 = simbroker.SimBroker(tmp_path / "t1", s1["cash"])
    b2 = simbroker.SimBroker(tmp_path / "t2", s2["cash"])
    open_long(b1, s1, qty=5)
    b2.fill("sell", "FAKE", 4, 100.0, "2025-01-01", short_ok=True)
    assert b1.s["positions"]["FAKE"]["qty"] == 5
    assert b2.s["positions"]["FAKE"]["qty"] == -4
    assert b1.s["cash"] == 9_500 and b2.s["cash"] == 5_400


# ------------------------------------------------------------- API surface

@pytest.fixture
def cfg_sandbox(tmp_path, monkeypatch):
    cfg = {"symbol": "AAPL", "fast": 20, "slow": 50, "qty": 1, "starting_cash": 10000,
           "slippage_bps": 5, "commission": 0,
           "strategies": [{"id": "fake-3-8", "symbol": "FAKE", "fast": 3, "slow": 8,
                           "qty": 1, "cash": 1000, "slippage_bps": 5, "commission": 0}]}
    f = tmp_path / "config.json"
    f.write_text(json.dumps(cfg))
    monkeypatch.setattr(bot, "CFG_FILE", f)
    monkeypatch.setattr(bot, "CFG", cfg)
    sim_dir = tmp_path / "sim"
    monkeypatch.setattr(bot, "SIM", sim_dir)
    monkeypatch.setattr(server, "SIM", sim_dir)
    return cfg


def test_manual_close_endpoint(cfg_sandbox):
    sid = "fake-3-8"
    br = simbroker.SimBroker(server.SIM / sid, 1000)
    br.fill("buy", "FAKE", 5, 100.0, "2025-01-01")
    br.s["prices"] = {"FAKE": 108.0}
    br.save()
    br.close()
    r = client.post(f"/api/strategies/{sid}/close")
    assert r.status_code == 200
    o = r.json()["closed"]
    assert o["reason"] == "manual_close" and o["pnl"] == 40.0
    r2 = client.post(f"/api/strategies/{sid}/close")          # no second close
    assert r2.status_code == 409


def test_account_positions_carry_lifecycle_fields(cfg_sandbox):
    sid = "fake-3-8"
    br = simbroker.SimBroker(server.SIM / sid, 1000)
    br.fill("buy", "FAKE", 5, 100.0, "2025-01-01", sl=95.0, tp=110.0)
    br.save()
    br.close()
    p = client.get("/api/account").json()["positions"][0]
    assert p["side"] == "long" and p["sl"] == 95.0 and p["tp"] == 110.0
    assert p["entry_price"] == 100.0 and p["held_days"] is not None


def test_create_strategy_accepts_exit_params(cfg_sandbox):
    r = client.post("/api/strategies", json={
        "symbol": "FAKEX", "fast": 5, "slow": 12, "qty": 1, "cash": 1000,
        "stop_loss_pct": 3, "take_profit_pct": 8, "trailing_pct": 2,
        "max_holding_days": 30, "short": True})
    assert r.status_code == 200
    saved = json.loads(bot.CFG_FILE.read_text())
    s = next(x for x in saved["strategies"] if x["id"] == "fakex-5-12")
    assert s["stop_loss_pct"] == 3 and s["short"] is True and s["max_holding_days"] == 30


def test_analytics_avg_holding_and_by_symbol(cfg_sandbox):
    sid = "fake-3-8"
    d = server.SIM / sid
    d.mkdir(parents=True, exist_ok=True)
    (d / "orders.jsonl").write_text(json.dumps(
        {"id": "a", "date": "2025-01-01", "side": "buy", "symbol": "FAKE",
         "qty": 1, "price": 100, "status": "filled"}) + "\n" + json.dumps(
        {"id": "b", "date": "2025-01-05", "side": "sell", "symbol": "FAKE",
         "qty": 1, "price": 110, "status": "filled", "pnl": 10}) + "\n")
    (d / "state.json").write_text(json.dumps({"cash": 1010, "equity": [
        {"date": "2025-01-01", "equity": 1000}, {"date": "2025-01-05", "equity": 1010}]}))
    a = client.get("/api/analytics").json()
    m = a["portfolio"]["metrics"]
    assert m["avg_holding_days"] == 4 and m["net_pnl"] == 10
    b = next(x for x in a["by_symbol"] if x["symbol"] == "FAKE")
    assert b["wins"] == 1 and b["pnl"] == 10
