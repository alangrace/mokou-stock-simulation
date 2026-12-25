"""静态可视化仪表盘：把 SQLite 账本渲染成一个自包含 HTML。

设计目标：
- 不依赖 Web 框架 / 前端 CDN，双击 reports/dashboard.html 即可看；
- 每 30 秒自动刷新页面（meta refresh），数据由 papertrader tick 每 30 分钟重写；
- 账户、净值曲线、持仓、成交、决策、入场计划一页看完。
"""

from __future__ import annotations

import html
import json
from datetime import date, datetime, timedelta
from pathlib import Path

from . import ledger, macro, report
from .calendar import session_state
from .config import REPORT_DIR, TZ

CSS = """
:root {
  --bg: #0b1020;
  --panel: #131a2e;
  --panel-2: #18213a;
  --line: #24304d;
  --text: #e6edf7;
  --muted: #93a4c3;
  --accent: #38bdf8;
  --green: #22c55e;
  --red: #ef4444;
  --amber: #f59e0b;
}
* { box-sizing: border-box; }
body {
  margin: 0; padding: 24px;
  background: radial-gradient(1200px 600px at 10% -10%, #16224a 0%, var(--bg) 55%);
  color: var(--text);
  font-family: -apple-system, BlinkMacSystemFont, "SF Pro SC", "PingFang SC", "Microsoft YaHei", sans-serif;
  font-size: 14px;
}
a { color: var(--accent); text-decoration: none; }
.header { display: flex; justify-content: space-between; align-items: flex-end; gap: 16px; flex-wrap: wrap; margin-bottom: 18px; }
.title { font-size: 26px; font-weight: 700; letter-spacing: .5px; }
.subtitle { color: var(--muted); margin-top: 6px; }
.badge { display: inline-block; padding: 3px 9px; border-radius: 999px; font-size: 12px; border: 1px solid var(--line); color: var(--muted); margin-left: 6px; }
.badge.on { color: var(--green); border-color: rgba(34,197,94,.45); background: rgba(34,197,94,.08); }
.badge.off { color: var(--red); border-color: rgba(239,68,68,.45); background: rgba(239,68,68,.08); }
.badge.warn { color: var(--amber); border-color: rgba(245,158,11,.45); background: rgba(245,158,11,.08); }
.btn { display: inline-block; background: var(--panel-2); color: var(--text); border: 1px solid var(--line); padding: 8px 12px; border-radius: 8px; cursor: pointer; font-size: 13px; text-decoration: none; }
.btn:hover { border-color: var(--accent); color: var(--accent); }
.cards { display: grid; grid-template-columns: repeat(6, minmax(0, 1fr)); gap: 12px; margin-bottom: 18px; }
.card { background: linear-gradient(180deg, var(--panel), var(--panel-2)); border: 1px solid var(--line); border-radius: 12px; padding: 14px 16px; }
.card .label { color: var(--muted); font-size: 12px; margin-bottom: 8px; }
.card .value { font-size: 22px; font-weight: 700; font-variant-numeric: tabular-nums; }
.card .sub { color: var(--muted); font-size: 12px; margin-top: 6px; }
.up { color: var(--green); }
.down { color: var(--red); }
.flat { color: var(--muted); }
.grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin-bottom: 16px; }
.panel { background: var(--panel); border: 1px solid var(--line); border-radius: 12px; padding: 16px; margin-bottom: 16px; overflow: hidden; }
.panel h2 { font-size: 15px; margin: 0 0 12px; color: var(--text); font-weight: 600; }
.panel h2 .hint { color: var(--muted); font-weight: 400; font-size: 12px; margin-left: 8px; }
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th, td { padding: 9px 10px; border-bottom: 1px solid var(--line); text-align: right; white-space: nowrap; }
th { color: var(--muted); font-weight: 500; font-size: 12px; }
td.left, th.left { text-align: left; }
tr:last-child td { border-bottom: none; }
tr:hover td { background: rgba(56,189,248,.04); }
.side { display: inline-block; padding: 2px 8px; border-radius: 6px; font-size: 12px; }
.side.buy { color: var(--green); background: rgba(34,197,94,.1); }
.side.sell { color: var(--red); background: rgba(239,68,68,.1); }
.side.hold { color: var(--muted); background: rgba(147,164,195,.1); }
.tag { display: inline-block; padding: 2px 7px; border-radius: 6px; font-size: 11px; color: var(--muted); background: rgba(147,164,195,.08); border: 1px solid var(--line); }
.empty { color: var(--muted); padding: 18px; text-align: center; border: 1px dashed var(--line); border-radius: 8px; }
.plan-line { color: var(--muted); line-height: 1.8; }
.plan-line b { color: var(--text); }
details { margin-top: 10px; }
summary { cursor: pointer; color: var(--accent); font-size: 13px; }
.footer { color: var(--muted); font-size: 12px; line-height: 1.7; margin-top: 8px; }
.mono { font-variant-numeric: tabular-nums; }
.range-bar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 12px; }
.range-bar label { color: var(--muted); font-size: 12px; }
.range-bar input[type="date"] { background: var(--panel-2); color: var(--text); border: 1px solid var(--line); border-radius: 8px; padding: 7px 9px; font-size: 13px; color-scheme: dark; }
.range-bar .btn { padding: 7px 11px; font-size: 12px; }
.range-bar .btn.active { border-color: var(--accent); color: var(--accent); }
.range-info { color: var(--muted); font-size: 12px; margin-top: 8px; }
.range-info b { color: var(--text); }
@media (max-width: 1100px) { .cards { grid-template-columns: repeat(3, 1fr); } .grid { grid-template-columns: 1fr; } }
@media (max-width: 640px) { body { padding: 14px; } .cards { grid-template-columns: repeat(2, 1fr); } }
"""


