# 候选池轮动规则（规范文档）

> 本文件是**规则契约**：任何改动都必须先改这里，再改代码。
> 实施日期：2026-12-11｜实现：`sayu-paper-trader/papertrader/pool.py` + `screener.py`

## 0. 一句话

候选池不能写死。写死的池子会「刻舟求剑」：进池时逻辑成立，两三个月后趋势早已走坏却还留在池子里空转；同时全市场新出现的强势票又完全看不到。**轮动层每天用当日行情重算一次**。

## 1. 三层结构

```
引擎实际遍历 = 核心层 ∪ 轮动层 ∪ 持仓层   （按 code 去重）
```

| 层 | 来源 | 是否轮动 | 生命周期 |
|---|---|---|---|
| **持仓层** | 账本 `position` 表 | 否 | 跟随持仓，清仓才退出 |
| **核心层** | 计划文件 `core_universe` | **否** | 直到人手动修改 |
| **轮动层** | 每日全市场扫描 | **是** | 进池 20 个交易日后自动出池重新竞标 |

优先级（去重时谁覆盖谁）：**持仓层 > 核心层 > 轮动层**。

### 为什么持仓层必须独立

已持仓的票即使不在核心层、也不在今日轮动层，**仍然必须被遍历**——否则 `engine` 根本不会去检查它的止损/止盈，账本会挂着一个无人看管的仓。这是红线，不是优化项。

## 2. 核心层（人定，不轮动）

当前 8 只（2026-12-11 用户确认）：

| 代码 | 名称 | 行业 | 防御属性 |
|---|---|---|---|
| 600276 | 恒瑞医药 | 医药 | 是 |
| 601318 | 中国平安 | 保险 | 是 |
| 600028 | 中国石化 | 石化 | 是 |
| 600900 | 长江电力 | 公用事业 | 是 |
| 600887 | 伊利股份 | 食品饮料 | 是 |
| 000333 | 美的集团 | 家电 | 否 |
| 601088 | 中国神华 | 煤炭 | 是 |
| 601899 | 紫金矿业 | 有色 | 是 |

**已剔除**：`601668 中国建筑`、`600519 贵州茅台`（茅台一手 15 万 > 单票上限 10 万，永远买不进）。中国建筑仍持有 10,500 股，走持仓层直到清仓。

**核心层也参与评分**：不豁免 `min_score` 与 MA20/RSI 门槛，只是「优先考虑的名单」。

## 3. 轮动层

### 3.1 数量上限（是上限，不是目标）

| 档位 | 上限 | 分数门槛 |
|---|---:|---:|
| 进攻 | **20** | ≥ 0.20 |
| 中性 | **16** | ≥ 0.25 |
| 防御 | **10** | ≥ 0.30 |

> **关键**：取 `min(上限, 达标数)`。达标不够就有几只算几只，**绝不降门槛凑数**。
> 回测 13 个交易日，有 6 天没填满（最少只进 2 只）——这是正常且正确的。

### 3.2 入场硬条件（全部满足才进）

1. 站上 MA20
2. 30 ≤ RSI6 ≤ 75
3. 处于 20 日区间 ≤ 90%（不在区间顶部）
4. 日均成交额 ≥ 3 亿（20 日）
5. 评分 ≥ 当前档位门槛

### 3.3 附加约束

| 规则 | 说明 |
|---|---|
| 同行业上限 | 轮动层内同一行业最多 **2** 只（与计划 `entry.max_per_sector=2` 一致） |
| 可买性过滤 | `现价 × 100 > 单票上限` 的票不进（买不起＝无效候选） |
| 行业必须已知 | 没有行业映射的票不进（否则同行业上限失效） |
| 防御档限定 | 防御档只从防御性行业选（见下） |

**防御性行业**（收敛后口径）：金融、煤炭、石化、食品饮料、医药、公用事业、建筑、交运、有色、钢铁、农业。

### 3.4 与计划 `max_per_sector` 的关系

轮动层选人时用 `pool.MAX_PER_SECTOR=2`（相当于预筛），引擎下单时用计划里的 `entry.max_per_sector`。
**两者必须一致**，否则轮动层选进来的第 2 只同行业票会在引擎侧被 `sector_cap` 挡掉，白占名额。

> 2026-12-11：计划 `max_per_sector` 由 1 改为 **2**，与 `pool.MAX_PER_SECTOR` 对齐。
> 原因：`max_per_sector=1` 会把大部分轮动层候选挡在门外——实测 17 只未持仓候选里 9 只因同行业已持仓被拒，
> 而轮动层是按「行业分布」选的，选进来却买不了等于名额浪费。

## 4. 出池规则

