# -*- coding: utf-8 -*-
"""看板持仓表的「今日」列（项目主人 12/17：盈亏是累积的，看不了个股的当日盈亏）。

口径：昨收时的股数 ×（现价 − 昨收）＋ Σ今天买的 ×（现价 − 买价）＋ Σ今天卖的 ×（卖价 − 现价），不算费用；
百分比：没买卖的用价格涨跌幅，买卖过的用 今日盈亏 ÷（昨收 × 昨收时股数 ＋ 今天买入金额）。
取不到昨收、现价或停牌：「—」。
"""
import re

import board_server
from ashare_sim import config, store

from .fakes import SimCase, on_screen


def shown(cell):
    """格子里看得见的字：去掉隐形副本（.hgh）和标签。"""
    return re.sub(r"<[^>]+>", "", re.sub(r'<span class="hgh[^"]*" aria-hidden="true">.*$', "", cell))


class TodayColumn(SimCase):
    start = "2026-12-11 10:00"     # 周五

    def build(self):
        """四只：甲昨天就有今天没动、乙今天先卖后买做 T、丙今天新买、丁停牌。"""
        f = self.feed
        f.set("600000", 10.0, name="甲")
        f.set("600010", 20.0, name="乙")
        f.set("600020", 8.0, name="丁")
        self.open()
        self.run_cmd("buy 600000 1000")
        self.run_cmd("buy 600010 1000")
        self.run_cmd("buy 600020 500")
        self.at("2026-12-14 10:00")                      # 周一
        f.set("600000", 10.5, prev_close=10.0, name="甲")
        f.set("600010", 21.0, prev_close=20.0, name="乙")
        f.set("600020", 8.0, prev_close=8.0, name="丁", status="S")
        f.set("600030", 15.0, prev_close=14.8, name="丙")
        self.run_cmd("sell 600010 500")                  # 卖 500 @21
        f.set("600010", 20.5, prev_close=20.0, name="乙")
        self.run_cmd("buy 600010 500")                   # 买回 500 @20.5
        self.run_cmd("buy 600030 200")                   # 新买 200 @15
        self.at("2026-12-14 10:30")
        f.set("600010", 20.8, prev_close=20.0, name="乙")
        f.set("600030", 15.3, prev_close=14.8, name="丙")

    def rows(self, html):
        body = on_screen(html)
        table = re.search(r"<table>.*?</table>", body, re.S).group(0)
        head = [(re.findall(r'<span class="hlab">(.*?)</span>', h) or [h])[0] for h in re.findall(r"<th>(.*?)</th>", table)]
        out = {}
        for tr in re.findall(r"<tr>(.*?)</tr>", table, re.S)[1:]:
            tds = re.findall(r"<td>(.*?)</td>", tr, re.S)
            name = re.sub(r"<[^>]+>", "", tds[0])
            out[name] = dict(zip(head, tds))
        return head, out

    def test_column_and_numbers(self):
        self.build()
        head, rows = self.rows(board_server.page("alpha", token="t", tab="holdings")[1])
        self.assertEqual(head, ["名称", "持仓", "成本", "现价", "今日", "市值", "盈亏"])
        txt = lambda c: re.sub(r"<[^>]+>", "", c)          # noqa: E731
        # 甲：1000 × (10.5 − 10) = 500；涨幅 5%
        self.assertEqual(txt(rows["甲"]["今日"]), "+500.00（+5.0%）")
        self.assertIn('class="up"', rows["甲"]["今日"])
        # 乙：1000 × (20.8 − 20) + 500 × (20.8 − 20.5) + 500 × (21 − 20.8) = 800 + 150 + 100 = 1050
        #     ÷ (20 × 1000 + 20.5 × 500 = 30250) = 3.47%
        self.assertEqual(txt(rows["乙"]["今日"]), "+1,050.00（+3.5%）")
        # 丙：200 × (15.3 − 15) = 60 ÷ 3000 = 2%
        self.assertEqual(txt(rows["丙"]["今日"]), "+60.00（+2.0%）")
        # 丁：停牌
        self.assertEqual(shown(rows["丁"]["今日"]), "—")
        # 横杠居中在这一列表头文字正下方：跟表头一样的 inline-grid，叠着这一列的隐形副本和表头标签
        self.assertTrue(rows["丁"]["今日"].startswith('<span class="hcol"><span class="hnil">—</span>'), rows["丁"]["今日"])
        self.assertIn('<span class="hgh hgl" aria-hidden="true">今日</span>', rows["丁"]["今日"])

    def test_loss_and_zero_colors(self):
        self.build()
        self.feed.set("600000", 9.8, prev_close=10.0, name="甲")
        self.feed.set("600030", 15.0, prev_close=14.8, name="丙")     # 刚好回到买价：0
        _, rows = self.rows(board_server.page("alpha", token="t", tab="holdings")[1])
        self.assertIn('class="down"', rows["甲"]["今日"])
        self.assertEqual(re.sub(r"<[^>]+>", "", rows["甲"]["今日"]), "-200.00（-2.0%）")
        self.assertIn('class="muted"', rows["丙"]["今日"])
        self.assertEqual(re.sub(r"<[^>]+>", "", rows["丙"]["今日"]), "+0.00（+0.0%）")      # 跟「盈亏」列一个写法

    def test_no_prev_close_is_dash(self):
        self.build()
        self.feed.set("600000", 10.5, prev_close=0, name="甲")
        _, rows = self.rows(board_server.page("alpha", token="t", tab="holdings")[1])
        self.assertEqual(shown(rows["甲"]["今日"]), "—")

    def test_after_close_weekend_shows_last_session(self):
        """非交易日：跟文字版那句「今日」一样，用行情里上一个交易日的数，当天的成交按那天算。"""
        self.build()
        self.at("2026-12-14 15:30")
        self.run_cmd("position")
        self.at("2026-12-19 11:00")                      # 周六：行情还停在周一收盘（时间戳是那天）
        when = "2026-12-14 15:00:00"
        for code, s in self.feed.stocks.items():
            s["time"] = when
        for code, v in self.feed.idx.items():
            v["time"] = when
        _, rows = self.rows(board_server.page("alpha", token="t", tab="holdings")[1])
        self.assertEqual(re.sub(r"<[^>]+>", "", rows["乙"]["今日"]), "+1,050.00（+3.5%）")

    def test_phone_hides_pct(self):
        """手机上只给金额：百分比包在一个窄屏隐藏的 span 里。"""
        self.build()
        _, rows = self.rows(board_server.page("alpha", token="t", tab="holdings")[1])
        self.assertIn('<span class="dp">（+5.0%）</span>', rows["甲"]["今日"])
        self.assertRegex(rows["甲"]["盈亏"], r'<span class="dp">（[+-][0-9.]+%）</span>')    # 盈亏也只留金额

    def test_head_centered_over_numbers(self):
        """数字列的表头：一个 inline-grid（.hcol），里面叠着这一列每格内容的隐形副本（.hgh）和标签（.hlab），
        宽度就是这一列最宽那格，标签在它正中；名称列照旧。别的表不动。"""
        self.build()
        html = on_screen(board_server.page("alpha", token="t", tab="holdings")[1])
        table = re.search(r'<div class="tw hold">.*?</table>', html, re.S).group(0)
        ths = re.findall(r"<th>(.*?)</th>", table, re.S)
        self.assertEqual(ths[0], "名称")
        for th in ths[1:]:
            self.assertTrue(th.startswith('<span class="hcol">'), th)
            self.assertIn('<span class="hgh" aria-hidden="true">', th)
        self.assertIn('<span class="hgh" aria-hidden="true"><span class="up">+1,050.00<span class="dp">（+3.5%）</span></span></span>',
                      ths[4])
        self.assertIn('<span class="hlab">今日</span>', ths[4])
        orders = on_screen(board_server.page("alpha", token="t", tab="orders")[1])
        self.assertNotIn("hcol", orders.split('<div class="tw hold">')[0].split("<main")[-1])

    def test_phone_five_columns(self):
        """窄屏只留 名称 / 持仓 / 现价 / 今日 / 盈亏：收掉第 3 列（成本）、第 6 列（市值）。"""
        self.build()
        html = board_server.page("alpha", token="t", tab="holdings")[1]
        css = re.search(r"@media \(max-width:430px\)\{(.*?)\}\}", html).group(1)
        for col in ("3", "6"):
            self.assertIn(".hold td:nth-child(%s)" % col, css)
        self.assertIn(".hold .dp", css)

    def test_text_position_unchanged(self):
        self.build()
        out = self.run_cmd("position")
        self.assertIn("今日+5.00%", out)
        self.assertNotIn("今日+500", out)


if __name__ == "__main__":
    import unittest
    unittest.main()
