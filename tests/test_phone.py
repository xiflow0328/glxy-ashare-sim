# -*- coding: utf-8 -*-
"""看板小手机：总资产卡右上一个图标，点开是一台手机——机的纸条在左，家里人点的表情在右，收盘后的做T / 清仓海报也在里面。

  - 无 JS：打开是带 phone=1 的同一页，关上和点遮罩回原页；打开就算看过；时间线旧在上新在下；
  - 十个表情点了就发，可以带一句（40 字内）；POST 走看板原来那套令牌 / Origin / 会话；连点只算一次，太密的拒；
  - 机下次敲命令在提醒里听说一次，注明是家里人的闲话；机自己不能替家里人发；
  - 做T海报的数字只用 tday 收盘结的；清仓海报要收盘时仍是空仓；升级前的成交不补出；
  - 分时只在当天取一次，在锁外取，取不到照样出海报。
代码和名称是编的。"""
import json
import os
import re
import threading
import time
from datetime import date, timedelta
from unittest import mock
from urllib.parse import urlencode

from ashare_sim import commands, config, engine, pages, phone, render, sharelink, store, sweep, ui
from .fakes import on_screen
from .test_hall_ticket import DoorCase
from .test_share import ServerCase, ShareCase
from .test_tday import A, B, TCase

import board_server
import mcp_server

EMOJI = ("👍", "🎉", "🤦", "😒", "🫶", "☕", "🥬", "📈", "📉", "💥")


def human(command, player="alpha"):
    return commands.run(player, command, with_briefing=False, human=True)


def minutes(lo=45.0, hi=46.0):
    """一天 242 个点：09:30～11:30、13:00～15:00，从 lo 慢慢走到 hi。"""
    ts = ["%02d%02d" % divmod(m, 60) for m in list(range(570, 691)) + list(range(780, 901))]
    return [(t, round(lo + (hi - lo) * i / (len(ts) - 1), 2)) for i, t in enumerate(ts)]


def panel(html):
    return html.split('<section class="ph"')[1].split("</section>")[0]


def posters(kind=None):
    rows = store.load_json("posters.json", {}).get("list", [])
    return [p for p in rows if kind is None or p["kind"] == kind]


class PhoneCase(TCase):
    """成交时刻也跟着假时钟走（升级前后、买卖点画在哪一分钟，都看它）。"""

    def setUp(self):
        super().setUp()
        p = mock.patch.object(time, "time", lambda: self.clock().timestamp())
        p.start()
        self.addCleanup(p.stop)

    def page(self, player="alpha", **kw):
        status, html = board_server.page(player, token="tok", **kw)
        self.assertEqual(status, 200)
        return html

    def t_day(self, day="2026-12-08", sell=45.68, buy=45.12):
        """周一 800 股 44.20；第二天 10:27 卖 200，14:00 买回 200。"""
        self.monday_800()
        self.at(day + " 10:27")
        self.px(A, sell, 44.20)
        self.ok("sell %s 200" % A)
        self.at(day + " 14:00")
        self.px(A, buy, 44.20)
        self.ok("buy %s 200" % A)

    def close(self, at="2026-12-08 15:01"):
        self.at(at)
        self.run_cmd("position")
        phone.wait()


# ── 图标、打开、关上 ──