def _esc(value: object) -> str:
    return html.escape(str(value))


def _money(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:,.2f}"


def _pct(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:+.2f}%"


def _cls(value: float | None) -> str:
    if value is None or value == 0:
        return "flat"
    return "up" if value > 0 else "down"


def _equity_svg(snapshots: list[dict]) -> str:
    rows = sorted(snapshots, key=lambda s: s["trade_date"])
    if not rows:
        return '<div class="empty">暂无净值快照。收盘后 papertrader tick / snapshot 会写入。</div>'
    if len(rows) == 1:
        s = rows[0]
        return (
            '<div class="empty">仅 1 个快照：'
            f'{_esc(s["trade_date"])} · 总资产 {_money(s["total_equity"])} · '
            f'当日 {s["day_pnl"]:+.2f}。明日起积累多个快照后显示曲线。</div>'
        )

    width, height, pad = 900.0, 260.0, 42.0
    values = [float(s["total_equity"]) for s in rows]
    lo, hi = min(values), max(values)
    if hi == lo:
        hi = lo + 1.0
    span = hi - lo
    lo -= span * 0.08
    hi += span * 0.08
    inner_w, inner_h = width - pad * 2, height - pad * 2

    points: list[str] = []
    for i, value in enumerate(values):
        x = pad + (inner_w * i / (len(values) - 1))
        y = pad + inner_h - (value - lo) / (hi - lo) * inner_h
        points.append(f"{x:.1f},{y:.1f}")

    grid = []
    for i in range(5):
        y = pad + inner_h * i / 4
        val = hi - (hi - lo) * i / 4
        grid.append(
            f'<line x1="{pad}" y1="{y:.1f}" x2="{width-pad}" y2="{y:.1f}" stroke="#24304d" stroke-width="1"/>'
            f'<text x="8" y="{y+4:.1f}" fill="#93a4c3" font-size="11">{val:,.0f}</text>'
        )

    first, last = rows[0], rows[-1]
    color = "#22c55e" if values[-1] >= values[0] else "#ef4444"
    dots = "".join(
        f'<circle cx="{p.split(",")[0]}" cy="{p.split(",")[1]}" r="3" fill="{color}"/>'
        for p in points
    )
    return f"""
    <svg viewBox="0 0 {width:.0f} {height:.0f}" width="100%" height="260" role="img" aria-label="净值曲线">
      {''.join(grid)}
      <polyline points="{' '.join(points)}" fill="none" stroke="{color}" stroke-width="2.5" stroke-linejoin="round"/>
      {dots}
      <text x="{pad}" y="{height-12}" fill="#93a4c3" font-size="11">{_esc(first["trade_date"])}</text>
      <text x="{width-pad}" y="{height-12}" fill="#93a4c3" font-size="11" text-anchor="end">{_esc(last["trade_date"])}</text>
      <text x="{width-pad}" y="{pad-14}" fill="#93a4c3" font-size="11" text-anchor="end">单位：元</text>
    </svg>
    """


