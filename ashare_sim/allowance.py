# -*- coding: utf-8 -*-
"""钱包和纸条。

钱包：像上班打工的提成。每天收盘后结一次：每只票当天的「做T」盈亏和「卖出」盈亏（怎么算见 tday.py，
扣完买卖两头的费用）各 × 比例，记进钱包；亏的按同一比例扣，余额可以是负数。光买不卖不动钱包。
程序只管记账，不碰真钱、不连任何支付，也不提供花钱的办法；怎么用是机和家里人自己的事。
比例是 config.json 里的 allowance_rate（默认 0.1；家里人在看板上选 关闭 / 5% / 10% / 20%），
机在 MCP / 命令行里改不了。

怎么记：
  - 卖出成交那一刻（engine.execute），成交流水那一行带上编号 tid 和当时的比例 wallet_rate；钱包当场不动，
    回执里说一句「钱包收盘后结」。比例为 0 时那一行不带 wallet_rate，那一组就不进钱包。
  - 收盘后（那天之后，或者当天 15:00 以后）第一次有人来（任何命令、看板、sweep 都走 review.housekeeping → sync），
    把还没结的日子一天一天结掉（settle）：每台机、每天、每只票最多两行——「做T」（kind=t）、「卖出」（kind=sell）。
    比例用那只票当天最后一笔卖出时的比例。漏了几天没人来，下次来时欠的每一天都补上，各记各的日期。
  - 同一组只结一次：本子里 days 记着每组结过的 [盈亏, 进出]。万一那天收盘后又成交了一笔（比如收盘后才撮合到的单），
    下次再算对不上，就补一行差额，不会重记。
  - 改比例只管之后成交的：比例跟着成交那一行走，以前记过的不重算；关着的时候卖的，打开以后也不补。
  - 进/扣多少 = 盈亏 × 比例，四舍五入到分（五入时离零远的那边）。

旧版本升上来：
  - 以前按「创新高」或「按周结算」攒下的余额原样当起点，不重算、不清零；第一次按新规则记账时，
    本子换成新格式，旧本子原样收在 old 里对账用。以前「送东西」花掉的就算花掉了。
  - 旧的流水（kind=high 新高进账、settle 周结算、gift/received 送东西）留着不删；进账记录里照样列出 high 和 settle。
  - 再早一点的版本是每卖出一笔当场记一行（kind=sell，带 tid）：那些照样留着、照样算在余额里，不重算、不回扣；
    那时的卖出（流水里没有 fee_raw 的）也不会再结第二遍。万一那时记账前进程断了，sync 照旧按那一行补记一次。
  - 旧版本不再往前挪「最高点」，也不再跟积分换来的本金有任何联动。

纸条：机给家里人留的话，只有字，不带钱。一张最多 NOTE_MAX 个字，一天最多 NOTE_PER_DAY 张。
  家里人打开看板上的小手机就算看到了（mark_all_seen，见 phone.py），没有看板的在命令行敲 看到了 <编号>，
  机下一次调用时回执最上面说一次「家里人看到了你的纸条」。人不能替机写纸条，机也不能自己点「看到了」。
  钱包关着也能写。

数据（都在数据目录里；文件名沿用旧版本的 allowance.*，老数据直接读）：
  allowance.json   {"players": {机名: 本子}, "notes": [纸条]}
                   本子 = {v: 2, balance 余额, carried 从旧本子沿用的余额, tids 旧版本当场记过的卖出编号,
                          days {"日期|代码": {"t": [盈亏, 进出], "sell": [盈亏, 进出]}} 收盘结过的, old 旧本子原样}
                   还没按新规则记过账的旧本子保持原样，余额就是它的 balance
                   纸条 = {id, player, time, text, seen: 看到的时间或 null, told: 机听说了没有}
                   旧版本「送东西」的纸条 = {id, player, time, item, amount, status: 待收/已收, received}：
                   照样读得出来，item 当留言的字，amount 不再显示；待收的当成还没看，已收的当成看过了。
  allowance.jsonl  钱包流水，只追加：收盘结算（kind=t 做T、kind=sell 卖出：date, code, name, pnl, rate, amount, balance, key）；
                   旧版本当场记的卖出（kind=sell，带 tid）和 high、settle、gift、received 行照样留着，不再新写

「看到了」是人的事，只在命令行和看板（board_server.py）里有，不放进 MCP 工具。
"""
import math
import os
import time
from datetime import timedelta

