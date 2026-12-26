# -*- coding: utf-8 -*-
"""积分和商店：收盘跑赢上证记分、连赢 5 天加分、幂等、拿不到上证先不结、等到了再结；
两档兑换、分不够、人不能替机换；换来的本金算存款：收益率、走势图、复盘、早报都不跳；钱包跟存款没有关系。"""
import contextlib
import io
import json
import os
import re

from ashare_sim import briefing, commands, config, engine, points, store, track
from ashare_sim.feeds.base import INDEX_SH
from .fakes import on_screen
from .test_review import WeekData

import board_server
import cli
import mcp_server

STATE, FLOW = "points.json", "points.jsonl"
# 12 月的交易日（12-07 是周一）
DAYS = ["2026-12-%02d" % d for d in (7, 8, 9, 10, 11, 14, 15, 16, 17, 18, 21, 22, 23, 24, 25, 28, 29, 30, 31)]


def book(player="alpha"):
    return store.load_json(STATE, {}).get("players", {}).get(player)


def pts(player="alpha"):
    return (book(player) or {}).get("balance", 0)


def flows(kind=None, player="alpha"):
    return [r for r in store.read_jsonl(FLOW)
            if r.get("player") == player and (kind is None or r.get("kind") == kind)]


def human(command, player="alpha"):
    return commands.run(player, command, with_briefing=False, human=True)


def mcp_trade(command, player="alpha"):
    r = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": "trade", "arguments": {"command": command}}}, player)
    return r["result"]["content"][0]["text"]


def acct_path(html):
    """看板走势图里账户那条线的 d。"""
    return re.search(r'<path d="([^"]+)" fill="none" stroke="#1F1E1D"', html).group(1)


class PointsCase(WeekData):
    hold_on_open = True

    def open(self, player="alpha", hold=None):
        """开户；默认再买一手价格不动的票：收盘手上有票才记分（空仓不算赢）。
        股价一直 10 元，所以总资产只差那几块佣金，上证跌 = 跑赢。
        自己管持仓的场景（build_week、earn_seven_with_stock）不买这一手，数字跟以前一样。"""
        r = super().open(player)
        if self.hold_on_open if hold is None else hold:
            self.feed.set("600000", 10.0)
            self.run_cmd("buy 600000 100", player)
        return r

    def build_week(self):
        """WeekData 那一周自己买 1000 股、自己卖，开户时不再多塞一手。"""
        self.hold_on_open = False
        try:
            super().build_week()
        finally:
            del self.hold_on_open

    def close(self, day, idx, player="alpha"):
        """股价不动，只动上证。上证跌 = 跑赢。收盘后来一趟记日线，20:00 再来一趟领分。"""
        self.at(day + " 15:30")
        self.feed.set_index(INDEX_SH, idx, idx)
        self.run_cmd("position", player)
        self.evening(day, player)

    def close_day(self, day, price, prev, idx, player="alpha"):
        super().close_day(day, price, prev, idx, player)
        self.evening(day, player)

    def evening(self, day, player="alpha"):
        self.at(day + " 20:00")
        self.run_cmd("position", player)

    def run_days(self, days, start_idx, step):
        idx = start_idx
        for d in days:
            idx += step
            self.close(d, idx)
        return idx

    def earn_seven_with_stock(self):
        """周一买 1000 股 10 元，股价一直 10 元，上证天天跌：12-08 到 12-14 连赢 5 天 = 7 分。
        收盘总资产一直是 49995（只亏了 5 元佣金）。"""
        self.feed.set("600000", 10.0)
        self.open(hold=False)
        self.run_cmd("buy 600000 1000")
        idx = 3000.0
        for d in DAYS[:6]:
            idx -= 10
            self.close_day(d, 10.0, 10.0, idx)
        self.assertEqual(pts(), 7)
        return idx