def _equity_script(
    snapshots_all: list[dict],
    *,
    default_start: str,
    start_3m: str,
    earliest: str,
    latest: str,
) -> str:
    """把全量快照嵌进静态页，前端按开始/结束日期过滤重绘净值曲线。

    点击按钮直接重绘（不重载页面，避免 file:// / 内嵌预览丢 query）；
    再尽力把区间写进 URL query 与 localStorage，使 meta refresh 的 30 秒
    自动刷新后仍能恢复选择。
    """
    payload = [
        {"d": str(s["trade_date"]), "v": round(float(s["total_equity"]), 2),
         "p": round(float(s.get("day_pnl") or 0.0), 2)}
        for s in sorted(snapshots_all, key=lambda s: s["trade_date"])
    ]
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    tmpl = """<script>
(function () {
  var SNAPS = __SNAPS__;
  var DEF_START = "__DEFAULT_START__", START_3M = "__START_3M__";
  var EARLIEST = "__EARLIEST__", LATEST = "__LATEST__";
  var startEl = document.getElementById("eq-start");
  var endEl = document.getElementById("eq-end");
  var chart = document.getElementById("eq-chart");
  var info = document.getElementById("eq-info");
  if (!chart) return;
  function esc(s) { return String(s).replace(/[&<>"]/g, function (c) {
    return c === "&" ? "&amp;" : c === "<" ? "&lt;" : c === ">" ? "&gt;" : "&quot;"; }); }
  function minusDays(d, n) { var t = new Date(d + "T00:00:00Z");
    t.setUTCDate(t.getUTCDate() - n); return t.toISOString().slice(0, 10); }
  function fmt(v) { return Number(v).toLocaleString("zh-CN",
    {minimumFractionDigits: 2, maximumFractionDigits: 2}); }
  function signed(v) { return (v >= 0 ? "+" : "") + fmt(v); }

  function render(s, e) {
    var rows = SNAPS.filter(function (x) { return x.d >= s && x.d <= e; });
    startEl.value = s; endEl.value = e;
    var label = esc(s) + " ~ " + esc(e);
    if (!rows.length) {
      chart.innerHTML = '<div class="empty">所选区间（' + label + '）没有净值快照</div>';
      info.innerHTML = "共 <b>0</b> 个快照 · " + label;
      return;
    }
    if (rows.length === 1) {
      chart.innerHTML = '<div class="empty">仅 1 个快照：' + esc(rows[0].d) +
        ' · 总资产 ' + fmt(rows[0].v) + ' · 当日 ' + signed(rows[0].p) + '</div>';
      info.innerHTML = "共 <b>1</b> 个快照 · " + label;
      return;
    }
    var width = 900, height = 260, pad = 42;
    var values = rows.map(function (x) { return x.v; });
    var lo = Math.min.apply(null, values), hi = Math.max.apply(null, values);
    if (hi === lo) hi = lo + 1;
    var span = hi - lo;
    lo -= span * 0.08; hi += span * 0.08;
    var innerW = width - pad * 2, innerH = height - pad * 2;
    var pts = [], i;
    for (i = 0; i < values.length; i++) {
      var x = pad + innerW * i / (values.length - 1);
      var y = pad + innerH - (values[i] - lo) / (hi - lo) * innerH;
      pts.push([x, y]);
    }
    var grid = [];
    for (i = 0; i < 5; i++) {
      var gy = pad + innerH * i / 4, gv = hi - (hi - lo) * i / 4;
      grid.push('<line x1="' + pad + '" y1="' + gy.toFixed(1) + '" x2="' +
        (width - pad) + '" y2="' + gy.toFixed(1) + '" stroke="#24304d" stroke-width="1"/>' +
        '<text x="8" y="' + (gy + 4).toFixed(1) + '" fill="#93a4c3" font-size="11">' +
        Math.round(gv).toLocaleString("zh-CN") + '</text>');
    }
    var color = values[values.length - 1] >= values[0] ? "#22c55e" : "#ef4444";
    var dots = pts.map(function (p) {
      return '<circle cx="' + p[0].toFixed(1) + '" cy="' + p[1].toFixed(1) +
        '" r="3" fill="' + color + '"/>'; }).join("");
    chart.innerHTML = '<svg viewBox="0 0 900 260" width="100%" height="260" role="img" aria-label="净值曲线">' +
      grid.join("") +
      '<polyline points="' + pts.map(function (p) {
        return p[0].toFixed(1) + "," + p[1].toFixed(1); }).join(" ") +
      '" fill="none" stroke="' + color + '" stroke-width="2.5" stroke-linejoin="round"/>' +
      dots +
      '<text x="' + pad + '" y="' + (height - 12) + '" fill="#93a4c3" font-size="11">' +
        esc(rows[0].d) + '</text>' +
      '<text x="' + (width - pad) + '" y="' + (height - 12) +
        '" fill="#93a4c3" font-size="11" text-anchor="end">' +
        esc(rows[rows.length - 1].d) + '</text>' +
      '<text x="' + (width - pad) + '" y="' + (pad - 14) +
        '" fill="#93a4c3" font-size="11" text-anchor="end">单位：元</text></svg>';
    var diff = values[values.length - 1] - values[0];
    var pct = values[0] ? diff / values[0] * 100 : 0;
    var cls = diff >= 0 ? "up" : "down";
    info.innerHTML = "共 <b>" + rows.length + "</b> 个快照 · " + label +
      " · 区间净值 <span class='" + cls + "'><b>" + signed(diff) +
      "（" + (pct >= 0 ? "+" : "") + pct.toFixed(2) + "%）</b></span>";
  }

  var KEY = "mokou_equity_range";
  // 只做"尽力持久化"：不重载页面。file:// / 内嵌预览对带 query 的 URL 支持不一，
  // 所以点击时必须先即时重绘，再尝试 URL 与 localStorage 让 30 秒自动刷新后能恢复。
  function persist(s, e, useDefault) {
    try {
      var u = new URL(location.href);
      if (useDefault) { u.searchParams.delete("start"); u.searchParams.delete("end"); }
      else { u.searchParams.set("start", s); u.searchParams.set("end", e); }
      history.replaceState(null, "", u.toString());
    } catch (err) {}
    try {
      if (useDefault) localStorage.removeItem(KEY);
      else localStorage.setItem(KEY, s + "|" + e);
    } catch (err) {}
  }
  function normalized(a, b) {
    if (!a && !b) return null;
    if (!b) b = LATEST;
    if (!a) a = minusDays(b, 30);
    if (a > b) { var t = a; a = b; b = t; }
    return [a, b];
  }

  var buttons = Array.prototype.slice.call(document.querySelectorAll("[data-range]"));
  function markActive(s, e) {
    var range = s + "|" + e;
    buttons.forEach(function (btn) {
      var r = btn.getAttribute("data-range");
      var target = r === "1m" ? DEF_START + "|" + LATEST :
        r === "3m" ? START_3M + "|" + LATEST : EARLIEST + "|" + LATEST;
      if (target === range) btn.classList.add("active");
      else btn.classList.remove("active");
    });
  }
  function choose(s, e, useDefault) {
    var n = useDefault ? [DEF_START, LATEST] : (normalized(s, e) || [DEF_START, LATEST]);
    render(n[0], n[1]);
    markActive(n[0], n[1]);
    persist(n[0], n[1], useDefault);
  }

  var p = new URLSearchParams(location.search);
  var picked = normalized(p.get("start") || "", p.get("end") || "");
  if (!picked) {
    try {
      var stored = localStorage.getItem(KEY) || "";
      if (stored) { var parts = stored.split("|"); picked = normalized(parts[0] || "", parts[1] || ""); }
    } catch (err) {}
  }
  var s = picked ? picked[0] : DEF_START, e = picked ? picked[1] : LATEST;
  render(s, e);
  markActive(s, e);
  Array.prototype.forEach.call(document.querySelectorAll("[data-range]"), function (btn) {
    var r = btn.getAttribute("data-range");
    var target = (r === "1m" ? DEF_START + "|" + LATEST :
      r === "3m" ? START_3M + "|" + LATEST : EARLIEST + "|" + LATEST).split("|");
    btn.addEventListener("click", function () {
      if (r === "1m") choose("", "", true);
      else choose(target[0], target[1], false);
    });
  });
  document.getElementById("eq-apply").addEventListener("click", function () {
    var n = normalized(startEl.value, endEl.value);
    if (!n) choose("", "", true); else choose(n[0], n[1], false);
  });
})();
</script>"""
    return (tmpl
            .replace("__SNAPS__", raw)
            .replace("__DEFAULT_START__", default_start)
            .replace("__START_3M__", start_3m)
            .replace("__EARLIEST__", earliest)
            .replace("__LATEST__", latest))


