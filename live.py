"""Live refresh — a background ticker that keeps quotes fresh for the dashboard.

Two halves:
  * ``Ticker.run()``  (python process): fetch → write ``live.json`` every N seconds.
  * the dashboard polls ``live.json`` and repaints without a page reload.

The ticker writes an *independent* snapshot file (not the main state.json) so it
never fights the alert-writing monitor pass over the same file, and so a stale
ticker can be detected by the age of the file.
"""
from __future__ import annotations

import json
import os
import signal
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import market_hours

SNAP_NAME = "live.json"
PID_NAME = "live.pid"


def snap_path(store_path: Path) -> Path:
    return store_path.parent / SNAP_NAME


def _now_iso() -> str:
    return datetime.now().astimezone().replace(microsecond=0).isoformat()


class Ticker:
    """Fetch quotes on an interval and publish a snapshot for the dashboard."""

    def __init__(self, engine, interval: float = 3.0, *, quiet_closed: bool = True):
        self.engine = engine
        self.interval = max(1.0, float(interval))
        self.quiet_closed = quiet_closed     # slow down when every market is shut
        self.stop_flag = False

    # ---- snapshot -----------------------------------------------------
    def build(self) -> dict[str, Any]:
        """One snapshot. Never raises — a dead feed is reported via ``err``."""
        try:
            return self._build()
        except Exception as exc:  # noqa: BLE001
            return {"generated_at": _now_iso(), "epoch": time.time(),
                    "interval": self.interval, "err": f"{type(exc).__name__}: {exc}",
                    "stale": True, "quotes": {}, "portfolio": [], "alerts": []}

    def _build(self) -> dict[str, Any]:
        eng = self.engine
        state = eng.store.load()
        universe = sorted({*state["holdings"], *(w["symbol"] for w in state["watchlist"]),
                           *(a["symbol"] for a in state["alerts"])})
        markets = {m for m in (self._market_of(s) for s in universe) if m}
        status = {m: market_hours.market_state(m) for m in sorted(markets)}
        live = any(s["open"] for s in status.values()) or not markets

        quotes = eng.quotes(universe, use_cache=False) if universe else []
        qmap = {q["symbol"]: q for q in quotes}
        # pass the quotes we already fetched so a tick costs one round of requests, not two
        pv = eng.portfolio_view(prefetched=qmap)
        # the watchlist table is rendered from the snapshot; without it a symbol added
        # from the search box would not appear until the page was reloaded
        wl = [{"symbol": w["symbol"], "name": w.get("name"), "kind": w.get("kind"),
               "market": w.get("market"), "note": w.get("note", ""),
               "quote": qmap.get(w["symbol"])}
              for w in state["watchlist"]]
        # the newest upstream stamp we saw, so the page can show data freshness
        stamps = [q.get("as_of") for q in quotes if q.get("as_of")]
        return {
            "generated_at": _now_iso(),
            "epoch": time.time(),
            "interval": self.interval,
            "market_open": live,
            "sessions": status,
            "universe": len(universe),
            "data_as_of": max(stamps) if stamps else None,
            "quotes": qmap,
            "watchlist": wl,
            "portfolio": pv.get("holdings"),
            "totals": pv.get("totals"),
            "by_currency": pv.get("by_currency"),
            "notes": pv.get("notes"),
            "alerts": eng.alert_list(),
            "err": None,
        }

    @staticmethod
    def _market_of(symbol: str) -> str | None:
        try:
            from .providers import classify
            return classify(symbol)["market"]
        except Exception:  # noqa: BLE001
            return None

    def publish(self, snapshot: dict[str, Any]) -> None:
        path = snap_path(self.engine.store.path)
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(snapshot, ensure_ascii=False, default=str), encoding="utf-8")
        tmp.replace(path)      # atomic: the dashboard never reads a half-written file

    # ---- loop ---------------------------------------------------------
    def run(self) -> int:
        pid_file = self.engine.store.path.parent / PID_NAME
        pid_file.write_text(str(os.getpid()), encoding="utf-8")

        def _stop(_sig, _frm):
            self.stop_flag = True
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, _stop)
            except (ValueError, OSError):   # not the main thread / unsupported
                pass

        last_ok = None
        idle = False
        snap = None
        while not self.stop_flag:
            started = time.time()
            # When every market is shut the numbers cannot change, so re-fetching is
            # pointless load on a free endpoint. Keep the last snapshot and only
            # re-check every 5 minutes.
            if idle:
                if self._sleep(300.0):
                    break
            try:
                snap = self.build()
                self.publish(snap)
                last_ok = time.time()
            except Exception as exc:  # noqa: BLE001 — a ticker must survive one bad fetch
                snap = None
                try:
                    self.publish({"generated_at": _now_iso(), "epoch": time.time(),
                                  "err": f"{type(exc).__name__}: {exc}", "stale": True,
                                  "last_ok": last_ok,
                                  "trace": traceback.format_exc()[-800:]})
                except Exception:  # noqa: BLE001
                    pass

            idle = bool(self.quiet_closed and snap is not None
                        and not snap.get("market_open", True))
            interval = 300.0 if idle else self.interval
            # keep the cadence honest even if a fetch was slow
            elapsed = time.time() - started
            if self._sleep(max(0.0, interval - elapsed)):
                break

        try:
            pid_file.unlink(missing_ok=True)
        except OSError:
            pass
        return 0

    def _sleep(self, seconds: float) -> bool:
        """Sleep in slices so a SIGTERM is honoured promptly. True when stopping."""
        deadline = time.time() + max(0.0, seconds)
        while not self.stop_flag and time.time() < deadline:
            time.sleep(min(0.1, max(0.0, deadline - time.time())))
        return self.stop_flag

