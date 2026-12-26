# -*- coding: utf-8 -*-
"""看盘命令：板块、概念、K线。只读外部行情，跟账户无关。

取数走 config.boards()（feeds/base.py 的 BoardSource，默认 feeds/tencent_boards.py），这里只管缓存、校验和回执。
  · 缓存放数据目录的 board_cache.json（K线单放 kline_cache.json，一只票一条）；设了共用目录（config.shared_dir()）
    就放那里，几张桌共用。写的时候拿一把小锁（.board_cache.lock / .kline_cache.lock）、锁里重读一遍再并进去、
    原子替换；读不加锁。出门不在锁里。
  · 有效期按交易时段算（见 _rank_ttl 等），用的是 config.now()（测试换假时钟就能控制）。
  · 失败也记一笔，FAIL_TTL 秒内不再出门，直接说取不到——行情源挂了的时候几台机一起来问不会一起干等。
  · 出错只回一句人话（带出错的种类，不带路径、不带异常原文）；托管口径（config.hide_paths()）下原文写标准错误。
  · 这些命令在 commands.run 里放在数据目录那把大锁外面跑（见 commands.OUTSIDE_LOCK），出门再慢也卡不住别人下单。
程序里不拿任何具体股票或板块当例子、当默认值：用法里只写「板块名」「代码」这种占位词。
"""
import os
import re
import sys
from datetime import datetime, timedelta

from . import config, rules, store, tradecal
from .feeds.base import INDEX_SH

CACHE = "board_cache.json"
LOCK = ".board_cache.lock"
KLINE_CACHE = "kline_cache.json"
KLINE_LOCK = ".kline_cache.lock"
FAIL_TTL = 30
TOP_N = 5
MEMBERS_MAX = 20
NAME_MAX = 20
CANDIDATES_MAX = 8
KIND_LABEL = {"hy": "申万一级", "hy2": "申万二级", "gn": "概念"}
LOOKUP_ORDER = ("hy", "hy2", "gn")

UNAVAILABLE = "%s暂时取不到（%s），稍后再试。"      # 前一个 %s 是敲的哪个命令：板块行情 / 概念行情 / K线
OFF = "这张桌没开板块、概念和 K 线（board_feed 是 off），这几个命令不出门。"
SECTOR_USAGE = ("用法：板块（今天的行业板块榜）｜板块 板块名 [只数]（这个板块里涨得最多和跌得最多的票，"
                "只数 1 到 %d，默认 %d）" % (MEMBERS_MAX, TOP_N))
NAME_RULE = "板块名最长 %d 个字，只能是汉字、字母、数字和 ()（）·-+ 这几个符号。" % NAME_MAX
CONCEPT_WIDE = 30          # 概念榜两头各要 30 个，滤掉机械分组以后还够前 5
CONCEPT_SHOW = 12
CONCEPT_USAGE = "用法：概念（今天的概念板块榜）｜概念 代码（这只票属于哪些行业和概念）"
CODE_RULE = "代码写成 6 位数字。"
INDEX_NOTE = "%s 是指数，查不了所属板块；看板块用：板块、概念。"
KLINE_SHOW = 5
KLINE_MAX = 60
KLINE_FETCH = 80           # 一次要 80 根：最多给 60 根，加上算 20 日均线和第一根涨跌要的前几天，一份缓存够用
INDEX_FETCH = 320          # 上证日 K 多要些（一年多）：缺的上证点位事后补，看盘来源关了几个月再开也得够得着（见 index_fill）
KLINE_USAGE = "用法：K线 代码 [根数]（最近几根日线，前复权，默认 %d 根、最多 %d 根）" % (KLINE_SHOW, KLINE_MAX)
KLINE_INDEX = "%s 是指数，K线查不了。"
MINUTE_TTL = 300
_HHMM = re.compile(r"(?:0[0-9]|1[0-9]|2[0-3])[0-5][0-9]")
KLINE_DAY = ("日", "日线", "日k", "day", "d", "daily")
KLINE_ONLY_DAY = "现在只有日线。" + KLINE_USAGE
_OTHER_PERIOD = re.compile(r"周|月|年|分|时|week|month|year|min|hour|^\d*[wmhy]$")
# 不是题材、是按行情或制度机械分组的「概念」（昨日涨停、季报预增、融资融券、指数成分……）：不进概念榜，
# 也不列在一只票的概念里。这些是筛掉用的词，不是例子。跟大厅同一张表。
_PSEUDO_GN = re.compile(r"昨日|季报|年报|中报|快报|预增|预盈|扭亏|解禁|龙头股|高换手|涨停|跌停|连板|"
                        r"破净|破发|融资融券|融券|沪股通|深股通|港股通|MSCI|富时|标普|AH股|"
                        r"^上证\d|沪深300|中证\d|深成|重仓|持股|送转")
