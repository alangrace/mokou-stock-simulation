# 当前状态（compact 后恢复用）

> 截至 2026-12-10 09:00（Asia/Shanghai）。
> 用途：DSH compact/上下文压缩后，先读这一页恢复关键状态；详细设计见 agent-mode-design.md，项目约定见 ../AGENTS.md。

## 1. 项目与地址

- 仓库：https://github.com/alangrace/mokou-stock-simulation
- GitHub Pages：https://alangrace.github.io/mokou-stock-simulation/
- 页面入口：docs/index.html（由 scripts/publish_dashboard.sh 每日收盘生成并推送）
- 本地实现：sayu-paper-trader/（纯 Python 3.12 + SQLite，无第三方依赖）
- 当前仓库是 public，dashboard 含模拟盘现金/持仓/成交/决策，注意隐私。

## 2. 模拟盘账户

账户：默认模拟盘（id=1，multi_factor，balanced）

| 项目 | 数值 |
|---|---:|
| 现金 | 510,349.56 |
| 持仓市值 | 490,713.00 |
| 总资产 | 1,001,062.56 |
| 浮盈 | +1,062.56 |
| 已实现 | 0.00 |
| 持仓数 | 10 |

持仓：

| 代码 | 名称 | 股数 | 成本 | 现价 | 浮盈 | 计划止损 | 计划止盈 |
|---|---|---:|---:|---:|---:|---:|---:|
| 000333 | 美的集团 | 1,000 | 92.963 | 92.600 | -363.23 | 87.364 | 104.093 |
| 002415 | 海康威视 | 2,800 | 34.839 | 35.400 | +1,571.62 | 32.74 | 39.01 |
| 600028 | 中国石化 | 8,500 | 5.881 | 5.860 | -182.50 | 5.527 | 6.586 |
| 600276 | 恒瑞医药 | 100 | 48.430 | 48.750 | +32.00 | 45.477 | 54.186 |
| 600887 | 伊利股份 | 1,500 | 32.338 | 34.410 | +3,107.88 | 33.911 | 36.21 |
| 600900 | 长江电力 | 1,600 | 30.948 | 30.400 | -876.38 | 29.084 | 34.653 |
| 601088 | 中国神华 | 700 | 51.153 | 49.890 | -883.95 | 48.072 | 57.277 |
| 601166 | 兴业银行 | 2,500 | 19.995 | 19.470 | -1,312.49 | 18.791 | 22.389 |
| 601318 | 中国平安 | 200 | 54.565 | 55.000 | +87.00 | 51.268 | 61.085 |
| 601668 | 中国建筑 | 10,500 | 4.721 | 4.710 | -117.39 | 4.437 | 5.286 |

最近成交 10 笔，全是买入；无卖出。T+1 已过，持仓可正常按计划卖出。

**2026-12-09 首次按中性档开仓（2 笔，均为规则 tick）**：
- 09:31 买入 000333 美的集团 1,000 股 @92.940（费用 23.23）
- 10:00 买入 002415 海康威视 2,800 股 @34.830（费用 24.38）

这是 11-18 建仓以来第一次新开仓——此前防御档剩余额度只有 956 元，买不进任何票。持仓数已达 **10/10 上限**，之后再买入必须先卖出腾位。

**2026-12-09 收盘快照**：总资产 1,001,062.56，当日 +1,991.39，总盈亏 +1,062.56。已推送 Pages（commit f79f50c）。

**2026-11-27 ~ 2026-12-01 三个交易日无 tick**（Harness 未运行）。已核查：三天内 7 只持仓的日内最低价均未跌破**当时生效的**止损价，最接近的是 601318 中国平安（低点 53.67 vs 止损 51.268，差 4.7%），601668 中国建筑（低点 4.50 vs 止损 4.437，差 1.4%）。**无遗漏成交，账本无需补记。**

> 2026-12-09 复核：`backfill` 当日曾误报 600887 伊利股份在 11-27/11-30/12-01 触发止损——因为用**当前**止损 33.911 去比对历史 K 线，而 33.911 是 12-08 09:30 自动移动止损才上移的（当时是 30.39）。已修复为按 `decision.snapshot` 的修订轨迹还原每个历史日的生效止损（`backfill._plan_at`），修复后结论回到「无需补记」。

## 3. 计划与仓位上限

计划文件：sayu-paper-trader/plans/entry-20261118-defensive.json

