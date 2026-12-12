# /// script
# requires-python = ">=3.10"
# dependencies = ["fastapi", "uvicorn", "alpaca-py", "yfinance"]
# ///
"""Trading Bot Control Center — JSON API over the simulation engine.

Simulation-only: exposes no execution path. Mutating endpoints require
`X-Sim-Token` when the SIM_TOKEN env var is set. Binds to localhost by default.

    SIM_TOKEN=secret uv run server.py          # -> http://127.0.0.1:8000
    uv run server.py --docs                    # note: auto API docs at /docs
"""
import json
import os
import sys
import time
from pathlib import Path

import analysis
import bot
import simbroker
from datetime import date, datetime, timezone
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

ROOT = Path(__file__).parent
SIM = ROOT / "sim"
WEB = ROOT / "web" / "index.html"
STARTED = time.time()

app = FastAPI(title="Trading Bot Control Center",
              description="Simulation-only management API. No brokerage execution exists in this service.")


def auth(x_sim_token: str | None = Header(None)):
    tok = os.environ.get("SIM_TOKEN")
    if tok and x_sim_token != tok:
        raise HTTPException(401, "invalid or missing X-Sim-Token")


class NewStrategy(BaseModel):
    symbol: str | None = Field(None, pattern=r"^[A-Z]{1,6}$")
    instrument: str | None = Field(None, pattern=r"^[a-z]{2,8}$")
    fast: int = Field(gt=0, lt=200)
    slow: int = Field(gt=0, lt=400)
    qty: float = Field(gt=0, le=1_000_000)
    cash: float = Field(gt=0)
    stop_loss_pct: float | None = Field(None, gt=0, le=90)
    take_profit_pct: float | None = Field(None, gt=0, le=1000)
    trailing_pct: float | None = Field(None, gt=0, le=90)
    max_holding_days: int | None = Field(None, gt=0, le=10000)
    short: bool = False


class EditStrategy(BaseModel):
    symbol: str | None = Field(None, pattern=r"^[A-Z]{1,6}$")
    instrument: str | None = Field(None, pattern=r"^[a-z]{2,8}$")
    fast: int | None = Field(None, gt=0, lt=200)
    slow: int | None = Field(None, gt=0, lt=400)
    qty: float | None = Field(None, gt=0, le=1_000_000)
    cash: float | None = Field(None, gt=0)
    stop_loss_pct: float | None = Field(None, gt=0, le=90)
    take_profit_pct: float | None = Field(None, gt=0, le=1000)
    trailing_pct: float | None = Field(None, gt=0, le=90)
    max_holding_days: int | None = Field(None, gt=0, le=10000)
    short: bool | None = None


class BacktestReq(BaseModel):
    symbol: str | None = Field(None, pattern=r"^[A-Z]{1,6}$")
    instrument: str | None = Field(None, pattern=r"^[a-z]{2,8}$")
    interval: str = "1d"
    fast: int = Field(20, gt=0, lt=200)
    slow: int = Field(50, gt=0, lt=400)
    days: int = Field(730, gt=10, le=4000)
    start: str | None = None   # YYYY-MM-DD; overrides days backward reach
    end: str | None = None     # YYYY-MM-DD
    starting_cash: float = Field(10000, gt=0)
    commission: float = Field(0.0, ge=0)
    slippage_bps: float = Field(0.0, ge=0)
    spread_bps: float | None = Field(None, ge=0)


def _state(strategy_id):
    f = SIM / strategy_id / "state.json"
    if f.exists():
        try:
            return json.loads(f.read_text())
        except json.JSONDecodeError:
            return {"_error": "corrupt state.json"}
    return None


def _pending_orders():
    out = []
    for s in bot.load_strategies():
        st = _state(s["id"]) or {}
        if st.get("pending"):
            out.append({**st["pending"], "status": "pending", "symbol": s["symbol"],
                        "strategy": s["id"], "category": bot.instrument_of(s)["category"],
                        "date": st["pending"].get("signal_date")})
    return out