# 板块名里允许的字：汉字字母数字（\w），罗马数字（申万二级的「Ⅱ」），几个括号和连接号
_NAME_OK = re.compile(r"[\wⅠ-ⅿ()（）·\-+]+")


_WHY = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,40}")


class Unavailable(Exception):
    """取不到。消息是出错的种类（异常类名），可以放进回执。"""


class Off(Exception):
    """board_feed 是 off。"""


# ── 缓存 ──

def _paths(name=CACHE, lock=LOCK):
    shared = config.shared_dir()
    if shared:
        return os.path.join(shared, name), os.path.join(shared, lock)
    return config.path(name), config.path(lock)


def _ts():
    return config.now().timestamp()


def _log(key, e):
    if config.hide_paths():
        print("板块行情出错（%s）：%s: %s" % (key, type(e).__name__, e), file=sys.stderr)


def _write(key, entry, files):
    cpath, lpath = _paths(*files)
    try:
        with store.FileLock(path=lpath):
            cache = store.load_json_at(cpath, {})
            if not isinstance(cache, dict):
                cache = {}
            cache[key] = entry
            t = entry["_ts"]
            cache = {k: v for k, v in cache.items() if isinstance(v, dict)
                     and t - v.get("_ts", 0) < max(v.get("ttl") or 0, FAIL_TTL) + 86400}
            store.save_json_at(cpath, cache)
    except OSError as e:          # 缓存写不进去不耽误这次回执
        _log("cache", e)


def _source():
    try:
        src = config.boards()
    except Exception as e:
        _log("board_feed", e)
        raise Unavailable(type(e).__name__)
    if src is None:
        raise Off()
    return src


def cached(key, ttl_fn, fetch, files=(CACHE, LOCK)):
    """读缓存；没有或过期了才出门。返回 (数据, 取数时刻的时间戳)。取不到抛 Unavailable，没开抛 Off。"""
    cpath, _ = _paths(*files)
    t = _ts()
    cache = store.load_json_at(cpath, {})
    hit = cache.get(key) if isinstance(cache, dict) else None
    if isinstance(hit, dict):
        age = t - hit.get("_ts", 0)
        if "data" in hit and 0 <= age < (hit.get("ttl") or 0):
            return hit["data"], hit["_ts"]
        if hit.get("fail") and 0 <= age < FAIL_TTL:
            why = hit.get("why")         # 共用目录里的文件别人也写得到：只认像异常类名的一个词
            raise Unavailable(why if isinstance(why, str) and _WHY.fullmatch(why) else "Error")
    src = _source()
    try:
        data = fetch(src)
    except Exception as e:
        _log(key, e)
        _write(key, {"_ts": t, "fail": True, "why": type(e).__name__}, files)
        raise Unavailable(type(e).__name__)
    _write(key, {"_ts": t, "ttl": ttl_fn(), "data": data}, files)
    return data, t


def expire(key, files=(CACHE, LOCK)):
    """让缓存里这条立刻过期（数据留着，下次照样出门去取）。用在：收盘后取到的日 K 还没更新到当天——
    照 _kline_ttl 它会一直新鲜到下个交易日 9:30，当晚就再也不去取了。"""
    cpath, _ = _paths(*files)
    cache = store.load_json_at(cpath, {})
    hit = cache.get(key) if isinstance(cache, dict) else None
    if isinstance(hit, dict) and "data" in hit and hit.get("ttl"):
        _write(key, dict(hit, ttl=0), files)


WHAT_SECTOR, WHAT_CONCEPT, WHAT_KLINE = "板块行情", "概念行情", "K线"


def guard(what, fn, *args):
    """跑一个看盘命令：取不到、没开、任何意外都只回一句话。what 是敲的哪个命令（回执里说取不到的是什么）。"""
    try:
        return fn(*args)
    except Off:
        return OFF
    except Unavailable as e:
        return UNAVAILABLE % (what, str(e) or "Error")
    except Exception as e:
        _log("command", e)
        return UNAVAILABLE % (what, type(e).__name__)


