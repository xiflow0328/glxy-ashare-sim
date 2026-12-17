# -*- coding: utf-8 -*-
"""板块：不带参数看今天的行业板块榜（两市成交额 + 领涨/领跌前 5），带板块名看这个板块里涨得最多、跌得最多的票。

数据全是编的（示例行业甲、示例概念乙、示例股……），不对应任何真股票真板块。测试不联网：用 fakes.FakeBoards。"""
import contextlib
import io
import json
import os
import shutil
import tempfile
from unittest import mock

import mcp_server
from ashare_sim import commands, config, marketdata, store
from .fakes import SimCase, member
from .test_profile import no_six_digits

try:
    import fcntl
except ImportError:          # Windows
    fcntl = None


def stocks(prefix, n, base_pct):
    """n 只编出来的票：代码 609xxx（沪市没有这一段）、名字 示例股NN，涨跌幅从 base_pct 往下每只少 1%。"""
    return [member("609%03d" % (prefix * 100 + i), "示例股%02d" % (prefix * 100 + i), 10.0 + i,
                   base_pct - i, (i + 1) * 1.0e8) for i in range(n)]


class SectorCase(SimCase):
    def setUp(self):
        super().setUp()
        b = self.boards
        for i, pct in enumerate((2.5, 1.5, 0.5, 0.2, -0.1, -0.8, -1.6)):
            b.add_board("hy", "pt0199990%d" % i, "示例行业%s" % "甲乙丙丁戊己庚"[i], pct,
                        members=stocks(1, 12, 6.0) if i == 0 else stocks(2, 3, 1.0))
        b.add_board("hy2", "pt01999911", "示例行业甲Ⅱ", 1.0, members=stocks(3, 2, 0.5))
        b.add_board("gn", "pt02999901", "示例概念甲", 3.0, members=stocks(4, 4, 2.0))
        b.add_board("gn", "pt02999902", "示例概念乙", -1.0, members=stocks(5, 4, -1.0))

    def calls(self, kind):
        return [c for c in self.boards.calls if c[0] == kind]


class TestRank(SectorCase):
    def test_rank_has_turnover_and_top_and_bottom_five(self):
        out = self.run_cmd("板块")
        lines = out.splitlines()
        self.assertEqual(lines[0], "行业板块（12-07 盘中 10:00 · 申万一级）")
        self.assertEqual(lines[1], "  两市成交 9000亿")
        self.assertEqual(lines[2], "  领涨 示例行业甲+2.50% 示例行业乙+1.50% 示例行业丙+0.50% "
                                   "示例行业丁+0.20% 示例行业戊-0.10%")
        self.assertEqual(lines[3], "  领跌 示例行业庚-1.60% 示例行业己-0.80% 示例行业戊-0.10% "
                                   "示例行业丁+0.20% 示例行业丙+0.50%")
        self.assertEqual(len(lines), 4)
        self.assertLess(len(out), 300)

    def test_aliases(self):
        out = self.run_cmd("板块")
        for cmd in ("sector", "SECTOR", "板块 行业", "sector hy"):
            self.assertEqual(self.run_cmd(cmd), out, cmd)

    def test_turnover_in_trillions(self):
        self.boards.amount = 1.234e12
        self.assertIn("  两市成交 1.23万亿", self.run_cmd("板块"))

    def test_labels_follow_the_session(self):
        self.at("2026-12-07 12:00")
        self.assertIn("（12-07 午休 · 申万一级）", self.run_cmd("板块"))
        self.at("2026-12-07 16:00")
        self.assertIn("（12-07 收盘 · 申万一级）", self.run_cmd("板块"))
        self.at("2026-12-12 10:00")                    # 周六：给最近一个交易日的
        self.assertIn("（12-11 收盘 · 申万一级）", self.run_cmd("板块"))
        self.at("2026-12-14 09:00")                    # 周一开盘前：还是上周五的
        self.assertIn("（12-11 收盘 · 申万一级）", self.run_cmd("板块"))

    def test_half_missing_still_answers(self):
        def no_turnover(what):
            if what[0] == "turnover":
                raise OSError("boom")
        self.boards.hook = no_turnover
        out = self.run_cmd("板块")
        self.assertIn("  两市成交 取不到", out)
        self.assertIn("领涨 示例行业甲", out)


