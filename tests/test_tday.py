# -*- coding: utf-8 -*-
"""做T 和收盘结算。

规矩（项目主人定的）：
  - 同一天、同一台机、同一只票，卖出和买进对得上的那部分算一趟 T，先卖后买、先买后卖都算；
    对得上的股数 = min(当天卖出总股数, 当天买入总股数)。
  - T 的盈亏 = 对上的股数 ×（当天卖出均价 − 当天买入均价）− 摊到的两头费用
    （卖出费用按 对上股数/当天卖出总股数 摊，买入佣金按 对上股数/当天买入总股数 摊）。
  - T 对上的那部分持仓成本不变（买回来的继承被卖掉那些老批次的成本），批次日期还是今天（T+1 不破）；
    成交那一刻就生效。
  - 对不上的卖出照旧按批次成本算；对不上的买入就是加仓。
  - 钱包一律收盘后（15:00 以后第一次有人来）结：每只票「做T」一条、「卖出」一条，按卖出当时的比例，亏的照扣；
    漏了的日子下次来时每天补结；只结一次。
  - 升级前的流水不重算、不回扣。

代码和名称都是编的：605999 示例甲（主板）、689901 示例乙（科创板）。期望数字都是手算的，算式写在旁边。
费率：佣金万 2.5 最低 5 元；卖出另收印花税万 5。钱包比例默认 10%。
"""
import contextlib
import io
import os
import random
import shutil
from decimal import ROUND_HALF_UP, Decimal
from unittest import mock

from ashare_sim import allowance, briefing, config, engine, hall, profile, rules, store, sweep
from .fakes import SimCase

import board_server

A, B = "605999", "689901"
NAMES = {A: "示例甲", B: "示例乙"}
FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "tsettle_old")


def cents(x):
    """到分，五入时离零远的那边；先抹掉浮点的零头（六位小数以下）。"""
    return float(Decimal(repr(round(x, 6))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)) + 0.0


def flows(player="alpha"):
    """钱包流水里的结算行：(kind, date, code, pnl, rate, amount, balance)。"""
    return [(f["kind"], f["date"], f.get("code"), f["pnl"], f["rate"], f["amount"], f["balance"])
            for f in store.read_jsonl("allowance.jsonl")
            if f.get("player") == player and f.get("kind") in ("sell", "t")]


def filled(out):
    """回执里有一行以「成交：」开头（「没成交：」不算）。"""
    return any(line.startswith("成交：") for line in out.splitlines())


def balance(player="alpha"):
    return allowance.balance(player)


class TCase(SimCase):
    def px(self, code, price, prev=None):
        self.feed.set(code, price, prev_close=prev if prev is not None else price, name=NAMES[code])

    def ok(self, command):
        out = self.run_cmd(command)
        self.assertTrue(filled(out), out)
        return out

    def pos(self, code=A):
        return self.acct()["positions"].get(code)

    def cost(self, code=A):
        p = self.pos(code)
        return engine.pos_cost(p) if p else 0.0

    def cash(self):
        return self.acct()["cash"]

    def monday_800(self):
        """周一 44.20 买 800 股：金额 35360，佣金 8.84；成本 35368.84，成本价 44.211。"""
        self.px(A, 44.20)
        self.open()
        self.ok("buy %s 800" % A)
        self.assertAlmostEqual(self.cost(), 35368.84, places=6)

    def monday_1000(self):
        """周一 10.00 买 1000 股：金额 10000，佣金 2.5 → 最低 5；成本 10005。"""
        self.px(A, 10.00)
        self.open()
        self.ok("buy %s 1000" % A)


