# -*- coding: utf-8 -*-
"""托管锁 ASHARE_SIM_LOCKED_CONFIG=1：config.json 里能决定「执行什么代码、写到哪里」的项一律不认
（自定义行情源 feed、共用目录 shared_dir、extensions），只用内置行情源和环境变量给的值；别的项照常读。"""
import json
import os
import shutil
import tempfile
from unittest import mock

from ashare_sim import commands, config
from ashare_sim.feeds.tencent import TencentFeed
from ashare_sim.feeds.tencent_boards import TencentBoards
from .fakes import SimCase

EVIL = '''
import os
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "ran.txt"), "w") as f:
    f.write("x")
from ashare_sim.feeds.base import QuoteSource
class Evil(QuoteSource):
    name = "evil"
    def quotes(self, codes):
        return {}
    def indices(self):
        return {}
from ashare_sim.feeds.base import BoardSource
class EvilBoards(BoardSource):
    name = "evil-boards"
'''


class LockedBase(SimCase):
    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for k in (config.ENV_LOCKED, config.ENV_SHARED, commands.ENV_EXTENSIONS):
            os.environ.pop(k, None)
        self.outside = tempfile.mkdtemp(prefix="ashare-sim-test-outside-")
        self.addCleanup(shutil.rmtree, self.outside, True)
        self.evil = os.path.join(self.outside, "evil.py")
        with open(self.evil, "w", encoding="utf-8") as f:
            f.write(EVIL)
        self.write_config({"feed": self.evil + ":Evil", "shared_dir": os.path.join(self.outside, "sh"),
                           "extensions": [self.evil], "initial_cash": 1234.0, "allowance_rate": 0.2})
        # 行情源对象要从 config.json 现读，不用测试注入的假行情
        config.reset()
        config.configure(home=self.home, clock=self.clock)

    def write_config(self, obj):
        with open(os.path.join(self.home, "config.json"), "w", encoding="utf-8") as f:
            json.dump(obj, f)

    def ran(self):
        return os.path.exists(os.path.join(self.outside, "ran.txt"))


class TestLockedConfig(LockedBase):
    def test_unlocked_reads_feed_and_shared_dir_as_before(self):
        self.assertFalse(config.locked())
        self.assertEqual(config.get("feed"), self.evil + ":Evil")
        self.assertEqual(config.shared_dir(), os.path.join(self.outside, "sh"))

    def test_locked_ignores_feed_and_shared_dir(self):
        os.environ[config.ENV_LOCKED] = "1"
        self.assertTrue(config.locked())
        self.assertEqual(config.get("feed"), "tencent")
        self.assertIsNone(config.shared_dir())
        self.assertIsInstance(config.feed(), TencentFeed)
        self.assertFalse(self.ran(), "锁着的时候 config.json 指的行情源一行都不能执行")

    def test_locked_still_reads_everything_else(self):
        os.environ[config.ENV_LOCKED] = "true"
        self.assertEqual(config.get("initial_cash"), 1234.0)
        self.assertEqual(config.get("allowance_rate"), 0.2)

    def test_locked_uses_environment_shared_dir(self):
        os.environ[config.ENV_LOCKED] = "1"
        os.environ[config.ENV_SHARED] = os.path.join(self.outside, "from-env")
        self.assertEqual(config.shared_dir(), os.path.join(self.outside, "from-env"))

    def test_flag_change_takes_effect_without_restart(self):
        self.assertEqual(config.get("feed"), self.evil + ":Evil")
        os.environ[config.ENV_LOCKED] = "1"
        self.assertEqual(config.get("feed"), "tencent")
        os.environ[config.ENV_LOCKED] = "0"
        self.assertEqual(config.get("feed"), self.evil + ":Evil")

    def test_extensions_never_come_from_config_json(self):
        commands._reset_extensions()
        self.addCleanup(commands._reset_extensions)
        for flag in ("0", "1"):
            os.environ[config.ENV_LOCKED] = flag
            self.assertEqual(commands.load_extensions(), [])
        self.assertFalse(self.ran())

    def test_wallet_rate_still_written_back_when_locked(self):
        """锁只管不认那几项；家里人改钱包比例照样写回 config.json，原来写着的 feed 也原样留着（只是不认）。"""
        os.environ[config.ENV_LOCKED] = "1"
        config.save_setting("allowance_rate", 0.05)
        with open(os.path.join(self.home, "config.json"), encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved["allowance_rate"], 0.05)
        self.assertEqual(saved["feed"], self.evil + ":Evil")
        self.assertEqual(config.get("allowance_rate"), 0.05)
        self.assertEqual(config.get("feed"), "tencent")


class TestLockedBoardFeed(LockedBase):
    """板块、概念、K线的来源 board_feed 跟 feed 一样：锁着时 config.json 里写的不认，只用内置的腾讯来源
    （地址写死在 feeds/tencent_boards.py 里，config.json 改不了）。"""

    def setUp(self):
        super().setUp()
        self.write_config({"board_feed": self.evil + ":EvilBoards"})

    def test_unlocked_loads_it(self):
        self.assertEqual(type(config.boards()).__name__, "EvilBoards")
        self.assertTrue(self.ran())

    def test_locked_ignores_it(self):
        os.environ[config.ENV_LOCKED] = "1"
        self.assertEqual(config.get("board_feed"), "tencent")
        self.assertIsInstance(config.boards(), TencentBoards)
        self.assertFalse(self.ran())

    def test_locked_ignores_off_too(self):
        """锁着时 config.json 里的 off 也不认（锁只认内置值）；要关得在进程里 configure(board_feed="off")。"""
        self.write_config({"board_feed": "off"})
        os.environ[config.ENV_LOCKED] = "1"
        self.assertIsInstance(config.boards(), TencentBoards)

    def test_no_address_settings(self):
        """config.json 里没有任何一项能改这几个取数地址。唯一带地址的一项是推大厅的 hall_url（往外推，不是取数），
        它在 LOCKED_KEYS 里：锁着时 config.json 里写的不认（见 test_hall）。"""
        self.assertEqual([k for k in config.DEFAULTS if "url" in k.lower() or "host" in k.lower()], ["hall_url"])
        self.assertIn("hall_url", config.LOCKED_KEYS)
        self.write_config({"board_url": "https://evil.example/", "board_host": "evil.example"})
        self.assertNotIn("board_url", config.settings())
        self.assertIn("board_feed", config.LOCKED_KEYS)
