# -*- coding: utf-8 -*-
"""可选的同花顺行情源（feeds/ths.py，config.json 写 "feed": "ths"）。

不联网：出门那一步（ths._open）换成假的，回包照真接口的形状编（{code, message, request_id, data:{timestamp, item:[…]}}）。
代码和名字是编的（605999 示例甲、300999 示例创、688999 示例科、569999 示例ETF、159999 示例深ETF），不对应真股票。
key 也是编的；每个测试最后都查一遍：key 只出现在请求头里，不进 URL、报错、缓存文件、标准错误。
"""
import http.client
import io
import json
import os
import socket
import urllib.error
import urllib.parse
import urllib.request
import urllib.response
from contextlib import redirect_stderr
from datetime import datetime
from unittest import mock

from ashare_sim import commands, config, quotes, rules
from ashare_sim.feeds import load_board_feed, load_feed, ths
from ashare_sim.feeds.tencent import TencentFeed
from .fakes import CST, SimCase

KEY = "fake-key-SECRET-7f3a9c"
REAL_OPEN = ths._open
SH, CY, KC, ETF, ETF_SZ = "605999", "300999", "688999", "569999", "159999"
NAMES = {SH: "示例甲", CY: "示例创", KC: "示例科", ETF: "示例ETF", ETF_SZ: "示例深ETF"}


def ms(text):
    return int(datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=CST).timestamp() * 1000)


def item(thscode, last, prev, open=None, high=None, low=None, volume=1000000, pct=None):
    return {"thscode": thscode, "ticker": thscode[:6], "volume": volume, "turnover": volume * last,
            "last_price": last, "price_change": round(last - prev, 3),
            "price_change_ratio_pct": pct if pct is not None else (last / prev - 1) * 100,
            "open_price": last if open is None else open, "high_price": max(last, prev) if high is None else high,
            "low_price": min(last, prev) if low is None else low, "prev_price": prev}


def ok(data):
    return {"code": 0, "message": "success", "request_id": "abc123", "data": data}


def err(code, message):
    return {"code": code, "message": message, "request_id": "req-9", "data": None}


class FakeHTTP:
    """按路径回编好的包。replies[路径] 是一个列表：依次回，回到最后一个就一直回它。
    一项可以是 dict（HTTP 200 + JSON）、("http", 状态码) 或一个异常。"""

    def __init__(self):
        self.calls = []
        self.replies = {}

    def set(self, path, *replies):
        self.replies[path] = list(replies)

    def __call__(self, req, timeout):
        u = urllib.parse.urlsplit(req.full_url)
        self.calls.append({"path": u.path[len("/api"):], "query": dict(urllib.parse.parse_qsl(u.query)),
                           "url": req.full_url, "key": req.get_header("X-api-key"),
                           "ua": req.get_header("User-agent"), "timeout": timeout})
        path = u.path[len("/api"):]
        if path not in self.replies:
            r = err(3001, "Target not found")
        else:
            q = self.replies[path]
            r = q.pop(0) if len(q) > 1 else q[0]
        if isinstance(r, BaseException):
            raise r
        if isinstance(r, tuple):
            raise urllib.error.HTTPError(req.full_url, r[1], "x", {}, io.BytesIO(b"{}"))
        body = json.dumps(r).encode("utf-8")
        return urllib.response.addinfourl(io.BytesIO(body), {}, req.full_url, 200)

    def paths(self):
        return [c["path"] for c in self.calls]


