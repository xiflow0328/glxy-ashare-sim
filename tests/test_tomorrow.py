# -*- coding: utf-8 -*-
"""「明天」的预约单：排到下一个交易日（语义不变），回执里写清楚排到的日期和星期；
过了零点、今天开盘之前敲「明天」，多半心里想的是马上要来的这个交易日，回执多提醒半句。
代码是编的（605999 示例甲）。"""
from .fakes import SimCase

A = "605999"
HINT = "现在还没开盘，要今天的就别写明天"


class TomorrowCase(SimCase):
    def setUp(self):
        super().setUp()
        self.feed.set(A, 10.0, name="示例甲")
        self.open()

    def book(self, at, cmd="buy %s 100 @9.50 明天" % A):
        self.at(at)
        out = self.run_cmd(cmd)
        return out, self.orders()[-1]


class TestTomorrow(TomorrowCase):
    def test_after_midnight_before_open(self):
        """周四 00:40 敲「明天」：照旧排到下一个交易日（周五），回执写明周五，并提醒半句。"""
        out, o = self.book("2026-12-10 00:40")
        self.assertEqual(o["valid_date"], "2026-12-11")
        self.assertIn("2026-12-11（周五）当天有效", out)
        self.assertIn(HINT, out)
        self.assertEqual(out, "预约 [1]：买入 示例甲(605999) 100股 @9.50，2026-12-11（周五）当天有效（现价 10.00）。"
                              "cancel 1 可撤。\n  " + HINT + "。")

    def test_pre_open_morning_too(self):
        out, o = self.book("2026-12-10 09:20")
        self.assertEqual(o["valid_date"], "2026-12-11")
        self.assertIn(HINT, out)

    def test_in_session_and_after_close_no_hint(self):
        out, o = self.book("2026-12-10 10:00")
        self.assertEqual(o["valid_date"], "2026-12-11")
        self.assertIn("2026-12-11（周五）当天有效", out)
        self.assertNotIn(HINT, out)
        out, o = self.book("2026-12-11 16:00", "buy %s 200 @9 明天" % A)    # 周五收盘后：排到下周一
        self.assertEqual(o["valid_date"], "2026-12-14")
        self.assertIn("2026-12-14（周一）当天有效", out)
        self.assertNotIn(HINT, out)

    def test_weekend_night_no_hint(self):
        """周六凌晨不是交易日：本来就没有「今天开盘」，不提醒。"""
        out, o = self.book("2026-12-12 00:40")
        self.assertEqual(o["valid_date"], "2026-12-14")
        self.assertIn("2026-12-14（周一）当天有效", out)
        self.assertNotIn(HINT, out)
