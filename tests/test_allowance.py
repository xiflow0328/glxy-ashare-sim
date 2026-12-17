# -*- coding: utf-8 -*-
"""钱包：每天收盘后结一次，每只票当天的「卖出」「做T」盈亏（做T 见 test_tday）× 比例记进钱包，亏的照扣，
余额可以是负数；光买不动钱包。卖出当场只说一句「钱包收盘后结」。
改比例只管之后成交的（按卖出那一刻的比例）；同一组只结一次；延后成交的也结，第一次告诉机成交时带上那句话。
旧版本（创新高 / 按周结算）攒下的余额原样当起点。
纸条是纯留言（不带钱），人点「看到了」，机下次只听说一次；旧版本带金额的纸条照样读得出来。"""
import contextlib
import io
import json
import os
import time

from ashare_sim import briefing, commands, config, engine, review, store
from .test_review import WeekData

import board_server
import cli
import mcp_server

FLOW = "allowance.jsonl"


def flows(player="alpha", kind=None):
    return [r for r in store.read_jsonl(FLOW)
            if r.get("player") == player and (kind is None or r.get("kind") == kind)]


def sells(player="alpha"):
    return [(f["date"], f["pnl"], f["rate"], f["amount"], f["balance"]) for f in flows(player, "sell")]


def balance(player="alpha"):
    return store.load_json("allowance.json", {})["players"][player]["balance"]


def human(command, player="alpha"):
    return commands.run(player, command, with_briefing=False, human=True)


def mcp_trade(command, player="alpha"):
    r = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": "trade", "arguments": {"command": command}}}, player)
    return r["result"]["content"][0]["text"]


# WeekData：周一 10 元买 1000 股（佣金 5 元，算进成本）；周四 10:00 按 10 元卖 500
# （亏 10.00 = 卖出费 7.50 + 分摊的买入佣金 2.50），14:00 按 12 元卖 300（赚 591.70 = 600 − 卖出费 6.80 − 买入佣金 1.50）。
# 周四没买回，不是做T。收盘后结成一行「卖出」：−10.00 + 591.70 = 581.70，比例 10% 进 58.17。
# 周四收盘后手上剩 200 股（买入价 10 元，还挂着 1.00 元买入佣金）。
WEEK = [("2026-12-10", 581.7, 0.1, 58.17, 58.17)]


class TestWalletOff(WeekData):
    def test_rate_zero_means_off(self):
        config.configure(allowance_rate=0)
        self.build_week()
        self.at("2026-12-14 10:00")
        self.feed.set("600000", 11.0, prev_close=11.0)
        out = self.run_cmd("sell 600000 100")
        self.assertIn("成交", out)
        self.assertNotIn("钱包", out)                          # 关着：回执里不出那句
        self.assertEqual(store.load_json("allowance.json", {}).get("players", {}), {})
        self.assertEqual(flows(), [])
        self.assertIn("钱包关着", self.run_cmd("钱包"))
        self.at("2026-12-15 10:00")
        self.assertNotIn("钱包", briefing.briefing("alpha"))

    def test_bad_rate_is_treated_as_zero(self):
        self.build_week()
        n = len(flows())
        for bad in ("0.1", -0.1, 2, float("nan")):
            config.configure(allowance_rate=bad)
            self.at("2026-12-14 10:00")
            self.assertIn("0 到 1", self.run_cmd("钱包"))
            self.feed.set("600000", 11.0, prev_close=11.0)
            self.assertNotIn("钱包", self.run_cmd("sell 600000 100 #%s" % bad))
            self.assertEqual(len(flows()), n)


