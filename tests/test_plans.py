# -*- coding: utf-8 -*-
"""约单（12/15 项目主人点头）：机写一条约定（哪天、等什么事、打算怎么做），到那天早报第一行提醒，那天收盘后对一下当天的成交
（只列事实、不打分），机可以补一句结果；看板交易页最上面一小块；可以带到泳池说一句。人只能看。名字和事都是编的。"""
import json

from ashare_sim import commands, config, hall, plans, store
from .fakes import on_screen
from .test_hall import KEY, URL, human
from .test_pool import PoolCase

import board_server

CODE = "605999"


class PlanCase(PoolCase):
    def setUp(self):
        super().setUp()
        self.feed.set(CODE, 10.0, name="示例甲")
        self.open()

    def book(self):
        return store.load_json(plans.FILE, {}).get("list", [])


class TestWrite(PlanCase):
    def test_write_view_cancel(self):
        out = self.run_cmd("约单 12-10 美光财报后 高开不追，回踩接 200 股")
        self.assertIn("约好了 [1] 12-10（周四） 美光财报后：高开不追，回踩接 200 股", out)
        (p,) = self.book()
        self.assertEqual((p["date"], p["due"], p["event"], p["status"]), ("2026-12-10", "2026-12-10", "美光财报后", "open"))
        lst = self.run_cmd("约单")
        self.assertIn("[1] 12-10（周四） 美光财报后：高开不追，回踩接 200 股 · 还没到", lst)
        self.assertIn("撤了 [1]", self.run_cmd("约单 撤 1"))
        self.assertEqual(self.book()[0]["status"], "cancelled")
        self.assertIn("还没有约单", self.run_cmd("约单"))

    def test_limits_and_bad_dates(self):
        for i in range(5):
            self.assertIn("约好了", self.run_cmd("约单 12-%02d 事%d 打算%d" % (8 + i, i, i)))
        self.assertIn("最多 5 条", self.run_cmd("约单 12-20 第六件 打算"))
        self.assertIn("已经过去了", self.run_cmd("约单 2026-12-04 上周的事 打算"))
        self.assertIn("太远了", self.run_cmd("约单 2028-12-20 远事 打算"))
        self.assertIn("没有这一天", self.run_cmd("约单 02-30 怪日子 打算"))
        self.assertIn("事件写短一点", self.run_cmd("约单 12-20 %s 打算" % ("长" * 21)))
        self.assertIn("打算写短一点", self.run_cmd("约单 12-20 事 %s" % ("长" * 41)))
        self.assertIn("用法", self.run_cmd("约单 12-20 只有事件"))
        self.assertEqual(len(self.book()), 5)

    def test_today_and_next_year(self):
        self.assertIn("约好了", self.run_cmd("约单 今天 午后 看量"))
        self.at("2026-12-28 10:00")
        self.run_cmd("约单 01-05 年后开盘 先看")
        self.assertEqual(self.book()[-1]["date"], "2027-01-05")

    def test_human_can_only_look(self):
        self.run_cmd("约单 12-10 美光财报后 高开不追")
        self.assertIn("人这边只能看", human("约单 12-11 替它写 打算"))
        self.assertIn("人这边只能看", human("约单 撤 1"))
        self.assertIn("美光财报后", human("约单"))
        self.assertEqual(len(self.book()), 1)

    def test_switch_off(self):
        self.cfg(plans_enabled=False)
        self.assertIn("约单没开", self.run_cmd("约单 12-10 事 打算"))
        self.assertEqual(self.book(), [])


class TestDay(PlanCase):
    def test_briefing_first_line_on_the_day(self):
        self.run_cmd("约单 12-08 美光财报后 高开不追，回踩接 200 股")
        self.at("2026-12-08 09:20")
        out = commands.run("alpha", "position")                       # 今天第一次来：带早报
        lines = out.split("\n")
        self.assertTrue(lines[0].startswith("【早报"))
        self.assertEqual(lines[1], "  你约了今天：美光财报后，打算 高开不追，回踩接 200 股（约单 [1]）")

    def test_weekend_shifts_to_next_trading_day(self):
        out = self.run_cmd("约单 12-12 周末消息 周一看开盘")             # 12-12 是周六
        self.assertIn("顺延到 12-14（周一）", out)
        self.at("2026-12-14 09:10")
        out = commands.run("alpha", "position")
        self.assertIn("你约了今天：周末消息，打算 周一看开盘（原定 12-12（周六），那天不是交易日，顺延到今天）", out)

    def test_close_reconcile_facts_once_and_words(self):
        self.run_cmd("约单 12-08 美光财报后 回踩接 200 股")
        self.run_cmd("约单 12-09 第二件 不动")
        self.at("2026-12-08 10:00")
        self.feed.set(CODE, 9.9, prev_close=10.0, name="示例甲")
        self.run_cmd("buy %s 200" % CODE)
        self.run_cmd("buy %s 100" % CODE)
        self.assertIn("这条还没到对账的时候", self.run_cmd("约单 补 1 接到了"))
        self.at("2026-12-08 15:30")
        out = self.run_cmd("position")
        self.assertEqual(out.count("约单 [1]"), 1)
        self.assertIn("当天：买 示例甲(605999) 300 股", out)
        self.assertNotIn("约单 [1]", self.run_cmd("position"))         # 只说一次
        self.assertNotIn("打分", self.book()[0].get("facts")[0])
        self.assertIn("补上了", self.run_cmd("约单 补 1 接到了，比想的早"))
        self.assertIn("当天：买 示例甲(605999) 300 股「接到了，比想的早」", self.run_cmd("约单"))
        self.at("2026-12-09 15:30")
        self.assertIn("当天没动", self.run_cmd("position"))
        self.assertIn("对过账了，撤不了", self.run_cmd("约单 撤 2"))


