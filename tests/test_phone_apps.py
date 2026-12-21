# -*- coding: utf-8 -*-
"""小手机的主屏和应用（12/17 项目主人定）：「就像人真实用的手机那样，有一个个应用，方便以后我们再添别的」。
页头只有小手机一个图标；点开先是主屏，一格一格的应用（现在是信息、日历、通知），点进去整个手机换成那个应用，左上角「‹」回主屏。
应用是 ui.APPS 一张表，加一个只加一行。红点：应用图标上各亮各的，页头那个是合并；打开那个应用才灭它的。
没有脚本时：页头图标照旧是 phone=1（信息），主屏是 phone=home，日历是 cal=（大厅托管桌认的参数名，不改）。"""
import io
import re

from ashare_sim import pages, render, ui
from .fakes import SimCase
from .test_share import ServerCase

import board_server


def box(html):
    """开着的小手机：<section class="ph"> 到它自己的 </section>（里面套着日历那个 <section class="ca">）。"""
    i = html.index('<section class="ph"')
    j = html.index("</section>", html.index('<section class="ca"', i)) if '<section class="ca"' in html[i:] else i
    return html[i:html.index("</section>", j + 1)]


def pane(html, app):
    """应用那一块的开头标签（看它 hidden 没有）。"""
    m = re.search(r'<(?:div|section) class="[^"]*"[^>]*data-app="%s"[^>]*>' % app, box(html))
    return m.group(0) if m else None


def home(html):
    m = re.search(r'<div class="ph-home"[^>]*>', box(html))
    return m.group(0) if m else None


def tile(html, app):
    m = re.search(r'<a class="ph-a"[^>]*data-app="%s"[^>]*>.*?</a>' % app, html, re.S)
    return m.group(0) if m else None


class AppCase(SimCase):
    def setUp(self):
        super().setUp()
        self.open()

    def page(self, tab="holdings", **kw):
        status, html = board_server.page("alpha", token="t", tab=tab, **kw)
        self.assertEqual(status, 200)
        return html


class TestTable(AppCase):
    def test_apps_is_one_table(self):
        self.assertEqual([a[0] for a in ui.APPS], ["msg", "cal", "notice"])          # 12/17 加了通知
        self.assertEqual([a[1] for a in ui.APPS], ["信息", "日历", "通知"])
        self.assertEqual({len(a) for a in ui.APPS}, {6})                 # 名字、图标、链接参数、内容、红点：加一个只加一行
        self.assertEqual([a[3] for a in ui.APPS], ["phone=1", "cal=1", "phone=notice"])

    def test_home_screen(self):
        h = self.page("orders", phone="home")
        self.assertNotIn("hidden", home(h))
        self.assertIn("hidden", pane(h, "msg"))
        self.assertIn("hidden", pane(h, "cal"))
        grid = box(h)[box(h).index('class="ph-home"'):]
        self.assertLess(grid.index('data-app="msg"'), grid.index('data-app="cal"'))      # 信息在前
        self.assertIn('href="/?player=alpha&amp;tab=orders&amp;phone=1"', tile(h, "msg"))
        self.assertIn('href="/?player=alpha&amp;tab=orders&amp;cal=1"', tile(h, "cal"))
        for app, name in (("msg", "信息"), ("cal", "日历")):
            t = tile(h, app)
            self.assertIn("<svg", t)
            self.assertIn("<b>%s</b>" % name, t)
        self.assertEqual(len(re.findall(r'<a class="ph-a"', box(h))), 3)          # 信息、日历、通知；不放占位的假应用
        self.assertRegex(box(h), r'<a class="ph-x" href="/\?player=alpha&amp;tab=orders"')
        self.assertIn('<a class="ph-bg" href="/?player=alpha&amp;tab=orders"', h)

    def test_each_app_fills_the_phone_and_goes_back(self):
        for kw, app in (({"phone": "1"}, "msg"), ({"cal": "1"}, "cal"), ({"cal": "2026-12", "day": "2026-12-24"}, "cal")):
            h = self.page("orders", **kw)
            self.assertIn("hidden", home(h), kw)
            self.assertNotIn("hidden", pane(h, app), kw)
            other = "cal" if app == "msg" else "msg"
            self.assertIn("hidden", pane(h, other), kw)
            p = box(h)
            seg = p[p.index(pane(h, app)):]
            self.assertIn('<a class="ph-bk" href="/?player=alpha&amp;tab=orders&amp;phone=home" aria-label="回主屏">', seg)
        self.assertIn('<input type="text" name="text"', box(self.page(phone="1")))      # 信息：跟原来一样能递话

    def test_closed_page_carries_the_phone_without_the_notes(self):
        self.run_cmd("纸条 周末一起看电影吧")
        h = self.page("orders")
        t = h[h.index('<template id="cal">'):h.index("</template>", h.index('<template id="cal">'))]
        self.assertIn('class="ph-home"', t)
        self.assertNotIn("周末一起看电影吧", h)                             # 纸条照旧等脚本去取（打开才算看过）
        self.assertRegex(t, r'<div class="ph-tl">\s*</div>')
        self.assertIn('aria-label="信息，有新的"', tile(t, "msg"))

    def test_no_refresh_while_any_app_is_open(self):
        self.at("2026-12-07 10:00")
        self.assertIn('http-equiv="refresh"', self.page())
        for kw in ({"phone": "home"}, {"phone": "1"}, {"cal": "1"}):
            self.assertNotIn('http-equiv="refresh"', self.page(**kw), kw)