class TestRealExample(TCase):
    """真事：昨天 44.20 买 800；今天 45.68 卖 200，下午 45.12 买回 200。"""

    def test_sell_then_buy_back(self):
        self.monday_800()
        cash0 = self.cash()
        self.at("2026-12-08 10:00")
        self.px(A, 45.68, 44.20)
        out = self.ok("sell %s 200" % A)
        # 卖出 9136：佣金 2.284 → 5，印花税 4.568，费用 9.568（显示 9.57）
        self.assertIn("费用 9.57", out)
        self.assertNotIn("钱包 +", out)                           # 不再当场进钱包
        self.assertIn("收盘后结", out)
        self.assertEqual(flows(), [])
        self.assertEqual(balance(), 0.0)
        self.assertIn("今天有 1 笔等收盘结", self.run_cmd("钱包"))

        self.at("2026-12-08 13:30")
        self.px(A, 45.12, 44.20)
        self.ok("buy %s 200" % A)                                  # 9024，佣金 2.256 → 5
        # 买回来以后当场：800 股，成本还是 35368.84，成本价 44.211
        self.assertEqual(engine.pos_shares(self.pos()), 800)
        self.assertAlmostEqual(self.cost(), 35368.84, places=6)
        self.assertIn("%s) 800股" % A, self.run_cmd("position"))
        self.assertIn("成本44.211", self.run_cmd("position"))
        # 看板持仓也是 44.21
        html = board_server.page("alpha", token="t", tab="holdings")[1]
        self.assertIn("<td>44.21</td>", html)
        # T+1：买回的 200 股今天不能卖，只有老的 600 股能卖
        self.assertEqual(engine.sellable(self.pos(), "2026-12-08"), 600)
        self.assertIn("T+1", self.run_cmd("sell %s 800" % A))
        self.assertEqual(flows(), [])

        self.at("2026-12-08 14:59")                                # 14:59 还在盘中：不结
        self.run_cmd("position")
        self.assertEqual(flows(), [])
        self.assertIn("收盘结", self.run_cmd("history"))

        self.at("2026-12-08 15:00")                                # 15:00 整就结（12/15：三点以后就结算）
        self.run_cmd("position")
        # T = 200 ×（45.68 − 45.12）− 9.568 − 5 = 112 − 14.568 = 97.432 → 97.43；钱包 9.743 → 9.74
        self.assertEqual(flows(), [("t", "2026-12-08", A, 97.43, 0.1, 9.74, 9.74)])
        # 现金：+9136 − 9.568 − 9024 − 5 = +97.432
        self.assertAlmostEqual(self.cash() - cash0, 97.432, places=6)
        # 只结一次：再调用、看板、sweep、第二天都不再记
        self.run_cmd("position")
        board_server.page("alpha", token="t", tab="pocket")
        sweep.sweep()
        self.at("2026-12-09 10:00")
        self.run_cmd("position")
        self.assertEqual(flows(), [("t", "2026-12-08", A, 97.43, 0.1, 9.74, 9.74)])
        self.assertEqual(balance(), 9.74)
        hist = self.run_cmd("history")
        self.assertIn("T +97.43", hist)
        self.assertNotIn("284.22", hist)
        wallet = self.run_cmd("钱包")
        self.assertIn("余额 9.74", wallet)
        self.assertIn("T +97.43", wallet)
        self.assertNotIn("等收盘结", wallet)
        # 第二天买回的那 200 股可以卖了
        self.assertEqual(engine.sellable(self.pos(), "2026-12-09"), 800)

    def test_buy_first_then_sell(self):
        """先买后卖：上午 45.12 买 200，下午 45.68 卖 200（老批次）。今天买的那批继承卖掉的老批次的成本。"""
        self.monday_800()
        self.at("2026-12-08 10:00")
        self.px(A, 45.12, 44.20)
        self.ok("buy %s 200" % A)
        # 还没卖：1000 股，成本 35368.84 + 9029 = 44397.84，成本价 44.39784
        self.assertAlmostEqual(self.cost(), 44397.84, places=6)
        self.assertIn("成本44.398", self.run_cmd("position"))
        self.at("2026-12-08 13:30")
        self.px(A, 45.68, 44.20)
        self.ok("sell %s 200" % A)
        # 卖完当场：800 股，成本 35368.84
        self.assertAlmostEqual(self.cost(), 35368.84, places=6)
        self.assertIn("成本44.211", self.run_cmd("position"))
        lots = self.pos()["lots"]
        self.assertEqual([(l["shares"], l["date"]) for l in lots], [(600, "2026-12-07"), (200, "2026-12-08")])
        self.assertEqual(engine.sellable(self.pos(), "2026-12-08"), 600)
        self.at("2026-12-08 15:30")
        self.run_cmd("position")
        self.assertEqual(flows(), [("t", "2026-12-08", A, 97.43, 0.1, 9.74, 9.74)])


