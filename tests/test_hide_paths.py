# -*- coding: utf-8 -*-
"""托管口径 ASHARE_SIM_HIDE_PATHS=1：回给机和人的出错文字里不出现服务器上的路径（详情只走标准错误），
「去敲 python3 cli.py …」换成不带命令行的说法。不开的时候跟以前一模一样。"""
import contextlib
import io
import os
import subprocess
import sys
from unittest import mock

import mcp_server
from ashare_sim import commands, config, engine, store
from .fakes import SimCase

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class HideCase(SimCase):
    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(config.ENV_HIDE, None)

    def hide(self):
        os.environ[config.ENV_HIDE] = "1"

    def corrupt(self, name=engine.ACCOUNTS):
        with open(os.path.join(self.home, name), "w", encoding="utf-8") as f:
            f.write("{broken")

    def assertNoPath(self, text):
        self.assertNotIn(self.home, text)
        self.assertNotIn(os.path.realpath(self.home), text)
        self.assertNotIn("cli.py", text)

    def quiet(self, fn, *a, **kw):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            out = fn(*a, **kw)
        return out, err.getvalue()


class TestCorruptAndConfig(HideCase):
    def test_corrupt_ledger_shows_path_without_flag(self):
        self.open()
        self.corrupt()
        self.assertIn(self.home, self.run_cmd("position"))

    def test_corrupt_ledger_hidden_with_flag(self):
        self.open()
        self.corrupt()
        self.hide()
        out, err = self.quiet(self.run_cmd, "position")
        self.assertEqual(out, commands.CORRUPT_PUBLIC)
        self.assertNoPath(out)
        self.assertIn(self.home, err)               # 详情在标准错误

    def test_corrupt_ledger_hidden_for_humans_too(self):
        self.open()
        self.corrupt(engine.ORDERS)
        self.hide()
        out, _ = self.quiet(commands.run, "alpha", "看到了", human=True)
        self.assertEqual(out, commands.CORRUPT_PUBLIC)

    def test_config_error_hidden_with_flag(self):
        self.open()
        with open(os.path.join(self.home, "config.json"), "w", encoding="utf-8") as f:
            f.write("{not json")
        out = commands.run("alpha", "钱包比例 5", human=True)
        self.assertIn(self.home, out)
        self.hide()
        out, err = self.quiet(commands.run, "alpha", "钱包比例 5", human=True)
        self.assertEqual(out, commands.CONFIG_PUBLIC)
        self.assertNoPath(out)
        self.assertIn(self.home, err)


class TestHostedWording(HideCase):
    MACHINE_REFUSED = ("看到了", "看到了 1", "seen 1", "钱包比例 10", "wallet-rate 5", "收到了", "gift_ok")
    HUMAN_REFUSED = ("纸条 你好", "note hi", "建档 名字=甲", "宣言 冲", "头像 默认", "redeem 5", "兑换 10")

    def test_local_wording_unchanged_without_flag(self):
        self.open()
        self.assertIn("python3 cli.py alpha 看到了", self.run_cmd("看到了 1"))
        self.assertIn("python3 cli.py alpha 钱包比例 10", self.run_cmd("钱包比例 10"))
        self.assertIn("命令行", self.run_cmd("收到了"))

    def test_machine_refusals_point_to_the_board(self):
        self.open()
        self.hide()
        for c in self.MACHINE_REFUSED:
            out = self.run_cmd(c)
            self.assertNoPath(out)
            self.assertNotIn("python3", out)
            self.assertNotIn("命令行", out)
            self.assertIn("看板", out, c)

    def test_human_refusals_have_no_command_line(self):
        self.open()
        self.hide()
        for c in self.HUMAN_REFUSED:
            out = commands.run("alpha", c, human=True)
            self.assertNoPath(out)
            self.assertNotIn("python3", out)
            self.assertIn("看板", out, c)

    def test_machine_still_cannot_do_human_things(self):
        self.open()
        self.run_cmd("纸条 第一张")
        self.hide()
        self.run_cmd("看到了 1")
        self.run_cmd("钱包比例 20")
        notes = commands.run("alpha", "看到了", human=True)
        self.assertIn("第一张", notes)                 # 还没看
        self.assertNotIn("allowance_rate", store.load_json("config.json", {}))


