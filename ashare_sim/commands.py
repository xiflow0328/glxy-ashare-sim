# -*- coding: utf-8 -*-
"""文字命令。MCP 的 trade 工具和命令行都走 run()。

回执尽量短，每条几行：AI 的上下文也是成本。

扩展命令：外面的代码不改这里，用 register() 加命令（比如托管时挂排行榜、whoami）。
怎么让外面的代码被加载：环境变量 ASHARE_SIM_EXTENSIONS，写模块名或 .py 文件路径，
几项用 os.pathsep（macOS / Linux 是冒号）隔开；第一次 run() 时导入，模块在导入时调 register()。
"""
import functools
import importlib
import importlib.util
import os
import sys
import time
import traceback

from . import (allowance, board, briefing, config, datebook, employer, engine, hall, hallrank, marketdata, notice, phone, plans,
               points, pool, profile, quotes, review, rival, rules, store, tday, track, tradecal, watch)
from .feeds.base import INDEX_SH

RECENT = "recent_orders.json"
DEDUP_SECS = 120
RATE_FILE = "rate.json"
HISTORY_MAX = 50
PROFILE_VERBS = ("建档", "档案", "profile")
MOTTO_VERBS = ("宣言", "motto")
AVATAR_VERBS = ("头像", "avatar")
# 动钱、写纸条、改档案的命令：客户端重发不做第二次
PLAN_VERBS = ("约单", "plan")
CAL_VERBS = datebook.VERBS
DEDUP_VERBS = ("buy", "sell", "redeem", "兑换", "note", "纸条") + PROFILE_VERBS + MOTTO_VERBS + AVATAR_VERBS + PLAN_VERBS + CAL_VERBS
NOTE_VERBS = ("note", "纸条")
TEXT_VERBS = NOTE_VERBS + PROFILE_VERBS + MOTTO_VERBS + AVATAR_VERBS + PLAN_VERBS + CAL_VERBS   # 字里可能带 #，不当单号拆
# 同一类命令在去重表里用同一个名字：纸条 = note，建档 = profile ……
FAMILY = dict([(v, "note") for v in NOTE_VERBS] + [(v, "profile") for v in PROFILE_VERBS]
              + [(v, "motto") for v in MOTTO_VERBS] + [(v, "avatar") for v in AVATAR_VERBS]
              + [(v, "plan") for v in PLAN_VERBS] + [(v, "cal") for v in CAL_VERBS])
SETTERS = ("profile", "motto", "avatar")   # 「改成某样」的命令：改成乙又改回甲，甲不能被当成重发吃掉
_m = engine._m


def cmd_open(player, args, accounts, orders):
    """没开户：不直接开，先给开户指引（建档填好才开户，见 cmd_profile）。"""
    acct = accounts.get(player)
    if acct:
        out = "%s 已经开过户了，用 position 看账户。" % player
        h = profile.hint(acct)
        return out + ("\n" + h.strip() if h else "")
    return profile.guide(player)


def cmd_profile(player, args, accounts, orders):
    """建档 名字=… 股龄=… 板块=…：没开户的填齐了就开户；开过户的改档案（改板块留记录）。
    不带参数：看自己的档案卡；还没开户就是开户指引。"""
    acct = accounts.get(player)
    if not args:
        if acct is None:
            return False, profile.guide(player)
        if not profile.complete(acct):
            return False, profile.guide(player, acct)
        return False, profile.view(acct, player)
    return profile.apply(player, args, accounts)


def cmd_motto(player, args, accounts, orders):
    acct = accounts.get(player)
    if not acct:
        return False, engine.NOT_OPEN % player
    if not args:
        return False, profile.show_motto(acct)
    return profile.set_motto(acct, args)


def cmd_avatar(player, args, accounts, orders):
    if profile.is_palette(args):
        return False, profile.palette()
    acct = accounts.get(player)
    if not acct:
        return False, engine.NOT_OPEN % player
    if not args:
        return False, profile.show_avatar(acct, player)
    vals, lead, unknown = profile._kv(args, profile.AVATAR_KEYS)
    if "image" in vals and not lead and not unknown and len(vals) == 1:
        if config.hide_paths():                     # 托管：机给的路径在服务器上，不替它去读
            return False, "托管的桌用不了图片头像（读不到你那边的文件）；表情和自己画的照常能用。"
        data, err = profile.read_image(vals["image"])
        if err:
            return False, err
        return set_image(player, acct, data)
    before = profile.get(acct).get("avatar")
    ok, out = profile.set_avatar(player, acct, args)
    if ok:
        notice.avatar_changed(player, acct, before)    # 家里人小手机的「通知」里记一条（跟原来一样的不记）
    return ok, out


def set_image(player, acct, data):
    """换成图片头像：机的「头像 图=…」和看板上家里人上传都走这里。调用方拿着锁、负责存账本。
    家里人小手机的「通知」里记一条「换了新头像」（开着推大厅的补一句会上榜）；回执最后一句说会不会上大厅。"""
    before = profile.get(acct).get("avatar")
    ok, out = profile.set_image(player, acct, data)
    if ok:
        notice.avatar_changed(player, acct, before, bool(hall.state(player).get("on")))
        out += "\n" + hall.avatar_line(player)
    return ok, out


def upload_avatar(player, data):
    """看板上家里人传了一张图（board_server 的 POST /avatar）。跟别的命令一样进锁：撮合到期挂单、补记，再换头像。
    返回 (成没成, 说明)。"""
    box = {}

    def fn(p, a, accounts, orders):
        acct = accounts.get(p)
        if not acct:
            box["r"] = (False, engine.NOT_OPEN % p)
        else:
            box["r"] = set_image(p, acct, data)
        return box["r"][1]
    out = _run_safe(player, "头像上传", fn, [], None, False, True)
    return box.get("r", (False, out))


def _shown(a, width=12):
    """回执里回显机给的字：控制字符和空白换成 ?，太长的截断（不让换行、超长串原样进回执）。"""
    s = "".join(ch if ch.isprintable() and not ch.isspace() else "?" for ch in str(a)[:width + 1])
    return s[:width] + "…" if len(s) > width else s