def _positions_table(rows: list[dict]) -> str:
    if not rows:
        return '<div class="empty">当前空仓</div>'
    body = []
    for p in rows:
        price = float(p["current_price"])
        stop = p.get("plan_stop_price")
        take = p.get("plan_take_price")
        dist = ((price - float(stop)) / price * 100) if stop and price else None
        chg = p.get("change_pct")
        day_pnl = p.get("day_pnl")
        chg_cls = _cls(float(chg)) if chg is not None else "flat"
        chg_text = _pct(float(chg)) if chg is not None else "—"
        if day_pnl is None:
            day_cls, day_text = "flat", "—"
        else:
            day_cls, day_text = _cls(float(day_pnl)), f"{float(day_pnl):+,.2f}"
        body.append(
            "<tr>"
            f'<td class="left">{_esc(p["code"])}</td>'
            f'<td class="left">{_esc(p["name"])}</td>'
            f'<td>{int(p["qty"]):,}</td>'
            f'<td>{float(p["avg_cost"]):.3f}</td>'
            f'<td>{price:.3f}</td>'
            f'<td class="{chg_cls}">{chg_text}</td>'
            f'<td class="{day_cls}">{day_text}</td>'
            f'<td>{_money(float(p["market_value"]))}</td>'
            f'<td class="{_cls(float(p["unrealized_pnl"]))}">{float(p["unrealized_pnl"]):+,.2f}</td>'
            f'<td class="{_cls(float(p["unrealized_pnl_pct"]))}">{_pct(float(p["unrealized_pnl_pct"]))}</td>'
            f'<td>{stop if stop else "—"}</td>'
            f'<td>{take if take else "—"}</td>'
            f'<td class="{"down" if dist is not None and dist < 5 else "flat"}">{_pct(dist) if dist is not None else "—"}</td>'
            "</tr>"
        )
    return (
        '<div class="table-wrap"><table><thead><tr>'
        '<th class="left">代码</th><th class="left">名称</th><th>股数</th><th>成本</th><th>现价</th>'
        '<th>今日涨跌</th><th>今日盈亏</th>'
        '<th>市值</th><th>浮盈</th><th>收益率</th><th>计划止损</th><th>计划止盈</th><th>距止损</th>'
        '</tr></thead><tbody>' + "".join(body) + "</tbody></table></div>"
    )


def _trades_table(rows: list[dict]) -> str:
    if not rows:
        return '<div class="empty">暂无成交</div>'
    body = []
    for t in rows:
        side = "buy" if t["side"] == "buy" else "sell"
        side_text = "买入" if side == "buy" else "卖出"
        source = str(t.get("source") or "rule")
        source_text = "Agent" if source == "agent" else "规则"
        body.append(
            "<tr>"
            f'<td class="left">{_esc(t["executed_at"][5:19])}</td>'
            f'<td class="left"><span class="side {side}">{side_text}</span></td>'
            f'<td class="left">{_esc(t["name"])} ({_esc(t["code"])})</td>'
            f'<td class="left">{source_text}</td>'
            f'<td>{int(t["qty"]):,}</td>'
            f'<td>{float(t["price"]):.3f}</td>'
            f'<td>{_money(float(t["amount"]))}</td>'
            f'<td>{float(t["fee"]):.2f}</td>'
            f'<td class="{_cls(float(t["realized_pnl"]))}">{float(t["realized_pnl"]):+,.2f}</td>'
            f'<td class="left">{_esc(t["reason"][:60])}</td>'
            "</tr>"
        )
    return (
        '<div class="table-wrap"><table><thead><tr>'
        '<th class="left">时间</th><th class="left">方向</th><th class="left">标的</th>'
        '<th class="left">来源</th><th>股数</th>'
        '<th>价格</th><th>金额</th><th>费用</th><th>已实现盈亏</th><th class="left">原因</th>'
        '</tr></thead><tbody>' + "".join(body) + "</tbody></table></div>"
    )


