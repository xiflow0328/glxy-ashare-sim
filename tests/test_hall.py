# -*- coding: utf-8 -*-
"""推到大厅（家里这一头）：导出的白名单、设置（hall_url / hall_key）、给人用的命令「推大厅」、
自动推（盘中一有新成交就推、60 秒节流、收盘后兜底一次、失败退避）、出门的规矩（只连 hall_url、https、不跟跳转、8 秒、回包 64KB）、
看板档案页签里的开关。

股票代码和名字都是编的（示例甲、示例乙）。大厅是假的：多数测试注入假的发送函数（hall._post），
出门那几条在 127.0.0.1 上起一个临时 HTTPS 服务，证书是 tests/fixtures/hall/ 里只给测试用的自签证书。"""
import contextlib
import io
import json
import os
import re
import socket
import ssl
import threading
import time
import unittest
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn
from unittest import mock
from urllib.parse import urlencode

from ashare_sim import commands, config, engine, hall, profile, review, store, sweep
from . import loopback_connect
from .fakes import SimCase, on_screen

import board_server

KEY = "hk_test_0123456789abcdef"
URL = "https://hall.example.org"
A, B = "605999", "689901"            # 编的代码：示例甲（主板）、示例乙（科创板）
FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "hall")
CERT, CERT_KEY = os.path.join(FIX, "test_cert.pem"), os.path.join(FIX, "test_key.pem")

TOP = {"v", "machine", "trades", "deposits", "asof"}
MACHINE = {"name", "vendor", "model", "avatar", "age", "sectors", "motto", "opened", "initial_cash"}
TRADE = {"tid", "date", "time", "code", "side", "shares", "price", "fee"}
DEPOSIT = {"date", "amount"}


def human(cmd, player="alpha"):
    return commands.run(player, cmd, with_briefing=False, human=True)


class FakeHall:
    """假的发送函数：记下每次推了什么，按 reply 回；fail 设成异常就抛；gate 设成 Event 就等它。"""

    def __init__(self):
        self.calls = []
        self.reply = (200, b'{"ok":true,"rank":3}')
        self.fail = None
        self.gate = None

    def __call__(self, url, body, headers, timeout):
        self.calls.append({"url": url, "body": json.loads(body.decode("utf-8")), "headers": dict(headers),
                           "timeout": timeout})
        if self.gate is not None:
            self.gate.wait(5)
        if self.fail:
            raise self.fail
        return self.reply


class HallCase(SimCase):
    def setUp(self):
        super().setUp()
        t = mock.patch.object(time, "time", lambda: self.clock().timestamp())   # 成交时刻跟着假时钟
        t.start()
        self.addCleanup(t.stop)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for k in (config.ENV_LOCKED, config.ENV_HIDE, hall.ENV_URL):
            os.environ.pop(k, None)
        self.fake = FakeHall()
        s = mock.patch.object(hall, "_post", self.fake)
        s.start()
        self.addCleanup(s.stop)
        self.later = []                                      # 节流里攒着的那次「过一会儿再推」：记下来，测试自己点
        s = mock.patch.object(hall, "_later", lambda delay, fn: self.later.append((delay, fn)), create=True)
        s.start()
        self.addCleanup(s.stop)
        self.addCleanup(hall.wait)
        self.feed.set(A, 10.0, name="示例甲")
        self.feed.set(B, 50.0, name="示例乙")

    def cfg(self, **kw):
        with open(os.path.join(self.home, "config.json"), "w", encoding="utf-8") as f:
            json.dump(kw, f)

    def setup_machine(self):
        """周一开户买示例甲，周二卖一半、买示例乙。"""
        self.run_cmd("建档 名字=小测 股龄=2 板块=1,3")
        self.run_cmd("宣言 慢慢来")
        self.run_cmd("头像 表情=🐟 底色=蓝")
        self.run_cmd("buy %s 1000" % A)
        self.at("2026-12-08 10:00")
        self.run_cmd("sell %s 500" % A)
        self.run_cmd("buy %s 200" % B)

    def give_deposit(self, amount=10000.0):
        accounts = store.load_ledger(engine.ACCOUNTS, {})
        a = accounts["alpha"]
        a["cash"] += amount
        a.setdefault("deposits", []).append({"date": config.today_str(), "amount": amount, "before": 50000.0,
                                             "at": config.now().isoformat(timespec="seconds"),
                                             "why": "积分兑换 5 分"})
        store.save_json(engine.ACCOUNTS, accounts)

    def payload(self, player="alpha"):
        return hall.export(player, store.load_ledger(engine.ACCOUNTS, {})[player])

    def state(self, player="alpha"):
        return hall.state(player)

    def push_count(self):
        hall.wait()
        return len(self.fake.calls)


# ── 导出 ──

class TestExport(HallCase):
    def test_fields_are_a_whitelist(self):
        self.assertEqual(set(hall.TOP_FIELDS), TOP)
        self.assertEqual(set(hall.MACHINE_FIELDS), MACHINE)
        self.assertEqual(set(hall.TRADE_FIELDS), TRADE)
        self.assertEqual(set(hall.DEPOSIT_FIELDS), DEPOSIT)
        self.setup_machine()
        self.give_deposit()
        p = self.payload()
        self.assertEqual(set(p), TOP)
        self.assertEqual(set(p["machine"]), MACHINE)
        self.assertEqual(len(p["trades"]), 3)
        for t in p["trades"]:
            self.assertEqual(set(t), TRADE)
        self.assertEqual(len(p["deposits"]), 1)
        for d in p["deposits"]:
            self.assertEqual(set(d), DEPOSIT)

    def test_values(self):
        self.setup_machine()
        self.give_deposit()
        p = self.payload()
        self.assertEqual(p["v"], 1)
        self.assertEqual(p["asof"], "2026-12-08T10:00:00+08:00")
        self.assertEqual(p["machine"], {
            "name": "小测", "vendor": "", "model": "", "avatar": {"kind": "emoji", "emoji": "🐟", "bg": "蓝"},
            "age": profile.AGES[1], "sectors": [profile.SECTORS[0], profile.SECTORS[2]], "motto": "慢慢来",
            "opened": "2026-12-07", "initial_cash": 50000.0})
        rows = [{k: v for k, v in t.items() if k != "tid"} for t in p["trades"]]
        self.assertEqual(rows, [
            {"date": "2026-12-07", "time": "10:00:00", "code": A, "side": "buy", "shares": 1000, "price": 10.0, "fee": 5.0},
            {"date": "2026-12-08", "time": "10:00:00", "code": A, "side": "sell", "shares": 500, "price": 10.0, "fee": 7.5},
            {"date": "2026-12-08", "time": "10:00:00", "code": B, "side": "buy", "shares": 200, "price": 50.0, "fee": 5.0},
        ])
        self.assertEqual(p["deposits"], [{"date": "2026-12-08", "amount": 10000.0}])
        json.dumps(p, allow_nan=False)                  # 能原样变成 JSON

    def test_private_things_stay_home(self):
        self.cfg(hall_url=URL, hall_key=KEY, allowance_rate=0.2)
        self.setup_machine()
        self.give_deposit()
        self.run_cmd("纸条 今晚一起吃火锅")
        text = json.dumps(self.payload(), ensure_ascii=False)
        for s in (KEY, "今晚一起吃火锅", self.home, "alpha", "示例甲", "示例乙", "player", "wallet", "allowance",
                  "pnl", "note", "sector_log", "index_base", "frozen", "positions", "before", "积分兑换",
                  "config", "hall_key", "token"):
            self.assertNotIn(s, text)

    def test_tids_are_stable_and_unique(self):
        self.setup_machine()
        one, two = self.payload(), self.payload()
        tids = [t["tid"] for t in one["trades"]]
        self.assertEqual(tids, [t["tid"] for t in two["trades"]])
        self.assertEqual(len(set(tids)), 3)
        for x in tids:
            self.assertRegex(x, r"^[0-9a-f]{16}$")
        sell = [t for t in store.read_jsonl(engine.TRADES) if t["side"] == "sell"][0]
        self.assertEqual(tids[1], sell["tid"])          # 卖出那一行本来就有编号，原样用

    def test_only_this_machine(self):
        self.setup_machine()
        self.run_cmd("建档 名字=别人 股龄=1 板块=2", "beta")
        self.run_cmd("buy %s 300" % A, "beta")
        self.assertEqual(len(self.payload()["trades"]), 3)
        self.assertEqual([t["shares"] for t in self.payload("beta")["trades"]], [300])

    def test_default_avatar_and_old_account(self):
        accounts = {"alpha": engine.new_account("alpha")}
        store.save_json(engine.ACCOUNTS, accounts)
        m = self.payload()["machine"]
        self.assertIsNone(m["avatar"])
        self.assertEqual((m["name"], m["age"], m["sectors"], m["motto"]), ("alpha", "", [], ""))


