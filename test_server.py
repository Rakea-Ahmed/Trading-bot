# /// script
# requires-python = ">=3.10"
# dependencies = ["fastapi", "uvicorn", "alpaca-py", "httpx", "pytest"]
# ///
import json

import pytest
from fastapi.testclient import TestClient

import bot
import server
import simbroker

client = TestClient(server.app)

NEW = {"symbol": "TEST", "fast": 3, "slow": 8, "qty": 1, "cash": 5000}


@pytest.fixture
def cfg_sandbox(tmp_path, monkeypatch):
    """Redirect config.json writes + sim dir so tests never touch real state."""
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


def test_overview(cfg_sandbox):
    r = client.get("/api/overview")
    assert r.status_code == 200
    o = r.json()
    assert o["count"] == 1 and o["strategies"][0]["id"] == "fake-3-8"


def test_create_strategy_validates_and_persists(cfg_sandbox):
    bad = client.post("/api/strategies", json={**NEW, "fast": 10, "slow": 5})
    assert bad.status_code == 422                       # fast >= slow rejected
    dup = client.post("/api/strategies",
                      json={"symbol": "FAKE", "fast": 3, "slow": 8, "qty": 1, "cash": 1})
    assert dup.status_code == 409                       # id already exists
    r = client.post("/api/strategies", json={**NEW, "fast": 5, "slow": 12})
    assert r.status_code == 200 and r.json()["created"] == "test-5-12"
    saved = json.loads(bot.CFG_FILE.read_text())
    assert any(s["id"] == "test-5-12" for s in saved["strategies"])


def test_pause_resume_persists(cfg_sandbox):
    sid = "fake-3-8"
    assert client.post(f"/api/strategies/{sid}/pause").json()["paused"] is True
    st = json.loads((server.SIM / sid / "state.json").read_text())
    assert st["paused"] is True
    assert client.post(f"/api/strategies/{sid}/resume").json()["paused"] is False


def test_unknown_strategy_404(cfg_sandbox):
    assert client.post("/api/strategies/nope/pause").status_code == 404
    assert client.get("/api/strategies/nope").status_code == 404


def test_run_step_offline(cfg_sandbox, monkeypatch):
    raw = __import__("test_bot").raw_df()
    monkeypatch.setattr(bot, "_alpaca_bars", lambda days, symbol: raw)
    r = client.post("/api/strategies/fake-3-8/run")
    assert r.status_code == 200
    assert r.json()["state"]["cash"] == 1000            # sim ran, no broker contact


def test_orders_risk_monitoring_endpoints(cfg_sandbox):
    d = server.SIM / "fake-3-8"
    d.mkdir(parents=True, exist_ok=True)
    (d / "orders.jsonl").write_text(
        json.dumps({"side": "buy", "qty": 1, "price": 10, "date": "2025-01-01",
                    "status": "blocked", "reasons": ["oversize"]}) + "\n")
    assert client.get("/api/orders").json()[0]["strategy"] == "fake-3-8"
    assert client.get("/api/risk").json()["rejected"][0]["status"] == "blocked"
    m = client.get("/api/monitoring").json()
    assert {"log_tail", "runs", "health", "api", "provider", "recovery"} <= m.keys()


def test_orders_merges_pending(cfg_sandbox):
    d = server.SIM / "fake-3-8"
    d.mkdir(parents=True, exist_ok=True)
    (d / "state.json").write_text(json.dumps(
        {"cash": 1000, "positions": {}, "last_bar": "2025-01-10", "equity": [],
         "pending": {"id": "p9", "side": "buy", "signal_date": "2025-01-10"}}))
    o = client.get("/api/orders").json()
    assert o[0]["status"] == "pending" and o[0]["id"] == "p9" and o[0]["strategy"] == "fake-3-8"