class TestEarn(PointsCase):
    def test_opening_day_does_not_count_then_one_point_a_day(self):
        self.open()
        self.close("2026-12-07", 2990.0)              # 开户那天：跑赢了也不算
        self.assertEqual(pts(), 0)
        self.assertEqual(flows("earn"), [])
        self.close("2026-12-08", 2980.0)
        self.assertEqual(pts(), 1)
        (f,) = flows("earn")
        self.assertEqual((f["date"], f["points"], f["streak"], f["balance"]), ("2026-12-08", 1, 1, 1))

    def test_streak_bonus_every_five_days_and_reset(self):
        self.open()
        idx = self.run_days(DAYS[:6], 3000.0, -10)    # 12-07 不算，12-08..12-14 连赢 5 天
        self.assertEqual(pts(), 7)
        last = flows("earn")[-1]
        self.assertEqual((last["date"], last["points"], last["bonus"], last["streak"]), ("2026-12-14", 3, 2, 5))
        idx = self.run_days(DAYS[6:7], idx, +30)      # 12-15 上证涨，账户没动，跑输：断了
        self.assertEqual(pts(), 7)
        self.assertEqual(book()["streak"], 0)
        self.run_days(DAYS[7:17], idx, -5)            # 12-16 起再连赢 10 天：第 5、10 天各 +2
        self.assertEqual(pts(), 7 + 10 + 2 + 2)
        self.assertEqual([f["date"] for f in flows("earn") if f["bonus"]], ["2026-12-14", "2026-12-22", "2026-12-29"])

    def test_tie_is_not_a_win_and_breaks(self):
        self.open()
        idx = self.run_days(DAYS[:4], 3000.0, -10)    # 12-08..12-10 连赢 3 天
        self.assertEqual(book()["streak"], 3)
        self.close("2026-12-11", idx)                 # 上证没动，账户也没动：平了不算赢
        self.assertEqual((pts(), book()["streak"]), (3, 0))

    def test_settled_once(self):
        self.open()
        self.run_days(DAYS[:3], 3000.0, -10)
        for t in ("2026-12-09 16:00", "2026-12-09 20:00", "2026-12-10 08:30", "2026-12-12 11:00"):
            self.at(t)
            self.run_cmd("position")
            self.run_cmd("积分")
        self.assertEqual(pts(), 2)
        self.assertEqual(len(flows("earn")), 2)

    def test_missing_index_day_holds_the_next_day_too(self):
        self.open()
        self.run_days(DAYS[:3], 3000.0, -10)          # 12-08、12-09 赢，上证 2970
        self.at("2026-12-10 15:30")
        del self.feed.idx[INDEX_SH]                   # 12-10 取不到上证，看盘来源里也没有
        self.run_cmd("position")
        track.wait()
        self.at("2026-12-11 15:30")                   # 12-11 有点位，也跟着等
        self.feed.set_index(INDEX_SH, 2950.0, 2950.0)
        self.run_cmd("position")
        track.wait()
        self.assertEqual((pts(), book()["streak"], book()["upto"]), (2, 2, "2026-12-09"))
        self.assertIn("12-10 的上证收盘还没到，到了再发", self.run_cmd("points"))

    def test_account_with_stock_compares_daily_returns(self):
        # WeekData 一周：12-08 账户 +2.00% 上证 +1.00% 赢；12-09 −0.98% 对 −0.99% 赢；
        # 12-10 +0.96% 对 +2.00% 输；12-11 −0.39% 对 −0.49% 赢
        self.build_week()
        self.assertEqual([f["date"] for f in flows("earn")], ["2026-12-08", "2026-12-09", "2026-12-11"])
        self.assertEqual((pts(), book()["streak"]), (3, 1))
        out = self.run_cmd("积分")
        self.assertIn("3 分", out)
        self.assertIn("本周跑赢 3 天", out)
        self.assertIn("再连赢 4 天", out)

    def test_new_rows_have_no_deposit_mark_without_deposits(self):
        self.build_week()
        self.assertFalse(any("dep" in r for r in store.read_jsonl("equity.jsonl")))
        self.assertNotIn("deposits", self.acct())


