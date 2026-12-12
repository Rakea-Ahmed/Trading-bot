"""Static HTML dashboard from sim state + backtest artifacts. No server, no JS deps.
Run via `uv run bot.py dashboard` -> writes dashboard.html."""
import json
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).parent


def spark_svg(vals, w=560, h=90):
    if len(vals) < 2:
        return ""
    lo, hi = min(vals), max(vals)
    span = hi - lo or 1
    pts = " ".join(f"{i / (len(vals) - 1) * w:.1f},{h - 5 - (v - lo) / span * (h - 10):.1f}"
                   for i, v in enumerate(vals))
    return (f'<svg width="{w}" height="{h}" style="background:#111;border-radius:6px">'
            f'<polyline points="{pts}" fill="none" stroke="#4da3ff" stroke-width="1.5"/></svg>')


def strategy_card(d):
    s = d["state"]
    eq = [e["equity"] for e in s["equity"]]
    orders = d["orders"][-5:]
    pos = "".join(f"<tr><td>{sym}</td><td>{p['qty']:.4f}</td><td>${p['avg_cost']:.2f}</td></tr>"
                  for sym, p in s["positions"].items()) or "<tr><td colspan=3>none</td></tr>"
    ords = "".join(
        f"<tr><td>{o['date']}</td><td>{o['side']} {o['qty']:.4g} {o['symbol']}</td>"
        f"<td>${o.get('price', 0):.2f}</td><td>{o['status']}</td></tr>" for o in orders) \
        or "<tr><td colspan=4>no orders yet</td></tr>"
    pending = s.get("pending") or {}
    return f"""<section class="card">
<h2>{d['id']} <span class="dim">{d.get('symbol','')}</span></h2>
<div class="kpis">
 <div><b>${d['equity_now']:,.2f}</b><span>equity</span></div>
 <div><b>${s['cash']:,.2f}</b><span>cash</span></div>
 <div><b>{d.get('return_pct','—')}%</b><span>return</span></div>
 <div><b>{s['last_bar'] or '—'}</b><span>last bar</span></div>
 <div><b>{pending.get('side','—')}</b><span>pending</span></div>
</div>
{spark_svg(eq)}
<h3>Positions</h3><table>{pos}</table>
<h3>Recent orders</h3><table>{ords}</table>
</section>"""


def generate(out="dashboard.html", sim_dir=None):
    sim_dir = Path(sim_dir) if sim_dir else ROOT / "sim"
    cards = []
    for sd in sorted(sim_dir.glob("*/state.json")) if sim_dir.exists() else []:
        state = json.loads(sd.read_text())
        orders = [json.loads(l) for l in (sd.parent / "orders.jsonl").read_text().splitlines()] \
            if (sd.parent / "orders.jsonl").exists() else []
        cash0 = (json.loads((ROOT / "config.json").read_text())).get("starting_cash", 10_000)
        eq_now = state["equity"][-1]["equity"] if state["equity"] else state["cash"]
        cards.append(strategy_card({"id": sd.parent.name, "state": state, "orders": orders,
                                    "equity_now": eq_now,
                                    "return_pct": round((eq_now / cash0 - 1) * 100, 2)}))
    runs = ""
    run_files = sorted((ROOT / "runs").glob("backtest-*.json")) if (ROOT / "runs").exists() else []
    if run_files:
        r = json.loads(run_files[-1].read_text())
        c, b = r["crossover"], r["buy_and_hold"]
        runs = (f"<section class='card'><h2>Latest backtest <span class='dim'>{run_files[-1].name}</span></h2>"
                f"<p>{r['config']['symbol']} {r['range'][0][:10]} → {r['range'][1][:10]} · "
                f"crossover <b>{c['return_pct']:+.1f}%</b> (mdd {c['max_drawdown_pct']}%, "
                f"sharpe {c['sharpe']}, win {c['win_rate_pct']}%) vs "
                f"buy&hold <b>{b['return_pct']:+.1f}%</b> (mdd {b['max_drawdown_pct']}%)</p></section>")
    html = f"""<!doctype html><meta charset=utf-8><title>Trading Bot — sim dashboard</title>
<style>
 body{{font:14px/1.5 -apple-system,sans-serif;background:#0d1117;color:#e6edf3;max-width:980px;margin:24px auto;padding:0 16px}}
 .card{{background:#161b22;border:1px solid #30363d;border-radius:10px;padding:16px 20px;margin:14px 0}}
 .kpis{{display:flex;gap:28px;margin:10px 0}} .kpis b{{display:block;font-size:18px}}
 .kpis span,.dim{{color:#8b949e;font-size:12px}}
 table{{border-collapse:collapse}} td,th{{padding:2px 14px 2px 0;text-align:left}}
 h1{{font-size:20px}} h2{{font-size:16px;margin:0 0 6px}} h3{{font-size:13px;color:#8b949e;margin:12px 0 4px}}
</style>
<h1>Trading Bot — simulation dashboard</h1>
<p class="dim">generated {datetime.now():%Y-%m-%d %H:%M} · paper/simulation only, no live trading</p>
{runs}
{''.join(cards) or "<section class='card'>No strategies have run yet — <code>uv run bot.py sim</code></section>"}
"""
    (ROOT / out).write_text(html)
    return out
