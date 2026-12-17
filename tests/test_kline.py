# -*- coding: utf-8 -*-
"""K线：最近 N 根日线（前复权，开高低收、涨跌幅、成交量）+ 5/10/20 日均线的当前值。回执要紧凑：默认 5 根，三百字以内。
数据全是编的。"""
import os
import shutil
import tempfile
from datetime import date, timedelta

import mcp_server
from ashare_sim import config, marketdata
from .fakes import SimCase
from .test_profile import no_six_digits


def make_bars(n, last="2026-12-07", start=10.0, step=0.1, vol=123456.0):
    """n 根编出来的日线，收盘价从 start 起每根涨 step；日期按自然日往回排（日期是不是交易日这里不要紧）。"""
    end = date.fromisoformat(last)
    out = []
    for i in range(n):
        c = round(start + step * i, 3)
        out.append({"date": (end - timedelta(days=n - 1 - i)).isoformat(), "open": c - 0.05,
                    "close": c, "high": c + 0.1, "low": c - 0.2, "volume": vol})
    return out


class KlineCase(SimCase):
    def setUp(self):
        super().setUp()
        self.boards.bars["609001"] = {"name": "示例甲", "bars": make_bars(30)}

    def calls(self):
        return [c for c in self.boards.calls if c[0] == "bars"]


class TestKline(KlineCase):
    def test_default_five_bars_and_moving_averages(self):
        out = self.run_cmd("K线 609001")
        lines = out.splitlines()
        # 收盘 10.0 … 12.9：MA5 = 12.7，MA10 = 12.45，MA20 = 11.95
        self.assertEqual(lines[0], "示例甲(609001) 日线·前复权（12-07 盘中 10:00）")
        self.assertEqual(lines[1], "  MA5 12.70 MA10 12.45 MA20 11.95")
        self.assertEqual(lines[2], "  开/高/低/收 涨跌 量")
        self.assertEqual(lines[3], "  12-03 12.45/12.60/12.30/12.50 +0.81% 12.3万手")
        self.assertEqual(lines[-1], "  12-07 12.85/13.00/12.70/12.90 +0.78% 12.3万手")
        self.assertEqual(len(lines), 8)
        self.assertLessEqual(len(out), 320)          # 价格是五位数（12.45）时三百出头，四位数时三百以内

    def test_aliases(self):
        out = self.run_cmd("K线 609001")
        for cmd in ("kline 609001", "k线 609001", "KLINE sh609001", "线 609001", "日线 609001", "K线 609001 日"):
            self.assertEqual(self.run_cmd(cmd), out, cmd)

    def test_count(self):
        out = self.run_cmd("K线 609001 10")
        self.assertEqual(len(out.splitlines()), 13)
        self.assertEqual(self.run_cmd("kline 609001 日 10"), out)
        self.assertEqual(self.run_cmd("kline 609001 10 day"), out)
        self.assertEqual(len(self.run_cmd("K线 609001 60").splitlines()), 3 + 30)   # 只有 30 根就给 30 根
        for bad in ("0", "61", "abc", "５", "-3", "10 10", "日 日"):
            self.assertIn("用法", self.run_cmd("K线 609001 " + bad), bad)

    def test_one_fetch_serves_every_count(self):
        self.run_cmd("K线 609001")
        self.run_cmd("K线 609001 60")
        self.assertEqual(self.calls(), [("bars", "609001", marketdata.KLINE_FETCH)])

    def test_only_daily(self):
        for p in ("周", "周线", "week", "月", "month", "分钟", "60m"):
            self.assertIn("只有日线", self.run_cmd("K线 609001 " + p), p)
        self.assertEqual(self.calls(), [])

    def test_volume_below_ten_thousand_lots(self):
        self.boards.bars["609001"]["bars"][-1]["volume"] = 8765.0
        self.assertTrue(self.run_cmd("K线 609001").endswith("+0.78% 8765手"))

    def test_few_bars(self):
        self.boards.bars["009002"] = {"name": "示例乙", "bars": make_bars(3)}
        out = self.run_cmd("K线 009002")
        lines = out.splitlines()
        self.assertEqual(lines[1], "  MA5 — MA10 — MA20 —")
        self.assertEqual(lines[3], "  12-05 9.95/10.10/9.80/10.00 — 12.3万手")       # 第一根没有前一天，不算涨跌
        self.assertEqual(len(lines), 6)

    def test_etf_uses_three_decimals(self):
        self.boards.bars["509901"] = {"name": "示例ETF", "bars": make_bars(25, start=1.0, step=0.001)}
        out = self.run_cmd("K线 509901 1")
        self.assertIn("MA5 1.022", out)
        self.assertIn("  12-07 0.974/1.124/0.824/1.024 +0.10%", out)

    def test_labels(self):
        self.at("2026-12-07 16:00")
        self.assertIn("日线·前复权（12-07 收盘）", self.run_cmd("K线 609001"))
        self.boards.bars["009003"] = {"name": "示例丙", "bars": make_bars(30, last="2026-12-04")}
        self.at("2026-12-07 09:00")                       # 开盘前：最后一根是上周五
        self.assertIn("日线·前复权（12-04 收盘）", self.run_cmd("K线 009003"))

    def test_unknown_code(self):
        self.assertEqual(self.run_cmd("K线 009001"), "查无此代码：009001")

    def test_checked_before_asking_anyone(self):
        self.assertIn("用法", self.run_cmd("K线"))
        for bad in ("12345", "abcdef", "609001/x", "609001%2F", "６０９００１"):
            self.assertIn("6 位数字", self.run_cmd("K线 " + bad), bad)
        self.assertIn("指数", self.run_cmd("K线 sh000001"))
        self.assertEqual(self.boards.calls, [])