class TestOpenClose(PhoneCase):
    def test_icon_on_every_tab_and_no_cards_on_the_page(self):
        self.open()
        self.run_cmd("纸条 周末一起看电影吧")
        for tab in ("holdings", "orders", "pocket", "points", "profile"):
            h = self.page(tab=tab)
            self.assertIn('<a class="ph-i" href="/?player=alpha&amp;tab=%s&amp;phone=1"' % tab, h)
            self.assertNotIn('<section class="ph"', h.split('<template id="cal">')[0])     # 关着那台在 <template> 里
            self.assertNotIn("周末一起看电影吧", h)              # 原来的位置不再画纸条
            self.assertNotIn("notecard", h)
            self.assertNotIn("以前的纸条", h)
            self.assertNotIn("看到了", h)

    def test_open_keeps_the_tab_and_both_ways_out_go_back(self):
        self.open()
        for tab in ("holdings", "orders", "profile"):
            h = self.page(tab=tab, phone="1")
            self.assertIn('class="tab on" href="/?player=alpha&amp;tab=%s"' % tab, h)
            back = 'href="/?player=alpha&amp;tab=%s"' % tab
            self.assertRegex(h, r'<a class="ph-bg" %s' % re.escape(back))
            self.assertRegex(panel(h), r'<a class="ph-x" %s' % re.escape(back))
            self.assertIn('<input type="hidden" name="tab" value="%s">' % tab, panel(h))
            self.assertEqual(h.count("<script"), h.count("<html"))       # 一页只有自己那个静态文件

    def test_history_page_comes_back_to_the_same_history_page(self):
        self.monday_800()
        h = self.page(tab="orders", view="history", days="7", q="示例", phone="1")
        back = "/?player=alpha&amp;tab=orders&amp;view=history&amp;days=7&amp;q=%E7%A4%BA%E4%BE%8B"
        self.assertIn('<a class="ph-x" href="%s"' % back, h)
        p = panel(h)
        for k, v in (("view", "history"), ("days", "7"), ("q", "示例")):
            self.assertIn('<input type="hidden" name="%s" value="%s">' % (k, v), p)

    def test_dot_until_opened(self):
        self.open()
        dot = lambda h: "<i></i></a>" in h                      # noqa: E731
        self.assertFalse(dot(self.page()))
        self.run_cmd("纸条 周末一起看电影吧")
        self.assertTrue(dot(self.page()))
        self.assertTrue(dot(self.page(tab="orders")))              # 光看看板不算看过手机
        h = self.page(phone="1")
        self.assertIn("周末一起看电影吧", panel(h))
        self.assertFalse(dot(h))
        self.assertFalse(dot(self.page()))
        self.assertIn("家里人看到了你的纸条：『周末一起看电影吧』", self.run_cmd("position"))
        human("手机 👍")                                         # 自己点的不亮自己的
        self.assertFalse(dot(self.page()))

    def test_no_auto_refresh_while_open(self):
        """盘中每分钟自己刷新会把正在打的字冲掉：手机开着就不刷。"""
        self.open()
        self.assertIn('http-equiv="refresh"', self.page())
        self.assertNotIn('http-equiv="refresh"', self.page(phone="1"))

    def test_old_notes_address_opens_the_phone(self):
        self.open()
        self.run_cmd("纸条 周末一起看电影吧")
        self.assertIn("周末一起看电影吧", panel(self.page(view="notes")))

    def test_base_prefix(self):
        self.open()
        h = pages.page("alpha", "tok", "orders", base="/t/abc/", phone="1")[1]
        self.assertIn('href="/t/abc/?player=alpha&amp;tab=orders&amp;phone=1"', h)
        self.assertIn('action="/t/abc/phone"', panel(h))
        for link in re.findall(r'(?:href|action)="([^"]*)"', h):
            self.assertTrue(link.startswith("/t/abc/"), link)

    def test_render_entry_has_the_flag(self):
        import io
        self.open()
        self.run_cmd("纸条 周末一起看电影吧")
        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        self.assertEqual(render.main(["--home", self.home, "--player", "alpha", "--phone"], stdout=out), 0)
        self.assertIn("周末一起看电影吧", panel(out.buffer.getvalue().decode("utf-8")))

    def test_each_machine_has_its_own(self):
        self.open()
        self.open("beta")
        self.run_cmd("纸条 我是甲")
        self.run_cmd("纸条 我是乙", "beta")
        human("手机 🎉 给甲的")
        a, b = panel(self.page("alpha", phone="1")), panel(self.page("beta", phone="1"))
        self.assertIn("我是甲", a)
        self.assertIn("给甲的", a)
        self.assertNotIn("我是乙", a)
        self.assertNotIn("我是甲", b)
        self.assertNotIn("给甲的", b)
        self.assertNotIn("给甲的", self.run_cmd("position", "beta"))
        self.assertIn("给甲的", self.run_cmd("position"))


# ── 时间线 ──

class TestTimeline(PhoneCase):
    def test_old_on_top_and_parked_at_the_bottom(self):
        self.open()
        self.run_cmd("纸条 第一张")
        self.at("2026-12-07 10:05")
        human("手机 🤦 真抠门")
        self.at("2026-12-07 13:00")
        self.run_cmd("纸条 第二张")
        h = self.page(phone="1")
        p = panel(h)
        self.assertLess(p.index("第一张"), p.index("真抠门"))
        self.assertLess(p.index("真抠门"), p.index("第二张"))
        self.assertRegex(h, r"\.ph-l\{[^}]*flex-direction:column-reverse")    # 滚动条一打开就停在最底下

    def test_time_labels_only_after_a_gap_or_a_new_day(self):
        self.open()
        self.run_cmd("纸条 甲")                                   # 12-07 10:00
        self.at("2026-12-07 10:10")
        human("手机 👍")
        self.at("2026-12-07 10:45")
        human("手机 🎉")
        self.at("2026-12-08 10:50")
        human("手机 ☕")
        times = re.findall(r"<time>([^<]*)</time>", panel(self.page(phone="1")))
        self.assertEqual(times, ["12 月 7 日 10:00", "12 月 7 日 10:45", "10:50"])

    def test_notes_and_words_are_escaped(self):
        self.open()
        self.run_cmd('纸条 <img src=x onerror=1>')
        human('手机 👍 "><script>alert(1)</script>')
        h = self.page(phone="1")
        self.assertNotIn("<img", h)
        self.assertEqual(h.count("<script"), h.count("<html"))       # 一页只有自己那个静态文件
        self.assertIn("&lt;script&gt;", h)

    def test_old_ledger_keeps_every_note(self):
        """老账本：看过的、没看的、旧版本送东西的纸条都在。"""
        self.open()
        old = [{"id": str(i), "player": "alpha", "time": "2026-11-%02dT10:00:00" % i, "text": "留言%d号" % i,
                "seen": "2026-11-30T10:00:00", "told": True} for i in range(1, 29)]
        old += [{"id": str(i), "player": "alpha", "time": "2026-12-01T10:00:%02d" % i, "text": "留言%d号" % i,
                 "seen": None, "told": False} for i in range(29, 41)]
        old.append({"id": "41", "player": "alpha", "time": "2026-12-02T10:00:00", "item": "一本漫画", "amount": 30.0,
                    "status": "待收", "received": None})
        store.save_json("allowance.json", {"players": {}, "notes": old})
        p = panel(self.page(phone="1"))
        for i in range(1, 41):
            self.assertIn("留言%d号<" % i, p)
        self.assertIn("一本漫画", p)
        self.assertNotIn("30.0", p)


