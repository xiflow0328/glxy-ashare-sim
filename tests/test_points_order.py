# -*- coding: utf-8 -*-
"""同一串日线，上证点位什么时候到、机哪天哪个钟点来领：只要点位都在截止（下一个交易日 20:00）前到了，最后的积分、连胜、
每天发几分、每条流水都一样；过了截止才到的那天作废，连胜不断，后一天只当起点，其余照常。
没到的时候那天和之后的都不结，回执里说在等哪天；发出去的分从不收回。
前一半不预设答案：拿「一天都没缺、每晚八点来」那一遍的本子当标准。后一半的答案由 expect 另算（一天一天照规矩数，不调 points）。"""
import itertools
import random
from unittest import mock

from ashare_sim import config, points, track
from ashare_sim.feeds.base import INDEX_SH
from .fakes import on_screen
from .test_points import DAYS, PointsCase, book, flows, pts

import board_server

DOWN = "取不到"
OFF = "没开"
LATE = "慢一步"          # 来源通着，日 K 只到缺的那天的前一天
CLOCKS = ("15:30", "19:50", "20:00", "21:30", "次日 08:50")
EVERY = ("15:30", "20:00")


def lines():
    """每条流水，去掉写下的时刻。"""
    return [{k: v for k, v in f.items() if k not in ("ts", "time")} for f in flows()]


def at(i, clock):
    """第 i 天那一趟的时刻：(文字, 第几天, 几点)。次日早上算下一天的。"""
    if clock.startswith("次日"):
        i, clock = i + 1, clock[3:]
    return "%s %s" % (DAYS[i], clock), (i, clock)


class OrderCase(PointsCase):
    def play(self, path, holes=None, visits=None, how=DOWN, points_off=(), open_hole=None):
        """path：开户那天起每天的上证收盘。holes：{哪天（序号）收盘时没给点位: 看盘来源从 (第几天, 几点) 起才有它}。
        还缺着的时候 how = 取不到 / 没开 / 慢一步（前两种是整个来源都没有，别的日子也取不了）。visits：每天哪几个钟点有人来（默认 15:30 和 20:00）。
        points_off：哪几天积分关着。open_hole：开户那一刻的点位也没取到，从 (第几天, 几点) 起才有。"""
        self.tearDown()
        self.setUp()
        holes = holes or {}
        idx = dict(zip(DAYS, path))
        self.boards.index = dict(idx)
        if open_hole:
            self.boards.fail = OSError("down")
            keep = self.feed.idx.pop(INDEX_SH)
            self.open()
            self.feed.idx[INDEX_SH] = keep
        else:
            self.open()
        n, top = len(idx), 0
        trips = [(i, c) for i in range(n) for c in (visits[i] if visits else EVERY)] + [(n, "08:40"), (n, "08:50")]
        for i, clock in trips:
            text, t = at(i, clock)
            lack = [h for h, back in holes.items() if (h, "15:00") <= t < back]
            down = bool(open_hole and t < open_hole) or bool(lack) and how != LATE
            self.boards.index = {d: v for k, (d, v) in enumerate(idx.items()) if not lack or how != LATE or k < min(lack)}
            config.configure(points_enabled=i not in points_off)
            self.boards.fail = OSError("down") if down and how != OFF else None
            with mock.patch.object(config, "boards", (lambda: None) if down and how == OFF else config.boards):
                self.at(text)
                if i < n:
                    self.feed.set_index(INDEX_SH, path[i], path[i])
                    if i in holes:
                        del self.feed.idx[INDEX_SH]
                self.run_cmd("position")
                track.wait()
            self.assertGreaterEqual(pts(), top)                  # 没兑换过：余额任何时刻都不减少
            top = pts()
        b = book()
        self.assertEqual(b["balance"], b["earned"] - b["spent"])
        self.assertTrue(all(f["kind"] == "earn" and f["points"] > 0 for f in flows()))
        dates = [f["date"] for f in flows()]
        self.assertEqual(dates, sorted(set(dates)))              # 按日期一天一天结，一天只发一次
        return {k: b[k] for k in ("balance", "earned", "streak", "upto")}, lines()


def random_path(rnd):
    path = [3000]
    while len(path) < 13:
        path.append(path[-1] + rnd.choice((-30, -20, -10, -10, 10, 25)))
    return path


def random_visits(rnd):
    """每天至少来一趟（不然那天没有日线），钟点随便。"""
    return [sorted(rnd.sample(CLOCKS, rnd.randint(1, 3)), key=CLOCKS.index) for _ in range(13)]


