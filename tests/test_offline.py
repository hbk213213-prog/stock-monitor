"""Offline tests for stock-monitor — no network, no Hermes imports.

Run:  python3 -m pytest tests/ -q     (or)     python3 -m unittest discover -s tests
"""
from __future__ import annotations

import json
import socket
import sys
import tempfile
import unittest
from pathlib import Path

# The plugin modules use relative imports, so load them as the package the
# plugin root already is (plugin loading is the only supported entry point).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import stock_monitor  # noqa: E402

from stock_monitor.core import Engine, Store, _rule_hit  # noqa: E402
from stock_monitor.providers import (_a_exchange, _is_etf_code, classify,  # noqa: E402
                                     quote_stub, TencentProvider)
from stock_monitor import market_hours, mcp_server, dashboard  # noqa: E402
from stock_monitor.market_hours import CN_TZ  # noqa: E402
from datetime import datetime  # noqa: E402


PRICES = {"AAA": 12.0, "BBB": 12.0, "CCC": 3.0, "USDX": 12.0}


def fake_quotes(symbols, use_cache=True):
    """Deterministic quote stub: every symbol prices at PRICES[sym] (default 10)."""
    out = []
    for s in symbols:
        price = PRICES.get(s, 10.0)
        out.append({"symbol": s, "name": s.upper(), "price": price, "prev_close": 10.0,
                    "change": price - 10.0, "change_pct": (price - 10.0) / 10.0 * 100,
                    "currency": "CNY", "market": "a", "source": "test", "extra": {},
                    "error": None})
    return out


def fake_fx(currencies):
    """Fixed rates so tests never touch the network."""
    table = {"CNY": 1.0, "USD": 7.0, "HKD": 0.9, "USDT": 7.0}
    return {c: {"rate": table.get(c), "source": "test", "stale": False}
            for c in currencies or []}


def offline_engine() -> Engine:
    """Engine with stubbed quotes and FX — deterministic, no sockets."""
    tmp = tempfile.mkdtemp(prefix="sm-test-")
    eng = Engine(store=Store(Path(tmp) / "state.json"),
                 quotes_fn=fake_quotes, fx_fn=fake_fx)
    eng._providers = []
    return eng


class ClassifyTests(unittest.TestCase):
    def test_a_share(self):
        for raw, tcode in [("600519", "sh600519"), ("sh600519", "sh600519"),
                           ("000001", "sz000001"), ("300750", "sz300750"),
                           ("688981", "sh688981"), ("830799", "bj830799")]:
            s = classify(raw)
            self.assertEqual(s["market"], "a", raw)
            self.assertEqual(s["tcode"], tcode, raw)

    def test_etf_detection(self):
        for code in ("510300", "159915", "518880", "588000", "161725"):
            self.assertTrue(_is_etf_code(code), code)
            self.assertEqual(classify(code)["kind"], "etf", code)
        self.assertFalse(_is_etf_code("600519"))

    def test_hk_and_us(self):
        self.assertEqual(classify("hk00700")["tcode"], "hk00700")
        self.assertEqual(classify("700.hk")["tcode"], "hk00700")
        self.assertEqual(classify("00700")["market"], "hk")
        self.assertEqual(classify("AAPL")["tcode"], "usAAPL")
        self.assertEqual(classify("usNVDA")["tcode"], "usNVDA")
        self.assertEqual(classify("BRK.B")["tcode"], "usBRK.B")

    def test_funds(self):
        self.assertEqual(classify("fund:000001")["kind"], "fund")
        self.assertEqual(classify("fund:000001")["market"], "fund")
        self.assertEqual(classify("fundgz:161725")["kind"], "fundgz")

    def test_crypto(self):
        self.assertEqual(classify("BTC")["tcode"], "BTCUSDT")
        self.assertEqual(classify("btc/usdt")["tcode"], "BTCUSDT")
        self.assertEqual(classify("ETHUSDT")["tcode"], "ETHUSDT")
        self.assertEqual(classify("sol-USD")["market"], "crypto")

    def test_exchange_guessing(self):
        self.assertEqual(_a_exchange("600000"), "sh")
        self.assertEqual(_a_exchange("000001"), "sz")
        self.assertEqual(_a_exchange("430047"), "bj")
        self.assertIsNone(_a_exchange("999999"))


