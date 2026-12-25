"""对齐上游 SayuStock 退出/逐票计划机制的回归测试。

覆盖：
- 逐票止盈/止损随宏观档位、ATR、评分变化（不再是死板的 -6% / +12%）
- 达目标 99.5% + 宏观/技术证据的「未触计划但覆盖」落袋
- 策略层 +30% 卖一半 / +50% 全平 / 强卖 / 模式硬止损 / 总回撤熔断
- tick 内自动 macro_tighten 下调止盈（过冷却/台阶硬闸后写库）
"""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date, datetime, timedelta

os.environ.setdefault("SAYU_PAPER_DB", os.path.join(tempfile.mkdtemp(prefix="sayu-exit-test-"), "test.db"))

from papertrader import exit_policy, ledger, plan_revision, planner  # noqa: E402
from papertrader.config import TZ  # noqa: E402
from papertrader.plan import validate_buy, validate_plan  # noqa: E402


def make_plan() -> dict:
    return validate_plan({
        "plan_id": f"exit-align-{id(object())}",
        "name": "退出对齐测试计划",
        "account": "退出对齐测试盘",
        "macro": {"regime": "防御", "note": "测试用宏观依据八字以上"},
        "risk": {"max_total_exposure_pct": 0.8, "max_single_pct": 0.15,
                 "max_positions": 10, "min_cash_pct": 0.1},
        "entry": {"stop_pct": -0.06, "take_pct": 0.10, "min_score": 0.2},
        "universe": [{"code": "600519", "name": "贵州茅台", "thesis": "测试"}],
    })


def ind(*, atr: float = 0.03, pos20: float = 0.5, rsi6: float = 50.0,
        above: bool = True, death: bool = False) -> dict:
    return {
        "close": 100.0, "ma20": 99.0, "ma60": 98.0, "above_ma20": above,
        "ma_bull": True, "ma_bear": False, "dif": 0.1, "dea": 0.05,
        "macd_death_cross_3d": death, "macd_golden_cross_3d": False,
        "rsi6": rsi6, "atr_pct": atr, "pos_20d": pos20, "pct_20d": 3.0,
        "vol_ratio": 1.5,
    }


def position(*, avg: float = 100.0, take: float = 106.0, stop: float = 95.0,
             qty: int = 1000) -> dict:
    return {
        "code": "600519", "name": "贵州茅台", "qty": qty, "avg_cost": avg,
        "plan_stop_price": stop, "plan_stop_pct": stop / avg - 1.0,
        "plan_take_price": take, "plan_thesis": "测试",
        "plan_updated_at": None, "plan_rev_count": 0,
    }


def signal(pos: dict, price: float, score: float = 0.2, **kw) -> dict:
    return planner.exit_signal(
        position=pos, quote={"price": price, "change_pct": kw.pop("change_pct", 0.0)},
        score=score, today=date(2026, 12, 25), buys_today=[], plan=kw.pop("plan", make_plan()),
        ind=kw.pop("ind", ind()), macro_regime=kw.pop("macro_regime", "防御"), **kw,
    )


class PerStockPlanTests(unittest.TestCase):
    def test_targets_follow_regime(self) -> None:
        plan = make_plan()
        flat = ind()
        takes = {
            r: exit_policy.plan_for_entry(plan, {}, flat, {"price": 100.0, "change_pct": 0}, r, 0.0)[1]
            for r in ("进攻", "中性", "防御")
        }
        self.assertEqual(takes["防御"], 0.06)
        self.assertEqual(takes["中性"], 0.10)
        self.assertEqual(takes["进攻"], 0.12)
        self.assertLess(takes["防御"], takes["中性"])
        self.assertLess(takes["中性"], takes["进攻"])

    def test_atr_and_score_tilt(self) -> None:
        plan = make_plan()
        base = exit_policy.plan_for_entry(plan, {}, ind(), {"price": 100.0}, "中性", 0.0)
        volatile = exit_policy.plan_for_entry(plan, {}, ind(atr=0.06), {"price": 100.0}, "中性", 0.4)
        self.assertGreater(volatile[1], base[1])          # 高波动抬高目标
        self.assertLessEqual(volatile[0], base[0])        # 高波动放宽止损
        self.assertTrue(any("ATR" in n for n in volatile[2]))

    def test_snapshot_writes_dynamic_plan(self) -> None:
        plan = make_plan()
        snap = planner.snapshot_for_buy(
            plan, {"code": "600519", "name": "贵州茅台", "thesis": "测试"},
            ind(), {"price": 100.0, "change_pct": 0.5}, 1000, 0.35, macro_regime="防御",
        )
        # 防御档基准 6% + 评分 0.35 的微调 0.7pp = 6.7%
        self.assertEqual(snap["plan_take_pct"], 0.067)
        self.assertAlmostEqual(snap["plan_take_price"], 106.7, places=2)
        self.assertEqual(validate_buy(plan, snap), "")
        self.assertTrue(snap["plan_notes"])

    def test_explicit_per_stock_override_wins(self) -> None:
        plan = make_plan()
        stop, take, notes = exit_policy.plan_for_entry(
            plan, {"stop_pct": -0.04, "take_pct": 0.08}, ind(), {"price": 100.0}, "防御", 0.0,
        )
        self.assertEqual(take, 0.08)
        self.assertEqual(stop, -0.04)
        self.assertTrue(any("覆盖" in n for n in notes))