class TestOff(PointsCase):
    def test_points_disabled(self):
        config.configure(points_enabled=False, allowance_rate=0.1)
        self.open()
        self.run_days(DAYS[:7], 3000.0, -10)
        self.assertFalse(os.path.exists(os.path.join(self.home, STATE)))
        for cmd in ("积分", "points", "shop", "商店", "redeem 5", "兑换 5"):
            self.assertIn("积分没开", self.run_cmd(cmd), cmd)
        a = self.acct()                               # 关着：没换过本金，本金还是开户那 5 万
        self.assertNotIn("deposits", a)
        self.assertEqual(engine.principal(a), 50000.0)
        self.at("2026-12-16 09:00")
        self.assertNotIn("积分", briefing.briefing("alpha"))
        pocket = board_server.page("alpha", token="t", tab="pocket")[1]
        self.assertNotIn("积分", pocket)
        self.assertNotIn("tab=points", board_server.page("alpha", token="t", tab="points")[1])
        self.assertIn("钱包", pocket)


class TestShop(PointsCase):
    def test_shop_lists_two_tiers(self):
        self.open()
        out = self.run_cmd("shop")
        for s in ("5 分", "10,000.00", "10 分", "60,000.00", "redeem 5", "redeem 10", "不算收益"):
            self.assertIn(s, out)
        self.assertEqual(out, self.run_cmd("商店"))

    def test_not_enough_and_bad_args(self):
        self.build_week()                             # 3 分
        self.assertIn("不够", self.run_cmd("redeem 5"))
        for bad in ("redeem", "redeem 7", "redeem abc", "兑换 -5", "redeem 5.0"):
            self.assertIn("redeem 5", self.run_cmd(bad), bad)
        self.assertEqual(pts(), 3)
        self.assertNotIn("deposits", self.acct())
        self.assertEqual(flows("redeem"), [])

    def test_human_cannot_redeem_for_the_machine(self):
        self.earn_seven_with_stock()
        cash = self.acct()["cash"]
        for cmd in ("redeem 5", "兑换 5"):
            self.assertIn("机自己", human(cmd), cmd)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli.main(["alpha", "redeem", "5"])
        self.assertIn("机自己", buf.getvalue())
        self.assertEqual((pts(), self.acct()["cash"]), (7, cash))
        self.assertIn("7 分", human("积分"))             # 看可以

    def test_redeem_five_then_ten(self):
        self.open()
        self.run_days(DAYS[:17], 3000.0, -5)          # 16 天连赢：16 + 2×3 = 22 分
        self.assertEqual(pts(), 22)
        self.at("2026-12-30 10:00")
        cash0 = self.acct()["cash"]                   # 开户时买了一手票，现金不是整 5 万
        out = mcp_trade("redeem 5")
        self.assertIn("10,000.00", out)
        self.assertIn("17 分", out)
        a = self.acct()
        self.assertEqual(a["cash"], cash0 + 10000.0)
        self.assertEqual(engine.principal(a), 60000.0)
        self.assertEqual([(d["date"], d["amount"]) for d in a["deposits"]], [("2026-12-30", 10000.0)])
        self.assertIn("已经收到过", mcp_trade("redeem 5"))   # 客户端重发不换第二次
        self.assertIn("60,000.00", self.run_cmd("兑换 10"))
        a = self.acct()
        self.assertEqual((a["cash"], engine.principal(a), pts()), (cash0 + 70000.0, 120000.0, 7))
        r = flows("redeem")
        self.assertEqual([(x["points"], x["amount"]) for x in r], [(-5, 10000.0), (-10, 60000.0)])
        self.assertEqual(book()["spent"], 15)
        self.assertIn("不够", self.run_cmd("redeem 10"))
        out = self.run_cmd("积分")
        self.assertIn("7 分", out)
        self.assertIn("换了 1 万本金", out)

    def test_help_and_tool_mention_points(self):
        self.assertIn("redeem", self.run_cmd("help"))
        tools = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, "alpha")
        text = str(tools["result"]["tools"])
        self.assertIn("redeem", text)
        self.assertIn("积分", text)


