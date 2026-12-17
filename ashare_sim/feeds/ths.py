# -*- coding: utf-8 -*-
"""可选的行情源：同花顺金融数据服务（官方 REST API，https://fuyao.aicubes.cn/api）。

默认仍是腾讯（tencent.py）。想换成同花顺，在数据目录的 config.json 里写 {"feed": "ths"}，
再给一把 API Key：环境变量 HITHINK_FINANCE_API_KEY（优先），或 config.json 的 ths_api_key。
Key 在 https://fuyao.aicubes.cn/admin/ 用自己的同花顺账号开。没配 key 就报错说清楚，**不会悄悄退回腾讯**。
托管锁（ASHARE_SIM_LOCKED_CONFIG=1）下 config.json 的 feed 不认，托管的桌照旧用腾讯。

用到的接口（文档 https://github.com/HiThink-Tech/Financial-API 的 docs/api/）：
  /a-share/prices/snapshot?thscodes=     股票现价快照（ETF 不在这里，问了也不回）
  /fund/market/snapshot?thscode=         场内基金（ETF）现价快照，一次最多 100 个
  /a-share-index/prices/snapshot?thscodes=  上证、创业板指
  /meta/tickers/search?q=&limit=1        名称和上市日期（快照不带名字）；每个进程每只票每天只问一次

快照没有的字段，按腾讯源的语义补：
  name        从 tickers/search 补；那一步失败就先用代码（不影响取价）
  limit_up/down  按前收和板块算：主板（含 ST，2026-07-06 起也是 10%）、ETF 10%，创业板、科创板 20%，
              四舍五入到一档（股票 0.01、ETF 0.001）；上市头 5 个交易日的新股、
              以及涨跌幅已经超过板块限制的（说明这只没有限制），填 0（= 没有涨跌幅限制）
  status      接口没有停牌标记，一律 ""；今天一笔没成交（volume 为 0）的，开高低填 0，
              引擎就按「今天没有开盘价」不成交，跟腾讯源对停牌票的效果一样
  time        用回包的 data.timestamp（这批快照里最新的上游时间），转北京时间

出门的规矩（取价在全局锁里，所以都有上限）：
  - 只连 BASE 这一个 HTTPS 地址；不跟跳转（跟了 key 会跟着请求头去别处）；代理照环境变量走（跟 tencent.py 一样）
  - key 只放在请求头 X-api-key 里，不进 URL、不进报错、不进日志；报错文字是这里自己写的，不转述回包原文
  - 单次 TIMEOUT 秒，一次调用合计不超过 BUDGET 秒；回包超过 1MB 不要
  - 限流（HTTP 429 或回包 code 4001）和服务端错（HTTP 5xx、5001～5003）退避重试 RETRIES 次，越等越久；
    连不上且失败得很快的再试一次；超时、认证错、参数错不重试
板块 / 概念 / K线（board_feed）没接：同花顺这套接口对不齐，见 docs/使用手册.md「换成同花顺行情（可选）」。
"""
import json
import os
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP

from .. import config, tradecal
from ..rules import STAR, exchange_of, is_etf, is_supported
from .base import QuoteSource, INDEX_SH, INDEX_CY, make_quote
from .tencent_boards import _NoRedirect

BASE = "https://fuyao.aicubes.cn/api"
STOCKS = "/a-share/prices/snapshot"
FUNDS = "/fund/market/snapshot"
INDEX = "/a-share-index/prices/snapshot"
META = "/meta/tickers/search"
ENV_KEY = "HITHINK_FINANCE_API_KEY"
ADMIN = "https://fuyao.aicubes.cn/admin/"
UA = "Mozilla/5.0 (compatible; glxy-ashare-sim)"

TIMEOUT = 5              # 单次请求上限（秒）
BUDGET = 8               # 一次 quotes()/indices() 合计上限（含退避）
RETRIES = 2              # 限流、服务端错再试几次
BACKOFF = (0.5, 1.5)     # 第几次重试前等几秒
FAST_FAIL = 1.0          # 连不上且这么快就失败的，才值得马上再试一次
MAX_BYTES = 1 << 20
BATCH = 50               # 一次请求几只（基金接口上限 100）
META_PER_CALL = 10       # 一次 quotes() 最多补几只的名字，剩下的下次补
META_HOLD = 60           # tickers/search 失败后这么多秒内不再问
INDEX_CODES = {INDEX_SH: "000001.SH", INDEX_CY: "399006.SZ"}
INDEX_LABEL = {INDEX_SH: "上证指数", INDEX_CY: "创业板指"}
NEW_LISTING_DAYS = 5     # 新股上市头几个交易日没有涨跌幅限制