class ExitSignalTests(unittest.TestCase):
    def test_original_take_price_still_fires(self) -> None:
        sig = signal(position(), 106.1)
        self.assertEqual(sig["trigger"], "take_price")
        self.assertEqual(sig["qty"], 1000)

    def test_near_take_locks_profit_with_evidence(self) -> None:
        # 106.00 * 0.995 = 105.47；成交 105.5 达目标 99.5%
        sig = signal(position(), 105.5, score=0.05,
                     ind=ind(pos20=0.944, death=True), macro_regime="防御")
        self.assertEqual(sig["action"], "sell")
        self.assertEqual(sig["trigger"], "take_near")
        self.assertIn("达目标99.5%", sig["reason"])
        self.assertIn("宏观:防御", sig["reason"])

    def test_near_take_needs_evidence(self) -> None:
        sig = signal(position(), 105.5, score=0.4, ind=ind(), macro_regime="进攻")
        self.assertEqual(sig["action"], "hold")

    def test_below_tolerance_holds(self) -> None:
        sig = signal(position(), 105.4, score=0.05, ind=ind(pos20=0.944), macro_regime="防御")
        self.assertEqual(sig["action"], "hold")

    def test_strategy_take_half_and_full(self) -> None:
        half = signal(position(), 135.0)
        self.assertEqual(half["trigger"], "strategy_take_half")
        self.assertEqual(half["qty"], 500)
        full = signal(position(), 160.0)
        self.assertEqual(full["trigger"], "strategy_take_full")
        self.assertEqual(full["qty"], 1000)

    def test_mode_hard_stop_floor(self) -> None:
        # 计划止损故意放宽到 -12%（宽于 balanced -8%），模式硬底线应接管
        pos = position(stop=88.0)
        sig = signal(pos, 91.0)
        self.assertEqual(sig["trigger"], "mode_stop_loss")

    def test_drawdown_breaker(self) -> None:
        sig = signal(position(), 100.0, total_pnl_pct=-0.25)
        self.assertEqual(sig["trigger"], "drawdown_breaker")

    def test_strong_sell(self) -> None:
        sig = signal(position(), 100.0, score=-0.35)
        self.assertEqual(sig["trigger"], "strong_sell")

    def test_stop_price_first(self) -> None:
        sig = signal(position(), 94.5, score=-0.9)
        self.assertEqual(sig["trigger"], "stop_price")

    def test_t_plus_1_still_blocks(self) -> None:
        sig = planner.exit_signal(
            position=position(), quote={"price": 92.0}, score=-0.9,
            today=date(2026, 12, 25), buys_today=[("600519", 1000)], plan=make_plan(),
        )
        self.assertEqual(sig["blocked_by"], "t_plus_1")


class AutoRevisionTests(unittest.TestCase):
    def test_macro_tighten_lowers_take(self) -> None:
        plan = make_plan()
        account = ledger.create_account(f"自动修订盘-{self._testMethodName}", cash=1_000_000)
        ledger.save_plan(int(account["id"]), plan)
        ledger.record_fill(
            account_id=int(account["id"]), code="600519", name="贵州茅台", side="buy",
            price=100.0, qty=1000, reason="测试建仓",
            snapshot={"plan_stop_price": 95.0, "plan_stop_pct": -0.05,
                      "plan_take_price": 112.0, "plan_thesis": "测试"},
            executed_at=datetime(2026, 12, 1, 10, 0, tzinfo=TZ), trade_date="2026-12-01",
        )
        now = datetime(2026, 12, 25, 10, 0, tzinfo=TZ)
        revs = plan_revision.auto_revisions(
            account_id=int(account["id"]), plan=plan,
            quotes={"600519": {"price": 101.0, "change_pct": 0.5}},
            indicators={"600519": ind()}, macro_regime="防御",
            mode="balanced", now=now,
        )
        self.assertEqual(len(revs), 1, revs)
        self.assertEqual(revs[0]["revision_type"], "macro_tighten")
        pos = ledger.get_position(int(account["id"]), "600519")
        self.assertAlmostEqual(
            float(pos["plan_take_price"]) / float(pos["avg_cost"]) - 1.0, 0.06, places=3,
        )
        self.assertEqual(int(pos["plan_rev_count"]), 1)

    def test_cooldown_blocks_second_revision(self) -> None:
        plan = make_plan()
        pos = dict(position(take=112.0),
                   plan_updated_at=(datetime(2026, 12, 25, 10, 0, tzinfo=TZ) - timedelta(hours=1)).isoformat())
        payload = plan_revision._revision_payload(pos, plan, 101.0, ind(), 0.2, "防御", "balanced")
        self.assertIsNotNone(payload)
        result = plan_revision.evaluate(
            pos, plan, payload, 101.0, datetime(2026, 12, 25, 10, 0, tzinfo=TZ),
        )
        self.assertEqual(result["blocked_by"], "cooldown")


if __name__ == "__main__":
    unittest.main()
