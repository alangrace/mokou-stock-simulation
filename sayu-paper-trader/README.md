# sayu-paper-trader · SayuStock 模拟盘功能的独立复刻

这是对 [SayuStock](https://github.com/KimigaiiWuyi/SayuStock) 模拟盘"自主交易"能力的**最小可运行复刻**：

- 纯 Python 3.12 标准库，不依赖 gsuid_core、不依赖 LLM；
- 用 SQLite 做单源账本（账户 / 持仓 / 流水 / 决策 / 快照 / 计划 / 播报）；
- 行情三级回退：东方财富 → 腾讯（`web.ifzq` / `ifzq` 双域名）→ 新浪日 K；成交量统一为「手」（科创板 688 按上游口径换算）；
- 候选池三层轮动：核心层（人定）/ 轮动层（每日全市场重算）/ 持仓层（跟随账本），规则见 [docs/pool-rotation-rules.md](../docs/pool-rotation-rules.md)；
- 宏观档位运行时自动解析（实时指数 MA20/MA60 + 当日快照 + 防抖 + 高危护栏），不再依赖计划里的静态值；
- 用规则化 planner 替代 LLM 决策层，保留同样的**计划字段 + 硬闸 + 原子成交**契约；
- 支持实时心跳（daemon）与历史时点回放（replay）。

> 仅用于模拟盘/工程研究，不构成投资建议，也不接真实券商。

---

## 1. 快速开始

> 需要 Python 3.12+（代码用了 `dataclass(slots=True)`）。本机 `python3` 是 3.9，请用 `python3.12`。

```bash
cd sayu-paper-trader

# 1) 建账（默认 100 万）
python3.12 -m papertrader.cli init --account 默认模拟盘 --cash 1000000

# 2) 载入入场计划
python3.12 -m papertrader.cli plan-load --file plans/entry-20261118-defensive.json

# 3) 预览（非交易时段只写"挂起"决策，不成交）
python3.12 -m papertrader.cli preview --account 默认模拟盘

# 4) 历史回放（用 1 分钟 K 线回到指定时点成交）
python3.12 -m papertrader.cli run --account 回放盘-20261118 \
  --replay --as-of "2026-11-18 10:30" --snapshot

# 5) 实时心跳：等到开盘，每 10 分钟一轮，13:15 退出
python3.12 -m papertrader.cli daemon --account 默认模拟盘 --interval 600 --until 13:15

# 6) 候选池：全市场扫描 / 每日轮动 / 查看三层
python3.12 -m papertrader.cli pool scan
python3.12 -m papertrader.cli pool rotate --dry-run
python3.12 -m papertrader.cli pool list

# 7) 查看状态 / 生成 Markdown 报告 / 生成可视化页面
python3.12 -m papertrader.cli status --account 默认模拟盘 --md live-status.md
python3.12 -m papertrader.cli dashboard --account 默认模拟盘
open reports/dashboard.html
```

定时任务（DSH / cron / launchd 都可以调用）：

```bash
python3.12 -m papertrader.cli tick --account 默认模拟盘
```

`tick` 会自己判断：

- 交易时段：跑一轮决策（成交/写 hold），刷新 dashboard；
- 收盘后（post_close）：写当日净值快照，刷新 dashboard；
- 开盘前 / 午休 / 节假日：直接跳过，只刷新 dashboard。

首次使用回放盘需要先建账并载入计划：

```bash
python3.12 -m papertrader.cli init --account 回放盘-20261118 --cash 1000000
python3.12 -m papertrader.cli plan-load --file plans/entry-20261118-defensive.json \
  --account 回放盘-20261118
```

---

## 2. 命令

| 命令 | 作用 |
|---|---|
| `init` | 创建命名模拟盘（默认 100 万，multi_factor） |
| `plan-load` | 校验并入库存入入场计划 JSON |
| `screen` | 按计划阈值给候选池打分，不下单、不写决策 |
| `preview` | 跑一轮评估；非交易时段写"挂起"决策，不成交 |
| `run` | 跑一轮并成交；`--replay --as-of` 回放历史时点 |
| `daemon` | 等到开盘，按 interval 跑心跳，直到 until，写快照退出 |
| `tick` | 定时任务专用：交易时段跑一轮，收盘后写快照，并刷新 dashboard |
| `dashboard` | 生成自包含的 `reports/dashboard.html` 仪表盘 |
| `status` | 账户/持仓/流水/决策/播报；`--md` 输出 Markdown |
| `snapshot` | 写当日净值快照 |

---

## 3. 入场计划 JSON

最小结构见 [plans/entry-20261118-defensive.json](plans/entry-20261118-defensive.json)：

```json
{
  "plan_id": "entry-20261118-defensive",
  "name": "2026-11-18 防御档入场计划",
  "account": "默认模拟盘",
  "macro": {
    "regime": "防御",
    "note": "上证位于 MA20/MA60 下方，RSI6 超卖，按防御档控制仓位",
    "risk_off_severe": false
  },
  "risk": {
    "initial_cash": 1000000,
    "max_total_exposure_pct": 0.6,
    "max_single_pct": 0.15,
    "max_positions": 6,
    "min_cash_pct": 0.1,
    "max_daily_trades": 12
  },
  "entry": {
    "min_score": 0.2,
    "max_candidates_per_round": 3,
    "max_per_sector": 2,
    "require_above_ma20": true,
    "min_rsi6": 30,
    "max_rsi6": 75,
    "max_change_pct": 7,
    "stop_pct": -0.06,
    "take_pct": 0.12
  },
  "exit": { "score_exit": -0.45 },
  "universe": [
    {
      "code": "601166",
      "name": "兴业银行",
      "sector": "银行",
      "weight": 1.0,
      "defensive": true,
      "thesis": "低估值股份行，股息率提供安全垫；均线多头，作为防御档银行底仓"
    }
  ]
}
```

校验规则（[papertrader/plan.py](papertrader/plan.py)）：

- `macro.regime` 必须是 进攻/中性/防御；
- `macro.note` ≥8 字；
- `entry.stop_pct < 0`，`entry.take_pct > 0`；
- 每只候选必须有 code / name / thesis；
- buy 落库前还必须通过 `validate_buy`：数值止损 + 宏观档位 + 宏观依据；防御档只买 `defensive=true` 的票。

---

## 4. 一轮心跳做了什么

```text
读计划
  ↓
交易时段守卫（非交易时段只写挂起决策）
  ↓
持仓退出：模式硬止损 / 回撤熔断 / 计划止损 / 达目标 99.5% 落袋 / 策略层止盈 / 评分破坏 / T+1
  ↓
自动计划修订：trail_stop / macro_tighten / take_adjust（档位决定逐票止盈目标）
  ↓
候选入场：计划阈值 + 站上 MA20 + RSI 区间 + 涨跌停 + 行业上限 + 单轮名额
  ↓
宏观档位仓位上限（进攻 80/15、中性 60/10、防御 30/5）
  ↓
仓位预算 → 100 股整手 → 费用
  ↓
原子成交：流水 + 现金 + 持仓（含 plan_stop_*）
  ↓
写决策（hold 也写）+ 成交播报
```

---

## 5. 与 SayuStock 的对应关系

| SayuStock | 本复刻 |
|---|---|
| SayuPaperAccount / Position / Trade / Decision / Snapshot | SQLite 同名表 |
| 决策代理 prompt | `planner.score_candidate / entry_blockers / exit_signal` |
| `gate_buy` | `plan.validate_buy` |
| `match_order` | `rules + ledger.record_fill` |
| 30 分钟 cron | `cli.daemon` |
| 成交冒泡 | `ledger.broadcast` + stdout |
| `papertrade_*` 工具 | CLI 子命令（也可被 LLM 调用） |

---

## 6. 回放模式

```bash
python3.12 -m papertrader.cli run --account 回放盘-20261118 \
  --replay --as-of "2026-11-19 10:30"
```

- 成交价：取该时点或之前最近一根 1 分钟 K 线的收盘价；
- 指标：日 K 只用到 `as-of` 前一日，避免未来函数；
- 交易日/时段：按 `as-of` 判断；
- 所有决策/流水标记 `data_source=replay`，播报带 `[回放]` 前缀。

> 回放只能回放**当天**：东财 1 分钟接口只返回当日分时，`--as-of` 写更早的交易日会全部 `no_data`。要回放历史交易日需先补历史分钟线数据源。

---

## 7. 文件

| 文件 | 作用 |
|---|---|
| `papertrader/market.py` | 东财行情客户端 + 腾讯快照/日 K 回退 + TTL 缓存 |
| `papertrader/calendar.py` | 交易日/交易时段 |
| `papertrader/rules.py` | 费用/整手/涨跌停/T+1 |
| `papertrader/indicators.py` | MA/MACD/RSI/ATR/量比/分位 |
| `papertrader/ledger.py` | SQLite 账本与原子成交 |
| `papertrader/plan.py` | 计划校验与硬闸 |
| `papertrader/planner.py` | 规则化决策 |
| `papertrader/engine.py` | 一轮心跳 |
| `papertrader/backfill.py` | 漏跑交易日回溯（补记止损/止盈） |
| `papertrader/report.py` | 文本/Markdown 报告 |
| `papertrader/cli.py` | 命令行入口 |
| `papertrader/dashboard.py` | 自包含 HTML 监控页生成 |
| `reports/*.md` | 生成的状态报告 |
| `reports/dashboard.html` | 监控页（每 30 秒自动刷新） |
| `reports/dashboard.png` | 监控页预览截图 |
| `upstream_state.json` | 上游周检基线（上次看到的 commit） |
| `data/paper.db` | 账本（运行后生成） |

---

## 8. 已知局限

- 规则评分只看技术面，事件/财报/舆情维度弱；生产版建议接 LLM planner（保持同样契约）。
- 按最新价/1 分钟收盘价成交，不模拟排队、滑点、部分成交。
- 漏跑交易日靠 `backfill` 事后补记卖出：用日 K 高低点判断触发，无法还原盘中真实成交价与顺序；同一天止损止盈都触及按先止损处理。
- SQLite 单写者，适合单机低频；多盘高并发建议 PostgreSQL。
- 交易日历是 2026 年静态表；跨年/临时休市需接指数自证或更新表。
- 目前没有自动对账（幽灵仓/缺仓），长期跑建议补每日对账任务。

---

## 9. 可视化监控

```bash
python3.12 -m papertrader.cli dashboard --account 默认模拟盘
open reports/dashboard.html
```

生成的 `reports/dashboard.html` 是**自包含页面**（无 CDN / 无后端），包含：

- 总资产、最新快照盈亏、现金、持仓市值、浮盈、已实现；
- 净值曲线（快照 ≥2 个后显示）：可填**开始/结束日期**筛选任意历史区间，另有「近 1 月 / 近 3 月 / 全部」快捷按钮；不选时默认最新一个月（以最新快照为锚往前 30 天）。点击即前端重绘、不重载页面；区间尽力写进 URL query 与 localStorage，30 秒自动刷新后可恢复选择；页面内嵌全量快照 JSON，无 CDN / 无后端；
- 持仓表（现价、市值、浮盈、计划止损/止盈、距止损）；
- 最近成交、最近决策（含 hold 与硬闸拦截原因）；
- 入场计划与完整候选池。

页面每 30 秒自动刷新；数据由 `tick` 每次运行重写。`reports/dashboard.png` 是 headless Chrome 的预览截图。

## 10. 成交通知

macOS 上，只要本轮有成交，交易引擎会自动弹一条 **Notification Center 通知**：

- 标题「模拟盘成交」，副标题「默认模拟盘 · N 笔」；
- 正文列出入/卖出代码、股数、成交价（有已实现盈亏也会带上）；
- 一轮多笔成交会合并成一条，避免连续弹窗；
- 带系统提示音；
- 默认开启；`SAYU_PAPER_NOTIFY=0` 可关闭；
- 只对实时成交触发，**回放模式不会弹**。

通知优先走 `terminal-notifier`（有独立 bundle id；`brew install terminal-notifier`），失败后回退 **Tkinter 右上角浮层**（10 秒自动消失，不阻塞交易），最后再兜底 **系统提示音 + 语音播报**。

**每次通道尝试都会写 `logs/notify.log`**（时间 / 通道 / 成功失败 / 失败原因），排查「弹窗没出现」先看这个文件。

| 通道 | 依赖 | 失败怎么办 |
|---|---|---|
| terminal-notifier | `brew install terminal-notifier` + 系统通知权限 | 提示「Notifications are turned off」→ 系统设置 > 通知 里允许，或 `tccutil reset UserNotification fr.julienxx.oss.terminal-notifier` |
| Tkinter toast | 图形会话 | `mapped=1` 但实际不上屏（远程桌面/无 GUI 会话）也会返回成功，所以 auto 模式总配提示音 |
| 提示音 + 语音 | `afplay` / `say` | 系统自带，几乎不会失败 |

`SAYU_PAPER_NOTIFY_MODE=auto|toast|dialog|notification|sound` 可强制通道；`SAYU_PAPER_NOTIFY=0` 全关；非 macOS 直接跳过，不影响交易主流程。

> 本机实测：terminal-notifier 3.1.0 已安装，但 macOS 以 ad-hoc 签名关掉了它的通知权限（`Notifications are turned off for this application`，ncprefs flags 里 AllowsNotifications 位为 0），所以当前实际走 **toast + 提示音**；toast 在这台机器的当前会话里 `mapped=1 viewable=1` 却截不到，判断为无 GUI 会话或显示器休眠，实际能看到的是声音。

## 11. 定时任务

DSH 定时任务每 30 分钟调用一次：

```bash
python3.12 -m papertrader.cli tick --account 默认模拟盘
```

`tick` 的行为：

- 交易时段：跑一轮决策，刷新 dashboard；
- 收盘后：写当日净值快照，刷新 dashboard；
- 开盘前 / 午休 / 节假日：跳过，只刷新 dashboard。

当前 DSH 任务：周一到周五 09:00–14:30 每 30 分钟（`BYHOUR=9,10,11,13,14` + `BYMINUTE=0,30`）；另加 14:45 收盘前扫描、15:05 收盘快照。09:00 的触发由 `tick` 自己判断为跳过。

> 注意：DSH 定时任务只在 Harness 运行时投递；关机、睡眠或 Harness 未打开时会跳过/合并到最近一次。

## 12. Agent 模式（P2 dry-run）

DSH 当 LLM 运行时，Python 只做执行/硬闸。

```bash
python3.12 -m papertrader.cli agent context --account 默认模拟盘
python3.12 -m papertrader.cli agent macro list --status open
python3.12 -m papertrader.cli agent macro upsert --json '{"slug":"...","title":"...","severity":4,"direction":"risk_off","status":"open"}'
python3.12 -m papertrader.cli agent macro snapshot --json '{"regime":"防御","phase":"价值相","fed_prob_25bp":0.92}'
python3.12 -m papertrader.cli agent quote --codes 600028,600887
python3.12 -m papertrader.cli agent indicators --code 600028

# P2 dry-run：只校验/记录，不成交
python3.12 -m papertrader.cli agent trade --dry-run --json '{"action":"buy","code":"600900","qty":1000,"plan_stop_pct":-0.06,"plan_take_pct":0.12,"macro_regime":"防御","macro_note":"……","reason":"……"}'
python3.12 -m papertrader.cli agent decision --json '{"action":"hold","code":"600028","score":0.2,"reason":"……"}'
python3.12 -m papertrader.cli agent runs --limit 20

# 总开关：持久化到 data/agent_trading.flag（定时任务每次新 shell 也能读到）
python3.12 -m papertrader.cli agent switch          # 查看状态
python3.12 -m papertrader.cli agent switch --on     # 开启
python3.12 -m papertrader.cli agent switch --off    # 关闭（kill switch）
# 也可用环境变量临时覆盖：export SAYU_AGENT_TRADING=1（环境变量优先于 flag）

# P3：默认仍是 dry-run；--execute 且开关打开才真正成交
export SAYU_AGENT_TRADING=1   # 或已执行 agent switch --on
python3.12 -m papertrader.cli agent trade --execute --json '{"action":"buy","code":"600900","qty":1000,"plan_stop_pct":-0.06,"plan_take_pct":0.12,"macro_regime":"防御","macro_note":"……","reason":"……","score":0.3}'
python3.12 -m papertrader.cli agent trade --execute --json '{"action":"sell","code":"600900","qty":1000,"reason":"触发计划止盈"}'

# 计划修订：默认 dry-run，只有 --execute + SAYU_AGENT_TRADING=1 才会写 position
python3.12 -m papertrader.cli agent plan-update --json '{"code":"600887","revision_type":"trail_stop","plan_stop_price":31.5,"reason":"浮盈后上移止损"}'
python3.12 -m papertrader.cli agent plan-update --json '{"code":"600887","revision_type":"take_adjust","plan_take_price":38,"reason":"突破后上调","evidence":"放量站上MA20"}'
SAYU_AGENT_TRADING=1 python3.12 -m papertrader.cli agent plan-update --execute --json '{"code":"600887","revision_type":"trail_stop","plan_stop_price":31.5,"reason":"浮盈后上移止损"}'

# 漏跑回溯：检查停机期间是否漏了止损/止盈（默认 dry-run）
python3.12 -m papertrader.cli backfill --account 默认模拟盘
python3.12 -m papertrader.cli backfill --account 默认模拟盘 --execute   # 确认后写账本

# 决策上下文（--compact 裁到 ~60KB，省 token）
python3.12 -m papertrader.cli agent context --account 默认模拟盘 --compact

# 自动移动止损：浮盈 ≥+8% 时把止损上移到现价 -3%（只改计划字段，不成交）
python3.12 -m papertrader.cli agent trail             # dry-run
python3.12 -m papertrader.cli agent trail --execute   # 写入（需开关打开）
```

`tick` 在开关打开时会自动跑一轮 `auto_trail_stops`：浮盈 ≥8%、上移幅度 ≥2%、20 小时冷却、不得高于现价、不得宽于模式硬止损，全部通过才写库。

计划修订规则：`backfill` / `trail_stop` / `macro_tighten` / `take_adjust`；20 小时冷却、单次 ≥2% 台阶、止损只上移、不能高于现价、不能宽于模式硬止损、单次止盈上调 ≤20%，每次写入都会追加一条 hold 决策做审计。

P3 限额（Agent 独立配额，规则 tick 不受影响）：

| 限制 | 值 |
|---|---|
| 单日 Agent 成交 | 3 笔 |
| 与规则 tick 共用 | max_daily_trades（计划值 12） |
| 单日 Agent 成交金额 | ≤ 10% 权益 |
| 当日回撤熔断 | 权益跌破初始 × 98% 时停用 |
| 开关 | `agent switch --on/--off`（写 data/agent_trading.flag）；env SAYU_AGENT_TRADING 优先，默认关闭 |

详细设计见 [docs/agent-mode-design.md](../docs/agent-mode-design.md)。P2 dry-run 已于 2026-11-23 结束，复盘见 [docs/p2-review.md](../docs/p2-review.md)。

## 13. 上游周检

每周一 09:00（Asia/Shanghai）检查一次 SayuStock 的模拟盘相关更新：

- 关注路径：`SayuStock/stock_papertrade`、`stock_agent`、`stock_macro`、`utils/database/papertrade_models.py`；
- 基线记录在 [upstream_state.json](upstream_state.json)；
- 有相关新提交时，只输出 commit / 文件 / 变化 / 对本地复刻的影响摘要，**先等确认再改本地**；
- 本地复刻不是原仓库分支，不能直接 merge，按摘要逐项同步。

## 14. 安全

- 纯模拟盘，只写本地 SQLite，不接券商、不发真实委托。
- 行情以东方财富为主，失败时回退腾讯快照/日 K；两者都不可达时拒绝成交，而不是按旧价成交。
- 不要把本项目当作投资建议或实盘交易系统。