_THSCODE = re.compile(r"([0-9]{6})\.(SH|SZ)")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_REQ_ID = re.compile(r"[0-9A-Za-z_-]{1,64}")
_OPENER = urllib.request.build_opener(_NoRedirect)
_sleep = time.sleep


class ThsError(Exception):
    """同花顺行情源出错。消息是给人看的中文说明，不带 key。"""


class ThsKeyMissing(ThsError):
    pass


class ThsRateLimited(ThsError):
    pass


def _open(req, timeout):
    """真正出门的一步（测试里换掉它）。不跟跳转。"""
    return _OPENER.open(req, timeout=timeout)


def thscode(code):
    """6 位代码 → 同花顺写法：600519 → 600519.SH，159516 → 159516.SZ。"""
    return "%s.%s" % (code, exchange_of(code).upper())


def api_key():
    """环境变量优先，其次 config.json 的 ths_api_key。没配抛 ThsKeyMissing。"""
    k = (os.environ.get(ENV_KEY) or "").strip()
    if not k:
        v = config.get("ths_api_key")
        k = v.strip() if isinstance(v, str) else ""
    if not k:
        raise ThsKeyMissing(
            "同花顺行情没配 key：config.json 里 feed 是 ths，但环境变量 %s 和 config.json 的 ths_api_key 都是空的。"
            "去 %s 用自己的同花顺账号开一把填上；不想用同花顺，把 feed 改回 tencent。" % (ENV_KEY, ADMIN))
    if not k.isascii() or not k.isprintable() or " " in k or len(k) > 256:
        raise ThsKeyMissing("同花顺的 key 格式不对（只能是一串没有空格、换行的字符），重新从 %s 复制一遍。" % ADMIN)
    return k


class _Deadline:
    def __init__(self, secs):
        self.end = time.monotonic() + secs

    def left(self):
        return self.end - time.monotonic()


def _num(v):
    """有限的数，或者 None（null、空、不是数）。"""
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return f


def _fmt_ts(ms):
    v = _num(ms)
    if v is None or v <= 0:
        return ""
    try:
        return datetime.fromtimestamp(v / 1000, config.CST).strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return ""


def _round_tick(v, digits):
    q = Decimal(1).scaleb(-digits)
    return float(v.quantize(q, rounding=ROUND_HALF_UP))


def _limit_pct(code):
    if is_etf(code):
        return 10
    if code.startswith(STAR) or code.startswith(("300", "301")):
        return 20
    return 10


def _new_listing(list_date, today):
    """上市头 NEW_LISTING_DAYS 个交易日（含上市当天）里。"""
    try:
        d = date.fromisoformat(list_date)
    except (TypeError, ValueError):
        return False
    if d > today:
        return True
    n = 0
    while d <= today:
        if tradecal.is_trading_day(d):
            n += 1
            if n > NEW_LISTING_DAYS:
                return False
        d += timedelta(days=1)
    return True


def _limits(code, prev, change_pct, list_date):
    """(涨停价, 跌停价)；没有涨跌幅限制返回 (0, 0)。"""
    if prev <= 0:
        return 0.0, 0.0
    if not is_etf(code) and list_date and _new_listing(list_date, config.today()):
        return 0.0, 0.0
    pct = _limit_pct(code)
    if abs(change_pct) > pct + 0.5:
        return 0.0, 0.0
    digits = 3 if is_etf(code) else 2
    p = Decimal(repr(prev))
    return (_round_tick(p * (100 + pct) / 100, digits), _round_tick(p * (100 - pct) / 100, digits))


def _short(code, req_id):
    rid = req_id if isinstance(req_id, str) and _REQ_ID.fullmatch(req_id) else ""
    return "code %s%s" % (code, "，request_id %s" % rid if rid else "")