def _decisions_table(rows: list[dict]) -> str:
    if not rows:
        return '<div class="empty">暂无决策</div>'
    body = []
    for d in rows[:24]:
        action = str(d["action"])
        tone = "buy" if action == "buy" else "sell" if action == "sell" else "hold"
        body.append(
            "<tr>"
            f'<td class="left">{_esc(d["created_at"][5:19])}</td>'
            f'<td class="left"><span class="side {tone}">{_esc(action)}</span></td>'
            f'<td class="left">{_esc(d["code"] or "—")}</td>'
            f'<td class="{_cls(float(d["score"]))}">{float(d["score"]):+.2f}</td>'
            f'<td class="left">{_esc(d["blocked_by"] or "—")[:46]}</td>'
            f'<td class="left">{_esc(d["reason"][:120])}</td>'
            "</tr>"
        )
    return (
        '<div class="table-wrap"><table><thead><tr>'
        '<th class="left">时间</th><th class="left">动作</th><th class="left">代码</th><th>score</th>'
        '<th class="left">拦截</th><th class="left">理由</th>'
        '</tr></thead><tbody>' + "".join(body) + "</tbody></table></div>"
    )


_AGENT_STATUS_TEXT = {
    "dry_run_hold": "持有",
    "dry_run_signal": "信号",
    "dry_run_ok": "通过",
    "dry_run_blocked": "拒绝",
    "agent_trade_blocked": "拒绝",
    "plan_dry_run_ok": "修订通过",
    "plan_dry_run_blocked": "修订拒绝",
    "plan_write_blocked": "修订拒绝",
    "plan_applied": "修订写入",
    "trail_applied": "止损上移",
    "hold": "持有",
    "ok": "记录",
}


def _agent_decision_text(record: dict) -> tuple[str, str, str]:
    """把 agent_run.decision_json 压成（标的, 结论, 依据）三列。"""
    raw = record.get("decision_json") or "{}"
    try:
        payload = json.loads(raw) if isinstance(raw, str) else dict(raw)
    except (TypeError, ValueError):
        return "—", "—", str(raw)[:160]
    proposal = payload.get("proposal") or payload.get("decision") or payload or {}
    result = payload.get("result") or {}
    code = str(result.get("code") or proposal.get("code") or "")
    name = str(result.get("name") or proposal.get("name") or "")
    if not name:
        name = ""
    target = f"{name} ({code})" if name and code else (code or name or "—")
    action = str(proposal.get("action") or result.get("action") or proposal.get("revision_type") or "")
    if result.get("applied"):
        verdict = "已写入"
    elif result and not result.get("ok", True):
        verdict = "拒绝"
    elif action == "buy":
        verdict = "买入"
    elif action == "sell":
        verdict = "卖出"
    elif action:
        verdict = action
    else:
        verdict = "—"
    blocked = str(result.get("blocked_by") or "")
    reason = str(result.get("reason") or proposal.get("reason") or "")
    if blocked:
        reason = f"[{blocked}] {reason}"
    elif not reason:
        reason = str(proposal.get("thesis") or "")
    return target, verdict, reason


def _agent_runs_table(rows: list[dict]) -> str:
    if not rows:
        return (
            '<div class="empty">暂无 Agent 决策记录。开关打开后，每轮 '
            "<code>agent decision</code> / <code>agent trade</code> / <code>agent trail</code> "
            "都会写到这里。</div>"
        )
    body = []
    for record in rows[:24]:
        target, verdict, reason = _agent_decision_text(record)
        status = str(record.get("status") or "")
        status_text = _AGENT_STATUS_TEXT.get(status, status or "—")
        tone = "down" if "拒绝" in status_text or "拒绝" in verdict else "up"
        body.append(
            "<tr>"
            f'<td class="left">{_esc(str(record.get("started_at") or "")[5:19])}</td>'
            f'<td class="left"><span class="side {tone}">{_esc(status_text)}</span></td>'
            f'<td class="left">{_esc(target)}</td>'
            f'<td class="left">{_esc(verdict)}</td>'
            f'<td class="left">{_esc(reason[:180])}</td>'
            "</tr>"
        )
    return (
        '<div class="table-wrap"><table><thead><tr>'
        '<th class="left">时间</th><th class="left">状态</th><th class="left">标的</th>'
        '<th class="left">结论</th><th class="left">判断依据</th>'
        '</tr></thead><tbody>' + "".join(body) + "</tbody></table></div>"
    )




