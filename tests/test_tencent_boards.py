# -*- coding: utf-8 -*-
"""板块、概念、K线的默认来源（feeds/tencent_boards.py）：只连写死的几个地址，机传进来的字只有 6 位代码会进 URL，
板块代码是从回包里拿的、进 URL 前也要验；超时短、回包有上限、不跟跳转。

不联网：把模块里真正出门的那一步 _open 换成假的，按 URL 回编好的回包，顺手记下问过哪些 URL。"""
import io
import json
import unittest
import urllib.error
import urllib.parse
import urllib.request
from unittest import mock

from ashare_sim.feeds import tencent_boards as tb


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def rank_row(code, name, pct, turnover="100"):
    return {"code": code, "name": name, "zdf": str(pct), "turnover": turnover}


def stock_row(code, name, price, pct, turnover):
    return {"code": code, "name": name, "zxj": str(price), "zdf": str(pct), "turnover": str(turnover)}


class OpenCase(unittest.TestCase):
    def setUp(self):
        self.urls, self.timeouts = [], []
        self.routes = {}
        p = mock.patch.object(tb, "_open", self.fake_open)
        p.start()
        self.addCleanup(p.stop)
        self.src = tb.TencentBoards()

    def fake_open(self, url, timeout):
        self.urls.append(url)
        self.timeouts.append(timeout)
        u = urllib.parse.urlsplit(url)
        body = self.routes[(u.hostname, u.path)]
        if callable(body):
            body = body(urllib.parse.parse_qs(u.query), url)
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False)
        if isinstance(body, str):
            body = body.encode("gbk" if u.hostname == "qt.gtimg.cn" else "utf-8")
        return FakeResp(body)

    def parts(self, i=-1):
        return urllib.parse.urlsplit(self.urls[i])

    def query(self, i=-1):
        return urllib.parse.parse_qs(self.parts(i).query)


RANK = ("proxy.finance.qq.com", "/cgi/cgi-bin/rank/pt/getRank")
MEMBERS = ("proxy.finance.qq.com", "/cgi/cgi-bin/rank/hs/getBoardRankList")
QT = ("qt.gtimg.cn", "/q=sh000001,sz399001")


class TestBoards(OpenCase):
    def test_rank_asks_both_ends_over_https(self):
        def rank(q, url):
            rows = [rank_row("pt01999901", "示例行业甲", 2.5), rank_row("pt01999902", "示例行业乙", -1.0)]
            return {"code": 0, "data": {"rank_list": rows if q["direct"] == ["down"] else rows[::-1],
                                        "total": 2}}
        self.routes[RANK] = rank
        got = self.src.board_rank("hy", 5)
        self.assertEqual([b["name"] for b in got["top"]], ["示例行业甲", "示例行业乙"])
        self.assertEqual([b["name"] for b in got["bottom"]], ["示例行业乙", "示例行业甲"])
        self.assertEqual(got["top"][0], {"code": "pt01999901", "name": "示例行业甲", "pct": 2.5})
        self.assertEqual(len(self.urls), 2)
        for i in range(2):
            self.assertEqual(self.parts(i).scheme, "https")
            self.assertEqual(self.query(i)["board_type"], ["hy"])
            self.assertEqual(self.query(i)["count"], ["5"])
        self.assertEqual({self.query(i)["direct"][0] for i in range(2)}, {"down", "up"})
        self.assertTrue(all(t <= tb.TIMEOUT for t in self.timeouts))

    def test_unknown_kind_is_refused(self):
        with self.assertRaises(ValueError):
            self.src.board_rank("hy&x=1", 5)
        self.assertEqual(self.urls, [])

    def test_bad_rows_and_bad_codes_from_the_reply_are_dropped(self):
        rows = [rank_row("pt01999901", "示例行业甲", 1.0), rank_row("pt01/../x?y=1", "坏代码", 1.0),
                rank_row("pt01999903", "", 1.0), {"code": "pt01999904", "name": "没涨跌幅"},
                rank_row("pt01999905", "示例行业戊", "abc"), "not a dict"]
        self.routes[RANK] = {"code": 0, "data": {"rank_list": rows, "total": 6}}
        self.assertEqual([b["name"] for b in self.src.board_names("hy")], ["示例行业甲"])

    def test_names_are_paged(self):
        def page(q, url):
            off = int(q["offset"][0])
            rows = [rank_row("pt02%06d" % (off + i), "示例概念%d" % (off + i), 0.1) for i in range(min(200, 450 - off))]
            return {"code": 0, "data": {"rank_list": rows, "total": 450}}
        self.routes[RANK] = page
        names = self.src.board_names("gn")
        self.assertEqual(len(names), 450)
        self.assertEqual([self.query(i)["offset"][0] for i in range(len(self.urls))], ["0", "200", "400"])
        self.assertEqual(set(names[0]), {"code", "name"})

    def test_members(self):
        def members(q, url):
            rows = [stock_row("sh609001", "示例甲", 10.5, 3.21, 12345), stock_row("sz009001", "示例乙", 5, -1, 678),
                    stock_row("hk00001", "不是A股", 1, 1, 1), stock_row("sh60900", "短了", 1, 1, 1)]
            return {"code": 0, "data": {"rank_list": rows if q["direct"] == ["down"] else rows[::-1], "total": 42}}
        self.routes[MEMBERS] = members
        got = self.src.board_members("pt01999901", 5)
        self.assertEqual(got["total"], 42)
        self.assertEqual(got["top"][0], {"code": "609001", "name": "示例甲", "price": 10.5, "pct": 3.21,
                                         "amount": 123450000.0})
        self.assertEqual([m["code"] for m in got["top"]], ["609001", "009001"])
        self.assertEqual(self.query()["board_code"], ["pt01999901"])
        self.assertEqual(self.parts().scheme, "https")

    def test_board_code_is_checked_before_going_out(self):
        for bad in ("pt01/../x", "pt01?a=1", "../../etc", "", None, "pt01999901&count=9999", "PT01999901x" * 3):
            with self.assertRaises(ValueError, msg=bad):
                self.src.board_members(bad, 5)
        self.assertEqual(self.urls, [])

    def test_turnover_from_both_markets(self):
        self.routes[QT] = ('v_sh000001="1~上证~000001~' + "~".join(["0"] * 34) + '~40000000~";\n'
                           'v_sz399001="51~深成~399001~' + "~".join(["0"] * 34) + '~50000000~";\n')
        self.assertEqual(self.src.turnover(), {"amount": 9.0e11})
        self.assertEqual(self.parts().scheme, "http")

    def test_turnover_needs_both(self):
        self.routes[QT] = 'v_sh000001="1~上证~000001~' + "~".join(["0"] * 34) + '~4000000~";\n'
        with self.assertRaises(ValueError):
            self.src.turnover()

    def test_error_code_in_reply_raises(self):
        self.routes[RANK] = {"code": 1619377101, "msg": "参数错误"}
        with self.assertRaises(ValueError):
            self.src.board_rank("hy", 5)


