# POSTGRES_MIGRATION_PLAN.md — Milestone 9 (approved decision: self-managed PostgreSQL)

**Status: plan for review — nothing implemented, nothing deleted.**
DB decision confirmed by user: self-managed PostgreSQL, no Supabase.
Connection via `DATABASE_URL` env var; driver `psycopg` v3; schema in
`db/schema.sql` (single versioned file, no ORM, no migration framework — one
schema, applied once; later changes get `db/NNN_*.sql` files).

## 1. Persistence audit — every file the bot writes

| path | contents | migrate? |
|---|---|---|
| `sim/<id>/state.json` | cash, positions, last_bar, pending, equity[], prices, q2u, paused, needs_recovery | yes — split across tables |
| `sim/<id>/orders.jsonl` | every fill/reject/block/expired record | yes → `sim_orders` |
| `sim/<id>/ledger.jsonl` | cash events (deposit, fills) | yes → `sim_ledger` |
| `sim/<id>/risk.jsonl` | risk-gate verdict history | yes → `risk_checks` |
| `sim/<id>/recovery.log` + `state.corrupt` | corruption quarantine | archive as-is (one-off events) |
| `sim/analysis.jsonl` | explainable decisions, dedupe on (source, instrument, candle_ts) | yes → `analysis_records` |
| `sim/runs.jsonl` | daily run outcomes | yes → `run_batches` |
| `runs/backtest-*.json` | backtest result docs | yes → `backtests` |
| `config.json` | CFG + strategies[] | **stays a file** (config, not results); `strategies` table mirrors it for FK integrity |
| `instruments.json`, `trader/config.json` | registry + risk limits | stays files — config, not data |
| `sim/<id>/state.lock`, `state.tmp`, `orders.json`, `prices.json`, `portfolio.json`, `broker_state.json`, `risk.json` | locks + risk-checker temp inputs | **transient — never migrated** |
| `sim/bot.log` | text log | stays a file |

Current counts: 5 strategies, ~17 analysis records, a handful of ledger/backtest
rows — total migration volume is trivially small.

## 2. Schema mapping

`db/schema.sql` is the full DDL. Mapping, file → table:

| JSON/JSONL field | destination |
|---|---|
| `state.cash`, `last_bar`, `paused`, `needs_recovery` | `sim_accounts` columns |
| `state.prices{}`, `state.q2u{}` | `sim_accounts.marks`, `.q2u` (JSONB — last mark only) |
| `state.pending` | `sim_pending_orders` row (PK strategy_id = max-one invariant) |
| `state.positions{sym}` | `sim_positions` (status open/closed, full lifecycle cols) |
| `state.equity[]` | `sim_equity` (PK strategy_id+date) |
| `orders.jsonl` line | `sim_orders` row (id/uuid PK, pnl, reason, q2u, risk_reasons) |
| `ledger.jsonl` line | `sim_ledger` row |
| `risk.jsonl` line | `risk_checks` row |
| `analysis.jsonl` line | `analysis_records` (UNIQUE source+instrument+interval+candle_ts) |
| `runs.jsonl` line | `run_batches` row |
| `runs/backtest-*.json` | `backtests` (full JSONB doc + list columns) |

No information is dropped: everything queryable stays a column, the rest rides
in JSONB, and original ids/timestamps are preserved verbatim.

## 3. Transactional order & position updates (replaces atomic-file-write + flock)

`SimBroker.fill` becomes one transaction:

```
BEGIN;
SELECT ... FROM sim_accounts WHERE strategy_id=$1 FOR UPDATE;  -- was state.lock
INSERT INTO sim_orders (id, ...) VALUES (...);                 -- dup id → abort = idempotency
INSERT/UPDATE/DELETE sim_positions ...;                        -- signed-qty logic unchanged
INSERT INTO sim_ledger ...;
UPDATE sim_accounts SET cash=..., last_bar=..., marks=..., q2u=...;
COMMIT;
```

- Order+position+cash+ledger commit or abort **together** — the file model
  could leave orders.jsonl written but state.json unwritten on a crash.
- `SELECT FOR UPDATE` on the account row serializes one strategy; different
  strategies never block each other (same isolation as per-dir locks).
- API reads run under MVCC — no read locks anywhere.
- `one_open_position` partial unique index makes double-opens impossible even
  under a code bug; a second `INSERT ... status='open'` raises.

## 4. Idempotency & concurrency at the DB level

