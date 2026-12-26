# -*- coding: utf-8 -*-
"""积分每晚 20:00 以后发；点位最晚等到下一个交易日 20:00，还没有那天作废、不断连胜。"""
from unittest import mock

from ashare_sim import config, points, review, store, track
from ashare_sim.feeds.base import INDEX_SH
from .fakes import on_screen
from .test_points import DAYS, PointsCase, book, flows, pts

import board_server

SOON = "今天的分今晚 20:00 发"
IDX = {d: 3000.0 - 10 * i for i, d in enumerate(DAYS)}      # 天天跌：天天赢
MON, TUE, WED, THU, FRI, MON2, TUE2 = DAYS[:7]


class EightCase(PointsCase):
    def setUp(self):
        super().setUp()
        self.boards.index = dict(IDX)

    def come(self, day, clock, miss=False, cmd="points", idx=None):
        """某天某个钟点来一趟。行情源给的上证是最近一个交易日的。"""
        self.at("%s %s" % (day, clock))
        d = max(x for x in DAYS if x <= day)
        self.feed.set_index(INDEX_SH, IDX[d], IDX[d], time=None if d == day else d + " 15:00:00")
        if miss:
            del self.feed.idx[INDEX_SH]
        out = self.run_cmd(cmd)
        track.wait()
        return out

    def page(self):
        return on_screen(board_server.page("alpha", token="t", tab="points")[1])

    def paid(self):
        return [(f["date"], f["points"], f["streak"]) for f in flows()]


class TestPayAtEight(EightCase):
    def test_same_day(self):
        self.open()
        self.assertNotIn(SOON, self.come(MON, "15:05"))         # 开户那天不算分，不说
        for t in ("15:05", "19:59"):
            self.assertIn(SOON, self.come(TUE, t))
            self.assertIn(SOON, self.page())
            self.assertEqual((pts(), flows(), book()["streak"]), (0, [], 0))
        self.assertNotIn(SOON, self.come(TUE, "20:00"))
        self.assertNotIn(SOON, self.page())
        self.assertEqual(self.paid(), [(TUE, 1, 1)])
        self.come(TUE, "20:01")
        self.assertEqual(self.paid(), [(TUE, 1, 1)])

    def test_next_morning(self):
        self.open()
        self.come(TUE, "15:30")
        self.come(WED, "08:50")
        self.assertEqual(self.paid(), [(TUE, 1, 1)])
        self.assertIn(SOON, self.come(WED, "15:30"))
        self.come(WED, "19:59")
        self.assertEqual(self.paid(), [(TUE, 1, 1)])
        self.come(WED, "20:01")
        self.assertEqual(self.paid(), [(TUE, 1, 1), (WED, 1, 2)])

    def test_first_visit_is_next_morning(self):
        """当天一趟都没来：第二天早上补记日线，当场发。"""
        self.open()
        self.come(MON, "15:30")
        self.come(WED, "08:50")
        self.assertEqual(self.paid(), [(TUE, 1, 1)])

    def test_days_piled_up(self):
        """收盘日线都在、一直没到发分的时候来结的（这里拿掉积分那一步来造）：一趟按顺序结完，今天的留到八点。"""
        self.open()
        with mock.patch.object(points, "settle", lambda *a, **k: None):
            for d in DAYS[1:5]:
                self.come(d, "15:30")
            self.come(MON2, "15:29", cmd="position")
        self.assertEqual(flows(), [])
        self.assertIn(SOON, self.come(MON2, "15:30"))
        self.assertEqual(self.paid(), [(d, 1, i + 1) for i, d in enumerate(DAYS[1:5])])
        self.come(MON2, "20:00")
        self.assertEqual(self.paid()[-1], (MON2, 3, 5))

    def test_friday_weekend_monday(self):
        self.open()
        self.come(THU, "20:00")
        self.come(FRI, "19:59")
        self.assertEqual([f[0] for f in self.paid()], [THU])
        self.come("2026-12-12", "10:00")                         # 周六来领周五的
        self.assertEqual([f[0] for f in self.paid()], [THU, FRI])
        self.come("2026-12-13", "21:00")
        self.come(MON2, "15:30")
        self.assertEqual([f[0] for f in self.paid()], [THU, FRI])
        self.come(MON2, "20:00")
        self.assertEqual([f[0] for f in self.paid()], [THU, FRI, MON2])

    def test_clock_in_another_zone(self):
        """本机时区不是北京：按北京时间的八点。"""
        from datetime import datetime, timezone
        self.open()
        self.come(TUE, "15:30")
        for utc, n in (((11, 59), 0), ((12, 0), 1)):
            config.configure(clock=lambda t=utc: datetime(2026, 12, 8, *t, tzinfo=timezone.utc))
            self.run_cmd("points")
            self.assertEqual(pts(), n)


