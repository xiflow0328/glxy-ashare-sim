# -*- coding: utf-8 -*-
"""推到大厅：在家里打，把成绩推到大厅打榜（协议 v1，规格见 docs/hall-protocol.md）。

推出去的不是一个收益率，是整本成交记录加档案，大厅自己对账、自己算净值；所以只推这些（白名单，见 export）：
  machine   档案：名字、厂商、型号、头像、股龄、看好的板块、韭菜宣言、开户日、开户本金
  trades    这台机的全部成交：编号、日期、时间、代码、买卖、股数、价格、手续费
  deposits  积分换来的本金（存款，单列；大厅算收益时扣掉）
钱包、纸条、持仓、现金、机名、设置、路径、钥匙都不进导出。

默认关。推不推是机自己定的：机用命令「推大厅 开 / 关 / 状态 / 现在」（MCP 的 trade 里就有）；
家里人只能看——命令行 推大厅 状态，或者看板档案页签里那一行「推到大厅 开着 / 关着」（配了 hall_url 才有）。
大厅地址和钥匙（hall_url、hall_key）照旧由装的人写进 config.json，机改不了也看不到钥匙。
打开后什么时候推（auto，每次撮合之后看一眼：机调用命令、看板渲染、托管的 sweep）：
  - 盘中（交易日 9:30–11:30、13:00–15:00）：这台机有了上次推过以后的新成交，就在这次调用里推。
    大厅按成交到它那儿的时刻算价：当天 15:00 前到的按成交价，15:00 以后到的按对机不利的价，
    隔天才到的按收到那天的收盘，所以要尽量盘中就送到；
  - 收盘后：最近一个收过盘的交易日还没推过，就推一次（兜底，盘中推过也照推）；
  - 同一台机两次推至少隔 GAP 秒，中间的新成交并进下一次：盘中被节流压住的，到点后台自己再推一次
    （长开着的进程里；命令行跑完就退的，等下一次有人调用）。
打开、关掉都让家里人知道：小手机「通知」里自动多一条（_tell，12/17 以前是信息时间线里的一行小灰字）。真的会开始传才说会传：打开时地址、钥匙都配好的当场说，
没配好的等第一次真推成功再说；这个版本以前就开着的，也是第一次真推成功时补一条。一次开只说一条。
失败了按 BACKOFF 退避；大厅明确拒收（回了原因）的，这些成交不再推，有了新成交或者下一个收盘后再推。

出门的规矩：只连 hall_url 这一个地址（push_url = hall_url + /hall/push；默认不走代理，config.json 写了 hall_proxy 才走）；必须 https、验证书；
不跟跳转；超时 TIMEOUT 秒；回包超过 REPLY_MAX 不要。钥匙只放在请求头里，不进回执、看板、状态文件和标准错误。
推失败绝不影响撮合和别的命令：自动推在后台线程里发，出了什么错都自己吞掉，写一行标准错误。
新版本提醒：推成了的回包里大厅可以多带 latest（{"version": "beta8", "url": 去哪下}），比自己的版本（RELEASE）新，
小手机「通知」里记一条，同一个版本只记一次（notice.got_latest）。只看已有的推送回包，不为这个另连任何地址；没开推大厅就不提醒。

状态记在数据目录的 hall.json：{机名: {on, told, day, sent, pushed, fails, retry_at, claim, last}}，坏了就当没有（= 关着）。
  told 这一次打开跟家里人说过没有（开着却没有这一项 = 有这一项之前就开着的）；
  sent 上次推上去（或被拒）的那份成交的指纹；pushed 上次推完的时刻。
"""
import base64
import hashlib
import http.client
import json
import os
import re
import socket
import ssl
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

from . import config, engine, notice, profile, store, tradecal

VERSION = 1
STATE = "hall.json"
STATE_LOCK = ".hall_lock"
PATH = "/hall/push"
TICKET_PATH = "/hall/ticket"
ENV_URL = "ASHARE_SIM_HALL_URL"
TIMEOUT = 8
# 推大厅 现在 超时：请求可能已经到了大厅、只是回话没等到。推的是整本账、大厅只认追加（上次收下的原样排在前面，到达时刻也照旧），
# 同一份推两遍不会记两遍；只是每把钥匙每天推的次数有上限，别连着敲。
TIMEOUT_NOW = ("没等到大厅回话：超时。大厅可能已经收下了；重推同一份账本不会记两遍，但每天推的次数有上限，"
               "不用急着再敲 推大厅 现在，开着自动推的话之后会再试。")
TICKET_TIMEOUT = 3                      # 要条子：每一步最多等几秒；人在等着跳转，总共最多等 TICKET_WAIT 秒
TICKET_WAIT = 4
TICKET_MAX = 4                          # 同时最多几个在路上
REPLY_MAX = 64 * 1024
BACKOFF = (300, 900, 3600, 3 * 3600)   # 第 1、2、3、4 次及以后失败，各等几秒再试
CLAIM_SECS = 120                        # 一次推送在路上：别的进程这么久之内不再推同一台机
GAP = 60                                # 同一台机两次推之间至少隔几秒
URL_MAX = 200
KEY_MIN, KEY_MAX = 16, 256
ERROR_MAX = 120
TICKET_RE = re.compile(r"[A-Za-z0-9_-]{32,64}")
_HOSTPORT = re.compile(r"(?:[A-Za-z0-9._-]+|\[[0-9A-Fa-f:.]+\])(?::[0-9]*)?")
_asking = threading.BoundedSemaphore(TICKET_MAX)
_wire = threading.local()               # 这个线程新开的连接交给谁看着（_wire.watch，见 _ask_ticket）