# ── 有效期 ──

def _rank_ttl():
    """板块榜、成分股：盘中 60 秒；开盘前、午休 5 分钟；刚收盘那十分钟 2 分钟（数还在落定）；其余 30 分钟。"""
    t = config.now()
    st = tradecal.session_state(t)
    if st in ("am", "pm"):
        return 60
    if st in ("pre", "noon"):
        return 300
    if tradecal.is_trading_day(t.date()) and t.hour == 15 and t.minute < 10:
        return 120
    return 1800


def _kline_ttl():
    """日线：盘中 3 分钟；午休、开盘前缓存到下一次开盘；刚收盘那十分钟 2 分钟；收盘后缓存到下一个交易日 9:30。"""
    t = config.now()
    st = tradecal.session_state(t)
    if st in ("am", "pm"):
        return 180
    at = lambda d, h, m: datetime(d.year, d.month, d.day, h, m, tzinfo=config.CST)      # noqa: E731
    if st == "noon":
        return max(60, int((at(t, 13, 0) - t).total_seconds()))
    if st == "pre":
        return max(60, int((at(t, 9, 30) - t).total_seconds()))
    if tradecal.is_trading_day(t.date()) and t.hour == 15 and t.minute < 10:
        return 120
    return max(300, int((at(tradecal.next_trading_day(t.date()), 9, 30) - t).total_seconds()))


def _names_ttl():
    return 12 * 3600          # 板块名单一天也变不了几个


# ── 回执里的小零件 ──

def when(ts):
    """取数时刻 → 「12-07 盘中 10:00」「12-07 午休」「12-04 收盘」。"""
    t = datetime.fromtimestamp(ts, config.CST)
    st = tradecal.session_state(t)
    if st in ("am", "pm"):
        return "%s 盘中 %s" % (t.strftime("%m-%d"), t.strftime("%H:%M"))
    if st == "noon":
        return "%s 午休" % t.strftime("%m-%d")
    d = t.date() - timedelta(days=1) if st == "pre" else t.date()
    return "%s 收盘" % tradecal.last_session_date(d).strftime("%m-%d")


def px(code, v):
    """ETF 报价三位小数，股票两位。"""
    return "%.*f" % (3 if code[:1] in "15" else 2, v)


def money(yuan):
    if yuan >= 1e12:
        return "%.2f万亿" % (yuan / 1e12)
    if yuan >= 1e8:
        return "%.2f亿" % (yuan / 1e8)
    return "%.0f万" % (yuan / 1e4)


def turnover(yuan):
    """两市成交额：一万亿以上写万亿（两位小数），不到写整数亿。"""
    return "%.2f万亿" % (yuan / 1e12) if yuan >= 1e12 else "%.0f亿" % (yuan / 1e8)


def _pct_list(rows):
    return " ".join("%s%+.2f%%" % (r["name"], r["pct"]) for r in rows)


def _count(a, hi):
    if not (a.isascii() and a.isdigit()):
        return None
    n = int(a)
    return n if 1 <= n <= hi else None


def valid_name(name):
    return 0 < len(name) <= NAME_MAX and bool(_NAME_OK.fullmatch(name)) and "_" not in name


# ── 板块 ──

def sector(args):
    if args and args[0].lower() in ("概念", "gn", "concept"):
        return concept(args[1:]) if len(args) == 1 else CONCEPT_USAGE
    if not args or args[0].lower() in ("行业", "hy"):
        if len(args) > 1:
            return SECTOR_USAGE
        return guard(WHAT_SECTOR, _rank_text)
    if len(args) > 2:
        return SECTOR_USAGE
    n = TOP_N
    if len(args) == 2:
        n = _count(args[1], MEMBERS_MAX)
        if n is None:
            return SECTOR_USAGE
    if not valid_name(args[0]):
        return NAME_RULE + "\n" + SECTOR_USAGE
    return guard(WHAT_SECTOR, _members_text, args[0], n)


def _clean_boards(rows):
    out = []
    for r in rows or []:
        try:
            out.append({"code": str(r["code"]), "name": str(r["name"]), "pct": float(r["pct"])})
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _fetch_rank(src):
    amount, rank, err = None, None, None
    try:
        amount = float(src.turnover()["amount"])
    except Exception as e:
        _log("turnover", e)
        err = e
    try:
        r = src.board_rank("hy", TOP_N)
        rank = {"top": _clean_boards(r["top"])[:TOP_N], "bottom": _clean_boards(r["bottom"])[:TOP_N]}
        if not rank["top"]:
            rank = None
    except Exception as e:
        _log("rank", e)
        err = e
    if amount is None and rank is None:
        raise err or ValueError("板块榜是空的")
    return {"amount": amount, "rank": rank}


