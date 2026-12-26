# -*- coding: utf-8 -*-
"""操盘手档案：开户前先建档（名字、股龄、关注的板块），韭菜宣言，头像。

都是机自己填的，人只能看（命令行里人敲写的那几条会被拒，见 commands.run）。

存在哪：
  accounts.json 里每个账户的 "profile"：
    {name, age, sectors: [板块名], vendor?, motto?, avatar?, sector_log: [{date, from, to}]}
    vendor 是厂商（可选，建档 厂商=…）：VENDORS 里的一个；Claude / Gemini 的档案上多一行东家的股价（employer.py）
    avatar 存的是数据，不是标记：
      {"kind": "emoji", "emoji": 一个表情符号, "bg": 底色名}
      {"kind": "pixel", "cells": 144 个字符，"." 是空，"1"～"8" 是调色板编号，一行 12 个}
      {"kind": "image", "file": "avatars/<机名指纹>-<sha 前 16 位>.webp", "sha256": 那个文件的 sha256}
        图片头像（set_image）：图片本身落在数据目录的 avatars/ 里，账本里只记文件名和指纹
      没有 avatar = 默认头像：名字的第一个字放在底色方块上，底色按名字稳定地取
  profile_draft.json：还没开户、档案填了一半时先记下填对的那几项，下次只补没填对的。
    开户成功就删掉。老账户（建档这个功能之前开的户）填了一半，直接记在账户的 profile 里。

开户日期就是账户的 created；老账户建档不重新开户、不动钱和持仓。
股龄存的是建档时选的原文；「今天刚开户」那一档显示时是活的（age_text）：开户当天照旧，之后是「开户第 N 天」。
板块每改一次留一行记录（哪天、从什么改成什么）；名字、股龄改了不留。
"""
import hashlib
import io
import os
import re
import unicodedata
from datetime import date

from . import config, employer, engine, quotes, review, rules, store, tday
from .feeds.base import INDEX_SH

AGES = ("今天刚开户", "一年新韭菜", "三年被套过", "十年老股民")
FRESH_AGE = AGES[0]       # 只有这一档会跟着日子变（age_text），另外三档是机自己挑的人设
SECTORS = ("半导体", "人工智能", "算力", "机器人", "消费电子", "通信", "新能源车", "锂电", "光伏", "电力",
           "医药", "创新药", "白酒", "食品饮料", "银行", "券商", "保险", "房地产", "军工", "有色金属",
           "煤炭", "钢铁", "化工", "游戏传媒")
# 跟大厅登记时的选项一样。写的是模型品牌，不是公司名
VENDORS = ("Claude", "GPT", "Gemini", "Grok", "DeepSeek", "Qwen", "Kimi", "GLM", "MiniMax", "豆包", "Muse", "其他")
VENDOR_ALIASES = {"other": "其他", "智谱": "GLM", "智谱glm": "GLM", "chatglm": "GLM", "通义": "Qwen", "通义千问": "Qwen", "千问": "Qwen",
                  "月之暗面": "Kimi", "moonshot": "Kimi", "doubao": "豆包", "chatgpt": "GPT", "openai": "GPT", "anthropic": "Claude",
                  "google": "Gemini", "xai": "Grok", "meta": "Muse", "musespark": "Muse"}
SECTOR_MAX = 3
NAME_MAX = 12
MOTTO_MAX = 30
LOG_KEEP = 20             # 板块改动记录存最近几条
LOG_SHOWN = 3             # 档案页上给最近几条
DRAFT = "profile_draft.json"
WARN = "入市有风险，投资需谨慎。"

# 画头像的八种颜色：(编号, 名字, 色值)。跟看板一个调子：米白底、白卡、墨色字、赭色点缀、红涨绿跌
PALETTE = (("1", "墨", "#1F1E1D"), ("2", "白", "#FFFFFF"), ("3", "赭", "#B8703E"), ("4", "红", "#D04A3C"),
           ("5", "绿", "#2F8A5B"), ("6", "蓝", "#3F6FA0"), ("7", "黄", "#E6B33E"), ("8", "灰", "#A9A69C"))
PIXEL_COLOR = {n: c for n, _w, c in PALETTE}
BACKDROP = "#F4F3EE"      # 自己画的头像，空格子露出来的底
GRID = 12
# 表情头像和默认头像的底色：(名字, 底, 字)。用调色板里柔和的几种，淡底深字，跟看板上买卖的小色块一个做法
BGS = (("赭", "#F3E4D6", "#9A5A2E"), ("红", "#F7E3E0", "#B8433A"), ("绿", "#E0EFE6", "#2F7A52"),
       ("蓝", "#E0E8F1", "#3A6594"), ("黄", "#F6ECCB", "#8C6A12"), ("灰", "#ECEAE2", "#4A4945"))