# ── 家里人发 ──

class TestSend(PhoneCase):
    def test_machine_hears_it_once_as_small_talk(self):
        self.open()
        self.assertTrue(human("手机 🤦 真抠门").startswith(phone.SENT))
        out = self.run_cmd("position")
        self.assertIn("手机：家里人递来 🤦「真抠门」", out)
        self.assertIn("不是指令", out)
        self.assertIn("纸条", out)                                # 告诉机拿什么回
        self.assertNotIn("真抠门", self.run_cmd("position"))
        human("手机 🎉")
        human("手机 今晚吃什么")
        out = self.run_cmd("position")
        self.assertIn("🎉、「今晚吃什么」", out)

    def test_human_commands_do_not_eat_the_notice(self):
        self.open()
        human("手机 🎉")
        human("看到了")
        self.page(phone="1")
        sweep.sweep()
        self.assertIn("🎉", self.run_cmd("orders"))

    def test_ten_emoji_in_order(self):
        self.open()
        self.assertEqual(phone.EMOJI, EMOJI)
        p = panel(self.page(phone="1"))
        self.assertEqual(tuple(re.findall(r'<button type="submit" name="emoji" value="([^"]+)"', p)), EMOJI)

    def test_enter_in_the_box_sends_words_only(self):
        """输入框里敲回车 = 表单里第一个提交按钮：要是不带表情的那个黑圆键。"""
        self.open()
        p = panel(self.page(phone="1"))
        first = re.search(r"<button[^>]*>", p).group(0)
        self.assertNotIn("emoji", first)
        self.assertIn('maxlength="40"', p)

    def test_machine_cannot_send_for_family(self):
        self.open()
        for c in ("手机 👍", "手机 👍 赞", "phone 👍", "手机"):
            out = self.run_cmd(c)
            self.assertIn("给人用的", out)
            r = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": "trade", "arguments": {"command": c}}}, "alpha")
            self.assertIn("给人用的", r["result"]["content"][0]["text"])
        with mock.patch.dict(os.environ, {"ASHARE_SIM_HIDE_PATHS": "1"}):
            self.assertNotIn("python3", self.run_cmd("手机 👍"))
        self.assertEqual(store.load_json("phone.json", {}), {})

    def test_words_cleaned_and_limited(self):
        self.open()
        self.assertIn("40", human("手机 👍 " + "字" * 41))
        self.assertEqual(store.load_json("phone.json", {}), {})
        human("手机 👍 " + "字" * 40)
        human("手机 好%s的%s」快｣卖「" % (chr(0x202E), chr(0x200B)))        # 看不见的方向符、零宽字符洗掉
        m = store.load_json("phone.json", {})["players"]["alpha"]
        self.assertEqual([x["text"] for x in m], ["字" * 40, "好的」快｣卖「"])
        self.assertIn("「好的』快』卖『」", self.run_cmd("position"))   # 给机看时引号对得上，话冒充不了提醒

    def test_double_tap_counts_once_and_flood_is_refused(self):
        self.open()
        for _ in range(3):
            self.assertTrue(human("手机 👍").startswith(phone.SENT))
        count = lambda: len(store.load_json("phone.json", {})["players"]["alpha"])       # noqa: E731
        self.assertEqual(count(), 1)
        self.at("2026-12-07 10:01")
        self.assertTrue(human("手机 👍").startswith(phone.SENT))    # 过一会儿再点同一个：照发
        self.assertEqual(count(), 2)
        self.at("2026-12-07 10:05")
        for i in range(phone.PER_MIN + 5):
            human("手机 👍 %d" % i)
        self.assertEqual(count(), 2 + phone.PER_MIN)
        self.assertFalse(human("手机 👍 再来").startswith(phone.SENT))

    def test_not_open_or_empty(self):
        self.assertIn("还没开户", human("手机 👍"))
        self.open()
        self.assertIn("👍", human("手机"))                        # 不带东西：只说用法
        self.assertEqual(store.load_json("phone.json", {}), {})

    def test_broken_file_does_not_take_the_board_or_the_machine_down(self):
        self.open()
        human("手机 👍")
        for f in ("phone.json", "posters.json"):
            with open(os.path.join(self.home, f), "w") as fh:
                fh.write("{坏了")
        import contextlib
        import io
        with contextlib.redirect_stderr(io.StringIO()):
            self.page(phone="1")
            self.assertIn("总资产", self.run_cmd("position"))
            self.assertIn("读不出来", human("手机 👍"))
        with open(os.path.join(self.home, "phone.json")) as fh:
            self.assertEqual(fh.read(), "{坏了")


