# -*- coding: utf-8 -*-
"""做T，和每一笔卖出到底赚了多少：只在这里算，别处（钱包、history、复盘、档案、看板）都读这里的结果。

规矩：
  - 同一天、同一台机、同一只票算一组。组里卖出和买进对得上的那部分算一趟 T，先卖后买、先买后卖都算；
    对得上的股数 m = min(当天卖出总股数 S, 当天买入总股数 B)。
  - T 的盈亏 = m ×（当天卖出均价 − 当天买入均价）− 当天卖出费用 × m/S − 当天买入佣金 × m/B。
  - 对不上的卖出（S > m 的那 S − m 股）照旧按批次成本算：这组卖出按批次成本的盈亏 ×（S − m）/S。
  - 对不上的买入没有盈亏，就是加仓。
  - 两部分各到分；尾差给「卖出」那部分，让 T + 卖出 = 现金变化 + 持仓成本变化（到分）一分不差。

持仓成本（成交那一刻就改，见 restate）：
  今天买的批次（日期还是今天，T+1 照旧）合起来的成本 =
    被卖掉的老批次成本 × m/S（T 对上的那部分继承它）+（B − m）×（当天买入金额 + 佣金）/B（对不上的按当天买入均价）。
  跟上面的盈亏放在一起，恰好是 盈亏 = 现金变化 + 持仓成本变化。批次上的成交价 price 不动
  （拿不到行情时总资产按 price 估，见 engine.pos_paid），差额记在批次的 adj 上。

哪些成交按这套算：升级以后的成交，流水那一行带 fee_raw（没四舍五入的手续费）；卖出还带 cost
（卖掉的那些老批次的成本，含买入手续费和 adj）。升级前的流水没有 fee_raw，照旧用那一行的 pnl，
不跟升级后的成交配 T，也不再结进钱包。

什么时候算数：组的日期过了收盘（那天之后，或者当天 15:00 以后）才算结了；之前显示「收盘结」，
不进胜率，钱包也不结（钱包怎么结见 allowance.settle）。
"""
from decimal import ROUND_HALF_UP, Decimal

from . import config, store, tradecal

TRADES = "trades.jsonl"
PENDING = "收盘结"


def cents(x):
    """到分，五入时离零远的那边。先抹掉六位小数以下的浮点零头，再按十进制五入。"""
    return float(Decimal(repr(round(x, 6))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)) + 0.0


def is_new(t):
    """升级以后的成交（按做T 的规矩算）。"""
    return t.get("side") in ("buy", "sell") and isinstance(t.get("fee_raw"), (int, float))


def closed(d):
    """d 那天收盘了没有：d 在今天之前，或者今天已经到了 15:00（15:00 整就算，非交易日也算收了）。"""
    today = config.today_str()
    return d < today or (d == today and tradecal.past_close())


def groups(trades, player=None):
    """{(机名, 日期, 代码): [成交]}，只收升级以后的成交，按流水先后。"""
    out = {}
    for t in trades:
        if is_new(t) and (player is None or t.get("player") == player):
            out.setdefault((t.get("player"), t.get("date"), t.get("code")), []).append(t)
    return out


def _sums(rows):
    x = {"S": 0, "Samt": 0.0, "sf": 0.0, "C": 0.0, "B": 0, "Bamt": 0.0, "bf": 0.0}
    for t in rows:
        if t["side"] == "sell":
            x["S"] += t["shares"]
            x["Samt"] += t["amount"]
            x["sf"] += t["fee_raw"]
            x["C"] += t.get("cost", 0.0)
        else:
            x["B"] += t["shares"]
            x["Bamt"] += t["amount"]
            x["bf"] += t["fee_raw"]
    return x


def _rate(sells):
    """这组按哪个比例进钱包：最后一笔卖出成交时的比例（那一行的 wallet_rate；没带就是钱包关着）。"""
    r = sells[-1].get("wallet_rate") if sells else None
    ok = not isinstance(r, bool) and isinstance(r, (int, float)) and 0 < r <= 1
    return float(r) if ok else 0.0


def split(rows):
    """一组（同一天同一台机同一只票）的结果：
    {m 对上的股数, t 做T 盈亏或 None, s 真卖出盈亏或 None, rate 钱包比例, per {卖出的 tid: (这一行的 T, 这一行的卖出)}}。
    这一行的 T 按卖出股数摊；这一行的卖出 = 它按批次成本的盈亏 ×（S − m）/S；尾差给最后一行，加起来等于整组。"""
    x = _sums(rows)
    S, B = x["S"], x["B"]
    m = min(S, B)
    sells = [t for t in rows if t["side"] == "sell"]
    out = {"m": m, "t": None, "s": None, "rate": _rate(sells), "per": {}}
    if not S:
        return out
    bought = m * (x["Bamt"] + x["bf"]) / B if m else 0.0
    total = cents(x["Samt"] - x["sf"] - x["C"] * (S - m) / S - bought)
    if m:
        out["t"] = cents(m * (x["Samt"] / S - x["Bamt"] / B) - x["sf"] * m / S - x["bf"] * m / B)
    if S > m:
        out["s"] = round(total - (out["t"] or 0.0), 2) + 0.0
    acc_t = acc_s = 0.0
    for k, r in enumerate(sells):
        last = k == len(sells) - 1
        ti = si = None
        if out["t"] is not None:
            ti = round(out["t"] - acc_t, 2) + 0.0 if last else cents(out["t"] * r["shares"] / S)
            acc_t += ti
        if out["s"] is not None:
            own = r["amount"] - r["fee_raw"] - r.get("cost", 0.0)
            si = round(out["s"] - acc_s, 2) + 0.0 if last else cents(own * (S - m) / S)
            acc_s += si
        out["per"][r.get("tid")] = (ti, si)
    return out


