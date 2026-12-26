# -*- coding: utf-8 -*-
"""复盘：每个交易日收盘后给每个账户记一行日线，按本周、本月、本年、全部回看。

日线（数据目录里的 equity.jsonl，只追加）：
  {"date", "player", "kind", "total", "index", "ts"}
  kind = "open"   开户那一刻记的起点：总资产 = 本金，index = 开户那一刻的上证点位
         "close"  某个交易日收盘后的总资产和上证收盘点位；每台机每天只记一次
  index 取不到就先记 null，事后拿上证日 K 补（index_fill）：补上的另写一行 kind = "index"，player_rows 读的时候并回去。
         还没补上的，复盘比上证时跳过。
  dep    这一行的总资产里含多少存进来的钱（积分换来的本金）。没存过款的账户不写这一项。

什么时候记：不需要后台进程。交易日 15:00（含 15:00 整）之后、到下一个交易日开盘前，第一次有人调用
trade（哪条命令都算）时，给还没记的账户补上那个交易日的收盘。盘中不记（价格还在动）。
这段时间一个人都没来，那天就空着，涨跌算进下一条日线里，不会丢也不会重复。

价格怎么取：行情时间就是那一天（或更早，比如停牌）的，用现价；行情时间已经是之后的日子
（比如次日 9:15 集合竞价已经开始），用昨收，昨收就是那天的收盘。

复盘的口径（回执里也写一句）：
  起点 = 区间开始前的最后一条日线（上一个周期的收盘）；区间前没有日线（这期间才开户），
        就用区间里的第一条（通常是开户起点）。
  终点 = 区间里的最后一条日线。今天盘中的变化要等今天收盘后记了日线才算进来。
  收益率 = 终点总资产 / 起点总资产 − 1。
  上证同期 = 起止之间有点位的第一条和最后一条日线的点位变化；跑赢多少按同样两天的总资产比。
  成交笔数、卖出赚钱笔数 = 起点之后到终点那天的成交（起点是开户的话，开户当天的也算）。
  最大回撤 = 起点到终点这串日线里，从前面的最高点往后跌得最深的那一段。

存款（积分换来的本金）不算收益：一段日线里有存款时，不直接拿两头的总资产比，而是一段一段乘起来：
  存款前那一刻的总资产 ÷ 上一条日线，再乘 下一条日线 ÷ (存款前那一刻 + 存款)。
这样存款那一刻收益率、跑赢上证、走势图、最大回撤都不跳（见 curve）。没有存款的那段跟原来算法一样。
"""
import math
import sys
import time
import traceback
from datetime import date, timedelta

from . import config, engine, quotes, rules, store, tday, tradecal
from .feeds.base import INDEX_SH
from .rules import quote_date

EQUITY = "equity.jsonl"
PERIODS = {
    "week": "week", "本周": "week", "周": "week",
    "month": "month", "本月": "month", "月": "month",
    "year": "year", "本年": "year", "今年": "year", "年": "year",
    "all": "all", "全部": "all",
}
LABEL = {"week": "本周", "month": "本月", "year": "本年", "all": "全部"}
USAGE = "用法：review [week|month|year|all]，或者 复盘 本周/本月/本年/全部（不写就是本周）。"


# ── 记日线 ──

def closed_session(t=None):
    """现在可以给哪个交易日记收盘：收盘后到下一个交易日开盘前返回那一天，盘中返回 None。"""
    t = t or config.now()
    d = t.date()
    if not tradecal.is_trading_day(d):
        return tradecal.last_session_date(d).isoformat()
    st = tradecal.session_state(t)
    if st == "closed" or tradecal.past_close(t):     # 15:00 整就算：收盘价到没到由 _index_close 看行情时间
        return d.isoformat()
    if st == "pre":
        return tradecal.last_session_date(d - timedelta(days=1)).isoformat()
    return None


def close_price(q, d):
    """d 那天的收盘价：行情已经是之后的日子就用昨收，否则用现价。
    日期是今天、可今天还没有新价的（见 quotes.session_day 上面那段），现价就是最近那个收盘。"""
    qd = quote_date(q)
    if qd == config.today_str() and quotes.before_auction():
        qd = d
    px = q.get("prev_close") if qd and qd > d else q.get("price")
    return px if rules.valid_price(px) else None