class TestKlineCache(KlineCase):
    def test_cached_a_few_minutes_in_session(self):
        self.run_cmd("K线 609001")
        self.at("2026-12-07 10:02")
        self.run_cmd("K线 609001")
        self.assertEqual(len(self.calls()), 1)
        self.at("2026-12-07 10:04")
        self.run_cmd("K线 609001")
        self.assertEqual(len(self.calls()), 2)

    def test_after_close_cached_until_next_open(self):
        self.at("2026-12-07 16:00")
        self.run_cmd("K线 609001")
        self.at("2026-12-08 09:20")
        self.run_cmd("K线 609001")
        self.assertEqual(len(self.calls()), 1)
        self.at("2026-12-08 09:31")
        self.run_cmd("K线 609001")
        self.assertEqual(len(self.calls()), 2)

    def test_own_cache_file_and_shared_dir(self):
        self.run_cmd("K线 609001")
        self.assertTrue(os.path.exists(os.path.join(self.home, marketdata.KLINE_CACHE)))
        self.assertFalse(os.path.exists(os.path.join(self.home, marketdata.CACHE)))
        shared = tempfile.mkdtemp(prefix="ashare-sim-test-shared-")
        self.addCleanup(shutil.rmtree, shared, True)
        config.configure(shared_dir=shared)
        self.run_cmd("K线 009001")
        self.assertTrue(os.path.exists(os.path.join(shared, marketdata.KLINE_CACHE)))

    def test_rate_limit_and_failure(self):
        config.configure(rate_per_min=2)
        self.boards.fail = OSError("/secret down")
        out = self.run_cmd("K线 609001")
        self.assertEqual(out, "K线暂时取不到（OSError），稍后再试。")       # 敲的是 K线，就说 K线
        self.assertEqual(self.run_cmd("kline 605999 10"), "K线暂时取不到（OSError），稍后再试。")
        self.run_cmd("quote 609001")
        self.assertIn("查得太勤了", self.run_cmd("kline 609001"))

    def test_help_and_tool_list(self):
        hlp = self.run_cmd("help")
        self.assertIn("K线 <代码> [根数]", hlp)
        no_six_digits(self, hlp)
        self.assertIn("K线", str(mcp_server.TOOLS))
        no_six_digits(self, str(mcp_server.TOOLS))
        no_six_digits(self, marketdata.KLINE_USAGE)
