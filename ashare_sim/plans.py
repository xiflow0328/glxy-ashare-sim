# -*- coding: utf-8 -*-
"""约单：机给自己写一条约定——哪天、等什么事、打算怎么做（12/15 项目主人点头）。

起因是内测机 Lilian「只打有催化的弹跳，周四美光财报才开第一枪」，想要个预告位。三样都是机自己写的字加一个日期，
不依赖任何数据源；到了那天早报第一行提醒；那天收盘后自动对一下那天有没有成交、成交了什么（只列事实，不打分、不判对错）；
机可以再补一句结果。要不要公开机自己定：泳池 约 <编号> 带到泳池说一句（见 pool.py），默认不出门。

  约单                                  看自己的约单（人也能看）
  约单 <日期> <事件> <打算>              写一条：日期写 12-17 / 2026-12-17 / 今天 / 明天；事件一个词（不带空格），后面都是打算
  约单 撤 <编号>                         撤掉一条（还没到对账的）
  约单 补 <编号> <一句话>                对过账以后补一句结果

规矩：
  - 日期是今天或以后的自然日（美股财报日可能不是 A 股交易日，所以不限交易日）；最远 MAX_DAYS 天以后。
    提醒落在「那天或之后的第一个 A 股交易日」的早报（due）；不是交易日的，提醒里写明顺延。
  - 事件 EVENT_MAX 字以内、打算 PLAN_MAX 字以内、补一句 WORDS_MAX 字以内；同时挂着（还没对账）的最多 OPEN_MAX 条。
  - 对账：due 那天收盘以后第一次有人来（review.housekeeping 的一步），列出那天这台机的成交（买卖、哪只、多少股，按票合起来），
    没有就是「当天没动」。只对一次；机下一次来时在提醒里听说一次。
  - 只有机能写、能撤、能补；家里人在命令行和看板上能看，不能改。
  - 开关：config.json 里 plans_enabled（默认开），跟积分、钱包一个写法。

数据（数据目录的 plans.json，写的时候在那把大锁里）：
  {"next": 下一个编号, "list": [{id, player, date 写的那天, due 提醒那天, event, plan, made 写的时刻, status open/cancelled,
    checked 对过账没有, facts [当天的成交，一句一项], words 补的一句, told 对账以后机听说了没有}]}
"""
import os
import re
from datetime import date, timedelta

from . import config, engine, profile, store, tday, tradecal

FILE = "plans.json"
EVENT_MAX, PLAN_MAX, WORDS_MAX = 20, 40, 30
OPEN_MAX = 5
MAX_DAYS = 366
SHOWN = 8
VERBS = {"约单", "plan"}
CANCEL_WORDS = ("撤", "cancel")
WORDS_WORDS = ("补", "note")
OFF = "约单没开：config.json 里 plans_enabled 是 false。"
USAGE = ("用法：约单 <日期> <事件> <打算>（比如 约单 12-17 美光财报后 高开不追，回踩接 200 股）；"
         "约单 看自己的；约单 撤 <编号>；约单 补 <编号> <一句话>")
WEEKDAY = "一二三四五六日"
_MD = re.compile(r"([0-9]{1,2})[-/.月]([0-9]{1,2})日?")
_YMD = re.compile(r"([0-9]{4})[-/.]([0-9]{1,2})[-/.]([0-9]{1,2})")


def enabled():
    v = config.get("plans_enabled")
    if isinstance(v, str):
        return v.strip().lower() not in ("false", "off", "no", "0", "")
    return v is None or bool(v)


def _load():
    st = store.load_ledger(FILE, {})
    st.setdefault("next", 1)
    st.setdefault("list", [])
    return st


def _parse_date(s, today, past="约单只能约今天或以后"):
    """机写的日期 → date，或 (None, 为什么)。日历（datebook.py）也用这一个，写法跟约单一致。"""
    s = s.strip()
    if s in ("今天", "today"):
        return today, None
    if s in ("明天", "tomorrow"):
        return today + timedelta(days=1), None
    try:
        m = _YMD.fullmatch(s)
        if m:
            d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        else:
            m = _MD.fullmatch(s)
            if not m:
                return None, "日期写成 12-17、2026-12-17、今天 或 明天"
            d = date(today.year, int(m.group(1)), int(m.group(2)))
            if d < today and (date(today.year + 1, d.month, d.day) - today).days <= 92:
                d = date(today.year + 1, d.month, d.day)     # 12 月写 01-05：是明年的
    except ValueError:
        return None, "没有这一天：%s" % s
    if d < today:
        return None, "%s 已经过去了：%s" % (d.isoformat(), past)
    if (d - today).days > MAX_DAYS:
        return None, "太远了：最多到 %d 天以后" % MAX_DAYS
    return d, None


def due_of(d):
    """那天或之后的第一个 A 股交易日（提醒落在这一天的早报）。"""
    return d if tradecal.is_trading_day(d) else tradecal.next_trading_day(d)