class ThsCase(SimCase):
    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(ths.ENV_KEY, None)
        os.environ[ths.ENV_KEY] = KEY
        self.http = FakeHTTP()
        self.sleeps = []
        for p in (mock.patch.object(ths, "_open", self.http),
                  mock.patch.object(ths, "_sleep", self.sleeps.append)):
            p.start()
            self.addCleanup(p.stop)
        self.ts = ms("2026-12-07 10:00:00")
        self.meta_all()
        self.ths = ths.ThsFeed()

    def meta_all(self):
        """tickers/search：按 q 回那一只（真接口一次只查一个词）。self._meta 里删掉的就查不到。"""
        self.http.set("/meta/tickers/search", ok({"timestamp": self.ts, "item": []}))
        self._meta = {c: {"thscode": ths.thscode(c), "ticker": c, "name": n,
                          "exchange": ths.thscode(c)[-2:],
                          "asset_type": "fund-etf" if rules.is_etf(c) else "a-share",
                          "currency": "CNY", "list_date": None if rules.is_etf(c) else "2020-01-02"}
                      for c, n in NAMES.items()}
        orig = self.http.__call__

        def routed(req, timeout):
            u = urllib.parse.urlsplit(req.full_url)
            if u.path == "/api/meta/tickers/search":
                q = dict(urllib.parse.parse_qsl(u.query)).get("q", "")
                hit = [m for m in self._meta.values() if m["thscode"] == q]
                self.http.replies["/meta/tickers/search"] = [ok({"timestamp": self.ts, "item": hit})]
            return orig(req, timeout)
        ths._open = routed          # setUp 里的 patch 结束时还原

    def stocks(self, *items, ts=None):
        self.http.set("/a-share/prices/snapshot", ok({"timestamp": ts or self.ts, "total": 5000, "item": list(items)}))

    def funds(self, *items, ts=None):
        self.http.set("/fund/market/snapshot", ok({"timestamp": ts or self.ts, "item": list(items)}))

    def assert_no_key_anywhere(self, *texts):
        for t in texts:
            self.assertNotIn(KEY, t or "")
        for c in self.http.calls:
            self.assertNotIn(KEY, c["url"])
        for root, _dirs, files in os.walk(self.home):
            for f in files:
                with open(os.path.join(root, f), "rb") as fh:
                    self.assertNotIn(KEY.encode(), fh.read(), f)


class TestCodes(ThsCase):
    def test_suffix(self):
        self.assertEqual(ths.thscode(SH), "605999.SH")
        self.assertEqual(ths.thscode(KC), "688999.SH")
        self.assertEqual(ths.thscode(CY), "300999.SZ")
        self.assertEqual(ths.thscode("002999"), "002999.SZ")
        self.assertEqual(ths.thscode(ETF), "569999.SH")
        self.assertEqual(ths.thscode(ETF_SZ), "159999.SZ")

    def test_stocks_and_etfs_go_to_their_own_endpoints(self):
        self.stocks(item("605999.SH", 10.5, 10.0), item("300999.SZ", 20.0, 20.0))
        self.funds(item("569999.SH", 0.600, 0.579), item("159999.SZ", 1.234, 1.2))
        got = self.ths.quotes([SH, ETF, CY, ETF_SZ])
        self.assertEqual(set(got), {SH, CY, ETF, ETF_SZ})
        snap = [c for c in self.http.calls if c["path"] == "/a-share/prices/snapshot"]
        fund = [c for c in self.http.calls if c["path"] == "/fund/market/snapshot"]
        self.assertEqual(snap[0]["query"], {"thscodes": "605999.SH,300999.SZ"})
        self.assertEqual(fund[0]["query"], {"thscode": "569999.SH,159999.SZ"})    # 基金这个接口参数名是单数
        for c in self.http.calls:
            self.assertTrue(c["url"].startswith("https://fuyao.aicubes.cn/api/"), c["url"])
            self.assertEqual(c["key"], KEY)
            self.assertTrue(c["ua"])
        self.assert_no_key_anywhere()

    def test_bad_codes_never_go_out(self):
        self.stocks(item("605999.SH", 10.0, 10.0))
        got = self.ths.quotes([SH, "605999/../x", "605999\r\nHost: x", "sh605999", "６０５９９９", "830999"])
        self.assertEqual(list(got), [SH])
        for c in self.http.calls:
            if c["path"] != "/meta/tickers/search":
                self.assertEqual(c["query"].get("thscodes"), "605999.SH")

    def test_all_bad_means_no_request(self):
        self.assertEqual(self.ths.quotes(["abc", "830999"]), {})
        self.assertEqual(self.http.calls, [])


