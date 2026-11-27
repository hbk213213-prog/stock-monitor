"""K-line / candlestick data — real OHLC, not locally sampled points.

The dashboard used to draw a sparkline from whatever prices our own monitor had
polled. That is not a K-line: no open/high/low, no volume, no timeframe. This
module pulls actual candles from the feed.

Timeframes and where each one comes from:
  * ``intraday``  分时 (1-minute close + cumulative volume), Tencent ``minute/query``
  * ``d1``/``w1``/``m1``  日/周/月 K, Tencent ``fqkline`` (forward-adjusted by default)
  * ``m5``/``m15``/``m30``/``m60``  built by bucketing intraday minutes — the vendor's
    dedicated minute endpoint is unreliable, but 1-minute data is enough to aggregate.
"""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime, timedelta
from typing import Any

from .providers import (classify, _find_line, em_secid, http_get)

# Working kline endpoints, verified live. The old fqkline host rate-limits (501 across
# the board) after a burst, so these carry the load; EastMoney is the final fallback.
_KLINE_URLS = (
    "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get",   # adjusted
    "https://web.ifzq.gtimg.cn/appstock/app/kline/kline",                   # raw OHLC
)
_MINUTE_URL = "https://web.ifzq.gtimg.cn/appstock/app/minute/query"

INTRA_ALIASES = {
    "1m": 1, "m1": 1, "intraday": 1, "分时": 1, "1分": 1,
    "5m": 5, "m5": 5, "5分": 5,
    "15m": 15, "m15": 15, "15分": 15,
    "30m": 30, "m30": 30, "30分": 30,
    "60m": 60, "m60": 60, "60分": 60,
}
DAILY_ALIASES = {
    "1d": "day", "d1": "day", "day": "day", "日": "day", "日k": "day", "daily": "day",
    "1w": "week", "w1": "week", "week": "week", "周": "week", "周k": "week", "weekly": "week",
    "1M": "month", "m": "month", "month": "month", "月": "month", "月k": "month", "monthly": "month",
}

_CACHE: dict[tuple, tuple[float, dict]] = {}
TTL = {"intraday": 15.0, "day": 300.0, "week": 1800.0, "month": 3600.0}

# ─────────────────── upstream protection ───────────────────
# These are free endpoints with no SLA. Hammering them gets the client rate-limited
# (Tencent answers 501 to *every* kline request once tripped, so a single careless
# burst takes the whole chart offline). Two guards: a minimum gap between live
# requests, and exponential backoff once a call fails.
#
# The gap must be enforced under a LOCK. Writing `_last_call[0]` without one is a
# read-modify-write race: N threads all observe the same "old" timestamp, all decide
# they may proceed, and the effective interval collapses to ~0 — which is exactly
# how the feed got rate-limited in the first place.
_MIN_GAP = 1.0                 # seconds between upstream kline calls
FETCH_LIMIT = 320              # bars pulled per upstream fetch (cached, then sliced)
# Fewer than this on an intraday timeframe means it is too coarse for the session so
# far (13:10 on a 60-minute chart = 3 candles) and the chart reads as broken.
_MIN_INTRADAY_BARS = 8
_last_call = [0.0]
_cooldown = {"until": 0.0, "strikes": 0}
_gate = threading.Lock()       # serialises the throttle + cooldown bookkeeping


def _throttle() -> None:
    """Block until at least ``_MIN_GAP`` has passed since the previous call."""
    with _gate:
        now = time.time()
        wait = _MIN_GAP - (now - _last_call[0])
        if wait > 0:
            time.sleep(wait)
            now = time.time()
        _last_call[0] = now


def _in_cooldown() -> float:
    """Seconds to wait before retrying upstream (0 when healthy)."""
    with _gate:
        return max(0.0, _cooldown["until"] - time.time())


