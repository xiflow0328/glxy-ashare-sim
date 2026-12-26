# -*- coding: utf-8 -*-
"""看板「带链接才打得开」的对外模式（board_server.py --share）。

不带 --share：页面照旧（test_board_server.py、test_ui.py 的基准管着；这里再钉几条：/f/… 照旧 404、不写新文件），
一条不说话的连接占不住它，Ctrl+C 照样干净退出。
带 --share：
  - 没有会话 cookie 的请求，看板的任何内容都拿不到（各页签、乱路径、HEAD、奇怪方法），只回一张不带信息的短页；
  - 家里人链接 /f/<令牌>：GET 只给一个按钮（不种 cookie、不写盘，防链接预览把它点掉），POST 才种 cookie；
  - 令牌和会话在磁盘上只存哈希；换链接以后旧链接、旧 cookie 全失效；猜错太多次的来源先挡一会儿，对的令牌不挡；
  - 两个写操作的 CSRF 令牌按会话来，Origin 按这个请求自己的 Host + 协议比；Host 白名单防 DNS 重绑定；
  - X-Forwarded-Proto / X-Forwarded-For 只在开了「信任代理」时才认；开了以后不是 https 进来的只给跳转，不发 cookie；
  - 慢连接占不住看板：读请求有总时限、连接数有上限，没登录的 POST 不读正文；
  - 排着队、画到一半时换了链接：旧会话的这个请求也作废；行情源断了不排长队，等太久回 503；
  - 日志里不出现令牌（路径记成 /f/***），也不出现控制字符。
代码是编的（605999 示例甲）。只连 127.0.0.1 上的临时端口。"""
import contextlib
import io
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock
from urllib.parse import urlencode

from ashare_sim import commands, config, quotes, review, sharelink, store
from . import loopback_connect
from .fakes import SimCase

import board_server

A = "605999"
NOTE = "周末一起看电影吧"
SECRETS = (NOTE, "示例甲", "总资产", "alpha", "beta", "牌桌", "钱包", "持仓", "49,", "50,")


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def notes():
    return store.load_json("allowance.json", {}).get("notes", [])


class ServerCase(SimCase):
    share = {}

    def setUp(self):
        super().setUp()
        self.feed.set(A, 10.0, name="示例甲")
        self.open()
        self.run_cmd("buy %s 100" % A)
        self.run_cmd("纸条 " + NOTE)
        self.open("beta")
        self.srv = None

    def tearDown(self):
        self.stop()
        super().tearDown()

    def serve(self, verbose=False, **share):
        self.stop()
        opts = dict(self.share, **share)
        self.srv = board_server.make_server(0, verbose=verbose,
                                            share=board_server.Share(**opts) if opts.get("on", True) else None)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, args=(0.05,), daemon=True).start()

    def stop(self):
        if self.srv:
            self.srv.shutdown()
            self.srv.server_close()
            self.srv = None

    def raw(self, data):
        s = loopback_connect(self.port)
        s.sendall(data)
        out = b""
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            out += chunk
        s.close()
        return out

    def req(self, method="GET", path="/", host=None, body=b"", headers=(), cookie=None):
        host = "127.0.0.1:%d" % self.port if host is None else host
        lines = ["%s %s HTTP/1.0" % (method, path)]
        if host:
            lines.append("Host: " + host)
        if cookie:
            lines.append("Cookie: " + cookie)
        if body or method == "POST":
            lines += ["Content-Type: application/x-www-form-urlencoded", "Content-Length: %d" % len(body)]
        lines += list(headers)
        data = self.raw(("\r\n".join(lines) + "\r\n\r\n").encode() + body)
        head, _, rest = data.partition(b"\r\n\r\n")
        return int(head.split()[1]), head.decode("latin-1"), rest.decode("utf-8")

    def assertNothing(self, body, what=""):
        for s in SECRETS:
            self.assertNotIn(s, body, (what, s))
        self.assertNotIn("<form", body, what)


class TestOffByDefault(ServerCase):
    def test_no_share_is_the_old_board(self):
        self.serve(on=False)
        self.assertEqual(self.srv.server_address[0], "127.0.0.1")
        self.assertIsNone(self.srv.share)
        st, _h, body = self.req(path="/?player=alpha&tab=holdings")
        self.assertEqual(st, 200)
        self.assertIn("示例甲", body)
        self.assertIn("只在这台电脑上能打开", body)
        self.assertEqual(self.req(path="/f/" + "x" * 43)[0], 404)
        self.assertEqual(self.req("POST", "/f/" + "x" * 43)[0], 404)            # 本机看板：不认的 POST 照旧
        self.assertEqual(self.req(host="evil.example")[0], 403)
        self.assertFalse(os.path.exists(os.path.join(self.home, sharelink.FILE)))

    def test_cli_refuses_share_options_without_share(self):
        for argv in (["--bind", "0.0.0.0"], ["--host", "board.example"], ["--trust-proxy"], ["--new-link"]):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(board_server.main(["--home", self.home] + argv), 2, argv)
            self.assertIn("--share", out.getvalue())
        self.assertFalse(os.path.exists(os.path.join(self.home, sharelink.FILE)))


