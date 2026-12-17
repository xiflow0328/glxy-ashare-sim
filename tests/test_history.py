# -*- coding: utf-8 -*-
"""看板交易页签里的历史成交：入口链接、倒序、B/S 色块、盈亏上色、小计、时间范围、搜索、分页、转义、非法参数、只读。"""
import os
import re
from datetime import datetime, timedelta

from ashare_sim import config, store
from .fakes import on_screen
from .test_review import WeekData

import board_server

CST = config.CST


def hist(**kw):
    """历史页 HTML（总是 alpha、交易页签、history 视图）。"""
    status, html = board_server.page("alpha", token="t", tab="orders", view="history", **kw)
    assert status == 200, status
    return html


def body_rows(html):
    """历史表 tbody 里每一行的单元格文字（去掉标签）。"""
    m = re.search(r'<table class="hist">.*?<tbody>(.*?)</tbody>', html, re.S)
    if not m:
        return []
    out = []
    for tr in re.findall(r"<tr>(.*?)</tr>", m.group(1), re.S):
        out.append([re.sub(r"<[^>]+>", "", td) for td in re.findall(r"<td>(.*?)</td>", tr, re.S)])
    return out


class HistCase(WeekData):
    def fake_trades(self, n, start, per_day=4, code="600519", name="贵州茅台"):
        """往成交流水里追加 n 笔假成交：从 start 那天起往前，每天 per_day 笔，买卖交替。"""
        day0 = datetime.strptime(start, "%Y-%m-%d")
        for i in range(n):
            d = day0 - timedelta(days=i // per_day)
            t = d.replace(hour=14, minute=50 - (i % per_day) * 10, tzinfo=CST)
            side = "sell" if i % 2 == 0 else "buy"
            rec = {"ts": t.timestamp(), "date": d.strftime("%Y-%m-%d"), "player": "alpha",
                   "side": side, "code": code, "name": name, "shares": 100, "price": 100.0 + i,
                   "amount": 100 * (100.0 + i), "fee": 5.0}
            if side == "sell":
                rec["pnl"] = 10.0 if i % 4 == 0 else -4.0
            store.append_jsonl("trades.jsonl", rec)


class TestEntry(HistCase):
    def test_link_next_to_todays_fills(self):
        self.build_week()
        h = board_server.page("alpha", token="t", tab="orders")[1]
        self.assertIn("今日成交", h)
        self.assertIn('href="/?player=alpha&amp;tab=orders&amp;view=history"', h)
        self.assertIn("历史成交 →", h)
        self.assertIn("今日委托", h)                                    # 原来的交易页照旧
        self.assertNotIn('class="hist"', h)

    def test_history_counts_as_orders_tab(self):
        self.build_week()
        h = hist()
        self.assertIn('class="tab on" href="/?player=alpha&amp;tab=orders"', h)
        self.assertIn("总资产</div>", h)                                # 总览照样置顶
        self.assertIn('href="/?player=alpha&amp;tab=orders">← 回到今天</a>', h)
        self.assertNotIn("今日委托", on_screen(h))


class TestTable(HistCase):
    def test_columns_order_tags_and_colors(self):
        self.build_week()
        self.at("2026-12-11 16:00")
        h = hist()
        for col in ("日期", "时间", "名称", "价格", "数量", "盈亏"):
            self.assertIn("<th>%s</th>" % col, h)
        rows = body_rows(h)
        # 倒序：周四下午那笔卖出在最上面，周一的买入在最下面
        self.assertEqual([r[0] for r in rows], ["12-10", "12-10", "12-07"])
        self.assertEqual([r[3] for r in rows], ["12.00", "10.00", "10.00"])
        self.assertEqual([r[4] for r in rows], ["300", "500", "1000"])
        self.assertEqual(rows[2][5], "—")                               # 买入没有盈亏
        self.assertIn('<span class="tag sell" title="卖出">S</span>', h)
        self.assertIn('<span class="tag buy" title="买入">B</span>', h)
        self.assertIn('<span class="up">+591.70</span>', h)              # 600 − 卖出费 6.8 − 分摊的买入佣金 1.5
        self.assertIn('<span class="down">-10.00</span>', h)             # 卖出费 7.5 + 分摊的买入佣金 2.5
        # 小计：3 笔，卖出 2 笔，赚钱 1 笔，合计 +581.70（红）
        self.assertIn("成交 3 笔", h)
        self.assertIn("卖出 2 笔", h)
        self.assertIn("赚钱 1 笔", h)
        self.assertIn('合计盈亏 <span class="up">+581.70</span>', h)

    def test_empty(self):
        self.open()
        h = hist()
        self.assertIn("这段时间没有成交", h)
        self.assertIn("成交 0 笔", h)

    def test_other_players_trades_not_shown(self):
        self.build_week()
        self.open("beta")
        self.feed.set("600000", 12.0, prev_close=12.0)
        self.at("2026-12-14 10:00")
        self.run_cmd("buy 600000 100", "beta")
        self.assertEqual(len(body_rows(hist())), 3)


class TestFilters(HistCase):
    def setUp(self):
        super().setUp()
        self.open()
        self.at("2026-12-31 16:00")
        self.fake_trades(120, "2026-12-31")              # 12-31 往前 30 天，每天 4 笔
        self.fake_trades(8, "2026-11-20", per_day=4, code="000001", name="平安银行")   # 30 天以外

    def test_default_is_30_days_and_ranges(self):
        h = hist()
        self.assertIn("成交 120 笔", h)
        self.assertIn('<a class="on" href="/?player=alpha&amp;tab=orders&amp;view=history">近30天</a>', h)
        self.assertRegex(hist(days="7"), r'<a class="on" href="[^"]*days=7">近7天</a>')
        self.assertIn("成交 28 笔", hist(days="7"))          # 12-25 到 12-31
        self.assertIn("成交 128 笔", hist(days="all"))
        for bad in ("abc", "365", "-7", "", None, "7 "):
            self.assertIn("成交 120 笔", hist(days=bad), bad)

    def test_pages(self):
        p1 = hist()
        self.assertEqual(len(body_rows(p1)), 20)
        self.assertIn("第 1 / 6 页", p1)
        self.assertNotIn("上一页</a>", p1)
        self.assertRegex(p1, r'<a href="[^"]*page=2[^"]*">下一页 →</a>')
        p3 = hist(page="6")
        self.assertEqual(len(body_rows(p3)), 20)
        self.assertIn("第 6 / 6 页", p3)
        self.assertNotIn("下一页 →</a>", p3)
        self.assertRegex(p3, r'<a href="[^"]*page=5[^"]*">← 上一页</a>')
        self.assertNotEqual(body_rows(p1)[0], body_rows(p3)[0])
        self.assertIn("成交 120 笔", p3)                    # 小计算整段，不只这一页
        for bad in ("0", "-1", "abc", "1.5", "٢", "", None, "9" * 30):
            self.assertIn("第 1 / 6 页", hist(page=bad), bad)
        self.assertIn("第 6 / 6 页", hist(page="99"))        # 翻过头就停在最后一页
        # 翻页链接带着时间范围和搜索词
        p = hist(days="all", q="茅台")
        self.assertRegex(p, r'href="[^"]*days=all[^"]*q=%E8%8C%85%E5%8F%B0[^"]*page=2')

    def test_search_by_name_or_code(self):
        self.assertIn("成交 8 笔", hist(days="all", q="平安"))
        self.assertIn("成交 8 笔", hist(days="all", q="000001"))
        self.assertIn("成交 0 笔", hist(q="平安"))            # 都在 30 天以外
        self.assertIn("成交 120 笔", hist(q="600519"))
        self.assertIn("成交 120 笔", hist(q="  "))            # 空白当没搜
        h = hist(q="没有这只")
        self.assertIn("成交 0 笔", h)
        self.assertIn("没有找到", h)
        self.assertIn('value="没有这只"', h)                 # 搜索框里留着刚搜的词

    def test_search_form_is_plain_get(self):
        h = hist(days="7")
        m = re.search(r'<form method="get" action="/"[^>]*>(.*?)</form>', h, re.S)
        self.assertIsNotNone(m)
        f = m.group(1)
        for name, value in (("player", "alpha"), ("tab", "orders"), ("view", "history"), ("days", "7")):
            self.assertIn('<input type="hidden" name="%s" value="%s">' % (name, value), f)
        self.assertIn('name="q"', f)
        self.assertEqual(h.count("<script"), h.count("<html"))       # 一页只有自己那个静态文件


class TestSafety(HistCase):
    def test_escaped(self):
        self.open()
        self.at("2026-12-31 16:00")
        self.fake_trades(2, "2026-12-30", name='<img src=x onerror=1>"')
        h = hist(q='"><script>alert(1)</script>')
        self.assertNotIn("<script>alert", h)
        self.assertIn("&lt;script&gt;", h)
        h = hist(q="img")
        self.assertNotIn("<img", h)
        self.assertIn("&lt;img src=x onerror=1&gt;&quot;", h)

    def test_long_query_is_cut(self):
        self.open()
        h = hist(q="茅" * 500)
        self.assertNotIn("茅" * 41, h)

    def test_read_only(self):
        self.build_week()
        self.at("2026-12-11 16:00")
        hist()                                            # 先走一遍：补日线之类的 housekeeping
        names = ("accounts.json", "orders.json", "trades.jsonl", "equity.jsonl")
        before = {}
        for n in names:
            with open(os.path.join(self.home, n), "rb") as f:
                before[n] = f.read()
        for kw in ({}, {"days": "all"}, {"page": "2"}, {"q": "股票"}, {"days": "x", "page": "y"}):
            hist(**kw)
        for n in names:
            with open(os.path.join(self.home, n), "rb") as f:
                self.assertEqual(f.read(), before[n], n)

    def test_refresh_keeps_history_view(self):
        self.build_week()
        self.at("2026-12-14 10:15")
        h = hist(days="7", q="股票", page="1")
        m = re.search(r'<meta http-equiv="refresh" content="60; url=([^"]+)">', h)
        self.assertIsNotNone(m)
        u = m.group(1).replace("&amp;", "&")
        for part in ("player=alpha", "tab=orders", "view=history", "days=7"):
            self.assertIn(part, u)
        self.at("2026-12-14 16:00")
        self.assertNotIn('http-equiv="refresh"', hist())


class TestServerQuery(HistCase):
    def test_get_params_reach_history(self):
        import threading
        from . import loopback_connect
        self.open()
        self.at("2026-12-31 16:00")
        self.fake_trades(60, "2026-12-31")
        srv = board_server.make_server(0)
        t = threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True)
        t.start()
        try:
            port = srv.server_address[1]

            def get(path):
                s = loopback_connect(port)
                s.sendall(("GET %s HTTP/1.0\r\nHost: 127.0.0.1:%d\r\n\r\n" % (path, port)).encode())
                data = b""
                while True:
                    c = s.recv(65536)
                    if not c:
                        break
                    data += c
                s.close()
                head, _, rest = data.partition(b"\r\n\r\n")
                return int(head.split()[1]), rest.decode("utf-8")

            st, b = get("/?player=alpha&tab=orders&view=history&page=2&days=all&q=%E8%8C%85")
            self.assertEqual(st, 200)
            self.assertIn("第 2 / 3 页", b)
            self.assertEqual(len(body_rows(b)), 20)
            st, b = get("/?player=alpha&tab=orders&view=history&page=%3Cx%3E&days=%3Cy%3E")
            self.assertEqual(st, 200)
            self.assertRegex(b, r"第 1 / \d+ 页")                     # 坏参数回第一页、默认范围
        finally:
            srv.shutdown()
            srv.server_close()
