# -*- coding: utf-8 -*-
"""账户、下单与撮合。

数据（都在数据目录里）：
  accounts.json  {机名: {player, cash, frozen, positions, created, no 编号, initial_cash, index_base, profile}}
                 profile = 机自己填的档案（见 profile.py），建档之前开的老账户没有
                 positions = {代码: {name, frozen, lots: [{shares, price, date, fee}]}}
                 每笔买入单独记一个 lot；卖出按先进先出，只扣买入日早于今天的 lot，
                 T+1 就靠 lot 上的日期实现。fee = 这批还没卖掉的股数分摊到的买入手续费，
                 算进持仓成本（见 pos_cost）；老账本的 lot 没有这一项，按 0 算。
                 adj = 做T 调过的成本（今天买回的继承被卖掉的老批次的成本，见 tday.restate），
                 也算进持仓成本；升级前买的批次没有这一项。
  orders.json    挂单和排队单。被拒、作废、顺延时单上记一条 notice，
                 本人下一次调用时在回执里看到一次（见 take_notices）；成交了而本人不在场
                 （别的机或看板撮合的）记一条 fill_notice，同样说一次
  trades.jsonl   成交流水，只追加。每一行带没四舍五入的手续费 fee_raw（fee 是到分的）；卖出那一行再带编号 tid、
                 卖掉的那些老批次的成本 cost、按批次成本算的 pnl；钱包开着时再带当时的比例 wallet_rate。
                 这一笔最后算多少（做T 还是卖出）由 tday.py 按当天同一只票的买卖一起算，钱包收盘后按它结（见 allowance.py）。
                 升级前的流水没有 fee_raw，照旧用那一行的 pnl。
                 time = 这一笔在行情上真正能成交的那一刻 HH:MM:SS（见 fill_time）；booked_at = 记账那一刻（ISO，只留底，
                 不显示、不导出）；ts 也是记账那一刻（排先后用）。12/15 以前的流水没有 time 和 booked_at，显示、导出照旧从 ts 算

撮合是「懒」的：不需要后台进程或定时任务。任何一台机调用引擎时，先把到期、到价的
挂单撮合一遍，再处理本次命令。代价是盘中限价单只在有人调用的那一刻检查价格。

核心原则只有一条：只能用下单之后才出现的价格成交。
  - 休市时下的市价单，排到下一个交易日按开盘价成交（下单时不知道会是多少）；
  - 午休时下的单，只认 13:00 之后的行情，不能按上午已经走过的价成交；
  - 停牌、没有开盘价、价格无效、行情日期不是今天的，一律不成交；
  - 不提供历史回放：模型的训练数据可能见过那段行情，回放就不再是预测。
"""
import secrets
import time
from datetime import date, datetime

from . import config, quotes, rules, store, tday, tradecal
from .feeds.base import INDEX_SH

ACCOUNTS = "accounts.json"
ORDERS = "orders.json"
TRADES = "trades.jsonl"
TOMORROW_WORDS = ("明天", "tomorrow", "t+1", "次日")
EARLY_TOMORROW = "现在还没开盘，要今天的就别写明天。"
WEEKDAY = "一二三四五六日"
NOT_OPEN = "%s 还没开户，先 open。"


def load():
    accounts = store.load_ledger(ACCOUNTS, {})
    number(accounts)                                # 老账本没有编号的在这里补上，跟着这次一起存下来
    return accounts, store.load_ledger(ORDERS, [])


def save(accounts, orders):
    store.save_json(ACCOUNTS, accounts)
    store.save_json(ORDERS, orders)


# ── 账户 ──

def number(accounts):
    """给还没有编号的账户发号：开户日 YYMMDD + 三位序号，同一张桌、同一天里按开户先后（就是账本里的先后）排。
    发过的不动；新的接在那天最大的那个后面，中间空出来的不补。"""
    last, todo = {}, []
    for a in accounts.values():
        day, no = a["created"].replace("-", "")[2:], a.get("no")
        if isinstance(no, str) and no.isascii() and no.isdigit() and no.startswith(day) and len(no) >= len(day) + 3:
            last[day] = max(last.get(day, 0), int(no[len(day):]))
        else:
            todo.append((a, day))
    for a, day in todo:
        last[day] = last.get(day, 0) + 1
        a["no"] = "%s%03d" % (day, last[day])


