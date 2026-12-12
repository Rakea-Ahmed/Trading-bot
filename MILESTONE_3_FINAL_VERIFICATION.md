# Milestone 3 — Final Verification

Date: 2026-11-19 · Verifier: Devin · Suites run: `uv run test_bot.py` **25/25 PASS** ·
`trader-skill: python3 -m unittest discover -s tests -t tests` **175/175 PASS**

## Checklist results

| # | Item | Result | Evidence |
|---|------|--------|----------|
| 1 | `simbroker.py` has no network deps / no brokerage paths | ✅ Verified | `import inspect; getsource(simbroker)` scanned for `import alpaca/requests/urllib/http` — none (`test_simbroker_has_no_network_imports`). Only subprocess call is local `check.py` (stdlib, offline). No `TradingClient` exists in the module |
| 2 | Every sim order passes `risk_gate()` | ✅ Verified | Single fill path in `sim()`: pending → `risk_gate` → `fill` only on `PASS`. `test_risk_gate_blocks_oversize_order` proves a BLOCK produces zero position change |
| 3 | Risk subprocess failure modes | ✅ Tested | Missing script → BLOCK (`test_risk_gate_missing_script`); malformed JSON stdout → BLOCK (`test_risk_gate_garbage_output`); 30s timeout → BLOCK (`test_risk_gate_timeout`). All fail closed |
| 4 | Atomic persistence + corrupt recovery | ✅ Tested | `save()` writes tmp + `os.replace` (atomic rename). `test_corrupt_state_recovers`: invalid JSON → quarantined to `state.corrupt`, fresh state init, no crash. `test_stray_tmp_file_ignored`: crash-mid-save leftovers don't affect state |
| 5 | Stale-price fills | ✅ Fixed + tested | Pending orders now expire if the next available bar is >4 calendar days after the signal (a "next open" market order is meaningless a week later). Recorded in `orders.jsonl` as `blocked` with `expired:` reason (`test_stale_pending_expires`) |
| 6 | Pending processed exactly once after restart | ✅ Verified | `test_sim_state_survives_restart` (pending reloads from disk) + `test_sim_restart_no_duplicate_fill` (fill once, rerun same day = no second order) |
| 7 | AAPL/MSFT runs = data retrieval + sim processing only | ✅ Confirmed | `sim`/`sim_all` never construct `TradingClient`. `test_sim_never_touches_broker` monkeypatches `trading_client` to raise — sim completes anyway. Only market-data API used (`StockHistoricalDataClient`); no order endpoints reachable from the sim path |
| 8 | Alpaca paper isolated from offline engine | ✅ Verified | alpaca-py is only imported/constructed in `bot.py` (`trade`, `status`, `bars` default fetch). `simbroker.py` + `dashboard.py` contain no alpaca code. `PAPER_URL` pin + `PK` assert unchanged (`test_paper_only`) |
| 9 | Duplicate Markdown separator rows | ✅ Verified — no duplicates exist | Programmatic scan of all 10 `.md` files: every table has exactly one `\| --- \|` separator under its header; no adjacent separator rows anywhere. Earlier report of duplication was a false read |
| 10 | Both suites re-run | ✅ Done | 25/25 ours (12.3s, offline) · 175/175 theirs (0.18s, fixtures) |

## Changes made during verification

1. `sim()` — pending orders older than 4 calendar days now **expire** instead of
   filling at a stale open (`test_stale_pending_expires` covers the gap-bar case).
2. `risk_gate()` — `CHECK_PY` missing → BLOCK; `subprocess.TimeoutExpired` → BLOCK.
3. `SimBroker.__init__` — corrupt `state.json` quarantined to `state.corrupt`
   instead of crashing on restart.

## Outstanding issues / accepted limits

- **Concurrent same-strategy runs**: JSON state assumes a single writer per
  `sim/<id>/` dir. Different strategies are isolated; same-strategy parallelism
  is not supported (would need file locking — documented, not built).
- **Risk-gate fail-closed breadth**: unparseable output/timeout/missing script all
  BLOCK. If `check.py` itself has a bug that *passes* bad orders, the gate can't
  catch it — mitigated by the repo's own 175-test suite.
- **Cron scheduling** still external (documented in `MILESTONE_3_REPORT.md`);
  idempotency makes any cadence safe, but no native scheduler exists yet.
- **`trade` path**: submits real paper orders (explicit command only, risk-gated).
  Unchanged and intentional — it is the paper-trading path, not the sim path.

## Acceptance status

**Milestone 3: VERIFIED.** All ten checklist items pass with executed-test
evidence. Ready for Milestone 4 (control-center dashboard).
