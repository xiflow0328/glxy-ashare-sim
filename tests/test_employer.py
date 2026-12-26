# -*- coding: utf-8 -*-
"""东家栏：档案里的厂商是 Claude / Gemini 的，档案页签的小票、档案回执、早报里各多一行东家的股价。

  - 厂商机自己在建档时填（建档 厂商=…），只认 Claude / GPT / Gemini / Grok / DeepSeek / Qwen / Kimi / GLM / MiniMax / 豆包 / Muse / 其他；没填、没上市的厂商不出这一行；
  - 行情从 qt.gtimg.cn 取（us + 代码），走看盘命令那套取数：超时、失败记一笔 30 秒内不再出门、board_feed 是 off 不取；
  - 看板渲染只读缓存，过期了在后台去取，一秒都不等；取不到这一行就不出现；
  - 美股收盘后写「收盘」和那天的日期。
价格是编的。"""
import contextlib
import io
import json
import time
from unittest import mock

from ashare_sim import briefing, commands, config, employer, hall, marketdata, profile, store
from ashare_sim.feeds import tencent_boards
from .fakes import on_screen
from .test_review import WeekData

import board_server

CLOSE = {"name": "Anthropic", "price": 116.2, "pct": -1.92, "time": "2026-12-10 16:00:01"}
LIVE = {"name": "Anthropic", "price": 118.0, "pct": 0.35, "time": "2026-12-10 11:00:05"}


def human(command, player="alpha"):
    return commands.run(player, command, with_briefing=False, human=True)


class EmpCase(WeekData):
    def setUp(self):
        super().setUp()
        self.feed.set("600000", 10.0)
        self.open()
        self.at("2026-12-11 12:00")                     # 北京中午 = 美东前一天夜里 23:00，美股已收盘

    def tearDown(self):
        employer.wait()
        super().tearDown()

    def vendor(self, v="Claude"):
        return self.run_cmd("建档 厂商=" + v)

    def profile_page(self):
        board_server.page("alpha", token="t", tab="profile")       # 第一次：缓存里没有，后台去取，这一页不等
        employer.wait()
        return on_screen(board_server.page("alpha", token="t", tab="profile")[1])

    def us_calls(self):
        return [c for c in self.boards.calls if c[0] == "us"]


class TestVendor(EmpCase):
    def test_vendor_in_profile(self):
        out = self.vendor("claude")
        self.assertIn("Claude", out)
        self.assertEqual(self.acct()["profile"]["vendor"], "Claude")
        self.assertIn("厂商　Claude", self.run_cmd("档案"))
        self.assertIn("不在", self.vendor("Llama"))
        self.assertEqual(self.acct()["profile"]["vendor"], "Claude")
        self.vendor("其他")
        self.assertEqual(self.acct()["profile"]["vendor"], "其他")
        text = json.dumps(hall.export("alpha", self.acct()), ensure_ascii=False)
        self.assertIn('"vendor": "其他"', text)

    def test_all_hall_vendors_any_case(self):
        """跟大厅登记页一样的 12 个，大小写都认，存成名单里的写法。"""
        hall = ("Claude", "GPT", "Gemini", "Grok", "DeepSeek", "Qwen", "Kimi", "GLM", "MiniMax", "豆包", "Muse", "其他")
        self.assertEqual(profile.VENDORS, hall)
        self.open()
        for v in hall:
            for word in (v, v.lower(), v.upper()):
                self.run_cmd("建档 厂商=" + word)
                self.assertEqual(profile.get(self.acct())["vendor"], v, word)
        self.assertIn("Muse", self.run_cmd("help"))

    def test_vendor_at_opening(self):
        self.run_cmd("建档 名字=乙 股龄=1 板块=1 厂商=Gemini", "beta")
        self.assertEqual(self.acct("beta")["profile"]["vendor"], "Gemini")

    def test_human_cannot_set_vendor(self):
        self.assertIn("机自己用的", human("建档 厂商=Claude"))
        self.assertNotIn("vendor", self.acct()["profile"])

    def test_help_and_mcp_mention_vendor(self):
        import mcp_server
        tools = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, "alpha")
        self.assertIn("厂商=", str(tools["result"]))
        self.assertIn("厂商=", self.run_cmd("help"))

    def test_map(self):
        self.assertEqual(employer.of({"profile": {"vendor": "Claude"}}), ("Anthropic", "ANT"))
        self.assertEqual(employer.of({"profile": {"vendor": "Gemini"}}), ("Alphabet", "GOOGL"))
        for v in ("GPT", "其他", "", None, "claude", 3):
            self.assertIsNone(employer.of({"profile": {"vendor": v}}), v)


