"""Offline virtual broker + trader-risk gate. No network access anywhere in this file.

SimBroker fills market orders at a caller-supplied price, persists one JSON state
file per strategy, and appends to an orders.jsonl audit log — so a restart just
reloads the file. risk_gate() shells out to trader-skill's check.py (pure stdlib,
offline) and returns the verdict for our order.
"""
import fcntl
import json
import os
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).parent
CHECK_PY = next((p for p in (ROOT / ".devin/skills/trader-risk/check.py",
                           ROOT / "trader-skill/trader-risk/check.py") if p.exists()), None)
RISK_CONFIG = ROOT / "trader/config.json"


class SimBroker:
    """One virtual account per directory. An flock on state.lock makes
    concurrent same-strategy runs fail fast instead of corrupting state."""

    def __init__(self, state_dir, cash=10_000.0):
        self.dir = Path(state_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.state_file = self.dir / "state.json"
        self.orders_file = self.dir / "orders.jsonl"
        self._lock = (self.dir / "state.lock").open("a")
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self._lock.close()
            raise RuntimeError(f"strategy state locked — another run holds {self.dir}")
        if self.state_file.exists():
            try:
                self.s = json.loads(self.state_file.read_text())
            except json.JSONDecodeError:
                # Preserve the bad file, log the event, and require an explicit
                # `bot.py recover <id>` decision before the strategy runs again.
                bad = self.state_file.with_suffix(".corrupt")
                self.state_file.replace(bad)
                self.s = self._fresh(cash)
                self.s["needs_recovery"] = True
                self.save()
                (self.dir / "recovery.log").open("a").write(
                    f"{datetime.now(timezone.utc).isoformat()} corrupt state.json "
                    f"quarantined to {bad.name}\n")
        else:
            self.s = self._fresh(cash)
            self._ledger("init deposit", cash)

    def _ledger(self, event, amount):
        """Append an account-movement audit record (virtual cash only)."""
        with (self.dir / "ledger.jsonl").open("a") as fh:
            fh.write(json.dumps({"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                 "event": event, "amount": round(amount, 2),
                                 "cash_after": round(self.s["cash"], 2)}) + "\n")

    def _fresh(self, cash):
        return {"cash": float(cash), "positions": {}, "last_bar": None,
                "pending": None, "equity": []}

    def close(self):
        try:
            fcntl.flock(self._lock, fcntl.LOCK_UN)
        finally:
            self._lock.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def save(self):
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.s, indent=2))
        os.replace(tmp, self.state_file)  # atomic: a crash mid-write can't corrupt state

    def equity(self, price_map):
        """cash + positions marked to market in USD (quote prices × q2u rate)."""
        q2u = self.s.get("q2u", {})
        return self.s["cash"] + sum(
            p["qty"] * price_map.get(sym, p["avg_cost"]) * q2u.get(sym, 1.0)
            for sym, p in self.s["positions"].items())

    def _open(self, pos, side, qty, price, date, sl, tp):
        pos.update(qty=qty if side == "buy" else -qty, avg_cost=price,
                   entry_price=price, entry_date=str(date),
                   entry_ts=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                   side="long" if side == "buy" else "short",
                   sl=sl, tp=tp, peak=price)

    def fill(self, side, symbol, qty, price, date, commission=0.0, reasons=None, oid=None,
             precision=4, q2u=1.0, short_ok=False, sl=None, tp=None, reason=None):
        """Fill a market order at `price` (instrument's quote currency). Cash and
        realized P&L settle in virtual USD via `q2u` (quote→USD rate; 1.0 for
        USD-quoted instruments). Signed positions: a sell beyond held qty opens a
        short when `short_ok`; a buy into a short covers it first."""
        rec = {"id": oid or uuid.uuid4().hex[:10],
               "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "date": str(date), "side": side, "symbol": symbol, "qty": round(qty, 6),
               "price": round(price, precision), "commission": commission,
               "q2u": q2u}
        if reason:
            rec["reason"] = reason
        if qty <= 0:
            rec["status"] = "blocked" if reasons else "rejected: qty<=0"
            return self._record(rec, reasons)
        pos = self.s["positions"].setdefault(symbol, {"qty": 0.0, "avg_cost": 0.0})
        self.s.setdefault("q2u", {})[symbol] = q2u
        pnl = 0.0
        if side == "buy" and pos["qty"] < 0:                 # cover short first
            cover = min(qty, -pos["qty"])
            pnl = (pos["avg_cost"] - price) * cover * q2u - commission
            self.s["cash"] -= price * cover * q2u + commission   # pay to buy back
            pos["qty"] += cover
            qty -= cover
        elif side == "sell" and pos["qty"] > 0:              # close long first
            close = min(qty, pos["qty"])
            pnl = (price - pos["avg_cost"]) * close * q2u - commission
            self.s["cash"] += price * close * q2u - commission   # receive proceeds
            pos["qty"] -= close
            qty -= close
        if abs(pos["qty"]) < 1e-9:
            pos["qty"] = 0.0
        if qty > 1e-9:                                       # open / add
            if side == "buy":
                if qty * price * q2u + commission > self.s["cash"] + 1e-9:
                    rec["status"] = "rejected: insufficient sim cash"
                    if abs(pos["qty"]) < 1e-9 and pos["avg_cost"] == 0.0:
                        del self.s["positions"][symbol]
                    return self._record(rec, reasons)
                if pos["qty"] > 0:                           # add to long
                    pos["avg_cost"] = (pos["avg_cost"] * pos["qty"] + qty * price) / (pos["qty"] + qty)
                    pos["qty"] += qty
                else:
                    self._open(pos, "buy", qty, price, date, sl, tp)
                self.s["cash"] -= qty * price * q2u + commission
            elif not short_ok:
                if qty < rec["qty"]:            # position closed above; cap remainder
                    rec["qty"] = round(rec["qty"] - qty, 6)
                    qty = 0.0
                else:
                    rec["status"] = "rejected: no position"
                    if abs(pos["qty"]) < 1e-9 and pos["avg_cost"] == 0.0:
                        del self.s["positions"][symbol]
                    return self._record(rec, reasons)
            else:
                if pos["qty"] < 0:                           # add to short
                    pos["avg_cost"] = (pos["avg_cost"] * -pos["qty"] + qty * price) / (-pos["qty"] + qty)
                    pos["qty"] -= qty
                else:
                    self._open(pos, "sell", qty, price, date, sl, tp)
                self.s["cash"] += qty * price * q2u - commission  # short proceeds
        if abs(pos["qty"]) < 1e-9:
            del self.s["positions"][symbol]
        rec["status"] = "filled"
        if pnl:
            rec["pnl"] = round(pnl, 2)
        return self._record(rec, reasons)

    def _record(self, rec, reasons):
        rec["cash_after"] = round(self.s["cash"], 2)
        if rec.get("status") == "filled":
            self._ledger(f"fill {rec['side']} {rec['qty']:g} {rec['symbol']}",
                         -(rec["qty"] * rec["price"] * rec.get("q2u", 1.0) + rec["commission"])
                         if rec["side"] == "buy"
                         else rec["qty"] * rec["price"] * rec.get("q2u", 1.0) - rec["commission"])
        if reasons:
            rec["risk_reasons"] = reasons
        with self.orders_file.open("a") as fh:
            fh.write(json.dumps(rec) + "\n")
        return rec

    def portfolio_json(self):
        return {"cash": self.s["cash"],
                "positions": [{"ticker": sym, "shares": p["qty"],
                               "lots": [{"shares": p["qty"], "cost": p["avg_cost"] * p["qty"]}]}
                              for sym, p in self.s["positions"].items()]}

    def placed_today(self, today):
        """check.py 'state' shape: orders already placed today (duplicate/daily-limit checks)."""
        if not self.orders_file.exists():
            return {"orders": []}
        return {"orders": [{"status": "placed", "symbol": o["symbol"], "side": o["side"],
                            "date": o["date"]}
                           for line in self.orders_file.read_text().splitlines()
                           for o in [json.loads(line)]
                           if o.get("status") == "filled" and o["date"] == str(today)]}