def _note_failure() -> None:
    with _gate:
        _cooldown["strikes"] += 1
        # 5s, 10s, 20s, 40s … capped at 5 min
        wait = min(300.0, 5.0 * (2 ** min(_cooldown["strikes"] - 1, 6)))
        _cooldown["until"] = time.time() + wait


def _note_success() -> None:
    with _gate:
        _cooldown["strikes"] = 0
        _cooldown["until"] = 0.0


def cooldown_remaining() -> float:
    """Exposed for the dashboard/CLI so a cooling-down feed is visible, not silent."""
    return _in_cooldown()


def parse_timeframe(tf: str | None) -> tuple[str, int]:
    """'5m' → ('intra', 5); 'day' → ('daily', 1). Defaults to intraday."""
    raw = (tf or "intraday").strip()
    low = raw.lower()
    if raw in DAILY_ALIASES:
        return "daily", 1
    if low in DAILY_ALIASES:
        return "daily", 1
    if raw in INTRA_ALIASES:
        return "intra", INTRA_ALIASES[raw]
    if low in INTRA_ALIASES:
        return "intra", INTRA_ALIASES[low]
    return "intra", 1


def _err(exc: Exception) -> str:
    """Chinese-facing error text. Raw class names like 'RemoteDisconnected' mean
    nothing to a user reading the dashboard, but the detail still helps in logs."""
    name = type(exc).__name__
    kind = {
        "HTTPError": "数据源返回错误",
        "URLError": "网络不通",
        "RemoteDisconnected": "数据源断开了连接",
        "TimeoutError": "请求超时",
        "JSONDecodeError": "数据源返回格式异常",
    }.get(name, "获取失败")
    code = getattr(exc, "code", None)
    detail = f"（HTTP {code}）" if code else ""
    return f"{kind}{detail}"


def _cached(key: tuple, ttl: float, fn):
    """Cache the FULL result; callers slice afterwards.

    Keying the cache on ``limit`` was wrong: asking for 20 bars after a 200-bar
    fetch either missed (refetching upstream) or returned the 200-bar body. The
    limit is applied after the fact so one fetch serves every window size.
    """
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    val = fn()
    # never memoise an error — it usually clears on its own
    if not val.get("error"):
        _CACHE[key] = (time.time(), val)
    return val


def _slice_bars(data: dict[str, Any], limit: int) -> dict[str, Any]:
    bars = data.get("bars") or []
    if limit and limit > 0 and len(bars) > limit:
        data = {**data, "bars": bars[-int(limit):]}
    return data


# ───────────────────────────── fetchers ─────────────────────────────

_US_SUFFIX_CACHE: dict[str, str] = {}


def _us_kline_code(sym: dict[str, str]) -> str | None:
    """US klines need the venue suffix (usAAPL.OQ), which the quote carries but the
    user's 'AAPL' does not. Resolve it once per ticker from the quote feed."""
    ticker = sym["code"]
    cached = _US_SUFFIX_CACHE.get(ticker)
    if cached:
        return cached
    try:
        text = http_get(f"https://qt.gtimg.cn/q=us{ticker}", timeout=8)
    except Exception:  # noqa: BLE001
        return None
    line = _find_line(text, f"us{ticker}")
    if not line:
        return None
    parts = re.search(r'="([^"]*)"', line)
    if not parts:
        return None
    fields = parts.group(1).split("~")
    # field 2 holds the fully-qualified ticker, e.g. AAPL.OQ / BRK.B.N
    full = fields[2] if len(fields) > 2 else ""
    if not full or "." not in full:
        return None
    code = "us" + full
    _US_SUFFIX_CACHE[ticker] = code
    return code


def _sane(bar: dict[str, Any]) -> bool:
    """A real bar has strictly positive OHLC and a non-negative volume.

    Forward-adjusted series can go negative for long dividend histories (Tencent's qfq
    subtracts cumulative dividends: Moutai before 2016 lands at -197). Those are not
    tradable prices — dropping them keeps the axis and the read-out honest.
    """
    try:
        return (bar["open"] > 0 and bar["close"] > 0 and bar["high"] > 0 and bar["low"] > 0
                and (bar.get("volume") or 0) >= 0)
    except (KeyError, TypeError):
        return False