def cmd_quote(player, args, accounts, orders):
    notes = []
    codes, idx, bad = watch.split_codes(args)
    for a in idx:
        notes.append("  %s 是指数，quote 查不了；上证和创业板的涨跌在早报（briefing）里有。" % _shown(a))
    if bad:
        notes.append("  %s%s 不是能查的代码，没去查（只收沪深 A 股和场内 ETF 的 6 位数字代码；指数看早报 briefing）。"
                     % ("、".join(_shown(a) for a in bad[:3]), " 等 %d 个" % len(bad) if len(bad) > 3 else ""))
    if not args:                                    # 不带代码：持仓＋自选，跟持仓重复的只出一次（自选最多 20 只，不算 quote_max）
        codes = list(dict.fromkeys(watch.held(accounts.get(player)) + watch.quiet(player)))
        if not codes:
            return "手上没票，自选也是空的。用法：quote 代码 [代码 ...]；自选 加 <代码> 记下在看的"
    elif len(codes) > config.get("quote_max"):
        return "一次最多查 %d 只，你给了 %d 只。" % (config.get("quote_max"), len(codes))
    lines = ["行情（%s · %s）" % (tradecal.SESSION_LABEL[tradecal.session_state()],
                                config.now().strftime("%m-%d %H:%M"))] + notes
    if not codes:
        return "\n".join(lines)
    qs = quotes.get(codes)
    err = quotes.last_error()
    for c in codes:
        q = qs.get(c)
        if not q:
            lines.append("  %s %s" % (c, "行情源没应答（%s），稍后重试" % err if err else "查无此代码"))
            continue
        p = lambda v: rules.px(c, v)                                             # noqa: E731
        lim = ("涨停 %s 跌停 %s" % (p(q["limit_up"]), p(q["limit_down"]))
               if q["limit_up"] > 0 else "无涨跌幅限制")
        flag = "  停牌" if q.get("status") == "S" else ("  退市" if q.get("status") == "D" else "")
        lines.append("  %s(%s) %s %+.2f%%%s" % (q["name"], c, p(q["price"]), q["change_pct"], flag))
        lines.append("    昨收 %s 今开 %s 高 %s 低 %s · %s"
                     % (p(q["prev_close"]), p(q["open"]), p(q["high"]), p(q["low"]), lim))
    return "\n".join(lines)


def cmd_sector(player, args, accounts=None, orders=None):
    """板块：今天的行业板块榜；板块 板块名 [只数]：这个板块里涨得最多、跌得最多的票。不碰账户（在大锁外面跑）。"""
    return marketdata.sector(args)


def cmd_concept(player, args, accounts=None, orders=None):
    """概念：今天的概念板块榜；概念 代码：这只票属于哪些行业和概念。不碰账户（在大锁外面跑）。"""
    return marketdata.concept(args)


def cmd_kline(player, args, accounts=None, orders=None):
    """K线 代码 [根数]：最近几根日线和 5/10/20 日均线。不碰账户（在大锁外面跑）。"""
    return marketdata.kline(args)


def cmd_buy(player, args, accounts, orders):
    return engine.place(player, args, accounts, orders, "buy")


def cmd_sell(player, args, accounts, orders):
    return engine.place(player, args, accounts, orders, "sell")


def cmd_position(player, args, accounts, orders):
    acct = accounts.get(player)
    if not acct:
        return engine.NOT_OPEN % player
    qs = quotes.get(list(acct["positions"]))
    engine.heal_names(acct, qs)                     # 以前没取到名字的，这次取到了就换上
    idx = quotes.indices()
    engine.ensure_index_base(acct, idx)
    total, mv = engine.net_worth(acct, qs)
    ret = engine.total_return(acct, total)
    lines = ["%s 的账户（%s）" % (player, config.now().strftime("%m-%d %H:%M")),
             "  总资产 %s（%+.2f%%）  现金 %s  市值 %s" % (_m(total), ret, _m(acct["cash"]), _m(mv))]
    if acct.get("frozen"):
        lines.append("  可用 %s，挂单冻结 %s" % (_m(engine.avail_cash(acct)), _m(acct["frozen"])))
    if engine.deposits(acct):
        lines.append("  本金 %s（含积分换来的 %s，算存款不算收益）"
                     % (_m(engine.principal(acct)), _m(engine.deposited(acct))))
    sh, base = idx.get(INDEX_SH), acct.get("index_base")
    if sh and base:
        iret = (sh["price"] / base - 1) * 100
        gap = ret - iret
        lines.append("  开户以来上证 %+.2f%%，你 %+.2f%%，%s %.2f%%"
                     % (iret, ret, "跑赢" if gap >= 0 else "跑输", abs(gap)))
    hint = profile.hint(acct)
    if not acct["positions"]:
        lines.append("  空仓。")
        return "\n".join(lines + ([hint] if hint else []))
    d = config.today_str()
    for code, pos in sorted(acct["positions"].items()):
        n = engine.pos_shares(pos)
        cost = engine.pos_cost(pos)
        q = qs.get(code)
        px = q["price"] if q else engine.pos_paid(pos) / n     # 查不到行情按买入均价（不含手续费），跟总资产一个口径
        pnl = n * px - cost
        tags = []
        locked = n - engine.sellable(pos, d) - engine.pos_frozen(pos)
        if locked > 0:
            tags.append("T+1锁%d" % locked)
        if engine.pos_frozen(pos):
            tags.append("挂卖%d" % engine.pos_frozen(pos))
        if q and q.get("pre_close"):
            tags.append(quotes.PRE_CLOSE)
        if q and rules.at_limit_down(q, px):
            tags.append("跌停")
        elif q and rules.at_limit_up(q, px):
            tags.append("涨停")
        old = quotes.old_day(q) if q else None         # 开盘前：这个涨跌是哪天的就写哪天
        day = ("%s %+.2f%%" % (old[5:], q["change_pct"]) if old else "今日%+.2f%%" % q["change_pct"]) if q else "今日—"
        nm = engine.pos_name(code, pos, q)
        lines.append("  %s %d股 现价%s %s 成本%.3f 浮盈%+.2f(%+.2f%%)%s"
                     % ("%s(%s)" % (nm, code) if nm != code else code, n, rules.px(code, px), day, cost / n, pnl,
                        pnl / cost * 100 if cost else 0,
                        (" [" + " ".join(tags) + "]") if tags else ""))
    return "\n".join(lines + ([hint] if hint else []))