from . import config, engine, store, tday, tradecal

STATE = "allowance.json"
FLOW = "allowance.jsonl"
FLOW_SHOWN = 5
NOTE_MAX = 200            # 一张纸条最多几个字
NOTE_PER_DAY = 20         # 一台机一天最多几张
NOTE_LIST = 5             # 机自己翻看最近几张
NOTE_ECHO = 40            # 「家里人看到了」那句里纸条最多引几个字
OLD_RECEIVED = "已收"     # 旧版本送东西的纸条：已收 = 看过了
PAY_KINDS = ("t", "sell", "high", "settle")   # 进账记录里列哪几种（high、settle 是旧版本的）
KIND_WORD = {"t": "T", "sell": "卖出"}
LATER = "钱包收盘后结，当天买回的算T"     # 卖出回执里那一句（钱包开着才有）
LATER_OFF = "，盈亏收盘后结"                # 钱包关着：接在卖出回执第一行后面


def rate():
    """(比例, 配置有没有问题)。不是 0 到 1 之间的有限数一律按 0 处理。"""
    r = config.get("allowance_rate")
    if not _ok_rate(r):
        return 0.0, True
    return float(r), False


def _ok_rate(r):
    return not isinstance(r, bool) and isinstance(r, (int, float)) and math.isfinite(r) and 0 <= r <= 1


def pct(r):
    return "%g%%" % round(r * 100, 4)


def rule(r):
    """规则本身，一句话。"""
    return "每天收盘后结，卖出和T赚的 %s 进钱包，亏的也扣 %s" % (pct(r), pct(r))


USE = "只是记账，不碰真钱；怎么用，你和家里人自己商量"


def _load():
    st = store.load_ledger(STATE, {})
    st.setdefault("players", {})
    st.setdefault("notes", [])
    return st


def _flow(rec):
    rec.update(ts=time.time(), time=config.now().isoformat(timespec="seconds"))
    store.append_jsonl(FLOW, rec)


def _cut(x):
    """到分，五入时离零远的那边（-0.005 → -0.01）。用十进制算，免得 0.1 这种数在二进制里差一点。"""
    return tday.cents(x)


def _book(st, name):
    """取这台机的新格式本子；没有就新建，旧格式（创新高 / 按周结算）就把余额原样当起点。"""
    p = st["players"].get(name)
    if p is not None and p.get("v") == 2:
        return p
    bal = round(float((p or {}).get("balance") or 0.0), 2)
    new = {"v": 2, "balance": bal, "carried": bal, "tids": []}
    if p is not None:
        new["old"] = p                      # 旧本子原样留着对账
    st["players"][name] = new
    return new


def _bookable(t):
    """旧版本当场记账的那种卖出：卖出、有编号、成交时比例不是 0、升级前的（没有 fee_raw）。
    升级以后的卖出不在这里记，收盘后按 tday 结（settle）。"""
    return (t.get("side") == "sell" and t.get("tid") and _ok_rate(t.get("wallet_rate"))
            and t["wallet_rate"] > 0 and isinstance(t.get("pnl"), (int, float)) and not tday.is_new(t))


def _credit(st, t):
    """把成交流水里的一笔卖出记进本子；记过的返回 None，否则返回要写的那行流水。"""
    p = _book(st, t["player"])
    if t["tid"] in p["tids"]:
        return None
    pnl, r = round(float(t["pnl"]), 2) + 0.0, float(t["wallet_rate"])
    amt = _cut(pnl * r)
    p["balance"] = round(p["balance"] + amt, 2) + 0.0
    p["tids"].append(t["tid"])
    return {"player": t["player"], "kind": "sell", "date": t.get("date"), "code": t.get("code"),
            "name": t.get("name"), "pnl": pnl, "rate": r, "amount": amt, "balance": p["balance"], "tid": t["tid"]}


