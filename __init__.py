"""Stock market monitor plugin for Hermes Agent.

Multi-market quote watching (A-share / HK / US / ETFs / OTC public funds / crypto),
pluggable holdings portfolio, price + pct alert rules, interactive HTML dashboard,
MCP server for other agents, and a JSON/CLI interface.

Nothing here is imported for its side effects beyond ``register(ctx)``.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

PLUGIN_ID = "stock-monitor"


def _engine():
    from .core import engine  # noqa: WPS433 — lazy so imports stay cheap at load time
    return engine


def _json(payload) -> str:
    import json
    return json.dumps(payload, ensure_ascii=False, default=str)


# ───────────────────────────── tool handlers ─────────────────────────────

def _quote_tool(args, **_kw) -> str:
    eng = _engine()
    symbols = args.get("symbols") or []
    if isinstance(symbols, str):
        symbols = [s for s in symbols.replace(",", " ").split() if s]
    if not symbols:
        return _json({"ok": False, "error": "symbols is required, e.g. ['600519','hk00700','BTC']"})
    quotes = eng.quotes(symbols)
    return _json({"ok": True, "count": len(quotes), "quotes": quotes})


def _watchlist_tool(args, **_kw) -> str:
    eng = _engine()
    action = (args.get("action") or "list").lower()
    symbols = args.get("symbols") or []
    if isinstance(symbols, str):
        symbols = [s for s in symbols.replace(",", " ").split() if s]
    if action == "list":
        return _json({"ok": True, **eng.watchlist_view()})
    if action == "add":
        added = eng.watchlist_add(symbols, note=args.get("note", ""))
        return _json({"ok": True, "added": added, "watchlist": eng.watchlist_view()["watchlist"]})
    if action == "remove":
        removed = eng.watchlist_remove(symbols)
        return _json({"ok": True, "removed": removed, "watchlist": eng.watchlist_view()["watchlist"]})
    return _json({"ok": False, "error": f"unknown action {action!r}; use list|add|remove"})


def _portfolio_tool(args, **_kw) -> str:
    eng = _engine()
    action = (args.get("action") or "view").lower()
    if action == "view":
        return _json({"ok": True, **eng.portfolio_view()})
    if action == "add":
        return _json(eng.holding_upsert(
            symbol=args.get("symbol", ""),
            shares=args.get("shares"),
            cost=args.get("cost"),
            kind=args.get("kind"),
            name=args.get("name", ""),
            allow_buy=bool(args.get("buy")),
            note=args.get("note", ""),
        ))
    if action == "remove":
        return _json(eng.holding_remove(args.get("symbol", "")))
    return _json({"ok": False, "error": f"unknown action {action!r}; use view|add|remove"})


def _alert_tool(args, **_kw) -> str:
    eng = _engine()
    action = (args.get("action") or "list").lower()
    if action == "list":
        return _json({"ok": True, "alerts": eng.alert_list()})
    if action == "add":
        return _json(eng.alert_add(
            symbol=args.get("symbol", ""), op=args.get("op", ">"),
            price=args.get("price"), pct=args.get("pct"),
            note=args.get("note", ""),
        ))
    if action == "remove":
        return _json(eng.alert_remove(args.get("id")))
    return _json({"ok": False, "error": f"unknown action {action!r}; use list|add|remove"})


def _monitor_tool(args, **_kw) -> str:
    eng = _engine()
    return _json(eng.run_monitor(
        drop_pct=args.get("drop_pct"), spike_pct=args.get("spike_pct"),
        mark=bool(args.get("mark", True)),
        ignore_hours=bool(args.get("ignore_hours", False)),
    ))


def _kline_tool(args, **_kw) -> str:
    from . import klines
    symbol = (args.get("symbol") or "").strip()
    if not symbol:
        return _json({"ok": False, "error": "symbol is required"})
    data = klines.get(symbol, timeframe=args.get("timeframe") or "intraday",
                      limit=int(args.get("limit") or 120),
                      adjust=args.get("adjust") or "qfq")
    bars = data.get("bars") or []
    if args.get("max_bars"):
        data["bars"] = bars[-int(args["max_bars"]):]
    return _json({"ok": bool(bars), **data})


def _search_tool(args, **_kw) -> str:
    from .providers import search_instruments
    query = (args.get("query") or "").strip()
    if not query:
        return _json({"ok": False, "error": "query is required"})
    return _json({"ok": True, "results": search_instruments(query, int(args.get("limit") or 8))})


def _report_tool(args, **_kw) -> str:
    eng = _engine()
    return _json({"ok": True, "report": eng.markdown_report(kind=(args.get("kind") or "full"))})


# ───────────────────────────── registration ─────────────────────────────

SYMBOL_HELP = (
    "Symbol forms: A-share '600519' / 'sh600519' (Shenzhen 000001/300xxx/159xxx auto-detected), "
    "HK 'hk00700', US 'AAPL' / 'usAAPL', crypto 'BTC' / 'BTCUSDT', "
    "OTC fund 'fund:000001' (daily NAV), fund estimate 'fundgz:161725' if available."
)


def register(ctx) -> None:
    ctx.register_tool(
        name="stock_quote",
        toolset="stock_monitor",
        schema={
            "name": "stock_quote",
            "description": (
                "Get real-time quotes for stocks, ETFs, OTC funds and crypto across A-share, Hong Kong, "
                "US and crypto markets. " + SYMBOL_HELP
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "symbols": {
                        "type": "array", "items": {"type": "string"},
                        "description": "Symbols to quote, e.g. ['600519','hk00700','AAPL','BTC','fund:000001']",
                    },
                },
                "required": ["symbols"],
            },
        },
        handler=_quote_tool,
        emoji="📈",
        description="Multi-market real-time quotes",
    )

    ctx.register_tool(
        name="stock_watchlist",
        toolset="stock_monitor",
        schema={
            "name": "stock_watchlist",
            "description": "List, add or remove symbols on the interest watchlist. " + SYMBOL_HELP,
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "add", "remove"], "default": "list"},
                    "symbols": {"type": "array", "items": {"type": "string"}, "description": "For add/remove"},
                    "note": {"type": "string", "description": "Optional note for add"},
                },
            },
        },
        handler=_watchlist_tool,
        emoji="👀",
        description="Manage the market watchlist",
    )

    ctx.register_tool(
        name="stock_portfolio",
        toolset="stock_monitor",
        schema={
            "name": "stock_portfolio",
            "description": (
                "View the holdings portfolio with live P&L, or add/update/remove a holding. "
                "Cost is per-share price for OTC funds (i.e. NAV when bought). " + SYMBOL_HELP
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["view", "add", "remove"], "default": "view"},
                    "symbol": {"type": "string"},
                    "shares": {"type": "number", "description": "Shares/units (基金为份额)"},
                    "cost": {"type": "number", "description": "Average cost per share/unit"},
                    "kind": {"type": "string", "enum": ["stock", "etf", "fund", "crypto"],
                             "description": "Optional override; otherwise inferred from the symbol"},
                    "name": {"type": "string"},
                    "buy": {"type": "boolean", "description": "For add: add this as a new buy and recompute the weighted average cost"},
                    "note": {"type": "string"},
                },
                "required": ["action"],
            },
        },
        handler=_portfolio_tool,
        emoji="💼",
        description="Holdings portfolio and P&L",
    )

    ctx.register_tool(
        name="stock_alerts",
        toolset="stock_monitor",
        schema={
            "name": "stock_alerts",
            "description": (
                "Manage price/percentage alert rules. Each rule is either a price condition "
                "(op '>'|'<'|'>='|'<=' price) or a day-change condition (pct >= 5 / pct <= -3)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "add", "remove"], "default": "list"},
                    "id": {"type": "string", "description": "Rule id for remove"},
                    "symbol": {"type": "string"},
                    "op": {"type": "string", "enum": [">", "<", ">=", "<="], "default": ">"},
                    "price": {"type": "number", "description": "Absolute price threshold"},
                    "pct": {"type": "number", "description": "Day-change threshold in percent, e.g. -5 for a 5% drop"},
                    "note": {"type": "string"},
                },
            },
        },
        handler=_alert_tool,
        emoji="🔔",
        description="Price and percentage alerts",
    )

    ctx.register_tool(
        name="stock_search",
        toolset="stock_monitor",
        schema={
            "name": "stock_search",
            "description": (
                "Resolve a company/fund name or partial code into tradable symbols before adding "
                "it to the portfolio or watchlist. Handles Chinese names (e.g. '茅台', '沪深300'), "
                "codes, and pinyin."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Name, partial code, or pinyin"},
                    "limit": {"type": "integer", "default": 8},
                },
                "required": ["query"],
            },
        },
        handler=_search_tool,
        emoji="🔍",
        description="Find a symbol by name",
    )

    ctx.register_tool(
        name="stock_kline",
        toolset="stock_monitor",
        schema={
            "name": "stock_kline",
            "description": (
                "OHLC candlestick data with moving averages and a plain-language summary. "
                "Timeframes: 'intraday' (分时), '1m'/'5m'/'15m'/'30m'/'60m', 'day' (日K), "
                "'week' (周K), 'month' (月K). Covers A-share, HK, US, ETFs, indexes and crypto. "
                "Returns bars as {t, open, high, low, close, volume}, ma5/10/20/60, and a "
                "summary (window high/low/amplitude/change)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "e.g. 600519, hk00700, AAPL, BTC"},
                    "timeframe": {"type": "string", "default": "intraday",
                                  "description": "intraday | 1m | 5m | 15m | 30m | 60m | day | week | month"},
                    "limit": {"type": "integer", "default": 120, "description": "How many bars"},
                    "adjust": {"type": "string", "enum": ["qfq", "hfq", "none"], "default": "qfq",
                               "description": "Price adjustment for daily+ bars"},
                    "max_bars": {"type": "integer",
                                 "description": "Trim the returned bars to the last N (keeps replies small)"},
                },
                "required": ["symbol"],
            },
        },
        handler=_kline_tool,
        emoji="📊",
        description="Candlestick chart data",
    )

    ctx.register_tool(
        name="stock_monitor_run",
        toolset="stock_monitor",
        schema={
            "name": "stock_monitor_run",
            "description": (
                "Run one monitoring pass over the watchlist + holdings: evaluate alert rules, detect "
                "sharp moves beyond drop_pct/spike_pct, and return a compact findings payload. "
                "Designed for cron jobs. Outside trading hours it reports stale=true and does not "
                "re-fire alerts on unchanged prices (set ignore_hours=true to override)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "drop_pct": {"type": "number", "description": "Flag day drops worse than -N% (default from config, 5)"},
                    "spike_pct": {"type": "number", "description": "Flag day gains above +N% (default from config, 5)"},
                    "mark": {"type": "boolean", "default": True, "description": "Mark triggered alerts as fired"},
                    "ignore_hours": {"type": "boolean", "default": False,
                                     "description": "Ignore market-hours gating"},
                },
            },
        },
        handler=_monitor_tool,
        emoji="🛰️",
        description="One monitoring pass with alerts",
    )

    ctx.register_tool(
        name="stock_report",
        toolset="stock_monitor",
        schema={
            "name": "stock_report",
            "description": "Render a Markdown report of holdings P&L, watchlist and triggered alerts.",
            "parameters": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["full", "portfolio", "watchlist"], "default": "full"},
                },
            },
        },
        handler=_report_tool,
        emoji="📝",
        description="Markdown market report",
    )

    # Slash command inside a session: /stock [portfolio|watch|alerts|quote 600519,hk00700]
    ctx.register_command(
        name="stock",
        handler=_slash_stock,
        description="Quick market snapshot (portfolio + watchlist)",
        args_hint="[portfolio|watch|alerts|quote <symbols>]",
    )

    # ``hermes stock-monitor ...`` CLI — the agent-agnostic entry point.
    ctx.register_cli_command(
        name="stock-monitor",
        help="Watch stocks, ETFs, funds and crypto (quotes, portfolio, alerts, MCP server)",
        setup_fn=_cli_setup,
        handler_fn=_cli_dispatch,
        description=(
            "Stock/fund/crypto monitor. Subcommands: quote, portfolio, watch, alerts, monitor, "
            "report, dashboard, mcp, cron-setup. Everything also works without Hermes via "
            "`python3 -m stock_monitor`."
        ),
    )

    # Bundle the usage skill so the agent knows the conventions.
    skill = Path(__file__).parent / "skills" / "stock-monitor" / "SKILL.md"
    if skill.is_file():
        try:
            ctx.register_skill(
                name="stock-monitor",
                path=skill,
                description="Monitor A-share/HK/US/fund/crypto with stock_quote, stock_portfolio, stock_alerts.",
            )
        except Exception as exc:  # pragma: no cover - skill registration is best effort
            logger.debug("stock-monitor skill registration skipped: %s", exc)


# ───────────────────────────── slash command ─────────────────────────────

def _slash_stock(raw_args: str) -> str:
    eng = _engine()
    parts = (raw_args or "").split()
    sub = parts[0].lower() if parts else "portfolio"
    rest = parts[1:]
    if sub == "quote" and rest:
        syms = [s for s in ",".join(rest).replace(" ", ",").split(",") if s]
        rows = eng.quotes(syms)
        return "\n".join(
            f"{q.get('name') or q['symbol']} ({q['symbol']}): {q.get('price')} "
            f"{_fmt_pct(q.get('change_pct'))}{'  ' + q['error'] if q.get('error') else ''}"
            for q in rows
        )
    if sub in ("watch", "watchlist"):
        view = eng.watchlist_view()
        return eng.markdown_report(kind="watchlist")
    if sub == "alerts":
        rules = eng.alert_list()
        if not rules:
            return "还没有提醒规则。用 `stock_alerts` 工具添加。"
        return "\n".join(f"- `{r['id']}` {r['symbol']} {r.get('desc')} {r.get('state')}" for r in rules)
    return eng.markdown_report(kind="full")


def _coerce(raw: str) -> Any:
    """Turn a CLI ``key=value`` string into bool/number/list where it clearly is one."""
    low = raw.lower()
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if low in ("null", "none", ""):
        return None
    if "," in raw:
        return [p.strip() for p in raw.split(",") if p.strip()]
    for cast in (int, float):
        try:
            return cast(raw)
        except ValueError:
            continue
    return raw


def _fmt_pct(v) -> str:
    if v is None:
        return ""
    try:
        return f"{float(v):+.2f}%"
    except (TypeError, ValueError):
        return ""


# ───────────────────────────── CLI ─────────────────────────────

def _cli_setup(parser) -> None:
    import argparse

    subs = parser.add_subparsers(dest="stock_command")

    p_quote = subs.add_parser("quote", help="Real-time quotes")
    p_quote.add_argument("symbols", nargs="+", help="e.g. 600519 hk00700 AAPL BTC fund:000001")
    p_quote.add_argument("--json", action="store_true")

    p_pf = subs.add_parser("portfolio", help="Holdings with P&L")
    p_pf.add_argument("--json", action="store_true")

    p_watch = subs.add_parser("watch", help="Watchlist (list/add/remove)")
    p_watch.add_argument("action", nargs="?", default="list", choices=["list", "add", "remove"])
    p_watch.add_argument("symbols", nargs="*")
    p_watch.add_argument("--json", action="store_true")

    p_alerts = subs.add_parser("alerts", help="Alert rules")
    p_alerts.add_argument("action", nargs="?", default="list", choices=["list", "add", "remove"])
    p_alerts.add_argument("symbol", nargs="?")
    p_alerts.add_argument("--price", type=float)
    p_alerts.add_argument("--pct", type=float)
    p_alerts.add_argument("--op", default=">", choices=[">", "<", ">=", "<="])
    p_alerts.add_argument("--id")
    p_alerts.add_argument("--json", action="store_true")

    p_mon = subs.add_parser("monitor", help="One monitoring pass (cron-friendly)")
    p_mon.add_argument("--drop-pct", type=float, default=None)
    p_mon.add_argument("--spike-pct", type=float, default=None)
    p_mon.add_argument("--no-mark", action="store_true")
    p_mon.add_argument("--ignore-hours", action="store_true",
                       help="Fire alerts and flag moves even when every market is closed")
    p_mon.add_argument("--json", action="store_true")

    p_rep = subs.add_parser("report", help="Markdown report")
    p_rep.add_argument("--kind", default="full", choices=["full", "portfolio", "watchlist"])

    p_search = subs.add_parser("search", help="Resolve a name/partial code to symbols")
    p_search.add_argument("query", nargs="+")
    p_search.add_argument("--json", action="store_true")

    p_cfg = subs.add_parser("config", help="Show or change settings")
    p_cfg.add_argument("assignments", nargs="*", metavar="key=value",
                       help="e.g. monitor.drop_pct=3 currency=CNY")
    p_cfg.add_argument("--json", action="store_true")

    p_exp = subs.add_parser("export", help="Snapshot holdings/alerts")
    p_exp.add_argument("--format", default="json", choices=["json", "csv"])
    p_exp.add_argument("--out", default=None)

    p_imp = subs.add_parser("import", help="Restore a snapshot")
    p_imp.add_argument("path")
    p_imp.add_argument("--replace", action="store_true", help="Replace instead of merge")

    p_doc = subs.add_parser("doctor", help="Check state integrity and market hours")
    p_doc.add_argument("--json", action="store_true")

    p_prune = subs.add_parser("prune", help="Trim history/triggered lists")
    p_prune.add_argument("--points", type=int, default=None)
    p_prune.add_argument("--json", action="store_true")

    p_dash = subs.add_parser("dashboard", help="Write the HTML dashboard (static snapshot)")
    p_dash.add_argument("--out", default=None)
    p_dash.add_argument("--no-open", action="store_true")

    p_kline = subs.add_parser("kline", help="Candlestick data (分时/日K/周K/月K)")
    p_kline.add_argument("symbol")
    p_kline.add_argument("--tf", "--timeframe", default="intraday",
                         help="intraday|1m|5m|15m|30m|60m|day|week|month")
    p_kline.add_argument("--limit", type=int, default=120)
    p_kline.add_argument("--adjust", default="qfq", choices=["qfq", "hfq", "none"])
    p_kline.add_argument("--csv", action="store_true", help="Raw CSV instead of JSON")
    p_kline.add_argument("--json", action="store_true")

    p_serve = subs.add_parser("serve", help="Serve the dashboard with live refresh (SSE)")
    p_serve.add_argument("--port", type=int, default=8770)
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--interval", type=float, default=3.0,
                         help="Upstream refetch seconds (vendor ticks ~3s; lower gains nothing)")
    p_serve.add_argument("--no-open", action="store_true")
    p_serve.add_argument("--always", action="store_true",
                         help="Keep the fast cadence even when every market is closed")

    p_live = subs.add_parser("live", help="Background ticker: keep live.json fresh")
    p_live.add_argument("action", nargs="?", default="status",
                        choices=["start", "stop", "status", "run", "once"])
    p_live.add_argument("--interval", type=float, default=3.0)
    p_live.add_argument("--json", action="store_true")

    p_mcp = subs.add_parser("mcp", help="Run the MCP stdio server (for other agents)")
    p_mcp.add_argument("--transport", default="stdio", choices=["stdio", "http"])
    p_mcp.add_argument("--port", type=int, default=8765)

    subs.add_parser("status", help="Show config/data locations and counts")
    p_cron = subs.add_parser("cron-setup", help="Print a Hermes cron command for scheduled monitoring")
    p_cron.add_argument("--every", default="10", help="Interval minutes (trading hours)")

    parser.set_defaults(func=_cli_dispatch)


def _cli_dispatch(args) -> int:
    import json as _json_mod

    eng = _engine()
    sub = getattr(args, "stock_command", None) or "status"
    want_json = bool(getattr(args, "json", False))

    if sub == "quote":
        rows = eng.quotes(args.symbols)
        if want_json:
            print(_json_mod.dumps(rows, ensure_ascii=False, indent=2, default=str))
        else:
            _print_quote_table(rows)
        return 0

    if sub == "portfolio":
        view = eng.portfolio_view()
        if want_json:
            print(_json_mod.dumps(view, ensure_ascii=False, indent=2, default=str))
        else:
            print(eng.markdown_report(kind="portfolio"))
        return 0

    if sub == "watch":
        changed = None
        if args.action == "add":
            changed = {"ok": True, "added": eng.watchlist_add(args.symbols)}
        elif args.action == "remove":
            changed = {"ok": True, "removed": eng.watchlist_remove(args.symbols)}
        view = eng.watchlist_view()
        if want_json:
            # exactly one JSON document on stdout, always
            print(_json_mod.dumps({**(changed or {"ok": True}), **view},
                                  ensure_ascii=False, indent=2, default=str))
        else:
            if changed:
                print(_json_mod.dumps(changed, ensure_ascii=False))
            print(eng.markdown_report(kind="watchlist"))
        return 0

    if sub == "alerts":
        changed = None
        if args.action == "add":
            changed = eng.alert_add(args.symbol, op=args.op, price=args.price, pct=args.pct)
        elif args.action == "remove":
            changed = eng.alert_remove(args.id)
        rules = eng.alert_list()
        if want_json:
            print(_json_mod.dumps({**(changed or {"ok": True}), "alerts": rules},
                                  ensure_ascii=False, indent=2, default=str))
        else:
            if changed and not changed.get("ok"):
                print(changed.get("error"), file=sys.stderr)
            elif changed and changed.get("alert"):
                a = changed["alert"]
                print(f"✓ 已添加提醒 {a['id']}: {a['symbol']} {a.get('desc')}")
            elif changed and changed.get("removed"):
                print(f"✓ 已删除提醒 {changed['removed']}")
            print("\n".join(f"{r['id']}  {r['symbol']}  {r.get('desc')}  [{r.get('state')}]" for r in rules)
                  or "no alert rules")
        return 0 if not (changed and changed.get("ok") is False) else 1

    if sub == "monitor":
        res = eng.run_monitor(drop_pct=args.drop_pct, spike_pct=args.spike_pct,
                              mark=not args.no_mark,
                              ignore_hours=getattr(args, "ignore_hours", False))
        if want_json:
            print(_json_mod.dumps(res, ensure_ascii=False, indent=2, default=str))
        else:
            print(res.get("summary") or "no findings")
        return 0

    if sub == "search":
        from .providers import search_instruments
        results = search_instruments(" ".join(args.query))
        if want_json:
            print(_json_mod.dumps({"results": results}, ensure_ascii=False, indent=2))
        else:
            for r in results:
                print(f"{r['symbol']:<14}{str(r.get('name') or '')[:22]:<24}{r.get('type') or ''}")
            if not results:
                print("no matches")
        return 0

    if sub == "config":
        updates: dict[str, Any] = {}
        for item in args.assignments or []:
            key, sep, raw = item.partition("=")
            if not sep:
                print(f"bad assignment {item!r}; expected key=value", file=sys.stderr)
                return 2
            updates[key.strip()] = _coerce(raw.strip())
        out = eng.set_config(updates) if updates else {"ok": True, "config": eng.config}
        print(_json_mod.dumps(out, ensure_ascii=False, indent=2, default=str))
        return 0

    if sub == "export":
        text = eng.export(fmt=args.format)
        if args.out:
            Path(args.out).expanduser().write_text(text, encoding="utf-8")
            print(args.out)
        else:
            print(text)
        return 0

    if sub == "import":
        path = Path(args.path).expanduser()
        if not path.is_file():
            print(f"no such file: {path}", file=sys.stderr)
            return 1
        try:
            payload = _json_mod.loads(path.read_text(encoding="utf-8"))
        except ValueError as exc:
            print(f"not valid JSON: {exc}", file=sys.stderr)
            return 1
        out = eng.import_state(payload, merge=not args.replace)
        print(_json_mod.dumps(out, ensure_ascii=False, indent=2, default=str))
        return 0 if out.get("ok") else 1

    if sub == "doctor":
        st = eng.status()
        integ = st["integrity"]
        if want_json:
            print(_json_mod.dumps(st, ensure_ascii=False, indent=2, default=str))
        else:
            print(f"state file   {st['state_file']}")
            print(f"符号        持仓 {st['holdings']} · 自选 {st['watchlist']} · "
                  f"提醒 {st['alerts']}（待触发 {st['armed_alerts']}）")
            print(f"数据源      {' → '.join(st['providers'])}")
            for m, s in st["market_status"].items():
                print(f"  {s['label']:<6} {'🟢 开市中' if s['open'] else '⚪ ' + s['note']}")
            print("完整性      " + ("✓ 通过" if integ["ok"] else "✗ " + "; ".join(integ["problems"])))
            for w in integ["warnings"]:
                print(f"  ⚠ {w}")
        return 0 if integ["ok"] else 1

    if sub == "prune":
        out = eng.prune(history_points=args.points)
        print(_json_mod.dumps(out, ensure_ascii=False, indent=2) if want_json
              else f"history {out['history_points_before']} → {out['history_points_after']} points"
                   f"，清理 {len(out['dropped_symbols'])} 个已移除标的")
        return 0

    if sub == "report":
        print(eng.markdown_report(kind=args.kind))
        return 0

    if sub == "kline":
        from . import klines
        data = klines.get(args.symbol, timeframe=args.tf, limit=args.limit,
                          adjust=args.adjust)
        if args.csv:
            print(klines.to_csv(data))
            return 0
        if want_json:
            print(_json_mod.dumps(data, ensure_ascii=False, indent=2, default=str))
            return 0
        s = data.get("summary") or {}
        bars = data.get("bars") or []
        if not bars:
            print(data.get("error") or "无数据")
            return 1
        print(f'{args.symbol}  {args.tf}  共 {len(bars)} 根  ({bars[0]["t"]} → {bars[-1]["t"]})')
        print(f'  最新 开{bars[-1]["open"]} 高{bars[-1]["high"]} 低{bars[-1]["low"]} 收{bars[-1]["close"]}')
        if s:
            # "区间涨跌 5076%" across a 10-year monthly window is arithmetically right and
            # practically meaningless — name the window so the number is read correctly.
            span = bars[0]["t"][:7] if s.get("base_label") == "区间内" else ""
            head = f"{span}起" if span else s.get("base_label", "")
            print(f'  {head}涨跌 {s.get("change_pct")}%  区间 高{s.get("high")} 低{s.get("low")}')
            if s.get("last_change_pct") is not None:
                print(f'  本根涨跌 {s.get("last_change_pct")}%')
        ma = data.get("ma") or {}
        print("  " + "  ".join(f'MA{k[2:]}={v[-1]}' for k, v in ma.items() if v and v[-1]))
        return 0

    if sub == "serve":
        from . import dashboard as dash
        return dash.serve(eng, host=args.host, port=args.port, interval=args.interval,
                          open_browser=not args.no_open, quiet_closed=not args.always)

    if sub == "live":
        from . import live as livemod
        act = args.action
        if act == "start":
            pid = livemod.running_pid(eng.store.path)
            if pid:
                print(_json_mod.dumps({"ok": True, "already_running": True, "pid": pid}))
                return 0
            import subprocess
            py = sys.executable
            cmd = [py, "-m", "stock_monitor", "live", "run", "--interval", str(args.interval)]
            log = eng.store.path.parent / "live.log"
            with open(log, "ab") as fh:
                proc = subprocess.Popen(cmd, stdout=fh, stderr=fh, start_new_session=True,
                                        cwd=str(Path(__file__).parent))
            print(_json_mod.dumps({"ok": True, "started": True, "pid": proc.pid, "log": str(log)}))
            return 0
        if act == "stop":
            print(_json_mod.dumps(livemod.stop(eng.store.path)))
            return 0
        if act == "run":
            from . import live as lm
            return lm.Ticker(eng, interval=args.interval).run()
        if act == "once":
            from . import live as lm
            snap = lm.Ticker(eng, interval=args.interval).build()
            if want_json:
                print(_json_mod.dumps(snap, ensure_ascii=False, default=str))
            else:
                print(f"{snap['generated_at']}  标的 {snap['universe']}  "
                      f"开市 {'是' if snap['market_open'] else '否'}")
            return 0
        # status
        from . import live as lm
        pid = lm.running_pid(eng.store.path)
        age = lm.snapshot_age(eng.store.path)
        out = {"ok": True, "running": bool(pid), "pid": pid,
               "snapshot_age_s": round(age, 1) if age is not None else None,
               "snapshot_file": str(lm.snap_path(eng.store.path)),
               "fresh": age is not None and age < 30}
        if want_json:
            print(_json_mod.dumps(out, ensure_ascii=False, indent=2))
        else:
            print(f"状态      {'🟢 运行中 (pid %s)' % pid if pid else '⚪ 未运行'}")
            print(f"快照      {out['snapshot_age_s']}s 前" if age is not None else "快照      无")
        return 0

    if sub == "dashboard":
        from . import dashboard as dash
        path = dash.write_dashboard(eng, out=args.out)
        print(path)
        if not args.no_open:
            try:
                import webbrowser
                webbrowser.open(Path(path).as_uri())
            except Exception:
                pass
        return 0

    if sub == "mcp":
        from . import mcp_server as mcp
        return mcp.serve(transport=args.transport, port=args.port)

    if sub == "cron-setup":
        print(eng.cron_snippet(every_minutes=args.every))
        return 0

    # status
    print(_json_mod.dumps(eng.status(), ensure_ascii=False, indent=2, default=str))
    return 0


def _print_quote_table(rows) -> None:
    hdr = f"{'symbol':<14}{'name':<20}{'price':>12}{'chg%':>9}{'chg':>10}  {'market':<6}"
    print(hdr)
    print("-" * len(hdr))
    for q in rows:
        if q.get("error"):
            print(f"{q['symbol']:<14}{'ERROR':<20}{q['error'][:40]}")
            continue
        print(f"{str(q.get('symbol')):<14}{str(q.get('name') or '')[:18]:<20}"
              f"{_num(q.get('price')):>12}{_pct(q.get('change_pct')):>9}{_num(q.get('change')):>10}  "
              f"{str(q.get('market') or ''):<6}")


def _num(v):
    try:
        return f"{float(v):.4g}" if v is not None else "-"
    except (TypeError, ValueError):
        return str(v)


def _pct(v):
    try:
        return f"{float(v):+.2f}"
    except (TypeError, ValueError):
        return "-"