PLATES = ("proxy.finance.qq.com", "/ifzqgtimg/appstock/app/stockinfo/plateNew")


class TestPlates(OpenCase):
    def test_plates_and_name(self):
        self.routes[PLATES] = {"code": 0, "data": {
            "plate": [{"code": "01999911", "level": "2", "name": "示例行业甲Ⅱ"},
                      {"code": "01999901", "level": "1", "name": "示例行业甲"}],
            "concept": [{"id": "02999901", "name": "示例概念甲"}, {"id": "x", "name": ""}, "bad"],
            "area": [{"name": "示例地区"}]}}
        self.routes[("qt.gtimg.cn", "/q=sh609001")] = 'v_sh609001="1~示例甲~609001~10.00~";\n'
        got = self.src.stock_plates("609001")
        self.assertEqual(got, {"name": "示例甲", "industry": ["示例行业甲", "示例行业甲Ⅱ"],
                               "concept": ["示例概念甲"]})
        self.assertEqual(urllib.parse.parse_qs(urllib.parse.urlsplit(self.urls[0]).query), {"code": ["sh609001"]})
        self.assertEqual(urllib.parse.urlsplit(self.urls[0]).scheme, "https")

    def test_unknown_stock(self):
        self.routes[PLATES] = {"code": 0, "data": {"plate": None}}
        self.assertIsNone(self.src.stock_plates("009001"))
        self.assertEqual(urllib.parse.parse_qs(urllib.parse.urlsplit(self.urls[0]).query), {"code": ["sz009001"]})

    def test_name_is_optional(self):
        self.routes[PLATES] = {"code": 0, "data": {"plate": [{"level": "1", "name": "示例行业甲"}]}}
        self.routes[("qt.gtimg.cn", "/q=sh609001")] = 'v_pv_none_match="1";\n'
        self.assertEqual(self.src.stock_plates("609001"), {"name": "", "industry": ["示例行业甲"], "concept": []})

    def test_code_is_checked_before_going_out(self):
        for bad in ("60900", "6090011", "60900a", "sh609001", "609001&x=1", "６０９００１", None, 609001):
            with self.assertRaises(ValueError, msg=repr(bad)):
                self.src.stock_plates(bad)
        self.assertEqual(self.urls, [])


KLINE = ("web.ifzq.gtimg.cn", "/appstock/app/fqkline/get")


