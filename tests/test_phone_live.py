# -*- coding: utf-8 -*-
"""小手机不刷新整页：静态脚本 board.js、只读的 /phone.json、POST /phone 的 JSON 回包。
脚本的真行为（滑上来、Esc、返回键、连点、发失败、自己冒出来、没脚本的老路）在 tests/e2e_board.py 里用浏览器走。"""
import io
import json
import os
import re
import time
from unittest import mock
from urllib.parse import quote, urlencode

from ashare_sim import allowance, config, engine, pages, phone, quotes, render, sharelink, store, ui
from .test_hall_ticket import DoorCase
from .test_phone import PhoneCase, human, panel
from .test_share import A, NOTE, ServerCase, ShareCase

import board_server

JSON = "Accept: application/json"
CSP = ("default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; script-src 'self'; connect-src 'self'; "
       "form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
STRICT = CSP.replace("script-src 'self'; connect-src 'self'; ", "").replace("img-src 'self'", "img-src 'none'")   # 页面以外的回应


def csp(head):
    return re.findall(r"(?mi)^Content-Security-Policy: (.*?)\r?$", head)


def script(body):
    return re.search(r'<script src="([^"]+)" data-refresh="(\d+)" defer></script>', body)


class Live(ServerCase):
    def setUp(self):
        super().setUp()
        self.serve(on=False)

    def get(self, query="player=alpha&tab=orders", headers=(), **kw):
        st, head, body = self.req(path="/phone.json?" + query, headers=headers, **kw)
        return st, head, json.loads(body)

    def post(self, fields=(), headers=(JSON,), **kw):
        f = dict({"player": "alpha", "tab": "orders", "token": self.srv.token}, **dict(fields))
        return self.req("POST", "/phone", body=urlencode(f).encode(), headers=headers, **kw)

    def seen(self):
        return bool(allowance.notes("alpha")[0]["seen"])

    def msgs(self):
        return [(m["emoji"], m["text"]) for m in store.load_json("phone.json", {}).get("players", {}).get("alpha", [])]


class TestScript(Live):
    def test_one_static_script_with_a_fingerprint(self):
        st, head, body = self.req()
        self.assertEqual((st, csp(head)), (200, [CSP]))
        self.assertEqual(body.count("<script"), 1)
        m = script(body)
        self.assertEqual(m.group(1), "/board.js?v=" + ui.SCRIPT_V)
        st, head, js = self.req(path=m.group(1))
        self.assertEqual(st, 200)
        self.assertIn("Content-Type: text/javascript; charset=utf-8", head)
        self.assertIn("X-Content-Type-Options: nosniff", head)
        self.assertEqual(re.findall(r"Cache-Control: (.*?)\r?\n", head + "\n"), ["private, max-age=31536000, immutable"])
        self.assertEqual(js.encode(), ui.SCRIPT)
        for old in ("/board.js", "/board.js?v=old"):                # 指纹对不上的不许存着
            self.assertIn("Cache-Control: no-store", self.req(path=old)[1])
        for bad in ("innerHTML", "outerHTML = ", "insertAdjacentHTML", "document.write", "eval(", "new Function",
                    'createElement("script', "javascript:"):
            self.assertNotIn(bad, js)
        self.assertIn("DOMParser", js)

    def test_csp_only_on_the_page(self):
        for path in ("/nope", "/phone.json?player=alpha", "/board.js"):
            self.assertEqual(csp(self.req(path=path)[1]), [STRICT], path)
        self.assertEqual(self.req(path="/board.js", host="evil.example")[0], 403)

    def test_refresh_moves_into_noscript(self):
        """每分钟自刷：有脚本时归脚本管（手机开着也不冲掉字），没脚本照旧是那一行 meta。"""
        for tab in ("holdings", "orders"):
            body = self.req(path="/?player=alpha&tab=" + tab)[2]
            self.assertIn('<noscript><meta http-equiv="refresh" content="60; url=/?player=alpha&amp;tab=%s"></noscript>'
                          % tab, body)
            self.assertEqual(body.count("http-equiv"), 1)
            self.assertEqual(script(body).group(2), "60")
        body = self.req(path="/?player=alpha&phone=1")[2]
        self.assertNotIn("http-equiv", body)
        self.assertEqual(script(body).group(2), "60")
        self.at("2026-12-07 20:00")                                  # 收盘以后本来就不刷
        body = self.req()[2]
        self.assertNotIn("http-equiv", body)
        self.assertEqual(script(body).group(2), "0")

    def test_no_script_in_the_old_way(self):
        """没有脚本：图标、×、遮罩还是链接，表情和发还是表单。"""
        body = self.req(path="/?player=alpha&tab=orders")[2]
        self.assertIn('<a class="ph-i" href="/?player=alpha&amp;tab=orders&amp;phone=1"', body)
        self.assertNotIn('<section class="ph"', body.split('<template id="cal">')[0])      # 关着那台在 <template> 里
        body = self.req(path="/?player=alpha&tab=orders&phone=1")[2]
        self.assertIn('<a class="ph-bg" href="/?player=alpha&amp;tab=orders"', body)
        self.assertIn('<a class="ph-x" href="/?player=alpha&amp;tab=orders"', body)
        self.assertIn('<form method="post" action="/phone" class="ph-f">', body)
        st, head, _b = self.post({"emoji": "👍"}, headers=())
        self.assertEqual(st, 303)
        self.assertIn("Location: /?player=alpha&tab=orders&phone=1", head)


class TestPoll(Live):
    def test_same_fragment_as_the_page(self):
        st, head, d = self.get()
        self.assertEqual(st, 200)
        self.assertIn("Content-Type: application/json; charset=utf-8", head)
        self.assertIn("Cache-Control: no-store", head)
        self.assertTrue(d["new"])
        self.assertIn(NOTE, d["html"])
        self.assertFalse(self.seen())                                # 取来看不算看过
        body = self.req(path="/?player=alpha&tab=orders&phone=1", headers=["Sec-Fetch-Site: cross-site"])[2]
        self.assertIn(d["html"], body)                               # 跟整页里那一段一个字不差（主屏、日历也在）

    def test_unchanged_is_one_line(self):
        _st, _h, d = self.get()
        with mock.patch.object(phone, "view", side_effect=AssertionError("没变就不该再读")):
            _st, _h, again = self.get("player=alpha&tab=orders&v=" + d["v"])
        self.assertEqual(again, {"v": d["v"], "same": True})
        self.run_cmd("纸条 第二张")
        _st, _h, d2 = self.get("player=alpha&tab=orders&v=" + d["v"])
        self.assertNotEqual(d2["v"], d["v"])
        self.assertIn("第二张", d2["html"])

    def test_cheap(self):
        """不撮合、不取行情、不画整页、不写盘，也不排渲染那把锁。"""
        boom = AssertionError("轮询不该走到这里")
        before = {f: os.stat(os.path.join(self.home, f)).st_mtime_ns for f in os.listdir(self.home) if f != ".lock"}
        with mock.patch.object(quotes, "get", side_effect=boom), mock.patch.object(quotes, "indices", side_effect=boom), \
                mock.patch.object(engine, "settle_pending", side_effect=boom), mock.patch.object(pages, "refresh", side_effect=boom), \
                mock.patch.object(pages, "gather", side_effect=boom), mock.patch.object(ui, "render", side_effect=boom), \
                board_server._WORK:
            self.assertEqual(self.get()[0], 200)
        after = {f: os.stat(os.path.join(self.home, f)).st_mtime_ns for f in os.listdir(self.home) if f != ".lock"}
        self.assertEqual(before, after)

    def test_keeps_the_page_it_is_on(self):
        _st, _h, d = self.get("player=alpha&tab=orders&view=history&days=7&q=" + quote("示例") + "&phone=1")
        self.assertIn('<a class="ph-x" href="/?player=alpha&amp;tab=orders&amp;view=history&amp;days=7&amp;q=', d["html"])
        self.assertIn('<input type="hidden" name="view" value="history">', d["html"])
        self.assertIn('<input type="hidden" name="tab" value="profile">', self.get("player=alpha&view=profile")[2]["html"])

    def test_who_may_ask(self):
        for site in ("cross-site", "same-site", "odd"):
            st, _h, d = self.get(headers=["Sec-Fetch-Site: " + site])
            self.assertEqual((st, sorted(d)), (403, ["why"]), site)
        for site in ("same-origin", "none"):
            self.assertEqual(self.get(headers=["Sec-Fetch-Site: " + site])[0], 200)
        self.assertEqual(self.req(path="/phone.json?player=alpha", host="evil.example")[0], 403)
        self.assertEqual(self.get("player=nobody")[0], 404)
        self.assertEqual(self.get("")[0], 404)

    def test_broken_file_does_not_crash(self):
        with open(os.path.join(self.home, "allowance.json"), "w", encoding="utf-8") as f:
            f.write("{坏了")
        with mock.patch("sys.stderr", io.StringIO()):
            st, _h, d = self.get()
        self.assertEqual((st, sorted(d)), (500, ["why"]))

    def test_polling_is_not_logged(self):
        self.serve(on=False, verbose=True)
        err = io.StringIO()
        with mock.patch("sys.stderr", err):
            self.get()
            self.get("player=nobody")
        self.assertEqual(err.getvalue().count("\n"), 1)


class TestBrokenRequestLine(Live):
    def test_still_answered_and_one_log_line(self):
        """请求行就坏了的（乱字节、地址超长）还没有 path：照常回 400 / 414，日志一行，不刷 traceback。两种模式都一样。"""
        for mode in (False, True):
            self.serve(verbose=True, **({} if mode else {"on": False}))
            for junk, want in ((b"GARBAGE\r\n\r\n", b"400"), (b"\x16\x03\x01\x02\x00\xff\xfe\r\n\r\n", b"400"),
                               (b"GET / HTTP/9.x\r\n\r\n", b"400"), (b"GET /" + b"a" * 70000 + b" HTTP/1.1\r\n\r\n", b"414")):
                err = io.StringIO()
                with mock.patch("sys.stderr", err):
                    got = self.raw(junk)
                    self.stop_threads()
                self.assertIn(board_server.SHARE_DENY if mode else "Error code: " + want.decode(), got.decode("utf-8"), junk[:20])
                self.assertNotIn("Traceback", err.getvalue())
                self.assertEqual(len([x for x in err.getvalue().splitlines() if '" ' + want.decode() in x]), 1, err.getvalue())

    def stop_threads(self):
        """等这条连接的线程收完工（日志、出错都在那头写）。"""
        end = time.time() + 2
        while time.time() < end and self.srv.slots._value < board_server.SHARE_CONNS:
            time.sleep(0.01)


class TestPostJson(Live):
    def test_send(self):
        st, head, body = self.post({"emoji": "🤦", "text": "真抠门"})
        d = json.loads(body)
        self.assertEqual(st, 200)
        self.assertIn('<div class="ph-me"><span>🤦</span><p>真抠门</p></div>', d["html"])
        self.assertFalse(d["new"])
        self.assertTrue(self.seen())                                 # 发完还开着手机：跟老路一样算看过
        self.assertEqual(self.msgs(), [("🤦", "真抠门")])
        self.assertEqual(self.get("player=alpha&v=" + d["v"])[2], {"v": d["v"], "same": True})

    def test_server_says_why(self):
        for f, st, word in (({"text": "字" * 41}, 400, "40 个字以内"), ({"emoji": "💩"}, 400, "提交的内容不对"),
                            ({"emoji": "👍", "token": "guess"}, 403, "页面过期了")):
            got, _h, body = self.post(f)
            self.assertEqual(got, st, f)
            self.assertIn(word, json.loads(body)["why"])
        for i in range(phone.PER_MIN):
            self.assertEqual(self.post({"text": str(i)})[0], 200)
        st, _h, body = self.post({"text": "再来"})
        self.assertEqual((st, json.loads(body)), (400, {"why": "发得太密了，过一会儿再点。"}))
        self.assertEqual(len(self.msgs()), phone.PER_MIN)

    def test_sent_but_the_timeline_did_not_come_back(self):
        """已经发出去了，只是回包那一段没画出来：不能说成没发（字会放回框里，再点就是两条）。"""
        with mock.patch.object(pages, "phone_part", side_effect=OSError("boom")), mock.patch("sys.stderr", io.StringIO()):
            st, _h, body = self.post({"emoji": "👍"})
            self.assertEqual((st, json.loads(body)), (200, {"v": "-", "same": True}))
            self.assertEqual(self.post()[0], 500)
        self.assertEqual(self.msgs(), [("👍", "")])

    def test_empty_means_looked_at(self):
        """什么都没写的 = 家里人看到了：只在本站的、带令牌的 POST 上算，不发东西、不取行情。"""
        self.assertEqual(self.post(headers=(JSON, "Origin: http://evil.example"))[0], 403)
        self.assertEqual(self.post({"token": "x"})[0], 403)
        self.assertEqual(self.post(headers=(JSON, "Sec-Fetch-Site: cross-site"))[0], 200)
        self.assertFalse(self.seen())
        with mock.patch.object(quotes, "get", side_effect=AssertionError("不该取行情")), \
                mock.patch.object(engine, "settle_pending", side_effect=AssertionError("不该撮合")):
            st, _h, body = self.post(headers=(JSON, "Sec-Fetch-Site: same-origin"))
        self.assertEqual(st, 200)
        self.assertFalse(json.loads(body)["new"])
        self.assertTrue(self.seen())
        self.assertEqual(self.msgs(), [])


class TestEscape(PhoneCase):
    def test_everything_people_write_is_text(self):
        self.t_day()
        nasty = '"><img src=x onerror=alert(1)><script>alert(1)</script>'
        self.run_cmd("纸条 " + nasty)
        human("手机 👍 <b>家里人</b>'\"")
        self.run_cmd("宣言 <i>宣言</i>")
        accounts = store.load_json(engine.ACCOUNTS, {})
        accounts["alpha"].setdefault("profile", {})["name"] = "<u>机名"
        store.save_json(engine.ACCOUNTS, accounts)
        store.save_json("posters.json", {"since": 0, "list": [{
            "kind": "out", "player": "alpha", "date": "2026-12-04", "code": "605999", "name": "<s>票名", "pnl": 1.0,
            "buy": 1.0, "sell": 2.0, "days": 1, "time": "2026-12-04T15:01:00+08:00", "seen": None, "told": True,
            "words": "<em>补一句"}]})
        st, d = pages.phone_part("alpha", 'tok"><x', "orders")
        self.assertEqual(st, 200)
        for s in ("<img", "<script", "<b>家里人", "<i>宣言", "<u>", "<s>", "<em>", "<x"):
            self.assertNotIn(s, d["html"])
        for s in ("&lt;img src=x", "&lt;b&gt;家里人", "&lt;s&gt;票名", "&lt;em&gt;补一句", "tok&quot;&gt;"):
            self.assertIn(s, d["html"])

    def test_render_entry(self):
        self.open()
        self.run_cmd("纸条 周末一起看电影吧")
        for extra, want in ((["--not-seen"], False), ([], True)):
            out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
            code = render.main(["--home", self.home, "--player", "alpha", "--tab", "orders", "--base", "/t/", "--csrf", "c1",
                                "--phone-json"] + extra, stdout=out)
            d = json.loads(out.buffer.getvalue().decode("utf-8"))
            self.assertEqual((code, sorted(d)), (0, ["html", "new", "v"]))
            self.assertIn('action="/t/phone"', d["html"])
            self.assertIn('value="c1"', d["html"])
            self.assertEqual(d["new"], not want)
            self.assertEqual(bool(allowance.notes("alpha")[0]["seen"]), want)
        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        self.assertEqual(render.main(["--home", self.home, "--player", "nobody", "--phone-json"], stdout=out), 4)


class TestShared(ShareCase):
    def test_no_session_no_nothing(self):
        for path in ("/phone.json?player=alpha", "/board.js?v=" + ui.SCRIPT_V):
            st, head, body = self.req(path=path)
            self.assertEqual((st, csp(head)), (403, [STRICT]))
            self.assertNothing(body)
        st, _h, _b = self.req("POST", "/phone", body=b"player=alpha&emoji=x", headers=[JSON])
        self.assertEqual(st, 403)

    def test_session_gets_its_own_token(self):
        cookie, _h = self.enter()
        st, _h, body = self.req(path="/phone.json?player=alpha", cookie=cookie)
        self.assertEqual(st, 200)
        sid = cookie.split("=", 1)[1]
        self.assertIn('name="token" value="%s"' % sharelink.csrf(sid), json.loads(body)["html"])
        sharelink.new_link()
        self.assertEqual(self.req(path="/phone.json?player=alpha", cookie=cookie)[0], 403)

    def test_link_changed_halfway(self):
        cookie, _h = self.enter()
        real = pages.phone_part

        def slow(*a, **kw):
            out = real(*a, **kw)
            sharelink.new_link()
            return out
        with mock.patch.object(pages, "phone_part", slow):
            st, _h, body = self.req(path="/phone.json?player=alpha", cookie=cookie)
        self.assertEqual(st, 403)
        self.assertNothing(body)

    def test_broken_file_does_not_show_the_path(self):
        cookie, _h = self.enter()
        with open(os.path.join(self.home, "allowance.json"), "w", encoding="utf-8") as f:
            f.write("{坏了")
        with mock.patch("sys.stderr", io.StringIO()):
            st, _h, body = self.req(path="/phone.json?player=alpha", cookie=cookie)
        self.assertEqual(st, 500)
        self.assertNotIn(os.path.basename(self.home), body)


class TestNotInUse(DoorCase):
    def test_polling_does_not_slide_the_session(self):
        book = sharelink.snapshot()
        (key,) = book["sessions"]
        book["sessions"][key]["exp"] -= 2 * 86400
        sharelink._save(book)
        before = sharelink.snapshot()
        f = urlencode({"player": "alpha", "token": sharelink.csrf(self.sid)}).encode()
        for st, head, _b in (self.go(path="/phone.json?player=alpha"), self.go(path="/board.js?v=" + ui.SCRIPT_V),
                             self.go("POST", "/phone", (JSON, "Origin: https://board.example"), body=f)):
            self.assertEqual((st, self.head(head, "Set-Cookie")), (200, []))
        self.assertEqual(sharelink.snapshot(), before)
        st, head, _b = self.go()                                     # 打开页面照旧续
        self.assertIn(self.sid, self.head(head, "Set-Cookie")[0])

    def test_csp_keeps_the_hall(self):
        _st, head, _b = self.go()
        self.assertIn("script-src 'self'; connect-src 'self'; form-action 'self' https://", csp(head)[0])