def _strategy_cat():
    """strategy id -> instrument category, for tagging order/history records."""
    return {s["id"]: bot.instrument_of(s)["category"] for s in bot.load_strategies()}


def _orders(strategy_id):
    f = SIM / strategy_id / "orders.jsonl"
    if not f.exists():
        return []
    cat = {s["id"]: s for s in bot.load_strategies()}
    inst_cat = (cat.get(strategy_id) and bot.instrument_of(cat[strategy_id])["category"]) or None
    out = []
    for l in f.read_text().splitlines():
        if not l.strip():
            continue
        o = json.loads(l) | {"strategy": strategy_id}
        # archived strategies resolve by the order's own symbol
        o["category"] = inst_cat or bot.instrument_of(o.get("symbol"))["category"]
        out.append(o)
    return out


def _holding_days(fills):
    """Pair each entry fill with the next fill that records realized pnl;
    average days held across closed positions."""
    days, entry = [], None
    for f in sorted(fills, key=lambda x: (x.get("date") or "", x.get("ts") or "")):
        if entry is None and f.get("pnl") is None:
            entry = f.get("date")
        elif entry is not None and f.get("pnl") is not None:
            try:
                days.append((date.fromisoformat(f["date"]) - date.fromisoformat(entry)).days)
            except (TypeError, ValueError):
                pass
            entry = None
    return round(sum(days) / len(days), 1) if days else None


def _metrics_for(equity_pts, cash0, fills):
    """Sim-engine metrics from an equity series + fill records. None where data
    is too thin — the UI shows an informative empty state instead of fake numbers."""
    vals = [p["equity"] for p in equity_pts]
    wins = [f["pnl"] for f in fills if f.get("pnl", 0) > 0]
    losses = [f["pnl"] for f in fills if f.get("pnl", 0) < 0]
    closed = len(wins) + len(losses)
    m = {"return_pct": None, "max_drawdown_pct": None, "sharpe": None,
         "trades": len(fills), "wins": len(wins), "losses": len(losses),
         "net_pnl": round(sum(wins) + sum(losses), 2),
         "avg_holding_days": _holding_days(fills),
         "win_rate_pct": round(len(wins) / closed * 100, 1) if closed else None,
         "profit_factor": round(sum(wins) / -sum(losses), 2) if losses else None}
    if vals:
        m["return_pct"] = round((vals[-1] / cash0 - 1) * 100, 2)
    if len(vals) > 1:
        peak, mdd = vals[0], 0.0
        for v in vals:
            peak = max(peak, v)
            mdd = min(mdd, v / peak - 1)
        rets = [vals[i] / vals[i - 1] - 1 for i in range(1, len(vals))]
        mu = sum(rets) / len(rets)
        std = (sum((r - mu) ** 2 for r in rets) / len(rets)) ** 0.5
        m.update(max_drawdown_pct=round(mdd * 100, 2),
                 sharpe=round(mu / std * (252 ** 0.5), 2) if std else 0.0)
    return m


@app.get("/api/instruments")
def instruments(category: str | None = None, q: str | None = None):
    insts, providers = bot.load_instruments()
    out = insts
    if category:
        out = [i for i in out if i["category"] == category]
    if q:
        ql = q.lower()
        out = [i for i in out if ql in i["symbol"].lower() or ql in i["name"].lower()]
    return {"instruments": out, "providers": providers}


def _summaries():
    out = []
    for s in bot.load_strategies():
        inst = bot.instrument_of(s)
        st = _state(s["id"]) or {}
        out.append({**{k: s[k] for k in ("id", "symbol", "fast", "slow", "qty", "cash")},
                    "instrument": inst["id"], "category": inst["category"],
                    "paused": bool(st.get("paused")),
                    "needs_recovery": bool(st.get("needs_recovery")),
                    "last_bar": st.get("last_bar"),
                    "pending": st.get("pending"),
                    "positions": st.get("positions", {}),
                    "cash_now": st.get("cash"),
                    "equity_now": (st.get("equity") or [{}])[-1].get("equity"),
                    "n_orders": len(_orders(s["id"]))})
    return out


