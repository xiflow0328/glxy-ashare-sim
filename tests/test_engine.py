# -*- coding: utf-8 -*-
"""下单与撮合：T+1、涨跌停、手续费、限价单、午休单、停牌、节假日、防重复。"""
from unittest import mock

from ashare_sim import engine, rules, store, tradecal
from .fakes import SimCase


class TestTPlusOne(SimCase):
    def test_same_day_sell_rejected_next_day_ok(self):
        self.feed.set("600000", 10.0)
        self.open()
        self.assertIn("成交", self.run_cmd("buy 600000 100"))
        out = self.run_cmd("sell 600000 100")
        self.assertIn("T+1", out)
        self.assertEqual(self.acct()["positions"]["600000"]["lots"][0]["shares"], 100)
        self.at("2026-12-08 10:00")
        self.assertIn("成交：卖出", self.run_cmd("sell 600000 100"))
        self.assertNotIn("600000", self.acct()["positions"])


class TestLimits(SimCase):
    def test_limit_up_buy_rejected(self):
        self.feed.set("600001", 11.0, prev_close=10.0)        # 涨停价 11.00
        self.open()
        self.assertIn("涨停", self.run_cmd("buy 600001 100"))
        self.assertIn("涨停", self.run_cmd("buy 600001 100 @11.5"))
        self.assertEqual(store.read_jsonl("trades.jsonl"), [])

    def test_limit_down_sell_rejected(self):
        self.feed.set("600002", 10.0)
        self.open()
        self.run_cmd("buy 600002 100")
        self.at("2026-12-08 10:00")
        self.feed.set("600002", 9.0, prev_close=10.0)          # 跌停价 9.00
        self.assertIn("跌停", self.run_cmd("sell 600002 100"))
        self.assertIn("600002", self.acct()["positions"])

    def test_pending_limit_order_does_not_fill_at_limit_up(self):
        self.feed.set("600001", 10.5, prev_close=10.0)
        self.open()
        self.assertIn("挂单", self.run_cmd("buy 600001 100 @10.2"))
        self.at("2026-12-07 10:30")
        self.feed.set("600001", 11.0, prev_close=10.0, low=10.0)
        self.run_cmd("position")
        self.assertEqual(self.orders()[0]["status"], "pending")


class TestFees(SimCase):
    def test_minimum_commission_and_stamp_tax(self):
        self.feed.set("600000", 10.0)
        self.feed.set("600003", 40.0)
        self.open()
        self.run_cmd("buy 600000 100")                         # 1000 元：佣金 0.25 → 按最低 5 元
        self.assertAlmostEqual(self.acct()["cash"], 50000 - 1000 - 5)
        self.run_cmd("buy 600003 1000")                        # 40000 元：佣金 10 元
        self.assertAlmostEqual(self.acct()["cash"], 50000 - 1005 - 40010)
        self.at("2026-12-08 10:00")
        self.run_cmd("sell 600003 1000")                       # 卖出：佣金 10 + 印花税 20
        sell = store.read_jsonl("trades.jsonl")[-1]
        self.assertAlmostEqual(sell["fee"], 30.0)
        self.assertAlmostEqual(sell["pnl"], -40.0)             # 同价一买一卖：买入佣金 10 + 卖出 30
        self.assertAlmostEqual(self.acct()["cash"], 50000 - 1005 - 40010 + 40000 - 30)


