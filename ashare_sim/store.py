# -*- coding: utf-8 -*-
"""数据文件读写和进程间锁。

几台机各自起一个 MCP 进程，但共用同一个数据目录，所以：
  - 改账户和挂单的操作整体放在一把文件锁里串行执行（交易量很小，简单胜过精巧）；
  - 写文件先写临时文件再原子替换，临时文件名带进程号，互不覆盖；
  - 成交流水只追加，不改写；
  - 账本文件（账户、挂单、钱包）读不出来时报错停下，绝不当成空账本再写回去。
"""
import json
import os
import secrets
import shutil
import time
from datetime import datetime

from . import config

try:
    import fcntl
except ImportError:          # Windows 没有 fcntl，退回 msvcrt
    fcntl = None
    import msvcrt


class CorruptFile(Exception):
    """账本文件读不出来。消息本身就是给人看的说明。"""


def load_json(name, default):
    """读缓存类文件（行情缓存、限频计数等）：坏了就当没有。"""
    return load_json_at(config.path(name), default)


def load_json_at(p, default):
    """同 load_json，但给的是完整路径（数据目录以外，比如几张桌共用的目录）。"""
    if not os.path.exists(p):
        return default
    try:
        with config.open_text(p) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def load_ledger(name, default):
    """读账本文件：不存在返回 default；存在但读不出来（或类型不对）就抛 CorruptFile。

    抛之前把坏文件原样另存一份 <文件>.corrupt.<坏文件的修改时间>，原文件不动。
    同一份坏文件只另存一次。
    """
    p = config.path(name)
    if not os.path.exists(p):
        return default
    try:
        with config.open_text(p) as f:
            obj = json.load(f)
        if isinstance(obj, type(default)):
            return obj
        why = "内容应该是 %s，实际是 %s" % (type(default).__name__, type(obj).__name__)
    except (OSError, ValueError) as e:
        why = "%s: %s" % (type(e).__name__, e)
    saved = ""
    try:
        stamp = datetime.fromtimestamp(os.path.getmtime(p)).strftime("%Y%m%d-%H%M%S")
        bak = "%s.corrupt.%s" % (p, stamp)
        if not os.path.exists(bak):
            shutil.copy2(p, bak)
        saved = "，原样另存了一份 %s" % os.path.basename(bak)
    except OSError:
        pass
    raise CorruptFile("数据文件 %s 读不出来（%s）%s。为了不覆盖你的账本，程序停下了，什么都没改。"
                      "请修好或移走这个文件后再试。" % (p, why, saved))


def save_json(name, obj):
    config.ensure_home()
    p = config.path(name)
    tmp = "%s.tmp.%d" % (p, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    config.replace(tmp, p)


def save_json_at(p, obj):
    """写到完整路径（比如几张桌共用的目录）：临时文件名带进程号和随机串，
    多台机器挂同一个目录、进程号撞上也不会写到同一个临时文件；原子替换，读的人读不到半截。"""
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    tmp = "%s.tmp.%d.%s" % (p, os.getpid(), secrets.token_hex(4))
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
        config.replace(tmp, p)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def append_jsonl(name, rec):
    config.ensure_home()
    with open(config.path(name), "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def read_jsonl(name):
    p = config.path(name)
    if not os.path.exists(p):
        return []
    out = []
    with config.open_text(p) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
    return out


class FileLock:
    """独占文件锁。不可重入：同一进程里不要嵌套拿同一把锁。
    默认锁在数据目录里（name）；给了 path 就锁那个完整路径（比如几张桌共用的目录里的锁）。"""

    def __init__(self, name=".lock", path=None):
        self.name = name
        self.at = path
        self.fh = None

    def __enter__(self):
        if self.at:
            os.makedirs(os.path.dirname(self.at) or ".", exist_ok=True)
            self.fh = open(self.at, "a+")
        else:
            config.ensure_home()
            self.fh = open(config.path(self.name), "a+")
        if fcntl:
            fcntl.flock(self.fh, fcntl.LOCK_EX)
        else:
            while True:
                try:
                    self.fh.seek(0)
                    msvcrt.locking(self.fh.fileno(), msvcrt.LK_LOCK, 1)
                    break
                except OSError:
                    time.sleep(0.05)
        return self

    def __exit__(self, *exc):
        try:
            if fcntl:
                fcntl.flock(self.fh, fcntl.LOCK_UN)
            else:
                self.fh.seek(0)
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            self.fh.close()
