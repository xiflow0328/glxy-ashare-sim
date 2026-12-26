# -*- coding: utf-8 -*-
"""看板要的数据和整页：撮合补记（refresh）、取数（gather）、历史成交、页签红点，最后交给 ui 画。
本机看板（board_server.py）和一次性渲染入口（python3 -m ashare_sim.render）都走这里的 page()。

人打开看板跟在命令行里敲一条给人用的命令一样：先把到期的挂单撮合、补记收盘日线、
收盘后结钱包（这些任何一次调用都会做），然后只读。不算机看过早报，挂单提醒也留给机自己看。
另外只写 board_seen.json（人看过哪些页签、日历里看到第几条，只给小红点用）；打开小手机的那一次，把机的纸条和海报记成看过
（phone.opened），打开通知那一次把通知记成看过（notice.opened）。
"""
import re
import sys
from datetime import date, timedelta

from . import (allowance, config, datebook, employer, engine, hall, notice, phone as handset, points, profile, quotes,
               review, rival, sector_ruler, store, tday, track, tradecal, ui, watch)
from .feeds.base import INDEX_SH
from .ui import FLOW_RECENT, HIST_DAYS, HIST_DEFAULT, TABS, _md

PAY_SHOWN = 30            # 钱包里的进账记录给最近几行
LINE_WAIT = 2             # 打开小手机时海报的分时线还在路上：最多等几秒
HIST_PER_PAGE = 20
HIST_Q_MAX = ui.HIST_Q_MAX
SEEN_FILE = "board_seen.json"      # 人在看板上看过什么（只给页签和日历的小红点用，跟机的早报已读无关）
CAL_BACK, CAL_AHEAD = 1, 3         # 日历能翻到哪儿：上个月到后三个月
_YM = re.compile(r"([0-9]{4})-([0-9]{2})")


def refresh():
    """跟命令行里人用的路径一样：撮合到期挂单、补记日线、收盘后结钱包，存盘。不取挂单提醒，不碰早报。"""
    with store.FileLock():
        accounts, orders = engine.load()
        engine.settle_pending(accounts, orders)
        review.housekeeping(accounts)
        engine.save(accounts, orders)
    return accounts, orders


def _day_label(d, today):
    return "今天" if d == today else "%s 那天" % _md(d)


def _clock(t):
    """成交时刻 HH:MM（成交真正能成交的那一刻，见 engine.trade_clock）；算不出来就不写时刻。"""
    return engine.trade_clock(t)[:5]


def _week(player, deposits=(), sectors=()):
    _start, seq = review.period_seq(player, "week")
    if len(seq) < 2:
        return None
    try:
        moves = sector_ruler.week_moves(sectors, seq) if sectors else []
    except Exception:
        moves = []
    base, last = seq[0], seq[-1]
    cur = review.curve(seq, deposits)               # 扣掉积分换来的本金
    pct = review._pct(cur[-1], cur[0])
    vs = review.vs_index(seq, cur)
    lo, hi = base["date"], last["date"]
    from_open = base.get("kind") == "open"
    trades = [t for t in store.read_jsonl(engine.TRADES) if t.get("player") == player
              and (t.get("date", "") >= lo if from_open else t.get("date", "") > lo)
              and t.get("date", "") <= hi]
    wins = tday.tally(tday.units(trades, player))[2]
    return {"pct": pct, "gap": vs[2] if vs else None, "trades": len(trades), "wins": wins,
            "upto": review._point(last), "sectors": moves}


def hist_params(days=None, q=None, pg=None):
    """历史成交的查询参数：不认识的一律回默认（近30天、不搜、第 1 页）。"""
    days = days if days in dict(HIST_DAYS) else HIST_DEFAULT
    q = " ".join((q or "").split())[:HIST_Q_MAX]
    pg = pg or ""
    n = int(pg) if pg.isascii() and pg.isdigit() and len(pg) <= 6 else 0
    return {"days": days, "q": q, "page": n if n >= 1 else 1}


