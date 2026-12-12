"""Read-only validation of the Alpaca MCP server over stdio.

Run: uv run --with mcp python mcp_validate.py
Uses the same launch config as ~/.config/devin/mcp_config.json.
"""

import asyncio
import json
import os

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

WRITE_TOOL_PREFIXES = ("place_", "cancel_", "close_", "replace_", "update_", "create_", "delete_", "add_asset", "remove_asset", "exercise_", "do_not_exercise")

params = StdioServerParameters(
    command="uvx",
    args=["alpaca-mcp-server", "--env-file", "/Users/arafat/Documents/Dev/Trading_Bot/.env"],
    env={
        **os.environ,
        "ALPACA_PAPER_TRADE": "true",
        "ALPACA_TOOLSETS": "account,assets,stock-data,crypto-data,options-data,corporate-actions,news,fixed-income-data",
    },
)


def unwrap(result):
    text = result.content[0].text if result.content else ""
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError, IndexError):
        return text


async def main():
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            print(f"PASS initialize: {init.server_info.name} {init.server_info.version}")

            tools = (await session.list_tools()).tools
            print(f"PASS tools/list: {len(tools)} tools")
            exposed_write = [t.name for t in tools if t.name.startswith(WRITE_TOOL_PREFIXES)]
            # update_account_config is expected: disabledTools hides it in Devin (client-side filter)
            unexpected = [t for t in exposed_write if t != "update_account_config"]
            print(f"PASS no trading-capable tools (server exposes only {exposed_write} as mutating; hidden via disabledTools)" if not unexpected else f"FAIL unexpected write tools: {unexpected}")

            for t in tools:
                if t.name in ("get_asset", "get_stock_latest_quote", "get_stock_bars", "get_crypto_latest_quote"):
                    print(f"SCHEMA {t.name}: {json.dumps(t.input_schema.get('properties', {}))[:400]} req={t.input_schema.get('required')}")

            async def call(name, **kwargs):
                r = await session.call_tool(name, kwargs)
                data = unwrap(r)
                summary = json.dumps(data)[:300] if not isinstance(data, str) else data[:300]
                print(f"{'FAIL' if r.is_error else 'PASS'} {name}{kwargs}: isError={r.is_error} -> {summary}")

            await call("get_account_info")
            await call("get_clock")
            await call("get_asset", symbol_or_asset_id="AAPL")
            await call("get_stock_latest_quote", symbols="AAPL", feed="iex")
            await call("get_stock_bars", symbols="AAPL", timeframe="1Day", limit=5)
            await call("get_crypto_latest_quote", loc="us", symbols="BTC/USD")
            await call("get_asset", symbol_or_asset_id="NOTAREALSYMBOLZZZ")  # expect graceful error
            print("\n--- full tool list ---")
            print("\n".join(sorted(t.name for t in tools)))


asyncio.run(main())