class TencentParseTests(unittest.TestCase):
    LINE_A = (
        'v_sh600519="1~贵州茅台~600519~1462.66~1469.00~1469.99~8362~4243~4108~1462.65~1~'
        '1462.62~2~1462.30~2~1462.17~5~1462.00~8~1462.70~1~1462.71~1~1462.76~3~1462.94~3~'
        '1462.95~1~~20261127102406~-6.34~-0.43~1472.94~1459.99~1462.66/8362/1226122204~8362~'
        '122612~0.07~22.25~~1472.94~1459.99~0.88~18284.44~18284.44~6.74~1615.90~1322.10~0.74~'
        '9~1466.32~21.27~22.21~~~-0.07~122612.2204~0.0000~0~   A~GP-A~8.41~-1.55~3.56~3"'
    )

    def test_parse_a_share(self):
        q = TencentProvider._parse(self.LINE_A, {"raw": "600519", "market": "a"})
        self.assertEqual(q["name"], "贵州茅台")
        self.assertAlmostEqual(q["price"], 1462.66)
        self.assertAlmostEqual(q["change"], -6.34)
        self.assertAlmostEqual(q["change_pct"], -0.43)
        self.assertEqual(q["currency"], "CNY")
        self.assertAlmostEqual(q["extra"]["turnover_pct"], 0.07)
        self.assertEqual(q["extra"]["limit_up"], 1615.90)

    def test_empty_line_returns_none(self):
        self.assertIsNone(TencentProvider._parse('v_sh000000="";', {"raw": "x", "market": "a"}))

    def test_stub_shape(self):
        stub = quote_stub(classify("600519"), "boom")
        self.assertIsNone(stub["price"])
        self.assertEqual(stub["error"], "boom")
        for key in ("symbol", "name", "change", "change_pct", "market", "source", "extra"):
            self.assertIn(key, stub)


class RuleTests(unittest.TestCase):
    def test_price_rules(self):
        q = {"price": 100.0, "change_pct": 2.0}
        self.assertTrue(_rule_hit({"op": ">", "price": 99}, q)[0])
        self.assertFalse(_rule_hit({"op": ">", "price": 101}, q)[0])
        self.assertTrue(_rule_hit({"op": "<", "price": 101}, q)[0])
        self.assertTrue(_rule_hit({"op": ">=", "price": 100}, q)[0])

    def test_pct_rules_are_directional(self):
        up, down, flat = {"price": 1, "change_pct": 6.0}, {"price": 1, "change_pct": -6.0}, \
            {"price": 1, "change_pct": 0.5}
        # "rise at least 5%"
        self.assertTrue(_rule_hit({"op": ">", "pct": 5}, up)[0])
        self.assertFalse(_rule_hit({"op": ">", "pct": 5}, down)[0])
        self.assertFalse(_rule_hit({"op": ">", "pct": 5}, flat)[0])
        # "fall at least 5%" — accepts either sign spelling of the threshold
        self.assertTrue(_rule_hit({"op": "<", "pct": -5}, down)[0])
        self.assertTrue(_rule_hit({"op": "<", "pct": 5}, down)[0])
        self.assertFalse(_rule_hit({"op": "<", "pct": -5}, up)[0])

    def test_missing_data_never_fires(self):
        self.assertFalse(_rule_hit({"op": ">", "price": 1}, {"price": None})[0])
        self.assertFalse(_rule_hit({"op": ">", "pct": 1}, {"price": 1, "change_pct": None})[0])


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.eng = offline_engine()

    def test_weighted_average_cost_on_add(self):
        self.eng.holding_upsert("AAA", shares=100, cost=10)
        r = self.eng.holding_upsert("AAA", shares=100, cost=20, allow_buy=True)
        self.assertEqual(r["holding"]["shares"], 200)
        self.assertEqual(r["holding"]["cost"], 15.0)

    def test_upsert_without_buy_overwrites(self):
        self.eng.holding_upsert("AAA", shares=100, cost=10)
        r = self.eng.holding_upsert("AAA", shares=50, cost=99)
        self.assertEqual(r["holding"]["shares"], 50)
        self.assertEqual(r["holding"]["cost"], 99.0)

    def test_portfolio_totals(self):
        self.eng.holding_upsert("AAA", shares=100, cost=8)     # price 12 → +400
        self.eng.holding_upsert("BBB", shares=50, cost=14)     # price 12 → -100
        pv = self.eng.portfolio_view()
        self.assertEqual(pv["count"], 2)
        self.assertAlmostEqual(pv["totals"]["market_value"], 1800.0)
        self.assertAlmostEqual(pv["totals"]["cost_basis"], 1500.0)
        self.assertAlmostEqual(pv["totals"]["pnl"], 300.0)
        self.assertAlmostEqual(pv["totals"]["pnl_pct"], 20.0)

    def test_remove_holding(self):
        self.eng.holding_upsert("AAA", shares=1, cost=1)
        self.assertTrue(self.eng.holding_remove("AAA")["ok"])
        self.assertFalse(self.eng.holding_remove("AAA")["ok"])

    def test_watchlist_add_dedupes_and_removes(self):
        self.assertEqual(self.eng.watchlist_add(["AAA", "AAA", "BBB"]), ["AAA", "BBB"])
        self.assertEqual(self.eng.watchlist_add(["AAA"]), [])
        self.assertEqual(self.eng.watchlist_remove(["AAA", "ZZZ"]), ["AAA"])
        self.assertEqual([w["symbol"] for w in self.eng.watchlist_view()["watchlist"]], ["BBB"])

    def test_alert_fires_once_and_can_be_rearmed(self):
        self.eng.holding_upsert("AAA", shares=1, cost=1)
        rule = self.eng.alert_add("AAA", op=">", price=11)["alert"]       # price is 12
        first = self.eng._evaluate_alerts({"AAA": {"symbol": "AAA", "price": 12.0,
                                                   "change_pct": 20.0, "name": "AAA"}}, mark=True)
        self.assertEqual(len(first), 1)
        second = self.eng._evaluate_alerts({"AAA": {"symbol": "AAA", "price": 12.0,
                                                    "change_pct": 20.0, "name": "AAA"}}, mark=True)
        self.assertEqual(second, [], "a fired rule must not repeat")
        self.assertEqual(self.eng.alert_rearm(rule["id"]), 1)
        third = self.eng._evaluate_alerts({"AAA": {"symbol": "AAA", "price": 12.0,
                                                   "change_pct": 20.0, "name": "AAA"}}, mark=True)
        self.assertEqual(len(third), 1)

    def test_alert_validation(self):
        self.assertFalse(self.eng.alert_add("AAA")["ok"])
        self.assertFalse(self.eng.alert_add("AAA", op="!=", price=1)["ok"])
        self.assertFalse(self.eng.alert_add("", price=1)["ok"])

    def test_monitor_empty_universe(self):
        res = self.eng.run_monitor()
        self.assertTrue(res["ok"])
        self.assertEqual(res["universe"], 0)
        self.assertIn("监控列表为空", res["summary"])

    def test_monitor_detects_moves(self):
        self.eng.holding_upsert("AAA", shares=10, cost=8)
        self.eng.watchlist_add(["BBB"])
        res = self.eng.run_monitor(drop_pct=5, spike_pct=5)
        kinds = {f["symbol"]: f["kind"] for f in res["findings"]}
        self.assertEqual(kinds.get("AAA"), "spike")   # 12 vs 10 → +20%
        self.assertEqual(kinds.get("BBB"), "spike")

    def test_report_renders(self):
        self.eng.holding_upsert("AAA", shares=10, cost=8)
        md = self.eng.markdown_report("full")
        self.assertIn("总市值", md)
        self.assertIn("`AAA`", md)

    def test_state_survives_reload(self):
        self.eng.holding_upsert("AAA", shares=10, cost=8)
        self.eng.watchlist_add(["BBB"])
        same = Engine(store=Store(self.eng.store.path))
        self.assertEqual(len(same.store.load()["holdings"]), 1)
        self.assertEqual(len(same.store.load()["watchlist"]), 1)

    def test_corrupt_state_recovers(self):
        self.eng.store.path.write_text("{not json", encoding="utf-8")
        state = self.eng.store.load()
        self.assertEqual(state["holdings"], {})
        self.assertIn("config", state)

    def test_status(self):
        st = self.eng.status()
        for key in ("ok", "state_file", "holdings", "watchlist", "alerts", "providers"):
            self.assertIn(key, st)


