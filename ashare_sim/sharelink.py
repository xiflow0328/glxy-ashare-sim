# -*- coding: utf-8 -*-
"""看板对外模式（board_server.py --share）的「家里人链接」和会话：存在数据目录的 board_share.json 里。

  - 家里人链接是 /f/<令牌>，令牌 32 字节随机；磁盘上只存它的 SHA-256。
  - 点链接、再点一下按钮，发一个会话 cookie（也是 32 字节随机）；磁盘上同样只存哈希，带过期时间，
    最多 SESSIONS_MAX 个，多了挤掉最老的。用着就往后顺延（renew）：离上次续满了 RENEW_SECS 才续一次，
    连着 SESSION_DAYS 天没打开过看板才失效。
  - 换链接（new_link，命令行 --new-link）：新链接的哈希替掉旧的，会话全清——旧链接和已经进来的浏览器一起失效。
    正在跑的看板每次请求都重读一次这个文件（snapshot），换了马上生效，不用重启；
    发会话（new_session）在锁里重新核对令牌：核对完、还没发的当口换了链接，旧令牌也拿不到会话。
  - 表单里的 CSRF 令牌按会话来：拿会话 cookie 做钥匙算一个 HMAC，不另存。
  - 文件读不出来就当没有链接、没有会话（一律不放行），不会因为坏文件放人进来。
  - 写文件在一把小锁里（.board_share.lock），锁里重读再改，原子替换，权限 0600。

猜令牌的限流（Throttle）只在内存里：按来源 IP，FAIL_WINDOW 秒里错满 FAIL_MAX 次，先挡 BLOCK_SECS 秒。
对的令牌不受挡：令牌有 256 位，猜是猜不中的，挡的是刷屏；家里人跟乱猜的人可能从同一个出口（同一个隧道）来。

这个文件不碰 HTTP，也不碰账本。
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time

from . import config, store

FILE = "board_share.json"
LOCK = ".board_share.lock"
SESSION_DAYS = 30
RENEW_SECS = 86400        # 用着就顺延：一天最多写一次盘
SESSIONS_MAX = 50
TOKEN_MAX = 100           # 链接里的令牌、cookie 的值，长过这个的不看
FAIL_MAX = 10
FAIL_WINDOW = 600
BLOCK_SECS = 900
TRACK_MAX = 4096          # 限流最多记这么多个来源，多了先丢最老的


def _hash(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _plausible(s):
    return isinstance(s, str) and 0 < len(s) <= TOKEN_MAX and s.isascii()


def _path():
    return config.path(FILE)


def _load():
    """{"link": 哈希, "made": 时间戳, "sessions": {哈希: {"made", "exp"}}}；没有或坏了回 None。"""
    obj = store.load_json_at(_path(), None)
    if not (isinstance(obj, dict) and isinstance(obj.get("link"), str) and isinstance(obj.get("sessions"), dict)):
        return None
    return obj


def _save(obj):
    config.ensure_home()
    p = _path()
    tmp = "%s.tmp.%d.%s" % (p, os.getpid(), secrets.token_hex(4))
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, indent=1)
        config.replace(tmp, p)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def has_link():
    return _load() is not None


def new_link():
    """生成一条新的家里人链接，返回令牌（只在这一刻有明文）。旧链接、所有会话作废。
    原来有过链接的记一笔 kick：还没告诉大厅把拿老链接进去的人清掉（board_server 的 _kick 说到了才划掉，看板重启也忘不了）。"""
    tok = secrets.token_urlsafe(32)
    with store.FileLock(LOCK):
        book = {"link": _hash(tok), "made": int(time.time()), "sessions": {}}
        if os.path.exists(_path()):
            book["kick"] = True
        _save(book)
    return tok


def snapshot():
    """读一次文件，给 link_ok / session_ok 用（一个请求里只读一次）。没有或坏了是 {}（什么都不放行）。"""
    return _load() or {}


def link_ok(tok, book=None):
    book = snapshot() if book is None else book
    return bool(book and _plausible(tok) and hmac.compare_digest(_hash(tok), book["link"]))


def _live(sessions, now):
    return {k: v for k, v in sessions.items()
            if isinstance(v, dict) and isinstance(v.get("exp"), (int, float)) and v["exp"] > now}


def new_session(tok):
    """拿家里人链接里的令牌换一个新会话，返回 cookie 的值。令牌在锁里核对：不对、刚被换掉、文件坏了都回 None。"""
    raw = secrets.token_urlsafe(32)
    now = time.time()
    with store.FileLock(LOCK):
        book = snapshot()
        if not link_ok(tok, book):
            return None
        live = _live(book["sessions"], now)
        live[_hash(raw)] = {"made": now, "exp": now + SESSION_DAYS * 86400}
        if len(live) > SESSIONS_MAX:
            keep = sorted(live.items(), key=lambda kv: kv[1].get("made") or 0)[-SESSIONS_MAX:]
            live = dict(keep)
        book["sessions"] = live
        _save(book)
    return raw


def session_ok(raw, book=None):
    if not _plausible(raw):
        return False
    book = snapshot() if book is None else book
    if not book:
        return False
    s = book["sessions"].get(_hash(raw))
    return isinstance(s, dict) and isinstance(s.get("exp"), (int, float)) and s["exp"] > time.time()


def renew(raw, book=None):
    """这个会话还用着：到期时刻往后顺延到从现在起 SESSION_DAYS 天。离上次续还不满 RENEW_SECS 的不写盘。
    返回续没续（续了的，cookie 的 Max-Age 也要跟着重发）。锁里重读再改：刚换了链接的救不活。"""
    until = time.time() + SESSION_DAYS * 86400

    def due(b):
        return session_ok(raw, b) and b["sessions"][_hash(raw)]["exp"] < until - RENEW_SECS
    if not due(snapshot() if book is None else book):
        return False
    with store.FileLock(LOCK):
        book = snapshot()
        if not due(book):
            return False
        book["sessions"][_hash(raw)]["exp"] = until
        _save(book)
    return True


def mark():
    """现在这条家里人链接的记号，替人进大厅时带给大厅：换了链接它就变，大厅据此请走老链接进来的人。
    由链接的哈希再算一遍哈希来，推不回链接，也推不回磁盘上存的那个哈希。没有链接是空串。"""
    book = snapshot()
    return _hash("glxy-hall-mark:" + book["link"])[:32] if book else ""


def kicked(told):
    """大厅那边说到了（told 是说的那个记号）：划掉。说的工夫又换了链接的不划，新的那条还没说。"""
    with store.FileLock(LOCK):
        book = snapshot()
        if book.get("kick") and mark() == told:
            del book["kick"]
            _save(book)


def csrf(raw):
    """这个会话的表单令牌：拿 cookie 做钥匙的 HMAC。页面里露出来也推不回 cookie。"""
    mac = hmac.new(raw.encode("utf-8"), b"glxy-board-csrf", hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).decode("ascii").rstrip("=")


class Throttle:
    """按来源记猜错的次数（只在内存里，看板重启就清）。几个线程一起用，自己带锁。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.seen = {}            # 来源 -> [窗口起点, 错了几次, 挡到什么时候]

    def blocked(self, who):
        with self.lock:
            r = self.seen.get(who)
            return bool(r and r[2] > time.time())

    def fail(self, who):
        """记一次猜错。这一次正好把它挡住了就返回 True（好在终端里说一声）。"""
        with self.lock:
            return self._fail(who)

    def _fail(self, who):
        now = time.time()
        r = self.seen.get(who)
        if not r or now - r[0] > FAIL_WINDOW and r[2] <= now:
            r = [now, 0, 0.0]
        r[1] += 1
        just = False
        if r[1] >= FAIL_MAX and r[2] <= now:
            r[2] = now + BLOCK_SECS
            just = True
        self.seen.pop(who, None)
        self.seen[who] = r                      # 挪到最后：dict 按插入顺序，最老的在前面
        while len(self.seen) > TRACK_MAX:
            self.seen.pop(next(iter(self.seen)))
        return just
