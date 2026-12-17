# -*- coding: utf-8 -*-
"""ETF 一档是 0.001 元：价格（现价、昨收开高低、涨跌停、限价、成交价、持仓成本）一律三位小数；
金额、费用、盈亏还是两位。股票照旧两位。存下来的数本来就是对的，这里只管显示。
代码是编的：569999「示例ETF」（场内 ETF 的号段，不对应任何真基金），605999「示例甲」。"""
import re

from ashare_sim import briefing, rules
from .fakes import SimCase

import board_server

E, A = "569999", "605999"


class EtfCase(SimCase):
    def setUp(self):
        super().setUp()
        self.assertTrue(rules.is_supported(E) and rules.is_etf(E))
        self.etf(0.600)
        self.feed.set(A, 10.0, name="示例甲")
        self.open()

    def etf(self, price, prev=0.579):
        self.feed.set(E, price, prev_close=prev, open=0.583, high=0.601, low=0.575,
                      limit_up=0.637, limit_down=0.521, name="示例ETF")


class TestReceipts(EtfCase):
    def test_quote(self):
        out = self.run_cmd("quote %s %s" % (E, A))
        self.assertIn("示例ETF(569999) 0.600 +3.63%", out)
        self.assertIn("昨收 0.579 今开 0.583 高 0.601 低 0.575 · 涨停 0.637 跌停 0.521", out)
        self.assertIn("示例甲(605999) 10.00 +0.00%", out)       # 股票照旧两位
        self.assertIn("涨停 11.00 跌停 9.00", out)

    def test_limit_order_orders_and_cancel(self):
        out = self.run_cmd("buy %s 1000 @0.583" % E)
        self.assertIn("1000股 @0.583，现价 0.600", out)
        self.assertIn("@0.583 现价 0.600 · 限价", self.run_cmd("orders"))
        self.assertIn("@0.583，冻结已解除", self.run_cmd("cancel 1"))
        out = self.run_cmd("buy %s 1000 @0.583 明天" % E)
        self.assertIn("1000股 @0.583，", out)
        self.assertIn("（现价 0.600）", out)

    def test_fills_position_history_briefing(self):
        out = self.run_cmd("buy %s 1000" % E)
        self.assertEqual(out, "成交：买入 示例ETF(569999) 1000股 @0.600，金额 600.00，费用 5.00")
        self.assertIn("现价0.600", self.run_cmd("position"))
        self.at("2026-12-08 10:00")
        self.etf(0.613, prev=0.600)
        out = self.run_cmd("sell %s 1000" % E)
        self.assertTrue(out.startswith("成交：卖出 示例ETF(569999) 1000股 @0.613，金额 613.00，费用 5.00"), out)
        h = self.run_cmd("history")
        self.assertIn("买 示例ETF(569999) 1000股 @0.600 费5.00", h)
        self.assertIn("卖 示例ETF(569999) 1000股 @0.613 费5.00", h)
        self.run_cmd("buy %s 2000" % E)
        self.at("2026-12-09 09:00")
        self.assertIn("示例ETF 2000 股，现价 0.613", briefing.briefing("alpha", mark=False))

    def test_limit_up_and_down(self):
        self.etf(0.637)
        self.assertIn("涨停 0.637，买不进", self.run_cmd("buy %s 1000" % E))
        self.assertIn("涨停 0.637，买不进", self.run_cmd("buy %s 1000 @0.640" % E))

    def test_expired_notice(self):
        self.run_cmd("buy %s 1000 @0.500" % E)
        self.at("2026-12-08 10:00")
        self.assertIn("买 示例ETF(569999) 1000股 @0.500 到 2026-12-07 收盘没成交", self.run_cmd("orders"))


class TestBoard(EtfCase):
    def html(self, tab, **kw):
        return board_server.page(token="t", tab=tab, **kw)[1]

    def test_board_prices(self):
        self.run_cmd("buy %s 1000" % E)                         # 0.600 成交，成本 (600 + 5) / 1000 = 0.605
        self.run_cmd("buy %s 1000 @0.583" % E)                   # 挂着
        self.run_cmd("buy %s 100" % A)
        h = self.html("holdings")
        self.assertIn("<td><strong>示例ETF</strong></td><td>1000</td><td>0.605</td><td>0.600</td>"
                      '<td><span class="muted">+0.00<span class="dp">（+0.0%）</span></span></td><td>600.00</td>', h)   # 今日：刚买、价没动
        self.assertIn("<td><strong>示例甲</strong></td><td>100</td><td>10.05</td><td>10.00</td>", h)
        o = self.html("orders")
        self.assertIn("<td>示例ETF</td><td>0.583</td><td>1000</td>", o)       # 今日委托
        self.assertIn("<td>示例ETF</td><td>0.600</td><td>1000</td>", o)       # 今日成交
        self.assertIn("<td>示例甲</td><td>10.00</td><td>100</td>", o)
        hist = self.html("orders", view="history")
        self.assertIn("<td>示例ETF</td><td>0.600</td>", hist)
        self.assertIn("<td>示例甲</td><td>10.00</td>", hist)
        self.assertFalse(re.search(r"<td>0\.60</td>|<td>0\.58</td>", h + o + hist))
