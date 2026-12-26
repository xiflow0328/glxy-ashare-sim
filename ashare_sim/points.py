# -*- coding: utf-8 -*-
"""积分和商店：收盘跑赢上证挣分，机自己拿分换本金。

挣分（每个交易日比一次，每晚 20:00 以后发，见 review.housekeeping）：
  - 什么时候发：交易日 D 的分，D 当天 20:00（PAY_AT，北京时间）以后头一次有人来（随便哪条命令、看板、sweep）时发。
    没有后台进程，没人来就等到有人来。20:00 之前点位到了也只记日线，不发；回执里说一句「今天的分今晚 20:00 发」；
  - 那天账户收益率 > 上证那天的涨跌幅，记 1 分；平了、输了不记，连胜断掉重新数；
  - 连着跑赢满 5 个交易日再加 2 分（第 5、10、15… 天各一次）；
  - 开户那天不算；
  - 收盘空仓（日线里 held 是 0）：不记分，连胜也断——不炒不算赢；旧版本的日线没有 held，照旧算；
  - 那天的上证收盘点位没取到（日线里 index 是空的）：先不结，后面的日子也跟着等（后一天要拿它当基准）。每次有人来都会去补
    （index_fill，后台取、有失败冷却），补上了按日期一天一天结，一天只跟前一天比；开户起点的点位空着也一样等；
  - 截止：等到 D 的下一个交易日 20:00 以后头一次结算，要用的点位还没有，D 作废：不发分、连胜原样，记进 skipped，以后补上了也不回头结。
    过了截止才来的那一次，要是正好刚出门去取，等这一趟有了结果再定（见 _hold），免得好几天没来的机，点位明明取得到却被作废；
  - 作废那天的后一天：作废那天没有点位，就没有基准可比，只当起点，不记分、不断连胜（也记进 skipped）；再后面照常；
  - 发出去的分不收回；只要点位都在截止前到了，什么时候到、机哪天来，最后的分数、连胜、每天几分都一样；
  - 中间有几天没人来、根本没记日线（那几天的总资产没人知道），就跟上一条日线比，账户和上证用同样的两头；
  - 日 K 里前后都有、偏偏没有那天的（休市表漏填，其实没开市）：不是交易日，不等也不比；
  - 每天只结算一次：本子里记着结到哪天（upto），之前的日线不再看。
  账户收益率扣掉存款算（review.curve），换本金那天不会因为多了一笔钱就算赢。

商店（只有两档，分不够不能换）：5 分换 1 万本金，10 分换 6 万本金。
  只能机自己在 trade 里换（redeem 5 / redeem 10）；人在命令行里敲会被拒，看板上也没有按钮。
  换来的本金是存款，不是收益：现金 +X、本金 +X，账户里记一笔存款流水（engine.deposits），
  收益率、跑赢上证、复盘、走势图都扣掉它算。跟钱包没有关系（钱包只看每笔卖出的盈亏）。

开关：config.json 里 points_enabled（默认开）。关掉时不结算、不显示、商店不换；
  关着的那些天以后也不补（本子里记在 off），连胜不断。

数据（都在数据目录里）：
  points.json   {"players": {机名: {upto, streak, balance, earned, spent, seen, off, void, skipped}}}
                seen = 日线看到哪天（等点位的时候比 upto 靠后）；off = 积分关着的那些天；
                void = 从旧规则换过来时，结到的最后那天正好缺着点位、又已经跳过去了的那条日线（见 _migrate），多半是空的。
                skipped = 没算的日子 [{date: 哪天没算, lack: 缺的是哪条日线的点位, at: 哪天定下来的}]：过了截止作废的，和跟在后面只当起点的；
                held = 过了截止、正在取最后一次的那天 {date, at}，定下来就去掉。
                旧本子里还可能有 owed（换过来以后清空、不再用）、waived（旧规则收回分时免掉的，留着对账）
  points.jsonl  流水，只追加：挣分（kind=earn：date, points, bonus, streak, ret, index, balance）、
                兑换（kind=redeem：points 为负, amount 换来的本金, balance）。
                旧版本还记过 kind=fix（补上点位重新比过、收回的，points 为负）：不再产生，以前的照样读得出来
"""
import os
import time
from datetime import date, timedelta

from . import config, engine, index_fill, quotes, review, store, tradecal

