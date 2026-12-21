#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""给家里人看的看板：一页看懂机今天怎么样、钱包里记了多少；点开小手机看机留的话，递个表情回去。

  python3 board_server.py [--home 数据目录] [--port 8765]
      本机模式（默认）：只绑 127.0.0.1，只在这台电脑上能打开。
  python3 board_server.py --share [--bind 127.0.0.1] [--host 域名 ...] [--trust-proxy] [--new-link]
      对外模式：装在自己的服务器上给家里人在手机上看，只有带着家里人链接进来的浏览器才看得到任何内容
      （见下面「对外模式」）。

按 Ctrl+C 关掉。只用标准库。

页面在服务端直接拼成 HTML，不引任何外部字体图片统计（CSP 也这么限定）；只有一个自己的静态脚本 /board.js（不许内联），没有它页面照样能用。
行情跟 trade 命令走同一个行情源和缓存，看板自己不往外发别的请求。

安全：
  - 只认 Host 是 127.0.0.1 / localhost 的请求（挡 DNS 重绑定），别的一律 403；
  - 写操作只有四个（第四个是档案页签上传图片头像 POST /avatar，见文件末尾）：POST /phone（小手机上递个表情、说一句，走命令 `手机 <表情> [一句话]`）、POST /allowance_rate
    （钱包页签里改钱包比例，走命令 `钱包比例 <档>`）和 POST /seen（纸条「看到了」，页面上已经没有这个按钮，留给升级前打开的页面），
    都要带启动时随机生成、嵌在页面里的令牌（常量时间比较），请求体不超过 4KB；
    带了 Origin 头的还要是本机这个端口（Origin: null 也不认；所以来源策略是 same-origin，
    本页提交才带得上真 Origin）；比例只认那几档，机走 MCP / 命令行都没有改比例的入口；
  - 纸条是机写的，当不可信文本处理：页面里所有数据都做 HTML 转义；
  - 脚本要的两样也是只读的 GET：/board.js（地址带指纹，可以一直存着）、/phone.json（开着的小手机那一段，只认本站来的；
    不撮合、不取行情、不续会话）。别的路径一律 404。

两种模式都一样：
  - 一个连接一个线程，最多 SHARE_CONNS 个，满了新来的当场关掉；读一个请求（请求行＋头＋正文）合计最多 SHARE_READ 秒，
    到点掐断。浏览器留着的、不说话的预连接占不住看板；
  - 渲染和两个表单动作在一把进程内锁里一个一个来，回页面在锁外面（收得慢的浏览器不占锁）；
    排队超过 WORK_WAIT 秒的回 503 一句话；
  - 行情源刚失败过的几秒里，渲染不再出门取价（quotes.board），不让排队的每个请求各等一次超时；机下单取价不受影响。

人打开看板跟在命令行里敲一条给人用的命令一样：先把到期的挂单撮合、补记收盘日线、
收盘后结钱包（这些任何一次调用都会做），然后只读。不算机看过早报，挂单提醒也留给机自己看。
表单都走命令行里那条给人用的命令（commands.run(..., human=True)），两边是同一件事。
打开小手机（?phone=1，或者脚本打开时发的那个 POST）就算看过里面的纸条和海报；浏览器说是别的网站发起的请求（Sec-Fetch-Site）照样画，但不算看过。