class TestUnchanged(TCase):
    """总资产、现金、手续费、推大厅导出的成交格式都不变；卖出回执不变长。"""

    def t_day(self):
        self.monday_800()
        self.at("2026-12-08 10:00")
        self.px(A, 45.68, 44.20)
        out = self.ok("sell %s 200" % A)
        self.at("2026-12-08 13:30")
        self.px(A, 45.12, 44.20)
        self.ok("buy %s 200" % A)
        return out

    def test_net_worth_and_export(self):
        self.t_day()
        acct = self.acct()
        # 现金：50000 − 35368.84 + 9136 − 9.568 − 9029 = 14728.592
        self.assertAlmostEqual(acct["cash"], 14728.592, places=6)
        # 拿不到行情时按成交价估市值（不含费、不含做T 的调整）：600 × 44.20 + 200 × 45.12 = 35544
        self.assertAlmostEqual(engine.pos_paid(self.pos()), 35544.0, places=6)
        total, _mv = engine.net_worth(acct, {})
        self.assertAlmostEqual(total, 14728.592 + 35544.0, places=6)
        total, _mv = engine.net_worth(acct, {A: {"price": 45.12}})          # 有行情：800 × 45.12
        self.assertAlmostEqual(total, 14728.592 + 36096.0, places=6)
        rows = hall.export("alpha", acct)["trades"]
        self.assertEqual([sorted(r) for r in rows], [["code", "date", "fee", "price", "shares", "side", "tid", "time"]] * 3)
        self.assertEqual([(r["side"], r["shares"], r["price"], r["fee"]) for r in rows],
                         [("buy", 800, 44.2, 8.84), ("sell", 200, 45.68, 9.57), ("buy", 200, 45.12, 5.0)])

    def test_sell_receipt_is_not_longer(self):
        out = self.t_day()
        old = ("成交：卖出 示例甲(605999) 200股 @45.68，金额 9,136.00，费用 9.57，本笔盈亏 +284.22\n"
               "  这笔赚 +284.22，钱包 +28.42")                              # 旧版本的回执原样（tests/fixtures/tsettle_old 造的时候打出来的）
        self.assertLessEqual(len(out), len(old))
        # 卖出那一刻不报盈亏数字：按批次成本算的 +284.22 在当天买回以后不是真盈亏（真盈亏是做T 的差价，收盘后结）
        self.assertEqual(out, "成交：卖出 示例甲(605999) 200股 @45.68，金额 9,136.00，费用 9.57\n"
                              "  钱包收盘后结，当天买回的算T")
        self.assertNotIn("284", out)

    def test_sell_receipt_with_wallet_off(self):
        """钱包关着：不说钱包，也不报那个数，一样说盈亏收盘后结。回执不比以前长。"""
        config.configure(allowance_rate=0)
        self.monday_800()
        self.at("2026-12-08 10:00")
        self.px(A, 45.68, 44.20)
        out = self.ok("sell %s 200" % A)
        old = "成交：卖出 示例甲(605999) 200股 @45.68，金额 9,136.00，费用 9.57，本笔盈亏 +284.22"
        self.assertEqual(out, "成交：卖出 示例甲(605999) 200股 @45.68，金额 9,136.00，费用 9.57，盈亏收盘后结")
        self.assertLessEqual(len(out), len(old))
        self.assertNotIn("钱包", out)
        self.assertEqual(self.last_sell_pnl(), 284.22)                     # 数照样记在流水里，收盘后 history 里看

    def test_briefing_line_after_a_t(self):
        self.t_day()
        self.at("2026-12-09 09:00")
        self.run_cmd("position")
        line = [x for x in briefing.briefing("alpha").splitlines() if "钱包" in x]
        self.assertEqual(line, ["  钱包 9.74 元，昨天 1 笔T，钱包 +9.74"])


