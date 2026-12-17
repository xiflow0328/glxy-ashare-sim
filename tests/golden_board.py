# -*- coding: utf-8 -*-
"""看板逐字节对照用的几种页面：固定假时钟、假行情、固定令牌，时间戳也跟着假时钟走。

tests/fixtures/board/*.html 是拆出 ashare_sim/ui.py 之前、用原来的 board_server.py 生成的基准。
test_ui.py 用同样的数据再渲一遍，必须一个字节都不差。

重新生成基准（只在你确实要改页面长相时）：
  python3 -m tests.golden_board --write
"""
import os
import sys
import time
from unittest import mock

from ashare_sim import commands, config, ui
from .test_review import WeekData

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "board")
TOKEN = "tok-fixture-0123456789"
HEART = "/".join(["............", "..44....44..", ".4444..4444.", "444444444444", "444444444444",
                  "444444444444", ".4444444444.", "..44444444..", "...444444...", "....4444....",
                  ".....44.....", "............"])


def human(command, player="alpha"):
    return commands.run(player, command, with_briefing=False, human=True)


class Golden(WeekData):
    """每个场景一个干净的数据目录；time.time 跟着假时钟走，成交时刻、流水时间都固定。"""

    def runTest(self):          # 只为能直接实例化
        pass

    def fresh(self):
        self.tearDown()
        self.setUp()

    def scenarios(self, render):
        """render(**page 参数) -> (状态码, html)。按固定顺序渲一遍，返回 {名字: (状态码, html)}。
        顺序有关系：看板会记人看过哪些页签（红点）。"""
        out = {}
        with mock.patch.object(time, "time", lambda: self.clock().timestamp()), \
                mock.patch.object(ui, "SCRIPT_V", "fingerprint"):              # 脚本的指纹另有测试，改脚本不用重生成基准
            # 空桌：还没有机开户
            self.fresh()
            out["empty_table"] = render()

            # 刚开户、什么都没做
            self.fresh()
            self.feed.set("600000", 10.0)
            self.open()
            out["fresh_account"] = render(player="alpha", tab="holdings")

            # 一周的数据，两台机，档案、纸条（一张看过、一张没看）
            self.fresh()
            self.build_week()
            self.run_cmd("宣言 慢慢来比较快")
            self.run_cmd("头像 表情=🐟 底色=蓝")
            self.run_cmd("纸条 周末一起看电影吧")
            human("看到了 1")
            self.run_cmd("纸条 这周辛苦了")
            self.at("2026-12-11 15:20")
            self.open("beta")
            self.run_cmd("头像 画=" + HEART, "beta")
            self.at("2026-12-11 15:40")
            for tab in ("holdings", "orders", "pocket", "points", "profile"):
                out["week_" + tab] = render(player="alpha", tab=tab)
            out["week_history"] = render(player="alpha", tab="orders", view="history")
            out["week_history_q"] = render(player="alpha", tab="orders", view="history", days="all", q="股票")
            out["week_points_flow"] = render(player="alpha", tab="points", view="flow")
            out["week_notes"] = render(player="alpha", view="notes")
            out["week_beta_profile"] = render(player="beta", tab="profile")
            out["week_nobody"] = render(player="nobody")
            out["week_default"] = render()

            # 盘中：挂单、当日成交、自动刷新
            self.fresh()
            self.build_week()
            self.at("2026-12-14 10:00")
            self.feed.set("600000", 11.0, prev_close=11.0)
            out["live_first_open"] = render(player="alpha", tab="holdings")    # 第一次打开：全当看过
            self.run_cmd("sell 600000 100")                                       # 之后的动向让页签亮红点
            self.run_cmd("buy 600000 100 @10.50")
            out["live_orders"] = render(player="alpha", tab="orders")
            out["live_history"] = render(player="alpha", tab="orders", view="history", days="7")
            out["live_holdings"] = render(player="alpha", tab="holdings")

            # 钱包关着、积分关着
            self.fresh()
            config.configure(allowance_rate=0, points_enabled=False)
            self.build_week()
            self.at("2026-12-11 15:40")
            out["off_pocket"] = render(player="alpha", tab="pocket")
            out["off_points_tab"] = render(player="alpha", tab="points")

            # 自选：持仓页签持仓表下面一小块「在看」（持着的那只不重复）
            self.fresh()
            self.build_week()
            self.feed.set("600010", 8.0, prev_close=7.9, name="股票600010")
            self.feed.set("159901", 1.234, prev_close=1.25, name="股票159901")
            self.run_cmd("自选 加 600000 600010 159901")
            self.at("2026-12-11 15:40")
            out["watch_holdings"] = render(player="alpha", tab="holdings")
        return out


def fixture_path(name):
    return os.path.join(FIXTURES, name + ".html")


def board_render(**kw):
    import board_server
    return board_server.page(kw.pop("player", None), token=TOKEN, **kw)


def write_all():
    g = Golden()
    g.setUp()
    try:
        pages = g.scenarios(board_render)
    finally:
        g.tearDown()
    os.makedirs(FIXTURES, exist_ok=True)
    for name, (status, body) in pages.items():
        with open(fixture_path(name), "w", encoding="utf-8", newline="") as f:
            f.write("%d\n%s" % (status, body))
    return sorted(pages)


if __name__ == "__main__":
    if "--write" not in sys.argv:
        print(__doc__.strip())
        sys.exit(2)
    for n in write_all():
        print(n)
