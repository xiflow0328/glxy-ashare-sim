# -*- coding: utf-8 -*-
"""扩展命令：外面的代码不改引擎文件就能加命令（commands.register），help 里单独一段；
不能盖掉内置命令；人用 / 机用 / 限频跟内置命令同一套口径；用环境变量 ASHARE_SIM_EXTENSIONS 加载。"""
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
from unittest import mock

from ashare_sim import commands, config, store
from .fakes import SimCase

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def whoami(player, args, accounts, orders):
    a = accounts.get(player)
    return "你是 %s，%s" % (player, "开过户了" if a else "还没开户")


class ExtCase(SimCase):
    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(commands.ENV_EXTENSIONS, None)
        self.addCleanup(commands._reset_extensions)

    def human(self, command, player="alpha"):
        return commands.run(player, command, with_briefing=False, human=True)


class TestRegister(ExtCase):
    def test_nothing_registered_help_unchanged(self):
        before = self.run_cmd("help")
        self.assertNotIn("扩展命令", before)
        commands.register("whoami", whoami, desc="看看我是谁")
        self.assertIn("扩展命令", self.run_cmd("help"))
        commands.unregister("whoami")
        self.assertEqual(self.run_cmd("help"), before)

    def test_registered_command_runs_with_aliases(self):
        commands.register("whoami", whoami, aliases=("我是谁",), desc="看看我是谁")
        self.assertEqual(self.run_cmd("whoami"), "你是 alpha，还没开户")
        self.open()
        self.assertEqual(self.run_cmd("我是谁"), "你是 alpha，开过户了")
        self.assertEqual(self.run_cmd("WhoAmI"), "你是 alpha，开过户了")      # 跟内置命令一样不分大小写
        self.assertEqual(self.human("whoami"), "你是 alpha，开过户了")         # 默认人和机都能用

    def test_help_lists_extensions_in_their_own_section(self):
        commands.register("whoami", whoami, aliases=("我是谁",), desc="看看我是谁")
        commands.register("家榜", whoami, desc="只给人看的", human=True)
        out = self.run_cmd("help")
        head, _, ext = out.partition("扩展命令")
        self.assertIn("position", head)
        self.assertIn("whoami / 我是谁", ext)
        self.assertIn("看看我是谁", ext)
        self.assertNotIn("家榜", ext)                            # 人用的不出在机的 help 里（跟 看到了 一样）
        self.assertIn("家榜", self.human("help").partition("扩展命令")[2])

    def test_cannot_take_rank_or_pool(self):
        for v in ("榜", "rank", "泳池"):                        # 榜（大厅的榜）、泳池是内置的，扩展拿不走
            with self.assertRaises(ValueError):
                commands.register(v, whoami)

    def test_cannot_shadow_builtins(self):
        for verb, aliases in (("buy", ()), ("x1", ("q",)), ("看到了", ()), ("gift", ()), ("送", ()),
                              ("HELP", ()), ("钱包", ())):
            with self.assertRaises(ValueError, msg=verb):
                commands.register(verb, whoami, aliases=aliases)
        commands.register("whoami", whoami)
        with self.assertRaises(ValueError):
            commands.register("whoami", whoami)
        with self.assertRaises(ValueError):
            commands.register("me", whoami, aliases=("whoami",))
        self.assertIn("没有 me 这个命令", self.run_cmd("me"))    # 撞名失败的那次一个都没登记上
        self.assertIn("没有 x1 这个命令", self.run_cmd("x1"))
        for bad in ("", "a b", None):
            with self.assertRaises(ValueError):
                commands.register(bad, whoami)
        with self.assertRaises(ValueError):
            commands.register("ok", "不是函数")

    def test_human_only_refused_for_machines(self):
        import mcp_server
        self.open()
        commands.register("家榜", lambda p, a, ac, o: "这是榜", human=True)
        self.assertNotIn("这是榜", self.run_cmd("家榜"))
        self.assertIn("给人用的", self.run_cmd("家榜"))
        r = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                               "params": {"name": "trade", "arguments": {"command": "家榜"}}}, "alpha")
        self.assertNotIn("这是榜", r["result"]["content"][0]["text"])
        self.assertEqual(self.human("家榜"), "这是榜")
        commands.run("alpha", "家榜", human=True)                  # 人敲不替机把早报看掉
        self.assertNotIn("alpha", store.load_json("briefing_seen.json", {}))

    def test_machine_only_refused_for_humans(self):
        commands.register("打卡", lambda p, a, ac, o: "打好了", human=False)
        self.assertEqual(self.run_cmd("打卡"), "打好了")
        out = self.human("打卡")
        self.assertNotIn("打好了", out)
        self.assertIn("机自己用的", out)

    def test_rate_limited_like_quote(self):
        config.configure(rate_per_min=2)
        commands.register("看榜", lambda p, a, ac, o: "榜", rate=True)
        commands.register("不限", lambda p, a, ac, o: "随便")
        self.assertEqual([self.run_cmd("看榜") for _ in range(3)][-1][:4], "查得太勤")
        self.assertEqual([self.run_cmd("不限") for _ in range(3)], ["随便"] * 3)


