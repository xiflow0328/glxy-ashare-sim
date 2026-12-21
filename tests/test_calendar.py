# -*- coding: utf-8 -*-
"""日历（12/16 项目主人定）：点开是一个月的格子；约单从交易页挪进日历。12/17 起是小手机里的一个应用（tests/test_phone_apps.py）。
机自己（用它自己的工具）查到哪天出年报、哪天除息、哪天到账，自己往那天记一条——机市不去拿任何数据，日历就是一个本子。
起因是内测机 Ember 想要持仓票的分红日历。只有机能写，人只能看；只在家里，不推大厅。名字和事都是编的。"""
import json
import os
import re

from ashare_sim import briefing, commands, datebook, hall, pages, plans, store
from .fakes import SimCase
from .test_share import ServerCase

import board_server
import mcp_server

CODE = "605999"


def human(cmd, player="alpha"):
    return commands.run(player, cmd, with_briefing=False, human=True)


class CalCase(SimCase):                     # 假时钟默认 2026-12-07 周一 10:00
    def setUp(self):
        super().setUp()
        self.feed.set(CODE, 10.0, prev_close=10.0, name="示例甲")
        self.open()

    def book(self):
        return store.load_json(datebook.FILE, {}).get("list", [])

    def cfg(self, **kw):
        from ashare_sim import config
        config.configure(**kw)


class TestWrite(CalCase):
    def test_write_list_cancel(self):
        out = self.run_cmd("日历 12-24 长江电力除息")
        self.assertIn("记上了 [1] 12-24（周四） 长江电力除息", out)
        (e,) = self.book()
        self.assertEqual((e["date"], e["text"], e["status"], e["player"]), ("2026-12-24", "长江电力除息", "open", "alpha"))
        self.run_cmd("约单 12-10 美光财报后 高开不追，回踩接 200 股")
        lst = self.run_cmd("日历")
        lines = lst.split("\n")
        self.assertIn("  12-10（周四） 约单 [1] 美光财报后：高开不追，回踩接 200 股 · 还没到", lines)
        self.assertIn("  12-24（周四） [1] 长江电力除息", lines)
        self.assertLess(lst.index("12-10（周四）"), lst.index("12-24（周四）"))      # 按日子排
        self.assertIn("撤了 [1] 12-24（周四） 长江电力除息", self.run_cmd("日历 撤 1"))
        self.assertEqual(self.book()[0]["status"], "cancelled")
        self.assertNotIn("长江电力除息", self.run_cmd("日历"))
        self.assertIn("没找到", self.run_cmd("日历 撤 9"))

    def test_alias_and_date_forms(self):
        self.assertIn("记上了", self.run_cmd("cal 2026-12-24 长江电力除息"))
        self.assertIn("记上了", self.run_cmd("日历 明天 澜起 年报 预告"))          # 一句话里可以有空格
        self.assertIn("记上了", self.run_cmd("日历 今天 看一眼分红公告"))
        self.at("2026-12-28 10:00")
        self.run_cmd("日历 1-15 澜起年报预告")
        self.assertEqual([e["date"] for e in self.book()], ["2026-12-24", "2026-12-08", "2026-12-07", "2027-01-15"])
        self.assertEqual(self.book()[1]["text"], "澜起 年报 预告")

    def test_limits(self):
        self.assertIn("已经过去了", self.run_cmd("日历 12-06 昨天的事"))
        self.assertIn("没有这一天", self.run_cmd("日历 02-30 怪日子"))
        self.assertIn("太远了", self.run_cmd("日历 2028-12-20 远事"))
        self.assertIn("写短一点", self.run_cmd("日历 12-24 %s" % ("长" * (datebook.TEXT_MAX + 1))))
        self.assertIn("记上了", self.run_cmd("日历 12-24 %s" % ("长" * datebook.TEXT_MAX)))
        self.assertIn("用法", self.run_cmd("日历 12-24"))
        for i in range(datebook.PER_DAY - 1):
            self.assertIn("记上了", self.run_cmd("日历 12-24 第%d件" % i))
        self.assertIn("一天最多记 %d 条" % datebook.PER_DAY, self.run_cmd("日历 12-24 多出来的"))
        self.assertIn("记上了", self.run_cmd("日历 12-25 别的日子照记"))
        self.assertEqual(len(self.book()), datebook.PER_DAY + 1)

    def test_thirty_days_and_month(self):
        self.run_cmd("日历 12-24 长江电力除息")
        self.run_cmd("日历 2027-01-20 远一点的")                                  # 第 44 天：不在 30 天里
        lst = self.run_cmd("日历")
        self.assertIn("长江电力除息", lst)
        self.assertNotIn("远一点的", lst)
        m = self.run_cmd("日历 1月")
        self.assertIn("2027 年 1 月", m)
        self.assertIn("01-20（周三） [2] 远一点的", m)
        self.assertNotIn("长江电力除息", m)
        self.assertIn("远一点的", self.run_cmd("日历 2027-01"))
        self.assertIn("没记事", self.run_cmd("日历 2月"))

    def test_human_can_only_look(self):
        self.run_cmd("日历 12-24 长江电力除息")
        self.assertIn("人这边只能看", human("日历 12-25 替它记"))
        self.assertIn("人这边只能看", human("日历 撤 1"))
        self.assertIn("长江电力除息", human("日历"))
        self.assertIn("长江电力除息", human("日历 12月"))
        self.assertEqual(len(self.book()), 1)
        self.assertEqual(self.book()[0]["status"], "open")

    def test_switch_off(self):
        self.cfg(calendar_enabled=False)
        self.assertIn("日历没开", self.run_cmd("日历 12-24 长江电力除息"))
        self.assertEqual(self.book(), [])

    def test_resend_is_not_two(self):
        self.run_cmd("日历 12-24 长江电力除息")
        self.assertIn("已经收到过", self.run_cmd("日历 12-24 长江电力除息"))
        self.assertEqual(len(self.book()), 1)