class TestFeeInCost(SimCase):
    """持仓成本 = 买入金额 + 买入手续费；卖出那笔的盈亏扣掉买卖两头的费用。
    总资产不跟着变：手续费买入当时就从现金里扣了。"""

    def test_cost_includes_buy_fee_total_unchanged(self):
        self.feed.set("600000", 44.20)
        self.open()
        self.run_cmd("buy 600000 800")                         # 35360 元：佣金 8.84
        pos = self.acct()["positions"]["600000"]
        self.assertAlmostEqual(engine.pos_cost(pos), 35360 + 8.84)
        out = self.run_cmd("position")                         # 现价 = 买入价
        self.assertIn("总资产 49,991.16", out)                 # 本金 − 买入手续费
        self.assertIn("成本44.211 浮盈-8.84", out)              # 35368.84 / 800；浮盈 = −买入手续费
        total, mv = engine.net_worth(self.acct(), {})          # 查不到行情：按买入价估市值，总资产照样
        self.assertAlmostEqual(total, 50000 - 8.84)
        self.assertAlmostEqual(mv, 35360)

    def test_round_trip_same_price_loses_both_fees(self):
        self.feed.set("600000", 44.20)
        self.open()
        self.run_cmd("buy 600000 800")                         # 买入佣金 8.84
        self.at("2026-12-08 10:00")
        out = self.run_cmd("sell 600000 800")                  # 卖出佣金 8.84 + 印花税 17.68
        self.assertNotIn("本笔盈亏", out)
        self.assertEqual(self.last_sell_pnl(), -35.36)                   # −(8.84 + 8.84 + 17.68)
        self.assertIn("钱包收盘后结", out)                      # 钱包不当场进出
        sell = store.read_jsonl("trades.jsonl")[-1]
        self.assertAlmostEqual(sell["pnl"], -35.36)
        self.assertAlmostEqual(self.acct()["cash"], 50000 - 35.36)
        self.at("2026-12-08 15:30")
        self.assertIn("卖出 -35.36，钱包 -3.54", self.run_cmd("钱包"))   # 收盘后结：钱包一成 −3.536 → −3.54

    def test_partial_sells_split_buy_fee_to_the_cent(self):
        self.feed.set("600000", 10.0)
        self.open()
        self.run_cmd("buy 600000 700")                         # 7000 元：佣金 1.75 → 按最低 5 元
        self.at("2026-12-08 10:00")
        parts = []
        for i in range(7):                                     # 一次 100 股，分七次卖完
            self.assertIn("成交：卖出", self.run_cmd("sell 600000 100 #%d" % i))
            t = store.read_jsonl("trades.jsonl")[-1]
            parts.append(round(-t["pnl"] - t["fee"], 2))       # 同价卖出：盈亏 = −卖出费 − 分到的买入佣金
            left = self.acct()["positions"].get("600000")
            if left:                                           # 还没卖掉的那部分照样挂着剩下的买入佣金
                self.assertAlmostEqual(engine.pos_cost(left), left["lots"][0]["shares"] * 10 + 5 - sum(parts))
        self.assertNotIn("600000", self.acct()["positions"])
        self.assertTrue(all(p in (0.71, 0.72) for p in parts), parts)
        self.assertEqual(round(sum(parts), 2), 5.0)            # 分出去的加起来正好是买入时那 5 元，不差一分
        self.assertAlmostEqual(self.acct()["cash"], 50000 - 5 - 7 * 5.5)   # 每次卖出 5 元佣金 + 0.5 印花税

    def test_t_plus_one_lot_keeps_its_fee(self):
        self.feed.set("600000", 10.0)
        self.open()
        self.run_cmd("buy 600000 1000")                        # 周一一批：佣金 5
        self.at("2026-12-08 10:00")
        self.run_cmd("buy 600000 1000 #2")                     # 周二一批：佣金 5，今天卖不了
        self.assertIn("T+1", self.run_cmd("sell 600000 1500"))
        self.run_cmd("sell 600000 500")                        # 只动周一那批：带走一半佣金 2.5
        lots = self.acct()["positions"]["600000"]["lots"]
        self.assertEqual([(l["shares"], l["fee"], l["date"]) for l in lots],
                         [(500, 2.5, "2026-12-07"), (1000, 5.0, "2026-12-08")])
        sell = store.read_jsonl("trades.jsonl")[-1]
        self.assertAlmostEqual(sell["pnl"], -(7.5 + 2.5))     # 卖出费 5 + 2.5 印花税，加分到的 2.5

    def test_old_lots_without_fee(self):
        """升级前的账本：lot 上没有 fee，照常能卖，成本按不含手续费算，不补也不报错。"""
        self.feed.set("600000", 10.0)
        self.open()
        self.run_cmd("buy 600000 1000")
        accounts = store.load_json(engine.ACCOUNTS, {})
        for lot in accounts["alpha"]["positions"]["600000"]["lots"]:
            del lot["fee"]
        store.save_json(engine.ACCOUNTS, accounts)
        self.at("2026-12-08 10:00")
        self.feed.set("600000", 10.8, prev_close=10.0)
        self.assertIn("成本10.000 浮盈+800.00", self.run_cmd("position"))
        out = self.run_cmd("sell 600000 400")                  # 4320 元：佣金 1.08 → 5，印花税 2.16
        self.assertNotIn("本笔盈亏", out)
        self.assertEqual(self.last_sell_pnl(), 312.84)                  # 320 − 7.16，没有买入佣金可扣
        (lot,) = self.acct()["positions"]["600000"]["lots"]
        self.assertEqual(lot["shares"], 600)
        self.assertNotIn("fee", lot)                           # 不凭空补一个
        self.at("2026-12-09 10:00")                            # 隔一天再买（同一天买回就是做T 了，见 test_tday）
        self.assertIn("成交", self.run_cmd("buy 600000 100"))  # 新买的照常记 fee，跟老批次混着也算得对
        pos = self.acct()["positions"]["600000"]
        self.assertAlmostEqual(engine.pos_cost(pos), 6000 + 1080 + 5)
        self.at("2026-12-10 10:00")
        self.assertNotIn("本笔盈亏", self.run_cmd("sell 600000 600"))
        self.assertEqual(self.last_sell_pnl(), 471.76)   # 老批次全卖：6480 − 6000 − 卖出 8.24
        self.assertNotIn("本笔盈亏", self.run_cmd("sell 600000 100"))
        self.assertEqual(self.last_sell_pnl(), -10.54)    # 新批次：1080 − 1080 − 买入 5 − 卖出 5.54
        self.assertNotIn("600000", self.acct()["positions"])


