# -*- coding: utf-8 -*-
"""上证点位补记：日线（equity.jsonl）里 index 是空的那几行，事后拿上证的日 K 补上。

收盘记日线时行情源没给上证点位，那一行的 index 就是空的。之后每次走 review.housekeeping 都看一眼还有没有空着的，
有就补；补上的点位复盘、走势图、积分都用得到（积分怎么补结见 points）。

补的点位怎么存：日线只追加，不改原来那一行，另写一行
  {"date", "player", "kind": "index", "of": "close" 或 "open", "index", "ts"}
  of 是补的哪一种日线。读的时候由 review.player_rows 并回去。

取哪天的：
  收盘日线   那天的收盘点位；日 K 里没有那天（多半没开市）就一直空着。
  开户起点   开户那一刻的点位已经问不到了：开盘前开的户用上一个交易日的收盘，其余用那天的收盘
             （不是交易日就用之前最近一个收盘）。

价从哪来：看盘来源的 index_bars（config.boards()，默认腾讯日 K），缓存、失败冷却、后台取数都跟成交跟踪（track.py）共用：
在锁外的后台线程里取，不挡命令；取不到就空着，5 分钟里不再出门。当天的收盘 15:05 以后取到的才算。
board_feed 是 off 就不取，空着。积分不会一直等：等到下一个交易日 20:00（见 points），之后补上的只给复盘、走势图用。比一次取回来的日 K（marketdata.INDEX_FETCH 根）还早的够不着，一直空着。
"""
import sys
import time
import traceback
from datetime import date, timedelta

from . import config, engine, marketdata, review, store, track, tradecal
from .feeds.base import INDEX_SH

KIND = "index"


def _need(r):
    """(要哪天的点位, 哪个交易日收了盘才有)。"""
    d = date.fromisoformat(r["date"])
    if r.get("kind") == "open":
        if (r.get("at") or "")[11:16] and r["at"][11:16] < "09:30":
            d -= timedelta(days=1)
        d = tradecal.last_session_date(d)
    return d.isoformat()


def _lookup(r, entry):
    """拿缓存里那份日 K 看 r 这一行：(点位或 None, 以后还有没有可能取到)。"""
    data = entry.get("data") if entry else None
    if not isinstance(data, dict):
        return None, True                       # 还没取到过，或者上次没取成
    if data.get("none"):
        return None, True                       # 上次问的来源没给：缓存过期了再问（可能换了来源）
    bars, day = data.get("bars"), _need(r)
    if not isinstance(bars, list) or not bars or day > track._known_through(entry["_ts"]):
        return None, True
    if bars[-1][0] < day:
        return None, True                       # 来源还没更新到那天
    if bars[0][0] > day:
        return None, False                      # 太早，这份日 K 够不着
    if r.get("kind") == "open":
        px = track._close_on(bars, day)
    else:
        px = next((b[4] for b in bars if b[0] == day), None)
    if track._num(px) and px > 0:
        return px, True
    return None, not _gap(bars, day)            # 那天没开市：没有点位可取；有那天、价不对的，下次再问


def _holes(accounts):
    return [r for name, rows in review.rows_by_player(accounts).items() for r in rows
            if r.get("kind") in ("close", "open") and not review.has_index(r)]


def _apply(holes):
    """按缓存里现有的日 K 补。返回 (补了几行, 还值得出门去取的那几行)。"""
    entry, n, ask = track._peek(INDEX_SH), 0, []
    for r in holes:
        px, hope = _lookup(r, entry)
        if px:
            store.append_jsonl(review.EQUITY, {"date": r["date"], "player": r["player"], "kind": KIND,
                                               "of": r["kind"], "index": px, "ts": time.time()})
            n += 1
        elif hope:
            ask.append(r)
    return n, ask


def fill(accounts):
    """review.housekeeping 的一步（在数据目录的锁里）：能补的当场补，缺日 K 的放到后台去取，取回来再补、再结积分。"""
    if not track._feed_on():
        return
    holes = _holes(accounts)
    if not holes:
        return
    _n, ask = _apply(holes)
    final = track._known_through(config.now().timestamp())
    want = [r for r in ask if _need(r) <= final]
    if want and _lagging(track._peek(INDEX_SH), want):
        # 手里那份日 K 是收盘后取的，可来源那会儿还没更新到当天：别让它新鲜到明早，过了 ASK_GAP 就再去取
        marketdata.expire(track._key(INDEX_SH), files=(marketdata.KLINE_CACHE, marketdata.KLINE_LOCK))
    if want and track.claim([INDEX_SH]):
        track.spawn(_fetch, config.home())


def _lagging(entry, rows):
    """缓存里的上证日 K 最后一根比要的那天还早（来源慢了半拍）。"""
    data = entry.get("data") if entry else None
    bars = data.get("bars") if isinstance(data, dict) else None
    return isinstance(bars, list) and bool(bars) and any(bars[-1][0] < _need(r) for r in rows)


def _fetch(home):
    if config.home() != home:
        return
    try:
        marketdata.cached(track._key(INDEX_SH), marketdata._kline_ttl, marketdata._fetch_bars(INDEX_SH),
                          files=(marketdata.KLINE_CACHE, marketdata.KLINE_LOCK))
    except Exception:                           # 取不到：先空着，下次再补；过了截止的那天积分不再等（points._hold）
        pass
    try:
        from . import points
        with store.FileLock():
            if config.home() != home:
                return
            accounts = store.load_ledger(engine.ACCOUNTS, {})
            _apply(_holes(accounts))
            points.settle(accounts, tried=True)
    except Exception:
        traceback.print_exc(file=sys.stderr)


def asking(within):
    """within 秒之内出过门去取上证日 K（多半还没回来）。"""
    if not track._feed_on():
        return False
    asked = store.load_json(track.ASKED, {})
    t = asked.get(INDEX_SH) if isinstance(asked, dict) else None
    return isinstance(t, (int, float)) and 0 <= config.now().timestamp() - t < within


def feed_on():
    return track._feed_on()


def shut(r):
    """这条收盘日线那天其实没开市（休市表漏填）：缓存里的上证日 K 前后都有，偏偏没有那天。没有点位可等。"""
    if r.get("kind") != "close" or review.has_index(r):
        return False
    data = (track._peek(INDEX_SH) or {}).get("data")
    bars = data.get("bars") if isinstance(data, dict) else None
    return _gap(bars, r["date"]) if isinstance(bars, list) and bars else False


def _gap(bars, day):
    return bars[0][0] < day < bars[-1][0] and all(b[0] != day for b in bars)
