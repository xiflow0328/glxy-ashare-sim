# -*- coding: utf-8 -*-
"""复盘：收盘日线怎么记（何时记、只记一次、开户起点、上证取不到记空），复盘怎么算。"""
from ashare_sim import commands, store
from ashare_sim.feeds.base import INDEX_SH
from .fakes import SimCase

import mcp_server

EQUITY = "equity.jsonl"


def rows(player="alpha", kind=None):
    return [r for r in store.read_jsonl(EQUITY)
            if r.get("player") == player and (kind is None or r.get("kind") == kind)]


class TestEquityRows(SimCase):
    def test_open_writes_a_start_row(self):
        self.open()
        (r,) = rows()
        self.assertEqual((r["kind"], r["date"], r["total"], r["index"]),
                         ("open", "2026-12-07", 50000.0, 3000.0))

    def test_close_row_once_after_1500_not_during_session(self):
        self.feed.set("600000", 10.0)
        self.open()
        self.run_cmd("buy 600000 1000")
        self.run_cmd("position")
        self.assertEqual(rows(kind="close"), [])              # 盘中不记
        self.at("2026-12-07 15:00")
        self.feed.set_index(INDEX_SH, 3000.0, 3000.0, time="2026-12-07 14:59:58")
        self.run_cmd("position")
        self.assertEqual(rows(kind="close"), [])              # 15:00 整了，但行情还停在 15:00 前：收盘价还没到
        self.at("2026-12-07 15:30")
        self.feed.set("600000", 10.2, prev_close=10.0)
        self.feed.set_index(INDEX_SH, 3030.0, 3000.0)
        self.run_cmd("position")
        self.run_cmd("orders")
        self.at("2026-12-08 08:00")                           # 次日开盘前再来，也不重复
        self.run_cmd("position")
        (r,) = rows(kind="close")
        self.assertEqual((r["date"], r["total"], r["index"]), ("2026-12-07", 50195.0, 3030.0))

    def test_close_row_written_next_morning_from_prev_close(self):
        self.feed.set("600000", 10.0)
        self.open()
        self.run_cmd("buy 600000 1000")
        # 收盘后没人来；周二 09:20 开盘前才来，行情已经带周二的时间，按昨收算周一收盘
        self.at("2026-12-08 09:20")
        self.feed.set("600000", 10.6, prev_close=10.3)
        self.feed.set_index(INDEX_SH, 3050.0, 3021.0)
        self.run_cmd("position")
        (r,) = rows(kind="close")
        self.assertEqual((r["date"], r["total"], r["index"]), ("2026-12-07", 50295.0, 3021.0))

    def test_any_trade_command_writes_close_row(self):
        # 日线只靠 trade 路径补记：哪条命令都算，没开户的机来看一眼帮助也算
        self.open("alpha")
        self.at("2026-12-07 16:00")
        self.run_cmd("help", "nobody")
        self.assertEqual([r["date"] for r in rows(kind="close")], ["2026-12-07"])

    def test_close_row_via_mcp_trade(self):
        self.open()
        self.at("2026-12-07 16:00")
        mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": "trade", "arguments": {"command": "help"}}}, "alpha")
        self.assertEqual([r["date"] for r in rows(kind="close")], ["2026-12-07"])

    def test_index_missing_is_recorded_as_empty(self):
        self.open()
        self.at("2026-12-07 15:30")
        del self.feed.idx[INDEX_SH]
        self.run_cmd("position")
        (r,) = rows(kind="close")
        self.assertIsNone(r["index"])
        self.assertEqual(r["total"], 50000.0)

    def test_opened_after_close_gets_no_close_row_that_day(self):
        self.at("2026-12-07 16:00")
        self.open()
        self.run_cmd("position")
        self.at("2026-12-08 09:00")
        self.run_cmd("position")
        self.assertEqual(rows(kind="close"), [])
        self.at("2026-12-08 15:10")
        self.run_cmd("position")
        self.assertEqual([r["date"] for r in rows(kind="close")], ["2026-12-08"])

    def test_weekend_call_records_friday(self):
        self.open()
        self.at("2026-12-12 11:00")                           # 周六
        self.run_cmd("position")
        self.assertEqual([r["date"] for r in rows(kind="close")], ["2026-12-11"])

    def test_account_without_rows_gets_a_backfilled_start(self):
        self.open()
        open(self.home + "/" + EQUITY, "w").close()           # 模拟升级前开的户：没有日线
        self.at("2026-12-07 15:30")
        self.run_cmd("position")
        self.assertEqual([r["kind"] for r in rows()], ["open", "close"])