class TestSameInTheEnd(OrderCase):
    # 跌 = 赢。第 2 天大跌、第 3 天小涨：缺了第 2 天，第 3 天隔着比会赢，单独比是输
    TRAP = (3010, 3000, 2900, 2950, 2940, 2930, 2920, 2910, 2900, 2890, 2895, 2880, 2870)

    def test_one_hole_by_arrival(self):
        want = self.play(self.TRAP)
        for hole, how in itertools.product((1, 2, 5), (DOWN, OFF)):
            for back in ((hole, "19:50"), (hole, "20:00"), (hole + 1, "08:50"), (hole + 1, "15:30"), (hole + 1, "20:00")):
                with self.subTest(hole=hole, back=back, how=how):
                    self.assertEqual(self.play(self.TRAP, {hole: back}, how=how), want)

    def test_points_switched_off_while_waiting(self):
        """在等点位的那天积分是开着的；第二天把积分关了，再打开：等的那天照样结，关着的那几天不结也不断连胜。"""
        for off in ((3,), (3, 4), (4, 5)):
            want = self.play(self.TRAP, points_off=off)
            for back in ((2, "20:00"), (3, "15:30")):
                with self.subTest(off=off, back=back):
                    self.assertEqual(self.play(self.TRAP, {2: back}, points_off=off), want)

    def test_random_paths(self):
        rnd = random.Random(1224)
        backs = lambda h: ((h, "19:50"), (h, "20:00"), (h, "21:30"), (h + 1, "08:50"), (h + 1, "15:30"))     # noqa: E731
        for n in range(300):
            path = random_path(rnd)
            how, holes = rnd.choice((DOWN, OFF, LATE, LATE)), {}
            for h in sorted(rnd.sample(range(12), rnd.randint(1, 5))):
                if how == LATE or h > max(holes, default=-9) + 1:    # 整个来源断供的，两段之间要有一天是通的，点位才算到过
                    holes[h] = rnd.choice(backs(h))
            off = sorted(rnd.sample(range(1, 13), rnd.choice((0, 0, 2))))
            visits = random_visits(rnd)
            kw = dict(how=how, visits=visits,
                      open_hole=(0, rnd.choice(("15:30", "20:00"))) if rnd.random() < 0.2 else None)
            with self.subTest(n=n, path=path, holes=holes, off=off, **kw):
                want = self.play(path, points_off=off, visits=[("20:00",)] * 13)
                self.assertEqual(self.play(path, holes, points_off=off, **kw), want)
                self.assertEqual(book()["skipped"], [])

    def test_open_row_hole(self):
        want = self.play(self.TRAP)
        for holes, back in itertools.product(({}, {0: (1, "08:50")}), ((0, "20:00"), (1, "20:00"), (2, "15:30"))):
            with self.subTest(holes=holes, back=back):
                self.assertEqual(self.play(self.TRAP, holes, open_hole=back), want)


def expect(path, holes):
    """每天 15:30、20:00 都有人来时该是什么样：({作废的天}, {只当起点的天}, 连胜, [(日期, 几分, 连胜)])。股价不动：跌 = 赢。
    holes：{哪天缺: 从 (第几天, 几点) 起才有}。第 h 天作废 = 到第 h+1 天 20:00 那一趟还没有。"""
    void = {h for h, back in holes.items() if back > (h + 1, "20:00")}
    start, streak, paid = set(), 0, []
    for i in range(1, len(path)):
        # 第 i 天是哪一趟结的：点位齐了的那一趟；前一天作废的，最早也要等到它截止的那一趟（正是第 i 天 20:00）
        when = max([(i, "20:00")] + [holes[k] for k in (i - 1, i) if k in holes and k not in void])
        if i in void:
            continue
        if i - 1 in void and holes[i - 1] > when:
            start.add(i)
            continue
        streak = streak + 1 if path[i] < path[i - 1] else 0
        if streak:
            paid.append((DAYS[i], 3 if streak % 5 == 0 else 1, streak))
    return void, start, streak, paid