def new_account(player):
    idx = quotes.indices().get(INDEX_SH)
    cash = float(config.get("initial_cash"))
    return {"player": player, "cash": cash, "frozen": 0.0,
            "positions": {}, "created": config.today_str(),
            # 本金记在账户里：之后改 config 不会改写已经开了户的收益率
            "initial_cash": cash,
            # 开户那一刻的上证点位，用来算「开户以来跑赢上证多少」；
            # 取不到就先空着，下次取到时补上
            "index_base": idx["price"] if idx else None}


def good_name(name, code):
    """像个名字的名字；空的、就是代码本身的（行情源没取到名字时拿代码顶的）返回 None。"""
    if isinstance(name, str) and name.strip() and name.strip() != code:
        return name.strip()
    return None


def pos_name(code, pos, q=None):
    """显示用的名字：行情里的真名字 > 持仓里记的 > 代码。"""
    return good_name((q or {}).get("name"), code) or good_name((pos or {}).get("name"), code) or code


def heal_names(acct, qs):
    """持仓里没记上名字的（或者以前把代码当名字记下的），这次行情带了真名字就换上。调用方负责存盘。"""
    for code, pos in acct["positions"].items():
        n = good_name((qs.get(code) or {}).get("name"), code)
        if n and pos.get("name") != n:
            pos["name"] = n


def trade_names(trades, acct=None):
    """代码 → 真名字：从成交流水里别的行、持仓里记的名字里找。给「当时行情源没给名字、流水里把代码记成了名字」
    的老行显示用（流水只追加、不回改，显示时换上）。"""
    names = {}
    for t in trades:
        n = good_name(t.get("name"), t.get("code"))
        if n:
            names[t.get("code")] = n
    for code, pos in ((acct or {}).get("positions") or {}).items():
        n = good_name(pos.get("name"), code)
        if n:
            names[code] = n
    return names


def trade_name(t, names):
    """一笔成交显示用的名字：它自己记的真名字 > 别处认得的名字 > 代码。"""
    code = t.get("code") or ""
    return good_name(t.get("name"), code) or names.get(code) or code


def pos_shares(pos):
    return sum(l["shares"] for l in pos["lots"])


def pos_cost(pos):
    """持仓成本：买入金额加买入时付的手续费（老账本的批次没记手续费，按 0 算），再加做T 调过的 adj。
    成本价、浮盈、卖出那笔的盈亏都按这个口径。"""
    return sum(l["shares"] * l["price"] + l.get("fee", 0.0) + l.get("adj", 0.0) for l in pos["lots"])


def pos_paid(pos):
    """只算成交价的买入金额，不含手续费，也不含做T 调的 adj。拿不到行情时拿它估市值：
    手续费早就从现金里扣了，市值再按含费成本估，总资产就多算了一遍手续费。"""
    return sum(l["shares"] * l["price"] for l in pos["lots"])


def pos_frozen(pos):
    return int(pos.get("frozen", 0))


def sellable(pos, d):
    """d 那天可卖的股数：d 之前买入的，减去挂着的卖单。"""
    return sum(l["shares"] for l in pos["lots"] if l["date"] < d) - pos_frozen(pos)


def avail_cash(acct):
    return acct["cash"] - acct.get("frozen", 0.0)


def net_worth(acct, qs):
    """(总资产, 持仓市值)。拿不到行情的票按买入均价计（不含手续费，见 pos_paid）。"""
    mv = 0.0
    for code, pos in acct["positions"].items():
        n = pos_shares(pos)
        q = qs.get(code)
        mv += n * (q["price"] if q else pos_paid(pos) / max(n, 1))
    return acct["cash"] + mv, mv


def start_cash(acct):
    """开户时的本金。老数据里没有这一项时退回 config。"""
    return float(acct.get("initial_cash") or config.get("initial_cash"))


def deposits(acct):
    """存款流水：积分换来的本金，[{date, amount, before, at, why}]。before = 存进来之前那一刻的总资产。
    没换过的账户没有这一项（旧数据原样不动）。"""
    return acct.get("deposits") or []


def deposited(acct, since=None):
    """存进来的钱合计；since 给了就只算那天及之后的。"""
    return round(sum(float(x.get("amount") or 0.0) for x in deposits(acct)
                     if since is None or (x.get("date") or "") >= since), 2)