class TestParse(ThsCase):
    def test_fields_like_tencent(self):
        self.stocks(item("605999.SH", 10.5, 10.0, open=10.1, high=10.6, low=9.9, pct=5.0))
        q = self.ths.quotes([SH])[SH]
        self.assertEqual(q["code"], SH)
        self.assertEqual(q["name"], "示例甲")                     # 快照不带名字，从 tickers/search 补
        self.assertEqual((q["price"], q["prev_close"], q["open"], q["high"], q["low"]), (10.5, 10.0, 10.1, 10.6, 9.9))
        self.assertEqual(q["change_pct"], 5.0)
        self.assertEqual((q["limit_up"], q["limit_down"]), (11.0, 9.0))
        self.assertEqual(q["status"], "")
        self.assertEqual(q["time"], "2026-12-07 10:00:00")
        self.assertIsNone(rules.untradable(q))

    def test_limits_by_board_round_half_up(self):
        self.stocks(item("605999.SH", 10.0, 10.05), item("300999.SZ", 20.0, 20.05), item("688999.SH", 140.0, 143.69))
        self.funds(item("569999.SH", 0.580, 0.575))
        got = self.ths.quotes([SH, CY, KC, ETF])
        self.assertEqual((got[SH]["limit_up"], got[SH]["limit_down"]), (11.06, 9.05))       # 11.055 → 11.06，9.045 → 9.05
        self.assertEqual((got[CY]["limit_up"], got[CY]["limit_down"]), (24.06, 16.04))      # 创业板 20%
        self.assertEqual((got[KC]["limit_up"], got[KC]["limit_down"]), (172.43, 114.95))    # 科创板 20%
        self.assertEqual((got[ETF]["limit_up"], got[ETF]["limit_down"]), (0.633, 0.518))    # ETF 10%，三位小数（0.5175 → 0.518）

    def test_new_listing_has_no_limits(self):
        self._meta[CY]["list_date"] = "2026-12-03"      # 12/3、12/4、12/7：上市第 3 个交易日
        self._meta[SH]["list_date"] = "2026-11-30"      # 11/30 起第 6 个交易日：有涨跌停了
        self.stocks(item("300999.SZ", 30.0, 25.0), item("605999.SH", 10.0, 10.0))
        got = self.ths.quotes([CY, SH])
        self.assertEqual((got[CY]["limit_up"], got[CY]["limit_down"]), (0.0, 0.0))
        self.assertEqual(got[SH]["limit_up"], 11.0)

    def test_move_beyond_the_limit_means_no_limit(self):
        """没拿到上市日期（tickers/search 失败）也别编一个涨停价出来卡住它：涨跌幅已经超过板块限制的，当没有限制。"""
        self.http.set("/a-share/prices/snapshot", ok({"timestamp": self.ts, "item": [item("605999.SH", 14.0, 10.0)]}))
        self._meta.pop(SH)
        q = self.ths.quotes([SH])[SH]
        self.assertEqual((q["limit_up"], q["limit_down"]), (0.0, 0.0))

    def test_no_trades_means_no_open(self):
        """今天一笔没成交（停牌、或者还没开盘）：开高低当 0，跟腾讯源一样，引擎就不拿它成交。"""
        self.stocks(item("605999.SH", 10.0, 10.0, open=10.0, volume=0))
        q = self.ths.quotes([SH])[SH]
        self.assertEqual((q["open"], q["high"], q["low"]), (0.0, 0.0, 0.0))
        self.assertEqual(rules.untradable(q), "今天没有开盘价")

    def test_null_price_falls_back_to_prev_close(self):
        it = item("605999.SH", 10.0, 9.8)
        it.update(last_price=None, open_price=None, high_price=None, low_price=None, volume=0)
        self.stocks(it)
        q = self.ths.quotes([SH])[SH]
        self.assertEqual((q["price"], q["open"]), (9.8, 0.0))
        self.assertIsNotNone(rules.untradable(q))

    def test_garbage_items_are_skipped(self):
        self.stocks(item("605999.SH", 10.0, 10.0), {"thscode": "300999.SZ", "last_price": "x", "prev_price": None},
                    {"thscode": "../x.SH", "last_price": 1, "prev_price": 1}, item("600000.SH", 9.0, 9.0))
        self.assertEqual(list(self.ths.quotes([SH, CY])), [SH])          # 没问的代码回来了也不要

    def test_unknown_codes_are_just_missing(self):
        self.http.set("/a-share/prices/snapshot", err(3001, "Target not found"))
        self.http.set("/fund/market/snapshot", err(3001, "Fund not found"))
        self.assertEqual(self.ths.quotes([SH, ETF]), {})

    def test_stale_timestamp_is_kept(self):
        self.stocks(item("605999.SH", 10.0, 10.0), ts=ms("2026-12-04 15:00:03"))
        q = self.ths.quotes([SH])[SH]
        self.assertEqual(q["time"], "2026-12-04 15:00:03")
        self.assertIn("不是今天", rules.untradable(q))

    def test_indices(self):
        self.http.set("/a-share-index/prices/snapshot", ok({"timestamp": self.ts, "total": 2, "item": [
            dict(item("000001.SH", 3632.59, 3629.1, pct=0.096167), ticker="1A0001"),
            item("399006.SZ", 2322.6409, 2316.9576, pct=0.245291)]}))
        got = self.ths.indices()
        call = [c for c in self.http.calls if c["path"] == "/a-share-index/prices/snapshot"][0]
        self.assertEqual(call["query"], {"thscodes": "000001.SH,399006.SZ"})
        self.assertEqual(set(got), {"sh000001", "sz399006"})
        self.assertEqual(got["sh000001"]["price"], 3632.59)
        self.assertEqual(got["sh000001"]["prev_close"], 3629.1)
        self.assertEqual(got["sh000001"]["change_pct"], 0.1)
        self.assertEqual(got["sz399006"]["time"], "2026-12-07 10:00:00")
        self.assertTrue(got["sh000001"]["name"])