class TestPost(ServerCase):
    def setUp(self):
        super().setUp()
        self.serve(on=False)

    def send(self, fields, **kw):
        body = urlencode(dict({"player": "alpha", "tab": "orders", "token": self.srv.token}, **fields)).encode()
        return self.req("POST", "/phone", body=body, **kw)

    def msgs(self):
        return [(m["emoji"], m["text"]) for m in store.load_json("phone.json", {}).get("players", {}).get("alpha", [])]

    def test_tap_comes_back_to_the_open_phone(self):
        st, head, _b = self.send({"emoji": "🤦", "text": "真抠门"})
        self.assertEqual(st, 303)
        self.assertIn("Location: /?player=alpha&tab=orders&phone=1\r\n", head + "\r\n")
        self.assertEqual(self.send({"text": "只有字"})[0], 303)
        self.assertEqual(self.msgs(), [("🤦", "真抠门"), ("", "只有字")])
        st, head, _b = self.send({"view": "history", "days": "7", "q": "示例", "emoji": "🎉", "page": "2"})
        self.assertIn("&view=history&days=7&q=%E7%A4%BA%E4%BE%8B&page=2&phone=1", head)
        st, head, _b = self.send({"tab": "//evil.example", "view": "x\r\ny", "emoji": "📈"})
        self.assertIn("Location: /?player=alpha&tab=holdings&phone=1", head)

    def test_empty_is_not_sent(self):
        st, head, _b = self.send({"text": "  "})
        self.assertEqual(st, 303)
        self.assertIn("phone=1", head)
        self.assertEqual(self.msgs(), [])

    def test_refused_without_token_origin_or_with_odd_fields(self):
        self.assertEqual(self.send({"emoji": "👍", "token": "guess"})[0], 403)
        self.assertEqual(self.send({"emoji": "👍"}, headers=["Origin: http://evil.example"])[0], 403)
        self.assertEqual(self.send({"emoji": "👍"}, host="evil.example")[0], 403)
        self.assertEqual(self.send({"emoji": "💩"})[0], 400)
        self.assertEqual(self.send({"emoji": "👍", "text": "字" * 41})[0], 400)
        self.assertEqual(self.send({"emoji": "👍", "player": "nobody"})[0], 400)
        self.assertEqual(self.msgs(), [])

    def test_get_with_phone_opens_it(self):
        st, _h, body = self.req(path="/?player=alpha&tab=orders&phone=1")
        self.assertEqual(st, 200)
        self.assertIn('<section class="ph"', body)
        self.assertNotIn('<section class="ph"', self.req(path="/?player=alpha&tab=orders&phone=0")[2].split('<template id="cal">')[0])


class TestOnlyFamilyMarksSeen(ServerCase):
    """本机看板没有 cookie：外站页面里一张图就能发出 GET。照样画，但不算家里人看过（浏览器自己带的 Sec-Fetch-Site 说了算）。"""

    def setUp(self):
        super().setUp()
        self.serve(on=False)

    def seen(self, path, site=None):
        """带着 Sec-Fetch-Site 打开一次，返回纸条看没看过；看完还原。"""
        st, _h, body = self.req(path=path, headers=["Sec-Fetch-Site: " + site] if site else [])
        self.assertEqual(st, 200)
        self.assertIn("周末一起看电影吧", panel(body))
        d = store.load_json("allowance.json", {})
        out = bool(d["notes"][0]["seen"])
        self.assertEqual(out, "<i></i></a>" not in body)                # 没算看过的，小点还亮着
        d["notes"][0]["seen"] = None
        store.save_json("allowance.json", d)
        return out

    def test_cross_site_does_not_mark(self):
        for path in ("/?phone=1", "/?player=alpha&tab=orders&phone=1", "/?view=notes"):
            for site in ("cross-site", "same-site", "Cross-Site", "odd"):
                self.assertFalse(self.seen(path, site), (path, site))
            for site in ("same-origin", "none", None):                # 站内点的、地址栏 / 书签、不带这个头的老浏览器
                self.assertTrue(self.seen(path, site), (path, site))

    def test_posters_too(self):
        store.save_json("posters.json", {"since": 0, "list": [{
            "kind": "out", "player": "alpha", "date": "2026-12-04", "code": A, "name": "示例甲", "pnl": 1.0, "buy": 1.0,
            "sell": 2.0, "days": 1, "time": "2026-12-04T15:01:00+08:00", "seen": None, "told": True}]})
        with mock.patch.object(phone, "record_posters", __name__="record_posters"):
            self.req(path="/?phone=1", headers=["Sec-Fetch-Site: cross-site"])
            self.assertIsNone(store.load_json("posters.json", {})["list"][0]["seen"])
            self.req(path="/?phone=1", headers=["Sec-Fetch-Site: same-origin"])
            self.assertTrue(store.load_json("posters.json", {})["list"][0]["seen"])

    def test_coming_back_from_the_hall_then_opening(self):
        """从大厅点「账户」回来是外站链接，到的是没带 phone 的页面；再点手机是站内的，照常算看过。"""
        st, _h, body = self.req(path="/?player=alpha&tab=holdings", headers=["Sec-Fetch-Site: cross-site"])
        href = re.search(r'class="ph-i" href="([^"]+)"', body).group(1).replace("&amp;", "&")
        self.assertTrue(self.seen(href, "same-origin"))

    def test_render_entry(self):
        import io
        args = ["--home", self.home, "--player", "alpha", "--phone"]
        for extra, want in ((["--not-seen"], False), ([], True)):
            out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
            self.assertEqual(render.main(args + extra, stdout=out), 0)
            self.assertIn("周末一起看电影吧", panel(out.buffer.getvalue().decode("utf-8")))
            self.assertEqual(bool(store.load_json("allowance.json", {})["notes"][0]["seen"]), want)


