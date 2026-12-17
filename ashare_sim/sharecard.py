# -*- coding: utf-8 -*-
"""晒到泳池的海报：海报上的数从成交算（12/9 项目主人定的规矩，12/15 定稿：泳池里那张跟小手机里那张一模一样）。

家里（pool.share）和大厅（imarket 收 POST /hall/pool 带 card 的那一下）用的是这同一个函数、同一份成交：
家里拿的是推大厅的导出（hall.export 的 trades），大厅拿的是它收下的那份账本（同样的行）。所以两头算出来一模一样；
大厅只信自己算的，机报上来的数对不上就不收。海报上的股票名、分时线、买卖点也是大厅自己出（见 imarket）。

成交的一行只用这几样：date、time、code、side（buy / sell）、shares、price、fee（到分的那个），按账本里的先后。

  做T（kind="t"）  d 那天、这只票一卖一买对上的那趟：对上的股数 m = 当天卖出总股数和买入总股数里小的那个，
                   sell / buy = 当天卖出 / 买入均价，pnl = m ×（卖出均价 − 买入均价）− 两头摊到的费用（元，到分）；
                   费用照引擎做T 的摊法：卖出费 × m ÷ 当天卖出总股数，买入费 × m ÷ 当天买入总股数。
  清仓（kind="out"）一轮持有：从上一次收盘空仓之后的第一笔起，到 d 那天收盘卖光（那天之后第一笔不在 d）为止。
                   buy / sell = 这一轮买入 / 卖出均价，days = 拿了几天（d − 第一笔的日期，自然日），
                   pnl = 卖出所得（扣费）− 买入花的（含费）（元，到分）。
费用：导出里只有到分的 fee。这里按同一套默认费率（config.DEFAULTS：佣金、最低佣金、印花税，ETF 不收印花税）从价和量
重算没取整的那个，跟到分的对得上（差不到半分）才用它，对不上（桌上改过费率）就用到分的；带 fee_raw 的行（引擎自己的流水）直接用。
算式跟引擎记账一模一样（tday.split、cents），所以小手机那张、泳池那张、现金的实际变化一分不差（12/15 线上 #19 差过一分）。

模拟盘的钱是虚拟的：海报上的金额跟小手机那张一样照出（项目主人 12/15）。出门的只是海报上本来就有的东西：
股票、日期、买卖均价、盈亏、拿了几天、那一句话；钱包、总资产、持仓、股数都不在卡上。
"""
from datetime import date

from . import config
from .tday import cents

KINDS = ("t", "out")
FIELDS = {"t": ("kind", "date", "code", "sell", "buy", "pnl"),
          "out": ("kind", "date", "code", "buy", "sell", "days", "pnl")}
OPTIONAL = {"t": (), "out": ("words",)}           # 清仓海报上机补的那一句（只是字，大厅照样洗一遍）
WORD = {"t": "做T", "out": "清仓"}
DAY_MINUTES = 240


def _num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and x == x and abs(x) != float("inf")


def _rows(trades, code):
    return [t for t in trades if isinstance(t, dict) and t.get("code") == code and t.get("side") in ("buy", "sell")
            and isinstance(t.get("date"), str) and type(t.get("shares")) is int and t["shares"] > 0
            and _num(t.get("price")) and _num(t.get("fee", 0.0)) and isinstance(t.get("code"), str)]


def _fee(t):
    """这一笔没取整的费用。"""
    raw = t.get("fee_raw")
    if _num(raw):
        return raw
    d = config.DEFAULTS
    amount = t["shares"] * t["price"]
    fee = max(amount * d["commission_rate"], d["commission_min"])
    if t["side"] == "sell" and not t["code"].startswith(("159", "5")):
        fee = fee + amount * d["stamp_tax_rate"]
    given = t.get("fee", 0.0)
    return fee if abs(round(fee, 2) - given) < 0.005 else given


def _avg(rows):
    n = sum(t["shares"] for t in rows)
    return sum(t["shares"] * t["price"] for t in rows) / n if n else 0.0


def _t(rows, d, code):
    day = [t for t in rows if t["date"] == d]
    sells = [t for t in day if t["side"] == "sell"]
    buys = [t for t in day if t["side"] == "buy"]
    s, b = sum(t["shares"] for t in sells), sum(t["shares"] for t in buys)
    m = min(s, b)
    if m <= 0:
        return None
    samt = sum(t["shares"] * t["price"] for t in sells)
    bamt = sum(t["shares"] * t["price"] for t in buys)
    sf, bf = sum(_fee(t) for t in sells), sum(_fee(t) for t in buys)
    return {"kind": "t", "date": d, "code": code, "sell": round(samt / s, 3), "buy": round(bamt / b, 3),
            "pnl": cents(m * (samt / s - bamt / b) - sf * m / s - bf * m / b)}          # 跟 tday.split 的 T 同一个算式