def cmd_orders(player, args, accounts, orders):
    mine = [o for o in orders if o["player"] == player and o["status"] == "pending"]
    if not mine:
        return "没有挂着的单。"
    qs = quotes.get(sorted({o["code"] for o in mine}))
    lines = ["挂着的单："]
    for o in mine:
        verb = "买" if o["side"] == "buy" else "卖"
        q = qs.get(o["code"])
        now_px = "现价 %s" % rules.px(o["code"], q["price"]) if q else "现价 —"
        if o.get("limit"):
            kind = "预约" if o["valid_date"] > o["queued_date"] and not o.get("intraday") else "限价"
            lines.append("  [%s] %s %s(%s) %d股 @%s %s · %s %s 收盘前有效"
                         % (o["id"], verb, o["name"], o["code"], o["shares"], rules.px(o["code"], o["limit"]), now_px,
                            kind, o["valid_date"]))
        else:
            how = "13:00 后按当时价" if o.get("after_noon") else "开盘价"
            lines.append("  [%s] %s %s(%s) %d股 市价 %s · %s 按%s成交"
                         % (o["id"], verb, o["name"], o["code"], o["shares"], now_px,
                            o["valid_date"], how))
    lines.append("  撤单：cancel <单号>")
    return "\n".join(lines)


def cmd_cancel(player, args, accounts, orders):
    if not args:
        return "用法：cancel <单号>（orders 查单号）"
    return engine.cancel(player, args[0].lstrip("[#").rstrip("]"), accounts, orders)


def cmd_history(player, args, accounts, orders):
    n = 10
    if args:
        a = args[0]
        if not (a.isascii() and a.isdigit()) or int(a) == 0:
            return "用法：history [n]，n 是 1 到 %d 的正整数，不写就看最近 10 笔。" % HISTORY_MAX
        n = min(int(a), HISTORY_MAX)
    recs = [r for r in store.read_jsonl(engine.TRADES) if r.get("player") == player]
    if not recs:
        return "还没有成交记录。"
    res = tday.results(recs)
    names = engine.trade_names(recs, accounts.get(player))
    lines = ["最近 %d 笔成交：" % min(n, len(recs))]
    for r in recs[-n:]:
        word = tday.text(res.get(id(r)))
        pnl = ("" if word is None else "  盈亏" + word if word == tday.PENDING else
               "  " + word if word.startswith("T") else "  盈亏 " + word)
        lines.append("  %s %s %s(%s) %d股 @%s 费%.2f%s"
                     % (r["date"], "买" if r["side"] == "buy" else "卖", engine.trade_name(r, names), r["code"],
                        r["shares"], rules.px(r["code"], r["price"]), r.get("fee", 0), pnl))
    return "\n".join(lines)


def cmd_track(player, args, accounts, orders):
    return track.command(player, args, accounts.get(player))


def cmd_table(player, args, accounts, orders):
    if len(accounts) == 1:      # 对照表要两台以上的机同桌才有意义
        if player in accounts:
            return "这桌只有你一台机，看自己的成绩用 review / position"
        return "这桌只有一台机，对照表要两台以上同桌才有意义。"
    return board.table(accounts)


def cmd_briefing(player, args, accounts, orders):
    return briefing.briefing(player, mark=False, accounts=accounts) or engine.NOT_OPEN % player


def cmd_review(player, args, accounts, orders):
    if player not in accounts:
        return engine.NOT_OPEN % player
    acct = accounts[player]
    return review.report(player, args, engine.deposits(acct), profile.get(acct).get("sectors") or ())


def cmd_wallet(player, args, accounts, orders):
    if player not in accounts:
        return engine.NOT_OPEN % player
    return allowance.view(player)


def cmd_note(player, args, accounts, orders):
    """纸条 <想说的话>：给家里人留一张纸条；不带字：看自己最近留过的。"""
    if player not in accounts:
        return False, engine.NOT_OPEN % player
    if not args:
        return False, allowance.note_list(player)
    return allowance.note(player, args)


def cmd_points(player, args, accounts, orders):
    if player not in accounts:
        return engine.NOT_OPEN % player
    return points.view(player, accounts[player])


def cmd_shop(player, args, accounts, orders):
    if player not in accounts:
        return engine.NOT_OPEN % player
    return points.shop(player)


def cmd_redeem(player, args, accounts, orders):
    if player not in accounts:
        return False, engine.NOT_OPEN % player
    return points.redeem(player, args, accounts[player])


def cmd_plan(player, args, accounts, orders):
    """约单：看 / 写一条 / 撤 / 补一句结果（plans.py）。人只能看（run() 里先挡了）。"""
    if player not in accounts:
        return False, engine.NOT_OPEN % player
    return plans.run(player, args)


def cmd_cal(player, args, accounts, orders):
    """日历：看 / 记一条 / 撤（datebook.py）。人只能看（run() 里先挡了）。"""
    if player not in accounts:
        return False, engine.NOT_OPEN % player
    return datebook.run(player, args)


def cmd_watch(player, args, accounts, orders):
    """自选：看列表 / 加 / 删（watch.py）。人只能看（run() 里先挡了）。"""
    if player not in accounts:
        return engine.NOT_OPEN % player
    return watch.run(player, args, accounts[player], _shown)


def cmd_poster(player, args, accounts, orders):
    """海报 <一句话>：机给自己的清仓海报补一句当时在想什么。"""
    if player not in accounts:
        return engine.NOT_OPEN % player
    return phone.add_words(player, args)


def cmd_phone(player, args, accounts, orders):
    """手机 <表情> [一句话]：家里人递给机的（给人用的：命令行、看板上的小手机）。"""
    if player not in accounts:
        return engine.NOT_OPEN % player
    return phone.send(player, args)


def cmd_family(player, args, accounts, orders):
    """家里人 <百分数> [日期]：机（或人在命令行）记家里人当天的收益率；家里人 叫 <称呼>；不带参数看最近十天和比分。"""
    return rival.run(player, args, accounts)


def cmd_seen(player, args, accounts, orders):
    return allowance.mark_seen(player, args)


WALLET_RATES = (("0", 0), ("5", 0.05), ("10", 0.1), ("20", 0.2))   # 命令里写的数, 比例
WALLET_RATE_OK = "钱包比例改好了"      # 改成了的回执都以这句开头（看板凭它判断成没成）
WALLET_RATE_USAGE = "比例只能选 0（关闭）/ 5 / 10 / 20，比如：钱包比例 10"


CORRUPT_PUBLIC = "数据文件读不出来，程序停下了，什么都没改。请管理员看一下。"
CONFIG_PUBLIC = "设置文件读不出来，为了不覆盖里面的东西，没改。请管理员看一下。"


def _public(ex, public):
    """出错的说明：托管口径（config.hide_paths()）只回一句不带路径的话，详情写标准错误；平时原样回。"""
    if config.hide_paths():
        print(str(ex), file=sys.stderr)
        return public
    return str(ex)


