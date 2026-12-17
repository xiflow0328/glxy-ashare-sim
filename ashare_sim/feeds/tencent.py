# -*- coding: utf-8 -*-
"""默认行情源：腾讯公开行情接口 qt.gtimg.cn。

这是一个非官方、无文档的公开网页接口，字段按位置取值，随时可能变化。
本项目与腾讯无关；请自行遵守数据提供方的条款，仅限个人学习研究。

只做撮合必需的事：一次请求批量取现价，指数也是一次请求。
引擎外面还有一层文件缓存（quotes.py），几台机同一刻来问只出一次门。

取价发生在全局文件锁里面（撮合要用锁内那一刻的价），所以超时要短：
单次 4 秒，不 sleep；失败得很快（比如连接被重置）才立刻重试一次，超时了不重试。

进 URL 的只有 rules.is_supported 认的 6 位代码（加 sh/sz 前缀），拼之前再验一遍格式、urlencode；
不合法的直接不问。这个地址是明文 HTTP，所以不跟跳转（跟 tencent_boards.py 同一个写法）：
跳到别的地址（包括本机端口）一律当失败。
"""
import re
import time
import urllib.parse
import urllib.request

from ..rules import exchange_of, is_supported
from .base import QuoteSource, INDEX_SH, INDEX_CY, make_quote
from .tencent_boards import _NoRedirect

URL = "http://qt.gtimg.cn/q="
TIMEOUT = 4
FAST_FAIL = 1.0          # 这么快就失败的，才值得马上重试一次
BATCH = 60
_SYMBOL = re.compile(r"(?:sh|sz)[0-9]{6}")
_OPENER = urllib.request.build_opener(_NoRedirect)


def _open(url, timeout):
    """真正出门的一步（测试里换掉它）。不跟跳转。"""
    return _OPENER.open(urllib.request.Request(url), timeout=timeout)


def _exchange_code(code):
    return exchange_of(code) + code


def _fmt_time(raw):
    """接口给的是 20261204150003，转成 2026-12-04 15:00:03；格式不对就返回空串。"""
    s = (raw or "").strip()
    if len(s) < 14 or not s[:14].isdigit():
        return ""
    return "%s-%s-%s %s:%s:%s" % (s[0:4], s[4:6], s[6:8], s[8:10], s[10:12], s[12:14])


def _num(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return 0.0


class TencentFeed(QuoteSource):
    name = "tencent"

    def _get(self, symbols):
        with _open(URL + ",".join(urllib.parse.quote(s, safe="") for s in symbols), TIMEOUT) as r:
            return r.read().decode("gbk", "ignore")

    def _rows(self, symbols):
        """返回 [(symbol, 字段列表)]。快速失败时立刻重试一次，再失败抛异常。
        symbol 不是 sh/sz＋6 位数字的，不出门，直接抛 ValueError。"""
        for s in symbols:
            if not (isinstance(s, str) and _SYMBOL.fullmatch(s)):
                raise ValueError("不是合法的行情代码")
        t0 = time.monotonic()
        try:
            raw = self._get(symbols)
        except Exception:
            if time.monotonic() - t0 > FAST_FAIL:
                raise
            raw = self._get(symbols)
        out = []
        for line in raw.strip().split("\n"):
            line = line.strip()
            if "=" not in line or '"' not in line:
                continue
            sym = line.split("=", 1)[0].replace("v_", "").strip()
            body = line.split('"', 1)[1].rsplit('"', 1)[0]
            out.append((sym, body.split("~")))
        return out

    def quotes(self, codes):
        out = {}
        codes = [c for c in dict.fromkeys(codes) if is_supported(c)]     # 不合法的不问，当查不到
        for i in range(0, len(codes), BATCH):
            for _sym, f in self._rows([_exchange_code(c) for c in codes[i:i + BATCH]]):
                if len(f) < 49 or not f[2]:
                    continue
                status = f[40].strip() if len(f) > 40 else ""
                out[f[2]] = make_quote(
                    code=f[2], name=f[1], price=_num(f[3]), prev_close=_num(f[4]),
                    open=_num(f[5]), high=_num(f[33]), low=_num(f[34]),
                    change_pct=_num(f[32]), limit_up=_num(f[47]), limit_down=_num(f[48]),
                    status=status if status in ("S", "D") else "",
                    time=_fmt_time(f[30]))
        return out

    def indices(self):
        out = {}
        for sym, f in self._rows([INDEX_SH, INDEX_CY]):
            if len(f) < 35 or not f[3]:
                continue
            out[sym] = {"name": f[1], "price": _num(f[3]), "prev_close": _num(f[4]),
                        "change_pct": _num(f[32]), "time": _fmt_time(f[30])}
        return out