@app.get("/api/overview")
def overview():
    s = _summaries()
    return {"strategies": s, "count": len(s),
            "paused": sum(x["paused"] for x in s),
            "pending_orders": sum(bool(x["pending"]) for x in s),
            "total_equity": round(sum(x["equity_now"] or x["cash"] for x in s), 2)}


@app.get("/api/strategies")
def strategies():
    return _summaries()


@app.get("/api/strategies/{sid}")
def strategy_detail(sid: str):
    s = next((x for x in bot.load_strategies() if x["id"] == sid), None)
    if not s:
        raise HTTPException(404, "unknown strategy")
    st = _state(sid) or {}
    orders = _orders(sid)
    return {"config": s, "state": st, "orders": orders,
            "metrics": _metrics_for(st.get("equity", []), s["cash"],
                                    [o for o in orders if o.get("status") == "filled"])}


@app.post("/api/strategies", dependencies=[Depends(auth)])
def create_strategy(ns: NewStrategy):
    if ns.fast >= ns.slow:
        raise HTTPException(422, "fast must be < slow")
    if not (ns.instrument or ns.symbol):
        raise HTTPException(422, "symbol or instrument required")
    inst = bot.instrument_of(ns.instrument or ns.symbol or "")
    if not inst.get("active"):
        raise HTTPException(422, f"{inst['symbol']} is unsupported: {inst.get('note', 'no provider')}")
    sid = f"{inst['symbol'].lower()}-{ns.fast}-{ns.slow}"
    if any(s["id"] == sid for s in bot.load_strategies()):
        raise HTTPException(409, f"strategy {sid} already exists")
    cfg = json.loads(bot.CFG_FILE.read_text())
    entry = {"id": sid, "symbol": inst["symbol"], "instrument": inst["id"],
             "fast": ns.fast, "slow": ns.slow, "qty": ns.qty, "cash": ns.cash,
             "slippage_bps": cfg.get("slippage_bps", 5), "commission": cfg.get("commission", 0),
             "spread_bps": inst.get("spread_bps", 0),
             **{k: v for k in bot.EXIT_KEYS if (v := getattr(ns, k, None)) is not None}}
    cfg.setdefault("strategies", []).append(entry)
    bot.CFG_FILE.write_text(json.dumps(cfg, indent=2) + "\n")
    bot.CFG.update(cfg)
    return {"created": sid, "category": inst["category"]}


def _set_paused(sid, val):
    br = simbroker.SimBroker(SIM / sid)
    br.s["paused"] = val
    br.save()
    br.close()


@app.post("/api/strategies/{sid}/pause", dependencies=[Depends(auth)])
def pause(sid: str):
    if not any(s["id"] == sid for s in bot.load_strategies()):
        raise HTTPException(404, "unknown strategy")
    _set_paused(sid, True)
    return {"id": sid, "paused": True}


@app.post("/api/strategies/{sid}/resume", dependencies=[Depends(auth)])
def resume(sid: str):
    if not any(s["id"] == sid for s in bot.load_strategies()):
        raise HTTPException(404, "unknown strategy")
    _set_paused(sid, False)
    return {"id": sid, "paused": False}