class TestLocalNotHeldUp(ServerCase):
    """本机看板：Chrome 会留一条不说话的预连接，别的浏览器、curl 照样马上打得开。"""

    def setUp(self):
        super().setUp()
        self.serve(on=False, verbose=True)

    def test_idle_connection_holds_nobody_up(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), mock.patch.object(board_server, "SHARE_READ", 1.0):
            with loopback_connect(self.port) as idle, loopback_connect(self.port) as half:
                half.sendall(b"GET / HTTP/1.1\r\n")
                time.sleep(0.2)
                t0 = time.monotonic()
                st, _h, body = self.req(path="/?player=alpha&tab=holdings")
                self.assertLess(time.monotonic() - t0, 1)
                self.assertEqual(st, 200)
                self.assertIn("示例甲", body)
                for s in (idle, half):                         # 到点自己掐断，不留着
                    s.settimeout(3)
                    self.assertEqual(s.recv(1), b"")
        self.assertNotIn("timed out", err.getvalue())          # 浏览器的预连接到点，不在终端里刷一行

    def test_renders_and_forms_still_one_at_a_time(self):
        err = io.StringIO()                                    # 本机看板在终端里一条请求记一行，这里接住
        with contextlib.redirect_stderr(err):
            with mock.patch.object(board_server, "WORK_WAIT", 0.3, create=True), board_server._WORK:
                t0 = time.monotonic()
                st, _h, body = self.req(path="/?player=alpha")
                self.assertLess(time.monotonic() - t0, 2)
                self.assertEqual(st, 503)
                self.assertNotIn("示例甲", body)
                form = urlencode({"player": "alpha", "id": "1", "token": self.srv.token}).encode()
                self.assertEqual(self.req("POST", "/seen", body=form)[0], 503)
                self.assertFalse(notes()[0].get("seen"))
            self.assertEqual(self.req("POST", "/seen", body=form)[0], 303)
        self.assertEqual(err.getvalue().count(" 503 "), 2)

    @unittest.skipUnless(os.name == "posix", "要发 SIGINT")
    def test_ctrl_c_exits_cleanly_with_an_idle_connection(self):
        port = free_port()
        script = os.path.abspath(board_server.__file__)
        home = os.path.join(self.home, "empty")
        p = subprocess.Popen([sys.executable, script, "--home", home, "--port", str(port)], bufsize=0,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             env=dict(os.environ, PYTHONIOENCODING="utf-8"),
                             preexec_fn=lambda: signal.signal(signal.SIGINT, signal.default_int_handler))
        try:
            first = p.stdout.readline()
            self.port = port
            with loopback_connect(port):
                self.assertEqual(self.req()[0], 200)
                p.send_signal(signal.SIGINT)
                t0 = time.monotonic()
                out, err = p.communicate(timeout=5)
                self.assertLess(time.monotonic() - t0, 2)
        finally:
            if p.poll() is None:
                p.kill()
                p.communicate()
        self.assertEqual(p.returncode, 0, err)
        self.assertEqual((first + out).decode("utf-8"),
                         "看板开好了：http://127.0.0.1:%d/\n只在这台电脑上能打开；数据目录 %s；按 Ctrl+C 关掉。\n\n看板关了。\n"
                         % (port, home))
        self.assertNotIn("Traceback", err.decode("utf-8"))


class ShareCase(ServerCase):
    def setUp(self):
        super().setUp()
        self.tok = sharelink.new_link()
        self.serve()

    def on_disk(self):
        with open(os.path.join(self.home, sharelink.FILE), encoding="utf-8") as f:
            return f.read()

    def enter(self, tok=None, headers=(), **kw):
        """点链接 → 确认页 → 点按钮，返回 cookie（「名字=值」）。"""
        st, head, body = self.req("POST", "/f/" + (tok or self.tok), headers=headers, **kw)
        self.assertEqual(st, 303, body)
        m = re.search(r"^Set-Cookie: ([^=;\s]+)=([^;\s]+)", head, re.M)
        return "%s=%s" % (m.group(1), m.group(2)), head

    def book(self):
        with open(os.path.join(self.home, sharelink.FILE), encoding="utf-8") as f:
            return json.load(f)

    def csrf(self, body):
        return re.search(r'name="token" value="([^"]+)"', body).group(1)


class TestNoCookieNoBoard(ShareCase):
    def test_every_path_and_tab_refused(self):
        paths = ["/", "/?player=alpha", "/?player=beta&tab=pocket", "/?view=notes", "/?player=alpha&view=notes",
                 "/?tab=orders&view=history", "/?tab=points&view=flow", "/?tab=profile", "/?tab=holdings",
                 "/?player=alpha&phone=1", "/phone", "/seen", "/allowance_rate", "/favicon.ico", "/f/", "/f", "/f/" + "x" * 43, "/../accounts.json",
                 "/" + self.tok, "/F/" + self.tok, "/f/" + self.tok + "x",
                 "/f/" + self.tok[:-1], "/f/%2F" + self.tok, "/%66/" + self.tok]
        for p in paths:
            st, head, body = self.req(path=p)
            self.assertIn(st, (403, 404), p)
            self.assertNothing(body, p)
            self.assertNotIn("Set-Cookie", head, p)
            self.assertIn("Content-Security-Policy", head, p)
        for p in ("/phone", "/seen", "/allowance_rate", "/"):
            st, _h, body = self.req("POST", p, body=urlencode({"player": "alpha", "id": "1",
                                                              "token": self.srv.token}).encode())
            self.assertEqual(st, 403, p)
            self.assertNothing(body, p)
        self.assertFalse(notes()[0].get("seen"))

    def test_bad_or_stale_cookies_refused(self):
        for c in ("glxy-board=x", "glxy-board=" + self.tok, "__Host-glxy-board=" + self.tok, "a=b", "glxy-board="):
            st, _h, body = self.req(cookie=c)
            self.assertEqual(st, 403, c)
            self.assertNothing(body, c)

    def test_head_and_odd_methods(self):
        st, head, body = self.req("HEAD", "/?player=alpha")
        self.assertEqual((st, body), (403, ""))
        for m in ("PUT", "DELETE", "OPTIONS", "PATCH", "TRACE", "PROPFIND"):
            st, head, body = self.req(m, "/?player=alpha")
            self.assertGreaterEqual(st, 400, m)
            self.assertNothing(body, m)
            self.assertIn("Content-Security-Policy", head, m)
        junk = self.raw(b"GARBAGE\r\n\r\n").decode("utf-8", "replace")
        self.assertNothing(junk, "junk")

    def test_refusal_page_is_short_and_blank(self):
        _s, _h, body = self.req(path="/?player=alpha")
        page = body.split("<body>")[1]
        self.assertIn(board_server.SHARE_DENY, page)
        self.assertNotIn("<header", page)                      # 不出顶栏（日期、开没开盘都不给）
        self.assertLess(len(page), 300)


