# -*- coding: utf-8 -*-
"""早报、对照表、交易日历、行情解析、MCP 协议。"""
import io
import json
import os
import socket
import unittest
from datetime import date
from unittest import mock

import contextlib
import importlib.util

from ashare_sim import briefing, commands, config, rules, tradecal
from ashare_sim.feeds import tencent
from ashare_sim.feeds.base import INDEX_SH
from . import NetworkBlocked
from .fakes import SimCase, FakeClock

import cli
import mcp_server

GONE = ("daily", "每日一问", "投票", "vote", "这道", "的题")


class TestBriefing(SimCase):
    def test_briefing_in_plain_words(self):
        self.feed.set("600000", 10.0, name="浦发银行")
        self.open()
        self.run_cmd("buy 600000 100")
        # 周二开盘前，行情是周一收盘：10.0 买入，收 10.5
        self.at("2026-12-08 09:00")
        close = "2026-12-07 15:00:00"
        self.feed.set("600000", 10.5, prev_close=10.0, name="浦发银行", time=close)
        self.feed.set_index(INDEX_SH, 3030.0, 3000.0, time=close)
        self.run_cmd("orders")                          # 开盘前有人来过：补记周一收盘
        out = briefing.briefing("alpha")
        self.assertIn("【早报", out)
        self.assertIn("总资产 50,045.00 元，开户以来 +0.09%", out)
        self.assertIn("12-07 那天赚了 45.00 元", out)    # 100 × 0.5 − 5 元佣金
        self.assertIn("大盘（12-07）：上证 +1.00%", out)
        self.assertIn("本周到现在：+0.09%，跑输上证 0.91%（算到 12-07 收盘）", out)
        self.assertIn("手上的票：", out)
        # 成本含 5 元佣金：1005 / 100 = 10.05，10.50 / 10.05 − 1 = 4.48%
        self.assertIn("浦发银行 100 股，现价 10.50（12-07 +5.00%），比买入成本高 4.5%", out)
        for word in GONE + ("对照", "table"):
            self.assertNotIn(word, out)
        self.assertLessEqual(len(out.splitlines()), 10)  # 一屏以内
        self.assertIsNone(briefing.briefing("alpha"))   # 一天一次

    def test_no_week_line_without_enough_rows(self):
        self.open()                                     # 周一上午开户，本周还没有收盘日线
        out = briefing.briefing("alpha")
        self.assertNotIn("本周到现在", out)
        self.assertIn("手上没有票，全是现金。", out)

    def test_old_daily_file_is_ignored(self):
        p = os.path.join(self.home, "daily.json")
        with open(p, "w", encoding="utf-8") as f:
            f.write("{坏的")
        self.feed.set("600000", 10.0)
        self.open()
        self.run_cmd("buy 600000 100")
        out = briefing.briefing("alpha")
        self.assertNotIn("daily.json", out)
        self.assertNotIn("没生成出来", out)
        self.assertNotIn("daily.json", self.run_cmd("position"))
        with open(p, encoding="utf-8") as f:
            self.assertEqual(f.read(), "{坏的")             # 不读、不删、不改
        self.assertFalse([n for n in os.listdir(self.home) if n.startswith("daily.json.corrupt")])

    def test_manual_briefing_shows_the_fill_it_just_reported(self):
        # 试跑时撞到的：限价单在这次调用里成交，同一份回执里的早报却还写「手上没有票」
        self.feed.set("600000", 10.0, name="浦发银行")
        self.open()
        self.run_cmd("buy 600000 100 @9.8")
        self.feed.set("600000", 9.7, prev_close=10.0, name="浦发银行")
        out = self.run_cmd("briefing")
        self.assertIn("有单成交了", out)
        self.assertIn("浦发银行 100 股", out)
        self.assertNotIn("手上没有票", out)

    def test_briefing_attached_to_first_call_only(self):
        self.feed.set("600000", 10.0)
        commands.run("alpha", "建档 名字=alpha 股龄=1 板块=1")   # 建档开户这次就会带上早报
        self.at("2026-12-08 10:00")
        first = commands.run("alpha", "position")
        self.assertIn("【早报", first)
        self.assertNotIn("【早报", commands.run("alpha", "position"))

    def test_no_briefing_without_account(self):
        self.assertIsNone(briefing.briefing("nobody"))


class TestTable(SimCase):
    def test_table_lists_each_machine_with_vs_index(self):
        self.feed.set("600000", 10.0)
        self.open("alpha")
        self.open("beta")
        self.run_cmd("buy 600000 1000", "alpha")
        self.at("2026-12-08 10:00")
        self.feed.set("600000", 11.0, prev_close=10.0)
        self.feed.set_index(INDEX_SH, 3030.0, 3000.0)   # 上证开户以来 +1%
        out = self.run_cmd("table")
        self.assertIn("alpha", out)
        self.assertIn("beta", out)
        self.assertIn("+1.99%", out)                    # (1000 − 5) / 50000
        self.assertIn("+0.99%", out)              # 1.99 − 1.00
        self.assertIn("-1.00%", out)              # 空仓的 beta 跑输上证 1 个百分点

    def test_table_with_one_machine_points_to_review(self):
        self.open("alpha")
        for cmd in ("table", "对照表"):
            self.assertEqual(self.run_cmd(cmd), "这桌只有你一台机，看自己的成绩用 review / position")

    def test_help_keeps_table_line_with_note(self):
        out = self.run_cmd("help")
        line = [x for x in out.splitlines() if x.strip().startswith("table")]
        self.assertEqual(len(line), 1)
        self.assertIn("两台以上", line[0])
        for word in GONE:
            self.assertNotIn(word, out)


