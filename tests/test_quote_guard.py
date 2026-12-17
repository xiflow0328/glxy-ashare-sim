# -*- coding: utf-8 -*-
"""quote 的入口校验和行情请求的出门规矩（安全复验 N4）。

机给的字只有过了 rules.is_supported（6 位 ASCII 数字、沪深 A 股或场内 ETF 的前缀）才会去问行情源：
quote 命令、quotes.get（早报、撮合、持仓……都从这里取价）、腾讯行情源本身三层都挡。
行情请求不跟跳转：qt.gtimg.cn 是明文 HTTP，跟了跳转就等于让服务去连任何地址（包括本机端口）。

代码是编的（605999 示例甲、689901 示例乙），不对应真股票。不联网：出门那一步要么换成假的，
要么把 urllib 的 HTTP 处理换成假的（只回编好的 302 / 200）。"""
import http.client
import io
import urllib.error
import urllib.request
import urllib.response
from unittest import mock

from ashare_sim import commands, engine, quotes, rules, store
from ashare_sim.feeds import tencent
from .fakes import SimCase

A, B = "605999", "689901"
BAD = [
    "605999/", "605999/../x", "../605999", "605999?q=1", "605999#x", "605 999", "605%39%39%39",
    "605999\nsz", "605999\r\nHost: x", "6" * 5000, "sz399006", "sh605999/x", "605９９９", "６０５９９９",
    "60599", "6059990", "abcdef", "sh", "%2e%2e",
]


def _line(code, name, price):
    f = [""] * 50
    f[1], f[2], f[3], f[4], f[5] = name, code, price, price, price
    f[30], f[32], f[33], f[34] = "20261207100000", "0.00", price, price
    f[47], f[48] = "11.00", "9.00"
    return 'v_sh%s="%s";' % (code, "~".join(f))


class RecordingCase(SimCase):
    def setUp(self):
        super().setUp()
        self.feed.set(A, 10.0, name="示例甲")
        self.feed.set(B, 50.0, name="示例乙")
        self.asked = []
        real = self.feed.quotes

        def rec(codes):
            codes = list(codes)
            self.asked.extend(codes)
            return real(codes)
        self.feed.quotes = rec


class TestQuoteCommand(RecordingCase):
    def quote(self, args):
        accounts, orders = engine.load()
        return commands.cmd_quote("alpha", args, accounts, orders)

    def test_bad_codes_are_refused_and_never_asked(self):
        for bad in BAD:
            out = self.quote([bad])
            self.assertEqual(self.asked, [], repr(bad))
            self.assertIn("没去查", out, repr(bad))
            self.assertEqual(len(out.split("\n")), 2, repr(bad))         # 抬头一行＋回执一句话，换行注入不进来
            self.assertLess(len(out), 200, repr(bad))                      # 超长串不原样回显
            self.assertNotIn("\r", out)

    def test_index_codes_are_refused(self):
        for idx in ("sh000300", "sz399006", "SH000300"):
            out = self.quote([idx])
            self.assertEqual(self.asked, [], idx)
            self.assertIn("早报", out, idx)

    def test_good_code_goes_through_with_bad_ones_beside(self):
        out = self.quote([A] + BAD + ["sh" + B])
        self.assertEqual(sorted(set(self.asked)), [A, B])
        self.assertIn("示例甲(%s)" % A, out)
        self.assertIn("示例乙(%s)" % B, out)
        self.assertEqual(sum("没去查" in ln for ln in out.split("\n")), 1)    # 不合法的并成一句

    def test_through_run(self):
        for bad in ("605999/../x", "605999?q=1", "605999#x", "%2e%2e", "6" * 300, "sz399006"):
            out = self.run_cmd("quote " + bad)
            self.assertNotIn("查无此代码", out, bad)
            self.assertEqual(self.asked, [], bad)
        self.assertIn("示例甲", self.run_cmd("quote " + A))