def start_row(acct):
    """开户时记的起点。"""
    store.append_jsonl(EQUITY, {"date": acct["created"], "player": acct["player"], "kind": "open",
                                "total": round(engine.start_cash(acct), 2),
                                "index": acct.get("index_base") or None,
                                "at": config.now().isoformat(timespec="seconds"), "ts": time.time()})


def _index_close(d):
    """上证在 d 的收盘点位。返回 (点位或 None, 要不要再等等)。"""
    sh = quotes.indices().get(INDEX_SH)
    if not sh:
        return None, quotes.held()  # 看板这几秒里没去问行情（quotes.board）：下次再记；真问了没有才记空
    qd = quote_date(sh)
    if qd and qd < d:
        return None, False          # 行情还停在更早的日子：那天多半没开市，点位记空
    if qd == d and len((sh.get("time") or "")) >= 16 and sh["time"][11:16] < "15:00":
        return None, True           # 还不是收盘那一刻的数据，下次再记
    return close_price(sh, d), False


def record_closes(accounts):
    """给还没记的账户补上最近一个已收盘交易日的日线。没开户的、盘中，什么都不做。"""
    rows = store.read_jsonl(EQUITY)
    started = {r.get("player") for r in rows}
    for name, a in accounts.items():
        if name not in started:     # 这个功能加进来之前开的户：按账户里的本金和开户点位补一个起点
            store.append_jsonl(EQUITY, {"date": a["created"], "player": name, "kind": "open",
                                        "total": round(engine.start_cash(a), 2),
                                        "index": a.get("index_base") or None, "ts": time.time()})
    d = closed_session()
    if d is None:
        return
    done = {r.get("player") for r in rows if r.get("kind") == "close" and r.get("date") == d}
    opened_at = {r.get("player"): r.get("at") or "" for r in rows if r.get("kind") == "open"}
    todo = []
    for name, a in accounts.items():
        if name in done or a["created"] > d:
            continue
        if a["created"] == d and opened_at.get(name, "")[11:16] > "15:00":
            continue                # 收盘后才开的户，那天的收盘不算它的
        todo.append(a)
    if not todo:
        return
    idx, wait = _index_close(d)
    if wait:
        return
    codes = set()
    for a in todo:
        codes |= {c for c, p in a["positions"].items() if engine.pos_shares(p)}
    qs = quotes.get(codes) if codes else {}
    err = quotes.last_error() if codes else ""
    for a in todo:
        engine.heal_names(a, qs)
    for a in todo:
        held = [c for c, p in a["positions"].items() if engine.pos_shares(p)]
        if held and err:
            continue                # 行情没拿到，总资产算不准，下次调用再记
        total = a["cash"]
        for c in held:
            p = a["positions"][c]
            n = engine.pos_shares(p)
            px = close_price(qs[c], d) if c in qs else None
            total += n * (px if px else engine.pos_paid(p) / n)     # 查不到的票按买入均价计（不含手续费）
        row = {"date": d, "player": a["player"], "kind": "close",
               "total": round(total, 2), "index": idx, "ts": time.time(),
               "held": len(held)}                   # 收盘时手上有几只票（积分要用：空仓那天不算）
        if engine.deposits(a):
            row["dep"] = engine.deposited(a)        # 这条总资产里含多少存进来的钱
        store.append_jsonl(EQUITY, row)


def close_pending(player, acct=None, t=None):
    """交易日 15:00 以后、这台机今天的收盘日线还没记上（多半是行情时间还停在 15:00 之前，收盘价还没到）：True。
    积分那一行据此说「今天的收盘价还没到」，免得让人以为今天没赢。收盘后才开的户、今天以后才开的户不算。"""
    t = t or config.now()
    d = t.date()
    if not tradecal.is_trading_day(d) or not tradecal.past_close(t):
        return False
    ds = d.isoformat()
    if acct and (acct.get("created") or "") > ds:
        return False
    rows = store.read_jsonl(EQUITY)
    for r in rows:
        if r.get("player") != player:
            continue
        if r.get("kind") == "close" and r.get("date") == ds:
            return False
        if r.get("kind") == "open" and r.get("date") == ds and (r.get("at") or "")[11:16] > "15:00":
            return False
    return True