| file-era mechanism | DB replacement |
|---|---|
| `state.lock` flock | `FOR UPDATE` on sim_accounts row |
| `last_bar` string compare | same check inside the fill tx |
| pending order uuid reused as fill id | `sim_orders.id` PK — duplicate insert aborts |
| `equity[]` date guard | `sim_equity` PK + `ON CONFLICT DO UPDATE` |
| `_an_keys` per-process dedupe (leaky cross-process) | `analysis_records` UNIQUE + `ON CONFLICT DO NOTHING` |
| one pending per strategy | `sim_pending_orders` PK = strategy_id |
| atomic tmp→rename | transaction atomicity |

The analysis-log cross-process append hole closes for free — the constraint
lives in the DB, not in process memory.

## 5. Code seam — engine and API unchanged

`SimBroker` keeps its public surface (`fill`, `equity`, `portfolio_json`,
`save`, `close`, `placed_today`). Storage goes behind a small backend:

- `simbroker.py` gains a `store=` seam; `FileStore` (current behavior,
  unchanged) and `PgStore` (transactional SQL above).
- Selected by `SIM_STORAGE=file|pg` env (default `file` during transition).
- `server.py` `_state`/`_orders`/`_equity` readers get the same seam — reads
  go through the store, not raw files, so cutover is one flag.
- `bot.py` `log_analysis` / `bars` readers get a matching insert/read seam.
- Risk-checker temp files stay files — the checker is a subprocess that reads
  files; its *results* are what get persisted to `risk_checks`.

## 6. Migration plan (phases, each reversible)

**Phase 0 — provision.** `createdb tradingbot`; `psql $DATABASE_URL -f
db/schema.sql`. Local dev only; production VPS repeats the same two commands.
Verify: `SELECT count(*)` per table = 0.

**Phase 1 — importer.** `migrate_to_pg.py` (new, one-off): walks every
`sim/<id>/` + `sim/analysis.jsonl` + `sim/runs.jsonl` + `runs/backtest-*.json`
+ `config.json` strategies → INSERT ... ON CONFLICT DO NOTHING. Idempotent —
safe to re-run. Emits a reconciliation report: per-table row counts, per-
strategy cash/position parity vs state.json, equity-point counts.

**Phase 2 — verify.** Gate checks (all must pass before any cutover):
- every table count matches its source line count;
- cash + open positions identical per strategy;
- equity series identical per (strategy,date);
- zero constraint violations on import.

**Phase 3 — cutover on dev, verified daily.** Run sims with `SIM_STORAGE=pg`;
after each run re-run the importer (idempotent) and compare: DB cash,
positions, equity, order counts vs the file store's last known state plus new
orders. Mismatch = rollback to `SIM_STORAGE=file`; nothing is lost either way
because files are still present and authoritative.

**Phase 4 — cutover.** `SIM_STORAGE=pg` everywhere (bot + server); files kept
frozen in place as backup. Monitor one full sim cycle.

**Phase 5 — archive.** After ≥7 clean days + verified reconciliation, move
`sim/` to `sim-archive-YYYYMMDD/` outside the repo. **Files are never deleted
by this plan — only moved, and only after independent verification** (per
instruction).

Rollback at any phase ≤4: unset `SIM_STORAGE` — FileStore untouched.

## 7. Backup & recovery

- **Backup**: nightly `pg_dump -Fc tradingbot > backups/tradingbot-YYYYMMDD.dump`
  (cron one-liner; VPS already has cron). Retain 14 days. During transition the
  frozen JSON files are a second, independent backup.
- **Recovery**: `createdb` + `pg_restore`; state re-derivable since every
  record is immutable-ish (orders/ledger are append-only streams, positions
  are the only mutable rows and are rewritten per-fill).
- **Corruption**: `needs_recovery` flag and `state.corrupt` quarantine concept
  carry over — a failed import flags the account row and blocks its sims
  (same gate as today).

## 8. Verification checklist (execution phase)

- [ ] schema applies clean on empty DB
- [ ] importer idempotent (run twice → identical counts)
- [ ] per-strategy cash/positions/equity parity vs files
- [ ] fill tx: crash-injected mid-tx leaves no partial order/position
- [ ] concurrent two-strategy sims don't block or interleave
- [ ] duplicate fill id rejected by PK
- [ ] duplicate analysis record absorbed by UNIQUE
- [ ] API endpoints return identical payloads pre/post cutover
- [ ] full pytest suite green under `SIM_STORAGE=pg`
- [ ] `pg_dump`/`pg_restore` round-trip verified

## 9. Explicit non-goals

- No Supabase or hosted DB (confirmed).
- No real-brokerage persistence — simulation tables only.
- No schema for instruments/risk config — config stays files.
- No ORM — `psycopg` + SQL, matching the codebase's dependency-light style.