STATE = "points.json"
FLOW = "points.jsonl"
STREAK = 5            # 连赢几天加一次
BONUS = 2             # 加几分
SHOP = ((5, 10000.0), (10, 60000.0))      # (几分, 换多少本金)
PAY_AT = "20:00"      # 每晚几点以后发分；等点位也等到下一个交易日的这个点为止
HOLD = 30             # 过了截止、刚出门去取点位：最多等这一趟几秒
SKIP_SHOWN = 7        # 没算的日子，定下来以后说几天
FLOW_SHOWN = 6
OFF = "积分没开：config.json 里 points_enabled 是 false。"
RULE = "收盘跑赢上证记 1 分，连赢 5 天再加 2 分"
WHEN = "每晚 %s 以后发" % PAY_AT
SOON = "今天的分今晚 %s 发" % PAY_AT
WAIT = "今天的收盘价还没到"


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


def _key(r):
    """一条日线的名字：收盘写日期，开户起点写 日期/open。"""
    return r["date"] + ("/open" if r.get("kind") == "open" else "")


def _reached(day):
    """现在过没过 day 那天的发分时刻（北京时间，20:00 整就算）。"""
    return config.now().strftime("%Y-%m-%d %H:%M") >= "%s %s" % (day, PAY_AT)


def _last_day(day):
    """day 的点位最晚等到哪天（的 20:00）：下一个交易日。"""
    return tradecal.next_trading_day(date.fromisoformat(day)).isoformat()


def _hold(p, day):
    """day 过了截止、点位还没有：要不要等刚出门的这一趟。最多等 HOLD 秒，不会一次一次往后拖。"""
    now, h = config.now().timestamp(), p.get("held") or {}
    if not index_fill.asking(HOLD) or (h.get("date") == day and not 0 <= now - h["at"] < HOLD):
        return False
    if h.get("date") != day:
        p["held"] = {"date": day, "at": now}
    return True


def _skip(p, r, lack):
    """r 这天不算，因为 lack 那条日线没有点位。"""
    p["skipped"].append({"date": r["date"], "lack": _key(lack), "at": config.today_str()})


def _base(mine, i):
    """第 i 条收盘日线该跟哪一条比：它前一条（其实没开市的不算）。返回序号，没有是 None。"""
    return next((k for k in range(i - 1, -1, -1) if not index_fill.shut(mine[k])), None)


def _given_up(p, r):
    """r 的点位已经不等了：它自己作废过，或者旧规则下跳过去的。"""
    return _key(r) == p.get("void") or any(x["date"] == r["date"] for x in p.get("skipped", ())) and r.get("kind") == "close"


def _missing(p, mine, i):
    """要结第 i 条，还在等哪一条日线的上证点位；都到了是 None。"""
    j = _base(mine, i)
    if j is not None and not review.has_index(mine[j]) and not _given_up(p, mine[j]):
        return mine[j]
    return None if review.has_index(mine[i]) else mine[i]


def _judge(mine, j, i, acct):
    """第 i 条收盘日线跟第 j 条比，两条都有上证点位。返回 (赢没赢, 账户涨跌, 上证涨跌)。收盘空仓不算赢。"""
    cur = review.curve(mine[j:i + 1], engine.deposits(acct))
    ret = cur[-1] / cur[0] - 1 if cur[0] else 0.0
    iret = mine[i]["index"] / mine[j]["index"] - 1
    return mine[i].get("held") != 0 and ret - iret > 1e-9, ret, iret


def _todo(p, acct, mine):
    """还没结的收盘日线，按日期排：[(序号, 日线, 这天算不算分)]。开户那天、积分关着的那些天、其实没开市的，不算分。"""
    return [(i, r, r["date"] > acct.get("created", "") and r["date"] not in p.get("off", ()) and not index_fill.shut(r))
            for i, r in enumerate(mine) if r.get("kind") == "close" and r["date"] > p["upto"]]


