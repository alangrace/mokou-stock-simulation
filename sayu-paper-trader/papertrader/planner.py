"""规则化"决策代理"：把计划 + 行情 + 指标变成可审计的 buy/sell/hold 意图。

它替代 SayuStock 里的 LLM 决策层，但输出契约与落库字段保持一致：
- score ∈ [-1, 1]
- reason 里写清 宏观 / 技术 / 计划 / 风控
- buy 的 snapshot 带 plan_stop_* / plan_take_* / macro_regime / macro_note
- 非交易时段只产生 ``blocked_by=market_closed`` 的挂起决策，不成交
"""

from __future__ import annotations

from datetime import date
from typing import Any

from . import exit_policy, rules
from .calendar import SessionState


def pnl_pct(price: float, avg_cost: float) -> float:
    return (price - avg_cost) / avg_cost if avg_cost > 0 else 0.0


def score_candidate(ind: dict, quote: dict, candidate: dict) -> tuple[float, list[str]]:
    """技术面评分（-1 ~ +1），只用于计划内排序与阈值过滤。"""
    score = 0.0
    reasons: list[str] = []
    close = float(ind.get("close") or 0)
    ma20 = ind.get("ma20")
    ma60 = ind.get("ma60")

    if ind.get("above_ma20"):
        score += 0.08
        reasons.append("站上 MA20")
    else:
        score -= 0.06
        reasons.append("跌破 MA20")
    if ind.get("ma_bull"):
        score += 0.10
        reasons.append("均线多头排列")
    elif ind.get("ma_bear"):
        score -= 0.10
        reasons.append("均线空头排列")
    if ma20 and ma60:
        if ma20 > ma60:
            score += 0.06
            reasons.append("MA20>MA60 中期向上")
        else:
            score -= 0.04
            reasons.append("MA20<MA60 中期偏弱")

    if ind.get("macd_golden_cross_3d"):
        score += 0.08
        reasons.append("MACD 3 日内金叉")
    if ind.get("macd_death_cross_3d"):
        score -= 0.08
        reasons.append("MACD 3 日内死叉")
    if float(ind.get("dif") or 0) > float(ind.get("dea") or 0):
        score += 0.05
        reasons.append("DIF>DEA")
    else:
        score -= 0.05
        reasons.append("DIF<DEA")

    rsi6 = ind.get("rsi6")
    if isinstance(rsi6, (int, float)):
        if 40 <= rsi6 <= 65:
            score += 0.04
            reasons.append(f"RSI6={rsi6:.0f} 健康")
        elif rsi6 > 75:
            score -= 0.10
            reasons.append(f"RSI6={rsi6:.0f} 超买")
        elif rsi6 < 30:
            score += 0.04
            reasons.append(f"RSI6={rsi6:.0f} 超卖")

    vr = ind.get("vol_ratio")
    if isinstance(vr, (int, float)):
        if 1.2 <= vr <= 2.5:
            score += 0.05
            reasons.append(f"量比={vr:.2f} 温和放量")
        elif vr > 3.0:
            score -= 0.02
            reasons.append(f"量比={vr:.2f} 过热")

    pct20 = ind.get("pct_20d")
    if isinstance(pct20, (int, float)):
        if 0 <= pct20 <= 12:
            score += 0.05
            reasons.append(f"20 日涨幅 {pct20:+.1f}% 温和")
        elif pct20 > 25:
            score -= 0.06
            reasons.append(f"20 日涨幅 {pct20:+.1f}% 已高")

    pos20 = ind.get("pos_20d")
    if isinstance(pos20, (int, float)):
        if pos20 > 0.90:
            score -= 0.05
            reasons.append("处于 20 日区间顶部")
        elif 0.25 <= pos20 <= 0.80:
            score += 0.03
            reasons.append("处于 20 日区间中部")

    atr = ind.get("atr_pct")
    if isinstance(atr, (int, float)) and atr > 0.05:
        score -= 0.05
        reasons.append(f"ATR={atr:.1%} 高波动降权")

    change_pct = float(quote.get("change_pct") or 0)
    if change_pct > 5:
        score -= 0.03
        reasons.append(f"当日已涨 {change_pct:.1f}%")

    return max(-1.0, min(1.0, round(score, 4))), reasons