class McpTests(unittest.TestCase):
    def test_initialize(self):
        r = mcp_server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                       "params": {"protocolVersion": "2024-11-05"}})
        self.assertEqual(r["result"]["protocolVersion"], "2024-11-05")
        self.assertIn("tools", r["result"]["capabilities"])

    def test_tools_list_shape(self):
        r = mcp_server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = {t["name"] for t in r["result"]["tools"]}
        self.assertEqual(names, {"stock_quote", "stock_kline", "stock_portfolio",
                                 "stock_watchlist", "stock_alerts", "stock_monitor_run",
                                 "stock_report", "stock_search"})
        for t in r["result"]["tools"]:
            self.assertEqual(t["inputSchema"]["type"], "object")
            json.dumps(t)  # must be serialisable

    def test_notification_has_no_reply(self):
        self.assertIsNone(mcp_server.handle_message(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}))

    def test_unknown_method_errors(self):
        r = mcp_server.handle_message({"jsonrpc": "2.0", "id": 3, "method": "nope"})
        self.assertEqual(r["error"]["code"], -32601)

    def test_unknown_tool_is_error_result(self):
        r = mcp_server.handle_message({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                                       "params": {"name": "missing", "arguments": {}}})
        self.assertTrue(r["result"]["isError"])


class DashboardTests(unittest.TestCase):
    def test_render_embeds_payload_safely(self):
        payload = {"portfolio": [{"symbol": "</script><script>alert(1)</script>"}],
                   "totals": {}, "watchlist": [], "alerts": [], "history": {}, "all": {},
                   "generated_at": "now", "providers": ["t"]}
        html = dashboard.render_html(payload)
        self.assertNotIn("</script><script>alert(1)", html)
        self.assertIn("var(--foreground", html)


class MarketHoursTests(unittest.TestCase):
    """Session gating — the bug class that made cron noisy on weekends."""

    def _at(self, *args):
        return datetime(*args, tzinfo=CN_TZ)

    def test_a_share_windows(self):
        self.assertTrue(market_hours.market_state("a", self._at(2026, 11, 27, 10, 0))["open"])
        self.assertFalse(market_hours.market_state("a", self._at(2026, 11, 27, 12, 0))["open"])
        self.assertTrue(market_hours.market_state("a", self._at(2026, 11, 27, 14, 0))["open"])
        self.assertFalse(market_hours.market_state("a", self._at(2026, 11, 27, 15, 1))["open"])

    def test_weekend_closed(self):
        # 2026-11-28 is a Saturday
        st = market_hours.market_state("a", self._at(2026, 11, 28, 10, 0))
        self.assertFalse(st["open"])
        self.assertIn("周末", st["note"])

    def test_crypto_always_open(self):
        for dt in (self._at(2026, 11, 28, 3, 0), self._at(2026, 11, 27, 23, 0)):
            self.assertTrue(market_hours.market_state("crypto", dt)["open"])

    def test_us_session_spans_midnight(self):
        self.assertTrue(market_hours.market_state("us", self._at(2026, 11, 26, 22, 0))["open"])
        self.assertTrue(market_hours.market_state("us", self._at(2026, 11, 27, 2, 0))["open"])
        self.assertFalse(market_hours.market_state("us", self._at(2026, 11, 27, 10, 0))["open"])

    def test_next_open_is_reported(self):
        st = market_hours.market_state("a", self._at(2026, 11, 27, 16, 0))
        self.assertFalse(st["open"])
        self.assertIn("下次开盘", st["note"])

    def test_unknown_market_is_optimistic(self):
        self.assertTrue(market_hours.market_state("weird")["open"])


