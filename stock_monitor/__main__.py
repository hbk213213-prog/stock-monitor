"""Standalone CLI / MCP entry point for non-Hermes agents.

Usage (no Hermes install needed):
    python3 -m stock_monitor quote 600519 hk00700 AAPL BTC fund:000001
    python3 -m stock_monitor portfolio --json
    python3 -m stock_monitor watch add 601318
    python3 -m stock_monitor alerts add 600519 --price 1400 --op "<"
    python3 -m stock_monitor monitor --json
    python3 -m stock_monitor report
    python3 -m stock_monitor dashboard
    python3 -m stock_monitor mcp          # MCP stdio server

Every subcommand also accepts ``--json`` for machine consumption (exit code 1 on
tool-level failure). State is the SAME file the Hermes plugin uses
(~/.hermes/plugin-data/stock-monitor/state.json, or $STOCK_MONITOR_HOME).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Make the plugin directory importable as a package when run standalone.
_PKG_DIR = Path(__file__).resolve().parent
_PARENT = _PKG_DIR.parent


def _bootstrap():
    """Import the plugin package under a stable name regardless of install layout."""
    if __package__ in ("stock_monitor", None):
        sys.path.insert(0, str(_PARENT))
    try:
        import stock_monitor  # noqa: F401
        return stock_monitor
    except ImportError:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "stock_monitor", _PKG_DIR / "__init__.py", submodule_search_locations=[str(_PKG_DIR)])
        mod = importlib.util.module_from_spec(spec)
        sys.modules["stock_monitor"] = mod
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
        return mod


def main(argv: list[str] | None = None) -> int:
    mod = _bootstrap()

    # Minimal option set for MCP clients that pass no subcommand: run the server.
    if not argv:
        argv = sys.argv[1:]
    if argv and argv[0] == "mcp":
        pass

    parser = argparse.ArgumentParser(prog="stock_monitor", description="Stock/fund/crypto monitor")
    sub = parser.add_subparsers(dest="cmd")

    def add(tool: str) -> argparse.ArgumentParser:
        """Reuse the plugin's CLI definitions by delegating to its setup function."""
        return sub.add_parser(tool)

    _wire(mod, sub, parser)
    args = parser.parse_args(argv)
    if not getattr(args, "cmd", None):
        parser.print_help()
        return 0
    return mod._cli_dispatch(args)


def _wire(mod, sub, parser):
    """Forward the plugin's argparse wiring: build one parser with all subcommands."""
    class _Shim:
        """Adapter so we can reuse ``__init__._cli_setup`` (it expects one parser)."""

        def add_subparsers(self, **_kw):
            return sub

        def set_defaults(self, **kw):
            parser.set_defaults(**kw)

    mod._cli_setup(_Shim())  # type: ignore[arg-type]
    # Normalise names so dispatch sees ``stock_command`` on every path.
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, p in action.choices.items():
                p.set_defaults(stock_command=name)
            action.choices["mcp"].set_defaults(stock_command="mcp")


if __name__ == "__main__":
    sys.exit(main())