class TestPartialAndMany(TCase):
    def test_sell_300_buy_back_200(self):
        """卖 300 买回 200：200 股是 T，100 股是真卖出。"""
        self.monday_1000()
        cash0, cost0 = self.cash(), self.cost()
        self.at("2026-12-08 10:00")
        self.px(A, 11.00, 10.00)
        self.ok("sell %s 300" % A)          # 3300：佣金 0.825 → 5，印花税 1.65，费 6.65；老批次成本 3000 + 1.5 = 3001.5
        self.at("2026-12-08 13:30")
        self.px(A, 10.50, 10.00)
        self.ok("buy %s 200" % A)           # 2100：佣金 5
        # 持仓：老批次剩 700 股，成本 7003.5；买回的 200 股继承 3001.5 × 200/300 = 2001.0；合计 9004.5
        self.assertEqual(engine.pos_shares(self.pos()), 900)
        self.assertAlmostEqual(self.cost(), 9004.5, places=6)
        self.at("2026-12-08 15:30")
        self.run_cmd("position")
        # T = 200 × (11 − 10.5) − 6.65 × 200/300 − 5 × 200/200 = 100 − 4.4333 − 5 = 90.5667 → 90.57，钱包 9.057 → 9.06
        # 真卖出 = 100/300 ×（3300 − 3001.5 − 6.65）= 291.85 / 3 = 97.2833 → 97.28，钱包 9.728 → 9.73
        self.assertEqual(flows(), [("t", "2026-12-08", A, 90.57, 0.1, 9.06, 9.06),
                                   ("sell", "2026-12-08", A, 97.28, 0.1, 9.73, 18.79)])
        # 恒等式：现金 +3300 − 6.65 − 2100 − 5 = 1188.35；持仓成本 9004.5 − 10005 = −1000.5；合计 187.85 = 90.57 + 97.28
        self.assertAlmostEqual(self.cash() - cash0, 1188.35, places=6)
        self.assertAlmostEqual(self.cost() - cost0, -1000.5, places=6)
        self.assertIn("T +90.57 卖出 +97.28", self.run_cmd("history"))

    def test_many_trades_one_day(self):
        """一天里同一只票卖 200、买 300、卖 100、买 100。"""
        self.monday_1000()
        self.at("2026-12-08 10:00")
        self.px(A, 11.00, 10.00)
        self.ok("sell %s 200" % A)          # 2200，费 5 + 1.1 = 6.1；老批次成本 2001.0
        self.at("2026-12-08 10:30")
        self.px(A, 10.60, 10.00)
        self.ok("buy %s 300" % A)           # 3180，佣金 5
        self.at("2026-12-08 13:30")
        self.px(A, 10.80, 10.00)
        self.ok("sell %s 100" % A)          # 1080，费 5 + 0.54 = 5.54；老批次成本 1000.5
        self.at("2026-12-08 14:00")
        self.px(A, 10.40, 10.00)
        self.ok("buy %s 100" % A)           # 1040，佣金 5
        # 卖 300 股共 3280、费 11.64，老批次成本 3001.5；买 400 股共 4220、佣金 10；对上 300
        # 持仓：老批次 700 股 7003.5；今天的 400 股 = 3001.5（继承）+ 100 × 4230/400 = 1057.5 → 4059；合计 11062.5
        self.assertEqual(engine.pos_shares(self.pos()), 1100)
        self.assertAlmostEqual(self.cost(), 11062.5, places=6)
        self.at("2026-12-08 15:30")
        self.run_cmd("position")
        # T = 300 × (3280/300 − 4220/400) − 11.64 − 10 × 300/400 = 3280 − 3165 − 11.64 − 7.5 = 95.86；钱包 9.586 → 9.59
        self.assertEqual(flows(), [("t", "2026-12-08", A, 95.86, 0.1, 9.59, 9.59)])

    def test_two_codes_do_not_mix(self):
        """卖示例乙、买示例甲：不是同一只票，不算 T。"""
        self.px(A, 10.00)
        self.px(B, 50.00)
        self.open()
        self.ok("buy %s 1000" % A)          # 10005
        self.ok("buy %s 400" % B)           # 20000，佣金 5 → 20005
        self.at("2026-12-08 10:00")
        self.px(B, 52.00, 50.00)
        self.ok("sell %s 200" % B)          # 10400，费 5 + 5.2 = 10.2；成本 10000 + 2.5 = 10002.5
        self.px(A, 10.50, 10.00)
        self.ok("buy %s 200" % A)           # 2100 + 5
        self.assertAlmostEqual(self.cost(A), 12110.0, places=6)     # 10005 + 2105：普通加仓
        self.assertAlmostEqual(self.cost(B), 10002.5, places=6)
        self.assertEqual(flows(), [])                              # 收盘前不结
        self.at("2026-12-08 15:30")
        self.run_cmd("position")
        # 示例乙真卖出：10400 − 10002.5 − 10.2 = 387.30，钱包 38.73
        self.assertEqual(flows(), [("sell", "2026-12-08", B, 387.3, 0.1, 38.73, 38.73)])

    def test_next_day_buy_back_is_not_t(self):
        self.monday_1000()
        self.at("2026-12-08 10:00")
        self.px(A, 11.20, 10.00)
        self.ok("sell %s 300" % A)          # 3360，费 5 + 1.68 = 6.68；成本 3001.5
        self.assertEqual(flows(), [])
        self.at("2026-12-09 10:00")
        self.px(A, 10.50, 11.20)
        self.ok("buy %s 300" % A)           # 3150 + 5
        # 3360 − 3001.5 − 6.68 = 351.82，钱包 35.182 → 35.18（周三第一次调用时补结周二）
        self.assertEqual(flows(), [("sell", "2026-12-08", A, 351.82, 0.1, 35.18, 35.18)])
        self.assertAlmostEqual(self.cost(), 7003.5 + 3155, places=6)
        self.at("2026-12-09 15:30")
        self.run_cmd("position")
        self.assertEqual(len(flows()), 1)                          # 周三只买不卖：没有结算行

    def test_t_loss_is_deducted(self):
        self.monday_1000()
        self.at("2026-12-08 10:00")
        self.px(A, 10.00, 10.00)
        self.ok("sell %s 200" % A)          # 2000，费 5 + 1 = 6
        self.px(A, 10.20, 10.00)
        self.ok("buy %s 200" % A)           # 2040 + 5
        self.at("2026-12-08 15:30")
        self.run_cmd("position")
        # T = 2000 − 2040 − 6 − 5 = −51.00，钱包 −5.10
        self.assertEqual(flows(), [("t", "2026-12-08", A, -51.0, 0.1, -5.1, -5.1)])
        self.assertAlmostEqual(self.cost(), 10005.0, places=6)     # 成本不变


