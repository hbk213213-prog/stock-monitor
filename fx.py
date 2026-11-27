"""FX rates — needed because a Chinese user's portfolio spans CNY / HKD / USD.

Without this, a dashboard that adds 100 shares of Moutai to 10 shares of AAPL
reports a made-up total: the USD figure is silently treated as CNY.

Rates are fetched per run and cached for a short window. When a rate is
unavailable we do NOT silently guess — the unconverted rows are excluded from
the total and the result carries a warning, so the number on screen stays honest.
"""
from __future__ import annotations

import json
import re
import time
import urllib.request
from typing import Any

BASE = "CNY"
_TTL = 600.0            # 10 minutes is plenty for display purposes
_CACHE: dict[str, tuple[float, float]] = {}

# Hard fallbacks are deliberately conservative and clearly labelled as stale by
# `source`; they only keep a percentage meaningful when the network is down.
_FALLBACK = {"CNY": 1.0, "USD": 6.9, "HKD": 0.88, "USDT": 6.9, "USDC": 6.9}


def _sina(codes: dict[str, str]) -> dict[str, float]:
    """codes: {'USD': 'fx_susdcny', ...} → {quote_currency: cny_per_unit}."""
    url = "https://hq.sinajs.cn/list=" + ",".join(codes.values())
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn"})
    with urllib.request.urlopen(req, timeout=6) as resp:
        text = resp.read().decode("gbk", errors="replace")
    out: dict[str, float] = {}
    for cur, code in codes.items():
        m = re.search(rf'var hq_str_{re.escape(code)}="([^"]*)"', text)
        if not m or not m.group(1):
            continue
        fields = m.group(1).split(",")
        try:
            rate = float(fields[1])          # spot rate, CNH per 1 unit
        except (IndexError, ValueError):
            continue
        if rate > 0:
            out[cur] = rate
    return out


def _eastmoney() -> dict[str, float]:
    """Fallback: EastMoney push2 quotes USDCNH; only used if Sina fails."""
    url = ("https://push2.eastmoney.com/api/qt/ulist.np/get"
           "?secids=133.USDCNH&fields=f2,f12,f14")
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"})
        with urllib.request.urlopen(req, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        rows = ((data or {}).get("data") or {}).get("diff") or []
        for row in rows:
            if row.get("f12") == "USDCNH" and row.get("f2"):
                return {"USD": float(row["f2"]) / 10000.0}
    except Exception:  # noqa: BLE001
        pass
    return {}


def get_rates(currencies: set[str] | None = None, *, force: bool = False) -> dict[str, dict]:
    """Return {'USD': {'rate': 6.66, 'source': 'sina', 'stale': False}, ...} in CNY.

    ``rate`` is how many CNY one unit of the currency is worth. Never raises and
    never blocks for long: a hard wall-clock budget guards the whole lookup so a
    hanging FX endpoint cannot stall a quote request.
    """
    wanted = {c.upper() for c in (currencies or []) if c}
    wanted.discard(BASE)
    rates: dict[str, dict] = {BASE: {"rate": 1.0, "source": "base", "stale": False}}
    now = time.time()

    for cur in wanted:
        cached = _CACHE.get(cur)
        if cached and not force and now - cached[0] < _TTL:
            rates[cur] = {"rate": cached[1], "source": "cache", "stale": False}

    pending = {c: f"fx_s{c.lower()}cny" for c in wanted if c not in rates
               and c in ("USD", "HKD", "EUR", "JPY", "GBP")}
    if pending:
        live = _bounded(_fetch_live, pending, {"USD": _eastmoney})
        for cur, rate in live.items():
            _CACHE[cur] = (now, rate)
            rates[cur] = {"rate": rate, "source": "sina", "stale": False}

    for cur in wanted:
        if cur in rates:
            continue
        # USDT/USDC track USD closely enough for a display total
        if cur in ("USDT", "USDC") and "USD" in rates:
            rates[cur] = {**rates["USD"], "source": rates["USD"]["source"] + "(via USD)"}
            continue
        cached = _CACHE.get(cur)
        if cached:
            rates[cur] = {"rate": cached[1], "source": "cache", "stale": True}
        elif cur in _FALLBACK:
            rates[cur] = {"rate": _FALLBACK[cur], "source": "fallback", "stale": True}
        else:
            rates[cur] = {"rate": None, "source": "unavailable", "stale": True}
    return rates


def _fetch_live(pending: dict[str, str]) -> dict[str, float]:
    try:
        live = _sina(pending)
    except Exception:  # noqa: BLE001
        live = {}
    if "USD" in pending and "USD" not in live:
        try:
            live.update(_eastmoney())
        except Exception:  # noqa: BLE001
            pass
    return live


def _bounded(fn, pending, fallbacks, budget: float = 4.0) -> dict[str, float]:
    """Run the FX lookup in a thread with a hard deadline; empty result on timeout."""
    import threading
    box: dict[str, Any] = {}

    def work():
        try:
            box["v"] = fn(pending)
        except Exception:  # noqa: BLE001
            box["v"] = {}

    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(budget)
    if t.is_alive():          # still hanging: give up rather than block the caller
        return {}
    return box.get("v") or {}


def convert(amount: float | None, cur: str | None, rates: dict[str, dict]) -> float | None:
    if amount is None:
        return None
    info = rates.get((cur or BASE).upper())
    if not info or info.get("rate") is None:
        return None
    return amount * float(info["rate"])