class WeekData(SimCase):
    """一周的日线：周一开户买 1000 股，周四卖两笔（一亏一赚）。"""

    def close_day(self, day, price, prev, idx, player="alpha"):
        self.at(day + " 15:30")
        self.feed.set("600000", price, prev_close=prev)
        self.feed.set_index(INDEX_SH, idx, idx)
        self.run_cmd("position", player)

    def build_week(self):
        self.feed.set("600000", 10.0)
        self.open()                                           # 起点 50000，上证 3000
        self.run_cmd("buy 600000 1000")                       # 现金 39995
        self.close_day("2026-12-07", 10.0, 10.0, 3000.0)      # 49995
        self.close_day("2026-12-08", 11.0, 10.0, 3030.0)      # 50995
        self.close_day("2026-12-09", 10.5, 11.0, 3000.0)      # 50495
        self.at("2026-12-10 10:00")
        self.feed.set("600000", 10.0, prev_close=10.5)
        self.run_cmd("sell 600000 500")                       # 亏 10：卖出费 7.5 + 分摊的买入佣金 2.5
        self.at("2026-12-10 14:00")
        self.feed.set("600000", 12.0, prev_close=10.5)
        self.run_cmd("sell 600000 300")                       # 赚 591.7：600 − 卖出费 6.8 − 分摊的买入佣金 1.5
        self.close_day("2026-12-10", 12.0, 10.5, 3060.0)      # 50980.7
        self.close_day("2026-12-11", 11.0, 12.0, 3045.0)      # 50780.7


class TestReview(WeekData):
    def test_week_review(self):
        self.build_week()
        self.at("2026-12-11 15:40")
        out = self.run_cmd("review week")
        self.assertIn("+1.56%", out)                          # 50780.7 / 50000
        self.assertIn("50,000.00 → 50,780.70", out)
        self.assertIn("上证同期 +1.50%", out)
        self.assertIn("跑赢 0.06%", out)
        self.assertIn("成交 3 笔", out)
        self.assertIn("卖出 2 笔，赚钱 1 笔", out)
        self.assertIn("最大回撤 0.98%", out)                   # 50995 → 50495
        self.assertIn("12-08 → 12-09", out)
        self.assertIn("口径", out)

    def test_default_is_week_and_chinese_alias(self):
        self.build_week()
        self.at("2026-12-12 10:00")
        week = self.run_cmd("review")
        self.assertIn("+1.56%", week)
        self.assertEqual(self.run_cmd("复盘 本周"), week)
        self.assertEqual(self.run_cmd("复盘 本月"), self.run_cmd("review month"))
        self.assertEqual(self.run_cmd("复盘 本年"), self.run_cmd("review year"))
        self.assertEqual(self.run_cmd("复盘 全部"), self.run_cmd("review all"))
        self.assertIn("用法", self.run_cmd("review decade"))

    def test_next_week_uses_last_row_before_as_base(self):
        self.build_week()
        self.close_day("2026-12-14", 10.0, 11.0, 3000.0)      # 50580.7
        out = self.run_cmd("复盘")
        self.assertIn("-0.39%", out)                          # 50580.7 / 50780.7
        self.assertIn("上证同期 -1.48%", out)                  # 3000 / 3045
        self.assertIn("跑赢 1.08%", out)
        self.assertIn("成交 0 笔", out)
        self.assertIn("12-11 收盘", out)                       # 口径里写清基准是哪天
        self.assertIn("+1.16%", self.run_cmd("review month"))  # 月度从开户算：50000 → 50580.7

    def test_not_enough_data(self):
        self.open()
        self.assertIn("数据还不够", self.run_cmd("review"))
        self.assertIn("数据还不够", self.run_cmd("复盘 全部"))

    def test_rows_without_index_are_skipped_for_index(self):
        self.build_week()
        self.close_day("2026-12-14", 10.0, 11.0, 3000.0)
        self.at("2026-12-15 15:30")                           # 这天上证点位没取到
        self.feed.set("600000", 10.0, prev_close=10.0)
        del self.feed.idx[INDEX_SH]
        out = self.run_cmd("review")
        self.assertIsNone(rows(kind="close")[-1]["index"])
        self.assertIn("上证同期 -1.48%", out)                  # 只用有点位的 12-11 → 12-14
        self.assertIn("12-11 → 12-14", out)

    def test_review_needs_account_and_works_via_mcp(self):
        self.assertIn("还没开户", self.run_cmd("review"))
        self.build_week()
        r = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                               "params": {"name": "trade", "arguments": {"command": "复盘 本周"}}}, "alpha")
        self.assertIn("+1.56%", r["result"]["content"][0]["text"])
        self.assertIn("review", commands.run("alpha", "help", with_briefing=False))
