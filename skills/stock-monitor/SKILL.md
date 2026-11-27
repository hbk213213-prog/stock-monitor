---
name: stock-monitor
description: "Use when monitoring stocks, ETFs, funds or crypto — quotes, holdings P&L, alerts."
version: 1.0.0
author: Hermes
license: MIT
---

# Stock Monitor — 行情监控

Multi-market watcher shipped with the `stock-monitor` plugin. Everything runs off
free public endpoints; no API keys needed.

## Tools (registered as the `stock_monitor` toolset)

| Tool | Use it for |
|---|---|
| `stock_quote` | Real-time quotes. Accepts many symbols in one call. |
| `stock_portfolio` | `view` (market value + P&L), `add`, `remove` |
| `stock_watchlist` | `list` / `add` / `remove` interest symbols |
| `stock_alerts` | `list` / `add` / `remove` price & day-change rules |
| `stock_search` | Resolve a Chinese/English name or partial code to symbols — **use this before adding anything the user names loosely** |
| `stock_kline` | Candlesticks: `intraday` / `1m` / `5m` / `15m` / `30m` / `60m` / `day` / `week` / `month`, with ma5/10/20/60 |
| `stock_monitor_run` | One monitoring pass: fires armed alerts, flags sharp moves |
| `stock_report` | Markdown report (`full` / `portfolio` / `watchlist`) |

## Symbol grammar

| Market | Forms |
|---|---|
| A股 | `600519`, `sh600519`, `000001`, `sz300750`, `688981`, `830799` (北交所) |
| 港股 | `hk00700`, `700.hk`, `00700` |
| 美股 | `AAPL`, `usAAPL`, `BRK.B` |
| 场内 ETF | same as A股 — `510300`, `159915`, `518880` (auto-detected as `etf`) |
| 场外基金 | `fund:000001` (daily NAV; intraday estimate when the endpoint allows) |
| 加密 | `BTC`, `ETH`, `btc/usdt`, `SOL-USD`, `ETHUSDT` |

Exchange is inferred from the code prefix. A 6-digit code with no matching
exchange falls back to an OTC fund.

## Workflow rules

- **Ask before adding holdings.** Money positions are the user's private data — when
  they say "I hold 200 shares of Moutai at cost 1600", confirm the symbol/shape and
  then call `stock_portfolio` with `action=add`. Never invent positions.
- **`buy=true` means an additional purchase.** Without it, `add` *overwrites* shares
  and cost. Use `buy=true` whenever they describe a new buy on an existing holding —
  it recomputes the weighted average cost.
- **Cost for OTC funds is NAV per unit**, not the total invested amount. If the user
  gives a total, divide by units first and say you did.
- **Alerts fire once.** A fired rule stays `fired` until re-armed. To re-arm, remove
  and re-add the rule (or call `stock_alerts` action `rearm`). Say this when the user
  wonders why a repeated condition did not notify.
- **Report losses accurately.** Chinese convention: red = up, green = down. The
  dashboard and reports already follow it; keep prose consistent.
- **Never add a symbol you guessed.** When the user says a company name, call
  `stock_search` first and confirm the market — 腾讯 exists as `hk00700` and `usTME`,
  宁德 as `300750` and `hk03750`. Picking silently is how wrong positions get booked.
- **Respect market hours.** A-share 09:30–11:30 / 13:00–15:00 (+08), HK
  09:30–12:00 / 13:00–16:00, US 21:30–04:00 (+08, DST varies). Outside hours quotes
  are last-close; say so rather than implying live movement.
- **Read the chart before describing a trend.** `stock_kline` returns real OHLC plus
  `ma`; quote the actual window high/low rather than approximating from quotes. For
  daily bars use `last_change_pct` (today vs yesterday), never `summary.change_pct`
  (which spans the whole window and looks huge).
- **K-line is rate-limited, not broken.** When it returns「数据源限流冷却中」, wait and
  retry; do not hammer it or retry in a loop — Tencent answers 501 to every kline
  request once tripped.

## Scheduled monitoring

`stock_monitor_run` is built for cron: compact JSON, `summary` field ready to
forward, alerts marked fired so the next run does not repeat them. It is
**market-hours aware** — outside trading hours it returns `stale: true`, skips
alert firing (prices have not moved since the last session), and the summary says
「当前休市」. Pass `ignore_hours: true` only when the user explicitly wants off-hours
evaluation.

```
schedule: "*/10 9-15 * * 1-5"
prompt:   "运行 stock_monitor_run，有异动或触发提醒就用中文简报，并说明对持仓的影响"
```

`cron-setup` on the CLI prints the same recipe. When nothing fires, keep the reply
to one line — a quiet market should not produce a wall of text.

## Other agents (MCP)

`hermes stock-monitor mcp` (or `python3 -m stock_monitor mcp`) serves the same tools
over MCP stdio using the shared state file at
`~/.hermes/plugin-data/stock-monitor/state.json`.

## Extending data sources

`providers.build_providers(config)` returns the chain
Tencent → EastMoney → fund NAV → Binance → OKX. To add a broker feed, write a class
with `name`, `markets`, and `fetch(syms) -> {raw_symbol: quote_dict}` and point
`config.custom_providers` at it (`{"module": ..., "class": ...}` or
`{"command": [...]}` expecting JSON). No core changes needed.