# ── 成交的 time 落在午休：懒撮合的记账时刻（12/11 安念那一笔） ──

class TestLunchTime(HallCase):
    """家里的撮合是「有人来才撮合」：开盘前排好的单，那天第一次有人调用才记账。安念 12/11 那笔
    （买 100 股 @217.50，time 12:11:46）：217.50 正是那天的开盘价，跟「开盘前排的单、中午才第一次调用」一模一样。
    价是对的（下单以后才出现的开盘价）。12/15 起 time 写这笔在行情上真正能成交的那一刻（这笔是开盘 09:30:00），
    记账那一刻另存 booked_at，不导出（协议第 3 节）。"""
    DAY = "2026-12-11"                    # 周五

    def at_s(self, hms):
        self.clock.t = datetime.strptime("%s %s" % (self.DAY, hms), "%Y-%m-%d %H:%M:%S").replace(tzinfo=config.CST)

    def last_trade(self):
        return self.payload()["trades"][-1]

    def test_queued_market_order_settles_at_lunch_on_open_price(self):
        self.open()
        self.at(self.DAY + " 08:50")
        self.feed.set(A, 216.0, prev_close=216.0, open=0.0, high=0.0, low=0.0, name="示例甲")
        self.assertIn("排队", self.run_cmd("buy %s 100" % A))
        # 上午谁都没来；12:11:46 第一次调用。午休里现价停在上午收盘 214.86，开盘价 217.50
        self.at_s("12:11:46")
        self.feed.set(A, 214.86, prev_close=216.0, open=217.5, high=219.99, low=213.02, name="示例甲")
        out = self.run_cmd("orders")
        self.assertIn("成交", out)
        t = self.last_trade()
        self.assertEqual((t["date"], t["time"], t["side"], t["shares"], t["price"], t["fee"]),
                         (self.DAY, "09:30:00", "buy", 100, 217.5, 5.44))

    def test_preopen_limit_settles_at_lunch(self):
        """开盘前挂的限价单（含「明天」预约）：当天摸到过就成交，开盘价更优按开盘价，成交时刻是开盘那一刻。"""
        self.open()
        self.at(self.DAY + " 08:50")
        self.feed.set(A, 216.0, prev_close=216.0, open=0.0, high=0.0, low=0.0, name="示例甲")
        self.assertIn("挂单", self.run_cmd("buy %s 100 @220" % A))
        self.at_s("12:11:46")
        self.feed.set(A, 214.86, prev_close=216.0, open=217.5, high=219.99, low=213.02, name="示例甲")
        self.run_cmd("orders")
        t = self.last_trade()
        self.assertEqual((t["time"], t["price"]), ("09:30:00", 217.5))

    def test_morning_limit_settles_at_lunch_on_last_morning_price(self):
        """上午挂的限价单，上午没人再来：午休第一次调用按此刻的价（停在上午收盘那一笔）撮合，那个价在挂单以后。"""
        self.open()
        self.at(self.DAY + " 10:00")
        self.feed.set(A, 216.0, prev_close=216.0, open=217.5, name="示例甲")
        self.assertIn("挂单", self.run_cmd("buy %s 100 @215" % A))
        self.at_s("12:05:00")
        self.feed.set(A, 214.86, prev_close=216.0, open=217.5, high=219.99, low=213.02, name="示例甲")
        self.run_cmd("orders")
        t = self.last_trade()
        self.assertEqual((t["time"], t["price"]), ("11:30:00", 214.86))

    def test_orders_placed_at_lunch_never_fill_at_lunch(self):
        """午休里下的单（市价、限价）只认 13:00 以后：午休里怎么调用都不成交。"""
        self.open()
        self.at(self.DAY + " 12:00")
        self.feed.set(A, 214.86, prev_close=216.0, open=217.5, high=219.99, low=213.02, name="示例甲")
        self.assertIn("排队", self.run_cmd("buy %s 100" % A))
        self.assertIn("挂单", self.run_cmd("buy %s 100 @220" % A))
        for hm in ("12:11", "12:59"):
            self.at(self.DAY + " " + hm)
            self.run_cmd("orders")
            self.assertEqual(self.payload()["trades"], [])
        self.at(self.DAY + " 13:01")
        self.run_cmd("orders")
        self.assertEqual([t["time"] for t in self.payload()["trades"]], ["13:01:00", "13:01:00"])

    def test_clock_is_beijing_without_touching_the_machine_zone(self):
        """不改本机时区也验一遍（Windows 没有 time.tzset，上面那条在那儿跑不了）：老流水的时刻就是时间戳按北京时间读出来的那个。"""
        ts = datetime(2026, 12, 11, 12, 11, 46, tzinfo=config.CST).timestamp()
        self.assertEqual(engine.trade_clock({"ts": ts, "date": self.DAY}), "12:11:46")
        self.assertEqual(engine.trade_clock({"ts": ts, "date": self.DAY}),
                         datetime.fromtimestamp(ts, config.CST).strftime("%H:%M:%S"))

    @unittest.skipUnless(hasattr(time, "tzset"), "这台机器没有 time.tzset（Windows）：换时区那条跳过，上面那条不靠它")
    def test_clock_is_beijing_whatever_the_machine_zone(self):
        """本机时区不是北京（比如在美国）：老流水（没有 time）从时间戳算的时刻照样按北京时间写，引擎判交易时段也按北京时间。"""
        ts = datetime(2026, 12, 11, 12, 11, 46, tzinfo=config.CST).timestamp()
        old = os.environ.get("TZ")
        try:
            for tz in ("America/New_York", "UTC", "Asia/Tokyo"):
                os.environ["TZ"] = tz
                time.tzset()
                self.assertEqual(engine.trade_clock({"ts": ts, "date": self.DAY}), "12:11:46")
        finally:
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old
            time.tzset()


# ── 设置 ──

