# -*- coding: utf-8 -*-
"""页头右上角的「账户 ｜ 大厅」两格开关。

  - 只有知道大厅地址的桌才出现：家里装的看 hall_url（指到 <协议和主机>/hall/），托管方用 hall_link / --hall-link 直接指定；
  - 没有大厅地址的桌一个字节都不变（test_ui.py 的基准管着，这里再钉几条）；
  - 出现开关的页面去掉标题下那行小字，别的不动；--share 照样有，CSP 不放宽。"""
import io
import json
import os
import re
from unittest import mock

from ashare_sim import config, hall, pages, render, ui
from . import test_share, test_ui
from .golden_board import TOKEN

import board_server

URL = "https://hall.example.org"
SW = re.compile(r'<span class="sw">(.*?)</span>', re.S)


def links(body):
    """开关里的两格：[(字, 地址, 是不是当前那格)]；没有开关返回 None。"""
    head = body[body.index("<header>"):body.index("</header>")]
    m = SW.search(head)
    if not m:
        return None
    return [(t, dict(re.findall(r'(\w+)="([^"]*)"', a)).get("href"), 'class="on"' in a)
            for a, t in re.findall(r"<a([^>]*)>([^<]*)</a>", m.group(1))]


def without_switch(body):
    """把开关带来的改动倒回去：开关本身、它那段 CSS。标题下的小字另外比。"""
    return SW.sub("", body.replace(ui.SWITCH_CSS, "", 1), 1)


class SwitchCase(test_ui.GoldenCase):
    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for k in (config.ENV_LOCKED, config.ENV_HIDE, hall.ENV_URL):
            os.environ.pop(k, None)
        self.feed.set("600000", 10.0)

    def cfg(self, **kw):
        with open(os.path.join(self.home, "config.json"), "w", encoding="utf-8") as f:
            json.dump(kw, f)


class TestHome(SwitchCase):
    def test_no_hall_no_switch(self):
        self.open()
        _s, body = board_server.page("alpha", token=TOKEN)
        self.assertIsNone(links(body))
        self.assertNotIn(".sw{", body)
        self.assertIn("alpha 的牌桌 · 不连真账户", body)
        for bad in ("http://hall.example.org", "https://u:p@hall.example.org", "https://h.example/?x", "随便写的"):
            self.cfg(hall_url=bad)
            self.assertIsNone(links(board_server.page("alpha", token=TOKEN)[1]), bad)

    def test_hall_url_gives_switch(self):
        self.open()
        for raw, want in ((URL, URL + "/hall/"), (URL + "/", URL + "/hall/"), (URL + ":8443/sub", URL + ":8443/hall/")):
            self.cfg(hall_url=raw)
            for tab in ("holdings", "orders", "pocket", "points", "profile"):
                _s, body = board_server.page("alpha", token=TOKEN, tab=tab)
                self.assertEqual(links(body), [("账户", "/?player=alpha&amp;tab=holdings", True), ("大厅", want, False)], tab)
                self.assertIn('<h1 class="serif">GLXY AI 模拟盘</h1></div></div>', body)
                self.assertNotIn("不连真账户</div>", body)
                self.assertNotIn('target="', body)
        self.assertEqual(hall._threads, [])                              # 只是一个链接：看板自己不因此出门

    def test_whole_site_pages_have_it_too(self):
        self.cfg(hall_url=URL)
        self.assertEqual(links(board_server.page(token=TOKEN)[1])[1][1], URL + "/hall/")           # 空桌
        self.open()
        st, body = board_server.page("nobody", token=TOKEN)
        self.assertEqual(st, 404)
        self.assertEqual(links(body), [("账户", "/", True), ("大厅", URL + "/hall/", False)])
        self.assertIsNotNone(links(board_server.page("alpha", token=TOKEN, view="notes")[1]))

    def test_unreadable_config_is_still_a_page(self):
        self.open()
        with open(os.path.join(self.home, "config.json"), "w", encoding="utf-8") as f:
            f.write("{坏了")
        st, body = board_server.page("alpha", token=TOKEN)
        self.assertEqual(st, 200)
        self.assertIsNone(links(body))

    def test_env_address_and_locked_config(self):
        self.open()
        self.cfg(hall_url="https://other.example.org")
        os.environ[config.ENV_LOCKED] = "1"
        self.assertIsNone(links(board_server.page("alpha", token=TOKEN)[1]))
        os.environ[hall.ENV_URL] = URL
        self.assertEqual(links(board_server.page("alpha", token=TOKEN)[1])[1][1], URL + "/hall/")

    def test_only_the_header_changes(self):
        """所有页面：除了开关、它那段 CSS 和标题下那行小字，跟基准一个字不差。"""
        sub = re.compile(r'<div class="sub">[^<]*</div>(</div></div>\n<div class="chips">)')
        want = test_ui.fixtures()
        got = self.scenarios(lambda **kw: pages.page(kw.pop("player", None), csrf=TOKEN, hall_link="/hall/", **kw))
        self.assertEqual(sorted(got), sorted(want))
        for name, (st, body) in got.items():
            self.assertEqual(st, want[name][0], name)
            self.assertEqual(links(body)[1], ("大厅", "/hall/", False), name)
            self.assertNotRegex(body, sub, name)
            self.assertEqual(without_switch(body), sub.sub(r"\1", want[name][1], count=1), name)