class TestDots(AppCase):
    def hero(self, h):
        return "<i></i>" in re.search(r'<a class="ph-i".*?</a>', h).group(0)

    def test_each_app_its_own_and_the_icon_is_both(self):
        self.page()                                                       # 第一次：全记成看过
        h = self.page()
        self.assertFalse(self.hero(h))
        self.assertNotIn("<i></i>", tile(h, "msg") + tile(h, "cal"))
        self.run_cmd("纸条 周末一起看电影吧")
        h = self.page()
        self.assertTrue(self.hero(h))
        self.assertIn('aria-label="信息，有新的"', tile(h, "msg"))
        self.assertIn("<i></i>", tile(h, "msg"))
        self.assertNotIn("<i></i>", tile(h, "cal"))
        h = self.page(phone="home")                                       # 停在主屏：哪个都不算看过
        self.assertIn("<i></i>", tile(h, "msg"))
        self.page(cal="1")                                                # 看了日历不算看过信息
        self.assertTrue(self.hero(self.page()))
        self.page(phone="1")
        h = self.page()
        self.assertFalse(self.hero(h))
        self.assertNotIn("<i></i>", tile(h, "msg"))
        self.run_cmd("日历 12-24 长江电力除息")
        h = self.page()
        self.assertTrue(self.hero(h))                                     # 只有日历有新的，页头也亮
        self.assertIn("<i></i>", tile(h, "cal"))
        self.assertNotIn("<i></i>", tile(h, "msg"))
        self.page(phone="1")                                              # 看了信息不算看过日历
        self.assertTrue(self.hero(self.page()))
        self.page(cal="1")
        self.assertFalse(self.hero(self.page()))


class TestEntries(AppCase):
    def test_render_entry_takes_phone_home(self):
        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        self.assertEqual(render.main(["--home", self.home, "--player", "alpha", "--phone=home"], stdout=out), 0)
        h = out.buffer.getvalue().decode("utf-8")
        self.assertNotIn("hidden", home(h))
        self.assertTrue(render._args(["--phone"]).phone)                 # 老的 --phone 照旧（大厅托管桌这么调）
        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        self.assertEqual(render.main(["--home", self.home, "--player", "alpha", "--phone"], stdout=out), 0)
        self.assertNotIn("hidden", pane(out.buffer.getvalue().decode("utf-8"), "msg"))

    def test_page_takes_phone_home(self):
        self.assertNotIn("hidden", home(pages.page("alpha", "t", phone="home")[1]))


class TestServer(ServerCase):
    def test_local_board_passes_phone_home(self):
        self.serve(on=False)
        st, _h, body = self.req(path="/?player=alpha&tab=orders&phone=home")
        self.assertEqual(st, 200)
        self.assertNotIn("hidden", home(body))