对外模式（--share）：
  - 绑 --bind 给的地址（默认 127.0.0.1，放在反向代理 / 隧道后面；也可以 0.0.0.0 直接给局域网）；
  - 家里人链接 /f/<令牌>：GET 只回一张只有一个按钮的确认页（不种 cookie、不写盘，链接预览、预取点不掉它），
    POST 才发会话 cookie（HttpOnly、SameSite=Lax；经 https 来的加 Secure、名字带 __Host- 前缀），303 回看板；
    令牌和会话在数据目录的 board_share.json 里只存哈希（ashare_sim/sharelink.py）；
  - 没有有效会话的请求，看板的任何内容都不给：一律回一张不带信息的 403 短页（HEAD、奇怪的方法也一样）；
  - 没会话的 POST 不读正文；
  - 换了链接，正在办的旧请求也作废：会话在进门时、拿到锁以后（表单动手之前）、页面发出去之前各核一次；
  - 猜令牌限流：按来源，错满 10 次先挡 15 分钟（对的令牌不挡）；
  - 两个写操作的令牌按会话算；Origin 要等于这个请求自己的「协议://Host」；
  - 会话用着就往后顺延 30 天（打开页面时，离上次续满一天才续一次，cookie 跟着重发），连着 30 天没打开才失效；
  - 配了大厅地址和上榜钥匙的，页头「大厅」是一个表单按钮（POST /to_hall，同一套会话、令牌、Origin）：看板的服务端拿钥匙向大厅
    要一张一次性的短时条子（hall.ticket），303 带着它跳到大厅正门，人到了那边就是这家的人。用 POST：它替人去领身份，链接、
    图片、预取都不该点得动它，令牌也不进网址。钥匙不出这台机器；要不到条子就照旧跳到大厅正门。--new-link 换了链接，当场告诉大厅
    清掉拿老链接进去的人（_kick），没说到就记着、看板开着一直试（回 404 的隔一小时试一次，几天都这样就当是老版大厅）。CSP 的 form-action 只多大厅那一个站
    （Chrome 连表单后面的跳转也按它查）；
  - Host 白名单：--host 给的（可多次）＋ 127.0.0.1 / localhost ＋ 绑的地址（绑 0.0.0.0 时任何 IP 写法都认，域名一律要写进 --host），
    防 DNS 重绑定；
  - https 怎么认：只有开了 --trust-proxy 才看 X-Forwarded-Proto（来源 IP 也才看 X-Forwarded-For 最右边那个），
    而且开了以后只认 https：别的 GET / HEAD 回 308 跳到 https（只跳白名单里的域名），POST 回 403，不发 cookie；
    https 的回应带 HSTS。跟非回环的 --bind 一起用不给启动（那样谁都能自己写这两个头）；
  - 日志里令牌一律记成 /f/***（启动时打印的那一次除外），控制字符写成 \\x1b 这样；
    页面不说「只在这台电脑上能打开」，出错页、表单的出错回执不带服务器路径。

这个文件只管 HTTP：Host / Origin 校验、令牌、两个表单动作、对外模式的链接和 cookie。取数和整页在 ashare_sim/pages.py，
样式和拼 HTML 的小部件在 ashare_sim/ui.py（一次性渲染入口 python3 -m ashare_sim.render 也用它们）。

页面布局：总资产卡（左上角是机的头像和名字，点进去是档案页；右上角是小手机，哪个应用有没看过的都亮一个小点）→ 页签。
换页签：别的页签的面板跟着这一页一起画好，放在 <template> 里，脚本点了就换，停下来再照老样子取一次那一页；没有脚本时页签就是链接。
小手机（12/17 起像真手机）：先是主屏，一格一格的应用（ui.APPS，现在是信息、日历、通知），点进去整台手机换成那个应用，左上角「‹」回主屏。
每个应用的图标各亮各的红点，打开那个应用才灭。?phone=home 停在主屏；?phone=1 进信息；?cal=1 进日历（cal=2027-01 看哪个月，
day=2026-12-24 点了哪天）；?phone=notice 进通知。有脚本时点页头图标：有新纸条进信息，没有停在主屏；开、关、换应用、翻月、点日子都不重新加载
（关着时整台手机跟着页面画好放在 <template id="cal"> 里，纸条那块留空等脚本取）；进日历时在后台取一次带 cal=1 的这一页，算看过。
信息：机的纸条、家里人点的表情、收盘后的做T / 清仓海报，按时间排在一起（ashare_sim/phone.py）。
日历：机自己往某天记的事（ashare_sim/datebook.py）和约单，一个月一张格子。
通知：系统自己说的话（推大厅开关、换了新头像、有新版本），新的在上（ashare_sim/notice.py）。
有脚本时新纸条自己冒出来（POST /phone 带 Accept: application/json 的回时间线那一段；两样都空的 = 看到了）；
没有脚本：打开是带 phone=1 的同一页，关上和点遮罩是回原页的链接，发完 303 回到开着的手机。
钱包页签：一行规则、余额、比例，下面是进账记录（每天收盘后每只票「做T」「卖出」各一行，最近 30 行）。
档案页签（?tab=profile）：上半张档案卡（头像、名字、股龄、看好的板块、韭菜宣言、开户日期），下半张成绩；
配了大厅地址（hall_url）的，最底下一行只读的「推到大厅 开着 / 关着」（推不推是机自己定的，看板只给家里人看），
页头右上角多一个「账户 ｜ 大厅」两格开关，「大厅」是指到那个大厅正门的普通链接；
对外模式经 https 打开的，这个链接后面带上看板自己的「协议://域名」（?from=…），填过这个地址的家，大厅那头才画得出回来的开关。
头像存的是数据（表情字符或 144 个格子的颜色编号），在 ui.py 里生成内联 SVG / 文字，读的时候再校验一遍。
图片头像（profile.set_image）：GET /avatar?player=…&v=<指纹前 16 位> 给那张 webp（两种模式都跟页面同一道门：本机模式认 Host，
对外模式要会话），指纹对得上就让浏览器一直存着；页面的 CSP 只多 img-src 'self'。档案页签上家里人能传一张：POST /avatar
（multipart，同一个令牌和 Origin 规矩；正文最多 AVATAR_BODY_MAX，超了 413 不读），走 commands.upload_avatar，跟机敲
「头像 图=…」是同一个函数。
"""
import argparse
import contextlib
import hmac
import io
import ipaddress
import json
import os
import re
import secrets
import socket
import sys
import threading
import time
import traceback
from email import policy as email_policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ashare_sim import commands, config, engine, hall, pages, phone, profile, quotes, sharelink, store, ui  # noqa: E402
from ashare_sim.pages import PAY_SHOWN, refresh  # noqa: E402,F401  （老名字，测试和外面的脚本在用）
from ashare_sim.ui import RATE_CHOICES, TABS  # noqa: E402,F401

HOSTS = ("127.0.0.1", "localhost")
BODY_MAX = 4096
HEADERS = {
    "Content-Security-Policy": ("default-src 'none'; style-src 'unsafe-inline'; img-src 'none'; "
                                "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",      # 不能是 no-referrer：那样浏览器提交表单带 Origin: null，会被下面的 Origin 检查挡掉
    "Cache-Control": "no-store",
}


# 看板那一页多放开两项：脚本只许本站的静态文件（没有内联），fetch 只许本站。别的回应照旧什么脚本都不许
# 图片只许本站的（图片头像走看板自己的 /avatar，不内联）
PAGE_CSP = HEADERS["Content-Security-Policy"].replace("form-action", "script-src 'self'; connect-src 'self'; form-action").replace(
    "img-src 'none'", "img-src 'self'")
SCRIPT, PART = "/board.js", "/phone.json"
AVATAR = "/avatar"                     # GET：这台机的图片头像；POST：家里人上传一张（multipart，带令牌）
AVATAR_BODY_MAX = profile.IMAGE_MAX + 64 * 1024
NO_PART = "手机这次没取到，过一会儿再看。"


def set_allowance_rate(choice, player):
    """看板上家里人改钱包比例。choice 是表单值，先在这里只认 RATE_CHOICES 那几档（原样比，带空格的也不认），
    然后走命令行那条 `钱包比例 <档>`（commands.run(..., human=True)），两边是同一件事：
    同一把锁里先把已经到价的挂单按旧比例撮合入账，再写 config.json。返回 (成没成, 说明)。"""
    if choice not in {v for v, _x, _w in RATE_CHOICES}:
        return False, "比例只能选 关闭 / 5% / 10% / 20%。"
    out = commands.run(player, "钱包比例 " + choice, human=True)
    if out.startswith(commands.WALLET_RATE_OK):
        return True, ""
    return False, out


def send_phone(form, player):
    """小手机上点了个表情 / 发了句话，返回 (跳回哪儿, 没做成的说明)。什么都没写的不发，照样回到开着的手机。"""
    one = lambda k: form.get(k, [""])[0]                             # noqa: E731
    emoji, text = one("emoji"), one("text")
    if emoji and emoji not in phone.EMOJI:
        return None, "提交的内容不对。"
    if emoji or text.strip():
        out = commands.run(player, "手机 %s %s" % (emoji, text), human=True)
        if not out.startswith(phone.SENT):
            return None, out
    tab = one("tab") if one("tab") in dict(TABS) else "holdings"
    hist = pages.hist_params(one("days"), one("q"), one("page")) if one("view") == "history" else None
    return ui.ROOT.here(player, tab, hist, one("view") == "flow") + "&phone=1", ""


def avatar_image(player):
    """(图片 bytes, sha256)：这台机的图片头像；没有这台机、不是图片头像、文件不在了给 None。只读，不拿锁。"""
    if not isinstance(player, str) or config.player_error(player):
        return None
    try:
        acct = store.load_ledger(engine.ACCOUNTS, {}).get(player)
    except store.CorruptFile:
        return None
    path = profile.image_file(acct) if acct else None
    if not path:
        return None
    try:
        with open(path, "rb") as f:
            return f.read(profile.IMAGE_MAX), profile.get(acct)["avatar"]["sha256"]
    except OSError:
        return None


def upload_avatar(form, files, at_table=False):
    """档案页签上家里人传了一张图：走 commands.upload_avatar（跟机敲「头像 图=…」是同一个函数）。返回 (跳回哪儿, 没做成的说明)。"""
    player = form.get("player", [""])[0]
    if config.player_error(player):
        return None, "提交的内容不对。"
    if at_table and not _at_table(player):
        return None, "这张桌上没有这台机。"
    data = files.get("image")
    if not data:
        return None, "没选图片：点「选择文件」挑一张 png / jpg / webp。"
    ok, out = commands.upload_avatar(player, data)
    return (_url(player, "profile"), "") if ok else (None, out)


def _multipart(ctype, raw):
    """multipart/form-data 的正文 → ({字段: [值]}, {文件字段: bytes})；看不懂给 None。"""
    if not ctype.lower().startswith("multipart/form-data") or "boundary=" not in ctype or any(c in ctype for c in "\r\n"):
        return None
    try:
        msg = BytesParser(policy=email_policy.HTTP).parsebytes(
            b"Content-Type: " + ctype.encode("latin-1") + b"\r\n\r\n" + raw)
        if not msg.is_multipart():
            return None
        fields, files = {}, {}
        for part in msg.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if not isinstance(name, str) or name in fields or name in files:
                continue
            data = part.get_payload(decode=True) or b""
            if part.get_filename() is not None:
                files[name] = data
            else:
                fields[name] = [data.decode("utf-8", "replace")]
        return fields, files
    except Exception:
        return None


def page(player=None, token="", tab=None, view=None, days=None, q=None, page=None, **kw):
    """(HTTP 状态码, 整页 HTML)：本机看板这一页。token 是表单里的令牌；其余见 pages.page。"""
    return pages.page(player, token, tab, view, days, q, page, **kw)


def _plain(title, text):
    return ui.plain(title, text)


def _url(player, tab):
    return ui.ROOT.url(player, tab)


# ── 连接和排队（两种模式都用）──

SHARE_READ = 10                        # 读一个请求（请求行＋头＋正文）合计最多几秒，到点掐断
SHARE_SEND = 10                        # 往回发，一次写最多几秒
SHARE_CONNS = 64                       # 同时最多几个连接，满了新来的当场关掉
WORK_WAIT = 8                          # 排队等渲染锁最多几秒，超了回 503
BUSY = "看板这会儿忙不过来，过几秒再刷新一下。"
BUSY_FORM = "看板这会儿忙不过来，刚才点的没记上，过几秒再点一次。"
_WORK = threading.Lock()               # 渲染和两个表单动作一个一个来（数据目录的大锁照旧，管的是别的进程）


class Busy(Exception):
    """等渲染锁等得太久了。"""


@contextlib.contextmanager
def _work():
    if not _WORK.acquire(timeout=WORK_WAIT):
        raise Busy
    try:
        yield
    finally:
        _WORK.release()


# ── 对外模式 ──

LINK = "/f/"
COOKIE = "glxy-board"                  # 明文 http（局域网）时的名字
COOKIE_TLS = "__Host-glxy-board"       # 经 https 来的：浏览器只在 https、Path=/、不带 Domain 时才收这个名字
SHARE_DENY = "要用家里人的链接打开。"
SHARE_SLOW = "试错太多次了，过一会儿再来。"
SHARE_ASK = "点下面的按钮进看板。这个浏览器 %d 天内不用再点。" % sharelink.SESSION_DAYS
SHARE_GO = "进看板"
TO_HALL = "/to_hall"
KICK_LOOK = 5                          # 开着看板时，每几秒看一眼有没有换了链接、还没告诉大厅的（只读一个小文件）
KICK_RETRY = (5, 15, 60, 300)          # 大厅没说到：第 1、2、3、4 次及以后，各等几秒再试
KICK_SLOW = 3600                       # 大厅回 404 / 405（老版大厅，或者反向代理一时没接上）：隔这么久再试
KICK_DAYS = 3                          # 换链接以后这么多天还是 404 / 405，就当那边是老版大厅，没有人可踢
SHARE_COOKIES = 4                      # 同名的 cookie 只看前几个
HSTS = "max-age=31536000"
_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SCRUB = re.compile(r"/f/[^\s\"']*|[A-Za-z0-9_-]{40,}")      # 链接路径，和任何像令牌的一长串


class Share:
    """对外模式的设置。bind：绑哪个 IPv4 地址；hosts：认哪些 Host（域名或「域名:端口」）；
    trust_proxy：认不认反向代理加的 X-Forwarded-Proto / X-Forwarded-For。"""

    def __init__(self, bind="127.0.0.1", hosts=(), trust_proxy=False):
        self.bind = str(ipaddress.IPv4Address(bind))
        self.hosts = [_split_host(h.strip().lower()) for h in hosts if h and h.strip()]
        self.trust_proxy = bool(trust_proxy)
        self.throttle = sharelink.Throttle()


class _TimedReader(io.RawIOBase):
    """从连接里读，到了 until（time.monotonic 的时刻）就超时：每次只等「还剩的时间」，
    一点一点地补字节也拖不长。不另开线程看着。读完把连接的超时拨回 SHARE_SEND，给往回发用。"""

    def __init__(self, sock, until):
        super().__init__()
        self.sock = sock
        self.until = until

    def readable(self):
        return True

    def readinto(self, buf):
        left = self.until - time.monotonic()
        if left <= 0:
            raise socket.timeout("读请求超过总时限")
        self.sock.settimeout(left)
        try:
            return self.sock.recv_into(buf)
        finally:
            self.sock.settimeout(SHARE_SEND)


class BoardServer(ThreadingHTTPServer):
    """看板的服务器（两种模式都用）：一个连接一个（守护）线程，最多 SHARE_CONNS 个，满了新来的当场关掉，不排队。"""
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, *a, **kw):
        self.slots = threading.BoundedSemaphore(SHARE_CONNS)
        super().__init__(*a, **kw)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            return self.shutdown_request(request)
        try:
            super().process_request(request, client_address)
        except BaseException:                                # 线程没起来
            self.slots.release()
            raise

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], ConnectionError):      # 对面先走了不算出错，不刷日志
            super().handle_error(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


def _clean(text):
    """日志里的控制字符写成 \\x1b 这样，别让请求行在终端里动手脚。"""
    return _CTRL.sub(lambda m: "\\x%02x" % ord(m.group(0)), text)


def _safe_path(path):
    """跳转用的路径：一定以一个 / 开头（// 开头的收成一个，不是 / 开头的回首页），控制字符和非 ASCII 写成 %XX。"""
    if not path.startswith("/"):
        return "/"
    return quote("/" + path.lstrip("/\\"), safe="!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~", encoding="latin-1")


def _scrub(text):
    return _SCRUB.sub(lambda m: "/f/***" if m.group(0).startswith(LINK) else "***", text)


def _split_host(h):
    """「名字:端口」拆开，端口没有就是 None。[IPv6] 也拆得开（只是这个看板绑不了 IPv6）。"""
    if h.startswith("["):
        name, _, rest = h.partition("]")
        return name + "]", rest[1:] if rest.startswith(":") else None
    name, _, port = h.partition(":")
    return name, port or None


def _bare(text):
    """不带顶栏的一句话页：没进门的人看不到日期、开没开盘、哪台机。"""
    return ui.doc("看板", '<main><div class="card">%s</div></main>' % ui.e(text))


def _confirm(tok):
    return ui.doc("看板", '<main><div class="card">%s<form method="post" action="%s">'
                        '<button type="submit">%s</button></form></div></main>'
                  % (ui.e(SHARE_ASK), ui.e(LINK + tok), ui.e(SHARE_GO)))


def _norm_origin(o):
    """「协议://名字[:端口]」小写，去掉默认端口（http 80、https 443）。"""
    scheme, _, rest = o.strip().lower().partition("://")
    name, port = _split_host(rest)
    if port == {"http": "80", "https": "443"}.get(scheme):
        port = None
    return "%s://%s%s" % (scheme, name, ":" + port if port else "")


def _at_table(player):
    try:
        return player in store.load_ledger(engine.ACCOUNTS, {})
    except store.CorruptFile:
        return True                                          # 账本坏了：交给命令那边去说


def _act(path, form, at_table=False):
    """做表单要做的那件事，返回 (做成了跳到哪儿, 没做成的说明)。at_table：改比例只认桌上真有的机。"""
    bad = None, "提交的内容不对。"
    player = form.get("player", [""])[0]
    if config.player_error(player):
        return bad
    if path == "/allowance_rate":
        if at_table and not _at_table(player):
            return None, "这张桌上没有这台机。"
        ok, why = set_allowance_rate(form.get("rate", [""])[0], player)
        return (_url(player, "pocket"), "") if ok else (None, why)
    if path == "/phone":
        return send_phone(form, player)
    nid = form.get("id", [""])[0]
    if not (nid.isascii() and nid.isdigit()):
        return bad
    tab = form.get("tab", [""])[0]
    tab = tab if tab in dict(TABS) else "holdings"
    out = commands.run(player, "看到了 " + nid, human=True)          # 跟命令行那条是同一件事
    if "标成看到了" in out or "已经标过看到了" in out:
        return _url(player, tab), ""                                 # 回到刚才那个页签，纸条卡收起来了
    return None, out


# ── HTTP ──

class Handler(BaseHTTPRequestHandler):
    server_version = "board"
    sys_version = ""

    def setup(self):
        self.timeout = SHARE_SEND
        super().setup()
        self.rfile.close()
        self.rfile = io.BufferedReader(_TimedReader(self.connection, time.monotonic() + SHARE_READ))

    def finish(self):
        super().finish()
        # 没读的正文里已经到了的丢掉（不等）：留着就关，有的系统会把刚发的回应一起作废
        try:
            self.connection.settimeout(0)
            for _ in range(4):
                if not self.connection.recv(65536):
                    break
        except OSError:
            pass

    def log_request(self, code="-", size="-"):
        if not (getattr(self, "path", "").startswith(PART) and code == 200):      # 脚本隔几秒问一次，不刷日志；请求行坏了的没有 path
            super().log_request(code, size)

    def log_error(self, fmt, *args):
        if getattr(self.server, "share", None) or not fmt.startswith("Request timed out"):
            super().log_error(fmt, *args)                    # 本机模式：浏览器的预连接到点掐断是常事，不刷日志

    def log_message(self, fmt, *args):
        if getattr(self.server, "verbose", False):          # 家里人链接里的令牌不进日志
            text = fmt % args
            if getattr(self.server, "share", None):
                text = _clean(text)
            sys.stderr.write("%s %s\n" % (self.log_date_time_string(), _scrub(text)))

    def send_error(self, code, message=None, explain=None):
        """对外模式下，坏请求、不认的方法也只回那张短页（带安全头），不回默认的出错页。"""
        if not getattr(self.server, "share", None):
            return super().send_error(code, message, explain)
        self.close_connection = True
        self._send(code, _bare(SHARE_DENY))

    def _send(self, status, body="", extra=None, ctype="text/html; charset=utf-8"):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in {**HEADERS, **(extra or {})}.items():
            self.send_header(k, v)
        if self.server.share and self._https():
            self.send_header("Strict-Transport-Security", HSTS)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _host_ok(self):
        h = (self.headers.get("Host") or "").strip().lower()
        name, _, port = h.partition(":")
        if name not in HOSTS:
            return False
        return not port or port == str(self.server.server_address[1])

    def _origin_ok(self):
        o = self.headers.get("Origin")
        if o is None:
            return True
        port = self.server.server_address[1]
        return o in ("http://127.0.0.1:%d" % port, "http://localhost:%d" % port)

    def _ours(self):
        """这次打开是家里人自己点的吗：浏览器说是站内、或者地址栏 / 书签来的。别的网站发起的（链接、图片）不算；
        不带这个头的（老浏览器、局域网的明文 http）照旧算。"""
        site = self.headers.get("Sec-Fetch-Site")
        return site is None or site.strip().lower() in ("same-origin", "none")

    def _json(self, status, obj):
        self._send(status, json.dumps(obj, ensure_ascii=False), ctype="application/json; charset=utf-8")

    def _for_script(self):
        """这个请求是页面上的脚本发的、要 JSON：手机的两条路。"""
        path = urlsplit(self.path).path
        return path == PART or (path == "/phone" and self.headers.get("Accept") == "application/json")

    def _script(self):
        """页面上的脚本。地址里的指纹对得上就让浏览器一直存着（private：对外模式下没会话的拿不到，中间的缓存也别留）。"""
        fresh = parse_qs(urlsplit(self.path).query).get("v") == [ui.SCRIPT_V]
        self._send(200, ui.SCRIPT, {"Cache-Control": "private, max-age=31536000, immutable"} if fresh else None,
                   "text/javascript; charset=utf-8")

    def _part(self, q, token, sid=None, seen=False, sent=False):
        """开着的小手机那一段（pages.phone_part），给脚本用。只读几个小文件，不排渲染的队；不算「用着」，不续会话。
        q 是查询参数或者表单。sent：刚发过东西——这一段没画出来也别说成没发，脚本马上再来取。"""
        one = lambda k: q.get(k, [None])[0]                # noqa: E731
        try:
            with config.hiding() if sid else contextlib.nullcontext():
                status, d = pages.phone_part(one("player"), token, one("tab"), one("view"), one("days"), one("q"), one("page"),
                                             seen=seen, have=one("v"))
        except Exception:
            traceback.print_exc(file=sys.stderr)
            status, d = (200, {"v": "-", "same": True}) if sent else (500, {"why": NO_PART})
        if sid and not sharelink.session_ok(sid):            # 取的时候换了链接：不给
            return self._deny()
        self._json(status, d)

    def _part_get(self, token, sid=None):
        if not self._ours():
            return self._refuse(403, "只接受从这个看板页面上来取。")
        self._part(parse_qs(urlsplit(self.path).query, keep_blank_values=True), token, sid)

    def _avatar(self, query):
        """GET /avatar?player=…&v=…：这台机的图片头像（对外模式已经过了会话）。v 对得上现在这张就让浏览器一直存着。"""
        q = parse_qs(query)
        got = avatar_image(q.get("player", [None])[0])
        if not got:
            return self._refuse(404, "没有这一页。")
        data, sha = got
        fresh = q.get("v") == [sha[:16]]
        self._send(200, data, {"Cache-Control": "private, max-age=31536000, immutable" if fresh else "no-store"},
                   "image/webp")

    def _refuse(self, status, text):
        if self._for_script():
            return self._json(status, {"why": text})
        self._send(status, ui.plain("看板", text, self.server.share is None))

    def _deny(self, status=403):
        self._send(status, _bare(SHARE_SLOW if status == 429 else SHARE_DENY))

    # 对外模式的几样检查

    def _https(self):
        """代理说这次是从 https 进来的：开了 --trust-proxy，而且 X-Forwarded-Proto 恰好是一个 https。"""
        heads = getattr(self, "headers", None)               # 请求行就坏了的，还没有头
        if not self.server.share.trust_proxy or not heads:
            return False
        return [v.strip().lower() for v in heads.get_all("X-Forwarded-Proto", [])] == ["https"]

    def _share_gate(self):
        """Host 白名单和「只认 https」。放行返回 True；不放行的这里已经回了。"""
        if not self._share_host_ok():
            self._deny()
            return False
        if not self.server.share.trust_proxy or self._https():
            return True
        if self.command == "POST":
            self._deny()
        else:
            name, port = _split_host(self.headers["Host"].strip().lower())
            self._send(308, "", {"Location": "https://%s%s%s" % (name, ":" + port if port else "",
                                                                 _safe_path(self.path))})
        return False

    def _client(self):
        if self.server.share.trust_proxy:
            hops = [x.strip() for x in (self.headers.get("X-Forwarded-For") or "").split(",") if x.strip()]
            if hops:
                return hops[-1][:64]                         # 最右边那个是紧挨着我们的那层代理加的
        return self.client_address[0]

    def _share_host_ok(self):
        sh = self.server.share
        h = (self.headers.get("Host") or "").strip().lower()
        if not h:
            return False
        name, port = _split_host(h)
        mine = str(self.server.server_address[1])
        for n, p in sh.hosts:
            if name == n and (port == p if p else port in (None, mine)):
                return True
        if port not in (None, mine):
            return False
        if name in ("127.0.0.1", "localhost") or name == sh.bind:
            return True
        if sh.bind == "0.0.0.0":                             # 绑了所有网卡：用本机哪个 IP 打开都认（IP 写法不怕重绑定）
            try:
                ipaddress.IPv4Address(name)
                return True
            except ValueError:
                return False
        return False

    def _share_origin_ok(self):
        o = self.headers.get("Origin")
        if o is None:
            return True
        here = "%s://%s" % ("https" if self._https() else "http", (self.headers.get("Host") or "").strip())
        return _norm_origin(o) == _norm_origin(here)

    def _here(self):
        """这次请求自己的「协议://Host」（Host 已经过白名单）。"""
        return _norm_origin("%s://%s" % ("https" if self._https() else "http", self.headers["Host"]))

    def _hall_link(self):
        """页头「大厅」指到哪：经 https 进来、又配了大厅的，正门后面带上看板自己的「协议://Host」（Host 已经过白名单），
        大厅认得出这家才画得出回来的开关；别的给 None，照 pages.page 自己看设置的样子。"""
        front = hall.front() if self._https() else ""
        if not front:
            return None
        return front + "?from=" + quote(self._here(), safe="")

    def _to_hall(self, player, sid):
        """有会话的人点「大厅」：拿这台机的上榜钥匙向大厅要一张条子，带着它跳过去，到了那边就是这家的人。
        要不到（大厅连不上、是旧版、没登记）照旧跳到大厅正门。这里不拿渲染锁：等大厅的时候别人照样看看板。"""
        go = self._hall_link() or hall.front()
        if not go:
            return self._refuse(404, "没有这一页。")
        t = hall.ticket(player, self._here(), sharelink.mark())
        if not sharelink.session_ok(sid):                    # 去要的路上换了链接：不给
            return self._deny()
        if t:
            go += ("&" if "?" in go else "?") + "ticket=" + t
        return self._send(303, "", {"Location": go, "Referrer-Policy": "no-referrer"})

    def _session(self):
        """这个请求带的有效会话 cookie 的值；没有就 None。按这个请求的协议认名字，同名的只看前几个。"""
        want = COOKIE_TLS if self._https() else COOKIE
        pairs = (part.strip().partition("=") for part in (self.headers.get("Cookie") or "").split(";"))
        mine = [v for k, _, v in pairs if k == want][:SHARE_COOKIES]
        if not mine:
            return None
        book = sharelink.snapshot()
        return next((v for v in mine if sharelink.session_ok(v, book)), None)

    def _link(self, tok, post):
        """/f/<令牌>：对的 GET 给确认页，对的 POST 发 cookie；错的记一笔（错太多次的先挡着）。"""
        sh = self.server.share
        if not sharelink.link_ok(tok):
            who = self._client()
            if sh.throttle.blocked(who):
                return self._deny(429)
            if sh.throttle.fail(who) and self.server.verbose:
                sys.stderr.write("%s 有个来源猜家里人链接错了 %d 次，先挡 %d 分钟\n"
                                 % (self.log_date_time_string(), sharelink.FAIL_MAX, sharelink.BLOCK_SECS // 60))
            return self._deny()
        if not post:
            if self._session() is not None:                    # 这个浏览器已经登着：不用再点一次，直接回看板（不发新 cookie）
                return self._send(303, "", {"Location": "/"})
            return self._send(200, _confirm(tok))
        if not self._share_origin_ok():
            return self._deny()
        raw = sharelink.new_session(tok)
        if not raw:
            return self._deny()
        return self._send(303, "", {"Location": "/", "Set-Cookie": self._cookie(raw)})

    def _cookie(self, raw):
        tls = self._https()
        return "%s=%s; Path=/; Max-Age=%d; HttpOnly; SameSite=Lax%s" % (
            COOKIE_TLS if tls else COOKIE, raw, sharelink.SESSION_DAYS * 86400, "; Secure" if tls else "")

    def do_GET(self):
        if self.server.share:
            return self._share_get()
        if not self._host_ok():
            return self._refuse(403, "只接受从这台电脑上打开（127.0.0.1 或 localhost）。")
        u = urlsplit(self.path)
        if u.path == SCRIPT:
            return self._script()
        if u.path == PART:
            return self._part_get(self.server.token)
        if u.path == AVATAR:
            return self._avatar(u.query)
        if u.path != "/":
            return self._refuse(404, "没有这一页。")
        q = parse_qs(u.query, keep_blank_values=True)
        one = lambda k: q.get(k, [None])[0]                # noqa: E731
        try:
            with _work(), quotes.board():
                status, body = page(one("player"), self.server.token, one("tab"),
                                    one("view"), one("days"), one("q"), one("page"), phone=one("phone"),
                                    seen=self._ours(), cal=one("cal"), day=one("day"))
        except Busy:
            status, body = 503, _plain("看板", BUSY)
        except Exception:
            traceback.print_exc(file=sys.stderr)
            status, body = 500, _plain("看板", "看板这次没生成出来，终端里有出错信息。")
        self._send(status, body, {"Content-Security-Policy": PAGE_CSP} if status == 200 else None)

    do_HEAD = do_GET

    def _share_get(self):
        if not self._share_gate():
            return None
        u = urlsplit(self.path)
        if u.path.startswith(LINK):
            return self._link(u.path[len(LINK):], post=False)
        sid = self._session()
        if sid is None:
            return self._deny()
        if u.path == SCRIPT:
            return self._script()
        if u.path == PART:
            return self._part_get(sharelink.csrf(sid), sid)
        if u.path == AVATAR:
            return self._avatar(u.query)
        if u.path != "/":
            return self._refuse(404, "没有这一页。")
        q = parse_qs(u.query, keep_blank_values=True)
        one = lambda k: q.get(k, [None])[0]                # noqa: E731
        try:
            with _work(), quotes.board():
                if not sharelink.session_ok(sid):            # 排队的时候换了链接：不画
                    status, body = 403, _bare(SHARE_DENY)
                else:
                    status, body = page(one("player"), sharelink.csrf(sid), one("tab"), one("view"), one("days"),
                                        one("q"), one("page"), phone=one("phone"), seen=self._ours(),
                                        cal=one("cal"), day=one("day"), local_only_badge=False, error_detail=False,
                                        hall_link=self._hall_link(), hall_post=True)
        except Busy:
            status, body = 503, ui.plain("看板", BUSY, False)
        except Exception:
            traceback.print_exc(file=sys.stderr)
            status, body = 500, ui.plain("看板", "看板这次没生成出来，终端里有出错信息。", False)
        book = sharelink.snapshot()
        if not sharelink.session_ok(sid, book):              # 画的时候换了链接：不发
            return self._deny()
        extra = {"Content-Security-Policy": PAGE_CSP} if status == 200 else {}
        if hall.front() and config.get("hall_key"):          # 「大厅」那格是表单，跳去的那个站要在 form-action 里
            extra["Content-Security-Policy"] = (extra or HEADERS)["Content-Security-Policy"].replace(
                "form-action 'self'", "form-action 'self' " + hall.front()[:-len("/hall/")])
        try:
            if sharelink.renew(sid, book):                   # 用着就往后顺延，cookie 跟着重发
                extra["Set-Cookie"] = self._cookie(sid)
        except OSError:                                      # 写不进去：页面照发，下次再续
            traceback.print_exc(file=sys.stderr)
        self._send(status, body, extra)

    def do_POST(self):
        if self.server.share:
            if not self._share_gate():                       # 这几步拒掉的都不读正文
                return None
            path = urlsplit(self.path).path
            if path.startswith(LINK):
                return self._link(path[len(LINK):], post=True)
            sid = self._session()
            if sid is None:
                return self._deny()
            if not self._share_origin_ok():
                return self._refuse(403, "只接受从这个看板页面上提交。")
            return self._form(path, sharelink.csrf(sid), "页面过期了，刷新一下再点。", sid)
        if not self._host_ok() or not self._origin_ok():
            return self._refuse(403, "只接受从这台电脑上打开的看板提交。")
        return self._form(urlsplit(self.path).path, self.server.token, "页面过期了（看板重启过），刷新一下再点。")

    def _form(self, path, want, stale, sid=None):
        """几个表单动作，对外模式多一个「去大厅」。want 是这一页该带的令牌，stale 是令牌对不上时说的话，sid 是对外模式的会话。"""
        if path not in ("/phone", "/seen", "/allowance_rate", AVATAR) and not (path == TO_HALL and self.server.share):
            return self._refuse(404, "没有这一页。")
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if path == AVATAR and n > AVATAR_BODY_MAX:
            self.close_connection = True                     # 正文不读了
            return self._refuse(413, profile._too_big(n))
        if n < 0 or n > (AVATAR_BODY_MAX if path == AVATAR else BODY_MAX):
            return self._refuse(400, "提交的内容不对。")
        files = {}
        if path == AVATAR:
            got = _multipart(self.headers.get("Content-Type") or "", self.rfile.read(n))
            if got is None:
                return self._refuse(400, "提交的内容不对。")
            form, files = got
            if len(files.get("image") or b"") > profile.IMAGE_MAX:
                return self._refuse(413, profile._too_big(len(files["image"])))
        else:
            form = parse_qs(self.rfile.read(n).decode("utf-8", "replace"))
        token = form.get("token", [""])[0]
        if not token or not hmac.compare_digest(token.encode(), want.encode()):
            return self._refuse(403, stale)
        if path == TO_HALL:
            return self._to_hall(form.get("player", [""])[0], sid)
        live = True
        try:
            with _work():
                if not self.server.share:
                    go, why = upload_avatar(form, files) if path == AVATAR else _act(path, form)
                elif sharelink.session_ok(sid):
                    with config.hiding():                    # 回执里不带服务器上的路径，详情写标准错误
                        go, why = (upload_avatar(form, files, at_table=True) if path == AVATAR
                                   else _act(path, form, at_table=True))
                else:                                        # 排队的时候换了链接：什么都不做
                    live = False
        except Busy:
            if self.server.share and not sharelink.session_ok(sid):
                return self._deny()
            return self._refuse(503, BUSY_FORM)
        except Exception:
            if not self.server.share:
                raise
            traceback.print_exc(file=sys.stderr)
            return self._refuse(500, "这次没做成，终端里有出错信息。")
        if not live:
            return self._deny()
        if go and self._for_script():                        # 脚本发的：把时间线直接给它。手机开着才发得出，跟回到开着的手机一样算看过
            return self._part({**form, "v": [""]}, want, sid, seen=self._ours(),
                              sent=any(x.strip() for k in ("emoji", "text") for x in form.get(k, [])))
        if go:
            return self._send(303, "", {"Location": go})
        return self._refuse(400, why)


def make_server(port=8765, token=None, verbose=False, share=None):
    """share 是 Share(...) 就是对外模式（绑 share.bind），None 是本机模式（只绑 127.0.0.1）。"""
    srv = BoardServer((share.bind if share else "127.0.0.1", port), Handler)
    srv.token = token or secrets.token_urlsafe(32)
    srv.verbose = verbose
    srv.share = share
    return srv


def _kick():
    """换过家里人链接、还没告诉大厅的，告诉它一声（hall.kick）：拿老链接从看板进了大厅的人当场清掉。
    返回 None（没有要说的，或者没配大厅）/ ""（说到了）/ 没说到的原因。不碰渲染锁。"""
    book = sharelink.snapshot()
    if not book.get("kick"):
        return None
    mark = sharelink.mark()
    why = hall.kick(mark)
    if why == hall.NO_DOOR and time.time() - (book.get("made") or 0) > KICK_DAYS * 86400:
        sharelink.kicked(mark)
        return None
    if why == "":
        sharelink.kicked(mark)
    return why


def _kick_loop(stop):
    """看板开着时在后台一直看着：没说到的按 KICK_RETRY 退避重试到说到为止，大厅回 404 / 405 的隔 KICK_SLOW 再试；
    别的进程换了链接没说到的也归这里，等着重试的时候又换了一次的马上说，不接着等。"""
    n, due, told = 0, 0.0, None
    while not stop.wait(min(KICK_LOOK, max(0.01, due - time.monotonic())) if n else KICK_LOOK):
        mark = sharelink.mark()
        if mark != told:
            n, told = 0, mark
        elif n and time.monotonic() < due:
            continue
        try:
            why = _kick()
        except Exception:
            traceback.print_exc(file=sys.stderr)
            why = "出错了"
        if why == "":
            print("大厅那边也踢掉了：拿老链接进去的人都清掉了。")
            sys.stdout.flush()
        n = n + 1 if why else 0
        due = time.monotonic() + (KICK_SLOW if why == hall.NO_DOOR else KICK_RETRY[min(n, len(KICK_RETRY)) - 1]) if n else 0.0


def _links(share, port, tok):
    """启动时打印的家里人链接：写了 --host 的按 --host 拼（信任代理就当 https），没写就按绑的地址。"""
    if share.hosts:
        scheme = "https" if share.trust_proxy else "http"
        return ["%s://%s%s%s%s" % (scheme, n, ":" + p if p else "", LINK, tok) for n, p in share.hosts]
    host = "127.0.0.1" if share.bind == "0.0.0.0" else share.bind
    return ["http://%s:%d%s%s" % (host, port, LINK, tok)]


def main(argv):
    ap = argparse.ArgumentParser(description="给家里人看的看板（默认只在 127.0.0.1；--share 是带链接才打得开的对外模式）")
    ap.add_argument("--home", help="数据目录，默认 ~/.glxy-sim/ 或环境变量 ASHARE_SIM_HOME")
    ap.add_argument("--port", type=int, default=8765, help="端口，默认 8765")
    ap.add_argument("--share", action="store_true", help="对外模式：只有带着家里人链接进来的浏览器才看得到")
    ap.add_argument("--bind", help="对外模式绑哪个地址，默认 127.0.0.1（放在反向代理 / 隧道后面）；局域网直连写 0.0.0.0")
    ap.add_argument("--host", action="append", default=[], help="对外模式认的域名（可写多次，不带端口），比如 board.example.com")
    ap.add_argument("--trust-proxy", action="store_true",
                    help="前面有反向代理 / 隧道：认它加的 X-Forwarded-Proto、X-Forwarded-For，并且只认 https")
    ap.add_argument("--new-link", action="store_true", help="换一条家里人链接：旧链接和已经进来的浏览器全部失效")
    a = ap.parse_args(argv)
    if not a.share and (a.bind or a.host or a.trust_proxy or a.new_link):
        print("--bind、--host、--trust-proxy、--new-link 要跟 --share 一起用。")
        return 2
    if not 1 <= a.port <= 65535:
        print("端口要在 1 到 65535 之间。")
        return 2
    share = None
    if a.share:
        try:
            share = Share(a.bind or "127.0.0.1", a.host, a.trust_proxy)
        except ValueError:
            print("--bind 要写 IPv4 地址，比如 127.0.0.1 或 0.0.0.0。")
            return 2
        if share.trust_proxy and not ipaddress.IPv4Address(share.bind).is_loopback:
            print("--trust-proxy 不能跟 --bind %s 一起用：端口直接对外开着，谁都能绕过代理、自己写一个「我是 https」。\n"
                  "前面有隧道 / 反向代理：去掉 --bind（默认只绑 127.0.0.1），让代理连 127.0.0.1:%d。\n"
                  "只在局域网里直接打开：去掉 --trust-proxy。" % (share.bind, a.port))
            return 2
    if a.home:
        config.configure(home=a.home)
    tok = None
    if share and (a.new_link or not sharelink.has_link()):
        tok = sharelink.new_link()          # 先换链接再开端口：开不了端口时，正在跑的那个看板也马上认新链接
    kick = _kick() if tok else None
    unkicked = ("拿老链接从看板进了大厅的人，大厅那边还没踢掉（%s），看板开着会自己再试，%s。"
                % (kick, "每小时一次，最多试 %d 天" % KICK_DAYS if kick == hall.NO_DOOR else "直到踢掉为止") if kick else "")
    try:
        srv = make_server(a.port, verbose=True, share=share)
    except OSError as ex:
        if tok:
            print("家里人链接（只打印这一次，存好）：\n  " + "\n  ".join(_links(share, a.port, tok)))
        if unkicked:
            print(unkicked)
        print("端口 %d 用不了（%s）。换一个试试：--port %d" % (a.port, ex, a.port + 1))
        return 1
    if share:
        port = srv.server_address[1]
        print("看板开好了（带链接才打得开）：绑在 %s:%d" % (share.bind, port))
        if tok:
            print("家里人链接（只打印这一次，存好；发给家里人，手机上点开就行）：")
            for x in _links(share, port, tok):
                print("  " + x)
            if share.bind == "0.0.0.0" and not share.hosts:
                print("  （家里人在局域网里用时，把 127.0.0.1 换成这台机器的局域网 IP）")
        else:
            print("家里人链接之前生成过（磁盘上只存了哈希，打印不出来）；忘了就加 --new-link 换一条，旧的跟着失效。")
        if unkicked:
            print(unkicked)
        names = [n + (":" + p if p else "") for n, p in share.hosts] + ["127.0.0.1", "localhost"]
        if share.bind not in ("127.0.0.1", "0.0.0.0"):
            names.append(share.bind)
        print("认的地址：%s%s；数据目录 %s；按 Ctrl+C 关掉。" % (
            "、".join(names), "（绑 0.0.0.0：本机任何 IP 也认）" if share.bind == "0.0.0.0" else "", config.home()))
        sys.stdout.flush()
    else:
        print("看板开好了：http://127.0.0.1:%d/" % srv.server_address[1])
        print("只在这台电脑上能打开；数据目录 %s；按 Ctrl+C 关掉。" % config.home())
        sys.stdout.flush()
    stop = threading.Event()
    if share:
        threading.Thread(target=_kick_loop, args=(stop,), name="hall-kick", daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        srv.server_close()
    print("\n看板关了。")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
