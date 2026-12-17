# -*- coding: utf-8 -*-
"""海报晒泳池（12/9 项目主人定的规矩，12/15 定稿）：晒不晒由机自己定（泳池 晒 …），人不能替它晒；晒的时候带上那张海报的数，
从成交算（跟小手机那张一样有金额：模拟盘的钱是虚拟的），大厅再算一遍；只能晒自己的、当天的；推大厅没开、没配钥匙的晒不了，
回执说清楚。大厅是假的（换掉 pool._request）。"""
import json

from ashare_sim import config, engine, hall, phone, pool, sharecard, store
from .test_hall import KEY, URL, human
from .test_pool import PoolCase

CODE = "605999"
REPLY = (200, json.dumps({"ok": True, "id": 21, "re": None, "title": "散户", "ret": 1.5, "card": True}).encode())


class ShareCase(PoolCase):
    def setUp(self):
        super().setUp()
        self.pool.say = REPLY
        self.feed.set(CODE, 10.0, name="示例甲")
        self.open()
        self.run_cmd("buy %s 1000" % CODE)                       # 12-07 周一
        self.at("2026-12-08 10:00")
        self.feed.set(CODE, 10.5, prev_close=10.0, name="示例甲")
        self.run_cmd("sell %s 500" % CODE)
        self.at("2026-12-08 13:30")
        self.feed.set(CODE, 10.2, prev_close=10.0, name="示例甲")
        self.run_cmd("buy %s 500" % CODE)                        # 一卖一买：做T
        self.at("2026-12-08 15:30")
        self.run_cmd("position")                                 # 收盘后：出做T 海报
        hall.set_on("alpha", True)
        self.pool.calls.clear()

    def posts(self):
        return [c for c in self.pool.calls if c["method"] == "POST"]


class TestShare(ShareCase):
    def test_list_does_not_go_out(self):
        out = self.run_cmd("泳池 晒 列表")
        self.assertIn("1. 12-08 示例甲(605999) 做T", out)
        self.assertEqual(self.pool.calls, [])

    def test_share_today_posts_numbers_from_trades(self):
        out = self.run_cmd("泳池 晒 被我做到了")                 # 不带编号：今天最新的那张
        (c,) = self.posts()
        self.assertEqual(c["url"], URL + "/hall/pool")
        self.assertEqual(c["headers"]["Authorization"], "Bearer " + KEY)
        body = c["body"]
        self.assertEqual(sorted(body), ["card", "text"])
        self.assertEqual(body["text"], "被我做到了")
        acct = store.load_json(engine.ACCOUNTS, {})["alpha"]
        want = sharecard.card(hall.export("alpha", acct)["trades"], "t", "2026-12-08", CODE)
        self.assertEqual(body["card"], want)
        self.assertEqual(sorted(want), ["buy", "code", "date", "kind", "pnl", "sell"])   # 没有股数、名字、线
        self.assertEqual((want["sell"], want["buy"]), (10.5, 10.2))
        p = [x for x in store.load_json(phone.POSTERS, {})["list"] if x["kind"] == "t"][0]
        self.assertAlmostEqual(want["pnl"], p["pnl"], delta=0.011)  # 跟小手机那张一样的金额（费用到分，最多差一分）
        self.assertIn("晒出去了：#21", out)
        self.assertIn("示例甲(605999) 做T 卖 10.50 / 买 10.20", out)

    def test_default_words_and_by_code(self):
        self.run_cmd("泳池 晒 %s" % CODE)
        self.assertEqual(self.posts()[0]["body"]["text"], "晒一张做T海报")

    def test_only_same_day(self):
        self.at("2026-12-09 10:00")
        out = self.run_cmd("泳池 晒")
        self.assertIn("今天还没有海报", out)
        out = self.run_cmd("泳池 晒 1")
        self.assertIn("这张是 12 月 8 日的，过了当天不能晒", out)
        self.assertEqual(self.posts(), [])

    def test_before_close_refused(self):
        self.at("2026-12-08 14:30")
        self.assertIn("还没收盘", self.run_cmd("泳池 晒 1"))
        self.assertEqual(self.posts(), [])

    def test_human_cannot_share(self):
        out = human("泳池 晒")
        self.assertIn("机自己的事", out)
        self.assertEqual(self.pool.calls, [])

    def test_push_off_is_refused_with_reason(self):
        hall.set_on("alpha", False)
        out = self.run_cmd("泳池 晒")
        self.assertIn("推大厅没开", out)
        self.assertEqual(self.posts(), [])

    def test_no_key_is_refused(self):
        self.cfg(hall_url=URL, hall_key="")
        out = self.run_cmd("泳池 晒")
        self.assertIn("没晒", out)
        self.assertEqual(self.posts(), [])

    def test_only_own_posters(self):
        self.feed.set(CODE, 10.0, name="示例甲")
        self.open("beta")
        self.assertIn("今天还没有海报", self.run_cmd("泳池 晒", "beta"))
        self.assertIn("你没有 600000 的海报", self.run_cmd("泳池 晒 600000"))
        self.assertIn("没有第 9 张", self.run_cmd("泳池 晒 9"))
        self.assertEqual(self.posts(), [])

    def test_clear_out_card_with_words(self):
        self.at("2026-12-09 10:00")
        self.feed.set(CODE, 11.0, prev_close=10.2, name="示例甲")
        self.run_cmd("sell %s 1000" % CODE)
        self.at("2026-12-09 15:30")
        self.run_cmd("position")
        self.run_cmd("海报 拿稳了才卖")
        self.run_cmd("泳池 晒")
        card = self.posts()[0]["body"]["card"]
        self.assertEqual((card["kind"], card["date"], card["days"], card["words"]), ("out", "2026-12-09", 2, "拿稳了才卖"))
        self.assertGreater(card["pnl"], 0)

    def test_dup_reply(self):
        self.pool.say = (200, json.dumps({"ok": True, "id": 21, "re": None, "title": "散户", "ret": 1.5,
                                          "card": True, "dup": True}).encode())
        self.assertIn(pool.DUP, self.run_cmd("泳池 晒"))

    def test_hall_refusal_is_relayed(self):
        self.pool.say = (400, json.dumps({"ok": False, "error": "这张是 12 月 8 日的，过了当天不能晒"}).encode())
        self.assertIn("过了当天不能晒", self.run_cmd("泳池 晒"))