def principal(acct):
    """本金 = 开户本金 + 后来存进来的（积分换来的本金）。"""
    return start_cash(acct) + deposited(acct)


def total_return(acct, total):
    """开户以来收益率（百分数）。存进来的钱不算收益：没存过款就是 总资产 / 本金 − 1；
    存过款按每段扣掉存款后的涨跌接着乘（见 review.since_open_pct），存款那一刻不跳。"""
    if not deposits(acct):
        return (total / principal(acct) - 1) * 100
    from . import review                 # review 要用 engine，放在这里导入免得互相导入
    return review.since_open_pct(acct, total)


def day_base(acct, total, pnl, d):
    """算 d 那天涨跌幅用的分母：前一个收盘的总资产 = 现在 − 当日盈亏 − d 那天及之后存进来的。"""
    return total - pnl - deposited(acct, d)


def ensure_index_base(acct, idx):
    if not acct.get("index_base") and idx.get(INDEX_SH):
        acct["index_base"] = idx[INDEX_SH]["price"]


def day_pnl(acct, qs, d, trades=None):
    """d 那个交易日的账户盈亏（含手续费），算不出来返回 None。

    要求 qs 里的价格就是 d 的价格（d 是最近一个交易日）。公式：
      持仓 × (现价 − 昨收) + 当日买入 × (昨收 − 买价) + 当日卖出 × (卖价 − 昨收) − 当日费用
    等于「d 收盘总资产 − 前一交易日收盘总资产」，不需要每天存净值快照。
    """
    if trades is None:
        trades = store.read_jsonl(TRADES)
    mine = [t for t in trades if t.get("player") == acct["player"] and t.get("date") == d]
    pnl = 0.0
    for code, pos in acct["positions"].items():
        q = qs.get(code)
        if not q:
            return None
        pnl += pos_shares(pos) * (q["price"] - q["prev_close"])
    for t in mine:
        q = qs.get(t["code"])
        if not q:
            return None
        if t["side"] == "buy":
            pnl += t["shares"] * (q["prev_close"] - t["price"])
        else:
            pnl += t["shares"] * (t["price"] - q["prev_close"])
        pnl -= t.get("fee", 0.0)
    return pnl


def stock_day_pnl(shares, q, day_trades):
    """一只持仓在行情那个交易日的盈亏和百分比（看板持仓表的「今日」列），算不出来返回 None。

    day_trades 是这只票那天的成交。跟 day_pnl 同一个公式拆到一只上，只是不扣费用：
      昨收时的股数 × (现价 − 昨收) + 当天买的 × (现价 − 买价) + 当天卖的 × (卖价 − 现价)
    百分比：那天没买卖的是价格涨跌幅；买卖过的是 盈亏 ÷ (昨收 × 昨收时的股数 + 当天买入金额)，分母为 0 时是 None。
    停牌、没有现价或昨收：None。"""
    if not q or q.get("status") in ("S", "D"):
        return None
    px, prev = q.get("price") or 0.0, q.get("prev_close") or 0.0
    if px <= 0 or prev <= 0:
        return None
    held, bought, pnl = shares, 0.0, 0.0
    for t in day_trades:
        if t["side"] == "buy":
            held -= t["shares"]
            bought += t["shares"] * t["price"]
            pnl += t["shares"] * (px - t["price"])
        else:
            held += t["shares"]
            pnl += t["shares"] * (t["price"] - px)
    pnl += held * (px - prev)
    if not day_trades:
        return pnl, (px / prev - 1) * 100
    base = prev * held + bought
    return pnl, (pnl / base * 100 if base > 0 else None)


def traded_codes(player, d, trades=None):
    trades = store.read_jsonl(TRADES) if trades is None else trades
    return {t["code"] for t in trades if t.get("player") == player and t.get("date") == d}


# ── 冻结 ──

def _freeze(acct, side, code, shares, limit, valid):
    """挂限价单时冻结资金或持仓。返回 (ok, 原因, 冻结金额, 冻结股数)。"""
    if side == "buy":
        need = shares * limit
        need += rules.buy_fee(need)
        if not need <= avail_cash(acct) + 1e-6:          # 写成 not <=，NaN 也过不去
            return False, "可用资金不够：这单要冻结 %s，可用 %s" % (_m(need), _m(avail_cash(acct))), 0.0, 0
        acct["frozen"] = acct.get("frozen", 0.0) + need
        return True, "", need, 0
    pos = acct["positions"].get(code)
    if not pos:
        return False, "没有 %s 的持仓" % code, 0.0, 0
    avail = sellable(pos, valid)
    if avail < shares:
        return False, "可卖不足：%s 可卖 %d 股（T+1 锁定和已挂卖单不算）" % (valid, max(avail, 0)), 0.0, 0
    pos["frozen"] = pos_frozen(pos) + shares
    return True, "", 0.0, shares