def entry_blockers(
    plan: dict,
    candidate: dict,
    ind: dict,
    quote: dict,
    held: bool,
) -> list[str]:
    blockers: list[str] = []
    price = float(quote.get("price") or 0)
    if price <= 0:
        blockers.append("无有效报价")
    if held:
        blockers.append("已持仓（本轮不重复开仓）")
    limit_reason = rules.check_price_limit(
        "buy", candidate["code"], candidate.get("name", ""), price,
        float(quote.get("prev_close") or 0), quote.get("change_pct"),
    )
    if limit_reason:
        blockers.append(limit_reason)
    entry = plan["entry"]
    if entry.get("require_above_ma20", True) and not ind.get("above_ma20"):
        blockers.append("未站上 MA20（计划要求趋势确认）")
    rsi6 = ind.get("rsi6")
    if isinstance(rsi6, (int, float)):
        if rsi6 > float(entry.get("max_rsi6", 72)):
            blockers.append(f"RSI6={rsi6:.0f} 高于计划上限 {entry['max_rsi6']:.0f}")
        if rsi6 < float(entry.get("min_rsi6", 25)):
            blockers.append(f"RSI6={rsi6:.0f} 低于计划下限 {entry['min_rsi6']:.0f}")
    chg = abs(float(quote.get("change_pct") or 0))
    if chg > float(entry.get("max_change_pct", 7)):
        blockers.append(f"当日振幅 {chg:.1f}% 超过计划上限 {entry['max_change_pct']:.1f}%")
    return blockers


def exit_signal(
    *,
    position: dict,
    quote: dict,
    score: float,
    today: date,
    buys_today: list[tuple[str, int]],
    plan: dict,
    ind: dict | None = None,
    macro_regime: str | None = None,
    mode: str = "balanced",
    total_pnl_pct: float | None = None,
) -> dict:
    """返回 {action, reason, trigger, blocked_by, qty?}。action 为 sell / hold。

    对齐上游 Phase 1.6 / strategy.decide_action：风控优先（止损 → 模式硬底线 →
    回撤熔断 → 策略层止盈 → 计划止盈/近目标落袋 → 强卖/评分退出）。
    ``qty`` 存在时表示**部分卖出**（上游 +30% 卖一半）。
    """
    cfg = exit_policy.exit_config(plan)
    code = position["code"]
    price = float(quote.get("price") or 0)
    avg = float(position["avg_cost"])
    change = pnl_pct(price, avg) if price > 0 else 0.0
    locked = rules.locked_qty_today(buys_today, code)
    stop_price = position.get("plan_stop_price")
    stop_pct = position.get("plan_stop_pct")
    take_price = position.get("plan_take_price")
    qty_all = int(position.get("qty") or 0)

    def sell(reason: str, trigger: str, qty: int | None = None) -> dict:
        return {
            "action": "sell", "reason": reason, "trigger": trigger,
            "blocked_by": "", "qty": qty if qty is not None else qty_all,
        }

    if price <= 0:
        return {"action": "hold", "reason": "无有效报价，暂不动作", "trigger": "", "blocked_by": "no_quote"}
    if locked > 0:
        return {
            "action": "hold",
            "reason": f"A 股 T+1：今日买入 {locked} 股锁定，今日不可卖",
            "trigger": "",
            "blocked_by": "t_plus_1",
        }
    if stop_price and price <= float(stop_price):
        return sell(f"触发计划止损价 {float(stop_price):.2f}（现价 {price:.2f}，浮亏 {change:.2%}）", "stop_price")
    if stop_pct is not None and change <= float(stop_pct):
        return sell(f"触发计划止损幅度 {float(stop_pct):.2%}（现浮亏 {change:.2%}）", "stop_pct")

    # 模式默认止损：不得更松的硬底线（上游 Phase 1.6 / MODE_RULES.stop_loss）
    mode_stop = exit_policy.hard_stop_pct(plan, mode)
    if change <= mode_stop:
        return sell(
            f"未触计划但因模式硬止损覆盖：浮亏 {change:.2%} ≤ {mode} {mode_stop:.0%}"
            f"（原计划止损 {float(stop_pct or 0):.2%}）",
            "mode_stop_loss",
        )
    # 总回撤熔断（上游 decide_action 风控优先于一切）
    if total_pnl_pct is not None and total_pnl_pct <= float(cfg["max_drawdown_pct"]):
        return sell(
            f"未触计划但因总回撤熔断覆盖：累计 {total_pnl_pct:.2%} ≤ {float(cfg['max_drawdown_pct']):.0%}",
            "drawdown_breaker",
        )
    # 策略层强制止盈：+50% 全平 / +30% 卖一半
    if change >= float(cfg["take_full_pct"]):
        return sell(f"💰 策略止盈全平（浮盈 {change:.1%} ≥ {float(cfg['take_full_pct']):.0%}）", "strategy_take_full")
    if change >= float(cfg["take_half_pct"]) and exit_policy.half_qty(qty_all) >= 100:
        return sell(
            f"💰 策略止盈一半（浮盈 {change:.1%} ≥ {float(cfg['take_half_pct']):.0%}）",
            "strategy_take_half", exit_policy.half_qty(qty_all),
        )

    # 计划止盈：达目标 99.5% 且有宏观+技术证据即可提前落袋（上游「未触计划但因…覆盖」）
    evidence = exit_policy.near_take_evidence(ind, quote, score, macro_regime, plan)
    near_ratio = float(cfg["near_take_ratio"])
    if take_price:
        tp = float(take_price)
        if price >= tp:
            return sell(f"触发原止盈 {tp:.2f}（成交 {price:.2f}，浮盈 {change:.2%}）", "take_price")
        if 0 < near_ratio <= 1 and price >= tp * near_ratio and evidence:
            return sell(
                f"触发原止盈{tp:.2f}(成交{price:.2f},达目标{price / tp:.1%})落袋："
                + "；".join(evidence) + f"｜浮盈 {change:.2%}",
                "take_near",
            )

    strong_sell = float(cfg["strong_sell_score"])
    if score <= strong_sell:
        return sell(f"📉 强卖信号（score={score:.2f} ≤ {strong_sell:.2f}）", "strong_sell")
    score_exit = float(cfg["score_exit"])
    if score <= score_exit:
        return sell(f"技术评分 {score:.2f} ≤ 退出阈值 {score_exit:.2f}，趋势破坏", "score_exit")
    return {
        "action": "hold",
        "reason": (
            f"持有：现价 {price:.2f} / 成本 {avg:.2f}（{change:+.2%}），"
            f"距止损 {float(stop_price):.2f}、距止盈 {float(take_price):.2f}"
            f"（达目标 {price / float(take_price):.1%}）" if stop_price and take_price
            else f"持有：现价 {price:.2f} / 成本 {avg:.2f}（{change:+.2%}）"
        ),
        "trigger": "",
        "blocked_by": "",
    }


