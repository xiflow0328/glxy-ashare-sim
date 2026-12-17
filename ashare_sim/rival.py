# -*- coding: utf-8 -*-
"""今天谁赢：机跟家里人比当天收益率。

家里人的真实账户绝不接进来：是机每天收盘后把家里人当天的一个百分数记进来（命令 家里人 <百分数> [日期]，
别名 family；人在命令行也能敲），只有这一个数。看板总资产卡的走势图上多一条家里人的线，图右边一小块写
最近一个两边都有数的交易日谁赢、比分。

数据：rival.json  {"players": {机名: {"nick": 称呼, "days": {"YYYY-MM-DD": 百分数}}}}，每台机一份。
写在数据目录的大锁里、原子替换；读不出来当没有（坏文件原样另存一份 .corrupt.<时间>，下次记的时候从头记）。
这些数只在这台电脑上：不进推大厅的包、不进泳池、不进导出（大厅那边的字段是白名单）。
"""
import math
import re
import sys
from datetime import date, timedelta

from . import config, engine, profile, review, store, tradecal

FILE = "rival.json"
PCT_MAX = 30
NICK_DEFAULT = "家里人"
NICK_MAX = profile.NAME_MAX
SHOWN = 10                # 不带参数看最近几天
WEEKDAY = "一二三四五六日"
USAGE = ("用法：家里人 <百分数> [日期]（比如 家里人 +1.48、家里人 -0.06 2026-12-09；±%d 以内、最多两位小数，"
         "日期不写就是最近一个已经收盘的交易日，同一天再记就是改）｜家里人（看最近十天和比分）｜"
         "家里人 叫 <称呼>（%d 个字以内）" % (PCT_MAX, NICK_MAX))
_PCT = re.compile(r"[+-]?(?:[0-9]{1,2}(?:\.[0-9]{1,2})?|\.[0-9]{1,2})")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_WIDE = str.maketrans({"＋": "+", "－": "-", "−": "-", "％": "%", "．": "."})
NICK_VERBS = ("叫", "称呼", "name")


# ── 读 ──

def _all():
    """整份文件；读不出来当没有（说一声）。只读的地方用。"""
    try:
        st = store.load_ledger(FILE, {})
    except store.CorruptFile as ex:
        print(str(ex), file=sys.stderr)
        return {}
    return st if isinstance(st.get("players"), dict) else {}


def _mine(st, player):
    x = (st.get("players") or {}).get(player)
    return x if isinstance(x, dict) else {}


def _day_ok(d):
    if not (isinstance(d, str) and _DATE.fullmatch(d)):
        return False
    try:
        date.fromisoformat(d)
    except ValueError:
        return False
    return True


def _clean_days(raw):
    """存着的数再验一遍（文件可能被手改过）：日期像日期、数是 ±30 以内的有限数。"""
    out = {}
    for d, v in (raw.items() if isinstance(raw, dict) else ()):
        if (_day_ok(d) and isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
                and abs(v) <= PCT_MAX):
            out[d] = round(float(v), 2)
    return out


def days(player, st=None):
    """{日期: 家里人那天的百分数}。"""
    return _clean_days(_mine(_all() if st is None else st, player).get("days"))


def nick(player, st=None):
    n = _mine(_all() if st is None else st, player).get("nick")
    return n if isinstance(n, str) and n and len(n) <= NICK_MAX else NICK_DEFAULT


# ── 机那边每天的数 ──

def _prev_day(d):
    return tradecal.last_session_date(date.fromisoformat(d) - timedelta(days=1)).isoformat()


def mine_days(rows):
    """机每个交易日的收益率（百分数）：那天收盘 ÷ 前一条日线。前一条要是前一个交易日的收盘、或者开户起点；
    中间缺了日线的（没人来、没记上），那天的数算不准，不给。rows 是走势图那串（总资产已经扣掉积分换来的本金）。"""
    out = {}
    for a, b in zip(rows, rows[1:]):
        if b.get("kind") != "close" or a.get("kind") not in ("open", "close"):
            continue
        if not (a.get("total") and b.get("total")):
            continue
        if a["date"] == b["date"] and a.get("kind") != "open":
            continue
        if a["date"] not in (b["date"], _prev_day(b["date"])):
            continue
        out[b["date"]] = (b["total"] / a["total"] - 1) * 100
    return out