class TestDailyBars(OpenCase):
    def reply(self, sym, rows, key="qfqday", name="示例甲"):
        return {"code": 0, "msg": "", "data": {sym: {key: rows, "qt": {sym: ["1", name, sym[2:]]}}}}

    def test_bars_url_and_parsing(self):
        rows = [["2026-12-04", "10.000", "10.100", "10.200", "9.900", "123456.000"],
                ["2026-12-07", "10.10", "10.30", "10.40", "10.00", "234567"], ["bad"], "x"]
        self.routes[KLINE] = self.reply("sh609001", rows)
        got = self.src.daily_bars("609001", 80)
        self.assertEqual(got["name"], "示例甲")
        self.assertEqual(got["bars"], [
            {"date": "2026-12-04", "open": 10.0, "close": 10.1, "high": 10.2, "low": 9.9, "volume": 123456.0},
            {"date": "2026-12-07", "open": 10.1, "close": 10.3, "high": 10.4, "low": 10.0, "volume": 234567.0}])
        u = urllib.parse.urlsplit(self.urls[0])
        self.assertEqual(u.scheme, "https")
        self.assertEqual(urllib.parse.parse_qs(u.query), {"param": ["sh609001,day,,,80,qfq"]})
        self.assertIn("%2C", u.query)                       # 逗号也编码

    def test_index_bars(self):
        """上证是 sh000001，不能照个股的规矩拼成 sz000001；只认那两个指数。"""
        self.routes[KLINE] = self.reply("sh000001", [["2026-12-07", "3000", "3010.5", "3020", "2990", "1"]], key="day")
        self.assertEqual(self.src.index_bars("sh000001", 5)["bars"][0]["close"], 3010.5)
        self.assertEqual(urllib.parse.parse_qs(urllib.parse.urlsplit(self.urls[0]).query)["param"],
                         ["sh000001,day,,,5,qfq"])
        with self.assertRaises(ValueError):
            self.src.index_bars("sh609001", 5)

    def test_star_market_volume_is_in_shares(self):
        """这个接口科创板（688/689）的量给的是股，别的是手：统一成手。"""
        self.routes[KLINE] = self.reply("sh689901", [["2026-12-07", "1", "1", "1", "1", "500000"]], key="day")
        self.assertEqual(self.src.daily_bars("689901", 5)["bars"][0]["volume"], 5000.0)

    def test_unknown_stock(self):
        self.routes[KLINE] = {"code": 0, "msg": "param error", "data": []}
        self.assertIsNone(self.src.daily_bars("009001", 5))
        self.routes[KLINE] = self.reply("sz009001", [])
        self.assertIsNone(self.src.daily_bars("009001", 5))

    def test_code_is_checked_and_count_clamped(self):
        for bad in ("60900", "sh609001", "609001,week", "609001&x=1", None):
            with self.assertRaises(ValueError, msg=repr(bad)):
                self.src.daily_bars(bad, 5)
        self.assertEqual(self.urls, [])
        self.routes[KLINE] = self.reply("sh609001", [])
        self.src.daily_bars("609001", 99999)
        self.assertEqual(urllib.parse.parse_qs(urllib.parse.urlsplit(self.urls[0]).query)["param"],
                         ["sh609001,day,,,%d,qfq" % tb.KLINE_MAX])


class TestGuards(OpenCase):
    def test_only_the_fixed_hosts(self):
        dl = tb._Deadline(5)
        for url in ("https://evil.example/x", "https://proxy.finance.qq.com.evil.example/x",
                    "http://proxy.finance.qq.com/cgi/cgi-bin/rank/pt/getRank",      # 写死的是 https
                    "https://web.ifzq.gtimg.cn:8443/x", "https://u:p@proxy.finance.qq.com/x",
                    "file:///etc/passwd", "ftp://qt.gtimg.cn/q=x", "https://qt.gtimg.cn/q=x"):
            with self.assertRaises(ValueError, msg=url):
                self.src._get(url, dl)
        self.assertEqual(self.urls, [])

    def test_reply_size_is_capped(self):
        self.routes[RANK] = b"x" * (tb.MAX_BYTES + 10)
        with self.assertRaises(ValueError):
            self.src.board_rank("hy", 5)

    def test_out_of_time_does_not_go_out(self):
        dl = tb._Deadline(0)
        with self.assertRaises(TimeoutError):
            self.src._get(tb.RANK + "?board_type=hy", dl)
        self.assertEqual(self.urls, [])

    def test_redirects_are_not_followed(self):
        h = tb._NoRedirect()
        req = urllib.request.Request("https://proxy.finance.qq.com/x")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            h.redirect_request(req, None, 302, "Found", {}, "https://evil.example/")
        self.assertNotIn("evil", str(cm.exception))


