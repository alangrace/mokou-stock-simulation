"""核心规则/账本/指标的最小回归测试（unittest，无第三方依赖）。

运行：
  cd sayu-paper-trader
  python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="sayu-paper-test-")
os.environ["SAYU_PAPER_DB"] = os.path.join(_TMP, "test.db")

from papertrader import backfill, ledger, macro, plan_revision, proposal, rules  # noqa: E402
from papertrader.calendar import session_state  # noqa: E402
from papertrader.config import TZ  # noqa: E402
from papertrader.indicators import compute  # noqa: E402
from papertrader.market import Bar  # noqa: E402
from papertrader.plan import PlanError, validate_buy, validate_plan  # noqa: E402


def make_bars(n: int = 80) -> list[Bar]:
    bars: list[Bar] = []
    price = 10.0
    for i in range(n):
        price *= 1.004
        bars.append(
            Bar(
                date=f"2026-01-{i + 1:02d}",
                open=price * 0.995,
                close=price,
                high=price * 1.01,
                low=price * 0.99,
                volume=1_000_000 + i * 1000,
                amount=price * 1_000_000,
                pct_chg=0.4,
                turnover=1.0,
            )
        )
    return bars


class RuleTests(unittest.TestCase):
    def test_fee_buy_and_sell(self) -> None:
        buy = rules.calc_fee("buy", 10_000)
        self.assertEqual(buy.commission, 5.0)
        self.assertEqual(buy.stamp_tax, 0.0)
        self.assertEqual(buy.total, 5.0)
        sell = rules.calc_fee("sell", 100_000)
        self.assertEqual(sell.commission, 25.0)
        self.assertEqual(sell.stamp_tax, 50.0)
        self.assertEqual(sell.total, 75.0)

    def test_round_lot(self) -> None:
        self.assertEqual(rules.round_lot(99), 0)
        self.assertEqual(rules.round_lot(100), 100)
        self.assertEqual(rules.round_lot(1234), 1200)

    def test_limit_threshold_by_board(self) -> None:
        self.assertEqual(rules.limit_threshold("600519"), 10.0)
        self.assertEqual(rules.limit_threshold("688981"), 20.0)
        self.assertEqual(rules.limit_threshold("300750"), 20.0)
        self.assertEqual(rules.limit_threshold("830799"), 30.0)
        self.assertEqual(rules.limit_threshold("600519", "ST 某某"), 5.0)

    def test_price_limit_block(self) -> None:
        self.assertTrue(rules.check_price_limit("buy", "600519", "贵州茅台", 109.5, 100.0))
        self.assertEqual(rules.check_price_limit("buy", "600519", "贵州茅台", 105.0, 100.0), "")
        self.assertTrue(rules.check_price_limit("sell", "600519", "贵州茅台", 90.5, 100.0))

    def test_apply_fill(self) -> None:
        qty, avg = rules.apply_fill(0, 0.0, "buy", 100, 10.0, 5.0)
        self.assertEqual(qty, 100)
        self.assertAlmostEqual(avg, 10.05)
        qty2, avg2 = rules.apply_fill(100, 10.05, "sell", 40, 11.0, 5.0)
        self.assertEqual(qty2, 60)
        self.assertAlmostEqual(avg2, 10.05)


class CalendarTests(unittest.TestCase):
    def test_open_lunch_holiday(self) -> None:
        self.assertTrue(session_state(datetime(2026, 11, 18, 10, 30, tzinfo=TZ)).is_open)
        self.assertFalse(session_state(datetime(2026, 11, 18, 12, 0, tzinfo=TZ)).is_open)
        self.assertFalse(session_state(datetime(2026, 10, 1, 10, 30, tzinfo=TZ)).trading_day)
        self.assertFalse(session_state(datetime(2026, 11, 21, 10, 30, tzinfo=TZ)).trading_day)


class IndicatorTests(unittest.TestCase):
    def test_compute_keys(self) -> None:
        ind = compute(make_bars())
        for key in ("ma5", "ma20", "ma60", "dif", "dea", "rsi6", "atr_pct", "vol_ratio", "pos_20d"):
            self.assertIn(key, ind)
        self.assertGreater(ind["close"], ind["ma20"])

    def test_insufficient_bars(self) -> None:
        with self.assertRaises(ValueError):
            compute(make_bars(10))


class PlanTests(unittest.TestCase):
    def _plan(self) -> dict:
        return {
            "plan_id": "t",
            "name": "t",
            "account": "acc",
            "macro": {"regime": "中性", "note": "测试用宏观依据八字以上"},
            "risk": {
                "max_total_exposure_pct": 0.6,
                "max_single_pct": 0.1,
                "max_positions": 3,
                "min_cash_pct": 0.1,
            },
            "entry": {"stop_pct": -0.06, "take_pct": 0.12, "min_score": 0.2},
            "universe": [{"code": "600519", "name": "贵州茅台", "thesis": "测试逻辑"}],
        }

    def test_validate_plan_ok(self) -> None:
        plan = validate_plan(self._plan())
        self.assertEqual(plan["universe"][0]["stop_pct"], -0.06)

    def test_validate_plan_rejects_missing_thesis(self) -> None:
        raw = self._plan()
        raw["universe"][0]["thesis"] = ""
        with self.assertRaises(PlanError):
            validate_plan(raw)

    def test_buy_gate(self) -> None:
        plan = validate_plan(self._plan())
        bad = {"macro_regime": "中性", "macro_note": "测试用宏观依据八字以上"}
        self.assertTrue(validate_buy(plan, bad))
        stop_only = dict(bad, plan_stop_pct=-0.06)
        self.assertIn("止盈", validate_buy(plan, stop_only))
        good = dict(bad, plan_stop_pct=-0.06, plan_take_pct=0.12)
        self.assertEqual(validate_buy(plan, good), "")

    def test_buy_gate_normalizes_percent(self) -> None:
        plan = validate_plan(self._plan())
        snap = {
            "macro_regime": "中性",
            "macro_note": "测试用宏观依据八字以上",
            "plan_stop_pct": -6,
            "plan_take_pct": 12,
        }
        self.assertEqual(validate_buy(plan, snap), "")
        self.assertTrue(validate_buy(plan, dict(snap, plan_stop_pct=-600)))
        self.assertTrue(validate_buy(plan, dict(snap, plan_take_pct=600)))

    def test_defense_macro_gate(self) -> None:
        raw = self._plan()
        raw["macro"] = {
            "regime": "进攻",
            "note": "测试用宏观依据八字以上",
            "risk_off_severe": True,
            "risk_off_titles": "测试事件",
        }
        plan = validate_plan(raw)
        snap = {
            "macro_regime": "进攻",
            "macro_note": "测试用宏观依据八字以上",
            "plan_stop_pct": -0.06,
            "plan_take_pct": 0.12,
        }
        self.assertIn("不得标 macro_regime=进攻", validate_buy(plan, snap))


class LedgerTests(unittest.TestCase):
    def setUp(self) -> None:
        ledger.init_db()
        # 每个用例独立账户，避免前一个用例的持仓污染
        self.account = ledger.create_account(f"测试盘-{self._testMethodName}", cash=100_000)

    def test_buy_writes_position_and_cash(self) -> None:
        fill = ledger.record_fill(
            account_id=self.account["id"], code="600519", name="贵州茅台",
            side="buy", price=10.0, qty=100,
            reason="测试买入", snapshot={"plan_stop_pct": -0.06, "plan_stop_price": 9.4},
            trade_date="2026-11-18",
        )
        self.assertEqual(fill["position_qty"], 100)
        self.assertAlmostEqual(fill["cash_after"], 100_000 - 1000 - 5)
        pos = ledger.get_position(self.account["id"], "600519")
        assert pos is not None
        self.assertEqual(pos["qty"], 100)
        self.assertAlmostEqual(pos["plan_stop_pct"], -0.06)

    def test_t_plus_1_blocks_same_day_sell(self) -> None:
        ledger.record_fill(
            account_id=self.account["id"], code="600519", name="贵州茅台",
            side="buy", price=10.0, qty=100, reason="t", trade_date="2026-11-18",
        )
        with self.assertRaises(ValueError) as ctx:
            ledger.record_fill(
                account_id=self.account["id"], code="600519", name="贵州茅台",
                side="sell", price=11.0, qty=100, reason="t", trade_date="2026-11-18",
            )
        self.assertIn("T+1", str(ctx.exception))
        sell = ledger.record_fill(
            account_id=self.account["id"], code="600519", name="贵州茅台",
            side="sell", price=11.0, qty=100, reason="t", trade_date="2026-11-19",
        )
        self.assertEqual(sell["position_qty"], 0)
        self.assertIsNone(ledger.get_position(self.account["id"], "600519"))

    def test_sell_rejects_more_than_position(self) -> None:
        ledger.record_fill(
            account_id=self.account["id"], code="600519", name="贵州茅台",
            side="buy", price=10.0, qty=100, reason="t", trade_date="2026-11-18",
        )
        with self.assertRaises(ValueError):
            ledger.record_fill(
                account_id=self.account["id"], code="600519", name="贵州茅台",
                side="sell", price=11.0, qty=200, reason="t", trade_date="2026-11-19",
            )


class PlannerTests(unittest.TestCase):
    def _plan(self) -> dict:
        return {
            "macro": {"regime": "防御"},
            "risk": {"max_total_exposure_pct": 0.6, "max_single_pct": 0.15, "min_cash_pct": 0.1},
            "entry": {"stop_pct": -0.06, "take_pct": 0.12},
            "exit": {"score_exit": -0.45},
        }

    def test_stop_and_take(self) -> None:
        from papertrader.planner import exit_signal

        pos = {"code": "600519", "avg_cost": 10.0, "plan_stop_price": 9.4,
               "plan_stop_pct": -0.06, "plan_take_price": 11.2, "qty": 100}
        stop = exit_signal(position=pos, quote={"price": 9.3}, score=0.0,
                           today=date(2026, 11, 18), buys_today=[], plan=self._plan())
        self.assertEqual(stop["action"], "sell")
        self.assertEqual(stop["trigger"], "stop_price")
        take = exit_signal(position=pos, quote={"price": 11.3}, score=0.0,
                           today=date(2026, 11, 18), buys_today=[], plan=self._plan())
        self.assertEqual(take["action"], "sell")
        self.assertEqual(take["trigger"], "take_price")

    def test_t_plus_1_blocks_exit(self) -> None:
        from papertrader.planner import exit_signal

        pos = {"code": "600519", "avg_cost": 10.0, "plan_stop_price": 9.4,
               "plan_stop_pct": -0.06, "plan_take_price": 11.2, "qty": 100}
        sig = exit_signal(position=pos, quote={"price": 9.0}, score=-0.9,
                          today=date(2026, 11, 18), buys_today=[("600519", 100)],
                          plan=self._plan())
        self.assertEqual(sig["action"], "hold")
        self.assertEqual(sig["blocked_by"], "t_plus_1")

    def test_macro_caps_lower_single_position(self) -> None:
        from papertrader.planner import position_budget

        qty, budget, note = position_budget(
            self._plan(), {"weight": 1.0}, equity=1_000_000, price=20.0,
            cash=1_000_000, max_total_pct=0.30, max_single_pct=0.05,
        )
        self.assertEqual(qty, 2500)
        self.assertAlmostEqual(budget, 50_000.0)
        self.assertEqual(note, "")

class RegimeTests(unittest.TestCase):
    """运行时宏观档位：实时定档 + 防抖 + 高危约束。"""

    def setUp(self) -> None:
        ledger.init_db()
        # 清掉其他测试遗留的宏观快照/事件，保证档位解析从干净状态开始
        with ledger.tx() as conn:
            conn.execute("DELETE FROM macro_snapshot")
            conn.execute("DELETE FROM macro_event")
            conn.execute("DELETE FROM regime_state")
        self.account = ledger.create_account(f"档位盘-{self._testMethodName}", cash=1_000_000)
        self.aid = int(self.account["id"])

    def _plan(self, plan_regime: str = "防御") -> dict:
        from papertrader.plan import validate_plan

        return validate_plan(
            {
                "plan_id": "p-regime",
                "name": "档位测试计划",
                "account": self.account["name"],
                "macro": {"regime": plan_regime, "note": "测试用宏观依据八字以上"},
                "risk": {"max_total_exposure_pct": 0.8, "max_single_pct": 0.1,
                         "max_positions": 10, "min_cash_pct": 0.1},
                "entry": {"stop_pct": -0.06, "take_pct": 0.12},
                "universe": [{"code": "600028", "name": "中国石化", "thesis": "测试"}],
            }
        )

    @staticmethod
    def _ctx(above: bool, ma20: float, ma60: float) -> dict:
        return {"price": 3600.0, "change_pct": 0.0, "above_ma20": above,
                "ma20": ma20, "ma60": ma60, "regime": "中性"}

    def test_index_regime_mapping(self) -> None:
        from papertrader import regime

        self.assertEqual(regime.index_regime(self._ctx(True, 3700, 3600)), "进攻")
        self.assertEqual(regime.index_regime(self._ctx(False, 3500, 3600)), "防御")
        self.assertEqual(regime.index_regime(self._ctx(True, 3500, 3600)), "中性")
        self.assertEqual(regime.index_regime(self._ctx(False, 3700, 3600)), "中性")
        self.assertIsNone(regime.index_regime({"error": "boom"}))

    def test_resolve_switches_by_live_index(self) -> None:
        from papertrader import regime

        plan = self._plan("防御")
        # 没有当日快照 → 用实时指数
        info = regime.resolve(
            self.aid, plan=plan, index_ctx=self._ctx(True, 3500, 3600), today="2026-12-09"
        )
        self.assertEqual(info["regime"], "中性")
        self.assertTrue(info["changed"])
        self.assertEqual(info["source"], "index")
        self.assertAlmostEqual(info["cap_total"], 0.60)
        # 落库后再次解析应保持一致，且不再重复记录切换
        again = regime.resolve(
            self.aid, plan=plan, index_ctx=self._ctx(True, 3500, 3600), today="2026-12-09"
        )
        self.assertFalse(again["changed"])
        self.assertEqual(ledger.get_regime_state(self.aid)["regime"], "中性")

    def test_tighten_is_immediate(self) -> None:
        from papertrader import regime

        plan = self._plan("进攻")
        first = regime.resolve(
            self.aid, plan=plan, index_ctx=self._ctx(True, 3700, 3600), today="2026-12-09"
        )
        self.assertEqual(first["regime"], "进攻")
        tight = regime.resolve(
            self.aid, plan=plan, index_ctx=self._ctx(False, 3500, 3600), today="2026-12-09"
        )
        self.assertEqual(tight["regime"], "防御")
        self.assertTrue(tight["changed"])

    def test_loosen_once_per_day(self) -> None:
        from papertrader import regime

        plan = self._plan("防御")
        a = regime.resolve(
            self.aid, plan=plan, index_ctx=self._ctx(False, 3500, 3600), today="2026-12-09"
        )
        self.assertEqual(a["regime"], "防御")
        b = regime.resolve(
            self.aid, plan=plan, index_ctx=self._ctx(True, 3500, 3600), today="2026-12-09"
        )
        self.assertEqual(b["regime"], "中性")
        self.assertTrue(b["changed"])
        # 同一天再收紧再放宽 → 放宽被防抖挡住
        c = regime.resolve(
            self.aid, plan=plan, index_ctx=self._ctx(False, 3500, 3600), today="2026-12-09"
        )
        self.assertEqual(c["regime"], "防御")
        d = regime.resolve(
            self.aid, plan=plan, index_ctx=self._ctx(True, 3500, 3600), today="2026-12-09"
        )
        self.assertEqual(d["regime"], "防御")
        self.assertFalse(d["changed"])
        self.assertIn("防抖", d["reason"])

    def test_risk_off_blocks_attack(self) -> None:
        from papertrader import regime

        macro.upsert_event(
            {"slug": "test_shock", "title": "测试高危冲击", "severity": 5,
             "direction": "risk_off", "status": "open"}
        )
        plan = self._plan("防御")
        info = regime.resolve(
            self.aid, plan=plan, index_ctx=self._ctx(True, 3700, 3600), today="2026-12-09"
        )
        self.assertEqual(info["regime"], "中性")
        self.assertIn("risk_off_guard", info["source"])
        macro.upsert_event({"slug": "test_shock", "title": "测试高危冲击", "status": "settled"})

    def test_snapshot_overrides_index(self) -> None:
        from papertrader import regime

        macro.save_snapshot(
            {"regime": "防御", "as_of": "2026-12-09T08:40:00+08:00",
             "note": "测试快照", "sources": ["https://example.com"]}
        )
        plan = self._plan("防御")
        info = regime.resolve(
            self.aid, plan=plan, index_ctx=self._ctx(True, 3700, 3600), today="2026-12-09"
        )
        self.assertEqual(info["regime"], "防御")
        self.assertEqual(info["source"], "macro_snapshot")

    def test_unreachable_keeps_previous(self) -> None:
        from papertrader import regime

        plan = self._plan("防御")
        regime.resolve(
            self.aid, plan=plan, index_ctx=self._ctx(True, 3500, 3600), today="2026-12-08"
        )
        info = regime.resolve(
            self.aid, plan=plan, index_ctx={"error": "network"}, today="2026-12-09"
        )
        self.assertEqual(info["regime"], "中性")
        self.assertFalse(info["changed"])
        self.assertIn("保持", info["reason"])


class MacroTests(unittest.TestCase):
    def setUp(self) -> None:
        ledger.init_db()

    def test_upsert_and_list_event(self) -> None:
        event = macro.upsert_event(
            {
                "slug": "fed_dec_2026",
                "title": "美联储12月加息预期",
                "severity": 4,
                "direction": "risk_off",
                "status": "open",
                "result": "CME定价25bp概率92%",
                "stance": "压制成长/贵金属",
            }
        )
        self.assertEqual(event["severity"], 4)
        rows = macro.list_events(status="open")
        self.assertTrue(any(r["slug"] == "fed_dec_2026" for r in rows))
        updated = macro.upsert_event({"slug": "fed_dec_2026", "title": "更新", "severity": 5})
        self.assertEqual(updated["title"], "更新")
        self.assertEqual(updated["severity"], 5)

    def test_invalid_severity(self) -> None:
        with self.assertRaises(ValueError):
            macro.upsert_event({"slug": "bad", "title": "bad", "severity": 9})

    def test_snapshot(self) -> None:
        snap = macro.save_snapshot(
            {
                "regime": "防御",
                "phase": "价值相",
                "fed_prob_25bp": 0.92,
                "breadth_down": "超5300只下跌",
                "gold_pct": -3.4,
                "sources": ["https://example.com"],
            }
        )
        self.assertEqual(snap["regime"], "防御")
        latest = macro.latest_snapshot()
        assert latest is not None
        self.assertEqual(latest["fed_prob_25bp"], 0.92)


class ProposalTests(unittest.TestCase):
    def setUp(self) -> None:
        ledger.init_db()
        self.account = ledger.create_account(f"提案盘-{self._testMethodName}", cash=100_000)

    def test_log_hold_decision(self) -> None:
        result = proposal.log_decision(
            self.account["name"],
            {"action": "hold", "code": "600028", "score": 0.1, "reason": "测试持有"},
        )
        self.assertTrue(result["ok"])
        runs = macro.list_agent_runs(limit=5)
        self.assertTrue(any(r["status"] == "dry_run_hold" for r in runs))

    def test_log_rejects_bad_action(self) -> None:
        with self.assertRaises(ValueError):
            proposal.log_decision(self.account["name"], {"action": "short"})

    def _frozen_session(self, when: datetime):
        from unittest import mock

        fake = SimpleNamespace(
            now=when,
            trading_day=True,
            is_open=True,
            phase="morning",
            label="上午盘",
            next_open=None,
        )
        return mock.patch.object(proposal, "session_state", return_value=fake)

    def _stub_market(self, ind: dict, price: float = 20.0):
        q = SimpleNamespace(
            code="600036",
            name="招商银行",
            price=price,
            prev_close=price,
            open=price,
            high=price,
            low=price,
            change_pct=0.0,
            volume=0.0,
            amount=0.0,
            turnover=None,
            ts="2026-11-23 10:00:00",
        )

        class _M:
            def quote(self, code: str):
                return q

            def batch_quotes(self, codes):
                return {c: q for c in codes}

            def kline(self, code: str, klt: int = 101, limit: int = 180):
                return []

        return _M(), ind

    def test_buy_rejects_rsi_over_limit(self) -> None:
        plan = {
            "plan_id": "p-entry",
            "name": "测试计划",
            "account": self.account["name"],
            "macro": {"regime": "中性", "note": "测试用宏观依据八字以上"},
            "risk": {"max_total_exposure_pct": 0.6, "max_single_pct": 0.15,
                     "max_positions": 8, "min_cash_pct": 0.1},
            "entry": {"stop_pct": -0.06, "take_pct": 0.12, "require_above_ma20": True,
                      "max_rsi6": 75, "min_rsi6": 30, "max_change_pct": 7, "min_score": 0.2},
            "universe": [{"code": "600036", "name": "招商银行", "thesis": "测试"},
                         {"code": "601166", "name": "兴业银行", "thesis": "测试"}],
        }
        from papertrader.plan import validate_plan

        ledger.save_plan(self.account["id"], validate_plan(plan))
        ind = {"above_ma20": True, "rsi6": 90.0, "ma5": 21, "ma10": 20, "ma20": 19,
               "ma60": 18, "close": 20.0, "dif": 0.1, "dea": 0.05, "macd_bar": 0.05,
               "macd_golden_cross_3d": False, "macd_death_cross_3d": False,
               "pct_20d": 5.0, "pos_20d": 0.5}
        market, _ = self._stub_market(ind)
        from unittest import mock

        import papertrader.indicators as ind_mod

        with self._frozen_session(datetime(2026, 11, 23, 10, 0, tzinfo=TZ)), \
             mock.patch.object(ind_mod, "compute", return_value=ind):
            result = proposal.validate(
                self.account["name"],
                {"action": "buy", "code": "600036", "qty": 1000,
                 "plan_stop_pct": -0.06, "plan_take_pct": 0.12,
                 "macro_regime": "中性", "macro_note": "测试用宏观依据八字以上"},
                market=market,
            )
        self.assertFalse(result["ok"])
        self.assertEqual(result["blocked_by"], "entry_blockers")
        self.assertIn("RSI6", result["reason"])

    def _agent_env(self, when: datetime):
        fake = SimpleNamespace(
            now=when, trading_day=True, is_open=True, phase="morning",
            label="上午盘", next_open=None,
        )
        return mock.patch.object(proposal, "session_state", return_value=fake)

    def _agent_plan(self, name: str, codes: list[tuple[str, str]], max_daily: int = 12) -> None:
        from papertrader.plan import validate_plan

        raw = {
            "plan_id": f"p3-{self._testMethodName}",
            "name": "P3测试计划",
            "account": name,
            "macro": {"regime": "中性", "note": "测试用宏观依据八字以上"},
            "risk": {"max_total_exposure_pct": 0.6, "max_single_pct": 0.15,
                     "max_positions": 8, "min_cash_pct": 0.1, "max_daily_trades": max_daily},
            "entry": {"stop_pct": -0.06, "take_pct": 0.12},
            "universe": [{"code": c, "name": n, "thesis": "测试"} for c, n in codes],
        }
        account = ledger.create_account(name, cash=1_000_000)
        ledger.save_plan(account["id"], validate_plan(raw))
        return account

    def _ind_ok(self) -> dict:
        return {"above_ma20": True, "rsi6": 50.0, "ma5": 44, "ma10": 43, "ma20": 42,
                "ma60": 40, "close": 43.0, "dif": 0.5, "dea": 0.4, "macd_bar": 0.1,
                "macd_golden_cross_3d": False, "macd_death_cross_3d": False,
                "pct_20d": 5.0, "pos_20d": 0.5}

    def test_execute_requires_switch(self) -> None:
        account = self._agent_plan(f"P3开关盘-{self._testMethodName}", [("600036", "招商银行")])
        payload = {"action": "buy", "code": "600036", "qty": 1000,
                   "plan_stop_pct": -0.06, "plan_take_pct": 0.12,
                   "macro_regime": "中性", "macro_note": "测试用宏观依据八字以上",
                   "reason": "开关测试", "score": 0.5}
        ind = self._ind_ok()
        market, _ = self._stub_market(ind)
        import papertrader.indicators as ind_mod

        with mock.patch.dict(os.environ, {"SAYU_AGENT_TRADING": "0"}), \
             self._agent_env(datetime(2026, 11, 24, 10, 0, tzinfo=TZ)), \
             mock.patch.object(ind_mod, "compute", return_value=ind):
            result = proposal.validate(account["name"], payload, market=market, execute=True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["blocked_by"], "agent_trading_disabled")
        self.assertEqual(ledger.recent_trades(account["id"], 10), [])

    def test_execute_writes_agent_trade(self) -> None:
        account = self._agent_plan(f"P3成交盘-{self._testMethodName}", [("600036", "招商银行")])
        payload = {"action": "buy", "code": "600036", "qty": 1000,
                   "plan_stop_pct": -0.06, "plan_take_pct": 0.12,
                   "macro_regime": "中性", "macro_note": "测试用宏观依据八字以上",
                   "reason": "成交测试", "score": 0.5}
        ind = self._ind_ok()
        market, _ = self._stub_market(ind)
        import papertrader.indicators as ind_mod

        with mock.patch.dict(os.environ, {"SAYU_AGENT_TRADING": "1"}), \
             self._agent_env(datetime(2026, 11, 24, 10, 0, tzinfo=TZ)), \
             mock.patch.object(ind_mod, "compute", return_value=ind):
            result = proposal.validate(account["name"], payload, market=market, execute=True)
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["dry_run"])
        trades = ledger.recent_trades(account["id"], 10)
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["source"], "agent")
        self.assertEqual(trades[0]["name"], "招商银行")
        position = ledger.get_position(account["id"], "600036")
        price = float(trades[0]["price"])
        self.assertAlmostEqual(position["plan_stop_price"], price * 0.94, places=2)
        self.assertAlmostEqual(position["plan_take_price"], price * 1.12, places=2)

    def test_agent_daily_quota(self) -> None:
        codes = [("600036", "招商银行"), ("601166", "兴业银行"),
                 ("600028", "中国石化"), ("600887", "伊利股份")]
        account = self._agent_plan(f"P3配额盘-{self._testMethodName}", codes)
        ind = self._ind_ok()
        market, _ = self._stub_market(ind)
        import papertrader.indicators as ind_mod

        results = []
        with mock.patch.dict(os.environ, {"SAYU_AGENT_TRADING": "1"}), \
             self._agent_env(datetime(2026, 11, 24, 10, 0, tzinfo=TZ)), \
             mock.patch.object(ind_mod, "compute", return_value=ind):
            for code, _name in codes:
                payload = {"action": "buy", "code": code, "qty": 1000,
                           "plan_stop_pct": -0.06, "plan_take_pct": 0.12,
                           "macro_regime": "中性", "macro_note": "测试用宏观依据八字以上",
                           "reason": "配额测试", "score": 0.5}
                results.append(proposal.validate(account["name"], payload, market=market, execute=True))
        self.assertEqual([r["ok"] for r in results], [True, True, True, False])
        self.assertEqual(results[3]["blocked_by"], "agent_daily_quota")
        self.assertEqual(ledger.daily_agent_trade_count(account["id"], "2026-11-24"), 3)

    def test_shared_daily_cap(self) -> None:
        account = self._agent_plan(
            f"P3共享计数盘-{self._testMethodName}",
            [("600036", "招商银行"), ("601166", "兴业银行")],
            max_daily=2,
        )
        for code, name in [("600036", "招商银行"), ("601166", "兴业银行")]:
            ledger.record_fill(
                account_id=account["id"], code=code, name=name, side="buy",
                price=43.0, qty=1000, reason="规则成交",
                snapshot={"plan_stop_price": 40.42, "plan_stop_pct": -0.06,
                          "plan_take_price": 48.16, "plan_thesis": "测试"},
                source="rule", executed_at=datetime(2026, 11, 24, 9, 35, tzinfo=TZ),
                trade_date="2026-11-24",
            )
        ind = self._ind_ok()
        market, _ = self._stub_market(ind)
        import papertrader.indicators as ind_mod

        payload = {"action": "buy", "code": "600036", "qty": 1000,
                   "plan_stop_pct": -0.06, "plan_take_pct": 0.12,
                   "macro_regime": "中性", "macro_note": "测试用宏观依据八字以上",
                   "reason": "共享计数", "score": 0.5, "allow_add": True}
        with mock.patch.dict(os.environ, {"SAYU_AGENT_TRADING": "1"}), \
             self._agent_env(datetime(2026, 11, 24, 10, 0, tzinfo=TZ)), \
             mock.patch.object(ind_mod, "compute", return_value=ind):
            result = proposal.validate(account["name"], payload, market=market, execute=True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["blocked_by"], "max_daily_trades")

    def test_buy_rejects_low_score(self) -> None:
        plan = {
            "plan_id": "p-score",
            "name": "测试计划",
            "account": self.account["name"],
            "macro": {"regime": "中性", "note": "测试用宏观依据八字以上"},
            "risk": {"max_total_exposure_pct": 0.6, "max_single_pct": 0.15,
                     "max_positions": 8, "min_cash_pct": 0.1},
            "entry": {"stop_pct": -0.06, "take_pct": 0.12, "require_above_ma20": True,
                      "max_rsi6": 75, "min_rsi6": 30, "max_change_pct": 7, "min_score": 0.2},
            "universe": [{"code": "600036", "name": "招商银行", "thesis": "测试"}],
        }
        from papertrader.plan import validate_plan

        ledger.save_plan(self.account["id"], validate_plan(plan))
        ind = {"above_ma20": True, "rsi6": 50.0, "ma5": 20, "ma10": 20, "ma20": 19,
               "ma60": 18, "close": 20.0, "dif": 0.1, "dea": 0.05, "macd_bar": 0.05,
               "macd_golden_cross_3d": False, "macd_death_cross_3d": False,
               "pct_20d": 5.0, "pos_20d": 0.5}
        market, _ = self._stub_market(ind)
        from unittest import mock
        import papertrader.indicators as ind_mod

        with self._frozen_session(datetime(2026, 11, 23, 10, 0, tzinfo=TZ)), \
             mock.patch.object(ind_mod, "compute", return_value=ind):
            result = proposal.validate(
                self.account["name"],
                {"action": "buy", "code": "600036", "qty": 1000,
                 "plan_stop_pct": -0.06, "plan_take_pct": 0.12, "score": -0.5,
                 "macro_regime": "中性", "macro_note": "测试用宏观依据八字以上"},
                market=market,
            )
        self.assertFalse(result["ok"])
        self.assertEqual(result["blocked_by"], "score_below_threshold")


class PlanRevisionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 11, 20, 15, 40, tzinfo=TZ)
        self.position = {
            "code": "600887",
            "name": "伊利股份",
            "avg_cost": 32.338,
            "plan_stop_price": 30.39,
            "plan_stop_pct": -0.06,
            "plan_take_price": 36.21,
            "plan_thesis": "测试",
            "plan_updated_at": "2026-11-18T13:14:59+08:00",
            "plan_rev_count": 0,
        }

    def test_trail_stop_only_up_and_step(self) -> None:
        ok = plan_revision.evaluate(
            self.position, {},
            {"revision_type": "trail_stop", "plan_stop_price": 31.5, "reason": "测试修订理由"},
            35.0, self.now,
        )
        self.assertTrue(ok["ok"], ok)
        widen = plan_revision.evaluate(
            self.position, {},
            {"revision_type": "trail_stop", "plan_stop_price": 30.0, "reason": "测试修订理由"},
            35.0, self.now,
        )
        self.assertEqual(widen["blocked_by"], "stop_widen")
        step = plan_revision.evaluate(
            self.position, {},
            {"revision_type": "trail_stop", "plan_stop_price": 30.5, "reason": "测试修订理由"},
            35.0, self.now,
        )
        self.assertEqual(step["blocked_by"], "step_too_small")

    def test_trail_stop_requires_profit(self) -> None:
        result = plan_revision.evaluate(
            self.position, {},
            {"revision_type": "trail_stop", "plan_stop_price": 31.5, "reason": "测试修订理由"},
            33.35, self.now,
        )
        self.assertEqual(result["blocked_by"], "not_enough_profit")

    def test_cooldown(self) -> None:
        position = dict(self.position, plan_updated_at=(self.now - timedelta(hours=1)).isoformat())
        result = plan_revision.evaluate(
            position, {},
            {"revision_type": "trail_stop", "plan_stop_price": 31.5, "reason": "测试修订理由"},
            35.0, self.now,
        )
        self.assertEqual(result["blocked_by"], "cooldown")

    def test_take_adjust_near_old_take(self) -> None:
        result = plan_revision.evaluate(
            self.position, {},
            {
                "revision_type": "take_adjust",
                "plan_take_price": 38.0,
                "reason": "测试修订理由",
                "evidence": "测试突破",
            },
            35.8, self.now,
        )
        self.assertEqual(result["blocked_by"], "take_near")

    def test_backfill(self) -> None:
        position = dict(self.position, plan_stop_price=None, plan_stop_pct=None, plan_take_price=None)
        result = plan_revision.evaluate(
            position, {},
            {
                "revision_type": "backfill",
                "plan_stop_price": 30.0,
                "plan_take_price": 36.0,
                "reason": "测试修订理由",
            },
            33.0, self.now,
        )
        self.assertTrue(result["ok"], result)

    def _write_account(self) -> tuple[dict, dict]:
        from papertrader.plan import validate_plan

        name = f"P1B盘-{self._testMethodName}"
        account = ledger.create_account(name, cash=100_000)
        raw = {
            "plan_id": f"p1b-{self._testMethodName}",
            "name": "P1B测试计划",
            "account": name,
            "macro": {"regime": "中性", "note": "测试用宏观依据八字以上"},
            "risk": {"max_total_exposure_pct": 0.6, "max_single_pct": 0.15,
                     "max_positions": 8, "min_cash_pct": 0.1, "max_daily_trades": 12},
            "entry": {"stop_pct": -0.06, "take_pct": 0.12},
            "universe": [{"code": "600887", "name": "伊利股份", "thesis": "测试"}],
        }
        ledger.save_plan(account["id"], validate_plan(raw))
        ledger.record_fill(
            account_id=account["id"], code="600887", name="伊利股份", side="buy",
            price=32.0, qty=1000, reason="测试",
            snapshot={"plan_stop_price": 30.08, "plan_stop_pct": -0.06,
                      "plan_take_price": 38.0, "plan_thesis": "测试"},
            trade_date="2026-11-19", executed_at=datetime(2026, 11, 19, 10, 0, tzinfo=TZ),
        )
        return account, ledger.get_position(account["id"], "600887")

    def test_apply_revision_writes_position_once(self) -> None:
        account, position = self._write_account()
        payload = {"code": "600887", "revision_type": "trail_stop",
                   "plan_stop_price": 32.2, "reason": "浮盈超8%后上移止损保本"}
        quote = SimpleNamespace(price=36.0)

        class _M:
            def quote(self, code: str):
                return quote

        cash_before = ledger.get_account(account["name"])["cash"]
        with mock.patch.dict(os.environ, {"SAYU_AGENT_TRADING": "1"}):
            result = plan_revision.validate(
                account["name"], payload, market=_M(), dry_run=False,
                now=datetime(2026, 11, 23, 10, 0, tzinfo=TZ),
            )
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["applied"])
        updated = ledger.get_position(account["id"], "600887")
        self.assertAlmostEqual(updated["plan_stop_price"], 32.2, places=3)
        self.assertEqual(updated["plan_rev_count"], 1)
        self.assertEqual(updated["qty"], position["qty"])
        self.assertEqual(ledger.get_account(account["name"])["cash"], cash_before)

    def test_apply_revision_respects_switch(self) -> None:
        account, _ = self._write_account()
        payload = {"code": "600887", "revision_type": "trail_stop",
                   "plan_stop_price": 32.2, "reason": "浮盈超8%后上移止损保本"}
        quote = SimpleNamespace(price=36.0)

        class _M:
            def quote(self, code: str):
                return quote

        with mock.patch.dict(os.environ, {"SAYU_AGENT_TRADING": "0"}):
            result = plan_revision.validate(
                account["name"], payload, market=_M(), dry_run=False,
                now=datetime(2026, 11, 23, 10, 0, tzinfo=TZ),
            )
        self.assertFalse(result["ok"])
        self.assertEqual(result["blocked_by"], "agent_trading_disabled")
        self.assertAlmostEqual(
            ledger.get_position(account["id"], "600887")["plan_stop_price"], 30.08, places=3
        )

    def test_macro_tighten(self) -> None:
        result = plan_revision.evaluate(
            self.position, {},
            {
                "revision_type": "macro_tighten",
                "plan_stop_price": 31.5,
                "macro_regime": "防御",
                "reason": "测试修订理由",
            },
            33.0, self.now,
        )
        self.assertTrue(result["ok"], result)


class SwitchTests(unittest.TestCase):
    def setUp(self) -> None:
        from papertrader import switches

        self.switches = switches
        switches.set_agent_trading(False)

    def tearDown(self) -> None:
        self.switches.set_agent_trading(False)

    def test_default_off(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SAYU_AGENT_TRADING", None)
            self.assertFalse(self.switches.agent_trading_enabled())

    def test_flag_persists(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SAYU_AGENT_TRADING", None)
            path = self.switches.set_agent_trading(True)
            self.assertTrue(path.exists())
            self.assertTrue(self.switches.agent_trading_enabled())
            self.assertTrue(self.switches.flag_path().parent.samefile(path.parent))

    def test_env_overrides_flag(self) -> None:
        self.switches.set_agent_trading(True)
        with mock.patch.dict(os.environ, {"SAYU_AGENT_TRADING": "0"}):
            self.assertFalse(self.switches.agent_trading_enabled())
        with mock.patch.dict(os.environ, {"SAYU_AGENT_TRADING": "1"}):
            self.switches.set_agent_trading(False)
            self.assertTrue(self.switches.agent_trading_enabled())

    def test_switch_gates_write_path(self) -> None:
        account, _ = PlanRevisionTests()._write_account()
        payload = {"code": "600887", "revision_type": "trail_stop",
                   "plan_stop_price": 32.2, "reason": "浮盈超8%后上移止损保本"}
        quote = SimpleNamespace(price=36.0)

        class _M:
            def quote(self, code: str):
                return quote

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SAYU_AGENT_TRADING", None)
            self.switches.set_agent_trading(False)
            blocked = plan_revision.validate(
                account["name"], payload, market=_M(), dry_run=False,
                now=datetime(2026, 11, 23, 10, 0, tzinfo=TZ),
            )
            self.assertEqual(blocked["blocked_by"], "agent_trading_disabled")

            self.switches.set_agent_trading(True)
            applied = plan_revision.validate(
                account["name"], payload, market=_M(), dry_run=False,
                now=datetime(2026, 11, 23, 10, 0, tzinfo=TZ),
            )
            self.assertTrue(applied["applied"], applied)


class AutoTrailTests(unittest.TestCase):
    def _account(self, name: str, *, cost: float, stop: float) -> tuple[dict, dict]:
        from papertrader.plan import validate_plan

        account = ledger.create_account(name, cash=100_000)
        raw = {
            "plan_id": f"auto-{name}",
            "name": "自动止损测试计划",
            "account": name,
            "macro": {"regime": "中性", "note": "测试用宏观依据八字以上"},
            "risk": {"max_total_exposure_pct": 0.6, "max_single_pct": 0.15,
                     "max_positions": 8, "min_cash_pct": 0.1, "max_daily_trades": 12},
            "entry": {"stop_pct": -0.06, "take_pct": 0.12},
            "universe": [{"code": "600887", "name": "伊利股份", "thesis": "测试"}],
        }
        ledger.save_plan(account["id"], validate_plan(raw))
        ledger.record_fill(
            account_id=account["id"], code="600887", name="伊利股份", side="buy",
            price=cost, qty=1000, reason="测试",
            snapshot={"plan_stop_price": stop, "plan_stop_pct": -0.06,
                      "plan_take_price": round(cost * 1.4, 3), "plan_thesis": "测试"},
            trade_date="2026-11-19", executed_at=datetime(2026, 11, 19, 10, 0, tzinfo=TZ),
        )
        return account, ledger.get_position(account["id"], "600887")

    def _market(self, price: float):
        quote = SimpleNamespace(price=price)

        class _M:
            def quote(self, code: str):
                return quote

        return _M()

    def test_skips_below_profit_threshold(self) -> None:
        account, _ = self._account(f"自动盘-low-{self._testMethodName}", cost=32.0, stop=30.08)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SAYU_AGENT_TRADING", None)
            picks = plan_revision.auto_trail_candidates(
                account["name"], market=self._market(33.0),
                now=datetime(2026, 11, 23, 10, 0, tzinfo=TZ),
            )
        self.assertEqual(picks, [])

    def test_picks_and_writes_above_threshold(self) -> None:
        account, _ = self._account(f"自动盘-high-{self._testMethodName}", cost=32.0, stop=30.08)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SAYU_AGENT_TRADING", None)
            from papertrader import switches

            switches.set_agent_trading(True)
            try:
                results = plan_revision.auto_trail_stops(
                    account["name"], market=self._market(36.0), dry_run=False,
                    now=datetime(2026, 11, 23, 10, 0, tzinfo=TZ),
                )
            finally:
                switches.set_agent_trading(False)
        self.assertEqual(len(results), 1, results)
        applied = results[0]["result"]
        self.assertTrue(applied["ok"], applied)
        self.assertTrue(applied["applied"])
        updated = ledger.get_position(account["id"], "600887")
        self.assertAlmostEqual(updated["plan_stop_price"], round(36.0 * 0.97, 3), places=3)
        self.assertAlmostEqual(
            updated["plan_stop_pct"], round(36.0 * 0.97 / updated["avg_cost"] - 1.0, 4), places=4
        )
        self.assertEqual(updated["plan_rev_count"], 1)

    def test_dry_run_does_not_write(self) -> None:
        account, position = self._account(f"自动盘-dry-{self._testMethodName}", cost=32.0, stop=30.08)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SAYU_AGENT_TRADING", None)
            results = plan_revision.auto_trail_stops(
                account["name"], market=self._market(36.0),
                now=datetime(2026, 11, 23, 10, 0, tzinfo=TZ),
            )
        self.assertEqual(len(results), 1, results)
        self.assertFalse(results[0]["result"].get("applied"))
        self.assertEqual(ledger.get_position(account["id"], "600887")["plan_stop_price"], 30.08)

    def test_cooldown_blocks_second_trail(self) -> None:
        account, _ = self._account(f"自动盘-cool-{self._testMethodName}", cost=32.0, stop=30.08)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SAYU_AGENT_TRADING", None)
            from papertrader import switches

            switches.set_agent_trading(True)
            try:
                first = plan_revision.auto_trail_stops(
                    account["name"], market=self._market(36.0), dry_run=False,
                    now=datetime(2026, 11, 23, 10, 0, tzinfo=TZ),
                )
                second = plan_revision.auto_trail_stops(
                    account["name"], market=self._market(40.0), dry_run=False,
                    now=datetime(2026, 11, 23, 11, 0, tzinfo=TZ),
                )
            finally:
                switches.set_agent_trading(False)
        self.assertTrue(first[0]["result"]["applied"])
        self.assertEqual(second[0]["result"]["blocked_by"], "cooldown")



class BackfillTests(unittest.TestCase):
    """补记漏跑交易日的止损/止盈。"""

    def _account(self, name: str) -> tuple[dict, dict]:
        from papertrader.plan import validate_plan

        account = ledger.create_account(name, cash=200_000)
        raw = {
            "plan_id": f"bf-{name}",
            "name": "补记测试计划",
            "account": name,
            "macro": {"regime": "中性", "note": "测试用宏观依据八字以上"},
            "risk": {"max_total_exposure_pct": 0.6, "max_single_pct": 0.15,
                     "max_positions": 8, "min_cash_pct": 0.1, "max_daily_trades": 12},
            "entry": {"stop_pct": -0.06, "take_pct": 0.12},
            "universe": [{"code": "600887", "name": "伊利股份", "thesis": "测试"}],
        }
        ledger.save_plan(account["id"], validate_plan(raw))
        ledger.record_fill(
            account_id=account["id"], code="600887", name="伊利股份", side="buy",
            price=30.0, qty=1000, reason="测试",
            snapshot={"plan_stop_price": 28.2, "plan_stop_pct": -0.06,
                      "plan_take_price": 33.6, "plan_thesis": "测试"},
            trade_date="2026-11-19", executed_at=datetime(2026, 11, 19, 10, 0, tzinfo=TZ),
        )
        return account, ledger.get_position(account["id"], "600887")

    def _market(self, bars):
        class _M:
            def kline(self, code: str, klt: int = 101, limit: int = 60):
                return bars
        return _M()

    @staticmethod
    def _bar(day: str, *, open_: float, high: float, low: float, close: float) -> Bar:
        return Bar(date=day, open=open_, close=close, high=high, low=low,
                   volume=1_000_000, amount=close * 1_000_000, pct_chg=0.0, turnover=1.0)

    def test_scan_uses_stop_effective_on_that_day(self) -> None:
        """止损被上调过时，历史扫描必须用当时的止损，不能用当前值。"""
        from papertrader import plan_revision

        account, position = self._account(f"补记盘-前视-{self._testMethodName}")
        account_id = int(account["id"])
        # 先记一笔 trail_stop：止损 28.2 -> 33.6（对应 600887 的真实情形）
        result = {
            "ok": True,
            "revision_type": "trail_stop",
            "old_plan": {"plan_stop_price": 28.2, "plan_take_price": 33.6},
            "new_plan": {"plan_stop_price": 33.6, "plan_take_pct": 0.12,
                         "plan_take_price": 33.6, "plan_stop_pct": 0.12,
                         "plan_thesis": "测试", "plan_updated_at": "2026-11-20T10:00:00+08:00",
                         "plan_rev_count": 1},
        }
        plan_revision.apply_revision(account_id, position, result, note="测试上移止损")
        # 11-19 的 low 29.5 < 33.6（当前值），但 > 28.2（当时值）：不该触发
        bars = [
            self._bar("2026-11-19", open_=30.0, high=30.5, low=29.5, close=30.2),
            self._bar("2026-11-21", open_=34.0, high=34.5, low=33.9, close=34.2),
        ]
        props = backfill.scan(account["name"], ["2026-11-19"], market=self._market(bars))
        self.assertEqual(props, [], f"历史止损是 28.2，29.5 不应触发；实际 {props}")
    def test_missing_days_excludes_today(self) -> None:
        account, _ = self._account(f"补记盘-缺日-{self._testMethodName}")
        days = backfill.missing_days(account["id"])
        today = datetime.now(TZ).date().isoformat()
        self.assertNotIn(today, days)

    def test_scan_detects_stop_breach(self) -> None:
        account, _ = self._account(f"补记盘-止损-{self._testMethodName}")
        bars = [
            self._bar("2026-11-19", open_=30.0, high=30.5, low=29.8, close=30.2),
            self._bar("2026-11-27", open_=29.0, high=29.2, low=27.5, close=27.8),
        ]
        props = backfill.scan(account["name"], ["2026-11-27"], market=self._market(bars))
        self.assertEqual(len(props), 1, props)
        self.assertEqual(props[0]["action"], "sell")
        self.assertEqual(props[0]["trigger"], "stop_price")
        self.assertEqual(props[0]["qty"], 1000)
        # 开盘 29.0 未跳空穿越 28.2，按止损价成交
        self.assertAlmostEqual(props[0]["price"], 28.2, places=3)

    def test_scan_gap_down_uses_open_price(self) -> None:
        account, _ = self._account(f"补记盘-跳空-{self._testMethodName}")
        bars = [
            self._bar("2026-11-19", open_=30.0, high=30.5, low=29.8, close=30.2),
            self._bar("2026-11-27", open_=27.0, high=27.4, low=26.5, close=26.9),
        ]
        props = backfill.scan(account["name"], ["2026-11-27"], market=self._market(bars))
        self.assertEqual(len(props), 1, props)
        # 跳空低开：成交价按开盘 27.0（比止损 28.2 更差）
        self.assertAlmostEqual(props[0]["price"], 27.0, places=3)

    def test_scan_detects_take_hit(self) -> None:
        account, _ = self._account(f"补记盘-止盈-{self._testMethodName}")
        bars = [
            self._bar("2026-11-19", open_=30.0, high=30.5, low=29.8, close=30.2),
            self._bar("2026-11-27", open_=31.0, high=34.0, low=30.9, close=33.8),
        ]
        props = backfill.scan(account["name"], ["2026-11-27"], market=self._market(bars))
        self.assertEqual(len(props), 1, props)
        self.assertEqual(props[0]["trigger"], "take_price")
        self.assertAlmostEqual(props[0]["price"], 33.6, places=3)

    def test_scan_ignores_quiet_day(self) -> None:
        account, _ = self._account(f"补记盘-平静-{self._testMethodName}")
        bars = [
            self._bar("2026-11-19", open_=30.0, high=30.5, low=29.8, close=30.2),
            self._bar("2026-11-27", open_=30.0, high=30.6, low=29.5, close=30.1),
        ]
        props = backfill.scan(account["name"], ["2026-11-27"], market=self._market(bars))
        self.assertEqual(props, [])

    def test_apply_writes_trade_with_backfill_source(self) -> None:
        account, _ = self._account(f"补记盘-落库-{self._testMethodName}")
        bars = [
            self._bar("2026-11-19", open_=30.0, high=30.5, low=29.8, close=30.2),
            self._bar("2026-11-27", open_=29.0, high=29.2, low=27.5, close=27.8),
        ]
        props = backfill.scan(account["name"], ["2026-11-27"], market=self._market(bars))
        results = backfill.apply_backfill(account["name"], props)
        self.assertEqual(len(results), 1, results)
        self.assertTrue(results[0]["applied"], results[0])
        trades = ledger.recent_trades(account["id"], 10)
        self.assertEqual(len(trades), 2)  # 买入 + 补记卖出
        sell = [t for t in trades if t["side"] == "sell"][0]
        self.assertEqual(sell["source"], "backfill")
        self.assertEqual(sell["trade_date"], "2026-11-27")
        self.assertAlmostEqual(sell["price"], 28.2, places=3)
        self.assertIsNone(ledger.get_position(account["id"], "600887"))

    def test_apply_skips_non_sell(self) -> None:
        account, _ = self._account(f"补记盘-跳过-{self._testMethodName}")
        results = backfill.apply_backfill(account["name"], [{"action": "skip", "code": "600887"}])
        self.assertEqual(results, [])



class NotifyTests(unittest.TestCase):
    """通知通道：失败要留痕，视觉通道失效时要有声音兜底。"""

    def setUp(self) -> None:
        from papertrader import notify as notify_mod

        self.notify = notify_mod
        self._orig = dict(os.environ)

    def tearDown(self) -> None:
        os.environ.clear()
        os.environ.update(self._orig)

    def test_disabled_by_env(self) -> None:
        os.environ["SAYU_PAPER_NOTIFY"] = "0"
        self.assertFalse(self.notify.enabled())

    def test_off_mode(self) -> None:
        os.environ["SAYU_PAPER_NOTIFY_MODE"] = "off"
        self.assertFalse(self.notify.enabled())

    def test_log_written_on_failure(self) -> None:
        from pathlib import Path

        log = Path(self.notify.LOG_PATH)
        before = log.stat().st_size if log.exists() else 0
        self.notify._log("unit-test", False, "模拟失败")
        after = log.stat().st_size if log.exists() else 0
        self.assertGreater(after, before)
        self.assertIn("unit-test", log.read_text(encoding="utf-8"))

    def test_clean_strips_macos_noise(self) -> None:
        raw = (
            "Keyboard Layouts: duplicate keyboard layout identifier -17410\n"
            "TISFileInterrogator updateSystemInputSources false\n"
            "Real error here"
        )
        cleaned = self.notify._clean(raw)
        self.assertIn("Real error here", cleaned)
        self.assertNotIn("Keyboard Layouts", cleaned)

    def test_auto_falls_back_to_sound_when_toast_fails(self) -> None:
        """Tk 浮层在上不到屏的环境里 mapped=1 也会返回 True，所以两者都试。"""
        os.environ.pop("SAYU_PAPER_NOTIFY", None)
        os.environ["SAYU_PAPER_NOTIFY_MODE"] = "auto"
        calls = []
        orig_notifier = self.notify._terminal_notifier
        orig_toast = self.notify._toast
        orig_sound = self.notify._sound
        self.notify._terminal_notifier = lambda *a: calls.append("notifier") or False
        self.notify._toast = lambda *a: calls.append("toast") or False
        self.notify._sound = lambda *a: calls.append("sound") or True
        try:
            with mock.patch.object(self.notify.sys, "platform", "darwin"):
                ok = self.notify.send("t", "s", "b")
        finally:
            self.notify._terminal_notifier = orig_notifier
            self.notify._toast = orig_toast
            self.notify._sound = orig_sound
        self.assertTrue(ok)
        self.assertEqual(calls, ["notifier", "toast", "sound"])

    def test_speech_text_cleans_emoji_and_parens(self) -> None:
        text = self.notify._speech_text("🟢 买入 600276 恒瑞医药 100股 @48.38（+0.00）")
        self.assertNotIn("🟢", text)
        self.assertIn("600276", text)
        self.assertIn("恒瑞医药", text)
        self.assertIn("48.38", text)
        self.assertNotIn("（", text)

    def test_speech_text_empty_fallback(self) -> None:
        self.assertTrue(self.notify._speech_text("") or True)
        self.assertEqual(self.notify._speech_text("🟢"), "模拟盘有新的成交")

    def test_notify_fills_includes_name(self) -> None:
        captured = {}
        orig = self.notify.send
        self.notify.send = lambda title, subtitle, body, **kw: captured.update(body=body) or True
        try:
            self.notify.notify_fills(
                [{"side": "buy", "code": "600276", "name": "恒瑞医药", "qty": 100, "price": 48.38}],
                "默认模拟盘",
            )
        finally:
            self.notify.send = orig
        self.assertIn("600276", captured["body"])
        self.assertIn("恒瑞医药", captured["body"])



class MarketFallbackTests(unittest.TestCase):
    """行情回退链：腾讯双域名 + 新浪日 K 兜底（对应上游 25395d32 的重试思路）。"""

    def setUp(self) -> None:
        from papertrader import market as market_mod

        self.market = market_mod
        self.client = market_mod.MarketClient()

    def test_tencent_kline_tries_both_hosts(self) -> None:
        """web.ifzq 失败后要自动切 ifzq，不能直接抛错。"""
        from unittest import mock

        payload = {"data": {"sz000333": {"qfqday": [
            ["2026-12-01", "90.00", "91.00", "92.00", "89.00", "100000"],
            ["2026-12-02", "91.00", "92.00", "93.00", "90.00", "110000"],
        ]}}}
        calls: list[str] = []

        def fake_http(url, encoding="utf-8", timeout=12.0, headers=None):
            calls.append(url)
            if "web.ifzq.gtimg.cn" in url:
                raise OSError("HTTP Error 501")
            return json.dumps(payload)

        with mock.patch.object(self.market, "_http_text", fake_http):
            bars = self.client._tencent_kline("000333", 5)
        self.assertEqual(len(bars), 2)
        self.assertAlmostEqual(bars[-1].close, 92.0, places=3)
        self.assertEqual(len(calls), 2, calls)
        self.assertIn("web.ifzq.gtimg.cn", calls[0])
        self.assertIn("ifzq.gtimg.cn", calls[1])
        self.assertNotIn("web.", calls[1].split("//")[1])

    def test_sina_kline_parses_and_scales_volume(self) -> None:
        """新浪返回 dict 列表、成交量单位是股，要 /100 成手。"""
        from unittest import mock

        rows = [
            {"day": "2026-12-01", "open": "90.0", "high": "92.0", "low": "89.0", "close": "91.0", "volume": "10000000"},
            {"day": "2026-12-02", "open": "91.0", "high": "93.0", "low": "90.0", "close": "92.5", "volume": "12000000"},
        ]

        def fake_http(url, encoding="utf-8", timeout=12.0, headers=None):
            return json.dumps(rows)

        with mock.patch.object(self.market, "_http_text", fake_http):
            bars = self.client._sina_kline("000333", 5)
        self.assertEqual(len(bars), 2)
        self.assertAlmostEqual(bars[-1].close, 92.5, places=3)
        self.assertAlmostEqual(bars[-1].volume, 120000.0, places=1)  # 1200 万股 / 100
        self.assertAlmostEqual(bars[-1].pct_chg, round((92.5 / 91.0 - 1) * 100, 4), places=3)

    def test_kline_falls_back_tencent_then_sina(self) -> None:
        """东财失败 -> 腾讯失败 -> 新浪成功，链式回退必须走到最后一级。"""
        from unittest import mock

        sina_rows = [
            {"day": f"2026-11-{i:02d}", "open": "10.0", "high": "10.5", "low": "9.8",
             "close": str(10.0 + i * 0.1), "volume": "5000000"}
            for i in range(1, 32)
        ]
        order: list[str] = []

        def fake_tencent(code, limit):
            order.append("tencent")
            raise self.market.MarketError("腾讯全挂")

        def fake_sina(code, limit):
            order.append("sina")
            return [
                self.market.Bar(
                    date=r["day"], open=float(r["open"]), close=float(r["close"]),
                    high=float(r["high"]), low=float(r["low"]), volume=float(r["volume"]) / 100.0,
                    amount=0.0, pct_chg=0.0, turnover=0.0,
                )
                for r in sina_rows
            ]

        with mock.patch.object(self.client, "_em_ok", lambda: False), \
             mock.patch.object(self.client, "_tencent_kline", fake_tencent), \
             mock.patch.object(self.client, "_sina_kline", fake_sina):
            bars = self.client.kline("000333", 101, 180)
        self.assertEqual(order, ["tencent", "sina"])
        self.assertEqual(len(bars), 31)

    def test_kline_raises_when_all_sources_fail(self) -> None:
        """三级全挂要抛 MarketError，且错误信息里带上每一级的原因。"""
        from unittest import mock

        def boom(code, limit):
            raise self.market.MarketError(f"挂:{code}")

        with mock.patch.object(self.client, "_em_ok", lambda: False), \
             mock.patch.object(self.client, "_tencent_kline", boom), \
             mock.patch.object(self.client, "_sina_kline", boom):
            with self.assertRaises(self.market.MarketError) as ctx:
                self.client.kline("000333", 101, 180)
        msg = str(ctx.exception)
        self.assertIn("全部源不可达", msg)

    def test_tencent_688_volume_scaled_from_shares(self) -> None:
        """腾讯对 688 返回「股」，要 /100 换成手；主板不动。"""
        from unittest import mock

        def run(code: str, symbol: str, vol: str) -> float:
            payload = {"data": {symbol: {"qfqday": [
                ["2026-12-01", "10.0", "10.5", "10.8", "9.9", vol],
            ]}}}

            def fake_http(url, encoding="utf-8", timeout=12.0, headers=None):
                return json.dumps(payload)

            with mock.patch.object(self.market, "_http_text", fake_http), \
                 mock.patch.object(self.market, "_tencent_symbol", lambda c: symbol):
                bars = self.client._tencent_kline(code, 1)
            return bars[0].volume

        self.assertAlmostEqual(run("688001", "sh688001", "9531204"), 95312.04, places=2)
        self.assertAlmostEqual(run("600519", "sh600519", "57515"), 57515.0, places=2)
        self.assertAlmostEqual(run("000333", "sz000333", "287338"), 287338.0, places=2)

    def test_a_share_volume_scale_by_board(self) -> None:
        """只有 688 开头的科创板按股换算，其余一律手。"""
        self.assertAlmostEqual(self.market._a_share_volume_scale("688001"), 100.0)
        self.assertAlmostEqual(self.market._a_share_volume_scale("1.688001"), 100.0)
        self.assertAlmostEqual(self.market._a_share_volume_scale("600519"), 1.0)
        self.assertAlmostEqual(self.market._a_share_volume_scale("300750"), 1.0)
        self.assertAlmostEqual(self.market._a_share_volume_scale("1.000001"), 1.0)
    def test_sina_kline_empty_raises(self) -> None:
        from unittest import mock

        with mock.patch.object(self.market, "_http_text", lambda *a, **k: "[]"):
            with self.assertRaises(self.market.MarketError):
                self.client._sina_kline("000333", 5)



class PoolTests(unittest.TestCase):
    """三层候选池与每日轮动（数量上限不是目标、达标不足就少进）。"""

    def setUp(self) -> None:
        from papertrader import pool

        self.pool = pool
        self.account = ledger.create_account(f"池测试-{self._testMethodName}", cash=1_000_000)
        self.account_id = int(self.account["id"])
        with ledger.connect() as conn:
            conn.execute("DELETE FROM pool_state WHERE account_id = ?", (self.account_id,))

    @staticmethod
    def _item(code: str, score: float, **kw) -> dict:
        base = {
            "code": code,
            "name": "票" + code,
            "sector": "金融",
            "score": score,
            "price": 10.0,
            "rsi6": 50.0,
            "above_ma20": True,
            "above_ma60": True,
            "pct_20d": 3.0,
        }
        base.update(kw)
        return base

    def test_cap_is_upper_bound_not_target(self) -> None:
        """达标数少于上限时，有几只算几只，不补空位、不降门槛。"""
        scanned = [self._item("600001", 0.30), self._item("600002", 0.28)]
        picked, rejected = self.pool.select_rotation(
            scanned, regime="中性", equity=1_000_000, single_cap_pct=0.10
        )
        self.assertEqual(len(picked), 2)  # 上限 16，但只有 2 只达标
        self.assertEqual(rejected, [])

    def test_never_lowers_threshold_to_fill_cap(self) -> None:
        """只有 1 只达标时，不能为了让轮动层看起来满而降低门槛。"""
        scanned = [self._item("600001", 0.26), self._item("600002", 0.24)]
        picked, rejected = self.pool.select_rotation(
            scanned, regime="中性", equity=1_000_000, single_cap_pct=0.10
        )
        self.assertEqual([p["code"] for p in picked], ["600001"])
        self.assertEqual(rejected[0]["code"], "600002")
        self.assertIn("门槛", rejected[0]["why"])

    def test_bucket_caps_and_floors(self) -> None:
        """三桶上限 8/12/16（合计 36），门槛统一 0.25。"""
        self.assertEqual(self.pool.BUCKET_CAPS["防御类"], 8)
        self.assertEqual(self.pool.BUCKET_CAPS["中性类"], 12)
        self.assertEqual(self.pool.BUCKET_CAPS["进攻类"], 16)
        self.assertEqual(sum(self.pool.BUCKET_CAPS.values()), 36)
        for bucket in ("防御类", "中性类", "进攻类"):
            self.assertEqual(self.pool.BUCKET_FLOORS[bucket], 0.25)

    def test_bucket_assignment_by_sector_and_atr(self) -> None:
        """分桶依据：行业属性 + ATR14。防御行业看 2.5%/3.5% 两档，非防御只看 2.5%。"""
        b = self.pool.bucket_of
        # 防御性行业：三档都有
        self.assertEqual(b({"sector": "金融", "atr_pct": 0.020}), "防御类")
        self.assertEqual(b({"sector": "金融", "atr_pct": 0.030}), "中性类")
        self.assertEqual(b({"sector": "金融", "atr_pct": 0.040}), "进攻类")
        # 非防御性行业：没有防御类
        self.assertEqual(b({"sector": "电子", "atr_pct": 0.020}), "中性类")
        self.assertEqual(b({"sector": "电子", "atr_pct": 0.040}), "进攻类")
        # 边界：恰好 2.5% 归防御类，恰好 3.5% 归中性类
        self.assertEqual(b({"sector": "煤炭", "atr_pct": 0.025}), "防御类")
        self.assertEqual(b({"sector": "煤炭", "atr_pct": 0.035}), "中性类")
        # 行业名先经 canonical_sector 收敛
        self.assertEqual(b({"sector": "银行", "atr_pct": 0.020}), "防御类")
        self.assertEqual(b({"sector": "交通运输", "atr_pct": 0.020}), "防御类")

    def test_atr_missing_falls_back(self) -> None:
        """ATR 缺失按 0 处理：防御行业归防御类，非防御行业归中性类，不会整体落选。"""
        self.assertEqual(self.pool.bucket_of({"sector": "金融"}), "防御类")
        self.assertEqual(self.pool.bucket_of({"sector": "电子"}), "中性类")
        picked, _ = self.pool.select_rotation(
            [self._item("600001", 0.40, sector="金融")],
            regime="中性", equity=1_000_000, single_cap_pct=0.10,
        )
        self.assertEqual(len(picked), 1)
        self.assertEqual(picked[0]["bucket"], "防御类")

    def test_bucket_caps_count_independently(self) -> None:
        """三桶各自封顶、互不挤占：防御类 8 只满了，中性类/进攻类仍可入选。

        注意：同行业上限是全局 2 只，所以每个桶内必须用足够多的不同行业，
        否则测到的是行业上限而不是桶上限。
        """
        scanned = []
        # 12 只防御类：6 个防御性行业 × 2 只（ATR 2%），防御桶上限 8 会截断
        def_sectors = ["金融", "煤炭", "石化", "食品饮料", "医药", "公用事业"]
        for i, sector in enumerate(def_sectors):
            for j in range(2):
                scanned.append(
                    self._item("6000%02d" % (i * 2 + j), 0.40, sector=sector, atr_pct=0.02)
                )
        # 6 只中性类：3 个非防御行业 × 2 只（ATR 2%），上限 12 不截断
        neu_sectors = ["电子", "计算机", "传媒"]
        for i, sector in enumerate(neu_sectors):
            for j in range(2):
                scanned.append(
                    self._item("0020%02d" % (i * 2 + j), 0.40, sector=sector, atr_pct=0.02)
                )
        # 6 只进攻类：3 个非防御行业 × 2 只（ATR 5%），上限 16 不截断
        off_sectors = ["机械设备", "汽车", "电力设备"]
        for i, sector in enumerate(off_sectors):
            for j in range(2):
                scanned.append(
                    self._item("3000%02d" % (i * 2 + j), 0.40, sector=sector, atr_pct=0.05)
                )
        picked, rejected = self.pool.select_rotation(
            scanned, regime="中性", equity=1_000_000, single_cap_pct=0.10
        )
        buckets = {}
        for item in picked:
            buckets[item["bucket"]] = buckets.get(item["bucket"], 0) + 1
        self.assertEqual(buckets["防御类"], 8)   # 被桶上限截断
        self.assertEqual(buckets["中性类"], 6)   # 未达上限，全进
        self.assertEqual(buckets["进攻类"], 6)   # 未达上限，全进
        # 被截断的防御类票，理由是「该桶已达上限」
        capped = [r for r in rejected if r.get("bucket") == "防御类"]
        self.assertTrue(any("上限" in r["why"] for r in capped))

    def test_bucket_total_upper_bound(self) -> None:
        """三桶合计永不超过 36（8+12+16），即使全市场达标票远超。"""
        scanned = []
        sectors = ["金融", "电子", "计算机", "化工", "机械", "传媒", "军工", "汽车"]
        for i in range(300):
            sector = sectors[i % len(sectors)]
            atr = 0.02 if i % 3 == 0 else (0.05 if i % 3 == 1 else 0.03)
            scanned.append(self._item("60%04d" % i, 0.60, sector=sector, atr_pct=atr))
        picked, _ = self.pool.select_rotation(
            scanned, regime="中性", equity=1_000_000, single_cap_pct=0.10
        )
        self.assertLessEqual(len(picked), 36)
        counts = {}
        for item in picked:
            counts[item["bucket"]] = counts.get(item["bucket"], 0) + 1
        for bucket, cap in self.pool.BUCKET_CAPS.items():
            self.assertLessEqual(counts.get(bucket, 0), cap)

    def test_sector_cap_is_global_across_buckets(self) -> None:
        """同行业上限跨桶共享：金融最多 2 只，按分数高的优先，不会每桶各占 2 只。

        这里特意让「中性类/进攻类的金融票」分数更高：全局计数下它们先占名额，
        于是防御类的金融票反而被挤出——证明计数是全局的，不是每桶一份。
        """
        scanned = [
            self._item("600003", 0.60, sector="金融", atr_pct=0.03),  # 中性类
            self._item("600004", 0.55, sector="金融", atr_pct=0.05),  # 进攻类
            self._item("600001", 0.50, sector="金融", atr_pct=0.02),  # 防御类
            self._item("600002", 0.49, sector="金融", atr_pct=0.02),  # 防御类
            self._item("600005", 0.30, sector="电子", atr_pct=0.05),  # 进攻类，别的行业
        ]
        picked, rejected = self.pool.select_rotation(
            scanned, regime="中性", equity=1_000_000, single_cap_pct=0.10
        )
        codes = {p["code"] for p in picked}
        # 金融只进 2 只，且是分数最高的那 2 只（跨桶共享名额）
        self.assertEqual(len([c for c in codes if c.startswith("60000") and c != "600005"]), 2)
        self.assertIn("600003", codes)
        self.assertIn("600004", codes)
        self.assertNotIn("600001", codes)
        self.assertNotIn("600002", codes)
        # 别的行业不受影响
        self.assertIn("600005", codes)
        reasons = {r["code"]: r["why"] for r in rejected}
        self.assertIn("行业", reasons["600001"])
        self.assertIn("行业", reasons["600002"])
        # 关键：金融的 2 个名额里，来自不同桶 —— 不是「每桶 2 只」
        bucket_by_code = {p["code"]: p["bucket"] for p in picked}
        self.assertEqual(bucket_by_code["600003"], "中性类")
        self.assertEqual(bucket_by_code["600004"], "进攻类")

    def test_sector_cap_limits_same_industry(self) -> None:
        """同一行业最多 2 只，第 3 只被挡。"""
        scanned = [
            self._item("600001", 0.40, sector="金融"),
            self._item("600002", 0.39, sector="金融"),
            self._item("600003", 0.38, sector="金融"),
        ]
        picked, rejected = self.pool.select_rotation(
            scanned, regime="中性", equity=1_000_000, single_cap_pct=0.10
        )
        self.assertEqual(len(picked), 2)
        self.assertIn("行业", rejected[0]["why"])

    def test_plan_max_per_sector_two_allows_two(self) -> None:
        """计划 max_per_sector=2 时，同一行业可进 2 只（engine/proposal 用的就是这个值）。"""
        plan = {
            "risk": {"max_total_exposure_pct": 0.6, "max_single_pct": 0.10,
                     "max_positions": 10, "min_cash_pct": 0.1},
            "entry": {"stop_pct": -0.06, "take_pct": 0.12, "max_per_sector": 2},
        }
        self.assertEqual(int(plan["entry"]["max_per_sector"]), 2)
        # 保持 pool 层同行业上限为 2，两者一致
        self.assertEqual(self.pool.MAX_PER_SECTOR, 2)
    def test_unaffordable_rejected(self) -> None:
        """一手金额超过单票上限的票不进轮动层（茅台永不入选）。"""
        scanned = [self._item("600519", 0.45, price=1524.0)]
        picked, rejected = self.pool.select_rotation(
            scanned, regime="中性", equity=999_000, single_cap_pct=0.10
        )
        self.assertEqual(picked, [])
        self.assertIn("一手", rejected[0]["why"])

    def test_unknown_sector_rejected(self) -> None:
        """没有行业映射的票不进轮动层，否则同行业上限会失效。"""
        scanned = [self._item("600001", 0.50, sector="")]
        picked, rejected = self.pool.select_rotation(
            scanned, regime="中性", equity=1_000_000, single_cap_pct=0.10
        )
        self.assertEqual(picked, [])
        self.assertIn("行业未知", rejected[0]["why"])

    def test_hard_exit_on_broken_trend(self) -> None:
        """跌破 MA60 且 20 日 <= -15% 立即出池。"""
        scanned = [self._item("600001", 0.55, above_ma60=False, pct_20d=-18.0)]
        picked, rejected = self.pool.select_rotation(
            scanned, regime="中性", equity=1_000_000, single_cap_pct=0.10
        )
        self.assertEqual(picked, [])
        self.assertIn("硬出池", rejected[0]["why"])

    def test_defensive_only_picks_defensive_sectors(self) -> None:
        """防御档只从防御性行业选。"""
        scanned = [
            self._item("300001", 0.60, sector="电子"),
            self._item("600001", 0.35, sector="煤炭"),
        ]
        picked, rejected = self.pool.select_rotation(
            scanned, regime="防御", equity=1_000_000, single_cap_pct=0.10
        )
        self.assertEqual([p["code"] for p in picked], ["600001"])
        self.assertIn("防御档", rejected[0]["why"])

    def test_expiry_resets_entered_on(self) -> None:
        """进池满 20 个交易日就重新竞标（entered_on 刷新）。"""
        keep = {"600001": {"entered_on": "2026-01-05", "name": "老票"}}
        scanned = [self._item("600001", 0.40)]
        picked, _ = self.pool.select_rotation(
            scanned, regime="中性", equity=1_000_000, single_cap_pct=0.10,
            keep=keep, day=date(2026, 12, 11),
        )
        self.assertEqual(picked[0]["entered_on"], "2026-12-11")
        self.assertGreater(picked[0]["expires_on"], "2026-12-11")

    def test_rotation_persists_and_expires(self) -> None:
        """落库的轮动层能被 effective_universe 读出；过期行自动失效。"""
        plan = {"core_universe": [{"code": "600276", "name": "恒瑞医药", "sector": "医药"}]}
        self.pool.save_rotation(
            self.account_id,
            [{"code": "600930", "name": "华电新能", "sector": "公用事业", "score": 0.45,
              "entered_on": date.today().isoformat(), "expires_on": "2099-01-01"}],
            day=date.today(),
        )
        codes = {c["code"] for c in self.pool.effective_universe(self.account_id, plan, positions=[])}
        self.assertIn("600930", codes)
        self.assertIn("600276", codes)
        with ledger.tx() as conn:
            conn.execute(
                "UPDATE pool_state SET entered_on = ? WHERE account_id = ? AND code = ?",
                ("2025-01-01", self.account_id, "600930"),
            )
        codes2 = {c["code"] for c in self.pool.effective_universe(self.account_id, plan, positions=[])}
        self.assertNotIn("600930", codes2)

    def test_holdings_layer_survives_rotation(self) -> None:
        """持仓即使不在核心层，也必须留在候选集里（否则无法止损）。"""
        plan = {"core_universe": [{"code": "600276", "name": "恒瑞医药", "sector": "医药"}]}
        positions = [{"code": "601668", "name": "中国建筑", "qty": 100}]
        codes = {c["code"] for c in self.pool.effective_universe(self.account_id, plan, positions=positions)}
        self.assertIn("601668", codes)

    def test_core_layer_falls_back_to_universe(self) -> None:
        """计划没有 core_universe 时用 universe 兜底（向后兼容）。"""
        plan = {"universe": [{"code": "600036", "name": "招商银行", "sector": "银行"}]}
        core = self.pool.core_layer(plan)
        self.assertEqual(len(core), 1)
        self.assertEqual(core[0]["sector"], "金融")  # 银行 -> 金融


if __name__ == "__main__":
    unittest.main()

