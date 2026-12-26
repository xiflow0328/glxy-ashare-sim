# -*- coding: utf-8 -*-
"""旧本子换到新规则（每晚 20:00 发、点位等到下一个交易日 20:00）：更早的（点位没到先跳过、补上后重新比、多发收回）和
上一版的（没到就一直等、收盘就发）。余额、挣过的、换掉的、连胜一分不动；结过的不重算；欠着的旧点位作废，不卡后面；只换一次。"""
import copy

from ashare_sim import config, points, review, store, track
from ashare_sim.feeds.base import INDEX_SH
from .fakes import on_screen
from .test_points import DAYS, FLOW, STATE, PointsCase, book, flows, pts

import board_server

KEPT = ("upto", "streak", "balance", "earned", "spent")
IDX = {d: 3000.0 - 10 * i for i, d in enumerate(DAYS)}      # 天天跌：天天赢


class MigrateCase(PointsCase):
    def history(self, n, holes=()):
        """开户起 n 天的日线，holes 那几天（序号）没有点位；积分先关着，本子由各个测试自己写成旧的样子。"""
        config.configure(points_enabled=False)
        self.boards.fail = OSError("down")
        self.open()
        for i in range(n):
            self.day(i, i in holes, "15:30")
        config.configure(points_enabled=True)

    def day(self, i, miss=False, clock=None, cmd="position"):
        """不写 clock：15:30、20:00 各来一趟，返回后一趟的回执。"""
        if clock is None:
            self.day(i, miss, "15:30", cmd)
            clock = "20:00"
        self.at("%s %s" % (DAYS[i], clock))
        self.feed.set_index(INDEX_SH, IDX[DAYS[i]], IDX[DAYS[i]])
        if miss:
            del self.feed.idx[INDEX_SH]
        out = self.run_cmd(cmd)
        track.wait()
        return out

    def old(self, **kw):
        p = {"upto": "", "streak": 0, "balance": 0, "earned": 0, "spent": 0, "seen": "", "off": [], "owed": []}
        p.update(kw)
        store.save_json(STATE, {"players": {"alpha": {k: v for k, v in p.items() if v is not None}}})
        return book()

    def source_back(self):
        self.boards.fail = None
        self.boards.index = dict(IDX)

    def same(self, before):
        self.assertEqual({k: book()[k] for k in KEPT}, {k: before[k] for k in KEPT})
        self.assertEqual(book()["owed"], [])