class TestTimeoutAndRetry(OpenCase):
    """日K接口首调偶尔超时：单次放宽到 TIMEOUT 秒，超时 / 连不上的再试一次（只一次）；
    接口明确拒绝（HTTP 错误码、回包不对、回了错误码）不再试。一次调用合计不超过 BUDGET 秒。"""

    def flaky(self, *errors):
        """前几次按顺序抛 errors 里的异常，之后照常回日线。"""
        todo = list(errors)

        def route(q, url):
            if todo:
                raise todo.pop(0)
            sym = q["param"][0].split(",")[0]
            return {"code": 0, "msg": "", "data": {sym: {
                "qfqday": [["2026-12-07", "10.00", "10.10", "10.20", "9.90", "1000"]],
                "qt": {sym: ["1", "示例甲" if sym == "sh605999" else "示例乙", sym[2:]]}}}}
        self.routes[KLINE] = route

    def test_budget_and_single_timeout(self):
        self.assertGreater(tb.TIMEOUT, 4)                   # 以前 4 秒，日K首调偶尔不够
        self.assertLessEqual(tb.BUDGET, 12)                 # 一次命令合计不超过 12 秒
        self.assertGreaterEqual(tb.BUDGET, 2 * tb.TIMEOUT)  # 第一次超时了，第二次还有整整一次的时间

    def test_timeout_then_ok(self):
        import socket
        for err in (socket.timeout("timed out"), TimeoutError("timed out"),
                    urllib.error.URLError(socket.timeout("timed out")),
                    urllib.error.URLError(ConnectionResetError(54, "reset")), ConnectionRefusedError(61, "refused")):
            self.urls.clear()
            self.flaky(err)
            got = self.src.daily_bars("605999", 5)
            self.assertEqual(got["bars"][0]["close"], 10.1, repr(err))
            self.assertEqual(len(self.urls), 2, repr(err))          # 再试了一次
            self.assertEqual(self.urls[0], self.urls[1])

    def test_only_one_retry(self):
        self.flaky(TimeoutError("timed out"), TimeoutError("timed out"))
        with self.assertRaises(OSError):
            self.src.daily_bars("605999", 5)
        self.assertEqual(len(self.urls), 2)
        self.assertTrue(all(t <= tb.TIMEOUT for t in self.timeouts))

    def test_refusals_are_not_retried(self):
        for err in (urllib.error.HTTPError("https://web.ifzq.gtimg.cn/x", 403, "Forbidden", {}, None),
                    urllib.error.HTTPError("https://web.ifzq.gtimg.cn/x", 502, "Bad Gateway", {}, None)):
            self.urls.clear()
            self.flaky(err)
            with self.assertRaises(urllib.error.HTTPError):
                self.src.daily_bars("605999", 5)
            self.assertEqual(len(self.urls), 1)
        for body in ("不是 JSON", {"code": -1, "msg": "拒绝"}):
            self.urls.clear()
            self.routes[KLINE] = body
            with self.assertRaises(ValueError):
                self.src.daily_bars("605999", 5)
            self.assertEqual(len(self.urls), 1)

    def test_kline_command_rides_through_one_timeout(self):
        """整条路走一遍（假时钟、临时数据目录，出门那一步是假的）：第一次超时，第二次拿到了，K线 照常回；
        两次都不行就说「K线暂时取不到」，失败标记照旧：30 秒内不再出门。"""
        import shutil
        import tempfile
        from ashare_sim import commands, config
        from .fakes import FakeClock, FakeFeed
        home = tempfile.mkdtemp(prefix="ashare-sim-test-")
        self.addCleanup(shutil.rmtree, home, True)
        clock = FakeClock("2026-12-07 10:00")
        config.reset()
        self.addCleanup(config.reset)
        config.configure(home=home, clock=clock, feed=FakeFeed(clock), boards=tb.TencentBoards(), quote_ttl=0)
        self.flaky(TimeoutError("timed out"))
        out = commands.run("alpha", "K线 605999", with_briefing=False)
        self.assertTrue(out.startswith("示例甲(605999) 日线"), out)
        self.assertEqual(len(self.urls), 2)
        self.urls.clear()
        self.flaky(TimeoutError("timed out"), TimeoutError("timed out"))
        out = commands.run("alpha", "K线 689901", with_briefing=False)
        self.assertEqual(out, "K线暂时取不到（TimeoutError），稍后再试。")
        self.assertEqual(len(self.urls), 2)
        self.flaky()
        self.assertEqual(commands.run("alpha", "K线 689901", with_briefing=False), out)   # 失败记着，不出门
        self.assertEqual(len(self.urls), 2)


class TestRealOpenerIsBlockedInTests(unittest.TestCase):
    def test_no_network_in_tests(self):
        """没换 _open 的时候也出不了门（tests/__init__.py 把 socket 连接换成了报错）。"""
        with self.assertRaises(Exception):
            tb.TencentBoards().board_rank("hy", 5)
