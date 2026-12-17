# -*- coding: utf-8 -*-
"""python3 -m ashare_sim.sweep：没人来也撮合一遍、收盘后补记；不出给人看的东西，退出码说成没成。"""
import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile

from ashare_sim import briefing, config, engine, review, store, sweep
from ashare_sim.feeds.base import INDEX_SH
from .fakes import SimCase

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestSweep(SimCase):
    def run_sweep(self, home=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = sweep.main(["--home", home or self.home])
        return code, out.getvalue(), err.getvalue()

    def test_empty_table_writes_nothing(self):
        code, out, _ = self.run_sweep()
        self.assertEqual((code, out), (0, ""))
        self.assertEqual(os.listdir(self.home), [])

    def test_missing_home_is_exit_2(self):
        code, out, err = self.run_sweep(os.path.join(self.home, "nope"))
        self.assertEqual((code, out), (2, ""))
        self.assertIn("不存在", err)
        self.assertFalse(os.path.exists(os.path.join(self.home, "nope")))

    def test_fills_limit_order_without_anyone_calling(self):
        self.feed.set("600000", 10.0)
        self.open()
        self.run_cmd("buy 600000 100 @9.50")
        self.at("2026-12-07 10:05")
        self.feed.set("600000", 9.40, prev_close=10.0)
        code, out, _ = self.run_sweep()
        self.assertEqual((code, out), (0, ""))
        self.assertEqual(self.orders()[0]["status"], "filled")
        self.assertEqual(engine.pos_shares(self.acct()["positions"]["600000"]), 100)
        # 机下一次调用时才听说：在「提醒」里说一次
        nxt = self.run_cmd("orders")
        self.assertIn("提醒", nxt)
        self.assertIn("600000", nxt)
        self.assertNotIn("提醒", self.run_cmd("orders"))

    def test_records_close_after_session_and_is_idempotent(self):
        self.feed.set("600000", 10.0)
        self.open()
        self.at("2026-12-07 15:10")
        self.feed.set_index(INDEX_SH, 3030.0, 3000.0)
        self.assertEqual(self.run_sweep()[0], 0)
        closes = [r for r in review.player_rows("alpha") if r.get("kind") == "close"]
        self.assertEqual([r["date"] for r in closes], ["2026-12-07"])
        self.assertEqual(self.run_sweep()[0], 0)
        self.assertEqual(len([r for r in review.player_rows("alpha") if r.get("kind") == "close"]), 1)

    def test_does_not_mark_briefing_seen(self):
        self.feed.set("600000", 10.0)
        self.open()
        self.at("2026-12-08 09:40")
        self.run_sweep()
        self.assertNotEqual(store.load_json(briefing.SEEN, {}).get("alpha"), config.today_str())
        self.assertIsNotNone(briefing.briefing("alpha", mark=False))

    def test_corrupt_ledger_exit_1_nothing_on_stdout(self):
        self.feed.set("600000", 10.0)
        self.open()
        with open(os.path.join(self.home, engine.ORDERS), "w", encoding="utf-8") as f:
            f.write("[broken")
        code, out, err = self.run_sweep()
        self.assertEqual((code, out), (1, ""))
        self.assertIn("读不出来", err)

    def test_housekeeping_failure_is_exit_1(self):
        self.feed.set("600000", 10.0)
        self.open()
        orig = review.record_closes

        def boom(accounts):
            raise RuntimeError("x")
        boom.__name__ = "record_closes"
        review.record_closes = boom
        self.addCleanup(setattr, review, "record_closes", orig)
        code, out, err = self.run_sweep()
        self.assertEqual((code, out), (1, ""))
        self.assertIn("record_closes", err)


class TestSweepSubprocess(SimCase):
    def test_module_entry_point(self):
        home = tempfile.mkdtemp(prefix="ashare-sim-test-")
        self.addCleanup(shutil.rmtree, home, True)
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        r = subprocess.run([sys.executable, "-m", "ashare_sim.sweep", "--home", home], cwd=REPO, env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        self.assertEqual((r.returncode, r.stdout), (0, b""))
        r = subprocess.run([sys.executable, "-m", "ashare_sim.sweep", "--bogus"], cwd=REPO, env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        self.assertEqual((r.returncode, r.stdout), (2, b""))
