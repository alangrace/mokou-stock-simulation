"""三层候选池与每日轮动（核心层 / 轮动层 / 持仓层）。

为什么需要轮动：写死的候选池会刻舟求剑——某只票进池时逻辑成立，
两三个月后趋势早已走坏却仍留在池子里空转；同时全市场新出现的强势票又看不到。
轮动层每天用当日行情重算，解决「进池时点 ≠ 当前时点」的偏差。

## 三层结构

| 层 | 来源 | 是否轮动 | 作用 |
|---|---|---|---|
| 持仓层 | 账本 position | 否（跟随持仓，清仓才退出） | 已持仓必须继续被评估/止损 |
| 核心层 | 计划文件 core_universe | 否 | 人的偏好锚，长期跟踪名单 |
| 轮动层 | 每日全市场扫描 | 是（每日重算） | 捕捉当下最强的一批 |

引擎遍历三层并集；entry / risk 阈值仍来自计划文件（人的决策不变）。

## 轮动规则（全部可审计）

1. **三桶并存**（不是按档位取其一）：每只票按「行业属性 + ATR14」归入
   防御类 / 中性类 / 进攻类，各桶**独立计数、独立封顶** 8 / 12 / 16（合计上限 36）。
   min(桶上限, 该桶达标数)——达标不够就有几只算几只，**绝不降门槛凑数**。
   - 防御类 = 防御性行业 且 ATR <= 2.5%
   - 中性类 = 防御性行业 ATR 2.5%~3.5%，或非防御行业 ATR <= 2.5%
   - 进攻类 = 非防御行业 ATR > 2.5%，或防御性行业 ATR > 3.5%
2. 分数门槛：三桶统一 >= 0.25。
3. 入场硬条件：站上 MA20、30 <= RSI6 <= 75、20 日区间 <=90%、日均成交额 >=3 亿。
4. 同行业上限：轮动层内同一行业最多 2 只，**跨桶全局计数**（与引擎口径一致，防死票）。
5. 可买性过滤：一手金额 > 单票上限 的票不进轮动层（买不起等于无效候选）。
6. 行业必须已知：没有行业映射的票不进轮动层（否则同行业上限失效）。
7. 宏观档位**不决定轮动层容量**；仅当档位为「防御」时，只从防御性行业选。

## 出池规则

- 硬出池：跌破 MA60 且 20 日跌幅 <= -15%（趋势彻底破坏，不等到期）；
- 到期出池：进池满 20 个交易日 -> 自动出池重新竞标（防止轮动层又变成永久池）；
- 失效出池：不再满足分数门槛或硬条件；
- 持仓保护：已持仓的票即使被判出池，仍保留元数据直到清仓（否则行业上限算错）。

轮动结果写 pool_state 表 + agent_run(status=pool_rotate) + broadcast。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from . import ledger, macro
from .calendar import is_trading_day
from .config import TZ
from .screener import canonical_sector

LAYER_HOLD = "持仓层"
LAYER_CORE = "核心层"
LAYER_ROTATE = "轮动层"

# 三桶并存：每只票按自己的风险属性归桶，各桶独立计数、独立封顶
BUCKET_DEFENSIVE = "防御类"
BUCKET_NEUTRAL = "中性类"
BUCKET_OFFENSIVE = "进攻类"
BUCKET_ORDER = (BUCKET_DEFENSIVE, BUCKET_NEUTRAL, BUCKET_OFFENSIVE)

# 各桶数量上限：是上限不是目标，达标不足就有几只算几只（合计上限 36）
BUCKET_CAPS: dict[str, int] = {BUCKET_DEFENSIVE: 8, BUCKET_NEUTRAL: 12, BUCKET_OFFENSIVE: 16}
# 各桶分数门槛：三桶当前统一 0.25
BUCKET_FLOORS: dict[str, float] = {BUCKET_DEFENSIVE: 0.25, BUCKET_NEUTRAL: 0.25, BUCKET_OFFENSIVE: 0.25}

# 分桶阈值（ATR14，小数口径，0.025 = 2.5%）
ATR_LOW = 0.025
ATR_HIGH = 0.035

MAX_PER_SECTOR = 2
EXPIRY_TRADING_DAYS = 20
HARD_EXIT_PCT20 = -15.0

# 防御档只从这些行业选（与 plan 的 defensive 语义对齐）
# 防御性行业（申万一级口径的收敛名）：高股息 / 必需消费 / 公用 / 上游资源
DEFENSIVE_SECTORS = frozenset(
    {"金融", "煤炭", "石化", "食品饮料", "医药", "公用事业", "建筑", "交运", "有色", "钢铁", "农业"}
)


def bucket_of(item: dict) -> str:
    """按「行业属性 + ATR14」把一只票归入防御类/中性类/进攻类。

    | 桶 | 判定 |
    |---|---|
    | 防御类 | 防御性行业 且 ATR <= 2.5% |
    | 中性类 | 防御性行业 ATR 2.5%~3.5%，或非防御行业 ATR <= 2.5% |
    | 进攻类 | 非防御行业 ATR > 2.5%，或防御性行业 ATR > 3.5% |

    ATR 缺失按 0 处理（视为低波动），保证老数据/回放不会整体落选。
    """
    sector = canonical_sector(item.get("sector"))
    atr = item.get("atr_pct")
    atr = float(atr) if isinstance(atr, (int, float)) and not isinstance(atr, bool) else 0.0
    defensive = sector in DEFENSIVE_SECTORS
    if defensive:
        if atr <= ATR_LOW:
            return BUCKET_DEFENSIVE
        if atr <= ATR_HIGH:
            return BUCKET_NEUTRAL
        return BUCKET_OFFENSIVE
    return BUCKET_NEUTRAL if atr <= ATR_LOW else BUCKET_OFFENSIVE



def _num(value: Any, default: float = 0.0) -> float:
    if value is None or isinstance(value, bool):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _today(now: datetime | None = None) -> date:
    return (now or datetime.now(TZ)).date()


def trading_days_between(start: str, end: date) -> int:
    """start（含次日）到 end 之间的交易日数；无法解析返回 0。"""
    try:
        begin = datetime.fromisoformat(str(start)[:10]).date()
    except (TypeError, ValueError):
        return 0
    if end <= begin:
        return 0
    count = 0
    cursor = begin + timedelta(days=1)
    while cursor <= end:
        if is_trading_day(cursor):
            count += 1
        cursor += timedelta(days=1)
    return count



# ============================================================
# 状态读写
# ============================================================
def load_state(account_id: int) -> dict[str, dict]:
    """读 pool_state，返回 code -> 行；表不存在时返回空。"""
    ledger.init_db()
    with ledger.connect() as conn:
        try:
            rows = conn.execute(
                "SELECT * FROM pool_state WHERE account_id = ?", (account_id,)
            ).fetchall()
        except Exception:  # noqa: BLE001 - 老库没有该表
            return {}
    return {str(r["code"]): dict(r) for r in rows}


def _write_rows(account_id: int, items: list[dict], layer: str, stamp: str) -> None:
    """写入某一层的行。

    `pool_state` 的主键是 `(account_id, code)`，一只票只存一行。而一只票可以同时属于
    核心层和持仓层（例如 600276 恒瑞医药既在 core_universe、也已买入）。因此按
    **优先级 持仓层 > 核心层 > 轮动层** 写入，最后写的那层胜出，表里留下的是「最高层」。
    这是设计如此，不是数据丢失：`summary()` 的核心层来自 `core_layer(plan)`（计划文件），
    不依赖本表，所以页面上的「核心层 8 只」始终是准的。
    """
    with ledger.tx() as conn:
        conn.execute("DELETE FROM pool_state WHERE account_id = ? AND layer = ?", (account_id, layer))
        for item in items:
            conn.execute(
                "INSERT INTO pool_state(account_id, code, name, layer, bucket, sector, score, "
                "entered_on, expires_on, reason, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(account_id, code) DO UPDATE SET name=excluded.name, "
                "layer=excluded.layer, bucket=excluded.bucket, sector=excluded.sector, "
                "score=excluded.score, "
                "entered_on=excluded.entered_on, expires_on=excluded.expires_on, "
                "reason=excluded.reason, updated_at=excluded.updated_at",
                (
                    account_id, item["code"], item.get("name", ""), layer,
                    item.get("bucket", ""),
                    item.get("sector", ""), round(_num(item.get("score")), 4),
                    item.get("entered_on", ""), item.get("expires_on", ""),
                    item.get("reason", ""), stamp,
                ),
            )


def save_rotation(account_id: int, picks: list[dict], *, day: date) -> None:
    """整体替换轮动层（保留核心层/持仓层行）。"""
    ledger.init_db()
    stamp = datetime.now(TZ).isoformat(timespec="seconds")
    for item in picks:
        item.setdefault("entered_on", day.isoformat())
    _write_rows(account_id, picks, LAYER_ROTATE, stamp)


def save_layer(account_id: int, items: list[dict], layer: str) -> None:
    """写入非轮动层（核心层 / 持仓层），按 layer 整体替换。"""
    ledger.init_db()
    stamp = datetime.now(TZ).isoformat(timespec="seconds")
    _write_rows(account_id, items, layer, stamp)


# ============================================================
# 三层构建
# ============================================================
def core_layer(plan: dict) -> list[dict]:
    """核心层：计划文件 core_universe；没有该字段时回退整份 universe。"""
    raw = plan.get("core_universe")
    if not isinstance(raw, list) or not raw:
        raw = plan.get("universe") or []
    out: list[dict] = []
    for item in raw:
        if not isinstance(item, dict) or not item.get("code"):
            continue
        out.append(
            {
                "code": str(item["code"]),
                "name": str(item.get("name") or ""),
                "sector": canonical_sector(item.get("sector")),
                "layer": LAYER_CORE,
                "weight": _num(item.get("weight"), 1.0) or 1.0,
                "defensive": bool(item.get("defensive", False)),
                "thesis": str(item.get("thesis") or ""),
                "stop_pct": item.get("stop_pct"),
                "take_pct": item.get("take_pct"),
            }
        )
    return out


def _plan_meta(plan: dict) -> dict[str, dict]:
    """计划里所有已知标的的元数据（核心层 + universe），用于补齐持仓层。"""
    meta: dict[str, dict] = {}
    for item in plan.get("universe") or []:
        if not isinstance(item, dict) or not item.get("code"):
            continue
        meta[str(item["code"])] = {
            "name": str(item.get("name") or ""),
            "sector": canonical_sector(item.get("sector")),
            "defensive": bool(item.get("defensive", False)),
            "thesis": str(item.get("thesis") or ""),
            "stop_pct": item.get("stop_pct"),
            "take_pct": item.get("take_pct"),
        }
    for item in core_layer(plan):
        meta.setdefault(item["code"], item)
    return meta


def holdings_layer(positions: list[dict], plan: dict) -> list[dict]:
    """持仓层：账本里的持仓；元数据优先复用核心层/计划 universe 的名称与行业。"""
    meta = _plan_meta(plan)
    out: list[dict] = []
    for pos in positions:
        code = str(pos["code"])
        info = meta.get(code, {})
        out.append(
            {
                "code": code,
                "name": str(pos.get("name") or info.get("name") or ""),
                "sector": info.get("sector", ""),
                "layer": LAYER_HOLD,
                "weight": 1.0,
                "defensive": bool(info.get("defensive", False)),
                "thesis": info.get("thesis", ""),
                "stop_pct": info.get("stop_pct"),
                "take_pct": info.get("take_pct"),
            }
        )
    return out



def _hard_exit(item: dict) -> bool:
    """跌破 MA60 且 20 日跌幅 <= -15%：趋势彻底破坏，立即出池。"""
    if item.get("above_ma60") is not False:
        return False
    return _num(item.get("pct_20d"), 0.0) <= HARD_EXIT_PCT20


def _add_trading_days(start: str, days: int) -> str:
    try:
        cursor = datetime.fromisoformat(str(start)[:10]).date()
    except (TypeError, ValueError):
        return ""
    added = 0
    while added < days:
        cursor += timedelta(days=1)
        if is_trading_day(cursor):
            added += 1
    return cursor.isoformat()


def select_rotation(
    scored: list[dict],
    *,
    regime: str,
    equity: float,
    single_cap_pct: float,
    keep: dict[str, dict] | None = None,
    day: date | None = None,
    exclude: set[str] | None = None,
) -> tuple[list[dict], list[dict]]:
    """从打分结果里选出轮动层。返回 (入选列表, 被淘汰明细)。

    三桶并存（防御类/中性类/进攻类），每只票按行业+ATR 归桶：
    - 各桶独立计数、独立封顶（8 / 12 / 16，合计上限 36）；
    - 同行业上限 **全局跨桶** 计数（与引擎 entry.max_per_sector 口径一致，防死票）；
    - 上限不是目标，达标不足就少进，绝不降门槛凑数；
    - 桶之间按评分从高到低竞争行业名额，结果确定、可复现。

    规则见模块 docstring 与 docs/pool-rotation-rules.md。
    """
    today = day or _today()
    keep = keep or {}
    exclude = exclude or set()
    single_cap = equity * single_cap_pct

    picked: list[dict] = []
    rejected: list[dict] = []
    sector_count: dict[str, int] = {}   # 全局跨桶计数
    bucket_count: dict[str, int] = {b: 0 for b in BUCKET_ORDER}

    ordered = sorted(scored, key=lambda x: _num(x.get("score")), reverse=True)
    for item in ordered:
        code = str(item["code"])
        score = _num(item.get("score"))
        sector = canonical_sector(item.get("sector"))
        price = _num(item.get("price"))
        bucket = bucket_of(item)
        floor = BUCKET_FLOORS[bucket]
        cap = BUCKET_CAPS[bucket]

        if code in exclude:
            rejected.append({**item, "bucket": bucket, "why": "已持仓或已在核心层"})
            continue
        if not sector:
            rejected.append({**item, "bucket": bucket, "why": "行业未知（同行业上限会失效）"})
            continue
        if regime == "防御" and sector not in DEFENSIVE_SECTORS:
            rejected.append(
                {**item, "bucket": bucket, "why": f"防御档只选防御性行业（{sector} 不属于）"}
            )
            continue
        if _hard_exit(item):
            pct = _num(item.get("pct_20d"))
            rejected.append(
                {**item, "bucket": bucket, "why": f"硬出池：跌破 MA60 且 20 日 {pct:+.1f}%"}
            )
            continue
        if score < floor:
            rejected.append(
                {**item, "bucket": bucket, "why": f"评分 {score:+.2f} < {bucket}门槛 {floor:.2f}"}
            )
            continue
        if price > 0 and price * 100 > single_cap:
            rejected.append(
                {**item, "bucket": bucket,
                 "why": f"一手 {price * 100:,.0f} 元 > 单票上限 {single_cap:,.0f} 元"}
            )
            continue
        if sector_count.get(sector, 0) >= MAX_PER_SECTOR:
            rejected.append(
                {**item, "bucket": bucket,
                 "why": f"行业 {sector} 已达上限 {MAX_PER_SECTOR} 只（跨桶全局计数）"}
            )
            continue
        if bucket_count[bucket] >= cap:
            rejected.append(
                {**item, "bucket": bucket,
                 "why": f"{bucket}已达上限 {cap} 只（该桶达标数超过上限）"}
            )
            continue

        previous = keep.get(code) or {}
        entered_on = str(previous.get("entered_on") or today.isoformat())
        if previous and trading_days_between(entered_on, today) >= EXPIRY_TRADING_DAYS:
            entered_on = today.isoformat()
        expires_on = _add_trading_days(entered_on, EXPIRY_TRADING_DAYS)
        rsi = _num(item.get("rsi6"))
        pct20 = _num(item.get("pct_20d"))
        atr = _num(item.get("atr_pct"))
        picked.append(
            {
                "code": code,
                "name": str(item.get("name") or previous.get("name") or ""),
                "sector": sector,
                "layer": LAYER_ROTATE,
                "bucket": bucket,
                "weight": 1.0,
                "defensive": sector in DEFENSIVE_SECTORS,
                "thesis": (
                    f"{bucket}轮动入选：评分 {score:+.2f}，RSI6 {rsi:.0f}，"
                    f"ATR {atr:.1%}，20 日 {pct20:+.1f}%"
                ),
                "score": round(score, 4),
                "price": price,
                "atr_pct": round(atr, 5),
                "entered_on": entered_on,
                "expires_on": expires_on,
                "reason": (
                    f"{bucket}；评分 {score:+.2f} >= {floor:.2f}；ATR {atr:.1%}"
                ),
            }
        )
        sector_count[sector] = sector_count.get(sector, 0) + 1
        bucket_count[bucket] += 1
    return picked, rejected



# ============================================================
# 对外入口
# ============================================================
def effective_universe(
    account_id: int,
    plan: dict,
    *,
    positions: list[dict] | None = None,
) -> list[dict]:
    """引擎实际遍历的候选集 = 核心层 ∪ 轮动层 ∪ 持仓层（去重，持仓层优先）。

    不访问网络：轮动层用上次 pool rotate 落库的结果。
    """
    positions = positions if positions is not None else ledger.positions(account_id)
    merged: dict[str, dict] = {}

    for item in core_layer(plan):
        merged[item["code"]] = item

    state = load_state(account_id)
    today = _today()
    for code, row in state.items():
        if str(row.get("layer")) != LAYER_ROTATE:
            continue
        if code in merged:
            continue
        if trading_days_between(str(row.get("entered_on") or ""), today) >= EXPIRY_TRADING_DAYS:
            continue  # 到期未续期，视为已出池
        sector = canonical_sector(row.get("sector"))
        merged[code] = {
            "code": code,
            "name": str(row.get("name") or ""),
            "sector": sector,
            "layer": LAYER_ROTATE,
            "weight": 1.0,
            "defensive": sector in DEFENSIVE_SECTORS,
            "thesis": str(row.get("reason") or ""),
            "stop_pct": None,
            "take_pct": None,
        }

    for item in holdings_layer(positions, plan):
        merged[item["code"]] = item

    return list(merged.values())


def rotate(
    account_name: str,
    plan: dict,
    *,
    regime: str,
    equity: float,
    single_cap_pct: float,
    scanned: list[dict],
    dry_run: bool = False,
    persist: bool = True,
) -> dict:
    """执行一次轮动：算出新轮动层、落库、写审计；返回 diff。"""
    account = ledger.get_account(account_name)
    if account is None:
        raise RuntimeError(f"账户不存在：{account_name}")
    account_id = int(account["id"])
    day = _today()
    positions = ledger.positions(account_id)
    held = {str(p["code"]) for p in positions}
    previous = {
        code: row
        for code, row in load_state(account_id).items()
        if str(row.get("layer")) == LAYER_ROTATE
    }
    core_codes = {item["code"] for item in core_layer(plan)}
    exclude = held | core_codes

    picked, rejected = select_rotation(
        scanned,
        regime=regime,
        equity=equity,
        single_cap_pct=single_cap_pct,
        keep=previous,
        day=day,
        exclude=exclude,
    )

    bucket_counts = {b: 0 for b in BUCKET_ORDER}
    for item in picked:
        bucket_counts[str(item.get("bucket") or bucket_of(item))] += 1
    total_cap = sum(BUCKET_CAPS.values())

    before = set(previous)
    after = {item["code"] for item in picked}
    n_added = len(after - before)
    n_removed = len(before - after)
    result = {
        "day": day.isoformat(),
        "regime": regime,
        "cap": total_cap,
        "bucket_caps": dict(BUCKET_CAPS),
        "bucket_floors": dict(BUCKET_FLOORS),
        "bucket_counts": bucket_counts,
        "floor": min(BUCKET_FLOORS.values()),
        "scanned": len(scanned),
        "eligible": len(
            [x for x in scanned if _num(x.get("score")) >= BUCKET_FLOORS[bucket_of(x)]]
        ),
        "picked": picked,
        "added": sorted(after - before),
        "removed": sorted(before - after),
        "rejected": rejected,
        "dry_run": bool(dry_run),
    }
    if dry_run or not persist:
        return result

    save_rotation(account_id, picked, day=day)
    save_layer(account_id, core_layer(plan), LAYER_CORE)
    save_layer(account_id, holdings_layer(positions, plan), LAYER_HOLD)

    if n_added or n_removed:
        macro.log_agent_run(
            account_id,
            decision={
                "pool_rotate": {
                    "day": day.isoformat(),
                    "regime": regime,
                    "cap": result["cap"],
                    "bucket_caps": result["bucket_caps"],
                    "bucket_counts": bucket_counts,
                    "picked": [x["code"] for x in picked],
                    "added": result["added"],
                    "removed": result["removed"],
                }
            },
            status="pool_rotate",
        )
        text = f"🔄 候选池轮动（{regime}档）：+{n_added} -{n_removed}，轮动层 {len(picked)} 只"
        if result["added"]:
            text += "｜进 " + "、".join(result["added"][:5])
        if result["removed"]:
            text += "｜出 " + "、".join(result["removed"][:5])
        try:
            ledger.broadcast(account_id, text)
        except Exception:  # noqa: BLE001 - 播报失败不影响交易
            pass
    return result


def summary(account_id: int, plan: dict) -> dict:
    """给报告/监控页用的三层快照（只读，不访问网络）。"""
    core = core_layer(plan)
    positions = ledger.positions(account_id)
    holds = holdings_layer(positions, plan)
    state = load_state(account_id)
    rotate = [
        {**row, "layer": LAYER_ROTATE}
        for row in state.values()
        if str(row.get("layer")) == LAYER_ROTATE
    ]
    rotate.sort(key=lambda r: -_num(r.get("score")))
    bucket_counts = {b: 0 for b in BUCKET_ORDER}
    for row in rotate:
        bucket = str(row.get("bucket") or "") or bucket_of(row)
        if bucket in bucket_counts:
            bucket_counts[bucket] += 1
    held_codes = {str(p["code"]) for p in positions}
    return {
        "core": core,
        "rotation": rotate,
        "holdings": holds,
        "bucket_caps": dict(BUCKET_CAPS),
        "bucket_floors": dict(BUCKET_FLOORS),
        "bucket_counts": bucket_counts,
        "rotation_caps": dict(BUCKET_CAPS),
        "score_floors": dict(BUCKET_FLOORS),
        "max_per_sector": MAX_PER_SECTOR,
        "effective": len({item["code"] for item in core + holds + rotate}),
        "rotation_unheld": [r for r in rotate if str(r["code"]) not in held_codes],
    }

