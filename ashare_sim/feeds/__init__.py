# -*- coding: utf-8 -*-
"""按名字加载行情源。

现价（config.json 的 feed）：
  "tencent"                    默认，腾讯公开行情
  "ths"                        同花顺金融数据服务（官方 API，要 key，见 feeds/ths.py）
  "包名.模块名:类名"            从 Python 路径导入
  "/绝对路径/文件.py:类名"      直接从文件加载

板块、概念、K线（config.json 的 board_feed）：写法同上（但没有 "ths"：同花顺那套接口对不齐这三个命令），另外多一个
  "off"                        不出门：板块 / 概念 / K线 三个命令直接说没开
"""
import importlib
import importlib.util
import os


def _load_class(spec, what):
    if ":" not in spec:
        raise ValueError("%s写成 tencent、ths、模块名:类名 或 /路径/文件.py:类名" % what)
    target, cls_name = spec.rsplit(":", 1)
    if target.endswith(".py"):
        p = os.path.expanduser(target)
        mspec = importlib.util.spec_from_file_location("ashare_sim_user_feed", p)
        mod = importlib.util.module_from_spec(mspec)
        mspec.loader.exec_module(mod)
    else:
        mod = importlib.import_module(target)
    return getattr(mod, cls_name)()


def load_feed(spec):
    spec = (spec or "tencent").strip()
    if spec == "tencent":
        from .tencent import TencentFeed
        return TencentFeed()
    if spec == "ths":
        from .ths import ThsFeed
        return ThsFeed()
    return _load_class(spec, "行情源")


def load_board_feed(spec):
    """板块、概念、K线的来源；"off" 返回 None。"""
    spec = (spec or "tencent").strip()
    if spec == "tencent":
        from .tencent_boards import TencentBoards
        return TencentBoards()
    if spec == "off":
        return None
    if spec == "ths":
        raise ValueError("board_feed 不支持 ths：同花顺只接了现价（feed）。板块 / 概念 / K线写 tencent 或 off")
    return _load_class(spec, "板块来源")