class TestQuotesLayer(RecordingCase):
    """早报、撮合、持仓、看板都从 quotes.get 取价：这一层也只放合法代码出门。"""

    def test_get_drops_bad_codes(self):
        got = quotes.get([A] + BAD)
        self.assertEqual(self.asked, [A])
        self.assertEqual(list(got), [A])
        self.assertIsNone(quotes.one("605999/x"))
        self.assertEqual(self.asked, [A])

    def test_planted_order_code_never_goes_out(self):
        """账本里混进了一张坏代码的挂单（手改过文件之类）：撮合、早报取价都不带它出门。"""
        self.open()
        self.run_cmd("buy %s 100 @9.00" % A)
        self.run_cmd("buy %s 200 @45.00" % B)
        orders = store.load_json(engine.ORDERS, [])
        self.assertEqual([o["code"] for o in orders], [A, B])
        orders[0]["code"] = "605999/../x"
        store.save_json(engine.ORDERS, orders)
        self.asked.clear()
        commands.run("alpha", "orders", with_briefing=True)
        commands.run("alpha", "briefing")
        self.assertIn(B, self.asked)                                     # 撮合照常去问了好的那张
        self.assertNotIn("605999/../x", self.asked)
        self.assertTrue(all(rules.is_supported(c) for c in self.asked), self.asked)


class TestIsSupported(SimCase):
    def test_ascii_digits_only(self):
        self.assertTrue(rules.is_supported(A))
        for bad in ("605９９９", "６０５９９９", "605٩٩٩", "60599 ", " 60599", "6059\n9"):
            self.assertFalse(rules.is_supported(bad), repr(bad))


class TestTencentUrl(SimCase):
    def setUp(self):
        super().setUp()
        self.urls = []
        body = "\n".join([_line(A, "示例甲", "10.00")]).encode("gbk")

        def fake_open(url, timeout):
            self.urls.append(url)
            return io.BytesIO(body)
        p = mock.patch.object(tencent, "_open", fake_open)
        p.start()
        self.addCleanup(p.stop)

    def test_only_valid_codes_reach_the_url(self):
        qs = tencent.TencentFeed().quotes([A] + BAD)
        self.assertEqual(self.urls, ["http://qt.gtimg.cn/q=sh" + A])
        self.assertEqual(list(qs), [A])

    def test_all_bad_means_no_request(self):
        self.assertEqual(tencent.TencentFeed().quotes(BAD), {})
        self.assertEqual(self.urls, [])

    def test_symbols_checked_again_before_url(self):
        for sym in ("sh605999/x", "sh605999?a=1", "xx605999", "sh60599", "sh605999\n"):
            with self.assertRaises(ValueError):
                tencent.TencentFeed()._rows([sym])
        self.assertEqual(self.urls, [])


class TestNoRedirect(SimCase):
    """假的行情源回 302 指到本机端口：不跟过去，这次取价当失败。"""
    LOCATION = "http://127.0.0.1:9/steal"

    def test_302_is_not_followed(self):
        seen = []
        ok = _line(A, "示例甲", "10.00").encode("gbk")

        def fake_http_open(handler, req):
            seen.append(req.full_url)
            hdrs = http.client.HTTPMessage()
            if req.full_url.startswith("http://qt.gtimg.cn/"):
                hdrs["Location"] = self.LOCATION
                r = urllib.response.addinfourl(io.BytesIO(b""), hdrs, req.full_url, 302)
                r.msg = "Found"
            else:
                r = urllib.response.addinfourl(io.BytesIO(ok), hdrs, req.full_url, 200)
                r.msg = "OK"
            return r

        def plain_urlopen(req, timeout=None):
            # tests/__init__.py 把 urllib.request.urlopen 换成了直接报错；这里换回「普通的 urlopen」，
            # 看行情源自己用的那条路跟不跟跳转。
            return urllib.request.build_opener().open(req, timeout=timeout)

        with mock.patch.object(urllib.request.HTTPHandler, "http_open", fake_http_open), \
                mock.patch.object(tencent.urllib.request, "urlopen", plain_urlopen):
            with self.assertRaises(urllib.error.HTTPError):
                tencent.TencentFeed().quotes([A])
        self.assertTrue(seen)
        self.assertNotIn(self.LOCATION, seen)
        self.assertTrue(all(u.startswith("http://qt.gtimg.cn/q=") for u in seen), seen)