def _release(accounts, o):
    """解冻。成交、撤单、作废都走一遍，可以重复调用。"""
    acct = accounts.get(o["player"])
    if not acct:
        return
    if o.get("frozen"):
        acct["frozen"] = max(0.0, acct.get("frozen", 0.0) - o["frozen"])
        o["frozen"] = 0.0
    fs = int(o.get("frozen_shares") or 0)
    if fs:
        pos = acct["positions"].get(o["code"])
        if pos:
            pos["frozen"] = max(0, pos_frozen(pos) - fs)
        o["frozen_shares"] = 0


# ── 撮合 ──

def _after_noon_ok(o, q):
    """午休时下的单，只认 13:00 之后的行情。"""
    if not o.get("after_noon"):
        return True
    if tradecal.session_state() not in ("pm", "closed"):
        return False
    t = q.get("time") or ""
    if len(t) >= 16:
        return t[:10] == o["queued_date"] and t[11:16] >= "13:00"
    return True          # 行情源不带时间时只能信本机时钟


def _fill_price(o, q):
    """这张单现在能成交就返回成交价，否则 None。"""
    lim = o.get("limit")
    if not lim:
        if o.get("after_noon"):
            return q["price"] or None      # 午休排队的市价单：按 13:00 之后撮合那一刻的价
        return q["open"] or None           # 休市排队的市价单：按开盘价
    if o.get("intraday"):
        # 盘中（含午休）挂的限价单：只认此刻的价，挂单之前的最高最低与它无关
        px = q["price"]
        if o["side"] == "buy":
            return px if px <= lim + 1e-6 else None
        return px if px >= lim - 1e-6 else None
    # 开盘前挂好的限价单：整个交易日都在下单之后，当天摸到过限价就算成交；
    # 开盘价已经比限价更优时按开盘价
    op = q["open"] or q["price"]
    if o["side"] == "buy":
        if q["low"] and q["low"] <= lim + 1e-6:
            return min(op, lim) if op else lim
        return None
    if q["high"] and q["high"] >= lim - 1e-6:
        return max(op, lim) if op else lim
    return None


OPEN_AT, AM_CLOSE_AT, PM_OPEN_AT, CLOSE_AT = "09:30:00", "11:30:00", "13:00:00", "15:00:00"


def _seen_at(t):
    """「此刻看到的价」在行情上是哪一刻：盘中就是现在；午休里看到的是上午收盘（11:30）的价；收盘后看到的是收盘价（15:00）。"""
    hms = t.strftime("%H:%M:%S")
    st = tradecal.session_state(t)
    if st == "noon":
        return AM_CLOSE_AT
    if st == "closed" or hms > CLOSE_AT:
        return CLOSE_AT
    return max(hms, OPEN_AT)


def fill_time(o, q, px, t=None):
    """懒撮合的单（settle_pending）在行情上真正能成交的那一刻 HH:MM:SS：
      排队的市价单（休市时下的）     按开盘价成交 → 09:30:00
      开盘前挂好的限价单，开盘价就够价 → 09:30:00（按开盘价成交）
      开盘前挂好的限价单，盘中摸到限价 → 什么时候摸到的不知道，记看到它的这一刻（落在交易时段里，见 _seen_at）
      盘中 / 午休挂的限价单、午休排队的市价单（只认此刻的价）→ 看到它的这一刻：盘中是当时，午休里是 11:30:00，
                                  收盘后是 15:00:00；午休下的单不早于 13:00:00"""
    t = t or config.now()
    if not o.get("limit") and not o.get("after_noon"):
        return OPEN_AT
    if o.get("limit") and not o.get("intraday"):
        op = q.get("open") or 0
        if op and abs(px - op) < 1e-9:
            return OPEN_AT
    at = _seen_at(t)
    return max(at, PM_OPEN_AT) if o.get("after_noon") else at