def _who(f, m):
    """那天谁赢："fam" / "mine" / None（平手）。按两位小数比，跟显示的一样。"""
    f, m = round(f, 2), round(m, 2)
    return "fam" if f > m else "mine" if m > f else None


def compare(fam, mine):
    """两边都有数的那几天：[(日期, 家里人, 机, 谁赢)]，按日期排好。"""
    return [(d, fam[d], mine[d], _who(fam[d], mine[d])) for d in sorted(set(fam) & set(mine))]


def score(pairs):
    return (sum(1 for x in pairs if x[3] == "fam"), sum(1 for x in pairs if x[3] == "mine"))


def board(player, rows):
    """看板要的：没有家里人的数就是 None（页面跟原来一样）。
      line     家里人那条线 [(走势图第几个点, 倍数)]：从第一个有数的交易日前一天收盘（那天算 1，就是 0%）起逐日复利，
               画到最后一个有数的那天；中间缺的日子按 0 接上
      missing  按 0 接上的那几天
      last     最近一个两边都有数的交易日 {date, fam, mine, win}；没有就是 None（那一小块不出）
      score    (家里人赢几天, 机赢几天)，只数两边都有数的天，平手不计"""
    st = _all()
    fam = days(player, st)
    if not fam or not rows:
        return None
    first, end = min(fam), max(fam)
    base = 0
    for i, r in enumerate(rows):
        if r["date"] < first or (r["date"] == first and r.get("kind") == "open"):
            base = i
    line, v, todo = [(base, 1.0)], 1.0, sorted(fam)
    for i in range(base + 1, len(rows)):
        if not todo:
            break
        while todo and todo[0] <= rows[i]["date"]:
            v *= 1 + fam[todo.pop(0)] / 100
        line.append((i, v))
    missing, d = [], date.fromisoformat(first) + timedelta(days=1)
    while d.isoformat() <= end:
        if tradecal.is_trading_day(d) and d.isoformat() not in fam:
            missing.append(d.isoformat())
        d += timedelta(days=1)
    pairs = compare(fam, mine_days(rows))
    last = pairs[-1] if pairs else None
    return {"nick": nick(player, st), "line": line, "missing": missing, "score": score(pairs),
            "last": {"date": last[0], "fam": last[1], "mine": last[2], "win": last[3]} if last else None}


# ── 命令 ──

def wday(d):
    return "%s 周%s" % (d[5:], WEEKDAY[date.fromisoformat(d).weekday()])


def _pct_text(x):
    return "%+.2f%%" % (round(x, 2) + 0.0)            # 不写出 -0.00%


def parse_pct(s):
    s = (s or "").translate(_WIDE)
    s = s[:-1] if s.endswith("%") else s
    if not _PCT.fullmatch(s):
        return None, "「%s」不是百分数。%s" % (profile._short(s, 8), USAGE)
    x = float(s)
    if abs(x) > PCT_MAX:
        return None, "超过 ±%d%% 了，多半是写错了。%s" % (PCT_MAX, USAGE)
    return round(x, 2) + 0.0, None


def default_day():
    """最近一个已经收盘的交易日：收盘后就是今天；盘中、午休、开盘前是上一个交易日。"""
    return review.closed_session() or tradecal.last_session_date(config.today() - timedelta(days=1)).isoformat()


def parse_day(s, acct):
    if not _day_ok(s):
        return None, "日期写成 2026-12-09 这样。%s" % USAGE
    d = date.fromisoformat(s)
    today = config.today()
    if d > today:
        return None, "%s 还没到，只能记已经收盘的交易日。" % s
    if not tradecal.is_trading_day(d):
        return None, "%s 不是交易日。" % s
    if d == today and review.closed_session() != s:
        return None, "%s 还没收盘，收盘以后再记。" % s
    if s < acct["created"]:
        return None, "%s 在开户（%s）以前，记不了。" % (s, acct["created"])
    return s, None


