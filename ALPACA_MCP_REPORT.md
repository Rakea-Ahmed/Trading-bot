# Alpaca MCP Server — Devin Integration Report

Date: 2026-11-18 · Environment: Devin Desktop (macOS, arm64) · Account: Alpaca **Paper Trading**

## 1. Integration architecture

```
Devin (MCP client)
   │ stdio + JSON-RPC
   ▼
uvx alpaca-mcp-server  (FastMCP 3.4.7, Python pkg)
   │ HTTPS
   ▼
Alpaca Trading API — paper endpoint (paper-api.alpaca.markets)
```

- **Transport:** stdio (local subprocess). No remote/hosted endpoint — Alpaca explicitly warns
  against exposing this server remotely with API keys.
- **Auth:** `ALPACA_API_KEY` / `ALPACA_SECRET_KEY` env vars. No OAuth.
- **Credentials location:** `~/Documents/Dev/Trading_Bot/.env` (mode 600, gitignored),
  loaded via the server's `--env-file` flag — **no secrets in the MCP config file**.

## 2. Configuration method

Added to `~/.config/devin/mcp_config.json` (user scope, mode 600, outside version control):

```json
"alpaca": {
  "command": "uvx",
  "args": ["alpaca-mcp-server", "--env-file", "/Users/arafat/Documents/Dev/Trading_Bot/.env"],
  "env": {
    "ALPACA_PAPER_TRADE": "true",
    "ALPACA_TOOLSETS": "account,assets,stock-data,crypto-data,options-data,corporate-actions,news,fixed-income-data"
  },
  "disabledTools": ["update_account_config"]
}
```

`.env` contains only `ALPACA_API_KEY` and `ALPACA_SECRET_KEY`.

## 3. Read-only enforcement (important limitation)

**Alpaca API keys are account-level — a paper key can always trade.** The server has no
read-only permission tier. Read-only is enforced in two layers:

1. **Server-side:** `ALPACA_TOOLSETS` excludes `trading`, `watchlists`, `locates` entirely —
   those tools never reach the MCP protocol. ✅ Verified: zero order/position/watchlist tools
   in `tools/list`.
2. **Client-side:** `disabledTools` hides `update_account_config`, the one mutating tool
   inside the `account` toolset (can't be excluded server-side without losing account reads).

Residual risk: if `ALPACA_TOOLSETS` is ever removed from config, full trading tools reappear
(still paper-only). Mitigate later with a permissions deny-list or a dedicated read-only key
when Alpaca offers one.

## 4. MCP tool inventory — 46 tools exposed

| Toolset | Tools (all read) |
| --- | --- |
| account | get_account_info, get_account_config, get_portfolio_history, get_account_activities, get_account_activities_by_type ~~update_account_config~~ (disabled) |
| assets | get_all_assets, get_asset, get_option_contracts, get_option_contract, get_calendar, get_clock, get_corporate_action_announcement(s) |
| stock-data | get_stock_bars, get_stock_quotes, get_stock_trades, get_stock_latest_bar/quote/trade, get_stock_snapshot, get_most_active_stocks, get_market_movers |
| crypto-data | get_crypto_bars, get_crypto_quotes, get_crypto_trades, get_crypto_latest_bar/quote/trade/orderbook, get_crypto_snapshot |
| options-data | get_option_bars, get_option_trades, get_option_latest_trade/quote, get_option_snapshot, get_option_chain, get_option_exchange_codes |
| corporate-actions | get_corporate_actions |
| news | get_news |
| fixed-income-data | get_fixed_income_latest_quotes |
| docs (bonus) | search_alpaca_docs, fetch_alpaca_doc, search_alpaca_api_specs, list_alpaca_api_endpoints, get_alpaca_endpoint_docs |

Not exposed (excluded toolsets): all `place_*_order`, `cancel_*`, `replace_*`, `close_*`,
`exercise_*`, watchlist CRUD, locate tools.

## 5. Validation results

Driver: `mcp_validate.py` (Python `mcp` client over stdio, same launch config as Devin).

| Test | Result |
| --- | --- |
| MCP initialization | ✅ Alpaca MCP Server 3.4.7 |
| Server connection (stdio) | ✅ |
| Tool discovery | ✅ 46 tools |
| Write-tool exclusion | ✅ only `update_account_config` (client-hidden) |
| Account info | ✅ real paper account returned |
| Market clock | ✅ `is_open: true`, correct next close |
| Symbol lookup (AAPL) | ✅ asset id + metadata |
| Latest quote (AAPL, iex) | ✅ ask ≈ $352.57 |
| Historical bars (AAPL 1Day) | ✅ OHLCV returned |
| Crypto quote (BTC/USD) | ✅ |
| Invalid symbol | ✅ graceful `isError` 404 — no crash |
| Trading/order execution | ⛔ not tested — tools not exposed (by design) |
| Live account | ⛔ disabled — `ALPACA_PAPER_TRADE=true`, paper keys (`PK…`) |

Parameter notes for future use: symbols are **comma-separated strings** (`symbols="AAPL"`),
not lists; `get_asset` takes `symbol_or_asset_id`; crypto data requires `loc` (e.g. `"us"`);
free-tier stock data works on `feed="iex"`.

## 6. Security observations

- Server wraps every tool response in `_alpaca_mcp_security` metadata marking output as
  untrusted data — prompt-injection awareness built in.
- Keys live only in `.env` (600, gitignored). MCP config contains no secrets.
- Paper vs live differs only by key + `ALPACA_PAPER_TRADE` — treat key rotation carefully.

## 7. Limitations

- No read-only key tier — read-only is policy config, not credential scope.
- `locates` toolset unsupported in paper mode (server limitation).
- Devin loads MCP servers at session start — this session predates the config, so the
  validation was run standalone. **Start a new Devin session to use the tools natively.**

## 8. Recommendations for Trading Bot architecture

- Viable as a **data-provider component**: `stock-data`/`crypto-data`/`options-data` toolsets
  give bars, quotes, snapshots, news — enough for `Alpaca MCP → Data Interface → Strategy
  Research → Simulator → Dashboard`.
- For strategy code, prefer the `alpaca-py` SDK directly for bulk historical pulls; MCP is
  better suited to agent/research flows than high-throughput pipelines.
- Keep the toolset allowlist in config under review — it's the only thing between the agent
  and paper-order tools.