class ThsFeed(QuoteSource):
    name = "ths"

    def __init__(self):
        self._meta = {}              # 6 位代码 -> (名称, 上市日期或 None, 哪天问的)
        self._meta_hold = 0.0        # time.monotonic()：这之前不再问 tickers/search

    # ---- 出门 ----

    def _call(self, path, params, key, deadline, retry=True):
        """GET 一次，返回 data（dict）；查无此物（3001 / 3004）返回 None。别的错抛 ThsError。"""
        url = BASE + path + "?" + urllib.parse.urlencode(params, safe=",.")
        fast_retry = True
        attempt = 0
        while True:
            left = deadline.left()
            if left <= 0:
                raise ThsError("同花顺行情超时（一次取价合计超过 %d 秒）" % BUDGET)
            req = urllib.request.Request(url, headers={"X-api-key": key, "User-Agent": UA,
                                                       "Accept": "application/json"})
            why = None
            t0 = time.monotonic()
            try:
                with _open(req, min(TIMEOUT, left)) as r:
                    raw = r.read(MAX_BYTES + 1)
                status = 200
            except urllib.error.HTTPError as e:
                status, raw = e.code, b""
                try:
                    e.close()
                except Exception:
                    pass
            except (socket.timeout, TimeoutError):
                raise ThsError("同花顺行情超时（%d 秒没回）" % TIMEOUT) from None
            except (urllib.error.URLError, OSError) as e:
                reason = e.reason if isinstance(e, urllib.error.URLError) else e
                if isinstance(reason, (socket.timeout, TimeoutError)):
                    raise ThsError("同花顺行情超时（%d 秒没回）" % TIMEOUT) from None
                if fast_retry and time.monotonic() - t0 < FAST_FAIL:
                    fast_retry = False
                    continue
                raise ThsError("连不上同花顺行情（%s）" % type(reason).__name__) from None

            if status == 429:
                why = ("rate", "HTTP 429")
            elif status >= 500:
                why = ("server", "HTTP %d" % status)
            elif status != 200:
                raise ThsError("同花顺行情拒绝了请求（HTTP %d）" % status)
            else:
                if len(raw) > MAX_BYTES:
                    raise ThsError("同花顺行情回包太大（超过 1MB），没要")
                try:
                    obj = json.loads(raw.decode("utf-8"))
                    code = obj["code"]
                except (ValueError, KeyError, TypeError, UnicodeDecodeError):
                    raise ThsError("同花顺行情回包看不懂（不是约定的 JSON）") from None
                rid = obj.get("request_id")
                if code == 0:
                    data = obj.get("data")
                    return data if isinstance(data, dict) else {}
                if code in (3001, 3004):
                    return None
                if code == 4001:
                    why = ("rate", _short(code, rid))
                elif code in (5001, 5002, 5003):
                    why = ("server", _short(code, rid))
                elif code in (2001, 2003):
                    raise ThsError("同花顺不认这把 key（%s）：去 %s 看看是不是填错或失效了" % (_short(code, rid), ADMIN))
                elif code == 2004:
                    raise ThsError("这把同花顺 key 没开通这项数据（%s）" % _short(code, rid))
                elif code == 3002:
                    raise ThsError("同花顺数据还没准备好（%s），过一会儿再试" % _short(code, rid))
                else:
                    raise ThsError("同花顺行情回了错误（%s）" % _short(code, rid))

            # 限流或服务端错：退避再试
            if not retry or attempt >= RETRIES:
                if why[0] == "rate":
                    raise ThsRateLimited(
                        "同花顺行情限流了（%s），退避重试 %d 次还不行：过一会儿再试，或把 config.json 的 quote_ttl 调大些"
                        % (why[1], attempt))
                raise ThsError("同花顺服务端出错（%s），重试 %d 次还不行" % (why[1], attempt))
            wait = BACKOFF[min(attempt, len(BACKOFF) - 1)]
            if deadline.left() - wait < 1:
                if why[0] == "rate":
                    raise ThsRateLimited("同花顺行情限流了（%s），这次来不及再等，过一会儿再试" % why[1])
                raise ThsError("同花顺服务端出错（%s），这次来不及再试" % why[1])
            _sleep(wait)
            attempt += 1

    @staticmethod
    def _items(data, field="item"):
        rows = (data or {}).get(field)
        return rows if isinstance(rows, list) else []

    # ---- 名称和上市日期 ----

    def _fill_meta(self, codes, key, deadline):
        today = config.today_str()
        need = [c for c in codes if self._meta.get(c, (None, None, ""))[2] != today]
        if not need or time.monotonic() < self._meta_hold:
            return
        for c in need[:META_PER_CALL]:
            if deadline.left() < TIMEOUT / 2:
                return
            try:
                data = self._call(META, {"q": thscode(c), "limit": 1}, key, deadline, retry=False)
            except ThsError:
                self._meta_hold = time.monotonic() + META_HOLD       # 名字不要紧，别为它耽误取价
                return
            for row in self._items(data):
                if isinstance(row, dict) and row.get("thscode") == thscode(c):
                    name = row.get("name")
                    ld = row.get("list_date")
                    if isinstance(name, str) and 0 < len(name.strip()) <= 40:
                        self._meta[c] = (name.strip(), ld if isinstance(ld, str) and _DATE.fullmatch(ld) else None,
                                         today)
                    break

    # ---- 接口 ----

    def _snapshot(self, path, param, codes, key, deadline):
        out = {}
        for i in range(0, len(codes), BATCH):
            part = codes[i:i + BATCH]
            data = self._call(path, {param: ",".join(thscode(c) for c in part)}, key, deadline)
            if data is None:
                continue
            ts = _fmt_ts(data.get("timestamp"))
            want = set(part)
            for row in self._items(data):
                if not isinstance(row, dict) or not isinstance(row.get("thscode"), str):
                    continue
                m = _THSCODE.fullmatch(row["thscode"])
                if not m or m.group(1) not in want:
                    continue
                out[m.group(1)] = (row, ts)
        return out

    def quotes(self, codes):
        codes = [c for c in dict.fromkeys(codes) if is_supported(c)]     # 不合法的不问，当查不到
        if not codes:
            return {}
        key = api_key()
        deadline = _Deadline(BUDGET)
        rows = {}
        stocks = [c for c in codes if not is_etf(c)]
        etfs = [c for c in codes if is_etf(c)]
        if stocks:
            rows.update(self._snapshot(STOCKS, "thscodes", stocks, key, deadline))
        if etfs:
            rows.update(self._snapshot(FUNDS, "thscode", etfs, key, deadline))
        self._fill_meta([c for c in codes if c in rows], key, deadline)
        out = {}
        for c, (row, ts) in rows.items():
            prev = _num(row.get("prev_price"))
            price = _num(row.get("last_price"))
            if prev is None or prev <= 0:
                continue
            if price is None or price <= 0:
                price = prev                    # 今天还没成交：现价就是昨收（腾讯源也这样给）
            op, hi, lo = (_num(row.get(k)) or 0.0 for k in ("open_price", "high_price", "low_price"))
            vol = _num(row.get("volume"))
            if vol is not None and vol <= 0:
                op = hi = lo = 0.0              # 一笔没成交：停牌或还没开盘，开高低当没有
            pct = _num(row.get("price_change_ratio_pct"))
            pct = round(pct, 2) if pct is not None else round((price / prev - 1) * 100, 2)
            name, list_date, _day = self._meta.get(c, (c, None, ""))
            up, down = _limits(c, prev, pct, list_date)
            out[c] = make_quote(code=c, name=name, price=price, prev_close=prev, open=op, high=hi, low=lo,
                                change_pct=pct, limit_up=up, limit_down=down, status="", time=ts)
        return out

    def indices(self):
        key = api_key()
        deadline = _Deadline(BUDGET)
        data = self._call(INDEX, {"thscodes": ",".join(INDEX_CODES.values())}, key, deadline)
        ts = _fmt_ts((data or {}).get("timestamp"))
        back = {v: k for k, v in INDEX_CODES.items()}
        out = {}
        for row in self._items(data):
            if not isinstance(row, dict) or row.get("thscode") not in back:
                continue
            sym = back[row["thscode"]]
            price, prev = _num(row.get("last_price")), _num(row.get("prev_price"))
            if not price or not prev:
                continue
            pct = _num(row.get("price_change_ratio_pct"))
            out[sym] = {"name": INDEX_LABEL[sym], "price": round(price, 2), "prev_close": round(prev, 2),
                        "change_pct": round(pct, 2) if pct is not None else round((price / prev - 1) * 100, 2),
                        "time": ts}
        return out
