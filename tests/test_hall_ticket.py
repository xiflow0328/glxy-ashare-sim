# -*- coding: utf-8 -*-
"""从对外看板点「大厅」：看板拿上榜钥匙替有会话的人向大厅要一张一次性的短时条子，带着它跳过去（docs/hall-protocol.md 第 8 节）；
看板会话用着就往后顺延 30 天。大厅是假的（hall._post 换掉，或者 127.0.0.1 上一个临时端口）。"""
import contextlib
import io
import json
import os
import re
import socket
import ssl
import threading
import time
from unittest import mock
from urllib.parse import parse_qs, urlencode, urlsplit

from ashare_sim import config, hall, sharelink, ui
from . import test_hall, test_share, test_switch

import board_server

URL = "https://hall.example.org"
KEY = "hk_test_0123456789abcdef"
KEY2 = "hk_beta_0123456789abcdef"
TICKET = "Tick3t" + "x" * 37
HTTPS = ["X-Forwarded-Proto: https"]
DAY = 86400


class DoorCase(test_share.ServerCase):
    share = {"trust_proxy": True, "hosts": ["board.example"]}

    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for k in (config.ENV_LOCKED, config.ENV_HIDE, hall.ENV_URL):
            os.environ.pop(k, None)
        self.calls = []
        self.reply = (200, json.dumps({"ok": True, "ticket": TICKET, "ttl": 60}).encode())
        p = mock.patch.object(hall, "_post", self.hall)
        p.start()
        self.addCleanup(p.stop)
        self.cfg(hall_url=URL, hall_key=KEY)
        self.tok = sharelink.new_link()
        self.sid = sharelink.new_session(self.tok)
        self.cookie = "%s=%s" % (board_server.COOKIE_TLS, self.sid)
        self.serve()

    def hall(self, url, body, headers, timeout):
        self.calls.append({"url": url, "body": json.loads(body.decode("utf-8")), "headers": dict(headers), "timeout": timeout})
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply() if callable(self.reply) else self.reply

    def cfg(self, **kw):
        with open(os.path.join(self.home, "config.json"), "w", encoding="utf-8") as f:
            json.dump(kw, f)

    def go(self, method="GET", path="/", headers=(), cookie=True, **kw):
        cookie = self.cookie if cookie is True else cookie
        return self.req(method, path, host="board.example", headers=HTTPS + list(headers), cookie=cookie, **kw)

    def click(self, player="alpha", token=None, headers=("Origin: https://board.example",), **kw):
        f = {"player": player, "token": sharelink.csrf(self.sid) if token is None else token}
        return self.go("POST", "/to_hall", headers, body=urlencode(f).encode(), **kw)

    @staticmethod
    def head(head, name):
        return re.findall(r"(?mi)^%s: (.*?)\r?$" % name, head)

    def where(self, head):
        u = urlsplit(self.head(head, "Location")[0])
        return "%s://%s%s" % (u.scheme, u.netloc, u.path), parse_qs(u.query)