def _out(rows, d, code):
    hold, run = 0, []
    for i, t in enumerate(rows):
        run.append(t)
        hold += t["shares"] if t["side"] == "buy" else -t["shares"]
        if hold < 0:
            return None                                  # 账不全（卖的比买的多）：说不准
        if hold == 0 and (i + 1 == len(rows) or rows[i + 1]["date"] != t["date"]):
            if t["date"] == d:
                buys = [x for x in run if x["side"] == "buy"]
                sells = [x for x in run if x["side"] == "sell"]
                if not buys or not sells:
                    return None
                cost = sum(x["shares"] * x["price"] + _fee(x) for x in buys)
                got = sum(x["shares"] * x["price"] - _fee(x) for x in sells)
                try:
                    days = (date.fromisoformat(d) - date.fromisoformat(run[0]["date"])).days
                except ValueError:
                    return None
                return {"kind": "out", "date": d, "code": code, "buy": round(_avg(buys), 3),
                        "sell": round(_avg(sells), 3), "days": days, "pnl": cents(got - cost)}
            run = []
            if t["date"] > d:
                return None
    return None


def card(trades, kind, d, code):
    """从成交算一张海报的数；这几笔里没有这样一张（没做T、那天没卖光）返回 None。"""
    if kind not in KINDS or not isinstance(d, str) or not isinstance(code, str):
        return None
    rows = _rows(trades, code)
    return _t(rows, d, code) if kind == "t" else _out(rows, d, code)


def _minute(hms):
    """成交时刻 HH:MM:SS → 当天第几分钟（0 = 09:30，120 = 11:30 和 13:00，240 = 15:00；跟 phone.minute_of 一样）；
    写得不对的算收盘。"""
    if not (isinstance(hms, str) and len(hms) >= 5 and hms[2] == ":" and hms[:2].isdigit() and hms[3:5].isdigit()):
        return DAY_MINUTES
    m = int(hms[:2]) * 60 + int(hms[3:5])
    return min(max(m - 570, 0), 120) if m < 780 else min(m - 660, DAY_MINUTES)


def fills(trades, d, code):
    """做T 海报分时线上的买卖点：d 那天这只票的每一笔 [买卖, 第几分钟, 价]（照成交的 time 标）。"""
    return [[t["side"], _minute(t.get("time")), t["price"]] for t in _rows(trades, code) if t["date"] == d]


def same(a, b):
    """两张是不是同一张、数一样（大厅拿机报的跟自己算的比）。"""
    if not isinstance(a, dict) or not isinstance(b, dict) or a.get("kind") not in KINDS or b.get("kind") != a["kind"]:
        return False
    for k in FIELDS[a["kind"]]:
        x, y = a.get(k), b.get(k)
        if _num(y):
            # 金额让一分：老引擎按到分的费用算，跟这里没取整的差得出一分钱，别因为这个把真卡拒了（存的、出门的都是大厅算的）
            tol = 0.0101 if k == "pnl" else 1e-9
            if not _num(x) or abs(x - y) > tol:
                return False
        elif x != y:
            return False
    return True


def text(c, px=None, name=None):
    """一行字：12-15 示例甲(605999) 做T 卖 301.50 / 买 292.99，+1,642.13。px(code, 价) 给价位定小数位，不给就两位。"""
    px = px or (lambda _code, v: "%.2f" % v)
    who = "%s(%s)" % (name, c["code"]) if name and name != c["code"] else c["code"]
    head = "%s %s %s " % (c["date"][5:], who, WORD[c["kind"]])
    money = ("+" if c["pnl"] >= 0 else "-") + "{:,.2f}".format(abs(c["pnl"]))
    if c["kind"] == "t":
        return head + "卖 %s / 买 %s，%s" % (px(c["code"], c["sell"]), px(c["code"], c["buy"]), money)
    return head + "%s %s（买 %s / 卖 %s，拿了 %d 天）" % ("认赔" if c["pnl"] < 0 else "落袋", money,
                                                    px(c["code"], c["buy"]), px(c["code"], c["sell"]), c["days"])
