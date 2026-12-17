# -*- coding: utf-8 -*-
"""成交跟踪（12/16 项目主人定）：每一笔成交（买、卖都算），之后第 1、3、5 个交易日收盘后补记那天的收盘价、相对成交价的涨跌幅。
只记数，不出结论；不进积分、不进钱包、不推大厅。数据全是编的。"""
import csv
import io
import json
from unittest import mock

from ashare_sim import config, engine, pages, store, track
from .fakes import SimCase

DAYS = ["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11",
        "2026-12-14", "2026-12-15", "2026-12-16"]
CLOSES = [10.0, 11.0, 10.5, 12.0, 11.0, 10.0, 9.9, 9.8]


def bars(closes=CLOSES, days=DAYS, upto=None, skip=()):
    return [{"date": d, "open": c, "close": c, "high": c, "low": c, "volume": 1e5}
            for d, c in zip(days, closes) if (upto is None or d <= upto) and d not in skip]


class TrackCase(SimCase):
    def setUp(self):
        super().setUp()
        self.feed.set("600000", 10.0, name="示例甲")
        self.open()
        self.run_cmd("buy 600000 1000")                       # 12-07 买 1000 @10.00
        self.at("2026-12-08 10:00")
        self.feed.set("600000", 11.0, prev_close=10.0, name="示例甲")
        self.run_cmd("sell 600000 500")                       # 12-08 卖 500 @11.00

    def close_at(self, when, **kw):
        """到 when（收盘后）来一下：撮合、补记都走 housekeeping；后台取日线等它落定。"""
        self.at(when)
        self.boards.bars["600000"] = {"name": "示例甲", "bars": bars(upto=when[:10], **kw)}
        self.run_cmd("position")
        track.wait()

    def results(self, side):
        t = [r for r in store.read_jsonl(engine.TRADES) if r["side"] == side][0]
        got = track.results().get(track.trade_id(t), {})
        return {k: (r.get("date"), r.get("close"), None if r.get("pct") is None else round(r["pct"], 2))
                for k, r in got.items()}

    def bar_calls(self):
        return [c for c in self.boards.calls if c[0] == "bars"]


class TestBackfill(TrackCase):
    def test_history_is_filled_in_one_go(self):
        """开户以来的成交（中间一次收盘后都没人来）：结果都已经发生了，按日线一次补上。"""
        self.close_at("2026-12-15 15:30")
        self.assertEqual(self.results("buy"), {
            0: ("2026-12-07", 10.0, 0.0),
            1: ("2026-12-08", 11.0, 10.0), 3: ("2026-12-10", 12.0, 20.0), 5: ("2026-12-14", 10.0, 0.0)})
        self.assertEqual(self.results("sell"), {
            0: ("2026-12-08", 11.0, 0.0),
            1: ("2026-12-09", 10.5, -4.55), 3: ("2026-12-11", 11.0, 0.0), 5: ("2026-12-15", 9.9, -10.0)})

    def test_trades_ledger_not_touched_and_no_duplicates(self):
        with open(config.path(engine.TRADES), "rb") as f:
            before = f.read()
        self.close_at("2026-12-15 15:30")
        n = len(store.read_jsonl(track.TRACK))
        self.assertEqual(n, 8)
        self.close_at("2026-12-15 16:00")
        self.close_at("2026-12-16 15:30")
        self.assertEqual(len(store.read_jsonl(track.TRACK)), n)
        with open(config.path(engine.TRADES), "rb") as f:
            self.assertEqual(f.read(), before)

    def test_not_in_points_wallet_or_hall(self):
        from ashare_sim import hall
        self.close_at("2026-12-15 15:30")
        exp = hall.export("alpha", self.acct())
        self.assertEqual(set(exp["trades"][0]), {"tid", "date", "time", "code", "side", "shares", "price", "fee"})
        self.assertNotIn("track", json.dumps(exp))