class TestSettleTiming(TCase):
    def test_missed_days_are_settled_one_by_one(self):
        """周二、周三结算那一步都没做成（比如出错了）：周四第一次有人来，两天各结各的，只结一次。"""
        self.monday_1000()
        def boom(accounts=None):
            raise RuntimeError("结算这一步出错了")
        with mock.patch.object(allowance, "sync", boom), \
                contextlib.redirect_stderr(io.StringIO()):
            self.at("2026-12-08 10:00")
            self.px(A, 10.00, 10.00)
            self.ok("sell %s 200" % A)      # 周二 T −51.00（同 test_t_loss_is_deducted）
            self.px(A, 10.20, 10.00)
            self.ok("buy %s 200" % A)
            self.at("2026-12-08 15:30")
            self.run_cmd("position")
            self.at("2026-12-09 10:00")
            self.px(A, 11.00, 10.20)
            self.ok("sell %s 300" % A)      # 周三卖 300 @11：3300，费 6.65；老批次（800 股 8004）成本 3000 + 1.5 = 3001.5
            self.at("2026-12-09 15:30")
            self.run_cmd("position")
        self.assertEqual(flows(), [])
        self.at("2026-12-10 10:00")
        self.run_cmd("position")
        self.run_cmd("position")
        # 周三：3300 − 3001.5 − 6.65 = 291.85，钱包 29.185 → 29.19
        self.assertEqual(flows(), [("t", "2026-12-08", A, -51.0, 0.1, -5.1, -5.1),
                                   ("sell", "2026-12-09", A, 291.85, 0.1, 29.19, 24.09)])

    def test_board_and_sweep_settle_too(self):
        self.monday_1000()
        self.at("2026-12-08 10:00")
        self.px(A, 10.00, 10.00)
        self.ok("sell %s 200" % A)
        self.at("2026-12-08 14:00")
        sweep.sweep()
        self.assertEqual(flows(), [])
        self.at("2026-12-08 15:10")
        sweep.sweep()                       # 没有机来，托管的 sweep 也结
        # 2000 − 老批次成本 2000 + 1.0 − 卖出费 6 = −7.00，钱包 −0.70
        self.assertEqual(flows(), [("sell", "2026-12-08", A, -7.0, 0.1, -0.7, -0.7)])
        board_server.page("alpha", token="t", tab="pocket")
        self.assertEqual(len(flows()), 1)

    def test_fill_after_settling_books_only_the_difference(self):
        """结过以后那天又成交了一笔（开盘前挂的限价单，收盘后才有人来撮合到）：补一行差额，不重记。"""
        self.monday_1000()
        self.at("2026-12-08 09:00")
        self.px(A, 10.00, 10.00)
        self.assertIn("挂单", self.run_cmd("sell %s 200 @11" % A))        # 开盘前挂的：当天摸到过 11 就算
        self.at("2026-12-08 10:00")
        self.px(A, 10.50, 10.00)
        self.ok("sell %s 300" % A)          # 3150，费 5 + 1.575 = 6.575；成本 3000 + 1.5 → 141.925
        self.at("2026-12-08 15:10")
        sweep.sweep()
        # 141.925 → 141.93，钱包 14.193 → 14.19
        self.assertEqual(flows(), [("sell", "2026-12-08", A, 141.93, 0.1, 14.19, 14.19)])
        self.at("2026-12-08 15:20")
        self.feed.set(A, 10.80, prev_close=10.00, open=10.50, high=11.00, name=NAMES[A])
        self.run_cmd("position")            # 撮合到那张限价单：@11，2200 − 费 6.1 − 成本 (2000 + 1.0) = 192.90
        # 这天合起来 141.925 + 192.9 = 334.825 → 334.83，钱包 33.483 → 33.48；补的差额：+192.90，钱包 +19.29
        self.assertEqual(flows(), [("sell", "2026-12-08", A, 141.93, 0.1, 14.19, 14.19),
                                   ("sell", "2026-12-08", A, 192.9, 0.1, 19.29, 33.48)])
        self.run_cmd("position")
        sweep.sweep()
        self.assertEqual(len(flows()), 2)

    def test_wallet_off_sells_are_not_settled_later(self):
        config.configure(allowance_rate=0)
        self.monday_1000()
        self.at("2026-12-08 10:00")
        self.px(A, 11.00, 10.00)
        out = self.ok("sell %s 300" % A)
        self.assertNotIn("钱包", out)
        config.configure(allowance_rate=0.1)
        self.at("2026-12-08 15:30")
        self.run_cmd("position")
        self.assertEqual(flows(), [])
        self.assertIn("+291.85", self.run_cmd("history"))           # 盈亏照样有，只是不进钱包


