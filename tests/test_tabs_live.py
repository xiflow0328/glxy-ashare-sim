# -*- coding: utf-8 -*-
"""页签切换不刷新：别的页签的面板跟着这一页一起画好（<template id="rest">，没脚本时什么都不显示），脚本点了就换。
浏览器里的真行为在 tests/e2e_board.py。"""
import re

from ashare_sim import allowance, config, pages
from .test_phone import PhoneCase, panel
from .test_share import ServerCase

REST = re.compile(r'<template id="rest">\n(.*?)\n</template>\n', re.S)
TABS = ("holdings", "orders", "pocket", "points", "profile")


def rest(html):
    """{页签地址: 那一块面板}。"""
    m = REST.search(html)
    return dict(re.findall(r'<div data-tab="([^"]+)">(<div class="panel">.*?</div>)</div>(?=\n<div data-tab|$)', m.group(1), re.S))


def shown(html):
    return re.search(r'(<div class="panel">.*?</div>)\n</main>', REST.sub("", html), re.S).group(1)


def url(tab):
    return "/?player=alpha&amp;tab=" + tab


class TestRest(PhoneCase):
    def test_every_other_tab_is_there_and_the_same(self):
        self.t_day()
        page = {t: self.page(tab=t) for t in TABS}
        for t in TABS:
            got = rest(page[t])
            self.assertEqual(sorted(got), sorted(url(x) for x in TABS if x != t))
            for x in TABS:
                if x != t:
                    self.assertEqual(got[url(x)], shown(page[x]), (t, x))          # 跟直接打开那一页一个字不差

    def test_sub_pages_carry_their_own_tab_too(self):
        self.t_day()
        self.assertIn(url("orders"), rest(self.page(tab="orders", view="history")))
        self.assertIn(url("points"), rest(self.page(tab="points", view="flow")))
        self.assertEqual(sorted(rest(self.page(view="profile"))), sorted(url(x) for x in TABS[:-1]))

    def test_points_off(self):
        self.open()
        config.configure(points_enabled=False)
        self.assertNotIn(url("points"), rest(self.page()))

    def test_base(self):
        self.open()
        h = pages.page("alpha", "tok", "orders", base="/t/abc/")[1]
        self.assertIn("/t/abc/?player=alpha&amp;tab=holdings", rest(h))

    def test_nothing_shows_without_script(self):
        self.open()
        h = self.page()
        self.assertEqual(REST.sub("", h).count('<div class="panel">'), 1)
        self.assertEqual(h.count("<template"), 2)                  # 别的页签、关着的日历（12/16 起）
        self.assertEqual(h.count('<template id="rest">'), 1)
        for t in TABS:
            self.assertRegex(h, r'<a class="tab[^"]*" href="/\?player=alpha&amp;tab=%s"' % t)

    def test_notes_do_not_leak_into_it(self):
        self.open()
        self.run_cmd("纸条 <i>悄悄话")
        h = self.page()
        self.assertNotIn("悄悄话", h)
        self.assertNotIn("悄悄话", REST.search(self.page(phone="1")).group(1))
        self.assertIn("悄悄话", panel(self.page(phone="1")))


class TestDots(ServerCase):
    def test_one_load_marks_one_tab(self):
        """带着别的页签一起画不算看过它们：红点照旧等真点过去（脚本点过去以后会照老样子取一次那一页）。"""
        self.serve(on=False)
        self.req(path="/?player=alpha&tab=holdings")
        self.run_cmd("sell 605999 100")
        self.at("2026-12-08 10:00")
        self.run_cmd("sell 605999 100")
        dot = lambda body: re.findall(r'tab=(\w+)">[^<]*<span class="dot"', body)        # noqa: E731
        self.assertIn("orders", dot(self.req(path="/?player=alpha&tab=profile")[2]))
        self.assertIn("orders", dot(self.req(path="/?player=alpha&tab=profile")[2]))
        self.assertNotIn("orders", dot(self.req(path="/?player=alpha&tab=orders")[2]))
        self.assertFalse(allowance.notes("alpha")[0]["seen"])