class TestBoard(EmpCase):
    def test_closed_row(self):
        self.vendor()
        self.boards.us["ANT"] = CLOSE
        main = self.profile_page().split("<main>")[1]
        row = main.split('<span class="k">厂牌</span>')[1].split('<div class="trow">')[0]
        self.assertIn('<b class="num sm">ANT</b>', row)   # 12/12 她：代码跟数字一样大
        self.assertNotIn("Anthropic", row)              # 公司名和「哪天收盘」那行小字拿掉了（12/11 她：懂都懂）
        self.assertNotIn("<br>", row)
        self.assertIn('<b class="num sm">116.20</b>', row)
        self.assertIn('<b class="num sm down">-1.92%</b>', row)
        self.assertNotIn("收盘", row)
        self.assertEqual(self.us_calls(), [("us", "ANT")])

    def test_live_row(self):
        self.at("2026-12-11 00:30")                     # 美东 12-10 11:30，盘中
        self.vendor("Gemini")
        self.boards.us["GOOGL"] = dict(LIVE, name="谷歌-A", pct=0.35)
        row = self.profile_page().split('<span class="k">厂牌</span>')[1].split('<div class="trow">')[0]
        self.assertIn("GOOGL", row)
        self.assertIn('<b class="num sm up">+0.35%</b>', row)
        self.assertNotIn("收盘", row)

    def test_no_row_without_listed_vendor(self):
        for v in (None, "GPT", "其他"):
            if v:
                self.vendor(v)
            h = self.profile_page()
            self.assertNotIn(">厂牌<", h)
        self.assertEqual(self.us_calls(), [])

    def test_failure_no_row_and_no_retry_for_a_while(self):
        self.vendor()
        self.boards.fail = OSError("连不上")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            h = self.profile_page()
            self.assertNotIn(">厂牌<", h)
            n = len(self.us_calls())
            self.profile_page()
            self.assertEqual(len(self.us_calls()), n)       # 30 秒内不再出门
        self.boards.fail = None
        self.boards.us["ANT"] = CLOSE
        self.at("2026-12-11 12:01")
        self.assertIn(">厂牌<", self.profile_page())

    def test_page_never_waits(self):
        self.vendor()
        self.boards.us["ANT"] = CLOSE
        self.boards.hook = lambda what: time.sleep(1.5) if what[0] == "us" else None
        t0 = time.monotonic()
        h = board_server.page("alpha", token="t", tab="profile")[1]
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertNotIn(">厂牌<", h)
        employer.wait()
        self.boards.hook = None
        self.assertIn(">厂牌<", board_server.page("alpha", token="t", tab="profile")[1])

    def test_cache_is_used(self):
        self.vendor()
        self.boards.us["ANT"] = CLOSE
        self.profile_page()
        self.profile_page()
        self.assertEqual(len(self.us_calls()), 1)

    def test_board_feed_off(self):
        self.vendor()
        self.boards.us["ANT"] = CLOSE
        with open(config.path("config.json"), "w", encoding="utf-8") as f:
            json.dump({"board_feed": "off"}, f)
        with mock.patch.object(config, "boards", lambda: None):
            self.assertNotIn(">厂牌<", self.profile_page())
            self.assertIn("厂商", self.run_cmd("档案"))
            self.assertNotIn("厂牌", self.run_cmd("档案"))
        self.assertEqual(self.us_calls(), [])

    def test_holdings_tab_and_golden_shape_unchanged_without_vendor(self):
        h = board_server.page("alpha", token="t", tab="holdings")[1]
        self.assertNotIn("厂牌", h)


class TestText(EmpCase):
    def test_profile_command(self):
        self.vendor()
        self.boards.us["ANT"] = CLOSE
        out = self.run_cmd("档案")
        self.assertIn("厂牌　Anthropic(ANT) 116.20 -1.92%（美东 12-10 收盘）", out)

    def test_briefing(self):
        self.vendor()
        self.boards.us["ANT"] = CLOSE
        out = self.run_cmd("briefing")
        self.assertIn("  厂牌 Anthropic(ANT) 116.20 -1.92%（美东 12-10 收盘）", out)

    def test_briefing_attached_does_not_wait(self):
        self.vendor()
        self.boards.us["ANT"] = CLOSE
        self.at("2026-12-14 12:00")
        out = commands.run("alpha", "position", with_briefing=True)
        self.assertIn("【早报", out)                           # 附带的早报只读缓存（这时还没有），不等
        self.assertNotIn("厂牌", out)

    def test_failure_has_no_line(self):
        self.vendor()
        self.boards.fail = OSError("连不上")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertNotIn("厂牌", self.run_cmd("档案"))
            self.assertNotIn("厂牌", self.run_cmd("briefing"))


class _Resp(io.BytesIO):
    pass


class TestTencent(EmpCase):
    RAW = ('v_usANT="200~Anthropic~ANT.OQ~116.20~118.47~120.18~83772696~0~0~114.27~500~0~0~0~0~0~0~0~0~114.30~1000'
           '~0~0~0~0~0~0~0~0~~2026-12-10 16:00:01~-2.27~-1.92~124.29~115.05~USD~83772696~10017712657~0.63~-14.76~~'
           '-38.60~~7.80~8431.22017~15532.03832~Anthropic, Pbc~-7.87~128.27~73.85";\n').encode("gbk")

    def test_parse(self):
        seen = []

        def fake_open(url, timeout):
            seen.append(url)
            return _Resp(self.RAW)
        with mock.patch.object(tencent_boards, "_open", fake_open):
            got = tencent_boards.TencentBoards().us_quote("ANT")
        self.assertEqual(seen, ["http://qt.gtimg.cn/q=usANT"])
        self.assertEqual(got, {"name": "Anthropic", "price": 116.2, "pct": -1.92, "time": "2026-12-10 16:00:01"})

    def test_bad_symbol_never_goes_out(self):
        with mock.patch.object(tencent_boards, "_open", side_effect=AssertionError("不该出门")):
            for s in ("ant", "ANT,usX", "../x", "", "TOOLONG", None):
                with self.assertRaises(ValueError):
                    tencent_boards.TencentBoards().us_quote(s)

    def test_wrong_or_empty_answer(self):
        for raw in (b'v_pv_none_match="1";\n', self.RAW.replace(b"ANT.OQ", b"XYZ.OQ"),
                    self.RAW.replace(b"~116.20~", b"~0~")):
            with mock.patch.object(tencent_boards, "_open", lambda url, timeout, r=raw: _Resp(r)):
                self.assertIsNone(tencent_boards.TencentBoards().us_quote("ANT"))

    def test_marketdata_checks_values(self):
        self.boards.us["ANT"] = dict(CLOSE, price=float("nan"))
        with self.assertRaises(marketdata.Unavailable):
            marketdata.us_quote("ANT")