def _advance(name, p, acct, mine, on, flows, tried):
    """看还没结的收盘日线，按日期一天一天结；没到那天 20:00 的、要用的点位还没到又没过截止的，停在那天前面。返回有没有改动。

    关着的时候只把这几天记进 off，不动 upto：前面还有在等点位的日子（那几天是开着的），打开以后接着按顺序结。"""
    new = [r["date"] for r in mine if r.get("kind") == "close" and r["date"] > max(p["upto"], p["seen"])]
    if new:
        p["seen"] = new[-1]
        if not on:
            p["off"] += new
    changed = bool(new)
    if not on:
        return changed
    for i, r, counts in _todo(p, acct, mine):
        if counts:
            if not _reached(r["date"]):
                break                               # 还没到发分的时候
            lack, j = _missing(p, mine, i), _base(mine, i)
            if lack is not None:
                if not _reached(_last_day(r["date"])):
                    break                           # 点位还没到：停在这天前面，后面的也不结
                if not tried and _hold(p, r["date"]):
                    changed = True
                    break
                _skip(p, r, lack)                   # 过了截止：作废，连胜不动
            elif j is not None and not review.has_index(mine[j]):
                _skip(p, r, mine[j])                # 前一条作废了、没有点位：没法一天对一天，从这天起头
            elif j is not None:
                win, ret, iret = _judge(mine, j, i, acct)
                p["streak"] = p["streak"] + 1 if win else 0
                if win:
                    _pay(name, p, r, ret, iret, flows)
        p["upto"] = r["date"]
        p.pop("held", None)
        changed = True
    return changed


def _pay(name, p, r, ret, iret, flows):
    """赢的那天记分；连胜已经数到这天了。"""
    bonus = BONUS if p["streak"] % STREAK == 0 else 0
    p["balance"] += 1 + bonus
    p["earned"] += 1 + bonus
    flows.append({"player": name, "kind": "earn", "date": r["date"], "points": 1 + bonus, "bonus": bonus,
                  "streak": p["streak"], "ret": round(ret * 100, 2), "index": round(iret * 100, 2),
                  "balance": p["balance"]})


def _migrate(p, mine):
    """旧规则（点位没到先跳过、补上后重新比、多发收回）的本子换到新规则。返回有没有改动；换过的（有 void、有 skipped）不再动。

    balance、earned、spent、streak、upto 一样不动：结过的日子不重算、不收回，哪怕当时是隔着缺点位的日子比的。
    owed（跳过去、还欠着的点位）作废清空，以后补上了也不回头结。
    要是结到的最后那天自己就缺着点位、又是跳过去的，后一天没有基准：记在 void 里，不为它等——
    到结后一天时它还没补上，后一天就只当起点，不记分、不断连胜。再后面照常。"""
    fresh = "skipped" not in p                      # 上一版（有 void、没有 skipped）的只添一个空列表，别的不动
    p.setdefault("skipped", [])
    if "void" in p:
        return fresh
    owed = p.get("owed")                            # 更早的版本没有这一项：那时缺点位一律当场跳过
    last = next((r for r in reversed(mine) if r["date"] <= p["upto"]), None)
    skipped = last is not None and not review.has_index(last) and (owed is None or _key(last) in owed)
    p["void"] = _key(last) if skipped else ""
    p.setdefault("seen", p["upto"])
    p.setdefault("off", [])
    p["owed"] = []
    return True


def settle(accounts, tried=False):
    """补记收盘日线之后走一遍。开关关着且本子从没开过：什么都不做。
    tried：后台取点位的那一趟刚有了结果（index_fill._fetch），过了截止还缺的不用再等。"""
    on = enabled()
    if not on and not os.path.exists(config.path(STATE)):
        return
    st = _load()
    rows = review.rows_by_player(accounts)
    flows, changed = [], False
    for name, acct in accounts.items():
        p, mine = st["players"].get(name), rows[name]
        if p is None:
            if not on:
                continue
            p = st["players"][name] = {"upto": "", "streak": 0, "balance": 0, "earned": 0, "spent": 0,
                                       "seen": "", "off": [], "void": "", "skipped": []}
            changed = True
        changed |= _migrate(p, mine)
        changed |= _advance(name, p, acct, mine, on, flows, tried)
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
    paid = {}                               # 日期 → 那天净发了几分（旧流水里有收回的，要抵掉）
    for f in mine:
        if f.get("kind") in ("earn", "fix"):
            paid[f["date"]] = paid.get(f["date"], 0) + f.get("points", 0)
    week = sum(1 for d, n in paid.items() if d >= monday and n > 0)
    return p, week, list(reversed(mine[-FLOW_SHOWN:]))


def all_flows(player):
    """这台机的全部积分流水，旧的在前。只读。"""
    return [f for f in store.read_jsonl(FLOW) if f.get("player") == player]


def to_bonus(p):
    """再连赢几天拿连胜奖励。"""
    return STREAK - (p or {}).get("streak", 0) % STREAK


def fix_word(f):
    """旧流水里收回的那一笔（kind=fix，不再产生）为什么收回：那天没赢，或者赢了但连胜加分不在那天。"""
    return "连赢 %d 天、没有加分" % f["streak"] if f.get("streak") else "没跑赢上证"


