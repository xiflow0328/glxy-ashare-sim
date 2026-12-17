# -*- coding: utf-8 -*-
"""积分和商店：收盘跑赢上证挣分，机自己拿分换本金。

挣分（每个交易日收盘价到了、补记日线时走一遍，见 review.housekeeping）：
  - 什么时候结：交易日 15:00 以后第一次有人来（随便哪条命令，只读的 积分 / position / 早报 也算），
    只要上证的行情时间到了 15:00（一般 15:01 以后），当场补记当天日线、结掉积分，再出回执；
    行情时间还在 15:00 之前的那一两分钟，积分那一行后面说一句「今天的收盘价还没到，一两分钟后再看」；
  - 那天账户收益率 > 上证那天的涨跌幅，记 1 分；平了、输了不记，连胜断掉重新数；
  - 连着跑赢满 5 个交易日再加 2 分（第 5、10、15… 天各一次）；
  - 开户那天不算；
  - 收盘空仓（日线里 held 是 0）：不记分，连胜也断——不炒不算赢；旧版本的日线没有 held，照旧算；
  - 那天上证点位拿不到（日线里 index 是空的）：不结算，也不算断；下一天跟上一个有点位的日线比；
  - 中间有几天没人来、没记日线，就把那几天并成一段比（账户和上证用同样的两头）；
  - 每天只结算一次：本子里记着看到哪天（upto），之前的日线不再看。
  账户收益率扣掉存款算（review.curve），换本金那天不会因为多了一笔钱就算赢。

商店（只有两档，分不够不能换）：5 分换 1 万本金，10 分换 6 万本金。
  只能机自己在 trade 里换（redeem 5 / redeem 10）；人在命令行里敲会被拒，看板上也没有按钮。
  换来的本金是存款，不是收益：现金 +X、本金 +X，账户里记一笔存款流水（engine.deposits），
  收益率、跑赢上证、复盘、走势图都扣掉它算。跟钱包没有关系（钱包只看每笔卖出的盈亏）。

开关：config.json 里 points_enabled（默认开）。关掉时不结算、不显示、商店不换；
  关着的那些天以后也不补（本子里只往前挪 upto），连胜不断。

数据（都在数据目录里）：
  points.json   {"players": {机名: {upto, streak, balance, earned, spent}}}
  points.jsonl  流水，只追加：挣分（kind=earn：date, points, bonus, streak, ret, index, balance）、
                兑换（kind=redeem：points 为负, amount 换来的本金, balance）
"""
import math
import os
import time
from datetime import timedelta

from . import config, engine, quotes, review, store

STATE = "points.json"
FLOW = "points.jsonl"
STREAK = 5            # 连赢几天加一次
BONUS = 2             # 加几分
SHOP = ((5, 10000.0), (10, 60000.0))      # (几分, 换多少本金)
FLOW_SHOWN = 6
OFF = "积分没开：config.json 里 points_enabled 是 false。"
RULE = "收盘跑赢上证记 1 分，连赢 5 天再加 2 分"
WHEN = "收盘价到了就结算，一般 15:01 以后"
WAIT = "今天的收盘价还没到，一两分钟后再看"


def enabled():
    v = config.get("points_enabled")
    if isinstance(v, str):
        return v.strip().lower() not in ("false", "off", "no", "0", "")
    return bool(v)


def _wan(x):
    return "%g 万" % (x / 10000)


def _load():
    st = store.load_ledger(STATE, {})
    st.setdefault("players", {})
    return st


def _flow(rec):
    rec.update(ts=time.time(), time=config.now().isoformat(timespec="seconds"))
    store.append_jsonl(FLOW, rec)


def _has_index(r):
    v = r.get("index")
    return isinstance(v, (int, float)) and math.isfinite(v) and v > 0


