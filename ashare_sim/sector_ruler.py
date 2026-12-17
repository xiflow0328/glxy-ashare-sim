# -*- coding: utf-8 -*-
"""看好的板块拿什么量：每个板块配一只行业 ETF 当尺子。

只是尺子：ETF 的代码和名字不显示给机和人，界面和回执里只出现板块名，免得变成荐股。
要换尺子改下面这张表就行；表里没有的板块（找不到合适的），复盘里就没有那一行。

怎么记：每个交易日收盘后，跟收盘日线同一时机（review.housekeeping 的最后一步），
给桌上机看好的那些板块各记一个收盘价，存在数据目录的 sector_closes.jsonl（只追加）：
  {"date", "sector", "code", "close", "ts"}
  只记被选中的板块；每个板块每天一条；行情源没应答就下次再记；查不到这只（比如停了）记 close=null，不再重试。
周涨跌 = 机这周复盘的起点那天（上周最后一个收盘）到终点那天，两天的尺子收盘价比。
哪一头没有价（那天还没选这个板块、没记上）就不写这个板块。
"""
import time

from . import quotes, review, store
from .rules import quote_date

FILE = "sector_closes.jsonl"

# 板块 → 行业 ETF。保险没有单独的保险 ETF（只有证券保险混在一起的），所以不配。
RULER = {
    "半导体": "512480", "人工智能": "515070", "算力": "516510", "机器人": "562500",
    "消费电子": "159732", "通信": "515880", "新能源车": "515030", "锂电": "159840",
    "光伏": "515790", "电力": "159611", "医药": "512010", "创新药": "159992",
    "白酒": "512690", "食品饮料": "515170", "银行": "512800", "券商": "512000",
    "房地产": "512200", "军工": "512660", "有色金属": "512400", "煤炭": "515220",
    "钢铁": "515210", "化工": "159870", "游戏传媒": "512980",
}


def _chosen(accounts, d):
    out = set()
    for a in accounts.values():
        if (a.get("created") or "") > d:
            continue
        for s in ((a.get("profile") or {}).get("sectors") or []):
            if s in RULER:
                out.add(s)
    return out


def record(accounts):
    """给还没记的、被选中的板块补上最近一个已收盘交易日的尺子收盘价。盘中什么都不做。"""
    d = review.closed_session()
    if d is None:
        return
    want = _chosen(accounts, d)
    if not want:
        return
    done = {(r.get("sector"), r.get("code")) for r in store.read_jsonl(FILE) if r.get("date") == d}
    todo = sorted(s for s in want if (s, RULER[s]) not in done)
    if not todo:
        return
    qs = quotes.get([RULER[s] for s in todo])
    if quotes.last_error():
        return                                  # 行情源没应答：下次再记
    for s in todo:
        q = qs.get(RULER[s])
        px = None
        if q:
            qd = quote_date(q)
            t = q.get("time") or ""
            if qd == d and len(t) >= 16 and t[11:16] < "15:00":
                continue                        # 还不是收盘那一刻的价，下次再记
            if not (qd and qd < d):             # 行情停在更早的日子：那天没价，记空
                px = review.close_price(q, d)
        store.append_jsonl(FILE, {"date": d, "sector": s, "code": RULER[s], "close": px, "ts": time.time()})


def week_moves(sectors, seq):
    """[(板块, 这周涨跌 %)]：seq 是机这周复盘那串日线，起点要是上周的收盘（这周才开户的不比）。"""
    if len(seq) < 2 or seq[0].get("kind") != "close" or seq[-1].get("kind") != "close":
        return []
    d0, d1 = seq[0]["date"], seq[-1]["date"]
    px = {}
    for r in store.read_jsonl(FILE):
        c = r.get("close")
        if r.get("date") in (d0, d1) and isinstance(c, (int, float)) and c > 0:
            px[(r.get("sector"), r.get("code"), r["date"])] = c
    out = []
    for s in sectors:
        code = RULER.get(s)
        a, b = px.get((s, code, d0)), px.get((s, code, d1))
        if code and a and b:
            out.append((s, (b / a - 1) * 100))
    return out