def housekeeping(accounts, push=True):
    """每次调用 trade 在撮合之后先走一遍：补记收盘日线，补上空着的上证点位（index_fill.fill），收盘后结钱包（allowance.sync），出海报（phone.record_posters），
    结算积分，记看好板块的尺子收盘价，对约单，最后补记成交跟踪（track.settle：之后第 1/3/5 个交易日的收盘）。
    出错只写 stderr，不挡正常命令；下次调用会再试。返回没做成的那几步的名字（都做成了是空列表）。
    最后看一眼推大厅（hall.auto）：开着的，盘中有新成交、或者收过盘还没推的，备好导出交给后台线程去推；
    它自己吞掉一切错，不算进没做成的。push=False 不看这一眼：机调用命令时，命令做完（它自己下的单也成交了）再看。"""
    from . import allowance, hall, index_fill, phone, plans, points   # 它们要用这里的日线，放在函数里导入免得互相导入
    from . import sector_ruler, track
    failed = []
    for step in (record_closes, index_fill.fill, allowance.sync, phone.record_posters, points.settle,
                 sector_ruler.record, plans.check, track.settle):
        try:
            step(accounts)
        except Exception:
            traceback.print_exc(file=sys.stderr)
            failed.append(step.__name__)
    if push:
        hall.auto(accounts)
    return failed


# ── 读日线 ──

def has_index(r):
    """这条日线有没有上证点位。"""
    v = r.get("index")
    return isinstance(v, (int, float)) and math.isfinite(v) and v > 0


def rows_by_player(accounts):
    rows = store.read_jsonl(EQUITY)
    return {name: player_rows(name, rows) for name in accounts}


def player_rows(player, rows=None):
    """这台机的日线，按日期排好；同一天开户起点排在收盘前面。事后补的上证点位并进去，那几条带 late = True。"""
    rows = store.read_jsonl(EQUITY) if rows is None else rows
    mine = [r for r in rows if r.get("player") == player and r.get("date")
            and isinstance(r.get("total"), (int, float))]
    late = {(r.get("date"), r.get("of")): r["index"] for r in rows
            if r.get("kind") == "index" and r.get("player") == player and has_index(r)}
    if late:
        mine = [dict(r, index=late[(r["date"], r.get("kind"))], late=True)
                if not has_index(r) and (r["date"], r.get("kind")) in late else r for r in mine]
    return sorted(mine, key=lambda r: (r["date"], 0 if r.get("kind") == "open" else 1, r.get("ts", 0)))


def day_change(acct, qs, total, d, trades=None):
    """d 那个交易日的 (盈亏, 分母)，算不出来是 None。

    开盘前看上一个交易日的：先用记下的收盘日线（那天的收盘减前一天的收盘，扣掉存款）；没记全才拿行情算，
    而且手上每一只的行情都得是 d 那天的，不然不算——宁可不说，不拿别的日子的涨跌顶。别的时候照行情算（engine.day_pnl）。"""
    if tradecal.is_trading_day() and tradecal.session_state() == "pre" and d < config.today_str():
        rows = player_rows(acct["player"])
        i = next((i for i, r in enumerate(rows) if r.get("kind") == "close" and r["date"] == d), 0)
        before = tradecal.last_session_date(date.fromisoformat(d) - timedelta(days=1)).isoformat()
        if i and rows[i - 1]["date"] >= before:
            a, b = rows[i - 1], rows[i]
            return b["total"] - a["total"] - (dep(b) - dep(a)), a["total"]
        if any(quote_date(q) != d for c, q in qs.items() if c in acct["positions"]):
            return None
    pnl = engine.day_pnl(acct, qs, d, trades)
    return None if pnl is None else (pnl, engine.day_base(acct, total, pnl, d))


def dep(r):
    """这一行总资产里含的存款。"""
    return float(r.get("dep") or 0.0)


def curve(seq, deposits=()):
    """seq 这串日线的「扣掉存款」走势，单位还是钱，从 seq[0] 的总资产起头。

    这段里没有存款（两头 dep 一样）：就是每条的总资产，跟以前一模一样。
    有存款：一段一段乘。上一条 a 到下一条 b 之间存进来的每一笔，先按存款前那一刻的总资产
    （deposits 里的 before）结一段，再把存款加进分母接着算到 b。没有 before 的就当那一刻没涨没跌。"""
    if not seq:
        return []
    if dep(seq[-1]) - dep(seq[0]) < 0.005:
        return [r["total"] for r in seq]
    marks, run = [], 0.0
    for x in deposits:
        run += float(x.get("amount") or 0.0)
        marks.append((run, x))
    out = [seq[0]["total"]]
    for a, b in zip(seq, seq[1:]):
        lo, hi = dep(a), dep(b)
        g, v, added = 1.0, a["total"], 0.0
        for cum, x in marks:
            if lo + 0.005 < cum <= hi + 0.005:
                amt = float(x.get("amount") or 0.0)
                before = x.get("before")
                if isinstance(before, (int, float)) and before > 0 and v > 0:
                    g *= before / v
                    v = before
                v += amt
                added += amt
        v += max(0.0, (hi - lo) - added)            # 对不上的零头当那一刻存进来的
        g *= b["total"] / v if v > 0 else 1.0
        out.append(out[-1] * g)
    return out


