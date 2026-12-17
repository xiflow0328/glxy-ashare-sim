# -*- coding: utf-8 -*-
"""行情缓存可以放进几张桌共用的目录（shared_dir）：不设就跟原来一样在各自的数据目录里；
设了就几张桌共用一份，几个进程同时读写不会读到半截、不会互相写丢；板块尺子和限频照旧各桌自己的。"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
from unittest import mock

from ashare_sim import config, marketdata, quotes, track
from ashare_sim.feeds.base import QuoteSource, make_quote
from .fakes import SimCase
from .test_review import WeekData

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class CountingFeed(QuoteSource):
    name = "counting"

    def __init__(self, inner):
        self.inner, self.calls = inner, []

    def quotes(self, codes):
        self.calls.append(list(codes))
        return self.inner.quotes(codes)

    def indices(self):
        return self.inner.indices()


class SharedCase(SimCase):
    def setUp(self):
        super().setUp()
        self.shared = tempfile.mkdtemp(prefix="ashare-sim-test-shared-")
        self.addCleanup(shutil.rmtree, self.shared, True)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(config.ENV_SHARED, None)
        self.feed.set("600000", 10.0)
        self.counting = CountingFeed(self.feed)
        config.configure(feed=self.counting, quote_ttl=600)

    def in_home(self, name):
        return os.path.exists(os.path.join(self.home, name))

    def in_shared(self, name):
        return os.path.exists(os.path.join(self.shared, name))


class TestSharedDir(SharedCase):
    def test_not_set_cache_stays_in_the_table(self):
        self.assertIsNone(config.shared_dir())
        self.assertIsNotNone(quotes.one("600000"))
        self.assertTrue(self.in_home(quotes.CACHE))
        self.assertEqual(os.listdir(self.shared), [])

    def test_set_in_config_moves_the_cache(self):
        config.configure(shared_dir=self.shared)
        self.assertEqual(config.shared_dir(), self.shared)
        self.assertIsNotNone(quotes.one("600000"))
        self.assertTrue(self.in_shared(quotes.CACHE))
        self.assertFalse(self.in_home(quotes.CACHE))

    def test_set_by_environment_variable(self):
        os.environ[config.ENV_SHARED] = self.shared
        self.assertEqual(config.shared_dir(), self.shared)
        quotes.indices()
        self.assertTrue(self.in_shared(quotes.CACHE))
        self.assertFalse(self.in_home(quotes.CACHE))

    def test_environment_wins_over_config_json(self):
        """托管的人说了算：环境变量和 config.json 都写了，按环境变量。"""
        other = tempfile.mkdtemp(prefix="ashare-sim-test-shared-")
        self.addCleanup(shutil.rmtree, other, True)
        os.environ[config.ENV_SHARED] = self.shared
        with open(os.path.join(self.home, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"shared_dir": other}, f)
        self.assertEqual(config.shared_dir(), self.shared)
        quotes.one("600000")
        self.assertTrue(self.in_shared(quotes.CACHE))
        self.assertEqual(os.listdir(other), [])

    def test_environment_wins_over_configure(self):
        other = tempfile.mkdtemp(prefix="ashare-sim-test-shared-")
        self.addCleanup(shutil.rmtree, other, True)
        os.environ[config.ENV_SHARED] = self.shared
        config.configure(shared_dir=other)
        self.assertEqual(config.shared_dir(), self.shared)

    def test_config_json_used_when_environment_empty(self):
        os.environ[config.ENV_SHARED] = "  "
        with open(os.path.join(self.home, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"shared_dir": self.shared}, f)
        self.assertEqual(config.shared_dir(), self.shared)

    def test_two_tables_go_out_once(self):
        config.configure(shared_dir=self.shared)
        quotes.one("600000")
        second = tempfile.mkdtemp(prefix="ashare-sim-test-")
        self.addCleanup(shutil.rmtree, second, True)
        config.configure(home=second)                     # 另一张桌，同一个共用目录
        self.assertEqual(quotes.one("600000")["price"], 10.0)
        self.assertEqual(self.counting.calls, [["600000"]])

    def test_without_shared_dir_each_table_goes_out(self):
        quotes.one("600000")
        second = tempfile.mkdtemp(prefix="ashare-sim-test-")
        self.addCleanup(shutil.rmtree, second, True)
        config.configure(home=second)
        quotes.one("600000")
        self.assertEqual(self.counting.calls, [["600000"], ["600000"]])


class TestSharedKeepsPerTableFiles(WeekData):
    def setUp(self):
        super().setUp()
        self.shared = tempfile.mkdtemp(prefix="ashare-sim-test-shared-")
        self.addCleanup(shutil.rmtree, self.shared, True)
        config.configure(shared_dir=self.shared)

    def test_sector_closes_and_rate_stay_home(self):
        self.build_week()
        self.run_cmd("quote 600000")
        track.wait()                                      # 成交跟踪收盘后在后台取日线：等它落定
        for name in ("sector_closes.jsonl", "rate.json", "equity.jsonl", "accounts.json"):
            self.assertTrue(os.path.exists(os.path.join(self.home, name)), name)
        self.assertFalse(os.path.exists(os.path.join(self.home, quotes.CACHE)))
        # 日线缓存跟 K线 命令同一份，几张桌共用；成交跟踪记下的数（track.jsonl）是这张桌的
        left = sorted(n for n in os.listdir(self.shared) if ".tmp." not in n)
        self.assertEqual(left, sorted([quotes.CACHE, quotes.SHARED_LOCK, marketdata.KLINE_CACHE, marketdata.KLINE_LOCK]))


CHILD = textwrap.dedent("""
    import sys
    sys.path.insert(0, sys.argv[1])
    from ashare_sim import config, quotes
    from ashare_sim.feeds.base import QuoteSource, make_quote

    class Feed(QuoteSource):
        def quotes(self, codes):
            import time
            time.sleep(0.002)                       # 让几个进程的读、取、写交错起来
            return {c: make_quote(c, "x" + c, 1.0, 1.0, open=1.0) for c in codes}
        def indices(self):
            return {}

    config.configure(home=sys.argv[5], feed=Feed(), shared_dir=sys.argv[2], quote_ttl=3600)
    me, n = int(sys.argv[3]), int(sys.argv[4])
    head = ("600", "601", "603", "605")[me - 1]     # 每个进程一段编号；得是合法代码，不然 quotes.get 不出门
    for i in range(n):
        assert quotes.get(["%s%03d" % (head, i)]), quotes.last_error()