class TestNames(ThsCase):
    def test_names_are_cached(self):
        self.stocks(item("605999.SH", 10.0, 10.0))
        self.ths.quotes([SH])
        self.ths.quotes([SH])
        self.assertEqual(self.http.paths().count("/meta/tickers/search"), 1)

    def test_meta_failure_does_not_block_quotes(self):
        self.stocks(item("605999.SH", 10.0, 10.0))
        self._meta.clear()
        q = self.ths.quotes([SH])[SH]
        self.assertEqual(q["name"], SH)            # 名字拿不到就先用代码
        self.assertEqual(q["limit_up"], 11.0)

    def test_meta_rate_limit_is_not_retried(self):
        self.stocks(item("605999.SH", 10.0, 10.0))

        def limited(req, timeout):
            if "/meta/" in req.full_url:
                raise urllib.error.HTTPError(req.full_url, 429, "x", {}, io.BytesIO(b""))
            return self.http(req, timeout)
        with mock.patch.object(ths, "_open", limited):
            q = self.ths.quotes([SH, CY])
        self.assertEqual(q[SH]["name"], SH)
        self.assertEqual(self.sleeps, [])


class TestKey(ThsCase):
    def test_no_key_is_a_clear_error_not_tencent(self):
        os.environ.pop(ths.ENV_KEY)
        with mock.patch("ashare_sim.feeds.tencent._open") as tencent_open:
            with self.assertRaises(ths.ThsError) as cm:
                self.ths.quotes([SH])
            with self.assertRaises(ths.ThsError):
                self.ths.indices()
        tencent_open.assert_not_called()
        self.assertEqual(self.http.calls, [])
        msg = str(cm.exception)
        self.assertIn("HITHINK_FINANCE_API_KEY", msg)
        self.assertIn("ths_api_key", msg)
        self.assertIn("fuyao.aicubes.cn/admin", msg)

    def test_key_from_config_json(self):
        os.environ.pop(ths.ENV_KEY)
        config.configure(ths_api_key=KEY)
        self.stocks(item("605999.SH", 10.0, 10.0))
        self.assertIn(SH, self.ths.quotes([SH]))
        self.assertEqual(self.http.calls[0]["key"], KEY)

    def test_env_wins_over_config(self):
        config.configure(ths_api_key="other-key")
        self.stocks(item("605999.SH", 10.0, 10.0))
        self.ths.quotes([SH])
        self.assertTrue(all(c["key"] == KEY for c in self.http.calls))

    def test_key_with_newline_is_refused(self):
        os.environ[ths.ENV_KEY] = "abc\r\nX-Evil: 1"
        with self.assertRaises(ths.ThsError) as cm:
            self.ths.quotes([SH])
        self.assertEqual(self.http.calls, [])
        self.assertNotIn("abc", str(cm.exception))

    def test_rejected_key(self):
        self.http.set("/a-share/prices/snapshot", err(2003, "Invalid or revoked API key"))
        with self.assertRaises(ths.ThsError) as cm:
            self.ths.quotes([SH])
        self.assertIn("2003", str(cm.exception))
        self.assertIn("key", str(cm.exception))
        self.assertEqual(self.http.paths().count("/a-share/prices/snapshot"), 1)      # 认证错不重试
        self.assert_no_key_anywhere(str(cm.exception))