STOCK_TICKER_MSG = "does not look like a US stock or ETF ticker"


def risk_gate(order, strat_dir, price, portfolio, placed_state, category="stock", meta=None):
    """Run trader-risk check.py on one order against per-strategy sim state files.
    Returns (verdict, [reasons]). check.py exit 0=all pass, 1=blocked/error.

    check.py's ticker-shape rule is a US-equities assumption; for registered
    forex/metals instruments that one reason is waived (recorded as such) while
    every other check — size limits, duplicates, daily limits — still applies."""
    strat_dir = Path(strat_dir)
    if CHECK_PY is None:
        return "BLOCK", ["risk checker script not found (trader-risk/check.py)"]
    (strat_dir / "orders.json").write_text(json.dumps({"orders": [order]}))
    (strat_dir / "prices.json").write_text(json.dumps({"prices": {order["symbol"]: price}}))
    (strat_dir / "portfolio.json").write_text(json.dumps(portfolio))
    (strat_dir / "broker_state.json").write_text(json.dumps(placed_state))
    out = strat_dir / "risk.json"
    try:
        r = subprocess.run(
            [sys.executable, str(CHECK_PY), "--orders", str(strat_dir / "orders.json"),
             "--config", str(RISK_CONFIG), "--portfolio", str(strat_dir / "portfolio.json"),
             "--prices", str(strat_dir / "prices.json"), "--state", str(strat_dir / "broker_state.json"),
             "--out", str(out), "--json"],
            capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        v, reasons = "BLOCK", ["risk check timed out after 30s"]
    else:
        try:
            res = json.loads(r.stdout)
            one = res["results"][0]
            v, reasons = one["verdict"], one["reasons"]
        except (json.JSONDecodeError, KeyError, IndexError):
            v, reasons = "BLOCK", [f"risk check unparseable: {r.stderr.strip() or r.stdout.strip()}"]
    if category != "stock" and v != "PASS":
        waived = [x for x in reasons if STOCK_TICKER_MSG in x]
        kept = [x for x in reasons if STOCK_TICKER_MSG not in x]
        if waived:
            reasons = kept + [f"waived for {category}: {x}" for x in waived]
            if not kept:
                v = "PASS"
    with (strat_dir / "risk.jsonl").open("a") as fh:
        fh.write(json.dumps({"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                             "order": order, "verdict": v, "reasons": reasons,
                             "category": category, **(meta or {})}) + "\n")
    return v, reasons
