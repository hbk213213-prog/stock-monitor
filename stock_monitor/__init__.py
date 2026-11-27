"""Stock-monitor plugin as an importable package.

Lives inside the Hermes plugin dir so one copy of the code serves:
  * Hermes tools         → ``register(ctx)`` (plugin loader)
  * ``hermes stock-monitor ...``      (CLI subcommand)
  * ``python3 -m stock_monitor ...``  (any agent, no Hermes needed)
  * ``python3 -m stock_monitor mcp``  (MCP stdio server)

``stock_monitor.core`` / ``.providers`` / ``.market_hours`` / ``.dashboard`` /
``.mcp_server`` are the same module objects as the plugin root's — see ``_impl``.
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent  # the plugin directory

if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from . import _impl  # noqa: E402  (installs the sys.modules aliases)

register = _impl.register
_cli_setup = _impl._cli_setup
_cli_dispatch = _impl._cli_dispatch

__all__ = ["register", "_cli_setup", "_cli_dispatch"]


def __getattr__(name: str):
    """Lazy submodule access: ``stock_monitor.core`` works without shadowing imports.

    A module-level ``core = ...`` binding would make ``import stock_monitor.core``
    short-circuit and fail; ``__getattr__`` only answers attribute access.
    """
    if name in _impl._SUBMODULES:
        return _impl.submodule(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