def _eastmoney_kline(sym: dict[str, str], period: str, limit: int, adjust: str) -> dict[str, Any] | None:
    """Fallback kline source (EastMoney). Returns None when it cannot help.

    Tencent answers 501 across the board once rate-limited, so without a second
    source one bad burst would leave the chart permanently blank.
    """
    if sym["market"] not in ("a", "hk"):
        return None
    klt = {"day": 101, "week": 102, "month": 103}.get(period)
    if klt is None:
        return None
    secid = em_secid(sym["tcode"])
    fqt = {"qfq": 1, "hfq": 2}.get(adjust or "qfq", 0)
    url = (f"https://push2his.eastmoney.com/api/qt/stock/kline/get?secid={secid}"
           f"&klt={klt}&fqt={fqt}&lmt={int(limit)}&end=20500101"
           f"&fields1=f1,f2,f3&fields2=f51,f52,f53,f54,f55,f56")
    try:
        _throttle()
        payload = json.loads(http_get(url, timeout=10, retries=0,
                                      headers={"Referer": "https://quote.eastmoney.com/"}))
        rows = ((payload or {}).get("data") or {}).get("klines") or []
    except Exception:  # noqa: BLE001
        return None
    bars = []
    for r in rows:
        parts = str(r).split(",")
        if len(parts) < 6:
            continue
        try:
            bar = {"t": parts[0], "open": float(parts[1]), "close": float(parts[2]),
                   "high": float(parts[3]), "low": float(parts[4]),
                   "volume": float(parts[5])}
        except ValueError:
            continue
        if _sane(bar):
            bars.append(bar)
    if not bars:
        return None
    _note_success()
    return {"symbol": sym["raw"], "bars": bars, "period": period,
            "adjust": adjust or "none", "source": "eastmoney", "error": None}


def _kline_symbol(sym: dict[str, str]) -> str | None:
    """Tencent kline endpoint needs an exchange-prefixed code; indexes included."""
    if sym["market"] == "a":
        return sym["tcode"]
    if sym["market"] == "hk":
        return sym["tcode"]
    if sym["market"] == "us":
        return _us_kline_code(sym) or sym["tcode"]
    return None


def fetch_daily(raw: str, period: str = "day", limit: int = 120,
                adjust: str = "qfq") -> dict[str, Any]:
    """Daily / weekly / monthly candles. ``adjust``: qfq (前复权) | hfq (后复权) | '' (不复权)."""
    sym = classify(raw)

    def work():
        code = _kline_symbol(sym)
        if not code:
            return {"symbol": raw, "bars": [], "error": "K线暂不支持该市场"}
        fq = adjust or ""
        wait = _in_cooldown()
        if wait > 0:
            return {"symbol": raw, "bars": [], "error": f"数据源限流冷却中，{int(wait)} 秒后重试"}
        node: dict[str, Any] = {}
        last_err = None
        # Always pull the full window (bounded by FETCH_LIMIT): the result is cached
        # without `limit`, so a small request must not poison later large ones.
        fetch_n = FETCH_LIMIT
        for base_url in _KLINE_URLS:
            if base_url == _KLINE_URLS[0]:
                url = f"{base_url}?param={code},{period},,,{fetch_n},{fq}"
            else:
                url = f"{base_url}?param={code},{period},,,{fetch_n}"
            _throttle()
            try:
                payload = json.loads(http_get(url, timeout=10, retries=0))
                node = ((payload or {}).get("data") or {}).get(code) or {}
                if node:
                    _note_success()
                    break
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                continue
        if not node:
            _note_failure()
            alt = _eastmoney_kline(sym, period, fetch_n, adjust)
            if alt:
                return alt
            return {"symbol": raw, "bars": [],
                    "error": _err(last_err) if last_err else "数据源无数据"}
        node = ((payload or {}).get("data") or {}).get(code) or {}
        # the key is prefixed by the adjustment: qfqday / hfqday / day
        rows = (node.get(f"{fq}{period}") if fq else None) or node.get(period) or \
               node.get(f"qfq{period}") or []
        bars = []
        for r in rows:
            try:
                bar = {
                    "t": r[0], "open": float(r[1]), "close": float(r[2]),
                    "high": float(r[3]), "low": float(r[4]), "volume": float(r[5]),
                }
            except (IndexError, TypeError, ValueError):
                continue
            # Forward adjustment subtracts dividends cumulatively. For stocks that have
            # paid out more than their early share price (Moutai: 76 of 200 monthly bars
            # before 2016), Tencent's qfq maths returns NEGATIVE prices. A negative price
            # is not a real bar — drop it rather than draw an axis into the negatives and
            # report "最低 -315".
            if _sane(bar):
                bars.append(bar)
        return {"symbol": raw, "name": node.get("qt", {}).get(code, [None, None])[1]
                if isinstance(node.get("qt"), dict) else None,
                "bars": bars, "period": period, "adjust": fq or "none", "error": None}

    ttl = TTL.get(period, 300.0)
    return _cached(("daily", raw, period, adjust), ttl, work)


