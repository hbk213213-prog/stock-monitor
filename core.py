"""Core engine: state store, portfolio maths, alert evaluation, monitor pass, reports.

State lives in Hermes' plugin-data dir when running inside Hermes, and falls back
to ``$STOCK_MONITOR_HOME`` / ``~/.stock-monitor`` so the stdlib CLI, the MCP server
and any other agent read the *same* file.
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from . import providers as prov
from . import market_hours
from . import fx

STATE_VERSION = 1
DEFAULT_CONFIG: dict[str, Any] = {
    "providers": [],            # [] = built-in chain
    "custom_providers": {},     # {"my-broker": {"command": ["my-cli"]}}
    "currency": "CNY",
    "monitor": {"drop_pct": 5, "spike_pct": 5, "quiet_until_armed": True},
    "dashboard": {"history_points": 60},
}


# ───────────────────────────── state home ─────────────────────────────

def state_home() -> Path:
    """One state directory for every entry point.

    Resolution order matters: the standalone CLI (``python3 -m stock_monitor``) runs
    outside Hermes and cannot import ``plugins.plugin_storage``, so it used to fall
    back to ``~/.stock-monitor`` while the Hermes plugin wrote to
    ``~/.hermes/plugin-data/stock-monitor`` — two different books for one user. The
    Hermes location is authoritative and is resolved *without* importing Hermes:
    it is just ``$HERMES_HOME/plugin-data/stock-monitor``.
    """
    env = os.environ.get("STOCK_MONITOR_HOME")
    if env:
        return Path(env).expanduser()
    try:  # inside Hermes: profile-safe plugin-data dir (resolves $HERMES_HOME)
        from plugins.plugin_storage import plugin_data_dir  # type: ignore
        return plugin_data_dir("stock-monitor")
    except Exception:  # noqa: BLE001 — standalone CLI / other agents
        pass
    hermes_home = os.environ.get("HERMES_HOME")
    base = Path(hermes_home).expanduser() if hermes_home else Path.home() / ".hermes"
    return base / "plugin-data" / "stock-monitor"


class Store:
    """Tiny JSON store with atomic writes and a merge-friendly schema."""

    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else state_home() / "state.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            return self._blank()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return self._blank()
        return self._migrate(data)

    @staticmethod
    def _blank() -> dict[str, Any]:
        return {
            "version": STATE_VERSION,
            "config": json.loads(json.dumps(DEFAULT_CONFIG)),
            "watchlist": [],
            "holdings": {},
            "alerts": [],
            "triggered": [],
            "watch_events": {},
            "last_quote": {},
            "history": {},
            "updated_at": None,
        }

    def _migrate(self, data: dict[str, Any]) -> dict[str, Any]:
        base = self._blank()
        if not isinstance(data, dict):
            return base
        for key, val in base.items():
            if key not in data:
                data[key] = val
        data["config"] = {**base["config"], **(data.get("config") or {})}
        data["version"] = STATE_VERSION
        return data

    def save(self, data: dict[str, Any]) -> None:
        data["updated_at"] = _now_iso()
        payload = json.dumps(data, ensure_ascii=False, indent=2, default=str)
        lock = self.path.with_suffix(".lock")
        try:
            import fcntl
            with open(lock, "w") as fh:
                fcntl.flock(fh, fcntl.LOCK_EX)
                try:
                    self._atomic_write(payload)
                finally:
                    fcntl.flock(fh, fcntl.LOCK_UN)
        except ImportError:      # Windows: best effort, atomic rename still prevents torn files
            self._atomic_write(payload)

    def _atomic_write(self, payload: str) -> None:
        tmp = self.path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(payload, encoding="utf-8")
        tmp.replace(self.path)

    def update(self, mutate) -> dict[str, Any]:
        """Read-modify-write under the lock, so two concurrent tools cannot lose an add.

        ``mutate(state) -> Any`` may edit ``state`` in place; the state is saved
        afterwards. Returns whatever ``mutate`` returns.

        The save is done with ``_atomic_write`` directly: calling ``save()`` here would
        try to take the very lock this function already holds and deadlock.
        """
        lock = self.path.with_suffix(".lock")
        try:
            import fcntl
        except ImportError:              # Windows: no flock, rely on atomic rename
            state = self.load()
            result = mutate(state)
            state["updated_at"] = _now_iso()
            self._atomic_write(json.dumps(state, ensure_ascii=False, indent=2, default=str))
            return result

        with open(lock, "w") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                state = self.load()
                result = mutate(state)
                state["updated_at"] = _now_iso()
                self._atomic_write(json.dumps(state, ensure_ascii=False, indent=2, default=str))
                return result
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)


def _now_iso() -> str:
    return datetime.now().astimezone().replace(microsecond=0).isoformat()


# ───────────────────────────── engine ─────────────────────────────

@dataclass
class Engine:
    store: Store = field(default_factory=Store)
    _providers: list[Any] | None = None
    _cache: dict[str, tuple[float, dict[str, Any]]] = field(default_factory=dict)
    # Tencent/EastMoney tick roughly every 3s, so a longer TTL silently serves stale
    # prices. Live reads bypass the cache entirely; interactive reads reuse a quote for
    # at most `cache_ttl` seconds to avoid hammering the feed inside one tool call.
    cache_ttl: float = 3.0
    # injectable for tests/offline use — default hits the live feed
    quotes_fn: Any = None
    fx_fn: Any = None

    # ---- config -------------------------------------------------------
    @property
    def config(self) -> dict[str, Any]:
        return self.store.load().get("config") or {}

    def providers(self) -> list[Any]:
        if self._providers is None:
            self._providers = prov.build_providers(self.config)
        return self._providers

    def rates(self, currencies: set[str]) -> dict[str, dict]:
        if self.fx_fn is not None:
            return self.fx_fn(currencies)
        return fx.get_rates(currencies)

    # ---- quotes -------------------------------------------------------
    def quotes(self, symbols: list[str], *, use_cache: bool = True) -> list[dict[str, Any]]:
        if self.quotes_fn is not None:
            return self.quotes_fn(symbols, use_cache=use_cache)
        state = self.store.load()
        names = {h.get("symbol"): h.get("name") for h in state["holdings"].values()}
        names.update({w.get("symbol"): w.get("name") for w in state["watchlist"]})
        now = time.time()

        wanted: list[dict[str, str]] = []
        out: dict[str, dict[str, Any]] = {}
        for raw in symbols:
            sym = prov.classify(raw)
            if not sym["code"]:
                out[raw] = prov.quote_stub(sym, "empty symbol")
                continue
            cached = self._cache.get(raw)
            if use_cache and cached and now - cached[0] < self.cache_ttl:
                out[raw] = cached[1]
                continue
            wanted.append(sym)

        if wanted:
            fetched = self._fetch_chain(wanted)
            for raw, q in fetched.items():
                self._cache[raw] = (now, q)
                out[raw] = q

        results = []
        for raw in symbols:
            q = out.get(raw) or prov.quote_stub(prov.classify(raw), "not fetched")
            if not q.get("name") and names.get(raw):
                q["name"] = names[raw]
            results.append(q)
        return results

    def _fetch_chain(self, syms: list[dict[str, str]]) -> dict[str, dict[str, Any]]:
        remaining = {s["raw"]: s for s in syms}
        got: dict[str, dict[str, Any]] = {}
        attempted: set[str] = set()
        for provider in self.providers():
            batch = [s for s in remaining.values() if s["market"] in getattr(provider, "markets", ())]
            if not batch:
                continue
            attempted.update(s["raw"] for s in batch)
            try:
                result = provider.fetch(batch)
            except Exception as exc:  # noqa: BLE001
                result = {s["raw"]: prov.quote_stub(s, f"{provider.name}: {exc}") for s in batch}
            for raw, q in result.items():
                if q and q.get("price") is not None:
                    got[raw] = q
                    remaining.pop(raw, None)
        for raw, s in remaining.items():
            reason = "no provider covers this symbol" if raw not in attempted else "providers returned no data"
            got[raw] = prov.quote_stub(s, reason)
        return got

    # ---- watchlist ----------------------------------------------------
    def watchlist_add(self, symbols: list[str], note: str = "") -> list[str]:
        # resolve quotes before locking; dedupe inside the critical section
        quotes = {q["symbol"]: q for q in self.quotes([s for s in symbols if s])} if symbols else {}
        added: list[str] = []

        def mutate(state: dict[str, Any]) -> None:
            existing = {w["symbol"] for w in state["watchlist"]}
            pending: list[str] = []
            for raw in symbols:
                if not raw or raw in existing or raw in pending:
                    continue
                pending.append(raw)
            for raw in pending:
                sym = prov.classify(raw)
                q = quotes.get(raw) or {}
                state["watchlist"].append({
                    "symbol": raw, "name": q.get("name"), "kind": sym["kind"],
                    "market": sym["market"], "note": note, "added_at": _now_iso(),
                })
                added.append(raw)

        self.store.update(mutate)
        return added

    def watchlist_remove(self, symbols: list[str]) -> list[str]:
        state = self.store.load()
        drop = set(symbols)
        present = {w["symbol"] for w in state["watchlist"]} & drop
        state["watchlist"] = [w for w in state["watchlist"] if w["symbol"] not in drop]
        self.store.save(state)
        return sorted(present)

    def watchlist_view(self) -> dict[str, Any]:
        state = self.store.load()
        items = list(state["watchlist"])
        quotes = {q["symbol"]: q for q in self.quotes([w["symbol"] for w in items])} if items else {}
        rows = []
        for w in items:
            q = quotes.get(w["symbol"]) or {}
            rows.append({**w, "quote": q})
        return {"watchlist": rows, "count": len(rows)}

    # ---- holdings -----------------------------------------------------
    def holding_upsert(self, symbol: str, shares=None, cost=None, kind: str | None = None,
                       name: str = "", allow_buy: bool = False, note: str = "") -> dict[str, Any]:
        symbol = (symbol or "").strip()
        if not symbol:
            return {"ok": False, "error": "symbol is required"}
        try:
            shares = float(shares) if shares is not None else None
            cost = float(cost) if cost is not None else None
        except (TypeError, ValueError):
            return {"ok": False, "error": "shares/cost must be numbers"}
        if shares is None and cost is None:
            return {"ok": False, "error": "give at least shares or cost"}

        sym = prov.classify(symbol)
        q = self.quotes([symbol])[0]      # network before taking the lock, never inside
        outcome: dict[str, Any] = {}

        def mutate(state: dict[str, Any]) -> None:
            key = symbol
            cur = state["holdings"].get(key)
            if cur and allow_buy and shares and cost is not None and shares > 0:
                old_shares = float(cur.get("shares") or 0)
                old_cost = float(cur.get("cost") or 0)
                new_shares = old_shares + shares
                cur["cost"] = round((old_shares * old_cost + shares * cost) / new_shares, 6) if new_shares else cost
                cur["shares"] = round(new_shares, 6)
            else:
                cur = cur or {"symbol": symbol, "created_at": _now_iso(), "realized_pnl": 0.0}
                if shares is not None:
                    cur["shares"] = round(shares, 6)
                if cost is not None:
                    cur["cost"] = round(cost, 6)
            cur.setdefault("kind", kind or sym["kind"])
            if kind:
                cur["kind"] = kind
            if name:
                cur["name"] = name
            elif not cur.get("name") and q.get("name"):
                cur["name"] = q["name"]
            if note:
                cur["note"] = note
            cur["updated_at"] = _now_iso()
            state["holdings"][key] = cur
            outcome["holding"] = cur

        self.store.update(mutate)
        return {"ok": True, "holding": outcome.get("holding"), "quote": q}

    def holding_remove(self, symbol: str) -> dict[str, Any]:
        state = self.store.load()
        existed = state["holdings"].pop(symbol, None) is not None
        self.store.save(state)
        return {"ok": existed, "removed": symbol if existed else None,
                "error": None if existed else f"{symbol} not in portfolio"}

    def portfolio_view(self, prefetched: dict[str, dict] | None = None) -> dict[str, Any]:
        state = self.store.load()
        holdings = list(state["holdings"].values())
        base = (self.config.get("currency") or "CNY").upper()
        if not holdings:
            return {"holdings": [], "totals": _empty_totals(base), "count": 0,
                    "by_currency": {}, "fx": {}, "notes": []}

        if prefetched is not None:
            quotes = prefetched
        else:
            quotes = {q["symbol"]: q for q in self.quotes([h["symbol"] for h in holdings])}
        # collect every currency in the book, then fetch rates for the non-base ones
        curs = {(quotes.get(h["symbol"]) or {}).get("currency") or base for h in holdings}
        rates = self.rates({c for c in curs if c} | {base}) if len(curs) > 1 or base != "CNY" else \
            {base: {"rate": 1.0, "source": "base", "stale": False}}

        rows, by_cur, notes = [], {}, []
        totals = _empty_totals(base)
        for h in holdings:
            q = quotes.get(h["symbol"]) or {}
            cur = (q.get("currency") or base).upper()
            shares = float(h.get("shares") or 0)
            cost = float(h.get("cost") or 0)
            price = q.get("price")
            mv = (price * shares) if (price is not None and shares) else None
            cb = cost * shares
            pnl = (mv - cb) if (mv is not None and cb) else None
            pnl_pct = (pnl / cb * 100) if (pnl is not None and cb) else None
            day_pnl = ((q.get("change") or 0) * shares) if (q.get("change") is not None and shares) else None

            mv_base = fx.convert(mv, cur, rates)
            cb_base = fx.convert(cb, cur, rates) if cb else None
            pnl_base = fx.convert(pnl, cur, rates)
            day_base = fx.convert(day_pnl, cur, rates)
            converted = mv_base is not None or mv is None
            if not converted:
                notes.append(f"{h['symbol']}（{cur}）缺少汇率，未计入合计")

            bucket = by_cur.setdefault(cur, {"currency": cur, "market_value": 0.0,
                                             "pnl": 0.0, "day_pnl": 0.0, "count": 0})
            bucket["count"] += 1
            for key, val in (("market_value", mv), ("pnl", pnl), ("day_pnl", day_pnl)):
                if val is not None:
                    bucket[key] += val

            rows.append({
                **h, "quote": q, "currency": cur, "converted": converted,
                "market_value": _r(mv), "cost_basis": _r(cb) if cb else None,
                "pnl": _r(pnl), "pnl_pct": _r(pnl_pct), "day_pnl": _r(day_pnl),
                "market_value_base": _r(mv_base), "pnl_base": _r(pnl_base),
                "day_pnl_base": _r(day_base),
                "price": price, "change_pct": q.get("change_pct"),
            })
            if converted:
                totals["market_value"] += mv_base or 0.0
                totals["cost_basis"] += cb_base or 0.0
                totals["pnl"] += pnl_base or 0.0
                totals["day_pnl"] += day_base or 0.0

        if totals["cost_basis"]:
            totals["pnl_pct"] = round(totals["pnl"] / totals["cost_basis"] * 100, 2)
        for key in ("market_value", "cost_basis", "pnl", "day_pnl"):
            totals[key] = _r(totals[key])
        totals["currency"] = base
        totals["mixed"] = len(by_cur) > 1
        if totals["mixed"]:
            totals["as_of_rates"] = {c: (rates[c].get("rate") if c in rates else None)
                                     for c in by_cur if c != base}
            stale = [c for c in by_cur if c != base and rates.get(c, {}).get("stale")]
            if stale:
                notes.append("汇率不是实时值：" + "、".join(sorted(stale)))

        for b in by_cur.values():
            for key in ("market_value", "pnl", "day_pnl"):
                b[key] = _r(b[key])

        rows.sort(key=lambda r: (r.get("market_value_base") or 0), reverse=True)
        return {"holdings": rows, "totals": totals, "count": len(rows),
                "by_currency": by_cur, "fx": {c: v for c, v in rates.items() if c != base},
                "notes": notes}

    # ---- alerts -------------------------------------------------------
    def alert_add(self, symbol: str, op: str = ">", price=None, pct=None, note: str = "") -> dict[str, Any]:
        symbol = (symbol or "").strip()
        if not symbol:
            return {"ok": False, "error": "symbol is required"}
        try:
            price = float(price) if price is not None else None
            pct = float(pct) if pct is not None else None
        except (TypeError, ValueError):
            return {"ok": False, "error": "price/pct must be numbers"}
        if price is None and pct is None:
            return {"ok": False, "error": "give price (with op) or pct (day change %)"}
        if op not in {">", "<", ">=", "<="}:
            return {"ok": False, "error": "op must be one of > < >= <="}
        state = self.store.load()
        rule = {
            "id": uuid.uuid4().hex[:8], "symbol": symbol, "op": op,
            "price": price, "pct": pct, "note": note,
            "state": "armed", "created_at": _now_iso(), "fired_at": None,
            "desc": (f"price {op} {price}" if price is not None else f"day change {op} {pct}%"),
        }
        if pct is not None and price is None:
            rule["desc"] = f"day change {'>=' if op == '>' else '<=' if op == '<' else op} {pct}%"
        state["alerts"].append(rule)
        self.store.save(state)
        return {"ok": True, "alert": rule}

    def alert_remove(self, rule_id: str | None) -> dict[str, Any]:
        state = self.store.load()
        before = len(state["alerts"])
        state["alerts"] = [a for a in state["alerts"] if a["id"] != (rule_id or "")]
        self.store.save(state)
        ok = len(state["alerts"]) < before
        return {"ok": ok, "removed": rule_id if ok else None,
                "error": None if ok else f"no alert with id {rule_id!r}"}

    def alert_list(self) -> list[dict[str, Any]]:
        return list(self.store.load()["alerts"])

    def alert_rearm(self, rule_id: str | None = None) -> int:
        state = self.store.load()
        n = 0
        for a in state["alerts"]:
            if rule_id is None or a["id"] == rule_id:
                a["state"] = "armed"
                a["fired_at"] = None
                n += 1
        self.store.save(state)
        return n

    def _evaluate_alerts(self, quotes: dict[str, dict[str, Any]], *, mark: bool) -> list[dict[str, Any]]:
        """Evaluate armed rules. With ``mark`` the armed→fired transition is atomic so two
        concurrent monitor runs cannot both notify for one condition."""
        fired: list[dict[str, Any]] = []

        def mutate(state: dict[str, Any]) -> None:
            for rule in state["alerts"]:
                if rule.get("state") == "fired":
                    continue
                q = quotes.get(rule["symbol"])
                if not q or q.get("price") is None:
                    continue
                hit, value = _rule_hit(rule, q)
                if not hit:
                    continue
                entry = {
                    "id": rule["id"], "symbol": rule["symbol"], "name": q.get("name"),
                    "rule": rule.get("desc"), "value": value, "price": q.get("price"),
                    "change_pct": q.get("change_pct"), "note": rule.get("note") or "",
                    "fired_at": _now_iso(),
                }
                fired.append(entry)
                if mark:
                    rule["state"] = "fired"
                    rule["fired_at"] = entry["fired_at"]
                    state["triggered"].append(entry)
            if mark and fired:
                state["triggered"] = state["triggered"][-200:]

        if mark:
            self.store.update(mutate)
        else:
            mutate(self.store.load())   # dry run: results discarded, nothing written
        return fired

    # ---- monitoring ---------------------------------------------------
    def run_monitor(self, drop_pct: float | None = None, spike_pct: float | None = None,
                    mark: bool = True, ignore_hours: bool = False) -> dict[str, Any]:
        cfg = (self.config.get("monitor") or {})
        drop_pct = cfg.get("drop_pct", 5) if drop_pct is None else drop_pct
        spike_pct = cfg.get("spike_pct", 5) if spike_pct is None else spike_pct

        state = self.store.load()
        held = {h["symbol"] for h in state["holdings"].values()}
        watched = {w["symbol"] for w in state["watchlist"]}
        alert_syms = {a["symbol"] for a in state["alerts"]}
        universe = sorted(held | watched | alert_syms)
        if not universe:
            return {"ok": True, "universe": 0, "findings": [], "fired_alerts": [],
                    "summary": "监控列表为空：先用 stock_portfolio / stock_watchlist 添加标的。",
                    "market_status": market_hours.describe_now()}

        markets = {prov.classify(s)["market"] for s in universe}
        status = {m: market_hours.market_state(m) for m in sorted(markets)}
        live = any(st["open"] for st in status.values())

        quotes_list = self.quotes(universe, use_cache=True)
        quotes = {q["symbol"]: q for q in quotes_list}

        moves, findings = [], []
        for sym in universe:
            q = quotes.get(sym) or {}
            pct = q.get("change_pct")
            if q.get("error") or pct is None:
                continue
            if pct <= -abs(drop_pct):
                moves.append({"symbol": sym, "name": q.get("name"), "kind": "drop",
                              "change_pct": pct, "price": q.get("price")})
            elif pct >= abs(spike_pct):
                moves.append({"symbol": sym, "name": q.get("name"), "kind": "spike",
                              "change_pct": pct, "price": q.get("price")})

        # first-seen tracking for watchlist symbols, so the digest can say "new"
        now = _now_iso()
        events = state.setdefault("watch_events", {})
        for w in state["watchlist"]:
            events.setdefault(w["symbol"], {"first_seen": now})

        # Outside trading hours a "move" is just the previous close repeated — reporting it
        # every run is noise. Say so instead and do not re-fire alerts on stale prices.
        stale_only = (not live) and not ignore_hours
        if stale_only:
            fired: list[dict[str, Any]] = []
        else:
            fired = self._evaluate_alerts(quotes, mark=mark)
        findings = [*moves, *({"kind": "alert", **f} for f in fired)]

        portfolio = self.portfolio_view()
        summary = _monitor_summary(findings, portfolio, quotes, universe, stale_only)
        result = {
            "ok": True, "universe": len(universe), "at": now,
            "market_open": live, "market_status": status,
            "stale": stale_only,
            "moves": moves, "fired_alerts": fired, "findings": findings,
            "portfolio_totals": portfolio.get("totals"),
            "summary": summary, "quotes": quotes_list,
        }
        if mark:
            state = self.store.load()
            points = int((self.config.get("dashboard") or {}).get("history_points", 240))
            state["last_quote"] = {k: {"price": v.get("price"), "change_pct": v.get("change_pct"),
                                       "name": v.get("name"), "at": now}
                                   for k, v in quotes.items()}
            for k, v in state["last_quote"].items():
                if v["price"] is None:
                    continue
                hist = state["history"].setdefault(k, [])
                # outside trading hours prices do not move; do not pad the chart with clones
                if hist and hist[-1].get("p") == v["price"] and stale_only:
                    continue
                hist.append({"t": now, "p": v["price"]})
                state["history"][k] = hist[-points:]
            state["last_monitor"] = {"at": now, "findings": len(findings),
                                     "market_open": live}
            self.store.save(state)
        return result

    # ---- reports ------------------------------------------------------
    def markdown_report(self, kind: str = "full") -> str:
        cfg = self.config.get("monitor") or {}
        drop, spike = cfg.get("drop_pct", 5), cfg.get("spike_pct", 5)
        lines: list[str] = [f"## 📈 行情监控 · {datetime.now().strftime('%Y-%m-%d %H:%M')}", ""]
        alerts = self.alert_list()
        fired_ids = [a["id"] for a in alerts if a.get("state") == "fired"]

        if kind in ("full", "portfolio"):
            pv = self.portfolio_view()
            t = pv["totals"]
            if pv["holdings"]:
                lines += [
                    f"**总市值** {_money(t['market_value'])}　**总盈亏** {_money(t['pnl'])} "
                    f"({t['pnl_pct']:+.2f}%)　**今日** {_money(t['day_pnl'])}", "",
                    "| 标的 | 名称 | 现价 | 今日 | 持仓 | 成本 | 市值 | 盈亏 | 盈亏% |",
                    "|---|---|---:|---:|---:|---:|---:|---:|---:|",
                ]
                for h in pv["holdings"]:
                    q = h.get("quote") or {}
                    lines.append(
                        f"| `{h['symbol']}` | {h.get('name') or q.get('name') or '-'} | "
                        f"{_num(q.get('price'))} | {_pct(q.get('change_pct'))} | "
                        f"{_num(h.get('shares'))} | {_num(h.get('cost'))} | "
                        f"{_money(h.get('market_value'))} | {_money(h.get('pnl'))} | "
                        f"{_pct(h.get('pnl_pct'))} |"
                    )
                lines.append("")
            else:
                lines += ["_暂无持仓_", ""]

        if kind in ("full", "watchlist"):
            wv = self.watchlist_view()
            if wv["count"]:
                lines += ["**自选**", "", "| 标的 | 名称 | 现价 | 今日 | 备注 |", "|---|---|---:|---:|---|"]
                for w in wv["watchlist"]:
                    q = w.get("quote") or {}
                    lines.append(f"| `{w['symbol']}` | {w.get('name') or q.get('name') or '-'} | "
                                 f"{_num(q.get('price'))} | {_pct(q.get('change_pct'))} | {w.get('note') or ''} |")
                lines.append("")

        if kind == "full":
            state = self.store.load()
            quotes = {q["symbol"]: q for q in self.quotes(
                sorted({*(w['symbol'] for w in state['watchlist']),
                        *(h['symbol'] for h in state['holdings'].values())}))}
            sharp = [(s, q) for s, q in quotes.items()
                     if q.get("change_pct") is not None and abs(q["change_pct"]) >= min(drop, spike)]
            if sharp:
                lines += ["**异动**（阈值 ±%d%%）" % int(spike), ""]
                for s, q in sorted(sharp, key=lambda x: abs(x[1]["change_pct"]), reverse=True):
                    arrow = "🟢" if q["change_pct"] > 0 else "🔴"
                    lines.append(f"- {arrow} `{s}` {q.get('name') or ''} {_pct(q['change_pct'])} → {_num(q.get('price'))}")
                lines.append("")
            if alerts:
                lines += ["**提醒规则**", ""]
                for a in alerts:
                    flag = "🔔 已触发" if a.get("state") == "fired" else "💤 待触发"
                    lines.append(f"- `{a['id']}` `{a['symbol']}` {a.get('desc')} — {flag}")
                if fired_ids:
                    lines.append("")
                    lines.append("> 触发的规则不会重复提醒，用 `stock_alerts` remove 后重加即可重新武装。")
                lines.append("")

        if len(lines) <= 2:
            lines.append("_没有数据：先添加持仓或自选。_")
        return "\n".join(lines)

    def status(self) -> dict[str, Any]:
        state = self.store.load()
        return {
            "ok": True, "state_file": str(self.store.path),
            "version": state.get("version"), "updated_at": state.get("updated_at"),
            "holdings": len(state["holdings"]), "watchlist": len(state["watchlist"]),
            "alerts": len(state["alerts"]),
            "armed_alerts": sum(1 for a in state["alerts"] if a.get("state") != "fired"),
            "triggered_history": len(state.get("triggered") or []),
            "config": state.get("config"),
            "providers": [p.name for p in self.providers()],
            "market_status": {m: market_hours.market_state(m)
                              for m in ("a", "hk", "us", "fund", "crypto")},
            "integrity": self.check_integrity(state),
        }

    # ---- integrity / maintenance --------------------------------------
    def check_integrity(self, state: dict[str, Any] | None = None) -> dict[str, Any]:
        """Cheap self-check: shape problems, orphan alerts, dead positions."""
        state = state or self.store.load()
        problems: list[str] = []
        warnings: list[str] = []

        holdings = state.get("holdings")
        watchlist = state.get("watchlist")
        alerts_list = state.get("alerts")
        if not isinstance(holdings, dict):
            problems.append("state.holdings is not an object")
            holdings = {}
        if not isinstance(watchlist, list):
            problems.append("state.watchlist is not a list")
            watchlist = []
        if not isinstance(alerts_list, list):
            problems.append("state.alerts is not a list")
            alerts_list = []

        for sym, h in holdings.items():
            if not isinstance(h, dict):
                problems.append(f"holding {sym} is not an object")
                continue
            if not h.get("shares"):
                warnings.append(f"holding {sym} has no/zero shares — will show no P&L")
            if not h.get("cost"):
                warnings.append(f"holding {sym} has no cost basis — P&L unavailable")

        known = set(holdings) | {w.get("symbol") for w in watchlist if isinstance(w, dict)}
        for a in alerts_list:
            if not isinstance(a, dict):
                problems.append("an alert is not an object")
                continue
            if a.get("symbol") not in known:
                warnings.append(f"alert {a.get('id')} watches {a.get('symbol')} which is neither held nor watched")
            if a.get("price") is None and a.get("pct") is None:
                problems.append(f"alert {a.get('id')} has neither price nor pct")

        hist_all = state.get("history")
        if not isinstance(hist_all, dict):
            problems.append("state.history is not an object")
            hist_all = {}
        for sym, hist in hist_all.items():
            if not isinstance(hist, list):
                problems.append(f"history[{sym}] is not a list")
            elif any(not isinstance(p, dict) or "p" not in p for p in hist[-5:]):
                problems.append(f"history[{sym}] has malformed points")

        return {"ok": not problems, "problems": problems, "warnings": warnings}

    def prune(self, history_points: int | None = None, triggered_keep: int = 200) -> dict[str, Any]:
        """Bound the two unbounded lists so the state file cannot grow forever."""
        state = self.store.load()
        cfg = (self.config.get("dashboard") or {})
        keep = int(history_points if history_points is not None
                   else cfg.get("history_points", 240))
        before = sum(len(v) for v in (state.get("history") or {}).values())
        for sym, hist in list((state.get("history") or {}).items()):
            if not hist:
                state["history"].pop(sym, None)
            else:
                state["history"][sym] = hist[-keep:]
        state["triggered"] = (state.get("triggered") or [])[-triggered_keep:]
        known = set(state.get("holdings") or {}) | {w.get("symbol") for w in state.get("watchlist") or []} \
            | {a.get("symbol") for a in state.get("alerts") or []}
        dropped = [s for s in (state.get("history") or {}) if s not in known]
        for sym in dropped:
            state["history"].pop(sym, None)
            state.get("watch_events", {}).pop(sym, None)
            state.get("last_quote", {}).pop(sym, None)
        self.store.save(state)
        after = sum(len(v) for v in (state.get("history") or {}).values())
        return {"ok": True, "history_points_before": before, "history_points_after": after,
                "dropped_symbols": dropped}

    def export(self, fmt: str = "json") -> str:
        """Snapshot holdings/watchlist/alerts (+ live P&L) for backup or another tool."""
        if fmt == "csv":
            pv = self.portfolio_view()
            cols = ["symbol", "name", "kind", "shares", "cost", "price", "market_value",
                    "pnl", "pnl_pct", "day_pnl", "change_pct", "note"]
            out = [",".join(cols)]
            for h in pv["holdings"]:
                q = h.get("quote") or {}
                # the user's own name wins; the quote's is only a fallback
                row = {**q, "name": h.get("name") or q.get("name"), **h}
                out.append(",".join(_csv(row.get(c)) for c in cols))
            return "\n".join(out)
        state = self.store.load()
        pv = self.portfolio_view()
        return json.dumps({
            "exported_at": _now_iso(), "version": state.get("version"),
            "holdings": state.get("holdings"), "watchlist": state.get("watchlist"),
            "alerts": state.get("alerts"), "config": state.get("config"),
            "live": {"totals": pv.get("totals"), "rows": pv.get("holdings")},
        }, ensure_ascii=False, indent=2, default=str)

    def import_state(self, payload: dict[str, Any], merge: bool = True) -> dict[str, Any]:
        """Restore an export. ``merge`` keeps existing rows; otherwise the snapshot wins."""
        if not isinstance(payload, dict):
            return {"ok": False, "error": "payload must be an object"}
        state = self.store.load()
        added = {"holdings": 0, "watchlist": 0, "alerts": 0}
        if not merge:
            state["holdings"], state["watchlist"], state["alerts"] = {}, [], []
        for sym, h in (payload.get("holdings") or {}).items():
            if sym not in state["holdings"]:
                state["holdings"][sym] = h
                added["holdings"] += 1
        have = {w.get("symbol") for w in state["watchlist"]}
        for w in payload.get("watchlist") or []:
            if w.get("symbol") not in have:
                state["watchlist"].append(w)
                added["watchlist"] += 1
        have_ids = {a.get("id") for a in state["alerts"]}
        for a in payload.get("alerts") or []:
            if a.get("id") not in have_ids:
                state["alerts"].append(a)
                added["alerts"] += 1
        if payload.get("config"):
            state["config"] = {**state["config"], **payload["config"]}
        self.store.save(state)
        return {"ok": True, "added": added,
                "totals": {"holdings": len(state["holdings"]),
                           "watchlist": len(state["watchlist"]),
                           "alerts": len(state["alerts"])}}

    def set_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        """Merge dotted keys (``monitor.drop_pct``) or nested dicts into the config."""
        state = self.store.load()
        cfg = dict(state.get("config") or {})
        flat: dict[str, Any] = {}
        for key, val in (updates or {}).items():
            if "." in key:
                flat[key] = val
            elif isinstance(val, dict) and isinstance(cfg.get(key), dict):
                cfg[key] = {**cfg[key], **val}
            else:
                flat[key] = val
        for key, val in flat.items():
            head, _, tail = key.partition(".")
            if tail:
                sub = dict(cfg.get(head) or {})
                sub[tail] = val
                cfg[head] = sub
            else:
                cfg[head] = val
        state["config"] = cfg
        self.store.save(state)
        self._providers = None   # provider chain may have changed
        return {"ok": True, "config": cfg}

    def cron_snippet(self, every_minutes: str = "10") -> str:
        cmd = f"hermes stock-monitor monitor --json"
        return (
            "在 Hermes 里创建定时监控（推荐用 cronjob 工具或以下 CLI）：\n\n"
            f"  每 {every_minutes} 分钟（交易时段）执行：\n"
            f"    {cmd}\n\n"
            "cronjob 工具的等价参数：\n"
            f"    schedule: \"*/{every_minutes} 9-15 * * 1-5\"\n"
            "    prompt:   \"运行 stock-monitor monitor，若有异动或触发提醒，用中文简报并给出持仓影响\"\n\n"
            "跨 agent（任何支持 MCP 的客户端，如 Claude Desktop / Codex / Cursor）：\n"
            "    command: hermes stock-monitor mcp\n"
            "或独立运行（无需 Hermes）：\n"
            "    python3 -m stock_monitor mcp\n"
        )


def _csv(v: Any) -> str:
    if v is None:
        return ""
    s = str(v)
    return f'"{s.replace(chr(34), chr(34) * 2)}"' if any(c in s for c in ',"\n') else s


def _rule_hit(rule: dict[str, Any], q: dict[str, Any]) -> tuple[bool, float | None]:
    op = rule.get("op") or ">"
    if rule.get("price") is not None:
        price = q.get("price")
        if price is None:
            return False, None
        return _cmp(price, op, float(rule["price"])), price
    if rule.get("pct") is not None:
        pct = q.get("change_pct")
        if pct is None:
            return False, None
        # a pct rule compares magnitude in the rule's direction: op '>' means "rise at least N%",
        # op '<' means "fall at least N%" (pct stored signed-negative by the caller or not).
        target = float(rule["pct"])
        if op in ("<", "<="):
            return _cmp(pct, op, -abs(target)), pct
        return _cmp(pct, op, abs(target)), pct
    return False, None


def _cmp(a: float, op: str, b: float) -> bool:
    return {">": a > b, ">=": a >= b, "<": a < b, "<=": a <= b}.get(op, False)


def _monitor_summary(findings, portfolio, quotes, universe, stale_only: bool = False) -> str:
    t = portfolio.get("totals") or {}
    parts = [f"监控 {universe} 个标的"]
    if t.get("market_value"):
        parts.append(f"持仓市值 {_money(t['market_value'])}，今日 {_money(t.get('day_pnl'))}")
    if stale_only:
        # the moves below are last-close numbers, not live ticks — never imply otherwise
        parts.append("当前休市，价格为最近收盘价，未触发提醒")
        if findings:
            parts.append("收盘价相对昨收有偏离 " + "、".join(
                f"{f['symbol']}{f['change_pct']:+.1f}%" for f in sorted(
                    [x for x in findings if x.get("kind") in ("drop", "spike")],
                    key=lambda x: abs(x['change_pct']), reverse=True)[:6]))
    elif not findings:
        parts.append("无异动、无提醒触发")
    else:
        al = [f for f in findings if f.get("kind") == "alert"]
        mv = [f for f in findings if f.get("kind") in ("drop", "spike")]
        if al:
            parts.append("触发提醒 " + "、".join(f"{f['symbol']}({f['rule']})" for f in al))
        if mv:
            parts.append("异动 " + "、".join(
                f"{f['symbol']}{f['change_pct']:+.1f}%" for f in sorted(
                    mv, key=lambda x: abs(x['change_pct']), reverse=True)[:6]))
    return "；".join(parts) + "。"


def _empty_totals(currency: str = "CNY") -> dict[str, Any]:
    return {"market_value": 0.0, "cost_basis": 0.0, "pnl": 0.0, "pnl_pct": 0.0,
            "day_pnl": 0.0, "currency": currency, "mixed": False}


def _r(v: float | None, nd: int = 2) -> float | None:
    return round(v, nd) if v is not None else None


def _num(v: Any) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "-"
    if abs(f) >= 1e8:
        return f"{f / 1e8:.2f}亿"
    if abs(f) >= 1e4:
        return f"{f / 1e4:.2f}万"
    return f"{f:.4g}"


def _money(v: Any) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "-"
    return f"{f:,.2f}"


def _pct(v: Any) -> str:
    try:
        return f"{float(v):+.2f}%"
    except (TypeError, ValueError):
        return "-"


engine = Engine()