class TestLimitOrders(SimCase):
    def test_limit_buy_fills_when_price_reaches(self):
        self.feed.set("600000", 10.5)
        self.open()
        self.assertIn("挂单", self.run_cmd("buy 600000 100 @10.0"))
        self.assertAlmostEqual(self.acct()["frozen"], 1005.0)
        self.at("2026-12-07 10:30")
        self.feed.set("600000", 10.2, prev_close=10.5)
        self.run_cmd("position")
        self.assertEqual(self.orders()[0]["status"], "pending")
        self.at("2026-12-07 10:40")
        self.feed.set("600000", 9.9, prev_close=10.5)
        out = self.run_cmd("orders")
        self.assertTrue(out.startswith("有单成交了"))
        o = self.orders()[0]
        self.assertEqual((o["status"], o["fill_price"]), ("filled", 9.9))
        a = self.acct()
        self.assertAlmostEqual(a["frozen"], 0.0)
        self.assertAlmostEqual(a["cash"], 50000 - 990 - 5)

    def test_limit_order_expires_and_unfreezes(self):
        self.feed.set("600000", 10.5)
        self.open()
        self.run_cmd("buy 600000 100 @10.0")
        self.at("2026-12-08 10:00")
        self.run_cmd("position")
        self.assertEqual(self.orders()[0]["status"], "expired")
        self.assertAlmostEqual(self.acct()["frozen"], 0.0)

    def test_cancel_releases_frozen(self):
        self.feed.set("600000", 10.5)
        self.open()
        self.run_cmd("buy 600000 100 @10.0")
        self.assertIn("已撤", self.run_cmd("cancel 1"))
        self.assertAlmostEqual(self.acct()["frozen"], 0.0)


class TestNoonOrders(SimCase):
    def test_noon_orders_wait_for_afternoon_prices(self):
        # 上午开 9.5、最低 9.0，现价 10.0
        self.feed.set("600000", 10.0, prev_close=9.8, open=9.5, low=9.0, high=10.1)
        self.open()
        self.at("2026-12-07 12:00")
        self.assertIn("13:00", self.run_cmd("buy 600000 100"))
        self.assertIn("13:00", self.run_cmd("buy 600000 100 @9.2"))  # 上午摸到过 9.0，不能算
        self.at("2026-12-07 12:30")
        self.run_cmd("position")
        self.assertEqual([o["status"] for o in self.orders()], ["pending", "pending"])

        # 13:01 行情还停在 11:30：不成交
        self.at("2026-12-07 13:01")
        self.feed.set("600000", 10.0, prev_close=9.8, open=9.5, low=9.0, high=10.1,
                      time="2026-12-07 11:30:00")
        self.run_cmd("position")
        self.assertEqual(self.orders()[0]["status"], "pending")

        # 13:05 拿到下午的行情：市价单按当刻 10.3 成交，不是上午开盘价 9.5
        self.at("2026-12-07 13:05")
        self.feed.set("600000", 10.3, prev_close=9.8, open=9.5, low=9.0, high=10.3)
        self.run_cmd("position")
        mkt, lim = self.orders()
        self.assertEqual((mkt["status"], mkt["fill_price"]), ("filled", 10.3))
        self.assertEqual(lim["status"], "pending")