def _pool_panel(pool_info: dict | None) -> str:
    """三层候选池面板：核心层（人定）/ 轮动层（每日重算）/ 持仓层。"""
    if not pool_info:
        return ''
    caps = pool_info.get("bucket_caps") or {}
    floors = pool_info.get("bucket_floors") or {}
    counts = pool_info.get("bucket_counts") or {}
    core = pool_info.get("core") or []
    rotation = pool_info.get("rotation") or []
    holdings = pool_info.get("holdings") or []

    def table(items: list[dict], *, show_score: bool, show_expiry: bool) -> str:
        if not items:
            return '<div class="empty">（空）</div>'
        body = []
        for item in items:
            cells = (
                f'<td class="left">{_esc(str(item.get("code") or ""))}</td>'
                f'<td class="left">{_esc(str(item.get("name") or ""))}</td>'
                f'<td class="left">{_esc(str(item.get("sector") or "—"))}</td>'
                f'<td class="left">{_esc(str(item.get("bucket") or "—"))}</td>'
            )
            if show_score:
                score = item.get("score")
                cells += f'<td>{score:+.2f}</td>' if isinstance(score, (int, float)) else '<td>—</td>'
            if show_expiry:
                cells += f'<td class="left">{_esc(str(item.get("entered_on") or "—"))}</td>'
                cells += f'<td class="left">{_esc(str(item.get("expires_on") or "—"))}</td>'
            body.append(f"<tr>{cells}</tr>")
        head = ('<th class="left">代码</th><th class="left">名称</th>'
                '<th class="left">行业</th><th class="left">桶</th>')
        if show_score:
            head += "<th>评分</th>"
        if show_expiry:
            head += '<th class="left">入池</th><th class="left">到期</th>'
        return (
            '<div class="table-wrap"><table><thead><tr>' + head +
            "</tr></thead><tbody>" + "".join(body) + "</tbody></table></div>"
        )

    cap_text = " / ".join(
        f"{k} {counts.get(k, 0)}/{v}" for k, v in caps.items()
    )
    floor_text = " / ".join(f"{k} {v:.2f}" for k, v in floors.items())
    total_cap = sum(caps.values()) if caps else 0
    return f"""
    <details open>
      <summary>三层候选池（引擎实际遍历 {int(pool_info.get("effective") or 0)} 只）</summary>
      <div class="hint">轮动层三桶并存（<b>上限不是目标</b>，达标不足就少进，绝不降门槛凑数）：{_esc(cap_text)}
      ，合计上限 {total_cap}｜分数门槛：{_esc(floor_text)}｜同行业最多 {int(pool_info.get("max_per_sector") or 2)} 只（跨桶全局计数）</div>
      <h4>轮动层 {len(rotation)} 只（每日重算，20 个交易日后自动出池重新竞标）</h4>
      {table(rotation, show_score=True, show_expiry=True)}
      <h4>核心层 {len(core)} 只（人定，不轮动）</h4>
      {table(core, show_score=False, show_expiry=False)}
      <h4>持仓层 {len(holdings)} 只（跟随账本，清仓才退出）</h4>
      {table(holdings, show_score=False, show_expiry=False)}
    </details>
    """

def _plan_panel(plan: dict | None, regime_info: dict | None = None) -> str:
    if not plan:
        return '<div class="empty">未加载入场计划</div>'
    info = regime_info or {}
    p = plan["payload"]
    macro = p["macro"]
    risk = p["risk"]
    entry = p["entry"]
    # 计划文件里的 universe 是 2026-11-18 建池时的历史名单（20 只），
    # 2026-12-11 起决策不再遍历它——实际候选集是三层池（上方「候选池（三层）」面板）。
    # 这里仍然列出来只为透明/可追溯，标题必须写明「已不参与决策」。
    legacy_universe = p.get("universe") or []
    rows = []
    for c in legacy_universe:
        rows.append(
            "<tr>"
            f'<td class="left">{_esc(c["code"])}</td>'
            f'<td class="left">{_esc(c["name"])}</td>'
            f'<td class="left">{_esc(c.get("sector", ""))}</td>'
            f'<td>{float(c.get("weight", 1.0)):.2f}</td>'
            f'<td>{float(c.get("stop_pct", entry["stop_pct"])):.1%}</td>'
            f'<td>{float(c.get("take_pct", entry["take_pct"])):.1%}</td>'
            f'<td class="left">{_esc(c.get("thesis", ""))}</td>'
            "</tr>"
        )
    core = p.get("core_universe") or []
    return f"""
    <div class="plan-line">
      <div><b>{_esc(p["name"])}</b>（{_esc(p["plan_id"])}）· 状态 {_esc(plan["status"])}</div>
      <div>计划默认档位：<b>{_esc(macro["regime"])}</b> — {_esc(macro["note"])}</div>
      <div>本轮生效档位：<b>{_esc(info.get("regime") or macro["regime"])}</b>
        <span class="hint">计划默认 {_esc(macro["regime"])} · 实时指数 {_esc(info.get("live") or "—")} · 来源 {_esc(info.get("source") or "—")} · 更新 {_esc(info.get("effective_date") or "—")}</span>
        {f'<div class="hint">{_esc(info.get("reason"))}</div>' if info.get("reason") else ""}</div>
      <div>风险预算：总仓 ≤ {float(risk["max_total_exposure_pct"]):.0%}，单票 ≤ {float(risk["max_single_pct"]):.0%}，
      最多 {int(risk["max_positions"])} 只，最低现金 {float(risk["min_cash_pct"]):.0%}</div>
      <div>入场阈值：score ≥ {float(entry["min_score"]):.2f} · 站上 MA20 · RSI6 {float(entry["min_rsi6"]):.0f}~{float(entry["max_rsi6"]):.0f}
      · 单轮最多 {int(entry.get("max_candidates_per_round", 3))} 只 · 同行业最多 {int(entry.get("max_per_sector", 2))} 只</div>
      <div>候选集：<b>三层池</b>（核心层 {len(core)} 只 ∪ 轮动层每日重算 ∪ 持仓层）——见上方「候选池（三层）」面板</div>
    </div>
    <details>
      <summary>计划文件里的历史候选名单（{len(legacy_universe)} 只，<b>已不参与决策</b>，仅存档追溯）</summary>
      <div class="hint">2026-11-18 建池时的名单。2026-12-11 起决策改用三层池，此表只用于回看当初为什么选这些票。</div>
      <div class="table-wrap"><table><thead><tr>
      <th class="left">代码</th><th class="left">名称</th><th class="left">行业</th><th>权重</th><th>止损</th><th>止盈</th><th class="left">入场逻辑</th>
      </tr></thead><tbody>{''.join(rows)}</tbody></table></div>
    </details>
    """


