# Integration Audit — trader-skill × Trading_Bot

Date: 2026-11-19 · Auditor: Devin · Repo: `trader-skill/` @ main (Jakeschincariol/trader-skill)

## 1. Existing project architecture

| File | Role |
| --- | --- |
| `bot.py` | MA-crossover strategy + backtest (no-lookahead, costs, metrics) + paper trade + status |
| `config.json` | symbol, MA periods, qty, cash, costs |
| `test_bot.py` | 8 deterministic tests (synthetic datasets) |
| `mcp_validate.py` | Alpaca MCP connectivity validation (standalone) |
| `ALPACA_MCP_REPORT.md` | MCP integration report |
| `.env` | Paper API keys (mode 600, gitignored) |
| `~/.config/devin/mcp_config.json` | alpaca MCP server entry (read-only toolsets) |
| `trader-skill/` | upstream clone (reference + tests) |
| `.devin/skills/trader-*` | 11 installed skills (copies) |

## 2. What trader-skill actually is

Not a library — a **file-pipeline** of 11 single-file stdlib CLIs (~310–1030 lines each)
that communicate exclusively through `trader/*.json` files in the working directory:

```
copycat ──► targets.json ──► budget ──► orders.json ──► risk ──► state/risk.json
                                        ▲                      (verdicts + fingerprints)
                       rebalance ───────┤                          │
                       tax ─────────────┘                          ▼
alerts ──► prices.json ──► (budget/risk/screener read it)   broker ──► state/broker.json
analyst ──► metrics.json ──► screener ──► shortlist.json       + portfolio.json (fills)
news/pelosi ──► standalone research feeds
```

Key mechanisms verified in source:

- **Order fingerprint** (`check.py` / `ticket.py`): SHA-256[:16] over the exact order JSON.
  A verdict binds to *that exact order* — edit the order and the approval no longer applies.
- **Approval gate** (`ticket.py`): an order is READY only if risk passed it *today* and
  nobody decided on it. `approve` rejects "yes to all", "ok", and yes-answers naming a
  different symbol/amount. Output is the literal Alpaca `place_stock_order` payload.
- **Batch risk checks**: orders evaluated in file order as if each prior order filled —
  catches batches that pass individually but break limits together.

## 3. Test results (actually executed)

| Suite | Command | Result |
| --- | --- | --- |
| trader-skill | `python3 -m unittest discover -s tests -t tests` | **175/175 PASS**, 0.22s, fully offline (fixtures) |
| ours | `uv run test_bot.py` | **8/8 PASS** |
| trader-risk CLI | `check.py --help` | runs |
| trader-broker CLI | `ticket.py --help` | runs |

## 4. Dependencies & data sources

| Module | Network source | Deps beyond stdlib |
| --- | --- | --- |
| alerts | Yahoo chart API (unofficial), stooq CSV; NYSE calendar hardcoded | none |
| analyst | SEC XBRL companyfacts/submissions | none |
| broker | none (pure ticket/approval/portfolio writes) | none |
| budget | none (math on targets/config/prices) | none |
| copycat | SEC EDGAR | none |
| news | Yahoo RSS, SEC EDGAR atom | none |
| pelosi | House Clerk ZIP/PDF | **`pdftotext` (poppler) — only external dep in the pack** |
| rebalance | none | none |
| risk | none | none |
| screener | none (reads metrics.json / CSV / prices.json) | none |
| tax | none | none |

## 5. Duplicated responsibilities with our bot

| Overlap | Ours | Theirs | Resolution |
| --- | --- | --- | --- |
| Position sizing | fixed `qty` in config | `trader-budget` (budget %, caps, buffer) | adopt theirs — strictly better |
| Order validation | none (sell-capped only) | `trader-risk` (9 checks + fingerprint) | adopt theirs |
| Order approval | none | `trader-broker` ticket workflow | adopt pattern, keep auto-approve OFF in sim |
| Market data | Alpaca `alpaca-py` (paid-grade, keyed) | Yahoo/stooq (free, unofficial) | keep Alpaca; theirs optional fallback |
| Prices file | n/a | `trader/prices.json` | our data layer can write it to feed their tools |

No overlap in: news, analyst, copycat, pelosi, screener, tax, alerts, rebalance.

## 6. Security & isolation findings

1. **`ticket.py` output is a live-fire payload.** It emits the exact JSON for Alpaca's
   `place_stock_order`. Isolation must come from *us*: never wire its output to a
   live-keyed client, keep `paper=true` in `trader/config.json`, and keep the human
   approval step — it is the designed safety gate, not an inconvenience.
2. **JSON state has no locking** — single-writer, single-cwd assumption. Two concurrent
   runs can corrupt `portfolio.json`/`orders.json`. Acceptable for a single-user sim;
   flag for any future scheduling.
3. **`trader/` state is cwd-relative** — running tools from a different directory
   silently reads/writes a different account. Always run from project root.
4. **Unofficial data sources** (Yahoo) can break or return delayed/stale quotes —
   never let them drive order prices when Alpaca data is available.
5. **`check.py` asset validation is US equity/ETF only** — crypto and forex symbols are
   rejected by design. Fine for this project.
6. **SEC user-agent still unset** — SEC-reading tools (analyst, copycat, news, pelosi)
   refuse to run until `trader/config.json` gets a real `sec_user_agent`.
7. **Pelosi data is disclosure-lagged** (up to 45 days) — research only, never signals.
8. **Credentials**: pack needs none (public data); our keys remain in `.env` only.

## 7. Verdict

Integration is worthwhile **as a supporting pipeline, not a merge**. The file-based
contract means we integrate by *writing their input files*, not importing their code.
Highest-value adoptions: `trader-risk` (order gate), `trader-budget` (sizing),
`trader-broker` (approval pattern), `trader-alerts` (prices.json + market calendar).
