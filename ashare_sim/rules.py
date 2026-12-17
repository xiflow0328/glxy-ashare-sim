# -*- coding: utf-8 -*-
"""交易规则：代码范围、手数、费用、涨跌停、能不能成交。"""
import math

from . import config, tradecal

# 买入手数：(代码前缀, 板块名, 最少股数, 递增单位)。卖出规则见 sell_lot_error。
STAR = ("688", "689")
BOARDS = [
    (STAR, "科创板", 200, 1),
    (("300", "301"), "创业板", 100, 1),
]
LOT = 100

# 只放沪深 A 股（主板、创业板、科创板）和场内 ETF。
# B 股、北交所、可转债等报价币种或规则不同，一律不收。
# ETF 统一按 T+1、一手 100 股处理（部分 ETF 真实规则是 T+0，这里从严）。
SUPPORTED_PREFIXES = ("600", "601", "603", "605", "688", "689",
                      "000", "001", "002", "003", "300", "301",
                      "159", "51", "56", "58")

UNTRADABLE = "停牌或今天没有成交，现在不能交易"


def norm_code(code):
    c = str(code).strip().lower()
    for p in ("sh.", "sz.", "sh", "sz"):
        if c.startswith(p):
            c = c[len(p):]
            break
    return c.replace(".", "")


def exchange_of(code):
    return "sh" if code.startswith(("5", "6", "9")) else "sz"


def is_supported(code):
    """6 位 ASCII 数字、前缀在 SUPPORTED_PREFIXES 里。只有过了这一关的代码才会拼进行情请求的 URL
    （str.isdigit 认全角和别的文字的数字，所以先看是不是 ASCII）。"""
    return (isinstance(code, str) and len(code) == 6 and code.isascii() and code.isdigit()
            and code.startswith(SUPPORTED_PREFIXES))


def is_etf(code):
    return code.startswith(("159", "5"))


def price_digits(code):
    """价格显示几位小数：ETF 一档 0.001 元，三位；股票两位。金额、费用、盈亏不管什么品种都是两位。"""
    return 3 if is_etf(str(code or "")) else 2


def px(code, v):
    """按品种写价格：ETF 0.583，股票 10.00。"""
    return "%.*f" % (price_digits(code), v)


def lot_rule(code):
    """返回 (板块名, 最少买入股数, 递增单位)。"""
    for prefixes, label, lo, step in BOARDS:
        if code.startswith(prefixes):
            return label, lo, step
    return ("ETF" if is_etf(code) else "主板"), LOT, LOT


def sell_lot_error(code, holding, shares):
    """卖出股数合不合规矩：合规返回 None，否则返回原因。

    主板、创业板和 ETF：要么卖整百股，要么把不足 100 股的零头一次卖掉，
    卖完不能留下新的零股。科创板这里不限（比真实规则宽）。
    """
    if code.startswith(STAR):
        return None
    if shares % LOT == 0 or (holding - shares) % LOT == 0:
        return None
    odd = holding % LOT
    return ("卖出要整百股，或者把 %d 股零股一次卖掉；这样卖会留下新零股（持有 %d 股）"
            % (odd, holding) if odd else
            "卖出要整百股，这样卖会留下新零股（持有 %d 股）" % holding)


def valid_price(x):
    """有限的正数才算价格：挡住 0、负数、NaN 和无穷大。"""
    return isinstance(x, (int, float)) and math.isfinite(x) and x > 0


def commission(amount):
    return max(amount * config.get("commission_rate"), config.get("commission_min"))


def buy_fee(amount):
    return commission(amount)


def sell_fee(amount, code=""):
    """卖出费用：佣金 + 印花税。ETF 不收印花税。"""
    tax = 0.0 if is_etf(code) else amount * config.get("stamp_tax_rate")
    return commission(amount) + tax


def _wan(rate):
    return "万 %g" % round(rate * 10000, 4)


def fee_text():
    """费率说明，跟着 config 走。"""
    s = "佣金%s（最低 %g 元）" % (_wan(config.get("commission_rate")), config.get("commission_min"))
    tax = config.get("stamp_tax_rate")
    return s + ("，卖出另收印花税%s（ETF 不收）" % _wan(tax) if tax else "，不收印花税")


def at_limit_up(q, px):
    return q.get("limit_up", 0) > 0 and px >= q["limit_up"] - 1e-6


def at_limit_down(q, px):
    return q.get("limit_down", 0) > 0 and px <= q["limit_down"] + 1e-6


def quote_date(q):
    t = (q or {}).get("time") or ""
    return t[:10] if len(t) >= 10 else None


def untradable(q):
    """这份行情能不能拿来成交。能就返回 None，不能返回原因。

    涨跌停价为负或 0 不算异常：新股上市头几天没有涨跌幅限制，接口也这么给。
    """
    if not q:
        return "没有行情"
    if not valid_price(q.get("price")):
        return "价格无效"
    if q.get("status") in ("S", "D"):
        return "停牌或退市"
    if tradecal.is_trading_day() and tradecal.session_state() != "pre":
        if (q.get("open") or 0) <= 0:
            return "今天没有开盘价"
        qd = quote_date(q)
        if qd and qd != config.today_str():
            # 休市表过期时的兜底：交易所没开门，行情就还停在上一个交易日
            return "行情日期是 %s，不是今天，可能休市" % qd
    return None