def _parse_minutes(text_field: str, date_str: str) -> list[dict[str, Any]]:
    """'0930 1469.99 491 72176509.00' → cumulative volume/amount converted to deltas."""
    out = []
    prev_vol = prev_amt = 0.0
    for entry in text_field:
        parts = entry.split()
        if len(parts) < 3:
            continue
        hhmm, price = parts[0], parts[1]
        try:
            px = float(price)
            cum_vol = float(parts[2])
            cum_amt = float(parts[3]) if len(parts) > 3 else None
        except ValueError:
            continue
        vol = cum_vol - prev_vol
        amt = (cum_amt - prev_amt) if cum_amt is not None else None
        prev_vol, prev_amt = cum_vol, (cum_amt if cum_amt is not None else prev_amt)
        out.append({
            "t": f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:8]} {hhmm[:2]}:{hhmm[2:]}",
            "close": px, "volume": vol, "amount": amt,
        })
    return out


def fetch_intraday(raw: str, minutes: int = 1, limit: int = 0) -> dict[str, Any]:
    """Trading-day intraday series; ``minutes``>1 aggregates 1-minute closes into candles."""
    sym = classify(raw)

    def work():
        code = _kline_symbol(sym)
        if not code:
            return {"symbol": raw, "bars": [], "error": "分时暂不支持该市场"}
        wait = _in_cooldown()
        if wait > 0:
            return {"symbol": raw, "bars": [], "error": f"数据源限流冷却中，{int(wait)} 秒后重试"}
        _throttle()
        try:
            payload = json.loads(http_get(f"{_MINUTE_URL}?code={code}", timeout=10, retries=0))
            _note_success()
        except Exception as exc:  # noqa: BLE001
            _note_failure()
            return {"symbol": raw, "bars": [], "error": _err(exc)}
        node = ((payload or {}).get("data") or {}).get(code) or {}
        blk = node.get("data") or {}
        rows = _parse_minutes(blk.get("data") or [], str(blk.get("date") or ""))
        if not rows:
            # Tencent's intraday endpoint covers A-share/HK only. US tickers return an
            # empty block — say so plainly instead of rendering a blank chart.
            if sym["market"] == "us":
                return {"symbol": raw, "bars": [],
                        "error": "美股暂无分时数据，请切换 5分/日K 查看"}
            return {"symbol": raw, "bars": [], "error": "无分时数据"}
        prev_close = None
        try:
            prev_close = float((node.get("qt", {}).get(code) or [])[4])
        except (IndexError, TypeError, ValueError):
            prev_close = None
        bars = _aggregate(rows, minutes) if minutes > 1 else [
            {"t": r["t"], "open": r["close"], "high": r["close"], "low": r["close"],
             "close": r["close"], "volume": r["volume"], "amount": r.get("amount")}
            for r in rows
        ]
        # the feed always returns the whole session; the caller's bar limit is applied
        # by get() after caching so one fetch serves every window size
        return {"symbol": raw, "bars": bars, "prev_close": prev_close,
                "period": f"{minutes}m", "date": blk.get("date"), "error": None}

    return _cached(("intra", raw, minutes, datetime.now().strftime("%Y%m%d%H")), TTL["intraday"], work)


