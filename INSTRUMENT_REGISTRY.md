# Instrument Registry — instruments.json

Resolution: `bot.instrument_of(key)` → strategy `instrument` field → registry id →
registry symbol → synthetic alpaca-stock fallback for unregistered US tickers.

## Active instruments

| Symbol | ID | Category | Provider | Provider symbol | Precision | Min qty | Spread (bps) |
|---|---|---|---|---|---|---|---|
| AAPL | aapl | stock | alpaca | AAPL | 2 | 1 | 0 |
| MSFT | msft | stock | alpaca | MSFT | 2 | 1 | 0 |
| SPY | spy | etf | alpaca | SPY | 2 | 1 | 0 |
| QQQ | qqq | etf | alpaca | QQQ | 2 | 1 | 0 |
| GLD | gld | etf | alpaca | GLD | 2 | 1 | 0 |
| EURUSD | eurusd | forex | yahoo | EURUSD=X | 5 | 1000 | 1.5 |
| GBPUSD | gbpusd | forex | yahoo | GBPUSD=X | 5 | 1000 | 2 |
| USDJPY | usdjpy | forex | yahoo | USDJPY=X | 3 | 1000 | 2 |
| USDCHF | usdchf | forex | yahoo | USDCHF=X | 5 | 1000 | 2 |
| AUDUSD | audusd | forex | yahoo | AUDUSD=X | 5 | 1000 | 2.5 |
| NZDUSD | nzdusd | forex | yahoo | NZDUSD=X | 5 | 1000 | 3 |
| USDCAD | usdcad | forex | yahoo | USDCAD=X | 5 | 1000 | 2.5 |
| EURGBP | eurgbp | forex | yahoo | EURGBP=X | 5 | 1000 | 2.5 |
| EURJPY | eurjpy | forex | yahoo | EURJPY=X | 3 | 1000 | 3 |
| GBPJPY | gbpjpy | forex | yahoo | GBPJPY=X | 3 | 1000 | 4 |
| XAUUSD | xauusd | metals | yahoo | GC=F | 2 | 1 | 3 |
| XAGUSD | xagusd | metals | yahoo | SI=F | 3 | 1 | 5 |

## Unsupported (registered, inactive — not fabricated)

| Symbol | Reason |
|---|---|
| XAUEUR | no verified provider symbol (XAU:EUR / XAUEUR=X absent on Yahoo; Alpaca has no metals) |
| XAGEUR | XAGEUR=X returns no data on Yahoo |

## Provider symbol notes

- **Forex**: Yahoo `=X` convention — verified live for all 10 pairs (2026-11-22).
- **Metals**: Yahoo has no spot XAUUSD/XAGUSD. CME front-month futures
  (`GC=F`, `SI=F`) are used as proxies — they track spot closely but carry
  roll/basis effects. Documented in MARKET_DATA_PROVIDER_REPORT.md.
- **Adding an instrument**: append an entry to `instruments.json` —
  id, symbol, name, category, base/quote, provider, provider_symbol, precision,
  min_qty, session, spread_bps, active. No code changes needed.
