# -*- coding: utf-8 -*-
"""钱包比例是给人用的命令：钱包比例 10 / wallet-rate 10，只收 0/5/10/20；机敲被拒；
看板钱包页签的表单也是调这条命令；改之前先按旧比例把到价的挂单撮合入账。"""
import json
import os
import threading
from unittest import mock
from urllib.parse import urlencode

from ashare_sim import briefing, commands, config, store
from . import loopback_connect
from .test_review import WeekData

import board_server
import cli
import mcp_server


def human(command, player="alpha"):
    return commands.run(player, command, with_briefing=False, human=True)


class RateCase(WeekData):
    def setUp(self):
        super().setUp()
        config.configure(allowance_rate=0.1)
        self.build_week()

    def cfg(self):
        p = os.path.join(self.home, "config.json")
        if not os.path.exists(p):
            return None
        with open(p, encoding="utf-8") as f:
            return json.load(f)


class TestCommand(RateCase):
    def test_human_sets_each_tier(self):
        out = human("钱包比例 20")
        self.assertTrue(out.startswith(commands.WALLET_RATE_OK), out)
        self.assertIn("赚的 20% 进钱包，亏的也扣 20%", out)
        self.assertEqual(self.cfg(), {"allowance_rate": 0.2})
        self.assertEqual(config.get("allowance_rate"), 0.2)
        human("wallet-rate 5")
        self.assertEqual(self.cfg()["allowance_rate"], 0.05)
        out = human("钱包比例 0")
        self.assertIn("钱包关了", out)
        self.assertEqual(self.cfg()["allowance_rate"], 0)
        human("WALLET-RATE 10")
        self.assertEqual(self.cfg()["allowance_rate"], 0.1)

    def test_only_four_tiers(self):
        for bad in ("15", "0.2", "20%", "-5", "１０", "100", "10 20", "关闭", "off", "1e1", "010"):
            out = human("钱包比例 " + bad)
            self.assertIn("0（关闭）/ 5 / 10 / 20", out, bad)
        self.assertIsNone(self.cfg())
        self.assertEqual(config.get("allowance_rate"), 0.1)

    def test_no_args_shows_current(self):
        self.assertIn("现在是 10%", human("钱包比例"))
        config.configure(allowance_rate=0)
        self.assertIn("现在关着", human("钱包比例"))
        self.assertIsNone(self.cfg())

    def test_machines_are_refused(self):
        for cmd in ("钱包比例 20", "wallet-rate 20", "钱包比例"):
            out = commands.run("alpha", cmd, with_briefing=False)
            self.assertIn("给人用的", out, cmd)
            self.assertIn("家里人", out, cmd)
            r = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": "trade", "arguments": {"command": cmd}}}, "alpha")
            self.assertIn("给人用的", r["result"]["content"][0]["text"])
        self.assertIsNone(self.cfg())
        self.assertNotIn("钱包比例", commands.run("alpha", "help", with_briefing=False))

    def test_human_use_leaves_briefing_and_notices_to_the_machine(self):
        self.at("2026-12-14 10:00")
        self.feed.set("600000", 11.0, prev_close=11.0)
        self.run_cmd("buy 600000 100 @10")                    # 当天没成交，明天作废，留一条提醒
        self.at("2026-12-15 10:00")
        human("钱包比例 20")
        self.assertNotIn("alpha", store.load_json("briefing_seen.json", {}))
        self.assertIsNotNone(briefing.briefing("alpha", mark=False))
        self.assertIn("已作废", self.run_cmd("orders"))

    def test_settles_due_orders_at_the_old_rate_first(self):
        self.at("2026-12-14 10:00")
        self.feed.set("600000", 11.0, prev_close=11.0)
        self.run_cmd("sell 600000 200 @12.5")
        self.at("2026-12-14 10:30")
        self.feed.set("600000", 12.5, prev_close=11.0)       # 已经到价，还没人来撮合
        human("钱包比例 20")
        sell = [t for t in store.read_jsonl("trades.jsonl") if t["side"] == "sell"][-1]
        self.assertEqual((sell["date"], sell["wallet_rate"]), ("2026-12-14", 0.1))   # 先按旧比例撮合，再改
        self.assertIn("钱包收盘后结", self.run_cmd("position"))  # 机下次来照样被告知成交了
        self.at("2026-12-14 15:30")
        self.run_cmd("position")
        rows = [(r["date"], r["amount"], r["rate"]) for r in store.read_jsonl("allowance.jsonl") if r.get("kind") == "sell"]
        # 200 × 2.5 − 卖出费 6.25 − 剩下 200 股的买入佣金 1.0 = 492.75，按成交时的一成 49.275 → 49.28
        self.assertEqual(rows[-1], ("2026-12-14", 49.28, 0.1))

    def test_broken_config_is_not_overwritten(self):
        p = os.path.join(self.home, "config.json")
        with open(p, "w", encoding="utf-8") as f:
            f.write("{坏了")
        out = human("钱包比例 20")
        self.assertIn("没改", out)
        self.assertFalse(out.startswith(commands.WALLET_RATE_OK))
        with open(p, encoding="utf-8") as f:
            self.assertEqual(f.read(), "{坏了")

    def test_cli(self):
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli.main(["alpha", "钱包比例", "5"])
        self.assertIn("赚的 5% 进钱包", buf.getvalue())
        self.assertEqual(self.cfg()["allowance_rate"], 0.05)


class TestBoardUsesCommand(RateCase):
    def setUp(self):
        super().setUp()
        self.srv = board_server.make_server(0)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, args=(0.05,), daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    def post(self, fields):
        body = urlencode(fields).encode()
        s = loopback_connect(self.port)
        s.sendall(("POST /allowance_rate HTTP/1.0\r\nHost: 127.0.0.1:%d\r\n"
                   "Content-Type: application/x-www-form-urlencoded\r\nContent-Length: %d\r\n\r\n"
                   % (self.port, len(body))).encode() + body)
        data = b""
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            data += chunk
        s.close()
        return int(data.split()[1]), data.decode("utf-8", "replace")

    def test_form_goes_through_the_command(self):
        real = commands.run
        with mock.patch.object(commands, "run", side_effect=real) as spy:
            status, raw = self.post({"player": "alpha", "rate": "20", "token": self.srv.token})
        self.assertEqual(status, 303, raw)
        self.assertIn("Location: /?player=alpha&tab=pocket", raw)
        spy.assert_called_once_with("alpha", "钱包比例 20", human=True)
        self.assertEqual(self.cfg(), {"allowance_rate": 0.2})

    def test_form_refuses_odd_values_before_the_command(self):
        with mock.patch.object(commands, "run") as spy:
            for bad in ("10 ", " 10", "10\n", "15"):
                self.assertEqual(self.post({"player": "alpha", "rate": bad, "token": self.srv.token})[0], 400, bad)
        spy.assert_not_called()
        self.assertIsNone(self.cfg())

    def test_set_allowance_rate_helper(self):
        self.assertEqual(board_server.set_allowance_rate("10", "alpha"), (True, ""))
        self.assertEqual(board_server.set_allowance_rate("7", "alpha")[0], False)
