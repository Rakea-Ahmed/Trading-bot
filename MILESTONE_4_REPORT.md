# Milestone 4 — Web Control Center

Status: **complete**. Verified 2026-11-18.

## Pre-M3-acceptance security changes (all implemented)

| Requirement | Implementation | Evidence |
| --- | --- | --- |
| Remove brokerage execution path | `trade` now prints the signal + risk verdict and stops — `MarketOrderRequest`/`OrderSide`/`TimeInForce` imports and `submit_order` removed. No code path in the project can submit an order. Alpaca usage is read-only (account status, market data). | `bot.py`, `test_server.py::test_run_step_offline` |
| Explicit recovery decision | Corrupt `state.json` → renamed to `state.corrupt` (preserved), event appended to `recovery.log`, `needs_recovery: true` written to state. `sim` refuses to run the strategy until `uv run bot.py recover <id>` clears the flag. No silent fresh start. | `test_corrupt_state_recovers`, `test_needs_recovery_blocks_sim_until_recover` |
| Concurrent-run limitation | Resolved, not just documented: `SimBroker` takes an `flock(LOCK_EX|LOCK_NB)` on `state.lock`; a second broker on the same dir fails fast instead of corrupting state. Released via `close()` (called in `sim`'s `finally`). | `test_lock_blocks_concurrent_run` |
| Weekend/holiday staleness | Verified: Fri→Mon 3-day gap fills (within 4-day bound); ≥5-day gaps (holiday weeks, missing sessions) expire the pending order. | `test_stale_weekend_gap_still_fills`, `test_stale_fill_expires` |

## Architecture

```text
web/index.html  ──fetch──►  server.py (FastAPI)  ──►  bot.py / simbroker.py
  5 views, no build step      JSON API, /docs auto      sim engine, risk gate,
                            X-Sim-Token on POSTs        state.json, orders.jsonl
```

- `server.py` — 12 endpoints, localhost-bound, `SIM_TOKEN` env enables `X-Sim-Token` header checks on every POST. Reads stay open (dashboard is a local tool).
- `web/index.html` — single static file, vanilla JS, no build step, no CDN. Tabs: Overview, Strategies, Risk Center, Orders, Monitoring.
- API documentation: OpenAPI auto-generated at `/docs` (and `/openapi.json`).

## Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/overview` | strategy cards + total equity + pending count |
| GET | `/api/strategies` | all strategies with live state |
| GET | `/api/strategies/{id}` | state + order history |
| POST | `/api/strategies` | create (validates symbol, fast<slow, dup id → 409) |
| POST | `/api/strategies/{id}/pause` `/resume` | sets `paused` in state.json; `sim` skips paused strategies |
| POST | `/api/strategies/{id}/run` | one offline sim step for that strategy |
| POST | `/api/run-all` | full sim_all pass, logged to `sim/runs.jsonl` |
| GET | `/api/orders` | merged audit log across strategies |
| GET | `/api/risk` | rejected/expired orders + latest check.py verdicts |
| GET | `/api/backtests` | `runs/backtest-*.json` metric summaries |
| GET | `/api/monitoring` | log tail, run history (scheduler history), per-strategy health incl. `needs_recovery` |

## Test results (actually executed)

| Suite | Result |
| --- | --- |
| `test_bot.py` | 29 passed |
| `test_server.py` | 7 passed (TestClient, fully offline) |
| trader-skill | 175 passed (re-verified) |

Server API tests cover: overview shape, create validation (422 fast≥slow, 409 duplicate, config persisted), pause/resume persistence to `state.json`, 404s, an offline run-step (Alpaca client monkeypatched — no network), orders/risk/monitoring payloads, and token enforcement (401 without header, 200 with it, reads unaffected).

## Accepted limitations

- `sim` processes one bar per invocation — there is no resident scheduler. `sim/runs.jsonl` records every run; external cron (`0 18 * * 1-5 uv run bot.py sim`) is safe because runs are idempotent and now lock-protected.
- Pausing a strategy while a sim step is mid-flight can raise a lock error (500) — retry once the step finishes. By design: no silent lost state.
- The `/run` endpoint fetches live market data (read-only) — a network outage returns 500 with the fetch error, state untouched.
- `trade` CLI remains as a signal+risk verifier only; there is no execution path to restore without re-adding imports and submit code.