def position_budget(
    plan: dict,
    candidate: dict,
    equity: float,
    price: float,
    cash: float,
    *,
    max_total_pct: float | None = None,
    max_single_pct: float | None = None,
) -> tuple[int, float, str]:
    """按计划权重算目标股数；宏观档位可进一步压低总仓/单票上限。"""
    risk = plan["risk"]
    total_pct = min(float(risk["max_total_exposure_pct"]), max_total_pct) if max_total_pct is not None else float(risk["max_total_exposure_pct"])
    single_pct = min(float(risk["max_single_pct"]), max_single_pct) if max_single_pct is not None else float(risk["max_single_pct"])
    exposure_cap = equity * total_pct
    single_cap = equity * single_pct * float(candidate.get("weight", 1.0))
    current_exposure = equity - cash
    remaining_total = max(0.0, exposure_cap - current_exposure)
    budget = min(single_cap, remaining_total, cash - equity * float(risk.get("min_cash_pct", 0.0)))
    if budget <= 0 or price <= 0:
        return 0, 0.0, "计划仓位/现金预算不足"
    qty = rules.round_lot(int(budget / price))
    if qty < 100:
        return 0, budget, f"预算 {budget:.0f} 元不足 100 股（现价 {price:.2f}）"
    return qty, budget, ""


def snapshot_for_buy(
    plan: dict,
    candidate: dict,
    ind: dict,
    quote: dict,
    qty: int,
    score: float,
    *,
    macro_regime: str | None = None,
    macro_note: str | None = None,
    mode: str = "balanced",
) -> dict:
    """买点快照。macro_regime 传本轮实时解析出的档位（缺省回退计划档位）。"""
    entry = plan["entry"]
    price = float(quote["price"])
    # 逐票计划：宏观档位 + 波动率 + 评分决定，计划里显式覆盖的字段优先
    stop_pct, take_pct, plan_notes = exit_policy.plan_for_entry(
        plan, candidate, ind, quote, macro_regime or plan["macro"]["regime"], score, mode,
    )
    return {
        "plan_entry": round(price, 4),
        "plan_stop_pct": round(stop_pct, 4),
        "plan_stop_price": round(price * (1 + stop_pct), 3),
        "plan_take_pct": round(take_pct, 4),
        "plan_take_price": round(price * (1 + take_pct), 3),
        "plan_thesis": candidate.get("thesis", ""),
        "macro_regime": macro_regime or plan["macro"]["regime"],
        "macro_note": macro_note or plan["macro"]["note"],
        "score": score,
        "planned_qty": qty,
        "plan_notes": plan_notes,
        "indicators": ind,
        "quote": quote,
    }
