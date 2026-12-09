"""宏观档位运行时解析：按实时数据定档，带防抖与高危事件约束。

档位是**仓位上限**（进攻 80%/15%、中性 60%/10%、防御 30%/5%）。
计划文件里的 macro.regime 只是兜底默认值；运行时每轮重新解析：

1. **当日宏观快照**：macro_snapshot.as_of 是今天且 sources 非空 → 用快照档位
   （对应设计文档 3.3：宏观心跳的判断优先）；
2. **实时指数定档**：站上 MA20 且 MA20>MA60 → 进攻；跌破 MA20 且 MA20<MA60 → 防御；
   其余 → 中性（每轮 tick 现算，不依赖人工）；
3. **数据不可达**：保持上一轮生效档位，没有记录则回退计划档位。

安全约束：

- **收紧（往防御方向）即时生效**，不拖到收盘；
- **放宽（往进攻方向）同一交易日最多一次**，避免盘中反复横跳；
- 存在 severity >= 4 且 direction=risk_off 的 open 事件时，不得定「进攻」，降为「中性」；
- 每次切换写 agent_run 审计 + broadcast，监控页可见。
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from . import ledger, macro
from .config import TZ

REGIMES = ("进攻", "中性", "防御")
RANK = {"防御": 0, "中性": 1, "进攻": 2}
CAPS: dict[str, tuple[float, float]] = {
    "进攻": (0.80, 0.15),
    "中性": (0.60, 0.10),
    "防御": (0.30, 0.05),
}
RISK_OFF_SEVERITY = 4


def _today(now: datetime | None = None) -> str:
    return (now or datetime.now(TZ)).date().isoformat()


def index_regime(index_ctx: dict[str, Any] | None) -> str | None:
    """把 engine._index_context 的结果翻成档位；数据不可用返回 None。"""
    ctx = index_ctx or {}
    if ctx.get("error"):
        return None
    above = ctx.get("above_ma20")
    ma20 = ctx.get("ma20")
    ma60 = ctx.get("ma60")
    if above is None or ma20 is None or ma60 is None:
        return None
    try:
        above_bool = bool(above)
        fast = float(ma20)
        slow = float(ma60)
    except (TypeError, ValueError):
        return None
    if above_bool and fast > slow:
        return "进攻"
    if (not above_bool) and fast < slow:
        return "防御"
    return "中性"


def snapshot_regime(today: str | None = None) -> str | None:
    """当日且有数据来源的宏观快照档位；不满足条件返回 None。"""
    target_day = today or _today()
    snap = macro.latest_snapshot()
    if not snap:
        return None
    if str(snap.get("as_of") or "")[:10] != target_day:
        return None
    try:
        sources = json.loads(snap.get("sources_json") or "[]")
    except (TypeError, ValueError):
        sources = []
    if not sources:
        return None
    regime = str(snap.get("regime") or "")
    return regime if regime in REGIMES else None


def severe_risk_off() -> list[str]:
    """进行中的高危 risk_off 事件标题（severity >= 4）。"""
    titles: list[str] = []
    for event in macro.list_events(status="open"):
        try:
            severity = int(event.get("severity") or 0)
        except (TypeError, ValueError):
            severity = 0
        if severity >= RISK_OFF_SEVERITY and str(event.get("direction") or "") == "risk_off":
            titles.append(str(event.get("title") or event.get("slug") or ""))
    return [t for t in titles if t]


def resolve(
    account_id: int,
    *,
    plan: dict[str, Any],
    index_ctx: dict[str, Any] | None,
    today: str | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """解析本轮生效档位；persist=True 时把变更写库并留痕。"""
    day = today or _today()
    plan_regime = str((plan.get("macro") or {}).get("regime") or "中性").strip()
    if plan_regime not in REGIMES:
        plan_regime = "中性"
    state = ledger.get_regime_state(account_id) or {}
    previous = str(state.get("regime") or "").strip()
    if previous not in REGIMES:
        previous = plan_regime

    live = index_regime(index_ctx)
    snap = snapshot_regime(day)

    if snap:
        target, source = snap, "macro_snapshot"
    elif live:
        target, source = live, "index"
    else:
        target, source = None, "fallback"

    guard_note = ""
    if target == "进攻":
        titles = severe_risk_off()
        if titles:
            target = "中性"
            source = f"{source}+risk_off_guard"
            guard_note = f"存在高危 risk_off 事件（{'、'.join(titles)}），进攻降为中性"

    changed = False
    regime = previous
    if target is None:
        reason = "指数/宏观数据不可达，保持上一轮档位"
    elif target == previous:
        reason = f"实时档位与生效档位一致（{source}）"
    else:
        loosening = RANK[target] > RANK[previous]
        loosened_on = str(state.get("loosened_on") or "")
        if loosening and loosened_on == day:
            reason = f"今日已放宽过一次（{loosened_on}），防抖保持 {previous}"
        else:
            changed = True
            reason = f"档位切换 {previous} → {target}（来源 {source}）"
            if guard_note:
                reason += f"；{guard_note}"
            regime = target

    caps = CAPS[regime]
    result = {
        "regime": regime,
        "plan": plan_regime,
        "live": live,
        "snapshot": snap,
        "source": source,
        "changed": changed,
        "previous": previous,
        "reason": reason,
        "day": day,
        "cap_total": caps[0],
        "cap_single": caps[1],
    }
    if not persist:
        return result

    loosened_on = str(state.get("loosened_on") or "")
    if changed and RANK[regime] > RANK[previous]:
        loosened_on = day
    effective_date = str(state.get("effective_date") or day)
    if changed:
        effective_date = day
    ledger.save_regime_state(
        account_id,
        regime=regime,
        source=source,
        live_regime=live or "",
        effective_date=effective_date,
        loosened_on=loosened_on,
        reason=reason,
    )
    if changed:
        macro.log_agent_run(
            account_id,
            decision={
                "regime_switch": {
                    "from": previous,
                    "to": regime,
                    "source": source,
                    "live": live,
                    "snapshot": snap,
                    "day": day,
                    "reason": reason,
                }
            },
            status="regime_switch",
        )
        try:
            ledger.broadcast(account_id, f"档位切换 {previous} → {regime}｜{reason}")
        except Exception:  # noqa: BLE001 - 播报失败不影响交易
            pass
    return result


def preview(account_id: int, plan: dict[str, Any] | None = None) -> dict[str, Any]:
    """只读展示：不访问网络，读上一次落库的生效档位。"""
    plan_regime = str(((plan or {}).get("macro") or {}).get("regime") or "中性").strip()
    if plan_regime not in REGIMES:
        plan_regime = "中性"
    state = ledger.get_regime_state(account_id) or {}
    regime = str(state.get("regime") or "").strip()
    if regime not in REGIMES:
        regime = plan_regime
    caps = CAPS[regime]
    return {
        "regime": regime,
        "plan": plan_regime,
        "live": state.get("live_regime") or "",
        "source": state.get("source") or "",
        "effective_date": state.get("effective_date") or "",
        "reason": state.get("reason") or "",
        "cap_total": caps[0],
        "cap_single": caps[1],
    }