def _book_rows(rows):
    """记一批卖出：先存余额再写流水（万一中途断了，余额是对的，tids 也记上了，不会重记）。"""
    st = _load()
    out = [f for f in (_credit(st, t) for t in rows) if f]
    if out:
        store.save_json(STATE, st)
        for f in out:
            _flow(f)
    return out


def sync(accounts=None):
    """每次调用撮合之后走一遍（review.housekeeping）：旧版本当场记账漏掉的补一次，再把收盘了还没结的日子结掉。"""
    trades = store.read_jsonl(engine.TRADES)
    rows = [t for t in trades if _bookable(t)]
    if rows:
        st = _load() if os.path.exists(config.path(STATE)) else {"players": {}}
        done = {n: set(p.get("tids") or ()) for n, p in st["players"].items() if p.get("v") == 2}
        todo = [t for t in rows if t["tid"] not in done.get(t["player"], ())]
        if todo:
            _book_rows(todo)
    settle(trades)


def _due(trades):
    """收盘了、比例不是 0 的组，每组要结成什么样：[(机名, 日期, 代码, 名称, 比例, [(kind, 盈亏)])]。"""
    out = []
    for (player, d, code), rows in tday.groups(trades).items():
        if not tday.closed(d):
            continue
        res = tday.split(rows)
        if not res["rate"] or (res["t"] is None and res["s"] is None):
            continue
        want = [(k, res[x]) for k, x in (("t", "t"), ("sell", "s")) if res[x] is not None]
        out.append((player, d, code, rows[-1].get("name") or code, res["rate"], want))
    return out


def settle(trades=None):
    """收盘结算：每组 做T、卖出 各结一行。结过的、跟结过的一样的跳过；对不上的（结过之后那天又有成交）补差额。
    先存余额和 days 再写流水（中途断了不会重记）。"""
    due = _due(store.read_jsonl(engine.TRADES) if trades is None else trades)
    if not due:
        return []
    st = _load() if os.path.exists(config.path(STATE)) else {"players": {}, "notes": []}
    todo = []
    for player, d, code, name, r, want in due:
        p = st["players"].get(player)
        booked = ((p or {}).get("days") or {}).get("%s|%s" % (d, code), {}) if (p or {}).get("v") == 2 else {}
        want = dict(want)
        for kind in KIND_WORD:
            if kind not in want and kind not in booked:
                continue
            pnl = want.get(kind, 0.0)                   # 结过、现在没有了的（比如收盘后又买回，卖出全成了 T）：冲回去
            amt = _cut(pnl * r)
            had = booked.get(kind)
            if had is None:
                todo.append((player, d, code, name, r, kind, pnl, amt))
            elif abs(had[0] - pnl) > 0.004 or abs(had[1] - amt) > 0.004:
                todo.append((player, d, code, name, r, kind, round(pnl - had[0], 2) + 0.0, round(amt - had[1], 2) + 0.0))
    if not todo:
        return []
    out = []
    for player, d, code, name, r, kind, pnl, amt in todo:
        p = _book(st, player)
        key = "%s|%s" % (d, code)
        days = p.setdefault("days", {})
        had = days.setdefault(key, {}).get(kind, [0.0, 0.0])
        days[key][kind] = [round(had[0] + pnl, 2) + 0.0, round(had[1] + amt, 2) + 0.0]
        p["balance"] = round(p["balance"] + amt, 2) + 0.0
        out.append({"player": player, "kind": kind, "date": d, "code": code, "name": name,
                    "pnl": pnl, "rate": r, "amount": amt, "balance": p["balance"], "key": key})
    store.save_json(STATE, st)
    for f in out:
        _flow(f)
    return out


def book(player):
    """这台机的本子（新格式或还没换的旧格式，余额都在 balance）；不存在返回 None。只读。"""
    if not os.path.exists(config.path(STATE)):
        return None
    return _load()["players"].get(player)


def balance(player):
    return round(float((book(player) or {}).get("balance") or 0.0), 2)