class TestDepositIsNotGain(PointsCase):
    def test_since_open_return_gap_and_chart_do_not_jump(self):
        idx = self.earn_seven_with_stock()            # 12-14 收盘 49995，上证 2940
        self.at("2026-12-15 10:00")
        self.feed.set("600000", 11.0, prev_close=10.0)
        self.feed.set_index(INDEX_SH, idx, idx)
        before = self.run_cmd("position")
        self.assertIn("总资产 50,995.00（+1.99%）", before)
        h0 = board_server.page("alpha", token="t", tab="holdings")[1]
        self.run_cmd("redeem 5")
        after = self.run_cmd("position")
        self.assertIn("总资产 60,995.00（+1.99%）", after)  # 多了 1 万，收益率不动
        gap = lambda s: re.search(r"跑赢 [\d.]+%", s).group(0)
        self.assertEqual(gap(before), gap(after))
        self.assertIn("本金 60,000.00（含积分换来的 10,000.00，", after)
        h1 = board_server.page("alpha", token="t", tab="holdings")[1]
        self.assertEqual(acct_path(h0), acct_path(h1))      # 走势图那一刻不跳
        self.assertIn("开户以来 +1.99%", re.sub(r"</?span[^>]*>", "", h1))
        self.assertIn("积分换来的本金 10,000.00", h1)

    def test_review_briefing_day_and_later_closes(self):
        idx = self.earn_seven_with_stock()
        self.at("2026-12-15 10:00")
        self.feed.set("600000", 11.0, prev_close=10.0)
        self.feed.set_index(INDEX_SH, idx, idx)
        self.run_cmd("redeem 5")
        self.close_day("2026-12-15", 11.0, 10.0, idx)      # 收盘 60995，其中 1 万是存款
        (row,) = [r for r in store.read_jsonl("equity.jsonl") if r.get("date") == "2026-12-15"]
        self.assertEqual((row["total"], row["dep"]), (60995.0, 10000.0))
        week = self.run_cmd("review week")
        self.assertIn("收益 +2.00%", week)                  # 49995 → 50995，不是 +22%
        self.assertIn("10,000.00", week)                    # 写明其中有多少是换来的本金
        self.assertIn("最大回撤 0.00%", week)
        self.assertIn("+1.99%", self.run_cmd("review all"))
        self.at("2026-12-16 09:00")                         # 开盘前：行情还是 12-15 收盘
        self.feed.set("600000", 11.0, prev_close=10.0, time="2026-12-15 15:00:00")
        self.feed.set_index(INDEX_SH, idx, idx, time="2026-12-15 15:00:00")
        b = briefing.briefing("alpha")
        self.assertIn("总资产 60,995.00 元，开户以来 +1.99%", b)
        self.assertIn("12-15 那天赚了 1000.00 元（+2.00%）", b)
        self.assertIn("本周到现在：+2.00%", b)
        # 第二天收盘没涨没跌：复盘、走势都不该因为那 1 万多出什么
        self.close_day("2026-12-16", 11.0, 11.0, idx)
        self.assertIn("收益 +2.00%", self.run_cmd("review week"))

    def test_redeem_after_close_then_next_day(self):
        idx = self.earn_seven_with_stock()
        self.close_day("2026-12-15", 11.0, 10.0, idx)      # 50995
        self.at("2026-12-15 16:00")
        self.run_cmd("redeem 5")                           # 收盘后换
        self.close_day("2026-12-16", 11.0, 11.0, idx)      # 60995，当天没涨没跌
        self.assertIn("收益 +2.00%", self.run_cmd("review week"))
        self.assertIn("（+1.99%）", self.run_cmd("position"))

    def test_deposit_does_not_touch_wallet(self):
        """积分换来的本金跟钱包没有关系：换的时候不进不扣，之后只看卖出的盈亏（收盘后结）。"""
        config.configure(allowance_rate=0.1)
        idx = self.earn_seven_with_stock()
        self.at("2026-12-15 10:00")
        self.feed.set("600000", 10.0, prev_close=10.0)
        self.feed.set_index(INDEX_SH, idx, idx)
        out = self.run_cmd("redeem 5")
        self.assertNotIn("钱包", out)
        self.close_day("2026-12-15", 10.0, 10.0, idx)
        self.close_day("2026-12-16", 11.0, 10.0, idx)      # 60995：收盘新高，钱包也不动
        self.assertEqual(store.read_jsonl("allowance.jsonl"), [])
        self.at("2026-12-17 10:00")
        self.feed.set("600000", 11.0, prev_close=11.0)
        self.assertNotIn("本笔盈亏", self.run_cmd("sell 600000 1000"))
        self.assertEqual(self.last_sell_pnl(), 984.5)   # 11000 − 10000 − 买入 5 − 卖出 10.5
        self.at("2026-12-17 15:30")                         # 收盘后结：一成 98.45
        self.assertIn("余额 98.45", self.run_cmd("钱包"))

    def test_points_after_deposit_use_deposit_free_return(self):
        idx = self.earn_seven_with_stock()
        self.at("2026-12-15 10:00")
        self.feed.set("600000", 10.0, prev_close=10.0)
        self.feed.set_index(INDEX_SH, idx, idx)
        self.run_cmd("redeem 5")                           # 2 分
        self.close_day("2026-12-15", 10.0, 10.0, idx + 1)  # 账户没动、上证涨：输，不因为多了 1 万算赢
        self.assertEqual((pts(), book()["streak"]), (2, 0))