@app.patch("/api/strategies/{sid}", dependencies=[Depends(auth)])
def edit_strategy(sid: str, es: EditStrategy):
    cfg = json.loads(bot.CFG_FILE.read_text())
    entry = next((x for x in cfg.get("strategies", []) if x["id"] == sid), None)
    if not entry:
        raise HTTPException(404, "unknown strategy")
    merged = {**entry, **{k: v for k, v in es.model_dump().items() if v is not None}}
    if merged["fast"] >= merged["slow"]:
        raise HTTPException(422, "fast must be < slow")
    if es.instrument or es.symbol:
        inst = bot.instrument_of(es.instrument or es.symbol)
        if not inst.get("active"):
            raise HTTPException(422, f"{inst['symbol']} is unsupported: {inst.get('note', 'no provider')}")
        merged.update(symbol=inst["symbol"], instrument=inst["id"],
                      spread_bps=inst.get("spread_bps", merged.get("spread_bps", 0)))
    entry.update(merged)
    bot.CFG_FILE.write_text(json.dumps(cfg, indent=2) + "\n")
    bot.CFG.update(cfg)
    return {"updated": sid, "config": entry}


@app.delete("/api/strategies/{sid}", dependencies=[Depends(auth)])
def delete_strategy(sid: str):
    cfg = json.loads(bot.CFG_FILE.read_text())
    if not any(x["id"] == sid for x in cfg.get("strategies", [])):
        raise HTTPException(404, "unknown strategy")
    cfg["strategies"] = [x for x in cfg["strategies"] if x["id"] != sid]
    bot.CFG_FILE.write_text(json.dumps(cfg, indent=2) + "\n")
    bot.CFG.update(cfg)
    d = SIM / sid
    archived = None
    if d.exists():  # keep state as evidence; never hard-delete history
        archived = d.with_name(f"{sid}.deleted-{int(time.time())}")
        d.rename(archived)
    return {"deleted": sid, "state_archived_to": str(archived) if archived else None}


@app.post("/api/strategies/{sid}/close", dependencies=[Depends(auth)])
def close_position(sid: str):
    """Manual simulated close: exit the open position at its last mark."""
    s = next((x for x in bot.load_strategies() if x["id"] == sid), None)
    if not s:
        raise HTTPException(404, "unknown strategy")
    inst = bot.instrument_of(s)
    br = simbroker.SimBroker(SIM / sid)
    try:
        pos = br.s["positions"].get(s["symbol"])
        if not pos or abs(pos["qty"]) < 1e-9:
            raise HTTPException(409, "no open position")
        side = pos.get("side") or ("long" if pos["qty"] > 0 else "short")
        px = (br.s.get("prices") or {}).get(s["symbol"], pos["avg_cost"])
        rec = br.fill("sell" if side == "long" else "buy", s["symbol"], abs(pos["qty"]),
                      px, datetime.now(timezone.utc).date(), s.get("commission", 0),
                      precision=inst.get("precision", 4),
                      q2u=(br.s.get("q2u") or {}).get(s["symbol"], 1.0),
                      reason="manual_close")
        br.save()
        return {"closed": rec}
    finally:
        br.close()


@app.post("/api/strategies/{sid}/run", dependencies=[Depends(auth)])
def run_once(sid: str):
    s = next((x for x in bot.load_strategies() if x["id"] == sid), None)
    if not s:
        raise HTTPException(404, "unknown strategy")
    try:
        bot.sim(s)
    except Exception as e:
        raise HTTPException(500, str(e))
    return {"id": sid, "state": _state(sid)}


@app.post("/api/run-all", dependencies=[Depends(auth)])
def run_all():
    return {"results": bot.sim_all()}


@app.post("/api/pause-all", dependencies=[Depends(auth)])
def pause_all():
    for s in bot.load_strategies():
        _set_paused(s["id"], True)
    return {"paused": [s["id"] for s in bot.load_strategies()]}


