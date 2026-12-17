# -*- coding: utf-8 -*-
"""成交时间记真实成交的那一刻（会议室定的）：懒撮合时按开盘价成交的写 09:30:00，按上午收盘价（午休里撮合）写 11:30:00，
收盘后才撮合到的写 15:00:00，盘中当场成交照旧写当时；记账那一刻另存 booked_at，只在流水里留底。
旧流水（没有 time 的）不回改，导出照旧从 ts 算。"""
import time
from datetime import datetime

from ashare_sim import config, engine, hall, store
from .fakes import SimCase, on_screen

import board_server


def trades():
    return [t for t in store.read_jsonl(engine.TRADES)]


class FillTime(SimCase):
    start = "2026-12-07 08:30"          # 周一开盘前

    def setUp(self):
        super().setUp()
        self.feed.set("600000", 10.0, prev_close=10.0, open=10.0, high=10.0, low=10.0)
        self.open()

    def last(self):
        return trades()[-1]

    def export_times(self):
        return [t["time"] for t in hall.export("alpha", self.acct())["trades"]]

    def test_queued_market_order_fills_at_open_time(self):
        self.run_cmd("buy 600000 100")                       # 开盘前排队，按开盘价
        self.at("2026-12-07 12:11")                          # 机上午没来，午休第一次来
        self.feed.set("600000", 10.3, prev_close=10.0, open=10.1, high=10.5, low=10.0)
        out = self.run_cmd("position")
        t = self.last()
        self.assertEqual((t["price"], t["time"]), (10.1, "09:30:00"))
        self.assertTrue(t["booked_at"].startswith("2026-12-07T12:11"))
        self.assertIn("09:30", out)                          # 回执里说这笔是几点成交的
        self.assertEqual(self.export_times(), ["09:30:00"])
        html = on_screen(board_server.page("alpha", token="t", tab="orders")[1])
        self.assertIn("09:30", html)
        self.assertNotIn("12:11", html.split("挂着")[0] if "挂着" in html else html)

    def test_morning_limit_filled_in_noon_break_is_1130(self):
        self.at("2026-12-07 10:00")
        self.feed.set("600000", 10.0, prev_close=10.0, open=10.0, high=10.0, low=10.0)
        self.run_cmd("buy 600000 100 @9.80")                 # 盘中挂的，没到价
        self.assertEqual(trades(), [])
        self.at("2026-12-07 12:11")
        self.feed.set("600000", 9.75, prev_close=10.0, open=10.0, high=10.0, low=9.7)
        self.run_cmd("position")
        t = self.last()
        self.assertEqual((t["price"], t["time"]), (9.75, "11:30:00"))
        self.assertEqual(self.export_times(), ["11:30:00"])

    def test_intraday_limit_first_seen_after_close_is_1500(self):
        self.at("2026-12-07 14:00")
        self.feed.set("600000", 10.0, prev_close=10.0, open=10.0, high=10.0, low=10.0)
        self.run_cmd("buy 600000 100 @9.80")
        self.at("2026-12-07 15:40")
        self.feed.set("600000", 9.70, prev_close=10.0, open=10.0, high=10.0, low=9.6)
        self.run_cmd("position")
        self.assertEqual((self.last()["price"], self.last()["time"]), (9.70, "15:00:00"))

    def test_immediate_fill_keeps_the_moment(self):
        self.at("2026-12-07 10:05")
        self.run_cmd("buy 600000 100")
        t = self.last()
        self.assertEqual(t["time"], "10:05:00")
        self.assertTrue(t["booked_at"].startswith("2026-12-07T10:05"))
        self.assertEqual(self.export_times(), ["10:05:00"])

    def test_premarket_limit_better_open_is_0930_touch_later_is_seen_time(self):
        self.run_cmd("buy 600000 100 @10.20")                # 开盘前挂的限价单
        self.run_cmd("buy 600000 200 @9.80")
        self.at("2026-12-07 10:40")
        self.feed.set("600000", 9.9, prev_close=10.0, open=10.0, high=10.1, low=9.75)
        self.run_cmd("position")
        a, b = trades()
        self.assertEqual((a["price"], a["time"]), (10.0, "09:30:00"))   # 开盘价就比限价好：开盘那一刻
        self.assertEqual((b["price"], b["time"]), (9.8, "10:40:00"))    # 盘中某一刻摸到的：记看到它的这一刻

    def test_noon_market_order_after_1300(self):
        self.at("2026-12-07 12:00")
        self.run_cmd("buy 600000 100")                       # 午休排队，13:00 后按当时价
        self.at("2026-12-07 13:40")
        self.feed.set("600000", 10.2, prev_close=10.0, open=10.0, high=10.3, low=10.0)
        self.run_cmd("position")
        self.assertEqual(self.last()["time"], "13:40:00")

    def test_noon_market_order_first_seen_after_close(self):
        self.at("2026-12-07 12:00")
        self.run_cmd("buy 600000 100")
        self.at("2026-12-07 15:20")
        self.feed.set("600000", 10.2, prev_close=10.0, open=10.0, high=10.3, low=10.0)
        self.run_cmd("position")
        self.assertEqual(self.last()["time"], "15:00:00")

    def test_old_rows_untouched_and_export_unchanged(self):
        ts = datetime(2026, 12, 4, 10, 1, 2, tzinfo=config.CST).timestamp()
        old = {"ts": ts, "date": "2026-12-04", "player": "alpha", "side": "buy", "code": "600000", "name": "股票600000",
               "shares": 100, "price": 10.0, "amount": 1000.0, "fee": 5.0, "fee_raw": 5.0, "note": ""}
        store.append_jsonl(engine.TRADES, old)
        before = hall.export("alpha", self.acct())["trades"]
        self.assertEqual(before[0]["time"], "10:01:02")
        with open(config.path(engine.TRADES), encoding="utf-8") as f:
            raw0 = f.read()
        self.at("2026-12-07 10:05")
        self.run_cmd("buy 600000 100")
        with open(config.path(engine.TRADES), encoding="utf-8") as f:
            raw1 = f.read()
        self.assertTrue(raw1.startswith(raw0))                # 只追加，旧行一个字不变
        after = hall.export("alpha", self.acct())["trades"]
        self.assertEqual(after[0], before[0])
        self.assertEqual(after[1]["time"], "10:05:00")
        self.assertNotIn("booked_at", after[1])