def _rank_text():
    d, ts = cached("rank:hy", _rank_ttl, _fetch_rank)
    lines = ["行业板块（%s · %s）" % (when(ts), KIND_LABEL["hy"])]
    lines.append("  两市成交 " + (turnover(d["amount"]) if d.get("amount") is not None else "取不到"))
    if d.get("rank"):
        lines.append("  领涨 " + _pct_list(d["rank"]["top"]))
        lines.append("  领跌 " + _pct_list(d["rank"]["bottom"]))
    else:
        lines.append("  行业板块 取不到")
    return "\n".join(lines)


def _names(kind):
    def fetch(src):
        out = []
        for r in src.board_names(kind) or []:
            try:
                out.append({"code": str(r["code"]), "name": str(r["name"])})
            except (KeyError, TypeError):
                continue
        return out
    return cached("names:" + kind, _names_ttl, fetch)[0]


def resolve(name):
    """板块名 → (板块代码, 种类, 正式名称)；找不到或不止一个时返回 (None, None, 一句说明)。
    先找一模一样的（申万一级、二级、概念依次找，找到就不往下翻）；都没有再看名字里带这几个字的，只有一个就用它。"""
    low, cands = name.lower(), []
    for kind in LOOKUP_ORDER:
        rows = _names(kind)
        for r in rows:
            if r["name"] == name:
                return r["code"], kind, r["name"]
        cands += [(r, kind) for r in rows if low in r["name"].lower()]
    seen, uniq = set(), []
    for r, kind in cands:
        if r["name"] not in seen:
            seen.add(r["name"])
            uniq.append((r, kind))
    if len(uniq) == 1:
        r, kind = uniq[0]
        return r["code"], kind, r["name"]
    if not uniq:
        return None, None, "没找到「%s」这个板块（行业和概念都找过了）。看今天的板块榜：板块" % name
    shown = "、".join(r["name"] for r, _k in uniq[:CANDIDATES_MAX])
    more = "…" if len(uniq) > CANDIDATES_MAX else ""
    return None, None, "名字里带「%s」的板块有 %d 个：%s%s。写全名再查一次。" % (name, len(uniq), shown, more)


def _clean_stocks(rows):
    out = []
    for r in rows or []:
        try:
            code = str(r["code"])
            if not (len(code) == 6 and code.isascii() and code.isdigit()):
                continue
            out.append({"code": code, "name": str(r["name"]), "price": float(r["price"]),
                        "pct": float(r["pct"]), "amount": float(r["amount"])})
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _stock_line(m):
    return "    %s(%s) %s %+.2f%% 成交%s" % (m["name"], m["code"], px(m["code"], m["price"]), m["pct"],
                                         money(m["amount"]))


def _members_text(name, n):
    code, kind, label = resolve(name)
    if code is None:
        return label

    def fetch(src):
        r = src.board_members(code, n)
        return {"total": int(r.get("total") or 0), "top": _clean_stocks(r.get("top"))[:n],
                "bottom": _clean_stocks(r.get("bottom"))[:n]}
    d, ts = cached("members:%s:%d" % (code, n), _rank_ttl, fetch)
    total = d["total"] or len({m["code"] for m in d["top"] + d["bottom"]})
    lines = ["%s（%s · 共 %d 只 · %s）" % (label, KIND_LABEL[kind], total, when(ts))]
    if not d["top"]:
        lines.append("  这个板块现在没有成分股的行情。")
    elif total <= 2 * n:
        rows, seen = [], set()
        for m in d["top"] + list(reversed(d["bottom"])):
            if m["code"] not in seen:
                seen.add(m["code"])
                rows.append(m)
        rows.sort(key=lambda m: -m["pct"])
        lines.append("  全部 %d 只，按涨跌幅：" % len(rows))
        lines += [_stock_line(m) for m in rows]
    else:
        lines.append("  涨幅前 %d：" % len(d["top"]))
        lines += [_stock_line(m) for m in d["top"]]
        lines.append("  跌幅前 %d：" % len(d["bottom"]))
        lines += [_stock_line(m) for m in d["bottom"]]
    return "\n".join(lines)


