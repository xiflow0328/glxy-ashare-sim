# -*- coding: utf-8 -*-
"""行情源接口。

引擎只认这里定义的字典结构，不关心数据从哪来。想换行情源，照 QuoteSource
写一个类，实现 quotes() 和 indices() 两个方法，然后在 config.json 里指定它
（见 feeds/__init__.py 和 feeds/custom_example.py）。

个股行情 quotes(codes) 返回 {代码: 行情}，行情字段：
  code        6 位代码，例如 "600519"
  name        名称
  price       现价（收盘后就是收盘价）
  prev_close  昨收
  open        今开；还没开盘或停牌时为 0
  high, low   今日最高、最低；没有成交时为 0
  change_pct  涨跌幅，百分数（+1.23 表示涨 1.23%）
  limit_up    涨停价；没有涨跌幅限制时填 0 或负数
  limit_down  跌停价；同上
  status      "" 正常；"S" 停牌；"D" 退市
  time        行情时间，"YYYY-MM-DD HH:MM:SS"（北京时间）；拿不到就填 ""

  time 很重要：引擎靠它判断「这份行情是不是今天的」「是不是 13:00 之后的」。
  不填也能跑，但休市自检和午休单的判断会退回只看本机时钟。

指数 indices() 返回 {指数代码: 行情}，至少包含上证 sh000001 和创业板指 sz399006，
字段只需要 name、price、prev_close、change_pct、time。

查不到的代码直接不出现在返回值里；整个请求失败就抛异常，由调用方记录。
"""

INDEX_SH = "sh000001"
INDEX_CY = "sz399006"
INDEX_NAMES = {INDEX_SH: "上证", INDEX_CY: "创业板"}


class QuoteSource:
    name = "base"

    def quotes(self, codes):
        raise NotImplementedError

    def indices(self):
        raise NotImplementedError


def make_quote(code, name, price, prev_close, open=0.0, high=0.0, low=0.0,
               change_pct=None, limit_up=0.0, limit_down=0.0, status="", time=""):
    """按上面的字段拼一份行情。change_pct 不给就按现价和昨收算。"""
    if change_pct is None:
        change_pct = round((price / prev_close - 1) * 100, 2) if prev_close else 0.0
    return {"code": code, "name": name, "price": float(price),
            "prev_close": float(prev_close), "open": float(open),
            "high": float(high), "low": float(low), "change_pct": float(change_pct),
            "limit_up": float(limit_up), "limit_down": float(limit_down),
            "status": status, "time": time}


class BoardSource:
    """板块、概念、K线的来源（给 板块 / 概念 / K线 三个看盘命令用，做T海报的分时线也从这里取；撮合用不到）。

    跟 QuoteSource 分开：想换现价来源的人不用管这些；不想连这几个地址的，config.json 里写 "board_feed": "off"。
    默认是 feeds/tencent_boards.py；自己写的话照下面的方法签名返回同样的字典，config.json 里写
    "board_feed": "/绝对路径/文件.py:类名"（锁着 ASHARE_SIM_LOCKED_CONFIG 时不认，只用内置的）。

    kind 是板块的种类："hy" 申万一级行业、"hy2" 申万二级行业、"gn" 概念。
    板块记录 {"code": 板块代码（来源自己的编号）, "name": 名称, "pct": 今日涨跌幅（百分数）}。
    成分股记录 {"code": 6 位代码, "name", "price": 现价, "pct": 涨跌幅（百分数）, "amount": 成交额（元）}。

      turnover()               {"amount": 沪深两市今天到现在的成交额（元）}
      board_rank(kind, n)      {"top": 涨幅最高的 n 个板块（从高到低）, "bottom": 涨幅最低的 n 个（从低到高）}
      board_names(kind)        这一种的全部板块 [{"code", "name"}]（按名字找板块用）
      board_members(code, n)   {"total": 成分股只数, "top": 涨幅最高的 n 只, "bottom": 涨幅最低的 n 只}
      stock_plates(code)       一只票属于哪些板块：{"name": 名称（拿不到填 ""）, "industry": [行业，粗的在前],
                               "concept": [概念]}；没有这只票返回 None
      daily_bars(code, n)      最近 n 根前复权日线：{"name": 名称, "bars": [{"date": "YYYY-MM-DD", "open", "close",
                               "high", "low", "volume": 成交量（手）}, ...从旧到新]}；没有这只票返回 None
      index_bars(symbol, n)    同上，但给的是指数，symbol 带交易所前缀（"sh000001" 上证）：补记没取到的上证收盘点位用。
                               没有就返回 None。不写也行：收盘时没取到的上证点位就一直空着，积分等到下一个交易日 20:00，那天不算
      minute_line(code)        最近一个交易日的分时：{"date": "YYYY-MM-DD", "points": [("0930", 价), ...从早到晚]}；
                               没有这只票返回 None。不写这个方法也行：做T海报就不画线
      us_quote(symbol)         一只美股的现价（东家栏用）：{"name", "price", "pct": 涨跌幅（百分数）,
                               "time": 美东时间 "YYYY-MM-DD HH:MM:SS"}；没有这个代码返回 None。不写也行：不出东家栏

    整个请求失败就抛异常；查不到的东西不要编。调用方有缓存，几台机同一刻来问只出一次门。
    """
    name = "base"

    def turnover(self):
        raise NotImplementedError

    def board_rank(self, kind, n):
        raise NotImplementedError

    def board_names(self, kind):
        raise NotImplementedError

    def board_members(self, code, n):
        raise NotImplementedError

    def stock_plates(self, code):
        raise NotImplementedError

    def daily_bars(self, code, n):
        raise NotImplementedError

    def index_bars(self, symbol, n):
        return None

    def minute_line(self, code):
        raise NotImplementedError

    def us_quote(self, symbol):
        raise NotImplementedError