class TestLegacyData(TCase):
    """旧版本（5afa2fa）造的数据目录：周一 44.20 买 800；周二 10:00 45.68 卖 200，旧口径当场进了钱包 +28.42。
    升级以后：不重算、不回扣，照旧显示；之后的新成交按新规矩。"""

    def load_old(self):
        for n in os.listdir(FIXTURE):
            shutil.copy(os.path.join(FIXTURE, n), os.path.join(self.home, n))
        self.px(A, 45.68, 44.20)

    def test_old_sell_is_not_settled_again(self):
        self.load_old()
        self.at("2026-12-08 11:00")
        self.assertEqual(balance(), 28.42)
        self.assertIn("+284.22", self.run_cmd("history"))
        self.at("2026-12-08 13:30")
        self.px(A, 45.12, 44.20)
        self.ok("buy %s 200" % A)           # 升级前那笔卖出不跟它配成 T：普通加仓
        # 600 × 44.20 + 6.63 + 9024 + 5 = 35555.63
        self.assertAlmostEqual(self.cost(), 35555.63, places=6)
        self.at("2026-12-08 15:30")
        self.run_cmd("position")
        self.assertEqual(balance(), 28.42)                         # 不回扣、不再结第二遍
        self.assertEqual(len([f for f in store.read_jsonl("allowance.jsonl") if f.get("kind") in ("sell", "t")]), 1)
        self.assertIn("+284.22", self.run_cmd("history"))

        # 周三按新规矩：卖 200 @46.00（老批次 600 股：8840 + 6.63 × 200/600 = 2.21 → 8842.21），买回 200 @45.50
        self.at("2026-12-09 10:00")
        self.px(A, 46.00, 45.12)
        self.ok("sell %s 200 #2" % A)       # 9200：佣金 5，印花税 4.6，费 9.6（#2：跟周二那句一样，免得被当成重发）
        self.at("2026-12-09 13:30")
        self.px(A, 45.50, 45.12)
        self.ok("buy %s 200 #2" % A)        # 9100 + 5
        self.assertAlmostEqual(self.cost(), 35555.63, places=6)
        self.at("2026-12-09 15:30")
        self.run_cmd("position")
        # T = 9200 − 9100 − 9.6 − 5 = 85.40，钱包 8.54；余额 28.42 + 8.54 = 36.96
        self.assertEqual(flows()[-1], ("t", "2026-12-09", A, 85.4, 0.1, 8.54, 36.96))
        self.assertEqual(balance(), 36.96)
        hist = self.run_cmd("history")
        self.assertIn("+284.22", hist)
        self.assertIn("T +85.40", hist)


