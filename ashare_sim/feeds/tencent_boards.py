# -*- coding: utf-8 -*-
"""板块、概念、K线、分时的默认来源：腾讯公开网页接口。

跟 tencent.py 一样是非官方、无文档的公开网页接口，字段随时可能变；本项目与腾讯无关，请自行遵守数据提供方的条款，
仅限个人学习研究。只给 板块 / 概念 / K线 三个看盘命令和做T海报的分时线用，撮合不靠它。

连哪几个地址都写死在下面（HOSTS），config.json 改不了：
  proxy.finance.qq.com（HTTPS）  板块榜、按名字找板块、板块成分股、一只票属于哪些板块
  web.ifzq.gtimg.cn（HTTPS）     前复权日线（K线）、上证日线（补没取到的收盘点位）、当天分时（做T海报，收盘后一只票一次）
  qt.gtimg.cn（HTTP）            两市成交额、一只票的名称（跟现价是同一个地址）；东家栏的美股现价（us + 代码）
机传进来的字只有 6 位数字代码会进 URL；板块代码是从回包里拿的，进 URL 前也要验格式；参数一律 urlencode。
不跟跳转（跳到别的主机就等于多连了一个地址）。单次 TIMEOUT 秒，一次调用合计不超过 BUDGET 秒，回包超过 1MB 不要。
超时、连不上（连接被重置、被拒、DNS 一时解析不了）的再试一次，只一次，也算在 BUDGET 里；
接口明确拒绝的（HTTP 错误码、回包过大、回包不对、回了错误码）不再试。
"""
import json
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request

from ..rules import exchange_of
from .base import BoardSource, INDEX_CY, INDEX_SH