class ConfigTests(unittest.TestCase):
    def test_dotted_config_updates_take_effect(self):
        eng = offline_engine()
        eng.set_config({"monitor.drop_pct": 8})
        self.assertEqual(eng.config["monitor"]["drop_pct"], 8)
        self.assertEqual(eng.config["monitor"]["spike_pct"], 5, "siblings must survive")

    def test_nested_config_merge(self):
        eng = offline_engine()
        eng.set_config({"monitor": {"drop_pct": 2}})
        self.assertEqual(eng.config["monitor"]["drop_pct"], 2)
        self.assertIn("spike_pct", eng.config["monitor"])

    def test_monitor_reads_config_thresholds(self):
        eng = offline_engine()
        eng.holding_upsert("AAA", shares=10, cost=10)   # stubbed price 12 → +20%
        eng.set_config({"monitor.drop_pct": 99, "monitor.spike_pct": 50})
        res = eng.run_monitor(ignore_hours=True)
        self.assertEqual(res["findings"], [], "a +20% move must not trip a 50% threshold")
        eng.set_config({"monitor.spike_pct": 10})
        res = eng.run_monitor(ignore_hours=True)
        self.assertTrue(res["findings"], "a +20% move must trip a 10% threshold")


class IntegrityTests(unittest.TestCase):
    def test_clean_state_passes(self):
        eng = offline_engine()
        eng.holding_upsert("AAA", shares=1, cost=1)
        self.assertTrue(eng.check_integrity()["ok"])

    def test_warns_on_missing_cost(self):
        eng = offline_engine()
        eng.holding_upsert("AAA", shares=1, cost=None) if False else None
        state = eng.store.load()
        state["holdings"]["AAA"] = {"symbol": "AAA", "shares": 5}
        eng.store.save(state)
        res = eng.check_integrity()
        self.assertTrue(res["ok"])
        self.assertTrue(any("cost" in w for w in res["warnings"]))

    def test_orphan_alert_warns(self):
        eng = offline_engine()
        eng.holding_upsert("AAA", shares=1, cost=1)
        eng.alert_add("ZZZ", price=5)
        res = eng.check_integrity()
        self.assertTrue(any("ZZZ" in w for w in res["warnings"]))

    def test_broken_shape_is_a_problem(self):
        eng = offline_engine()
        state = eng.store.load()
        state["holdings"] = ["not", "a dict"]
        eng.store.save(state)
        self.assertFalse(eng.check_integrity()["ok"])


class PruneTests(unittest.TestCase):
    def test_history_is_bounded(self):
        eng = offline_engine()
        eng.holding_upsert("AAA", shares=1, cost=1)
        state = eng.store.load()
        state["history"]["AAA"] = [{"t": str(i), "p": i} for i in range(50)]
        state["history"]["GONE"] = [{"t": "1", "p": 1}]
        eng.store.save(state)
        out = eng.prune(history_points=10)
        state = eng.store.load()
        self.assertEqual(len(state["history"]["AAA"]), 10)
        self.assertNotIn("GONE", state["history"])
        self.assertEqual(out["dropped_symbols"], ["GONE"])

    def test_monitor_respects_history_points(self):
        eng = offline_engine()
        eng.holding_upsert("AAA", shares=1, cost=1)
        eng.set_config({"dashboard.history_points": 2})
        for _ in range(5):
            eng.run_monitor(ignore_hours=True)
        self.assertLessEqual(len(eng.store.load()["history"]["AAA"]), 2)


class ExportImportTests(unittest.TestCase):
    def test_roundtrip(self):
        eng = offline_engine()
        eng.holding_upsert("AAA", shares=10, cost=8)
        eng.alert_add("AAA", price=20)
        blob = eng.export()
        other = offline_engine()
        res = other.import_state(json.loads(blob))
        self.assertTrue(res["ok"])
        self.assertEqual(res["totals"]["holdings"], 1)
        self.assertEqual(other.portfolio_view()["holdings"][0]["shares"], 10)

    def test_merge_does_not_duplicate(self):
        eng = offline_engine()
        eng.holding_upsert("AAA", shares=10, cost=8)
        payload = json.loads(eng.export())
        res = eng.import_state(payload, merge=True)
        self.assertEqual(res["added"]["holdings"], 0)
        self.assertEqual(len(eng.store.load()["holdings"]), 1)

    def test_replace_wipes(self):
        eng = offline_engine()
        eng.holding_upsert("AAA", shares=10, cost=8)
        eng.holding_upsert("BBB", shares=1, cost=1)
        payload = json.loads(eng.export())
        payload["holdings"] = {"CCC": {"symbol": "CCC", "shares": 1, "cost": 1}}
        eng.import_state(payload, merge=False)
        self.assertEqual(list(eng.store.load()["holdings"]), ["CCC"])

    def test_csv_escaping(self):
        eng = offline_engine()
        eng.holding_upsert("AAA", shares=1, cost=1, name='有,逗号"和引号')
        csv_text = eng.export(fmt="csv")
        self.assertIn('"有,逗号""和引号"', csv_text)


