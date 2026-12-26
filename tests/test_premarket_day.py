# -*- coding: utf-8 -*-
"""开盘前的早报、position、看板：说的是上一个交易日的涨跌，写明是哪天，不叫「今天到现在」。
起因（12/24 00:20）：同花顺的指数快照零点以后日期已经是今天，数还是昨天的；股票取不到，拿昨收那份顶上。
早报按今天算，昨天的成交没对上号，亏的数写大了一倍多，还叫「今天到现在」。"""
import json
import re

from ashare_sim import briefing, config, engine, quotes, review, scoreboard, store
from ashare_sim.feeds.base import INDEX_SH
from .fakes import SimCase, on_screen

import board_server


class Case(SimCase):
    def yesterday(self, see_close=True):
        """12-07 开户买 1000 股 @10，收 10.5；12-08 盘中 11 元卖 400 股，收 10.2。"""
        self.feed.set("600000", 10.0, prev_close=10.0, name="示例甲")
        self.feed.set_index(INDEX_SH, 3000.0, 3000.0)
        self.open()
        self.run_cmd("buy 600000 1000")
        self.at("2026-12-07 15:30")
        self.feed.set("600000", 10.5, prev_close=10.0, name="示例甲")
        self.run_cmd("position")
        self.at("2026-12-08 10:30")
        self.feed.set("600000", 11.0, prev_close=10.5, name="示例甲")
        self.run_cmd("sell 600000 400")
        self.at("2026-12-08 15:30")
        self.feed.set("600000", 10.2, prev_close=10.5, name="示例甲")
        self.feed.set_index(INDEX_SH, 2979.6, 3000.0)
        if see_close:
            self.run_cmd("position")
        fee = sum(t["fee"] for t in store.read_jsonl(engine.TRADES) if t["date"] == "2026-12-08")
        self.pnl = 400 * (11.0 - 10.5) + 600 * (10.2 - 10.5) - fee       # 20 元上下，不是 600 × (10.2 − 10.5) = −180

    def stamp(self, stock, index):
        self.feed.stocks["600000"]["time"] = stock
        self.feed.idx[INDEX_SH]["time"] = index

    def brief(self):
        return briefing.briefing("alpha", mark=False)

    def yes_line(self):
        return "12-08 那天赚了 %.2f 元" % self.pnl


class TestMidnight(Case):
    def check(self):
        out = self.brief()
        self.assertIn(self.yes_line(), out)
        self.assertNotIn("今天到现在", out)
        self.assertIn("大盘（12-08）：上证 -0.68%", out)
        self.assertIn("现价 10.20（12-08 -2.86%）", out)
        self.assertIn("现价10.20 12-08 -2.86% 成本", self.run_cmd("position"))
        html = re.sub(r"<[^>]+>", " ", on_screen(board_server.page("alpha", token="t", tab="holdings")[1]))
        self.assertRegex(html, r"12-08\s*盈亏")
        self.assertIn("%+.2f" % self.pnl, html)
        (row,) = scoreboard.scoreboard()
        rows = [r["total"] for r in review.player_rows("alpha") if r["kind"] == "close"]
        self.assertAlmostEqual(row["day"], (rows[-1] / rows[-2] - 1) * 100, places=3)

    def test_index_stamped_today_stocks_fall_back(self):
        """撞到的那种：指数盖今天的时间，股票没给、按昨收顶上。"""
        self.yesterday()
        self.at("2026-12-09 00:20")
        self.stamp("2026-12-08 15:00:00", "2026-12-09 00:20:00")
        cached = store.load_json(quotes.CACHE, {})
        cached["600000"]["time"] = "2026-12-08 15:00:00"
        store.save_json(quotes.CACHE, cached)
        del self.feed.stocks["600000"]
        self.assertTrue(quotes.one("600000")["pre_close"])
        self.check()

    def test_ordinary_feed(self):
        self.yesterday()
        self.at("2026-12-09 00:20")
        self.stamp("2026-12-08 15:00:00", "2026-12-08 15:00:00")
        self.check()

    def test_everything_stamped_today(self):
        self.yesterday()
        self.at("2026-12-09 00:20")
        self.check()

    def test_close_row_written_after_midnight(self):
        """昨天收盘后没人来，零点以后才补记：日期是今天的那份行情，现价才是昨天的收盘，不能拿昨收。"""
        self.yesterday(see_close=False)
        self.at("2026-12-09 00:20")
        self.run_cmd("position")
        (r,) = [r for r in review.player_rows("alpha") if r["date"] == "2026-12-08"]
        self.assertEqual(r["index"], 2979.6)
        self.assertAlmostEqual(r["total"], self.acct()["cash"] + 600 * 10.2, places=2)
        self.check()

    def test_saturday(self):
        self.yesterday()
        self.at("2026-12-12 11:00")
        self.stamp(None, None)
        self.assertEqual(quotes.session_day(quotes.indices()[INDEX_SH]), "2026-12-11")
        self.assertNotIn("今天", self.brief().split("本周")[0])


class TestNearOpen(Case):
    def test_reset_quotes_have_no_moves(self):
        """9 点多源里清零了（现价 = 昨收、日期是今天）：账户那行照日线说昨天的，大盘和个股没有涨跌可说就不写。"""
        self.yesterday()
        self.at("2026-12-09 09:05")
        self.feed.set("600000", 10.2, prev_close=10.2, name="示例甲")
        self.feed.set_index(INDEX_SH, 2979.6, 2979.6)
        out = self.brief()
        self.assertIn(self.yes_line(), out)
        self.assertNotIn("大盘（", out)
        self.assertIn("现价 10.20，比买入成本", out)

    def test_no_close_rows_no_line(self):
        """昨天的日线没记上、行情又已经是今天的：凑不出昨天的数，不出这一行。"""
        self.yesterday()
        rows = [r for r in store.read_jsonl(review.EQUITY) if r["date"] != "2026-12-08"]
        self.at("2026-12-09 09:20")
        self.feed.set("600000", 10.3, prev_close=10.2, name="示例甲")
        self.feed.set_index(INDEX_SH, 2985.0, 2979.6)
        with open(config.path(review.EQUITY), "w", encoding="utf-8") as f:
            f.write("".join(json.dumps(r) + "\n" for r in rows))
        out = self.brief()
        self.assertNotIn("那天", out)
        self.assertNotRegex(out, "今天到现在[赚亏没]")

    def test_open_market_unchanged(self):
        self.yesterday()
        self.at("2026-12-09 10:00")
        self.feed.set("600000", 10.3, prev_close=10.2, name="示例甲")
        out = self.brief()
        self.assertIn("今天到现在赚了 60.00 元", out)
        self.assertIn("今日+0.98%", self.run_cmd("position"))