class TestWalletPerSell(WeekData):
    def test_default_is_ten_percent(self):
        self.assertEqual(config.get("allowance_rate"), 0.1)

    def test_each_day_books_its_net_pnl(self):
        self.feed.set("600000", 10.0)
        self.open()
        self.run_cmd("buy 600000 1000")
        self.assertEqual(flows(), [])                          # 买入不动钱包
        self.assertFalse(os.path.exists(os.path.join(self.home, "allowance.json")))
        self.at("2026-12-08 10:00")
        self.feed.set("600000", 10.0, prev_close=10.0)
        out = self.run_cmd("sell 600000 500")
        self.assertNotIn("本笔盈亏", out)
        self.assertEqual(self.last_sell_pnl(), -10.0)                   # 卖出费 7.5 + 一半的买入佣金 2.5
        self.assertIn("钱包收盘后结", out)                      # 当场不记
        self.assertNotIn("钱包 -", out)
        self.assertEqual(flows(), [])
        self.feed.set("600000", 12.0, prev_close=10.0)
        out = self.run_cmd("sell 600000 300")
        self.assertNotIn("本笔盈亏", out)
        self.assertEqual(self.last_sell_pnl(), 591.7)                  # 600 − 卖出费 6.8 − 买入佣金 2.5×300/500 = 1.5
        self.assertEqual(flows(), [])
        self.at("2026-12-08 15:30")
        self.run_cmd("position")
        (a,) = flows(kind="sell")                              # 一天一只票一行
        self.assertEqual((a["date"], a["code"], a["name"], a["pnl"], a["rate"], a["amount"], a["balance"]),
                         ("2026-12-08", "600000", "股票600000", 581.7, 0.1, 58.17, 58.17))
        # 没有买回：就是成交流水里那两笔按批次成本的盈亏加起来
        trades = [t for t in store.read_jsonl(engine.TRADES) if t["side"] == "sell"]
        self.assertEqual(round(sum(t["pnl"] for t in trades), 2), a["pnl"])

    def test_new_high_alone_pays_nothing(self):
        self.feed.set("600000", 10.0)
        self.open()
        self.run_cmd("buy 600000 1000")
        self.close_day("2026-12-07", 10.0, 10.0, 3000.0)
        self.close_day("2026-12-08", 11.0, 10.0, 3030.0)      # 收盘总资产创新高，但没卖
        self.close_day("2026-12-09", 12.0, 11.0, 3030.0)
        self.assertEqual(flows(), [])
        self.assertIn("余额 0.00", self.run_cmd("钱包"))

    def test_week(self):
        self.build_week()
        self.assertEqual(sells(), WEEK)
        self.assertEqual(flows(kind="high"), [])
        out = self.run_cmd("钱包")
        self.assertIn("余额 58.17", out)
        self.assertIn("每天收盘后结，卖出和T赚的 10% 进钱包，亏的也扣 10%", out)
        self.assertIn("怎么用", out)

    def test_negative_balance(self):
        self.feed.set("600000", 10.0)
        self.open()
        self.run_cmd("buy 600000 1000")
        self.at("2026-12-08 10:00")
        self.feed.set("600000", 9.5, prev_close=10.0)
        self.run_cmd("sell 600000 1000")                      # 亏 500 + 卖出 9.75 + 买入 5 → −51.475，四舍五入到 −51.48
        self.at("2026-12-08 15:30")
        self.run_cmd("position")
        self.assertEqual(sells(), [("2026-12-08", -514.75, 0.1, -51.48, -51.48)])
        self.assertIn("余额 -51.48", self.run_cmd("钱包"))
        self.at("2026-12-09 09:00")
        self.assertIn("钱包 -51.48 元", briefing.briefing("alpha"))

    def test_rounding_half_up_to_cents(self):
        self.build_week()
        self.at("2026-12-14 10:00")
        self.feed.set("600000", 12.5, prev_close=11.0)
        out = self.run_cmd("sell 600000 200")                  # 2500 − 2000 − 6.25 − 买入佣金 1.0 = 492.75 → 49.275
        self.assertNotIn("本笔盈亏", out)
        self.assertEqual(self.last_sell_pnl(), 492.75)
        self.at("2026-12-14 15:30")
        self.run_cmd("position")
        self.assertEqual(sells()[-1], ("2026-12-14", 492.75, 0.1, 49.28, 107.45))
        self.assertEqual(balance(), 107.45)

    def test_rate_change_only_affects_later_sells(self):
        self.build_week()                                     # 按 10% 记的两笔
        config.configure(allowance_rate=0.2)
        self.at("2026-12-14 10:00")
        self.feed.set("600000", 12.5, prev_close=11.0)
        self.run_cmd("sell 600000 200")
        config.configure(allowance_rate=0.05)                 # 卖完、收盘前又改：按卖出那一刻的 20% 结
        self.at("2026-12-14 15:30")
        self.run_cmd("position")
        self.assertEqual(sells()[:1], WEEK)                    # 以前的不重算
        self.assertEqual(sells()[1], ("2026-12-14", 492.75, 0.2, 98.55, 156.72))   # 492.75 × 20%

    def test_sells_while_off_are_never_booked(self):
        config.configure(allowance_rate=0)
        self.build_week()
        config.configure(allowance_rate=0.1)                  # 打开以后不补以前的
        self.at("2026-12-14 10:00")
        self.feed.set("600000", 11.0, prev_close=11.0)
        self.run_cmd("position")
        self.assertEqual(flows(), [])
        self.run_cmd("sell 600000 100")                       # 1100 − 1000 − 5.55 − 买入佣金 0.5 = 93.95
        self.at("2026-12-14 15:30")
        self.run_cmd("position")
        self.assertEqual(sells(), [("2026-12-14", 93.95, 0.1, 9.4, 9.4)])

    def test_buy_does_not_touch_wallet(self):
        self.build_week()
        self.at("2026-12-14 10:00")
        self.feed.set("600000", 11.0, prev_close=11.0)
        out = self.run_cmd("buy 600000 100")
        self.assertNotIn("钱包", out)
        self.assertEqual(sells(), WEEK)