class TestUntradable(SimCase):
    def test_suspended_rejected(self):
        self.feed.set("600010", 5.0, status="S")
        self.open()
        out = self.run_cmd("buy 600010 100")
        self.assertIn(rules.UNTRADABLE, out)
        self.assertAlmostEqual(self.acct()["cash"], 50000.0)

    def test_zero_price_rejected(self):
        self.feed.set("600011", 0.0, prev_close=5.0, open=0.0)
        self.open()
        self.assertIn(rules.UNTRADABLE, self.run_cmd("buy 600011 100"))

    def test_no_open_price_rejected(self):
        self.feed.set("600012", 5.0, open=0.0)
        self.open()
        self.assertIn("没有开盘价", self.run_cmd("buy 600012 100"))

    def test_queued_order_not_filled_while_suspended(self):
        self.at("2026-12-07 09:00")
        self.feed.set("600013", 5.0)
        self.open()
        self.assertIn("排队", self.run_cmd("buy 600013 100"))
        self.at("2026-12-07 10:00")
        self.feed.set("600013", 5.0, status="S")
        self.run_cmd("position")
        self.assertEqual(self.orders()[0]["status"], "pending")
        self.at("2026-12-08 10:00")
        self.run_cmd("position")
        self.assertEqual(self.orders()[0]["status"], "expired")

    def test_unsupported_code_and_lot_rules(self):
        self.open()
        self.assertIn("不在范围内", self.run_cmd("buy 830799 100"))   # 北交所
        self.assertIn("最少买 200", self.run_cmd("buy 688001 100"))   # 科创板
        self.assertIn("整数倍", self.run_cmd("buy 600000 150"))


class TestHolidays(SimCase):
    start = "2026-12-31 16:00"     # 周四收盘后

    def test_no_matching_on_new_year_day(self):
        self.feed.set("600000", 10.0)
        self.open()
        self.assertIn("2027-01-04", self.run_cmd("buy 600000 100"))
        self.at("2027-01-01 10:00")                            # 周五，元旦休市
        self.assertFalse(tradecal.is_trading_day())
        self.assertIn("排队", self.run_cmd("buy 600000 100 #2"))
        self.run_cmd("position")
        self.assertEqual(store.read_jsonl("trades.jsonl"), [])
        self.assertEqual({o["valid_date"] for o in self.orders()}, {"2027-01-04"})
        self.at("2027-01-04 09:40")
        self.feed.set("600000", 10.4, prev_close=10.0, open=10.2)
        self.run_cmd("position")
        self.assertEqual([o["fill_price"] for o in self.orders()], [10.2, 10.2])

    def test_stale_quote_blocks_trading_when_table_outdated(self):
        # 模拟休市表没更新：表里没有 2027-01-01，但行情还停在 12-31
        outdated = frozenset(d for d in tradecal.HOLIDAYS if not d.startswith("2027"))
        with mock.patch.object(tradecal, "HOLIDAYS", outdated):
            self.feed.set("600000", 10.0)
            self.open()
            self.run_cmd("buy 600000 100")                     # 12-31 收盘后排队
            self.at("2027-01-01 10:00")
            self.assertEqual(tradecal.session_state(), "am")
            self.feed.set("600000", 10.0, time="2026-12-31 15:00:00")
            out = self.run_cmd("buy 600000 100 #2")
            self.assertIn("不是今天", out)
            self.assertEqual(store.read_jsonl("trades.jsonl"), [])
            self.assertEqual(self.orders()[0]["status"], "pending")


class TestDedup(SimCase):
    def test_same_order_within_window_not_repeated(self):
        self.feed.set("600000", 10.0)
        self.open()
        self.run_cmd("buy 600000 100")
        self.assertIn("已经收到过", self.run_cmd("buy 600000 100"))
        self.assertEqual(len(store.read_jsonl("trades.jsonl")), 1)
        self.assertIn("成交", self.run_cmd("buy 600000 100 #2"))
        self.assertEqual(len(store.read_jsonl("trades.jsonl")), 2)


class TestLimitPriceValidation(SimCase):
    def test_nan_and_inf_limit_rejected(self):
        self.feed.set("600000", 10.0)
        self.open()
        for bad in ("@nan", "@inf", "@NaN", "@infinity"):
            self.assertIn("有限正数", self.run_cmd("buy 600000 100 %s" % bad))
        self.assertEqual(self.orders(), [])
        self.assertEqual(store.read_jsonl("trades.jsonl"), [])
        self.assertEqual(self.acct()["frozen"], 0.0)

    def test_fund_checks_are_nan_safe(self):
        self.open()
        acct = self.acct()
        self.assertFalse(engine._freeze(acct, "buy", "600000", 100, float("nan"), "2026-12-07")[0])
        self.assertFalse(engine.execute(acct, "buy", "600000", "x", 100, float("nan"), "2026-12-07")[0])
        self.assertEqual((acct["cash"], acct["frozen"]), (50000.0, 0.0))