class TestPastTheDeadline(OrderCase):
    def check(self, path, holes, how=DOWN):
        got, _ = self.play(path, holes, how=how)
        void, start, streak, paid = expect(path, holes)
        self.assertEqual([(f["date"], f["points"], f["streak"]) for f in flows()], paid)
        self.assertEqual((got["streak"], got["balance"], got["upto"]), (streak, sum(p for _d, p, _s in paid), DAYS[len(path) - 1]))
        self.assertEqual([x["date"] for x in book()["skipped"]], [DAYS[i] for i in sorted(void | start) if i])
        return void - {0}

    def test_one_late_day(self):
        path = [3000 - 10 * i for i in range(13)]
        for how in (DOWN, OFF):
            self.assertEqual(self.check(path, {4: (5, "21:30")}, how), {4})
            # 第 1~3 天连赢 3 天，第 4 天作废、第 5 天当起点，第 6 天是连赢第 4 天，第 7 天是第 5 天加 2 分
            self.assertEqual([(f["date"], f["points"], f["streak"]) for f in flows()][2:5],
                             [(DAYS[3], 1, 3), (DAYS[6], 1, 4), (DAYS[7], 3, 5)])

    def test_random_paths_with_late_days(self):
        rnd = random.Random(1225)
        voids = 0
        for n in range(300):
            path = random_path(rnd)
            holes, busy = {}, -1
            for h in sorted(rnd.sample(range(1, 11), rnd.randint(1, 4))):
                if h <= busy:
                    continue
                late = rnd.random() < 0.6
                back = (h + 2, "15:30") if late else rnd.choice(((h, "20:00"), (h + 1, "15:30"), (h + 1, "20:00")))
                holes[h], busy = back, back[0]
            how = rnd.choice((DOWN, OFF))
            with self.subTest(n=n, path=path, holes=holes, how=how):
                voids += len(self.check(path, holes, how))
        self.assertGreater(voids, 100)


class TestWaiting(OrderCase):
    def day(self, i, idx, miss=False, cmd="points", clock=None):
        """不写 clock：15:30、20:00 各来一趟，返回后一趟的回执。"""
        if clock is None:
            self.day(i, idx, miss, cmd, "15:30")
            clock = "20:00"
        self.at("%s %s" % (DAYS[i], clock))
        self.feed.set_index(INDEX_SH, idx, idx)
        if miss:
            del self.feed.idx[INDEX_SH]
        out = self.run_cmd(cmd)
        track.wait()
        return out

    def page(self):
        return on_screen(board_server.page("alpha", token="t", tab="points")[1])

    def test_waits_until_it_arrives_then_in_order(self):
        self.open()
        path = [3000 - 10 * i for i in range(4)]
        self.boards.index = dict(zip(DAYS, path))
        self.day(0, path[0])
        self.day(1, path[1])
        self.assertEqual(pts(), 1)
        self.boards.fail = OSError("down")
        say = "%s 的上证收盘还没到，到了再发" % DAYS[2][5:]
        for i, clock in ((2, "15:30"), (2, "20:00"), (3, "15:30"), (3, "19:50")):
            out = self.day(i, path[i], miss=i == 2, clock=clock)
            self.assertIn(say, out)
            self.assertIn("最晚等到%s 20:00，还没有那天就不算，连赢不断" % (" " + DAYS[3][5:] if i == 2 else "今晚"), out)
            self.assertNotIn("board_feed", out)                 # 来源开着，只是没取到
            self.assertEqual((pts(), len(flows()), book()["upto"]), (1, 1, DAYS[1]))
        self.assertIn(say, self.page())
        self.boards.fail = None
        self.day(3, path[3], clock="20:00")
        self.assertEqual([(f["date"], f["points"], f["streak"]) for f in flows()], [(DAYS[i], 1, i) for i in (1, 2, 3)])
        self.assertNotIn("还没到", self.run_cmd("points"))
        self.assertNotIn("还没到", self.page())

    def test_day_after_the_hole_is_one_day_against_one_day(self):
        """第 2 天大跌、第 3 天小涨：隔着第 2 天比会赢，一天对一天是输。"""
        self.open()
        path = TestSameInTheEnd.TRAP
        self.boards.index = dict(zip(DAYS, path))
        self.day(0, path[0])
        self.day(1, path[1])
        self.boards.fail = OSError("down")
        self.day(2, path[2], miss=True)
        self.boards.fail = None
        self.day(3, path[3])
        self.day(4, path[4])
        self.assertEqual([f["date"] for f in flows()], [DAYS[1], DAYS[2], DAYS[4]])

    def test_feed_off_and_no_index_moves_on_every_day(self):
        """看盘来源关着、行情源又不给指数：每天到了截止就作废，不会永远停在头一天。"""
        self.open()
        self.day(0, 3000)
        with mock.patch.object(config, "boards", lambda: None):
            for i in range(1, 10):
                out = self.day(i, 3000, miss=True)
                self.assertIn(DAYS[i][5:] + " 的上证收盘还没到", out)
                self.assertIn("看盘来源关着（board_feed 是 off），打开才取得到", out)
                self.assertEqual(book()["upto"], DAYS[i - 1])
            self.assertIn("看盘来源关着", self.page())
            self.assertIn("、%s 的上证收盘一直没取到，那几天没算，连赢不断" % DAYS[8][5:], self.page())
        self.assertEqual((pts(), flows()), (0, []))
        self.assertEqual([x["date"] for x in book()["skipped"]], DAYS[1:9])
        self.assertEqual([c for c in self.boards.calls if c[0] == "index"], [])
        self.boards.index = {d: 3000.0 - 10 * i for i, d in enumerate(DAYS)}
        self.day(10, 2900)                                       # 开了：没过截止的 DAYS[9] 跟补上的前一天比，今天跟 DAYS[9] 比
        self.assertEqual([(f["date"], f["streak"]) for f in flows()], [(DAYS[9], 1), (DAYS[10], 2)])

    def test_open_row_missing_says_opening_day(self):
        self.at(DAYS[0] + " 16:00")
        self.boards.fail = OSError("down")
        keep = self.feed.idx.pop(INDEX_SH)
        self.open(hold=False)
        self.feed.idx[INDEX_SH] = keep
        say = "开户那天（%s）的上证点位" % DAYS[0][5:]
        out = self.day(1, 2990)
        self.assertIn(say + "还没到，到了再发", out)
        self.assertIn("还没有%s 就不算" % DAYS[1][5:], out)
        self.assertEqual(book()["upto"], "")
        self.assertIn(say + "一直没取到，%s 没算，连赢不断" % DAYS[1][5:], (self.day(2, 2980), self.run_cmd("points"))[1])
        self.assertEqual([x["date"] for x in book()["skipped"]], [DAYS[1]])   # 这天自己有点位：后一天照常拿它当基准

    def test_day_the_market_was_shut_is_not_waited_for(self):
        """休市表漏填：那天记了一条没有点位的日线，日 K 里前后都有、没有那天。不是交易日，不等也不断连胜。"""
        self.open()
        self.boards.index = {d: 3000.0 - 10 * i for i, d in enumerate(DAYS) if i != 2}
        self.day(0, 3000)
        self.day(1, 2990)
        self.day(2, 0.0, miss=True)
        self.day(3, 2970)
        self.assertEqual([(f["date"], f["streak"]) for f in flows()], [(DAYS[1], 1), (DAYS[3], 2)])
        self.assertNotIn("还没到", self.run_cmd("points"))

    def test_source_that_gave_nothing_is_asked_again(self):
        """换了来源：上次问的那个不给指数，缓存过期后照样再问。"""
        self.open()
        self.day(0, 3000)
        self.day(1, 2990, miss=True)
        self.assertEqual(pts(), 0)
        self.boards.index = {DAYS[0]: 3000.0, DAYS[1]: 2990.0, DAYS[2]: 2980.0}
        self.day(2, 2980, clock="10:00")
        self.day(2, 2980)
        self.assertEqual([f["date"] for f in flows()], DAYS[1:3])


