# Milestone 3 Report — Simulation Reliability, Recovery & Dashboard

Date: 2026-11-19 · All tests executed, none claimed unrun.

## 1. What was built

| Requirement | Implementation |
| --- | --- |
| Offline simulated execution adapter | `simbroker.py` — `SimBroker` fills market orders at a caller-supplied bar price. **Zero network code in the module.** The Alpaca client is only ever constructed in `trade`/`status`/`bars` paths |
| Persistent simulation state | One JSON per strategy: `sim/<id>/state.json` (cash, positions, `last_bar`, `pending`, equity curve) written atomically (tmp + rename); `orders.jsonl` append-only audit log |
| Restart recovery | Pending orders and positions live in state.json — a crash/restart reloads them. Verified by `test_sim_state_survives_restart` |
| Duplicate execution prevention | `last_bar` guard (a processed bar never re-signals) + `check.py` duplicate/daily-limit rules + pending-order clears on fill |
| API timeout handling | `socket.setdefaulttimeout(30)` + `with_retries` (3 tries, linear backoff) around every data fetch |
| Invalid/missing data | `no bars` on empty feed, `not enough history` under slow-MA + 2 closed bars; NaN rows dropped |
| Error logging | `logging` to `sim/bot.log` + console; `sim_all` logs per-strategy failures without killing the batch |
| Dashboard | `uv run bot.py dashboard` → `dashboard.html`: per-strategy equity/cash/positions/orders/pending, SVG equity curve, latest backtest metrics |
| Multiple strategies | `config.json.strategies[]` — each gets `id, symbol, fast/slow, qty, cash, commission, slippage`. Live-verified with `aapl-20-50` + `msft-10-30` |
| trader-risk integration | `simbroker.risk_gate()` shells `check.py` (stdlib, offline) with per-strategy `orders/portfolio/prices/state` files. Sim fills AND the `trade` path are gated |
| Reproducible reports | `runs/backtest-*.json` (unchanged) + per-strategy `orders.jsonl` + `risk.json` verdicts kept under `sim/<id>/` |

## 2. Test results — `uv run test_bot.py`: **17/17 PASS** (12.2s, fully offline)

| Area | Test | Result |
| --- | --- | --- |
| Crossover semantics | signal table, known golden/death cross dataset | ✅ |
| No-look-ahead | fill == next bar open, in backtest AND sim | ✅ |
| Costs | commission+slippage reduce return | ✅ |
| Missing data | NaN dropped, empty feed → clean error, too-few bars → clean error | ✅ |
| API reliability | retry recovers after 2 timeouts; gives up cleanly after 3 | ✅ |
| Restart | pending order survives process restart; same-day rerun can't double-fill | ✅ |
| Duplicate prevention | rerun on same bar = no second order | ✅ |
| Multi-strategy | two strategies = isolated state files and cash | ✅ |
| Risk enforcement | oversized order → `check.py` BLOCK → no fill, reason logged | ✅ |
| Sell guard | sell capped at position, can't short | ✅ |
| Dashboard | HTML written with strategy cards + equity SVG | ✅ |
| Paper-only | `PAPER_URL` pinned, `PK` key assert | ✅ |

Repo suite (re-verified): `python3 -m unittest discover -s tests` in `trader-skill/` → **175/175 PASS**.

## 3. Live verification

```
uv run bot.py sim      → aapl-20-50 & msft-10-30 processed bar 2026-11-18, HOLD, state saved
uv run bot.py dashboard→ dashboard.html written
uv run bot.py backtest → +18.1% crossover / +55.0% B&H (unchanged — no regression)
```

## 4. Execution model (backtest ≡ sim)

Signal at close of bar D → `pending` order → fill at open of first bar > D
(+slippage+commission), gated by trader-risk. A missed run fills at the first
later open — by design, matching the backtest.

## 5. What is still simulation-unsafe or missing

- **`trade` still submits real paper orders** (by design — it's the explicit command,
  now behind the risk gate). It is NOT used by `sim`.
- **Scheduling**: run `uv run bot.py sim` via cron/launchd — idempotency makes any
  cadence safe. Example cron: `0 18 * * 1-5 cd <repo> && uv run bot.py sim`
- **trader-budget sizing** not yet wired (config `qty` still sizes orders — the
  gate validates but doesn't size). Roadmap M2.
- **prices.json staleness**: sim gate prices come from the signal bar open —
  correct for sim fills; `trade` uses last close (approximation, documented).
- `trader-news`/`analyst`/`alerts` integration deferred to roadmap M4/M5.

## 6. Isolation guarantees

- `sim/` contains zero broker credentials and zero API calls — pure file state.
- `PAPER_URL` pins the only reachable endpoint; `PK` assert fails fast on live keys.
- `trader/config.json`: `paper: true`, `allow_short/margin/options: false`,
  `max_order_usd: 2000`, `max_position_pct: 25`, `max_orders_per_day: 10`.
- `ticket.py` (broker workflow) is installed but deliberately **not wired** — its
  live-fire payload path stays unused.