class TestBriefing(CalCase):
    def brief(self):
        return briefing.briefing("alpha", mark=False)

    def test_line_on_the_day_next_to_plans(self):
        self.run_cmd("日历 12-08 长江电力除息")
        self.run_cmd("日历 12-08 工商银行到账")
        self.run_cmd("约单 12-08 美光财报后 高开不追")
        self.assertNotIn("日历：", self.brief())
        self.at("2026-12-08 09:10")
        lines = self.brief().split("\n")
        self.assertEqual(lines[1], "  你约了今天：美光财报后，打算 高开不追（约单 [1]）")
        self.assertEqual(lines[2], "  日历：今天 长江电力除息；工商银行到账")

    def test_alone_and_none(self):
        self.run_cmd("日历 12-08 长江电力除息")
        self.at("2026-12-08 09:10")
        self.assertEqual(self.brief().split("\n")[1], "  日历：今天 长江电力除息")
        self.run_cmd("日历 撤 1")
        self.assertNotIn("日历：", self.brief())
        self.cfg(calendar_enabled=False)
        self.run_cmd("日历 12-09 关着记不上")
        self.at("2026-12-09 09:10")
        self.assertNotIn("日历：", self.brief())


def shown(html):
    """开着的日历露的是哪个月（别的月 hidden，脚本翻月不用再取）。"""
    return re.findall(r'<div class="ca-mo" data-m="([0-9-]+)">', html)


def row(html, text):
    """清单里带这段字的那一行的开头标签。"""
    i = html.index(text)
    return html[html.rindex('class="ca-r', 0, i):html.index(">", html.rindex('class="ca-r', 0, i))]


def cell(html, d):
    """那一天的格子的 class。"""
    m = re.search(r'<(?:a|span) class="(ca-d[^"]*)"[^>]*data-d="%s"' % d, html)
    return m.group(1).split() if m else None