class TestSettings(HallCase):
    def test_defaults_mean_not_configured(self):
        self.assertEqual(config.DEFAULTS["hall_url"], "")
        self.assertEqual(config.DEFAULTS["hall_key"], "")
        url, why = hall.target()
        self.assertIsNone(url)
        self.assertTrue(why)
        self.assertIsNone(hall.key_for("alpha")[0])

    def test_url_must_be_plain_https(self):
        for bad in ("http://hall.example.org", "ftp://hall.example.org", "https://", "hall.example.org",
                    "https://u:p@hall.example.org", "https://hall.example.org/?k=1", "https://hall.example.org/#x",
                    "https://hall example.org", "https://hall.example.org/\n", 123, ["https://x.example"]):
            self.cfg(hall_url=bad)
            url, why = hall.target()
            self.assertIsNone(url, bad)
            self.assertTrue(why, bad)
        self.cfg(hall_url="https://hall.example.org/")
        self.assertEqual(hall.target(), ("https://hall.example.org/hall/push", None))
        self.cfg(hall_url="https://hall.example.org:8443/sub")
        self.assertEqual(hall.target()[0], "https://hall.example.org:8443/sub/hall/push")

    def test_key_shapes(self):
        self.cfg(hall_key=KEY)
        self.assertEqual(hall.key_for("alpha")[0], KEY)
        self.assertEqual(hall.key_for("beta")[0], KEY)
        self.cfg(hall_key={"alpha": KEY})                       # 一桌几台机：每台机一把
        self.assertEqual(hall.key_for("alpha")[0], KEY)
        self.assertIsNone(hall.key_for("beta")[0])
        for bad in ("short", "has space 0123456789", "line\nbreak0123456789", 12345678901, "钥匙钥匙钥匙钥匙钥匙"):
            self.cfg(hall_key=bad)
            key, why = hall.key_for("alpha")
            self.assertIsNone(key, bad)
            self.assertTrue(why)

    def test_locked_config_ignores_hall_url_from_config_json(self):
        self.assertIn("hall_url", config.LOCKED_KEYS)
        self.assertNotIn("hall_key", config.LOCKED_KEYS)
        self.cfg(hall_url=URL, hall_key=KEY)
        os.environ[config.ENV_LOCKED] = "1"
        self.assertIsNone(hall.target()[0])
        self.assertEqual(hall.key_for("alpha")[0], KEY)        # 钥匙照读：它只会发到托管方定的地址
        os.environ[hall.ENV_URL] = "https://hall.host.example"
        self.assertEqual(hall.target()[0], "https://hall.host.example/hall/push")

    def test_env_url_wins(self):
        self.cfg(hall_url=URL)
        os.environ[hall.ENV_URL] = "https://hall.host.example"
        self.assertEqual(hall.target()[0], "https://hall.host.example/hall/push")


# ── 命令 ──

