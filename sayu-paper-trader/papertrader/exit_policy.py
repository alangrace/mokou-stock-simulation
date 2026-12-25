"""逐票入场计划 + 退出/落袋策略：对齐上游 SayuStock。

对应上游（e513b64d「强化多因子盘入场计划约束」、975ae0a5「优化决策流程」）：

* 买入时止盈/止损**逐票决定**：上游由决策代理结合宏观档位、波动率、技术面写
  ``plan_take_price`` / ``plan_stop_pct``；这里用同一套输入做规则化替身，结果写进
  snapshot，仍受 ``plan.validate_buy`` 的硬闸约束。
* 卖出不是死板的 ``price >= take_price``：除了按原计划触发，还允许
  「未触计划但因…覆盖」——接近目标位（默认 99.5%）且宏观/技术证据成立时提前落袋，
  以及策略层的 +30% 卖一半 / +50% 全平 / 强卖信号 / 模式硬止损底线 / 总回撤熔断。
* 计划可在持有期间修订（``plan_revision.py``）：trail_stop / macro_tighten /
  take_adjust，所以实际生效的止盈目标会随档位变化。

所有阈值集中在 ``plan["exit"]``，由计划文件给出，代码里的 DEFAULT_EXIT 只做兜底。
"""

from __future__ import annotations

from typing import Any

from . import plan as plan_mod
from . import rules

MACRO_REGIMES = ("进攻", "中性", "防御")

DEFAULT_EXIT: dict[str, Any] = {
    # 各档位的逐票基准（上游 LLM 在防御档给 ~+6%、中性 ~+10% 的目标）
    "macro_stop_pct": {"进攻": -0.08, "中性": -0.06, "防御": -0.05},
    "macro_take_pct": {"进攻": 0.12, "中性": 0.10, "防御": 0.06},
    # 波动率调节（上游五维评分里的「波动率 ±10%」 + 逐票 ATR 参考）
    "atr_neutral": 0.03,
    "atr_stop_scale": 0.50,
    "atr_take_scale": 1.00,
    "score_take_tilt": 0.02,
    "min_stop_pct": -0.12,
    "max_stop_pct": -0.03,
    "min_take_pct": 0.04,
    "max_take_pct": 0.20,
    # 退出层
    "near_take_ratio": 0.995,          # 达目标 99.5% 即可落袋
    "near_take_pos20": 0.90,           # 日线区间高位分位
    "near_take_rsi6": 75.0,
    "take_full_pct": 0.50,             # 策略层：浮盈 ≥50% 全平
    "take_half_pct": 0.30,             # 策略层：浮盈 ≥30% 卖一半
    "strong_sell_score": -0.30,        # 对应上游 MODE_THRESHOLDS.balanced.strong_sell
    "score_exit": -0.45,
    "mode_stop_pct": {"conservative": -0.05, "balanced": -0.08, "aggressive": -0.12},
    "max_drawdown_pct": -0.20,
}

MODE_STOPS = DEFAULT_EXIT["mode_stop_pct"]


def exit_config(plan: dict) -> dict[str, Any]:
    """合并计划 exit 段与默认阈值（字典型键逐键合并，允许计划只覆盖一档）。"""
    cfg = dict(DEFAULT_EXIT)
    for key, value in (plan.get("exit") or {}).items():
        if isinstance(value, dict) and isinstance(cfg.get(key), dict):
            cfg[key] = {**cfg[key], **value}
        else:
            cfg[key] = value
    return cfg


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def target_take_pct(plan: dict, macro_regime: str | None) -> float:
    cfg = exit_config(plan)
    raw = (cfg["macro_take_pct"] or {}).get(macro_regime or "")
    fallback = cfg["macro_take_pct"].get("中性", plan["entry"]["take_pct"])
    return float(raw if raw is not None else fallback)


def target_stop_pct(plan: dict, macro_regime: str | None) -> float:
    cfg = exit_config(plan)
    raw = (cfg["macro_stop_pct"] or {}).get(macro_regime or "")
    fallback = cfg["macro_stop_pct"].get("中性", plan["entry"]["stop_pct"])
    return float(raw if raw is not None else fallback)


