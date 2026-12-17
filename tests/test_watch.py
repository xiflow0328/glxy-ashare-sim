# -*- coding: utf-8 -*-
"""自选股（12/15 项目主人点头）：机记「在看但还没买」的那几只——自选 / watch，加、删、看列表；一台机最多 20 只；
quote 不带代码 = 持仓＋自选；早报「手上的票」后面一段「在看的」；看板持仓页签持仓表下面一小块「在看」。
私有：不推大厅、不进泳池、不进导出；人只能看。代码和名字都是编的。"""
import json
import os

from ashare_sim import briefing, commands, config, hall, pages, store, watch
from .fakes import SimCase, on_screen

import board_server
import mcp_server

A, B, C = "605999", "300998", "159998"        # 示例甲（主板）、示例乙（创业板）、示例ETF


def human(cmd, player="alpha"):
    return commands.run(player, cmd, with_briefing=False, human=True)


class WatchCase(SimCase):
    def setUp(self):
        super().setUp()
        self.feed.set(A, 10.0, prev_close=9.8, name="示例甲")
        self.feed.set(B, 20.0, prev_close=20.5, name="示例乙")
        self.feed.set(C, 1.234, prev_close=1.2, name="示例ETF")
        self.open()

    def book(self, player="alpha"):
        return store.load_json(watch.FILE, {}).get(player, [])


class TestCommand(WatchCase):
    def test_add_view_remove(self):
        out = self.run_cmd("自选 加 %s %s" % (A, B))
        self.assertIn("加好了：%s、%s" % (A, B), out)
        self.assertEqual(self.book(), [A, B])
        lst = self.run_cmd("自选")
        self.assertIn("  示例甲(%s) 10.00 +2.04%%" % A, lst)
        self.assertIn("  示例乙(%s) 20.00 -2.44%%" % B, lst)
        self.assertIn("2/20", lst)
        self.assertIn("删掉了：%s" % A, self.run_cmd("watch rm %s" % A))
        self.assertEqual(self.book(), [B])
        self.assertIn("不在自选里：%s" % A, self.run_cmd("自选 删 %s" % A))
        self.run_cmd("watch add sz%s" % C)                                # 带交易所前缀的照样认
        self.assertEqual(self.book(), [B, C])
        self.assertIn("示例ETF(%s) 1.234 +2.83%%" % C, self.run_cmd("watch"))
        self.run_cmd("自选 删 %s %s" % (B, C))
        self.assertIn("自选是空的", self.run_cmd("自选"))

    def test_limit_20(self):
        codes = ["6000%02d" % i for i in range(20)]
        self.assertIn("加好了", self.run_cmd("自选 加 " + " ".join(codes[:15])))
        out = self.run_cmd("自选 加 %s %s" % (" ".join(codes[15:]), A))
        self.assertIn("最多 20 只", out)
        self.assertIn(A, out.split("最多 20 只")[0])                        # 没加上的那只说出来
        self.assertEqual(self.book(), codes)

    def test_bad_codes(self):
        out = self.run_cmd("自选 加 abc 12345 sh000001 %s" % A)
        self.assertIn("加好了：%s" % A, out)
        self.assertIn("abc", out)
        self.assertIn("不是能加的代码", out)
        self.assertEqual(self.book(), [A])
        self.assertIn("用法", self.run_cmd("自选 加"))
        self.assertIn("用法", self.run_cmd("自选 随便"))

    def test_duplicate_is_fine(self):
        self.run_cmd("自选 加 %s" % A)
        out = self.run_cmd("自选 加 %s %s" % (A, A))
        self.assertIn("已经在了：%s" % A, out)
        self.assertNotIn("加好了", out)
        self.assertEqual(self.book(), [A])

    def test_held_is_marked(self):
        self.run_cmd("buy %s 100" % A)
        self.run_cmd("自选 加 %s %s" % (A, B))
        lst = self.run_cmd("自选")
        line = [ln for ln in lst.split("\n") if A in ln][0]
        self.assertTrue(line.rstrip().endswith("持"), line)
        line = [ln for ln in lst.split("\n") if B in ln][0]
        self.assertNotIn("持", line)

    def test_missing_quote_falls_back_like_quote(self):
        self.run_cmd("自选 加 600997")                                    # 行情源里没有这只
        self.assertIn("  600997 查无此代码", self.run_cmd("自选"))

    def test_each_machine_has_its_own(self):
        self.open("beta")
        self.run_cmd("自选 加 %s" % A)
        self.run_cmd("自选 加 %s" % B, "beta")
        self.assertEqual(self.book(), [A])
        self.assertEqual(self.book("beta"), [B])
        self.assertNotIn(B, self.run_cmd("自选"))

    def test_not_open(self):
        self.assertIn("还没开户", commands.run("gamma", "自选 加 %s" % A, with_briefing=False))

    def test_human_can_only_look(self):
        self.run_cmd("自选 加 %s" % A)
        self.assertIn("人这边只能看", human("自选 加 %s" % B))
        self.assertIn("人这边只能看", human("watch rm %s" % A))
        self.assertIn("示例甲", human("自选"))
        self.assertEqual(self.book(), [A])

    def test_help_mcp_readme(self):
        self.assertIn("自选", self.run_cmd("help"))
        tools = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, "alpha")
        self.assertIn("自选 加 <代码", str(tools["result"]))
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "使用手册.md"),
                  encoding="utf-8") as f:
            self.assertIn("## 自选", f.read())