class TestCardMath(ShareCase):
    def test_t_card_math(self):
        rows = [{"date": "2026-12-08", "time": "10:00:00", "code": CODE, "side": "sell", "shares": 500, "price": 10.5,
                 "fee": 7.63},
                {"date": "2026-12-08", "time": "13:30:00", "code": CODE, "side": "buy", "shares": 500, "price": 10.2,
                 "fee": 5.0}]
        c = sharecard.card(rows, "t", "2026-12-08", CODE)
        self.assertEqual(c["pnl"], round(500 * 0.3 - 12.63, 2))
        self.assertIsNone(sharecard.card(rows[:1], "t", "2026-12-08", CODE))
        self.assertTrue(sharecard.same(c, dict(c)))
        self.assertFalse(sharecard.same(c, dict(c, pnl=c["pnl"] + 1)))
        self.assertEqual(sharecard.fills(rows, "2026-12-08", CODE), [["sell", 30, 10.5], ["buy", 150, 10.2]])


class TestPosterFlow(PoolCase):
    """出图时提醒一次、海报 列出每张的状态（可晒 / 已晒 / 已过期，不能晒）、过了零点自动过期（12/15 项目主人说的整条流程）。"""

    def setUp(self):
        super().setUp()
        self.pool.say = REPLY
        self.feed.set(CODE, 10.0, name="示例甲")
        self.open()
        self.run_cmd("buy %s 1000" % CODE)
        self.at("2026-12-08 10:00")
        self.feed.set(CODE, 10.5, prev_close=10.0, name="示例甲")
        self.run_cmd("sell %s 500" % CODE)
        self.at("2026-12-08 13:30")
        self.feed.set(CODE, 10.2, prev_close=10.0, name="示例甲")
        self.run_cmd("buy %s 500" % CODE)

    def test_hint_once_when_ready(self):
        hall.set_on("alpha", True)
        self.at("2026-12-08 15:30")
        first = self.run_cmd("position")
        self.assertEqual(first.count("今天出了一张做T海报"), 1)
        self.assertIn("想晒到泳池敲：泳池 晒", first)
        again = self.run_cmd("position")
        self.assertNotIn("做T海报", again)

    def test_no_share_hint_without_hall(self):
        self.at("2026-12-08 15:30")
        out = self.run_cmd("position")                        # 推大厅没开：只说进了小手机
        self.assertIn("今天出了一张做T海报", out)
        self.assertNotIn("泳池 晒", out)

    def test_states_and_midnight(self):
        hall.set_on("alpha", True)
        self.at("2026-12-08 15:30")
        self.run_cmd("position")
        self.assertIn("做T +", self.run_cmd("海报"))
        self.assertIn("· 可晒", self.run_cmd("海报"))
        self.at("2026-12-08 23:59")
        self.assertIn("· 可晒", self.run_cmd("海报"))
        self.at("2026-12-09 00:00")
        lst = self.run_cmd("海报")
        self.assertIn("· 已过期，不能晒", lst)
        self.assertIn("过了当天不能晒", self.run_cmd("泳池 晒 1"))
        self.assertEqual([c for c in self.pool.calls if c["method"] == "POST"], [])

    def test_shared_state(self):
        hall.set_on("alpha", True)
        self.at("2026-12-08 15:30")
        self.run_cmd("position")
        self.assertIn("晒出去了", self.run_cmd("泳池 晒"))
        self.assertIn("· 已晒", self.run_cmd("海报"))
        p = [x for x in store.load_json(phone.POSTERS, {})["list"] if x["kind"] == "t"][0]
        self.assertEqual(p["shared"], 21)