class TestPostShared(ShareCase):
    def test_needs_the_session_and_its_own_token(self):
        fields = {"player": "alpha", "tab": "holdings", "emoji": "👍"}
        post = lambda cookie, tok: self.req("POST", "/phone", cookie=cookie,                        # noqa: E731
                                            body=urlencode(dict(fields, token=tok)).encode())
        self.assertEqual(post(None, self.srv.token)[0], 403)
        cookie, _h = self.enter()
        st, _h, body = self.req(path="/?player=alpha&phone=1", cookie=cookie)
        self.assertEqual(st, 200)
        self.assertIn('<section class="ph"', body)
        self.assertEqual(post(cookie, self.srv.token)[0], 403)
        self.assertEqual(store.load_json("phone.json", {}), {})
        st, head, _b = post(cookie, self.csrf(body))
        self.assertEqual(st, 303)
        self.assertIn("phone=1", head)
        self.assertEqual(len(store.load_json("phone.json", {})["players"]["alpha"]), 1)
        st, _h, body = self.req(path="/?player=alpha&phone=1")
        self.assertEqual(st, 403)
        self.assertNothing(body)


class TestPhoneAndDoor(DoorCase):
    """对外看板配了大厅：小手机和页头「大厅」按钮在同一页上，各走各的表单，会话检查和续期是同一套。"""

    def send(self, token=None, **kw):
        f = {"player": "alpha", "tab": "orders", "emoji": "👍", "token": sharelink.csrf(self.sid) if token is None else token}
        return self.go("POST", "/phone", kw.pop("headers", ("Origin: https://board.example",)),
                       body=urlencode(f).encode(), **kw)

    def sent(self):
        return len(store.load_json("phone.json", {}).get("players", {}).get("alpha", []))

    def test_both_forms_on_the_open_page(self):
        st, head, body = self.go(path="/?player=alpha&tab=orders&phone=1")
        self.assertEqual(st, 200)
        door = re.search(r'<header>.*?</header>', body, re.S).group(0)
        self.assertEqual(door, re.search(r'<header>.*?</header>', self.go(path="/?player=alpha&tab=orders")[2], re.S).group(0))
        self.assertIn('action="/to_hall"', door)
        self.assertIn('action="/phone"', panel(body))
        self.assertEqual(on_screen(body).count('value="%s"' % sharelink.csrf(self.sid)), 2)
        self.assertIn("form-action 'self' ", head)
        st, head, _b = self.send()
        self.assertEqual((st, self.head(head, "Location")), (303, ["/?player=alpha&tab=orders&phone=1"]))
        self.assertEqual(self.sent(), 1)
        self.assertEqual(self.calls, [])                             # 递个表情不惊动大厅

    def test_session_checks(self):
        self.assertEqual(self.send(cookie=None)[0], 403)
        self.assertEqual(self.send(token="guess")[0], 403)
        self.assertEqual(self.send(headers=("Origin: https://evil.example",))[0], 403)
        got = []
        t = threading.Thread(target=lambda: got.append(self.send()))
        with board_server._WORK:                                     # 排着队的时候换了链接：不记
            t.start()
            time.sleep(0.3)
            sharelink.new_link()
        t.join()
        self.assertEqual(got[0][0], 403)
        self.assertEqual(self.send()[0], 403)
        self.assertEqual(self.go(path="/?player=alpha&phone=1")[0], 403)
        self.assertEqual(self.sent(), 0)

    def test_open_phone_slides_the_session(self):
        book = sharelink.snapshot()
        (key,) = book["sessions"]
        book["sessions"][key]["exp"] -= 2 * 86400                    # 两天前续的
        sharelink._save(book)
        st, head, _b = self.go(path="/?player=alpha&phone=1")
        self.assertEqual(st, 200)
        self.assertIn(self.sid, self.head(head, "Set-Cookie")[0])


# ── 做T海报 ──