class TestMembers(SectorCase):
    def test_top_and_bottom_of_a_board(self):
        out = self.run_cmd("板块 示例行业甲")
        lines = out.splitlines()
        self.assertEqual(lines[0], "示例行业甲（申万一级 · 共 12 只 · 12-07 盘中 10:00）")
        self.assertEqual(lines[1], "  涨幅前 5：")
        self.assertEqual(lines[2], "    示例股100(609100) 10.00 +6.00% 成交1.00亿")
        self.assertEqual(lines[6], "    示例股104(609104) 14.00 +2.00% 成交5.00亿")
        self.assertEqual(lines[7], "  跌幅前 5：")
        self.assertEqual(lines[8], "    示例股111(609111) 21.00 -5.00% 成交12.00亿")
        self.assertEqual(len(lines), 13)
        self.assertLess(len(out), 480)

    def test_count_argument(self):
        out = self.run_cmd("板块 示例行业甲 3")
        self.assertIn("涨幅前 3：", out)
        self.assertEqual(len(out.splitlines()), 9)
        for bad in ("0", "21", "abc", "３", "-1", "1.5"):
            self.assertIn("用法", self.run_cmd("板块 示例行业甲 " + bad), bad)
        self.assertIn("用法", self.run_cmd("板块 示例行业甲 3 4"))

    def test_small_board_lists_everything_once(self):
        out = self.run_cmd("板块 示例行业乙")
        lines = out.splitlines()
        self.assertEqual(lines[0], "示例行业乙（申万一级 · 共 3 只 · 12-07 盘中 10:00）")
        self.assertEqual(lines[1], "  全部 3 只，按涨跌幅：")
        self.assertEqual([x.split("(")[0].strip() for x in lines[2:]], ["示例股200", "示例股201", "示例股202"])

    def test_small_amount_in_wan(self):
        self.boards.members["pt01999911"][0]["amount"] = 3.4e7
        self.assertIn("成交3400万", self.run_cmd("板块 示例行业甲Ⅱ"))

    def test_second_level_and_concept_boards(self):
        self.assertTrue(self.run_cmd("板块 示例行业甲Ⅱ").startswith("示例行业甲Ⅱ（申万二级 · 共 2 只"))
        self.assertTrue(self.run_cmd("板块 示例概念乙").startswith("示例概念乙（概念 · 共 4 只"))

    def test_exact_name_wins_and_stops_looking(self):
        self.run_cmd("板块 示例行业甲")              # 「示例行业甲Ⅱ」也带这几个字，但一模一样的优先
        self.assertEqual(self.calls("names"), [("names", "hy")])
        self.assertEqual(self.calls("members"), [("members", "pt01999900", 5)])

    def test_part_of_a_name(self):
        self.assertTrue(self.run_cmd("板块 概念乙").startswith("示例概念乙（概念"))
        out = self.run_cmd("板块 示例概念")
        self.assertIn("名字里带「示例概念」的板块有 2 个：示例概念甲、示例概念乙", out)
        self.assertEqual(self.calls("members"), [("members", "pt02999902", 5)])

    def test_many_candidates_are_capped(self):
        out = self.run_cmd("板块 示例")
        self.assertIn("有 10 个", out)
        self.assertIn("…", out)
        self.assertLess(len(out), 200)

    def test_not_found(self):
        out = self.run_cmd("板块 没有这个")
        self.assertIn("没找到「没有这个」", out)
        self.assertEqual(self.calls("members"), [])

    def test_names_are_checked_before_asking_anyone(self):
        for bad in ("a/b", "a?b", "a#b", "a%2Fb", "..", "a.b", "<x>", "a:b", "@x", "x\\y",
                    "长" * 21, "a&b=c", "http://x"):
            out = self.run_cmd("板块 " + bad)
            self.assertIn("板块名", out, bad)
        self.assertEqual(self.boards.calls, [])

    def test_names_are_cached_for_the_day(self):
        self.run_cmd("板块 示例概念乙")
        self.run_cmd("板块 示例概念甲")
        self.assertEqual(self.calls("names"), [("names", "hy"), ("names", "hy2"), ("names", "gn")])