def _account_for(s):
    st = _state(s["id"]) or {}
    prices = st.get("prices") or {}
    q2u_map = st.get("q2u") or {}
    today = date.today()
    positions, mv, unreal = [], 0.0, 0.0
    for sym, p in (st.get("positions") or {}).items():
        rate = q2u_map.get(sym, 1.0)          # quote→USD for non-USD-quoted pairs
        px = prices.get(sym, p["avg_cost"])   # last sim mark; falls back to entry
        m, u = p["qty"] * px * rate, (px - p["avg_cost"]) * p["qty"] * rate
        mv += m
        unreal += u
        side = p.get("side") or ("long" if p["qty"] > 0 else "short")
        ent = p.get("entry_date")
        positions.append({"symbol": sym, "strategy": s["id"], "qty": p["qty"],
                          "side": side, "avg_cost": p["avg_cost"],
                          "entry_price": p.get("entry_price"), "entry_date": ent,
                          "held_days": (today - date.fromisoformat(ent)).days if ent else None,
                          "sl": p.get("sl"), "tp": p.get("tp"), "peak": p.get("peak"),
                          "last_price": px, "as_of": st.get("last_bar"),
                          "market_value": round(m, 2), "unrealized": round(u, 2),
                          "unrealized_pct": round((px / p["avg_cost"] - 1) * 100
                                                  * (1 if side == "long" else -1), 2)})
    realized = round(sum(o["pnl"] for o in _orders(s["id"])
                         if o.get("status") == "filled" and o.get("pnl") is not None), 2)
    cash = st.get("cash", s["cash"])
    equity = round(cash + mv, 2)     # reconciliation: equity = cash + positions MV
    return {"id": s["id"], "initial_capital": s["cash"], "cash": cash,
            "positions_value": round(mv, 2), "equity": equity,
            "realized": realized, "unrealized": round(unreal, 2),
            "return_pct": round((equity / s["cash"] - 1) * 100, 2),
            "paused": bool(st.get("paused")),
            "needs_recovery": bool(st.get("needs_recovery")),
            "last_bar": st.get("last_bar"), "positions": positions,
            "recon_ok": abs(equity - (cash + mv)) < 0.01}


@app.get("/api/account")
def account():
    strats = [_account_for(s) for s in bot.load_strategies()]
    tot = lambda k: round(sum(x[k] for x in strats), 2)
    ledger = []
    for d in SIM.iterdir() if SIM.exists() else []:
        lf = d / "ledger.jsonl"
        if d.is_dir() and lf.exists():
            ledger += [json.loads(l) | {"strategy": d.name}
                       for l in lf.read_text().splitlines() if l.strip()]
    return {"currency": "VIRTUAL USD", "strategies": strats,
            "positions": [p for x in strats for p in x["positions"]],
            "ledger": sorted(ledger, key=lambda r: r["ts"]),
            "totals": {"initial_capital": tot("initial_capital"),
                       "cash": tot("cash"), "positions_value": tot("positions_value"),
                       "equity": tot("equity"), "realized": tot("realized"),
                       "unrealized": tot("unrealized")}}


@app.get("/api/orders")
def orders():
    return sorted((*_pending_orders(),
                   *(o for d in SIM.iterdir() if d.is_dir() for o in _orders(d.name))),
                  key=lambda o: (o.get("date") or "", o.get("ts") or ""))


@app.get("/api/risk")
def risk():
    blocked, verdicts, history = [], {}, []
    for d in SIM.iterdir():
        if not d.is_dir():
            continue
        blocked += [o for o in _orders(d.name) if o.get("status") in ("blocked", "expired")]
        rf = d / "risk.json"
        if rf.exists():
            try:
                verdicts[d.name] = json.loads(rf.read_text())
            except json.JSONDecodeError:
                verdicts[d.name] = {"_error": "unreadable"}
        hf = d / "risk.jsonl"
        if hf.exists():
            history += [json.loads(l) | {"strategy": d.name}
                        for l in hf.read_text().splitlines() if l.strip()]
    limits = {}
    if simbroker.RISK_CONFIG.exists():
        limits = json.loads(simbroker.RISK_CONFIG.read_text())
    return {"rejected": blocked, "latest_verdicts": verdicts,
            "history": sorted(history, key=lambda r: r.get("ts", "")), "limits": limits}