class TestBriefingAndBoard(PointsCase):
    def test_briefing_line(self):
        self.open()
        self.at("2026-12-07 11:00")
        self.assertNotIn("积分", briefing.briefing("alpha", mark=False))   # 0 分、从没挣过：不显示
        self.run_days(DAYS[:3], 3000.0, -10)
        self.at("2026-12-10 09:00")
        self.assertIn("积分 2，本周跑赢 2 天", briefing.briefing("alpha"))

    def test_pocket_tab_shows_points_shop_and_flow(self):
        config.configure(allowance_rate=0.1)
        self.open()
        self.run_days(DAYS[:6], 3000.0, -10)            # 7 分，连赢 5 天
        self.at("2026-12-15 10:00")
        self.run_cmd("redeem 5")
        h = on_screen(board_server.page("alpha", token="t", tab="points")[1])
        self.assertIn('<div class="sec"><b>积分</b>', h)
        self.assertIn('<div class="points serif">2</div>', h)
        self.assertIn("本周跑赢 1 天", h)
        self.assertIn("再连赢 5 天", h)
        for s in ("5 分", "1 万本金", "10 分", "6 万本金"):
            self.assertIn(s, h)
        self.assertIn("-5", h)                          # 流水里有兑换
        self.assertIn("+3", h)                          # 和连赢那天的 1+2
        self.assertNotIn("钱包", h.split('class="panel"')[1])   # 积分自己一个页签，钱包是另一个
        # 没有兑换按钮：换是机的事
        self.assertEqual(re.findall(r'<form method="post" action="([^"]+)"', on_screen(h)), [])
        self.assertNotIn("积分", board_server.page("alpha", token="t", tab="holdings")[1].split("</main>")[0]
                         .split('class="panel"')[1])

    def test_pocket_dot_on_new_points(self):
        self.open()
        page = lambda tab: board_server.page("alpha", token="t", tab=tab)[1]
        dot = lambda h: re.search(r'tab=points">[^<]+<span class="dot"', h) is not None
        self.close("2026-12-07", 2990.0)
        page("points")
        self.assertFalse(dot(page("holdings")))
        self.close("2026-12-08", 2980.0)                # 挣了 1 分
        self.assertTrue(dot(page("holdings")))
        page("points")
        self.assertFalse(dot(page("holdings")))


