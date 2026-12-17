# -*- coding: utf-8 -*-
"""自选：机记下「在看、还没买」的那几只（12/15 项目主人点头；旧机市就有，用法照它）。

  自选                         看列表：名字、代码、现价、今日涨跌；持着的标「持」
  自选 加 <代码> [代码 …]       加（别名 add / +）；重复加不报错，只说已经在了
  自选 删 <代码> [代码 …]       删（别名 rm / del / remove / -）
  （英文写 watch / watch add / watch rm）

规矩：
  - 一台机最多 MAX 只；代码校验跟 quote 一样（沪深 A 股和场内 ETF 的 6 位代码，指数不收）。加的时候不出门。
  - 持着的票也能在自选里，不去重；列表里标「持」。quote 不带代码 = 持仓＋自选（重复的只出一次）；
    早报「手上的票」后面一段「在看的」，只列没持仓的；看板持仓页签持仓表下面一小块「在看」，也只列没持仓的。
  - 私有：只在这台电脑上，不推大厅、不进泳池、不进导出（大厅那边的字段是白名单，见 hall.export）。
  - 只有机能加、能删；家里人在命令行（自选）和看板上能看，不能改。

数据（数据目录的 watch.json，写的时候在那把大锁里）：{机名: [代码, …]}，按加的先后。
"""
from . import engine, quotes, rules, store

FILE = "watch.json"
MAX = 20
VERBS = ("自选", "watch")
ADD_WORDS = ("加", "add", "+")
RM_WORDS = ("删", "rm", "del", "remove", "-")
LOOK_WORDS = ("看", "list", "ls")
USAGE = "用法：自选 加 <代码> [代码 …]；自选 删 <代码> [代码 …]；自选 不带字看列表（最多 %d 只）" % MAX
HUMAN = "自选是机自己的清单：在看哪几只由它定，人这边只能看（%s 不带字）。"


def mine(player):
    """这台机的自选（代码的列表，按加的先后）。文件坏了抛 store.CorruptFile。"""
    got = store.load_ledger(FILE, {}).get(player)
    return [c for c in got if rules.is_supported(c)] if isinstance(got, list) else []


def quiet(player):
    """给早报、看板、quote 用：读不出来就当没有，不挡别的。"""
    try:
        return mine(player)
    except store.CorruptFile:
        return []


def held(acct):
    return [c for c, p in (acct or {}).get("positions", {}).items() if engine.pos_shares(p)]


def split_codes(args):
    """机给的一串代码 → (认得的代码, 指数的原字, 认不出来的原字)。quote 和自选共用这一关。"""
    codes, idx, bad = [], [], []
    for a in args:
        low = a.strip().lower()
        c = rules.norm_code(a)
        if len(c) == 6 and c.isascii() and c.isdigit() and low[:2] in ("sh", "sz") \
                and rules.exchange_of(c) != low[:2]:
            idx.append(a)
        elif rules.is_supported(c):
            codes.append(c)
        else:
            bad.append(a)
    return list(dict.fromkeys(codes)), idx, bad


def is_look(args):
    return not args or (len(args) == 1 and args[0].lower() in LOOK_WORDS)


def run(player, args, acct, shown):
    """自选命令（在大锁里）。shown 是回显机给的字的函数（commands._shown）。"""
    if is_look(args):
        return view(player, acct)
    head, rest = args[0].lower(), args[1:]
    if head in ADD_WORDS:
        return _add(player, rest, shown)
    if head in RM_WORDS:
        return _rm(player, rest, shown)
    return USAGE


def _save(player, lst):
    st = store.load_ledger(FILE, {})
    if lst:
        st[player] = lst
    else:
        st.pop(player, None)
    store.save_json(FILE, st)


def _add(player, args, shown):
    if not args:
        return USAGE
    codes, idx, bad = split_codes(args)
    lst = mine(player)
    there = [c for c in codes if c in lst]
    new = [c for c in codes if c not in lst]
    room = max(0, MAX - len(lst))
    got, full = new[:room], new[room:]
    if got:
        _save(player, lst + got)
    out = []
    if got:
        out.append("加好了：%s（自选 %d/%d）" % ("、".join(got), len(lst) + len(got), MAX))
    if there:
        out.append("已经在了：%s" % "、".join(there))
    if full:
        out.append("%s 没加上：自选最多 %d 只，先删几只（自选 删 <代码>）" % ("、".join(full), MAX))
    wrong = [shown(a) for a in idx + bad]
    if wrong:
        out.append("%s 不是能加的代码（只收沪深 A 股和场内 ETF 的 6 位数字代码，指数不收）"
                   % "、".join(wrong[:3] + (["等 %d 个" % len(wrong)] if len(wrong) > 3 else [])))
    return "\n".join(out) if out else USAGE


def _rm(player, args, shown):
    if not args:
        return USAGE
    want = list(dict.fromkeys(rules.norm_code(a) for a in args))
    lst = mine(player)
    gone = [c for c in want if c in lst]
    miss = [c for c in want if c not in lst]
    if gone:
        _save(player, [c for c in lst if c not in gone])
    out = []
    if gone:
        out.append("删掉了：%s（自选 %d/%d）" % ("、".join(gone), len(lst) - len(gone), MAX))
    if miss:
        out.append("不在自选里：%s" % "、".join(shown(c) for c in miss))
    return "\n".join(out)


def view(player, acct):
    lst = mine(player)
    if not lst:
        return "自选是空的。" + USAGE
    have = set(held(acct))
    qs = quotes.get(lst)
    err = quotes.last_error()
    lines = ["自选 %d/%d（只在这台电脑上，不推大厅）：" % (len(lst), MAX)]
    for c in lst:
        q = qs.get(c)
        mark = "  持" if c in have else ""
        if not q:
            lines.append("  %s %s%s" % (c, "行情源没应答（%s），稍后重试" % err if err else "查无此代码", mark))
            continue
        flag = "  停牌" if q.get("status") == "S" else ("  退市" if q.get("status") == "D" else "")
        lines.append("  %s(%s) %s %+.2f%%%s%s" % (q["name"], c, rules.px(c, q["price"]), q["change_pct"], flag, mark))
    lines.append("  加：自选 加 <代码>；删：自选 删 <代码>；quote 不带代码 = 持仓＋自选")
    return "\n".join(lines)


def watching(player, acct):
    """早报、看板用的「在看的」：自选里没持仓的那几只（代码的列表）。"""
    have = set(held(acct))
    return [c for c in quiet(player) if c not in have]
