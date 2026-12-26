# -*- coding: utf-8 -*-
"""行情缓存层。所有命令都从这里取价，不直接调行情源。

缓存放在数据目录的 quote_cache.json，几个 MCP 进程共用：同一只票 quote_ttl 秒内
只出一次门。行情源失败时不抛给上层，记下原因，让回执能说清是哪一步没拿到。

设了 shared_dir（config.shared_dir()）时，缓存改放那个目录，几张桌共用一份。那里没有数据目录那把
大锁罩着，所以写的时候另拿一把共用目录里的锁，锁里重读一遍、把这次取到的并进去再原子替换：
几个进程同时写不会互相冲掉；读不加锁，原子替换保证读到的总是完整的一份。出门取价不在这把锁里。

失败不进缓存，机下单、查价每次都真去问。交易日开盘前行情源没给的（同花顺 9 点前常回 3002「数据还没准备好」），
拿缓存里上一个交易日收盘那份顶上、标 pre_close（见 _pre_close），估值按昨收；盘中、收盘后不顶。只有看板渲染（board() 那一段里）例外：这个进程刚失败过的
HOLD_SECS 秒内不再出门，直接当这次也没拿到（last_error() 照样有原因）——不然行情源一断，
看板上排队的每个请求都要各等一次超时。
"""
import contextlib
import contextvars
import os
import sys
import time
from datetime import timedelta

from . import config, store, tradecal
from .rules import is_supported, norm_code, quote_date

CACHE = "quote_cache.json"
SHARED_LOCK = ".quote_cache.lock"     # 只在共用目录里用
HOLD_SECS = 5                         # 看板渲染：行情源刚失败过，这么多秒内不再出门
KEEP_SECS = 10 * 86400                # 缓存里的条目留多久：开盘前取不到时要拿上一个交易日的收盘那份顶上（长假也够）
PRE_CLOSE = "盘前，按昨收"             # 开盘前行情源没给这只（同花顺 3002 之类）：估值退回上一个交易日的收盘价
_ERR = {"last": ""}
_DOWN = {"feed": None, "until": 0.0, "why": ""}      # 最近一次失败：哪个行情源、看板等到什么时候（time.monotonic）、原因
_on_board = contextvars.ContextVar("ashare_sim_quotes_board", default=False)


@contextlib.contextmanager
def board():
    """这一段里是看板在渲染（只管当前线程）：行情源刚失败过就不再出门，见文件头。"""
    was = _on_board.set(True)
    try:
        yield
    finally:
        _on_board.reset(was)


def held():
    """看板渲染里，这会儿是不是「没去问」：只记一次的东西别拿这次的空结果当真。"""
    return _on_board.get() and time.monotonic() < _DOWN["until"] and _DOWN["feed"] is config.feed()


def last_error():
    """上一次取行情出的错（给回执用）。托管口径（config.hide_paths()）只给出错的种类，详情已经写了标准错误。"""
    last = _ERR["last"]
    if last and config.hide_paths():
        return last.split(":", 1)[0]
    return last


def _load(shared):
    if shared:
        return store.load_json_at(os.path.join(shared, CACHE), {})
    return store.load_json(CACHE, {})


def _prune(cache, t):
    """清掉 KEEP_SECS 以前的旧条目，缓存文件不会越长越大。"""
    return {k: v for k, v in cache.items() if t - v.get("_ts", 0) < KEEP_SECS}


def _pre_close(keys, fresh):
    """交易日开盘前，行情源没给的那几只：拿缓存里上一个交易日收盘后（行情时间 ≥ 15:00）的那一份顶上，标 pre_close。
    跟腾讯源盘前的样子一样（现价就是昨收、日期是昨天）；撮合在开盘前本来就不动，盘中、收盘后一律不顶。
    last_error() 照旧留着：要「这一刻的价」才能做的事（收盘日线、换本金）照旧当没拿到。"""
    if len(fresh) == len(keys) or not tradecal.is_trading_day() or tradecal.session_state() != "pre":
        return fresh
    today = config.today_str()
    cache = _load(config.shared_dir())
    out = dict(fresh)
    for k in keys:
        hit = cache.get(k)
        if k in out or not isinstance(hit, dict):
            continue
        qd, t = quote_date(hit), hit.get("time") or ""
        if qd and qd < today and len(t) >= 16 and t[11:16] >= "15:00":
            out[k] = dict(hit, pre_close=True)
    return out