def test_edit_and_delete_strategy(cfg_sandbox):
    sid = "fake-3-8"
    assert client.patch(f"/api/strategies/{sid}", json={"fast": 5}).status_code == 200
    entry = next(s for s in bot.CFG["strategies"] if s["id"] == sid)
    assert entry["fast"] == 5 and entry["slow"] == 8
    assert client.patch(f"/api/strategies/{sid}", json={"fast": 9}).status_code == 422
    d = server.SIM / sid
    d.mkdir(parents=True, exist_ok=True)
    (d / "state.json").write_text(json.dumps({"cash": 1}))
    r = client.delete(f"/api/strategies/{sid}")
    assert r.status_code == 200
    assert not any(s["id"] == sid for s in bot.CFG["strategies"])
    assert not d.exists() and list(server.SIM.glob(f"{sid}.deleted-*"))  # archived, not wiped


def test_backtest_run_offline(cfg_sandbox, monkeypatch, tmp_path):
    raw = __import__("test_bot").raw_df()
    monkeypatch.setattr(bot, "_alpaca_bars", lambda days, symbol: raw)
    monkeypatch.setattr(bot, "RUNS", tmp_path / "runs")
    r = client.post("/api/backtests", json={"symbol": "FAKE", "fast": 3, "slow": 8,
                                            "days": 60, "starting_cash": 5000})
    assert r.status_code == 200
    j = r.json()
    assert j["file"].startswith("backtest-") and j["crossover"]["return_pct"] is not None
    d = client.get(f"/api/backtests/{j['file']}")
    assert d.status_code == 200 and d.json()["crossover"]["trades"]
    assert client.get("/api/backtests").json()[0]["symbol"] == "FAKE"
    # backtest must not touch sim state
    assert not (server.SIM / "fake-3-8" / "state.json").exists()


def test_analytics_shape(cfg_sandbox):
    d = server.SIM / "fake-3-8"
    d.mkdir(parents=True, exist_ok=True)
    (d / "state.json").write_text(json.dumps({
        "cash": 9000, "positions": {}, "last_bar": "2025-01-02",
        "equity": [{"date": "2025-01-01", "equity": 1000},
                   {"date": "2025-01-02", "equity": 1100},
                   {"date": "2025-01-03", "equity": 900}]}))
    a = client.get("/api/analytics").json()
    m = a["strategies"][0]["metrics"]
    assert m["return_pct"] == -10.0 and m["max_drawdown_pct"] < 0
    assert a["portfolio"]["initial_capital"] == 1000


def test_account_reconciliation(cfg_sandbox):
    """equity = cash + positions MV; realized from fills, unrealized from marks — no double count."""
    d = server.SIM / "fake-3-8"
    d.mkdir(parents=True, exist_ok=True)
    (d / "state.json").write_text(json.dumps({
        "cash": 500.0, "last_bar": "2025-01-02",
        "positions": {"FAKE": {"qty": 10, "avg_cost": 40.0}},
        "prices": {"FAKE": 45.0}, "equity": []}))
    (d / "orders.jsonl").write_text(
        json.dumps({"id": "s1", "side": "sell", "qty": 5, "price": 48, "date": "2025-01-01",
                    "status": "filled", "pnl": 30.0}) + "\n")
    a = client.get("/api/account").json()
    st = a["strategies"][0]
    assert st["positions_value"] == 450.0                       # 10 * 45
    assert st["equity"] == 950.0 == st["cash"] + st["positions_value"]
    assert st["recon_ok"] is True
    assert st["unrealized"] == 50.0                             # (45-40)*10
    assert st["realized"] == 30.0                               # sell pnl only
    assert st["unrealized"] + st["realized"] != st["unrealized"]  # not double-counted
    assert a["positions"][0]["unrealized_pct"] == 12.5
    assert a["currency"] == "VIRTUAL USD"


def test_pause_all_and_ledger(cfg_sandbox):
    sid = "fake-3-8"
    simbroker.SimBroker(server.SIM / sid, 1000).close()         # init -> deposit event
    assert client.post("/api/pause-all").json()["paused"] == [sid]
    st = json.loads((server.SIM / sid / "state.json").read_text())
    assert st["paused"] is True
    a = client.get("/api/account").json()
    assert a["ledger"] and a["ledger"][0]["event"] == "init deposit"