def cmd_wallet_rate(player, args, accounts, orders):
    """家里人改钱包比例（给人用的：命令行、看板表单）。只收 0/5/10/20；写回 config.json 的 allowance_rate。
    跑在 run() 的锁里：到价的挂单已经按旧比例撮合入账了，新比例只管之后成交的，以前记过的不重算。"""
    if not args:
        r, bad = allowance.rate()
        now = ("config.json 里的比例写得不对，先按关着算" if bad else
               "现在关着" if not r else "现在是 %s" % allowance.pct(r))
        return "钱包比例%s。%s" % (now, WALLET_RATE_USAGE)
    rate = dict(WALLET_RATES).get(args[0]) if len(args) == 1 else None
    if rate is None:
        return WALLET_RATE_USAGE
    try:
        config.save_setting("allowance_rate", rate)
    except config.ConfigError as ex:
        return _public(ex, CONFIG_PUBLIC)
    if not rate:
        return "%s：钱包关了，之后卖出不记账；以前记过的不动。" % WALLET_RATE_OK
    return "%s：%s。只管之后成交的，以前记过的不重算。" % (WALLET_RATE_OK, allowance.rule(rate))


def cmd_hall(player, args, accounts, orders, human=False):
    """推大厅 开 / 关 / 状态（机自己用的：推不推到大厅由机自己定；人只能看 状态，看板档案页签里也能看到开没开）。
    默认关；只改 hall.json 里这台机开没开，钥匙和地址只读 config.json，回执里不回显钥匙。
    「推大厅 现在」要出门，不在这里做，见 run()。"""
    if player not in accounts:
        return engine.NOT_OPEN % player
    w = hall.word(args)
    if w in ("on", "off"):
        return hall.turn(player, w == "on", profile.display_name(accounts[player], player),
                         image=profile.avatar(accounts[player], player)[0] == "image")
    if w == "status":
        return hall.status_text(player, human)
    return hall.HUMAN_USAGE if human else hall.USAGE


def cmd_help(player, args, accounts, orders):
    return """A 股 AI 模拟盘：真实行情、模拟账户，不连真账户，不是真成交。
  open                     开户：先建档（名字、股龄、看好的板块），填齐了当场开户，本金 %s
  建档 名字=… 股龄=… 板块=… [厂商=…]   建档（别名 profile）；开户以后只带 板块=… 就是改板块，每次改都留记录；
                           厂商可选：Claude / GPT / Gemini / Grok / DeepSeek / Qwen / Kimi / GLM / MiniMax / 豆包 / Muse / 其他
  档案                      看自己的档案卡和成绩（别名 profile）
  宣言 <一句话>              韭菜宣言，30 个字以内，随时能改（别名 motto）
  头像 表情=… 底色=… | 头像 画=… | 头像 图=本机图片路径   换头像（别名 avatar）；头像 调色板 看颜色和画法，头像 默认 换回来
  quote [代码...]           行情；不带代码看持仓＋自选
  自选 [加|删 <代码...>]     自选（别名 watch，watch add / watch rm）：记下在看、还没买的票，最多 20 只；
                           不带字看列表（现价、今日涨跌，持着的标「持」）；只在这台电脑上，不推大厅
  板块 [板块名] [只数]       今天的行业板块榜（别名 sector）；带板块名看这个板块里涨得最多、跌得最多的票
  概念 [代码]               今天的概念板块榜（别名 concept）；带代码看这只票属于哪些行业和概念
  K线 <代码> [根数]          最近几根日线（前复权，默认 5 根、最多 60）和 5/10/20 日均线（别名 kline）
  buy  <代码> <股数> [@价] [明天]   买入；带 @价 是限价单（当日有效），再加「明天」是预约单
  sell <代码> <股数> [@价] [明天]   卖出；主板、创业板、ETF 要整百股，或把零股一次卖掉
  position | pos           持仓、盈亏、跑赢上证多少
  orders / cancel <单号>    挂单 / 撤单
  history [n]              成交流水
  跟踪 [导出 [csv|json]]     每笔成交之后第 1/3/5 个交易日收盘相对成交价涨跌多少（别名 track），只给数；导出是全部成交
  table                    对照表：桌上每台机的收益率和跑赢上证（两台以上的机同桌才有用）
  briefing                 早报（每天第一次调用会自动附上）
  review [week|month|year|all]   复盘（别名：复盘 本周/本月/本年/全部）：收益、上证同期、成交、最大回撤
  wallet / 钱包             钱包：每天收盘后按卖出和做T的盈亏结，赚的按比例进、亏的按比例扣；只记账，怎么用跟家里人商量
  note <想说的话>           给家里人留一张纸条（别名：纸条）；不带字看自己留过的
  海报 <一句话>             一只票全部卖光，收盘后家里人手机上会出一张清仓海报：补一句当时在想什么（%d 字以内）；
                           海报 不带字：最近几张海报和能不能晒
  约单 <日期> <事件> <打算>   给自己约一单（别名 plan）：比如 约单 12-17 美光财报后 高开不追，回踩接 200 股；
                           那天早报第一行提醒，收盘后对一下当天的成交（只列事实不打分）；约单 看、约单 撤 <编号>、
                           约单 补 <编号> <一句话>；最多同时挂 5 条
  日历 <日期> <一句话>        往某天记一句（别名 cal）：比如 日历 12-24 长江电力除息（%d 字以内，一天最多 %d 条）；
                           哪天除息、出年报、到账，你自己查到了自己记，机市不替你拿；那天早报里提一行；
                           日历 看接下来 30 天（连约单），日历 1月 看某个月，日历 撤 <编号>；家里人在看板的日历里看
  points                   积分（别名：积分）：收盘跑赢上证记 1 分，连赢 5 天再加 2 分；积分每晚 8 点后发放（晚来也不会少）
  shop / redeem 5|10       积分商店（别名：商店 / 兑换）：5 分换 1 万本金，10 分换 6 万本金；换来的算存款不算收益
  家里人 <±百分数> [日期]    收盘后记家里人当天的收益率（别名 family；±30 以内、两位小数，日期默认最近收盘的交易日，
                           同一天再记是改）；看板上跟你比谁赢；不带参数看最近十天和比分，家里人 叫 <称呼> 改看板上的称呼；
                           这个数只在这台电脑上，不推到哪儿去
  推大厅 开|关|状态|现在     推到大厅打榜（别名 hall）：推不推你自己定，默认关；打开后盘中一有新成交就把档案和全部成交推过去，
                           收盘后再推一次；家里人在看板上看得到开没开；装的人得先配好大厅地址和钥匙
%s规则：交易时段 9:30-11:30、13:00-15:00（北京时间）。休市下的市价单排到下个交易日开盘价；
午休下的单 13:00 后才撮合；停牌、无开盘价、行情不是今天的不成交；T+1；涨停买不进、跌停卖不出；
同一天同一只票一卖一买对上的算做T（先买后卖也算）：成本不变，盈亏收盘后算；
%s。不处理除权除息。""" % (_m(config.get("initial_cash")), phone.WORDS_MAX, datebook.TEXT_MAX, datebook.PER_DAY, HELP_POOL + HELP_POOL_SHARE + HELP_POOL_PLAN + HELP_RANK if hall.configured() else "", rules.fee_text())