class TestDeadline(EightCase):
    def down(self):
        self.boards.fail = OSError("down")

    def test_voided_then_start_then_as_usual(self):
        self.open()
        self.come(MON, "20:00")
        self.come(TUE, "20:00")
        self.down()
        for d, t in ((WED, "15:30"), (WED, "20:00"), (THU, "08:50"), (THU, "15:30"), (THU, "19:59")):
            out = self.come(d, t, miss=d == WED or t == "08:50")
            self.assertIn("12-09 的上证收盘还没到", out)
            self.assertEqual((book()["upto"], book()["skipped"]), (TUE, []))
        self.come(THU, "20:00")
        said = "12-09 的上证收盘一直没取到，12-09、12-10 没算，连赢不断"
        self.assertIn(said, self.come(THU, "20:01"))
        self.assertIn(said, self.page())
        self.assertEqual((self.paid(), book()["streak"], book()["upto"]), ([(TUE, 1, 1)], 1, THU))
        self.assertEqual(book()["skipped"], [{"date": WED, "lack": WED, "at": THU}, {"date": THU, "lack": WED, "at": THU}])
        self.assertNotIn("held", book())
        self.boards.fail = None                                   # 作废以后点位又有了：不回头结
        self.come(FRI, "15:30")
        self.come(FRI, "20:00")
        self.assertEqual(self.paid(), [(TUE, 1, 1), (FRI, 1, 2)])
        self.assertNotIn("一直没取到", self.come("2026-12-18", "10:00"))    # 说一个星期就不说了

    def test_point_arrives_after_void_is_not_paid(self):
        self.open()
        self.come(MON, "20:00")
        self.down()
        self.come(TUE, "15:30", miss=True)
        self.come(WED, "20:00")
        self.assertEqual(book()["upto"], WED)
        self.boards.fail = None
        self.boards.index = dict(IDX)
        self.come(THU, "10:00")
        filled = [r["date"] for r in store.read_jsonl(review.EQUITY) if r.get("kind") == "index"]
        self.assertEqual(filled, [TUE])                           # 日线照样补上（复盘用得到）
        self.come(THU, "20:00")
        self.assertEqual(self.paid(), [(THU, 1, 1)])

    def test_friday_waits_until_monday_eight(self):
        self.open()
        self.come(THU, "20:00")
        self.down()
        self.assertIn("最晚等到 12-14 20:00", self.come(FRI, "15:30", miss=True))
        for d, t in (("2026-12-12", "20:30"), ("2026-12-13", "20:30"), (MON2, "19:59")):
            self.come(d, t)
            self.assertEqual(book()["upto"], THU)
        self.come(MON2, "20:00")
        self.assertEqual([x["date"] for x in book()["skipped"]], [FRI, MON2])

    def test_away_for_days_gets_one_try_first(self):
        """缺着点位就走了，好几天以后才来，早过了截止：先去取这一趟，取得到就照发。"""
        self.open()
        self.come(MON, "20:00")
        self.down()
        self.come(TUE, "15:30", miss=True)
        self.boards.fail = None
        self.come(TUE2, "08:50")
        self.assertEqual([f[0] for f in self.paid()], [TUE, MON2])    # 中间没人来的那几天没有日线
        self.assertEqual(book()["skipped"], [])

    def test_try_that_never_comes_back_does_not_hold_forever(self):
        """一次性的进程等不到取数回来就退了：下一趟（5 分钟以后又出一次门）不再等，照规矩作废。"""
        self.open()
        self.come(MON, "20:00")
        self.down()
        self.come(TUE, "15:30", miss=True)
        with mock.patch.object(track, "spawn", lambda *a: None):
            self.assertIn("正在取最后一次，取不到那天就不算", self.come(WED, "20:00"))
            self.assertEqual((book()["upto"], book()["held"]["date"]), (MON, TUE))
            self.come(WED, "20:10")
        self.assertEqual((book()["upto"], [x["date"] for x in book()["skipped"]]), (WED, [TUE, WED]))

    def test_new_year_holiday(self):
        """12-31 的点位等到节后第一个交易日 01-04 的 20:00。"""
        self.assertEqual(points._last_day("2026-12-31"), "2027-01-04")