- plan_id：entry-20261118-defensive
- 宏观档位：**运行时自动定档**（2026-12-09 起，见下）－ 计划文件的 `macro.regime=防御` 只作兜底默认值
- 候选池：20 只（2026-11-26 从 10 扩到 20，新增 601318 中国平安、601899 紫金矿业、600309 万华化学 三只防御档可买）
- max_positions：10（2026-11-26 从 8 上调）
- 计划 risk：总仓 80%、单票 10%
- 实际生效（防御档取 min）：总仓 30%、单票 5%、单日最多 12 笔、同行业最多 1 只、最低现金 10%
- 进攻档（若切换）：计划总仓 80% 与宏观 80% 取 min → 80%；单票 10%（宏观上限 15%）→ 满仓 8 只即 80%，max_positions=10 只是留 2 只余量，不额外放宽总仓
- 中性档：总仓 60%、单票 10% → 6 只满单票
- 自动切档（2026-12-09 已实现，`papertrader/regime.py`）：
  - 每轮 tick 现算：站上 MA20 且 MA20>MA60 → 进攻；跌破 MA20 且 MA20<MA60 → 防御；其余 → 中性
  - 优先用**当日** macro_snapshot.regime（as_of 是今天且 sources 非空）；指数不可达 → 保持上一轮档位
  - 防抖：收紧（往防御）即时生效；放宽（往进攻）**同一交易日最多一次**
  - 高危约束：存在 severity≥4 且 direction=risk_off 的 open 事件时不得定「进攻」，降为「中性」
  - 每次切换写 `agent_run`（status=`regime_switch`）+ `broadcast`，监控页显示「本轮生效档位」
  - `position` 的止损止盈不随档位变化；**计划文件不被自动改写**，随时可回退
  - CLI：`papertrader.cli regime`（只读）/ `regime --refresh`（用实时指数重新解析并落库）
  - 首次生效：2026-12-09 08:50 防御 → 中性（指数 3639.59 > MA20 3601.14，MA20 < MA60 3720.09 → 中性）
  - Agent 下单只能比运行时档位更保守；提交更激进的档位会被 `macro_regime_loosen` 拒
- 2026-11-20 P0：buy 已强制止盈（plan_take_pct/plan_take_price）+ 百分比归一化（-6→-0.06，12→0.12）；agent dry-run 同步走该硬闸
- 2026-11-20 P1a：position 已加 plan_updated_at/plan_rev_count；agent plan-update --dry-run 支持 backfill/trail_stop/macro_tighten/take_adjust；只审计、不写计划

## 4. 调度（DSH）

| 任务 | 下次/时间 | ID |
|---|---|---|
| 运行模拟盘决策心跳（规则 tick） | 工作日 09:00–14:30 每 30 分钟 | schedule-697a25b4-5725-454a-ace4-891d5c0734a6 |
| 收盘前扫描模拟盘（规则 tick） | 工作日 14:45 | schedule-b07de742-4169-425f-be27-c15ee7db59aa |
| 写模拟盘收盘快照（tick + 发布） | 工作日 15:05 | schedule-c9926178-0664-48e2-a330-d97c332612f8 |
| Agent dry-run 决策 | 2026-11-20 13:00 至 2026-11-23 15:00，工作日 09:00–14:30 每 30 分钟 | schedule-1dfe4947-ab14-49c5-87fb-377138d8161c |
| Agent dry-run 收盘前扫描 | 同一时段 14:45 | schedule-203b40f1-5461-429d-ae74-8d8e146b916e |
| **Agent 主动决策（LLM 决策层）** | 工作日 10:15 / 11:15 / 13:15 | schedule-3ada88b4-7ad2-4e88-a7f6-f61bae5b7273 |
| **开盘前补跑检查** | 工作日 09:15（下次 2026-12-03） | schedule-76302690-3466-4166-b3a0-4aeedd076d74 |
| 检查 SayuStock 模拟盘策略更新 | 每周一 09:00（下次 2026-12-07） | schedule-f3464ae8-63cd-4bf6-87c2-e972d2039b69 |
| P3 切换复盘提醒 | 2026-11-23 15:30 一次性 | schedule-b83eff03-249f-488a-a4f6-5205426bcf2a |

注意：DSH 任务只在 Harness 运行时投递；关机/睡眠会跳过或合并。

## 5. P2 dry-run 状态

- 周期：2026-11-20 13:00 至 2026-11-23 15:00，2 个交易日。
- 只写 agent_run，不写 trade/position/cash/decision；不成交。
- 规则 tick 仍在跑，账户会变；dry-run 提议按当时账户校验。
- 13:00：600519 100 股被 total_exposure 拒（34.1%>30%）。
- 13:30：600036 被 sector_cap 拒；600519 被 total_exposure 拒（34.3%）。
- 14:00/14:30：002415 在修复前曾 would-fill；14:37 补上防御名单硬闸后，002415 已被 macro_defensive_only 拒绝。
- 重要修复（2026-11-20 14:37）：proposal.py 之前漏了“防御档只买 defensive=true”的硬闸；已补上。修复前的 002415 ok=true 记录是旧逻辑，不能当作有效提议。
- 规则引擎的 14:30 决策已正确把 002415/600519 标为 macro_defensive_only。
- **P2 已于 2026-11-23 15:00 结束**，完整复盘见 docs/p2-review.md：
  - 129 条 agent_run：hold 100、blocked 20、ok 4；
  - 拒绝原因：macro_defensive_only 9、sector_cap 6、total_exposure 2、single_exposure 1、not_enough_profit 1；
  - 关键发现：dry-run 没执行 planner.entry_blockers 与 min_score，RSI6/MA20 超限也能过；
  - 结论：切 P3 前必须先做「入场拦截对齐」。

