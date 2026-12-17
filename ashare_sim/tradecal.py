# -*- coding: utf-8 -*-
"""交易日历和交易时段。

交易日 = 周一到周五，且不在休市表里。调休上班的周末交易所照常休市，不用填。
休市表按国务院办公厅每年发布的节假日安排整理，交易所公布当年休市安排后应再核对一遍。
每年 12 月需要补下一年：可以直接改下面的表，也可以在数据目录放一个 holidays.txt
（一行一个日期，# 开头是注释），两者取并集。

表过期也不会按旧价成交：撮合前还会检查行情自带的日期（见 rules.untradable），
行情日期不是今天就视为休市；落在这种日子上的挂单顺延到下一个交易日（见 engine.settle_pending）。
"""
import os
from datetime import timedelta

from . import config

HOLIDAYS = frozenset({
    # 2026
    "2026-01-01", "2026-01-02",
    "2026-02-16", "2026-02-17", "2026-02-18", "2026-02-19", "2026-02-20", "2026-02-23",
    "2026-04-06",
    "2026-05-01", "2026-05-04", "2026-05-05",
    "2026-06-19",
    "2026-09-25",
    "2026-10-01", "2026-10-02", "2026-10-05", "2026-10-06", "2026-10-07",
    # 2027
    "2027-01-01",
    "2027-02-05", "2027-02-08", "2027-02-09", "2027-02-10", "2027-02-11", "2027-02-12",
    "2027-04-05",
    "2027-05-03", "2027-05-04", "2027-05-05",
    "2027-06-09",
    "2027-09-15",
    "2027-10-01", "2027-10-04", "2027-10-05", "2027-10-06", "2027-10-07",
})


def _extra():
    p = config.path("holidays.txt")
    if not os.path.exists(p):
        return set()
    out = set()
    try:
        with open(p, encoding="utf-8") as f:
            for line in f:
                s = line.split("#", 1)[0].strip()
                if len(s) == 10:
                    out.add(s)
    except OSError:
        pass
    return out


def holidays():
    return set(HOLIDAYS) | _extra()


def is_trading_day(d=None):
    d = d or config.today()
    return d.weekday() < 5 and d.isoformat() not in holidays()


def session_state(t=None):
    """'pre' 开盘前 / 'am' 上午 / 'noon' 午休 / 'pm' 下午 / 'closed' 收盘后或非交易日。"""
    t = t or config.now()
    if not is_trading_day(t.date()):
        return "closed"
    hm = t.hour * 60 + t.minute
    if hm < 9 * 60 + 30:
        return "pre"
    if hm <= 11 * 60 + 30:
        return "am"
    if hm < 13 * 60:
        return "noon"
    if hm <= 15 * 60:
        return "pm"
    return "closed"


SESSION_LABEL = {"pre": "开盘前", "am": "上午盘中", "noon": "午休",
                 "pm": "下午盘中", "closed": "已收盘/休市"}


def past_close(t=None):
    """收盘价该出来了：交易日 15:00:00 以后（非交易日也算）。结算（日线、积分、钱包、海报）按这个，
    撮合还是按 session_state（15:00 那一分钟里下的单照旧按当时的价成交）。"""
    t = t or config.now()
    return not is_trading_day(t.date()) or t.hour * 60 + t.minute >= 15 * 60


def is_open(t=None):
    return session_state(t) in ("am", "pm")


def next_trading_day(d=None):
    d = d or config.today()
    nd = d + timedelta(days=1)
    for _ in range(40):
        if is_trading_day(nd):
            return nd
        nd += timedelta(days=1)
    return nd


def last_session_date(d=None):
    """最近一个交易日（含今天）。"""
    d = d or config.today()
    for _ in range(40):
        if is_trading_day(d):
            return d
        d -= timedelta(days=1)
    return d


def table_warning(d=None):
    """休市表没覆盖到今年时返回一句提醒，否则 None。"""
    d = d or config.today()
    years = {int(x[:4]) for x in holidays()}
    if years and d.year > max(years):
        return ("提示：休市表只填到 %d 年。请更新 tradecal.py 或数据目录里的 holidays.txt。"
                % max(years))
    return None
