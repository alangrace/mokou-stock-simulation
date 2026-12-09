"""补齐漏跑交易日：停机期间该发生的止损/止盈，回溯补记。

背景：DSH 定时任务只在 Harness 运行时投递，关机/睡眠会整段跳过，且没有补记
机制。漏掉一轮 tick 本身无害，漏掉**止损**才是真风险——价格跌破止损线却没人
卖，账本会一直挂着一个本该平掉的仓。

设计取舍：

- **只补卖出，不补买入。** 漏掉入场只是机会成本，不动本金；漏掉止损是风险敞口。
  而且入场需要完整的当日指标与评分，日 K 无法可靠还原盘中信号。
- **用日 K 的 high/low 判断触发，用止损/止盈价成交。** 盘中真实成交价不可知，
  止损单按触发价成交是保守假设；若开盘就跳空穿过止损，按开盘价成交（更差）。
- **同一天同时触及止损与止盈时，按先止损处理。** 悲观假设，避免美化回测。
- **只处理没有任何成交记录的交易日**，有成交的日期视为已正常跑过。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

import json

from . import ledger, rules
from .calendar import is_trading_day
from .config import TZ
from .market import MarketClient, MarketError

BACKFILL_SOURCE = "backfill"


def _dt(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value)).date()
    except (TypeError, ValueError):
        return None


def missing_days(account_id: int, until: date | None = None) -> list[str]:
    """返回有交易日但既无快照也无成交的日期（升序）。

    默认只查到此前的交易日：当天还没收盘/还没写快照，不能算漏跑。
    """
    today = datetime.now(TZ).date()
    until = until or (today - timedelta(days=1))
    until = min(until, today - timedelta(days=1))
    with ledger.connect() as conn:
        snapshot_days = {
            str(r["trade_date"]) for r in conn.execute(
                "SELECT trade_date FROM snapshot WHERE account_id = ?", (account_id,)
            )
        }
        trade_days = {
            str(r["trade_date"]) for r in conn.execute(
                "SELECT DISTINCT trade_date FROM trade WHERE account_id = ?", (account_id,)
            )
        }
        # 有决策记录说明当天 tick 跑过（哪怕没成交、没写快照），不算漏跑
        decision_days = {
            str(r["d"]) for r in conn.execute(
                "SELECT DISTINCT substr(created_at, 1, 10) AS d FROM decision WHERE account_id = ?",
                (account_id,),
            )
        }
        first = conn.execute(
            "SELECT MIN(created_at) AS a FROM account WHERE id = ?", (account_id,)
        ).fetchone()
    start = _dt(first["a"] if first else None)
    if start is None:
        return []
    # 起点当天不算缺：建账当天本来可能没有快照
    cursor = start + timedelta(days=1)
    out: list[str] = []
    while cursor <= until:
        day = cursor.isoformat()
        covered = snapshot_days | trade_days | decision_days
        if is_trading_day(cursor) and day not in covered:
            out.append(day)
        cursor += timedelta(days=1)
    return out


def _plan_at(account_id: int, code: str, day: str, position: dict) -> tuple[float | None, float | None]:
    """还原 ``day`` 当天生效的止损/止盈（避免用当前值判断历史 K 线）。

    止损会被自动移动止损（trail_stop）上调。若直接拿 position 的当前值去比对
    历史日 K，就会把「当时还没上移的止损」误判成早已触发——这是典型的前视偏差。
    修订轨迹完整记录在 decision.snapshot 的 old_plan/new_plan 里，据此回放时间线。
    """
    revisions: list[tuple[str, float | None, float | None]] = []
    with ledger.connect() as conn:
        rows = conn.execute(
            "SELECT snapshot FROM decision WHERE account_id = ? AND code = ? "
            "AND snapshot LIKE '%new_plan%' ORDER BY id",
            (account_id, code),
        ).fetchall()
    first_old: tuple[float | None, float | None] | None = None
    for row in rows:
        try:
            snap = json.loads(row["snapshot"] or "{}")
        except (TypeError, ValueError):
            continue
        new = snap.get("new_plan") or {}
        old = snap.get("old_plan") or {}
        if not isinstance(new, dict) or not isinstance(old, dict):
            continue
        if first_old is None:
            first_old = (_num(old.get("plan_stop_price")), _num(old.get("plan_take_price")))
        effective = str(new.get("plan_updated_at") or "")
        stop = _num(new.get("plan_stop_price"))
        take = _num(new.get("plan_take_price"))
        if effective and stop is not None and take is not None:
            revisions.append((effective, stop, take))
    revisions.sort(key=lambda item: item[0])
    opened = str(position.get("opened_at") or "")
    timeline: list[tuple[str, float | None, float | None]] = [
        (opened, first_old[0] if first_old else None, first_old[1] if first_old else None)
    ]
    timeline += revisions
    cutoff = f"{day}T23:59:59"
    chosen = timeline[0]
    for entry in timeline:
        if entry[0] and entry[0] <= cutoff:
            chosen = entry
        else:
            break
    if chosen[1] is None or chosen[2] is None:
        # 没有可还原的修订轨迹：退回当前值（老仓补齐前的行为）
        return _num(position.get("plan_stop_price")), _num(position.get("plan_take_price"))
    return chosen[1], chosen[2]


def _num(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def holdings_at(account_id: int, day: str) -> dict[str, int]:
    """按流水推算 day 开盘前的持仓股数（只看 trade_date < day 的成交）。"""
    with ledger.connect() as conn:
        rows = conn.execute(
            "SELECT code, side, qty FROM trade WHERE account_id = ? AND trade_date < ?",
            (account_id, day),
        )
        held: dict[str, int] = {}
        for r in rows:
            code = str(r["code"])
            qty = int(r["qty"])
            held[code] = held.get(code, 0) + (qty if r["side"] == "buy" else -qty)
    return {c: q for c, q in held.items() if q > 0}


def scan(account_name: str, days: list[str] | None = None, market: MarketClient | None = None) -> list[dict]:
    """扫描漏跑交易日，返回该补的卖出（不写库）。"""
    account = ledger.get_account(account_name)
    if account is None:
        raise RuntimeError(f"账户不存在：{account_name}")
    account_id = int(account["id"])
    days = days if days is not None else missing_days(account_id)
    if not days:
        return []
    market = market or MarketClient()
    positions = {str(p["code"]): p for p in ledger.positions(account_id)}
    # 只处理「自漏跑起点起没有任何成交」的标的，否则无法可靠还原当时仓位
    with ledger.connect() as conn:
        traded_after = {
            str(r["code"]) for r in conn.execute(
                "SELECT DISTINCT code FROM trade WHERE account_id = ? AND trade_date >= ?",
                (account_id, days[0]),
            )
        }
    proposals: list[dict] = []
    for day in days:
        day_date = _dt(day)
        held = holdings_at(account_id, day)
        for code, qty in held.items():
            if code in traded_after:
                continue
            position = positions.get(code)
            if position is None or qty <= 0:
                continue
            # 必须用「那一天当时」的止损/止盈，不能用当前值（否则会被后上调的
            # 移动止损误判成历史触发——前视偏差）
            stop, take = _plan_at(account_id, code, day, position)
            if stop is None or take is None:
                continue
            try:
                bars = market.kline(code, klt=101, limit=60)
            except MarketError as exc:
                proposals.append({
                    "day": day, "code": code, "name": str(position.get("name") or ""),
                    "action": "skip", "reason": f"日 K 不可达：{type(exc).__name__}: {exc}",
                })
                continue
            bar = next((b for b in bars if b.date == day), None)
            if bar is None:
                continue
            stop, take = float(stop), float(take)
            if bar.low <= stop:
                # 跳空低开则按开盘价成交（更差），否则按止损价
                price = round(min(stop, float(bar.open)), 3)
                trigger, reason = "stop_price", (
                    f"回溯补记：{day} 最低 {bar.low:.3f} 跌破止损 {stop:.3f}"
                )
            elif bar.high >= take:
                price = round(max(take, float(bar.open)), 3)
                trigger, reason = "take_price", (
                    f"回溯补记：{day} 最高 {bar.high:.3f} 触及止盈 {take:.3f}"
                )
            else:
                continue
            proposals.append({
                "day": day,
                "code": code,
                "name": str(position.get("name") or ""),
                "action": "sell",
                "qty": int(qty),
                "price": price,
                "trigger": trigger,
                "low": float(bar.low),
                "high": float(bar.high),
                "open": float(bar.open),
                "stop": stop,
                "take": take,
                "reason": reason,
            })
    return proposals


def apply_backfill(
    account_name: str,
    proposals: list[dict],
    market: MarketClient | None = None,
) -> list[dict]:
    """把 scan 的结果真正写进账本。只接受 action=sell 的条目。"""
    account = ledger.get_account(account_name)
    if account is None:
        raise RuntimeError(f"账户不存在：{account_name}")
    account_id = int(account["id"])
    done: list[dict] = []
    for item in proposals:
        if item.get("action") != "sell":
            continue
        qty = rules.round_lot(int(item["qty"]))
        if qty <= 0:
            continue
        try:
            fill = ledger.record_fill(
                account_id=account_id,
                code=str(item["code"]),
                name=str(item.get("name") or ""),
                side="sell",
                price=float(item["price"]),
                qty=qty,
                reason=str(item["reason"]),
                snapshot={"trigger": item.get("trigger"), "backfill_day": item.get("day")},
                mode=str(account.get("mode", "balanced")),
                source=BACKFILL_SOURCE,
                executed_at=datetime.fromisoformat(f"{item['day']}T14:57:00+08:00"),
                trade_date=str(item["day"]),
            )
        except (ValueError, RuntimeError) as exc:
            done.append(dict(item, applied=False, error=f"{type(exc).__name__}: {exc}"))
            continue
        done.append(dict(item, applied=True, trade_id=fill.get("trade_id"), fee=fill.get("fee")))
    return done