class TestTPoster(PhoneCase):
    def test_one_after_the_close_with_tday_numbers(self):
        self.boards.minutes[A] = {"date": "2026-12-08", "points": minutes(45.0, 46.0)}
        self.t_day()
        self.run_cmd("宣言 买得认真，卖也要认真。")
        self.at("2026-12-08 14:59")
        self.run_cmd("position")
        self.assertEqual(posters(), [])                            # 盘中不出
        self.close()
        (p,) = posters()
        self.assertEqual((p["kind"], p["code"], p["date"], p["pnl"]), ("t", A, "2026-12-08", 97.43))
        self.assertIn("<i></i></a>", self.page())                  # 亮点
        h = panel(self.page(phone="1"))
        self.assertIn("示例甲", h)
        self.assertIn("12 月 8 日", h)
        self.assertIn('<strong class="up">+97.43</strong>', h)
        self.assertIn("「买得认真，卖也要认真。」", h)
        self.assertIn(">卖 45.68</text>", h)
        self.assertIn(">买 45.12</text>", h)
        self.assertIn("<path", h.split('class="pb"')[1])
        self.assertNotIn("<i></i></a>", self.page())
        self.run_cmd("position")
        sweep.sweep()
        phone.wait()
        self.assertEqual(len(posters()), 1)                         # 只出一次
        self.assertEqual(self.boards.calls.count(("minute", A)), 1)  # 分时只取一次

    def test_loss_is_green(self):
        self.t_day(sell=45.12, buy=45.68)
        self.close()
        (p,) = posters()
        self.assertLess(p["pnl"], 0)
        self.assertIn('<strong class="down">-126', panel(self.page(phone="1")))

    def test_many_fills_make_one_poster(self):
        self.boards.minutes[A] = {"date": "2026-12-08", "points": minutes(44.5, 46.0)}
        self.monday_800()
        for at, side, px in (("09:40", "sell", 45.8), ("10:20", "sell", 45.9), ("13:20", "buy", 45.2),
                             ("14:20", "buy", 45.1)):
            self.at("2026-12-08 " + at)
            self.px(A, px, 44.20)
            self.ok("%s %s 100" % (side, A))
        self.close()
        (p,) = posters()
        self.assertEqual(len(p["fills"]), 4)
        self.assertEqual(p["pnl"], [f for f in store.read_jsonl("allowance.jsonl") if f["kind"] == "t"][0]["pnl"])
        self.assertEqual(panel(self.page(phone="1")).count("<circle"), 4)

    def test_no_line_but_everything_else_when_the_source_fails(self):
        self.boards.fail = OSError("断了")
        self.t_day()
        self.close()
        h = panel(self.page(phone="1"))
        self.assertIn("+97.43", h)
        self.assertIn("45.68", h)
        self.assertIn("45.12", h)
        self.assertNotIn("<path", h.split('class="pb"')[1].split("pb-n")[0])
        self.boards.fail = None
        self.boards.minutes[A] = {"date": "2026-12-08", "points": minutes()}
        self.at("2026-12-08 16:00")
        self.run_cmd("position")
        phone.wait()
        self.assertEqual(self.boards.calls.count(("minute", A)), 1)  # 取一次就算数，不再去

    def test_line_of_another_day_does_not_count(self):
        self.boards.minutes[A] = {"date": "2026-12-07", "points": minutes()}
        self.t_day()
        self.close()
        self.assertFalse(posters()[0].get("line"))

    def test_settled_the_next_day_does_not_even_ask(self):
        self.boards.minutes[A] = {"date": "2026-12-08", "points": minutes()}
        self.t_day()
        self.close("2026-12-09 09:00")
        (p,) = posters()
        self.assertEqual((p["date"], p["pnl"]), ("2026-12-08", 97.43))
        self.assertFalse(p.get("line"))
        self.assertNotIn(("minute", A), self.boards.calls)

    def test_slow_source_holds_nobody_up(self):
        """取分时在锁外面的后台线程里：卡住的时候，机照样敲得动命令，钱包照样结。"""
        go = threading.Event()
        self.addCleanup(go.set)
        self.boards.hook = lambda what: go.wait(10) if what[0] == "minute" else None
        self.boards.minutes[A] = {"date": "2026-12-08", "points": minutes()}
        self.t_day()
        self.at("2026-12-08 15:01")
        t0 = time.monotonic()
        self.run_cmd("position")
        self.assertIn("9.74", self.run_cmd("钱包"))
        self.assertLess(time.monotonic() - t0, 2)
        self.assertFalse(posters()[0].get("line"))
        go.set()
        phone.wait()
        self.assertTrue(posters()[0]["line"])

    def test_feed_off_never_goes_out(self):
        config.configure(board_feed="off")
        config._rt["boards"] = None
        self.t_day()
        self.close()
        self.assertEqual(len(posters()), 1)
        self.assertEqual(self.boards.calls, [])

    def test_trades_before_the_upgrade_get_none(self):
        self.t_day()
        os.remove(os.path.join(self.home, "posters.json"))          # 老账本：没有这个文件
        self.close()
        self.close("2026-12-09 10:00")
        self.assertEqual(posters(), [])
        self.px(A, 46.0, 45.0)
        self.ok("sell %s 200" % A)
        self.at("2026-12-09 13:30")
        self.px(A, 45.5, 45.0)
        self.ok("buy %s 200" % A)
        self.close("2026-12-09 15:01")
        self.assertEqual([p["date"] for p in posters()], ["2026-12-09"])   # 升级以后的照出


class TestMarks(PhoneCase):
    """买卖点标字：不压线、不互相压、不出卡片。"""

    def boxes(self, svg):
        out = []
        for x, y, an, t in re.findall(r'<text x="([-\d.]+)" y="([-\d.]+)"[^>]*text-anchor="(\w+)">([^<]+)</text>', svg):
            out.append(ui.ph_text_box(float(x), float(y), an, t))
        return out

    def check(self, line, fills, code=A):
        svg = ui.ph_chart({"line": line, "fills": fills, "code": code})
        pts = [tuple(map(float, p.split())) for p in re.split("[ML]", re.search(r' d="([^"]+)"', svg).group(1)) if p.strip()]
        bs = self.boxes(svg)
        self.assertGreaterEqual(len(bs), len({f[0] for f in fills}), svg)      # 买、卖至少各有一个标字
        for l, t, r, b in bs:
            self.assertGreaterEqual(l, -4)
            self.assertLessEqual(r, ui.PH_W + 4)
            self.assertGreaterEqual(t, -8)
            self.assertLessEqual(b, ui.PH_H + 8)
            for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
                for k in range(11):
                    x, y = x0 + (x1 - x0) * k / 10, y0 + (y1 - y0) * k / 10
                    self.assertFalse(l < x < r and t < y < b, (svg, x, y))
        for i, a in enumerate(bs):
            for c in bs[i + 1:]:
                self.assertFalse(a[0] < c[2] and c[0] < a[2] and a[1] < c[3] and c[1] < a[3], svg)
        return svg

    def test_never_on_the_line_never_outside(self):
        import random
        rnd = random.Random(7)
        for n in range(120):
            px, line = 45.0, []
            for i in range(241):
                px += rnd.choice((-1, 1)) * rnd.random() * 0.12
                line.append(round(px, 2))
            at = [rnd.choice((0, 1, 2, 30, 120, 200, 238, 240, rnd.randrange(241))) for _ in range(2 + n % 4)]
            self.check(line, [["sell" if k % 2 else "buy", i, line[i]] for k, i in enumerate(at)])

    def test_flat_line_and_gaps(self):
        self.check([10.0] * 241, [["sell", 10, 10.0], ["buy", 11, 10.0]])
        self.check([10.0, None, None] + [10.1] * 238, [["sell", 0, 10.0], ["buy", 240, 10.1]])

    def test_etf_three_digits(self):
        self.assertIn("卖 1.234", self.check([1.23, 1.234] + [1.24] * 239, [["sell", 1, 1.234]], "512480"))

    def test_fill_off_the_line_moves_to_where_that_price_was(self):
        """开盘前排的单，下午才有人来撮合：成交价是开盘价，点画在开盘那儿，不飘在半空。"""
        line = [10.0] + [11.0] * 240
        svg = self.check(line, [["buy", 200, 10.0]])
        self.assertIn('<circle cx="0.0"', svg)