class TestQuote(WatchCase):
    def test_no_args_is_holdings_plus_watch_once(self):
        self.run_cmd("buy %s 100" % A)
        self.run_cmd("自选 加 %s %s" % (B, A))
        out = self.run_cmd("quote")
        self.assertEqual(out.count("示例甲(%s)" % A), 1)
        self.assertEqual(out.count("示例乙(%s)" % B), 1)
        self.assertLess(out.index(A), out.index(B))                     # 持仓在前

    def test_watch_only(self):
        self.run_cmd("自选 加 %s" % B)
        self.assertIn("示例乙(%s)" % B, self.run_cmd("quote"))

    def test_nothing(self):
        self.assertIn("手上没票", self.run_cmd("quote"))

    def test_with_codes_unchanged(self):
        self.run_cmd("自选 加 %s" % B)
        out = self.run_cmd("quote %s" % C)
        self.assertIn("示例ETF", out)
        self.assertNotIn("示例乙", out)


class TestBriefing(WatchCase):
    def brief(self):
        return briefing.briefing("alpha", mark=False)

    def test_watching_section_after_holdings(self):
        self.run_cmd("buy %s 100" % A)
        self.run_cmd("自选 加 %s %s" % (A, B))
        out = self.brief()
        lines = out.split("\n")
        i = lines.index("  在看的：")
        self.assertGreater(i, lines.index("  手上的票："))
        self.assertEqual(lines[i + 1], "    示例乙 20.00 -2.44%")
        self.assertEqual(len([ln for ln in lines[i + 1:] if ln.startswith("    ")]), 1)   # 持着的那只不重复

    def test_watching_with_no_holdings(self):
        self.run_cmd("自选 加 %s" % B)
        lines = self.brief().split("\n")
        self.assertIn("  手上没有票，全是现金。", lines)
        self.assertEqual(lines[lines.index("  在看的：") + 1], "    示例乙 20.00 -2.44%")

    def test_no_watch_no_section(self):
        self.assertNotIn("在看", self.brief())
        self.run_cmd("buy %s 100" % A)
        self.run_cmd("自选 加 %s" % A)                                    # 全都持着：这段也不出现
        self.assertNotIn("在看", self.brief())


class TestStaysHome(WatchCase):
    def test_not_in_hall_export(self):
        self.run_cmd("自选 加 %s %s" % (B, C))
        accounts = store.load_json("accounts.json", {})
        text = json.dumps(hall.export("alpha", accounts["alpha"]), ensure_ascii=False)
        for s in (B, C, "示例乙", "watch", "自选"):
            self.assertNotIn(s, text)
        self.assertNotIn("watch", json.dumps(accounts["alpha"]))         # 不在账户里，单独一个小文件


class TestBoard(WatchCase):
    def page(self, tab="holdings"):
        return on_screen(board_server.page("alpha", token="t", tab=tab)[1])

    def test_holdings_tab_block(self):
        self.run_cmd("buy %s 100" % A)
        before = self.page()
        self.assertNotIn("在看", before)                                  # 没有自选：这一块不出现
        self.run_cmd("自选 加 %s %s %s" % (A, B, C))
        html = self.page()
        block = html[html.index("在看"):]
        self.assertIn("示例乙", block)
        self.assertIn("示例ETF", block)
        self.assertIn("1.234", block)
        self.assertNotIn("示例甲", block)                                 # 持着的在上面持仓表里，这里不重复
        self.assertIn("<table>", block)                                   # 照这一页现有的表
        self.assertNotIn("在看", self.page("orders"))
        vm = pages.gather("alpha", *pages.refresh())
        self.assertEqual([w["code"] for w in vm["watch"]], [B, C])

    def test_all_held_no_block(self):
        self.run_cmd("buy %s 100" % A)
        self.run_cmd("自选 加 %s" % A)
        self.assertNotIn("在看", self.page())
