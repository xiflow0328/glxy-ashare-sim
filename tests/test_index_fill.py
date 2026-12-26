# -*- coding: utf-8 -*-
"""收盘时上证点位没取到：事后拿上证日 K 补，积分照当天就取到时一样补结，不重复发；补不到不崩、不反复出门。"""
from datetime import date
from unittest import mock

from ashare_sim import config, review, store, track, tradecal
from ashare_sim.feeds.base import INDEX_SH
from .test_points import DAYS, PointsCase, book, flows, pts

# 开户后各天的上证收盘。股价不动：跌 = 赢，涨 = 输
IDX = dict(zip(DAYS, (3010.0, 2990.0, 2980.0, 2985.0, 2970.0, 2960.0, 2950.0, 2940.0, 2930.0, 2935.0, 2900.0)))


class FillCase(PointsCase):
    def day(self, day, miss=False, clock=None, bars=True, cmd="position"):
        """那天收盘后来一趟。miss：行情源不给上证点位。bars：日 K 来源里有没有到今天的上证。
        不写 clock：15:30 来一趟，20:00 再来一趟领分。"""
        if clock is None:
            self.day(day, miss, "15:30", bars, cmd)
            clock = "20:00"
        self.at("%s %s" % (day, clock))
        self.feed.set_index(INDEX_SH, IDX[day], IDX[day])
        if miss:
            del self.feed.idx[INDEX_SH]
        self.boards.index = dict(IDX) if bars else {}
        self.run_cmd(cmd)
        track.wait()

    def asks(self):
        return [c for c in self.boards.calls if c[0] == "index"]

    def raw(self, day, kind="close"):
        (r,) = [r for r in store.read_jsonl(review.EQUITY) if r.get("date") == day and r.get("kind") == kind]
        return r

    def fresh(self):
        self.tearDown()
        self.setUp()

    def result(self):
        b = {k: book()[k] for k in ("upto", "streak", "balance", "earned", "spent")}
        return b, [{k: v for k, v in f.items() if k not in ("ts", "time")} for f in flows()]

    def play(self, missing=(), days=DAYS[:11]):
        """同一串日子走一遍；missing 那几天收盘时点位和日 K 都取不到，第二天早上（截止前）才有。"""
        self.open()
        for d in days:
            down = d in missing
            self.boards.fail = OSError("down") if down else None
            self.day(d, miss=down)
            if down:
                self.boards.fail = None
                self.at(tradecal.next_trading_day(date.fromisoformat(d)).isoformat() + " 08:50")
                self.run_cmd("position")
                track.wait()
        return self.result()


class TestFill(FillCase):
    def test_next_day_fills_and_both_days_settle_once(self):
        self.open()
        self.day(DAYS[0])
        self.boards.fail = OSError("down")
        self.day(DAYS[1], miss=True)
        self.assertIsNone(self.raw(DAYS[1])["index"])
        self.assertEqual((pts(), flows()), (0, []))
        self.boards.fail = None
        self.day(DAYS[2])
        self.assertEqual([(f["date"], f["points"], f["streak"]) for f in flows()], [(DAYS[1], 1, 1), (DAYS[2], 1, 2)])
        self.assertIsNone(self.raw(DAYS[1])["index"])          # 原来那一行不改，补的另写一行
        self.assertEqual(self.raw(DAYS[1], "index")["index"], IDX[DAYS[1]])
        for t in ("20:10", "21:00", "23:30"):                  # 再来几趟：不重复发、不重复补、不再出门
            n = len(self.asks())
            self.day(DAYS[2], clock=t)
            self.assertEqual((pts(), len(flows()), len(self.asks())), (2, 2, n))
        self.raw(DAYS[1], "index")                             # 补的那一行只有一条

    def test_same_evening_fill(self):
        self.open()
        self.day(DAYS[0])
        self.day(DAYS[1], miss=True, clock="15:02")            # 15:05 以前的日 K 不算收盘价，不去问
        self.assertEqual((self.asks(), pts()), ([], 0))
        self.day(DAYS[1], miss=True, clock="15:06")
        self.assertEqual((len(self.asks()), pts()), (1, 0))    # 补上了，等 20:00 发
        self.day(DAYS[1], miss=True, clock="20:00")
        self.assertEqual((len(self.asks()), pts()), (1, 1))

    def test_source_lags_then_catches_up_same_evening(self):
        """收盘后日 K 来源通着，可还没更新到今天：不能让那份缓存新鲜到明早。过几分钟再问，当晚补上，八点照发。"""
        self.open()
        self.day(DAYS[0])
        d = DAYS[1]

        def come(clock, upto):
            self.at("%s %s" % (d, clock))
            self.feed.set_index(INDEX_SH, IDX[d], IDX[d])
            del self.feed.idx[INDEX_SH]                             # 行情源不给点位
            self.boards.index = {k: v for k, v in IDX.items() if k <= upto}
            self.run_cmd("position")
            track.wait()

        come("15:30", DAYS[0])                                      # 日 K 只到昨天
        self.assertEqual((len(self.asks()), pts()), (1, 0))
        come("15:32", DAYS[0])                                      # 五分钟内不再出门
        self.assertEqual(len(self.asks()), 1)
        come("15:40", DAYS[0])                                      # 过了五分钟，再问一次，还是没有
        self.assertEqual((len(self.asks()), pts()), (2, 0))
        come("20:00", d)                                            # 来源补上了：当晚取到，八点发
        self.assertEqual(len(self.asks()), 3)
        self.assertEqual(pts(), 1)

    def test_same_as_never_missing(self):
        want = self.play()
        self.assertEqual(want[0]["balance"], 10)               # 8 胜，中间连赢 5 天 +2
        for missing in (DAYS[1:3], DAYS[1:2], DAYS[2:4], DAYS[0:1], DAYS[0:3], DAYS[3:4], DAYS[5:8], DAYS[8:10]):
            with self.subTest(missing=missing):
                self.fresh()
                self.assertEqual(self.play(missing), want)

    def test_review_uses_filled_level(self):
        self.open()
        self.day(DAYS[0])
        self.day(DAYS[1], miss=True)
        self.assertIn("上证同期", self.run_cmd("review week"))
        self.assertNotIn("没取到上证点位", self.run_cmd("review week"))