TOP_FIELDS = ("v", "machine", "trades", "deposits", "asof")
MACHINE_FIELDS = ("name", "vendor", "model", "avatar", "age", "sectors", "motto", "opened", "initial_cash")
TRADE_FIELDS = ("tid", "date", "time", "code", "side", "shares", "price", "fee")
DEPOSIT_FIELDS = ("date", "amount")

ON_OK = "推到大厅打开了"
WHEN = "盘中一有新成交就推，收盘后再推一次"
OFF_OK = "推到大厅关了"
WHAT = ("推出去的：档案（名字、厂商、型号、头像、股龄、关注的板块、宣言、开户日、本金）、"
        "全部成交（日期、时间、代码、买卖、股数、价格、手续费）和积分换来的本金；钱包、纸条、设置都不推。")
TELL = "家里人会在小手机里看到这件事。"
_TO_HALL = "每笔成交会自动传到大厅\n榜上不公开成交，钱包、纸条、聊天都不传"       # 一句一行，别写长
SAY_ON = "%s 打开了打榜，" + _TO_HALL          # 这几句是给家里人看的（小手机「通知」里），%s 是机的名字
SAY_BEEN_ON = "%s 开着打榜，" + _TO_HALL
SAY_OFF = "%s 关了打榜，之后的成交不再上传"
SAY_ONCE = "%s 往大厅传了一次成交\n榜上不公开成交"     # 关着的时候敲「推大厅 现在」
SAY_AVATAR_TOO = "\n头像也会上榜"                       # 图片头像的机打开推大厅：打开那条后面补这半句
AVATAR_ON = "推大厅开着：这张会随档案推到大厅，出现在榜上。"
AVATAR_OFF = "打开推大厅以后，这张会随档案推到大厅，出现在榜上。"
AVATAR_PUSH_MAX = 200 * 1024            # 推上去的头像图片一张最多这么大，超了降一档质量再试
AVATAR_QUALITY = (70, 55, 40)
USAGE = "用法：推大厅 开 / 推大厅 关 / 推大厅 状态 / 推大厅 现在"
HUMAN_USAGE = "用法：推大厅 状态（开、关、现在是机自己用的）"      # 给人看的：只列人能敲的
WORDS = {"开": "on", "打开": "on", "on": "on", "关": "off", "关掉": "off", "off": "off",
         "状态": "status", "status": "status", "现在": "now", "now": "now"}


# ── 导出 ──