def _advance(name, p, acct, mine, on, flows):
    """看还没看过的收盘日线，逐天结算。返回有没有改动。"""
    changed = False
    for i, r in enumerate(mine):
        if r.get("kind") != "close" or r["date"] <= p["upto"]:
            continue
        p["upto"] = r["date"]
        changed = True
        if not on or r["date"] <= acct.get("created", ""):
            continue                                # 关着的那些天、开户那天：不算
        if not _has_index(r):
            continue                                # 上证拿不到：不结算，不算断
        j = next((k for k in range(i - 1, -1, -1) if _has_index(mine[k])), None)
        if j is None:
            continue
        if r.get("held") == 0:
            p["streak"] = 0                         # 收盘空仓：不记分，连胜也断（不炒不算赢）
            continue
        seq = mine[j:i + 1]
        cur = review.curve(seq, engine.deposits(acct))
        ret = cur[-1] / cur[0] - 1 if cur[0] else 0.0
        iret = r["index"] / mine[j]["index"] - 1
        if ret - iret > 1e-9:
            p["streak"] += 1
            bonus = BONUS if p["streak"] % STREAK == 0 else 0
            got = 1 + bonus
            p["balance"] += got
            p["earned"] += got
            flows.append({"player": name, "kind": "earn", "date": r["date"], "points": got, "bonus": bonus,
                          "streak": p["streak"], "ret": round(ret * 100, 2), "index": round(iret * 100, 2),
                          "balance": p["balance"]})
        else:
            p["streak"] = 0
    return changed


def settle(accounts):
    """补记收盘日线之后走一遍。开关关着且本子从没开过：什么都不做。"""
    on = enabled()
    if not on and not os.path.exists(config.path(STATE)):
        return
    st = _load()
    rows = store.read_jsonl(review.EQUITY)
    flows, changed = [], False
    for name, acct in accounts.items():
        p = st["players"].get(name)
        if p is None:
            if not on:
                continue
            p = st["players"][name] = {"upto": "", "streak": 0, "balance": 0, "earned": 0, "spent": 0}
            changed = True
        changed |= _advance(name, p, acct, review.player_rows(name, rows), on, flows)
    if changed:
        store.save_json(STATE, st)          # 先存余额再写流水：万一中途断了，余额是对的
        for f in flows:
            _flow(f)


# ── 读 ──

def info(player):
    """(本子, 本周跑赢几天, 最近流水[新的在前])。本子不存在时是 None。只读。"""
    p = None
    if os.path.exists(config.path(STATE)):
        p = _load()["players"].get(player)
    today = config.today()
    monday = (today - timedelta(days=today.weekday())).isoformat()
    mine = [f for f in store.read_jsonl(FLOW) if f.get("player") == player]
    week = sum(1 for f in mine if f.get("kind") == "earn" and (f.get("date") or "") >= monday)
    return p, week, list(reversed(mine[-FLOW_SHOWN:]))


def all_flows(player):
    """这台机的全部积分流水，旧的在前。只读。"""
    return [f for f in store.read_jsonl(FLOW) if f.get("player") == player]


def to_bonus(p):
    """再连赢几天拿连胜奖励。"""
    return STREAK - (p or {}).get("streak", 0) % STREAK


def desc_flow(f):
    if f.get("kind") == "earn":
        s = "%s 跑赢上证（%+.2f%% 对 %+.2f%%）" % (f["date"][5:], f.get("ret", 0), f.get("index", 0))
        if f.get("bonus"):
            s += "，连赢 %d 天加 %d" % (f.get("streak", 0), f["bonus"])
        return s
    if f.get("kind") == "redeem":
        return "%s 换了 %s本金" % ((f.get("time") or "")[5:10], _wan(f.get("amount", 0)))
    return ""


def waiting(player, acct=None):
    """交易日 15:00 以后、今天的收盘价还没到（今天的日线还没记上）：True。"""
    try:
        return review.close_pending(player, acct)
    except Exception:
        return False