class TestDayByDay(TrackCase):
    def test_fills_as_days_come_due(self):
        self.close_at("2026-12-08 15:30")
        self.assertEqual(self.results("buy"), {0: ("2026-12-07", 10.0, 0.0), 1: ("2026-12-08", 11.0, 10.0)})
        self.assertEqual(self.results("sell"), {0: ("2026-12-08", 11.0, 0.0)})
        self.close_at("2026-12-10 15:30")
        self.assertEqual(sorted(self.results("buy")), [0, 1, 3])
        self.assertEqual(sorted(self.results("sell")), [0, 1])

    def test_nothing_during_session(self):
        self.at("2026-12-10 10:00")
        self.boards.bars["600000"] = {"name": "示例甲", "bars": bars(upto="2026-12-09")}
        self.run_cmd("position")
        track.wait()
        self.assertEqual(self.bar_calls(), [])
        self.assertEqual(store.read_jsonl(track.TRACK), [])

    def test_close_not_final_yet_waits(self):
        """15:05 以前取到的日线，当天那根还不算数：等下一次。"""
        self.close_at("2026-12-08 15:01")
        self.assertEqual(sorted(self.results("buy")), [0])
        self.close_at("2026-12-08 15:10")
        self.assertEqual(sorted(self.results("buy")), [0, 1])

    def test_unavailable_stays_empty_then_filled(self):
        self.boards.fail = OSError("down")
        self.close_at("2026-12-08 15:30")
        self.assertEqual(store.read_jsonl(track.TRACK), [])
        self.boards.fail = None
        self.close_at("2026-12-09 15:30")
        self.assertEqual(sorted(self.results("buy")), [0, 1])
        self.assertEqual(sorted(self.results("sell")), [0, 1])

    def test_one_shot_process_not_held(self):
        """后台取日线是 daemon 线程，退出前最多再等 GRACE 秒：托管服务每条命令起一个子进程，行情源慢也不拖住命令。"""
        import threading
        gate = threading.Event()
        self.boards.hook = lambda what: gate.wait(5)
        self.at("2026-12-08 15:30")
        self.boards.bars["600000"] = {"name": "示例甲", "bars": bars(upto="2026-12-08")}
        self.run_cmd("position")
        alive = [t for t in track._threads if t.is_alive()]
        self.assertTrue(alive)
        self.assertTrue(all(t.daemon for t in alive))
        gate.set()
        track.wait()
        self.boards.hook = None
        self.assertEqual(sorted(self.results("buy")), [0, 1])

    def test_same_code_not_asked_again_within_gap(self):
        self.boards.fail = OSError("down")
        self.close_at("2026-12-08 15:30")
        self.close_at("2026-12-08 15:32")                     # 失败的缓存 30 秒就过期了，但 5 分钟里不再出门
        self.assertEqual(len(self.bar_calls()), 1)
        self.close_at("2026-12-08 15:40")
        self.assertEqual(len(self.bar_calls()), 2)

    def test_board_feed_off_fetches_nothing(self):
        with mock.patch.object(config, "boards", lambda: None):
            self.close_at("2026-12-15 15:30")
        self.assertEqual(self.bar_calls(), [])
        self.assertEqual(store.read_jsonl(track.TRACK), [])

    def test_suspended_day_uses_last_close(self):
        """那天停牌（日线里没有那一根，后面的有）：收盘价就是停牌前那天的。"""
        self.close_at("2026-12-10 15:30", skip=("2026-12-09",))
        self.assertEqual(self.results("sell")[1], ("2026-12-09", 11.0, 0.0))

    def test_ex_dividend_is_not_a_drop(self):
        """成交那天收盘记下的价是原价；之后除权，前复权把以前的价往下挪，结果照成交那天的价位折算。"""
        self.close_at("2026-12-07 15:30")
        self.assertEqual(self.results("buy"), {0: ("2026-12-07", 10.0, 0.0)})
        self.at("2026-12-09 15:30")                         # 12-09 除权：之前的价都乘 0.9
        self.boards.bars["600000"] = {"name": "示例甲", "bars": bars([9.0, 9.9, 9.5], DAYS[:3])}
        self.run_cmd("position")
        track.wait()
        self.assertEqual(self.results("buy")[1], ("2026-12-08", 11.0, 10.0))


class TestCommand(TrackCase):
    def test_list_and_summary(self):
        self.close_at("2026-12-10 15:30")
        out = self.run_cmd("跟踪")
        self.assertEqual(self.run_cmd("track"), out)
        lines = out.splitlines()
        self.assertEqual(lines[1], "  12-07 买 示例甲(600000) @10.00  +10.00%  +20.00%  —")
        self.assertEqual(lines[2], "  12-08 卖 示例甲(600000) @11.00  -4.55%  —  —")
        self.assertEqual(lines[-1], "3日后：买 1 笔，涨 1 笔（10.0成）；卖 0 笔，跌 —")
        self.assertEqual(len(lines), 4)
        for word in ("对", "错", "好", "建议", "应该"):
            self.assertNotIn(word, out)

    def test_only_last_20(self):
        self.feed.set("600000", 10.5, prev_close=11.0, name="示例甲")
        self.at("2026-12-09 10:00")
        for i in range(19):
            self.run_cmd("buy 600000 100 #%d" % i)             # 带不同单号，不当成重发
        out = self.run_cmd("跟踪")
        self.assertEqual(len([x for x in out.splitlines() if x.startswith("  ")]), 20)

    def test_no_trades(self):
        self.run_cmd("建档 名字=beta 股龄=1 板块=1", "beta")
        self.assertEqual(self.run_cmd("跟踪", "beta"), "还没有成交记录。")

    def test_export_csv_and_json(self):
        self.close_at("2026-12-10 15:30")
        rows = list(csv.DictReader(io.StringIO(self.run_cmd("跟踪 导出"))))
        self.assertEqual(len(rows), 2)
        b = rows[0]
        self.assertEqual((b["date"], b["side"], b["code"], b["price"], b["d1_close"], b["d1_pct"], b["d3_pct"], b["d5_pct"]),
                         ("2026-12-07", "buy", "600000", "10.0", "11.0", "10.0", "20.0", ""))
        data = json.loads(self.run_cmd("track export json"))
        self.assertEqual(data[1]["side"], "sell")
        self.assertIsNone(data[1]["d3_pct"])
        self.assertEqual(round(data[1]["d1_pct"], 2), -4.55)
        self.assertEqual(data[0]["id"], b["id"])


class TestBoard(TrackCase):
    def test_history_table_has_three_columns(self):
        self.close_at("2026-12-10 15:30")
        html = pages.page("alpha", tab="orders", view="history")[1]
        self.assertIn("<th>1日</th><th>3日</th><th>5日</th>", html)
        self.assertIn('<span class="up">+20.00%</span>', html)
        self.assertIn('<span class="down">-4.55%</span>', html)