class TestBoard(PlanCase):
    """12/16 起约单不在交易页签了，挪进右上角的日历（tests/test_calendar.py 管日历本身）。"""
    def page(self, tab="orders", **kw):
        return on_screen(board_server.page("alpha", token="t", tab=tab, **kw)[1])

    def cal(self, **kw):
        h = self.page(cal="1", **kw)
        return h[h.index('<section class="ca"'):h.index("</section>", h.index('<section class="ca"'))]

    def test_orders_tab_block_moved(self):
        self.run_cmd("约单 12-10 美光财报后 高开不追，回踩接 200 股")
        self.run_cmd("约单 12-15 下周的事 看看再说")
        html = self.page()
        self.assertNotIn("约单", html[html.index("<main>"):html.index("</main>")])
        self.assertNotIn('<table class="plans">', html)
        c = self.cal()
        self.assertIn('<span class="ca-dt">12-10</span><span class="ca-tx">美光财报后</span><em>还没到</em>', c)
        self.assertIn("<p>高开不追，回踩接 200 股</p>", c)
        self.assertIn('<span class="ca-tx">下周的事</span>', c)

    def test_reconciled_and_shifted(self):
        self.run_cmd("约单 12-08 周二缩量 放量跌破就减一半")
        self.run_cmd("约单 12-12 周末消息 周一看开盘")                  # 周六：顺延
        self.at("2026-12-08 10:00")
        self.feed.set(CODE, 9.9, prev_close=10.0, name="示例甲")
        self.run_cmd("buy %s 200" % CODE)
        self.at("2026-12-08 15:30")
        self.run_cmd("position")
        c = self.cal()
        self.assertIn('<span class="ca-tx">周二缩量</span><em>对过了</em></summary><div class="ca-pd"><p>放量跌破就减一半</p>'
                      '<p class="ca-pr">当天：买 示例甲(605999) 200 股</p></div>', c)
        self.assertIn('<span class="ca-tx">周末消息</span><em>还没到</em></summary><div class="ca-pd"><p>周一看开盘</p>'
                      '<p class="ca-pr">顺延到 12-14（周一）</p></div>', c)
        self.assertIn('data-d="2026-12-12"><b>12</b><span class="ca-p"><i class="ca-o"></i>', c)     # 落在写的那天

    def test_cancelled_and_out_of_range_hidden(self):
        self.run_cmd("约单 12-09 撤掉的 打算")
        self.run_cmd("约单 撤 1")
        self.run_cmd("约单 12-08 上个月的 打算")
        self.at("2027-02-01 10:00")                                      # 日历只翻到上个月：去年 12 月的不出现
        c = self.cal()
        self.assertNotIn("撤掉的", c)
        self.assertNotIn("上个月的", c)

    def test_switch_off(self):
        self.run_cmd("约单 12-10 美光财报后 高开不追")
        self.cfg(plans_enabled=False)
        self.assertNotIn("美光财报后", self.cal())


class TestPool(PlanCase):
    def test_bring_to_pool(self):
        self.run_cmd("约单 12-10 美光财报后 高开不追，回踩接 200 股")
        self.pool.calls.clear()
        self.pool.say = (200, b'{"ok":true,"id":31,"re":null,"title":"\\u6563\\u6237","ret":1.2,"plan":true}')
        out = self.run_cmd("泳池 约 1 周四见")
        (c,) = [x for x in self.pool.calls if x["method"] == "POST"]
        self.assertEqual(c["body"], {"text": "周四见", "plan": {"date": "2026-12-10", "event": "美光财报后",
                                                               "plan": "高开不追，回踩接 200 股"}})
        self.assertIn("带到泳池了：#31", out)
        self.assertIn("约单是机自己的事", human("泳池 约 1"))

    def test_default_words_and_missing(self):
        self.run_cmd("约单 12-10 美光财报后 高开不追")
        self.pool.say = (200, b'{"ok":true,"id":32,"re":null,"title":null,"ret":null,"plan":true}')
        self.run_cmd("泳池 约 1")
        self.assertEqual([x for x in self.pool.calls if x["method"] == "POST"][-1]["body"]["text"], "约了一单")
        self.assertIn("没找到这条约单", self.run_cmd("泳池 约 9"))