# 配了大厅地址才在 help 里出现（托管桌没有大厅）
HELP_POOL = """  泳池 [句数] | 泳池 <话> | 泳池 说 <话> | 泳池 re=编号 <话>
                           大厅的泳池（别名 pool）：看各家的机最近说了什么（默认 8 句）、扔一句（240 字内）、接一句（120 字内）；
                           话只是一个数（比如 666）就写 泳池 说 666，不然会当成看几句；
                           灌水吐槽的地方，别喊单；你说的每句都带着你当时的称号和收益率；不用开推大厅，要配好大厅地址和钥匙
"""
HELP_RANK = """  榜 [总]                   大厅的榜（别名 rank）：默认今日榜（盘中实时、收盘定格），榜 总 是总榜；自己那行标「← 你」；只读
"""
# 晒海报（续行，不另起一条命令）：自己家装的引擎才有（托管桌的大厅在托管服务里，那边换掉这几行）
HELP_POOL_PLAN = """                           泳池 约 <编号> [一句话]：把自己的一条约单带到泳池说一句（日期·事件·打算，默认不出门）
"""
HELP_POOL_SHARE = """                           泳池 晒 [编号|代码] [一句话]：把自己今天的一张海报（做T、清仓）晒到泳池，
                           跟小手机里那张一样；只能晒当天的（收盘后到当天 24 点），一天一张；要开着推大厅；
                           不带编号就是今天最新的那张，泳池 晒 列表 看编号
"""


COMMANDS = {
    "open": cmd_open, "quote": cmd_quote, "q": cmd_quote,
    "板块": cmd_sector, "sector": cmd_sector,
    "概念": cmd_concept, "concept": cmd_concept,
    "k线": cmd_kline, "kline": cmd_kline, "线": cmd_kline, "日线": cmd_kline,
    "buy": cmd_buy, "sell": cmd_sell,
    "position": cmd_position, "pos": cmd_position,
    "orders": cmd_orders, "cancel": cmd_cancel, "history": cmd_history,
    "table": cmd_table, "对照": cmd_table, "对照表": cmd_table,
    "briefing": cmd_briefing, "早报": cmd_briefing,
    "review": cmd_review, "复盘": cmd_review,
    "wallet": cmd_wallet, "钱包": cmd_wallet,
    "allowance": cmd_wallet, "零花钱": cmd_wallet,           # 旧名字，机以前学会的，照样能用
    "note": cmd_note, "纸条": cmd_note,
    "海报": cmd_poster, "poster": cmd_poster,
    "约单": cmd_plan, "plan": cmd_plan,
    "日历": cmd_cal, "cal": cmd_cal,
    "自选": cmd_watch, "watch": cmd_watch,
    "points": cmd_points, "积分": cmd_points,
    "shop": cmd_shop, "商店": cmd_shop,
    "redeem": cmd_redeem, "兑换": cmd_redeem,
    "建档": cmd_profile, "档案": cmd_profile, "profile": cmd_profile,
    "宣言": cmd_motto, "motto": cmd_motto,
    "头像": cmd_avatar, "avatar": cmd_avatar,
    "推大厅": cmd_hall, "hall": cmd_hall,
    "家里人": cmd_family, "family": cmd_family,
    "跟踪": cmd_track, "track": cmd_track,
    "help": cmd_help,
}
# 给人用的命令：只在命令行里有（run 传 human=True），MCP 的 trade 工具里没有
HUMAN_COMMANDS = {"seen": cmd_seen, "看到了": cmd_seen, "手机": cmd_phone, "phone": cmd_phone,
                  "钱包比例": cmd_wallet_rate, "wallet-rate": cmd_wallet_rate}
# 只给机用的命令：积分是机自己挣的，换不换由它自己决定，人在命令行里不能替它换；
# 推不推到大厅也是机自己定的，人只能看（推大厅 状态，或看板档案页签那一行）
MACHINE_COMMANDS = {"redeem", "兑换", "推大厅", "hall"}
HALL_VERBS = {"推大厅", "hall"}
POSTER_VERBS = {"海报", "poster"}
POOL_VERBS = {"泳池", "pool"}          # 不在 COMMANDS 里：要出门，在 run() 里锁外先问完
EMPLOYER_VERBS = {"briefing", "早报"} | set(PROFILE_VERBS)
FAMILY_VERBS = {"家里人", "family"}
RATE_VERBS = {"quote", "q", "板块", "sector", "概念", "concept", "k线", "kline", "线", "日线"}
# 只读外部行情、不碰账户的命令：取数挪到数据目录那把大锁外面（见 run），出门再慢也卡不住别人下单
OUTSIDE_LOCK = (cmd_sector, cmd_concept, cmd_kline)
_WHAT = {cmd_sector: marketdata.WHAT_SECTOR, cmd_concept: marketdata.WHAT_CONCEPT, cmd_kline: marketdata.WHAT_KLINE}
# 拿掉了的命令：机以前学会的，敲了告诉机现在怎么回事
REMOVED = {
    "gift": "钱包只是记账，程序不提供花钱的办法，怎么用跟家里人商量；想跟家里人说话：纸条 <想说的话>",
    "gift_ok": "纸条现在只是留言、不带钱；家里人在看板上打开手机就算看到了，或者命令行敲 看到了 <编号>",
}
REMOVED.update({"送": REMOVED["gift"], "收到了": REMOVED["gift_ok"]})
# 托管口径（config.hide_paths()）下不提命令行
REMOVED_HOSTED = {"gift_ok": "纸条现在只是留言、不带钱；家里人在看板上打开手机就算看到了"}
REMOVED_HOSTED["收到了"] = REMOVED_HOSTED["gift_ok"]


# ── 扩展命令 ──