class TestCannotFill(FillCase):
    def test_source_down_does_not_crash_or_hammer(self):
        self.open()
        self.day(DAYS[0])
        self.boards.fail = OSError("down")
        for i, t in enumerate(("15:30", "15:31", "15:32", "15:34")):
            self.day(DAYS[1], miss=True, clock=t)
            self.assertEqual(len(self.asks()), 1, t)           # 5 分钟里只出一次门
        self.day(DAYS[1], miss=True, clock="15:36")
        self.assertEqual(len(self.asks()), 2)
        self.assertEqual((pts(), book()["upto"]), (0, DAYS[0]))

    def test_board_feed_off_stays_home(self):
        self.open()
        self.day(DAYS[0])
        with mock.patch.object(config, "boards", lambda: None):
            self.day(DAYS[1], miss=True)
            self.day(DAYS[2], clock="15:30")
            self.assertEqual(book()["upto"], DAYS[0])
            self.day(DAYS[2], clock="20:00")
        self.assertEqual(self.asks(), [])
        self.assertIsNone(self.raw(DAYS[1])["index"])
        self.assertEqual((flows(), book()["upto"]), ([], DAYS[2]))   # 过了截止：12-08 作废，12-09 只当起点

    def test_months_old_hole_still_reachable(self):
        """看盘来源关了大半年再开：一次取的日 K 够长，那天的点位照样补得上。"""
        self.open()
        self.day(DAYS[0])
        with mock.patch.object(config, "boards", lambda: None):
            self.day(DAYS[1], miss=True)
        d, idx = date(2026, 12, 7), dict(IDX)
        while d < date(2027, 8, 2):
            d = tradecal.next_trading_day(d)
            idx.setdefault(d.isoformat(), 2000.0)
        self.boards.index = idx
        self.at("2027-08-02 10:00")
        self.run_cmd("position")
        track.wait()
        self.assertEqual([f["date"] for f in flows()], [DAYS[1]])


class TestPointsOffDays(FillCase):
    def test_days_with_points_off_are_not_paid(self):
        self.open()
        self.day(DAYS[0])
        config.configure(points_enabled=False)
        self.day(DAYS[1])
        self.boards.fail = OSError("down")
        self.day(DAYS[2], miss=True)
        config.configure(points_enabled=True)
        self.boards.fail = None
        self.day(DAYS[3], clock="16:00")
        self.day(DAYS[3], clock="20:00")
        self.day(DAYS[4])
        self.assertEqual([f["date"] for f in flows()], [DAYS[4]])  # 关着的 12-08、12-09 不补；12-10 跟补上的 12-09 比，输


class TestOpenRow(FillCase):
    def opened(self, at):
        self.at(at)
        idx = self.feed.idx.pop(INDEX_SH)
        self.boards.index = {"2026-12-04": 3005.0}
        self.boards.fail = OSError("down")
        self.open(hold=False)
        self.feed.idx[INDEX_SH] = idx
        track.wait()
        self.boards.fail = None

    def test_opened_after_close_first_day_counts(self):
        self.opened(DAYS[0] + " 16:00")
        self.assertIsNone(self.raw(DAYS[0], "open")["index"])
        self.at(DAYS[1] + " 10:00")
        self.feed.set("600000", 10.0)
        self.run_cmd("buy 600000 100")
        self.day(DAYS[1])
        self.assertEqual(self.raw(DAYS[0], "index")["index"], IDX[DAYS[0]])
        self.assertEqual([f["date"] for f in flows()], [DAYS[1]])

    def test_opened_before_the_bell_uses_previous_close(self):
        self.opened(DAYS[0] + " 08:30")
        with mock.patch.dict(IDX, {"2026-12-04": 3005.0}):
            self.day(DAYS[0])
        self.assertEqual(self.raw(DAYS[0], "index")["index"], 3005.0)
        self.assertEqual(self.raw(DAYS[0])["index"], IDX[DAYS[0]])
