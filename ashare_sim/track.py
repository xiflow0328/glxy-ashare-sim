# -*- coding: utf-8 -*-
"""成交跟踪：每一笔成交（买、卖都算），之后第 1、3、5 个交易日收盘后，补记那天的收盘价、相对成交价涨跌了多少。

只记数，不下结论、不出指标，机也不写字。各家拿去怎么用是各家的事（跟踪 导出）。
不进积分、不进钱包、不推大厅；成交流水（trades.jsonl）一个字节不改。

存在哪：数据目录的 track.jsonl，只追加。一笔成交的每个「第几天」一行，补上了就不再写：
  {"id", "player", "k", "date", "close", "pct", "ts"}
  id     这笔成交的编号：卖出那一行自带的 tid；买入没有编号，按这一行的内容算（跟推大厅的导出同一个算法，hall._tid）
  k      0 = 成交那天的收盘；1 / 3 / 5 = 之后第几个交易日
  date   那一天（交易日历上的第 k 个交易日；那天停牌就用停牌前最后一个收盘价）
  close  那天的收盘价，按成交那天的价位折算（见下）
  pct    close 比成交价涨跌多少，百分数，留四位小数（展示的人自己定几位）

价从哪来：跟 K线 命令同一个口（marketdata 的日线缓存，前复权，board_feed 是 off 就不取，什么都不记）。
前复权会把除权以前的价都往下挪，所以先在成交那天收盘后记下那天的收盘价（k=0，这时候还是原价），
之后第 k 天的价 = 那天记下的价 × 同一份日线里「第 k 天 ÷ 成交那天」。中间没除权就是第 k 天的原价；
除了权也不会把分红当成跌。成交那天的收盘没赶上记（比如开户以来的老成交第一次回填），就直接用日线里的价。

什么时候记：review.housekeeping 的一步（跟积分、钱包一样，收盘后第一次有人来）。盘中不动。
取日线放在锁外的后台线程里（daemon：一次性的进程退出前最多再等 GRACE 秒，不让命令跟着变慢），取回来再拿锁写；
取不到的那天先空着，下次再补；同一只票 ASK_GAP 秒里只出门一次（track_asked.json）。
当天那根日线 15:05 以后取到的才算收盘价，之前的等下一次。一次最多出门 FETCH_MAX 只票，没取到的下一次接着取。
"""
import atexit
import csv
import io
import json
import threading
import time
from datetime import date, datetime, timedelta

from . import config, engine, marketdata, rules, store, tradecal

TRACK = "track.jsonl"
DAYS = (1, 3, 5)
SHOWN = 20
FINAL_AT = "15:05"
FETCH_MAX = 8
GRACE = 3.0                # 一次性的进程退出前最多再等后台取日线几秒
ASKED = "track_asked.json" # 最近出门取过哪几只（代码 → 时间戳），ASK_GAP 秒里不再为同一只出门；坏了当没有
ASK_GAP = 300
USAGE = "用法：跟踪（最近 %d 笔成交之后第 1/3/5 个交易日的涨跌）｜跟踪 导出 [csv|json]（这台机全部成交的跟踪数）" % SHOWN
EXPORT_FIELDS = ("id", "date", "time", "code", "name", "side", "shares", "price", "close0") + tuple(
    "d%d_%s" % (k, f) for k in DAYS for f in ("date", "close", "pct"))


def trade_id(t):
    from .hall import _tid                 # 推大厅的导出用的同一个编号；放在这里导入免得互相导入
    return t.get("tid") if isinstance(t.get("tid"), str) and t.get("tid") else _tid(t.get("player"), t)


def _num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and x == x and abs(x) != float("inf")


def _trades(player=None):
    out = []
    for t in store.read_jsonl(engine.TRADES):
        if t.get("side") not in ("buy", "sell") or (player is not None and t.get("player") != player):
            continue
        d, code, px = t.get("date"), t.get("code"), t.get("price")
        if isinstance(d, str) and len(d) == 10 and isinstance(code, str) and _num(px) and px > 0:
            out.append(t)
    return out


def results():
    """{成交编号: {k: 那一行}}。同一个 (编号, k) 有两行的话认先写的那行。只读。"""
    out = {}
    for r in store.read_jsonl(TRACK):
        if isinstance(r.get("id"), str) and r.get("k") in (0,) + DAYS:
            out.setdefault(r["id"], {}).setdefault(r["k"], r)
    return out


def targets(d):
    """成交日 d 之后第 1、3、5 个交易日：{0: d, 1: …, 3: …, 5: …}。"""
    out, cur = {0: d}, date.fromisoformat(d)
    for i in range(1, max(DAYS) + 1):
        cur = tradecal.next_trading_day(cur)
        if i in DAYS:
            out[i] = cur.isoformat()
    return out


# ── 补记 ──