class BrokenFeed:
    name = "broken"

    def __init__(self, where):
        self.where = where

    def quotes(self, codes):
        raise OSError("[Errno 2] No such file or directory: '%s/feed.db'" % self.where)

    def indices(self):
        raise OSError("[Errno 2] No such file or directory: '%s/feed.db'" % self.where)


class TestFeedErrors(HideCase):
    def test_feed_error_text_hidden(self):
        self.open()
        config.configure(feed=BrokenFeed(self.home))
        self.assertIn(self.home, self.run_cmd("quote 600000"))
        self.hide()
        out, err = self.quiet(self.run_cmd, "quote 600000")
        self.assertNoPath(out)
        self.assertIn("OSError", out)
        self.assertIn(self.home, err)


class TestMcpServer(HideCase):
    def call(self):
        msg = {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
               "params": {"name": "trade", "arguments": {"command": "position"}}}
        boom = OSError("[Errno 13] Permission denied: '%s/accounts.json'" % self.home)
        with mock.patch.object(commands, "run", side_effect=boom):
            reply, _ = self.quiet(mcp_server.handle, msg, "alpha")
        return reply["result"]

    def test_exception_text_shown_without_flag(self):
        r = self.call()
        self.assertTrue(r["isError"])
        self.assertIn(self.home, r["content"][0]["text"])

    def test_exception_text_hidden_with_flag(self):
        self.hide()
        r = self.call()
        self.assertTrue(r["isError"])
        self.assertNoPath(r["content"][0]["text"])
        self.assertIn("出错了", r["content"][0]["text"])


class TestSubprocessEntryPoints(HideCase):
    """cli.py 和 python3 -m ashare_sim.render 开着这个开关时，标准输出里没有路径。"""

    def env(self):
        env = dict(os.environ, ASHARE_SIM_HOME=self.home, ASHARE_SIM_HIDE_PATHS="1", PYTHONDONTWRITEBYTECODE="1")
        env.pop("ASHARE_SIM_EXTENSIONS", None)
        return env

    def run_py(self, args, env=None):
        return subprocess.run([sys.executable] + args, cwd=REPO, env=env or self.env(),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)

    def write_accounts_corrupt(self):
        with open(os.path.join(self.home, engine.ACCOUNTS), "w", encoding="utf-8") as f:
            f.write("{broken")

    def test_cli_corrupt(self):
        self.write_accounts_corrupt()
        r = self.run_py([os.path.join(REPO, "cli.py"), "alpha", "看到了"])
        out = r.stdout.decode("utf-8")
        self.assertEqual(out.strip(), commands.CORRUPT_PUBLIC)
        self.assertNoPath(out)
        self.assertIn(self.home, r.stderr.decode("utf-8"))

    def test_cli_unexpected_exception(self):
        blocker = os.path.join(self.home, "not-a-dir")
        open(blocker, "w").close()
        env = dict(self.env(), ASHARE_SIM_HOME=blocker)  # 数据目录是个文件：开锁就会抛带路径的异常
        r = self.run_py([os.path.join(REPO, "cli.py"), "alpha", "看到了"], env)
        out = r.stdout.decode("utf-8")
        self.assertEqual(r.returncode, 1)
        self.assertNotIn(blocker, out)
        self.assertIn("出错了", out)
        self.assertIn("Traceback", r.stderr.decode("utf-8"))

    def test_render_corrupt(self):
        self.write_accounts_corrupt()
        r = self.run_py(["-m", "ashare_sim.render", "--no-local-badge", "--base", "/b/"])
        out = r.stdout.decode("utf-8")
        self.assertEqual(r.returncode, 1)
        self.assertNoPath(out)
        self.assertIn("读不出来", out)

    def test_render_in_process_ignores_error_detail_when_hidden(self):
        """pages.page(error_detail=True) 在托管口径下也不把路径写进页面。"""
        from ashare_sim import pages
        self.write_accounts_corrupt()
        self.hide()
        (status, body), _ = self.quiet(pages.page, error_detail=True)
        self.assertEqual(status, 500)
        self.assertNoPath(body)


if __name__ == "__main__":
    import unittest
    unittest.main()
