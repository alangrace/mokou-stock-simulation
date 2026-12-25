"""净值曲线日期区间功能的回归测试：全量快照嵌入 + 默认最新一个月。"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

os.environ.setdefault("SAYU_PAPER_DB", os.path.join(tempfile.mkdtemp(prefix="sayu-equity-test-"), "test.db"))

from papertrader import dashboard, ledger, report  # noqa: E402


class EquityRangeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.account = ledger.create_account(f"净值区间盘-{os.getpid()}", cash=1_000_000)
        cls.aid = int(cls.account["id"])
        end = date(2026, 12, 24)
        # 造 40 个快照，跨度 60 天（超过默认一个月窗口）
        for i in range(40):
            day = end - timedelta(days=60 - i)
            if day.weekday() >= 5:
                continue
            ledger.write_snapshot(
                account_id=cls.aid, trade_date=day.isoformat(), cash=500_000.0,
                position_value=500_000.0 + i * 100, total_equity=1_000_000.0 + i * 100,
                day_pnl=100.0, total_pnl=i * 100.0,
            )

    def test_collect_returns_all_snapshots(self) -> None:
        data = report.collect(self.account["name"], market=object())
        self.assertLessEqual(len(data["snapshots"]), 10)
        all_rows = ledger.snapshots(self.aid, limit=100000)
        self.assertEqual(len(data["snapshots_all"]), len(all_rows))
        self.assertGreater(len(all_rows), 10)

    def test_script_embeds_all_dates_and_bounds(self) -> None:
        rows = ledger.snapshots(self.aid, limit=100000)
        earliest = min(str(r["trade_date"]) for r in rows)
        latest = max(str(r["trade_date"]) for r in rows)
        default_start = (date.fromisoformat(latest) - timedelta(days=30)).isoformat()
        script = dashboard._equity_script(
            rows, default_start=default_start,
            start_3m=(date.fromisoformat(latest) - timedelta(days=90)).isoformat(),
            earliest=earliest, latest=latest,
        )
        raw = script.split("var SNAPS = ")[1].split(";")[0]
        payload = json.loads(raw)
        self.assertEqual(len(payload), len(rows))
        self.assertEqual(payload[0]["d"], earliest)
        self.assertEqual(payload[-1]["d"], latest)
        self.assertIn(f'DEF_START = "{default_start}"', script)
        self.assertIn('eq-apply', script)
        self.assertIn('data-range', script)
        self.assertNotIn("__SNAPS__", script)
        # 点击必须即时重绘，不能靠带 query 的重载（file:// / 内嵌预览会丢 query）
        self.assertNotIn("location.replace", script)
        self.assertIn("function choose", script)
        self.assertIn("render(n[0], n[1])", script)
        self.assertIn("history.replaceState", script)
        self.assertIn("localStorage", script)

    def test_build_renders_controls_and_default_window(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="sayu-equity-html-"))
        with mock.patch.object(dashboard, "REPORT_DIR", tmp):
            path = dashboard.build(self.account["name"], market=object())
        html = path.read_text(encoding="utf-8")
        for token in ('id="eq-start"', 'id="eq-end"', 'id="eq-apply"',
                      'id="eq-chart"', 'id="eq-info"', 'data-range="1m"',
                      'data-range="3m"', 'data-range="all"', '<script>'):
            self.assertIn(token, html)
        rows = ledger.snapshots(self.aid, limit=100000)
        latest = max(str(r["trade_date"]) for r in rows)
        default_start = (date.fromisoformat(latest) - timedelta(days=30)).isoformat()
        # 服务端兜底 SVG 只画默认窗口，不该把 1 个月前的快照画进去
        self.assertIn(default_start, html)
        self.assertIn("个快照 · " + default_start, html)


if __name__ == "__main__":
    unittest.main()
