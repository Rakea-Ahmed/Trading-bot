# Module Compatibility — trader-skill (11 modules)

Verdicts: **REUSE** (adopt as-is via file contract) · **ADAPT** (use with changes/wrappers) · **EXCLUDE** (skip for now)

| # | Module | What it does | Inputs → Outputs | Deps | Tests* | Verdict |
| --- | -------- | -------------- | ------------------ | ------ | -------- | --------- |
| 1 | `trader-risk` | 9 order checks (format, asset, blocked, size, position %, cash buffer, short, duplicates, daily limit) + order fingerprint + batch-aware verdicts | `orders.json`,`config.json`,`portfolio.json`,`prices.json`,`state/broker.json` → `state/risk.json` | stdlib | ✅ | **REUSE — highest value.** Gate between our signals and any order |
| 2 | `trader-budget` | Sizes target weights to a budget: cash buffer, per-position cap, min/max order, fractional or whole shares | `targets.json`,`config.json`,`prices.json` → `orders.json` | stdlib | ✅ | **REUSE** — replaces our fixed `qty` with portfolio-aware sizing |
| 3 | `trader-broker` | Order tickets, per-order human approval, fill → `portfolio.json` tax lots; emits exact Alpaca payload | `state/risk.json` + user yes/no → `state/broker.json`, `portfolio.json` | stdlib | ✅ | **ADAPT** — adopt ticket+fingerprint+approval pattern; output stays simulation-only |
| 4 | `trader-alerts` | Price alerts, quote fetch, NYSE market calendar | `alerts.json` → `prices.json` | stdlib; Yahoo/stooq (unofficial) | ✅ | **ADAPT** — reuse market-calendar logic; prefer Alpaca for price source |
| 5 | `trader-news` | Headlines + 8-K filings per held ticker, dedup state | ticker list/`portfolio.json` → alerts stdout | stdlib; Yahoo RSS + SEC | ✅ | **REUSE** — dashboard module; needs SEC user-agent |
| 6 | `trader-analyst` | Company financials from SEC XBRL (revenue, margins, growth) | ticker/CIK → `metrics.json` | stdlib; SEC only | ✅ | **REUSE** — research module; needs SEC user-agent |
| 7 | `trader-screener` | Rule-based ranking over metrics/CSV → shortlist | `metrics.json`/CSV, `rules.json`, `prices.json` → `shortlist.json` | stdlib | ✅ | **REUSE** — optional: feeds universe selection for the strategy |
| 8 | `trader-rebalance` | Drift vs target weights → rebalance `orders.json` | `portfolio.json`,`targets.json`,`prices.json` → `orders.json` | stdlib | ✅ | **REUSE** — pairs with budget when we hold multiple positions |
| 9 | `trader-tax` | Cost-basis lots, realized/unrealized P&L, harvest candidates | `portfolio.json`,`prices.json` → reports/`orders.json` | stdlib | ✅ | **REUSE (low priority)** — paper trading has no taxes; useful only if we simulate tax-aware selling |
| 10 | `trader-copycat` | 13F reverse-engineering → `targets.json` | SEC EDGAR → `targets.json` | stdlib; SEC only | ✅ | **REUSE (optional)** — alternative signal source; needs SEC user-agent |
| 11 | `trader-pelosi` | Congressional PTR trades (House Clerk disclosures) | Clerk ZIP/PDF → trades list | **`pdftotext`** + network | ✅ | **EXCLUDE for now** — only module needing an external binary; 45-day lag makes it research trivia |

\* All 175 repo tests pass offline (fixtures), verified 2026-11-19.

## Shared `trader/*.json` contract

| File | Written by | Read by |
| --- | --- | --- |
| `config.json` | user (budget ships example) | all |
| `targets.json` | copycat | budget, rebalance |
| `prices.json` | alerts | budget, risk, screener, tax |
| `orders.json` | budget, rebalance, tax | risk |
| `portfolio.json` | broker (`fill`) | risk, rebalance, tax, news |
| `metrics.json` | analyst | screener |
| `shortlist.json` | screener | user |
| `alerts.json` | user | alerts |
| `rules.json` | user | screener |
| `state/risk.json` | risk | broker |
| `state/broker.json` | broker | risk (duplicate check) |

## Integration conflicts to handle

1. **Working directory**: all paths are `trader/…` relative to cwd — run everything from project root.
2. **`config.json` clash**: our `config.json` (strategy params) vs their `trader/config.json` (risk limits). Different dirs — no collision, but keep the mental split: strategy config ≠ risk config.
3. **Order shapes**: our bot emits Alpaca `qty` market orders — already compatible with their `orders.json` format (`symbol`, `side`, `qty`/`notional`, `type`, `time_in_force`).
4. **`${CLAUDE_SKILL_DIR}`**: cosmetic; resolves to each skill's `.devin/skills/trader-*/` folder.
5. **Data freshness**: their price feeds (Yahoo/stooq) lag; order prices must come from Alpaca.