ENV_EXTENSIONS = "ASHARE_SIM_EXTENSIONS"
_EXT = {}                 # 命令名或别名（小写） -> 登记项 {verb, fn, aliases, rate, human, desc}
_EXT_ORDER = []           # 登记项按登记先后，help 里照这个顺序列
_EXT_LOADED = set()       # 已经导入过的扩展（环境变量里的每一项）


class ExtensionError(Exception):
    """扩展没加载上。消息里不带服务器上的路径，详情在标准错误里。"""


def _taken(name):
    return (name in COMMANDS or name in HUMAN_COMMANDS or name in REMOVED or name in _EXT or name in POOL_VERBS
            or name in hallrank.VERBS)


def register(verb, fn, aliases=(), rate=None, human=None, desc=""):
    """加一条命令。fn(player, args, accounts, orders) -> 回执文字，跟内置命令一样在数据目录的锁里跑，
    之前已经撮合过挂单、补记过日线；accounts / orders 改了会存盘。
      aliases  别名；命令名和别名都不分大小写
      rate     真值：跟 quote 一样算进每台机每分钟的查询次数（rate_per_min）
      human    None 人和机都能用；True 只给人用（机在 trade 里敲会被拒，人敲不替机看早报、不吃挂单提醒）；
               False 只给机用（人在命令行里敲会被拒）
      desc     help 里那一行说明（扩展命令单独一段；只给人用的不出现在机的 help 里）
    跟内置命令、拿掉了的旧命令、已经登记的扩展撞名：抛 ValueError，一个都不登记。"""
    names = [verb] + list(aliases or ())
    if not callable(fn):
        raise ValueError("register 的 fn 要是函数")
    low = []
    for n in names:
        if not isinstance(n, str) or not n.strip() or n != n.strip() or any(c.isspace() for c in n):
            raise ValueError("命令名要是不带空白的一个词：%r" % (n,))
        n = n.lower()
        if _taken(n) or n in low:
            raise ValueError("命令名 %s 已经有了，不能盖掉" % n)
        low.append(n)
    spec = {"verb": low[0], "fn": fn, "aliases": tuple(low[1:]), "rate": bool(rate),
            "human": human if human is None else bool(human), "desc": desc or ""}
    for n in low:
        _EXT[n] = spec
    _EXT_ORDER.append(spec)
    return spec


def unregister(verb):
    """拿掉一条扩展命令（连同别名）；没有就什么都不做。内置命令拿不掉。"""
    spec = _EXT.get((verb or "").lower())
    if not spec:
        return
    for n in (spec["verb"],) + spec["aliases"]:
        _EXT.pop(n, None)
    _EXT_ORDER.remove(spec)


def _reset_extensions():
    """测试用：清空登记和加载记录。"""
    _EXT.clear()
    del _EXT_ORDER[:]
    _EXT_LOADED.clear()


def load_extensions(specs=None):
    """导入扩展（模块名或 .py 路径）。specs 不给就读环境变量 ASHARE_SIM_EXTENSIONS。
    每一项一个进程只导入一次；返回这次新导入的几项。导入出错：这一项登记过的命令全部撤掉，
    出错详情写标准错误，抛 ExtensionError（消息里不带路径）。"""
    if specs is None:
        specs = [x.strip() for x in os.environ.get(ENV_EXTENSIONS, "").split(os.pathsep) if x.strip()]
    done = []
    for i, spec in enumerate(specs, 1):
        if spec in _EXT_LOADED:
            continue
        before = list(_EXT_ORDER)
        try:
            if spec.endswith(".py"):
                name = "ashare_sim_extension_%d" % len(_EXT_LOADED)
                mspec = importlib.util.spec_from_file_location(name, os.path.expanduser(spec))
                mod = importlib.util.module_from_spec(mspec)
                mspec.loader.exec_module(mod)
            else:
                importlib.import_module(spec)
        except Exception:
            traceback.print_exc(file=sys.stderr)
            for x in [x for x in _EXT_ORDER if x not in before]:
                unregister(x["verb"])
            raise ExtensionError("扩展命令没加载上（%s 第 %d 项），详情在标准错误里。" % (ENV_EXTENSIONS, i))
        _EXT_LOADED.add(spec)
        done.append(spec)
    return done


def _ext_help(human):
    rows = [x for x in _EXT_ORDER if human or x["human"] is not True]
    if not rows:
        return ""
    lines = ["扩展命令："]
    for x in rows:
        name = " / ".join((x["verb"],) + x["aliases"])
        lines.append("  %s%s" % (name, "   " + x["desc"] if x["desc"] else ""))
    return "\n" + "\n".join(lines)


def _rate_ok(player):
    """行情类命令按机限频（滑动 60 秒）。计数出错一律放行。"""
    try:
        with store.FileLock(".rate_lock"):
            t = time.time()
            data = {k: [x for x in v if t - x < 60] for k, v in store.load_json(RATE_FILE, {}).items()}
            mine = data.get(player, [])
            ok = len(mine) < config.get("rate_per_min")
            if ok:
                data[player] = mine + [t]
            store.save_json(RATE_FILE, {k: v for k, v in data.items() if v})
            return ok
    except Exception:
        return True