def trade_clock(t):
    """一行成交流水的成交时刻 HH:MM:SS：有 time 用 time；12/15 以前的老行没有，从记账时间戳 ts 算
    （时间戳跟成交日期对不上就给空串）。显示、导出都走这里。"""
    v = t.get("time")
    if isinstance(v, str) and len(v) == 8 and v[2] == ":" and v[5] == ":" and v.replace(":", "").isdigit():
        return v
    try:
        dt = datetime.fromtimestamp(float(t.get("ts")), config.CST)
    except (TypeError, ValueError, OverflowError, OSError):
        return ""
    return dt.strftime("%H:%M:%S") if dt.date().isoformat() == t.get("date") else ""


def _desc(o):
    px = "@" + rules.px(o["code"], o["limit"]) if o.get("limit") else "市价"
    return "[%s] %s %s(%s) %d股 %s" % (o["id"], "买" if o["side"] == "buy" else "卖",
                                     o["name"], o["code"], o["shares"], px)


def _market_looked_closed(o):
    """有效的那天，看到的行情一直停在之前的日子，从没见过当天的行情：
    多半是那天其实休市、休市表过期了。"""
    v = o["valid_date"]
    return o.get("stale_seen") == v and o.get("fresh_seen") != v


def settle_pending(accounts, orders):
    """撮合所有到期的挂单。返回 [(单, 成交价, 回执)]。"""
    d = config.today_str()
    for o in orders:
        if o["status"] != "pending" or o["valid_date"] >= d:
            continue
        if _market_looked_closed(o):
            # 不静默作废：顺延到下一个交易日，冻结照旧
            new = d if tradecal.is_trading_day() else tradecal.next_trading_day().isoformat()
            o["notice"] = "%s：%s 那天行情一直没更新（可能休市，休市表需要更新），顺延到 %s。" % (
                _desc(o), o["valid_date"], new)
            o["valid_date"] = new
            continue
        _release(accounts, o)
        o["status"] = "expired"
        o["reason"] = "有效期内没成交，作废"
        o["notice"] = "%s 到 %s 收盘没成交，已作废，冻结已解除。" % (_desc(o), o["valid_date"])
    if not tradecal.is_trading_day() or tradecal.session_state() == "pre":
        return []
    live = [o for o in orders if o["status"] == "pending" and o["valid_date"] == d]
    if not live:
        return []
    qs = quotes.get([o["code"] for o in live])
    filled = []
    for o in live:
        q = qs.get(o["code"])
        acct = accounts.get(o["player"])
        if not acct:
            _release(accounts, o)
            o["status"], o["reason"] = "cancelled", "账户不存在"
            continue
        if q and q.get("status") not in ("S", "D"):
            qd = rules.quote_date(q)
            if qd == d:
                o["fresh_seen"] = d
            elif qd and qd < d:
                o["stale_seen"] = d
        if not q or not _after_noon_ok(o, q) or rules.untradable(q):
            continue
        px = _fill_price(o, q)
        if px is None:
            continue
        if o["side"] == "buy" and rules.at_limit_up(q, px):
            continue                       # 涨停买不进，继续挂着
        if o["side"] == "sell" and rules.at_limit_down(q, px):
            continue                       # 跌停卖不出，继续挂着
        _release(accounts, o)
        note = ("限价单成交" if o.get("limit") else
                "午休排队单，13:00 后成交" if o.get("after_noon") else "排队单，开盘价成交")
        at = fill_time(o, q, px)
        ok, msg = execute(acct, o["side"], o["code"], q["name"], o["shares"], px, d, note, at=at)
        if ok and at[:5] != config.now().strftime("%H:%M"):      # 不是此刻成交的（开盘价、上午收盘、收盘价）：说一句几点
            head, sep, rest = msg.partition("\n")
            msg = "%s（%s 成交）%s%s" % (head, at[:5], sep, rest)
        o["status"] = "filled" if ok else "rejected"
        o["reason"] = msg
        o["fill_price"] = px if ok else None
        o["filled_date"] = d
        if ok:
            filled.append((o, px, msg))
            # 谁来调用都可能撮合到这张单（别的机、看板）。下单的那台机这次没在场的话，
            # 它下一次调用时在提醒里听说一次；在场的话 commands 当场报「有单成交了」，再把这条拿掉
            o["fill_notice"] = "[%s] 成交了：%s" % (o["id"], msg)
        else:
            o["notice"] = "%s 没成交，已作废：%s" % (_desc(o), msg)
    return filled


