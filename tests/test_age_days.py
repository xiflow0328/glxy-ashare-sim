# -*- coding: utf-8 -*-
"""股龄「今天刚开户」是活的（12/16）：开户当天照旧，之后显示「开户第 N 天」（北京时间自然日，开户当天算第 1 天）。
账本里存的还是原文；文字版档案卡、看板（总资产卡左上角、档案页小票）、推给大厅的档案、榜的数据都走 profile.age_text。
另外三档是机自己挑的人设，原样不动。"""
import re
from datetime import datetime, timezone

from ashare_sim import engine, hall, profile, scoreboard, store
from .fakes import SimCase

import board_server


def accounts():
    return store.load_json(engine.ACCOUNTS, {})


class TestAgeDays(SimCase):
    def make(self, age="1", player="alpha"):
        return self.run_cmd("建档 名字=青柠 股龄=%s 板块=1" % age, player)

    def shown(self, player="alpha"):
        return profile.age_text(accounts()[player])

    def test_open_day_then_counts_up(self):
        out = self.make()
        self.assertIn("股龄　今天刚开户", out)                    # 建档回执：当天照旧
        self.assertEqual(self.shown(), "今天刚开户")
        self.at("2026-12-07 23:59")
        self.assertEqual(self.shown(), "今天刚开户")
        self.at("2026-12-08 00:01")                              # 北京时间过了零点就是第二天
        self.assertEqual(self.shown(), "开户第 2 天")
        self.at("2026-12-18 09:00")
        self.assertEqual(self.shown(), "开户第 12 天")
        self.assertEqual(accounts()["alpha"]["profile"]["age"], "今天刚开户")   # 存的还是原文

    def test_beijing_natural_day_not_utc(self):
        self.make()
        acct = accounts()["alpha"]
        # 12-07 16:30 UTC = 12-08 00:30 北京：已经是第二天
        self.assertEqual(profile.age_text(acct, datetime(2026, 12, 7, 16, 30, tzinfo=timezone.utc)), "开户第 2 天")
        self.assertEqual(profile.age_text(acct, datetime(2026, 12, 7, 15, 30, tzinfo=timezone.utc)), "今天刚开户")

    def test_other_ages_untouched(self):
        for i, word in enumerate(profile.AGES[1:], 2):
            p = "m%d" % i
            self.make(str(i), p)
            self.at("2026-12-20 10:00")
            self.assertEqual(self.shown(p), word)
            self.at("2026-12-07 10:00")

    def test_odd_ledger_falls_back_to_stored_text(self):
        self.make()
        acct = accounts()["alpha"]
        for bad in ("", "昨天", None, "2026-13-40"):
            acct["created"] = bad
            self.assertEqual(profile.age_text(acct), "今天刚开户")
        acct["created"] = "2026-12-09"                           # 时钟比开户日还早（手改过账本）：不出第 0 天、负数
        self.assertEqual(profile.age_text(acct), "今天刚开户")
        self.assertEqual(profile.age_text({}), "")
        self.assertEqual(profile.age_text(None), "")

    def test_text_card(self):
        self.make()
        self.at("2026-12-09 10:00")
        out = self.run_cmd("档案")
        self.assertIn("股龄　开户第 3 天", out)
        self.assertNotIn("今天刚开户", out)

    def test_board(self):
        self.make()
        self.at("2026-12-18 10:00")
        h = board_server.page("alpha", token="t", tab="profile")[1]
        self.assertIn('<span class="tkchip">开户第 12 天</span>', h)
        self.assertNotIn("今天刚开户", h)
        h = board_server.page("alpha", token="t")[1]
        self.assertIn('<span class="sub">开户第 12 天</span>', h)

    def test_hall_and_scoreboard(self):
        self.make()
        self.at("2026-12-08 10:00")
        self.assertEqual(hall.export("alpha", accounts()["alpha"])["machine"]["age"], "开户第 2 天")
        rows = {r["player"]: r for r in scoreboard.scoreboard()}
        self.assertEqual(rows["alpha"]["age"], "开户第 2 天")

    def test_commands_unchanged(self):
        self.make("2")
        self.at("2026-12-10 10:00")
        out = self.run_cmd("建档 股龄=1")
        self.assertIn("股龄改成 今天刚开户", out)                 # 改股龄的回执说的是选了哪一档
        self.assertEqual(accounts()["alpha"]["profile"]["age"], "今天刚开户")
        self.assertIn("股龄　开户第 4 天", self.run_cmd("档案"))  # 天数还是从开户那天数，不从改的那天
        self.assertIn("不在选项里", self.run_cmd("建档 股龄=开户第 4 天"))
        self.assertTrue(re.search(r"1 今天刚开户", self.run_cmd("建档", "nobody")))
