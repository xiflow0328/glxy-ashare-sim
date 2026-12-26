# -*- coding: utf-8 -*-
"""运行时配置：数据目录、时钟、行情源和可调参数。

其他模块一律通过这里拿「现在几点」「数据放在哪」「用哪个行情源」。
测试只需要在这里换掉时钟和行情源，就不会碰到真实时间和网络。

数据目录默认 ~/.glxy-sim/，可以用环境变量 ASHARE_SIM_HOME 改。
几张桌想共用一份行情缓存：设环境变量 ASHARE_SIM_SHARED_DIR，或者 config.json 里写 shared_dir（见 shared_dir()；
两个都有时环境变量为准：托管的人说了算）。
目录里可选放一个 config.json 覆盖下面 DEFAULTS 里的任意一项。
托管时设 ASHARE_SIM_LOCKED_CONFIG=1：config.json 里能决定「执行什么代码、写到哪里、往哪儿连」的项（LOCKED_KEYS）一律不认，
只用内置行情源和环境变量给的值（见 locked()）。
托管时再设 ASHARE_SIM_HIDE_PATHS=1：回给机和人的出错文字里不带服务器上的路径，也不叫人去敲命令行（见 hide_paths()）。
config.json 改了（文件变了）下一次取设置时就重新读，几个进程不用重启。
程序自己只写一处：看板上家里人改钱包比例（save_setting），只改那一项，别的原样留着。
推大厅的地址和钥匙（hall_url、hall_key）只由人写进来，程序只读不写。
"""
import contextlib
import contextvars
import json
import os
import time as _time
from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))   # A 股交易时间按北京时间算，跟本机时区无关
ENV_HOME = "ASHARE_SIM_HOME"
ENV_SHARED = "ASHARE_SIM_SHARED_DIR"
ENV_LOCKED = "ASHARE_SIM_LOCKED_CONFIG"
ENV_HIDE = "ASHARE_SIM_HIDE_PATHS"
# 锁定时 config.json 里不认的项：feed、board_feed（自定义行情源 = 执行那个 .py）、shared_dir（写到哪里）、
# extensions（扩展 = 执行代码；本来就只认环境变量 ASHARE_SIM_EXTENSIONS，config.json 里写了也不读，列在这里是把话说死）、
# hall_url（推大厅往哪儿连 = 让服务器往外连一个地址；锁定时只认环境变量 ASHARE_SIM_HALL_URL，见 hall.py）。
# hall_key 不锁：它只会发到上面那个托管方定的地址，每张桌一把，放在各自的 config.json 里
LOCKED_KEYS = ("feed", "board_feed", "shared_dir", "extensions", "hall_url", "hall_proxy")
DEFAULT_HOME = os.path.join("~", ".glxy-sim")

DEFAULTS = {
    "initial_cash": 50000.0,     # 开户本金
    "commission_rate": 0.00025,  # 佣金费率（买卖双向）
    "commission_min": 5.0,       # 单笔最低佣金
    "stamp_tax_rate": 0.0005,    # 印花税，只在卖出时收
    "quote_ttl": 15,             # 行情缓存秒数：几台机同一刻来问，只出一次门
    "quote_max": 20,             # quote 一次最多查几只
    "rate_per_min": 30,          # 每台机每分钟最多几次行情类查询
    "feed": "tencent",           # 行情源，见 feeds/__init__.py；"ths" = 同花顺官方数据（要 key，见下一项）
    "ths_api_key": "",           # feed 是 ths 时用的同花顺 API Key；环境变量 HITHINK_FINANCE_API_KEY 优先。只存在这里，哪儿都不显示
    "board_feed": "tencent",     # 板块 / 概念 / K线 的来源，见 feeds/__init__.py；"off" = 这三个命令不出门
    "players": [],               # 允许的机名；留空表示不限制
    "allowance_rate": 0.1,       # 钱包：每天收盘后，卖出和做T的已实现净盈亏的几成记进钱包（亏的照扣），0 表示关闭（只记账，不碰真钱）
    "plans_enabled": True,       # 约单：机写一条约定（哪天、等什么事、打算怎么做），那天早报提醒、收盘后对一下当天的成交；false 就关掉
    "calendar_enabled": True,    # 日历：机自己往某天记一句（哪天除息、哪天出年报……机自己查、自己写），那天早报提一行，看板日历里看；
                                 # false 就关掉（约单开着的话看板上的日历照样在，只放约单）
    "points_enabled": True,      # 积分：收盘跑赢上证记 1 分、连赢 5 天再加 2 分，每晚 20:00 以后发，机自己拿分换本金（5 分换 1 万、10 分换 6 万）；
                                 # 换来的本金算存款，不算收益。false 就关掉：不结算、不显示、商店不换
    "shared_dir": "",            # 几张桌共用的目录（放行情缓存）；空 = 不共用，缓存在各自的数据目录里
    "hall_url": "",              # 推大厅的大厅地址，只认 https://；空 = 没配置（见 hall.py、docs/hall-protocol.md）
    "hall_key": "",              # 上榜钥匙：一个字符串（这张桌每台机都用它）或 {机名: 钥匙}；只存在这里，哪儿都不显示
    "hall_proxy": None,          # 连大厅走不走代理：不写=直连；"system"=照系统代理；"http://主机:端口"=指定（锁定时不认）
}