def build(account_name: str, market=None) -> Path:
    data = report.collect(account_name, market)
    acc = data["account"]
    view = data["view"]
    snapshots = data["snapshots"]
    snapshots_all = data.get("snapshots_all") or snapshots
    latest = snapshots[0] if snapshots else None
    # 净值曲线区间：默认最新一个月（以最新快照日为锚往前 30 天）
    all_sorted = sorted(snapshots_all, key=lambda s: s["trade_date"])
    earliest_day = str(all_sorted[0]["trade_date"]) if all_sorted else ""
    latest_day = str(all_sorted[-1]["trade_date"]) if all_sorted else ""
    anchor = date.fromisoformat(latest_day) if latest_day else datetime.now(TZ).date()
    default_start = (anchor - timedelta(days=30)).isoformat()
    start_3m = (anchor - timedelta(days=90)).isoformat()
    default_rows = [s for s in all_sorted if default_start <= str(s["trade_date"]) <= latest_day]
    equity_script = _equity_script(
        all_sorted, default_start=default_start, start_3m=start_3m,
        earliest=earliest_day, latest=latest_day,
    )
    equity_controls = f"""
    <div class="range-bar">
      <label for="eq-start">开始</label>
      <input type="date" id="eq-start" min="{_esc(earliest_day)}" max="{_esc(latest_day)}">
      <label for="eq-end">结束</label>
      <input type="date" id="eq-end" min="{_esc(earliest_day)}" max="{_esc(latest_day)}">
      <button class="btn" id="eq-apply" type="button">应用</button>
      <button class="btn" data-range="1m" type="button">近 1 月</button>
      <button class="btn" data-range="3m" type="button">近 3 月</button>
      <button class="btn" data-range="all" type="button">全部</button>
    </div>
    <div id="eq-chart">{_equity_svg(default_rows)}</div>
    <div class="range-info" id="eq-info">共 <b>{len(default_rows)}</b> 个快照 · {_esc(default_start)} ~ {_esc(latest_day)}</div>
    """
    state = session_state()
    generated = datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")
    plan = data.get("plan") or {}
    plan_payload = plan.get("payload") or {}
    plan_risk = plan_payload.get("risk") or {}
    pool_info: dict = {}
    if plan_payload:
        from . import pool as pool_mod

        try:
            pool_info = pool_mod.summary(int(acc["id"]), plan_payload)
            pool_info["max_per_sector"] = pool_mod.MAX_PER_SECTOR
        except Exception:  # noqa: BLE001 - 监控页不能因池子异常而整体失败
            pool_info = {}
    min_cash_pct = float(plan_risk.get("min_cash_pct", 0.0))
    max_positions = int(plan_risk.get("max_positions", 0))

    from . import switches

    agent_on = switches.agent_trading_enabled()
    agent_badge_class = "on" if agent_on else "off"
    agent_badge_text = "Agent 交易 开启" if agent_on else "Agent 交易 关闭"
    agent_switch_hint = (
        "agent switch --on 已开启：定时 tick 会自动移动止损，Agent 可受控下单"
        if agent_on
        else "agent switch --on 可开启；当前只做规则交易"
    )

    regime_info = data.get("regime") or {}
    plan_regime = str((plan_payload.get("macro") or {}).get("regime") or "")
    if regime_info.get("regime") == "防御":
        regime_badge_class = "off"
    elif regime_info.get("regime") == "进攻":
        regime_badge_class = "on"
    else:
        regime_badge_class = ""
    regime_hint = (
        f"生效 {regime_info.get('regime')}（计划默认 {plan_regime or '—'}，"
        f"实时指数 {regime_info.get('live') or '—'}，来源 {regime_info.get('source') or '—'}）："
        f"总仓 ≤ {float(regime_info.get('cap_total', 0)):.0%}、单票 ≤ {float(regime_info.get('cap_single', 0)):.0%}"
    )

    agent_runs = macro.list_agent_runs(limit=40, account_id=int(acc["id"]))

    today = datetime.now(TZ).date().isoformat()
    all_decisions = ledger.recent_decisions(int(acc["id"]), limit=200)
    today_decisions = [d for d in all_decisions if d["created_at"][:10] == today]

    day_pnl = float(latest["day_pnl"]) if latest else 0.0
    day_pnl_pct = (day_pnl / float(acc["initial_cash"]) * 100) if acc["initial_cash"] else 0.0
    total_pnl = float(view["total_equity"]) - float(acc["initial_cash"])
    total_pnl_pct = (total_pnl / float(acc["initial_cash"]) * 100) if acc["initial_cash"] else 0.0
    session_class = "on" if state.is_open else "off"
    session_text = state.label

    cards = f"""
    <div class="cards">
      <div class="card"><div class="label">总资产（实时估值）</div>
        <div class="value">{_money(float(view["total_equity"]))}</div>
        <div class="sub {_cls(total_pnl)}">{total_pnl:+,.2f}（{_pct(total_pnl_pct)}）</div></div>
      <div class="card"><div class="label">最新快照盈亏</div>
        <div class="value {_cls(day_pnl)}">{day_pnl:+,.2f}</div>
        <div class="sub">{_esc(latest["trade_date"] + " · " + latest["created_at"][11:16]) if latest else "暂无快照"}</div></div>
      <div class="card"><div class="label">现金</div>
        <div class="value">{_money(float(view["cash"]))}</div>
        <div class="sub">最低现金 {min_cash_pct:.0%}</div></div>
      <div class="card"><div class="label">持仓市值</div>
        <div class="value">{_money(float(view["position_value"]))}</div>
        <div class="sub">{int(view["position_count"])} 只持仓</div></div>
      <div class="card"><div class="label">持仓浮盈</div>
        <div class="value {_cls(float(view["unrealized_pnl"]))}">{float(view["unrealized_pnl"]):+,.2f}</div>
        <div class="sub">相对成本（含买入费用）</div></div>
      <div class="card"><div class="label">已实现盈亏</div>
        <div class="value {_cls(float(view["realized_pnl"]))}">{float(view["realized_pnl"]):+,.2f}</div>
        <div class="sub">principal − initial_cash</div></div>
    </div>
    """

    html_doc = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta http-equiv="refresh" content="30">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Mokou 模拟盘监控 · {_esc(acc["name"])}</title>