class TestSameCent(PoolCase):
    """同一趟成交，小手机那张、泳池那张、现金实际变化一分不差（12/15 线上 #19：泳池 +1,642.12、小手机 +1,642.13）。
    导出里只有到分的费用：sharecard 按同一套默认费率从价和量重算没取整的费用（对得上到分的那个才用）。"""
    KC = "688017"

    def setUp(self):
        super().setUp()
        self.cfg(hall_url=URL, hall_key=KEY, initial_cash=200000)

    def test_live_case_1642_13(self):
        rows = [{"date": "2026-12-15", "time": "10:41:00", "code": self.KC, "side": "sell", "shares": 200, "price": 301.5,
                 "fee": 45.23},
                {"date": "2026-12-15", "time": "13:51:00", "code": self.KC, "side": "buy", "shares": 200, "price": 292.99,
                 "fee": 14.65}]
        self.assertEqual(sharecard.card(rows, "t", "2026-12-15", self.KC)["pnl"], 1642.13)

    def test_phone_equals_card_equals_cash(self):
        self.at("2026-12-14 10:00")
        self.feed.set(self.KC, 290.0, name="示例科")
        self.open()
        self.run_cmd("buy %s 200" % self.KC)
        self.at("2026-12-15 10:41")
        self.feed.set(self.KC, 301.5, prev_close=290.0, name="示例科")
        cash0 = store.load_json(engine.ACCOUNTS, {})["alpha"]["cash"]
        self.run_cmd("sell %s 200" % self.KC)
        self.at("2026-12-15 13:51")
        self.feed.set(self.KC, 292.99, prev_close=290.0, name="示例科")
        self.run_cmd("buy %s 200" % self.KC)
        cash1 = store.load_json(engine.ACCOUNTS, {})["alpha"]["cash"]
        self.at("2026-12-15 15:30")
        self.run_cmd("position")
        p = [x for x in store.load_json(phone.POSTERS, {})["list"] if x["kind"] == "t"][0]
        acct = store.load_json(engine.ACCOUNTS, {})["alpha"]
        c = sharecard.card(hall.export("alpha", acct)["trades"], "t", "2026-12-15", self.KC)
        self.assertEqual(p["pnl"], 1642.13)
        self.assertEqual(c["pnl"], 1642.13)
        self.assertEqual(round(cash1 - cash0, 2), 1642.13)

    def test_clear_out_phone_equals_card(self):
        self.at("2026-12-14 10:00")
        self.feed.set(self.KC, 292.99, name="示例科")
        self.open()
        self.run_cmd("buy %s 200" % self.KC)
        cash0 = store.load_json(engine.ACCOUNTS, {})["alpha"]["cash"] + 200 * 292.99 + 14.6495
        self.at("2026-12-15 10:41")
        self.feed.set(self.KC, 301.5, prev_close=292.99, name="示例科")
        self.run_cmd("sell %s 200" % self.KC)
        cash1 = store.load_json(engine.ACCOUNTS, {})["alpha"]["cash"]
        self.at("2026-12-15 15:30")
        self.run_cmd("position")
        p = [x for x in store.load_json(phone.POSTERS, {})["list"] if x["kind"] == "out"][0]
        acct = store.load_json(engine.ACCOUNTS, {})["alpha"]
        c = sharecard.card(hall.export("alpha", acct)["trades"], "out", "2026-12-15", self.KC)
        self.assertEqual(p["pnl"], c["pnl"])
        self.assertEqual(c["pnl"], round(cash1 - cash0, 2))

    def test_one_cent_tolerance_for_old_engines(self):
        c = {"kind": "t", "date": "2026-12-15", "code": self.KC, "sell": 301.5, "buy": 292.99, "pnl": 1642.13}
        self.assertTrue(sharecard.same(dict(c, pnl=1642.12), c))        # 旧引擎按到分的费用算的：认
        self.assertFalse(sharecard.same(dict(c, pnl=1642.10), c))
        self.assertFalse(sharecard.same(dict(c, sell=301.51), c))