CONFIG = "config.json"

_rt = {"home": None, "clock": None, "feed": None, "boards": None, "settings": None, "stamp": None,
       "overrides": {}}
_INJECTED = object()
_hiding = contextvars.ContextVar("ashare_sim_hiding", default=False)      # 见 hiding()


class ConfigError(Exception):
    """config.json 读不出来，不敢写回去。消息本身就是给人看的说明。"""


def home():
    return os.path.expanduser(_rt["home"] or os.environ.get(ENV_HOME) or DEFAULT_HOME)


def path(name):
    return os.path.join(home(), name)


def _flag(name):
    return (os.environ.get(name) or "").strip().lower() in ("1", "true", "yes", "on")


def locked():
    """托管锁：环境变量 ASHARE_SIM_LOCKED_CONFIG 是 1 / true / yes / on。
    开了以后 config.json 里 LOCKED_KEYS 那几项不认（行情源只用内置的，共用目录只认环境变量），
    别的项（本金、费率、钱包比例、机名单……）照常读。"""
    return _flag(ENV_LOCKED)


def hide_paths():
    """托管口径：环境变量 ASHARE_SIM_HIDE_PATHS 是 1 / true / yes / on。开了以后
      - 回给机和人的任何出错文字里都不出现服务器上的路径（数据文件坏了、config.json 读不出来、行情源报错……），
        详情只写标准错误；
      - 「去敲 python3 cli.py …」这类本机口径的提示换成不带命令行的说法（比如「这件事要家里人在看板上做」）。"""
    return _hiding.get() or _flag(ENV_HIDE)


@contextlib.contextmanager
def hiding():
    """这一段里按托管口径说话（同 hide_paths()），只管当前线程：对外的看板跑表单动作时用。"""
    was = _hiding.set(True)
    try:
        yield
    finally:
        _hiding.reset(was)


def shared_dir():
    """几张桌共用的目录（展开 ~ 之后），没设返回 None。环境变量 ASHARE_SIM_SHARED_DIR 优先（托管的人说了算），
    其次 config.json / configure 里的 shared_dir（锁定时 config.json 里的不认）。
    现在只有行情缓存放这里；板块尺子、限频这些还是每桌自己的。"""
    d = (os.environ.get(ENV_SHARED) or "").strip()
    if not d:
        d = get("shared_dir")
        d = d.strip() if isinstance(d, str) else ""
    return os.path.expanduser(d) if d else None


def ensure_home():
    os.makedirs(home(), exist_ok=True)


def now():
    """当前北京时间（带时区）。测试里可以换成假时钟。"""
    t = _rt["clock"]() if _rt["clock"] else datetime.now(CST)
    return t.replace(tzinfo=CST) if t.tzinfo is None else t.astimezone(CST)


def today():
    return now().date()


def today_str():
    return today().isoformat()


def _stamp():
    """config.json 现在的样子（换过文件、改过内容都会变）；没有这个文件是 None。"""
    try:
        st = os.stat(path(CONFIG))
    except OSError:
        return None
    return st.st_ino, st.st_mtime_ns, st.st_size


# Windows 上文件正被别人开着的那一瞬，换掉它、打开它都会被拒（PermissionError）：看板正在读、机正好存盘就会撞上。
# 那是忙，不是坏：等一等再来。别的系统上这个错就是真没权限，不等。
BUSY_WAITS = os.name == "nt"
BUSY_SECS = 3.0