class TestOnceOnly(WeekData):
    """同一笔成交只记一次：重发、反复调用、收盘补记、看板刷新都不会记第二遍。"""

    def test_resend_and_repeated_calls(self):
        self.build_week()
        self.at("2026-12-14 10:00")
        self.feed.set("600000", 11.0, prev_close=11.0)
        first = mcp_trade("sell 600000 100")                  # 93.95 → 9.395 → 9.40（收盘后结）
        self.assertIn("钱包收盘后结", first)
        self.assertIn("已经收到过", mcp_trade("sell 600000 100"))   # 客户端超时重发
        for _ in range(3):
            self.run_cmd("position")
            board_server.page("alpha", token="t", tab="pocket")
        self.close_day("2026-12-14", 11.0, 11.0, 3000.0)       # 收盘补记日线
        self.close_day("2026-12-15", 11.0, 11.0, 3000.0)
        with store.FileLock():
            accounts, _o = engine.load()
            review.housekeeping(accounts)
            review.housekeeping(accounts)
        self.assertEqual(len(flows(kind="sell")), 2)
        self.assertEqual(balance(), 67.57)                    # 58.17 + 9.40

    def test_missed_booking_is_caught_up_once(self):
        """旧版本当场记账的卖出（流水里没有 fee_raw）写进了流水、钱包还没来得及记（比如进程中途断了）：
        升级后下一次调用照旧补上，只补一次。"""
        self.build_week()
        store.append_jsonl(engine.TRADES, {
            "ts": time.time(), "date": "2026-12-11", "player": "alpha", "side": "sell", "code": "600000",
            "name": "股票600000", "shares": 100, "price": 11.0, "amount": 1100.0, "fee": 5.55, "pnl": 93.95,
            "note": "", "tid": "lost-one", "wallet_rate": 0.2})
        self.at("2026-12-14 10:00")
        self.run_cmd("position")
        self.run_cmd("position")
        self.assertEqual(sells()[-1], ("2026-12-11", 93.95, 0.2, 18.79, 76.96))   # 按成交那时的比例
        self.assertEqual(len(flows(kind="sell")), 2)

    def test_old_trades_are_not_booked(self):
        """升级前就卖掉的（流水里没有编号）不补记。"""
        config.configure(allowance_rate=0)
        self.build_week()
        for t in store.read_jsonl(engine.TRADES):
            self.assertNotIn("wallet_rate", t)
        config.configure(allowance_rate=0.1)
        self.close_day("2026-12-14", 11.0, 11.0, 3000.0)
        self.assertEqual(flows(), [])


