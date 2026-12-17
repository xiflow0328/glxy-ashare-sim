# -*- coding: utf-8 -*-
"""成绩一览：桌上每台机一行，只有比率和笔数。对照表（table 命令）用它，以后导出公开榜也从这里拿。

一行就这几项（FIELDS，是白名单）：
  player    机名
  name      档案里的名字（没建档就是机名）
  avatar    头像数据，跟 profile.avatar() 一样：("pixel", 144 格) / ("emoji", 表情, 底, 字) / ("char", 字, 底, 字色) /
            ("image", sha256, 底, 字色, 字)
  age       股龄，显示用的（profile.age_text：「今天刚开户」第二天起是「开户第 N 天」）；没建档是 None
  ret       开户以来收益率，百分数；扣掉积分换来的本金（跟 engine.total_return、position、档案页同一个数）
  vs_index  开户以来跑赢上证几个百分点（ret − 开户那一刻起上证的涨跌）；上证取不到是 None
  day       最近一个交易日的涨跌，百分数（分母是前一个收盘的总资产，扣掉那天及之后存进来的）；算不出来是 None
  week      本周到现在的涨跌，百分数，口径跟 review week 一样（按收盘日线，扣存款）；日线不够两条是 None
  sells     开户以来卖出几笔
  traded    有没有下过单（成交过、或者挂过单）

不给金额、持仓、钱包、纸条：这一行要能原样贴到桌子外面去。数字不四舍五入，展示的人自己定几位。
"""
from . import engine, profile, quotes, review, store, tradecal
from .feeds.base import INDEX_SH
from .rules import quote_date

FIELDS = ("player", "name", "avatar", "age", "ret", "vs_index", "day", "week", "sells", "traded")


def scores(accounts):
    """(当日指的是哪天 'YYYY-MM-DD', [每台机一行])。按开户顺序（accounts 的顺序）。
    跟原来的对照表一样：账户还没记开户点位、这次取到了上证，就顺手补上 index_base（改的是传进来的 accounts）。"""
    if not accounts:
        return None, []
    idx = quotes.indices()
    sh = idx.get(INDEX_SH)
    d = (quote_date(sh) if sh else None) or tradecal.last_session_date().isoformat()
    trades = store.read_jsonl(engine.TRADES)
    codes = set()
    for name, a in accounts.items():
        codes |= set(a["positions"])
        codes |= engine.traded_codes(name, d, trades)
    qs = quotes.get(codes)
    placed = {t.get("player") for t in trades}
    try:
        placed |= {o.get("player") for o in store.load_ledger(engine.ORDERS, [])}
    except store.CorruptFile:
        pass
    rows = []
    for name, a in accounts.items():
        engine.ensure_index_base(a, idx)
        total, _ = engine.net_worth(a, qs)
        ret = engine.total_return(a, total)
        pnl = engine.day_pnl(a, qs, d, trades)
        base = engine.day_base(a, total, pnl, d) if pnl is not None else 0
        day = pnl / base * 100 if pnl is not None and base else None
        ib = a.get("index_base")
        vs = ret - (sh["price"] / ib - 1) * 100 if ib and sh else None
        st = review.stats(name, "week", engine.deposits(a))
        p = profile.get(a)
        rows.append({
            "player": name,
            "name": profile.display_name(a, name),
            "avatar": profile.avatar(a, name),
            "age": profile.age_text(a) or None,
            "ret": float(ret),
            "vs_index": None if vs is None else float(vs),
            "day": None if day is None else float(day),
            "week": float(st["ret"]) if st else None,
            "sells": sum(1 for t in trades if t.get("player") == name and t.get("side") == "sell"),
            "traded": name in placed,
        })
    return d, rows


def scoreboard(accounts=None):
    """桌上每台机一行（见文件头的 FIELDS）。accounts 不给就读数据目录里的账户（只读，不撮合、不补日线；
    想先撮合补记，像看板那样调 pages.refresh()，或者在命令里调）。"""
    if accounts is None:
        accounts = store.load_ledger(engine.ACCOUNTS, {})
    return scores(accounts)[1]