def gather_history(player, params):
    """历史成交：这台机的成交流水按时间倒序，按时间范围和名称/代码筛，分页。只读。"""
    today = config.today()
    lo = None if params["days"] == "all" else (today - timedelta(days=int(params["days"]) - 1)).isoformat()
    key = params["q"].lower()
    picked = []
    for t in store.read_jsonl(engine.TRADES):
        if t.get("player") != player or not t.get("date") or t.get("side") not in ("buy", "sell"):
            continue
        if lo and t["date"] < lo:
            continue
        if key and key not in str(t.get("name") or "").lower() and key not in str(t.get("code") or "").lower():
            continue
        picked.append(t)
    picked.sort(key=lambda t: (t["date"], t.get("ts") or 0), reverse=True)
    names = engine.trade_names(store.read_jsonl(engine.TRADES))
    res = tday.results(picked)
    sells, tees, wins, pnl = tday.tally(tday.units(picked, player))
    pages = max(1, -(-len(picked) // HIST_PER_PAGE))
    pg = min(params["page"], pages)
    rows = []
    here = picked[(pg - 1) * HIST_PER_PAGE:pg * HIST_PER_PAGE]
    later = track.board_cells(player, here)          # 之后第 1/3/5 个交易日的涨跌（成交跟踪），没到的是 None
    for t in here:
        d = t["date"]
        rows.append({"date": d[5:] if d[:4] == today.isoformat()[:4] else d, "code": t.get("code") or "",
                     "t": _clock(t), "side": t["side"], "name": engine.trade_name(t, names),
                     "price": t.get("price") or 0.0, "shares": t.get("shares") or 0,
                     "pnl": _pnl(res, t), "later": later[id(t)]})
    return {"days": params["days"], "q": params["q"], "page": pg, "pages": pages, "rows": rows,
            "n": len(picked), "sells": sells, "tees": tees, "wins": wins, "pnl": pnl}


def _pnl(res, t):
    """表格里盈亏那一格：(上色用的数, 字)；买入或没有数是 None。数和字都是 tday 算的。"""
    r = res.get(id(t))
    word = tday.text(r)
    return None if word is None else (tday.value(r), word)


def gather(player, accounts, orders):
    """一台机看板上要的全部数据。只读。"""
    acct = accounts[player]
    today = config.today_str()
    now = config.now()
    trades = store.read_jsonl(engine.TRADES)
    idx = quotes.indices()
    sh = idx.get(INDEX_SH)
    codes = [c for c, p in acct["positions"].items() if engine.pos_shares(p)]
    eyes = watch.watching(player, acct)             # 自选里没持仓的：持仓页签持仓表下面那一块「在看」
    want = set(codes) | set(eyes)
    for x in {quotes.session_day(sh), quotes.prev_session()}:
        want |= engine.traded_codes(player, x, trades)
    qs = quotes.get(want) if want else {}
    d = quotes.session_day(sh, [qs[c] for c in codes if c in qs])
    total, mv = engine.net_worth(acct, qs)
    ret = engine.total_return(acct, total)
    gap = None
    if sh and acct.get("index_base"):
        gap = ret - (sh["price"] / acct["index_base"] - 1) * 100

    holdings = []
    on_d = [t for t in trades if t.get("player") == player and t.get("date") == d and t.get("side") in ("buy", "sell")]
    for c in sorted(codes):
        p = acct["positions"][c]
        n = engine.pos_shares(p)
        q = qs.get(c)
        avg = engine.pos_cost(p) / n if n else None
        vs = (q["price"] / avg - 1) * 100 if q and n else None
        holdings.append({"name": (q or {}).get("name") or p.get("name") or c, "code": c, "shares": n, "vs_cost": vs,
                         "avg": avg, "price": q["price"] if q else None,
                         "value": q["price"] * n if q else None,
                         "gain": (q["price"] - avg) * n if q and n else None,
                         # 今日：(盈亏, 百分比或 None)，算不出来是 None；跟总资产卡的「当日盈亏」同一个交易日 d
                         "today": engine.stock_day_pnl(n, q, [t for t in on_d if t["code"] == c])})

    fills, pend = [], []                            # 今天的成交、还挂着的委托（表格用，按时间排）
    mine = [t for t in trades if t.get("player") == player and t.get("date") == today]
    res = tday.results(mine)
    names = engine.trade_names(trades, acct)
    for t in mine:
        fills.append({"t": _clock(t), "name": engine.trade_name(t, names), "code": t["code"],
                      "side": t["side"], "price": t["price"], "shares": t["shares"],
                      "pnl": _pnl(res, t), "k": t.get("ts") or 0})
    fills.sort(key=lambda x: x["k"])
    for o in orders:
        if o.get("player") == player and o.get("status") == "pending":
            q = o.get("queued_at") or ""
            pend.append({"t": q[11:16] if q[:10] == today else _md(q[:10]), "name": o.get("name") or o["code"],
                         "code": o["code"],
                         "side": o["side"], "limit": o.get("limit"), "shares": o["shares"],
                         "state": "已报" if o["valid_date"] == today else "预约 %s" % _md(o["valid_date"]), "k": q})
    pend.sort(key=lambda x: x["k"])

    deps = engine.deposits(acct)
    rows = review.player_rows(player)
    cur = review.curve(rows, deps)                  # 扣掉积分换来的本金后的走势（没存过款就是总资产）
    closes = [i for i, r in enumerate(rows) if r.get("kind") == "close"]
    target = review.closed_session()                # 收盘后/开盘前：最近收过盘的那天；盘中 None
    high = False
    if closes and target and rows[closes[-1]]["date"] == target:
        prev = [v for i, v in enumerate(cur) if i != closes[-1]]
        high = not prev or cur[closes[-1]] > max(prev) + 1e-9

    # 走势图：盘中（还没收盘的今天）或者刚开户只有一个起点时，把「现在」接在最后，第一天就有一截线
    chart_rows = list(rows)
    if rows and (target is None or len(rows) < 2):
        chart_rows.append({"date": today, "kind": "live", "total": total, "index": sh["price"] if sh else None,
                           "dep": engine.deposited(acct)})
    chart_rows = [dict(r, total=v) for r, v in zip(chart_rows, review.curve(chart_rows, deps))]

    r, bad = allowance.rate()
    # 比例为 0 也给：关着的时候也在钱包里打开。余额关着也照算，开关一下不让红点乱亮
    pocket = {"rate": r, "bad": bad, "balance": allowance.balance(player),
              "pays": allowance.pay_flows(player, PAY_SHOWN) if r else []}
    score = None
    if points.enabled():
        pb, week_wins, recent = points.info(player)
        pb = pb or {"balance": 0, "streak": 0}
        score = {"balance": pb["balance"], "earned": pb.get("earned", 0), "spent": pb.get("spent", 0),
                 "streak": pb.get("streak", 0), "to_bonus": points.to_bonus(pb),
                 "week": week_wins, "flows": recent, "total": len(points.all_flows(player)),
                 "waiting": points.waiting(player, acct),      # 今天的收盘价还没到：页签上明说一句
                 "pending": points.pending(player, acct),      # 在等今晚八点，或者在等哪天的上证点位
                 "skipped": points.skipped_line(pb)}           # 哪天的点位一直没取到、没算
    pf = profile.get(acct)

    return {
        "player": player, "players": list(accounts), "now": now, "today": today,
        "session": tradecal.session_state(), "trading_day": tradecal.is_trading_day(),
        "total": total, "ret": ret, "gap": gap, "mv": mv, "avail": engine.avail_cash(acct),
        "all_pnl": round(total - engine.principal(acct), 2),       # 累计盈亏：总资产减本金（积分换来的本金不算赚的）
        "day": _day_label(d, today), "day_pnl": (review.day_change(acct, qs, total, d, trades) or (None,))[0],
        "sh_pct": sh["change_pct"] if sh else None,
        "rows": chart_rows, "high": high, "high_day": None if not target else _day_label(target, today),
        "holdings": holdings, "fills": fills, "pend": pend, "pocket": pocket,
        "phone": handset.view(player),
        "notice": notice.view(player),              # 小手机的「通知」：系统自己说的话（推大厅开关、换头像、新版本）
        "week": _week(player, deps, pf.get("sectors") or ()),
        "points": score, "deposited": engine.deposited(acct),
        "watch": [{"code": c, "name": (qs.get(c) or {}).get("name") or c,
                   "price": qs[c]["price"] if c in qs else None,
                   "pct": qs[c]["change_pct"] if c in qs else None} for c in eyes],   # 没有就是 []，那一块不出现
        "cal": gather_cal(player),                  # 日历（日历条目＋约单）：关着是 None，右上角就没有日历图标
        "acct": acct, "name": profile.display_name(acct, player), "age": profile.age_text(acct),
        "avatar": profile.avatar(acct, player),
        "hall": hall.board_view(player),            # 推到大厅：配了大厅地址才在档案页签里出一行，只读
        "rival": rival.board(player, chart_rows),   # 今天谁赢：家里人没记过数就是 None，总资产卡跟原来一样
        "employer": employer.peek(acct),            # 东家的股价：只读缓存、不等（过期了后台去取），没有就是 None
    }


def _add_months(y, m, k):
    n = y * 12 + m - 1 + k
    return n // 12, n % 12 + 1


def gather_cal(player, today=None):
    """看板日历要的：能翻的几个月、这几个月里有事的（datebook.items）、哪几天休市（周末和节假日，引擎的交易日历）。
    日历和约单都关着是 None。只读。"""
    if not datebook.shown():
        return None
    today = today or config.today()
    months = [_add_months(today.year, today.month, k) for k in range(-CAL_BACK, CAL_AHEAD + 1)]
    lo = date(*months[0], 1)
    hi = date(*_add_months(*months[-1], 1), 1) - timedelta(days=1)
    off, d = set(), lo
    while d <= hi:
        if not tradecal.is_trading_day(d):
            off.add(d.isoformat())
        d += timedelta(days=1)
    return {"months": months, "items": datebook.items(player, lo.isoformat(), hi.isoformat()), "off": off,
            "today": today.isoformat(), "month": (today.year, today.month), "day": None, "open": False, "new": False}


def cal_pick(c, cal, day):
    """地址里的 cal=1 / cal=2026-12（看哪个月）和 day=2026-12-24（点了哪天）→ 写进 c。翻不到的月当这个月；
    那天不在这个月、那天没事的不算点了。"""
    m = _YM.fullmatch(cal or "")
    ym = (int(m.group(1)), int(m.group(2))) if m else None
    if ym in c["months"]:
        c["month"] = ym
    if day and day[:7] == "%04d-%02d" % c["month"] and any(x["date"] == day for x in c["items"]):
        c["day"] = day
    c["open"] = True


def mark_cal(vm, opened, save=True):
    """日历图标的小红点：机新写的日历条目或约单（编号比上次打开日历时看到的大），人还没看过就亮。打开就算看过；
    第一次（board_seen.json 里还没有这一项）不亮，全记成看过。记在 board_seen.json 里这台机的 "cal"：[日历条目, 约单]。
    save=False：只算亮不亮，什么都不写（phone.json 用）。"""
    c = vm.get("cal")
    if not c:
        return
    now = list(datebook.last_ids(vm["player"]))
    with store.FileLock():
        seen = store.load_json(SEEN_FILE, {})
        mine = seen.setdefault(vm["player"], {})
        had = mine.get("cal")
        if not (isinstance(had, list) and len(had) == 2):
            had = None
        c["new"] = bool(had) and not opened and any(a > b for a, b in zip(now, had))
        want = now if opened or had is None else had          # 编号只往上涨：撤掉的不用往回记
        if want != had and save:
            mine["cal"] = want
            store.save_json(SEEN_FILE, seen)


def _flow_recent(player):
    """积分流水明细：最近 30 条，新的在前。只读。"""
    return list(reversed(points.all_flows(player)[-FLOW_RECENT:]))


def _sigs(vm):
    """每个页签此刻的「指纹」：变了 = 有动向。"""
    return {
        "holdings": "|".join("%s:%d" % (h["name"], h["shares"]) for h in vm["holdings"]),
        "orders": "|".join(["f%s" % f["k"] for f in vm["fills"]] + ["o%s" % o["k"] for o in vm["pend"]]),
        "pocket": "%.2f" % vm["pocket"].get("balance", 0.0),          # 只在钱包余额变了时亮
        "points": "%(balance)d:%(earned)d:%(spent)d" % vm["points"] if vm.get("points") else "",
    }


def mark_seen(vm, tab):
    """算哪些页签该亮红点，并把正在看的这一页记成看过。第一次打开不亮（全记成看过）。"""
    sigs = _sigs(vm)
    with store.FileLock():
        seen = store.load_json(SEEN_FILE, {})
        mine = seen.get(vm["player"])
        if mine is None or not set(sigs) & set(mine):     # 只有日历那一项（mark_cal 先记的）也算第一次
            mine = dict(mine or {}, **sigs)
        dots = {k for k, v in sigs.items() if k != tab and v != mine.get(k)}
        mine[tab] = sigs.get(tab)
        seen[vm["player"]] = mine
        store.save_json(SEEN_FILE, seen)
    return dots


def phone_part(player, csrf="", tab=None, view=None, days=None, q=None, page=None, base="/", seen=False, have=None):
    """(HTTP 状态码, 字典)：开着的小手机那一段，给页面上的脚本用（board.js）。v 是现在的指纹；跟 have 一样就只回一个 same；
    不一样的给 html（ui.phone_panel 画好、转义好的整台手机、停在信息，跟整页里那一段是同一个函数；页面上的脚本只取
    时间线那一块，只有信息一个应用的桌整台拿去）和 new（信息里有没有没看过的）。
    只读几个小文件：不撮合、不取行情、不画整页，所以新海报要等别的调用来结算了才有。seen=True 才把这些记成看过。"""
    ln = ui.Links(base)
    if have and not seen and have == handset.stamp():
        return 200, {"v": have, "same": True}
    acct = store.load_ledger(engine.ACCOUNTS, {}).get(player)
    if acct is None:
        return 404, {"why": "这张桌上没有这台机。"}
    if seen:
        handset.opened(player, handset.view(player))
    stamp = handset.stamp()                         # 先记指纹再读：读的时候又写进来的，下一次问就看得到
    vm = {"player": player, "today": config.today_str(), "phone": handset.view(player), "notice": notice.view(player),
          "name": profile.display_name(acct, player), "avatar": profile.avatar(acct, player), "cal": gather_cal(player)}
    mark_cal(vm, False, save=False)                 # 整台手机跟整页里开着信息的那台一个字不差（主屏的红点、日历都在）
    if view == "profile":
        tab = "profile"
    if tab not in dict(TABS) or (tab == "points" and not points.enabled()):
        tab = "holdings"
    hist = hist_params(days, q, page) if tab == "orders" and view == "history" else None
    flow = tab == "points" and view == "flow"
    return 200, {"v": stamp, "new": vm["phone"]["new"],
                 "html": ui.phone_panel(vm, csrf, ln.here(player, tab, hist, flow), ln, ui.phone_fields(tab, hist, flow))}


CORRUPT_PUBLIC = "数据文件读不出来，程序停下了，什么都没改。请管理员看一下。"   # 跟 commands.CORRUPT_PUBLIC 一句话


def page(player=None, csrf="", tab=None, view=None, days=None, q=None, page=None,
         base="/", local_only_badge=True, error_detail=True, hall_link=None, hall_post=False, phone=None, seen=True,
         cal=None, day=None):
    """(HTTP 状态码, 整页 HTML)。view="history" 且在交易页签时画历史成交，days/q/page 是它的筛选；
    view="profile" 画档案页（不看 tab）。phone="1"：小手机开着、进的是信息，叠在这一页上面，打开就算看过纸条
    （view="notes" 是以前「以前的纸条」的老地址，现在等于持仓页上开着手机）。seen=False：手机照样开着，但不算看过
    （这次请求是别的网站发起的，比如人家页面里的一张图：不是家里人在看）。
    phone="home"：小手机开着、停在主屏（一格一格的应用），什么都不算看过。
    phone="notice"：小手机开着、进的是通知；打开就算看过通知（seen=False 照样开着，不算看过）。
    cal="1" / "2026-12"：小手机开着、进的是日历（看哪个月），day="2026-12-24" 是点了哪天；打开就算看过日历
    （seen=False 照样开着，不算看过）。phone=1 也在的话进信息。
    csrf / base / local_only_badge 见 ui.render；默认值就是本机看板现在的样子。
    hall_link：页头「账户 ｜ 大厅」开关里「大厅」指到哪。None = 看设置，配了大厅地址就指到那个大厅的正门（hall.front）、没配就
    没有开关；给了地址（站内路径或 https）就用它，不看设置（托管方用，比如同站的 "/hall/"）；"" = 不要开关。
    hall_post=True（对外看板用）：这台机配了上榜钥匙的，「大厅」那格提交回看板（ui.render 的 hall_post）；没配的照旧是链接。
    error_detail=False：数据文件坏了时页面上只说一句「读不出来」，不把服务器上的路径写进页面，详情写标准错误。"""
    pg = page
    ln = ui.Links(base)                             # base、hall_link 不对的话在动数据之前就报错
    link = hall.front() if hall_link is None else ui.norm_hall_link(hall_link)
    plain = lambda text: ui.plain("看板", text, local_only_badge, ln.base, link)      # noqa: E731
    try:
        accounts, orders = refresh()
    except store.CorruptFile as ex:
        if not error_detail or config.hide_paths():
            print(str(ex), file=sys.stderr)
            return 500, plain(CORRUPT_PUBLIC)
        return 500, plain(str(ex))
    if not accounts:
        return 200, plain("还没有机开户。等机在 MCP 里敲 open，这里就有东西了。")
    if player is None:
        player = next(iter(accounts))
    if player not in accounts:
        return 404, plain("这张桌上没有这台机。")
    msg = phone == "1" or view == "notes"
    if msg or phone == "home":
        handset.wait(LINE_WAIT)
    vm = gather(player, accounts, orders)
    app = ("msg" if msg else "cal" if cal and vm["cal"] else "notice" if phone == "notice"
           else "home" if phone == "home" else None)
    vm["phone"]["app"] = app
    if app == "msg" and seen:
        handset.opened(player, vm["phone"])
        vm["phone"]["new"] = False
    elif app == "notice" and seen:
        notice.opened(player, vm["notice"])
        vm["notice"]["new"] = False
    elif app == "cal":
        cal_pick(vm["cal"], cal, day)
    mark_cal(vm, vm["cal"] is not None and vm["cal"]["open"] and seen)
    door = hall_post and bool(link and hall.key_for(player)[0])
    if view == "profile":                           # 老地址：档案现在是一个页签
        tab, view = "profile", ""
    keys = [k for k, _ in TABS]
    if tab not in keys or (tab == "points" and not vm.get("points")):
        tab = "holdings"
    hist = gather_history(player, hist_params(days, q, pg)) if tab == "orders" and view == "history" else None
    flow = _flow_recent(player) if tab == "points" and view == "flow" else None   # 不翻页，page 不看
    return 200, ui.render(vm, csrf, tab, mark_seen(vm, tab), hist, flow, base=ln.base,
                          local_only_badge=local_only_badge, hall_link=link, hall_post=door)
