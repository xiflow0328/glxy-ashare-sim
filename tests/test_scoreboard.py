# -*- coding: utf-8 -*-
"""成绩一览 scoreboard()：桌上每台机一行，只给比率和笔数（以后公开榜的数据源）；
table 命令（对照表）改成用它，输出一个字不变。"""
import json

from ashare_sim import commands, engine, profile, scoreboard, store
from ashare_sim.feeds.base import INDEX_SH
from .test_points import PointsCase

FIELDS = {"player", "name", "avatar", "age", "ret", "vs_index", "day", "week", "sells", "traded"}

TABLE = ("对照表（2026-12-15 14:00）\n"
         "  机                 累计      当日  跑赢上证\n"
         "  alpha            +1.64%    +1.58%    +3.64%\n"
         "  beta             -0.01%    -0.01%    -0.01%\n"
         "  gamma            +0.00%    +0.00%    +0.00%\n"
         "  当日 = 2026-12-15 的总资产变化。")
TABLE_NO_INDEX = ("对照表（2026-12-15 14:00）\n"
                  "  机                 累计      当日  跑赢上证\n"
                  "  alpha            +1.64%    +1.58%         —\n"
                  "  beta             -0.01%         —         —\n"
                  "  gamma            +0.00%    +0.00%         —\n"
                  "  当日 = 2026-12-15 的总资产变化。")


def leaves(x):
    if isinstance(x, dict):
        for v in x.values():
            yield from leaves(v)
    elif isinstance(x, (list, tuple)):
        for v in x:
            yield from leaves(v)
    else:
        yield x


class Table(PointsCase):
    def three_machines(self):
        """alpha 攒了 7 分换了 1 万本金（存款不算收益），今天卖了一笔；beta 刚开户买了一手；gamma 只开户。"""
        idx = self.earn_seven_with_stock()
        self.at("2026-12-15 10:00")
        self.feed.set("600000", 11.0, prev_close=10.0)
        self.feed.set_index(INDEX_SH, idx, idx)
        self.run_cmd("redeem 5")
        self.run_cmd("宣言 慢慢来")
        self.run_cmd("头像 表情=🐟 底色=蓝")
        self.open("beta", hold=False)
        self.feed.set("600001", 20.0, prev_close=19.0, name="示例乙")
        self.run_cmd("buy 600001 200", "beta")
        self.open("gamma", hold=False)
        self.at("2026-12-15 14:00")
        self.feed.set("600000", 10.8, prev_close=10.0)
        self.run_cmd("sell 600000 500")


class TestTableUnchanged(Table):
    def test_table_text_is_the_same(self):
        self.three_machines()
        self.assertEqual(self.run_cmd("table"), TABLE)
        self.feed.idx.clear()                                  # 上证取不到、一只票没行情：那几格是 —
        self.feed.stocks.pop("600001")
        self.assertEqual(self.run_cmd("table"), TABLE_NO_INDEX)

    def test_table_uses_scoreboard(self):
        self.three_machines()
        rows = scoreboard.scoreboard()
        self.assertEqual([r["player"] for r in rows], ["alpha", "beta", "gamma"])
        for line, r in zip(TABLE.splitlines()[2:5], rows):
            self.assertIn("%+.2f%%" % r["ret"], line)
            self.assertIn("%+.2f%%" % r["day"], line)
            self.assertIn("%+.2f%%" % r["vs_index"], line)


class TestScoreboard(Table):
    def test_fields_are_a_whitelist(self):
        self.three_machines()
        self.run_cmd("纸条 周末一起看电影吧")
        rows = scoreboard.scoreboard()
        self.assertEqual(set(scoreboard.FIELDS), FIELDS)
        accts = store.load_json(engine.ACCOUNTS, {})
        money = set()
        for a in accts.values():
            qs = {c: {"price": 10.8 if c == "600000" else 20.0} for c in a["positions"]}
            total, mv = engine.net_worth(a, qs)
            money |= {round(x, 2) for x in (a["cash"], a.get("frozen", 0), total, mv, engine.principal(a),
                                            engine.deposited(a))}
            for p in a["positions"].values():
                money |= {round(engine.pos_cost(p), 2), engine.pos_shares(p)}
        money -= {0, 0.0}
        for r in rows:
            self.assertEqual(set(r), FIELDS)
            json.dumps(r, ensure_ascii=False)                  # 能直接导出
            for v in leaves(r):
                self.assertNotIn(v if not isinstance(v, float) else round(v, 2), money, (r["player"], v))
                self.assertFalse(isinstance(v, str) and ("周末" in v or "600000" in v or "示例" in v), v)
            for k in ("ret", "vs_index", "day", "week"):
                self.assertTrue(r[k] is None or isinstance(r[k], float), (k, r[k]))
            self.assertIsInstance(r["sells"], int)
            self.assertIsInstance(r["traded"], bool)

    def test_values(self):
        self.three_machines()
        rows = {r["player"]: r for r in scoreboard.scoreboard()}
        accts = store.load_json(engine.ACCOUNTS, {})
        a = rows["alpha"]
        self.assertEqual(a["name"], "alpha")
        self.assertEqual(a["age"], profile.age_text(accts["alpha"]))
        self.assertEqual(a["avatar"], profile.avatar(accts["alpha"], "alpha"))
        self.assertEqual(a["avatar"][0], "emoji")
        # 扣存款口径：跟 position、档案页同一个数（换来的 1 万不算收益）
        self.assertIn("（%+.2f%%）" % a["ret"], commands.run("alpha", "position", with_briefing=False))
        self.assertIn("开户以来 %+.2f%%" % a["ret"],
                      __import__("re").sub(r"</?span[^>]*>", "", __import__("board_server").page("alpha", token="t")[1]))
        self.assertEqual((a["sells"], a["traded"]), (1, True))
        self.assertIsNotNone(a["week"])
        self.assertEqual((rows["beta"]["sells"], rows["beta"]["traded"]), (0, True))
        g = rows["gamma"]
        self.assertEqual((g["sells"], g["traded"], g["ret"]), (0, False, 0.0))
        self.assertIsNone(g["week"])                            # 这周才开户，日线不够两条

    def test_week_matches_review(self):
        self.three_machines()
        self.at("2026-12-15 15:30")
        self.run_cmd("position")                                # 记下 12-15 收盘
        a = {r["player"]: r for r in scoreboard.scoreboard()}["alpha"]
        out = self.run_cmd("review week")
        self.assertIn("收益 %+.2f%%" % a["week"], out)

    def test_pending_order_counts_as_traded(self):
        self.open("delta", hold=False)
        self.feed.set("600000", 10.0)
        self.run_cmd("buy 600000 100 @5", "delta")             # 挂着没成交
        r = {r["player"]: r for r in scoreboard.scoreboard()}["delta"]
        self.assertEqual((r["sells"], r["traded"]), (0, True))

    def test_empty_table(self):
        self.assertEqual(scoreboard.scoreboard(), [])
        self.assertEqual(scoreboard.scoreboard({}), [])