## 6. GitHub 发布

- 每日 15:05：tick 写收盘快照 → scripts/publish_dashboard.sh → 生成 dashboard → 复制 docs/index.html → commit → push。
- 已测试：脚本可 commit/push；最新 commit 以 git log 为准，页面数据时点以 docs/index.html 为准。
- GitHub Pages 已启用，地址见上。
- 仓库 public；dashboard 含账户/持仓/成交/决策，公开可见。

## 7. 上游周检

- 基线：sayu-paper-trader/upstream_state.json
- 上次记录：64db0c1（2026-11-17T20:14:12Z）
- 下次检查：2026-11-23 09:00
- 有更新只报告，确认后才同步；不自动改代码。

## 8. compact 后恢复步骤

1. 读本文件、../AGENTS.md、agent-mode-design.md。
2. 看账户：cd sayu-paper-trader 后跑 python3.12 -m papertrader.cli status --account 默认模拟盘 --md live-status.md
3. 看 dry-run 记录：python3.12 -m papertrader.cli agent runs --limit 20
4. 看调度：调用 schedule_list，确认上表任务仍在。
5. 看发布：git log -3；打开 https://alangrace.github.io/mokou-stock-simulation/ 确认页面。
6. 若用户在 15:05 后问“今天推送了吗”，先看 git log 是否有 dashboard: YYYY-MM-DD 提交。

## 9. 当前待办/边界

- P2 已完成并复盘（docs/p2-review.md）。
- 2026-11-23 15:40 已完成「入场拦截对齐」：proposal.validate 现在调用 planner.entry_blockers，并把 min_score 从软警告改为硬拦截；新增 RSI 超限、评分不足两个测试。
- 2026-11-23 15:40 已确认 P3 参数：单日 Agent 成交 3 笔、与规则 tick 共用 max_daily_trades（12）、不开影子账户。
- 2026-11-23 15:40 已统一「带名称」：agent decision 会自动回填股票名称，engine 指标错误也带名称。
- P1b 已完成（2026-11-23 16:58）：agent plan-update 支持 --execute，但需 SAYU_AGENT_TRADING=1；写入只改计划字段并追加 hold 审计。
- P3 已完成（2026-11-24 09:10）：agent trade --execute 可写库，需 SAYU_AGENT_TRADING=1；单日 Agent 3 笔、与 tick 共用 max_daily_trades、单日 Agent 金额 ≤10% 权益、回撤 2% 熔断；trade 表新增 source 字段并在 dashboard 显示来源。
- 2026-11-26 15:00 打开 Agent 总开关并落地自动移动止损：
  - 新增 `papertrader/switches.py`：环境变量 `SAYU_AGENT_TRADING` 优先，其次读 `data/agent_trading.flag`。**必须落盘**，因为 DSH 定时任务每次心跳都是全新 shell，不继承终端 export。
  - 新增 `agent switch --on/--off`（写/删 flag）与 `agent trail [--execute]`（单票浮盈 ≥+8% 时把止损上移到现价 -3%，单次幅度 ≥2%，仍受 20h 冷却、不得高于现价、不得宽于模式硬止损约束）。
  - `tick` 在开关打开时会自动跑一轮 trail；**只改 position 的计划字段，不产生买卖流水、不动现金**。
  - 开关已置为开启（flag 存在）。当前 7 只持仓浮盈均 <8%，尚无止损被上移。
- 2026-11-26 15:20 接入 LLM 决策层（方案 A 落地）：
  - 新增 schedule「Agent 主动决策」：工作日 10:15 / 11:15 / 13:15 各一轮，跑 `agent context --compact` → 判断 → `agent trade --execute` 或 `agent decision`（**无成交也必须留痕**）。
  - 与规则 tick 错开 15 分钟，避免抢同一批报价；Agent 只做「主动机会」，规则 tick 继续全量巡检。
  - `agent context --compact` 把 89KB 裁到 60KB（候选只留关键指标、历史只留最近 12 条决策/8 条成交），降 token 成本。
  - dashboard 新增「Agent 判断记录」面板：时间 / 状态 / 标的（带名称）/ 结论 / 判断依据，含 `blocked_by` 拦截码。
