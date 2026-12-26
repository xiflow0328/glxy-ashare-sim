# -*- coding: utf-8 -*-
"""三点以后就记收盘：交易日 15:00 以后敲任何命令（包括只读的 积分 / position / 早报），当天收盘价到了就当场补记日线；
积分到 20:00 以后才发。收盘价还没到（行情时间还在 15:00 之前）的那一两分钟，积分那一行明说「还没到」，不让人以为今天没赢。"""
from ashare_sim import commands, store, tday
from ashare_sim.feeds.base import INDEX_SH
from .fakes import on_screen
from .test_points import PointsCase, pts

import board_server

WAIT = "今天的收盘价还没到"
SOON = "今天的分今晚 20:00 发"


class TestSettleAtThree(PointsCase):
    def setup_two_days(self):
        self.open()                                    # 12-07 周一开户，买一手不动的票
        self.close("2026-12-07", 3000.0)               # 开户那天不算

    def closes(self, day="2026-12-08"):
        return [r for r in store.read_jsonl("equity.jsonl") if r.get("kind") == "close" and r["date"] == day]

    def test_three_sharp_records_the_close_and_eight_sharp_pays(self):
        self.setup_two_days()
        self.at("2026-12-08 15:00")
        self.feed.set_index(INDEX_SH, 2990.0, 3000.0, time="2026-12-08 15:00:02")
        out = self.run_cmd("积分")                     # 只读命令，15:00 整
        self.assertEqual((pts(), len(self.closes())), (0, 1))
        self.assertIn(SOON, out)
        self.assertNotIn(WAIT, out)
        self.at("2026-12-08 20:00")
        out = self.run_cmd("积分")
        self.assertEqual(pts(), 1)
        self.assertIn("本周跑赢 1 天", out)
        self.assertNotIn(SOON, out)

    def test_waiting_line_until_close_price_arrives(self):
        self.setup_two_days()
        self.at("2026-12-08 15:00")
        self.feed.set_index(INDEX_SH, 2990.0, 3000.0, time="2026-12-08 14:59:58")
        out = self.run_cmd("积分")
        self.assertEqual(pts(), 0)
        self.assertIn(WAIT, out)
        page = on_screen(board_server.page("alpha", token="t", tab="points")[1])
        self.assertIn(WAIT + "，" + SOON, page)
        # 收盘价到了：日线记上，那句话没了，只剩今晚几点发
        self.at("2026-12-08 15:01")
        self.feed.set_index(INDEX_SH, 2990.0, 3000.0, time="2026-12-08 15:00:03")
        out = self.run_cmd("积分")
        self.assertEqual(len(self.closes()), 1)
        self.assertNotIn(WAIT, out)
        self.assertIn(SOON, out)
        self.assertNotIn(WAIT, on_screen(board_server.page("alpha", token="t", tab="points")[1]))

    def test_briefing_line_says_waiting(self):
        self.setup_two_days()
        self.close("2026-12-08", 2990.0)              # 挣到 1 分，早报才有积分那一行
        self.at("2026-12-09 15:00")
        self.feed.set_index(INDEX_SH, 2980.0, 2990.0, time="2026-12-09 14:59:50")
        out = commands.run("alpha", "position")        # 机今天第一次来：带早报
        self.assertIn("积分 1，本周跑赢 1 天", out)
        self.assertIn(WAIT, out)

    def test_no_waiting_line_midday_or_after_settled(self):
        self.setup_two_days()
        self.at("2026-12-08 14:30")
        self.assertNotIn(WAIT, self.run_cmd("积分"))
        self.close("2026-12-08", 2990.0)
        self.at("2026-12-08 16:00")
        self.assertNotIn(WAIT, self.run_cmd("积分"))
        self.at("2026-12-12 15:30")                    # 周六
        self.assertNotIn(WAIT, self.run_cmd("积分"))

    def test_rule_says_when(self):
        self.open()
        self.assertIn("每晚 20:00 以后发，来了就领", self.run_cmd("积分"))
        self.assertIn("每晚 20:00 以后发", self.run_cmd("shop"))
        self.assertIn("每晚 20:00 以后发", board_server.page("alpha", token="t", tab="points")[1])

    def test_settled_only_once_at_three(self):
        self.setup_two_days()
        self.at("2026-12-08 15:00")
        self.feed.set_index(INDEX_SH, 2990.0, 3000.0, time="2026-12-08 15:00:02")
        for _ in range(3):
            self.run_cmd("积分")
        for t in ("15:30", "20:00", "20:01", "23:59"):
            self.at("2026-12-08 " + t)
            self.run_cmd("position")
        self.assertEqual((pts(), len(self.closes())), (1, 1))

    def test_wallet_and_posters_count_three_sharp_as_closed(self):
        self.at("2026-12-08 15:00")
        self.assertTrue(tday.closed("2026-12-08"))
        self.at("2026-12-08 14:59")
        self.assertFalse(tday.closed("2026-12-08"))