def _patient(act):
    end = _time.monotonic() + BUSY_SECS
    while True:
        try:
            return act()
        except PermissionError:
            if not BUSY_WAITS or _time.monotonic() > end:
                raise
        _time.sleep(0.01)


def open_text(p):
    """打开一个数据文件来读。"""
    return _patient(lambda: open(p, encoding="utf-8"))


def replace(tmp, p):
    """原子替换：写好的临时文件顶上去。"""
    _patient(lambda: os.replace(tmp, p))


def settings():
    stamp = (_stamp(), locked())              # 锁开关变了也重读
    if _rt["settings"] is None or stamp != _rt["stamp"]:
        s = dict(DEFAULTS)
        try:
            with open_text(path(CONFIG)) as f:
                user = json.load(f)
            if isinstance(user, dict):
                skip = LOCKED_KEYS if locked() else ()
                s.update({k: v for k, v in user.items() if k in DEFAULTS and k not in skip})
        except (OSError, ValueError):
            pass
        s.update(_rt["overrides"])
        _rt["settings"], _rt["stamp"] = s, stamp
    return _rt["settings"]


def save_setting(key, value):
    """把一项写回 config.json：别的项（包括不认识的）原样留着，先写临时文件再原子替换。
    config.json 存在但读不出来、或者不是 {...}：抛 ConfigError，什么都不写。
    写完这一项以文件为准（运行时 configure 给过的同名覆盖值去掉）。调用方自己拿锁。"""
    if key not in DEFAULTS:
        raise KeyError("未知配置项：%s" % key)
    ensure_home()
    p = path(CONFIG)
    user = {}
    if os.path.exists(p):
        try:
            with open_text(p) as f:
                user = json.load(f)
        except (OSError, ValueError) as e:
            raise ConfigError("%s 读不出来（%s），为了不覆盖你写的东西，没改。修好后再试。" % (p, e))
        if not isinstance(user, dict):
            raise ConfigError("%s 里应该是 {...}，为了不覆盖你写的东西，没改。" % p)
    user[key] = value
    tmp = "%s.tmp.%d" % (p, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(user, f, ensure_ascii=False, indent=1)
        f.write("\n")
    replace(tmp, p)
    _rt["overrides"].pop(key, None)
    _rt["settings"] = None


def get(key):
    return settings()[key]


def feed():
    if _rt["feed"] is None:
        from .feeds import load_feed
        _rt["feed"] = load_feed(get("feed"))
    return _rt["feed"]


def boards():
    """板块、概念、K线的来源（feeds/base.py 的 BoardSource）；board_feed 是 "off" 时返回 None。
    config.json 里的 board_feed 改了（或锁开关变了）下一次就按新的加载；configure(boards=…) 注入的一直用注入的。"""
    spec = get("board_feed")
    hit = _rt["boards"]
    if hit is None or (hit[0] is not _INJECTED and hit[0] != spec):
        from .feeds import load_board_feed
        hit = _rt["boards"] = (spec, load_board_feed(spec))
    return hit[1]


def player_error(player):
    """机名合法就返回 None，否则返回一句原因。家庭版没有账号体系，机名就是身份。"""
    p = (player or "").strip()
    if not p:
        return "需要机名：MCP 用 --player 指定，命令行写在第一个参数。"
    if len(p) > 32 or any(c.isspace() or c in "|/\\" for c in p):
        return "机名最长 32 个字，不能带空格和 | / \\。"
    allow = get("players")
    if allow and p not in allow:
        return "机名 %s 不在 config.json 的 players 里。" % p
    return None


def configure(home=None, clock=None, feed=None, boards=None, **overrides):
    """改运行时设置。只传要改的项；测试和入口脚本用。"""
    if home is not None:
        _rt["home"] = home
    if clock is not None:
        _rt["clock"] = clock
    if feed is not None:
        _rt["feed"] = feed
    if boards is not None:
        _rt["boards"] = (_INJECTED, boards)
    unknown = set(overrides) - set(DEFAULTS)
    if unknown:
        raise KeyError("未知配置项：%s" % ", ".join(sorted(unknown)))
    _rt["overrides"].update(overrides)
    _rt["settings"] = None


def reset():
    _rt.update(home=None, clock=None, feed=None, boards=None, settings=None, stamp=None, overrides={})
