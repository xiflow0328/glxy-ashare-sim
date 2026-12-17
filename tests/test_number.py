# -*- coding: utf-8 -*-
"""档案号：NO. + 开户日 YYMMDD + 三位序号（同一张桌、同一天里开户的先后），存进账户就不再变。看板和机的「档案」回执是同一个号。"""
import re

from ashare_sim import engine, hall, store
from .fakes import SimCase

import board_server


def accounts():
    return store.load_json(engine.ACCOUNTS, {})


class TestNumber(SimCase):
    def setUp(self):
        super().setUp()
        self.at("2026-12-08 10:00")

    def board(self, player):
        h = board_server.page(player, token="t", tab="profile")[1]
        return re.search(r'<span class="mono">([^<]+)</span>', h).group(1)

    def test_order_of_the_day(self):
        self.open("alpha")
        self.open("beta")
        self.at("2026-12-09 10:00")
        self.open("gamma")
        want = {"alpha": "NO.261208001", "beta": "NO.261208002", "gamma": "NO.261209001"}
        self.assertEqual({p: self.board(p) for p in want}, want)
        for p, no in want.items():
            self.assertIn("│ 编号　%s\n" % no, self.run_cmd("档案", p))

    def test_on_the_card_when_opening(self):
        out = self.run_cmd("建档 名字=小甲 股龄=2 板块=1,2", "newbie")
        self.assertIn("│ 编号　NO.261208001\n", out)

    def test_old_books_are_filled_once_in_order(self):
        for p in ("alpha", "beta", "gamma"):
            self.open(p)
        old = accounts()
        for a in old.values():
            a.pop("no")
        old["gamma"]["created"] = "2026-12-07"
        store.save_json(engine.ACCOUNTS, old)
        self.assertEqual(self.board("beta"), "NO.261208002")
        self.assertEqual({p: a["no"] for p, a in accounts().items()},
                         {"alpha": "261208001", "beta": "261208002", "gamma": "261207001"})

    def test_pinned(self):
        """别的机开户、删掉、自己改名，号都不变；空出来的中间号不补给后来的。"""
        for p in ("alpha", "beta", "gamma"):
            self.open(p)
        left = accounts()
        del left["alpha"]
        store.save_json(engine.ACCOUNTS, {"gamma": left["gamma"], "beta": left["beta"]})     # 顺序也换掉
        self.run_cmd("建档 名字=改了名", "beta")
        self.assertEqual((self.board("beta"), self.board("gamma")), ("NO.261208002", "NO.261208003"))
        self.open("delta")
        self.assertEqual(self.board("delta"), "NO.261208004")

    def test_odd_data_still_opens(self):
        self.open("alpha")
        d = accounts()
        d["alpha"]["no"] = ["<b>"]
        store.save_json(engine.ACCOUNTS, d)
        self.assertEqual(self.board("alpha"), "NO.261208001")

    def test_stays_home(self):
        """这个号是自家桌上的，不推到大厅。"""
        self.open("alpha")
        accts, _o = engine.load()
        self.assertNotIn("261208001", repr(hall.export("alpha", accts["alpha"])))