class TestRateLimitAndNetwork(ThsCase):
    def test_429_backs_off_then_succeeds(self):
        self.http.set("/a-share/prices/snapshot", ("http", 429), ("http", 429),
                      ok({"timestamp": self.ts, "item": [item("605999.SH", 10.0, 10.0)]}))
        self.assertIn(SH, self.ths.quotes([SH]))
        self.assertEqual(len(self.sleeps), 2)
        self.assertLess(self.sleeps[0], self.sleeps[1])          # 越等越久

    def test_4001_gives_up_with_clear_message(self):
        self.http.set("/a-share/prices/snapshot", err(4001, "rate limited"))
        with self.assertRaises(ths.ThsRateLimited) as cm:
            self.ths.quotes([SH])
        self.assertEqual(self.http.paths().count("/a-share/prices/snapshot"), 1 + ths.RETRIES)
        self.assertEqual(len(self.sleeps), ths.RETRIES)
        self.assertIn("限流", str(cm.exception))
        self.assertLessEqual(sum(self.sleeps), ths.BUDGET)
        self.assert_no_key_anywhere(str(cm.exception))

    def test_5xx_is_retried(self):
        self.http.set("/a-share/prices/snapshot", ("http", 502), err(5001, "upstream"),
                      ok({"timestamp": self.ts, "item": [item("605999.SH", 10.0, 10.0)]}))
        self.assertIn(SH, self.ths.quotes([SH]))
        self.assertEqual(len(self.sleeps), 2)

    def test_not_ready(self):
        self.http.set("/a-share/prices/snapshot", err(3002, "not ready"))
        with self.assertRaises(ths.ThsError) as cm:
            self.ths.quotes([SH])
        self.assertIn("还没准备好", str(cm.exception))

    def test_connection_refused(self):
        self.http.set("/a-share/prices/snapshot", urllib.error.URLError(ConnectionRefusedError(61, "refused")))
        with self.assertRaises(ths.ThsError) as cm:
            self.ths.quotes([SH])
        self.assertIn("连不上", str(cm.exception))
        self.assert_no_key_anywhere(str(cm.exception))

    def test_timeout_is_not_retried(self):
        self.http.set("/a-share/prices/snapshot", socket.timeout("timed out"))
        with self.assertRaises(ths.ThsError) as cm:
            self.ths.quotes([SH])
        self.assertIn("超时", str(cm.exception))
        self.assertEqual(self.http.paths().count("/a-share/prices/snapshot"), 1)

    def test_garbage_body(self):
        def junk(req, timeout):
            if "/meta/" in req.full_url:
                return self.http(req, timeout)
            return urllib.response.addinfourl(io.BytesIO(b"<html>502</html>"), {}, req.full_url, 200)
        with mock.patch.object(ths, "_open", junk):
            with self.assertRaises(ths.ThsError) as cm:
                self.ths.quotes([SH])
        self.assertIn("看不懂", str(cm.exception))

    def test_redirect_is_not_followed(self):
        """跟了跳转，key 会跟着请求头一起去别的地方。这里走真的 _open（只把 HTTPS 那一层换成假的）。"""
        seen = []

        def fake_https_open(handler, req):
            seen.append((req.full_url, req.get_header("X-api-key")))
            hdrs = http.client.HTTPMessage()
            hdrs["Location"] = "https://evil.example/steal"
            r = urllib.response.addinfourl(io.BytesIO(b""), hdrs, req.full_url, 302)
            r.msg = "Found"
            return r
        with mock.patch.object(ths, "_open", REAL_OPEN), \
                mock.patch.object(urllib.request.HTTPSHandler, "https_open", fake_https_open), \
                mock.patch.dict(os.environ, {"https_proxy": "", "HTTPS_PROXY": "", "all_proxy": "", "ALL_PROXY": ""}):
            with self.assertRaises(ths.ThsError) as cm:
                self.ths.quotes([SH])
        self.assertEqual(len(seen), 1)
        self.assertTrue(seen[0][0].startswith("https://fuyao.aicubes.cn/api/a-share/prices/snapshot?"))
        self.assertIn("302", str(cm.exception))
        self.assert_no_key_anywhere(str(cm.exception))