class TestDoor(DoorCase):
    def test_button_only_where_it_can_work(self):
        st, head, body = self.go(path="/?player=beta&tab=orders")
        self.assertEqual(st, 200)
        m = re.search(r'<span class="sw"><a class="on" href="[^"]+">账户</a><form method="post" action="/to_hall">'
                      r'<input type="hidden" name="player" value="beta"><input type="hidden" name="token" value="([^"]+)">'
                      r'<button type="submit">大厅</button></form></span>', body)
        self.assertTrue(m, body[body.index("<header>"):body.index("</header>")])
        self.assertEqual(m.group(1), sharelink.csrf(self.sid))
        self.assertIn(ui.SWITCH_FORM_CSS, body)
        # 表单跳到大厅：CSP 的 form-action 只多这一个站，别的不放宽
        self.assertEqual(self.head(head, "Content-Security-Policy"),
                         ["default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; script-src 'self'; connect-src 'self'; "
                          "form-action 'self' " + URL +
                          "; frame-ancestors 'none'; base-uri 'none'"])
        self.assertEqual(self.calls, [])                                   # 光看页面不出门
        for bad in (KEY, self.tok, self.sid, TICKET):
            self.assertNotIn(bad, body)
        self.cfg(hall_url=URL, hall_key={"alpha": KEY})                    # 只有一台机有钥匙：另一台照旧是链接
        self.assertIn('action="/to_hall"', self.go(path="/?player=alpha")[2])
        self.assertNotIn('action="/to_hall"', self.go(path="/?player=beta")[2])
        self.cfg(hall_url=URL)
        st, head, body = self.go()
        self.assertEqual(test_switch.links(body)[1][1], URL + "/hall/?from=https%3A%2F%2Fboard.example")
        self.assertNotIn(ui.SWITCH_FORM_CSS, body)
        self.assertIn("form-action 'self'; ", self.head(head, "Content-Security-Policy")[0])
        self.cfg(hall_url=URL, hall_key=KEY)                               # 本机模式照旧是链接，也没有这条路
        self.serve(on=False)
        st, head, body = self.req()
        self.assertEqual(test_switch.links(body)[1][1], URL + "/hall/")
        self.assertNotIn("to_hall", body)
        st, _h, _b = self.req("POST", "/to_hall", body=urlencode({"player": "alpha", "token": self.srv.token}).encode())
        self.assertEqual(st, 404)
        self.assertEqual(self.calls, [])

    def test_click_brings_a_ticket(self):
        self.cfg(hall_url=URL + "/", hall_key={"alpha": KEY, "beta": KEY2})
        for player, key in (("alpha", KEY), ("beta", KEY2)):
            del self.calls[:]
            st, head, body = self.click(player)
            self.assertEqual((st, body), (303, ""))
            self.assertEqual(self.where(head), (URL + "/hall/", {"from": ["https://board.example"], "ticket": [TICKET]}))
            self.assertEqual(self.head(head, "Referrer-Policy"), ["no-referrer"])
            self.assertEqual(self.head(head, "Cache-Control"), ["no-store"])
            self.assertNotIn("Set-Cookie", head)
            c, = self.calls
            self.assertEqual(c["url"], URL + "/hall/ticket")
            self.assertEqual(c["headers"]["Authorization"], "Bearer " + key)
            self.assertLessEqual(c["timeout"], 3)
            self.assertEqual(set(c["body"]), {"board", "link"})
            self.assertEqual(c["body"]["board"], "https://board.example")
            for bad in (key, self.tok, self.sid, sharelink._hash(self.tok), sharelink._hash(self.sid)):
                self.assertNotIn(bad, head)
                self.assertNotIn(bad, json.dumps(c["body"]))
        old = self.calls[0]["body"]["link"]                                # 看板换了链接，记号跟着变（大厅靠它请走老链接进来的人）
        self.assertRegex(old, r"^[0-9a-f]{32}$")
        self.tok = sharelink.new_link()
        self.sid = sharelink.new_session(self.tok)
        self.cookie = "%s=%s" % (board_server.COOKIE_TLS, self.sid)
        self.click()
        self.assertNotEqual(self.calls[-1]["body"]["link"], old)

    def test_lan_http_board_works_too(self):
        self.serve(trust_proxy=False)
        st, head, _b = self.req("POST", "/to_hall", cookie="%s=%s" % (board_server.COOKIE, self.sid),
                                body=urlencode({"player": "alpha", "token": sharelink.csrf(self.sid)}).encode())
        self.assertEqual(st, 303)
        self.assertEqual(self.where(head), (URL + "/hall/", {"ticket": [TICKET]}))
        self.assertEqual(self.calls[0]["body"]["board"], "http://127.0.0.1:%d" % self.port)

    def test_nobody_else_can_ask(self):
        for kw in ({"cookie": None}, {"cookie": board_server.COOKIE_TLS + "=" + "x" * 43}, {"token": ""}, {"token": "x" * 43},
                   {"token": sharelink.csrf("另一个会话")}, {"headers": ["Origin: https://evil.example"]}, {"headers": ["Origin: null"]}):
            st, head, body = self.click(**kw)
            self.assertEqual(st, 403, kw)
            self.assertNotIn("Location", head)
            self.assertNothing(body)
        for m in ("GET", "HEAD"):                                           # 链接、图片、预取都点不动它
            self.assertEqual(self.go(m, "/to_hall?player=alpha&token=" + sharelink.csrf(self.sid))[0], 404)
        self.assertEqual(self.calls, [])

        def swapped():                                                     # 去要的路上换了家里人链接：不给
            sharelink.new_link()
            return 200, json.dumps({"ok": True, "ticket": TICKET}).encode()
        self.reply = swapped
        st, head, _b = self.click()
        self.assertEqual(st, 403)
        self.assertNotIn(TICKET, head)

    def test_hall_down_or_old_still_gets_there(self):
        """要不到条子：照旧带着 ?from= 跳到大厅正门，不报错。"""
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            for reply in (OSError("down " + KEY), socket.timeout(), (404, "<!DOCTYPE html>没有这一页".encode()), (405, b""),
                          (401, b'{"ok":false,"error":"x"}'), (429, b"{}"), (503, b"oops"), (200, b"not json"), (200, b"[]"),
                          (200, b'{"ok":true}'), (200, b'{"ok":true,"ticket":5}'), (200, b'{"ok":true,"ticket":"a&b=c"}'),
                          (200, b'{"ok":false,"ticket":"' + TICKET.encode() + b'"}'),
                          (200, b'{"ok":true,"ticket":"' + TICKET.encode() + b'\\r\\nX: y"}'),
                          (200, b" " * (hall.REPLY_MAX + 1))):
                self.reply = reply
                st, head, _b = self.click()
                self.assertEqual(st, 303, reply)
                self.assertEqual(self.where(head), (URL + "/hall/", {"from": ["https://board.example"]}), reply)
            self.cfg(hall_url=URL)                                          # 没配钥匙（页面还是老的）
            n = len(self.calls)
            self.assertEqual(self.where(self.click()[1])[1], {"from": ["https://board.example"]})
            self.assertEqual(len(self.calls), n)
        self.assertNotIn(KEY, err.getvalue())
        self.cfg()                                                         # 大厅地址也没了
        self.assertEqual(self.click()[0], 404)

    def test_slow_hall_holds_nobody_up(self):
        """大厅半天不回：有总时限；等它的时候不占渲染锁，别人照样看得到看板。"""
        gate = threading.Event()
        self.addCleanup(gate.set)

        def slow():
            gate.wait(10)
            return 200, b"{}"
        self.reply = slow
        got = []
        err = io.StringIO()
        with mock.patch.object(hall, "TICKET_WAIT", 1.0), contextlib.redirect_stderr(err):   # 「没要到条子：超时」接住
            t0 = time.monotonic()
            t = threading.Thread(target=lambda: got.append(self.click()))
            t.start()
            while not self.calls and time.monotonic() - t0 < 2:
                time.sleep(0.01)
            self.assertFalse(board_server._WORK.locked())
            self.assertEqual(self.go()[0], 200)
            t.join(5)
        self.assertLess(time.monotonic() - t0, 3)
        self.assertEqual(self.where(got[0][1]), (URL + "/hall/", {"from": ["https://board.example"]}))
        self.assertIn("超时", err.getvalue())

    def test_nothing_secret_in_the_log(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.serve(verbose=True)
            self.go()
            self.click()
            self.reply = OSError(KEY)
            self.click()
            self.stop()
        log = err.getvalue()
        self.assertIn("POST /to_hall", log)
        for bad in (KEY, TICKET, self.sid, self.tok, sharelink.csrf(self.sid)):
            self.assertNotIn(bad, log)


class TestRenew(DoorCase):
    """看板会话：用着就往后顺延 30 天，一天最多续一次；连着 30 天没来才失效；换链接照旧当场全失效。"""

    def at(self, days):
        p = mock.patch.object(sharelink.time, "time", lambda: self.t0 + days * DAY)
        p.start()
        try:
            return self.go()
        finally:
            p.stop()

    def setUp(self):
        super().setUp()
        self.t0 = time.time()

    def mark(self):
        p = os.path.join(self.home, sharelink.FILE)
        with open(p, encoding="utf-8") as f:
            return os.stat(p).st_ino, json.load(f)["sessions"][sharelink._hash(self.sid)]["exp"]

    def test_slides_once_a_day(self):
        first = self.mark()
        for days in (0, 0.5, 0.99):
            st, head, _b = self.at(days)
            self.assertEqual((st, self.head(head, "Set-Cookie")), (200, []), days)
        self.assertEqual(self.mark(), first)                              # 一天以内不写盘
        st, head, _b = self.at(1.01)
        self.assertEqual(self.head(head, "Set-Cookie"),
                         ["%s; Path=/; Max-Age=2592000; HttpOnly; SameSite=Lax; Secure" % self.cookie])
        second = self.mark()
        self.assertAlmostEqual(second[1], self.t0 + 31.01 * DAY, delta=120)
        self.assertNotIn("Set-Cookie", self.at(1.9)[1])
        self.assertEqual(self.mark(), second)
        for days in (20, 45, 74):                                         # 一直有人看：早过了头一个 30 天
            st, head, _b = self.at(days)
            self.assertEqual(st, 200, days)
            self.assertIn("Set-Cookie", head)
        self.assertEqual(self.at(74 + 30.01)[0], 403)                      # 连着 30 天没来

    def test_dead_session_is_never_revived(self):
        real = board_server.page

        def swapped(*a, **kw):
            sharelink.new_link()
            return real(*a, **kw)
        with mock.patch.object(board_server, "page", swapped):
            st, head, _b = self.at(5)
        self.assertEqual(st, 403)
        self.assertNotIn("Set-Cookie", head)
        self.assertEqual(sharelink.snapshot()["sessions"], {})
        self.assertFalse(sharelink.renew(self.sid))
        self.assertEqual(self.at(6)[0], 403)

    def test_page_survives_a_failed_write(self):
        with mock.patch.object(sharelink, "_save", side_effect=OSError("disk full")), \
                contextlib.redirect_stderr(io.StringIO()):
            st, head, _b = self.at(5)
        self.assertEqual(st, 200)
        self.assertNotIn("Set-Cookie", head)


class TestWire(DoorCase):
    """真连接：大厅一点点滴回包时到点真掐断，不留线程；同时在途的有上限。"""

    def setUp(self):
        super().setUp()
        self.ls = socket.socket()
        self.ls.bind(("127.0.0.1", 0))
        self.ls.listen(64)
        self.alive, self.stopping = [], False
        self.addCleanup(self.ls.close)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(test_hall.CERT, test_hall.CERT_KEY)
        self.mode = "head"

        def drip(c):
            try:
                if self.mode != "handshake":                              # 连 TLS 握手都不给：只收不回
                    c = ctx.wrap_socket(c, server_side=True)
                    c.recv(4096)
                    c.sendall(b"HTTP/1.1 200 OK\r\n" + (b"" if self.mode == "head" else b"Content-Length: 9999\r\n\r\n"))
                while not self.stopping:
                    if self.mode == "handshake":
                        if not c.recv(4096):
                            break
                    else:
                        c.sendall(b"X")
                        time.sleep(0.05)
            except OSError:
                pass
            finally:
                c.close()

        def accept():
            while True:
                try:
                    c, _a = self.ls.accept()
                except OSError:
                    return
                threading.Thread(target=drip, args=(c,), daemon=True).start()
        threading.Thread(target=accept, daemon=True).start()
        self.addCleanup(setattr, self, "stopping", True)
        for p in (mock.patch.object(hall, "_post", hall._http_post), mock.patch.object(hall, "TICKET_WAIT", 0.4),
                  mock.patch.object(hall, "_CONTEXT", ssl.create_default_context(cafile=test_hall.CERT)),
                  mock.patch.object(socket, "create_connection", test_hall._loopback_only)):
            p.start()
            self.addCleanup(p.stop)
        self.cfg(hall_url="https://127.0.0.1:%d" % self.ls.getsockname()[1], hall_key=KEY)

    @staticmethod
    def asking():
        return [t for t in threading.enumerate() if t.name == "hall-ticket"]

    def test_drip_is_really_cut(self):
        with contextlib.redirect_stderr(io.StringIO()):
            for mode in ("head", "body", "handshake"):
                self.mode = mode
                for _ in range(3):
                    t0 = time.monotonic()
                    self.assertEqual(hall.ticket("alpha", "https://board.example", "a" * 32), "")
                    self.assertLess(time.monotonic() - t0, 1.5)
                end = time.monotonic() + 1
                while self.asking() and time.monotonic() < end:
                    time.sleep(0.01)
                self.assertEqual(self.asking(), [], mode)

    def test_only_a_few_at_once(self):
        with contextlib.redirect_stderr(io.StringIO()):
            ts = [threading.Thread(target=hall.ticket, args=("alpha", "https://board.example", "a" * 32)) for _ in range(30)]
            [t.start() for t in ts]
            most = 0
            while any(t.is_alive() for t in ts):
                most = max(most, len(self.asking()))
                time.sleep(0.005)
        self.assertTrue(0 < most <= hall.TICKET_MAX, most)


class TestKick(DoorCase):
    """换看板链接：当场替每把上榜钥匙拿新记号问大厅要一张条子丢掉，大厅就把老链接进来的人清掉；不成就记着，看板开着一直试。"""

    def setUp(self):
        super().setUp()
        self.stop()

    def run_main(self, *argv, serve=None):
        out = io.StringIO()
        with mock.patch.object(board_server.BoardServer, "serve_forever", serve or (lambda *a, **k: None)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = board_server.main(["--home", self.home, "--port", str(test_share.free_port()), "--share"] + list(argv))
        return code, out.getvalue()

    def test_told_at_once_for_every_key(self):
        self.cfg(hall_url=URL, hall_key={"alpha": KEY, "beta": KEY2, "gamma": KEY, "bad": "短"})
        code, out = self.run_main("--new-link")
        self.assertEqual(code, 0)
        self.assertEqual(sorted(c["headers"]["Authorization"] for c in self.calls), sorted("Bearer " + k for k in (KEY, KEY2)))
        self.assertEqual({c["body"]["link"] for c in self.calls}, {sharelink.mark()})
        self.assertNotIn("还没踢掉", out)
        self.assertNotIn(TICKET, out)
        self.assertFalse(sharelink.snapshot().get("kick"))
        del self.calls[:]
        self.run_main()                                                    # 没换链接：开看板不出门
        self.assertEqual(self.calls, [])

    def test_nothing_to_tell(self):
        for cfg in ({}, {"hall_url": URL}, {"hall_key": KEY}):
            self.cfg(**cfg)
            self.assertNotIn("大厅", self.run_main("--new-link")[1], cfg)
        self.assertEqual(self.calls, [])
        self.cfg(hall_url=URL, hall_key=KEY)
        self.reply = (401, b"<html>")                                      # 没登记、作废了：那边没有人可踢
        self.assertNotIn("还没踢掉", self.run_main("--new-link")[1])
        self.assertFalse(sharelink.snapshot().get("kick"))
        os.remove(os.path.join(self.home, sharelink.FILE))                 # 头一条链接：没有老链接，不出门
        del self.calls[:]
        self.run_main()
        self.assertEqual(self.calls, [])

    def test_retries_until_done_without_the_render_lock(self):
        for bad in (OSError("down"), (503, b""), (429, b"{}"), (200, b"<html>")):
            self.reply = bad
            code, out = self.run_main("--new-link")
            self.assertIn("大厅那边还没踢掉", out, bad)
            self.assertIn("会自己再试", out)
            self.assertTrue(sharelink.snapshot()["kick"], bad)
        n = len(self.calls)
        tries = []

        def reply():
            self.assertFalse(board_server._WORK.locked())
            tries.append(1)
            return (503, b"") if len(tries) < 4 else (200, json.dumps({"ok": True, "ticket": TICKET}).encode())
        self.reply = reply

        def serve(*a, **k):                                               # 看板又开起来：一直试到成
            end = time.monotonic() + 5
            while sharelink.snapshot().get("kick") and time.monotonic() < end:
                time.sleep(0.01)
            time.sleep(0.1)
        with mock.patch.object(board_server, "KICK_LOOK", 0.02), mock.patch.object(board_server, "KICK_RETRY", (0.02, 0.04)):
            code, out = self.run_main(serve=serve)
        self.assertEqual(len(tries), 4)
        self.assertFalse(sharelink.snapshot().get("kick"))
        self.assertIn("大厅那边也踢掉了", out)
        self.assertEqual(len(self.calls), n + 4)
        for x in [t for t in threading.enumerate() if t.name == "hall-kick"]:
            x.join(5)                                                     # 记完盘还要说一句才收工，等它一下
        self.assertEqual([t for t in threading.enumerate() if t.name == "hall-kick"], [])

    def test_404_is_not_done_but_retried_slowly(self):
        """404 / 405 也可能是反代一时没接上：留着慢慢试，几天都这样才当是老版大厅。"""
        for status in (404, 405):
            self.reply = (status, b"<html>")
            out = self.run_main("--new-link")[1]
            self.assertIn("还没踢掉", out, status)
            self.assertIn("每小时", out)
            self.assertTrue(sharelink.snapshot()["kick"], status)
        self.assertEqual(board_server.KICK_SLOW, 3600)
        looks = []

        def reply():
            looks.append(1)
            return (404, b"<html>") if len(looks) < 3 else (200, json.dumps({"ok": True, "ticket": TICKET}).encode())
        self.reply = reply

        def until(n, secs):
            def serve(*a, **k):
                end = time.monotonic() + secs
                while len(looks) < n and time.monotonic() < end:
                    time.sleep(0.01)
                time.sleep(0.1)
            return serve
        with mock.patch.object(board_server, "KICK_LOOK", 0.01), mock.patch.object(board_server, "KICK_RETRY", (0.01,)):
            self.run_main(serve=until(9, 0.5))
            self.assertEqual(len(looks), 1)                                # 隔一小时才再试
            with mock.patch.object(board_server, "KICK_SLOW", 0.05):
                out = self.run_main(serve=until(3, 5))[1]
        self.assertEqual(len(looks), 3)
        self.assertIn("大厅那边也踢掉了", out)
        self.assertFalse(sharelink.snapshot().get("kick"))

    def test_404_for_days_gives_up_quietly(self):
        self.reply = (404, b"<html>")
        with contextlib.redirect_stderr(io.StringIO()):                    # 「没要到条子」的几行接住
            sharelink.new_link()
            self.assertTrue(board_server._kick())
            book = sharelink.snapshot()
            sharelink._save(dict(book, made=book["made"] - 4 * DAY))
            self.assertIsNone(board_server._kick())
            self.assertFalse(sharelink.snapshot().get("kick"))
            self.reply = OSError("down")                                   # 连不上的不算：多久都留着
            sharelink.new_link()
            sharelink._save(dict(sharelink.snapshot(), made=1))
            self.assertTrue(board_server._kick())
            self.assertTrue(sharelink.snapshot()["kick"])

    def test_new_swap_is_not_kept_waiting_by_a_slow_retry(self):
        self.reply = (404, b"<html>")
        sharelink.new_link()

        def serve(*a, **k):
            time.sleep(0.2)
            self.assertEqual(len(self.calls), 1)
            self.reply = (200, json.dumps({"ok": True, "ticket": TICKET}).encode())
            sharelink.new_link()                                           # 别的进程又换了一次：马上说，不等那一小时
            end = time.monotonic() + 5
            while sharelink.snapshot().get("kick") and time.monotonic() < end:
                time.sleep(0.01)
        with mock.patch.object(board_server, "KICK_LOOK", 0.01):
            self.run_main(serve=serve)
        self.assertFalse(sharelink.snapshot().get("kick"))

    def test_another_process_swaps_the_link(self):
        """正在跑的看板占着端口，另开一条命令换链接：那条命令先试，没成的由正在跑的看板接着试。"""
        self.reply = OSError("down")
        s = socket.socket()
        self.addCleanup(s.close)
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = board_server.main(["--home", self.home, "--port", str(s.getsockname()[1]), "--share", "--new-link"])
        self.assertEqual(code, 1)
        self.assertIn("/f/", out.getvalue())
        self.assertIn("大厅那边还没踢掉", out.getvalue())
        self.assertEqual(len(self.calls), 1)

    def test_swapped_again_meanwhile(self):
        old = sharelink.new_link() and sharelink.mark()
        sharelink.new_link()
        sharelink.kicked(old)                                              # 告诉的是上一条的事：这一条还没告诉
        self.assertTrue(sharelink.snapshot()["kick"])
        sharelink.new_session(sharelink.new_link())                        # 发会话、续期都不碰这个记号
        self.assertTrue(sharelink.snapshot()["kick"])


class TestHallHost(DoorCase):
    def test_idn_host(self):
        for raw, want in (("https://大厅.example", "https://xn--imrx4k.example"), ("https://大厅.example:8443/x/", "https://xn--imrx4k.example:8443"),
                          ("https://HALL.example", "https://HALL.example")):
            self.cfg(hall_url=raw, hall_key=KEY)
            self.assertEqual(hall.front(), want + "/hall/")
            st, head, body = self.go()
            self.assertEqual(st, 200, raw)
            self.assertIn("form-action 'self' %s; " % want, self.head(head, "Content-Security-Policy")[0])
            self.assertEqual(self.where(self.click()[1])[0], want + "/hall/")
        self.assertEqual(hall.target()[0], "https://HALL.example/hall/push")
        n = len(self.calls)
        for raw in ("https://" + "大" * 70 + ".example", "https://大..example", "https://h.example;x", "https://h.example,x.example",
                    "https://h.example/大厅", "https://\u200b.example", "https://[::1"):
            self.cfg(hall_url=raw, hall_key=KEY)                            # 转不了的、不像样的：当没配
            self.assertEqual(hall.front(), "", raw)
            st, head, body = self.go()
            self.assertEqual(st, 200, raw)
            self.assertIsNone(test_switch.links(body))
            self.assertIn("form-action 'self'; ", self.head(head, "Content-Security-Policy")[0])
        self.assertEqual(len(self.calls), n)


class TestWidget(test_switch.SwitchCase):
    def test_form_cell(self):
        out = ui.hall_switch("/?player=a", URL + "/hall/", "account", ('/to_hall', 'a"<b', "t"))
        self.assertIn('name="player" value="a&quot;&lt;b"', out)
        self.assertNotIn("hall.example.org", out)
        for rule in ("min-height:0", "margin:0", "font-weight:400"):        # 页面上别的 button 有 44px 的最小高度、粗字
            self.assertIn(rule, ui.SWITCH_FORM_CSS)
