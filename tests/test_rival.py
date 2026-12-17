# -*- coding: utf-8 -*-
"""「今天谁赢」：机每天收盘后把家里人当天的收益率（一个百分数）记进来，看板总资产卡上跟机比。

  - 命令 家里人 <百分数> [日期]（别名 family）：±30 以内、最多两位小数；日期默认最近一个已经收盘的交易日，
    不能是未来、非交易日、开户以前；同一天再记是改；不带参数看最近十天和比分；家里人 叫 <称呼> 改称呼；
  - 存在数据目录的 rival.json，每台机一份；原子写、坏了当没有；
  - 看板：走势图多一条线、图例多一项；图右边一小块：最近一个两边都有数的交易日、比分、日期；
    没有数的时候整块不出现，页面跟原来一个字节不差；
  - 这些数不出门：不进推大厅的包、不进泳池、不进导出。
数是编的。"""
import contextlib
import io
import json
import os
import re

from ashare_sim import commands, config, hall, pages, rival, store, ui
from .fakes import on_screen
from .test_review import WeekData

import board_server
import mcp_server


def human(command, player="alpha"):
    return commands.run(player, command, with_briefing=False, human=True)


class RivalCase(WeekData):
    def week(self):
        """一周的日线（见 WeekData）；机名叫「溪」。机这周每天：12-07 -0.01%、12-08 +2.00%、12-09 -0.98%、
        12-10 +0.96%、12-11 -0.39%。"""
        self.build_week()
        self.run_cmd("建档 名字=溪")
        self.at("2026-12-11 15:40")

    def page(self, tab="holdings", player="alpha"):
        return board_server.page(player, token="t", tab=tab)[1]

    def hero(self, h):
        return on_screen(h).split('class="card hero"')[1].split('<div class="tabs"')[0]