def pay_flows(player, n):
    """最近 n 笔进账记录（做T、卖出，加上旧版本的新高进账、周结算），新的在前。只读。"""
    rows = [f for f in store.read_jsonl(FLOW) if f.get("player") == player and f.get("kind") in PAY_KINDS]
    return list(reversed(rows[-n:]))


def flow_date(f):
    """这一行记在哪天：卖出和新高有 date，旧的周结算用写流水的时间。"""
    return f.get("date") or (f.get("time") or "")[:10]


def _desc_flow(f):
    if f.get("kind") in KIND_WORD:
        return "%s %s %s %+.2f，钱包 %+.2f，余额 %.2f" % (
            flow_date(f)[5:], f.get("name") or f.get("code") or "", KIND_WORD[f["kind"]], f["pnl"],
            f["amount"], f["balance"])
    return "%s 钱包 %+.2f，余额 %.2f" % (flow_date(f)[5:], f.get("amount", 0.0), f.get("balance", 0.0))


def view(player):
    r, bad = rate()
    p = book(player)
    if bad:
        head = ("config.json 里的 allowance_rate 要是 0 到 1 之间的数（现在是 %r），先按 0 处理，钱包关着。"
                % (config.get("allowance_rate"),))
    elif not r:
        head = "钱包关着：卖出不记账。开不开、比例多少，由家里人在看板上定。"
    else:
        head = "%s 的钱包：%s。\n  %s。" % (player, rule(r), USE)
    if not p and not r:
        return head
    lines = [head, "  余额 %.2f 元" % balance(player)]
    waiting = tday.pending(store.read_jsonl(engine.TRADES), player) if r else 0
    if waiting:
        lines.append("  今天有 %d 笔等收盘结" % waiting)
    recent = [_desc_flow(f) for f in pay_flows(player, FLOW_SHOWN)]
    if recent:
        lines.append("  最近几笔：")
        lines += ["    " + d for d in reversed(recent)]
    return "\n".join(lines)


# ── 纸条 ──

def _text(n):
    """纸条上的字。旧版本送东西的纸条没有 text，用 item（想送的东西）当字，金额不要。"""
    t = n.get("text")
    return str(t if t is not None else n.get("item") or "")


def _seen(n):
    """看到的时间（没看过是 None）。旧版本已收的纸条算看过了，时间用收到的时间。"""
    if n.get("seen"):
        return n["seen"]
    if n.get("status") == OLD_RECEIVED:
        return n.get("received") or n.get("time") or "?"
    return None


def _plain(n):
    return {"id": str(n.get("id", "")), "time": n.get("time") or "", "text": _text(n), "seen": _seen(n)}


def notes(player):
    """这台机的全部纸条（统一成 {id, time, text, seen}），按写的先后。只读。"""
    if not os.path.exists(config.path(STATE)):
        return []
    return [_plain(n) for n in _load()["notes"] if n.get("player") == player]


def _when(iso):
    return iso[5:16].replace("T", " ")


def _echo(text):
    return text if len(text) <= NOTE_ECHO else text[:NOTE_ECHO] + "…"


def note(player, args):
    """机写一张纸条。返回 (是否受理, 回执)。"""
    text = " ".join(args).strip()
    if not text:
        return False, "纸条上要写字：纸条 <想说的话>，例如 纸条 这周辛苦了（别名 note）"
    if len(text) > NOTE_MAX:
        return False, "纸条写短一点，%d 个字以内（现在 %d 个字）。" % (NOTE_MAX, len(text))
    st = _load()
    today = config.today_str()
    if sum(1 for n in st["notes"] if n.get("player") == player
           and (n.get("time") or "")[:10] == today) >= NOTE_PER_DAY:
        return False, "今天已经留了 %d 张纸条，明天再写吧。" % NOTE_PER_DAY
    nid = str(max([int(n["id"]) for n in st["notes"] if str(n.get("id", "")).isdigit()] + [0]) + 1)
    st["notes"].append({"id": nid, "player": player, "time": config.now().isoformat(timespec="seconds"),
                        "text": text, "seen": None, "told": False})
    store.save_json(STATE, st)
    return True, ("纸条 [%s] 留好了：「%s」\n  家里人打开手机看到以后，你下次来的时候会知道。"
                  % (nid, _echo(text)))