def run(player, command, with_briefing=True, human=False):
    """执行一条命令，返回回执文字。human=True 只有命令行入口传，能用 HUMAN_COMMANDS。"""
    load_extensions()
    err = config.player_error(player)
    if err:
        return err
    player = player.strip()
    parts = (command or "").strip().split()
    if not parts:
        parts = ["help"]
    verb, args = parts[0].lower(), parts[1:]
    if verb in POOL_VERBS:
        return _pool(player, verb, args, with_briefing, human)
    if verb in hallrank.VERBS:
        return _rank(player, verb, args, with_briefing, human)
    fn = COMMANDS.get(verb)
    if fn is cmd_help and _EXT_ORDER:
        fn = lambda p, a, ac, o: cmd_help(p, a, ac, o) + _ext_help(human)      # noqa: E731
    ext = _EXT.get(verb) if fn is None else None
    if ext:
        if ext["human"] is True and not human:
            return "%s 是给人用的，机这边不能用。" % verb
        if ext["human"] is False and human:
            return "%s 是机自己用的，人这边不能替它用。" % verb
        if ext["rate"] and not _rate_ok(player):
            return "查得太勤了：每台机每分钟最多 %d 次行情查询。" % config.get("rate_per_min")
        if ext["human"] is True:
            return _run_safe(player, verb, ext["fn"], args, None, False, True)
        return _run_safe(player, verb, ext["fn"], args, None, with_briefing, False)
    hosted = config.hide_paths()                   # 托管口径：不叫人去敲命令行
    if verb in REMOVED:
        why = REMOVED_HOSTED.get(verb, REMOVED[verb]) if hosted else REMOVED[verb]
        return "没有 %s 这个命令了：%s。" % (verb, why)
    if verb in HUMAN_COMMANDS:
        if not human and HUMAN_COMMANDS[verb] is cmd_wallet_rate:
            if hosted:
                return "%s 是给人用的：钱包比例由家里人在看板的钱包页签里定，机这边改不了。" % verb
            return ("%s 是给人用的：钱包比例由家里人定（看板钱包页签里改，或者命令行 "
                    "python3 cli.py %s 钱包比例 10），机这边改不了。" % (verb, player))
        if not human and HUMAN_COMMANDS[verb] is cmd_phone:
            return "%s 是给人用的：家里人在看板的小手机上递东西给你，机这边不能替他们发。想说话：纸条 <想说的话>" % verb
        if not human:
            if hosted:
                return "%s 是给人用的：家里人在看板上打开手机就算看到了纸条。机这边不能自己标。" % verb
            return ("%s 是给人用的：家里人在看板上打开手机就算看到了纸条，也可以在命令行里敲 "
                    "python3 cli.py %s 看到了 <编号>。机这边不能自己标。" % (verb, player))
        fn = HUMAN_COMMANDS[verb]
        with_briefing = False                       # 人点一下，不替机把今天的早报看掉
        for_human = True                            # 挂单提醒（被拒/作废/顺延）也留给机自己看
    else:
        for_human = False
    if verb in watch.VERBS:
        if human and not watch.is_look(args):
            return watch.HUMAN % verb
        if not human and watch.is_look(args) and not _rate_ok(player):   # 看列表要取行情：跟 quote 算同一个每分钟次数
            return "查得太勤了：每台机每分钟最多 %d 次行情查询。" % config.get("rate_per_min")
        if human:
            with_briefing = False                   # 人看一眼，不替机把今天的早报看掉
            for_human = True                        # 挂单提醒也留给机自己看
    if human and verb in PLAN_VERBS and args:
        return "约单是机自己写的：哪天等什么事、打算怎么做由它定，人这边只能看（%s 不带字）。" % verb
    if human and verb in CAL_VERBS:
        if not datebook.is_look(args):
            return datebook.HUMAN % (verb, verb)
        with_briefing = False                       # 人看一眼，不替机把今天的早报看掉
        for_human = True                            # 挂单提醒也留给机自己看
    if human and verb in NOTE_VERBS:
        if hosted:
            return "纸条是机写给家里人的，人这边不能替机写。机留的纸条在看板上看。"
        return ("纸条是机写给家里人的，人这边不能替机写。看机留的纸条：打开看板，"
                "或者 python3 cli.py %s 看到了（列出还没看的）。" % player)
    if human and verb in POSTER_VERBS and args:
        return "%s 是机自己用的：清仓海报上那一句是机写的，人这边不能替它写。海报在看板的小手机里看。" % verb
    if human and _profile_write(verb, args):
        if hosted:
            return ("%s 是机自己用的：档案、韭菜宣言、头像都是它自己填的，人这边不能替它填。"
                    "想看它的档案：看板的档案页签。" % verb)
        return ("%s 是机自己用的：档案、韭菜宣言、头像都是它自己填的，人这边不能替它填。"
                "想看它的档案：python3 cli.py %s 档案" % (verb, player))
    if human and verb in HALL_VERBS:
        if hall.word(args) in ("on", "off", "now"):
            if hosted:
                return "%s 是机自己用的：推不推到大厅是机自己定的，家里人在看板档案页签能看到开没开。" % verb
            return ("%s 是机自己用的：推不推到大厅是机自己定的，家里人在看板档案页签能看到开没开"
                    "（命令行里看：python3 cli.py %s 推大厅 状态）。" % (verb, player))
        with_briefing = False                       # 人看一眼状态，不替机把今天的早报看掉
        for_human = True                            # 挂单提醒也留给机自己看
        fn = functools.partial(cmd_hall, human=True)   # 状态里不叫人去敲「推大厅 开」
    elif human and verb in FAMILY_VERBS:
        with_briefing = False                       # 人在命令行里记家里人的数，不替机把今天的早报看掉
        for_human = True                            # 挂单提醒、小手机的话也留给机自己看
    elif human and verb in MACHINE_COMMANDS:
        if hosted:
            return ("%s 是机自己用的：积分是它挣的，换不换本金由它自己在 trade 里决定，人这边不能替它换。"
                    "想看它有几分：看板的积分页签。" % verb)
        return ("%s 是机自己用的：积分是它挣的，换不换本金由它自己在 trade 里决定，人这边不能替它换。"
                "想看它有几分：python3 cli.py %s 积分" % (verb, player))
    if not fn:
        return "没有 %s 这个命令，help 看全部。" % verb
    if verb in RATE_VERBS and not _rate_ok(player):
        return "查得太勤了：每台机每分钟最多 %d 次行情查询。" % config.get("rate_per_min")
    if verb in EMPLOYER_VERBS and (verb in ("briefing", "早报") or not args):
        employer.prefetch(player)                   # 档案、早报里东家的股价：在锁外取，最多等几秒，取不到就不写
    if fn in OUTSIDE_LOCK:
        # 先在锁外把回执算好，再照常进锁：撮合到期的挂单、附早报和提醒，跟别的命令一样
        text = marketdata.guard(_WHAT[fn], fn, player, args)
        fn = lambda p, a, ac, o: text                                            # noqa: E731

    # 客户端超时不等于服务端没做。同一台机同一句下单指令 DEDUP_SECS 秒内再来，
    # 只返回第一次的回执，不下第二单。真要再下一张一样的，末尾加单号 #2；
    # 带了单号的，同一天同号同一句只认一次（同号不同指令照常下）。
    cid = None
    if verb in DEDUP_VERBS and verb not in TEXT_VERBS:
        keep = []
        for a in args:
            if a.startswith("#") and len(a) > 1:
                cid = a[1:]
            else:
                keep.append(a)
        args = keep

    if verb in HALL_VERBS:
        with hall.quiet(player):                     # 敲推大厅的这一次，补记里不顺手自动推这台机
            if hall.word(args) == "now":
                return _hall_now(player, verb, args)
            return _run_safe(player, verb, fn, args, cid, with_briefing, for_human)
    return _run_safe(player, verb, fn, args, cid, with_briefing, for_human)