def view(player, acct=None):
    if not enabled():
        return OFF
    p, week, recent = info(player)
    p = p or {"balance": 0, "earned": 0, "spent": 0, "streak": 0}
    lines = ["%s 的积分：%d 分（一共挣了 %d，换掉 %d）" % (player, p["balance"], p["earned"], p["spent"]),
             "  本周跑赢 %d 天；现在连赢 %d 天，再连赢 %d 天多拿 %d 分"
             % (week, p["streak"], to_bonus(p), BONUS)]
    if waiting(player, acct):
        lines.append("  %s。" % WAIT)
    lines.append("  怎么挣：每个交易日比一次（%s），%s（断了重新数）；开户那天不算。" % (WHEN, RULE))
    if recent:
        lines.append("  最近流水：")
        lines += ["    %s %+d，余 %d 分" % (desc_flow(f), f.get("points", 0), f.get("balance", 0)) for f in recent]
    lines.append("  换本金：shop 看商店，redeem 5 / redeem 10 换。")
    return "\n".join(lines)


def shop(player):
    if not enabled():
        return OFF
    p, _w, _r = info(player)
    bal = (p or {}).get("balance", 0)
    lines = ["积分商店（你有 %d 分）：" % bal]
    lines += ["  redeem %-3d %d 分换 %s 本金" % (n, n, engine._m(x)) for n, x in SHOP]
    lines.append("  换来的本金算存进账户的钱，不算收益：收益率、跑赢上证、复盘都扣掉它算。")
    return "\n".join(lines)


def redeem(player, args, acct):
    """机自己拿分换本金。返回 (是否受理, 回执)。acct 是调用方手里那份账户（存盘由调用方做）。"""
    if not enabled():
        return False, OFF
    prices = dict(SHOP)
    arg = args[0].rstrip("分") if len(args) == 1 else ""
    n = int(arg) if arg.isascii() and arg.isdigit() else None
    if n not in prices:
        return False, "用法：redeem 5（5 分换 1 万本金）或 redeem 10（10 分换 6 万本金），别名：兑换。"
    st = _load()
    p = st["players"].get(player) or {}
    bal = p.get("balance", 0)
    if bal < n:
        return False, "积分不够：换 %s本金要 %d 分，你有 %d 分。" % (_wan(prices[n]), n, bal)
    held = [c for c, pos in acct["positions"].items() if engine.pos_shares(pos)]
    qs = quotes.get(held) if held else {}
    if held and quotes.last_error():
        return False, "行情这会儿没拿到，算不准存款前的总资产，稍后再换。"
    before, _mv = engine.net_worth(acct, qs)
    amt = prices[n]
    p["balance"] = bal - n
    p["spent"] = p.get("spent", 0) + n
    st["players"][player] = p
    # 先扣分再加钱（账户由调用方在同一把锁里紧接着存盘）：万一中途断了，宁可少给不多给
    store.save_json(STATE, st)
    acct["cash"] += amt
    acct.setdefault("deposits", []).append({
        "date": config.today_str(), "amount": amt, "before": round(before, 2),
        "at": config.now().isoformat(timespec="seconds"), "why": "积分兑换 %d 分" % n})
    _flow({"player": player, "kind": "redeem", "date": config.today_str(), "points": -n, "amount": amt, "balance": p["balance"]})
    return True, ("换好了：花 %d 分，本金 +%s（现金 +%s），剩 %d 分。\n"
                  "  这笔算存款，不算收益：收益率、跑赢上证、复盘都扣掉它算。"
                  % (n, engine._m(amt), engine._m(amt), p["balance"]))


def briefing_line(player, acct=None):
    """早报里那一行。开关关着、或者 0 分且从没挣过时不显示。今天的收盘价还没到时后面说一句。"""
    if not enabled():
        return None
    p, week, _r = info(player)
    if not p or (not p.get("balance") and not p.get("earned")):
        return None
    s = "  积分 %d，本周跑赢 %d 天" % (p["balance"], week)
    return s + "（%s）" % WAIT if waiting(player, acct) else s