class TestDeferredFills(WeekData):
    """限价单、排队单、预约单在后面的调用里才成交：也要结，第一次告诉机成交时带上「钱包收盘后结」那句话。"""

    def limit_sell(self):
        self.build_week()
        self.at("2026-12-14 10:00")
        self.feed.set("600000", 11.0, prev_close=11.0)
        self.assertIn("挂单", self.run_cmd("sell 600000 200 @12"))
        self.assertEqual(len(flows(kind="sell")), 1)
        self.at("2026-12-14 10:30")
        self.feed.set("600000", 12.5, prev_close=11.0)

    def test_limit_fill_on_own_call(self):
        self.limit_sell()
        out = self.run_cmd("position")
        self.assertIn("有单成交了：\n  卖出 股票600000(600000) 200股 @12.50", out)
        self.assertIn("费用 6.25\n    钱包收盘后结", out)
        self.assertNotIn("钱包收盘后结", self.run_cmd("position"))   # 只说一次
        self.at("2026-12-14 15:30")
        self.run_cmd("position")
        self.assertEqual(sells()[-1], ("2026-12-14", 492.75, 0.1, 49.28, 107.45))
        self.assertEqual(len(flows(kind="sell")), 2)

    def test_limit_fill_triggered_by_someone_else(self):
        self.limit_sell()
        self.open("beta")                                     # 别的机来调用，顺手撮合了 alpha 的单
        board_server.page("alpha", token="t", tab="holdings")  # 家里人开看板也会撮合
        self.assertEqual(len(flows(kind="sell")), 1)          # 成交了，钱包等收盘
        out = self.run_cmd("position")                         # alpha 第一次被告知
        self.assertIn("成交", out.split("\n\n")[0])
        self.assertIn("费用 6.25\n    钱包收盘后结", out.split("\n\n")[0])
        self.assertNotIn("钱包收盘后结", self.run_cmd("position"))
        self.at("2026-12-14 15:05")
        self.open("gamma")                                    # 收盘后谁来都结，alpha 不在场也一样
        self.assertEqual(sells()[-1], ("2026-12-14", 492.75, 0.1, 49.28, 107.45))
        self.assertEqual(len(flows(kind="sell")), 2)

    def test_queued_sell_fills_at_next_open(self):
        self.build_week()
        self.at("2026-12-11 16:00")
        self.feed.set("600000", 11.0, prev_close=12.0)
        self.assertIn("排队", self.run_cmd("sell 600000 200"))
        self.at("2026-12-14 09:35")
        self.feed.set("600000", 11.2, prev_close=11.0, open=11.0)
        out = self.run_cmd("position")                         # 2200 − 2000 − 6.1 − 买入佣金 1.0 = 192.9
        self.assertIn("费用 6.10（09:30 成交）\n    钱包收盘后结", out)     # 开盘价成交的：说是 09:30 成交的
        self.at("2026-12-14 15:30")
        self.run_cmd("position")
        self.assertEqual(sells()[-1], ("2026-12-14", 192.9, 0.1, 19.29, 77.46))

    def test_rate_at_fill_time_counts(self):
        """挂单时 10%，成交前家里人改成 20%：按成交那一刻的比例。"""
        self.limit_sell()
        config.configure(allowance_rate=0.2)
        self.run_cmd("position")                              # 这一刻成交：记 20%
        config.configure(allowance_rate=0.1)                  # 收盘前又改回去：不影响
        self.at("2026-12-14 15:30")
        self.run_cmd("position")
        self.assertEqual(sells()[-1], ("2026-12-14", 492.75, 0.2, 98.55, 156.72))


