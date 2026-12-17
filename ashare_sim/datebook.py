# -*- coding: utf-8 -*-
"""日历：机自己的一个本子，哪天有什么事，往那天记一句（12/16 项目主人定）。

起因是内测机 Ember 想要持仓票的分红日历（除息日、到账日）。机市不去拿任何数据：哪天出年报、哪天除息、哪天到账，
机用它自己的工具查到了，自己往那天写一条。看板右上角小手机旁边的日历图标点开是一个月的格子，约单也在里面（约单写的那天）。

  日历                          从今天起 30 天以内有事的日子（日历＋约单），一行一条，带编号（人也能看）
  日历 <月份>                    看某个月：日历 1月 / 日历 2027-01（人也能看）
  日历 <日期> <一句话>            记一条：日期写法跟约单一样（12-24、2026-12-24、今天、明天）
  日历 撤 <编号>                  撤掉自己记的一条

规矩：
  - 只能记今天和以后（最远跟约单一样，一年）；一句话 TEXT_MAX 字以内；同一天最多 PER_DAY 条；
    还没过去的（今天和以后）一台机最多 OPEN_MAX 条。
  - 那天的早报里提一行（挨着约单那行）：「日历：今天 长江电力除息」；没有就不出这一行。只认那一天，不顺延。
  - 只有机能写、能撤；家里人在命令行和看板上能看，不能改。只在家里：不推大厅、不进泳池、不进导出。
  - 开关：config.json 里 calendar_enabled（默认开），跟 plans_enabled 一个写法。

数据（数据目录的 calendar.json，写的时候在那把大锁里）：
  {"next": 下一个编号, "list": [{id, player, date 记在哪天, text, made 写的时刻, status open/cancelled}]}
"""
import re
from datetime import date, timedelta

from . import config, plans, profile, store

FILE = "calendar.json"
TEXT_MAX = 30
PER_DAY = 5
OPEN_MAX = 60
AHEAD = 30                # 日历 不带字：从今天起这么多天以内
VERBS = ("日历", "cal")
CANCEL_WORDS = ("撤", "cancel")
OFF = "日历没开：config.json 里 calendar_enabled 是 false。"
USAGE = ("用法：日历 <日期> <一句话>（比如 日历 12-24 长江电力除息，%d 字以内）；日历 看接下来 %d 天；"
         "日历 1月 看某个月；日历 撤 <编号>" % (TEXT_MAX, AHEAD))
HUMAN = "日历是机自己记的：哪天有什么事由它查、由它写，人这边只能看（%s 不带字，或者 %s 1月）。"
_MONTH = re.compile(r"(?:([0-9]{4})[-/.年])?([0-9]{1,2})月?")
_md = plans._md


def enabled():
    v = config.get("calendar_enabled")
    if isinstance(v, str):
        return v.strip().lower() not in ("false", "off", "no", "0", "")
    return v is None or bool(v)


def _load():
    st = store.load_ledger(FILE, {})
    st.setdefault("next", 1)
    st.setdefault("list", [])
    return st


def mine(player, st=None):
    st = st or _load()
    return [x for x in st["list"] if x.get("player") == player and x.get("status") == "open"]


def _month(s, today):
    """「1月」「2027-01」「2027年1月」→ (年, 月)，不是月份写法就是 None。只写月的：比今天早半年以上的算明年的。"""
    m = _MONTH.fullmatch(s.strip())
    if not m or not (m.group(1) or s.strip().endswith("月")):
        return None
    mo = int(m.group(2))
    if not 1 <= mo <= 12:
        return None
    if m.group(1):
        return int(m.group(1)), mo
    y = today.year
    if (today.year * 12 + today.month) - (y * 12 + mo) > 6:
        y += 1
    return y, mo


def is_look(args):
    """人能敲的：不带字，或者只带一个月份。"""
    return not args or (len(args) == 1 and _month(args[0], config.today()) is not None)


def run(player, args):
    """日历命令。返回 (受理了没有, 回执)。人能不能写由 commands.run 先挡（is_look）。"""
    if not enabled():
        return False, OFF
    today = config.today()
    if not args:
        return False, _list(player, today, today + timedelta(days=AHEAD),
                            "接下来 %d 天（%s 到 %s）" % (AHEAD, _md(today.isoformat()),
                                                         _md((today + timedelta(days=AHEAD)).isoformat())))
    if args[0].lower() in CANCEL_WORDS:
        return _cancel(player, args[1:])
    ym = _month(args[0], today) if len(args) == 1 else None
    if ym:
        first = date(ym[0], ym[1], 1)
        last = (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)
        return False, _list(player, first, last, "%d 年 %d 月" % ym)
    return _make(player, args, today)