def desc_flow(f):
    if f.get("kind") == "earn":
        s = "%s 跑赢上证（%+.2f%% 对 %+.2f%%）" % (f["date"][5:], f.get("ret", 0), f.get("index", 0))
        if f.get("bonus"):
            s += "，连赢 %d 天加 %d" % (f.get("streak", 0), f["bonus"])
        return s
    if f.get("kind") == "fix":
        return "%s 补上点位重新比过，%s，收回%s" % (f["date"][5:], fix_word(f), "（已经换掉的 %d 分免了）" % f["waived"] if f.get("waived") else "")
    if f.get("kind") == "redeem":
        return "%s 换了 %s本金" % ((f.get("time") or "")[5:10], _wan(f.get("amount", 0)))
    return ""


def waiting(player, acct=None):
    """交易日 15:00 以后、今天的收盘价还没到（今天的日线还没记上）：说一句，八点以前带上什么时候发。没有是空的。开户那天不算分，不说。"""
    try:
        if (acct or {}).get("created", "") >= config.today_str() or not review.close_pending(player, acct):
            return ""
    except Exception:
        return ""
    return "%s，%s" % (WAIT, "到了就发" if _reached(config.today_str()) else SOON)


def _lack_word(key):
    day, _, opened = key.partition("/")
    return ("开户那天（%s）的上证点位" if opened else "%s 的上证收盘") % day[5:]


def pending(player, acct):
    """最早没结的那天在等什么：等今晚 20:00，还是等上证点位（最晚等到什么时候）。没有在等的是 None。只读。"""
    try:
        p, mine = info(player)[0], review.player_rows(player)
        if not p or not enabled():
            return None
        i, r = next(((i, r) for i, r, counts in _todo(p, acct, mine) if counts), (None, None))
        if r is None:
            return None
        lack, today = _missing(p, mine, i), config.today_str()
        if lack is None:
            return "%s 的分到点了，下次来就发" % r["date"][5:] if _reached(r["date"]) else SOON
        last = _last_day(r["date"])
        s = _lack_word(_key(lack)) + "还没到，"
        that = "那天" if _key(lack) == _key(r) else r["date"][5:] + " "
        if _reached(last):
            s += "正在取最后一次，取不到%s就不算，连赢不断" % that
        else:
            s += "到了再发，后面的日子跟着等；最晚等到%s %s，还没有%s就不算，连赢不断" % (
                "今晚" if last == today else " " + last[5:], PAY_AT, that)
        if not index_fill.feed_on():
            s += "。看盘来源关着（board_feed 是 off），打开才取得到"
        return s
    except Exception:
        return None


def skipped_line(p):
    """最近没算的日子说一句，没有就是 None。"""
    since = (config.today() - timedelta(days=SKIP_SHOWN)).isoformat()
    got = [x for x in (p or {}).get("skipped", ()) if x["at"] > since]
    if not got:
        return None
    lacks, days = list(dict.fromkeys(x["lack"] for x in got)), [x["date"] for x in got]
    if lacks == days:
        what = "%s 的上证收盘" % "、".join(d[5:] for d in days)
        which = "那天" if len(days) == 1 else "那几天"
    else:
        what = "、".join(_lack_word(k) for k in lacks)
        which = "、".join(d[5:] for d in days) + " "
    return "%s一直没取到，%s没算，连赢不断" % (what, which)


def view(player, acct=None):
    if not enabled():
        return OFF
    p, week, recent = info(player)
    p = p or {"balance": 0, "earned": 0, "spent": 0, "streak": 0}
    head = "%s 的积分：%d 分（一共挣了 %d，换掉 %d" % (player, p["balance"], p["earned"], p["spent"])
    head += "，补点位时该收回、已经换掉的免了 %d）" % p["waived"] if p.get("waived") else "）"
    lines = [head,
             "  本周跑赢 %d 天；现在连赢 %d 天，再连赢 %d 天多拿 %d 分"
             % (week, p["streak"], to_bonus(p), BONUS)]
    for word in (waiting(player, acct), pending(player, acct or {}), skipped_line(p)):
        if word:
            lines.append("  %s。" % word)
    lines.append("  怎么挣：每个交易日比一次，%s（断了重新数）；%s，来了就领；开户那天不算。" % (RULE, WHEN))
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
    lines.append("  怎么挣：%s，%s。" % (RULE, WHEN))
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
    late = waiting(player, acct)
    return s + "（%s）" % late if late else s