class TestUpgrade(WeekData):
    """旧版本攒下的余额原样当起点，不重算、不清零；旧流水留着照样显示。"""

    def write_old(self, book, old_flows):
        config.configure(allowance_rate=0)
        self.build_week()
        config.configure(allowance_rate=0.1)
        with open(os.path.join(self.home, "allowance.json"), "w", encoding="utf-8") as f:
            json.dump({"players": {"alpha": book}, "notes": []}, f, ensure_ascii=False)
        with open(os.path.join(self.home, FLOW), "w", encoding="utf-8") as f:
            for r in old_flows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")

    def test_high_water_book_keeps_balance(self):
        self.write_old({"base": 50000.0, "peak": 50995.0, "peak_date": "2026-12-08", "upto": "2026-12-11",
                        "raw": 99.5, "earned": 99.5, "spent": 0.0, "balance": 99.5, "carried": 0.0},
                       [{"player": "alpha", "kind": "high", "date": "2026-12-08", "peak": 50995.0, "rate": 0.1,
                         "amount": 99.5, "balance": 99.5, "time": "2026-12-09T09:00:00"}])
        self.close_day("2026-12-14", 13.0, 11.0, 3000.0)       # 旧规则下这是新高，现在不进
        self.assertEqual(balance(), 99.5)
        self.assertEqual(len(flows(kind="high")), 1)
        self.assertIn("余额 99.50", self.run_cmd("钱包"))
        self.at("2026-12-15 10:00")
        self.feed.set("600000", 13.0, prev_close=13.0)
        out = self.run_cmd("sell 600000 100")                  # 1300 − 1000 − 5.65 − 买入佣金 0.5 = 293.85
        self.assertNotIn("本笔盈亏", out)
        self.assertEqual(self.last_sell_pnl(), 293.85)
        self.assertEqual(balance(), 99.5)                      # 收盘前不动
        self.at("2026-12-15 15:30")
        self.assertEqual(balance(), 99.5)
        self.run_cmd("position")
        self.assertEqual(balance(), 128.89)                    # 在旧余额上加
        self.assertEqual(sells(), [("2026-12-15", 293.85, 0.1, 29.39, 128.89)])
        view = self.run_cmd("钱包")
        self.assertIn("余额 128.89", view)
        self.assertIn("12-08", view)                           # 旧进账照样列着

    def test_old_book_with_loss_goes_below_carried(self):
        self.write_old({"base": 50000.0, "peak": 50995.0, "peak_date": "2026-12-08", "upto": "2026-12-11",
                        "raw": 99.5, "earned": 99.5, "spent": 40.0, "balance": 59.5, "carried": 0.0}, [])
        self.at("2026-12-14 10:00")
        self.feed.set("600000", 5.0, prev_close=5.5)
        # 1000 − 2000 − 卖出 5.5 − 买入佣金 1.0 = −1006.50
        self.assertNotIn("本笔盈亏", self.run_cmd("sell 600000 200"))
        self.assertEqual(self.last_sell_pnl(), -1006.5)
        self.at("2026-12-14 15:30")
        self.assertIn("卖出 -1006.50，钱包 -100.65", self.run_cmd("钱包"))
        self.assertEqual(balance(), -41.15)

    def test_weekly_book_keeps_balance(self):
        self.write_old({"balance": 48.07, "week": "2026-12-07"},
                       [{"player": "alpha", "kind": "settle", "week": "2026-12-07", "change": 780.7, "rate": 0.1,
                         "amount": 78.07, "balance": 78.07, "time": "2026-12-14T10:00:00"},
                        {"player": "alpha", "kind": "gift", "note": "1", "item": "一本漫画",
                         "amount": -30.0, "balance": 48.07, "time": "2026-12-14T10:01:00"}])
        self.at("2026-12-14 10:30")
        out = self.run_cmd("零花钱")                            # 旧别名照样能用，回执只说钱包
        self.assertIn("余额 48.07", out)
        self.assertNotIn("零花钱", out)
        self.assertNotIn("一本漫画", out)
        self.assertIn("钱包 48.07 元", briefing.briefing("alpha"))
        self.feed.set("600000", 11.0, prev_close=11.0)
        self.run_cmd("sell 600000 100")                       # +93.95 → 收盘后钱包 +9.40
        self.at("2026-12-14 15:30")
        self.run_cmd("position")
        self.assertEqual(balance(), 57.47)