class TestClientIdDedup(SimCase):
    def test_same_id_different_command_is_not_a_repeat(self):
        self.feed.set("600000", 10.0)
        self.feed.set("600001", 20.0)
        self.open()
        self.assertIn("成交", self.run_cmd("buy 600000 100 #a1"))
        self.assertIn("成交", self.run_cmd("buy 600001 100 #a1"))
        self.assertIn("已经收到过", self.run_cmd("buy 600000 100 #a1"))
        self.assertEqual(len(store.read_jsonl("trades.jsonl")), 2)


class TestEtfFees(SimCase):
    def test_etf_sell_has_no_stamp_tax(self):
        self.feed.set("510300", 4.0)
        self.open()
        self.run_cmd("buy 510300 10000")                       # 40000 元：佣金 10 元
        self.at("2026-12-08 10:00")
        self.run_cmd("sell 510300 10000")
        self.assertAlmostEqual(store.read_jsonl("trades.jsonl")[-1]["fee"], 10.0)


class TestQueuedNotices(SimCase):
    def test_rejected_queued_order_is_noticed_once_by_owner(self):
        self.at("2026-12-07 16:00")
        self.feed.set("600000", 10.0)
        self.open()
        self.open("beta")
        self.assertIn("排队", self.run_cmd("buy 600000 6000"))   # 6 万，本金只有 5 万
        self.at("2026-12-08 10:00")
        self.assertNotIn("资金不够", self.run_cmd("position", "beta"))
        out = self.run_cmd("position")
        self.assertIn("[1]", out)
        self.assertIn("资金不够", out)
        self.assertNotIn("资金不够", self.run_cmd("position"))

    def test_expired_limit_order_is_noticed(self):
        self.feed.set("600000", 10.5)
        self.open()
        self.run_cmd("buy 600000 100 @10.0")
        self.at("2026-12-08 10:00")
        out = self.run_cmd("orders")
        self.assertIn("[1]", out)
        self.assertIn("作废", out)

    def test_queued_sell_without_shares_rejected_at_once(self):
        self.at("2026-12-07 16:00")
        self.feed.set("600000", 10.0)
        self.open()
        self.assertIn("没有 600000 的持仓", self.run_cmd("sell 600000 100"))
        self.assertEqual(self.orders(), [])


class TestOutdatedHolidayTable(SimCase):
    start = "2026-12-31 16:00"

    def test_queued_order_rolls_to_next_real_trading_day(self):
        outdated = frozenset(d for d in tradecal.HOLIDAYS if not d.startswith("2027"))
        with mock.patch.object(tradecal, "HOLIDAYS", outdated):
            self.feed.set("600000", 10.0)
            self.open()
            self.assertIn("2027-01-01", self.run_cmd("buy 600000 100"))   # 表以为元旦开市
            self.at("2027-01-01 10:00")
            self.feed.set("600000", 10.0, time="2026-12-31 15:00:00")
            self.run_cmd("position")
            self.at("2027-01-04 09:40")
            self.feed.set("600000", 10.4, prev_close=10.0, open=10.2)
            out = self.run_cmd("position")
            self.assertIn("顺延", out)
            o = self.orders()[0]
            self.assertEqual((o["status"], o["fill_price"]), ("filled", 10.2))


class TestOddLots(SimCase):
    def test_main_board_sell_cannot_leave_new_odd_lot(self):
        self.feed.set("600000", 10.0)
        self.open()
        self.run_cmd("buy 600000 200")
        self.at("2026-12-08 10:00")
        self.assertIn("零股", self.run_cmd("sell 600000 150"))
        self.assertEqual(engine.pos_shares(self.acct()["positions"]["600000"]), 200)
        self.assertIn("成交", self.run_cmd("sell 600000 100"))

    def test_chinext_odd_lot_must_go_in_one_order(self):
        self.feed.set("300750", 10.0)
        self.open()
        self.run_cmd("buy 300750 150")
        self.at("2026-12-08 10:00")
        self.assertIn("零股", self.run_cmd("sell 300750 120"))
        self.assertIn("成交", self.run_cmd("sell 300750 50"))
        self.assertEqual(engine.pos_shares(self.acct()["positions"]["300750"]), 100)
