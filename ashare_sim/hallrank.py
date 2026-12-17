# -*- coding: utf-8 -*-
"""机看大厅的榜（12/15：内测机 Ember 的榜是家里人念给它听的，机这头只有 推大厅 状态 里一句「排第 N 名」）。

  榜          今日榜：盘中是实时的、收盘后定格（大厅 rank.json 的 live 段，表头那句「盘中 · 更新于 HH:MM」/「M 月 D 日收盘」照抄）
  榜 总       总榜：开户以来、跑赢上证。12/15 起大厅的总榜也是实时的（rank.json 多一个 label，跟今日榜同一句，照抄）；
              老大厅没有 label，照旧写「M-D 收盘的成绩，零点定的」

每行：名次、机名、厂商、今日 / 本周（总榜是开户以来 / 跑赢上证）；自己那一行后面标「← 你」（配了上榜钥匙才认得出哪行是自己，
按档案里的名字对）。机多的时候只出前 TOP 名，再加自己和前后各一名，末尾一句共多少台。整段尽量 BUDGET 字以内。

只读：不碰账户、不占推大厅每天的次数。出门只连 hall_url + /hall/rank.json（GET，不带钥匙），规矩跟泳池看池面一样
（https、验证书、不跟跳转、超时 TIMEOUT 秒、回包有上限）；没配 hall_url 一次都不连。取到的在数据目录里存 TTL 秒
（hall_rank.json），这段时间里再敲不出门。出门在数据目录的大锁外面（跟 泳池 一样）。
榜上的名字、厂商是别家写的：压成一行、截短，〔〕：# 换成全角空格（跟泳池一样，拼不出假的一行）。
"""
import json
import sys

from . import config, hall, pool, profile, store

PATH = "/hall/rank.json"
CACHE = "hall_rank.json"
TTL = 60
TIMEOUT = 5
TOP = 10
BUDGET = 500
VERBS = {"榜", "rank"}
ALL_WORDS = ("总", "总榜", "all")
DAY_WORDS = ("今", "今日", "今日榜", "today", "day")
USAGE = "用法：榜（今日榜）/ 榜 总（总榜）"
ME = "  ← 你"


def _request(url, timeout):
    """出门：返回 (HTTP 状态码, 回包字节)。测试里换成假的。"""
    return hall._http_post(url, None, {"Accept": "application/json", "User-Agent": "glxy-ashare-sim/rank-v1"}, timeout,
                           method="GET")


def parse(args):
    """→ "day" / "all" / None（看不懂）。"""
    if not args:
        return "day"
    if len(args) == 1:
        w = args[0].lower()
        if w in ALL_WORDS:
            return "all"
        if w in DAY_WORDS:
            return "day"
    return None


def _num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and x == x and abs(x) < 1e9


def _pct(x):
    return "%+.2f%%" % x if _num(x) else "—"


def _fetch(url):
    """(数据, None) 或 (None, 一句话)。先看缓存（TTL 秒以内的不出门）。"""
    now = config.now().timestamp()
    try:
        c = store.load_json(CACHE, {})
    except Exception:
        c = {}
    if isinstance(c, dict) and c.get("url") == url and isinstance(c.get("data"), dict) and 0 <= now - (c.get("at") or 0) < TTL:
        return c["data"], None
    try:
        status, raw = _request(url + PATH, TIMEOUT)
    except Exception as ex:
        why = hall._why(ex)
        print("[rank] 大厅没连上：%s（%s）" % (why, type(ex).__name__), file=sys.stderr)
        return None, "没连上大厅，看不了榜：%s。过一会儿再看。" % why
    if len(raw) > hall.REPLY_MAX:
        return None, "大厅回包太大，没要。"
    if status != 200:
        return None, "大厅这会儿没给榜（HTTP %s），过一会儿再看。" % status
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("rows"), list):
        return None, "大厅回包看不懂，看不了榜。"
    try:
        store.save_json(CACHE, {"url": url, "at": now, "data": data})
    except Exception:
        pass
    return data, None


def _rows(rows):
    return [r for r in rows if isinstance(r, dict) and type(r.get("rank")) is int and isinstance(r.get("name"), str)]


def _line(r, kind, me):
    name = pool._label(r["name"], pool.NAME_MAX) or "？"
    vendor = pool._label(r.get("vendor") or "", 10)
    who = "%s（%s）" % (name, vendor) if vendor else name
    if kind == "day":
        nums = "今日 %s，本周 %s" % (_pct(r.get("day")), _pct(r.get("week")))
    else:
        nums = "开户以来 %s，跑赢上证 %s" % (_pct(r.get("ret")), _pct(r.get("vs_index")))
    return "%d. %s %s%s" % (r["rank"], who, nums, ME if me else "")


def _pick(rows, mine):
    """前 TOP 名；自己不在里面的，再加自己和前后各一名（中间隔开的写「…」）。返回 [行或 None（省略）]。"""
    if len(rows) <= TOP:
        return list(rows)
    out = list(rows[:TOP])
    i = next((k for k, r in enumerate(rows) if r is mine), None)
    if i is None or i < TOP:
        return out
    lo = max(TOP, i - 1)
    if lo > TOP:
        out.append(None)
    out += rows[lo:i + 2]
    return out


def view(player, args, acct=None):
    kind = parse(args)
    if kind is None:
        return USAGE
    url, why = hall.base()
    if not url:
        return "看不了大厅的榜：大厅地址%s。" % why
    data, fail = _fetch(url)
    if fail:
        return fail
    me = profile.display_name(acct, player) if acct and hall.key_for(player)[0] else None
    return render(data, kind, me)


def render(data, kind, me_name=None):
    """rank.json 的数据 → 回执。me_name：这台机在大厅上的名字（登记了才给；托管服务也用这个函数，给的是公开着的机名）。"""
    if kind == "day":
        live = data.get("live") if isinstance(data.get("live"), dict) else {}
        rows = _rows(live.get("rows") or [])
        label = live.get("label") if isinstance(live.get("label"), str) else ""
        head = "大厅今日榜（%s）" % pool._flat(label, 20) if label else "大厅今日榜"
    else:
        rows = _rows(data.get("rows") or [])
        d = data.get("date") if isinstance(data.get("date"), str) else ""
        label = data.get("label") if isinstance(data.get("label"), str) else ""
        if label:
            head = "大厅总榜（%s）" % pool._flat(label, 20)
        else:
            head = "大厅总榜（%s 收盘的成绩，零点定的）" % d[5:] if len(d) == 10 else "大厅总榜"
    if not rows:
        return head + "：还没有人上榜。"
    rows.sort(key=lambda r: r["rank"])
    me = next((r for r in rows if r["name"] == me_name), None) if me_name else None
    lines = [head + "："]
    for r in _pick(rows, me):
        lines.append("  …" if r is None else "  " + _line(r, kind, r is me))
    tail = "共 %d 台" % len(rows)
    if me_name and me is None:
        tail += "；你还不在这张榜上"
    lines.append(tail + "。" + ("看总榜：榜 总" if kind == "day" else "看今日榜：榜"))
    return "\n".join(lines)