class TestWords(WeekData):
    def test_aliases_and_no_old_name(self):
        self.build_week()
        outs = [self.run_cmd(v) for v in ("钱包", "wallet", "allowance", "零花钱")]
        self.assertEqual(len(set(outs)), 1)
        self.assertIn("钱包", outs[0])
        for text in outs + [self.run_cmd("help"), mcp_trade("help"), str(mcp_server.TOOLS)]:
            self.assertNotIn("零花钱", text)
            self.assertNotIn("创新高", text)
            self.assertNotIn("只进不出", text)
        self.assertIn("钱包", str(mcp_server.TOOLS))
        self.assertIn("wallet", str(mcp_server.TOOLS))
        config.configure(allowance_rate=0)
        off = self.run_cmd("wallet")
        self.assertIn("钱包关着", off)
        self.assertNotIn("零花钱", off)

    def test_briefing_line(self):
        self.feed.set("600000", 10.0)
        self.open()
        self.run_cmd("buy 600000 1000")
        self.at("2026-12-08 10:00")
        self.feed.set("600000", 10.0, prev_close=10.0)
        self.run_cmd("sell 600000 500")
        self.feed.set("600000", 12.0, prev_close=10.0)
        self.run_cmd("sell 600000 300")
        self.at("2026-12-09 09:00")
        self.run_cmd("position")                               # 早报总是跟着一次调用：先结了昨天
        line = [x for x in briefing.briefing("alpha").splitlines() if "钱包" in x]
        self.assertEqual(line, ["  钱包 58.17 元，昨天 2 笔卖出，钱包 +58.17"])
        self.at("2026-12-10 09:00")                            # 上一个交易日没卖
        line = [x for x in briefing.briefing("alpha").splitlines() if "钱包" in x]
        self.assertEqual(line, ["  钱包 58.17 元"])

    def test_briefing_after_weekend(self):
        self.feed.set("600000", 10.0)
        self.open()
        self.run_cmd("buy 600000 1000")
        self.at("2026-12-11 10:00")                            # 周五卖一笔亏的
        self.feed.set("600000", 10.0, prev_close=10.0)
        self.run_cmd("sell 600000 500")
        self.at("2026-12-14 09:00")                            # 周一早上
        self.run_cmd("position")
        line = [x for x in briefing.briefing("alpha").splitlines() if "钱包" in x]
        self.assertEqual(line, ["  钱包 -1.00 元，上个交易日（12-11）1 笔卖出，钱包 -1.00"])

    def test_gift_is_gone(self):
        self.build_week()
        for cmd in ("gift 30 一本漫画", "送 30 一本漫画", "gift 30", "送"):
            verb = cmd.split()[0]
            self.assertIn("没有 %s 这个命令" % verb, self.run_cmd(cmd), cmd)
            self.assertIn("没有 %s 这个命令" % verb, mcp_trade(cmd), cmd)
            self.assertNotIn("零花钱", self.run_cmd(cmd))
        for cmd in ("gift_ok 1", "收到了 1"):
            verb = cmd.split()[0]
            self.assertIn("没有 %s 这个命令" % verb, self.run_cmd(cmd), cmd)
            self.assertIn("没有 %s 这个命令" % verb, human(cmd), cmd)
        self.assertEqual(balance(), 58.17)                    # 一分没动
        self.assertEqual(store.load_json("allowance.json", {}).get("notes", []), [])
        self.assertNotIn("gift", self.run_cmd("help"))
        self.assertNotIn("送", self.run_cmd("钱包"))

    def test_mcp_tool_list_has_no_human_command(self):
        tools = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, "alpha")
        tools = tools["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], ["trade"])
        text = str(tools)
        self.assertIn("纸条", text)
        for gone in ("gift", "送", "收到了", "看到了", "seen"):
            self.assertNotIn(gone, text)


class TestNotes(WeekData):
    """纸条：机给家里人留的话，只有字，不带钱。"""

    def test_note_is_just_words(self):
        self.build_week()                                     # 余额 58.17
        out = self.run_cmd("纸条 这周辛苦了，周末一起看电影吧")
        self.assertIn("[1]", out)
        self.assertIn("这周辛苦了，周末一起看电影吧", out)
        self.assertNotIn("元", out)
        self.assertEqual(balance(), 58.17)                    # 不扣钱
        self.assertEqual([f["kind"] for f in flows()], ["sell"])   # 不写钱包流水
        (n,) = store.load_json("allowance.json", {})["notes"]
        self.assertEqual((n["id"], n["player"], n["text"]), ("1", "alpha", "这周辛苦了，周末一起看电影吧"))
        self.assertNotIn("amount", n)
        self.assertIn("[2]", self.run_cmd("note thanks for today"))
        listing = self.run_cmd("纸条")                        # 不带字：看自己留过的
        self.assertIn("这周辛苦了", listing)
        self.assertIn("thanks for today", listing)
        self.assertIn("还没看", listing)

    def test_empty_long_and_too_many_are_refused(self):
        self.open()
        self.assertNotIn("[1]", self.run_cmd("note   "))
        self.assertIn("200", self.run_cmd("纸条 " + "长" * 201))
        self.assertIn("[1]", self.run_cmd("纸条 " + "长" * 200))
        for i in range(2, 21):
            self.assertIn("[%d]" % i, self.run_cmd("纸条 第 %d 张" % i))
        out = self.run_cmd("纸条 第 21 张")
        self.assertIn("20 张", out)
        self.assertEqual(len(store.load_json("allowance.json", {})["notes"]), 20)
        self.at("2026-12-08 10:00")                           # 第二天又能写
        self.assertIn("[21]", self.run_cmd("纸条 第二天"))

    def test_resend_does_not_write_twice(self):
        self.open()
        self.assertIn("[1]", mcp_trade("纸条 今天跑赢了"))
        self.assertIn("已经收到过", mcp_trade("纸条 今天跑赢了"))   # 客户端超时重发
        self.assertEqual(len(store.load_json("allowance.json", {})["notes"]), 1)
        self.assertIn("[2]", mcp_trade("纸条 今天跑赢了 #2"))      # 字里带 # 不当单号
        self.assertEqual(store.load_json("allowance.json", {})["notes"][1]["text"], "今天跑赢了 #2")

    def test_human_cannot_write_for_the_machine(self):
        self.open()
        for cmd in ("纸条 我替你写一张", "note hello", "纸条"):
            self.assertIn("机写", human(cmd), cmd)
        self.assertFalse(os.path.exists(os.path.join(self.home, "allowance.json")))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli.main(["alpha", "纸条", "我替你写"])
        self.assertIn("机写", buf.getvalue())

    def test_seen_once_then_told_once(self):
        self.open()
        self.run_cmd("纸条 谢谢你陪我看盘")
        self.assertIn("命令行", self.run_cmd("看到了 1"))      # 机自己不能点
        self.assertIn("命令行", mcp_trade("seen 1"))
        self.assertNotIn("家里人看到了", self.run_cmd("position"))
        listing = human("看到了")                             # 人不带编号：列出没看的
        self.assertIn("[1]", listing)
        self.assertIn("谢谢你陪我看盘", listing)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli.main(["alpha", "看到了", "1"])
        self.assertIn("标成看到了", buf.getvalue())
        self.assertNotIn("【早报", buf.getvalue())             # 人点一下不替机看掉早报
        self.assertIn("已经", human("看到了 1"))
        self.assertIn("没找到", human("seen 9"))
        out = self.run_cmd("position")                        # 机下一次来
        self.assertTrue(out.startswith("提醒：\n  家里人看到了你的纸条：『谢谢你陪我看盘』"), out)
        self.assertNotIn("家里人看到了", self.run_cmd("position"))   # 只说一次
        self.assertIn("看到了", self.run_cmd("纸条"))

    def test_notes_while_wallet_off(self):
        """钱包关着也能留纸条。"""
        config.configure(allowance_rate=0)
        self.build_week()
        self.assertIn("[1]", self.run_cmd("纸条 先留一张"))
        self.assertEqual(store.load_json("allowance.json", {}).get("players", {}), {})
        self.assertIn("钱包关着", self.run_cmd("钱包"))


class TestLegacyGiftNotes(WeekData):
    """旧版本「送东西」留下的带金额纸条：读到不报错，余额照旧，没收的当留言显示一次。"""

    def write_old(self):
        config.configure(allowance_rate=0)
        self.build_week()
        config.configure(allowance_rate=0.1)
        st = {"players": {"alpha": {"base": 50000.0, "peak": 50995.0, "peak_date": "2026-12-08",
                                    "upto": "2026-12-11", "raw": 99.5, "earned": 99.5, "spent": 40.0,
                                    "balance": 59.5, "carried": 0.0}},           # 以前花掉 40
              "notes": [
                  {"id": "1", "player": "alpha", "time": "2026-12-09T10:00:00", "item": "一本漫画",
                   "amount": 30.0, "status": "待收", "received": None},
                  {"id": "2", "player": "alpha", "time": "2026-12-08T10:00:00", "item": "一杯奶茶",
                   "amount": 10.0, "status": "已收", "received": "2026-12-08T20:00:00", "told": True}]}
        store.save_json("allowance.json", st)

    def test_old_notes_read_as_messages(self):
        self.write_old()
        self.at("2026-12-14 10:00")
        self.assertIn("余额 59.50", self.run_cmd("钱包"))      # 花掉的就算花掉了，不退
        out = self.run_cmd("纸条")
        self.assertIn("一本漫画", out)
        self.assertIn("一杯奶茶", out)
        self.assertNotIn("元", out)
        self.assertFalse(out.startswith("提醒"), out)       # 已收的旧纸条早就说过了，不再提醒
        self.assertIn("[3]", self.run_cmd("纸条 新的一张"))    # 编号接着往下
        self.assertIn("标成看到了", human("看到了 1"))
        self.assertIn("已经", human("看到了 2"))              # 旧的已收 = 看过了
        out = self.run_cmd("position")
        self.assertIn("家里人看到了你的纸条：『一本漫画』", out)
        self.assertNotIn("30", out.split("\n\n")[0])
        self.assertEqual(balance(), 59.5)
        self.feed.set("600000", 11.0, prev_close=11.0)
        self.run_cmd("sell 600000 100")                       # 之后照常记：+93.95 → 收盘后 +9.40
        self.at("2026-12-14 15:30")
        self.run_cmd("position")
        self.assertEqual(balance(), 68.9)
        self.assertEqual(len(store.load_json("allowance.json", {})["notes"]), 3)   # 纸条一张没丢
