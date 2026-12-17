# -*- coding: utf-8 -*-
"""接你自己的行情源：示例骨架。

如果你家里已经有别的行情工具（本地服务、券商终端导出、别的数据接口），
照着这个类把两个方法填上，返回 base.py 里约定的字典结构即可。

启用方法：在数据目录的 config.json 里写

    {"feed": "/绝对路径/my_feed.py:MyFeed"}

或者把模块放进 Python 路径，写成 "my_package.my_feed:MyFeed"。

建议：
  - 一次请求批量取多只，别逐只出门；
  - 一定填 time 字段（行情时间），引擎靠它做休市自检和午休单判断；
  - 停牌就把 status 填 "S"，或者让 open 为 0；
  - 整个请求失败就抛异常，不要返回假数据凑数。
"""
from ashare_sim.feeds.base import QuoteSource, make_quote  # noqa: F401


class MyFeed(QuoteSource):
    name = "my-feed"

    def quotes(self, codes):
        # 返回 {代码: make_quote(code=..., name=..., price=..., prev_close=..., open=...,
        #                        high=..., low=..., limit_up=..., limit_down=...,
        #                        status="", time="YYYY-MM-DD HH:MM:SS")}
        raise NotImplementedError("在这里接你自己的行情源")

    def indices(self):
        # 返回 {"sh000001": {"name": "上证指数", "price": ..., "prev_close": ...,
        #                    "change_pct": ..., "time": "..."},
        #       "sz399006": {...}}
        raise NotImplementedError("在这里接你自己的指数行情")