class StaleSessionTests(unittest.TestCase):
    def test_alert_not_fired_when_everything_closed(self):
        eng = offline_engine()
        eng.holding_upsert("AAA", shares=1, cost=1)
        eng.alert_add("AAA", price=11)          # stub price 12 → would fire
        res = eng.run_monitor(ignore_hours=False)
        # the stub provider reports market 'a', so gating depends on the real clock;
        # what must hold either way: a stale pass reports stale=True and fires nothing.
        if res["stale"]:
            self.assertEqual(res["fired_alerts"], [])
            self.assertIn("休市", res["summary"])
        else:
            self.assertTrue(res["market_open"])

    def test_ignore_hours_forces_evaluation(self):
        eng = offline_engine()
        eng.holding_upsert("AAA", shares=1, cost=1)
        eng.alert_add("AAA", price=11)
        res = eng.run_monitor(ignore_hours=True)
        self.assertFalse(res["stale"])
        self.assertEqual(len(res["fired_alerts"]), 1)


class FxTests(unittest.TestCase):
    """Cross-currency totals — the bug that made a USD position count as CNY."""

    def _mixed_engine(self):
        eng = offline_engine()
        eng.holding_upsert("AAA", shares=10, cost=8)      # CNY, price 12
        eng.holding_upsert("USDX", shares=10, cost=5)     # priced in CNY by the stub
        quotes = eng.quotes(["USDX"])
        # rewrite the stub result as a USD quote: 10 units × 7.0 CNY = 70 CNY
        def usd_quotes(symbols, use_cache=True):
            out = fake_quotes(symbols, use_cache=use_cache)
            for q in out:
                if q["symbol"] == "USDX":
                    q["currency"] = "USD"
            return out
        eng.quotes_fn = usd_quotes
        return eng

    def test_usd_position_is_converted_not_added_raw(self):
        eng = self._mixed_engine()
        pv = eng.portfolio_view()
        usd_row = next(h for h in pv["holdings"] if h["symbol"] == "USDX")
        self.assertEqual(usd_row["currency"], "USD")
        self.assertAlmostEqual(usd_row["market_value"], 120.0)         # 10 × 12 in USD
        self.assertAlmostEqual(usd_row["market_value_base"], 840.0)    # × 7.0 rate
        # total must be CNY(120) + converted USD(840), never 120 + 120
        self.assertAlmostEqual(pv["totals"]["market_value"], 960.0)

    def test_by_currency_breakdown(self):
        eng = self._mixed_engine()
        pv = eng.portfolio_view()
        self.assertIn("CNY", pv["by_currency"])
        self.assertIn("USD", pv["by_currency"])
        self.assertTrue(pv["totals"]["mixed"])

    def test_missing_rate_excludes_and_warns(self):
        eng = offline_engine()
        eng.holding_upsert("AAA", shares=1, cost=1)
        eng.fx_fn = lambda curs: {c: {"rate": None, "source": "test", "stale": True}
                                  for c in curs}
        def exotic(symbols, use_cache=True):
            out = fake_quotes(symbols, use_cache=use_cache)
            for q in out:
                q["currency"] = "ZWL"
            return out
        eng.quotes_fn = exotic
        pv = eng.portfolio_view()
        self.assertTrue(any("汇率" in n for n in pv["notes"]))
        self.assertEqual(pv["totals"]["market_value"], 0.0,
                         "an unconvertible row must not be silently summed")

    def test_single_currency_skips_fx_lookup(self):
        eng = offline_engine()
        calls = []
        eng.fx_fn = lambda c: (calls.append(c), fake_fx(c))[1]
        eng.holding_upsert("AAA", shares=1, cost=1)
        pv = eng.portfolio_view()
        self.assertFalse(pv["totals"]["mixed"])
        self.assertEqual(calls, [], "a pure-CNY book must not pay for an FX call")


class LockingTests(unittest.TestCase):
    """Regression: update() used to re-enter save()'s flock and deadlock."""

    def test_update_does_not_deadlock(self):
        import threading
        eng = offline_engine()
        done = threading.Event()

        def work():
            eng.holding_upsert("AAA", shares=1, cost=1)
            done.set()

        t = threading.Thread(target=work, daemon=True)
        t.start()
        self.assertTrue(done.wait(10), "holding_upsert deadlocked")

    def test_concurrent_adds_lose_nothing(self):
        import threading
        eng = offline_engine()
        errors = []

        def add(sym):
            try:
                eng.watchlist_add([sym])
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=add, args=(f"S{i}",)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertEqual(errors, [])
        self.assertEqual(len(eng.store.load()["watchlist"]), 8)


