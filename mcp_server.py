"""MCP stdio server exposing the monitor to any MCP-capable agent.

Works two ways, both stdlib-only:
  * inside Hermes:  ``hermes stock-monitor mcp``     (hermes mcp add stock-monitor --command ...)
  * anywhere:       ``python3 -m stock_monitor mcp``

Protocol: JSON-RPC 2.0 over stdio, newline-delimited (the MCP stdio transport).
"""
from __future__ import annotations

import json
import sys
from typing import Any, Callable

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "stock-monitor", "version": "1.0.0"}


def _engine():
    from .core import engine
    return engine


# ───────────────────────────── tool definitions ─────────────────────────────

def _tools() -> list[dict[str, Any]]:
    sym_note = ("Symbols: A-share '600519', HK 'hk00700', US 'AAPL', crypto 'BTC', "
                "OTC fund 'fund:000001'.")
    return [
        {
            "name": "stock_quote",
            "description": f"Real-time quotes for stocks/ETFs/funds/crypto. {sym_note}",
            "inputSchema": {
                "type": "object",
                "properties": {"symbols": {"type": "array", "items": {"type": "string"}}},
                "required": ["symbols"],
            },
        },
        {
            "name": "stock_portfolio",
            "description": "Holdings with live market value and P&L (view/add/remove).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["view", "add", "remove"], "default": "view"},
                    "symbol": {"type": "string"},
                    "shares": {"type": "number"},
                    "cost": {"type": "number", "description": "Average cost per share/unit"},
                    "buy": {"type": "boolean", "description": "add = new buy, recompute weighted cost"},
                    "name": {"type": "string"},
                    "note": {"type": "string"},
                },
                "required": ["action"],
            },
        },
        {
            "name": "stock_watchlist",
            "description": f"Interest watchlist (list/add/remove). {sym_note}",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "add", "remove"], "default": "list"},
                    "symbols": {"type": "array", "items": {"type": "string"}},
                    "note": {"type": "string"},
                },
            },
        },
        {
            "name": "stock_alerts",
            "description": "Price/percentage alert rules (list/add/remove).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "add", "remove", "rearm"], "default": "list"},
                    "id": {"type": "string"},
                    "symbol": {"type": "string"},
                    "op": {"type": "string", "enum": [">", "<", ">=", "<="], "default": ">"},
                    "price": {"type": "number"},
                    "pct": {"type": "number", "description": "Day-change percent, e.g. -5"},
                    "note": {"type": "string"},
                },
            },
        },
        {
            "name": "stock_monitor_run",
            "description": "One monitoring pass: alert rules + sharp moves over watchlist and holdings. "
                           "Outside trading hours returns stale=true and does not re-fire alerts.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "drop_pct": {"type": "number"},
                    "spike_pct": {"type": "number"},
                    "mark": {"type": "boolean", "default": True},
                    "ignore_hours": {"type": "boolean", "default": False},
                },
            },
        },
        {
            "name": "stock_report",
            "description": "Markdown report of holdings, watchlist and alerts.",
            "inputSchema": {
                "type": "object",
                "properties": {"kind": {"type": "string", "enum": ["full", "portfolio", "watchlist"],
                                        "default": "full"}},
            },
        },
        {
            "name": "stock_kline",
            "description": "OHLC candles + moving averages. timeframe: intraday/1m/5m/15m/30m/60m/day/week/month.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "symbol": {"type": "string"},
                    "timeframe": {"type": "string", "default": "intraday"},
                    "limit": {"type": "integer", "default": 120},
                    "adjust": {"type": "string", "enum": ["qfq", "hfq", "none"], "default": "qfq"},
                },
                "required": ["symbol"],
            },
        },
        {
            "name": "stock_search",
            "description": "Resolve a company/fund name or partial code into tradable symbols.",
            "inputSchema": {
                "type": "object",
                "properties": {"query": {"type": "string"}, "limit": {"type": "integer", "default": 8}},
                "required": ["query"],
            },
        },
    ]


# ───────────────────────────── tool dispatch ─────────────────────────────