class TestBoard(CalCase):
    def page(self, tab="holdings", **kw):
        html = board_server.page("alpha", token="t", tab=tab, **kw)[1]
        return re.sub(r'<template id="rest">.*?</template>', "", html, flags=re.S)     # 关着的小手机（template cal）留着看

    def panel(self, **kw):
        html = self.page(**kw)
        return html[html.index('<section class="ca"'):html.index("</section>", html.index('<section class="ca"'))]

    def seed(self):
        """本月两条日历（一条过去的直接写进数据）、一条以后的约单、一条已经对过成交的约单。"""
        self.run_cmd("约单 12-08 周二缩量 放量跌破就减一半")
        self.run_cmd("约单 12-18 美光财报后 高开不追，回踩接 200 股")
        self.at("2026-12-08 10:00")
        self.feed.set(CODE, 9.9, prev_close=10.0, name="示例甲")
        self.run_cmd("buy %s 200" % CODE)
        self.at("2026-12-10 10:00")
        self.run_cmd("position")                                           # 对账
        self.run_cmd("日历 12-24 长江电力除息")
        st = store.load_json(datebook.FILE, {})
        st["list"].append({"id": str(st["next"]), "player": "alpha", "date": "2026-12-03", "text": "上周看过的分红公告",
                           "made": "2026-12-01T10:00:00+08:00", "status": "open"})
        st["next"] += 1
        store.save_json(datebook.FILE, st)

    def test_orders_tab_has_no_plans(self):
        self.seed()
        html = self.page("orders")
        main = html[html.index("<main>"):html.index("</main>")]
        self.assertNotIn("约单", main)
        self.assertNotIn('class="plans', html)
        self.assertIn("今日委托", main)
        self.assertIn("今日成交", main)

    def test_only_the_phone_icon(self):
        """12/17 起日历是小手机里的一个应用：页头只有小手机，没有日历图标。"""
        html = self.page("orders")
        self.assertNotIn('class="ca-i"', html)
        self.assertEqual(html.count('<a class="ph-i"'), 1)
        self.assertIn('<a class="ph-i" href="/?player=alpha&amp;tab=orders&amp;phone=1"', html)
        closed = html.split('<template id="cal">')
        self.assertEqual(len(closed), 2)                                  # 关着：整台手机跟着页面画好放在 <template> 里
        self.assertNotIn('<section class="ca"', closed[0])
        self.assertNotIn('<section class="ph"', closed[0])
        self.assertIn('<section class="ca"', closed[1])

    def test_month_grid_and_list(self):
        self.seed()
        p = self.panel(cal="1")
        self.assertEqual(shown(p), ["2026-12"])
        self.assertIn("2026 年 12 月", p)
        self.assertIn("一</span><span>二</span><span>三</span><span>四</span><span>五</span><span>六</span><span>日", p)
        self.assertIn("now", cell(p, "2026-12-10"))                     # 今天
        self.assertIn("off", cell(p, "2026-12-12"))                     # 周六：淡灰
        self.assertNotIn("off", cell(p, "2026-12-11"))
        for d, dots in (("2026-12-24", "ca-e"), ("2026-12-03", "ca-e"), ("2026-12-18", "ca-o"), ("2026-12-08", "ca-o")):
            m = re.search(r'data-d="%s"[^>]*>.*?</(?:a|span)>' % d, p)
            self.assertIn('<i class="%s"></i>' % dots, m.group(0), d)
        lst = p[p.index('class="ca-l"'):]
        order = [lst.index(x) for x in ("上周看过的分红公告", "周二缩量", "美光财报后", "长江电力除息")]
        self.assertEqual(order, sorted(order))                            # 本月有事的日子按日期一行一条
        self.assertIn('<span class="ca-dt">12-24</span><span class="ca-tx">长江电力除息</span>', lst)
        self.assertIn("放量跌破就减一半", lst)                              # 约单展开：打算、对上的成交
        self.assertIn("当天：买 示例甲(605999) 200 股", lst)
        self.assertIn("高开不追，回踩接 200 股", lst)

    def test_holidays_and_range(self):
        self.seed()
        p = self.panel(cal="2027-01")
        self.assertEqual(shown(p), ["2027-01"])
        self.assertEqual(re.findall(r'data-m="([0-9-]+)"', p)[::1][:1], ["2026-11"])    # 能翻的几个月都画好了
        self.assertIn("off", cell(p, "2027-01-01"))                     # 元旦
        self.assertNotIn("off", cell(p, "2027-01-04"))
        self.assertIn("cal=2026-12", p)                                   # 往前翻
        self.assertIn("cal=2027-02", p)
        self.assertEqual(re.findall(r'<div class="ca-mo" data-m="([0-9-]+)"', p),
                         ["2026-11", "2026-12", "2027-01", "2027-02", "2027-03"])        # 上个月到后三个月
        self.assertNotIn("cal=2027-04", p)
        self.assertNotIn("cal=2026-10", p)
        self.assertEqual(shown(self.panel(cal="2027-03")), ["2027-03"])
        self.assertEqual(shown(self.panel(cal="2030-01")), ["2026-12"])  # 范围外的当这个月

    def test_day_picked(self):
        self.seed()
        p = self.panel(cal="2026-12", day="2026-12-24")
        self.assertIn("on", cell(p, "2026-12-24"))
        self.assertNotIn("hidden", row(p, "长江电力除息"))
        self.assertIn("hidden", row(p, "美光财报后"))                       # 别的日子收起来（脚本点日子也是这么收）
        self.assertNotIn("on", cell(self.panel(cal="2026-12", day="2026-12-25"), "2026-12-25"))   # 没事的日子不算点了

    def test_red_dot(self):
        """日历的红点在主屏的日历图标上；页头小手机上的红点是合并的。打开日历才灭日历的。"""
        app = lambda h: re.search(r'<a class="ph-a"[^>]*data-app="cal"[^>]*>', h).group(0)     # noqa: E731
        hero = lambda h: re.search(r'<a class="ph-i".*?</a>', h).group(0)                       # noqa: E731
        h = self.page()
        self.assertIn('aria-label="日历"', app(h))                          # 第一次打开不亮
        self.assertNotIn("<i></i>", hero(h))
        self.run_cmd("日历 12-24 长江电力除息")
        h = self.page()
        self.assertIn('aria-label="日历，有新的"', app(h))
        self.assertIn("<i></i>", hero(h))
        self.assertIn('aria-label="日历，有新的"', self.page())             # 看了别的页签不算看过
        self.assertIn('aria-label="日历，有新的"', self.page(phone="1"))    # 打开小手机进的是信息：不算看过日历
        self.assertIn('aria-label="日历，有新的"', self.page(phone="home"))  # 停在主屏也不算
        self.assertNotIn('aria-label="日历，有新的"', self.page(cal="1"))    # 打开日历就算看过
        h = self.page()
        self.assertNotIn('aria-label="日历，有新的"', h)
        self.assertNotIn("<i></i>", hero(h))
        self.run_cmd("约单 12-18 美光财报后 高开不追")
        self.assertIn('aria-label="日历，有新的"', self.page())             # 新约单也亮
        self.page(cal="1", seen=False)                                     # 别的网站带过来的：照样开着，但不算看过
        self.assertIn('aria-label="日历，有新的"', self.page())
        seen = store.load_json(pages.SEEN_FILE, {})["alpha"]
        self.assertIn("cal", seen)

    def test_both_off_no_app(self):
        """日历和约单都关着：小手机里没有日历这个应用。12/17 起还有「通知」，所以主屏照旧在（信息、通知两格）。"""
        self.cfg(calendar_enabled=False, plans_enabled=False)
        html = self.page()
        self.assertNotIn('class="ca-i"', html)
        self.assertNotIn('data-app="cal"', html)
        self.assertNotIn("cal=1", html)
        html = self.page(phone="1")
        self.assertNotIn('data-app="cal"', html)
        self.assertIn('data-app="notice"', html)
        self.assertNotIn('<section class="ca"', html)