class TestEmptyAndFlowPages(PointsCase):
    def test_empty_position_day_earns_nothing_and_breaks_streak(self):
        self.open()
        self.run_days(DAYS[:3], 3000.0, -10)             # 先赢两天
        p0 = points.info("alpha")[0]["balance"]
        s0 = points.info("alpha")[0]["streak"]
        self.assertGreater(s0, 0)
        for c, pos in list(self.acct()["positions"].items()):
            if engine.pos_shares(pos):
                self.run_cmd("sell %s %d" % (c, engine.pos_shares(pos)))
        self.close(DAYS[3], 2900.0)                      # 大盘跌，可手上空仓
        pb = points.info("alpha")[0]
        self.assertEqual(pb["balance"], p0)
        self.assertEqual(pb["streak"], 0)

    def test_flow_shows_six_and_detail_shows_recent_thirty(self):
        self.open()
        self.run_days(DAYS[:9], 3000.0, -10)             # 8 条挣分
        h = on_screen(board_server.page("alpha", token="t", tab="points")[1])
        self.assertEqual(h.count("<tr>") - 1, 6)         # 积分页只出最近 6 条（减掉表头）
        self.assertIn("&amp;view=flow", h)
        self.assertIn("最近 8 条 →", h)
        f = on_screen(board_server.page("alpha", token="t", tab="points", view="flow")[1])
        self.assertIn("最近 8 条", f)
        self.assertEqual(f.count("<tr>") - 1, 8)
        self.assertNotIn("页", f.split('class="panel"')[1])   # 没有翻页
        self.assertNotIn("它", h.split('class="panel"')[1])

    def test_detail_caps_at_thirty_newest_first_and_ignores_page(self):
        self.open()
        rows = [{"player": "alpha", "kind": "earn", "date": "2026-11-%02d" % (i % 28 + 1), "points": 1,
                 "bonus": 0, "streak": 1, "balance": i + 1} for i in range(45)]
        for r in rows:
            store.append_jsonl(FLOW, r)
        f = on_screen(board_server.page("alpha", token="t", tab="points", view="flow")[1])
        bal = [int(x) for x in re.findall(r"<td>\+1</td><td>(\d+)</td>", f)]
        self.assertEqual(bal, list(range(45, 15, -1)))   # 最新 30 条，新的在前
        self.assertIn("最近 30 条", f)
        self.assertEqual(f, on_screen(board_server.page("alpha", token="t", tab="points", view="flow", page="2")[1]))
        self.assertIn("最近 30 条 →", board_server.page("alpha", token="t", tab="points")[1])

    def test_old_close_rows_without_held_still_count(self):
        """旧版本记的日线没有 held：照旧按收益率比，不当成空仓。"""
        self.open(hold=False)                            # 一直空仓
        self.run_days(DAYS[:3], 3000.0, -10)
        self.assertEqual(pts(), 0)                       # 新日线带 held=0：不记
        rows = store.read_jsonl("equity.jsonl")
        self.assertTrue(all(r.get("held") == 0 for r in rows if r.get("kind") == "close"))
        with open(os.path.join(self.home, "equity.jsonl"), "w", encoding="utf-8") as f:
            for r in rows:
                r.pop("held", None)
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        self.assertEqual(flows(), [])
        os.remove(os.path.join(self.home, STATE))
        self.run_cmd("position")                         # 本子重来一遍，按旧日线补算
        self.assertEqual((pts(), book()["streak"]), (2, 2))