def since_open_pct(acct, total):
    """开户以来收益率（百分数），扣掉存款：所有日线 + 现在这一刻按 curve 接起来。"""
    rows = player_rows(acct["player"])
    if not rows:                                    # 没有日线（比如 equity.jsonl 被删了）：退回 赚的 ÷ 全部本金
        return (total / engine.principal(acct) - 1) * 100
    seq = rows + [{"total": total, "dep": engine.deposited(acct)}]
    c = curve(seq, engine.deposits(acct))
    return _pct(c[-1], c[0])


def deposits_between(seq):
    """seq 两头之间存进来多少。"""
    return round(dep(seq[-1]) - dep(seq[0]), 2) if seq else 0.0


def period_start(kind, d=None):
    """区间第一天（自然周从周一起、自然月、自然年）；全部返回 None。"""
    d = d or config.today()
    if kind == "week":
        return d - timedelta(days=d.weekday())
    if kind == "month":
        return d.replace(day=1)
    if kind == "year":
        return d.replace(month=1, day=1)
    return None


def span(rows, start, end):
    """[start, end] 这段的日线序列：起点（区间前最后一条，没有就是区间里第一条）+ 区间里的。
    start 为 None 表示从头算。日期都是 'YYYY-MM-DD' 字符串。"""
    before = [r for r in rows if start and r["date"] < start]
    inside = [r for r in rows if (not start or r["date"] >= start) and r["date"] <= end]
    return before[-1:] + inside


def change_until(rows, start, end):
    """[start, end] 这段的总资产变化：end 当天或之前最后一条 − start 之前最后一条
    （之前没有就用区间里第一条）。一条都没有返回 None。

    跟 span 不同，终点可以落在区间之前（这一周一条新日线都没有，变化就是 0），
    所以一周一周接着算，每一段涨跌都只算一次。"""
    upto = [r for r in rows if r["date"] <= end]
    if not upto:
        return None
    before = [r for r in upto if r["date"] < start]
    base = before[-1] if before else upto[0]
    return upto[-1]["total"] - base["total"]


def _pct(a, b):
    return (a / b - 1) * 100 if b else 0.0


def _md(r):
    return r["date"][5:]


def _point(r):
    return "%s 开户" % _md(r) if r.get("kind") == "open" else "%s 收盘" % _md(r)


def period_seq(player, kind, today=None):
    """(区间第一天或 None, 这段的日线序列)。"""
    today = today or config.today()
    start = period_start(kind, today)
    return start, span(player_rows(player), start.isoformat() if start else None, today.isoformat())


def vs_index(seq, cur=None):
    """seq 里有上证点位的第一条和最后一条：返回 (那两条, 上证涨跌 %, 跑赢多少个百分点)；不够两条返回 None。
    cur = curve(seq)（扣掉存款的走势）；不给就直接用总资产。"""
    cur = [r["total"] for r in seq] if cur is None else cur
    ix = [i for i, r in enumerate(seq) if isinstance(r.get("index"), (int, float)) and r["index"] > 0]
    if len(ix) < 2:
        return None
    ib, ie = seq[ix[0]], seq[ix[-1]]
    iret = _pct(ie["index"], ib["index"])
    return (ib, ie), iret, _pct(cur[ix[-1]], cur[ix[0]]) - iret


def week_line(player, deposits=()):
    """早报里「本周到现在」那一行，口径跟 review week 一样；日线不够两条返回 None。
    deposits = 这台机的存款流水（engine.deposits），扣掉存款算。"""
    _start, seq = period_seq(player, "week")
    if len(seq) < 2:
        return None
    last = seq[-1]
    cur = curve(seq, deposits)
    s = "  本周到现在：%+.2f%%" % _pct(cur[-1], cur[0])
    vs = vs_index(seq, cur)
    if vs:
        gap = vs[2]
        s += "，%s上证 %.2f%%" % ("跑赢" if gap >= 0 else "跑输", abs(gap))
    else:
        s += "（上证点位不够，不比）"
    return s + "（算到 %s）" % _point(last)