class TestCommand(RivalCase):
    def setUp(self):
        super().setUp()
        self.feed.set("600000", 10.0)
        self.open()

    def test_default_day_after_close_and_in_session(self):
        self.at("2026-12-09 15:30")
        out = self.run_cmd("家里人 +1.48")
        self.assertIn("12-09 周三", out)
        self.assertIn("+1.48%", out)
        self.at("2026-12-10 10:00")                         # 盘中：记到上一个交易日
        out = self.run_cmd("家里人 -0.30")
        self.assertIn("12-09 周三", out)
        self.assertIn("原来是 +1.48%，改成 -0.30%", out)
        self.at("2026-12-10 12:00")                         # 午休也一样
        self.assertIn("12-09 周三", self.run_cmd("family 0.5"))
        self.at("2026-12-10 08:00")                         # 开盘前
        self.assertIn("12-09 周三", self.run_cmd("家里人 0.5"))
        self.at("2026-12-12 10:00")                         # 周六：最近收盘的是周五
        self.assertIn("12-11 周五", self.run_cmd("家里人 0.5"))
        self.assertEqual(rival.days("alpha"), {"2026-12-09": 0.5, "2026-12-11": 0.5})

    def test_same_value_again_says_no_change(self):
        self.at("2026-12-09 15:30")
        self.run_cmd("家里人 1.48")
        out = self.run_cmd("家里人 +1.48%")
        self.assertIn("没变", out)
        self.assertNotIn("原来是", out)

    def test_explicit_date(self):
        self.at("2026-12-11 10:00")
        out = self.run_cmd("家里人 -0.06 2026-12-09")
        self.assertIn("12-09 周三", out)
        self.assertIn("-0.06%", out)
        for arg, word in (("2026-12-14", "还没到"), ("2026-12-11", "还没收盘"), ("2026-12-06", "不是交易日"),
                          ("2026-12-04", "开户"), ("2026-13-01", "日期"), ("12/09", "日期")):
            out = self.run_cmd("家里人 1 " + arg)
            self.assertIn(word, out, arg)
        self.assertEqual(rival.days("alpha"), {"2026-12-09": -0.06})

    def test_percent_rules(self):
        self.at("2026-12-09 15:30")
        for ok, want in (("+30", 30.0), ("-30", -30.0), ("0", 0.0), ("1.5％", 1.5), ("－2.25", -2.25), ("+.5", 0.5)):
            out = self.run_cmd("家里人 " + ok)
            self.assertIn("12-09", out, ok)
            self.assertEqual(rival.days("alpha")["2026-12-09"], want, ok)
        for bad in ("30.01", "-31", "1.234", "abc", "nan", "inf", "1e1", "++1", "1.", "0x10"):
            out = self.run_cmd("家里人 " + bad)
            self.assertIn("用法", out, bad)
        self.assertEqual(rival.days("alpha")["2026-12-09"], 0.5)

    def test_nickname(self):
        self.at("2026-12-09 15:30")
        out = self.run_cmd("家里人 叫 阿青")
        self.assertIn("阿青", out)
        self.assertEqual(rival.nick("alpha"), "阿青")
        self.assertIn("阿青 +1.00%", self.run_cmd("家里人 1"))
        self.assertIn("12 个字", self.run_cmd("家里人 叫 一二三四五六七八九十甲乙丙"))
        self.assertEqual(rival.nick("alpha"), "阿青")
        self.assertIn("用法", self.run_cmd("家里人 叫"))
        self.run_cmd("家里人 叫 ​阿‮拉")                  # 看不见的字去掉
        self.assertEqual(rival.nick("alpha"), "阿拉")
        self.assertEqual(rival.nick("beta"), "家里人")              # 默认

    def test_human_can_use_it_too(self):
        self.at("2026-12-09 15:30")
        out = human("家里人 +1.48")
        self.assertIn("12-09 周三", out)
        self.assertIn("阿青", human("家里人 叫 阿青"))
        self.assertIn("12-09", human("家里人"))

    def test_human_does_not_eat_the_machines_briefing(self):
        self.at("2026-12-09 15:30")
        out = commands.run("alpha", "家里人 +1.48", human=True)
        self.assertNotIn("【早报", out)
        self.assertIn("【早报", commands.run("alpha", "position"))     # 机自己下一次来，早报还在

    def test_not_open(self):
        self.assertIn("开户", self.run_cmd("家里人 1", "nobody"))

    def test_each_machine_has_its_own(self):
        self.open("beta")
        self.at("2026-12-09 15:30")
        self.run_cmd("家里人 1", "alpha")
        self.run_cmd("家里人 叫 阿乙家的", "beta")
        self.run_cmd("家里人 2", "beta")
        self.assertEqual(rival.days("alpha"), {"2026-12-09": 1.0})
        self.assertEqual(rival.days("beta"), {"2026-12-09": 2.0})
        self.assertEqual(rival.nick("alpha"), "家里人")
        st = store.load_json(rival.FILE, {})
        self.assertEqual(sorted(st["players"]), ["alpha", "beta"])

    def test_corrupt_file_counts_as_empty(self):
        self.at("2026-12-09 15:30")
        with open(config.path(rival.FILE), "w") as f:
            f.write("{oops")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(rival.days("alpha"), {})
            out = self.run_cmd("家里人 1.2")
        self.assertIn("12-09", out)
        self.assertEqual(rival.days("alpha"), {"2026-12-09": 1.2})
        self.assertTrue(any(n.startswith(rival.FILE + ".corrupt.") for n in os.listdir(self.home)))   # 坏的另存了一份

    def test_tampered_values_are_ignored(self):
        store.save_json(rival.FILE, {"players": {"alpha": {"nick": "<b>", "days": {
            "2026-12-08": "1", "2026-12-09": 99, "bad": 1.0, "2026-12-07": 1.5, "2026-12-10": float("nan")}}}})
        self.assertEqual(rival.days("alpha"), {"2026-12-07": 1.5})
        self.assertEqual(rival.nick("alpha"), "<b>")                # 称呼照存，画的时候转义

    def test_help_and_mcp_mention_it(self):
        self.assertIn("家里人", self.run_cmd("help"))
        tools = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, "alpha")
        self.assertIn("家里人 <百分数>", str(tools["result"]))
        self.assertIn("家里人 <", self.run_cmd("help"))


class TestLook(RivalCase):
    def test_no_args_lists_last_ten_and_score(self):
        self.week()
        self.run_cmd("家里人 叫 阿青")
        for d, x in (("2026-12-08", "+1.48"), ("2026-12-09", "-0.06"), ("2026-12-10", "+1.20"), ("2026-12-11", "-0.39")):
            self.run_cmd("家里人 %s %s" % (x, d))
        out = self.run_cmd("家里人")
        self.assertIn("阿青 2 : 1 溪", out)                         # 12-08 机赢、12-09 阿青赢、12-10 阿青赢、12-11 平
        self.assertIn("12-08 周二 阿青 +1.48% · 溪 +2.00%", out)
        self.assertIn("平", out)
        lines = [x for x in out.split("\n") if re.match(r"\s+12-\d\d 周", x)]
        self.assertEqual(len(lines), 4)
        self.assertLess(out.index("12-11"), out.index("12-08"))     # 新的在上面

    def test_empty(self):
        self.week()
        out = self.run_cmd("家里人")
        self.assertIn("还没记过", out)
        self.assertIn("家里人 <", out)


