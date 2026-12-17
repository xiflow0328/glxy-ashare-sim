# -*- coding: utf-8 -*-
"""东家栏：机的厂商上市了的，档案页签的小票、档案回执、早报里各多一行东家的股价。

按档案里的厂商（建档 厂商=…）认：Claude → Anthropic（美股 ANT），Gemini → Alphabet（GOOGL）；别的厂商、没上市的不出这一行。
价从 qt.gtimg.cn 取（us + 代码），走看盘命令那套（marketdata.us_quote）：超时、失败记一笔 30 秒内不再出门、
有缓存、board_feed 是 off 就不取。

绝不拖慢页面：看板渲染只读缓存（peek），过期了就在后台线程里去取，这一页一秒都不等，取到了下一次就有；
后台线程不占看板的渲染锁，也不占数据目录的大锁。档案、早报两条命令在大锁外面先取（prefetch），最多等 WAIT 秒。
取不到，这一行就不出现。
"""
import sys
import threading
import traceback
from datetime import timedelta

from . import config, marketdata

VENDORS = {"Claude": ("Anthropic", "ANT"), "Gemini": ("Alphabet", "GOOGL")}
FRESH = 60                # 缓存这么新（秒）就不再去取
SHOW_MAX = 3600           # 看板上最多拿多旧的来显示
WAIT = 3                  # 档案、早报命令：在锁外最多等几秒

try:
    from zoneinfo import ZoneInfo
    _ET = ZoneInfo("America/New_York")
except Exception:         # 没有时区库：按美东标准时间（UTC-5）算，夏令时那几个月收盘判断会差一小时
    _ET = None

_threads = {}
_guard = threading.Lock()


def of(acct):
    """(公司名, 美股代码)；厂商没填、没上市的是 None。"""
    v = ((acct or {}).get("profile") or {}).get("vendor")
    return VENDORS.get(v) if isinstance(v, str) else None


def _et_now():
    t = config.now()
    return t.astimezone(_ET) if _ET else t.astimezone(config.CST) - timedelta(hours=13)


def _info(company, sym, data):
    t = data["time"]
    now = _et_now()
    live = t[:10] == now.date().isoformat() and "09:30" <= t[11:16] < "16:00" and now.strftime("%H:%M") < "16:00"
    return {"company": company, "ticker": sym, "price": data["price"], "pct": data["pct"],
            "closed": not live, "date": t[:10]}


def _off():
    try:
        return config.boards() is None
    except Exception:
        return True


def _run(home, sym):
    try:
        if config.home() != home:                  # 进程已经换了数据目录：不往别的桌写
            return
        marketdata.us_quote(sym)
    except (marketdata.Off, marketdata.Unavailable):
        pass
    except Exception:
        traceback.print_exc(file=sys.stderr)


def _kick(sym):
    """后台去取一次（同一个代码同时只有一个线程在取）。守护线程：跑完就退的进程（命令行、一次性渲染）不等它。"""
    if _off():
        return None
    with _guard:
        t = _threads.get(sym)
        if t and t.is_alive():
            return t
        t = _threads[sym] = threading.Thread(target=_run, args=(config.home(), sym), name="employer-" + sym,
                                             daemon=True)
        t.start()
        return t


def peek(acct, kick=True):
    """看板、早报用：只读缓存，不等。旧了（或者没有）就在后台去取，这次照缓存里的说。
    返回 {company, ticker, price, pct, closed, date} 或 None。"""
    hit = of(acct)
    if not hit:
        return None
    company, sym = hit
    entry = marketdata.peek("us:" + sym)
    age = marketdata.age(entry)
    if kick and not _off() and (entry is None or (entry.get("fail") and age >= marketdata.FAIL_TTL)
                               or ("data" in entry and age >= FRESH)):
        _kick(sym)
    if not entry or "data" not in entry or not 0 <= age < SHOW_MAX or not marketdata.us_ok(entry["data"]):
        return None
    return _info(company, sym, entry["data"])


def prefetch(player, wait=WAIT):
    """档案、早报命令：在数据目录的大锁外面先去取（缓存够新就不取），最多等 wait 秒。出什么错都不挡命令。"""
    try:
        from . import engine, store
        acct = store.load_json(engine.ACCOUNTS, {}).get(player)
        hit = of(acct)
        if not hit:
            return
        entry = marketdata.peek("us:" + hit[1])
        if entry and "data" in entry and marketdata.age(entry) < FRESH:
            return
        t = _kick(hit[1])
        if t:
            t.join(wait)
    except Exception:
        traceback.print_exc(file=sys.stderr)


def wait(timeout=None):
    """等后台在取的都有了着落（测试、想干净退出的调用方用）。"""
    for t in list(_threads.values()):
        t.join(timeout)


def text(info):
    """Anthropic(ANT) 116.20 -1.92%（美东 12-10 收盘）"""
    out = "%s(%s) %.2f %+.2f%%" % (info["company"], info["ticker"], info["price"], info["pct"])
    return out + ("（美东 %s 收盘）" % info["date"][5:] if info["closed"] else "")