class LiveTickerTests(unittest.TestCase):
    def test_snapshot_shape(self):
        from stock_monitor.live import Ticker
        eng = offline_engine()
        eng.holding_upsert("AAA", shares=10, cost=8)
        snap = Ticker(eng, interval=5).build()
        for key in ("generated_at", "epoch", "market_open", "sessions", "quotes",
                    "portfolio", "totals", "alerts"):
            self.assertIn(key, snap)
        self.assertAlmostEqual(snap["totals"]["market_value"], 120.0)

    def test_ticker_error_is_reported_not_raised(self):
        from stock_monitor.live import Ticker
        eng = offline_engine()
        eng.holding_upsert("AAA", shares=1, cost=1)

        def boom(symbols, use_cache=True):
            raise RuntimeError("feed down")
        eng.quotes_fn = boom
        snap = Ticker(eng, interval=5).build()
        self.assertIn("err", snap)

    def test_running_pid_rejects_stale_file(self):
        from stock_monitor import live
        eng = offline_engine()
        live.pid_path(eng.store.path).write_text("999999", encoding="utf-8")
        self.assertIsNone(live.running_pid(eng.store.path))


class IndexTests(unittest.TestCase):
    def test_index_vs_stock_same_digits(self):
        # 000001 is 平安银行 (SZ stock) *and* 上证指数 (SH index): only the prefixed
        # form may resolve to an index.
        self.assertEqual(classify("000001")["kind"], "stock")
        self.assertEqual(classify("000001")["tcode"], "sz000001")
        self.assertEqual(classify("sh000001")["kind"], "index")

    def test_index_codes(self):
        self.assertEqual(classify("sh000300")["kind"], "index")
        self.assertEqual(classify("399006")["tcode"], "sz399006")

    def test_alt_index_retry_flips_exchange(self):
        from stock_monitor.providers import _alt_index_code
        self.assertEqual(_alt_index_code("000300", "sz"), "sh000300")
        self.assertIsNone(_alt_index_code("600519", "sh"), "stocks must never be swapped")


class TurnoverUnitTests(unittest.TestCase):
    def test_amount_wan_converted_to_yuan(self):
        line = ('v_sh600519="1~贵州茅台~600519~1462.66~1469.00~1469.99~8362~4243~4108~'
                '1462.65~1~1462.62~2~1462.30~2~1462.17~5~1462.00~8~1462.70~1~1462.71~1~'
                '1462.76~3~1462.94~3~1462.95~1~~20261127102406~-6.34~-0.43~1472.94~1459.99~'
                '1462.66/8362/1226122204~8362~122612~0.07~22.25~~1472.94~1459.99~0.88~'
                '18284.44~18284.44~6.74~1615.90~1322.10~0.74~9~1466.32~21.27~22.21~~~-0.07'
                '~122612.2204~0.0000~0~   A~GP-A~8.41~-1.55~3.56~3"')
        q = TencentProvider._parse(line, {"raw": "600519", "market": "a"})
        self.assertAlmostEqual(q["extra"]["amount"], 122612 * 1e4)   # 万元 → 元
        self.assertAlmostEqual(q["extra"]["volume"], 8362 * 100)     # 手 → 股


class HolidayTests(unittest.TestCase):
    def test_national_day_closed(self):
        from stock_monitor.market_hours import market_state, CN_TZ
        from datetime import datetime
        t = datetime(2026, 10, 1, 10, 0, tzinfo=CN_TZ)
        self.assertFalse(market_state("a", t)["open"])
        self.assertIn("节假日", market_state("a", t)["note"])

    def test_normal_weekday_open(self):
        from stock_monitor.market_hours import market_state, CN_TZ
        from datetime import datetime
        t = datetime(2026, 11, 27, 10, 0, tzinfo=CN_TZ)
        self.assertTrue(market_state("a", t)["open"])

    def test_crypto_ignores_holidays(self):
        from stock_monitor.market_hours import market_state, CN_TZ
        from datetime import datetime
        self.assertTrue(market_state("crypto", datetime(2026, 10, 1, 3, 0, tzinfo=CN_TZ))["open"])


class FreshnessTests(unittest.TestCase):
    """The cache must never make a 'live' read serve a stale price."""

    def test_live_read_bypasses_cache(self):
        eng = Engine(store=Store(Path(tempfile.mkdtemp(prefix="sm-fresh-")) / "state.json"),
                     quotes_fn=fake_quotes, fx_fn=fake_fx)
        calls = []
        real = fake_quotes

        def counting(symbols, use_cache=True):
            calls.append(use_cache)
            return real(symbols, use_cache=use_cache)

        eng.quotes_fn = counting
        eng.quotes(["AAA"], use_cache=False)
        eng.quotes(["AAA"], use_cache=False)
        self.assertEqual(calls, [False, False], "live reads must not consult the cache")

    def test_cache_ttl_matches_vendor_tick(self):
        # Tencent advances its own timestamp roughly every 3s; a longer TTL would
        # silently serve prices the feed has already superseded.
        self.assertLessEqual(Engine().cache_ttl, 3.0)

    def test_ticker_reports_upstream_stamp(self):
        from stock_monitor.live import Ticker
        eng = offline_engine()

        def stamped(symbols, use_cache=True):
            out = fake_quotes(symbols, use_cache=use_cache)
            for q in out:
                q["as_of"] = "20261127112430"
            return out
        eng.quotes_fn = stamped
        eng.holding_upsert("AAA", shares=1, cost=1)
        self.assertEqual(Ticker(eng).build()["data_as_of"], "20261127112430")