class TestCommand(HallCase):
    REFUSED = "推不推到大厅是机自己定的，家里人在看板档案页签能看到开没开"

    def test_machine_decides(self):
        """推不推到大厅是机自己定的：开 / 关 / 现在 只有机能敲（MCP 和命令行里机的那一头）。"""
        self.assertIn("推大厅", commands.MACHINE_COMMANDS)
        self.assertIn("hall", commands.MACHINE_COMMANDS)
        self.assertNotIn("推大厅", commands.HUMAN_COMMANDS)
        self.assertNotIn("hall", commands.HUMAN_COMMANDS)
        self.open()
        self.cfg(hall_url=URL, hall_key=KEY)
        out = self.run_cmd("推大厅 开")
        self.assertTrue(out.startswith(hall.ON_OK), out)
        self.assertTrue(self.state()["on"])
        self.assertNotIn("给人用的", out)
        out = self.run_cmd("hall off")
        self.assertTrue(out.startswith(hall.OFF_OK), out)
        self.assertFalse(self.state()["on"])

    def test_humans_cannot_switch(self):
        """家里人能看到开没开，但开关不归人：人敲 开 / 关 / 现在 一律被拒，什么都不改、不出门。"""
        self.open()
        self.cfg(hall_url=URL, hall_key=KEY)
        for c in ("推大厅 开", "推大厅 打开", "推大厅 现在", "hall on", "hall now"):
            out = human(c)
            self.assertIn(self.REFUSED, out, c)
            self.assertNotIn(KEY, out)
            self.assertFalse(self.state().get("on"), c)
        self.run_cmd("推大厅 开")
        for c in ("推大厅 关", "推大厅 关掉", "hall off"):
            out = human(c)
            self.assertIn(self.REFUSED, out, c)
            self.assertTrue(self.state()["on"], c)              # 机开着的，人关不掉
        self.assertEqual(self.push_count(), 0)
        os.environ[config.ENV_HIDE] = "1"
        out = human("推大厅 开")
        self.assertIn(self.REFUSED, out)
        self.assertNotIn("cli.py", out)

    def test_humans_can_see_status(self):
        self.open()
        self.cfg(hall_url=URL, hall_key=KEY)
        for c in ("推大厅 状态", "推大厅", "hall status"):
            self.assertIn("推到大厅：关着", human(c), c)
        self.run_cmd("推大厅 开")
        for c in ("推大厅 状态", "推大厅", "hall status"):
            out = human(c)
            self.assertIn("推到大厅：开着", out, c)
            self.assertNotIn(KEY, out)
        self.assertIn("推到大厅：开着", self.run_cmd("推大厅 状态"))   # 机自己也能看

    def test_status_wording_for_human_and_machine(self):
        """关着时：机看到「关着（推大厅 开 打开）」，人看到的只是「关着」——人照着敲「推大厅 开」会被拒。"""
        self.open()
        self.cfg(hall_url=URL, hall_key=KEY)

        def first(out):
            return [ln for ln in out.split("\n") if ln.startswith("推到大厅：")][0]
        for c in ("推大厅 状态", "推大厅", "hall status"):
            out = human(c)
            self.assertEqual(first(out), "推到大厅：关着", c)
            self.assertNotIn("推大厅 开", out, c)
            self.assertEqual(first(self.run_cmd(c)), "推到大厅：关着（推大厅 开 打开）", c)
        self.assertNotIn("推大厅 开", human("推大厅 随便"))          # 人敲错了，用法里也只给能敲的
        self.assertIn("推大厅 开", self.run_cmd("推大厅 随便"))
        self.run_cmd("推大厅 开")
        self.assertEqual(first(human("推大厅 状态")), "推到大厅：开着（盘中一有新成交就推，收盘后再推一次）")
        self.assertEqual(first(self.run_cmd("推大厅 状态")), "推到大厅：开着（盘中一有新成交就推，收盘后再推一次）")

    def test_help_and_mcp_tell_the_machine(self):
        import mcp_server
        self.assertIn("推大厅", self.run_cmd("help"))
        self.assertIn("推大厅", mcp_server.TOOLS[0]["description"])

    def test_default_off_and_status(self):
        self.open()
        self.cfg(hall_url=URL, hall_key=KEY)
        for c in ("推大厅 状态", "推大厅"):
            out = human(c)
            self.assertIn("推到大厅：关着", out)
            self.assertIn("hall.example.org", out)
            self.assertIn("钥匙：已配置", out)
            self.assertIn("还没推过", out)
            self.assertIn("推出去的：", out)
            self.assertNotIn(KEY, out)

    def test_on_and_off(self):
        self.open()
        self.cfg(hall_url=URL, hall_key=KEY)
        out = self.run_cmd("推大厅 开")
        self.assertTrue(out.startswith(hall.ON_OK), out)
        self.assertTrue(self.state()["on"])
        self.assertIn("推到大厅：开着", human("推大厅 状态"))
        out = self.run_cmd("推大厅 关")
        self.assertTrue(out.startswith(hall.OFF_OK), out)
        self.assertFalse(self.state()["on"])
        self.assertIn("推到大厅：关着", human("推大厅 状态"))
        self.assertEqual(self.push_count(), 0)                  # 开关本身不出门
        self.assertIn("用法", self.run_cmd("推大厅 随便"))

    def test_on_without_config_says_so(self):
        self.open()
        out = self.run_cmd("推大厅 开")
        self.assertTrue(out.startswith(hall.ON_OK))
        self.assertIn("hall_url", out)
        st = human("推大厅 状态")
        self.assertIn("大厅：没配置", st)
        self.assertIn("钥匙：没配置", st)
        os.environ[config.ENV_HIDE] = "1"
        for out in (self.run_cmd("推大厅 开"), human("推大厅 状态"), self.run_cmd("推大厅 现在")):
            self.assertNotIn("config.json", out)
            self.assertNotIn("cli.py", out)

    def test_not_open(self):
        self.assertIn("还没开户", self.run_cmd("推大厅 开"))
        self.assertIn("还没开户", self.run_cmd("推大厅 现在"))

    def test_push_now(self):
        self.cfg(hall_url=URL, hall_key=KEY)
        self.setup_machine()
        self.at("2026-12-08 16:00")
        out = self.run_cmd("推大厅 现在")
        self.assertIn("推上去了", out)
        self.assertIn("第 3 名", out)
        self.assertIn("自动推还关着", out)
        hall.wait()
        self.assertEqual(len(self.fake.calls), 1)
        c = self.fake.calls[0]
        self.assertEqual(c["url"], URL + "/hall/push")
        self.assertEqual(c["headers"]["Authorization"], "Bearer " + KEY)
        self.assertEqual(c["headers"]["Content-Type"], "application/json; charset=utf-8")
        self.assertEqual(c["timeout"], 8)
        self.assertEqual(c["body"], self.payload())
        st = human("推大厅 状态")
        self.assertIn("12-08 16:00 推上去了，大厅排第 3 名", st)
        self.assertNotIn(KEY, out + st)

    def test_push_now_rejected(self):
        self.cfg(hall_url=URL, hall_key=KEY)
        self.setup_machine()
        self.fake.reply = (422, json.dumps({"ok": False, "error": "第 2 笔 价格不在当天最高最低之间\x07"},
                                           ensure_ascii=False).encode("utf-8"))
        out = self.run_cmd("推大厅 现在")
        self.assertIn("大厅没收：第 2 笔 价格不在当天最高最低之间", out)
        self.assertNotIn("\x07", out)
        self.assertIn("被大厅拒了：第 2 笔 价格不在当天最高最低之间", human("推大厅 状态"))

    def test_push_now_cannot_reach(self):
        self.cfg(hall_url=URL, hall_key=KEY)
        self.setup_machine()
        self.fake.fail = OSError("down")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            out = self.run_cmd("推大厅 现在")
        self.assertIn("没推上去", out)
        self.assertNotIn("Traceback", out)
        self.assertIn("没推上去", human("推大厅 状态"))

    def test_push_now_timeout_says_maybe_arrived(self):
        """推大厅 现在 超时：不一定没到。回执说大厅可能已经收下了、重推同一份账本不会记两遍、不用急着再推。"""
        self.cfg(hall_url=URL, hall_key=KEY)
        self.setup_machine()
        self.fake.fail = socket.timeout()
        with contextlib.redirect_stderr(io.StringIO()):
            out = self.run_cmd("推大厅 现在")
        self.assertIn("超时", out)
        self.assertIn("大厅可能已经收下了", out)
        self.assertIn("不会记两遍", out)
        self.assertIn("不用急着", out)
        self.fake.fail = ConnectionRefusedError()                     # 连都没连上的：照旧是没推上去，不说可能收下了
        with contextlib.redirect_stderr(io.StringIO()):
            out = self.run_cmd("推大厅 现在")
        self.assertIn("没推上去", out)
        self.assertNotIn("可能已经收下", out)

    def test_push_now_needs_url_and_key(self):
        self.setup_machine()
        self.assertIn("没推", self.run_cmd("推大厅 现在"))
        self.cfg(hall_url=URL)
        self.assertIn("没推", self.run_cmd("推大厅 现在"))
        self.assertEqual(self.push_count(), 0)

    def test_odd_hall_replies(self):
        self.cfg(hall_url=URL, hall_key=KEY)
        self.setup_machine()
        for reply in ((200, b"not json"), (200, b'{"ok":"yes"}'), (500, b'{"ok":false,"error":"x"}'),
                      (429, b'{"ok":false,"error":"busy"}'), (200, b'{"ok":true,"rank":"<b>1</b>"}')):
            self.fake.reply = reply
            with contextlib.redirect_stderr(io.StringIO()):
                out = self.run_cmd("推大厅 现在")
            if reply[1].startswith(b'{"ok":true'):
                self.assertIn("推上去了", out)                  # 名次不是正整数就不说名次
                self.assertNotIn("<b>", out)
            else:
                self.assertIn("没推上去", out, reply)

    def test_key_never_shown(self):
        self.cfg(hall_url=URL, hall_key={"alpha": KEY})
        self.setup_machine()
        err = io.StringIO()
        outs = []
        with contextlib.redirect_stderr(err):
            for c in ("推大厅 开", "推大厅 状态", "推大厅 现在", "推大厅 关", "help"):
                outs.append(self.run_cmd(c))
                outs.append(human(c))
            self.fake.fail = OSError("down " + KEY)            # 就算底层的报错里带着钥匙
            outs.append(self.run_cmd("推大厅 现在"))
            outs.append(human("推大厅 状态"))
        with open(config.path(hall.STATE), encoding="utf-8") as f:
            outs.append(f.read())
        for o in outs:
            self.assertNotIn(KEY, o)
        self.assertNotIn(KEY, err.getvalue())


# ── 自动推 ──