class TestCalendar(SimCase):
    def test_sessions_and_holidays(self):
        def st(t):
            return tradecal.session_state(FakeClock(t)())
        self.assertEqual(st("2026-12-07 09:29"), "pre")
        self.assertEqual(st("2026-12-07 11:30"), "am")
        self.assertEqual(st("2026-12-07 11:31"), "noon")
        self.assertEqual(st("2026-12-07 13:00"), "pm")
        self.assertEqual(st("2026-12-07 15:00"), "pm")
        self.assertEqual(st("2026-12-07 15:01"), "closed")
        self.assertEqual(st("2027-01-01 10:00"), "closed")
        self.assertEqual(tradecal.next_trading_day(date(2026, 12, 31)), date(2027, 1, 4))
        self.assertEqual(tradecal.next_trading_day(date(2027, 2, 4)), date(2027, 2, 15))
        self.assertIsNone(tradecal.table_warning(date(2027, 6, 1)))
        self.assertIsNotNone(tradecal.table_warning(date(2028, 1, 3)))

    def test_holidays_txt_extends_table(self):
        with open(self.home + "/holidays.txt", "w", encoding="utf-8") as f:
            f.write("# 自定义\n2026-12-08\n")
        self.assertFalse(tradecal.is_trading_day(date(2026, 12, 8)))

    def test_rules(self):
        self.assertEqual(rules.lot_rule("688001")[1:], (200, 1))
        self.assertEqual(rules.lot_rule("300750")[1:], (100, 1))
        self.assertEqual(rules.lot_rule("600519")[1:], (100, 100))
        self.assertTrue(rules.is_supported("510300"))
        self.assertFalse(rules.is_supported("200002"))     # B 股
        self.assertFalse(rules.is_supported("113050"))     # 可转债
        self.assertEqual(rules.norm_code("sh600519"), "600519")


class TestTencentParser(SimCase):
    @staticmethod
    def _line(sym, code, name, price, prev, open_, t, status=""):
        f = [""] * 50
        f[1], f[2], f[3], f[4], f[5] = name, code, price, prev, open_
        f[30], f[32], f[33], f[34], f[40] = t, "1.00", price, open_, status
        f[47], f[48] = "11.00", "9.00"
        return 'v_%s="%s";' % (sym, "~".join(f))

    def test_parse_without_network(self):
        feed = tencent.TencentFeed()
        payload = "\n".join([
            self._line("sh600000", "600000", "测试一", "10.10", "10.00", "10.00", "20261204150003"),
            self._line("sz000002", "000002", "测试二", "5.00", "5.00", "0.00", "20261120150000", "S"),
        ])
        feed._get = lambda symbols: payload
        qs = feed.quotes(["600000", "000002"])
        self.assertEqual(qs["600000"]["time"], "2026-12-04 15:00:03")
        self.assertEqual(qs["600000"]["limit_up"], 11.0)
        self.assertEqual(qs["000002"]["status"], "S")

    def test_real_feed_is_blocked_in_tests(self):
        with self.assertRaises(NetworkBlocked):
            tencent.TencentFeed().quotes(["600000"])


class TestMcp(SimCase):
    def call(self, method, params=None, rid=1):
        return mcp_server.handle({"jsonrpc": "2.0", "id": rid, "method": method,
                                  "params": params or {}}, "alpha")

    def test_protocol(self):
        init = self.call("initialize", {"protocolVersion": "2025-06-18"})
        self.assertEqual(init["result"]["protocolVersion"], "2025-06-18")
        self.assertIsNone(mcp_server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}, "alpha"))
        names = [t["name"] for t in self.call("tools/list")["result"]["tools"]]
        self.assertEqual(names, ["trade"])
        self.feed.set("600000", 10.0)
        r = self.call("tools/call", {"name": "trade", "arguments": {"command": "open"}})
        self.assertIn("欢迎来到机市", r["result"]["content"][0]["text"])     # 第一次 open 是开户指引
        r = self.call("tools/call", {"name": "trade", "arguments": {"command": "建档 名字=阿尔法 股龄=2 板块=1,2"}})
        self.assertIn("开户成功", r["result"]["content"][0]["text"])
        json.dumps(r, ensure_ascii=False)
        self.assertEqual(self.call("tools/call", {"name": "daily", "arguments": {}})["error"]["code"], -32602)
        self.assertEqual(self.call("nope")["error"]["code"], -32601)
        tools_text = json.dumps(self.call("tools/list")["result"], ensure_ascii=False)
        for word in GONE:
            self.assertNotIn(word, tools_text)

    def test_daily_module_and_cli_entry_are_gone(self):
        self.assertIsNone(importlib.util.find_spec("ashare_sim.daily"))
        self.open()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli.main(["alpha", "daily"])
        self.assertIn("没有 daily 这个命令", buf.getvalue())
        for word in GONE:
            self.assertNotIn(word, cli.__doc__)

    def test_bad_params_get_jsonrpc_errors(self):
        r = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": [1]}, "alpha")
        self.assertEqual(r["error"]["code"], -32602)
        r = mcp_server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": "x"}, "alpha")
        self.assertEqual(r["error"]["code"], -32602)
        r = self.call("tools/call", {"name": "trade", "arguments": ["open"]}, rid=3)
        self.assertEqual((r["id"], r["error"]["code"]), (3, -32602))

    def test_main_loop_survives_invalid_utf8(self):
        ping = json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}).encode()
        stdin = io.BytesIO(b"\xff\xfe{\n" + ping + b"\n")
        stdout = io.StringIO()
        mcp_server.main(["--player", "alpha"], stdin=stdin, stdout=stdout)
        replies = [json.loads(x) for x in stdout.getvalue().splitlines()]
        self.assertEqual(replies[0]["error"]["code"], -32700)
        self.assertEqual(replies[1], {"jsonrpc": "2.0", "id": 7, "result": {}})