class TestLink(ShareCase):
    def test_get_link_has_no_side_effects(self):
        before = self.on_disk()
        for m in ("GET", "HEAD"):
            st, head, body = self.req(m, "/f/" + self.tok)
            self.assertEqual(st, 200, m)
            self.assertNotIn("Set-Cookie", head)
        _s, _h, body = self.req("GET", "/f/" + self.tok)
        self.assertIn('<form method="post" action="/f/%s">' % self.tok, body)
        self.assertEqual(body.count("<button"), 1)
        self.assertNothing(body.replace('<form method="post"', ""), "confirm")
        self.assertEqual(self.on_disk(), before)

    def test_get_link_with_live_session_goes_straight_in(self):
        """已经点过「进入看板」的浏览器再点同一条链接：直接回看板，不再出确认页，也不发新 cookie、不动账本。
        （项目主人 12/18：从别的页面的门点进来，每回都要多点一下）"""
        cookie, _h = self.enter()
        before = self.on_disk()
        st, head, body = self.req("GET", "/f/" + self.tok, cookie=cookie)
        self.assertEqual(st, 303, body)
        self.assertRegex(head, r"(?m)^Location: /\r?$")
        self.assertNotIn("Set-Cookie", head)
        self.assertEqual(self.on_disk(), before)
        st, _h, body = self.req("GET", "/f/" + self.tok, cookie="glxy-board=notarealsession")
        self.assertEqual(st, 200)                              # 假 cookie：照旧给确认页
        self.assertIn("<button", body)
        st, _h, _b = self.req("GET", "/f/" + "x" * len(self.tok), cookie=cookie)
        self.assertEqual(st, 403)                              # 链接不对：登着也不放

    def test_post_sets_cookie_and_board_opens(self):
        cookie, head = self.enter()
        self.assertIn("Location: /\r\n", head)
        line = re.search(r"^Set-Cookie: .*$", head, re.M).group(0)
        self.assertTrue(cookie.startswith("glxy-board="), line)   # 明文 http：普通名字，不加 Secure
        for a in ("HttpOnly", "SameSite=Lax", "Path=/", "Max-Age=%d" % (sharelink.SESSION_DAYS * 86400)):
            self.assertIn(a, line)
        self.assertNotIn("Secure", line)
        st, head, body = self.req(path="/?player=alpha&tab=holdings", cookie=cookie)
        self.assertEqual(st, 200)
        self.assertIn("示例甲", body)
        self.assertIn("Content-Security-Policy", head)
        self.assertNotIn("只在这台电脑上能打开", body)          # 对外模式不说这句
        self.assertNotIn(self.srv.token, body)                  # 表单里是按会话的令牌，不是启动时那个
        st, _h, body = self.req(path="/?player=beta&tab=pocket", cookie=cookie)   # 一桌几台机照样切换
        self.assertEqual(st, 200)
        self.assertIn("beta 的牌桌", body)
        self.assertEqual(self.req(path="/favicon.ico", cookie=cookie)[0], 404)

    def test_disk_keeps_only_hashes(self):
        cookie, _h = self.enter()
        raw = self.on_disk()
        self.assertNotIn(self.tok, raw)
        self.assertNotIn(cookie.split("=", 1)[1], raw)
        self.assertGreaterEqual(len(self.tok), 43)               # 32 字节随机
        if os.name == "posix":
            self.assertEqual(os.stat(os.path.join(self.home, sharelink.FILE)).st_mode & 0o077, 0)

    def test_new_link_kills_old_link_and_sessions(self):
        cookie, _h = self.enter()
        new = sharelink.new_link()                               # 跟 --new-link 一样；正在跑的看板不用重启
        self.assertNotEqual(new, self.tok)
        self.assertEqual(self.req(path="/", cookie=cookie)[0], 403)
        st, _h, body = self.req("GET", "/f/" + self.tok)
        self.assertEqual(st, 403)
        self.assertNothing(body)
        self.assertEqual(self.req("POST", "/f/" + self.tok)[0], 403)
        cookie2, _h = self.enter(new)
        self.assertEqual(self.req(path="/", cookie=cookie2)[0], 200)

    def test_sessions_expire_and_are_capped(self):
        cookie, _h = self.enter()
        later = time.time() + sharelink.SESSION_DAYS * 86400 + 60
        with mock.patch.object(sharelink.time, "time", lambda: later):
            self.assertEqual(self.req(path="/", cookie=cookie)[0], 403)
        first = cookie
        for _ in range(sharelink.SESSIONS_MAX):
            self.enter()
        self.assertEqual(self.req(path="/", cookie=first)[0], 403)     # 最老的那个被挤掉
        book = self.book()
        self.assertLessEqual(len(book["sessions"]), sharelink.SESSIONS_MAX)


class TestThrottle(ShareCase):
    def test_guessing_is_blocked_but_right_token_gets_in(self):
        for i in range(sharelink.FAIL_MAX):
            self.assertEqual(self.req(path="/f/guess%02d" % i)[0], 403)
        st, _h, body = self.req(path="/f/guess-more")
        self.assertEqual(st, 429)
        self.assertNothing(body)
        self.assertEqual(self.req("POST", "/f/guess-more")[0], 429)
        self.assertEqual(self.req(path="/f/" + self.tok)[0], 200)   # 对的令牌不受封
        cookie, _h = self.enter()
        self.assertEqual(self.req(path="/", cookie=cookie)[0], 200)

    def test_forwarded_for_only_counts_with_trusted_proxy(self):
        xff = lambda ip: ["X-Forwarded-For: 198.51.100.7, " + ip]      # noqa: E731
        for i in range(sharelink.FAIL_MAX):
            self.req(path="/f/g%d" % i, headers=xff("203.0.113.%d" % i))   # 不信任代理：都算 127.0.0.1
        self.assertEqual(self.req(path="/f/g", headers=xff("203.0.113.99"))[0], 429)
        self.serve(trust_proxy=True)
        via = lambda ip: xff(ip) + ["X-Forwarded-Proto: https"]        # noqa: E731
        for i in range(sharelink.FAIL_MAX):
            self.req(path="/f/g%d" % i, headers=via("203.0.113.5"))
        self.assertEqual(self.req(path="/f/g", headers=via("203.0.113.5"))[0], 429)
        self.assertEqual(self.req(path="/f/g", headers=via("203.0.113.6"))[0], 403)   # 别的来源不受连累