def _run_summary(f):
    r = json.loads(f.read_text())
    c, m = r.get("config", {}), r.get("crossover", {})
    return {"file": f.name, "symbol": c.get("symbol"), "instrument": c.get("instrument"),
            "category": c.get("category") or bot.instrument_of(c.get("symbol"))["category"],
            "fast": c.get("fast"),
            "slow": c.get("slow"), "range": r.get("range"),
            "return_pct": m.get("return_pct"), "max_dd_pct": m.get("max_drawdown_pct"),
            "sharpe": m.get("sharpe"),
            "trades": len(m["trades"]) if isinstance(m.get("trades"), list) else m.get("trades"),
            "win_rate_pct": m.get("win_rate_pct"), "profit_factor": m.get("profit_factor")}


@app.get("/api/backtests")
def backtests():
    return [_run_summary(f) for f in sorted(bot.RUNS.glob("backtest-*.json"))]


@app.get("/api/backtests/{fname}")
def backtest_detail(fname: str):
    if not fname.startswith("backtest-") or "/" in fname:
        raise HTTPException(400, "invalid run file")
    f = bot.RUNS / fname
    if not f.exists():
        raise HTTPException(404, "run not found")
    return json.loads(f.read_text())


@app.post("/api/backtests", dependencies=[Depends(auth)])
def run_backtest_endpoint(req: BacktestReq):
    if req.fast >= req.slow:
        raise HTTPException(422, "fast must be < slow")
    if req.interval != "1d":
        raise HTTPException(422, "only daily (1d) candles are supported")
    inst = bot.instrument_of(req.instrument or req.symbol or "AAPL")
    try:
        rec, name = bot.run_backtest({"instrument": inst["id"], "symbol": inst["symbol"],
                                      "fast": req.fast, "slow": req.slow,
                                      "backtest_days": req.days,
                                      "start": req.start, "end": req.end,
                                      "starting_cash": req.starting_cash,
                                      "commission": req.commission,
                                      "slippage_bps": req.slippage_bps,
                                      "spread_bps": req.spread_bps})
    except Exception as e:
        raise HTTPException(500, str(e))
    return {"file": name, **rec}


# ------------------------------------------------------- market intelligence

_WATCH_TTL = 600            # seconds; market-watch rows are cached provider data
_watch_cache = {"ts": 0.0, "data": None}


def _watch(refresh=False):
    if refresh or _watch_cache["data"] is None or time.time() - _watch_cache["ts"] > _WATCH_TTL:
        _watch_cache.update(ts=time.time(), data=bot.market_watch())
    return _watch_cache["data"]


@app.get("/api/market-watch")
def market_watch(category: str | None = None, q: str | None = None,
                 decision: str | None = None):
    data = _watch()
    rows = data["rows"]
    if category:
        rows = [r for r in rows if r.get("category") == category or r.get("group") == category]
    if decision:
        rows = [r for r in rows if r.get("decision") == decision.lower()]
    if q:
        ql = q.lower()
        rows = [r for r in rows if ql in r["symbol"].lower() or ql in r["name"].lower()]
    return {"as_of": data["as_of"], "cached_s": _WATCH_TTL, "rows": rows}


@app.post("/api/market-watch/refresh", dependencies=[Depends(auth)])
def market_watch_refresh():
    return _watch(refresh=True)


@app.get("/api/instruments/{iid}/detail")
def instrument_detail(iid: str, interval: str = "1d"):
    inst = bot.instrument_of(iid)
    if inst["id"].lower() != iid.lower() and inst["symbol"].lower() != iid.lower():
        raise HTTPException(404, "unknown instrument")
    if not inst.get("active"):
        raise HTTPException(422, f"{inst['symbol']} is unsupported: {inst.get('note')}")
    try:
        rec, df = bot.decide_instrument(inst, interval)
    except Exception as e:
        raise HTTPException(502, str(e))
    payload = analysis.chart_payload(df)
    strats = [x for x in _summaries() if x["instrument"] == inst["id"]]
    return {"instrument": inst, "interval": interval,
            "intervals": bot.instrument_intervals(inst),
            "decision": rec, **payload, "strategies": strats,
            "history": bot.analysis_history(instrument=inst["id"], limit=50)}