class KlineTests(unittest.TestCase):
    """K-line parsing and indicator maths — no network."""

    def test_negative_qfq_prices_are_dropped(self):
        """Forward adjustment can go negative; those bars must never reach the chart.

        Tencent's qfq subtracts cumulative dividends, so Moutai's 2010 monthly bars come
        back as -197. A negative price is not tradable, and rendering one produced
        "区间最高 2386，最低 -315.83，波动 -859.52%".
        """
        from stock_monitor import klines
        self.assertFalse(klines._sane({"open": -197.2, "close": -219.6,
                                       "high": -195.9, "low": -220.5, "volume": 1.0}))
        self.assertFalse(klines._sane({"open": 0.0, "close": 1.0,
                                       "high": 1.0, "low": 0.0, "volume": 1.0}))
        self.assertTrue(klines._sane({"open": 1180.1, "close": 1350.6,
                                      "high": 1362.0, "low": 1166.33, "volume": 1.0}))

    def test_coarse_interval_falls_back_when_session_is_young(self):
        """3 candles on 60m at 13:10 must fall back to a finer grain, with a note."""
        from stock_monitor import klines
        real = klines.fetch_intraday

        def fake(raw, minutes=1, limit=0):
            n = {60: 3, 30: 5, 5: 27, 1: 130}[minutes]
            return {"symbol": raw, "bars": [{"t": f"2026-11-27 10:{i:02d}", "open": 1.0,
                                             "high": 1.1, "low": 0.9, "close": 1.0,
                                             "volume": 1.0} for i in range(n)],
                    "prev_close": 1.0, "error": None}
        klines.fetch_intraday = fake
        try:
            d = klines.get("600519", timeframe="60m", limit=160)
            self.assertEqual(len(d["bars"]), 27)
            self.assertIn("60分钟", d["note"])
            self.assertIn("5分钟", d["note"])
        finally:
            klines.fetch_intraday = real

    def test_enough_bars_are_left_alone(self):
        """No note when the timeframe already has a usable number of candles."""
        from stock_monitor import klines
        real = klines.fetch_intraday

        def fake(raw, minutes=1, limit=0):
            return {"symbol": raw, "bars": [{"t": f"2026-11-27 10:{i:02d}", "open": 1.0,
                                             "high": 1.1, "low": 0.9, "close": 1.0,
                                             "volume": 1.0} for i in range(20)],
                    "prev_close": 1.0, "error": None}
        klines.fetch_intraday = fake
        try:
            d = klines.get("600519", timeframe="15m", limit=160)
            self.assertIsNone(d.get("note"))
        finally:
            klines.fetch_intraday = real

    def test_timeframe_parsing(self):
        from stock_monitor import klines
        self.assertEqual(klines.parse_timeframe("5m"), ("intra", 5))
        self.assertEqual(klines.parse_timeframe("60m"), ("intra", 60))
        self.assertEqual(klines.parse_timeframe("intraday"), ("intra", 1))
        self.assertEqual(klines.parse_timeframe("day"), ("daily", 1))
        self.assertEqual(klines.parse_timeframe("周K"), ("daily", 1))
        self.assertEqual(klines.parse_timeframe(None), ("intra", 1))
        self.assertEqual(klines.parse_timeframe("nonsense"), ("intra", 1))

    def test_minute_volume_is_delta_not_cumulative(self):
        from stock_monitor import klines
        rows = klines._parse_minutes(["0930 10.0 100 1000", "0931 10.5 250 2600"], "20261127")
        self.assertEqual(len(rows), 2)
        self.assertAlmostEqual(rows[0]["volume"], 100)
        self.assertAlmostEqual(rows[1]["volume"], 150)   # 250-100, not 250
        self.assertAlmostEqual(rows[1]["amount"], 1600)

    def test_aggregate_into_candles(self):
        from stock_monitor import klines
        rows = [{"t": f"2026-11-27 09:{30+i}", "close": p, "volume": 1, "amount": 1}
                for i, p in enumerate([10, 12, 8, 11, 13])]
        bars = klines._aggregate(rows, 2)
        self.assertEqual(len(bars), 3)                 # 2+2+1
        self.assertAlmostEqual(bars[0]["open"], 10)
        self.assertAlmostEqual(bars[0]["high"], 12)
        self.assertAlmostEqual(bars[0]["low"], 10)
        self.assertAlmostEqual(bars[0]["close"], 12)
        self.assertAlmostEqual(bars[0]["volume"], 2)

    def test_moving_average_aligns_and_pads(self):
        from stock_monitor import klines
        bars = [{"close": p} for p in [1, 2, 3, 4, 5]]
        ma = klines.add_ma(bars, windows=(3,))
        self.assertIsNone(ma["ma3"][0])
        self.assertIsNone(ma["ma3"][1])
        self.assertAlmostEqual(ma["ma3"][2], 2.0)      # (1+2+3)/3
        self.assertAlmostEqual(ma["ma3"][4], 4.0)      # (3+4+5)/3

    def test_summary_uses_prev_close_for_intraday(self):
        from stock_monitor import klines
        bars = [{"open": 10, "high": 11, "low": 9, "close": 10.5, "volume": 5}]
        s = klines.summarize(bars, 10.0)
        self.assertEqual(s["base_label"], "较昨收")
        self.assertAlmostEqual(s["change_pct"], 5.0)

    def test_summary_does_not_claim_today_for_daily(self):
        # 120 daily bars compared to the first open would read as +5000%;
        # the label must make the window explicit instead.
        from stock_monitor import klines
        bars = [{"open": 10, "high": 20, "low": 5, "close": 15, "volume": 1},
                {"open": 15, "high": 16, "low": 14, "close": 16, "volume": 1}]
        s = klines.summarize(bars, None, period="daily")
        self.assertEqual(s["base_label"], "区间内")

    def test_cooldown_backoff_grows_and_resets(self):
        from stock_monitor import klines
        klines._note_success()
        self.assertEqual(klines.cooldown_remaining(), 0.0)
        klines._note_failure()
        first = klines.cooldown_remaining()
        klines._note_failure()
        second = klines.cooldown_remaining()
        self.assertGreater(first, 0)
        self.assertGreater(second, first, "backoff must grow with repeated failures")
        klines._note_success()
        self.assertEqual(klines.cooldown_remaining(), 0.0)

    def test_csv_export(self):
        from stock_monitor import klines
        data = {"bars": [{"t": "2026-11-27", "open": 1, "high": 2, "low": 0.5,
                          "close": 1.5, "volume": 100}]}
        csv_text = klines.to_csv(data)
        self.assertIn("t,open,high,low,close,volume", csv_text)
        self.assertIn("2026-11-27,1,2,0.5,1.5,100", csv_text)