class TestBoard(RivalCase):
    def record(self, pairs, nick="阿青"):
        if nick:
            self.run_cmd("家里人 叫 " + nick)
        for d, x in pairs:
            self.run_cmd("家里人 %s %s" % (x, d))

    def test_no_data_page_is_unchanged(self):
        self.week()
        before = self.page()
        self.run_cmd("家里人 叫 阿青")                            # 只有称呼、没有数：也不出现
        self.assertEqual(self.page(), before)
        self.assertNotIn('class="rv', self.hero(before))
        self.assertNotIn("阿青", before)

    def test_block_and_third_line(self):
        self.week()
        self.record([("2026-12-09", "-0.06"), ("2026-12-10", "+1.48")])
        h = self.page()
        hero = self.hero(h)
        svg = hero.split('<svg class="chart"')[1].split("</svg>")[0]
        self.assertEqual(svg.count("<path"), 4)                     # 上证、家里人、机、末尾的点
        self.assertIn('stroke="%s"' % ui.RIVAL_COLOR, hero)
        self.assertIn('<span class="key" style="background:%s"></span>阿青</span>' % ui.RIVAL_COLOR, hero)
        self.assertNotIn('class="rv"', hero)                         # 右边那一小块拿掉了（12/11 她：界面做减法）
        self.assertNotIn("<style>", hero)
        line = hero.split("开户以来")[1].split("</p>")[0]
        # 12-09 阿青 -0.06 / 溪 -0.98，12-10 阿青 +1.48 / 溪 +0.96：这两天溪 -0.03%、阿青 +1.42%
        self.assertRegex(line, r' · 跑(赢|输)上证 .*<span class="fam"><span class="sep"> · </span>跑输阿青 <span class="down">-1\.4[4-6]%</span></span>')
        self.assertLess(line.index("上证"), line.index("阿青"))

    def test_total_pnl_sits_after_day_pnl(self):
        """12/11 她：最底下那一排「当日盈亏」后面加一项「累计盈亏」（总资产减本金）。"""
        self.week()
        hero = self.hero(self.page())
        kv = hero.split('class="kv"')[1]
        self.assertRegex(kv, r'盈亏</span>.*?</span><span><span class="k">累计盈亏</span><b class="num?[^>]*>[+-][\d,]+\.\d\d|累计盈亏</span>')
        self.assertLess(kv.index("累计盈亏"), kv.index("总市值"))
        self.assertGreater(kv.index("累计盈亏"), kv.index("盈亏</span>"))

    def test_day_return_sits_before_index(self):
        """12/11：手机上那一排空出一格，放「当日收益」（百分数），跟「上证今天」凑一对。"""
        self.week()
        kv = self.hero(self.page()).split('class="kv"')[1]
        self.assertRegex(kv, r'收益</span><b class="num?[^>]*>[+-]\d+\.\d\d%</b>|收益</span>[^<]*<')
        self.assertLess(kv.index("可用资金"), kv.index("收益</span>"))
        self.assertLess(kv.index("收益</span>"), kv.index("上证"))

    def test_machine_wins(self):
        self.week()
        self.record([("2026-12-11", "-1.50")])
        line = self.hero(self.page()).split("开户以来")[1].split("</p>")[0]
        self.assertIn('跑赢阿青 <span class="up">+1.11%</span></span>', line)     # 溪 -0.39，阿青 -1.50

    def test_tie_is_written_as_plain_zero(self):
        self.week()
        self.record([("2026-12-11", "-0.39")])
        line = self.hero(self.page()).split("开户以来")[1].split("</p>")[0]
        self.assertRegex(line, r"跑赢阿青 \+0\.00%</span>$|跑赢阿青 [+-]0\.0[01]%")

    def test_default_nickname(self):
        self.week()
        self.record([("2026-12-11", "1")], nick=None)
        hero = self.hero(self.page())
        self.assertIn("家里人", hero)

    def test_nickname_is_escaped(self):
        self.week()
        self.record([("2026-12-11", "1")], nick="<i>甲")
        h = self.page()
        self.assertIn("&lt;i&gt;甲", h)
        self.assertNotIn("<i>甲", h)

    def test_line_starts_from_close_before_first_day_and_fills_gaps(self):
        self.week()
        self.record([("2026-12-09", "+1.00"), ("2026-12-11", "+2.00")])
        vm = pages.gather("alpha", *pages.refresh())
        r = vm["rival"]
        dates = [row["date"] for row in vm["rows"]]
        self.assertEqual(dates, ["2026-12-07", "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"])
        self.assertEqual([i for i, _v in r["line"]], [2, 3, 4, 5])  # 12-08 收盘那天算 0
        vals = [round(v, 6) for _i, v in r["line"]]
        self.assertEqual(vals, [1.0, 1.01, 1.01, round(1.01 * 1.02, 6)])
        self.assertEqual(r["missing"], ["2026-12-10"])               # 中间缺的那天按 0 接上，记着是缺的
        self.assertEqual(r["last"]["date"], "2026-12-11")

    def test_one_day_only(self):
        self.week()
        self.record([("2026-12-11", "+0.80")])
        vm = pages.gather("alpha", *pages.refresh())
        self.assertEqual([i for i, _v in vm["rival"]["line"]], [4, 5])
        hero = self.hero(self.page())
        self.assertIn('stroke="%s"' % ui.RIVAL_COLOR, hero)

    def test_first_day_on_opening_day_starts_from_open(self):
        self.week()
        self.record([("2026-12-07", "+0.50")])
        vm = pages.gather("alpha", *pages.refresh())
        self.assertEqual(vm["rival"]["line"][0], (0, 1.0))
        self.assertEqual(vm["rival"]["line"][1][0], 1)

    def test_only_days_both_have(self):
        """家里人有数、机那天没日线的（比如没人来、没记上收盘）：不算比分，也不当「今天谁赢」。"""
        self.week()
        self.record([("2026-12-10", "+1.00")])
        rows = [r for r in store.read_jsonl("equity.jsonl") if r.get("date") != "2026-12-10"]
        with open(config.path("equity.jsonl"), "w", encoding="utf-8") as f:
            f.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
        vm = pages.gather("alpha", *pages.refresh())
        self.assertIsNone(vm["rival"]["last"])
        self.assertEqual(vm["rival"]["score"], (0, 0))
        hero = self.hero(self.page())
        self.assertNotIn('class="rv"', hero)                        # 没有能比的那天：那一小块不出现
        self.assertIn('stroke="%s"' % ui.RIVAL_COLOR, hero)         # 线照画

    def test_other_tabs_and_profile_unaffected(self):
        self.week()
        before = {t: on_screen(self.page(t)).split('<div class="tabs"')[1] for t in ("orders", "profile")}
        self.record([("2026-12-11", "1")])
        for t, b in before.items():
            self.assertEqual(on_screen(self.page(t)).split('<div class="tabs"')[1], b)