class TestDoorKnocks(OrderCase):
    def test_twenty_commands_one_trip(self):
        self.open()
        self.at(DAYS[0] + " 15:30")
        self.run_cmd("position")
        self.boards.fail = OSError("down")
        n0 = len([c for c in self.boards.calls if c[0] == "index"])
        for i in range(20):
            self.at("%s 15:3%d" % (DAYS[1], i // 5))              # 四分钟里敲 20 条
            self.feed.idx.pop(INDEX_SH, None)
            self.run_cmd(("position", "points", "review", "history")[i % 4])
            track.wait()
        self.assertEqual(len([c for c in self.boards.calls if c[0] == "index"]) - n0, 1)

    def test_past_the_deadline_still_one_trip(self):
        """过了截止连着敲：出一趟门，没取到就作废，后面不再为它出门。"""
        self.open()
        self.boards.fail = OSError("down")
        for i, clock in ((0, "15:30"), (1, "15:30")):
            self.at("%s %s" % (DAYS[i], clock))
            if i:
                self.feed.idx.pop(INDEX_SH, None)
            self.run_cmd("position")
            track.wait()
        self.feed.set_index(INDEX_SH, 2990, 2990)
        n0 = len([c for c in self.boards.calls if c[0] == "index"])
        for i in range(20):
            self.at("%s 20:0%d" % (DAYS[2], i // 5))
            self.run_cmd(("position", "points", "review", "history")[i % 4])
            track.wait()
        self.assertEqual(len([c for c in self.boards.calls if c[0] == "index"]) - n0, 1)
        self.assertEqual([x["date"] for x in book()["skipped"]], [DAYS[1], DAYS[2]])