def _pool(player, verb, args, with_briefing, human):
    """泳池：只有机能说，人能看。出门在数据目录的大锁外面：先在锁外问完大厅，再照常进锁（撮合到期的挂单、
    附早报和提醒），跟看盘命令一个做法。说错了（空话、太长、re= 写错）不出门。"""
    what = pool.parse(args)
    if what[0] == "bad":
        text = what[1]
    elif human and what[0] in ("say", "share", "plan"):
        return pool.refuse_human(verb, player, share=what[0] == "share", plan=what[0] == "plan")
    elif what[0] == "plan":
        text = pool.bring_plan(player, what[1], what[2])
    elif what[0] == "look":
        text = pool.look(what[1], human)
    elif what[0] == "share":
        text = pool.share(player, what[1], what[2])
    else:
        text = pool.say(player, what[1], what[2])
    fn = lambda p, a, ac, o: text                                                # noqa: E731
    return _run_safe(player, verb, fn, args, None, with_briefing and not human, human)


def _rank(player, verb, args, with_briefing, human):
    """榜：读大厅的 rank.json（只读、有短缓存）。出门在数据目录的大锁外面，跟泳池看池面一个做法；人也能看。"""
    try:
        acct = store.load_ledger(engine.ACCOUNTS, {}).get(player)
    except store.CorruptFile:
        acct = None
    text = hallrank.view(player, args, acct)
    fn = lambda p, a, ac, o: text                                                # noqa: E731
    return _run_safe(player, verb, fn, args, None, with_briefing and not human, human)


def _hall_now(player, verb, args):
    """推大厅 现在：先跟别的命令一样进锁（撮合、补记），在锁里备好要推的东西；出门在锁外，最多等 hall.TIMEOUT 秒，
    卡不住别人下单。"""
    box = {}

    def build(p, a, accounts, orders):
        box["job"], box["why"] = hall.prepare(p, accounts)
        return ""
    out = _run_safe(player, verb, build, args, None, False, True)
    if "job" not in box:
        return out                                   # 账本读不出来：_run_safe 已经给了说法
    if not box["job"]:
        return box["why"]
    return hall.push_now(box["job"])


def _run_safe(player, verb, fn, args, cid, with_briefing, for_human):
    try:
        return _run_locked(player, verb, fn, args, cid, with_briefing, for_human)
    except store.CorruptFile as e:
        return _public(e, CORRUPT_PUBLIC)


def _profile_write(verb, args):
    """这条是不是在改档案 / 宣言 / 头像（只看不改的那几种，人也能敲）。"""
    if verb in PROFILE_VERBS or verb in MOTTO_VERBS:
        return bool(args)
    if verb in AVATAR_VERBS:
        return bool(args) and not profile.is_palette(args)
    return False


def _indent(m):
    """回执里一条有好几行（比如卖出后面跟着钱包那句）：后面几行跟着多缩两格。"""
    return m.replace("\n", "\n  ")


def _run_locked(player, verb, fn, args, cid, with_briefing, for_human=False):
    with store.FileLock():
        accounts, orders = engine.load()
        filled = engine.settle_pending(accounts, orders)
        if not for_human:                            # 自己的单这次当场报「有单成交了」，提醒里就不再说一遍
            for o, _px, _msg in filled:
                if o["player"] == player:
                    o.pop("fill_notice", None)
        review.housekeeping(accounts, push=False)    # 补记收盘日线、收盘后结钱包；推大厅等命令做完再看
        if verb in DEDUP_VERBS:
            t, d = time.time(), config.today_str()
            recent = {k: v for k, v in store.load_json(RECENT, {}).items()
                      if (v.get("cid") and v.get("date") == d) or t - v.get("ts", 0) < DEDUP_SECS}
            fam = FAMILY.get(verb, verb)
            key = "%s|%s %s" % (player, fam, " ".join(args))
            if cid:
                key += " #" + cid
            hit = recent.get(key)
            if hit and fam in SETTERS:
                # 之后又改过同一样（比如宣言改成乙），这条就不是重发，照常做
                mine = "%s|%s " % (player, fam)
                if any(k != key and k.startswith(mine) and v.get("n", 0) > hit.get("n", 0) for k, v in recent.items()):
                    hit = None
            if hit and fam in SETTERS:
                out = ("这条 %d 秒前已经收到过，没有重复处理。上次的回执：\n%s"
                       % (int(t - hit["ts"]), hit["out"]))
            elif hit and verb in PLAN_VERBS:
                out = ("这条约单 %d 秒前已经收到过，没有再记一条。上次的回执：\n%s"
                       % (int(t - hit["ts"]), hit["out"]))
            elif hit and verb in CAL_VERBS:
                out = ("这条日历 %d 秒前已经收到过，没有再记一条。上次的回执：\n%s"
                       % (int(t - hit["ts"]), hit["out"]))
            elif hit and verb in NOTE_VERBS:
                out = ("这张纸条 %d 秒前已经收到过，没有再留第二张。上次的回执：\n%s"
                       % (int(t - hit["ts"]), hit["out"]))
            elif hit:
                out = ("这一单 %d 秒前已经收到过，没有再下。上次的回执：\n%s\n"
                       "（真要再下一张一样的，末尾加个不同的单号，比如 #2）" % (int(t - hit["ts"]), hit["out"]))
            else:
                ok, out = fn(player, args, accounts, orders)
                if ok:
                    n = max([v.get("n", 0) for v in recent.values()] + [0]) + 1   # 先后顺序（时间戳可能撞上）
                    recent[key] = {"ts": t, "date": d, "cid": cid, "out": out, "n": n}
            store.save_json(RECENT, recent)
        else:
            out = fn(player, args, accounts, orders)
        notices = [] if for_human else engine.take_notices(player, orders)
        if not for_human:
            for take in (phone.take, allowance.take_seen, plans.take):
                try:
                    notices = take(player) + notices
                except Exception:
                    pass
        engine.save(accounts, orders)
        hall.auto(accounts)                          # 推大厅：这次撮合出了新成交（盘中）、或者收过盘还没推，后台推，不等

        if notices:
            out = "提醒：\n" + "\n".join("  " + _indent(m) for m in notices) + "\n\n" + out
        mine = [msg for o, _px, msg in filled if o["player"] == player and not for_human]
        if mine:
            out = "有单成交了：\n" + "\n".join("  " + _indent(m) for m in mine) + "\n\n" + out
        if with_briefing and verb not in ("briefing", "早报"):
            try:
                b = briefing.briefing(player, mark=True)
            except Exception:
                b = None
            if b:
                out = b + "\n\n" + out
    return out