# ── 概念 ──

def stock_code(arg):
    """机写的代码 → (6 位代码, None)；不行就 (None, 一句说明)。sh/sz 前缀照 quote 的规矩去掉，前缀跟代码对不上的是指数。"""
    low = arg.strip().lower()
    c = rules.norm_code(arg)
    if not (len(c) == 6 and c.isascii() and c.isdigit()):
        return None, CODE_RULE
    if low[:2] in ("sh", "sz") and rules.exchange_of(c) != low[:2]:
        return None, INDEX_NOTE % arg
    return c, None


def concept(args):
    if not args:
        return guard(WHAT_CONCEPT, _concept_rank_text)
    if len(args) > 1:
        return CONCEPT_USAGE
    code, err = stock_code(args[0])
    if err:
        return err + "\n" + CONCEPT_USAGE if err == CODE_RULE else err
    return guard(WHAT_CONCEPT, _plates_text, code)


def _fetch_concept_rank(src):
    r = src.board_rank("gn", CONCEPT_WIDE)
    rows = {}
    for b in _clean_boards(r["top"]) + _clean_boards(r["bottom"]):
        if not _PSEUDO_GN.search(b["name"]):
            rows[b["name"]] = b
    rows = sorted(rows.values(), key=lambda b: -b["pct"])
    if not rows:
        raise ValueError("概念榜是空的")
    return {"top": rows[:TOP_N], "bottom": list(reversed(rows))[:TOP_N]}


def _concept_rank_text():
    d, ts = cached("rank:gn", _rank_ttl, _fetch_concept_rank)
    return "\n".join(["概念板块（%s）" % when(ts), "  领涨 " + _pct_list(d["top"]),
                      "  领跌 " + _pct_list(d["bottom"])])


def _fetch_plates(code):
    def fetch(src):
        r = src.stock_plates(code)
        if r is None:
            return {"none": True}
        names = lambda k: [str(x) for x in (r.get(k) or []) if str(x).strip()]      # noqa: E731
        return {"name": str(r.get("name") or ""), "industry": names("industry"),
                "concept": [x for x in names("concept") if not _PSEUDO_GN.search(x)]}
    return fetch


def _plates_text(code):
    d, _ts = cached("plates:" + code, _names_ttl, _fetch_plates(code))
    if d.get("none"):
        return "查无此代码：%s" % code
    lines = ["%s 所属板块" % ("%s(%s)" % (d["name"], code) if d["name"] else code)]
    if d["industry"]:
        lines.append("  行业 " + " / ".join(d["industry"]))
    if d["concept"]:
        gn = d["concept"]
        more = "（等 %d 个）" % len(gn) if len(gn) > CONCEPT_SHOW else ""
        lines.append("  概念 " + "、".join(gn[:CONCEPT_SHOW]) + more)
    return "\n".join(lines)


# ── K线 ──

def kline(args):
    if not args:
        return KLINE_USAGE
    code, err = stock_code(args[0])
    if err:
        if err == CODE_RULE:
            return err + "\n" + KLINE_USAGE
        return KLINE_INDEX % args[0]
    n, day = None, False
    for a in args[1:]:
        low = a.lower()
        if low in KLINE_DAY:
            if day:
                return KLINE_USAGE
            day = True
        elif a.isascii() and a.isdigit():
            if n is not None or _count(a, KLINE_MAX) is None:
                return KLINE_USAGE
            n = int(a)
        elif _OTHER_PERIOD.search(low):
            return KLINE_ONLY_DAY
        else:
            return KLINE_USAGE
    return guard(WHAT_KLINE, _kline_text, code, n or KLINE_SHOW)


def _fetch_bars(code):
    def fetch(src):
        r = src.index_bars(code, INDEX_FETCH) if code == INDEX_SH else src.daily_bars(code, KLINE_FETCH)
        if r is None:
            return {"none": True}
        bars = []
        for b in r.get("bars") or []:
            try:
                bars.append([str(b["date"]), float(b["open"]), float(b["high"]), float(b["low"]),
                             float(b["close"]), float(b["volume"])])
            except (KeyError, TypeError, ValueError):
                continue
        if not bars:
            return {"none": True}
        return {"name": str(r.get("name") or ""), "bars": bars}
    return fetch