""")


class TestConcurrentWriters(SharedCase):
    def test_processes_never_read_half_or_lose_entries(self):
        procs, n = 4, 40
        spot = os.path.join(self.home, "tmp")               # 几个子进程的系统临时目录：跑完里面得是空的
        os.mkdir(spot)
        env = dict(os.environ, TMPDIR=spot, TEMP=spot, TMP=spot)
        homes = [os.path.join(self.home, "table%d" % (k + 1)) for k in range(procs)]     # 跟着 self.home 一起删
        for h in homes:
            os.mkdir(h)
        kids = [subprocess.Popen([sys.executable, "-c", CHILD, REPO, self.shared, str(k + 1), str(n), homes[k]],
                                 stderr=subprocess.PIPE, env=env) for k in range(procs)]
        path = os.path.join(self.shared, quotes.CACHE)
        reads = 0
        while any(k.poll() is None for k in kids):
            if os.path.exists(path):
                with config.open_text(path) as f:
                    json.load(f)                            # 任何一刻读到的都是完整的一份
                reads += 1
            time.sleep(0.001)
        for k in kids:
            err = k.stderr.read().decode("utf-8", "replace")
            k.stderr.close()
            self.assertEqual(k.returncode, 0, err)
        with open(path, encoding="utf-8") as f:
            cache = json.load(f)
        want = {"%s%03d" % (("600", "601", "603", "605")[k], i) for k in range(procs) for i in range(n)}
        self.assertEqual(want - set(cache), set())          # 谁写的都没丢
        self.assertGreater(reads, 0)
        self.assertEqual(os.listdir(spot), [])              # 不在系统临时目录里留下文件夹
