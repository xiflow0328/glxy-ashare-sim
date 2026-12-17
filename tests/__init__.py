# -*- coding: utf-8 -*-
"""测试一律不打真网络：导入测试包时就把出网的入口换成直接报错。

唯一的例外是 loopback_connect：看板的测试要连自己在 127.0.0.1 上起的临时端口，
只认 127.0.0.1，别的地址照样报错。"""
import socket
import urllib.request

_REAL_CONNECT = socket.socket.connect


class NetworkBlocked(RuntimeError):
    pass


def _blocked(*args, **kwargs):
    raise NetworkBlocked("测试里不许访问网络")


def loopback_connect(port, timeout=5):
    """连本机 127.0.0.1:port，返回已连上的 socket。只给看板测试用。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    _REAL_CONNECT(s, ("127.0.0.1", int(port)))
    return s


urllib.request.urlopen = _blocked
socket.create_connection = _blocked
socket.socket.connect = _blocked