def _fetch_minutes(code):
    def fetch(src):
        r = src.minute_line(code) or {}
        pts = []
        for p in r.get("points") or []:
            try:
                hm, px = str(p[0]), float(p[1])
            except (IndexError, TypeError, ValueError):
                continue
            if _HHMM.fullmatch(hm) and rules.valid_price(px):
                pts.append([hm, px])
        return {"date": str(r.get("date") or ""), "points": pts}
    return fetch


def minutes(code):
    """一只票当天的分时（做T海报用，收盘后取，见 phone.py）：{"date": 哪天的, "points": [["0930", 价], …]}。
    取不到抛 Unavailable，没开抛 Off。几张桌同一天做同一只票，共用一份。"""
    return cached("minute:" + code, lambda: MINUTE_TTL, _fetch_minutes(code))[0]


# ── 美股现价（东家栏，见 employer.py）──

US_TTL = 60
_US = re.compile(r"[A-Z]{1,5}")
_QTIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}(?::[0-9]{2})?")


def us_ok(d):
    """缓存里的一条美股价像不像样（共用目录里的文件别人也写得到）。"""
    return (isinstance(d, dict) and rules.valid_price(d.get("price")) and isinstance(d.get("pct"), (int, float))
            and not isinstance(d.get("pct"), bool) and abs(d["pct"]) < 100
            and isinstance(d.get("time"), str) and bool(_QTIME.fullmatch(d["time"])))


def _fetch_us(sym):
    def fetch(src):
        r = src.us_quote(sym)
        if not r:
            raise ValueError("没有这个代码的行情")
        d = {"price": float(r.get("price") or 0), "pct": float(r.get("pct") or 0), "time": str(r.get("time") or "")}
        if not us_ok(d):
            raise ValueError("回包不是预期的样子")
        return d
    return fetch


def us_quote(sym):
    """一只美股的现价 {"price", "pct": 涨跌幅（百分数）, "time": 美东时间 "YYYY-MM-DD HH:MM:SS"}。
    只认 1～5 个大写字母的代码。取不到抛 Unavailable，没开（board_feed 是 off）抛 Off。"""
    if not (isinstance(sym, str) and _US.fullmatch(sym)):
        raise Unavailable("ValueError")
    return cached("us:" + sym, lambda: US_TTL, _fetch_us(sym))[0]


def peek(key, files=(CACHE, LOCK)):
    """只看缓存里这一条（不出门、不管过没过期）；没有就是 None。"""
    cache = store.load_json_at(_paths(*files)[0], {})
    hit = cache.get(key) if isinstance(cache, dict) else None
    return hit if isinstance(hit, dict) and isinstance(hit.get("_ts"), (int, float)) else None


def age(entry):
    """缓存里这一条有多旧（秒）；没有就当很旧。"""
    return _ts() - entry["_ts"] if entry else float("inf")


def _lots(v):
    return "%.1f万手" % (v / 1e4) if v >= 1e4 else "%d手" % round(v)


def _kline_text(code, n):
    d, ts = cached("kline:" + code, _kline_ttl, _fetch_bars(code), files=(KLINE_CACHE, KLINE_LOCK))
    if d.get("none"):
        return "查无此代码：%s" % code
    bars = d["bars"]
    p = lambda v: px(code, v)                                                          # noqa: E731
    closes = [b[4] for b in bars]
    ma = lambda k: p(sum(closes[-k:]) / k) if len(closes) >= k else "—"                # noqa: E731
    last = bars[-1][0]
    t = datetime.fromtimestamp(ts, config.CST)
    live = last == t.date().isoformat() and tradecal.session_state(t) in ("am", "noon", "pm")
    label = when(ts) if live else "%s 收盘" % last[5:]
    head = "%s(%s)" % (d["name"], code) if d["name"] else code
    lines = ["%s 日线·前复权（%s）" % (head, label),
             "  MA5 %s MA10 %s MA20 %s" % (ma(5), ma(10), ma(20)),
             "  开/高/低/收 涨跌 量"]
    start = max(0, len(bars) - n)
    for i in range(start, len(bars)):
        day, o, h, lo, c, v = bars[i]
        prev = bars[i - 1][4] if i > 0 else None
        chg = "%+.2f%%" % ((c - prev) / prev * 100) if prev else "—"
        lines.append("  %s %s/%s/%s/%s %s %s" % (day[5:], p(o), p(h), p(lo), p(c), chg, _lots(v)))
    return "\n".join(lines)