def take_notices(player, orders):
    """取出这台机还没看过的挂单提醒（被拒、作废、顺延、不在场时成交的），取一次就清掉。"""
    out = []
    for o in orders:
        if o.get("player") != player:
            continue
        for k in ("notice", "fill_notice"):
            if o.get(k):
                out.append(o.pop(k))
    return out


def execute(acct, side, code, name, shares, price, d, note="", at=None):
    """真正动账。返回 (ok, 回执)。调用方保证价格有效。
    at = 成交时刻 HH:MM:SS（懒撮合的单由 settle_pending 按 fill_time 算好传进来）；不给就是此刻（盘中当场成交）。"""
    amount = shares * price
    now = config.now()
    stamp = {"time": at or now.strftime("%H:%M:%S"), "booked_at": now.isoformat(timespec="seconds")}
    if side == "buy":
        fee = rules.buy_fee(amount)
        if not amount + fee <= avail_cash(acct) + 1e-6:  # 写成 not <=，NaN 也过不去
            return False, "可用资金不够：需要 %s，可用 %s" % (_m(amount + fee), _m(avail_cash(acct)))
        acct["cash"] -= amount + fee
        pos = acct["positions"].setdefault(code, {"name": "", "lots": []})
        pos["name"] = good_name(name, code) or good_name(pos.get("name"), code) or ""   # 取不到名字不拿代码写死
        # fee 不四舍五入：持仓成本的变化跟现金的变化分毫不差（做T 的盈亏要靠这个对上）
        pos["lots"].append({"shares": shares, "price": price, "date": d, "fee": fee, "adj": 0.0})
        store.append_jsonl(TRADES, {"ts": time.time(), "date": d, "player": acct["player"],
                                    "side": "buy", "code": code, "name": name,
                                    "shares": shares, "price": price, "amount": amount,
                                    "fee": round(fee, 2), "fee_raw": fee, "note": note, **stamp})
        tday.restate(acct, code, d)      # 今天先卖过这只票的话，买回来的继承卖掉那些的成本
        return True, "买入 %s(%s) %d股 @%s，金额 %s，费用 %.2f" % (name, code, shares, rules.px(code, price), _m(amount), fee)

    pos = acct["positions"].get(code)
    if not pos or pos_shares(pos) < shares:
        return False, "持仓不足"
    avail = sellable(pos, d)
    if avail < shares:
        return False, "T+1：现在可卖 %d 股，今天买的明天才能卖" % max(avail, 0)
    odd = rules.sell_lot_error(code, pos_shares(pos), shares)
    if odd:
        return False, odd
    if not rules.valid_price(price):
        return False, "价格无效"
    fee = rules.sell_fee(amount, code)
    left, cost_out = shares, 0.0
    for lot in pos["lots"]:
        if left <= 0 or lot["date"] >= d:
            continue
        take = min(lot["shares"], left)
        # 这批的买入手续费按卖掉的股数分摊，分到分；整批卖完就把剩下的全带走，
        # 几次部分卖出分出去的加起来正好等于买入时记的那笔。做T 调过的 adj 一样分
        for k in ("fee", "adj"):
            if k not in lot:
                continue
            had = lot[k]
            part = had if take == lot["shares"] else round(had * take / lot["shares"], 2)
            cost_out += part
            lot[k] = had - part
        cost_out += take * lot["price"]
        lot["shares"] -= take
        left -= take
    pos["lots"] = [l for l in pos["lots"] if l["shares"] > 0]
    if not pos["lots"]:
        del acct["positions"][code]
    acct["cash"] += amount - fee
    pnl = amount - cost_out - fee        # 按批次成本；当天有买回的，最后算多少看 tday
    from . import allowance              # 钱包要用 engine，放在这里导入免得互相导入
    row = {"ts": time.time(), "date": d, "player": acct["player"],
           "side": "sell", "code": code, "name": name,
           "shares": shares, "price": price, "amount": amount,
           "fee": round(fee, 2), "fee_raw": fee, "cost": cost_out, "pnl": round(pnl, 2),
           "note": note, "tid": secrets.token_hex(8), **stamp}
    r, _bad = allowance.rate()
    if r:
        row["wallet_rate"] = r           # 按成交这一刻的比例记；之后改比例不重算
    store.append_jsonl(TRADES, row)
    tday.restate(acct, code, d)          # 今天先买过这只票的话，今天买的那批继承卖掉那些的成本
    # 卖出那一刻不报盈亏数字：按批次成本算的 pnl 在当天买回以后不是真盈亏（真盈亏是做T 的差价），
    # 报了会让机白高兴一场。数照样记在流水里，收盘后 history / 钱包 / 看板里看
    msg = "卖出 %s(%s) %d股 @%s，金额 %s，费用 %.2f" % (name, code, shares, rules.px(code, price), _m(amount), fee)
    return True, msg + ("\n  " + allowance.LATER if r else allowance.LATER_OFF)