class TestWrites(ShareCase):
    def setUp(self):
        super().setUp()
        self.cookie, _h = self.enter()
        _s, _h, body = self.req(path="/?player=alpha&tab=pocket", cookie=self.cookie)
        self.tokn = self.csrf(body)

    def seen(self, fields, **kw):
        return self.req("POST", "/seen", body=urlencode(fields).encode(), cookie=kw.pop("cookie", self.cookie), **kw)

    def test_csrf_is_per_session(self):
        f = {"player": "alpha", "id": "1"}
        self.assertEqual(self.seen(f)[0], 403)
        self.assertEqual(self.seen(dict(f, token=self.srv.token))[0], 403)     # 启动时那个令牌对外不认
        other, _h = self.enter()
        _s, _h, body = self.req(path="/?player=alpha&tab=pocket", cookie=other)
        self.assertNotEqual(self.csrf(body), self.tokn)
        self.assertEqual(self.seen(dict(f, token=self.csrf(body)))[0], 403)     # 别的会话的令牌
        self.assertFalse(notes()[0].get("seen"))
        st, head, _b = self.seen(dict(f, token=self.tokn))
        self.assertEqual(st, 303)
        self.assertIn("Location: /?player=alpha&tab=holdings", head)
        self.assertTrue(notes()[0]["seen"])

    def test_origin_is_this_requests_own_origin(self):
        f = {"player": "alpha", "id": "1", "token": self.tokn}
        for o in ("null", "http://evil.example", "https://127.0.0.1:%d" % self.port, "http://localhost:%d" % self.port,
                  "http://127.0.0.1:%d.evil.example" % self.port):
            self.assertEqual(self.seen(f, headers=["Origin: " + o])[0], 403, o)
        self.assertFalse(notes()[0].get("seen"))
        self.assertEqual(self.seen(f, headers=["Origin: http://127.0.0.1:%d" % self.port])[0], 303)

    def test_rate_form_works_with_session(self):
        _s, _h, body = self.req(path="/?player=alpha&tab=pocket", cookie=self.cookie)
        self.assertIn('name="token" value="%s"' % self.tokn, body)
        st, _h, _b = self.req("POST", "/allowance_rate", cookie=self.cookie,
                              body=urlencode({"player": "alpha", "rate": "20", "token": self.tokn}).encode(),
                              headers=["Origin: http://127.0.0.1:%d" % self.port])
        self.assertEqual(st, 303)
        self.assertEqual(config.get("allowance_rate"), 0.2)
        st, _h, _b = self.req("POST", "/allowance_rate", cookie=self.cookie,
                              body=urlencode({"player": "alpha", "rate": "5", "token": "x"}).encode())
        self.assertEqual(st, 403)
        self.assertEqual(config.get("allowance_rate"), 0.2)


class TestHosts(ShareCase):
    def test_host_whitelist(self):
        cookie, _h = self.enter()
        for bad in ("evil.example", "evil.example:%d" % self.port, "127.0.0.1.evil.example", "", "127.0.0.1:1",
                    "192.168.1.5:%d" % self.port):
            self.assertEqual(self.req(host=bad, cookie=cookie)[0], 403, bad)
            self.assertEqual(self.req(path="/f/" + self.tok, host=bad)[0], 403, bad)
        self.assertEqual(self.req(host="localhost:%d" % self.port, cookie=cookie)[0], 200)
        self.serve(hosts=["board.example"])
        self.assertEqual(self.req(host="board.example", cookie=cookie)[0], 200)
        self.assertEqual(self.req(host="board.example:%d" % self.port, cookie=cookie)[0], 200)
        self.assertEqual(self.req(host="Board.Example", cookie=cookie)[0], 200)
        self.assertEqual(self.req(host="evil.example", cookie=cookie)[0], 403)
        self.assertEqual(self.req(host="board.example.evil", cookie=cookie)[0], 403)
        f = {"player": "alpha", "id": "1", "token": self.csrf(self.req(path="/?tab=pocket", host="board.example", cookie=cookie)[2])}
        st, _h, _b = self.req("POST", "/seen", host="board.example", cookie=cookie, body=urlencode(f).encode(),
                              headers=["Origin: http://127.0.0.1:%d" % self.port])
        self.assertEqual(st, 403)                                # Origin 跟这个请求的 Host 对不上
        st, _h, _b = self.req("POST", "/seen", host="board.example", cookie=cookie, body=urlencode(f).encode(),
                              headers=["Origin: http://board.example"])
        self.assertEqual(st, 303)

    def test_any_ip_literal_when_bound_to_all(self):
        """绑 0.0.0.0（局域网里用）：用这台机器的 IP 打开也认；域名照样要 --host 写上。"""
        self.stop()
        self.srv = board_server.make_server(0, share=board_server.Share(bind="0.0.0.0"))
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, args=(0.05,), daemon=True).start()
        self.assertEqual(self.srv.server_address[0], "0.0.0.0")
        self.assertEqual(self.req(path="/f/" + self.tok, host="192.168.1.5:%d" % self.port)[0], 200)
        self.assertEqual(self.req(path="/f/" + self.tok, host="evil.example:%d" % self.port)[0], 403)
        self.assertEqual(self.req(path="/f/" + self.tok, host="192.168.1.5:1")[0], 403)