def _save_shared(shared, got):
    with store.FileLock(path=os.path.join(shared, SHARED_LOCK)):
        cache = store.load_json_at(os.path.join(shared, CACHE), {})
        cache.update(got)
        store.save_json_at(os.path.join(shared, CACHE), _prune(cache, time.time()))


def _cached(keys, fetch):
    shared = config.shared_dir()
    cache = _load(shared)
    ttl = config.get("quote_ttl")
    t = time.time()
    fresh, stale = {}, []
    for k in keys:
        hit = cache.get(k)
        if hit and t - hit.get("_ts", 0) < ttl:
            fresh[k] = hit
        else:
            stale.append(k)
    if stale and held():
        _ERR["last"] = _DOWN["why"]
    elif stale:
        try:
            got = fetch(stale)
            _DOWN["until"] = 0.0
        except Exception as e:
            _ERR["last"] = "%s: %s" % (type(e).__name__, e)
            _DOWN.update(feed=config.feed(), until=time.monotonic() + HOLD_SECS, why=_ERR["last"])
            if config.hide_paths():
                print("行情源出错：%s" % _ERR["last"], file=sys.stderr)
            got = {}
        for k, q in got.items():
            q = dict(q, _ts=t)
            cache[k] = q
            if k in stale:
                fresh[k] = q
        if got and shared:
            _save_shared(shared, {k: cache[k] for k in got})
        elif got:
            # 顺手清掉一天前的旧条目，缓存文件不会越长越大
            store.save_json(CACHE, _prune(cache, t))
    return fresh


def get(codes):
    """取一批代码的行情。不合法的代码（不是 6 位数字、不在可交易范围）不出门，直接当查不到：
    早报、撮合、持仓、看板都从这里取价，机给的字或手改过的账本都拼不进行情请求的 URL。"""
    _ERR["last"] = ""
    codes = list(dict.fromkeys(c for c in (norm_code(x) for x in codes if x) if is_supported(c)))
    if not codes:
        return {}
    return _pre_close(codes, _cached(codes, lambda stale: config.feed().quotes(stale)))


# ── 这份行情说的是哪一天 ──
# 平时看行情自带的时间。但零点以后、集合竞价（9:15）以前没有新价，有的源却把时间盖成「现在」（同花顺的指数快照，
# 12/24 00:20 撞到的）：日期是今天，数还是上一个交易日的。照那个日期算，昨天的涨跌就成了「今天到现在」，
# 昨天的成交也对不上号。非交易日同理。

def prev_session():
    """今天以前最近的一个交易日 'YYYY-MM-DD'。"""
    return tradecal.last_session_date(config.today() - timedelta(days=1)).isoformat()


def before_auction():
    """这会儿不会有今天的新价：非交易日，或者交易日 9:15 以前。"""
    t = config.now()
    return not tradecal.is_trading_day(t.date()) or t.hour * 60 + t.minute < 9 * 60 + 15


def _moved(q):
    return abs((q.get("price") or 0.0) - (q.get("prev_close") or 0.0)) > 1e-9


def session_day(sh, qs=()):
    """上证 sh 和这几只票的行情 qs 说的是哪个交易日 'YYYY-MM-DD'：当日盈亏按它算。sh 没拿到是 None。"""
    today = config.today_str()
    qd = quote_date(sh)
    if qd and qd < today:
        return qd
    if not tradecal.is_trading_day():
        return prev_session()
    if tradecal.session_state() != "pre":
        return today if not qd else qd
    if not qd or any(q.get("pre_close") for q in qs) or (before_auction() and _moved(sh)):
        return prev_session()
    return today


def old_day(q):
    """开盘前这份行情的涨跌其实是哪天的：不是今天的返回 'YYYY-MM-DD'；是今天的（9:15 以后）、不在开盘前，返回 None；
    已经清零等开盘的（现价就是昨收，没有涨跌可说）返回 ''。"""
    if not tradecal.is_trading_day() or tradecal.session_state() != "pre":
        return None
    qd = quote_date(q)
    if qd and qd < config.today_str():
        return qd
    if before_auction() or not qd:
        return prev_session() if _moved(q) else ""
    return None if _moved(q) else ""


def one(code):
    return get([code]).get(norm_code(code))


def indices():
    _ERR["last"] = ""

    def fetch(stale):
        got = config.feed().indices()
        return {"IDX:" + k: v for k, v in got.items()}

    keys = ["IDX:sh000001", "IDX:sz399006"]
    out = _pre_close(keys, _cached(keys, fetch))
    return {k[4:]: v for k, v in out.items()}
