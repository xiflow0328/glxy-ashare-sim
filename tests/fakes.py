# -*- coding: utf-8 -*-
"""测试用的假时钟、假行情源和公共基类。"""
import os
import re
import shutil
import sys
import tempfile
import unittest
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ashare_sim import commands, config, employer, engine, phone, store, track  # noqa: E402
from ashare_sim.feeds.base import BoardSource, QuoteSource, make_quote, INDEX_SH, INDEX_CY  # noqa: E402

CST = config.CST


def on_screen(html):
    """去掉跟着页面一起画好、没点到就不显示的别的页签（<template id="rest">）和关着的小手机（<template id="cal">）。"""
    return re.sub(r'<template id="(rest|cal)">.*?</template>', "", html, flags=re.S)


class FakeClock:
    def __init__(self, text):
        self.set(text)

    def set(self, text):
        self.t = datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=CST)

    def __call__(self):
        return self.t


class FakeFeed(QuoteSource):
    """返回固定价格。time 不指定时跟着假时钟走（即「此刻的行情」）。"""
    name = "fake"

    def __init__(self, clock):
        self.clock = clock
        self.stocks = {}
        self.idx = {}
        self.set_index(INDEX_SH, 3000.0, 3000.0)
        self.set_index(INDEX_CY, 2000.0, 2000.0)

    def set(self, code, price, prev_close=None, open=None, high=None, low=None,
            name=None, limit_up=None, limit_down=None, status="", time=None):
        prev = prev_close if prev_close is not None else price
        self.stocks[code] = dict(
            code=code, name=name or "股票" + code, price=price, prev_close=prev,
            open=price if open is None else open,
            high=max(price, prev) if high is None else high,
            low=min(price, prev) if low is None else low,
            limit_up=round(prev * 1.1, 2) if limit_up is None else limit_up,
            limit_down=round(prev * 0.9, 2) if limit_down is None else limit_down,
            status=status, time=time)

    def set_index(self, code, price, prev_close, time=None):
        self.idx[code] = {"price": price, "prev_close": prev_close, "time": time}

    def _now(self):
        return self.clock().strftime("%Y-%m-%d %H:%M:%S")

    def quotes(self, codes):
        out = {}
        for c in codes:
            s = self.stocks.get(c)
            if s:
                kw = dict(s)
                kw["time"] = s["time"] if s["time"] is not None else self._now()
                out[c] = make_quote(**kw)
        return out

    def indices(self):
        out = {}
        for c, v in self.idx.items():
            out[c] = {"name": c, "price": v["price"], "prev_close": v["prev_close"],
                      "change_pct": round((v["price"] / v["prev_close"] - 1) * 100, 2),
                      "time": v["time"] if v["time"] is not None else self._now()}
        return out


class FakeBoards(BoardSource):
    """板块、概念、K线的假来源。名字和代码都是编的（示例甲、示例板块……），不对应任何真股票真板块。
    calls 记下每次被问了什么；fail 设成一个异常，所有方法都抛它；hook 设成函数，每次被问之前先调一下。"""
    name = "fake-boards"

    def __init__(self, clock):
        self.clock = clock
        self.calls = []
        self.fail = None
        self.hook = None
        self.amount = 9.0e11            # 两市成交额（元）
        self.boards = {"hy": [], "hy2": [], "gn": []}
        self.members = {}
        self.plates = {}                # 6 位代码 -> {"name", "industry": [...], "concept": [...]}
        self.minutes = {}               # 6 位代码 -> {"date": "YYYY-MM-DD", "points": [("0930", 价), ...]}
        self.bars = {}                  # 6 位代码 -> {"name", "bars": [{"date", "open", "close", "high", "low", "volume"}]}
        self.index = {}                 # 上证日 K：日期 -> 收盘点位；空着 = 这个来源不给
        self.us = {}                    # 美股代码 -> {"name", "price", "pct", "time"}（东家栏）

    def _hit(self, what):
        self.calls.append(what)
        if self.hook:
            self.hook(what)
        if self.fail:
            raise self.fail

    def add_board(self, kind, code, name, pct, members=()):
        self.boards[kind].append({"code": code, "name": name, "pct": pct})
        self.members[code] = [dict(m) for m in members]

    def turnover(self):
        self._hit(("turnover",))
        return {"amount": self.amount}

    def board_rank(self, kind, n):
        self._hit(("rank", kind, n))
        rows = sorted(self.boards[kind], key=lambda b: -b["pct"])
        return {"top": rows[:n], "bottom": list(reversed(rows))[:n]}

    def board_names(self, kind):
        self._hit(("names", kind))
        return [{"code": b["code"], "name": b["name"]} for b in self.boards[kind]]

    def board_members(self, code, n):
        self._hit(("members", code, n))
        rows = sorted(self.members.get(code, []), key=lambda m: -m["pct"])
        return {"total": len(rows), "top": rows[:n], "bottom": list(reversed(rows))[:n]}

    def stock_plates(self, code):
        self._hit(("plates", code))
        return self.plates.get(code)

    def daily_bars(self, code, n):
        self._hit(("bars", code, n))
        got = self.bars.get(code)
        return {"name": got["name"], "bars": got["bars"][-n:]} if got else None

    def index_bars(self, symbol, n):
        self._hit(("index", symbol, n))
        bars = [{"date": d, "open": c, "close": c, "high": c, "low": c, "volume": 1e6}
                for d, c in sorted(self.index.items()) if d <= self.clock().strftime("%Y-%m-%d")]
        return {"name": "上证指数", "bars": bars[-n:]} if bars else None

    def minute_line(self, code):
        self._hit(("minute", code))
        return self.minutes.get(code)

    def us_quote(self, symbol):
        self._hit(("us", symbol))
        got = self.us.get(symbol)
        return dict(got) if got else None


def member(code, name, price, pct, amount):
    return {"code": code, "name": name, "price": price, "pct": pct, "amount": amount}


class SimCase(unittest.TestCase):
    """每个测试一个临时数据目录、一个假时钟（默认周一上午）、一个假行情源。"""
    start = "2026-12-07 10:00"     # 周一

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="ashare-sim-test-")
        self.clock = FakeClock(self.start)
        self.feed = FakeFeed(self.clock)
        self.boards = FakeBoards(self.clock)
        config.reset()
        config.configure(home=self.home, clock=self.clock, feed=self.feed, boards=self.boards, quote_ttl=0)

    def tearDown(self):
        phone.wait()                    # 后台在取的分时先落定，别写到换掉的数据目录里
        employer.wait()                 # 东家栏的股价也一样
        track.wait()                    # 成交跟踪的日线也一样
        config.reset()
        shutil.rmtree(self.home, ignore_errors=True)

    def at(self, text):
        self.clock.set(text)

    def run_cmd(self, command, player="alpha"):
        return commands.run(player, command, with_briefing=False)

    def last_sell_pnl(self):
        """最近一笔卖出按批次成本算的盈亏（记在成交流水里；卖出回执里不报这个数）。"""
        return [t for t in store.read_jsonl(engine.TRADES) if t.get("side") == "sell"][-1]["pnl"]

    def acct(self, player="alpha"):
        return store.load_json(engine.ACCOUNTS, {})[player]

    def orders(self):
        return store.load_json(engine.ORDERS, [])

    def open(self, player="alpha"):
        """开户：第一次 open 只给指引，建档填好才开户。名字就用机名，股龄、板块随便选一个。"""
        return self.run_cmd("建档 名字=%s 股龄=1 板块=1" % player, player)