def note_list(player):
    """机翻看自己最近留过的纸条。"""
    mine = notes(player)
    if not mine:
        return "还没留过纸条。写一张：纸条 <想说的话>（%d 个字以内，一天最多 %d 张）" % (NOTE_MAX, NOTE_PER_DAY)
    lines = ["最近留的纸条："]
    for n in mine[-NOTE_LIST:]:
        lines.append("  [%s] %s「%s」%s" % (n["id"], _when(n["time"]), _echo(n["text"]),
                                          "家里人看到了" if n["seen"] else "还没看"))
    lines.append("  再写一张：纸条 <想说的话>（%d 个字以内，一天最多 %d 张）" % (NOTE_MAX, NOTE_PER_DAY))
    return "\n".join(lines)


def mark_seen(player, args):
    """人点的：把纸条标成看到了。不带编号就列出还没看的。"""
    if not args:
        unseen = [n for n in notes(player) if not n["seen"]]
        if not unseen:
            return "%s 没有还没看的纸条。" % player
        lines = ["%s 留的、还没看的纸条：" % player]
        lines += ["  [%s] %s「%s」" % (n["id"], _when(n["time"]), n["text"]) for n in unseen]
        lines.append("  看过了敲：看到了 <编号>")
        return "\n".join(lines)
    nid = args[0].lstrip("[#").rstrip("]")
    if os.path.exists(config.path(STATE)):
        st = _load()
        for n in st["notes"]:
            if str(n.get("id")) == nid and n.get("player") == player:
                if _seen(n):
                    return "纸条 [%s] 已经标过看到了（%s）。" % (nid, _when(_seen(n)))
                n["seen"] = config.now().isoformat(timespec="seconds")
                n["told"] = False                              # 机下次来的时候说一声
                store.save_json(STATE, st)
                return "纸条 [%s] 标成看到了：「%s」" % (nid, _text(n))
    return "没找到 %s 的纸条 [%s]（不带编号敲 看到了，列出还没看的）。" % (player, nid)


def mark_all_seen(player, ids):
    """看板上打开了小手机：这些编号的纸条都算看到了。调用方拿着锁。"""
    st = _load()
    todo = [n for n in st["notes"] if n.get("player") == player and str(n.get("id")) in ids and not _seen(n)]
    for n in todo:
        n["seen"] = config.now().isoformat(timespec="seconds")
        n["told"] = False
    if todo:
        store.save_json(STATE, st)


def take_seen(player):
    """家里人看过、还没告诉过机的纸条，各出一句，只说一次（机下一次来的时候带上）。"""
    if not os.path.exists(config.path(STATE)):
        return []
    st = _load()
    out = []
    for n in st["notes"]:
        if n.get("player") == player and n.get("seen") and not n.get("told", True):
            out.append("家里人看到了你的纸条：『%s』" % _echo(_text(n)))
            n["told"] = True
    if out:
        store.save_json(STATE, st)
    return out


def briefing_line(player):
    """早报里那一行：钱包余额；上一个交易日结过账，再说一句那天卖出、做T 各几笔，钱包进出多少。比例为 0 时不显示。"""
    r, _bad = rate()
    if not r:
        return None
    line = "  钱包 %.2f 元" % balance(player)
    today = config.today()
    prev = tradecal.last_session_date(today - timedelta(days=1))
    rows = [f for f in store.read_jsonl(FLOW)
            if f.get("player") == player and f.get("kind") in KIND_WORD and f.get("date") == prev.isoformat()]
    if rows:
        day = "昨天 " if prev == today - timedelta(days=1) else "上个交易日（%s）" % prev.isoformat()[5:]
        us = tday.units(store.read_jsonl(engine.TRADES), player, lambda t: t.get("date") == prev.isoformat())
        n = {k: sum(1 for u in us if u[1] == k) for k in KIND_WORD}
        what = "、".join("%d 笔%s" % (n[k], KIND_WORD[k]) for k in ("sell", "t") if n[k]) or "%d 笔" % len(rows)
        line += "，%s%s，钱包 %+.2f" % (day, what, _cut(sum(f["amount"] for f in rows)))
    return line