def _known_through(ts):
    """这份日线哪天以前（含）的收盘是定了的：当天 15:05 以后取的算到当天，否则算到前一天。"""
    t = datetime.fromtimestamp(ts, config.CST)
    d = t.date() if t.strftime("%H:%M") >= FINAL_AT else t.date() - timedelta(days=1)
    return d.isoformat()


def _close_on(bars, day):
    """day 那天（或之前最近一天，停牌）的收盘价；日线没有那么早的就是 None。"""
    got = None
    for b in bars:
        if b[0] > day:
            break
        got = b[4]
    return got if _num(got) and got > 0 else None


def _key(code):
    return "kline:" + code


def _peek(code):
    return marketdata.peek(_key(code), files=(marketdata.KLINE_CACHE, marketdata.KLINE_LOCK))


def _fresh(e):
    """缓存里这条还在有效期里（取到的在 ttl 里、取失败的在 FAIL_TTL 里）：不用再出门。"""
    if not e:
        return False
    age = marketdata.age(e)
    if "data" in e:
        return 0 <= age < (e.get("ttl") or 0)
    return bool(e.get("fail")) and 0 <= age < marketdata.FAIL_TTL


def _compute(upto):
    """按缓存里现有的日线，算出还没记、已经到期的那些行。返回 (要追加的行, 要出门取的代码)。"""
    have = results()
    rows, ask, entries = [], set(), {}
    for t in _trades():
        tid, d, code, px = trade_id(t), t["date"], t["code"], float(t["price"])
        tg = targets(d)
        mine = have.get(tid, {})
        todo = [k for k in (0,) + DAYS if k not in mine and tg[k] <= upto]
        if not todo:
            continue
        if code not in entries:
            entries[code] = _peek(code)
        e = entries[code]
        data = e.get("data") if e else None
        if not isinstance(data, dict) or data.get("none") or not isinstance(data.get("bars"), list):
            ask.add(code)
            continue
        bars, thru = data["bars"], _known_through(e["_ts"])
        here = _close_on(bars, d) if d <= thru else None             # 成交那天，这份日线里的价（可能复过权）
        base = mine.get(0, {}).get("close")                           # 成交那天收盘后记下的原价
        for k in todo:
            if tg[k] > thru:
                ask.add(code)
                continue
            c = _close_on(bars, tg[k])
            if c is None:
                continue                                              # 日线没那么早：取到了也补不上，不再追
            if k == 0:
                base = c
            elif _num(base) and here:
                c = base * c / here
            rows.append({"id": tid, "player": t.get("player"), "k": k, "date": tg[k],
                         "close": round(c, 4), "pct": round((c / px - 1) * 100, 4), "ts": time.time()})
    return rows, ask


def _write(rows):
    """一次写完（一次 write）：后台线程万一在进程退出时被截断，也不会留下半行接着下一行。"""
    if not rows:
        return
    config.ensure_home()
    with open(config.path(TRACK), "a", encoding="utf-8") as f:
        f.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def settle(accounts=None):
    """review.housekeeping 的一步（在数据目录的锁里）：收盘后，按缓存里的日线补记到期的；缓存里没有、过期了的，
    放到后台线程去取（锁外），取回来再拿锁补记。盘中、board_feed 是 off 的，什么都不做。"""
    upto = _upto()
    if upto is None or not _feed_on():
        return
    rows, ask = _compute(upto)
    _write(rows)
    ask = claim(sorted(ask))
    if ask:
        spawn(_fetch, config.home(), ask)


def claim(codes):
    """这几只里哪些现在可以出门去取（缓存还新鲜、ASK_GAP 秒里取过的不算），记一笔。在数据目录的锁里调。"""
    now = config.now().timestamp()
    asked = store.load_json(ASKED, {})
    asked = {c: v for c, v in asked.items() if isinstance(v, (int, float)) and 0 <= now - v < ASK_GAP} \
        if isinstance(asked, dict) else {}
    ask = [c for c in codes if c not in asked and not _fresh(_peek(c))][:FETCH_MAX]
    if ask:
        asked.update((c, now) for c in ask)
        store.save_json(ASKED, asked)
    return ask


def spawn(target, *args):
    """daemon 线程：一次性的进程（命令行、托管服务每条命令起的子进程）不为它等；退出前最多再等 GRACE 秒（atexit），
    没取完的扔下，ASK_GAP 以后有人来再取。常驻的 MCP、看板进程里它照常跑完。"""
    global _exit_hooked
    t = threading.Thread(target=target, args=args, name="track-bars", daemon=True)
    _threads.append(t)
    if not _exit_hooked:
        atexit.register(wait, GRACE)
        _exit_hooked = True
    t.start()


def _upto():
    from .review import closed_session      # review 的 housekeeping 调这里，放在函数里导入免得互相导入
    return closed_session()


def _feed_on():
    try:
        return config.boards() is not None
    except Exception:
        return False