| 类型 | 触发 | 处理 |
|---|---|---|
| **硬出池** | 跌破 MA60 且 20 日跌幅 ≤ -15% | 立即出，不等到期 |
| **到期出池** | 进池满 20 个交易日 | 自动出池重新竞标（`entered_on` 刷新） |
| **失效出池** | 不再满足分数门槛或硬条件 | 次日轮动时移除 |
| **持仓保护** | 已持仓 | 即使被判出池也保留元数据直到清仓 |

> 「到期出池」是防止轮动层退化成永久池的关键。没有它，今天的强票会因为在池子里待太久而变成新的「刻舟求剑」。

## 5. 数据来源与口径

| 项 | 来源 | 备注 |
|---|---|---|
| 全市场快照 | 新浪 `Market_Center.getHQNodeData` | 分页 56 次，5582 只，约 8 秒 |
| 行业分类 | 新浪 `getHQNodes` → **申万行业** | 31 个一级行业，覆盖粗筛池 100%（新浪行业只有 77%，不用） |
| 日 K | `market.MarketClient.kline` | 三级回退：东财 → 腾讯双域名 → 新浪 |
| 打分 | `planner.score_candidate` | 不加新因子，与规则 tick 完全一致 |

**粗筛口径**：主板（60/00 开头）、排除 ST / *ST / 退市、总市值 ≥ 500 亿、现价 ≥ 3 元 → 约 243 只。

## 6. 落库与审计

```sql
CREATE TABLE pool_state (
    account_id INTEGER NOT NULL,
    code TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    layer TEXT NOT NULL,          -- 核心层 / 轮动层 / 持仓层
    sector TEXT NOT NULL DEFAULT '',
    score REAL NOT NULL DEFAULT 0,
    entered_on TEXT NOT NULL DEFAULT '',
    expires_on TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (account_id, code)
);
```

每次轮动写 `agent_run`(status=`pool_rotate`) + `broadcast`，监控页「候选池（三层）」面板可见。

## 7. CLI

```bash
python3.12 -m papertrader.cli pool scan              # 全市场扫描（只读，不写库）
python3.12 -m papertrader.cli pool rotate            # 每日轮动（默认写库）
python3.12 -m papertrader.cli pool rotate --dry-run  # 只算不写
python3.12 -m papertrader.cli pool list              # 查看三层候选池
```

## 8. 定时任务

工作日 **09:20** 跑 `pool rotate`（在 09:15 补跑检查之后、09:30 开盘之前），保证开盘第一轮 tick 用的是当天算出来的池子。

## 9. 测试覆盖（`tests/test_core.py::PoolTests`，12 条）

| 测试 | 守住的规则 |
|---|---|
| `test_cap_is_upper_bound_not_target` | 上限不是目标 |
| `test_never_lowers_threshold_to_fill_cap` | 绝不降门槛凑数 |
| `test_regime_caps_and_floors` | 20/16/10 与 0.20/0.25/0.30 |
| `test_sector_cap_limits_same_industry` | 同行业最多 2 只 |
| `test_unaffordable_rejected` | 可买性过滤（茅台永不入选） |
| `test_unknown_sector_rejected` | 行业未知排除 |
| `test_hard_exit_on_broken_trend` | 硬出池 |
| `test_defensive_only_picks_defensive_sectors` | 防御档限定 |
| `test_expiry_resets_entered_on` | 到期重新竞标 |
| `test_rotation_persists_and_expires` | 落库与过期失效 |
| `test_holdings_layer_survives_rotation` | 持仓保护 |
| `test_core_layer_falls_back_to_universe` | 向后兼容 |
| `test_plan_max_per_sector_two_allows_two` | 计划 `max_per_sector` 与 `pool.MAX_PER_SECTOR` 一致 |

## 9.1 页面呈现约定

监控页有两个不同的「候选池」区块，**不要混淆**：

| 区块 | 内容 | 是否参与决策 |
|---|---|---|
| **候选池（三层）** | 核心层 ∪ 轮动层 ∪ 持仓层 | **是**——引擎实际遍历的就是它 |
| **入场计划 → 历史候选名单** | 计划文件里的 `universe`（2026-11-18 建池的 20 只） | **否**——只存档追溯 |

历史名单之所以还留着：它是 11-18 建池时的决策依据（每只票的 thesis），删掉会丢失「当初为什么选这些」的上下文。标题已明确标注「已不参与决策」。


## 10. 变更记录

| 日期 | 变更 | 决策人 |
|---|---|---|
| 2026-12-11 | 初版：三层结构 + 20/16/10 上限 + 20 日到期 + 可买性过滤 + 申万行业 | 用户 |