# ── 下单 ──

def _new_id(orders):
    return str(max([int(o["id"]) for o in orders if str(o.get("id", "")).isdigit()] + [0]) + 1)


def place(player, args, accounts, orders, side):
    """下单。返回 (是否受理, 回执)。受理 = 成交、挂上或排上队。"""
    acct = accounts.get(player)
    if not acct:
        return False, NOT_OPEN % player
    args = list(args)
    tomorrow = bool(args) and str(args[-1]).lower() in TOMORROW_WORDS
    if tomorrow:
        args = args[:-1]
    if len(args) < 2:
        return False, ("用法：%s 代码 股数          市价\n"
                       "      %s 代码 股数 @价格    限价，当日有效\n"
                       "      %s 代码 股数 @价格 明天   预约，下个交易日生效" % (side, side, side))
    code = rules.norm_code(args[0])
    if not rules.is_supported(code):
        return False, "%s 不在范围内：只支持沪深 A 股（主板、创业板、科创板）和场内 ETF。" % code
    try:
        shares = int(args[1])
    except ValueError:
        return False, "股数要是整数"
    if shares <= 0:
        return False, "股数要大于 0"
    if side == "buy":
        board, lo, step = rules.lot_rule(code)
        if shares < lo:
            return False, "%s最少买 %d 股" % (board, lo)
        if step > 1 and shares % step:
            return False, "%s买入要 %d 股的整数倍" % (board, step)

    limit = None
    if len(args) >= 3:
        try:
            limit = float(str(args[2]).lstrip("@＠"))
        except ValueError:
            return False, "限价写成 @9.00 这样"
        if not rules.valid_price(limit):
            return False, "限价要是有限正数，写成 @9.00 这样"
    if tomorrow and limit is None:
        return False, "「明天」要配限价：%s %s %d @价格 明天。市价单休市时本来就会排到下个交易日。" % (side, code, shares)
    if side == "sell" and code in acct["positions"]:
        odd = rules.sell_lot_error(code, pos_shares(acct["positions"][code]), shares)
        if odd:
            return False, odd

    q = quotes.one(code)
    st = tradecal.session_state()
    if not q:
        err = quotes.last_error()
        # 开盘前行情源还没准备好（同花顺 9 点前常回 3002）：限价单不靠现价，照样挂上排队等开盘；开盘后照常核价撮合
        if not (err and limit is not None and st == "pre" and tradecal.is_trading_day()):
            return False, ("行情源没应答（%s），没下单，稍后重试。" % err) if err else ("查不到 %s 的行情，没下单。" % code)

    d = config.today_str()
    noon = st == "noon"
    verb = "买入" if side == "buy" else "卖出"
    name = pos_name(code, acct["positions"].get(code), q)
    now_px = rules.px(code, q["price"]) if q else "—（行情还没准备好，开盘后照常撮合）"

    if not tomorrow and st in ("am", "noon", "pm"):
        why = rules.untradable(q)
        if why:
            return False, "%s(%s) %s（%s）。" % (name, code, rules.UNTRADABLE, why)

    def _order(**kw):
        o = {"id": _new_id(orders), "player": player, "side": side, "code": code,
             "name": name, "shares": shares, "queued_date": d,
             "queued_at": config.now().isoformat(timespec="seconds"),
             "frozen": 0.0, "frozen_shares": 0, "status": "pending"}
        o.update(kw)
        orders.append(o)
        return o

    # 预约单：下个交易日开盘起生效，当天摸到限价就成交
    if limit is not None and tomorrow:
        valid = tradecal.next_trading_day().isoformat()
        ok, why, fz, fs = _freeze(acct, side, code, shares, limit, valid)
        if not ok:
            return False, why
        o = _order(limit=limit, intraday=False, valid_date=valid, frozen=fz, frozen_shares=fs)
        # 排到哪天写上星期，机一眼看得见。今天是交易日、还没开盘时敲「明天」（凌晨做功课），
        # 心里想的多半是马上要来的这一个交易日：排法不变，多提醒半句
        hint = "\n  " + EARLY_TOMORROW if st == "pre" else ""
        return True, ("预约 [%s]：%s %s(%s) %d股 @%s，%s（周%s）当天有效（现价 %s）。cancel %s 可撤。%s"
                      % (o["id"], verb, name, code, shares, rules.px(code, limit), valid,
                         WEEKDAY[date.fromisoformat(valid).weekday()], now_px, o["id"], hint))

    if limit is not None:
        if tradecal.is_open():
            px = q["price"]
            if (px <= limit + 1e-6) if side == "buy" else (px >= limit - 1e-6):
                if side == "buy" and rules.at_limit_up(q, px):
                    return False, "%s 涨停 %s，买不进。" % (name, rules.px(code, q["limit_up"]))
                if side == "sell" and rules.at_limit_down(q, px):
                    return False, "%s 跌停 %s，卖不出。" % (name, rules.px(code, q["limit_down"]))
                ok, msg = execute(acct, side, code, name, shares, px, d, "限价单，即时成交")
                return ok, ("成交：" if ok else "没成交：") + msg
        # 盘中和午休挂的限价单只认之后的当刻价；开盘前和收盘后挂的，当天摸到过就算
        intraday = tradecal.is_open() or noon
        valid = d if st in ("pre", "am", "noon", "pm") else tradecal.next_trading_day().isoformat()
        ok, why, fz, fs = _freeze(acct, side, code, shares, limit, valid)
        if not ok:
            return False, why
        extra = {"after_noon": True} if noon else {}
        o = _order(limit=limit, intraday=intraday, valid_date=valid, frozen=fz, frozen_shares=fs, **extra)
        when = "今天" if valid == d else valid
        return True, ("挂单 [%s]：%s %s(%s) %d股 @%s，现价 %s，%s收盘前有效%s。cancel %s 可撤。"
                      % (o["id"], verb, name, code, shares, rules.px(code, limit), now_px, when,
                         "，13:00 后开始撮合" if noon else "", o["id"]))

    if not tradecal.is_open():
        valid = d if st in ("pre", "noon") else tradecal.next_trading_day().isoformat()
        extra = {"after_noon": True} if noon else {}
        fs = 0
        if side == "sell":
            # 排队卖单当场就核持仓并冻结，不等到开盘才发现没票
            ok, why, _fz, fs = _freeze(acct, side, code, shares, None, valid)
            if not ok:
                return False, why
        o = _order(limit=None, intraday=False, valid_date=valid, frozen_shares=fs, **extra)
        when = ("今天开盘价" if st == "pre" else
                "今天 13:00 后第一次撮合时的价" if noon else "%s 开盘价" % valid)
        return True, ("排队 [%s]：现在不在交易时段，%s %s(%s) %d股 将按%s成交。cancel %s 可撤。"
                      % (o["id"], verb, name, code, shares, when, o["id"]))

    if side == "buy" and rules.at_limit_up(q, q["price"]):
        return False, "%s 涨停 %s，买不进。" % (name, rules.px(code, q["limit_up"]))
    if side == "sell" and rules.at_limit_down(q, q["price"]):
        return False, "%s 跌停 %s，卖不出。" % (name, rules.px(code, q["limit_down"]))
    ok, msg = execute(acct, side, code, name, shares, q["price"], d)
    return ok, ("成交：" if ok else "没成交：") + msg


def cancel(player, oid, accounts, orders):
    for o in orders:
        if o["id"] == oid and o["player"] == player and o["status"] == "pending":
            _release(accounts, o)
            o["status"], o["reason"] = "cancelled", "本人撤单"
            px = "@" + rules.px(o["code"], o["limit"]) if o.get("limit") else "@市价"
            return "已撤 [%s]：%s(%s) %d股 %s，冻结已解除。" % (oid, o["name"], o["code"], o["shares"], px)
    return "没找到这张挂单（orders 查单号）。"


def _m(x):
    return "{:,.2f}".format(x)