class TestCorruptLedger(SimCase):
    def _corrupt(self, name, text='{"alpha": '):
        p = os.path.join(self.home, name)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
        return p

    def _read(self, p):
        with open(p, encoding="utf-8") as f:
            return f.read()

    def test_corrupt_accounts_stops_and_never_overwrites(self):
        self.open()
        p = self._corrupt("accounts.json")
        out = self.run_cmd("open")
        self.assertIn("accounts.json", out)
        self.assertIn("读不出来", out)
        self.assertEqual(self._read(p), '{"alpha": ')
        self.assertIn("accounts.json", self.run_cmd("position"))
        self.assertEqual(self._read(p), '{"alpha": ')
        backups = [n for n in os.listdir(self.home) if n.startswith("accounts.json.corrupt.")]
        self.assertEqual(len(backups), 1)

    def test_corrupt_orders_stops(self):
        self.open()
        p = self._corrupt("orders.json", "[{")
        self.assertIn("orders.json", self.run_cmd("position"))
        self.assertEqual(self._read(p), "[{")

    def test_wrong_type_counts_as_corrupt(self):
        self._corrupt("accounts.json", "[]")
        self.assertIn("accounts.json", self.run_cmd("open"))
        self.assertEqual(self._read(os.path.join(self.home, "accounts.json")), "[]")


class TestPrincipalAndCommands(SimCase):
    def test_return_uses_the_account_own_principal(self):
        self.open()
        config.configure(initial_cash=100000.0)
        self.assertEqual(self.acct()["initial_cash"], 50000.0)
        self.assertIn("（+0.00%）", self.run_cmd("position"))
        self.open("beta")                                # 对照表要两台机：beta 按新本金 10 万开户
        self.assertEqual(self.acct("beta")["initial_cash"], 100000.0)
        self.assertEqual(self.run_cmd("table").count("+0.00%"), 6)   # 两台机的累计、当日、跑赢上证都是 0

    def test_history_needs_positive_ascii_integer(self):
        self.feed.set("600000", 10.0)
        self.open()
        self.run_cmd("buy 600000 100")
        for bad in ("0", "\u00b2", "\u0661", "-1", "abc"):
            self.assertIn("正整数", self.run_cmd("history " + bad))
        self.assertIn("最近 1 笔成交", self.run_cmd("history 3"))

    def test_fees_in_texts_come_from_config(self):
        config.configure(commission_rate=0.0003, stamp_tax_rate=0.001, commission_min=1.0)
        for out in (self.open(), self.run_cmd("help")):
            self.assertIn("佣金万 3（最低 1 元）", out)
            self.assertIn("印花税万 10", out)
            self.assertNotIn("万 2.5", out)


class TestTencentTimeout(unittest.TestCase):
    def test_short_timeout_and_no_sleep(self):
        timeouts, sleeps = [], []

        def fake_open(url, timeout=None):
            timeouts.append(timeout)
            raise socket.timeout("timed out")

        with mock.patch.object(tencent, "_open", fake_open), \
                mock.patch("time.sleep", lambda s: sleeps.append(s)):
            with self.assertRaises(OSError):
                tencent.TencentFeed().quotes(["600000"])
        self.assertEqual(sleeps, [])
        self.assertTrue(timeouts and all(t <= 4 for t in timeouts))
        self.assertLessEqual(len(timeouts), 2)


class TestReadme(unittest.TestCase):
    def test_no_placeholders_left(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        text = ""
        for name in ("README.md", os.path.join("docs", "使用手册.md")):
            with open(os.path.join(here, name), encoding="utf-8") as f:
                text += f.read()
        for placeholder in ("<仓库地址>", "<待填>"):
            self.assertFalse(placeholder in text, placeholder)