EXT_FILE = textwrap.dedent('''
    from ashare_sim import commands

    def whoami(player, args, accounts, orders):
        return "我是扩展：" + player

    commands.register("whoami", whoami, desc="看看我是谁")
''')


class TestLoading(ExtCase):
    def write_ext(self, body=EXT_FILE, name="my_ext.py"):
        d = tempfile.mkdtemp(prefix="ashare-sim-test-ext-")
        self.addCleanup(shutil.rmtree, d, True)
        p = os.path.join(d, name)
        with open(p, "w", encoding="utf-8") as f:
            f.write(body)
        return d, p

    def test_not_configured_nothing_loaded(self):
        self.assertEqual(commands.load_extensions(), [])
        self.assertIn("没有 whoami 这个命令", self.run_cmd("whoami"))

    def test_file_path_from_environment(self):
        _d, p = self.write_ext()
        os.environ[commands.ENV_EXTENSIONS] = p
        self.assertEqual(self.run_cmd("whoami"), "我是扩展：alpha")
        self.assertEqual(self.run_cmd("whoami"), "我是扩展：alpha")   # 只加载一次，不会撞自己

    def test_module_name_from_environment(self):
        d, _p = self.write_ext(name="glxy_test_ext_mod.py")
        sys.path.insert(0, d)
        self.addCleanup(sys.path.remove, d)
        self.addCleanup(sys.modules.pop, "glxy_test_ext_mod", None)
        os.environ[commands.ENV_EXTENSIONS] = "glxy_test_ext_mod"
        self.assertEqual(self.run_cmd("whoami"), "我是扩展：alpha")

    def test_broken_extension_fails_loudly_without_paths(self):
        _d, p = self.write_ext("raise RuntimeError('boom')\n", name="broken_ext.py")
        os.environ[commands.ENV_EXTENSIONS] = p
        with mock.patch("sys.stderr"):
            with self.assertRaises(commands.ExtensionError) as cm:
                self.run_cmd("help")
        self.assertNotIn(p, str(cm.exception))
        self.assertNotIn(os.path.dirname(p), str(cm.exception))

    def test_cli_loads_extensions_at_startup(self):
        _d, p = self.write_ext()
        env = dict(os.environ, **{commands.ENV_EXTENSIONS: p, "PYTHONDONTWRITEBYTECODE": "1"})
        out = subprocess.run([sys.executable, os.path.join(REPO, "cli.py"), "--home", self.home, "alpha", "whoami"],
                             env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr.decode("utf-8", "replace"))
        self.assertEqual(out.stdout.decode("utf-8").strip(), "我是扩展：alpha")
