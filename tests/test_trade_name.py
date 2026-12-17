# -*- coding: utf-8 -*-
"""流水里把代码记成名字的老行（行情源当时没给名字）：显示时换上真名字，流水本身不改。"""
import unittest

from ashare_sim import engine


class TradeName(unittest.TestCase):
    def test_other_row_knows(self):
        trades = [{"code": "688676", "name": "金盘科技"}, {"code": "688676", "name": "688676"}]
        names = engine.trade_names(trades)
        self.assertEqual(engine.trade_name(trades[1], names), "金盘科技")
        self.assertEqual(trades[1]["name"], "688676")          # 流水不回改

    def test_position_knows(self):
        t = {"code": "688676", "name": "688676"}
        acct = {"positions": {"688676": {"name": "金盘科技", "lots": []}}}
        self.assertEqual(engine.trade_name(t, engine.trade_names([t], acct)), "金盘科技")

    def test_nobody_knows(self):
        t = {"code": "600000", "name": ""}
        self.assertEqual(engine.trade_name(t, engine.trade_names([t])), "600000")

    def test_own_name_wins(self):
        t = {"code": "600000", "name": "浦发银行"}
        self.assertEqual(engine.trade_name(t, {"600000": "别的"}), "浦发银行")


if __name__ == "__main__":
    unittest.main()