class TestCacheAndLimits(SectorCase):
    def test_rank_cached_about_a_minute_in_session(self):
        self.run_cmd("板块")
        self.run_cmd("板块")
        self.assertEqual(len(self.calls("rank")), 1)
        self.at("2026-12-07 10:01")
        self.run_cmd("板块")
        self.assertEqual(len(self.calls("rank")), 2)

    def test_rank_cached_longer_after_close(self):
        self.at("2026-12-07 16:00")
        self.run_cmd("板块")
        self.at("2026-12-07 16:20")
        self.run_cmd("板块")
        self.assertEqual(len(self.calls("rank")), 1)

    def test_members_cached_like_the_rank(self):
        self.run_cmd("板块 示例行业甲")
        self.run_cmd("板块 示例行业甲")
        self.assertEqual(len(self.calls("members")), 1)

    def test_counts_against_the_same_rate_limit_as_quote(self):
        config.configure(rate_per_min=2)
        self.feed.set("609001", 10.0)
        self.run_cmd("quote 609001")
        self.assertIn("行业板块", self.run_cmd("sector"))
        self.assertIn("查得太勤了", self.run_cmd("板块"))
        self.assertIn("查得太勤了", self.run_cmd("quote 609001"))

    def test_failure_is_one_plain_line_and_other_commands_still_work(self):
        self.open()
        self.boards.fail = OSError("/secret/place exploded")
        out = self.run_cmd("板块")
        self.assertEqual(out, "板块行情暂时取不到（OSError），稍后再试。")
        self.assertNotIn("secret", out)
        self.assertNotIn("Traceback", out)
        self.assertIn("板块行情暂时取不到", self.run_cmd("板块 示例行业甲"))
        self.assertIn("总资产", self.run_cmd("position"))

    def test_failure_is_remembered_briefly(self):
        self.boards.fail = OSError("down")
        self.run_cmd("板块")
        self.run_cmd("板块")
        self.assertEqual(len(self.calls("rank")), 1)
        self.boards.fail = None
        self.at("2026-12-07 10:01")
        self.assertIn("领涨", self.run_cmd("板块"))

    def test_odd_failure_note_in_cache_is_not_echoed(self):
        """共用目录里的缓存文件别人也写得到：失败标记里的「种类」只认像异常类名的一个词。"""
        store.save_json(marketdata.CACHE, {"rank:hy": {"_ts": self.clock().timestamp(), "fail": True,
                                                       "why": "/secret/path <b>"}})
        self.assertEqual(self.run_cmd("板块"), "板块行情暂时取不到（Error），稍后再试。")

    def test_hosted_detail_goes_to_stderr_only(self):
        env = mock.patch.dict(os.environ, {config.ENV_HIDE: "1"})
        env.start()
        self.addCleanup(env.stop)
        self.boards.fail = OSError("/secret/place exploded")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            out = self.run_cmd("板块")
        self.assertNotIn("secret", out)
        self.assertIn("exploded", err.getvalue())

    def test_fetch_happens_outside_the_big_lock(self):
        """出门取数不占数据目录那把大锁：慢吞吞的行情源卡不住别的机下单。"""
        if fcntl is None:
            self.skipTest("没有 fcntl")
        seen = []

        def probe(what):
            with open(config.path(".lock"), "a+") as fh:
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(fh, fcntl.LOCK_UN)
                    seen.append(True)
                except OSError:
                    seen.append(False)
        self.boards.hook = probe
        self.run_cmd("板块")
        self.run_cmd("板块 示例行业甲")
        self.assertTrue(seen)
        self.assertTrue(all(seen), seen)

    def test_still_attaches_briefing_and_fills(self):
        """取数挪到锁外，但这一步照样顺手撮合、附早报（跟 quote 一样）。"""
        self.open()
        self.feed.set("605999", 10.0, name="示例甲")      # 可交易范围里编的一个代码
        self.assertIn("挂单", self.run_cmd("buy 605999 100 @9.50"))
        self.at("2026-12-07 10:10")
        self.feed.set("605999", 9.40, prev_close=10.0, name="示例甲")
        out = self.run_cmd("板块")
        self.assertIn("有单成交了", out)
        self.assertIn("行业板块", out)

    def test_cache_goes_to_shared_dir(self):
        shared = tempfile.mkdtemp(prefix="ashare-sim-test-shared-")
        self.addCleanup(shutil.rmtree, shared, True)
        config.configure(shared_dir=shared)
        self.run_cmd("板块")
        self.assertTrue(os.path.exists(os.path.join(shared, marketdata.CACHE)))
        self.assertFalse(os.path.exists(os.path.join(self.home, marketdata.CACHE)))

    def test_cache_stays_in_the_table_without_shared_dir(self):
        self.run_cmd("板块")
        self.assertTrue(os.path.exists(os.path.join(self.home, marketdata.CACHE)))

    def test_broken_cache_file_is_ignored(self):
        with open(os.path.join(self.home, marketdata.CACHE), "w", encoding="utf-8") as f:
            f.write("{broken")
        self.assertIn("领涨", self.run_cmd("板块"))
        self.assertIsInstance(store.load_json(marketdata.CACHE, None), dict)

    def test_old_entries_are_pruned(self):
        self.run_cmd("板块 示例行业甲")
        self.at("2026-12-10 10:00")
        self.run_cmd("板块")
        with open(os.path.join(self.home, marketdata.CACHE), encoding="utf-8") as f:
            keys = set(json.load(f))
        self.assertFalse([k for k in keys if k.startswith("members:")], keys)


class TestOffAndHelp(SectorCase):
    def test_board_feed_off_never_goes_out(self):
        config.reset()
        config.configure(home=self.home, clock=self.clock, feed=self.feed, board_feed="off")
        out = self.run_cmd("板块")
        self.assertIn("没开", out)
        self.assertIsNone(config.boards())

    def test_humans_can_use_it_too(self):
        out = commands.run("alpha", "板块", with_briefing=False, human=True)
        self.assertIn("领涨", out)

    def test_help_and_tool_list_mention_it_without_examples(self):
        hlp = self.run_cmd("help")
        self.assertIn("板块 [板块名]", hlp)
        no_six_digits(self, hlp)
        text = str(mcp_server.TOOLS)
        self.assertIn("板块", text)
        no_six_digits(self, text)
        for s in (marketdata.SECTOR_USAGE, marketdata.NAME_RULE):
            no_six_digits(self, s)
            self.assertNotIn("示例", s)