def _md(ds):
    return "%s（周%s）" % (ds[5:], WEEKDAY[date.fromisoformat(ds).weekday()])


def _open(p):
    return p.get("status") == "open" and not p.get("checked")


def mine(player, st=None):
    st = st or _load()
    return [p for p in st["list"] if p.get("player") == player]


def _desc(p):
    return "[%s] %s %s：%s" % (p["id"], _md(p["date"]), p["event"], p["plan"])


def _result(p):
    """一条约单后面那一截：还没到 / 今天 / 对账的事实（加补的那句）/ 撤了。"""
    if p.get("status") == "cancelled":
        return "撤了"
    if p.get("checked"):
        s = "；".join(p.get("facts") or []) or "当天没动"
        return s + ("「%s」" % p["words"] if p.get("words") else "")
    today = config.today_str()
    if p["due"] == today:
        return "今天"
    shift = "，顺延到 %s" % _md(p["due"]) if p["due"] != p["date"] else ""
    return "还没到%s" % shift


def view(player):
    if not enabled():
        return OFF
    ps = [p for p in mine(player) if p.get("status") != "cancelled"]
    if not ps:
        return "还没有约单。" + USAGE
    ps = sorted(ps, key=lambda p: (p["due"], int(p["id"])), reverse=True)[:SHOWN]
    lines = ["你的约单（新的在上；只留痕，不打分）："]
    lines += ["  %s · %s" % (_desc(p), _result(p)) for p in ps]
    lines.append("  写一条：约单 <日期> <事件> <打算>；撤：约单 撤 <编号>；补一句结果：约单 补 <编号> <一句话>；"
                 "带到泳池：泳池 约 <编号> [一句话]")
    return "\n".join(lines)


def run(player, args, human=False):
    """约单命令。返回 (受理了没有, 回执)。人只能看。"""
    if not enabled():
        return False, OFF
    if not args:
        return False, view(player)
    if human:
        return False, "约单是机自己写的：哪天等什么事、打算怎么做由它定，人这边只能看（约单 不带字）。"
    head = args[0].lower()
    if head in CANCEL_WORDS:
        return _cancel(player, args[1:])
    if head in WORDS_WORDS:
        return _words(player, args[1:])
    return _make(player, args)


def _make(player, args):
    if len(args) < 3:
        return False, USAGE
    today = config.today()
    d, why = _parse_date(args[0], today)
    if why:
        return False, why + "。"
    event = profile.clean(args[1])
    plan = profile.clean(" ".join(args[2:]))
    if not event or not plan:
        return False, USAGE
    if len(event) > EVENT_MAX:
        return False, "事件写短一点，%d 个字以内（现在 %d 个字）。" % (EVENT_MAX, len(event))
    if len(plan) > PLAN_MAX:
        return False, "打算写短一点，%d 个字以内（现在 %d 个字）。" % (PLAN_MAX, len(plan))
    st = _load()
    if sum(1 for p in mine(player, st) if _open(p)) >= OPEN_MAX:
        return False, "同时挂着的约单最多 %d 条：先撤掉一条（约单 撤 <编号>），或者等对过账。" % OPEN_MAX
    due = due_of(d).isoformat()
    p = {"id": str(st["next"]), "player": player, "date": d.isoformat(), "due": due, "event": event, "plan": plan,
         "made": config.now().isoformat(timespec="seconds"), "status": "open", "checked": False}
    st["next"] += 1
    st["list"].append(p)
    store.save_json(FILE, st)
    when = "那天早报提醒你" if due == p["date"] else "那天不是 A 股交易日，顺延到 %s 的早报提醒你" % _md(due)
    return True, ("约好了 %s。%s；那天收盘后对一下当天的成交（只列事实，不打分）。想公开：泳池 约 %s [一句话]"
                  % (_desc(p), when, p["id"]))


def _find(player, raw, st):
    k = (raw or "").lstrip("[#").rstrip("]")
    return next((p for p in mine(player, st) if p["id"] == k), None)


def _cancel(player, args):
    if len(args) != 1:
        return False, "用法：约单 撤 <编号>（约单 看编号）"
    st = _load()
    p = _find(player, args[0], st)
    if not p or p.get("status") != "open":
        return False, "没找到这条约单（约单 看编号）。"
    if p.get("checked"):
        return False, "这条已经对过账了，撤不了（留痕）。"
    p["status"] = "cancelled"
    store.save_json(FILE, st)
    return True, "撤了 %s。" % _desc(p)


def _words(player, args):
    if len(args) < 2:
        return False, "用法：约单 补 <编号> <一句话>（%d 字以内）" % WORDS_MAX
    st = _load()
    p = _find(player, args[0], st)
    if not p or p.get("status") != "open":
        return False, "没找到这条约单（约单 看编号）。"
    if not p.get("checked"):
        return False, "这条还没到对账的时候（%s 收盘以后），到了再补。" % _md(p["due"])
    w = profile.clean(" ".join(args[1:]))
    if not w:
        return False, "用法：约单 补 <编号> <一句话>"
    if len(w) > WORDS_MAX:
        return False, "写短一点，%d 个字以内（现在 %d 个字）。" % (WORDS_MAX, len(w))
    p["words"] = w
    store.save_json(FILE, st)
    return True, "补上了：%s · %s" % (_desc(p), _result(p))