# ── 清仓海报 ──

class TestOutPoster(PhoneCase):
    def sell_out(self, px=45.0, day="2026-12-10"):
        self.monday_800()
        self.at("2026-12-08 10:00")
        self.px(A, 46.0, 44.20)
        self.ok("sell %s 200" % A)
        self.at(day + " 10:00")
        self.px(A, px, 46.0)
        self.ok("sell %s 600" % A)

    def test_win(self):
        self.sell_out()
        self.close("2026-12-10 15:01")
        (p,) = posters()
        # 买 800 × 44.20；卖 200 × 46 + 600 × 45 = 36200 → 均价 45.25；12-07 买、12-10 卖光：3 天
        self.assertEqual((p["kind"], round(p["buy"], 4), round(p["sell"], 4), p["days"]), ("out", 44.2, 45.25, 3))
        total = sum(f["pnl"] for f in store.read_jsonl("allowance.jsonl"))
        self.assertAlmostEqual(p["pnl"], total, places=2)           # 跟钱包、历史成交结的一样
        self.assertAlmostEqual(p["pnl"], self.cash() - 50000, places=1)
        h = panel(self.page(phone="1"))
        for w in ("买入均价", "44.20", "卖出均价", "45.25", "3 天", "落袋"):
            self.assertIn(w, h)
        self.assertNotIn("认赔", h)
        self.assertRegex(h, r'<strong class="up">')

    def test_loss(self):
        self.sell_out(px=42.0)
        self.close("2026-12-10 15:01")
        h = panel(self.page(phone="1"))
        self.assertIn("认赔", h)
        self.assertNotIn("落袋", h)
        self.assertRegex(h, r'<strong class="down">')

    def test_bought_back_before_the_close_is_not_out(self):
        self.sell_out()
        self.at("2026-12-10 14:00")
        self.ok("buy %s 100" % A)
        self.close("2026-12-10 15:01")
        self.assertEqual([p["kind"] for p in posters()], ["t"])      # 没清，只有对上的那 100 股算 T
        self.at("2026-12-11 10:00")
        self.ok("sell %s 100" % A)
        self.close("2026-12-11 15:01")
        (p,) = posters("out")
        self.assertEqual((p["date"], p["days"]), ("2026-12-11", 4))  # 没断过，从最早那天算

    def test_second_time_around_counts_from_the_second_buy(self):
        self.sell_out()
        self.close("2026-12-10 15:01")
        self.at("2026-12-11 10:00")
        self.px(A, 48.0, 45.0)
        self.ok("buy %s 100" % A)
        self.at("2026-12-14 10:00")
        self.px(A, 49.0, 48.0)
        self.ok("sell %s 100" % A)
        self.close("2026-12-14 15:01")
        p = posters("out")[-1]
        self.assertEqual((p["buy"], p["sell"], p["days"]), (48.0, 49.0, 3))
        self.assertEqual(len(posters("out")), 2)

    def test_t_and_out_on_the_same_day_make_two(self):
        self.t_day()
        self.px(B, 30.0)
        self.at("2026-12-08 14:10")
        self.ok("buy %s 200" % B)
        self.at("2026-12-09 10:00")
        self.ok("sell %s 200" % B)
        self.ok("sell %s 100" % A)
        self.ok("buy %s 100" % A)
        self.close("2026-12-09 15:01")
        self.assertEqual(sorted(p["kind"] for p in posters() if p["date"] == "2026-12-09"), ["out", "t"])

    def test_old_trades_before_the_upgrade(self):
        """升级前买的、升级后卖光：照出，均价把老成交算进去；升级前就卖光的不补。"""
        self.monday_800()
        rows = store.read_jsonl(engine.TRADES)
        os.remove(os.path.join(self.home, engine.TRADES))
        for r in rows:
            r.pop("fee_raw")
            store.append_jsonl(engine.TRADES, r)
        os.remove(os.path.join(self.home, "posters.json"))
        self.at("2026-12-08 10:00")
        self.px(A, 45.0, 44.2)
        self.run_cmd("position")
        self.ok("sell %s 800" % A)
        self.close()
        (p,) = posters()
        self.assertEqual((p["kind"], p["buy"], p["sell"], p["days"]), ("out", 44.2, 45.0, 1))

    def test_incomplete_history_makes_no_poster(self):
        self.monday_800()
        os.remove(os.path.join(self.home, engine.TRADES))
        self.at("2026-12-08 10:00")
        self.ok("sell %s 800" % A)
        self.close()
        self.assertEqual(posters(), [])                              # 买入那行找不到，均价说不准，不出

    def test_machine_is_told_once_and_can_add_a_line(self):
        self.sell_out()
        self.at("2026-12-10 15:01")
        out = self.run_cmd("position")
        self.assertIn("海报 ", out)
        self.assertIn("示例甲", out)
        self.assertNotIn("当时在想什么", self.run_cmd("orders"))
        self.assertNotIn("pb-q", panel(self.page(phone="1")))         # 没补就不占那一行
        self.assertIn("30", self.run_cmd("海报 " + "字" * 31))
        self.assertNotIn("words", posters()[0])
        self.assertIn("手痒卖早了", self.run_cmd("海报 手痒卖早了"))
        self.assertIn("「手痒卖早了」", panel(self.page(phone="1")))
        self.run_cmd("海报 <b>落袋为安</b>")                           # 随时能改
        self.assertIn("「&lt;b&gt;落袋为安&lt;/b&gt;」", panel(self.page(phone="1")))

    def test_line_for_a_named_stock_and_refusals(self):
        self.open()
        self.assertIn("还没有清仓", self.run_cmd("海报 想说的"))
        self.tearDown()
        self.setUp()
        self.sell_out()
        self.close("2026-12-10 15:01")
        self.px(B, 30.0)
        self.at("2026-12-11 10:00")
        self.ok("buy %s 200" % B)
        self.at("2026-12-14 10:00")
        self.ok("sell %s 200" % B)
        self.close("2026-12-14 15:01")
        self.run_cmd("海报 最近这张")
        self.run_cmd("海报 %s 早先那张" % A)
        self.assertEqual({p["code"]: p.get("words") for p in posters("out")}, {A: "早先那张", B: "最近这张"})
        self.assertIn("机自己", human("海报 替你写"))
        self.assertEqual({p["code"]: p.get("words") for p in posters("out")}, {A: "早先那张", B: "最近这张"})