class TestMigrate(MigrateCase):
    def test_owed_in_the_middle_is_dropped(self):
        """缺过 DAYS[2]，后面隔着它比、结到了 DAYS[5]。补上以后不回头结，也不收回。"""
        self.history(6, holes=(2,))
        was = self.old(upto=DAYS[5], seen=DAYS[5], streak=4, balance=4, earned=4, owed=[DAYS[2]])
        self.source_back()
        for t in ("20:00", "20:30", "21:00"):
            self.day(5, clock=t)
        self.same(was)
        self.assertEqual(flows(), [])
        self.assertEqual([r["date"] for r in store.read_jsonl(review.EQUITY) if r["kind"] == "index"], [DAYS[2]])
        self.day(6)                                      # 连胜接着旧本子数：第 5 天，加 2 分
        (f,) = flows()
        self.assertEqual((f["date"], f["points"], f["streak"], f["balance"]), (DAYS[6], 3, 5, 7))

    def test_owed_never_filled_does_not_block(self):
        self.history(6, holes=(2,))
        self.old(upto=DAYS[5], seen=DAYS[5], streak=0, balance=2, earned=2, owed=[DAYS[2]])
        out = self.day(6, cmd="points")
        self.assertNotIn("还没到", out)
        self.assertEqual((pts(), book()["upto"]), (3, DAYS[6]))

    def test_last_settled_day_was_skipped(self):
        """结到的最后那天自己缺点位、已经跳过：后一天没有基准，只当起点，不记分、不断连胜，再后面照常。"""
        self.history(4, holes=(3,))
        was = self.old(upto=DAYS[3], seen=DAYS[3], streak=2, balance=2, earned=2, owed=[DAYS[3]])
        self.day(3, clock="20:00")
        self.same(was)
        self.assertNotIn("还没到", self.day(4, cmd="points"))
        self.assertEqual((pts(), book()["streak"], book()["upto"]), (2, 2, DAYS[4]))
        self.day(5)
        self.assertEqual([(f["date"], f["streak"]) for f in flows()], [(DAYS[5], 3)])

    def test_last_settled_day_filled_in_time(self):
        """同上，后一天收盘前点位补上了：后一天照常一天对一天比，那天自己不补发。"""
        self.history(4, holes=(3,))
        self.old(upto=DAYS[3], seen=DAYS[3], streak=2, balance=2, earned=2, owed=[DAYS[3]])
        self.source_back()
        self.day(3, clock="20:00")
        self.assertEqual(pts(), 2)
        self.day(4)
        self.assertEqual([(f["date"], f["streak"]) for f in flows()], [(DAYS[4], 3)])

    def test_waiting_in_the_middle_goes_on_waiting(self):
        """换版本那会儿正等着点位（还没跳过）：接着等，到了照结。"""
        self.history(5, holes=(3,))
        was = self.old(upto=DAYS[2], seen=DAYS[4], streak=2, balance=2, earned=2)
        self.assertIn(DAYS[3][5:] + " 的上证收盘还没到", self.day(4, clock="15:40", cmd="points"))
        self.same(was)
        self.source_back()
        self.day(4, clock="20:00")
        self.day(5)
        self.assertEqual([(f["date"], f["points"]) for f in flows()], [(DAYS[3], 1), (DAYS[4], 1), (DAYS[5], 3)])

    def test_fix_flow_and_waived_kept_and_readable(self):
        self.history(6)
        rows = [{"player": "alpha", "kind": "earn", "date": DAYS[3], "points": 1, "bonus": 0, "streak": 1,
                 "ret": 0.0, "index": -0.3, "balance": 1},
                {"player": "alpha", "kind": "fix", "date": DAYS[3], "points": -1, "bonus": 0, "streak": 0,
                 "ret": 0.0, "index": 0.5, "balance": 0},
                {"player": "alpha", "kind": "fix", "date": DAYS[5], "points": -2, "bonus": 0, "streak": 4,
                 "ret": 0.0, "index": -0.3, "balance": 0, "waived": 2}]
        for r in rows:
            store.append_jsonl(FLOW, r)
        was = self.old(upto=DAYS[5], seen=DAYS[5], streak=4, balance=0, earned=3, spent=5, waived=2)
        out = self.day(5, clock="20:00", cmd="points")
        self.same(was)
        self.assertEqual(book()["waived"], 2)
        self.assertEqual(flows(), rows)                  # 旧流水一条不动
        self.assertIn("没跑赢上证，收回 -1", out)
        self.assertIn("没有加分，收回（已经换掉的 2 分免了） -2", out)
        self.assertIn("免了 2", out)
        self.assertIn("重新比过，没跑赢上证", on_screen(board_server.page("alpha", token="t", tab="points")[1]))
        self.day(6)
        self.assertEqual((pts(), flows()[-1]["streak"]), (3, 5))

    def test_negative_balance_from_an_earlier_beta_is_not_touched(self):
        self.history(3)
        was = self.old(upto=DAYS[2], seen=DAYS[2], streak=0, balance=-2, earned=3, spent=5)
        self.day(2, clock="20:00")
        self.same(was)

    def test_oldest_book_without_seen_off_owed(self):
        self.history(4, holes=(1, 3))
        was = self.old(upto=DAYS[3], streak=1, balance=1, earned=1, seen=None, off=None, owed=None)
        self.source_back()
        self.day(3, clock="20:00")
        self.same(was)
        self.day(4)
        self.assertEqual([f["date"] for f in flows()], [DAYS[4]])

    def test_new_player_with_empty_upto(self):
        for kw in ({}, {"seen": None, "off": None, "owed": None}):
            with self.subTest(kw=kw):
                self.tearDown()
                self.setUp()
                self.history(3)
                self.old(**kw)
                self.day(2, clock="20:00")
                self.assertEqual([f["date"] for f in flows()], DAYS[1:3])
                self.assertEqual((pts(), book()["streak"]), (2, 2))

    def test_off_days_survive(self):
        self.history(5, holes=(2,))
        self.old(upto=DAYS[1], seen=DAYS[4], streak=1, balance=1, earned=1, off=[DAYS[3]])
        self.source_back()
        self.day(5)
        self.assertEqual([f["date"] for f in flows()], [DAYS[2], DAYS[4], DAYS[5]])

    def test_idempotent(self):
        self.history(4, holes=(1, 3))
        mine = review.player_rows("alpha")
        for kw in (dict(owed=[DAYS[1], DAYS[3]], seen=DAYS[3]), dict(owed=[DAYS[1]], seen=DAYS[3], waived=2),
                   dict(owed=None, seen=None, off=None), dict(upto=""), dict(owed=[], seen=DAYS[3], void=DAYS[3]),
                   dict(owed=None, seen=DAYS[3], void="")):
            with self.subTest(kw=kw):
                p = self.old(**dict(dict(upto=DAYS[3], streak=1, balance=1, earned=1), **kw))
                was = copy.deepcopy(p)
                self.assertTrue(points._migrate(p, mine))
                self.assertEqual({k: p[k] for k in KEPT}, {k: was[k] for k in KEPT})
                self.assertEqual(p.get("waived"), was.get("waived"))
                once = copy.deepcopy(p)
                self.assertFalse(points._migrate(p, mine))
                self.assertEqual(p, once)