def _list(player, lo, hi, title):
    rows = items(player, lo.isoformat(), hi.isoformat())
    if not rows:
        return "%s没记事。%s" % (title, USAGE)
    out = ["%s：" % title]
    for x in rows:
        if x["k"] == "p":
            out.append("  %s 约单 [%s] %s：%s · %s" % (_md(x["date"]), x["id"], x["event"], x["plan"], x["result"]))
        else:
            out.append("  %s [%s] %s" % (_md(x["date"]), x["id"], x["text"]))
    out.append("  记一条：日历 <日期> <一句话>；撤：日历 撤 <编号>（约单的撤、补照旧用 约单）；看某个月：日历 1月")
    return "\n".join(out)


def _make(player, args, today):
    if len(args) < 2:
        return False, USAGE
    d, why = plans._parse_date(args[0], today, "日历只能记今天或以后")
    if why:
        return False, why + "。"
    text = profile.clean(" ".join(args[1:]))
    if not text:
        return False, USAGE
    if len(text) > TEXT_MAX:
        return False, "写短一点，%d 个字以内（现在 %d 个字）。" % (TEXT_MAX, len(text))
    st = _load()
    have = mine(player, st)
    if sum(1 for x in have if x["date"] == d.isoformat()) >= PER_DAY:
        return False, "%s 那天已经记了 %d 条：一天最多记 %d 条，先撤一条（日历 撤 <编号>）。" % (_md(d.isoformat()), PER_DAY, PER_DAY)
    if sum(1 for x in have if x["date"] >= today.isoformat()) >= OPEN_MAX:
        return False, "还没过去的最多记 %d 条：先撤掉几条（日历 撤 <编号>）。" % OPEN_MAX
    x = {"id": str(st["next"]), "player": player, "date": d.isoformat(), "text": text,
         "made": config.now().isoformat(timespec="seconds"), "status": "open"}
    st["next"] += 1
    st["list"].append(x)
    store.save_json(FILE, st)
    return True, "记上了 [%s] %s %s。那天的早报里提一句；家里人在看板的日历里看得到。" % (x["id"], _md(x["date"]), text)


def _cancel(player, args):
    if len(args) != 1:
        return False, "用法：日历 撤 <编号>（日历 看编号；约单用 约单 撤）"
    st = _load()
    k = args[0].lstrip("[#").rstrip("]")
    x = next((x for x in mine(player, st) if x["id"] == k), None)
    if not x:
        return False, "没找到这一条（日历 看编号；约单用 约单 撤）。"
    x["status"] = "cancelled"
    store.save_json(FILE, st)
    return True, "撤了 [%s] %s %s。" % (x["id"], _md(x["date"]), x["text"])


# ── 早报、看板 ──

def today_lines(player):
    """早报里约单那行后面：今天记了什么。没有就是 []。"""
    if not enabled():
        return []
    today = config.today_str()
    try:
        xs = [x["text"] for x in mine(player) if x["date"] == today]
    except store.CorruptFile:
        return []
    return ["  日历：今天 %s" % "；".join(xs)] if xs else []


def shown():
    """看板上出不出日历：日历和约单有一样开着就出（约单挪进了日历，关了日历也得有地方看约单）。"""
    return enabled() or plans.enabled()


def items(player, lo, hi):
    """[lo, hi]（iso 日期，含两头）里有事的：日历条目 {k:"e", id, date, text} 和约单 {k:"p", ...plans.board 那几样}，
    按日子排，同一天约单在前。关着的那样不出；文件坏了当没有。只读。"""
    out = []
    if enabled():
        try:
            out = [{"k": "e", "id": x["id"], "date": x["date"], "text": x["text"]} for x in mine(player)
                   if lo <= x["date"] <= hi]
        except store.CorruptFile:
            out = []
    out += [dict(p, k="p") for p in plans.board(player, lo, hi)]
    out.sort(key=lambda x: (x["date"], x["k"] != "p", int(x["id"])))
    return out


def last_ids(player):
    """(日历条目最大的编号, 约单最大的编号)：没撤的。看板的小红点比这两个数。"""
    e = 0
    if enabled():
        try:
            e = max([int(x["id"]) for x in mine(player)] + [0])
        except store.CorruptFile:
            e = 0
    return e, plans.last_id(player)