def _aggregate(rows: list[dict[str, Any]], step: int) -> list[dict[str, Any]]:
    """Bucket 1-minute closes into ``step``-minute OHLC candles."""
    bars: list[dict[str, Any]] = []
    bucket: list[dict[str, Any]] = []
    for r in rows:
        bucket.append(r)
        if len(bucket) == step:
            bars.append(_fold(bucket))
            bucket = []
    if bucket:
        bars.append(_fold(bucket))
    return bars


def _fold(group: list[dict[str, Any]]) -> dict[str, Any]:
    closes = [g["close"] for g in group]
    vols = [g.get("volume") or 0 for g in group]
    amts = [g.get("amount") for g in group]
    total_amt = sum(a for a in amts if a is not None) if any(a is not None for a in amts) else None
    return {
        "t": group[-1]["t"],                                    # candle close time
        "open": closes[0], "high": max(closes), "low": min(closes), "close": closes[-1],
        "volume": sum(vols), "amount": total_amt,
    }


# ───────────────────────────── indicators ─────────────────────────────

def add_ma(bars: list[dict[str, Any]], windows=(5, 10, 20, 60)) -> dict[str, list[float | None]]:
    """Simple moving averages of close, aligned to ``bars`` (None until enough data)."""
    out: dict[str, list[float | None]] = {}
    closes = [b["close"] for b in bars]
    for w in windows:
        series: list[float | None] = []
        run = 0.0
        for i, c in enumerate(closes):
            run += c
            if i >= w:
                run -= closes[i - w]
            series.append(round(run / w, 4) if i >= w - 1 else None)
        out[f"ma{w}"] = series
    return out


def summarize(bars: list[dict[str, Any]], prev_close: float | None = None,
              *, period: str = "intraday") -> dict[str, Any]:
    """Plain-language facts a beginner can read, plus numbers experts can check.

    ``change_pct`` is only meaningful for intraday (vs. previous close). For daily
    bars each candle already carries its own day-over-day move, so a whole-window
    percentage would compare today with 120 days ago and read as nonsense — there
    we report the window's own first→last move and label it clearly.
    """
    if not bars:
        return {}
    first, last = bars[0], bars[-1]
    highs = [b["high"] for b in bars]
    lows = [b["low"] for b in bars]
    total_vol = sum(b.get("volume") or 0 for b in bars)

    if prev_close:
        base, change = prev_close, last["close"] - prev_close
        label = "较昨收"
    else:
        base, change = first["open"], last["close"] - first["open"]
        label = "区间内"
    return {
        "start": first["open"], "end": last["close"],
        "high": max(highs), "low": min(lows),
        "base": base, "base_label": label,
        "change": round(change, 4) if base else None,
        "change_pct": round(change / base * 100, 2) if (base and change is not None) else None,
        "volume": total_vol,
        "bars": len(bars),
        "amplitude_pct": round((max(highs) - min(lows)) / base * 100, 2) if base else None,
    }