class TestStaysHome(RivalCase):
    def test_not_in_hall_export(self):
        self.week()
        self.run_cmd("家里人 叫 阿青")
        self.run_cmd("家里人 +7.77 2026-12-11")
        accounts = store.load_json("accounts.json", {})
        text = json.dumps(hall.export("alpha", accounts["alpha"]), ensure_ascii=False)
        for s in ("阿青", "7.77", "rival", "家里人"):
            self.assertNotIn(s, text)

    def test_not_in_pool(self):
        from ashare_sim import pool
        from .test_pool import FakePool
        from .test_hall import KEY, URL
        self.week()
        self.run_cmd("家里人 叫 阿青")
        self.run_cmd("家里人 +7.77 2026-12-11")
        with open(config.path("config.json"), "w", encoding="utf-8") as f:
            json.dump({"hall_url": URL, "hall_key": KEY}, f)
        fake = FakePool()
        from unittest import mock
        with mock.patch.object(pool, "_request", fake):
            self.run_cmd("泳池 今天手气不错")
            self.run_cmd("泳池")
        self.assertTrue(fake.calls)
        text = json.dumps(fake.calls, ensure_ascii=False)
        for s in ("阿青", "7.77"):
            self.assertNotIn(s, text)

    def test_not_in_other_outputs(self):
        self.week()
        self.run_cmd("家里人 叫 阿青")
        self.run_cmd("家里人 +7.77 2026-12-11")
        for cmd in ("briefing", "档案", "review all", "position", "table"):
            out = self.run_cmd(cmd)
            self.assertNotIn("阿青", out, cmd)
            self.assertNotIn("7.77", out, cmd)