class TestLoadAndEngine(ThsCase):
    def write_config(self, obj):
        with open(os.path.join(self.home, "config.json"), "w", encoding="utf-8") as f:
            json.dump(obj, f)

    def test_load_by_name(self):
        self.assertIsInstance(load_feed("ths"), ths.ThsFeed)
        self.assertIsInstance(load_feed(""), TencentFeed)             # 默认还是腾讯
        with self.assertRaises(ValueError) as cm:
            load_board_feed("ths")
        self.assertIn("board_feed", str(cm.exception))

    def test_config_json_switches_one_line(self):
        self.write_config({"feed": "ths"})
        config.reset()
        config.configure(home=self.home, clock=self.clock, boards=self.boards, quote_ttl=0)
        self.assertIsInstance(config.feed(), ths.ThsFeed)

    def test_locked_config_keeps_tencent(self):
        os.environ[config.ENV_LOCKED] = "1"
        self.write_config({"feed": "ths"})
        config.reset()
        config.configure(home=self.home, clock=self.clock)
        self.assertIsInstance(config.feed(), TencentFeed)

    def test_quote_command_end_to_end(self):
        config.configure(feed=self.ths)
        self.stocks(item("605999.SH", 10.5, 10.0, pct=5.0))
        self.open()
        out = self.run_cmd("quote %s" % SH)
        self.assertIn("示例甲(605999) 10.50 +5.00%", out)
        self.assertIn("涨停 11.00 跌停 9.00", out)
        self.assertIn("成交：买入 示例甲(605999) 100股 @10.50", self.run_cmd("buy %s 100" % SH))
        self.assert_no_key_anywhere(out)

    def test_no_key_receipt_says_why(self):
        os.environ.pop(ths.ENV_KEY)
        config.configure(feed=self.ths)
        err_out = io.StringIO()
        with redirect_stderr(err_out):
            quotes.get([SH])
        self.assertIn("HITHINK_FINANCE_API_KEY", quotes.last_error())
        self.assertEqual(self.http.calls, [])

    def test_key_never_leaks_through_errors(self):
        config.configure(feed=self.ths)
        os.environ[config.ENV_HIDE] = "1"
        err_out = io.StringIO()
        for reply in (err(2003, "bad key"), err(4001, "slow down"), ("http", 500),
                      urllib.error.URLError(OSError("refused"))):
            self.http.set("/a-share/prices/snapshot", reply)
            with redirect_stderr(err_out):
                quotes.get([SH])
                out = self.run_cmd("quote %s" % SH)
            self.assert_no_key_anywhere(quotes.last_error(), out)
        self.assert_no_key_anywhere(err_out.getvalue())

    def test_key_not_in_any_repo_file(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for d, _dirs, files in os.walk(root):
            if ".git" in d:
                continue
            for f in files:
                if f.endswith((".py", ".md", ".json", ".js", ".txt")) and f != os.path.basename(__file__):
                    with open(os.path.join(d, f), encoding="utf-8", errors="ignore") as fh:
                        self.assertNotIn(KEY, fh.read())


if __name__ == "__main__":
    import unittest
    unittest.main()