RANK = "https://proxy.finance.qq.com/cgi/cgi-bin/rank/pt/getRank"
MEMBERS = "https://proxy.finance.qq.com/cgi/cgi-bin/rank/hs/getBoardRankList"
PLATES = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/stockinfo/plateNew"
KLINE = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"     # 必须 https：http 会跳转
MINUTE = "https://web.ifzq.gtimg.cn/appstock/app/minute/query"
QT = "http://qt.gtimg.cn/q="
HOSTS = frozenset({("https", "proxy.finance.qq.com"), ("https", "web.ifzq.gtimg.cn"), ("http", "qt.gtimg.cn")})
TIMEOUT = 6              # 单次请求上限（秒）；日K接口首调偶尔要四五秒
BUDGET = 12              # 一次调用（可能要翻好几页、可能再试一次）合计上限
TRIES = 2                # 超时 / 连不上的再试一次
MAX_BYTES = 1 << 20
PAGE = 200               # 这个接口一页最多 200 条
MAX_PAGES = 8
KLINE_MAX = 320          # 一次最多要几根日线
KINDS = ("hy", "hy2", "gn")
_BOARD = re.compile(r"pt[0-9A-Za-z]{4,16}")
_STOCK = re.compile(r"(?:sh|sz|bj)?([0-9]{6})")
_CODE = re.compile(r"[0-9]{6}")
_US = re.compile(r"[A-Z]{1,5}")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """不跟跳转：跳转一律当失败（错误信息里不带跳去的地址）。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "不跟跳转", headers, fp)


_OPENER = urllib.request.build_opener(_NoRedirect)


def _open(url, timeout):
    """真正出门的一步（测试里换掉它）。"""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    return _OPENER.open(req, timeout=timeout)


def _transient(e):
    """超时、连不上：值得再试一次。HTTP 错误码（接口明确拒绝）不算。"""
    if isinstance(e, urllib.error.HTTPError):
        return False
    if isinstance(e, urllib.error.URLError):
        e = e.reason
    return isinstance(e, (socket.timeout, TimeoutError, ConnectionError, socket.gaierror))


class _Deadline:
    def __init__(self, secs):
        self.end = time.monotonic() + secs

    def left(self):
        return self.end - time.monotonic()


def _float(v):
    f = float(v)
    if f != f or f in (float("inf"), float("-inf")):
        raise ValueError("不是有限的数")
    return f


def _boards(rows):
    out, seen = [], set()
    for x in rows if isinstance(rows, list) else []:
        try:
            code, name = x["code"], x["name"]
            if not (isinstance(code, str) and _BOARD.fullmatch(code)):
                continue
            if not (isinstance(name, str) and 0 < len(name.strip()) <= 40) or code in seen:
                continue
            out.append({"code": code, "name": name.strip(), "pct": _float(x["zdf"])})
            seen.add(code)
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _stocks(rows):
    out = []
    for x in rows if isinstance(rows, list) else []:
        try:
            m = _STOCK.fullmatch(x["code"]) if isinstance(x["code"], str) else None
            if not m or not isinstance(x["name"], str):
                continue
            out.append({"code": m.group(1), "name": x["name"].strip(), "price": _float(x["zxj"]),
                        "pct": _float(x["zdf"]), "amount": _float(x["turnover"]) * 1e4})   # 接口给的是万元
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _symbol(code):
    """6 位数字代码 → 带交易所前缀的写法；别的一律不收（机传进来的只有这个会进 URL）。"""
    if not (isinstance(code, str) and _CODE.fullmatch(code)):
        raise ValueError("代码要是 6 位数字")
    return exchange_of(code) + code


def _names_of(rows):
    out = []
    for x in rows if isinstance(rows, list) else []:
        if isinstance(x, dict) and isinstance(x.get("name"), str) and x["name"].strip():
            out.append(x["name"].strip())
    return out


def _clamp(n, hi):
    return max(1, min(int(n), hi))


class TencentBoards(BoardSource):
    name = "tencent"

    def _get(self, url, dl, enc="utf-8"):
        u = urllib.parse.urlsplit(url)
        if ((u.scheme, u.hostname) not in HOSTS or u.port is not None or u.username is not None
                or u.password is not None):
            raise ValueError("不认的地址")
        for i in range(TRIES):
            left = dl.left()
            if left < 0.5:
                raise TimeoutError("这次的时限用完了")
            try:
                return self._once(url, min(TIMEOUT, left)).decode(enc, "ignore")
            except Exception as e:
                if i + 1 >= TRIES or not _transient(e):
                    raise

    def _once(self, url, limit):
        t0 = time.monotonic()
        buf = b""
        with _open(url, limit) as r:
            while True:                     # 分块读：慢吞吞一点点吐的上游也不许拖过时限
                chunk = r.read(16384)
                if not chunk:
                    break
                buf += chunk
                if len(buf) > MAX_BYTES:
                    raise ValueError("回包过大")
                if time.monotonic() - t0 > limit:
                    raise TimeoutError("读超过 %.1f 秒" % limit)
        return buf

    def _json(self, url, dl):
        obj = json.loads(self._get(url, dl))
        if not isinstance(obj, dict):
            raise ValueError("回包不是预期的样子")
        if obj.get("code") not in (0, "0", None):
            raise ValueError("行情源回了错误码")
        return obj

    def _data(self, url, dl):
        data = self._json(url, dl).get("data")
        return data if isinstance(data, dict) else {}

    def _rank_page(self, kind, direct, offset, count, dl):
        if kind not in KINDS:
            raise ValueError("不认的板块种类")
        q = urllib.parse.urlencode({"board_type": kind, "sort_type": "priceRatio", "direct": direct,
                                    "offset": int(offset), "count": int(count)})
        data = self._data(RANK + "?" + q, dl)
        return data.get("rank_list") or [], int(data.get("total") or 0)

    def turnover(self):
        raw = self._get(QT + "sh000001,sz399001", _Deadline(BUDGET), enc="gbk")
        total, n = 0.0, 0
        for line in raw.split("\n"):
            if '"' not in line:
                continue
            f = line.split('"', 1)[1].rsplit('"', 1)[0].split("~")
            if len(f) > 37 and f[37]:
                total += _float(f[37]) * 1e4          # 37 = 成交额（万元）；深成指这一栏是深市全市场
                n += 1
        if n != 2:
            raise ValueError("两市成交额没拿全")
        return {"amount": total}

    def board_rank(self, kind, n):
        n, dl = _clamp(n, PAGE), _Deadline(BUDGET)
        top, _ = self._rank_page(kind, "down", 0, n, dl)        # down = 涨幅从高到低
        bottom, _ = self._rank_page(kind, "up", 0, n, dl)
        return {"top": _boards(top), "bottom": _boards(bottom)}

    def board_names(self, kind):
        dl, out, seen, offset = _Deadline(BUDGET), [], set(), 0
        for _ in range(MAX_PAGES):
            rows, total = self._rank_page(kind, "down", offset, PAGE, dl)
            for b in _boards(rows):
                if b["code"] not in seen:
                    seen.add(b["code"])
                    out.append({"code": b["code"], "name": b["name"]})
            offset += PAGE
            if not rows or offset >= total:
                break
        return out

    def board_members(self, code, n):
        if not (isinstance(code, str) and _BOARD.fullmatch(code)):
            raise ValueError("板块代码不对")
        n, dl = _clamp(n, PAGE), _Deadline(BUDGET)

        def page(direct):
            q = urllib.parse.urlencode({"board_code": code, "sort_type": "priceRatio", "direct": direct,
                                        "offset": 0, "count": n})
            data = self._data(MEMBERS + "?" + q, dl)
            return data.get("rank_list") or [], int(data.get("total") or 0)
        top, total = page("down")
        bottom, _ = page("up")
        return {"total": total, "top": _stocks(top), "bottom": _stocks(bottom)}

    def _name(self, sym, dl):
        raw = self._get(QT + sym, dl, enc="gbk")
        if '"' not in raw:
            return ""
        f = raw.split('"', 1)[1].rsplit('"', 1)[0].split("~")
        return f[1].strip() if len(f) > 2 and f[2] == sym[2:] else ""

    def stock_plates(self, code):
        sym, dl = _symbol(code), _Deadline(BUDGET)
        data = self._data(PLATES + "?" + urllib.parse.urlencode({"code": sym}), dl)
        plate = data.get("plate") if isinstance(data.get("plate"), list) else []
        plate = sorted((x for x in plate if isinstance(x, dict)), key=lambda x: str(x.get("level") or "9"))
        industry, concept = _names_of(plate), _names_of(data.get("concept"))
        if not industry and not concept:
            return None
        try:
            name = self._name(sym, dl)
        except Exception:                 # 名称拿不到不耽误板块
            name = ""
        return {"name": name, "industry": industry, "concept": concept}

    def daily_bars(self, code, n):
        # 这个接口的量：主板、创业板给的是手，科创板（688/689）给的是股（大厅 2026-09-05 拿官方成交额反推核过）
        return self._bars(_symbol(code), n, 100.0 if code[:3] in ("688", "689") else 1.0)

    def index_bars(self, symbol, n):
        if symbol not in (INDEX_SH, INDEX_CY):
            raise ValueError("不认的指数")
        return self._bars(symbol, n)

    def _bars(self, sym, n, vdiv=1.0):
        n = _clamp(n, KLINE_MAX)
        q = urllib.parse.urlencode({"param": "%s,day,,,%d,qfq" % (sym, n)})
        obj = self._json(KLINE + "?" + q, _Deadline(BUDGET))
        data = obj.get("data")
        k = data.get(sym) if isinstance(data, dict) else None      # 不认的代码回的是 "data": []
        if not isinstance(k, dict):
            return None
        rows = k.get("qfqday") or k.get("day") or []
        bars = []
        for r in rows if isinstance(rows, list) else []:
            try:
                if not (isinstance(r, list) and isinstance(r[0], str) and len(r[0]) == 10):
                    continue
                bars.append({"date": r[0], "open": _float(r[1]), "close": _float(r[2]), "high": _float(r[3]),
                             "low": _float(r[4]), "volume": _float(r[5]) / vdiv})
            except (IndexError, TypeError, ValueError):
                continue
        if not bars:
            return None
        qt = (k.get("qt") or {}).get(sym) if isinstance(k.get("qt"), dict) else None
        name = qt[1].strip() if isinstance(qt, list) and len(qt) > 1 and isinstance(qt[1], str) else ""
        return {"name": name, "bars": bars}

    def minute_line(self, code):
        sym = _symbol(code)
        k = self._data(MINUTE + "?" + urllib.parse.urlencode({"code": sym}), _Deadline(TIMEOUT)).get(sym)   # 画线用的，不值得多等
        k = k.get("data") if isinstance(k, dict) else None
        if not isinstance(k, dict):
            return None
        day, points = str(k.get("date") or ""), []
        for r in k.get("data") if isinstance(k.get("data"), list) else []:
            f = r.split() if isinstance(r, str) else []                 # 时分 价 累计量 累计额
            try:
                points.append((f[0], _float(f[1])))
            except (IndexError, ValueError):
                continue
        if not (len(day) == 8 and day.isdigit()) or not points:
            return None
        return {"date": "%s-%s-%s" % (day[:4], day[4:6], day[6:]), "points": points}

    def us_quote(self, symbol):
        """东家栏：一只美股的现价。qt.gtimg.cn/q=us代码，GBK，~ 分隔：第 2 段名称、第 3 段代码（ANT.OQ）、第 4 段现价、
        第 31 段时间（美东）、第 33 段涨跌幅（从 1 数）。代码只认 1～5 个大写字母，别的不出门。"""
        if not (isinstance(symbol, str) and _US.fullmatch(symbol)):
            raise ValueError("不是认得的美股代码")
        raw = self._get(QT + "us" + symbol, _Deadline(TIMEOUT), enc="gbk")
        if '"' not in raw:
            return None
        f = raw.split('"', 1)[1].rsplit('"', 1)[0].split("~")
        if len(f) < 33 or f[2].split(".")[0] != symbol:
            return None
        try:
            price, pct = _float(f[3]), _float(f[32])
        except ValueError:
            return None
        if price <= 0:
            return None
        return {"name": f[1].strip(), "price": price, "pct": pct, "time": f[30].strip()}
