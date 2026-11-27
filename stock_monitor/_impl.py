"""Alias the plugin-root submodules under the ``stock_monitor`` package name.

The keys MUST be derived from the umbrella package (``stock_monitor``), not from
this implementation module — ``stock_monitor._impl.core`` would be a different
import path and the alias would never be consulted.

Also: never bind these names as attributes of this module. Python treats an
existing ``stock_monitor.core`` attribute as "submodule already imported" and
skips the sys.modules alias, so the import fails.
"""
import importlib
import importlib.util
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_PLUGIN_PKG = "_sm_plugin_root"
_UMBRELLA = __name__.rsplit(".", 1)[0]
_SUBMODULES = ("core", "providers", "market_hours", "fx", "klines", "chart", "live", "dashboard", "mcp_server")


def _ensure_plugin_package():
    mod = sys.modules.get(_PLUGIN_PKG)
    if mod is None or not hasattr(mod, "register"):
        spec = importlib.util.spec_from_file_location(
            _PLUGIN_PKG, _ROOT / "__init__.py", submodule_search_locations=[str(_ROOT)])
        if spec is None or spec.loader is None:  # pragma: no cover
            raise ImportError(f"cannot load plugin package from {_ROOT}")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[_PLUGIN_PKG] = mod
        spec.loader.exec_module(mod)
    for name in _SUBMODULES:
        sys.modules[f"{_UMBRELLA}.{name}"] = importlib.import_module(f"{_PLUGIN_PKG}.{name}")
    return mod


_plugin = _ensure_plugin_package()

register = _plugin.register
_cli_setup = _plugin._cli_setup
_cli_dispatch = _plugin._cli_dispatch

__all__ = ["register", "_cli_setup", "_cli_dispatch"]


def submodule(name: str):
    """Return the shared module object for one of ``_SUBMODULES``."""
    return sys.modules[f"{_UMBRELLA}.{name}"]