class TestServer(ServerCase):
    def test_local_and_share_pass_cal(self):
        self.run_cmd("日历 12-24 长江电力除息")
        self.serve(on=False)
        st, _h, body = self.req(path="/?player=alpha&tab=orders&cal=2026-12&day=2026-12-24")
        self.assertEqual(st, 200)
        self.assertIn('<section class="ca"', body)
        self.assertIn('<section class="ph"', body)                        # 日历开在小手机里
        self.assertIn("on", cell(body, "2026-12-24"))
        st, _h, body = self.req(path="/?player=alpha&tab=orders")
        self.assertNotIn('<section class="ca"', body.split('<template id="cal">')[0])
        self.assertNotIn('<section class="ph"', body.split('<template id="cal">')[0])


class TestPrivate(CalCase):
    def test_not_in_hall_export(self):
        self.run_cmd("日历 12-24 长江电力除息")
        out = json.dumps(hall.export("alpha", self.acct()), ensure_ascii=False)
        self.assertNotIn("长江电力除息", out)

    def test_help_mcp_readme(self):
        self.assertIn("日历 <日期> <一句话>", self.run_cmd("help"))
        tools = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, "alpha")
        self.assertIn("日历 <日期> <一句话>", str(tools["result"]))
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "使用手册.md"),
                  encoding="utf-8") as f:
            text = f.read()
        self.assertIn("## 日历", text)
        self.assertIn("calendar_enabled", text)

    def test_plans_untouched(self):
        self.run_cmd("约单 12-08 美光财报后 回踩接 200 股")
        self.assertIn("美光财报后", self.run_cmd("约单"))
        self.assertEqual(len(store.load_json(plans.FILE, {})["list"]), 1)