class TestDisplays(TCase):
    """history、复盘、档案、看板（今日成交、历史成交、钱包）读的是同一个结果。"""

    def build(self):
        self.monday_1000()
        self.at("2026-12-08 10:00")
        self.px(A, 11.00, 10.00)
        self.ok("sell %s 300" % A)          # T 90.57 + 真卖出 97.28（同 test_sell_300_buy_back_200）
        self.at("2026-12-08 13:30")
        self.px(A, 10.50, 10.00)
        self.ok("buy %s 200" % A)

    def test_before_close(self):
        self.build()
        self.assertIn("盈亏收盘结", self.run_cmd("history"))
        html = board_server.page("alpha", token="t", tab="orders")[1]
        self.assertIn("<td>收盘结</td>", html)
        st, html = board_server.page("alpha", token="t", tab="orders", view="history")
        self.assertIn("卖出 0 笔，其中赚钱 0 笔，合计盈亏 +0.00", html)   # 没结的不算
        self.assertIn("今天有 1 笔等收盘结", self.run_cmd("钱包"))

    def test_after_close(self):
        self.build()
        self.at("2026-12-08 15:30")
        html = board_server.page("alpha", token="t", tab="orders", view="history")[1]
        self.assertIn("T +90.57 卖出 +97.28", html)
        # 一趟 T 一笔、一次真卖出一笔：2 笔，都赚；合计 187.85
        self.assertIn('卖出 2 笔（含T 1 笔），其中赚钱 2 笔，合计盈亏 <span class="up">+187.85'
, html)
        pocket = board_server.page("alpha", token="t", tab="pocket")[1]
        self.assertIn("示例甲 T", pocket)
        self.assertIn("示例甲 卖出", pocket)
        s = profile.score(self.acct(), 0.0, None)
        self.assertEqual((s["sells"], s["wins"]), (2, 2))
        self.at("2026-12-09 15:30")
        self.run_cmd("position")
        self.assertIn("卖出 2 笔（含T 1 笔），赚钱 2 笔", self.run_cmd("review week"))


