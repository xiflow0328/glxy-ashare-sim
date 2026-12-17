# -*- coding: utf-8 -*-
"""概念：不带参数看今天的概念板块榜（领涨/领跌前 5，按行情或制度机械分组的「概念」不算），
带一个代码看这只票属于哪些行业和概念。数据全是编的。"""
import mcp_server
from ashare_sim import config, marketdata
from .fakes import SimCase
from .test_profile import no_six_digits


class ConceptCase(SimCase):
    def setUp(self):
        super().setUp()
        b = self.boards
        for i, pct in enumerate((4.0, 3.0, 2.0, 1.0, 0.5, -0.5, -1.0, -2.0)):
            b.add_board("gn", "pt0299990%d" % i, "示例概念%d" % i, pct)
        b.add_board("gn", "pt02999990", "昨日涨停", 9.0)          # 机械分组：不进榜
        b.add_board("gn", "pt02999991", "融资融券", -9.0)
        b.plates["609001"] = {"name": "示例甲", "industry": ["示例行业甲", "示例行业甲Ⅱ"],
                              "concept": ["示例概念1", "融资融券", "示例概念2", "沪股通"]}

    def calls(self, kind):
        return [c for c in self.boards.calls if c[0] == kind]


class TestConceptRank(ConceptCase):
    def test_rank_without_mechanical_groups(self):
        out = self.run_cmd("概念")
        lines = out.splitlines()
        self.assertEqual(lines[0], "概念板块（12-07 盘中 10:00）")
        self.assertEqual(lines[1], "  领涨 示例概念0+4.00% 示例概念1+3.00% 示例概念2+2.00% 示例概念3+1.00% 示例概念4+0.50%")
        self.assertEqual(lines[2], "  领跌 示例概念7-2.00% 示例概念6-1.00% 示例概念5-0.50% 示例概念4+0.50% 示例概念3+1.00%")
        self.assertEqual(len(lines), 3)
        self.assertNotIn("昨日涨停", out)
        self.assertNotIn("融资融券", out)

    def test_aliases(self):
        out = self.run_cmd("概念")
        for cmd in ("concept", "板块 概念", "sector concept", "sector gn"):
            self.assertEqual(self.run_cmd(cmd), out, cmd)

    def test_asks_wide_enough_to_survive_the_filter(self):
        self.run_cmd("概念")
        self.assertEqual(self.calls("rank"), [("rank", "gn", marketdata.CONCEPT_WIDE)])
        self.run_cmd("概念")
        self.assertEqual(len(self.calls("rank")), 1)          # 跟行业榜一样缓存

    def test_failure(self):
        self.boards.fail = OSError("down")
        self.assertEqual(self.run_cmd("概念"), "概念行情暂时取不到（OSError），稍后再试。")
        self.assertEqual(self.run_cmd("概念 605999"), "概念行情暂时取不到（OSError），稍后再试。")
        self.assertEqual(self.run_cmd("板块 概念"), "概念行情暂时取不到（OSError），稍后再试。")


class TestStockPlates(ConceptCase):
    def test_industry_and_concepts_of_a_stock(self):
        out = self.run_cmd("概念 609001")
        self.assertEqual(out, "示例甲(609001) 所属板块\n"
                              "  行业 示例行业甲 / 示例行业甲Ⅱ\n"
                              "  概念 示例概念1、示例概念2")
        self.assertEqual(self.run_cmd("concept sh609001"), out)

    def test_cached_for_hours(self):
        self.run_cmd("概念 609001")
        self.at("2026-12-07 14:00")
        self.run_cmd("概念 609001")
        self.assertEqual(self.calls("plates"), [("plates", "609001")])

    def test_unknown_code(self):
        self.assertEqual(self.run_cmd("概念 009001"), "查无此代码：009001")

    def test_no_name_and_no_concepts(self):
        self.boards.plates["009002"] = {"name": "", "industry": ["示例行业乙"], "concept": []}
        self.assertEqual(self.run_cmd("概念 009002"), "009002 所属板块\n  行业 示例行业乙")

    def test_long_concept_list_is_cut(self):
        self.boards.plates["009003"] = {"name": "示例丙", "industry": [],
                                        "concept": ["示例概念%02d" % i for i in range(20)]}
        out = self.run_cmd("概念 009003")
        self.assertIn("示例概念11", out)
        self.assertNotIn("示例概念12", out)
        self.assertIn("等 20 个", out)
        self.assertLess(len(out), 300)

    def test_code_is_checked_before_asking_anyone(self):
        for bad in ("12345", "1234567", "abcdef", "６０９００１", "609001/x", "609001?a=1", "../x", "sh"):
            out = self.run_cmd("概念 " + bad)
            self.assertIn("6 位数字", out, bad)
        self.assertIn("用法", self.run_cmd("概念 609001 609002"))
        self.assertEqual(self.boards.calls, [])

    def test_index_codes_are_turned_away(self):
        out = self.run_cmd("概念 sh000001")
        self.assertIn("指数", out)
        self.assertEqual(self.boards.calls, [])

    def test_counts_against_the_rate_limit(self):
        config.configure(rate_per_min=1)
        self.run_cmd("概念 609001")
        self.assertIn("查得太勤了", self.run_cmd("concept"))

    def test_help_and_tool_list(self):
        hlp = self.run_cmd("help")
        self.assertIn("概念 [代码]", hlp)
        no_six_digits(self, hlp)
        self.assertIn("概念", str(mcp_server.TOOLS))
        no_six_digits(self, marketdata.CONCEPT_USAGE)
        no_six_digits(self, marketdata.CODE_RULE)
