"""Quote providers — all free/public endpoints, stdlib only.

A provider is any object exposing ``name`` and ``fetch(symbols) -> list[Quote]``
where each Quote is a dict with the canonical keys:

    symbol, name, price, prev_close, change, change_pct, currency, market,
    source, extra (dict), error (str|None)

Providers are tried in order per symbol; the first success wins. Adding a broker
feed later means writing one more provider class and appending it to
``build_providers(config)`` — nothing else changes.
"""

from __future__ import annotations

import json
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Iterable

UA = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept": "*/*",
}

TENCENT_MARKETS = {"a", "hk", "us"}


def _decode(raw: bytes) -> str:
    """Tencent/EM replies are GBK for CN payloads but may be UTF-8 for some feeds.

    Decoding order matters: try strict UTF-8 first (catches already-unicode bodies),
    then GB18030 which is a superset of GBK and handles rare-name characters. A
    latin-1 fallback never raises, so callers always get a string.
    """
    for enc in ("utf-8", "gb18030", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def http_get(url: str, *, headers: dict | None = None, timeout: float = 8.0,
             retries: int = 2, backoff: float = 0.6) -> str:
    """GET with small retry/backoff (EastMoney sporadically answers 502)."""
    last: Exception | None = None
    hdrs = {**UA, **(headers or {})}
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers=hdrs)
        try:
            ctx = ssl.create_default_context()
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                return _decode(resp.read())
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
            last = exc
            if attempt < retries:
                time.sleep(backoff * (2 ** attempt))
    raise last  # type: ignore[misc]


# ───────────────────────────── symbol normalisation ─────────────────────────────

_MARKET_PREFIX = {
    "sh": "a", "sz": "a", "bj": "a", "a": "a", "a股": "a",
    "hk": "hk", "港股": "hk",
    "us": "us", "美股": "us",
    "binance": "crypto", "okx": "crypto", "crypto": "crypto", "币": "crypto",
}


def classify(raw: str) -> dict[str, str]:
    """Normalise a user-supplied symbol into {kind, market, code, tcode, raw}.

    kind: stock|etf|fund|fundgz|crypto ;  tcode = provider-native code.
    """
    s = (raw or "").strip()
    if not s:
        return {"kind": "stock", "market": "a", "code": "", "tcode": "", "raw": raw}
    low = s.lower().replace(" ", "")

    # explicit fund namespaces
    m = re.match(r"^(fund|jj|场外基金)[:#](\d{6})$", low)
    if m:
        return {"kind": "fund", "market": "fund", "code": m.group(2), "tcode": m.group(2), "raw": raw}
    m = re.match(r"^(fundgz|gsz)[:#](\d{6})$", low)
    if m:
        return {"kind": "fundgz", "market": "fund", "code": m.group(2), "tcode": m.group(2), "raw": raw}

    # prefixed
    m = re.match(r"^(sh|sz|bj)(\d{6})$", low)
    if m:
        code = m.group(2)
        kind = ("index" if _is_index(code, m.group(1))
                else "etf" if _is_etf_code(code) else "stock")
        return {"kind": kind, "market": "a", "code": code, "tcode": m.group(1) + code, "raw": raw}
    m = re.match(r"^(hk)(\d{1,5})$", low)
    if m:
        return {"kind": "stock", "market": "hk", "code": m.group(2).zfill(5),
                "tcode": "hk" + m.group(2).zfill(5), "raw": raw}
    m = re.match(r"^(us)([A-Za-z.\-]+)$", s)  # keep case for US tickers
    if m and low.startswith("us"):
        return {"kind": "stock", "market": "us", "code": m.group(2).upper(),
                "tcode": "us" + m.group(2).upper(), "raw": raw}
    m = re.match(r"^(\d{1,5})\.hk$", low)
    if m:
        return {"kind": "stock", "market": "hk", "code": m.group(1).zfill(5),
                "tcode": "hk" + m.group(1).zfill(5), "raw": raw}

    # crypto pairs: BASE-QUOTE with quote in USDT/USDC/… or a bare coin symbol
    m = re.match(r"^([a-z0-9]{2,10})[-_/](usdt|usdc|usd|btc|eth|busd)$", low)
    if m:
        return {"kind": "crypto", "market": "crypto", "code": m.group(1).upper(),
                "tcode": f"{m.group(1).upper()}{'USDT' if m.group(2) == 'usd' else m.group(2).upper()}",
                "raw": raw}
    if re.match(r"^[A-Z0-9]{2,10}(USDT|USDC)$", s.upper()) and re.search(r"[A-Z]", s):
        return {"kind": "crypto", "market": "crypto", "code": re.sub(r"(USDT|USDC)$", "", s.upper()),
                "tcode": s.upper(), "raw": raw}
    if low in {"btc", "eth", "sol", "bnb", "xrp", "doge", "ada", "ton", "avax", "link", "ltc", "dot"}:
        return {"kind": "crypto", "market": "crypto", "code": low.upper(),
                "tcode": low.upper() + "USDT", "raw": raw}

    # bare 6-digit: A-share stocks / ETFs / funds — classified by exchange
    if re.fullmatch(r"\d{6}", low):
        ex = _a_exchange(low)
        if ex:
            # a bare 399xxx / 000xxx is an index only when it is not also a listed stock
            # (000001 = 平安银行); explicit 'sh000001' is the disambiguator.
            kind = "etf" if _is_etf_code(low) else "stock"
            return {"kind": kind, "market": "a", "code": low, "tcode": ex + low, "raw": raw}
        return {"kind": "fund", "market": "fund", "code": low, "tcode": low, "raw": raw}

    # HK bare 5-digit intraday codes like 00700
    if re.fullmatch(r"\d{5}", low):
        return {"kind": "stock", "market": "hk", "code": low, "tcode": "hk" + low, "raw": raw}

    # plain ticker → US
    if re.fullmatch(r"[A-Za-z][A-Za-z.\-]{0,9}", s):
        up = s.upper()
        # crypto majors without suffix already handled above
        return {"kind": "stock", "market": "us", "code": up, "tcode": "us" + up, "raw": raw}

    return {"kind": "stock", "market": "a", "code": low, "tcode": low, "raw": raw}


def _a_exchange(code: str) -> str | None:
    if code.startswith("399"):
        return "sz"
    if code.startswith(("60", "68", "90", "51", "58", "56", "50", "11")):
        return "sh"
    if code.startswith(("00", "30", "20", "15", "16", "12", "18")):
        return "sz"
    if code.startswith(("43", "83", "87", "92")):
        return "bj"
    return None


def resolve_index_exchange(code: str) -> str | None:
    """Exchange of a known index code, else None.

    Kept separate from ``_a_exchange``: 000001 is 平安银行 (深圳 stock) *and* 上证指数
    (上海 index), and a bare code must not be turned into an index just because the
    digits also belong to one.
    """
    for ex, codes in _INDEX_CODES.items():
        if code in codes:
            return ex
    return None


def _is_etf_code(code: str) -> bool:
    return code.startswith(("15", "16", "50", "51", "56", "58"))


# Exchange index codes. They live on the same exchanges as stocks but are not
# tradable securities, so they must not be routed to the OTC-fund NAV endpoint.
_INDEX_CODES = {
    "sh": ("000001", "000016", "000300", "000688", "000905", "000852", "000985"),
    "sz": ("399001", "399005", "399006", "399300", "399905", "399975"),
}


def _is_index(code: str, ex: str | None = None) -> bool:
    """True for a known exchange index (上证指数, 沪深300, 创业板指 …)."""
    if ex:
        return code in _INDEX_CODES.get(ex, ())
    return any(code in codes for codes in _INDEX_CODES.values())


def _alt_index_code(code: str, tried: str) -> str | None:
    """The other exchange's prefix for an index code we failed to fetch.

    ``000300`` is 沪深300 on the SH side, but 000xxx normally means Shenzhen, so the
    first attempt misses. Only index-shaped codes get a retry — a genuinely missing
    stock must not be silently swapped for a different instrument.
    """
    if not _is_index(code):
        return None
    other = "sz" if tried == "sh" else "sh"
    return other + code


def quote_stub(sym: dict[str, str], error: str) -> dict[str, Any]:
    return {
        "symbol": sym["raw"], "name": None, "price": None, "prev_close": None,
        "change": None, "change_pct": None, "currency": None, "market": sym.get("market"),
        "source": None, "extra": {}, "error": error,
    }


# ───────────────────────────── Tencent (A / HK / US) ─────────────────────────────

class TencentProvider:
    """qt.gtimg.cn — covers A-share, HK and US with one call per market batch."""

    name = "tencent"
    markets = ("a", "hk", "us")

    def fetch(self, syms: list[dict[str, str]]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for market in ("a", "hk", "us"):
            batch = [s for s in syms if s["market"] == market]
            if not batch:
                continue
            codes = ",".join(s["tcode"] for s in batch)
            try:
                text = http_get(f"https://qt.gtimg.cn/q={codes}")
            except Exception as exc:  # noqa: BLE001
                for s in batch:
                    out.setdefault(s["raw"], quote_stub(s, f"tencent: {exc}"))
                continue
            missing: list[str] = []
            for sym in batch:
                line = _find_line(text, sym["tcode"])
                q = self._parse(line, sym) if line else None
                if q:
                    out[sym["raw"]] = q
                else:
                    missing.append(sym["raw"])
            # A bare index code (000300) resolves to the SZ side, where nothing exists —
            # retry the same digits on the other exchange before giving up.
            if missing:
                retry = []
                for raw in missing:
                    sym = next(s for s in batch if s["raw"] == raw)
                    alt = _alt_index_code(sym["code"], sym["tcode"][:2])
                    if alt:
                        retry.append({**sym, "tcode": alt})
                if retry:
                    try:
                        text2 = http_get("https://qt.gtimg.cn/q=" + ",".join(r["tcode"] for r in retry))
                    except Exception:  # noqa: BLE001
                        text2 = ""
                    for r in retry:
                        line = _find_line(text2, r["tcode"]) if text2 else None
                        q = self._parse(line, r) if line else None
                        if q:
                            out[r["raw"]] = q
        return out

    @staticmethod
    def _parse(line: str, sym: dict[str, str]) -> dict[str, Any] | None:
        m = re.search(r'="([^"]*)"', line)
        if not m:
            return None
        parts = m.group(1).split("~")
        if len(parts) < 34 or not parts[2]:
            return None

        def f(i: int) -> float | None:
            try:
                return float(parts[i])
            except (IndexError, ValueError):
                return None

        market = sym["market"]
        price, prev, chg, pct = f(3), f(4), f(31), f(32)
        extra: dict[str, Any] = {}
        # Field 36 is volume in 手 (lots of 100), field 37 is turnover in 万元.
        # Normalise both to base units so callers never have to guess a scale.
        vol_lots, amount_wan = f(36), f(37)
        volume = vol_lots * 100 if vol_lots is not None else None
        amount = amount_wan * 1e4 if amount_wan is not None else None
        if market == "a":
            extra = {"open": f(5), "high": f(33), "low": f(34), "volume": volume,
                     "volume_lots": vol_lots, "amount": amount, "turnover_pct": f(38),
                     "pe": _pos(f(39)), "amplitude_pct": f(43), "mcap": f(44),
                     "pb": _pos(f(46)), "limit_up": f(47), "limit_down": f(48)}
        elif market == "hk":
            extra = {"open": f(5), "high": f(33), "low": f(34), "volume": vol_lots,
                     "volume_lots": vol_lots, "amount": amount, "pe": _pos(f(39))}
        else:
            extra = {"open": f(5), "high": f(33), "low": f(34), "volume": vol_lots,
                     "volume_lots": vol_lots, "amount": amount, "pe": _pos(f(39)),
                     "currency": parts[35] if len(parts) > 35 else None}
        return {
            "symbol": sym["raw"], "name": parts[1], "price": price, "prev_close": prev,
            "change": chg, "change_pct": pct,
            "currency": "USD" if market == "us" else ("HKD" if market == "hk" else "CNY"),
            "market": market, "source": "tencent",
            "as_of": parts[30] if len(parts) > 30 else None,
            "extra": extra, "error": None,
        }


def _find_line(text: str, tcode: str) -> str | None:
    for line in text.splitlines():
        if f"v_{tcode}=" in line:
            return line
    return None


def _pos(v: float | None) -> float | None:
    """Ratios (PE/PB) come back as 0.0 for instruments that have none (ETFs) — treat as missing."""
    return v if v else None


# ───────────────────────────── EastMoney (ETF / LOF) ─────────────────────────────

EM_REFERER = {"Referer": "https://quote.eastmoney.com/"}
EM_FIELDS = "f43,f44,f45,f46,f47,f48,f57,f58,f59,f60,f86,f169,f170,f168"


def em_secid(tcode: str) -> str:
    """sh600519 → 1.600519, sz159915 → 0.159915."""
    ex, code = tcode[:2], tcode[2:]
    return f"{1 if ex == 'sh' else 0}.{code}"


class EastMoneyProvider:
    """push2 ulist.np — batch ETF/stock quotes, used as the fallback for A-share."""

    name = "eastmoney"
    markets = ("a",)

    def fetch(self, syms: list[dict[str, str]]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        batch = [s for s in syms if s["market"] == "a"]
        if not batch:
            return out
        by_code = {s["code"]: s for s in batch}
        secids = ",".join(em_secid(s["tcode"]) for s in batch)
        url = f"https://push2.eastmoney.com/api/qt/ulist.np/get?secids={secids}&fields={EM_FIELDS}"
        try:
            data = json.loads(http_get(url, headers=EM_REFERER))
        except Exception as exc:  # noqa: BLE001
            for s in batch:
                out[s["raw"]] = quote_stub(s, f"eastmoney: {exc}")
            return out
        diff = ((data or {}).get("data") or {}).get("diff") or []
        for row in diff:
            code = str(row.get("f12") or "")
            sym = by_code.get(code)
            if not sym:
                continue
            price = _scaled(row.get("f43"))
            prev = _scaled(row.get("f60"))
            chg = _scaled(row.get("f169"))
            pct = _scaled(row.get("f170"))
            out[sym["raw"]] = {
                "symbol": sym["raw"], "name": row.get("f58"), "price": price, "prev_close": prev,
                "change": chg, "change_pct": pct, "currency": "CNY", "market": "a",
                "source": "eastmoney",
                "extra": {"open": _scaled(row.get("f46")), "high": _scaled(row.get("f44")),
                          "low": _scaled(row.get("f45")), "volume": _scaled(row.get("f47")),
                          "amount": _scaled(row.get("f48"))},
                "error": None,
            }
        return out


def _scaled(v: Any) -> float | None:
    """EastMoney returns ints scaled by 100/1000 or the '-' placeholder."""
    if v is None or v == "-" or v == "":
        return None
    try:
        return float(v) / 100.0
    except (TypeError, ValueError):
        return None


# ───────────────────────────── OTC public funds ─────────────────────────────

class FundNAVProvider:
    """Daily NAV for 场外基金 via api.fund.eastmoney.com f10/lsjz (+ realtime estimate)."""

    name = "fund"
    markets = ("fund",)

    def fetch(self, syms: list[dict[str, str]]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        funds = [s for s in syms if s["market"] == "fund"]
        if not funds:
            return out
        with ThreadPoolExecutor(max_workers=min(6, len(funds))) as pool:
            for q in pool.map(self._one, funds):
                out[q["symbol"]] = q
        return out

    def _one(self, sym: dict[str, str]) -> dict[str, Any]:
        code = sym["code"]
        headers = {"Referer": "https://fundf10.eastmoney.com/"}
        nav = gz = None
        nav_err = None
        meta = self._meta(code)
        try:
            raw = http_get(
                f"https://api.fund.eastmoney.com/f10/lsjz?fundCode={code}&pageIndex=1&pageSize=2",
                headers=headers, timeout=10,
            )
            payload = json.loads(raw)
            rows = ((payload or {}).get("Data") or {}).get("LSJZList") or []
            if rows:
                nav = {
                    "date": rows[0].get("FSRQ"),
                    "nav": _float(rows[0].get("DWJZ")),
                    "acc_nav": _float(rows[0].get("LJJZ")),
                    "change_pct": _float(rows[0].get("JZZZL")),
                    "prev_nav": _float(rows[1].get("DWJZ")) if len(rows) > 1 else None,
                    "subscribe_status": rows[0].get("SGZT"),
                    "redeem_status": rows[0].get("SHZT"),
                }
        except Exception as exc:  # noqa: BLE001
            nav_err = f"{type(exc).__name__}: {exc}"

        gz = self._estimate(code)
        if nav is None and gz is None:
            return quote_stub(sym, nav_err or "fund: no data")

        meta = self._meta(code)
        price = (gz or {}).get("estimate") if gz else None
        base = price if price is not None else (nav or {}).get("nav")
        pct = (gz or {}).get("estimate_pct") if gz else None
        if pct is None:
            pct = (nav or {}).get("change_pct")
        prev = (nav or {}).get("prev_nav")
        chg = round(base - prev, 4) if (base is not None and prev) else None
        return {
            "symbol": sym["raw"],
            "name": meta.get("name") or (f"基金{code}"),
            "price": base,
            "prev_close": prev,
            "change": chg,
            "change_pct": pct,
            "currency": "CNY",
            "market": "fund",
            "source": "fundnav",
            "as_of": (gz or {}).get("time") or (nav or {}).get("date"),
            "extra": {
                "nav": (nav or {}).get("nav"),
                "nav_date": (nav or {}).get("date"),
                "acc_nav": (nav or {}).get("acc_nav"),
                "estimate": (gz or {}).get("estimate"),
                "estimate_time": (gz or {}).get("time"),
                "fund_type": meta.get("type"),
                "company": meta.get("company"),
                "size": meta.get("size"),
                "is_estimate": bool(gz),
            },
            "error": nav_err if nav is None else None,
        }

    @staticmethod
    def _estimate(code: str) -> dict[str, Any] | None:
        """Realtime intraday NAV estimate; the endpoint is flaky, so failure ⇒ None."""
        try:
            text = http_get(
                f"https://fundgz.1234567.com.cn/js/{code}.js?rt={int(time.time() * 1000)}",
                headers={"Referer": "https://fund.eastmoney.com/"}, timeout=6, retries=0,
            )
            m = re.search(r"jsonpgz\((\{.*\})\)", text)
            if not m:
                return None
            d = json.loads(m.group(1))
            return {"estimate": _float(d.get("gsz")), "estimate_pct": _float(d.get("gszzl")),
                    "time": d.get("gztime"), "name": d.get("name")}
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _meta(code: str) -> dict[str, Any]:
        cache = _META_CACHE.get(code)
        if cache and time.time() - cache[0] < 3600:
            return cache[1]
        meta: dict[str, Any] = {}
        try:
            raw = http_get(
                "https://fundmobapi.eastmoney.com/FundMNewApi/FundMNDetailInformation"
                f"?FCODE={code}&deviceid=hermes&plat=Android&product=EFund&version=1",
                timeout=8, retries=0,
            )
            d = (json.loads(raw) or {}).get("Datas") or {}
            size = d.get("ENDNAV")
            meta = {
                "name": d.get("SHORTNAME"), "type": d.get("FTYPE"), "company": d.get("JJGS"),
                "size": f"{float(size) / 1e8:.1f}亿" if size else None,
                "manager": d.get("JJJL"),
            }
        except Exception:  # noqa: BLE001
            meta = {}
        _META_CACHE[code] = (time.time(), meta)
        return meta


_META_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


# ───────────────────────────── Crypto (Binance → OKX) ─────────────────────────────

class BinanceProvider:
    name = "binance"
    markets = ("crypto",)

    def fetch(self, syms: list[dict[str, str]]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        batch = [s for s in syms if s["market"] == "crypto"]
        if not batch:
            return out
        by_t = {s["tcode"]: s for s in batch}
        symbols = json.dumps(sorted(by_t), separators=(",", ":"))
        url = "https://api.binance.com/api/v3/ticker/24hr?symbols=" + urllib.parse.quote(symbols)
        try:
            rows = json.loads(http_get(url, timeout=8))
        except Exception as exc:  # noqa: BLE001
            for s in batch:
                out[s["raw"]] = quote_stub(s, f"binance: {exc}")
            return out
        for row in rows if isinstance(rows, list) else [rows]:
            sym = by_t.get(row.get("symbol"))
            if not sym:
                continue
            price = _float(row.get("lastPrice"))
            prev = _float(row.get("prevClosePrice"))
            out[sym["raw"]] = {
                "symbol": sym["raw"], "name": sym["code"], "price": price, "prev_close": prev,
                "change": _float(row.get("priceChange")),
                "change_pct": _float(row.get("priceChangePercent")),
                "currency": "USDT", "market": "crypto", "source": "binance",
                "extra": {"high_24h": _float(row.get("highPrice")),
                          "low_24h": _float(row.get("lowPrice")),
                          "quote_volume": _float(row.get("quoteVolume"))},
                "error": None,
            }
        return out


class OKXProvider:
    name = "okx"
    markets = ("crypto",)

    def fetch(self, syms: list[dict[str, str]]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for sym in [s for s in syms if s["market"] == "crypto"]:
            inst = sym["tcode"].replace("USDT", "-USDT").replace("USDC", "-USDC")
            try:
                d = json.loads(http_get(f"https://www.okx.com/api/v5/market/ticker?instId={inst}"))["data"][0]
                out[sym["raw"]] = {
                    "symbol": sym["raw"], "name": sym["code"], "price": _float(d.get("last")),
                    "prev_close": _float(d.get("open24h")), "change": None,
                    "change_pct": _pct_between(d.get("last"), d.get("open24h")),
                    "currency": "USDT", "market": "crypto", "source": "okx",
                    "extra": {"high_24h": _float(d.get("high24h")), "low_24h": _float(d.get("low24h")),
                              "volume_24h": _float(d.get("vol24h"))},
                    "error": None,
                }
            except Exception as exc:  # noqa: BLE001
                out[sym["raw"]] = quote_stub(sym, f"okx: {exc}")
        return out


def _pct_between(a: Any, b: Any) -> float | None:
    x, y = _float(a), _float(b)
    if x is None or not y:
        return None
    return round((x - y) / y * 100, 2)


# ───────────────────────────── search ─────────────────────────────

def search_instruments(query: str, limit: int = 8) -> list[dict[str, Any]]:
    """Resolve a name/partial code to tradable symbols (EastMoney suggest + fund suggest)."""
    q = urllib.parse.quote(query)
    results: list[dict[str, Any]] = []
    try:
        raw = http_get(
            f"https://searchapi.eastmoney.com/api/suggest/get?input={q}&type=14&count={limit}",
            timeout=6, retries=1,
        )
        for row in ((json.loads(raw) or {}).get("QuotationCodeTable") or {}).get("Data") or []:
            qid = row.get("QuoteID") or ""
            market_id, _, code = qid.partition(".")
            cls = (row.get("Classify") or "").strip().lower()
            mkt = str(row.get("MarketType") or "")
            type_name = row.get("SecurityTypeName") or ""
            # Classify comes back as AStock / HK / UsStock / Fund / Index / Bond …
            # MarketType is the stable numeric exchange id (1 沪, 2 深, 5 港, 7 美).
            if cls not in {"astock", "hk", "hkstock", "usstock", "fund", "etf", "index", "bond"}:
                continue
            if cls == "hk" or mkt == "5":
                sym, kind = "hk" + code.zfill(5), "stock"
            elif cls == "usstock" or mkt == "7":
                sym, kind = "us" + code, "stock"
            elif cls == "fund":
                # ETFs/LOFs get Classify=Fund but carry a live QuoteID; only codes with no
                # exchange quote are OTC funds that need the daily-NAV endpoint.
                etf = _is_etf_code(code)
                sym, kind = (code if etf else "fund:" + code), ("etf" if etf else "fund")
            elif cls == "etf":
                sym, kind = code, "etf"
            elif cls == "index":
                sym, kind = code, "index"
            else:
                sym, kind = code, "stock"
            results.append({"symbol": sym, "name": row.get("Name"),
                            "type": type_name or cls, "market": market_id, "kind": kind})
    except Exception:  # noqa: BLE001
        pass

    if len(results) < limit:
        try:
            raw = http_get(
                f"https://fundsuggest.eastmoney.com/FundSearch/api/FundSearchAPI.ashx?m=1&key={q}",
                timeout=6, retries=1,
            )
            for row in (json.loads(raw) or {}).get("Datas") or []:
                code, name = row.get("CODE"), row.get("NAME")
                if code and name and not any(r["symbol"].endswith(code) for r in results):
                    results.append({"symbol": "fund:" + code, "name": name, "type": "场外基金",
                                    "market": "fund", "kind": "fund"})
                if len(results) >= limit:
                    break
        except Exception:  # noqa: BLE001
            pass
    return results[:limit]


def _float(v: Any) -> float | None:
    try:
        f = float(v)
        return f if f == f else None  # NaN guard
    except (TypeError, ValueError):
        return None


# ───────────────────────────── registry ─────────────────────────────

def build_providers(config: dict | None = None) -> list[Any]:
    """Ordered provider chain. ``config['providers']`` may reorder/disable by name."""
    config = config or {}
    default = [TencentProvider(), EastMoneyProvider(), FundNAVProvider(), BinanceProvider(), OKXProvider()]
    order = config.get("providers") or []
    if not order:
        return default
    by_name = {p.name: p for p in default}
    extra = config.get("custom_providers") or {}
    chain = [by_name[n] for n in order if n in by_name]
    for name, spec in extra.items():
        fn = _load_custom_provider(name, spec)
        if fn:
            chain.insert(0, fn)
    return chain or default


def _load_custom_provider(name: str, spec: dict) -> Any:
    """A custom provider is ``{'module': 'my_pkg.feed', 'class': 'MyFeed'}`` or
    ``{'command': ['my-cli', '--json']}`` returning the canonical quote list."""
    try:
        if spec.get("module"):
            import importlib
            mod = importlib.import_module(spec["module"])
            return getattr(mod, spec.get("class") or "Provider")()
        if spec.get("command"):
            return _CommandProvider(name, spec["command"])
    except Exception:  # noqa: BLE001
        return None
    return None


class _CommandProvider:
    """Adapter that shells out to an external CLI and expects JSON on stdout."""

    markets = ("a", "hk", "us", "fund", "crypto")

    def __init__(self, name: str, command: Iterable[str]):
        self.name = name
        self.command = list(command)

    def fetch(self, syms: list[dict[str, str]]) -> dict[str, dict[str, Any]]:
        import subprocess
        out: dict[str, dict[str, Any]] = {}
        try:
            raw = subprocess.run(
                [*self.command, *[s["raw"] for s in syms]],
                capture_output=True, text=True, timeout=20, check=False,
            ).stdout
            payload = json.loads(raw)
            rows = payload.get("quotes") if isinstance(payload, dict) else payload
            for row in rows or []:
                if isinstance(row, dict) and row.get("symbol"):
                    out[row["symbol"]] = {**row, "source": self.name, "error": row.get("error")}
        except Exception as exc:  # noqa: BLE001
            for s in syms:
                out[s["raw"]] = quote_stub(s, f"{self.name}: {exc}")
        return out