def plan_for_entry(
    plan: dict,
    candidate: dict,
    ind: dict,
    quote: dict,
    macro_regime: str | None,
    score: float = 0.0,
    mode: str = "balanced",
) -> tuple[float, float, list[str]]:
    """逐票生成 (stop_pct, take_pct, 依据)。

    基准取本轮宏观档位，再按 ATR（波动率）、技术评分微调并夹紧；
    计划里显式声明且与 entry 默认值不同的逐票 stop_pct/take_pct 作为覆盖。
    """
    cfg = exit_config(plan)
    entry = plan["entry"]
    regime = macro_regime if macro_regime in MACRO_REGIMES else plan["macro"]["regime"]
    stop = target_stop_pct(plan, regime)
    take = target_take_pct(plan, regime)
    notes = [f"宏观:{regime} 基准止损 {stop:.1%} / 止盈 {take:.1%}"]

    atr = _num(ind.get("atr_pct"))
    neutral = float(cfg["atr_neutral"])
    if atr is not None and atr > 0:
        delta = atr - neutral
        if abs(delta) > 0.005:
            stop -= abs(delta) * float(cfg["atr_stop_scale"])   # 高波动放宽止损
            take += delta * float(cfg["atr_take_scale"])          # 高波动也抬高目标
            notes.append(f"ATR={atr:.1%} 波动调节（基准 {neutral:.1%}）")
    if score:
        take += float(cfg["score_take_tilt"]) * float(score)
        notes.append(f"评分 {score:+.2f} 目标微调")

    stop = _clamp(stop, float(cfg["min_stop_pct"]), float(cfg["max_stop_pct"]))
    take = _clamp(take, float(cfg["min_take_pct"]), float(cfg["max_take_pct"]))
    mode_stop = MODE_STOPS.get(mode, MODE_STOPS["balanced"])
    # 模式默认止损是「不得更松」的硬底线（上游 Phase 1.6）
    stop = max(stop, mode_stop)

    ov_stop = _num(candidate.get("stop_pct"))
    ov_take = _num(candidate.get("take_pct"))
    if ov_stop is not None and abs(ov_stop - float(entry["stop_pct"])) > 1e-6:
        stop = float(plan_mod.normalize_stop_pct(ov_stop) or stop)
        notes.append(f"计划逐票覆盖止损 {stop:.1%}")
    if ov_take is not None and abs(ov_take - float(entry["take_pct"])) > 1e-6:
        take = float(plan_mod.normalize_take_pct(ov_take) or take)
        notes.append(f"计划逐票覆盖止盈 {take:.1%}")
    return round(stop, 4), round(take, 4), notes


def near_take_evidence(
    ind: dict | None,
    quote: dict | None,
    score: float,
    macro_regime: str | None,
    plan: dict,
) -> list[str]:
    """上游「未触计划但因…覆盖」的证据清单（宏观 + 技术，缺一不可）。"""
    cfg = exit_config(plan)
    macro_notes: list[str] = []
    if macro_regime == "防御":
        macro_notes.append(f"宏观:防御（risk_off 环境，目标 {target_take_pct(plan, macro_regime):.1%}）")
    elif macro_regime == "中性":
        macro_notes.append(f"宏观:中性（目标 {target_take_pct(plan, macro_regime):.1%}）")
    tech: list[str] = []
    ind = ind or {}
    quote = quote or {}
    pos20 = _num(ind.get("pos_20d"))
    if pos20 is not None and pos20 >= float(cfg["near_take_pos20"]):
        tech.append(f"日线 20 日区间分位 {pos20:.3f} 高位")
    rsi6 = _num(ind.get("rsi6"))
    if rsi6 is not None and rsi6 >= float(cfg["near_take_rsi6"]):
        tech.append(f"RSI6={rsi6:.0f} 超买")
    if ind.get("macd_death_cross_3d"):
        tech.append("MACD 3 日内死叉")
    if score <= 0:
        tech.append(f"技术评分 {score:+.2f} 转弱")
    chg = _num(quote.get("change_pct"))
    if chg is not None and chg <= -1.0:
        tech.append(f"当日回落 {chg:+.2f}%")
    if not macro_notes or not tech:
        return []
    return macro_notes + tech


def hard_stop_pct(plan: dict, mode: str) -> float:
    cfg = exit_config(plan)
    return float((cfg["mode_stop_pct"] or {}).get(mode, MODE_STOPS["balanced"]))


def half_qty(qty: int) -> int:
    """策略层「卖一半」：整手向下取整。"""
    return rules.round_lot(int(qty) // 2)