@app.get("/api/analysis")
def analysis_feed(instrument: str | None = None, source: str | None = None,
                  limit: int = 100):
    return {"rows": bot.analysis_history(instrument=instrument, source=source,
                                         limit=min(limit, 500))}


@app.get("/api/analytics")
def analytics():
    per = []
    for s in bot.load_strategies():
        st = _state(s["id"]) or {}
        orders = _orders(s["id"])
        fills = [o for o in orders if o.get("status") == "filled"]
        per.append({"id": s["id"], "symbol": s["symbol"], "cash0": s["cash"],
                    "category": bot.instrument_of(s)["category"],
                    "equity": st.get("equity", []), "fills": fills,
                    "metrics": _metrics_for(st.get("equity", []), s["cash"], fills)})
    agg = {}
    for p in per:
        for pt in p["equity"]:
            agg[pt["date"]] = agg.get(pt["date"], 0) + pt["equity"]
    port_eq = [{"date": d, "equity": e} for d, e in sorted(agg.items())]
    all_fills = [f for p in per for f in p["fills"]]
    by_sym = {}
    for f in all_fills:
        b = by_sym.setdefault(f.get("symbol"),
                              {"trades": 0, "wins": 0, "losses": 0, "pnl": 0.0})
        b["trades"] += 1
        if f.get("pnl", 0) > 0:
            b["wins"] += 1
        elif f.get("pnl", 0) < 0:
            b["losses"] += 1
        b["pnl"] = round(b["pnl"] + f.get("pnl", 0), 2)
    return {"strategies": per, "by_symbol": [{"symbol": k, **v}
            for k, v in sorted(by_sym.items())], "portfolio": {
        "equity": port_eq, "initial_capital": sum(p["cash0"] for p in per),
        "metrics": _metrics_for(port_eq, sum(p["cash0"] for p in per) or 1, all_fills)}}


@app.get("/api/monitoring")
def monitoring():
    log_file = SIM / "bot.log"
    runs_file = SIM / "runs.jsonl"
    runs = [json.loads(l) for l in runs_file.read_text().splitlines()[-50:]] \
        if runs_file.exists() else []
    last = runs[-1] if runs else None
    providers = []
    if last:
        by_inst = {s["id"]: bot.instrument_of(s) for s in bot.load_strategies()}
        seen = {}
        for r in last["strategies"]:
            inst = by_inst.get(r["id"])
            if inst and inst.get("provider"):
                seen.setdefault(inst["provider"], []).append(r["ok"])
        providers = [{"provider": p, "ok": all(v)} for p, v in seen.items()]
    recovery = []
    for d in SIM.iterdir() if SIM.exists() else []:
        rf = d / "recovery.log"
        if d.is_dir() and rf.exists():
            recovery += [{"strategy": d.name, "event": l.strip()}
                         for l in rf.read_text().splitlines() if l.strip()]
    return {
        "api": "ok", "uptime_s": round(time.time() - STARTED),
        "provider": ("ok" if last and all(r["ok"] for r in last["strategies"])
                     else "degraded" if last else "unknown"),
        "providers": providers,
        "last_run": last["ts"] if last else None,
        "log_tail": log_file.read_text().splitlines()[-100:] if log_file.exists() else [],
        "runs": runs,
        "failed_runs": [r for r in runs if any(not s["ok"] for s in r["strategies"])],
        "recovery": recovery,
        "health": [{"id": s["id"], "paused": s["paused"],
                    "needs_recovery": s["needs_recovery"], "last_bar": s["last_bar"]}
                   for s in _summaries()]}


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(WEB)


if __name__ == "__main__":
    import uvicorn
    port = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else 8000
    uvicorn.run(app, host="127.0.0.1", port=port)