def call_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Shared dispatcher (also used by tests and the HTTP transport)."""
    eng = _engine()
    args = args or {}
    if name == "stock_quote":
        syms = args.get("symbols") or []
        if isinstance(syms, str):
            syms = [s for s in syms.replace(",", " ").split() if s]
        return {"quotes": eng.quotes(syms)}
    if name == "stock_portfolio":
        action = (args.get("action") or "view").lower()
        if action == "add":
            return eng.holding_upsert(args.get("symbol", ""), args.get("shares"), args.get("cost"),
                                      kind=args.get("kind"), name=args.get("name", ""),
                                      allow_buy=bool(args.get("buy")), note=args.get("note", ""))
        if action == "remove":
            return eng.holding_remove(args.get("symbol", ""))
        return eng.portfolio_view()
    if name == "stock_watchlist":
        action = (args.get("action") or "list").lower()
        syms = args.get("symbols") or []
        if isinstance(syms, str):
            syms = [s for s in syms.replace(",", " ").split() if s]
        if action == "add":
            return {"added": eng.watchlist_add(syms, note=args.get("note", "")),
                    "watchlist": eng.watchlist_view()["watchlist"]}
        if action == "remove":
            return {"removed": eng.watchlist_remove(syms), "watchlist": eng.watchlist_view()["watchlist"]}
        return eng.watchlist_view()
    if name == "stock_alerts":
        action = (args.get("action") or "list").lower()
        if action == "add":
            return eng.alert_add(args.get("symbol", ""), op=args.get("op", ">"),
                                 price=args.get("price"), pct=args.get("pct"),
                                 note=args.get("note", ""))
        if action == "remove":
            return eng.alert_remove(args.get("id"))
        if action == "rearm":
            return {"ok": True, "rearmed": eng.alert_rearm(args.get("id"))}
        return {"alerts": eng.alert_list()}
    if name == "stock_monitor_run":
        return eng.run_monitor(drop_pct=args.get("drop_pct"), spike_pct=args.get("spike_pct"),
                               mark=bool(args.get("mark", True)),
                               ignore_hours=bool(args.get("ignore_hours", False)))
    if name == "stock_report":
        return {"report": eng.markdown_report(kind=args.get("kind", "full"))}
    if name == "stock_kline":
        from . import klines
        return klines.get(args.get("symbol", ""), timeframe=args.get("timeframe") or "intraday",
                          limit=int(args.get("limit") or 120), adjust=args.get("adjust") or "qfq")
    if name == "stock_search":
        from .providers import search_instruments
        return {"results": search_instruments(args.get("query", ""), int(args.get("limit", 8) or 8))}
    raise KeyError(f"unknown tool: {name}")


# ───────────────────────────── JSON-RPC loop ─────────────────────────────

def _result(mid, result) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _error(mid, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def handle_message(msg: dict[str, Any]) -> dict[str, Any] | None:
    method = msg.get("method")
    mid = msg.get("id")
    params = msg.get("params") or {}

    if method == "initialize":
        return _result(mid, {
            "protocolVersion": params.get("protocolVersion") or PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER_INFO,
            "instructions": "Stock/fund/crypto monitor. Shared state with the Hermes plugin "
                            "(holdings, watchlist, alerts).",
        })
    if method in ("notifications/initialized", "initialized", "notifications/cancelled"):
        return None
    if method == "ping":
        return _result(mid, {})
    if method == "tools/list":
        return _result(mid, {"tools": _tools()})
    if method == "tools/call":
        name = params.get("name", "")
        try:
            payload = call_tool(name, params.get("arguments") or {})
            return _result(mid, {
                "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, default=str)}],
                "structuredContent": payload,
                "isError": False,
            })
        except KeyError as exc:
            return _result(mid, {"content": [{"type": "text", "text": str(exc)}], "isError": True})
        except Exception as exc:  # noqa: BLE001
            return _result(mid, {"content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
                                 "isError": True})
    if method == "resources/list":
        return _result(mid, {"resources": []})
    if method == "prompts/list":
        return _result(mid, {"prompts": []})
    return _error(mid, -32601, f"method not found: {method}")


def serve(transport: str = "stdio", port: int = 8765) -> int:
    if transport == "http":
        return _serve_http(port)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        reply = handle_message(msg)
        if reply is not None:
            sys.stdout.write(json.dumps(reply, ensure_ascii=False, default=str) + "\n")
            sys.stdout.flush()
    return 0


def _serve_http(port: int) -> int:
    """Minimal streamable-HTTP JSON transport: POST /mcp with one JSON-RPC message."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            try:
                msg = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                self.send_error(400, "bad json")
                return
            reply = handle_message(msg) or {}
            body = json.dumps(reply, ensure_ascii=False, default=str).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            body = json.dumps({"ok": True, "tools": [t["name"] for t in _tools()]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            return

    print(f"stock-monitor MCP listening on http://127.0.0.1:{port}/mcp", file=sys.stderr)
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(serve())