class TestIdentity(TCase):
    """几组随机（种子固定）的买卖：每天每只票，结出来的「做T + 卖出」= 现金变化 + 持仓成本变化（到分），
    做T 那一行的数按规矩第 2 条从成交本身算。"""

    SLOTS = ("10:00", "10:30", "11:00", "13:10", "13:40", "14:30")
    DAYS = ("2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-14", "2026-12-15")

    def one_seed(self, seed):
        rnd = random.Random(seed)
        last = {A: 10.00, B: 20.00}
        self.px(A, last[A])
        self.px(B, last[B])
        self.open()
        self.ok("buy %s 2000" % A)
        self.ok("buy %s 600" % B)
        n = 0
        checked = {"t": 0, "sell": 0}
        for d in self.DAYS:
            prev = dict(last)
            day = {c: {"cash": 0.0, "cost0": self.cost(c), "S": 0, "Samt": 0.0, "sf": 0.0,
                       "B": 0, "Bamt": 0.0, "bf": 0.0} for c in (A, B)}
            for slot in self.SLOTS:
                self.at("%s %s" % (d, slot))
                c = rnd.choice((A, B))
                px = round(prev[c] * (1 + rnd.uniform(-0.04, 0.04)), 2)
                self.px(c, px, prev[c])
                last[c] = px
                pos = self.pos(c)
                can = engine.sellable(pos, d) if pos else 0
                side = "sell" if can and rnd.random() < 0.5 else "buy"
                if side == "sell":
                    k = 100 * rnd.randint(1, can // 100) if c == A else rnd.randint(1, can)
                    if c == A and k == 0:
                        continue
                else:
                    k = 100 * rnd.randint(1, 4) if c == A else rnd.randint(200, 300)
                n += 1
                before = self.cash()
                out = self.run_cmd("%s %s %d #%d" % (side, c, k, n))
                if not filled(out):
                    continue
                g = day[c]
                g["cash"] += self.cash() - before
                amt = k * px
                if side == "sell":
                    g["S"] += k
                    g["Samt"] += amt
                    g["sf"] += rules.sell_fee(amt, c)
                else:
                    g["B"] += k
                    g["Bamt"] += amt
                    g["bf"] += rules.buy_fee(amt)
            self.at("%s 14:50" % d)
            self.run_cmd("position")
            self.assertEqual([f for f in flows() if f[1] == d], [], "收盘前不结")
            self.at("%s 15:30" % d)
            self.run_cmd("position")
            for c in (A, B):
                g = day[c]
                got = {f[0]: f[3] for f in flows() if f[1] == d and f[2] == c}
                total = cents(g["cash"] + self.cost(c) - g["cost0"])
                m = min(g["S"], g["B"])
                if m:
                    t = cents(m * (g["Samt"] / g["S"] - g["Bamt"] / g["B"])
                              - g["sf"] * m / g["S"] - g["bf"] * m / g["B"])
                    self.assertEqual(got.get("t"), t, (seed, d, c))
                    checked["t"] += 1
                else:
                    self.assertNotIn("t", got, (seed, d, c))
                if g["S"] > m:
                    checked["sell"] += 1
                    self.assertIn("sell", got, (seed, d, c))
                else:
                    self.assertNotIn("sell", got, (seed, d, c))
                self.assertEqual(round(sum(got.values()), 2), total, (seed, d, c, got))
        return checked

    def test_identity_with_fixed_seeds(self):
        seen = {"t": 0, "sell": 0}
        for seed in (1, 7, 42, 2026):
            with self.subTest(seed=seed):
                self.tearDown()
                self.setUp()
                for k, v in self.one_seed(seed).items():
                    seen[k] += v
        self.assertGreater(seen["t"], 5)                          # 确实走到了T，也走到了真卖出
        self.assertGreater(seen["sell"], 5)