def stats(player, kind, deposits=(), today=None):
    """一段时间的复盘数字（review 和档案页共用一套口径）。日线不够两条返回 None。
    {start, seq, base, last, cur, ret, added, vs, trades, sells, wins, dd, dd_at}"""
    start, seq = period_seq(player, kind, today)
    if len(seq) < 2:
        return None
    base, last = seq[0], seq[-1]
    cur = curve(seq, deposits)
    lo, hi = base["date"], last["date"]
    from_open = base.get("kind") == "open"
    trades = [t for t in store.read_jsonl(engine.TRADES) if t.get("player") == player
              and (t.get("date", "") >= lo if from_open else t.get("date", "") > lo)
              and t.get("date", "") <= hi]
    sells, tees, wins, _sum = tday.tally(tday.units(trades, player))   # 一趟 T 一笔，一次真卖出一笔
    pk, dd, dd_at = 0, 0.0, None
    for i, r in enumerate(seq):
        if cur[i] > cur[pk]:
            pk = i
        drop = (1 - cur[i] / cur[pk]) * 100 if cur[pk] else 0.0
        if drop > dd:
            dd, dd_at = drop, (seq[pk], r)
    return {"start": start, "seq": seq, "base": base, "last": last, "cur": cur,
            "ret": _pct(cur[-1], cur[0]), "added": deposits_between(seq), "vs": vs_index(seq, cur),
            "trades": len(trades), "sells": sells, "tees": tees, "wins": wins, "dd": dd, "dd_at": dd_at}


def tees_word(st):
    """「卖出 N 笔」后面那半句：这里面有做T 才说。"""
    return "（含T %d 笔）" % st["tees"] if st.get("tees") else ""


def report(player, args, deposits=(), sectors=()):
    """复盘回执。sectors = 机看好的板块（档案里的）；本周复盘时拿行业尺子对一句，取不到价就不写。"""
    kind = PERIODS.get(args[0].lower()) if args else "week"
    if not kind or len(args) > 1:
        return USAGE
    st = stats(player, kind, deposits)
    start = period_start(kind)
    head = "%s 复盘 · %s" % (player, LABEL[kind])
    if start:
        head += "（%s 起）" % start.isoformat()[5:]
    if not st:
        n = len(period_seq(player, kind)[1])
        return ("%s：数据还不够。这段只有 %d 条日线，至少要两条（一个起点、一个收盘）才能算。\n"
                "  日线在每个交易日收盘后、有人调用时记一条。" % (head, n))
    base, last = st["base"], st["last"]
    s = "  收益 %+.2f%%（%s → %s" % (st["ret"], engine._m(base["total"]), engine._m(last["total"]))
    if st["added"] > 0:
        s += "，其中 %s 是积分换来的本金，算存款不算收益" % engine._m(st["added"])
    lines = [head, s + "）"]

    vs = st["vs"]
    if vs:
        (ib, ie), iret, gap = vs
        s = "  上证同期 %+.2f%%，%s %.2f%%" % (iret, "跑赢" if gap >= 0 else "跑输", abs(gap))
        if (ib, ie) != (base, last):
            s += "（有几天没取到上证点位，这一项按 %s → %s 比）" % (_md(ib), _md(ie))
        lines.append(s)
    else:
        lines.append("  上证同期：点位不够两天，不比。")
    lines.append("  成交 %d 笔；卖出 %d 笔%s，赚钱 %d 笔" % (st["trades"], st["sells"], tees_word(st), st["wins"]))
    if st["dd_at"]:
        lines.append("  最大回撤 %.2f%%（%s → %s）" % (st["dd"], _md(st["dd_at"][0]), _md(st["dd_at"][1])))
    else:
        lines.append("  最大回撤 0.00%（这段日线没往下走过）")
    if kind == "week" and sectors:
        try:
            from . import sector_ruler
            moves = sector_ruler.week_moves(sectors, st["seq"])
        except Exception:
            moves = []
        if moves:
            lines.append("  你说看好的板块这周：%s；你这周 %+.2f%%"
                         % ("，".join("%s %+.2f%%" % m for m in moves), st["ret"]))
    lines.append("  口径：从 %s算到 %s，按每个交易日收盘后记的总资产；"
                 "今天盘中的变化收盘后才算进来。模拟成绩，不是投资建议。" % (_point(base), _point(last)))
    return "\n".join(lines)