class TestProxy(ShareCase):
    def test_forwarded_proto_ignored_unless_trusted(self):
        cookie, head = self.enter(headers=["X-Forwarded-Proto: https"])
        self.assertTrue(cookie.startswith("glxy-board="))
        self.assertNotIn("Secure", head)

    def test_trusted_proxy_https(self):
        self.serve(trust_proxy=True, hosts=["board.example"])
        https = ["X-Forwarded-Proto: https"]
        cookie, head = self.enter(headers=https, host="board.example")
        line = re.search(r"^Set-Cookie: .*$", head, re.M).group(0)
        self.assertTrue(cookie.startswith("__Host-glxy-board="), line)
        self.assertIn("; Secure", line)
        self.assertIn("Path=/", line)
        self.assertNotIn("Domain", line)
        st, _h, body = self.req(path="/?tab=pocket", cookie=cookie, host="board.example", headers=https)
        self.assertEqual(st, 200)
        self.assertEqual(self.req(cookie=cookie, host="board.example")[0], 308)   # 明文进来的：只给跳转
        f = {"player": "alpha", "id": "1", "token": self.csrf(body)}
        post = lambda o: self.req("POST", "/seen", host="board.example", cookie=cookie,   # noqa: E731
                                  body=urlencode(f).encode(), headers=https + ["Origin: " + o])[0]
        self.assertEqual(post("http://board.example"), 403)      # 协议对不上
        self.assertEqual(post("https://board.example:443"), 303)  # 默认端口写不写都一样


class TestProxyHttpsOnly(ShareCase):
    """--trust-proxy 下不是 https 进来的：GET / HEAD 跳到 https，POST 不收，哪儿都不发 cookie。"""
    share = {"trust_proxy": True, "hosts": ["board.example"]}
    NOT_HTTPS = ([], ["X-Forwarded-Proto: http"], ["X-Forwarded-Proto: "], ["X-Forwarded-Proto: https, http"],
                 ["X-Forwarded-Proto: http, https"], ["X-Forwarded-Proto: https,https"], ["X-Forwarded-Proto: httpsx"],
                 ["X-Forwarded-Proto: https", "X-Forwarded-Proto: http"])

    def go(self, method="GET", path="/", headers=(), host="board.example", **kw):
        return self.req(method, path, host=host, headers=headers, **kw)

    def loc(self, head):
        m = re.search(r"^Location: (.*?)\r?$", head, re.M)
        return m and m.group(1)

    def test_plain_http_is_sent_to_https(self):
        for h in self.NOT_HTTPS:
            for m in ("GET", "HEAD"):
                for path in ("/", "/?player=alpha&tab=pocket", "/f/" + self.tok, "/f/wrong"):
                    st, head, body = self.go(m, path, h)
                    self.assertEqual((st, body), (308, ""), (h, m, path))
                    self.assertEqual(self.loc(head), "https://board.example" + path)
                    self.assertNotIn("Set-Cookie", head)
                    self.assertNotIn("Strict-Transport-Security", head)
        self.assertEqual(self.loc(self.go(host="Board.Example:%d" % self.port)[1]),
                         "https://board.example:%d/" % self.port)

    def test_plain_http_post_never_gets_a_cookie(self):
        for h in self.NOT_HTTPS:
            for path in ("/f/" + self.tok, "/seen", "/"):
                st, head, body = self.go("POST", path, h)
                self.assertEqual(st, 403, (h, path))
                self.assertNotIn("Set-Cookie", head)
                self.assertNothing(body)
        book = self.book()
        self.assertEqual(book["sessions"], {})

    def test_redirect_is_not_open(self):
        for host in ("evil.example", "board.example.evil", "board.example@evil.example", "", "board.example:1"):
            st, head, _b = self.go(host=host)
            self.assertEqual(st, 403, host)
            self.assertIsNone(self.loc(head), host)
        for path, want in (("//evil.example/x", "/evil.example/x"), ("///evil.example", "/evil.example"),
                           ("/\\evil.example", "/evil.example"), ("http://evil.example/x", "/"),
                           ("@evil.example/", "/"), (".evil.example/", "/"), ("evil", "/"),
                           ("/a\x00b\x1b[31m\x7f", "/a%00b%1B[31m%7F"), ("/a\x80", "/a%C2%80")):
            st, head, _b = self.go(path=path)
            self.assertEqual(st, 308, path)
            self.assertEqual(self.loc(head), "https://board.example" + want, repr(path))

    def test_hsts_on_https_only(self):
        https = ["X-Forwarded-Proto: https"]
        line = "Strict-Transport-Security: max-age=31536000\r\n"
        for m, path in (("GET", "/"), ("GET", "/f/" + self.tok), ("POST", "/f/" + self.tok), ("PUT", "/")):
            self.assertIn(line, self.go(m, path, https)[1] + "\r\n", (m, path))
        self.serve(trust_proxy=False)                          # 不信任代理（局域网直连）：照旧，不跳转、没有 HSTS
        st, head, _b = self.go(path="/f/" + self.tok, headers=https)
        self.assertEqual(st, 200)
        self.assertNotIn("Strict-Transport-Security", head)