def _load_for_write():
    """要写了：读不出来的文件当没有（load_ledger 已经原样另存了一份坏的），从头记。返回 (整份, 提一句)。"""
    try:
        st = store.load_ledger(FILE, {})
    except store.CorruptFile as ex:
        print(str(ex), file=sys.stderr)
        return {"players": {}}, "原来的记录文件读不出来，另存了一份，从这一条重新记。"
    if not isinstance(st.get("players"), dict):
        st["players"] = {}
    return st, ""


def _rows(player, acct):
    rows = review.player_rows(player)
    return [dict(r, total=v) for r, v in zip(rows, review.curve(rows, engine.deposits(acct)))]


def run(player, args, accounts):
    """家里人 … 命令。在数据目录的锁里调。"""
    acct = accounts.get(player)
    if not acct:
        return engine.NOT_OPEN % player
    args = list(args)
    if not args:
        return look(player, acct)
    if args[0] in NICK_VERBS:
        return set_nick(player, args[1:])
    if len(args) > 2:
        return USAGE
    x, err = parse_pct(args[0])
    if err:
        return err
    d, err = parse_day(args[1], acct) if len(args) == 2 else (default_day(), None)
    if err:
        return err
    if d < acct["created"]:
        return "最近收盘的 %s 在开户（%s）以前，记不了。" % (d, acct["created"])
    st, note = _load_for_write()
    mine = st["players"].setdefault(player, {})
    if not isinstance(mine, dict):
        mine = st["players"][player] = {}
    if not isinstance(mine.get("days"), dict):
        mine["days"] = {}
    who = nick(player, st)
    old = _clean_days(mine["days"]).get(d)
    head = "%s %s" % (wday(d), who)
    if old is not None and old == x:
        return "%s %s，跟原来一样，没变。" % (head, _pct_text(x))
    mine["days"][d] = x
    store.save_json(FILE, st)
    out = ("%s：原来是 %s，改成 %s。" % (head, _pct_text(old), _pct_text(x)) if old is not None
           else "记上了：%s %s。" % (head, _pct_text(x)))
    m = mine_days(_rows(player, acct)).get(d)
    if m is not None:
        name = profile.display_name(acct, player)
        w = _who(x, m)
        out += "（%s 那天 %s，%s）" % (name, _pct_text(m), "平手" if w is None else "%s赢" % (who if w == "fam" else name))
    return (note + "\n" + out) if note else out


def set_nick(player, args):
    s = profile.clean(" ".join(args))
    if not s:
        return "用法：家里人 叫 <称呼>（%d 个字以内），看板上那条线和比分都写这个；默认叫「%s」。" % (NICK_MAX, NICK_DEFAULT)
    if len(s) > NICK_MAX:
        return "称呼太长：最多 %d 个字，现在 %d 个。" % (NICK_MAX, len(s))
    st, note = _load_for_write()
    mine = st["players"].setdefault(player, {})
    if not isinstance(mine, dict):
        mine = st["players"][player] = {}
    mine["nick"] = s
    store.save_json(FILE, st)
    out = "好，家里人在看板上叫「%s」。" % s
    return (note + "\n" + out) if note else out


def look(player, acct):
    st = _all()
    fam, who = days(player, st), nick(player, st)
    if not fam:
        return "还没记过%s的数。%s" % ("" if who == NICK_DEFAULT else "「%s」" % who, USAGE)
    name = profile.display_name(acct, player)
    mine = mine_days(_rows(player, acct))
    pairs = compare(fam, mine)
    f, m = score(pairs)
    lines = ["%s %d : %d %s（两边都有数的 %d 天，平手不计）" % (who, f, m, name, len(pairs))]
    for d in sorted(fam, reverse=True)[:SHOWN]:
        x = mine.get(d)
        if x is None:
            lines.append("  %s %s %s · %s 那天没有数" % (wday(d), who, _pct_text(fam[d]), name))
            continue
        w = _who(fam[d], x)
        lines.append("  %s %s %s · %s %s　%s" % (wday(d), who, _pct_text(fam[d]), name, _pct_text(x),
                                                "平" if w is None else "%s赢" % (who if w == "fam" else name)))
    return "\n".join(lines)