class TestLinkParam(SwitchCase):
    def test_param_wins_over_settings(self):
        self.open()
        os.environ[hall.ENV_URL] = "https://127.0.0.1:1"                 # 托管渲染时给的那个不出门的地址
        _s, body = pages.page("alpha", base="/board/", local_only_badge=False, hall_link="/hall/")
        self.assertEqual(links(body), [("账户", "/board/?player=alpha&amp;tab=holdings", True), ("大厅", "/hall/", False)])
        self.assertNotIn("127.0.0.1:1", body)
        self.assertIsNone(links(pages.page("alpha", hall_link="")[1]))     # 明说不要
        os.environ.pop(hall.ENV_URL)
        self.assertEqual(links(pages.page("alpha", hall_link="/hall/")[1])[1][1], "/hall/")        # 没配地址也行

    def test_bad_link_refused_before_touching_data(self):
        for bad in ("//evil.example/", "hall/", "javascript:alert(1)", "http://h.example/hall/", "https://", "/a b", '/a"b',
                    "/a<b", "/a\\b", "https://u:p@h.example/hall/", "https://h.example/\n", "data:text/html,x", 5):
            with self.assertRaises(ValueError, msg=bad):
                pages.page(hall_link=bad)
        self.assertFalse(os.path.exists(os.path.join(self.home, "board_seen.json")))
        self.assertEqual(ui.norm_hall_link("https://h.example/hall/"), "https://h.example/hall/")
        self.assertEqual(ui.norm_hall_link("/hall/"), "/hall/")

    def render(self, *args):
        out = io.BytesIO()
        w = io.TextIOWrapper(out, encoding="utf-8")
        code = render.main(["--home", self.home] + list(args), stdout=w)
        w.flush()
        return code, out.getvalue().decode("utf-8")

    def test_render_entry(self):
        self.open()
        code, body = self.render("--player=alpha", "--base=/board/", "--hall-link=/hall/")
        self.assertEqual(code, 0)
        self.assertEqual(links(body)[1], ("大厅", "/hall/", False))
        self.assertIsNone(links(self.render("--player=alpha")[1]))
        err = io.StringIO()
        with mock.patch("sys.stderr", err):
            self.assertEqual(self.render("--player=alpha", "--hall-link=javascript:x"), (2, ""))
        self.assertIn("hall-link", err.getvalue())

    def test_switch_widget(self):
        out = ui.hall_switch("/board/", "/hall/", "hall")
        self.assertEqual(out, '<span class="sw"><a href="/board/">账户</a><a class="on" href="/hall/">大厅</a></span>')
        out = ui.hall_switch('https://h.example/a"b', "/hall/", "hall")                         # 别的站点：转义、不带来源
        self.assertIn('<a href="https://h.example/a&quot;b" rel="noreferrer noopener">账户</a>', out)
        self.assertNotIn("target", out)
        with self.assertRaises(ValueError):
            ui.hall_switch("/a", "/b", "nowhere")


class TestShare(test_share.ServerCase):
    def test_share_mode_has_it_and_csp_is_the_same(self):
        with open(os.path.join(self.home, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"hall_url": URL}, f)
        self.serve()
        from ashare_sim import sharelink
        cookie = "%s=%s" % (board_server.COOKIE, sharelink.new_session(sharelink.new_link()))
        st, head, body = self.req(path="/?player=beta&tab=orders", cookie=cookie)
        self.assertEqual(st, 200)
        self.assertEqual(links(body), [("账户", "/?player=beta&amp;tab=holdings", True), ("大厅", URL + "/hall/", False)])
        self.assertIn("Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; "
                      "script-src 'self'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'\r\n", head + "\r\n")
        st, _h, body = self.req()                                        # 没进门的：照旧什么都不说
        self.assertEqual(st, 403)
        self.assertNothing(body)
        self.assertNotIn("大厅", body)
        self.assertNotIn("hall.example.org", body)

    def test_https_hall_link_says_where_it_came_from(self):
        """经 https 进来的：「大厅」那格带上这次请求的「协议://Host」，大厅那头才画得出回来的开关；别的情况跟以前一样。"""
        from ashare_sim import sharelink

        def cfg(**kw):
            with open(os.path.join(self.home, "config.json"), "w", encoding="utf-8") as f:
                json.dump(kw, f)
        cfg(hall_url=URL)
        sid = sharelink.new_session(sharelink.new_link())
        https = ["X-Forwarded-Proto: https"]
        tls = "%s=%s" % (board_server.COOKIE_TLS, sid)
        self.serve(hosts=["board.example.com", "alt.example.com:8443"], trust_proxy=True)
        for host, want in (("board.example.com", "board.example.com"), ("Board.Example.com:443", None),
                           ("BOARD.example.com", "board.example.com"), ("alt.example.com:8443", "alt.example.com%3A8443")):
            st, _h, body = self.req(path="/?player=alpha&tab=orders&from=https://evil.example", host=host, cookie=tls,
                                    headers=https)
            if want is None:                                             # 不在白名单里的写法：照旧进不来
                self.assertEqual(st, 403)
                continue
            self.assertEqual(st, 200)
            self.assertEqual(links(body)[1], ("大厅", URL + "/hall/?from=https%3A%2F%2F" + want, False))
            self.assertNotIn("evil.example", body)
            self.assertNotIn(sid, body)
        st, _h, body = self.req(host="evil.example", cookie=tls, headers=https)
        self.assertEqual(st, 403)
        self.assertNotIn("evil.example", body)
        cfg()                                                            # 没配大厅：没有开关
        self.assertIsNone(links(self.req(host="board.example.com", cookie=tls, headers=https)[2]))
        cfg(hall_url=URL)
        plain = "%s=%s" % (board_server.COOKIE, sid)                     # 局域网直连的 http：自己写的头不认，不带
        self.serve()
        self.assertEqual(links(self.req(cookie=plain, headers=https)[2])[1][1], URL + "/hall/")
        self.serve(on=False)                                             # 本机模式：不带
        self.assertEqual(links(self.req(headers=https)[2])[1][1], URL + "/hall/")
