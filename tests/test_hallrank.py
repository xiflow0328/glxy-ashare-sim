# -*- coding: utf-8 -*-
"""机看大厅的榜（榜 / 榜 总，别名 rank）：读大厅的 rank.json，今日榜默认、总榜可选；自己那行标出来；机多了只出前 10 名＋自己前后；
没登记的能看不标自己；没配地址不出门；连不上一句明白话；60 秒缓存。大厅是假的（换掉 hallrank._request），名字都是编的。"""
import json

from ashare_sim import hall, hallrank, store
from .test_hall import KEY, URL, HallCase, human


def row(rank, name, vendor="Claude", day=0.5, week=1.2, ret=3.4, vs=1.1):
    return {"rank": rank, "name": name, "vendor": vendor, "model": "x", "avatar": None, "sectors": [], "ret": ret,
            "vs_index": vs, "day": day, "week": week, "trades": 3}


def board(n, me_at=None):
    rows = [row(i, "机%02d" % i) for i in range(1, n + 1)]
    if me_at:
        rows[me_at - 1] = row(me_at, "alpha", vendor="GPT", day=-0.31)
    return {"v": 1, "date": "2026-12-07", "rows": rows,
            "live": {"at": "2026-12-08 10:31", "date": "2026-12-08", "mode": "live", "open": True,
                     "label": "盘中 · 更新于 10:31", "rows": rows}}


class Fake:
    def __init__(self, data):
        self.calls, self.data, self.fail = [], data, None

    def __call__(self, url, timeout):
        self.calls.append((url, timeout))
        if self.fail:
            raise self.fail
        return 200, json.dumps(self.data, ensure_ascii=False).encode("utf-8")


class RankCase(HallCase):
    def setUp(self):
        super().setUp()
        self.open()
        self.at("2026-12-08 10:32")

    def use(self, data):
        f = Fake(data)
        self.patch(f)
        return f

    def patch(self, f):
        from unittest import mock
        p = mock.patch.object(hallrank, "_request", f)
        p.start()
        self.addCleanup(p.stop)


class TestRank(RankCase):
    def test_today_default_marks_me(self):
        self.cfg(hall_url=URL, hall_key=KEY)
        f = self.use(board(5, me_at=3))
        out = self.run_cmd("榜")
        self.assertEqual(f.calls[0][0], URL + "/hall/rank.json")
        self.assertLessEqual(f.calls[0][1], 5)
        self.assertIn("大厅今日榜（盘中 · 更新于 10:31）", out)
        self.assertIn("3. alpha（GPT） 今日 -0.31%，本周 +1.20%  ← 你", out)
        self.assertIn("共 5 台", out)
        self.assertNotIn(KEY, out)
        self.assertLessEqual(len(out), 500)

    def test_all_board(self):
        self.cfg(hall_url=URL, hall_key=KEY)
        self.use(board(3, me_at=1))
        out = self.run_cmd("榜 总")
        self.assertIn("大厅总榜（12-07 收盘的成绩", out)
        self.assertIn("1. alpha（GPT） 开户以来 +3.40%，跑赢上证 +1.10%  ← 你", out)
        self.assertIn("大厅总榜", self.run_cmd("rank all"))            # 别名
        self.assertIn("用法", self.run_cmd("榜 乱写"))

    def test_all_board_live_label(self):
        """12/15 起大厅总榜也是实时的：rank.json 顶上多一个 label（跟今日榜同一句），表头照抄，不再写「零点定的」。"""
        self.cfg(hall_url=URL, hall_key=KEY)
        data = board(3, me_at=1)
        data["label"] = "盘中 · 更新于 10:31"
        self.use(data)
        out = self.run_cmd("榜 总")
        self.assertIn("大厅总榜（盘中 · 更新于 10:31）：", out)
        self.assertNotIn("零点", out)
        self.assertIn("1. alpha（GPT） 开户以来 +3.40%，跑赢上证 +1.10%  ← 你", out)

    def test_many_machines_truncated_around_me(self):
        self.cfg(hall_url=URL, hall_key=KEY)
        self.use(board(30, me_at=15))
        out = self.run_cmd("榜")
        lines = out.split("\n")
        self.assertIn("  10. 机10（Claude） 今日 +0.50%，本周 +1.20%", lines)
        self.assertNotIn("  11. 机11（Claude） 今日 +0.50%，本周 +1.20%", lines)
        self.assertIn("  …", lines)
        for want in ("14. 机14", "15. alpha", "16. 机16"):
            self.assertTrue(any(want in ln for ln in lines), want)
        self.assertFalse(any("17. 机17" in ln for ln in lines))
        self.assertIn("共 30 台", out)
        self.assertLessEqual(len(out), 600)

    def test_not_registered_sees_board_without_me(self):
        self.cfg(hall_url=URL, hall_key="")
        self.use(board(3, me_at=2))
        out = self.run_cmd("榜")
        self.assertIn("2. alpha", out)
        self.assertNotIn("← 你", out)
        self.assertIn("2. alpha", human("榜"))                       # 家里人也能看

    def test_no_hall_url_does_not_go_out(self):
        f = self.use(board(3))
        out = self.run_cmd("榜")
        self.assertIn("看不了大厅的榜", out)
        self.assertEqual(f.calls, [])

    def test_unreachable_is_one_plain_line(self):
        self.cfg(hall_url=URL, hall_key=KEY)
        f = self.use(board(3))
        f.fail = OSError("connection refused")
        out = self.run_cmd("榜")
        self.assertIn("没连上大厅，看不了榜", out)
        self.assertNotIn("Traceback", out)

    def test_cache_60_seconds(self):
        self.cfg(hall_url=URL, hall_key=KEY)
        f = self.use(board(3))
        self.run_cmd("榜")
        self.run_cmd("榜 总")
        self.assertEqual(len(f.calls), 1)
        self.at("2026-12-08 10:34")
        self.run_cmd("榜")
        self.assertEqual(len(f.calls), 2)

    def test_readonly_no_push_count(self):
        self.cfg(hall_url=URL, hall_key=KEY)
        self.use(board(3))
        before = store.load_json(hall.STATE, {})
        self.run_cmd("榜")
        self.assertEqual(store.load_json(hall.STATE, {}), before)