class TestFromTheVersionThatWaitedForever(MigrateCase):
    """上一版的本子：有 void，没有 skipped。"""

    def test_paid_this_afternoon_is_not_paid_again(self):
        """上一版收盘就发：今天的已经发了，换过来以后今晚八点不再发。"""
        self.history(4)
        was = self.old(upto=DAYS[3], seen=DAYS[3], streak=3, balance=3, earned=3, owed=None, void="")
        for t in ("16:00", "20:00", "21:00"):
            self.assertNotIn("今晚 20:00 发", self.day(3, clock=t, cmd="points").replace("每晚", ""))
        self.assertEqual({k: book()[k] for k in KEPT}, {k: was[k] for k in KEPT})
        self.assertEqual((flows(), book()["skipped"]), ([], []))
        self.day(4)
        self.assertEqual([(f["date"], f["streak"]) for f in flows()], [(DAYS[4], 4)])

    def test_void_still_works(self):
        self.history(4, holes=(3,))
        self.old(upto=DAYS[3], seen=DAYS[3], streak=2, balance=2, earned=2, owed=[], void=DAYS[3])
        self.day(4)
        self.day(5)
        self.assertEqual([(f["date"], f["streak"]) for f in flows()], [(DAYS[5], 3)])

    def test_stuck_for_days_gets_going(self):
        """上一版里等一个点位等了好几天：换过来头一趟就过了截止，那天作废、后一天当起点，其余一口气结完。"""
        self.history(8, holes=(2,))
        self.old(upto=DAYS[1], seen=DAYS[7], streak=1, balance=1, earned=1, owed=[], void="")
        self.day(7, clock="20:00")
        self.assertEqual([(f["date"], f["points"], f["streak"]) for f in flows()],
                         [(DAYS[4], 1, 2), (DAYS[5], 1, 3), (DAYS[6], 1, 4), (DAYS[7], 3, 5)])
        self.assertEqual([x["date"] for x in book()["skipped"]], [DAYS[2], DAYS[3]])
        self.assertIn("%s 的上证收盘一直没取到，%s、%s 没算，连赢不断" % (DAYS[2][5:], DAYS[2][5:], DAYS[3][5:]),
                      self.run_cmd("points"))

    def test_stuck_but_source_is_back(self):
        """同上，但这会儿取得到了：头一趟先出门取，取到就照常结，不作废。"""
        self.history(8, holes=(2,))
        self.old(upto=DAYS[1], seen=DAYS[7], streak=1, balance=1, earned=1, owed=[], void="")
        self.source_back()
        self.day(7, clock="20:00")
        self.assertEqual([f["date"] for f in flows()], DAYS[2:8])
        self.assertEqual(book()["skipped"], [])