def fetch_crypto(sym: dict[str, str], interval: str, limit: int) -> dict[str, Any]:
    """Crypto candles from Binance — same OHLC shape so the chart code is uniform.

    ``interval`` is a Binance interval code (1m/5m/15m/30m/1h/1d/1w/1M), not our
    timeframe vocabulary; the caller maps between them.
    """
    import urllib.request
    url = (f"https://api.binance.com/api/v3/klines?symbol={sym['tcode']}"
           f"&interval={interval}&limit={int(limit)}")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            rows = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as exc:  # noqa: BLE001
        return {"symbol": sym["raw"], "bars": [], "error": _err(exc)}
    bars = []
    for r in rows or []:
        try:
            ts = datetime.fromtimestamp(int(r[0]) / 1000).astimezone()
            bars.append({
                "t": ts.strftime("%Y-%m-%d %H:%M" if interval != "1d" else "%Y-%m-%d"),
                "open": float(r[1]), "high": float(r[2]), "low": float(r[3]),
                "close": float(r[4]), "volume": float(r[5]),
            })
        except (IndexError, TypeError, ValueError):
            continue
    prev = bars[-2]["close"] if len(bars) > 1 else None
    return {"symbol": sym["raw"], "bars": bars, "prev_close": prev,
            "period": interval, "error": None}


def get(raw: str, timeframe: str | None = "intraday", limit: int = 120,
        adjust: str = "qfq") -> dict[str, Any]:
    """Unified entry point used by the tools, CLI, MCP server and dashboard."""
    kind, step = parse_timeframe(timeframe)
    sym = classify(raw)
    if sym["market"] == "crypto":
        # map our timeframe vocabulary onto Binance's interval codes
        interval = "1d" if kind == "daily" else ("1m" if step == 1 else f"{step}m")
        if kind == "daily":
            period = DAILY_ALIASES.get((timeframe or "day"), "day")
            if (timeframe or "") in ("1M", "m", "month", "月", "月k", "monthly"):
                period = "month"
            interval = {"day": "1d", "week": "1w", "month": "1M"}.get(period, "1d")
        # pull the full window so the cache serves every `limit`
        data = _cached(("crypto", raw, interval), 20.0,
                       lambda: fetch_crypto(sym, interval, FETCH_LIMIT))
    elif kind == "daily":
        period = DAILY_ALIASES.get((timeframe or "day"), "day")
        if (timeframe or "") in ("1M", "m", "month", "月", "月k", "monthly"):
            period = "month"
        data = fetch_daily(raw, period=period, limit=limit, adjust=adjust)
    else:
        data = fetch_intraday(raw, minutes=step, limit=limit)
        # Late in the session a coarse bucket has almost nothing in it: at 13:10 a
        # 60-minute chart holds 3 candles, which looks like a broken chart. Fall back
        # to a finer grain so the user still sees a shape, and say why.
        bars = data.get("bars") or []
        if 0 < len(bars) < _MIN_INTRADAY_BARS and step > 1:
            finer = 5 if step >= 30 else 1
            alt = fetch_intraday(raw, minutes=finer, limit=limit)
            if len(alt.get("bars") or []) > len(bars):
                alt["note"] = (f"{step}分钟当前只有{len(bars)}根（今日尚未走完），"
                               f"已显示{finer}分钟")
                alt.setdefault("prev_close", data.get("prev_close"))
                data = alt
    data = _slice_bars(data, limit)
    bars = data.get("bars") or []
    data["ma"] = add_ma(bars) if bars else {}
    data["summary"] = summarize(bars, data.get("prev_close"), period=kind)
    if bars and kind == "daily":
        # last candle's own day-over-day move — the number a trader actually wants
        prev = bars[-2]["close"] if len(bars) > 1 else None
        if prev:
            data["last_change"] = round(bars[-1]["close"] - prev, 4)
            data["last_change_pct"] = round((bars[-1]["close"] - prev) / prev * 100, 2)
    data["timeframe"] = timeframe or "intraday"
    return data


def to_csv(data: dict[str, Any]) -> str:
    cols = ["t", "open", "high", "low", "close", "volume"]
    lines = [",".join(cols)]
    for b in data.get("bars") or []:
        lines.append(",".join(str(b.get(c, "")) for c in cols))
    return "\n".join(lines)