<style>{CSS}</style>
</head>
<body>
  <div class="header">
    <div>
      <div class="title">Mokou 模拟盘监控</div>
      <div class="subtitle">
        {_esc(acc["name"])} · id={int(acc["id"])} · 策略 {_esc(acc["strategy"])}
        <span class="badge {session_class}">{_esc(session_text)}</span>
        <span class="badge">{_esc(acc["mode"])}</span>
        <span class="badge {regime_badge_class}" title="{_esc(regime_hint)}">宏观 {_esc(regime_info.get("regime") or "—")}</span>
        <span class="badge {agent_badge_class}" title="agent switch：{_esc(agent_switch_hint)}">{_esc(agent_badge_text)}</span>
      </div>
    </div>
    <div style="text-align:right">
      <div class="subtitle">数据时点 {_esc(data["as_of"])}</div>
      <div class="subtitle">页面生成 {_esc(generated)} · 每 30 秒自动刷新</div>
      <a class="btn" href="" title="只重新加载当前 HTML；行情与账本由 papertrader tick 每 30 分钟重写">重新加载</a>
    </div>
  </div>

  {cards}

  <div class="grid">
    <div class="panel">
      <h2>净值曲线 <span class="hint">来自每日快照 · 可选开始/结束日期，不选默认最新一个月</span></h2>
      {equity_controls}
    </div>
    <div class="panel">
      <h2>今日概览</h2>
      <div class="plan-line">
        <div>今日成交：<b>{sum(1 for t in data["trades"] if t["executed_at"][:10] == datetime.now(TZ).date().isoformat())}</b> 笔</div>
        <div>今日决策：<b>{len(today_decisions)}</b> 条（含 hold）</div>
        <div>持仓数：<b>{int(view["position_count"])}</b> / {max_positions}</div>
        <div>当前仓位：<b>{(float(view["position_value"]) / float(view["total_equity"]) * 100) if view["total_equity"] else 0:.1f}%</b>
          <span class="hint">/ 上限 {regime_info.get("cap_total", 0):.0%}（{_esc(regime_info.get("regime") or "—")}档）</span></div>
        <div>生效档位：<b>{_esc(regime_info.get("regime") or "—")}</b>
          <span class="hint">计划默认 {_esc(regime_info.get("plan") or "—")} · 实时指数 {_esc(regime_info.get("live") or "—")} · 来源 {_esc(regime_info.get("source") or "—")}</span></div>
        <div>最近成交：<b>{_esc(data["trades"][0]["executed_at"][5:19]) if data["trades"] else "—"}</b></div>
        <div>最近决策：<b>{_esc(data["decisions"][0]["created_at"][5:19]) if data["decisions"] else "—"}</b></div>
      </div>
    </div>
  </div>

  <div class="panel">
    <h2>持仓 <span class="hint">现价自动取东方财富；计划止损/止盈来自买入快照</span></h2>
    {_positions_table(view["positions"])}
  </div>

  <div class="panel">
    <h2>最近成交</h2>
    {_trades_table(data["trades"][:12])}
  </div>

  <div class="panel">
    <h2>Agent 判断记录 <span class="hint">模型提议 / 计划修订 / 自动止损，含拦截原因</span></h2>
    {_agent_runs_table(agent_runs)}
  </div>

  <div class="panel">
    <h2>最近决策 <span class="hint">含 hold 与硬闸拦截原因</span></h2>
    {_decisions_table(all_decisions)}
  </div>

  <div class="panel">
    <h2>候选池（三层）</h2>
    {_pool_panel(pool_info)}
  </div>

  <div class="panel">
    <h2>入场计划</h2>
    {_plan_panel(data["plan"], regime_info)}
  </div>

  <div class="footer">
    数据源：本地 SQLite（{_esc(acc["name"])}）+ 东方财富公开行情（失败时腾讯快照/日 K 回退）。仅为模拟盘，不构成投资建议。<br>
    刷新逻辑：papertrader tick 每 30 分钟写库并重写本页；浏览器每 30 秒重新加载。若数据时点未变，说明最近一次 tick 还没跑或非交易时段。
  </div>
{equity_script}
</body>
</html>
"""
    path = REPORT_DIR / "dashboard.html"
    tmp = path.with_suffix(".html.tmp")
    tmp.write_text(html_doc, encoding="utf-8")
    tmp.replace(path)  # 原子替换，避免浏览器刷新时读到写了一半的页面
    return path