def today_cost(rows):
    """这组今天买的那些股合起来该是多少成本；今天没买返回 None。"""
    x = _sums(rows)
    S, B = x["S"], x["B"]
    if not B:
        return None
    m = min(S, B)
    inherit = x["C"] * m / S if m else 0.0
    return inherit + (B - m) * (x["Bamt"] + x["bf"]) / B


def restate(acct, code, d, trades=None):
    """成交之后马上调：把这只票今天买的批次的成本改成 today_cost（T 对上的继承老批次的成本）。
    只动升级后今天新买的批次（带 adj 的），日期和成交价都不动；跟流水对不上（不该发生）就什么都不改。"""
    pos = acct["positions"].get(code)
    if not pos:
        return
    lots = [l for l in pos["lots"] if l.get("date") == d and "adj" in l]
    if not lots:
        return
    trades = store.read_jsonl(TRADES) if trades is None else trades
    rows = groups(trades, acct["player"]).get((acct["player"], d, code), [])
    x = _sums(rows)
    if x["B"] != sum(l["shares"] for l in lots):
        return
    target = today_cost(rows)
    if not min(x["S"], x["B"]):
        for l in lots:
            l["adj"] = 0.0                 # 没有对上的：今天买的就是它自己的价加佣金
        return
    unit = target / x["B"]
    acc = 0.0
    for l in lots[:-1]:
        own = l["shares"] * l["price"] + l.get("fee", 0.0)
        l["adj"] = l["shares"] * unit - own
        acc += own + l["adj"]
    l = lots[-1]
    l["adj"] = target - acc - (l["shares"] * l["price"] + l.get("fee", 0.0))


# ── 给别处读的结果 ──

def results(trades):
    """每一行卖出的盈亏：{id(那一行): (做T 部分或 None, 卖出部分或 None, 还没收盘)}。买入不在里面。
    升级前的流水照旧用那一行的 pnl（没有 pnl 的就是 (None, None, False)）。"""
    out = {}
    for (player, d, code), rows in groups(trades).items():
        open_ = not closed(d)
        res = split(rows)
        for r in rows:
            if r["side"] == "sell":
                ti, si = res["per"].get(r.get("tid"), (None, None))
                out[id(r)] = (ti, si, open_)
    for t in trades:
        if t.get("side") == "sell" and id(t) not in out:
            p = t.get("pnl")
            out[id(t)] = (None, float(p) if isinstance(p, (int, float)) else None, False)
    return out


def text(res):
    """表格里那一格：「收盘结」「T +97.43」「+284.22」「T +90.57 卖出 +97.28」；没有数返回 None。"""
    if res is None:
        return None
    ti, si, open_ = res
    if open_:
        return PENDING
    if ti is None:
        return None if si is None else "%+.2f" % si
    return "T %+.2f" % ti + ("" if si is None else " 卖出 %+.2f" % si)


def value(res):
    """上色用的数：两部分加起来；没收盘或没有数是 None。"""
    if res is None or res[2] or (res[0] is None and res[1] is None):
        return None
    return round((res[0] or 0.0) + (res[1] or 0.0), 2)


def units(trades, player, keep=None):
    """数胜率用的：[(日期, 'sell' 或 't', 盈亏)]。一趟 T 一笔，一次真卖出（一行卖出里对不上的那部分）一笔；
    升级前的流水一行卖出一笔；没收盘的不算。keep(成交) 给了就只看它说要的成交。"""
    mine = [t for t in trades if t.get("player") == player and (keep is None or keep(t))]
    out = []
    for (_p, d, _c), rows in groups(mine).items():
        if not closed(d):
            continue
        res = split(rows)
        if res["t"] is not None:
            out.append((d, "t", res["t"]))
        for r in rows:
            if r["side"] == "sell":
                si = res["per"].get(r.get("tid"), (None, None))[1]
                if si is not None:
                    out.append((d, "sell", si))
    for t in mine:
        if t.get("side") == "sell" and not is_new(t):
            out.append((t.get("date"), "sell", float(t.get("pnl") or 0.0)))
    return out


def tally(us):
    """(几笔, 其中做T 几笔, 赚钱几笔, 合计)。"""
    return (len(us), sum(1 for u in us if u[1] == "t"), sum(1 for u in us if u[2] > 0),
            round(sum(u[2] for u in us), 2))


def pending(trades, player):
    """这台机还没收盘结的卖出有几笔（今天 15:00 之前卖的）。"""
    return sum(1 for t in trades if t.get("player") == player and t.get("side") == "sell"
               and is_new(t) and not closed(t.get("date") or ""))