def test_end_to_end_workflow(cfg_sandbox, monkeypatch, tmp_path):
    """create -> backtest -> run -> orders/risk -> pause/resume — the M5 flow."""
    raw = __import__("test_bot").raw_df()
    monkeypatch.setattr(bot, "_alpaca_bars", lambda days, symbol: raw)
    monkeypatch.setattr(bot, "RUNS", tmp_path / "runs")
    assert client.post("/api/strategies", json=NEW).status_code == 200
    bt = client.post("/api/backtests", json={"symbol": "TEST", "fast": 3, "slow": 8,
                                             "days": 60, "starting_cash": 5000})
    assert bt.status_code == 200
    assert client.post("/api/strategies/test-3-8/run").status_code == 200
    st = client.get("/api/strategies/test-3-8").json()
    assert st["state"]["last_bar"] is not None               # state persisted
    assert "return_pct" in st["metrics"]
    assert client.post("/api/strategies/test-3-8/pause").json()["paused"] is True
    assert client.post("/api/strategies/test-3-8/resume").json()["paused"] is False
    assert isinstance(client.get("/api/orders").json(), list)
    assert isinstance(client.get("/api/analytics").json()["strategies"], list)


def test_token_required_when_configured(cfg_sandbox, monkeypatch):
    monkeypatch.setenv("SIM_TOKEN", "sekret")
    assert client.post("/api/strategies", json=NEW).status_code == 401
    ok = client.post("/api/strategies", json={**NEW, "fast": 7, "slow": 15},
                     headers={"X-Sim-Token": "sekret"})
    assert ok.status_code == 200
    assert client.get("/api/overview").status_code == 200   # reads stay open


def test_instruments_endpoint(cfg_sandbox):
    j = client.get("/api/instruments").json()
    ids = {i["id"] for i in j["instruments"]}
    assert {"eurusd", "xauusd", "xagusd", "aapl", "spy"} <= ids
    assert set(j["providers"]) == {"alpaca", "yahoo"}
    fx = client.get("/api/instruments?category=forex").json()["instruments"]
    assert len(fx) == 10 and all(i["category"] == "forex" for i in fx)
    q = client.get("/api/instruments?q=gold").json()["instruments"]
    assert any(i["id"] == "xauusd" for i in q)


def test_create_forex_strategy(cfg_sandbox):
    r = client.post("/api/strategies", json={"instrument": "eurusd", "fast": 3,
                                             "slow": 8, "qty": 1000, "cash": 5000})
    assert r.status_code == 200 and r.json()["category"] == "forex"
    st = next(x for x in client.get("/api/strategies").json()
              if x["id"] == "eurusd-3-8")
    assert st["category"] == "forex" and st["instrument"] == "eurusd"
    assert st["symbol"] == "EURUSD"


def test_unsupported_instrument_rejected(cfg_sandbox):
    r = client.post("/api/strategies", json={"instrument": "xageur", "fast": 3,
                                             "slow": 8, "qty": 1, "cash": 1000})
    assert r.status_code == 422 and "unsupported" in r.json()["detail"]


def test_backtest_instrument_offline(cfg_sandbox, monkeypatch, tmp_path):
    raw = __import__("test_bot").raw_df()
    monkeypatch.setattr(bot, "_provider_bars", lambda d, inst: raw)
    monkeypatch.setattr(bot, "RUNS", tmp_path / "runs")
    r = client.post("/api/backtests", json={"instrument": "eurusd", "fast": 3, "slow": 8,
                                            "days": 60, "starting_cash": 5000,
                                            "spread_bps": 20})
    assert r.status_code == 200
    j = r.json()
    assert j["config"]["category"] == "forex" and j["config"]["spread_bps"] == 20
    assert client.get("/api/backtests").json()[0]["category"] == "forex"


def test_orders_carry_category(cfg_sandbox):
    d = server.SIM / "fake-3-8"
    d.mkdir(parents=True, exist_ok=True)
    (d / "orders.jsonl").write_text(json.dumps(
        {"id": "o1", "side": "buy", "qty": 1, "price": 10, "date": "2025-01-01",
         "status": "filled", "symbol": "FAKE"}) + "\n")
    o = next(x for x in client.get("/api/orders").json() if x["id"] == "o1")
    assert o["category"] == "stock"