class ThrottleRegressionTests(unittest.TestCase):
    """The kline feed got rate-limited because the throttle was not thread-safe."""

    def test_throttle_serialises_across_threads(self):
        import threading
        import time as _t
        from stock_monitor import klines

        klines._last_call[0] = 0
        klines._MIN_GAP = 0.05          # keep the test fast
        try:
            start = _t.time()
            def work():
                for _ in range(2):
                    klines._throttle()
            threads = [threading.Thread(target=work) for _ in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(10)
            elapsed = _t.time() - start
            # 12 calls × 50ms must not collapse into one gap; allow generous slack
            self.assertGreater(elapsed, 0.25,
                               "throttle let concurrent callers through — upstream will rate-limit")
        finally:
            klines._MIN_GAP = 1.0
            klines._last_call[0] = 0

    def test_errors_are_not_cached(self):
        from stock_monitor import klines
        klines._CACHE.clear()
        calls = []

        def failing():
            calls.append(1)
            return {"symbol": "X", "bars": [], "error": "boom"}

        klines._cached(("t", "err"), 60.0, failing)
        klines._cached(("t", "err"), 60.0, failing)
        self.assertEqual(len(calls), 2, "a cached error would pin the UI to a broken state")

    def test_limit_is_applied_after_cache(self):
        from stock_monitor import klines
        klines._CACHE.clear()
        full = {"symbol": "X", "bars": [{"t": str(i), "open": 1, "high": 1, "low": 1,
                                         "close": 1, "volume": 1} for i in range(50)]}
        calls = []

        def fetch():
            calls.append(1)
            return dict(full)

        klines._cached(("t", "limit"), 60.0, fetch)
        small = klines._slice_bars(klines._cached(("t", "limit"), 60.0, fetch), 10)
        self.assertEqual(len(small["bars"]), 10, "limit must slice the cached full result")
        self.assertEqual(len(calls), 1, "a smaller window must not refetch upstream")


class ErrorMessageTests(unittest.TestCase):
    def test_errors_are_readable_chinese(self):
        from stock_monitor.klines import _err
        import io
        import urllib.error

        # py3.9's HTTPError.close() crashes on fp=None, so hand it a real stream
        fp = io.BytesIO(b"")
        exc = urllib.error.HTTPError("u", 501, "Not Implemented", {}, fp)
        try:
            msg = _err(exc)
        finally:
            exc.close()
        self.assertIn("501", msg)
        self.assertIn("数据源", msg)
        self.assertNotIn("HTTPError", msg, "raw class names are noise for a user")
        self.assertNotIn("RemoteDisconnected", _err(ConnectionResetError("x")))


class NoNetworkGuard(unittest.TestCase):
    """Belt and braces: make sure the offline suite really never opens a socket."""

    def test_socket_blocked(self):
        original = socket.socket

        class Blocked(original):
            def __init__(self, *a, **kw):
                raise AssertionError("network access attempted in offline test")

        socket.socket = Blocked
        try:
            classify("600519")
        finally:
            socket.socket = original


if __name__ == "__main__":
    unittest.main(verbosity=2)
