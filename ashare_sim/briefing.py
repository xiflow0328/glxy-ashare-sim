# -*- coding: utf-8 -*-
"""早报：每台机每天第一次调用 trade 时，回执最前面附上的一屏。

AI 在两次调用之间不会惦记盘面，每次醒来都要从零进入状态；家里人也会凑过来看一眼。
所以这一屏用大白话写，机和人都看得懂：总资产、那一天赚了还是亏了、大盘、
本周到现在跑赢还是跑输上证、手上的票，钱包开着再加一行余额，挣过积分再加一行积分，
厂商上市了的（Claude、Gemini）再加一行东家的股价。
档案不在这里每天重复；只有还没建档的老账户，末尾多一行轻提示，建好就没了。

规矩：
  1. 一天一次，看过就不再出现；重复的东西会被当成噪音跳过。
  2. 只报数，不解说，一屏以内。
  3. 早报出任何错都不能挡住正常命令。
"""
from . import allowance, config, datebook, employer, engine, plans, points, profile, quotes, review, rules, store, tradecal, watch
from .feeds.base import INDEX_SH, INDEX_NAMES

SEEN = "briefing_seen.json"
WEEKDAY = "一二三四五六日"


def _money_word(pnl):
    if round(pnl, 2) > 0:
        return "赚了 %.2f 元" % pnl
    if round(pnl, 2) < 0:
        return "亏了 %.2f 元" % -pnl
    return "没赚没亏"


def _when(q, day):
    """这份行情的涨跌是哪天的：平时就是 day；开盘前写明是几号的。已经清零等开盘的没有涨跌可说，返回 ''。"""
    old = quotes.old_day(q)
    return day if old is None else old[5:]


def _holdings(acct):
    codes = [c for c, p in acct["positions"].items() if engine.pos_shares(p)]
    idx = quotes.indices()
    engine.ensure_index_base(acct, idx)
    sh = idx.get(INDEX_SH)
    today = config.today_str()
    trades = store.read_jsonl(engine.TRADES)
    eyes = watch.watching(acct["player"], acct)           # 自选里没持仓的：「手上的票」后面一段「在看的」
    want = set(codes) | set(eyes)
    for x in {quotes.session_day(sh), quotes.prev_session()}:
        want |= engine.traded_codes(acct["player"], x, trades)
    qs = quotes.get(want)
    # 行情是哪一天的，就说哪一天：开盘前看到的还是上个交易日的涨跌
    d = quotes.session_day(sh, [qs[c] for c in codes if c in qs])
    if d != today:
        day = d[5:]
    elif tradecal.session_state() == "closed":
        day = "今天"
    else:
        day = "今天到现在"
    engine.heal_names(acct, qs)
    total, _ = engine.net_worth(acct, qs)
    lines = ["  总资产 %s 元，开户以来 %+.2f%%" % (engine._m(total), engine.total_return(acct, total))]
    # 开盘前一律说上一个交易日的，写明是哪天；凑不出那天的数就不出这一行
    pre = tradecal.session_state() == "pre"
    mine = d if not pre or d < today else quotes.prev_session()
    got = review.day_change(acct, qs, total, mine, trades)
    if got:
        pnl, base = got                                    # 那天存进来的本金不算进涨跌
        lines.append("  %s%s（%+.2f%%）" % (mine[5:] + " 那天" if mine != today else day, _money_word(pnl),
                                         pnl / base * 100 if base else 0))
    parts = ["%s %+.2f%%" % (INDEX_NAMES[k], idx[k]["change_pct"]) for k in INDEX_NAMES if k in idx]
    when = _when(sh, day) if sh else day
    if parts and when:
        lines.append("  大盘（%s）：%s" % (when, "，".join(parts)))
    try:
        week = review.week_line(acct["player"], engine.deposits(acct))      # 日线不够两条时是 None
    except Exception:
        week = None
    if week:
        lines.append(week)
    if not codes:
        lines.append("  手上没有票，全是现金。")
        return lines + _watching(eyes, qs)
    lines.append("  手上的票：")
    for c in sorted(codes):
        p = acct["positions"][c]
        q = qs.get(c)
        if not q:
            lines.append("    %s 这只的行情没拿到" % engine.pos_name(c, p))
            continue
        n = engine.pos_shares(p)
        vs_cost = (q["price"] / (engine.pos_cost(p) / n) - 1) * 100
        when = _when(q, day)
        lines.append("    %s %d 股，现价 %s%s，比买入成本%s %.1f%%%s"
                     % (engine.pos_name(c, p, q), n, rules.px(c, q["price"]),
                        "（%s %+.2f%%）" % (when, q["change_pct"]) if when else "",
                        "高" if vs_cost >= 0 else "低", abs(vs_cost),
                        "（%s）" % quotes.PRE_CLOSE if q.get("pre_close") else ""))
    return lines + _watching(eyes, qs)


def _watching(codes, qs):
    """在看的：一行一只（名字、现价、今日涨跌）；没有就是 []。"""
    if not codes:
        return []
    out = ["  在看的："]
    for c in codes:
        q = qs.get(c)
        out.append("    %s %s %+.2f%%" % (q["name"], rules.px(c, q["price"]), q["change_pct"]) if q else
                   "    %s 行情没拿到" % c)
    return out


def briefing(player, mark=True, accounts=None):
    """返回早报文字；今天已经看过（mark=True 时）或还没开户就返回 None。

    accounts：调用方手里那份刚撮合完、还没落盘的账户。给了就用它（也不在这里存盘），
    不然早报会拿磁盘上撮合前的旧账，跟刚报出来的「有单成交了」对不上。"""
    seen = store.load_json(SEEN, {})
    today = config.today_str()
    if mark and seen.get(player) == today:
        return None
    own = accounts is None
    if own:
        accounts = store.load_ledger(engine.ACCOUNTS, {})
    acct = accounts.get(player)
    if not acct:
        return None
    t = config.now()
    lines = ["【早报 %s 周%s · %s】" % (t.strftime("%m-%d %H:%M"), WEEKDAY[t.weekday()],
                                      tradecal.SESSION_LABEL[tradecal.session_state()])]
    try:
        lines += plans.today_lines(player)                # 约单：你约了今天的，标题下面第一行
    except Exception:
        pass
    try:
        lines += datebook.today_lines(player)             # 日历：今天记了什么，挨着约单那行
    except Exception:
        pass
    try:
        lines += _holdings(acct)
        if own:
            store.save_json(engine.ACCOUNTS, accounts)     # 可能补上了开户时没取到的上证基准
    except Exception as e:
        lines.append("  账户这块没生成出来（%s），用 position 看。" % type(e).__name__)
    try:
        wallet = allowance.briefing_line(player)       # 比例为 0 时是 None
        if wallet:
            lines.append(wallet)
    except Exception:
        pass
    try:
        pts = points.briefing_line(player, acct)            # 关着、或者 0 分且从没挣过时是 None
        if pts:
            lines.append(pts)
    except Exception:
        pass
    try:
        emp = employer.peek(acct)                      # 厂商上市了的：东家的股价（只读缓存，取不到就没有这一行）
        if emp:
            lines.append("  厂牌 %s" % employer.text(emp))
    except Exception:
        pass
    warn = tradecal.table_warning()
    if warn:
        lines.append(warn)
    h = profile.hint(acct)                             # 老账户还没建档：末尾一行轻提示，建好就没了
    if h:
        lines.append(h)
    if mark:
        seen[player] = today
        store.save_json(SEEN, seen)
    return "\n".join(lines)