class TestSlowClients(ShareCase):
    def setUp(self):
        super().setUp()
        self.held = []
        self.cookie, _h = self.enter()

    def tearDown(self):
        for s in self.held:
            s.close()
        super().tearDown()

    def hold(self, data=b""):
        s = loopback_connect(self.port)
        s.settimeout(8)
        if data:
            s.sendall(data.replace(b"HOST", b"127.0.0.1:%d" % self.port))
        self.held.append(s)
        return s

    def closed_after(self, s, limit=8.0):
        """等到对面关掉连接，返回 (等了几秒, 收到的字节)。"""
        t0, out = time.monotonic(), b""
        s.settimeout(limit)
        try:
            while True:
                chunk = s.recv(65536)
                if not chunk:
                    break
                out += chunk
        except ConnectionError:
            pass
        return time.monotonic() - t0, out

    def test_slow_connections_hold_nobody_up(self):
        for data in (b"", b"GET / HTTP/1.1\r\nHost: HOST\r\n",
                     b"POST /seen HTTP/1.1\r\nHost: HOST\r\nContent-Length: 4096\r\n\r\n",
                     b"POST /f/x HTTP/1.1\r\nHost: HOST\r\nContent-Length: 4096\r\n\r\n",
                     b"POST / HTTP/1.1\r\nHost: evil\r\nContent-Length: 4096\r\n\r\n",
                     b"POST /seen HTTP/1.1\r\nHost: HOST\r\nCookie: " + self.cookie.encode()
                     + b"\r\nContent-Length: 4096\r\n\r\n"):
            self.hold(data)
            t0 = time.monotonic()
            self.assertEqual(self.req(cookie=self.cookie)[0], 200, data)
            self.assertLess(time.monotonic() - t0, 2, data)

    def test_post_without_session_is_answered_without_reading_the_body(self):
        for path, host in (("/seen", b"HOST"), ("/allowance_rate", b"HOST"), ("/f/x", b"HOST"), ("/", b"evil")):
            s = self.hold(b"POST " + path.encode() + b" HTTP/1.1\r\nHost: " + host
                          + b"\r\nContent-Length: 4096\r\n\r\n")
            secs, out = self.closed_after(s)
            self.assertLess(secs, 1, path)
            self.assertIn(b" 403 ", out.split(b"\r\n")[0])
            self.assertIn(board_server.SHARE_DENY.encode(), out)

    def test_total_deadline_covers_line_headers_and_body(self):
        """一点一点补也没用：时限是整个请求的，不是每次收到字节就重新算。"""
        starts = (b"GE", b"GET / HTTP/1.1\r\nHost: HOST\r\n",
                  b"POST /seen HTTP/1.1\r\nHost: HOST\r\nCookie: " + self.cookie.encode()
                  + b"\r\nContent-Length: 4096\r\n\r\n")
        with mock.patch.object(board_server, "SHARE_READ", 1.0, create=True):
            for data in starts:
                s = self.hold(data)
                t0 = time.monotonic()
                while time.monotonic() - t0 < 5:
                    time.sleep(0.2)
                    try:
                        s.sendall(b"X")
                    except OSError:
                        break
                self.assertLess(time.monotonic() - t0, 2.5, data)

    def test_full_house_closes_newcomers_and_frees_up(self):
        base = threading.active_count()
        with mock.patch.object(board_server, "SHARE_READ", 1.0, create=True), \
                mock.patch.object(board_server, "SHARE_CONNS", 3, create=True):
            self.serve()
            for _ in range(3):
                self.hold(b"GET / HTTP/1.1\r\n")
            time.sleep(0.2)
            secs, out = self.closed_after(self.hold(b""))
            self.assertLess(secs, 0.5)                         # 满了：新来的当场关掉
            self.assertEqual(out, b"")
            time.sleep(1.2)                                    # 到点都掐断，名额还回来
            for _ in range(5):
                self.assertEqual(self.req(cookie=self.cookie)[0], 200)
            time.sleep(0.2)
            self.assertLessEqual(threading.active_count(), base + 1)     # 没有留下线程

    def test_one_render_at_a_time(self):
        now, most, real = [0], [0], board_server.page

        def slow(*a, **kw):
            now[0] += 1
            most[0] = max(most[0], now[0])
            time.sleep(0.1)
            try:
                return real(*a, **kw)
            finally:
                now[0] -= 1
        run = commands.run

        def slow_run(*a, **kw):
            now[0] += 1
            most[0] = max(most[0], now[0])
            time.sleep(0.1)
            try:
                return run(*a, **kw)
            finally:
                now[0] -= 1
        tok = self.csrf(self.req(path="/?player=alpha&tab=pocket", cookie=self.cookie)[2])
        got = []
        form = urlencode({"player": "alpha", "id": "1", "token": tok}).encode()
        with mock.patch.object(board_server, "page", slow), mock.patch.object(commands, "run", slow_run):
            ts = [threading.Thread(target=lambda: got.append(self.req(cookie=self.cookie)[0])) for _ in range(3)]
            ts += [threading.Thread(target=lambda: got.append(
                self.req("POST", "/seen", body=form, cookie=self.cookie)[0])) for _ in range(2)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
        self.assertEqual(sorted(got), [200, 200, 200, 303, 303])
        self.assertEqual(most[0], 1)

    def test_client_that_will_not_read_does_not_hold_the_lock(self):
        with mock.patch.object(board_server, "page", lambda *a, **kw: (200, "x" * 20000000)):
            self.hold(b"GET / HTTP/1.1\r\nHost: HOST\r\nCookie: " + self.cookie.encode() + b"\r\n\r\n")
            time.sleep(0.5)
        t0 = time.monotonic()
        self.assertEqual(self.req(cookie=self.cookie)[0], 200)
        self.assertLess(time.monotonic() - t0, 2)


class TestLinkSwappedMidRequest(ShareCase):
    """换链接的时候，已经过了门、还没办完的旧请求也作废。"""

    def setUp(self):
        super().setUp()
        self.cookie, _h = self.enter()
        self.form = urlencode({"player": "alpha", "id": "1", "token": self.csrf(
            self.req(path="/?player=alpha&tab=pocket", cookie=self.cookie)[2])}).encode()

    def queued(self, *a, **kw):
        """请求已经排在锁外面了，这时换链接，再放它进去。"""
        got = []
        t = threading.Thread(target=lambda: got.append(self.req(*a, cookie=self.cookie, **kw)))
        with board_server._WORK:
            t.start()
            time.sleep(0.3)
            sharelink.new_link()
        t.join()
        return got[0]

    def test_queued_page_is_not_rendered(self):
        with mock.patch.object(board_server, "page", side_effect=AssertionError("不该画")) as pg:
            st, _h, body = self.queued(path="/?player=alpha")
        self.assertEqual(st, 403)
        self.assertNothing(body)
        self.assertEqual(pg.call_count, 0)

    def test_page_rendered_before_the_swap_is_not_sent(self):
        real = board_server.page

        def swapped(*a, **kw):
            out = real(*a, **kw)
            sharelink.new_link()
            return out
        with mock.patch.object(board_server, "page", swapped):
            st, _h, body = self.req(path="/?player=alpha", cookie=self.cookie)
        self.assertEqual(st, 403)
        self.assertNothing(body)

    def test_queued_forms_write_nothing(self):
        st, _h, body = self.queued("POST", "/seen", body=self.form)
        self.assertEqual(st, 403)
        self.assertNothing(body)
        self.assertFalse(notes()[0].get("seen"))


class TestFeedDown(ShareCase):
    """行情源断了：看板几秒内只出一次门，后面的马上画；机下单取价照旧每次都出门。"""

    def setUp(self):
        super().setUp()
        self.cookie, _h = self.enter()
        self.trips, self.secs = [], 0.0
        self.real = {k: getattr(self.feed, k) for k in ("quotes", "indices")}
        for k in self.real:
            setattr(self.feed, k, self.down(k))

    def down(self, what):
        def trip(*a):
            self.trips.append(what)
            time.sleep(self.secs)
            raise TimeoutError("行情源没应答")
        return trip

    def up(self):
        for k, f in self.real.items():
            setattr(self.feed, k, f)

    def test_queue_does_not_pay_the_timeout_again(self):
        self.secs = 0.5
        got = []
        ts = [threading.Thread(target=lambda: got.append(self.req(path="/?player=alpha", cookie=self.cookie)[0]))
              for _ in range(6)]
        t0 = time.monotonic()
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(got, [200] * 6)
        self.assertEqual(len(self.trips), 1)
        self.assertLess(time.monotonic() - t0, 2)

    def test_local_board_too_and_it_recovers(self):
        self.serve(on=False)
        with mock.patch.object(quotes, "HOLD_SECS", 0.6, create=True):
            for _ in range(3):
                self.assertEqual(self.req(path="/?player=alpha")[0], 200)
            self.assertEqual(len(self.trips), 1)
            self.up()
            time.sleep(0.7)
            self.assertIn("示例甲", self.req(path="/?player=alpha")[2])

    def test_orders_still_go_out_every_time(self):
        self.req(path="/?player=alpha", cookie=self.cookie)
        n = len(self.trips)
        for lots in (200, 300):
            self.run_cmd("buy %s %d" % (A, lots))
            self.assertGreater(len(self.trips), n)
            n = len(self.trips)
        self.up()
        self.assertIn("成交：买入", self.run_cmd("buy %s 400" % A))     # 一恢复马上能下单，不等看板那几秒

    def test_closing_row_waits_instead_of_recording_a_blank(self):
        """收盘日线只记一次：这几秒里没出门问，不能当成「没有点位」记下去。"""
        self.at("2026-12-07 15:30")
        with quotes.board():
            quotes.get([A])                                        # 这一下真出门、失败了
            self.up()
            self.assertEqual(quotes.indices(), {})
            self.assertIn("行情源没应答", quotes.last_error())
            review.record_closes(store.load_json("accounts.json", {}))
        rows = lambda: [r for r in store.read_jsonl(review.EQUITY) if r["kind"] == "close"]     # noqa: E731
        self.assertEqual(rows(), [])
        review.record_closes(store.load_json("accounts.json", {}))
        self.assertEqual([r["index"] for r in rows()], [3000.0, 3000.0])


class TestBusy(ShareCase):
    def test_waiting_too_long_is_a_plain_503(self):
        cookie, _h = self.enter()
        form = urlencode({"player": "alpha", "id": "1", "token": self.csrf(
            self.req(path="/?player=alpha&tab=pocket", cookie=cookie)[2])}).encode()
        with mock.patch.object(board_server, "WORK_WAIT", 0.3, create=True), board_server._WORK:
            for kw in ({"path": "/?player=alpha"}, {"method": "POST", "path": "/seen", "body": form}):
                t0 = time.monotonic()
                st, _h, body = self.req(cookie=cookie, **kw)
                self.assertLess(time.monotonic() - t0, 2)
                self.assertEqual(st, 503)
                self.assertNothing(body)
                self.assertIn("再", body)
            self.assertEqual(self.req()[0], 403)                   # 没进门的不排队
        self.assertFalse(notes()[0].get("seen"))
        self.assertEqual(self.req(cookie=cookie)[0], 200)


class TestSmallThings(ShareCase):
    def test_old_link_gets_no_session_after_the_swap(self):
        """POST 刚核对过旧令牌、还没发会话，链接就换了：不发。"""
        real = sharelink.new_session

        def swapped(*a):
            sharelink.new_link()
            return real(*a)
        with mock.patch.object(sharelink, "new_session", swapped):
            st, head, _b = self.req("POST", "/f/" + self.tok)
        self.assertEqual(st, 403)
        self.assertNotIn("Set-Cookie", head)
        book = self.book()
        self.assertEqual(book["sessions"], {})

    def test_share_file_is_read_once_per_check(self):
        """门口只读一次（带多少条 cookie 都一样）；进了门的，拿到锁以后、发出去之前再各核一次。"""
        cookie, _h = self.enter()
        real, reads = store.load_json_at, []

        def counting(p, default):
            if p.endswith(sharelink.FILE):
                reads.append(p)
            return real(p, default)
        junk = ["glxy-board=junk%d" % i for i in range(300)]
        with mock.patch.object(store, "load_json_at", counting):
            for c, want, n in (("; ".join(junk), 403, 1), ("; ".join(junk[:1] + [cookie]), 200, 3),
                               ("; ".join(junk + [cookie]), 403, 1)):    # 同名的只看前几条
                del reads[:]
                self.assertEqual(self.req(cookie=c)[0], want)
                self.assertEqual(len(reads), n)
            del reads[:]
            self.req(path="/f/wrong", cookie=cookie)
            self.assertEqual(len(reads), 1)

    def forms(self):
        cookie, _h = self.enter()
        tok = self.csrf(self.req(path="/?player=alpha&tab=pocket", cookie=cookie)[2])
        return lambda path, **f: self.req("POST", path, cookie=cookie,
                                          body=urlencode(dict({"player": "alpha", "token": tok}, **f)).encode())

    def test_form_errors_carry_no_server_path(self):
        post = self.forms()
        broken = (("config.json", "/allowance_rate", {"rate": "20"}), ("allowance.json", "/seen", {"id": "1"}),
                  ("accounts.json", "/seen", {"id": "1"}), ("accounts.json", "/allowance_rate", {"rate": "20"}))
        for name, path, f in broken:
            with open(os.path.join(self.home, name), "w", encoding="utf-8") as fh:
                fh.write("{broken")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                st, head, body = post(path, **f)
            self.assertEqual(st, 400, name)
            for s in (self.home, os.path.realpath(self.home), name, "cli.py"):
                self.assertNotIn(s, head + body, (name, path))
            self.assertIn("读不出来", body)
            self.assertIn(name, err.getvalue())                # 详情在终端里
            self.assertFalse(config.hide_paths())              # 只管这一个请求
            if name == "config.json":
                os.remove(os.path.join(self.home, name))

    def test_form_crash_is_a_plain_500(self):
        post = self.forms()
        err = io.StringIO()
        with contextlib.redirect_stderr(err), \
                mock.patch.object(commands, "run", side_effect=OSError("写不进 " + self.home)):
            st, _h, body = post("/seen", id="1")
        self.assertEqual(st, 500)
        self.assertNotIn(self.home, body)
        self.assertIn(self.home, err.getvalue())

    def test_rate_form_needs_a_player_at_the_table(self):
        post = self.forms()
        for who in ("ghost", " alpha", "alpha "):
            st, _h, body = post("/allowance_rate", player=who, rate="20")
            self.assertEqual(st, 400, who)
        self.assertFalse(os.path.exists(os.path.join(self.home, config.CONFIG)))
        self.assertEqual(post("/allowance_rate", player="beta", rate="20")[0], 303)


class TestLogs(ShareCase):
    def test_control_characters_never_logged(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.serve(verbose=True)
            self.raw(b"GET /\x1b[2J\x00\x07\x7f\x9bq HTTP/1.0\r\n\r\n")
            self.raw(b"\x1b]0;hi\x07 / HTTP/1.0\r\n\r\n")
            self.stop()
        log = err.getvalue()
        self.assertIn("\\x1b[2J\\x00\\x07\\x7f\\x9bq", log)
        self.assertFalse([c for c in log if c != "\n" and (ord(c) < 32 or 127 <= ord(c) < 160)], repr(log))

    def test_token_never_logged(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.serve(verbose=True)
            self.req(path="/f/" + self.tok)
            cookie, _h = self.enter()
            self.req(path="/f/" + self.tok + "?utm=1")
            self.req(path="/f/wrong-" + self.tok[:20])
            self.req(path="/F/" + self.tok)
            self.req(path="/%66/" + self.tok)
            self.raw(("GET /f/%s HTTP/1.1 junk\r\n\r\n" % self.tok).encode())
            self.raw(("BREW /f/%s HTTP/1.0\r\n\r\n" % self.tok).encode())
            self.req(path="/", cookie=cookie)
            self.stop()
        log = err.getvalue()
        self.assertIn("/f/***", log)
        self.assertNotIn(self.tok, log)
        self.assertNotIn(self.tok[:20], log)
        self.assertNotIn(cookie.split("=", 1)[1], log)


class TestStartup(ServerCase):
    def run_main(self, *argv):
        port = free_port()                                   # serve_forever 换成了立刻返回
        out = io.StringIO()
        with mock.patch.object(board_server.BoardServer, "serve_forever", lambda *a, **k: None), \
                contextlib.redirect_stdout(out):
            code = board_server.main(["--home", self.home, "--port", str(port), "--share"] + list(argv))
        return code, out.getvalue()

    def test_link_printed_once_then_only_on_new_link(self):
        code, out = self.run_main("--host", "board.example", "--trust-proxy")
        self.assertEqual(code, 0)
        m = re.search(r"https://board\.example/f/([A-Za-z0-9_-]{43})\b", out)
        self.assertTrue(m, out)
        tok = m.group(1)
        self.assertTrue(sharelink.link_ok(tok))
        code, out2 = self.run_main("--host", "board.example")
        self.assertNotIn("/f/", out2.replace("/f/…", ""))          # 第二次起不再打印（也打印不出来：只存了哈希）
        self.assertIn("--new-link", out2)
        code, out3 = self.run_main("--new-link")
        tok3 = re.search(r"/f/([A-Za-z0-9_-]{43})\b", out3).group(1)
        self.assertNotEqual(tok3, tok)
        self.assertFalse(sharelink.link_ok(tok))
        self.assertTrue(sharelink.link_ok(tok3))
        self.assertNotIn("只在这台电脑上能打开", out + out2 + out3)

    def test_bad_bind(self):
        code, out = self.run_main("--bind", "example.com")
        self.assertEqual(code, 2)

    def test_trust_proxy_only_on_loopback(self):
        """直接对外开的端口谁都能自己写 X-Forwarded-*：跟 --trust-proxy 一起用就不开。"""
        for bind in ("0.0.0.0", "192.168.1.5"):
            code, out = self.run_main("--bind", bind, "--trust-proxy", "--host", "board.example")
            self.assertEqual(code, 2, bind)
            self.assertIn("--trust-proxy", out)
            self.assertNotIn("/f/", out)
        self.assertFalse(os.path.exists(os.path.join(self.home, sharelink.FILE)))
        self.assertEqual(self.run_main("--bind", "127.0.0.1", "--trust-proxy", "--host", "board.example")[0], 0)