_threads = []
_exit_hooked = False


def _fetch(home, codes):
    for code in codes:
        if config.home() != home:
            return
        try:
            marketdata.cached(_key(code), marketdata._kline_ttl, marketdata._fetch_bars(code),
                              files=(marketdata.KLINE_CACHE, marketdata.KLINE_LOCK))
        except Exception:                   # 取不到（Unavailable）、没开（Off）、任何意外：那几天先空着，下次再补
            continue
    try:
        with store.FileLock():
            if config.home() != home:
                return
            upto = _upto()
            if upto is not None:
                _write(_compute(upto)[0])
    except Exception:
        import sys
        import traceback
        traceback.print_exc(file=sys.stderr)


def wait(timeout=None):
    """等后台在取的日线都有了着落（测试、想干净退出的调用方用）。"""
    end = None if timeout is None else time.monotonic() + timeout
    for t in list(_threads):
        t.join(None if end is None else max(0.0, end - time.monotonic()))
        if not t.is_alive() and t in _threads:
            _threads.remove(t)


# ── 看 ──

def _pct(r):
    return r.get("pct") if r and _num(r.get("pct")) else None


def _signed(p):
    return "—" if p is None else "%+.2f%%" % p


def board_cells(player, trades):
    """看板历史成交表后面三格要的数：{id(成交那一行): (1日, 3日, 5日)}，没有的是 None。只读。"""
    res = results()
    out = {}
    for t in trades:
        got = res.get(trade_id(t), {}) if t.get("player") == player else {}
        out[id(t)] = tuple(_pct(got.get(k)) for k in DAYS)
    return out


def summary(trades, res):
    """3 日后：买单里涨的、卖单里跌的，各几笔。返回 ((买单数, 涨的), (卖单数, 跌的))。"""
    buys = [_pct(res.get(trade_id(t), {}).get(3)) for t in trades if t["side"] == "buy"]
    sells = [_pct(res.get(trade_id(t), {}).get(3)) for t in trades if t["side"] == "sell"]
    buys = [p for p in buys if p is not None]
    sells = [p for p in sells if p is not None]
    return (len(buys), sum(1 for p in buys if p > 0)), (len(sells), sum(1 for p in sells if p < 0))


def _share(n, hit):
    return "—" if not n else "%d 笔（%.1f成）" % (hit, hit * 10.0 / n)


def view(player, acct=None):
    trades = _trades(player)
    if not trades:
        return "还没有成交记录。"
    res = results()
    names = engine.trade_names(store.read_jsonl(engine.TRADES), acct)
    shown = trades[-SHOWN:]
    lines = ["最近 %d 笔成交，之后第 1/3/5 个交易日的收盘比成交价：" % len(shown)]
    for t in shown:
        got = res.get(trade_id(t), {})
        lines.append("  %s %s %s(%s) @%s  %s" % (
            t["date"][5:], "买" if t["side"] == "buy" else "卖", engine.trade_name(t, names), t["code"],
            rules.px(t["code"], t["price"]), "  ".join(_signed(_pct(got.get(k))) for k in DAYS)))
    (nb, up), (ns, down) = summary(trades, res)
    if not _feed_on():
        lines.append("（board_feed 是 off：不取日线，这几格都空着）")
    lines.append("3日后：买 %d 笔，涨 %s；卖 %d 笔，跌 %s" % (nb, _share(nb, up), ns, _share(ns, down)))
    return "\n".join(lines)


def export(player):
    """这台机全部成交的跟踪数，旧的在前，一笔一行（EXPORT_FIELDS）；没到期、取不到的是 None。只读。"""
    res = results()
    names = engine.trade_names(store.read_jsonl(engine.TRADES))
    out = []
    for t in _trades(player):
        got = res.get(trade_id(t), {})
        row = {"id": trade_id(t), "date": t["date"], "time": engine.trade_clock(t), "code": t["code"],
               "name": engine.trade_name(t, names), "side": t["side"], "shares": t.get("shares"),
               "price": float(t["price"]), "close0": (got.get(0) or {}).get("close")}
        for k in DAYS:
            r = got.get(k) or {}
            row["d%d_date" % k] = r.get("date")
            row["d%d_close" % k] = r.get("close")
            row["d%d_pct" % k] = _pct(r)
        out.append(row)
    return out


def command(player, args, acct=None):
    if not args:
        return view(player, acct)
    if args[0].lower() not in ("导出", "export") or len(args) > 2:
        return USAGE
    fmt = args[1].lower() if len(args) == 2 else "csv"
    if fmt not in ("csv", "json"):
        return USAGE
    rows = export(player)
    if fmt == "json":
        return json.dumps(rows, ensure_ascii=False)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=EXPORT_FIELDS, lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow({k: "" if v is None else v for k, v in r.items()})
    return buf.getvalue().rstrip("\n")