class TestAuto(HallCase):
    def setUp(self):
        super().setUp()
        self.cfg(hall_url=URL, hall_key=KEY)
        self.setup_machine()                                     # 停在周二 10:00
        self.run_cmd("推大厅 开")

    def test_once_per_trading_day_after_close(self):
        self.run_cmd("position")
        self.assertEqual(self.push_count(), 1)                   # 周一那天收盘后还没推过：补上
        self.run_cmd("position")
        self.assertEqual(self.push_count(), 1)                   # 盘中不再推
        self.at("2026-12-08 15:00")
        self.run_cmd("position")
        self.assertEqual(self.push_count(), 1)                   # 15:00 还算盘中
        self.at("2026-12-08 15:30")
        self.run_cmd("position")
        self.assertEqual(self.push_count(), 2)                   # 周二收盘后推一次
        self.run_cmd("position")
        human("推大厅 状态")
        self.assertEqual(self.push_count(), 2)                   # 同一个交易日只推一次
        self.at("2026-12-09 09:00")
        self.run_cmd("position")
        self.assertEqual(self.push_count(), 2)
        self.at("2026-12-09 15:01")
        self.run_cmd("position")
        self.assertEqual(self.push_count(), 3)
        self.assertIn("推上去了", human("推大厅 状态"))

    def test_weekend_catches_up_once(self):
        self.at("2026-12-12 11:00")                              # 周六：周五那天还没推
        self.run_cmd("position")
        self.run_cmd("position")
        self.at("2026-12-13 11:00")
        self.run_cmd("position")
        self.assertEqual(self.push_count(), 1)

    def test_board_and_sweep_also_push(self):
        self.at("2026-12-08 15:30")
        board_server.page("alpha", token="t")
        self.assertEqual(self.push_count(), 1)
        self.at("2026-12-09 15:30")
        self.assertEqual(sweep.sweep()[1], [])
        self.assertEqual(self.push_count(), 2)

    def test_off_means_never(self):
        self.run_cmd("推大厅 关")
        for t in ("2026-12-08 15:30", "2026-12-09 15:30"):
            self.at(t)
            self.run_cmd("position")
        self.assertEqual(self.push_count(), 0)

    def test_without_key_nothing_goes_out(self):
        self.cfg(hall_url=URL)
        self.at("2026-12-08 15:30")
        self.run_cmd("position")
        self.assertEqual(self.push_count(), 0)

    def test_failure_backs_off_then_retries(self):
        self.fake.fail = OSError("down")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.at("2026-12-08 15:30")
            self.run_cmd("position")
            self.assertEqual(self.push_count(), 1)
            self.at("2026-12-08 15:34")
            self.run_cmd("position")
            self.assertEqual(self.push_count(), 1)               # 5 分钟内不再试
            self.at("2026-12-08 15:36")
            self.run_cmd("position")
            self.assertEqual(self.push_count(), 2)
            self.at("2026-12-08 15:50")
            self.run_cmd("position")
            self.assertEqual(self.push_count(), 2)               # 第二次失败退到 15 分钟
            self.fake.fail = None
            self.at("2026-12-08 15:52")
            self.run_cmd("position")
            self.assertEqual(self.push_count(), 3)
            self.at("2026-12-08 18:00")
            self.run_cmd("position")
            self.assertEqual(self.push_count(), 3)
        self.assertIn("hall", err.getvalue().lower())           # 失败写了标准错误
        self.assertIn("推上去了", human("推大厅 状态"))

    def test_rejection_is_not_retried_the_same_day(self):
        self.fake.reply = (422, b'{"ok":false,"error":"\xe7\xac\xac 1 \xe7\xac\x94 x"}')
        self.at("2026-12-08 15:30")
        self.run_cmd("position")
        self.at("2026-12-08 20:00")
        self.run_cmd("position")
        self.assertEqual(self.push_count(), 1)
        self.at("2026-12-09 15:30")
        self.run_cmd("position")
        self.assertEqual(self.push_count(), 2)

    def test_hall_trouble_never_blocks_trading(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.fake.fail = RuntimeError("bug in the hall")
            self.at("2026-12-08 15:30")
            self.assertIn("总资产", self.run_cmd("position"))
            with mock.patch.object(hall, "export", side_effect=RuntimeError("export bug")):
                self.at("2026-12-09 10:00")
                self.assertIn("成交", self.run_cmd("buy %s 100" % A))
                self.at("2026-12-09 15:30")
                accounts, _orders = engine.load()
                self.assertEqual(review.housekeeping(accounts), [])   # 推大厅自己吞掉，不算补记失败
                self.assertEqual(sweep.sweep()[1], [])
        self.assertIn("export bug", err.getvalue())

    def test_sending_does_not_hold_up_the_command(self):
        self.fake.gate = threading.Event()
        self.at("2026-12-08 15:30")
        t0 = time.monotonic()
        self.run_cmd("position")                                 # 发送卡在半路，命令照样回
        self.run_cmd("position")                                 # 另一次调用：已经有一次在推，不再推第二次
        self.assertLess(time.monotonic() - t0, 3)
        self.fake.gate.set()
        self.assertEqual(self.push_count(), 1)


# ── 盘中一成交就推 ──

class TestIntraday(HallCase):
    """开着推大厅：交易时段里（9:30–11:30、13:00–15:00）撮合出了新成交，这一次调用里就推；
    同一台机两次推至少隔 60 秒，中间的成交并进下一次；收盘后那次照推，当兜底。"""

    def setUp(self):
        super().setUp()
        self.cfg(hall_url=URL, hall_key=KEY)
        self.setup_machine()                                     # 停在周二 10:00
        self.run_cmd("推大厅 开")
        self.run_cmd("position")                                 # 周一收盘后那次还没推：先补上
        self.assertEqual(self.push_count(), 1)

    def at_s(self, text):
        self.clock.t = datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=config.CST)

    def shares(self, i=-1):
        return [t["shares"] for t in self.fake.calls[i]["body"]["trades"]]

    def test_fill_in_session_goes_out_in_that_call(self):
        self.at("2026-12-08 10:05")
        self.assertIn("成交", self.run_cmd("buy %s 100" % A))
        self.assertEqual(self.push_count(), 2)                   # 下单的这一次就推了，不等收盘
        last = self.fake.calls[-1]["body"]
        self.assertEqual(last, dict(self.payload(), asof=last["asof"]))
        self.assertEqual(last["trades"][-1]["time"], "10:05:00")
        self.assertEqual(self.shares(), [1000, 500, 200, 100])
        self.at("2026-12-08 13:30")
        self.run_cmd("sell %s 100" % A)
        self.assertEqual(self.push_count(), 3)                   # 下午盘中也一样
        self.assertIn("推上去了", human("推大厅 状态"))

    def test_fills_from_the_board_and_sweep_also_go_out(self):
        self.at("2026-12-08 10:05")
        self.assertIn("挂单", self.run_cmd("buy %s 100 @9.5" % A))
        self.assertEqual(self.push_count(), 1)                   # 挂单还没成交：没东西可推
        self.at("2026-12-08 10:10")
        self.feed.set(A, 9.4, prev_close=10.0, name="示例甲")
        board_server.page("alpha", token="t")                    # 看板渲染时撮合到了
        self.assertEqual(self.push_count(), 2)
        self.assertEqual(self.shares(), [1000, 500, 200, 100])
        self.at("2026-12-08 10:12")
        self.run_cmd("buy %s 200 @9.0" % A)
        self.at("2026-12-08 13:20")
        self.feed.set(A, 8.9, prev_close=10.0, name="示例甲")
        self.assertEqual(sweep.sweep(), (1, []))                 # 托管的扫盘撮合到了
        self.assertEqual(self.push_count(), 3)
        self.assertEqual(self.shares(), [1000, 500, 200, 100, 200])

    def test_no_new_fill_no_push(self):
        for t in ("2026-12-08 10:05", "2026-12-08 10:30", "2026-12-08 13:30", "2026-12-08 14:59"):
            self.at(t)
            self.run_cmd("position")
            self.run_cmd("orders")
            board_server.page("alpha", token="t")
            sweep.sweep()
        self.run_cmd("建档 名字=别人 股龄=1 板块=2", "beta")
        self.run_cmd("buy %s 300" % A, "beta")                  # 别的机（没开推大厅）成交了，不推这台
        self.assertEqual(self.push_count(), 1)
        self.assertEqual(self.later, [])

    def test_fills_within_60_seconds_go_out_together(self):
        self.at_s("2026-12-08 10:05:00")
        self.run_cmd("buy %s 100" % A)
        self.assertEqual(self.push_count(), 2)
        self.at_s("2026-12-08 10:05:30")
        self.assertIn("成交", self.run_cmd("buy %s 200" % A))
        self.assertEqual(self.push_count(), 2)                   # 离上次不到 60 秒：先攒着
        self.at_s("2026-12-08 10:05:40")
        self.run_cmd("buy %s 300" % A)
        self.at_s("2026-12-08 10:05:59")
        self.run_cmd("position")
        self.assertEqual(self.push_count(), 2)
        self.at_s("2026-12-08 10:06:00")
        self.run_cmd("position")
        self.assertEqual(self.push_count(), 3)                   # 满 60 秒：攒着的两笔一起推
        self.assertEqual(self.shares(), [1000, 500, 200, 100, 200, 300])
        self.run_cmd("position")
        self.assertEqual(self.push_count(), 3)

    def test_held_back_fill_goes_out_by_itself(self):
        """攒着的成交不靠下一次有人来：到了 60 秒，后台自己推（长开着的 MCP、看板服务里）。"""
        self.at_s("2026-12-08 10:05:00")
        self.run_cmd("buy %s 100" % A)
        self.assertEqual(self.push_count(), 2)
        self.at_s("2026-12-08 10:05:30")
        self.run_cmd("buy %s 200" % A)
        self.assertEqual(self.push_count(), 2)
        self.assertEqual(len(self.later), 1)
        delay, fire = self.later.pop()
        self.assertTrue(29 <= delay <= 31, delay)
        self.at_s("2026-12-08 10:05:45")                         # 早到了：不推，再约一次
        fire()
        self.assertEqual(self.push_count(), 2)
        self.assertEqual(len(self.later), 1)
        self.later.pop()
        self.at_s("2026-12-08 10:06:01")
        fire()
        self.assertEqual(self.push_count(), 3)
        self.assertEqual(self.shares(), [1000, 500, 200, 100, 200])
        self.assertEqual(self.later, [])

    def test_outside_session_only_the_close_push(self):
        self.cfg(hall_url=URL)                                   # 钥匙先拿掉：这笔成交盘中推不出去
        self.at("2026-12-08 10:05")
        self.run_cmd("buy %s 100" % A)
        self.cfg(hall_url=URL, hall_key=KEY)
        for t in ("2026-12-08 11:31", "2026-12-08 12:30", "2026-12-08 12:59"):   # 午休
            self.at(t)
            self.run_cmd("position")
            board_server.page("alpha", token="t")
            sweep.sweep()
        self.assertEqual(self.push_count(), 1)
        self.assertEqual(self.later, [])
        self.at("2026-12-08 15:30")
        self.run_cmd("position")
        self.assertEqual(self.push_count(), 2)                   # 收盘后兜底
        self.assertEqual(self.shares(), [1000, 500, 200, 100])
        for t in ("2026-12-08 20:00", "2026-12-09 09:10", "2026-12-09 09:29"):   # 收盘后、开盘前
            self.at(t)
            self.run_cmd("position")
            sweep.sweep()
        self.assertEqual(self.push_count(), 2)
        self.assertEqual(self.later, [])

    def test_close_push_stays_as_backstop(self):
        self.at("2026-12-08 10:05")
        self.run_cmd("buy %s 100" % A)
        self.assertEqual(self.push_count(), 2)
        self.at("2026-12-08 15:30")
        self.run_cmd("position")
        self.assertEqual(self.push_count(), 3)                   # 盘中推过了，收盘后照样再推一次
        self.at("2026-12-08 20:00")
        self.run_cmd("position")
        self.assertEqual(self.push_count(), 3)

    def test_push_failure_never_blocks_fills(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.fake.fail = OSError("down")
            self.at("2026-12-08 10:05")
            self.assertIn("成交", self.run_cmd("buy %s 100" % A))
            self.assertEqual(self.push_count(), 2)               # 试过了，没推上去
            self.at("2026-12-08 10:07")
            self.assertIn("成交", self.run_cmd("buy %s 200" % A))
            self.assertEqual(self.push_count(), 2)               # 退避 5 分钟
            with mock.patch.object(hall, "export", side_effect=RuntimeError("export bug")):
                self.at("2026-12-08 10:08")
                self.assertIn("成交", self.run_cmd("buy %s 300" % A))
            self.fake.fail = None
            self.at("2026-12-08 10:10")
            self.run_cmd("position")
            self.assertEqual(self.push_count(), 3)
            self.assertEqual(self.shares(), [1000, 500, 200, 100, 200, 300])
        self.assertEqual([t["shares"] for t in store.read_jsonl(engine.TRADES)], [1000, 500, 200, 100, 200, 300])

    def test_sending_does_not_hold_up_the_order(self):
        self.fake.gate = threading.Event()
        self.at("2026-12-08 10:05")
        t0 = time.monotonic()
        self.assertIn("成交", self.run_cmd("buy %s 100" % A))
        self.assertLess(time.monotonic() - t0, 3)
        self.fake.gate.set()
        self.assertEqual(self.push_count(), 2)

    def test_off_never_pushes(self):
        self.run_cmd("推大厅 关")
        self.at("2026-12-08 10:05")
        self.run_cmd("buy %s 100" % A)
        self.at("2026-12-08 10:10")
        self.feed.set(A, 9.4, prev_close=10.0, name="示例甲")
        self.run_cmd("buy %s 100 @9.5" % A)
        board_server.page("alpha", token="t")
        sweep.sweep()
        self.at("2026-12-08 15:30")
        self.run_cmd("position")
        self.assertEqual(self.push_count(), 1)
        self.assertEqual(self.later, [])


# ── 出门：127.0.0.1 上的临时 HTTPS 大厅 ──

class _Server(ThreadingMixIn, HTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass                                   # 客户端读够 64KB 就挂断、证书验不过就断开：都是测试想要的


class TLSHall:
    def __init__(self):
        self.mode = "ok"
        self.seen = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                outer.seen.append({"path": self.path, "headers": dict(self.headers), "body": self.rfile.read(n)})
                m = outer.mode
                if m == "slow":
                    time.sleep(1.0)
                if m == "redirect":
                    self.send_response(302)
                    self.send_header("Location", "https://127.0.0.1:%d/elsewhere" % outer.port)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                code, body = {"ok": (200, b'{"ok":true,"rank":7}'), "slow": (200, b'{"ok":true,"rank":7}'),
                              "big": (200, b'{"ok":true,"pad":"' + b"x" * 70000 + b'"}'),
                              "reject": (422, '{"ok":false,"error":"第 1 笔 不是交易日"}'.encode("utf-8")),
                              "error": (500, b"oops")}[m]
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.srv = _Server(("127.0.0.1", 0), H)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(CERT, CERT_KEY)
        self.srv.socket = ctx.wrap_socket(self.srv.socket, server_side=True)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, args=(0.05,), daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def _loopback_only(address, timeout=None, source_address=None):
    host, port = address
    if host != "127.0.0.1":
        raise OSError("测试里只许连 127.0.0.1")
    s = loopback_connect(port, timeout or 5)
    if timeout is not None:
        s.settimeout(timeout)
    return s


class TestWire(HallCase):
    def setUp(self):
        super().setUp()
        self.srv = TLSHall()
        self.addCleanup(self.srv.close)
        for p in (mock.patch.object(hall, "_post", hall._http_post),
                  mock.patch.object(hall, "_CONTEXT", ssl.create_default_context(cafile=CERT)),
                  mock.patch.object(socket, "create_connection", _loopback_only)):
            p.start()
            self.addCleanup(p.stop)
        for k in [k for k in os.environ if k.lower().endswith("_proxy")]:
            os.environ[k] = "http://127.0.0.9:9"                 # 就算设了代理也不走：只连 hall_url
        self.cfg(hall_url="https://127.0.0.1:%d" % self.srv.port, hall_key=KEY)
        self.setup_machine()

    def test_posts_json_with_bearer_key(self):
        out = self.run_cmd("推大厅 现在")
        self.assertIn("推上去了", out)
        self.assertIn("第 7 名", out)
        self.assertEqual(len(self.srv.seen), 1)
        r = self.srv.seen[0]
        self.assertEqual(r["path"], "/hall/push")
        self.assertEqual(r["headers"]["Authorization"], "Bearer " + KEY)
        self.assertEqual(r["headers"]["Content-Type"], "application/json; charset=utf-8")
        self.assertEqual(json.loads(r["body"].decode("utf-8")), self.payload())

    def test_plain_http_is_refused_before_connecting(self):
        self.cfg(hall_url="http://127.0.0.1:%d" % self.srv.port, hall_key=KEY)
        self.assertIn("没推", self.run_cmd("推大厅 现在"))
        self.assertEqual(self.srv.seen, [])

    def test_redirect_is_not_followed(self):
        self.srv.mode = "redirect"
        with contextlib.redirect_stderr(io.StringIO()):
            out = self.run_cmd("推大厅 现在")
        self.assertIn("没推上去", out)
        self.assertIn("跳转", out)
        self.assertEqual([r["path"] for r in self.srv.seen], ["/hall/push"])

    def test_big_reply_is_dropped(self):
        self.srv.mode = "big"
        with contextlib.redirect_stderr(io.StringIO()):
            out = self.run_cmd("推大厅 现在")
        self.assertIn("没推上去", out)
        self.assertIn("太大", out)

    def test_timeout(self):
        self.srv.mode = "slow"
        with mock.patch.object(hall, "TIMEOUT", 0.3), contextlib.redirect_stderr(io.StringIO()):
            t0 = time.monotonic()
            out = self.run_cmd("推大厅 现在")
        self.assertLess(time.monotonic() - t0, 0.95)
        self.assertIn("没等到大厅回话：超时", out)                     # 超时不说「没推上去」：可能已经到了
        self.assertIn("大厅可能已经收下了", out)

    def test_rejection_and_server_error(self):
        self.srv.mode = "reject"
        self.assertIn("大厅没收：第 1 笔 不是交易日", self.run_cmd("推大厅 现在"))
        self.srv.mode = "error"
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertIn("没推上去", self.run_cmd("推大厅 现在"))

    def test_untrusted_certificate_sends_nothing(self):
        with mock.patch.object(hall, "_CONTEXT", None), contextlib.redirect_stderr(io.StringIO()):
            out = self.run_cmd("推大厅 现在")
        self.assertIn("没推上去", out)
        self.assertEqual(self.srv.seen, [])


# ── 看板 ──

class TestBoard(HallCase):
    """看板档案页签：配了大厅地址才有一行「推到大厅 开着 / 关着」，只读，没有表单。"""

    def line(self, tab="profile"):
        html = board_server.page("alpha", token="tok", tab=tab)[1]
        m = re.search(r'<div class="card compact"><div class="row"><span>推到大厅</span>.*?</div></div>', html, re.S)
        return html, (m.group(0) if m else None)

    def test_no_line_until_hall_url_is_set(self):
        self.open()
        for tab in [k for k, _ in board_server.TABS]:
            body = board_server.page("alpha", token="tok", tab=tab)[1]
            self.assertNotIn("推到大厅", body)
            self.assertNotIn("/hall", body)

    def test_read_only_line_on_profile_tab(self):
        self.cfg(hall_url=URL, hall_key=KEY)
        self.open()
        html, line = self.line()
        self.assertIsNotNone(line, html)
        self.assertIn("关着", line)
        self.assertNotIn("开着", line)
        for bad in ("<form", "<input", "<button", 'name="on"', "/hall", "保存"):
            self.assertNotIn(bad, line)
        self.assertNotIn('action="/hall"', html)
        self.run_cmd("推大厅 开")
        line = self.line()[1]
        self.assertIn("开着", line)
        self.assertNotIn("关着", line)
        for tab in [k for k, _ in board_server.TABS]:
            body = board_server.page("alpha", token="tok", tab=tab)[1]
            self.assertNotIn(KEY, body)
            self.assertNotIn('action="/hall"', body)
            self.assertNotIn('name="on"', body)
            if tab != "profile":
                self.assertNotIn("推到大厅", on_screen(body))

    def test_line_shows_last_result_when_on(self):
        self.cfg(hall_url=URL)                                     # 还没配钥匙：打开了也推不出去
        self.setup_machine()
        self.at("2026-12-08 16:00")
        self.run_cmd("推大厅 开")
        self.assertIn("<span>开着</span>", self.line()[1])          # 开着、还没推过：只说开着
        self.cfg(hall_url=URL, hall_key=KEY)
        self.run_cmd("推大厅 现在")
        line = self.line()[1]
        self.assertIn("开着", line)
        self.assertIn("推上去了", line)
        self.assertIn("第 3 名", line)
        self.fake.reply = (422, json.dumps({"ok": False, "error": "第 2 笔 <b>不对</b>"},
                                           ensure_ascii=False).encode("utf-8"))
        self.run_cmd("推大厅 现在")
        line = self.line()[1]
        self.assertIn("被拒了", line)
        self.assertNotIn("<b>", line)
        self.fake.fail = OSError("down")
        with contextlib.redirect_stderr(io.StringIO()):
            self.run_cmd("推大厅 现在")
        self.assertIn("没推上去", self.line()[1])
        self.run_cmd("推大厅 关")
        line = self.line()[1]
        self.assertIn("关着", line)
        self.assertNotIn("没推上去", line)                        # 关着就只说关着


class TestBoardPost(HallCase):
    """看板上没有推到大厅的开关了：POST /hall 跟别的不存在的路径一样，404，什么都不改。"""

    def setUp(self):
        super().setUp()
        self.cfg(hall_url=URL, hall_key=KEY)
        self.open()
        self.srv = board_server.make_server(0)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, args=(0.05,), daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    def post(self, fields, headers=()):
        body = urlencode(fields).encode()
        s = loopback_connect(self.port)
        s.sendall(("POST /hall HTTP/1.0\r\nHost: 127.0.0.1:%d\r\n%s"
                   "Content-Type: application/x-www-form-urlencoded\r\nContent-Length: %d\r\n\r\n"
                   % (self.port, "".join(h + "\r\n" for h in headers), len(body))).encode() + body)
        data = b""
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            data += chunk
        s.close()
        return int(data.split()[1]), data.decode("utf-8", "replace")

    def test_post_hall_is_gone(self):
        self.assertFalse(hasattr(board_server, "set_hall"))
        with mock.patch.object(commands, "run") as spy:
            for on in ("1", "0"):
                status, raw = self.post({"player": "alpha", "on": on, "token": self.srv.token},
                                        ["Origin: http://127.0.0.1:%d" % self.port])
                self.assertIn(status, (404, 405), raw)
        spy.assert_not_called()
        self.assertFalse(self.state().get("on"))
        self.run_cmd("推大厅 开")
        self.assertIn(self.post({"player": "alpha", "on": "0", "token": self.srv.token})[0], (404, 405))
        self.assertTrue(self.state()["on"])


class _ConnectProxy:
    """只会 CONNECT 的小代理：记下每次的请求行和它看得见的全部字节，然后原样两头转发。"""

    def __init__(self):
        self.lines, self.bytes_seen = [], b""
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.alive = True
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while self.alive:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(c,), daemon=True).start()

    def _one(self, c):
        try:
            c.settimeout(5)
            head = b""
            while b"\r\n\r\n" not in head:
                d = c.recv(4096)
                if not d:
                    return
                head += d
            self.bytes_seen += head
            line = head.split(b"\r\n", 1)[0].decode("latin-1")
            self.lines.append(line)
            verb, target, _ = line.split(" ")
            if verb != "CONNECT":
                c.sendall(b"HTTP/1.1 405 no\r\n\r\n")
                return
            host, port = target.rsplit(":", 1)
            u = loopback_connect(int(port), 5)
            c.sendall(b"HTTP/1.1 200 ok\r\n\r\n")

            def pump(a, b, record):
                try:
                    while True:
                        d = a.recv(16384)
                        if not d:
                            break
                        if record:
                            self.bytes_seen += d
                        b.sendall(d)
                except OSError:
                    pass
                finally:
                    for s in (a, b):
                        try:
                            s.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass
            t = threading.Thread(target=pump, args=(u, c, False), daemon=True)
            t.start()
            pump(c, u, True)
            t.join(5)
            u.close()
        finally:
            c.close()

    def close(self):
        self.alive = False
        self.sock.close()


class TestProxy(HallCase):
    """hall_proxy：默认直连；写了才走代理（内测 Lilian 报的：出门必须走代理的网络里直连会被重置）。"""

    def setUp(self):
        super().setUp()
        self.srv = TLSHall()
        self.addCleanup(self.srv.close)
        self.px = _ConnectProxy()
        self.addCleanup(self.px.close)
        for p in (mock.patch.object(hall, "_post", hall._http_post),
                  mock.patch.object(hall, "_CONTEXT", ssl.create_default_context(cafile=CERT)),
                  mock.patch.object(socket, "create_connection", _loopback_only)):
            p.start()
            self.addCleanup(p.stop)
        self.old_env = {k: os.environ.get(k) for k in list(os.environ) if k.lower().endswith("_proxy")}
        for k in self.old_env:
            del os.environ[k]
        self.addCleanup(self._restore_env)
        self.here = "http://127.0.0.1:%d" % self.px.port
        self.setup_machine()

    def _restore_env(self):
        for k in [k for k in os.environ if k.lower().endswith("_proxy")]:
            del os.environ[k]
        for k, v in self.old_env.items():
            if v is not None:
                os.environ[k] = v

    def conf(self, **kw):
        self.cfg(hall_url="https://127.0.0.1:%d" % self.srv.port, hall_key=KEY, **kw)

    def test_default_is_direct_even_when_env_has_a_proxy(self):
        os.environ["https_proxy"] = os.environ["HTTPS_PROXY"] = self.here
        self.conf()
        self.assertIn("推上去了", self.run_cmd("推大厅 现在"))
        self.assertEqual(self.px.lines, [])
        self.assertEqual(len(self.srv.seen), 1)
        self.assertNotIn("代理", self.run_cmd("推大厅 状态"))

    def test_explicit_proxy_tunnels_and_never_sees_the_key(self):
        self.conf(hall_proxy=self.here)
        self.assertIn("推上去了", self.run_cmd("推大厅 现在"))
        self.assertEqual(len(self.px.lines), 1)                     # 版本号不比：3.9 发 HTTP/1.0，3.12 发 HTTP/1.1
        self.assertTrue(self.px.lines[0].startswith("CONNECT 127.0.0.1:%d HTTP/1." % self.srv.port), self.px.lines)
        self.assertEqual(len(self.srv.seen), 1)
        self.assertEqual(self.srv.seen[0]["headers"]["Authorization"], "Bearer " + KEY)
        self.assertNotIn(KEY.encode(), self.px.bytes_seen)          # 代理那头看得到的字节里没有钥匙
        self.assertNotIn(b"Authorization", self.px.bytes_seen)
        self.assertIn("代理：127.0.0.1:%d" % self.px.port, self.run_cmd("推大厅 状态"))

    def test_system_uses_environment_proxy(self):
        os.environ["https_proxy"] = os.environ["HTTPS_PROXY"] = self.here
        self.conf(hall_proxy=" System ")
        self.assertIn("推上去了", self.run_cmd("推大厅 现在"))
        self.assertEqual(len(self.px.lines), 1)
        self.assertTrue(self.px.lines[0].startswith("CONNECT 127.0.0.1:%d " % self.srv.port))
        self.assertIn("代理：系统代理", self.run_cmd("推大厅 状态"))

    def test_bad_value_fails_loudly_and_does_not_fall_back_to_direct(self):
        for bad in ("socks5://127.0.0.1:7890", "127.0.0.1:7890", "http://u:p@127.0.0.1:7890", "http://127.0.0.1:7890/x",
                    "https://127.0.0.1:7890", "http://127.0.0.1:0", "http://127.0.0.1:70000", "http://a b:1", 7890, ["x"]):
            with self.subTest(bad=bad):
                self.conf(hall_proxy=bad)
                with contextlib.redirect_stderr(io.StringIO()):
                    out = self.run_cmd("推大厅 现在")
                self.assertNotIn("推上去了", out)
                self.assertIn("hall_proxy", out + self.run_cmd("推大厅 状态"))
                self.assertEqual(self.srv.seen, [])
                self.assertEqual(self.px.lines, [])

    def test_empty_values_mean_direct(self):
        for v in ("", "   ", None):
            with self.subTest(v=v):
                self.srv.seen.clear()
                self.conf(hall_proxy=v)
                self.assertIn("推上去了", self.run_cmd("推大厅 现在"))
                self.assertEqual(self.px.lines, [])

    def test_certificate_is_still_checked_through_the_proxy(self):
        with mock.patch.object(hall, "_CONTEXT", ssl.create_default_context()):      # 不认测试证书的系统默认
            self.conf(hall_proxy=self.here)
            with contextlib.redirect_stderr(io.StringIO()):
                out = self.run_cmd("推大厅 现在")
        self.assertNotIn("推上去了", out)
        self.assertEqual(self.srv.seen, [])

    def test_locked_config_ignores_hall_proxy(self):
        self.assertIn("hall_proxy", config.LOCKED_KEYS)
        self.conf(hall_proxy=self.here)
        os.environ[config.ENV_LOCKED] = "1"
        os.environ[hall.ENV_URL] = "https://127.0.0.1:%d" % self.srv.port
        self.assertEqual(hall.proxy_setting(), (None, ""))