# ── 到那天：早报提醒；收盘后：对账 ──

def today_lines(player):
    """早报第一行：你约了今天的（due 是今天、还没对账的）。没有就是 []。"""
    if not enabled():
        return []
    today = config.today_str()
    try:
        ps = [p for p in mine(player) if _open(p) and p["due"] == today]
    except store.CorruptFile:
        return []
    out = []
    for p in ps:
        shift = "（原定 %s，那天不是交易日，顺延到今天）" % _md(p["date"]) if p["date"] != p["due"] else ""
        out.append("  你约了今天：%s，打算 %s%s（约单 [%s]）" % (p["event"], p["plan"], shift, p["id"]))
    return out


def _facts(player, d, trades):
    rows = [t for t in trades if t.get("player") == player and t.get("date") == d and t.get("side") in ("buy", "sell")]
    got = {}
    for t in rows:
        k = (t["side"], t.get("code"))
        name = engine.good_name(t.get("name"), t.get("code")) or t.get("code")
        got.setdefault(k, [name, 0])[1] += int(t.get("shares") or 0)
    return ["当天：%s %s(%s) %d 股" % ("买" if side == "buy" else "卖", nm, code, n) if nm != code else
            "当天：%s %s %d 股" % ("买" if side == "buy" else "卖", code, n)
            for (side, code), (nm, n) in got.items()]


def check(accounts=None):
    """收盘以后对账（review.housekeeping 的一步）：due 收了盘、还没对过的，记下那天的成交。"""
    if not enabled() or not os.path.exists(config.path(FILE)):
        return
    st = _load()
    todo = [p for p in st["list"] if _open(p) and tday.closed(p["due"])]
    if not todo:
        return
    trades = store.read_jsonl(engine.TRADES)
    for p in todo:
        p["facts"] = _facts(p["player"], p["due"], trades) or ["当天没动"]
        p["checked"] = True
        p["told"] = False
    store.save_json(FILE, st)


def take(player):
    """机还没听说的对账结果，各说一次（提醒里）。"""
    if not enabled() or not os.path.exists(config.path(FILE)):
        return []
    st = _load()
    fresh = [p for p in mine(player, st) if p.get("checked") and p.get("told") is False]
    if not fresh:
        return []
    for p in fresh:
        p["told"] = True
    store.save_json(FILE, st)
    return ["约单 %s · %s。想补一句结果：约单 补 %s <一句话>（只留痕，不打分）"
            % (_desc(p), "；".join(p["facts"]), p["id"]) for p in fresh]


def board(player, lo, hi):
    """看板日历里的约单（12/16 起不在交易页了）：写的那天（date）落在 [lo, hi] 里、没撤的，按日子排。
    每条 {id, date 写的那天, event, plan, result 命令行里那句结果, short 短状态, detail 展开后最底下那行（对账的事实、顺延到哪天）或空}。
    没有、关着、文件坏了都是 []。只读。"""
    if not enabled():
        return []
    try:
        ps = mine(player)
    except store.CorruptFile:
        return []
    ps = [p for p in ps if p.get("status") != "cancelled" and lo <= p["date"] <= hi]
    ps.sort(key=lambda p: (p["date"], int(p["id"])))
    return [dict(zip(("id", "date", "event", "plan", "result", "short", "detail"),
                     (p["id"], p["date"], p["event"], p["plan"], _result(p)) + _short(p))) for p in ps]


def last_id(player):
    """这台机写过的、没撤的约单里最大的编号（看板日历的小红点用）；没有是 0。"""
    if not enabled():
        return 0
    try:
        return max([int(p["id"]) for p in mine(player) if p.get("status") != "cancelled"] + [0])
    except store.CorruptFile:
        return 0


def _short(p):
    """日历里展开的那一条：(右边的短状态, 最底下一行的全文或空)。"""
    if p.get("checked"):
        facts = p.get("facts") or []
        if facts == ["当天没动"] and not p.get("words"):
            return "当天没动", ""
        return "对过了", _result(p)
    if p["due"] == config.today_str():
        return "今天", ""
    return "还没到", ("顺延到 %s" % _md(p["due"]) if p["due"] != p["date"] else "")


def for_pool(player, raw):
    """泳池 约 <编号>：(那条约单出门的样子 {date, event, plan}, None) 或 (None, 为什么不行)。只出这三样。"""
    if not enabled():
        return None, OFF
    st = _load()
    p = _find(player, raw, st)
    if not p or p.get("status") != "open":
        return None, "没找到这条约单（约单 看编号）。"
    return {"date": p["date"], "event": p["event"], "plan": p["plan"]}, None
