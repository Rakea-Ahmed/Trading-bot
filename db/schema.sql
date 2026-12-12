-- PostgreSQL schema for the Trading Bot simulation engine (Milestone 9).
-- Draft v2 for review — apply with: psql $DATABASE_URL -f db/schema.sql
--
-- Money: NUMERIC, never float. Two-column imports: normalized columns for
-- queries + `raw` JSONB preserving the original JSON/JSONL record verbatim
-- (lossless verification against source files). Imported records carry a
-- deterministic `source_ref` ("<path>:<line>" or "<path>") UNIQUE key, so a
-- re-run of the importer can never duplicate a record and every row can be
-- traced back to its exact source line.

BEGIN;

-- ---------------------------------------------------------------- config
CREATE TABLE IF NOT EXISTS strategies (               -- mirrors config.json strategies[]
    id              TEXT PRIMARY KEY,                 -- "eurusd-10-30"
    symbol          TEXT NOT NULL,
    instrument      TEXT,
    fast            INT  NOT NULL,
    slow            INT  NOT NULL,
    qty             NUMERIC NOT NULL,
    cash            NUMERIC NOT NULL,                 -- starting virtual cash
    slippage_bps    NUMERIC DEFAULT 0,
    commission      NUMERIC DEFAULT 0,
    spread_bps      NUMERIC DEFAULT 0,
    stop_loss_pct   NUMERIC,
    take_profit_pct NUMERIC,
    trailing_pct    NUMERIC,
    max_holding_days INT,
    short           BOOLEAN NOT NULL DEFAULT FALSE,
    config          JSONB NOT NULL,                   -- complete original strategy record
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ------------------------------------------------------------ sim engine
-- Mutable per-strategy account row. SELECT ... FOR UPDATE on this row is the
-- per-strategy serialization that replaces state.lock.
CREATE TABLE IF NOT EXISTS sim_accounts (
    strategy_id     TEXT PRIMARY KEY REFERENCES strategies(id),
    cash            NUMERIC NOT NULL,
    last_bar        DATE,
    paused          BOOLEAN NOT NULL DEFAULT FALSE,
    needs_recovery  BOOLEAN NOT NULL DEFAULT FALSE,
    marks           JSONB NOT NULL DEFAULT '{}'::jsonb,  -- {symbol: last_price}
    q2u             JSONB NOT NULL DEFAULT '{}'::jsonb,  -- {symbol: quote→USD rate}
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Max one open row per (strategy, symbol): partial unique index is the
-- DB-level guarantee the file model only had while holding its flock.
CREATE TABLE IF NOT EXISTS sim_positions (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    strategy_id     TEXT NOT NULL REFERENCES strategies(id),
    symbol          TEXT NOT NULL,
    side            TEXT NOT NULL CHECK (side IN ('long','short')),
    qty             NUMERIC NOT NULL CHECK (qty > 0),
    avg_cost        NUMERIC NOT NULL,
    entry_price     NUMERIC,
    entry_date      DATE,
    entry_ts        TIMESTAMPTZ,
    sl              NUMERIC,
    tp              NUMERIC,
    peak            NUMERIC,
    status          TEXT NOT NULL DEFAULT 'open'
                    CHECK (status IN ('open','closed')),
    opened_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    closed_at       TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_position
    ON sim_positions (strategy_id, symbol) WHERE status = 'open';

-- At most one pending order per strategy (same invariant as state.pending).
CREATE TABLE IF NOT EXISTS sim_pending_orders (
    strategy_id     TEXT PRIMARY KEY REFERENCES strategies(id),
    id              TEXT NOT NULL,                    -- pending uuid (10 hex)
    side            TEXT NOT NULL CHECK (side IN ('buy','sell')),
    qty             NUMERIC NOT NULL,
    signal_date     DATE NOT NULL,
    reason          TEXT NOT NULL DEFAULT 'signal',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- The orders.jsonl stream. id is the order uuid: a duplicate fill INSERT
-- fails on PK = DB-level idempotency (replaces in-process dedupe).
-- Statuses observed in code: filled | blocked | expired | rejected: <why>.
CREATE TABLE IF NOT EXISTS sim_orders (
    id              TEXT PRIMARY KEY,
    strategy_id     TEXT NOT NULL REFERENCES strategies(id),
    ts              TIMESTAMPTZ NOT NULL,
    date            DATE,
    side            TEXT NOT NULL CHECK (side IN ('buy','sell')),
    symbol          TEXT NOT NULL,
    qty             NUMERIC NOT NULL CHECK (qty >= 0),
    price           NUMERIC,
    commission      NUMERIC NOT NULL DEFAULT 0,
    q2u             NUMERIC NOT NULL DEFAULT 1,
    pnl             NUMERIC,
    reason          TEXT CHECK (reason IS NULL OR reason IN
                    ('signal','stop_loss','take_profit','trailing_stop',
                     'max_holding','manual_close')),
    status          TEXT NOT NULL CHECK (status IN ('filled','blocked','expired')
                    OR status LIKE 'rejected:%'),
    cash_after      NUMERIC,
    risk_reasons    JSONB,
    source_ref      TEXT UNIQUE,                      -- import dedup key
    raw             JSONB                               -- original record verbatim
);
CREATE INDEX IF NOT EXISTS sim_orders_lookup
    ON sim_orders (strategy_id, date) WHERE status = 'filled';

-- Streams without their own ids get a deterministic source_ref dedup key:
-- "<path>:<line-number>" (jsonl) or "<path>" (single-doc json). Re-importing
-- the same file is a no-op; a DOCTORED re-import still can't create dup rows.
CREATE TABLE IF NOT EXISTS sim_ledger (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    strategy_id     TEXT NOT NULL REFERENCES strategies(id),
    ts              TIMESTAMPTZ NOT NULL,
    event           TEXT NOT NULL,
    amount          NUMERIC NOT NULL,
    cash_after      NUMERIC NOT NULL,
    source_ref      TEXT UNIQUE,
    raw             JSONB
);

-- Keyed on ts, not date — intraday marks must not overwrite each other.
CREATE TABLE IF NOT EXISTS sim_equity (
    strategy_id     TEXT NOT NULL REFERENCES strategies(id),
    ts              TIMESTAMPTZ NOT NULL,
    date            DATE NOT NULL,
    equity          NUMERIC NOT NULL,
    PRIMARY KEY (strategy_id, ts)
);
CREATE INDEX IF NOT EXISTS sim_equity_date ON sim_equity (strategy_id, date);

-- Verdicts observed in trader-risk/check.py: PASS | BLOCK.
CREATE TABLE IF NOT EXISTS risk_checks (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    strategy_id     TEXT NOT NULL REFERENCES strategies(id),
    ts              TIMESTAMPTZ NOT NULL DEFAULT now(),
    verdict         TEXT NOT NULL CHECK (verdict IN ('PASS','BLOCK')),
    reasons         JSONB NOT NULL DEFAULT '[]'::jsonb,
    order_payload   JSONB NOT NULL,                   -- the order as submitted
    meta            JSONB,
    source_ref      TEXT UNIQUE,
    raw             JSONB
);

-- -------------------------------------------------------------- analysis
-- sim/analysis.jsonl — UNIQUE IS the dedupe (replaces per-process _an_keys,
-- which could duplicate across bot + server writers).
CREATE TABLE IF NOT EXISTS analysis_records (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ts              TIMESTAMPTZ NOT NULL,
    source          TEXT NOT NULL,                    -- "watch" | strategy id
    instrument      TEXT NOT NULL,
    interval        TEXT NOT NULL DEFAULT '1d',
    candle_ts       TEXT NOT NULL DEFAULT '',
    ok              BOOLEAN NOT NULL,
    decision        TEXT,
    rating          TEXT,
    trend           TEXT,
    strength        TEXT,
    score           NUMERIC,
    prev_close      NUMERIC,
    supporting      JSONB,
    conflicting     JSONB,
    explanation     TEXT,
    strategy_signal TEXT,
    snapshot        JSONB,
    error           TEXT,
    source_ref      TEXT UNIQUE,
    raw             JSONB,
    UNIQUE (source, instrument, interval, candle_ts)
);

CREATE TABLE IF NOT EXISTS run_batches (              -- sim/runs.jsonl
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ts              TIMESTAMPTZ NOT NULL,
    strategies      JSONB NOT NULL,                   -- [{id, ok}...]
    source_ref      TEXT UNIQUE,
    raw             JSONB
);

CREATE TABLE IF NOT EXISTS backtests (                -- runs/backtest-*.json
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at      TIMESTAMPTZ NOT NULL,
    symbol          TEXT,
    fast            INT,
    slow            INT,
    config          JSONB NOT NULL,
    range           JSONB,
    result          JSONB NOT NULL,
    source_ref      TEXT UNIQUE,                      -- "runs/backtest-....json"
    raw             JSONB
);

-- -------------------------------------------------- migration bookkeeping
-- One row per importer run per source file: what was read, how much moved,
-- and a checksum — the reconciliation evidence survives in the DB itself.
CREATE TABLE IF NOT EXISTS migration_imports (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id          UUID NOT NULL,
    source_file     TEXT NOT NULL,
    source_sha256   TEXT NOT NULL,
    source_lines    INT NOT NULL,
    rows_inserted   INT NOT NULL,
    rows_skipped    INT NOT NULL,                     -- dedup hits on re-run
    started_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at     TIMESTAMPTZ,
    ok              BOOLEAN,
    notes           TEXT
);
CREATE INDEX IF NOT EXISTS migration_imports_run ON migration_imports (run_id);

COMMIT;