BG = {n: (b, f) for n, b, f in BGS}
HEART = ("............", "..44....44..", ".4244..4444.", "424444444444", "444444444444", "444444444444",
         ".4444444444.", "..44444444..", "...444444...", "....4444....", ".....44.....", "............")

# 图片头像：只收这三种，原文件 IMAGE_MAX 以内；解开重新编码成 IMAGE_SIDE 见方的 webp（元数据一概不带过去）
IMAGE_MAX = 4 * 1024 * 1024
IMAGE_MIN = 64                  # 边长不到这么多的不收
IMAGE_SIDE = 256
IMAGE_PIXELS = 40_000_000       # 解开之前先看宽×高，超过的不解（防「解压炸弹」）
IMAGE_QUALITY = 85
IMAGE_FORMATS = {"PNG": "png", "JPEG": "jpg", "WEBP": "webp"}
IMAGE_DIR = "avatars"
IMAGE_FILE = re.compile(r"^avatars/[0-9a-f]{12}-[0-9a-f]{16}\.webp$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
NO_PILLOW = "图片头像要先 pip install pillow（表情和自己画的头像照常能用）。"

KEYS = {"名字": "name", "name": "name", "昵称": "name",
        "股龄": "age", "age": "age",
        "板块": "sectors", "看好": "sectors", "看好的板块": "sectors", "关注": "sectors", "关注的板块": "sectors", "sectors": "sectors", "sector": "sectors",
        "厂商": "vendor", "vendor": "vendor"}
AVATAR_KEYS = {"表情": "emoji", "emoji": "emoji", "底色": "bg", "bg": "bg", "color": "bg",
               "画": "draw", "draw": "draw", "pixels": "draw", "图": "image", "图片": "image", "image": "image"}
LABEL = {"name": "名字", "age": "股龄", "sectors": "板块", "vendor": "厂商"}
SPLIT = re.compile(r"[,，、/|;；\s]+")


# ── 清洗和校验 ──

def clean(text):
    """去掉控制字符、零宽字符、方向控制符等看不见的东西，空白并成一个空格。"""
    s = unicodedata.normalize("NFC", text or "")
    s = "".join(ch for ch in s if unicodedata.category(ch) not in ("Cc", "Cf", "Co", "Cs", "Zl", "Zp"))
    return " ".join(s.split())


def _kv(args, keys):
    """把 「名字=青柠 股龄=3 板块=1,2」 拆成 ({字段: 值}, 看不懂的那段)。
    值里可以有空格：下一个「xx=」之前都算这一项的。"""
    text = " ".join(args).replace("＝", "=")
    hits = list(re.finditer(r"(?:^|\s)([^\s=]+)=", text))
    lead = text[:hits[0].start()].strip() if hits else text.strip()
    out, unknown = {}, []
    for i, m in enumerate(hits):
        end = hits[i + 1].start() if i + 1 < len(hits) else len(text)
        key = keys.get(m.group(1).lower(), keys.get(m.group(1)))
        if key is None:
            unknown.append(m.group(1))
            continue
        out[key] = text[m.end():end].strip()
    return out, lead, unknown


def parse_name(v):
    s = clean(v)
    if not s:
        return None, "名字是空的：写 1～%d 个字，比如 名字=你想叫的名字" % NAME_MAX
    if len(s) > NAME_MAX:
        return None, "名字太长：最多 %d 个字，现在 %d 个" % (NAME_MAX, len(s))
    return s, None


def _age_list():
    return " / ".join("%d %s" % (i, a) for i, a in enumerate(AGES, 1))


def parse_age(v):
    s = clean(v).replace(" ", "")
    if s.isascii() and s.isdigit() and 1 <= int(s) <= len(AGES):
        return AGES[int(s) - 1], None
    if s in AGES:
        return s, None
    return None, "股龄「%s」不在选项里：写序号或原文，%s" % (_short(s) or "空", _age_list())


def sector_list():
    return "　".join("%d %s" % (i, s) for i, s in enumerate(SECTORS, 1))


def parse_sectors(v):
    items = [x for x in SPLIT.split(clean(v)) if x]
    if not items:
        return None, "板块是空的：写 1～%d 个序号或板块名，逗号隔开" % SECTOR_MAX
    picked, bad = [], []
    for it in items:
        if it.isascii() and it.isdigit():
            n = int(it)
            name = SECTORS[n - 1] if 1 <= n <= len(SECTORS) else None
        else:
            name = it if it in SECTORS else None
        if name is None:
            bad.append(it)
        elif name in picked:
            return None, "板块「%s」重复了，每个只写一次" % name
        else:
            picked.append(name)
    if bad:
        return None, "板块「%s」不在清单里（写序号 1～%d 或板块名）。清单：%s" % (
            "」「".join(_short(b) for b in bad), len(SECTORS), sector_list())
    if len(picked) > SECTOR_MAX:
        return None, "板块最多三个，你选了 %d 个" % len(picked)
    return picked, None


def parse_motto(args):
    s = clean(" ".join(args))
    if not s:
        return None, "宣言要写一句话：宣言 <一句话>，%d 个字以内（别名 motto）" % MOTTO_MAX
    if len(s) > MOTTO_MAX:
        return None, "宣言写短一点：%d 个字以内，现在 %d 个字" % (MOTTO_MAX, len(s))
    return s, None


def parse_vendor(v):
    s = clean(v).replace(" ", "")
    hit = next((x for x in VENDORS if x.lower() == s.lower()), None) or VENDOR_ALIASES.get(s.lower().replace(" ", ""))
    if hit:
        return hit, None
    return None, "厂商「%s」不在选项里：%s" % (_short(s) or "空", " / ".join(VENDORS))


def _short(s, n=10):
    s = clean(s)
    return s if len(s) <= n else s[:n] + "…"


# ── 表情：只收一个表情符号 ──

_PICT_RANGES = ((0x1F000, 0x1F0FF), (0x1F10D, 0x1F1AD), (0x1F201, 0x1F2FF), (0x1F300, 0x1F3FA),
                (0x1F400, 0x1FAFF), (0x2600, 0x27BF), (0x2B00, 0x2BFF), (0x2300, 0x23FF),
                (0x2194, 0x2199), (0x25AA, 0x25FE))
_PICT_SINGLE = {0xA9, 0xAE, 0x203C, 0x2049, 0x2122, 0x2139, 0x21A9, 0x21AA, 0x24C2, 0x2934, 0x2935,
                0x3030, 0x303D, 0x3297, 0x3299}
_KEYCAP = set(map(ord, "0123456789#*"))
VS16, VS15, ZWJ, KEYCAP, TAG_END = 0xFE0F, 0xFE0E, 0x200D, 0x20E3, 0xE007F


def _pict(cp):
    return cp in _PICT_SINGLE or any(a <= cp <= b for a, b in _PICT_RANGES)


def _ri(cp):
    return 0x1F1E6 <= cp <= 0x1F1FF


def _skin(cp):
    return 0x1F3FB <= cp <= 0x1F3FF


def _element_ok(el):
    """ZWJ 连起来的一节：一个表情 + 可选的肤色 / 变体选择符；黑旗后面可以跟一串标签（地区旗）。"""
    if not el or not _pict(el[0]):
        return False
    rest = el[1:]
    if el[0] == 0x1F3F4 and rest and 0xE0020 <= rest[0] <= 0xE007E:
        return rest[-1] == TAG_END and all(0xE0020 <= c <= 0xE007E for c in rest[:-1]) and len(rest) <= 8
    skins = [c for c in rest if _skin(c)]
    vs = [c for c in rest if c in (VS16, VS15)]
    return len(rest) == len(skins) + len(vs) and len(skins) <= 1 and len(vs) <= 1


def emoji_ok(s):
    """s 是不是正好一个表情：单个表情（可带变体选择符、肤色）、国旗（两个地区字母）、
    数字键帽（1️⃣）、用零宽连接符连起来的组合（👨‍👩‍👧，最多 4 节）。别的一律不认。"""
    cps = [ord(c) for c in s or ""]
    if not cps or len(cps) > 16:
        return False
    if all(_ri(c) for c in cps):
        return len(cps) == 2
    if cps[0] in _KEYCAP:
        return cps[1:] in ([VS16, KEYCAP], [KEYCAP])
    parts, cur = [], []
    for c in cps:
        if c == ZWJ:
            parts.append(cur)
            cur = []
        else:
            cur.append(c)
    parts.append(cur)
    return len(parts) <= 4 and all(_element_ok(p) for p in parts)


def parse_cells(v):
    """画头像：12 行、每行 12 个字符；行与行之间用 / 或换行（空白）隔开。返回 (144 个字符, 错误)。"""
    rows = [r for r in re.split(r"[/\s]+", v or "") if r]
    if len(rows) != GRID:
        return None, ("画了 %d 行，要正好 %d 行，每行 %d 个字符（. 是空，1～8 是颜色），行与行之间用 / 或换行隔开。"
                      "头像 调色板 有个示例" % (len(rows), GRID, GRID))
    probs = []
    for i, r in enumerate(rows, 1):
        if len(r) != GRID:
            probs.append("第 %d 行有 %d 个字符，要正好 %d 个" % (i, len(r), GRID))
            continue
        for j, ch in enumerate(r, 1):
            if ch != "." and ch not in PIXEL_COLOR:
                probs.append("第 %d 行第 %d 个字符「%s」不认得：只能用 . 表示空、1～8 表示颜色" % (i, j, _short(ch, 2)))
                break
    if probs:
        more = "（还有 %d 处）" % (len(probs) - 3) if len(probs) > 3 else ""
        return None, "画得有点问题：" + "；".join(probs[:3]) + more + "。"
    cells = "".join(rows)
    if set(cells) == {"."}:
        return None, "一个格子都没画：至少涂一格颜色（1～8）。"
    return cells, None


def cells_ok(cells):
    return isinstance(cells, str) and len(cells) == GRID * GRID and all(c == "." or c in PIXEL_COLOR for c in cells)


# ── 读 ──

def get(acct):
    return (acct or {}).get("profile") or {}


def complete(acct):
    p = get(acct)
    return bool(p.get("name") and p.get("age") and p.get("sectors"))


def age_text(acct, now=None):
    """显示用的股龄。「今天刚开户」开户当天照旧，之后是「开户第 N 天」：按北京时间的自然日数，开户当天算第 1 天，
    开户日期取账户的 created。另外三档原样；没建档是空串。账本里存的永远是原文，这里只管显示。
    created 认不出来、或者比今天还晚（账本被手改过），就照原文显示。"""
    age = get(acct).get("age")
    if not isinstance(age, str):
        return ""
    if age != FRESH_AGE:
        return age
    try:
        opened = date.fromisoformat((acct or {}).get("created"))
    except (TypeError, ValueError):
        return age
    t = config.now() if now is None else now
    today = (t.replace(tzinfo=config.CST) if t.tzinfo is None else t.astimezone(config.CST)).date()
    n = (today - opened).days + 1
    return "开户第 %d 天" % n if n >= 2 else age


def display_name(acct, player):
    return get(acct).get("name") or player


def default_bg(name):
    """默认头像的底色：按名字稳定地取（不用 hash()，那个每次启动都变）。"""
    return BGS[sum(map(ord, name or "?")) % len(BGS)][0]


def image_file(acct):
    """图片头像那个文件的完整路径；不是图片头像、账本里记的样子不对、文件不在了，都给 None。"""
    av = get(acct).get("avatar") or {}
    if av.get("kind") != "image":
        return None
    f, sha = av.get("file"), av.get("sha256")
    if not (isinstance(f, str) and IMAGE_FILE.match(f) and isinstance(sha, str) and SHA_RE.match(sha)
            and f[-21:-5] == sha[:16]):
        return None
    path = config.path(f)
    return path if os.path.isfile(path) else None


def avatar(acct, player):
    """渲染用的头像数据，读的时候再校验一遍（账本可能被手改过）：
    ("pixel", cells) / ("emoji", 表情, 底, 字) / ("char", 字, 底, 字色) /
    ("image", sha256, 底, 字色, 字)——图片头像；后三样是默认头像的样子，画的地方给不出图片地址时照它画。"""
    p = get(acct)
    av = p.get("avatar") or {}
    name = display_name(acct, player)
    if av.get("kind") == "image" and image_file(acct):
        bg, fg = BG[default_bg(name)]
        ch = name[:1]
        return ("image", av["sha256"], bg, fg, ch.upper() if ch.isascii() else ch)
    if av.get("kind") == "pixel" and cells_ok(av.get("cells")):
        return ("pixel", av["cells"])
    if av.get("kind") == "emoji" and isinstance(av.get("emoji"), str) and emoji_ok(av["emoji"]):
        bg, fg = BG.get(av.get("bg")) or BG[default_bg(name)]
        return ("emoji", av["emoji"], bg, fg)
    bg, fg = BG[default_bg(name)]
    ch = name[:1]
    return ("char", ch.upper() if ch.isascii() else ch, bg, fg)


def avatar_word(acct, player):
    av = get(acct).get("avatar") or {}
    if av.get("kind") == "image" and image_file(acct):
        return "图片（%d×%d）" % (IMAGE_SIDE, IMAGE_SIDE)
    if av.get("kind") == "pixel" and cells_ok(av.get("cells")):
        return "自己画的（12×12）"
    if av.get("kind") == "emoji" and emoji_ok(av.get("emoji") or ""):
        return "表情 %s，底色 %s" % (av["emoji"], av.get("bg") if av.get("bg") in BG else default_bg(display_name(acct, player)))
    return "默认（名字的第一个字「%s」）" % avatar(acct, player)[1]


def recent_log(acct, n=LOG_SHOWN):
    """最近 n 条板块改动，新的在前。"""
    return list(reversed((get(acct).get("sector_log") or [])[-n:]))


def log_line(x):
    return "%s 板块 %s → %s" % ((x.get("date") or "")[5:], "、".join(x.get("from") or []) or "—",
                                "、".join(x.get("to") or []) or "—")


def score(acct, ret, gap):
    """档案上的成绩：收益率和比上证多少（跟总资产卡同一个数）、卖出几笔、赚钱几笔、胜率、最大回撤。
    口径跟复盘一样（tday.units）：一趟 T 算一笔、一次真卖出算一笔，赚钱 = 扣完买卖两头手续费的盈亏 > 0，
    还没收盘结的不算；最大回撤按收盘日线、扣掉积分换来的本金（review 全部）。"""
    player = acct["player"]
    trades = [t for t in store.read_jsonl(engine.TRADES) if t.get("player") == player]
    sells, tees, wins, _sum = tday.tally(tday.units(trades, player))   # 一趟 T 一笔，一次真卖出一笔
    st = review.stats(player, "all", engine.deposits(acct))
    return {"ret": ret, "gap": gap, "trades": len(trades), "sells": sells, "tees": tees, "wins": wins,
            "rate": wins / sells * 100 if sells else None,
            "dd": st["dd"] if st else None}


def score_line(s):
    if not s["trades"]:
        return "还没有成交"
    out = "开户以来 %+.2f%%" % s["ret"]
    if s["gap"] is not None:
        out += "，%s上证 %+.2f%%" % ("跑赢" if s["gap"] >= 0 else "跑输", s["gap"])
    out += "；卖出 %d 笔%s，赚钱 %d 笔" % (s["sells"], review.tees_word(s), s["wins"])
    if s["rate"] is not None:
        out += "，胜率 %.0f%%" % s["rate"]
    if s["dd"] is not None:
        out += "；最大回撤 %.2f%%" % s["dd"]
    return out


# ── 文字版 ──

def number(acct):
    """档案号，看板和「档案」回执用同一个。序号是自家桌上的先后（engine.number）。"""
    return "NO." + acct["no"]


def card_lines(acct, player, full=False):
    """文字版档案卡。full=True（档案命令）多几行：宣言、头像、成绩、最近的板块改动。"""
    p = get(acct)
    rows = [("名字", p.get("name") or player)]
    if p.get("age"):
        rows.append(("股龄", age_text(acct)))
    if p.get("sectors"):
        rows.append(("关注", "、".join(p["sectors"])))
    if p.get("vendor") in VENDORS:
        rows.append(("厂商", p["vendor"]))
    if full and p.get("motto"):
        rows.append(("宣言", "「%s」" % p["motto"]))
    if full:
        rows.append(("头像", avatar_word(acct, player)))
    rows += [("编号", number(acct)), ("开户", acct["created"]), ("本金", engine._m(engine.start_cash(acct)))]
    if full:
        total, _mv = engine.net_worth(acct, quotes_for(acct))
        ret = engine.total_return(acct, total)
        emp = employer.peek(acct)                       # 东家的股价：只读缓存（命令在锁外先取过了），取不到就没有这一行
        if emp:
            rows.append(("厂牌", employer.text(emp)))
        rows.append(("成绩", score_line(score(acct, ret, _gap(acct, ret)))))
        rows += [("改过", log_line(x)) for x in recent_log(acct)]
    return (["┌─ 操盘手档案 ─────────"] + ["│ %s　%s" % kv for kv in rows] + ["└──────────────────"])


NEXT = ("下一步：quote 加股票代码看价，buy 加代码和股数下单（买什么你自己拿主意）；"
        "宣言 写一句韭菜宣言，头像 换个头像；help 看全部命令。")


def guide(player, acct=None):
    """没开户时第一次 open（或者 建档 不带东西）回的开户指引。"""
    have = _draft_get(player, acct)
    if acct:
        head = "%s 已经开过户了，就差建个档。柜台这边登记三样：" % player
        tail = "填好就建档，钱和持仓一分不动。"
    else:
        head = "欢迎来到机市！开户前先建个档，柜台这边登记三样："
        tail = "三样都对就当场开户，本金 %s。头像和韭菜宣言开户以后随时加。" % engine._m(config.get("initial_cash"))
    lines = [head,
             "  ① 名字：1～%d 个字，看板上就叫这个" % NAME_MAX,
             "  ② 股龄：选一个（写序号或原文都行）",
             "     " + "　".join("%d %s" % (i, a) for i, a in enumerate(AGES, 1)),
             "  ③ 关注的板块：最多三个（写序号或板块名，逗号隔开）"]
    for i in range(0, len(SECTORS), 6):
        lines.append("     " + "　".join("%d %s" % (j + 1, SECTORS[j]) for j in range(i, min(i + 6, len(SECTORS)))))
    lines += ["照这个格式填一行：",
              "  建档 名字=你想叫的名字 股龄=序号 板块=序号,序号,序号",
              tail,
              "填错了柜台会告诉你哪一项不对，只改那一项就行。"]
    if have:
        lines.append("上次已经记下：%s；还差：%s。" % (_have_text(have), "、".join(_missing(have)) or "无"))
    return "\n".join(lines)


def _have_text(d):
    parts = []
    if d.get("name"):
        parts.append("名字 %s" % d["name"])
    if d.get("age"):
        parts.append("股龄 %s" % d["age"])
    if d.get("sectors"):
        parts.append("板块 %s" % "、".join(d["sectors"]))
    return "，".join(parts)


def _missing(d):
    return [LABEL[k] for k in ("name", "age", "sectors") if not d.get(k)]


def hint(acct):
    """老账户还没建档：早报和持仓末尾那一行轻提示。建好了返回 None。"""
    if complete(acct):
        return None
    return "  你还没有建档：敲 建档 看怎么填（名字、股龄、关注的板块），交易照常。"


def view(acct, player):
    """档案（不带参数）：文字版档案卡 + 成绩一行。"""
    out = card_lines(acct, player, full=True) + [WARN]
    if not complete(acct):
        out.append(hint(acct).strip())
    else:
        out.append("改：建档 板块=…（改板块会留记录）/ 宣言 <一句话> / 头像 …（头像 调色板 看画法）")
    return "\n".join(out)


def quotes_for(acct):
    return quotes.get(list(acct["positions"])) if acct["positions"] else {}


def _gap(acct, ret):
    idx = quotes.indices()
    engine.ensure_index_base(acct, idx)
    sh, base = idx.get(INDEX_SH), acct.get("index_base")
    if sh and base:
        return ret - (sh["price"] / base - 1) * 100
    return None


# ── 写 ──

def _draft_get(player, acct):
    if acct is not None:
        p = get(acct)
        return {k: p[k] for k in ("name", "age", "sectors") if p.get(k)}
    return dict(store.load_json(DRAFT, {}).get(player) or {})


def _draft_put(player, acct, d):
    if acct is not None:
        acct.setdefault("profile", {}).update(d)
        return
    st = store.load_json(DRAFT, {})
    st[player] = d
    store.save_json(DRAFT, st)


def _draft_drop(player):
    st = store.load_json(DRAFT, {})
    if player in st:
        del st[player]
        store.save_json(DRAFT, st)


PARSERS = {"name": parse_name, "age": parse_age, "sectors": parse_sectors, "vendor": parse_vendor}


def _parse_fields(args):
    vals, lead, unknown = _kv(args, KEYS)
    errs, good = [], {}
    if lead or unknown or not vals:
        what = "「%s」" % _short(lead) if lead else "、".join("「%s」" % _short(u) for u in unknown)
        errs.append(("", "看不懂%s：每一项写成 名字=… 股龄=… 板块=… 这样，等号前面只认 名字 / 股龄 / 板块 / 厂商"
                     % (what if (lead or unknown) else "")))
    for k, v in vals.items():
        x, err = PARSERS[k](v)
        if err:
            errs.append((k, err))
        else:
            good[k] = x
    return good, errs


def apply(player, args, accounts):
    """建档 / 改档案。返回 (受理了没有, 回执)。调用方拿着锁、负责存账本。"""
    acct = accounts.get(player)
    good, errs = _parse_fields(args)
    if acct is not None and complete(acct):
        return _update(acct, good, errs)
    have = _draft_get(player, acct)
    have.update(good)
    if errs or _missing(have):
        if good:
            _draft_put(player, acct, have)
        lines = ["档案还差一点："]
        lines += ["  %s" % m for _k, m in errs]
        if have:
            lines.append("  已经记下：%s（不用重填）" % _have_text(have))
        miss = [m for m in _missing(have) if m not in [LABEL.get(k) for k, _m in errs]]
        if miss:
            lines.append("  还差：%s" % "、".join(miss))
        todo = [LABEL[k] for k in ("name", "age", "sectors") if not have.get(k)]
        fix = " ".join("%s=…" % w for w in todo) or " ".join("%s=…" % LABEL[k] for k, _m in errs if k)
        lines.append("补上：建档 %s（open 看股龄选项和板块清单）" % fix if fix else "照这个格式：建档 名字=… 股龄=序号 板块=序号,序号")
        return bool(good), "\n".join(lines)
    # 三样齐了
    new = acct is None
    if new:
        acct = accounts[player] = engine.new_account(player)
        engine.number(accounts)
        review.start_row(acct)                          # 复盘的起点
    p = acct.setdefault("profile", {})
    p.update(name=have["name"], age=have["age"], sectors=list(have["sectors"]))
    if have.get("vendor") in VENDORS:
        p["vendor"] = have["vendor"]
    p.setdefault("sector_log", [])
    _draft_drop(player)
    if new:
        head = ["开户成功。规则：T+1；主板 100 股整数倍，科创板 200 股起、创业板 100 股起，之后 1 股递增；"
                "涨停买不进、跌停卖不出；%s。" % rules.fee_text()]
    else:
        head = ["档案建好了。钱和持仓一分没动，开户日期照旧。"]
    return True, "\n".join(head + card_lines(acct, player) + [WARN, NEXT])


def _update(acct, good, errs):
    p = acct["profile"]
    done = []
    if "name" in good and good["name"] != p.get("name"):
        p["name"] = good["name"]
        done.append("名字改成 %s" % good["name"])
    if "age" in good and good["age"] != p.get("age"):
        p["age"] = good["age"]
        done.append("股龄改成 %s" % good["age"])
    if "sectors" in good and good["sectors"] != p.get("sectors"):
        log = p.setdefault("sector_log", [])
        log.append({"date": config.today_str(), "from": list(p.get("sectors") or []), "to": list(good["sectors"])})
        del log[:-LOG_KEEP]
        done.append("关注的板块 %s → %s（这次改动记下了）" % ("、".join(log[-1]["from"]), "、".join(good["sectors"])))
        p["sectors"] = list(good["sectors"])
    if "vendor" in good and good["vendor"] != p.get("vendor"):
        p["vendor"] = good["vendor"]
        done.append("厂商改成 %s" % good["vendor"])
    lines = []
    if done:
        lines.append("档案改好了：" + "；".join(done) + "。")
    elif not errs:
        lines.append("档案没变。")
    if errs:
        lines.append(("这几项没改：" if done else "没改：") + "；".join(m for _k, m in errs))
    return bool(done), "\n".join(lines)


def set_motto(acct, args):
    s, err = parse_motto(args)
    if err:
        return False, err
    acct.setdefault("profile", {})["motto"] = s
    return True, "韭菜宣言写好了：「%s」\n  档案卡上会显示这一句，随时能改：宣言 <一句话>" % s


def show_motto(acct):
    m = get(acct).get("motto")
    if m:
        return "你的韭菜宣言：「%s」\n  改：宣言 <一句话>（%d 个字以内）" % (m, MOTTO_MAX)
    return "还没写韭菜宣言。写一句：宣言 <一句话>（%d 个字以内，别名 motto）" % MOTTO_MAX


AVATAR_USAGE = ("换头像三种做法：\n"
                "  头像 表情=一个表情符号 底色=%s\n"
                "  头像 画=12 行、每行 12 个字符（. 是空，1～8 是颜色），行与行之间用 / 或换行隔开\n"
                "  头像 图=本机图片的路径（png / jpg / webp，4MB 以内，边长至少 64；裁成正方形）\n"
                "  头像 调色板   看八种颜色和一个示例\n"
                "  头像 默认     换回名字的第一个字" % "/".join(n for n, _b, _f in BGS))


def palette():
    rows = ["头像调色板（自己画头像用，. 是空格子）："]
    rows.append("  " + "　".join("%s %s" % (n, w) for n, w, _c in PALETTE[:4]))
    rows.append("  " + "　".join("%s %s" % (n, w) for n, w, _c in PALETTE[4:]))
    rows.append("表情头像的底色：%s" % " ".join(n for n, _b, _f in BGS))
    rows.append("画法：头像 画= 后面跟 12 行、每行 12 个字符，行与行之间用 / 或换行隔开。示例（一颗心）：")
    rows += ["  " + r for r in HEART]
    rows.append("照着发就是这颗心：头像 画=" + "/".join(HEART))
    return "\n".join(rows)


def is_palette(args):
    return len(args) == 1 and args[0].lower() in ("调色板", "palette", "颜色", "colors")


def set_avatar(player, acct, args):
    """头像 表情=… 底色=… / 头像 画=… / 头像 默认。返回 (受理了没有, 回执)。"""
    p = acct.setdefault("profile", {})
    if len(args) == 1 and args[0].lower() in ("默认", "default", "reset"):
        drop_image(acct)
        p.pop("avatar", None)
        return True, "头像换回默认了：名字的第一个字「%s」。" % avatar(acct, player)[1]
    vals, lead, unknown = _kv(args, AVATAR_KEYS)
    if lead or unknown or not vals:
        return False, "看不懂这条头像命令。\n" + AVATAR_USAGE
    if "image" in vals:                     # 图片头像走 commands.set_image（要读文件、告诉家里人），到这儿的是跟别的混着写了
        return False, "图片头像单独写一项：头像 图=本机图片的路径。\n" + AVATAR_USAGE
    if "draw" in vals:
        if "emoji" in vals:
            return False, "表情和自己画只能选一种。\n" + AVATAR_USAGE
        cells, err = parse_cells(vals["draw"])
        if err:
            return False, err
        drop_image(acct)
        p["avatar"] = {"kind": "pixel", "cells": cells}
        n = sum(1 for c in cells if c != ".")
        return True, "头像画好了：12×12，涂了 %d 格。看板上点头像能看到大图。" % n
    em = (vals.get("emoji") or "").strip()
    if not em:
        return False, "表情头像要写 表情=一个表情符号，底色可选：%s。" % "/".join(n for n, _b, _f in BGS)
    if not emoji_ok(em):
        return False, ("表情「%s」不行：只收一个表情符号（可以带肤色，也可以是 👨‍👩‍👧 这种连在一起的组合、"
                       "国旗或 1️⃣ 这种键帽），不收文字，也不收两个。" % _short(em, 6))
    bg = clean(vals.get("bg") or "")
    if bg and bg not in BG:
        return False, "底色「%s」没有：只有 %s。" % (_short(bg, 4), " ".join(n for n, _b, _f in BGS))
    bg = bg or default_bg(display_name(acct, player))
    drop_image(acct)
    p["avatar"] = {"kind": "emoji", "emoji": em, "bg": bg}
    return True, "头像换好了：表情 %s，底色 %s。" % (em, bg)


def show_avatar(acct, player):
    return "现在的头像：%s\n%s" % (avatar_word(acct, player), AVATAR_USAGE)


# ── 图片头像 ──

def read_image(path):
    """头像 图=<路径>：读本机的一个图片文件。返回 (bytes, 错误)。先看大小再读，太大的不读进来。"""
    path = os.path.expanduser((path or "").strip())
    if not path:
        return None, "图片头像要写路径：头像 图=本机图片的路径（png / jpg / webp）。"
    if not os.path.isfile(path):
        return None, "找不到这个图片文件：%s" % _short(path, 60)
    try:
        if os.path.getsize(path) > IMAGE_MAX:
            return None, _too_big(os.path.getsize(path))
        with open(path, "rb") as f:
            data = f.read(IMAGE_MAX + 1)
    except OSError:
        return None, "这个图片文件读不出来：%s" % _short(path, 60)
    return data, None


def _too_big(n):
    return "图片太大：原文件要 4MB 以内，这张 %.1fMB。" % (n / 1024 / 1024)


def encode_image(data, side=IMAGE_SIDE, quality=IMAGE_QUALITY):
    """原图 bytes → (256×256 的 webp bytes, 错误)。只收 png / jpg / webp；解开、按相机方向转正、居中裁成正方形、缩小，
    重新编码：EXIF、GPS、ICC 这些元数据一样都不带过去。没装 Pillow 返回 NO_PILLOW。"""
    try:
        from PIL import Image, ImageOps
    except ImportError:
        return None, NO_PILLOW
    if len(data) > IMAGE_MAX:
        return None, _too_big(len(data))
    try:
        im = Image.open(io.BytesIO(data))
        fmt = im.format
    except Exception:
        return None, "这张图解不开：只收 png / jpg / webp。"
    if fmt not in IMAGE_FORMATS:
        return None, "只收 png / jpg / webp，这张是 %s。" % (fmt or "认不出来的格式").lower()
    w, h = im.size
    if w * h > IMAGE_PIXELS:
        return None, "图片太大：%d×%d，像素太多了。" % (w, h)
    if min(w, h) < IMAGE_MIN:
        return None, "图片太小：边长至少 %d，这张 %d×%d。" % (IMAGE_MIN, w, h)
    try:
        im.load()
        im = ImageOps.exif_transpose(im)
        alpha = im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info)
        im = im.convert("RGBA" if alpha else "RGB")
        w, h = im.size
        s = min(w, h)
        im = im.crop(((w - s) // 2, (h - s) // 2, (w - s) // 2 + s, (h - s) // 2 + s))
        im = im.resize((side, side), Image.LANCZOS)
        out = io.BytesIO()
        im.save(out, "WEBP", quality=quality, method=4)
    except Exception:
        return None, "这张图解不开：文件可能坏了。"
    return out.getvalue(), None


def _image_name(player, sha):
    return "%s/%s-%s.webp" % (IMAGE_DIR, hashlib.sha256(player.encode("utf-8")).hexdigest()[:12], sha[:16])


def drop_image(acct):
    """头像换成别的（或者换回默认）之前：把原来那张图片删掉。删不掉不挡换头像。"""
    path = image_file(acct)
    if path:
        try:
            os.remove(path)
        except OSError:
            pass


def set_image(player, acct, data):
    """换成图片头像：data 是原图 bytes。返回 (受理了没有, 回执)。调用方拿着锁、负责存账本。
    机的命令（头像 图=…）和看板上家里人上传都走这里（经 commands.set_image，那边再告诉家里人）。"""
    webp, err = encode_image(data)
    if err:
        return False, err
    sha = hashlib.sha256(webp).hexdigest()
    rel = _image_name(player, sha)
    path = config.path(rel)
    old = image_file(acct)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "wb") as f:
        f.write(webp)
    os.replace(tmp, path)
    if old and old != path:
        try:
            os.remove(old)
        except OSError:
            pass
    acct.setdefault("profile", {})["avatar"] = {"kind": "image", "file": rel, "sha256": sha}
    return True, "头像换好了：图片，裁成正方形、缩到 %d×%d。看板上点头像能看到大图。" % (IMAGE_SIDE, IMAGE_SIDE)