- 2026-12-02 10:00 加「漏跑回溯」机制（因为 11-27~12-01 三个交易日 Harness 未运行，tick 全跳）：
  - 新增 `papertrader/backfill.py` + `cli backfill [--days ...] [--execute]`：自动识别「有交易日但无快照/无成交/无决策」的日期，用日 K 的 high/low 判断该日是否触及止损/止盈。
  - **只补卖出，不补买入**：漏掉入场只是机会成本；漏掉止损是真实风险敞口。入场还需完整盘中指标，日 K 无法可靠还原。
  - 成交价假设：正常按止损/止盈价；开盘跳空穿过止损则按开盘价（更差）；同日同时触发止损与止盈按先止损（悲观假设）。
  - `trade.source = 'backfill'` 与 rule/agent 区分，便于审计。
  - `tick` 现在会在检测到漏跑交易日时打印一行警告。
  - 新增 schedule「开盘前补跑检查」：工作日 09:15 跑 dry-run，发现应补记的卖出**停下来问人**，不自动执行。
  - 本次实测：11-27、11-30、12-01 三个漏跑日**无任何持仓触及止损/止盈**，无需补记。
- 2026-12-09 08:50 实现「宏观档位运行时自动切换」（补齐设计文档 3.3 的 P3 遗留项）：
  - 新增 `papertrader/regime.py`：实时定档（指数 MA20/MA60）+ 当日宏观快照优先 + 防抖 + 高危事件约束；
  - `ledger` 新增 `regime_state` 表（每账户一行，记录生效档位、来源、生效日、当日放宽标记、理由）；
  - `engine.run_once` 用解析结果算仓位上限（不再读计划静态档位），买点快照写入实际档位与依据；
  - `proposal.validate` 只能比运行时档位更保守，提交更激进的档位按 `macro_regime_loosen` 拒；
  - `agent context` 新增 `regime` 字段；dashboard 头部加档位徽章、今日概览加档位行、计划面板显示「计划默认 vs 本轮生效」；
  - `tick` 非交易时段也会刷新一次档位，保证监控页显示最新判断；
  - 执行 `regime --refresh` 已把默认盘从「防御」切到「中性」：总仓上限 30% → 60%（剩余额度 956 → 300,894 元），单票 5% → 10%；
  - 测试 61 → 68（新增 RegimeTests 7 条：映射 / 实时切换 / 收紧即时 / 放宽防抖 / 高危护栏 / 快照优先 / 数据不可达保持）。
- 2026-12-09 09:30 修复「行情回退链全断」（参照上游 25395d32 的重试与解析思路）：
  - 现象：东财 push2his/push2 全部 `RemoteDisconnected`（TLS 握手成功但服务端空回复，换 header/域名/IP 均无效，是服务端出口封锁）；腾讯 `web.ifzq.gtimg.cn` 被 WAF 拦成 **HTTP 501**。两条回退都断，开盘 tick 会把所有票打成 `no_data`。
  - 修复 1（腾讯双域名）：`web.ifzq.gtimg.cn` → `ifzq.gtimg.cn` 依次尝试，任一成功即用；失败原因逐级累积进异常信息。
  - 修复 2（新浪兜底）：新增 `_sina_kline`（`quotes.sina.cn` 日 K，`scale=240`），作为最后一级回退。实测 20/20 成功、127ms/只。
  - 修复 3（成交量口径）：腾讯对**科创板 688** 返回「股」，主板/创业板/指数返回「手」（对应上游 `_a_share_volume_scale`）。本地统一存「手」，688 需 /100；快照 volume 同口径。
  - 修复 4（回放用分钟线）：`kline(klt=1)` 仍只走东财；回放不受影响。
  - 测试 68 → 76（新增 `MarketFallbackTests` 7 条：双域名切换 / 新浪解析与量纲 / 三级回退顺序 / 全断报错 / 688 量纲 / 板块量纲映射 / 空数据）。
- 2026-12-09 09:35 修复 `backfill` 前视偏差：原 `scan()` 用 position 的**当前**止损比对历史 K 线，导致 600887（12-08 才把止损 30.39 上移到 33.911）在 11-27/11-30/12-01 被误判触发。改为 `_plan_at()` 从 `decision.snapshot` 的 old_plan/new_plan 修订轨迹还原每个历史日的生效止损。修复后 dry-run 结论回到「无需补记」。
- 下一步：观察 1~2 周 P3 成交质量；确认是否调整 Agent 配额或止盈止损策略；候选池三层轮动（进攻 20 / 中性 16 / 防御 10）待实施。
- 15:05 发布依赖 Harness 运行；要每天必推需加 launchd/cron。
- 公开仓库隐私风险未处理；如不能接受，改私有/脱敏。