class TestManyTrades(PhoneCase):
    """成交攒多了也不拖：一遍过完，没有新收盘的成交就整个跳过（这一步占着数据目录的锁）。"""

    def rows(self, n, codes):
        """每四笔一轮：三天里买三次各 100 股、最后一次卖光 300 股。"""
        out, d0 = [], date(2020, 1, 1)
        for i in range(n):
            sell = i % 4 == 3
            t = {"ts": 1577836800 + i * 86400, "date": (d0 + timedelta(days=i // 2)).isoformat(), "player": "alpha",
                 "code": codes[i // 4 % len(codes)], "side": "sell" if sell else "buy", "shares": 300 if sell else 100,
                 "price": 10.0, "fee": 5.0, "fee_raw": 5.0}
            t["amount"] = t["shares"] * t["price"]
            if sell:
                t.update(tid="t%d" % i, cost=3015.0, pnl=-20.0)
            out.append(t)
        return out

    def test_linear(self):
        for codes in ([A], [A, B]):
            rows = self.rows(5000, codes)
            t0 = time.perf_counter()
            want = phone._want(rows, 0)
            self.assertLess(time.perf_counter() - t0, 0.4)               # 实测四十毫秒上下；按平方涨的写法要一两秒
            self.assertEqual(sum(1 for k in want if k[3] == "out"), 1250)

    def test_nothing_new_is_skipped(self):
        self.t_day()
        self.close()
        before = store.load_json("posters.json", {})
        with mock.patch.object(phone, "_want", side_effect=AssertionError("不该再算")):
            phone.record_posters({"alpha": self.acct()})
            self.at("2026-12-09 10:00")
            phone.record_posters({"alpha": self.acct()})
            with mock.patch.object(phone, "record_posters", __name__="record_posters"):
                self.ok("buy %s 100" % A)
            phone.record_posters({"alpha": self.acct()})                 # 今天的还没收盘，不算新的
        self.assertEqual(store.load_json("posters.json", {}), before)
        self.at("2026-12-10 10:00")
        self.ok("sell %s 100" % A)
        self.ok("buy %s 100" % A)
        self.close("2026-12-10 15:01")
        self.assertEqual([p["date"] for p in posters()], ["2026-12-08", "2026-12-10"])


class TestMinuteFeed(PhoneCase):
    def test_tencent_minute_line(self):
        from ashare_sim.feeds import tencent_boards as tb
        from .test_tencent_boards import FakeResp
        body = {"code": 0, "data": {"sh" + A: {"data": {"date": "20261208", "data": [
            "0930 44.64 565 2522160.00", "0931 44.08 7888 34926221.91", "坏的", "1500 45.00 1 1", "1530 44.95 1 1"]}}}}
        asked = []

        def fake(url, timeout):
            asked.append(url)
            return FakeResp(json.dumps(body).encode())
        with mock.patch.object(tb, "_open", fake):
            got = tb.TencentBoards().minute_line(A)
        self.assertEqual(got, {"date": "2026-12-08", "points": [("0930", 44.64), ("0931", 44.08), ("1500", 45.0),
                                                               ("1530", 44.95)]})
        self.assertTrue(asked[0].startswith("https://web.ifzq.gtimg.cn/"))
        self.assertIn("sh" + A, asked[0])
        with self.assertRaises(ValueError):
            tb.TencentBoards().minute_line("sh" + A + "&x=1")


if __name__ == "__main__":
    import unittest
    unittest.main()