# ───────────────────────────── process control ─────────────────────────────

def pid_path(store_path: Path) -> Path:
    return store_path.parent / PID_NAME


def running_pid(store_path: Path) -> int | None:
    """PID of a live ticker, or None. Guards against a stale pid file."""
    pid_file = pid_path(store_path)
    if not pid_file.is_file():
        return None
    try:
        pid = int(pid_file.read_text().strip())
    except (OSError, ValueError):
        return None
    if pid <= 0:
        return None
    try:
        os.kill(pid, 0)          # signal 0: existence check, sends nothing
    except ProcessLookupError:
        return None
    except PermissionError:
        return pid              # alive but owned by another user
    return pid


def stop(store_path: Path, *, timeout: float = 5.0, force: bool = True) -> dict[str, Any]:
    """Stop the background ticker. Escalates to SIGKILL so a wedged process cannot
    leave a stale pid file that makes the next ``start`` think it is still running."""
    pid = running_pid(store_path)
    if not pid:
        pid_path(store_path).unlink(missing_ok=True)
        return {"ok": True, "stopped": False, "reason": "not running"}
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pid_path(store_path).unlink(missing_ok=True)
        return {"ok": True, "stopped": False, "reason": "vanished"}

    deadline = time.time() + timeout
    while time.time() < deadline:
        if running_pid(store_path) is None:
            pid_path(store_path).unlink(missing_ok=True)
            return {"ok": True, "stopped": True, "pid": pid}
        time.sleep(0.1)

    if not force:
        return {"ok": False, "stopped": False, "pid": pid, "reason": "did not exit in time"}

    try:
        os.kill(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    for _ in range(30):
        if running_pid(store_path) is None:
            pid_path(store_path).unlink(missing_ok=True)
            return {"ok": True, "stopped": True, "pid": pid, "forced": True}
        time.sleep(0.1)
    return {"ok": False, "stopped": False, "pid": pid, "reason": "could not kill"}


def snapshot_age(store_path: Path) -> float | None:
    """Seconds since the last snapshot, or None when no snapshot exists."""
    path = snap_path(store_path)
    if not path.is_file():
        return None
    try:
        return max(0.0, time.time() - path.stat().st_mtime)
    except OSError:
        return None


def read_snapshot(store_path: Path) -> dict[str, Any] | None:
    path = snap_path(store_path)
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