def _tid(player, t):
    """没带编号的老行（买入那一行一直没有编号）：按这一行的内容算一个，每次导出都一样。"""
    raw = json.dumps([player, t.get("ts"), t.get("date"), t.get("code"), t.get("side"), t.get("shares"),
                      t.get("price")], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and x == x and abs(x) != float("inf")


def _image(acct):
    """图片头像推上去的那张：就是存着的 256 见方的 webp；超过 AVATAR_PUSH_MAX 的降一档质量重压，还超就当默认头像（None）。"""
    try:
        with open(profile.image_file(acct), "rb") as f:
            data = f.read()
    except (OSError, TypeError):
        return None
    for q in AVATAR_QUALITY:
        if len(data) <= AVATAR_PUSH_MAX:
            break
        data, err = profile.encode_image(data, quality=q)
        if err:
            return None
    if len(data) > AVATAR_PUSH_MAX:
        return None
    return {"kind": "image", "sha256": hashlib.sha256(data).hexdigest(), "data": base64.b64encode(data).decode("ascii")}


def _avatar(acct, player):
    """头像数据，校验过的；默认头像（名字的第一个字）给 None，大厅自己画。"""
    kind = profile.avatar(acct, player)
    if kind[0] == "image":
        return _image(acct)
    if kind[0] == "pixel":
        return {"kind": "pixel", "cells": kind[1]}
    if kind[0] == "emoji":
        av = profile.get(acct).get("avatar") or {}
        bg = av.get("bg") if av.get("bg") in profile.BG else profile.default_bg(profile.display_name(acct, player))
        return {"kind": "emoji", "emoji": kind[1], "bg": bg}
    return None


def _text(x):
    return x if isinstance(x, str) else ""


def export(player, acct, trades=None):
    """协议 v1 的整份 JSON（dict）。只拿白名单里的字段，一个一个挑出来，不整块拷。"""
    p = profile.get(acct)
    machine = {
        "name": profile.display_name(acct, player),
        "vendor": _text(p.get("vendor")),
        "model": _text(p.get("model")),
        "avatar": _avatar(acct, player),
        "age": profile.age_text(acct),
        "sectors": [s for s in (p.get("sectors") or []) if isinstance(s, str)],
        "motto": _text(p.get("motto")),
        "opened": _text(acct.get("created")),
        "initial_cash": float(engine.start_cash(acct)),
    }
    rows = []
    for t in store.read_jsonl(engine.TRADES) if trades is None else trades:
        if t.get("player") != player or t.get("side") not in ("buy", "sell"):
            continue
        d, code, shares, price, fee = t.get("date"), t.get("code"), t.get("shares"), t.get("price"), t.get("fee", 0.0)
        if not (isinstance(d, str) and isinstance(code, str) and isinstance(shares, int) and _num(price) and _num(fee)):
            continue                     # 认不出来的行不推（大厅重放对不上会告诉你第几笔）
        tid = t.get("tid") if isinstance(t.get("tid"), str) and t.get("tid") else _tid(player, t)
        rows.append({"tid": tid, "date": d, "time": engine.trade_clock(t), "code": code, "side": t["side"],
                     "shares": shares, "price": float(price), "fee": round(float(fee), 2)})
    deps = [{"date": x["date"], "amount": round(float(x.get("amount") or 0.0), 2)}
            for x in engine.deposits(acct) if isinstance(x.get("date"), str) and _num(x.get("amount"))]
    return {"v": VERSION, "machine": machine, "trades": rows, "deposits": deps,
            "asof": config.now().isoformat(timespec="seconds")}


# ── 设置 ──

def _hosted():
    return config.hide_paths()


def _where(key):
    return "托管方还没设置" if _hosted() else "config.json 里的 %s" % key


def _base_url():
    """大厅地址：环境变量 ASHARE_SIM_HALL_URL 优先（托管的人说了算），其次 config.json 的 hall_url（锁定时不认）。"""
    env = os.environ.get(ENV_URL)
    if env is not None and env.strip():
        return env.strip()
    return config.get("hall_url")


def configured():
    """配没配大厅地址（不管写得对不对）：工具说明和 help 里要不要写「泳池」看这个。"""
    raw = _base_url()
    return raw not in (None, "")


def target():
    """(推到哪个完整地址, None) 或 (None, 为什么不推)。地址 = base() + /hall/push。"""
    url, why = base()
    return (url + PATH, None) if url else (None, why)


def base():
    """(大厅的根地址, None) 或 (None, 为什么不连)。只认干净的 https://主机[:端口][/路径]；末尾的 / 去掉，
    后面再接 /hall/push（推成绩）或 /hall/pool、/hall/pool.json（泳池，见 pool.py）。中文域名换成 punycode（xn--…）：它要进
    请求头、看板的 CSP 和跳转地址，那几处只能是 ASCII；换不了的、主机里有怪字符的、路径不是 ASCII 的都算地址不对。"""
    raw = _base_url()
    if raw in (None, ""):
        return None, "没配置（%s）" % _where("hall_url")
    bad = (None, "地址不对：要写成 https://主机，不带账号、问号和井号（%s）" % _where("hall_url"))
    if not isinstance(raw, str) or len(raw) > URL_MAX or any(c.isspace() or ord(c) < 32 or c in "\\\"'<>" for c in raw):
        return bad
    try:
        u = urllib.parse.urlsplit(raw)
        u.port                                       # 端口写坏了这里抛 ValueError
    except ValueError:
        return bad
    if u.scheme != "https" or not u.hostname or "@" in u.netloc or u.query or u.fragment or "?" in raw or "#" in raw:
        return bad
    net = u.netloc
    if not net.isascii():
        try:
            net = u.hostname.encode("idna").decode("ascii") + (":%d" % u.port if u.port else "")
        except UnicodeError:
            return bad
    if not _HOSTPORT.fullmatch(net) or not u.path.isascii():
        return bad
    return "https://%s%s" % (net, u.path.rstrip("/")), None


def front():
    """大厅正门的地址（看板页头「大厅」那一格指到这儿）：hall_url 的协议和主机后面接 /hall/；没配、写得不对给空串。只拼地址，不出门。"""
    url, _why = base()
    return "https://%s/hall/" % _host(url) if url else ""


def _ask_ticket(url, key, board, mark):
    """拿一把钥匙问大厅要一张条子，返回 (条子或 "", HTTP 状态或 None, 没要到的原因)，不抛异常。
    总共最多等 TICKET_WAIT 秒（域名解析、握手、一点点滴回来的回包都算在内）：到点把那条连接 shutdown 掉，后台线程跟着就退，
    不是撇下它不管。同时最多 TICKET_MAX 个在路上，满了当没要到。"""
    if not _asking.acquire(blocking=False):
        return "", None, "这会儿要条子的太多了"
    got, socks, late = ["", None, "超时"], [], threading.Event()

    def watch(sock):
        socks.append(sock.dup())                  # 握手以后原来那个 socket 对象就空了，留一个副本好掐
        if late.is_set():
            raise socket.timeout("过点了")

    def ask():
        _wire.watch = watch
        try:
            status, data = _post(url + TICKET_PATH, json.dumps({"board": board, "link": mark}).encode("utf-8"), {
                "Authorization": "Bearer " + key, "Content-Type": "application/json; charset=utf-8",
                "Accept": "application/json", "User-Agent": "glxy-ashare-sim/hall-v%d" % VERSION}, TICKET_TIMEOUT)
            obj = None
            if status == 200 and len(data) <= REPLY_MAX:
                try:
                    obj = json.loads(data.decode("utf-8"))
                except ValueError:
                    pass
            if isinstance(obj, dict) and obj.get("ok") is True and TICKET_RE.fullmatch(str(obj.get("ticket"))):
                got[:] = [obj["ticket"], status, ""]
            else:
                got[:] = ["", status, "HTTP %s" % status]
        except Exception as ex:
            got[2] = _why(ex)
        finally:
            _asking.release()
    t = threading.Thread(target=ask, name="hall-ticket", daemon=True)
    try:
        t.start()
    except RuntimeError:                          # 线程起不来：名额还回去
        _asking.release()
        return "", None, "这会儿忙"
    t.join(TICKET_WAIT)
    out = tuple(got) if not t.is_alive() else ("", None, "超时")
    late.set()
    for s in socks:
        try:
            s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass                                  # 早就关了
        s.close()
    if not out[0]:
        print("[hall] 没要到进大厅的条子：%s" % out[2], file=sys.stderr)
    return out


def ticket(player, board, mark):
    """替看板上有会话的人向大厅要一张进门的条子（协议第 8 节）：一次性、几十秒，换来的是这台机那家的家属会话。
    board 是看板自己的「协议://主机」，mark 是现在这条家里人链接的记号（sharelink.mark）。
    要不到（没配、没登记、大厅连不上、是旧版、回得不对）都是空串。"""
    url, _why_url = base()
    key, _why_key = key_for(player)
    return _ask_ticket(url, key, board, mark)[0] if url and key else ""


NO_DOOR = "大厅那头没有这条路（HTTP 404 / 405）"


def kick(mark):
    """看板换了家里人链接：替配着的每把上榜钥匙拿新记号 mark 要一张条子丢掉，大厅看到记号变了，当场把拿老链接进去的人清掉。
    返回 None（没配大厅或钥匙，没什么可说的）/ ""（都说到了）/ 头一个没说到的原因（连不上的不往下试，都是同一个大厅）。
    401（没登记、作废了）算说到了：那边没有这样进去的人。404 和 405 说不准——老版大厅没有这条路，反向代理一时没接上
    也这么回：只剩这一种没说到时返回 NO_DOOR，调用方隔久一点再试。"""
    url, _why_url = base()
    raw = config.get("hall_key")
    keys = {key_for(p)[0] for p in (raw if isinstance(raw, dict) else [None])} - {None}
    if not url or not keys:
        return None
    bad = door = ""
    for key in sorted(keys):
        got, status, why = _ask_ticket(url, key, "", mark)
        if got or status == 401:
            continue
        if status in (404, 405):
            door = NO_DOOR
        else:
            bad = bad or why
            if status is None:
                break
    return bad or door


def key_for(player):
    """(这台机的上榜钥匙, None) 或 (None, 为什么没有)。hall_key 写一个字符串 = 这张桌每台机都用它；
    写成 {机名: 钥匙} = 每台机一把。钥匙只认 16～256 个可见的 ASCII 字符（不带空格）。"""
    raw = config.get("hall_key")
    if isinstance(raw, dict):
        raw = raw.get(player)
    if raw in (None, ""):
        return None, "没配置（%s）" % _where("hall_key")
    if (not isinstance(raw, str) or not KEY_MIN <= len(raw) <= KEY_MAX
            or not all(33 <= ord(c) <= 126 for c in raw)):
        return None, "写得不对（%s）" % _where("hall_key")
    return raw, None


# ── 状态（hall.json）──

def _load():
    st = store.load_json(STATE, {})
    return st if isinstance(st, dict) else {}


def state(player):
    s = _load().get(player)
    return dict(s) if isinstance(s, dict) else {}


def _change(player, fn):
    """在 hall.json 的锁里改这台机的那一项。"""
    with store.FileLock(STATE_LOCK):
        st = _load()
        s = st.get(player) if isinstance(st.get(player), dict) else {}
        fn(s)
        st[player] = s
        store.save_json(STATE, st)
        return dict(s)


def _now():
    return config.now().timestamp()


def in_session(t=None):
    """现在是不是交易时段（交易日 9:30–11:30、13:00–15:00，北京时间）。"""
    return tradecal.is_open(t)


def fingerprint(payload):
    """一份导出里成交那部分的指纹：成交变了（多了一笔）它就变。"""
    raw = json.dumps(payload.get("trades") or [], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def closed_day():
    """最近一个收过盘的交易日：今天是交易日且已经收盘就是今天，否则是今天之前最近的那个交易日。"""
    today = config.today()
    if tradecal.is_trading_day(today) and tradecal.session_state() == "closed":
        return today.isoformat()
    return tradecal.last_session_date(today - timedelta(days=1)).isoformat()


# ── 出门 ──

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """不跟跳转：跳到别处就等于多连了一个地址。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "不跟跳转", headers, fp)


class _Conn(http.client.HTTPSConnection):
    """刚连上（还没握手）就把 socket 交给这个线程的 _wire.watch：到点了从外面掐得断。没人看着的照旧。"""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        real = self._create_connection

        def connect(*a, **kw):
            sock = real(*a, **kw)
            watch = getattr(_wire, "watch", None)
            if watch:
                try:
                    watch(sock)
                except BaseException:
                    sock.close()
                    raise
            return sock
        self._create_connection = connect


class _HTTPS(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_Conn, req, context=self._context)


_CONTEXT = None             # 测试里换成认测试证书的 SSLContext；平时用系统默认（验证书、验主机名）


class Failed(Exception):
    """没推上去（不是大厅拒收）。消息是给人看的一小句，不带地址和钥匙。"""


_PROXY_RE = re.compile(r"^http://(?:[A-Za-z0-9.-]{1,253}|\[[0-9A-Fa-f:]{2,45}\]):[0-9]{1,5}$")


def proxy_setting():
    """config.json 的 hall_proxy（锁定时不认）→ (怎么走, 给人看的一小句)。
    不写 / 空：(None, "")，直连，跟以前一样；"system"：("system", "系统代理")，照系统和环境变量里的代理设置走；
    "http://主机:端口"：(那个地址, "主机:端口")，只认这一种写法（不带账号、路径）。写得不对抛 Failed——
    写了就是想走代理，不能悄悄退回直连。
    走代理时连大厅仍是 https、照样验证书：代理那头只看得到连的是哪个域名，看不到钥匙和内容。"""
    raw = config.get("hall_proxy")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None, ""
    if not isinstance(raw, str):
        raise Failed("hall_proxy 写得不对")
    v = raw.strip()
    if v.lower() == "system":
        return "system", "系统代理"
    if not _PROXY_RE.match(v) or not 0 < int(v.rsplit(":", 1)[1]) < 65536:
        raise Failed("hall_proxy 写得不对（写 system，或者 http://主机:端口）")
    return v, v[len("http://"):]


class _Via(urllib.request.BaseHandler):
    """明写了代理地址的：一定经它出门，不看系统里「哪些地址不走代理」的例外表（写明了就是要走）。"""
    handler_order = 100          # 排在真正发 https 的那个前面

    def __init__(self, hostport):
        self.hostport = hostport

    def https_open(self, req):
        if not req._tunnel_host:
            req.set_proxy(self.hostport, "http")      # https：记下要 CONNECT 的原主机，改连代理
        return None


def _proxy_handlers():
    how, _ = proxy_setting()
    if how is None:
        return [urllib.request.ProxyHandler({})]
    if how == "system":
        return [urllib.request.ProxyHandler()]
    return [urllib.request.ProxyHandler({}), _Via(how[len("http://"):])]


def _http_post(url, body, headers, timeout, method="POST"):
    """真正出门的一步：POST（泳池看池面时是 GET，不带正文）到 url，返回 (HTTP 状态码, 回包字节)。
    回包最多读 REPLY_MAX+1 字节。默认不走代理（config.json 写了 hall_proxy 才走，见 proxy_setting）、不跟跳转；
    每一步网络操作最多等 timeout 秒，读回包时过了 timeout 秒就不再读。"""
    if not url.startswith("https://"):
        raise Failed("地址不是 https")
    end = time.monotonic() + timeout
    opener = urllib.request.build_opener(
        *_proxy_handlers(), _NoRedirect(),
        _HTTPS(context=_CONTEXT or ssl.create_default_context()))
    req = urllib.request.Request(url, data=body if method == "POST" else None, headers=headers,
                                 method="GET" if method == "GET" else "POST")
    try:
        r = opener.open(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        if 300 <= e.code < 400:
            raise Failed("大厅要求跳转，没跟")
        r = e
    try:
        status = r.getcode()
        data = b""
        while len(data) <= REPLY_MAX:
            if time.monotonic() > end:                 # 一点一点往回滴的：到点就不要了
                raise Failed("超时")
            chunk = r.read(min(16384, REPLY_MAX + 1 - len(data)))
            if not chunk:
                break
            data += chunk
        return status, data
    finally:
        r.close()


_post = _http_post          # 测试里换成假的发送函数：_post(url, body, headers, timeout) -> (状态码, 回包)


def _why(ex):
    """出错说成一小句。不用异常原文（里面可能有地址）。"""
    if isinstance(ex, Failed):
        return str(ex)
    if isinstance(ex, (socket.timeout, TimeoutError)):
        return "超时"
    if isinstance(ex, ssl.SSLCertVerificationError):
        return "证书验不过"
    if isinstance(ex, ssl.SSLError):
        return "加密连接没建起来"
    if isinstance(ex, urllib.error.URLError):
        r = ex.reason
        if isinstance(r, (socket.timeout, TimeoutError)):
            return "超时"
        if isinstance(r, ssl.SSLCertVerificationError):
            return "证书验不过"
        return "连不上大厅"
    if isinstance(ex, OSError):
        return "连不上大厅"
    return "出错了"


def _clean(s):
    return profile.clean(s)[:ERROR_MAX]


def send(url, key, payload):
    """推一次。返回 {"ok": True, "rank": 名次或 None} / {"ok": False, "rejected": True, "error": 大厅说的原因}
    / {"ok": False, "rejected": False, "error": 没推上去的原因}。不抛异常。"""
    headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json; charset=utf-8",
               "Accept": "application/json", "User-Agent": "glxy-ashare-sim/hall-v%d" % VERSION}
    try:
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        status, data = _post(url, body, headers, TIMEOUT)
    except Exception as ex:
        why = _why(ex)
        print("[hall] 推大厅没推上去：%s（%s）" % (why, type(ex).__name__), file=sys.stderr)
        return {"ok": False, "rejected": False, "error": why}
    if len(data) > REPLY_MAX:
        return {"ok": False, "rejected": False, "error": "大厅回包太大，没要"}
    try:
        obj = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        obj = None
    if not isinstance(obj, dict) or not isinstance(obj.get("ok"), bool):
        print("[hall] 推大厅：回包看不懂（HTTP %s）" % status, file=sys.stderr)
        return {"ok": False, "rejected": False, "error": "大厅回包看不懂（HTTP %s）" % status}
    if obj["ok"] and 200 <= status < 300:
        rank = obj.get("rank")
        ok_rank = isinstance(rank, int) and not isinstance(rank, bool) and rank >= 1
        out = {"ok": True, "rank": rank if ok_rank else None}
        latest = notice.latest_of(obj.get("latest"))           # 大厅说有新版本（比自己新才有）
        if latest:
            out["latest"] = latest
        return out
    if not obj["ok"] and 400 <= status < 500 and status != 429 and isinstance(obj.get("error"), str):
        return {"ok": False, "rejected": True, "error": _clean(obj["error"]) or "（大厅没说原因）"}
    print("[hall] 推大厅：大厅这次没处理（HTTP %s）" % status, file=sys.stderr)
    return {"ok": False, "rejected": False,
            "error": "大厅太忙（HTTP 429）" if status == 429 else "大厅出错（HTTP %s）" % status}


def _record(player, res, day, sent=None):
    """把一次推送的结果记进 hall.json。成功、拒收：这一天、这份成交（sent 指纹）算推过了；没推上去：按次数退避。"""
    now = _now()

    def fn(s):
        s.pop("claim", None)
        s["pushed"] = now
        last = {"at": config.now().isoformat(timespec="seconds"), "ok": res["ok"]}
        if res["ok"]:
            last["rank"] = res.get("rank")
        else:
            last["rejected"] = res.get("rejected", False)
            last["error"] = res.get("error", "")
        s["last"] = last
        if res["ok"] or res.get("rejected"):
            if day and day > (s.get("day") or ""):
                s["day"] = day
            if sent:
                s["sent"] = sent
            s["fails"], s["retry_at"] = 0, 0
        else:
            n = int(s.get("fails") or 0) + 1
            s["fails"] = n
            s["retry_at"] = now + BACKOFF[min(n, len(BACKOFF)) - 1]
    _change(player, fn)


# ── 告诉家里人（小手机的「通知」）──

def _ready(player):
    """现在打开的话真的会开始传：地址、钥匙、代理都写对了。"""
    try:
        proxy_setting()
    except Failed:
        return False
    return bool(target()[0] and key_for(player)[0])


def _tell(player, text, told=None):
    """往这台机小手机的「通知」里添一条，写进去了才记 told。在数据目录的锁里调。出了错不挡开关和推送：没记上 told 的，下次推成再说。"""
    try:
        notice.add(player, "hall", text)
        if told is not None:
            _change(player, lambda s: s.__setitem__("told", told))
    except Exception:
        traceback.print_exc(file=sys.stderr)


def _says_on(text, image):
    """打开打榜那条（SAY_ON / SAY_BEEN_ON）：图片头像的机后面补一句头像也会上榜。"""
    return text + (SAY_AVATAR_TOO if image else "")


def _image_of(payload):
    return (payload["machine"].get("avatar") or {}).get("kind") == "image"


def avatar_line(player):
    """刚换成图片头像（commands.set_image）：机那边回执最后那一句，会不会上大厅。家里人那边的「换了新头像」是 notice 记的。"""
    return AVATAR_ON if state(player).get("on") else AVATAR_OFF


def _latest(home, player, res):
    """推成了、回包里说有新版本：记进这台机的通知（同一个版本只记一次）。在锁外调。"""
    if not res.get("latest"):
        return
    with store.FileLock():
        if config.home() == home:                    # 进程换了数据目录：不往别的桌写
            notice.got_latest(player, res["latest"])


def _told(home, player, name, image=False):
    """刚推成功：这一次打开还没跟家里人说过的，现在说。在锁外调。"""
    def waiting(s):
        return s.get("on") and not s.get("told")
    if not waiting(state(player)):
        return
    with store.FileLock():
        s = state(player)                            # 等锁的时候可能关了，或者别的进程说过了
        if config.home() == home and waiting(s):     # 进程换了数据目录：不往别的桌写
            _tell(player, _says_on((SAY_ON if "told" in s else SAY_BEEN_ON) % name, image), True)


# ── 自动推（盘中有新成交、收盘后兜底；每次撮合之后看一眼）──

_threads = []
_quiet = set()              # 正在敲「推大厅 …」的机：这一次的补记里不自动推（关的时候不该先推一次，看状态也不该顺手推）
_pending = set()            # 已经约好「过一会儿再看一眼」的数据目录（一个目录同时只约一次）
_pending_lock = threading.Lock()


class quiet:
    """with hall.quiet(机名): 这段时间里 auto 跳过这台机。"""

    def __init__(self, player):
        self.player = player

    def __enter__(self):
        _quiet.add(self.player)

    def __exit__(self, *exc):
        _quiet.discard(self.player)


def wait(timeout=None):
    """等后台在推的都推完（测试、想干净退出的调用方用）。"""
    while _threads:
        t = _threads.pop()
        t.join(timeout)


def _deliver(jobs, home):
    for player, url, key, payload, day in jobs:
        try:
            res = send(url, key, payload)
            _record(player, res, day, fingerprint(payload))
            if res["ok"]:
                _told(home, player, payload["machine"]["name"], _image_of(payload))
                _latest(home, player, res)
        except Exception:
            traceback.print_exc(file=sys.stderr)


def _later(delay, fn):
    """delay 秒后在后台线程里调 fn。守护线程：命令行跑完就退的进程不等它（测试里换成记下来、自己点）。"""
    t = threading.Timer(delay, fn)
    t.daemon = True
    t.name = "hall-later"
    t.start()


def _flush(home):
    """约好的那一刻到了：进数据目录的锁，再看一眼（auto）。只看，不撮合、不改账本。"""
    with _pending_lock:
        _pending.discard(home)
    try:
        if config.home() != home:              # 进程已经换了数据目录：不替别的桌推
            return
        with store.FileLock():
            accounts, _orders = engine.load()
            auto(accounts)
    except Exception:
        traceback.print_exc(file=sys.stderr)


def _schedule(delay):
    home = config.home()
    with _pending_lock:
        if home in _pending:
            return
        _pending.add(home)
    try:
        _later(max(1.0, delay), lambda: _flush(home))
    except Exception:
        with _pending_lock:
            _pending.discard(home)
        raise


def auto(accounts):
    """每次撮合之后看一眼（review.housekeeping 里，机调用命令时在命令做完之后）：开着推大厅、配好了地址和钥匙的机，
      - 最近一个收过盘的交易日还没推过（收盘后兜底），或者
      - 现在是交易时段、有上次推过以后的新成交，
    而且不在退避里、离上次推完满了 GAP 秒、没有一次正在路上的，在这里（数据目录的锁里）把导出备好，
    然后开一个后台线程去推，不等它。盘中有新成交但被时间挡住的，约到能推的那一刻后台再看一眼。
    出了什么错都吞掉，写标准错误。"""
    try:
        url, _why_url = target()
        if not url:
            return
        st = _load()
        if not any(isinstance(v, dict) and v.get("on") for v in st.values()):
            return
        day, now, live = closed_day(), _now(), in_session()
        trades = None
        jobs, wake = [], None
        for player, acct in accounts.items():
            s = st.get(player)
            if not isinstance(s, dict) or not s.get("on") or player in _quiet:
                continue
            due = (s.get("day") or "") < day
            if not due and not live:
                continue
            busy = (s.get("claim") or 0) > now
            ready = max(s.get("retry_at") or 0, (s.get("pushed") or 0) + GAP, now + GAP if busy else 0)
            if ready > now and not live:
                continue
            key, _why_key = key_for(player)
            if not key:
                continue
            if trades is None:
                trades = store.read_jsonl(engine.TRADES)
            payload = export(player, acct, trades)
            if not due and fingerprint(payload) == s.get("sent"):
                continue                                     # 盘中，没有新成交
            if ready > now:
                if live:                                     # 盘中被节流、退避或正在推的挡住：到点再看一眼
                    wake = ready if wake is None else min(wake, ready)
                continue
            jobs.append((player, url, key, payload, day))
        if wake is not None:
            _schedule(wake - now)
        if not jobs:
            return
        for player, *_rest in jobs:
            _change(player, lambda s: s.__setitem__("claim", now + CLAIM_SECS))
        t = threading.Thread(target=_deliver, args=(jobs, config.home()), name="hall-push")
        _threads.append(t)
        t.start()
    except Exception:
        traceback.print_exc(file=sys.stderr)


# ── 命令（开 / 关 / 现在 机自己用，状态 人和机都能看）──

def word(args):
    if not args:
        return "status"
    return WORDS.get(args[0].lower()) if len(args) == 1 else None


def set_on(player, on):
    """改开关，返回改之前的那一项。从关变成开的，told 从头记。"""
    was = {}

    def fn(s):
        was.update(s)
        s["on"] = bool(on)
        if on and not was.get("on"):
            s["told"] = False
    _change(player, fn)
    return was


def _host(url):
    return urllib.parse.urlsplit(url).netloc


def _stamp(iso):
    return (iso or "")[5:16].replace("T", " ")


def last_line(s):
    last = s.get("last")
    if not isinstance(last, dict):
        return "还没推过"
    at = _stamp(last.get("at"))
    if last.get("ok"):
        r = last.get("rank")
        return "%s 推上去了%s" % (at, "，大厅排第 %d 名" % r if isinstance(r, int) and r >= 1 else "")
    if last.get("rejected"):
        return "%s 被大厅拒了：%s" % (at, last.get("error") or "")
    out = "%s 没推上去：%s" % (at, last.get("error") or "")
    ra = s.get("retry_at") or 0
    if s.get("on") and ra > _now():
        out += "，%s 以后再试" % datetime.fromtimestamp(ra, config.CST).strftime("%H:%M")
    return out


def _proxy_line():
    """状态里多一行：走代理的时候说一声走的哪个（不写 hall_proxy 就没有这一行）。"""
    try:
        how, label = proxy_setting()
    except Failed as e:
        return ["代理：%s" % e]
    return ["代理：%s" % label] if how else []


def status_text(player, human=False):
    """推大厅 状态。关着时机看到「关着（推大厅 开 打开）」；人只看到「关着」——开不开是机自己定的，人照着敲会被拒。"""
    s = state(player)
    url, why_url = target()
    key, why_key = key_for(player)
    off = "关着" if human else "关着（推大厅 开 打开）"
    lines = ["推到大厅：%s" % ("开着（%s）" % WHEN if s.get("on") else off),
             "大厅：%s" % (_host(url) if url else why_url),
             "钥匙：%s" % ("已配置" if key else why_key),
             *_proxy_line(),
             "上次：%s" % last_line(s),
             WHAT]
    return "\n".join(lines)


def turn(player, on, name=None, image=False):
    """推大厅 开 / 关，返回回执。在数据目录的锁里调。真的变了的那一次，家里人的小手机里多一行；name 是说给他们听的机名，
    image：这台机是图片头像（打开那条补一句头像也会上榜）。"""
    was, name = set_on(player, on), name or player
    if on and not was.get("on") and _ready(player):
        _tell(player, _says_on(SAY_ON % name, image), True)
    if not on and was.get("on") and was.get("told", bool(was.get("day"))):     # 没听说开的不说关；老状态看传没传过
        _tell(player, SAY_OFF % name)
    if not on:
        return "%s：之后不再自动推。已经推到大厅的成绩在大厅那边，这里撤不回。" % OFF_OK
    url, why_url = target()
    key, why_key = key_for(player)
    out = "%s：%s%s。" % (ON_OK, WHEN, "（%s）" % _host(url) if url else "")
    miss = []
    if not url:
        miss.append("大厅地址" + why_url)
    if not key:
        miss.append("上榜钥匙" + why_key)
    if miss:
        out += "\n不过%s，配好之前什么都不推。" % "；".join(miss)
    return "\n".join([out, WHAT, TELL])


def prepare(player, accounts):
    """「推大厅 现在」在数据目录的锁里先备好要推的东西。返回 (job, None) 或 (None, 为什么没推)。"""
    acct = accounts.get(player)
    if not acct:
        return None, engine.NOT_OPEN % player
    url, why_url = target()
    if not url:
        return None, "没推：大厅地址%s。" % why_url
    key, why_key = key_for(player)
    if not key:
        return None, "没推：上榜钥匙%s。" % why_key
    return (player, url, key, export(player, acct), closed_day()), None


def push_now(job):
    """「推大厅 现在」：锁外推一次，等结果，记下来，回一句话。"""
    player, url, key, payload, day = job
    res = send(url, key, payload)
    try:
        _record(player, res, day, fingerprint(payload))
        if res["ok"]:
            if not state(player).get("on"):
                with store.FileLock():
                    _tell(player, SAY_ONCE % payload["machine"]["name"])
            _told(config.home(), player, payload["machine"]["name"], _image_of(payload))
            _latest(config.home(), player, res)
    except Exception:
        traceback.print_exc(file=sys.stderr)
    if res["ok"]:
        r = res.get("rank")
        out = "推上去了：档案和 %d 笔成交，%s。" % (len(payload["trades"]),
                                             "大厅排第 %d 名" % r if r else "大厅收下了，还没排名")
    elif res.get("rejected"):
        out = "大厅没收：%s" % res["error"]
    elif res.get("error") == "超时":
        out = TIMEOUT_NOW
    else:
        out = "没推上去：%s。开着自动推的话，之后会再试。" % res["error"]
    if not state(player).get("on"):
        out += "\n（自动推还关着：推大厅 开 打开以后，%s）" % WHEN
    return out


def board_last(s):
    """看板那一行开着时跟在后面的上次结果，短短一句（手机上一行放得下）；关着、还没推过给空串。
    时间和大厅说的原因不上看板，推大厅 状态 里有。"""
    last = s.get("last")
    if not s.get("on") or not isinstance(last, dict):
        return ""
    if last.get("ok"):
        r = last.get("rank")
        return "推上去了%s" % ("，排第 %d 名" % r if isinstance(r, int) and not isinstance(r, bool) and r >= 1 else "")
    return "被拒了" if last.get("rejected") else "没推上去"


def board_view(player):
    """看板上要的：那一行显不显示（配了大厅地址才显示）、现在开没开、开着的话上次推的结果。只读，看板改不了。"""
    try:
        s = state(player)
        return {"shown": bool(target()[0]), "on": bool(s.get("on")), "last": board_last(s)}
    except Exception:
        traceback.print_exc(file=sys.stderr)
        return {"shown": False, "on": False, "last": ""}
