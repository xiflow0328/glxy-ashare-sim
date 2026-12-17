# -*- coding: utf-8 -*-
"""12/15 换同花顺行情后看到的两处：
1. 开盘前（09:08）同花顺回 3002「数据还没准备好」：持仓估值退回上一个交易日的收盘价（标「盘前，按昨收」），
   不再「这只的行情没拿到」按成本价算；ETF 限价单盘前照样挂上（排队等开盘）。跟腾讯源盘前给昨天那份行情对齐。
2. 名字取不到时（tickers/search 没回）不把代码当名字写死进持仓，下次取到了换回来。
不联网：同花顺出门那一步换成假的（见 test_ths_feed）。"""
from ashare_sim import commands, config, engine
from .test_ths_feed import ETF, KC, SH, ThsCase, err, item, ms


class PreMarket(ThsCase):
    def setUp(self):
        super().setUp()
        config.configure(feed=self.ths)

    def day_one(self):
        """12-07 周一：开户，买一只股票、一只 ETF；收盘后看一眼（行情缓存里留下收盘那一份）。"""
        self.stocks(item("605999.SH", 10.0, 10.0))
        self.funds(item("569999.SH", 1.0, 1.0))
        self.open()
        self.run_cmd("buy %s 100" % SH)
        self.run_cmd("buy %s 1000" % ETF)
        self.at("2026-12-07 15:30")
        close = ms("2026-12-07 15:00:03")
        self.stocks(item("605999.SH", 10.8, 10.0), ts=close)
        self.funds(item("569999.SH", 1.1, 1.0), ts=close)
        self.run_cmd("position")

    def not_ready(self):
        self.http.set("/a-share/prices/snapshot", err(3002, "data not ready"))
        self.http.set("/fund/market/snapshot", err(3002, "data not ready"))
        self.http.set("/a-share-index/prices/snapshot", err(3002, "data not ready"))

    def test_premarket_valuation_falls_back_to_last_close(self):
        self.day_one()
        self.at("2026-12-08 09:08")
        self.not_ready()
        out = commands.run("alpha", "position")                  # 今天第一次来：带早报
        self.assertNotIn("行情没拿到", out)
        self.assertIn("盘前，按昨收", out)
        self.assertIn("现价10.80", out)
        cash = self.acct()["cash"]
        total = cash + 100 * 10.8 + 1000 * 1.1
        self.assertIn("总资产 %s" % engine._m(total), out)

    def test_etf_limit_order_premarket_is_queued(self):
        self.stocks(item("605999.SH", 10.0, 10.0))
        self.open()
        self.at("2026-12-08 09:08")
        self.not_ready()                                         # 这只 ETF 从没问过：缓存里也没有
        out = self.run_cmd("buy %s 1000 @1.050" % ETF)
        self.assertIn("挂单", out)
        self.assertNotIn("没下单", out)
        (o,) = [o for o in self.orders() if o["status"] == "pending"]
        self.assertEqual((o["code"], o["limit"], o["valid_date"]), (ETF, 1.05, "2026-12-08"))
        # 开盘后行情来了：开盘价 1.03 比限价好，按开盘价成交，名字是真名字
        self.at("2026-12-08 09:40")
        self.funds(item("569999.SH", 1.04, 1.0, open=1.03, high=1.05, low=1.02), ts=ms("2026-12-08 09:40:00"))
        out = self.run_cmd("position")
        self.assertIn("示例ETF(%s) 1000股" % ETF, out)

    def test_market_hours_failure_still_refuses(self):
        """盘中行情源出错：照旧不下单、不拿旧价顶（只有开盘前退回昨收）。"""
        self.day_one()
        self.at("2026-12-08 10:00")
        self.not_ready()
        self.assertIn("没下单", self.run_cmd("buy %s 1000 @1.050" % ETF))
        self.assertNotIn("盘前，按昨收", self.run_cmd("position"))

    def test_code_never_saved_as_name_and_heals(self):
        del self._meta[KC]                                       # tickers/search 查不到这只
        self.stocks(item("688999.SH", 50.0, 50.0))
        self.open()
        self.run_cmd("buy %s 200" % KC)
        self.assertNotEqual(self.acct()["positions"][KC]["name"], KC)
        self.assertNotIn("%s(%s)" % (KC, KC), self.run_cmd("position"))
        # 名字取到了：持仓里换回来
        self._meta[KC] = {"thscode": "688999.SH", "ticker": KC, "name": "示例科", "exchange": "SH",
                          "asset_type": "a-share", "currency": "CNY", "list_date": "2020-01-02"}
        self.ths._meta.pop(KC, None)
        self.assertIn("示例科(%s)" % KC, self.run_cmd("position"))
        self.assertEqual(self.acct()["positions"][KC]["name"], "示例科")
        # 之后又没取到：已经记下的真名字不被代码盖掉
        del self._meta[KC]
        self.ths._meta.pop(KC, None)
        self.run_cmd("buy %s 200" % KC)
        self.assertEqual(self.acct()["positions"][KC]["name"], "示例科")
