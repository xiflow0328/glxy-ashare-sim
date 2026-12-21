# -*- coding: utf-8 -*-
"""本机看板：只渲染不出门、空状态、转义、Host 校验、令牌、「看到了」等价于命令行、不替机看早报；
纸条在小手机里（test_phone.py），钱包页签只讲钱包：余额、比例、每笔卖出记了多少。"""
import json
import os
import re
import threading
from urllib.parse import urlencode

from ashare_sim import briefing, commands, config, store
from . import loopback_connect
from .test_review import WeekData

import board_server


def human(command, player="alpha"):
    return commands.run(player, command, with_briefing=False, human=True)


def notes():
    return store.load_json("allowance.json", {}).get("notes", [])


class BoardCase(WeekData):
    def page(self, player=None):
        status, html = board_server.page(player, token="tok-test")
        return status, html

    def html(self, player=None):
        """四个页签拼在一起看（内容检查不关心在哪个页签）。"""
        out = []
        for tab in [k for k, _ in board_server.TABS]:
            status, html = board_server.page(player, token="tok-test", tab=tab)
            self.assertEqual(status, 200)
            out.append(html)
        return "\n".join(out)


class TestRender(BoardCase):
    def test_high_day_with_pending_note(self):
        config.configure(allowance_rate=0.1)
        self.feed.set("600000", 10.0)
        self.open()
        self.run_cmd("buy 600000 1000")
        self.close_day("2026-12-07", 10.0, 10.0, 3000.0)
        self.close_day("2026-12-08", 11.0, 10.0, 3030.0)      # 收盘新高 50995：只是徽章，钱包不动
        h = self.html()
        self.assertIn("alpha 的牌桌", h)
        self.assertIn("50,995.00", h)
        self.assertIn("今天创了新高", h)                       # 总资产卡上的走势新高徽章照旧
        self.assertIn('<div class="wallet num">0.00</div>', h)   # 没卖过：钱包 0
        self.assertIn("每天收盘后结，卖出和T赚的 10% 进钱包，亏的也扣 10%", h)
        self.assertNotIn("零花钱", h)
        self.assertIn('name="token" value="tok-test"', h)
        self.assertIn("<svg", h)                              # 折线
        self.assertIn("<th>名称</th>", h)                       # 持仓是一张表
        for col in ("持仓", "成本", "现价", "今日", "市值", "盈亏"):    # 数字列的表头居中在那一列数字上方
            self.assertIn('<th><span class="hcol"><span class="hlab">%s</span>' % col, h)
        # 成本含 5 元佣金：10005 / 1000 = 10.005 → 10.01；浮盈 11000 − 10005 = 995，11 / 10.005 − 1 = 9.9%
        self.assertIn("<td><strong>股票600000</strong></td><td>1000</td><td>10.01</td><td>11.00</td>", h)
        self.assertIn('+995.00<span class="dp">（+9.9%）</span>', h)
        self.assertIn("开户以来 +1.99%", re.sub(r"</?span[^>]*>", "", h))
        self.assertIn("跑赢上证 +0.99%", re.sub(r"</?span[^>]*>", "", h))
        self.assertIn("模拟成绩，不是投资建议", h)

    def test_ordinary_day_flat_no_high(self):
        config.configure(allowance_rate=0.1)
        self.build_week()
        self.at("2026-12-14 10:00")
        self.feed.set("600000", 11.0, prev_close=11.0)
        self.run_cmd("sell 600000 200")
        self.at("2026-12-14 16:00")
        self.feed.set_index("sh000001", 3045.0, 3045.0)
        h = self.html()
        self.assertIn("空仓", h)
        self.assertNotIn("今天创了新高", h)
        self.assertNotIn("今天创新高，进了", h)
        self.assertIn("<td>股票600000</td><td>11.00</td><td>200</td>", h); self.assertIn('<span class="tag sell" title="卖出">S</span>', h)                         # 今日成交（右栏）
        self.assertIn("本周到现在", h)

    def test_no_close_rows_yet(self):
        self.open()
        h = self.html()
        self.assertIn("<svg class=\"chart\"", h)             # 第一天也有线：从开户那个点连到现在
        self.assertNotIn("这里会有一条线", h)
        self.assertIn("空仓", h)
        self.assertIn("今天没有成交", h)

    def test_rate_zero_card(self):
        config.configure(allowance_rate=0)
        self.build_week()
        h = self.html()
        self.assertIn('<div class="wallet off">钱包关着</div>', h)
        self.assertIn('value="0" checked><span>关闭</span>', h)   # 关着也在这里改
        self.assertNotIn("config.json", h)
        self.assertNotIn("看到了", h)
        self.assertNotIn("收到了", h)

    def test_no_accounts(self):
        self.assertIn("还没有机开户", self.html())

    def test_note_text_is_escaped(self):
        config.configure(allowance_rate=0.1)
        self.build_week()
        self.run_cmd('纸条 <script>alert(1)</script>')
        self.run_cmd('纸条 "><img src=x onerror=1>')
        h = self.html() + board_server.page(token="tok-test", view="notes")[1]
        self.assertEqual(h.count("<script"), h.count("<html"))       # 一页只有自己那个静态文件
        self.assertNotIn("<img", h)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", h)

    def test_no_external_links(self):
        config.configure(allowance_rate=0.1)
        self.build_week()
        self.run_cmd("纸条 周末一起看电影吧")
        self.open("beta")
        for h in (self.html(), self.html("beta")):
            for m in re.findall(r"(?:https?:)?//[^\s\"'<>)]*", h):
                self.assertTrue(m.startswith(("http://127.0.0.1", "//127.0.0.1")), m)
            self.assertEqual(h.count("<script"), h.count("<html"))       # 一页只有自己那个静态文件
            self.assertNotIn("<link", h)
            self.assertNotIn("@import", h)
            self.assertNotIn("url(", h)

    def test_player_switch(self):
        self.build_week()
        h = self.html()
        self.assertNotIn("<nav", h)                           # 一台机不出切换
        self.open("beta")
        h = self.html("beta")
        self.assertIn("?player=alpha", h)
        self.assertIn("beta 的牌桌", h)
        self.assertEqual(self.page("nobody")[0], 404)

    def test_board_does_not_mark_briefing_or_eat_notices(self):
        self.feed.set("600000", 10.0)
        self.open()
        self.run_cmd("buy 600000 100 @9")                    # 当天没成交，明天作废，留一条提醒
        self.at("2026-12-08 10:00")
        self.html()
        self.html()
        self.assertNotIn("alpha", store.load_json("briefing_seen.json", {}))
        self.assertIsNotNone(briefing.briefing("alpha", mark=False))
        self.assertIn("已作废", self.run_cmd("orders"))     # 提醒还留给机
        self.assertIn("【早报", commands.run("alpha", "orders"))


class TestServer(BoardCase):
    def setUp(self):
        super().setUp()
        config.configure(allowance_rate=0.1)
        self.build_week()
        self.run_cmd("纸条 周末一起看电影吧")
        self.srv = board_server.make_server(0)
        self.port = self.srv.server_address[1]
        self.t = threading.Thread(target=self.srv.serve_forever, args=(0.05,), daemon=True)
        self.t.start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    def req(self, method="GET", path="/", host=None, body=b"", headers=()):
        s = loopback_connect(self.port)
        host = "127.0.0.1:%d" % self.port if host is None else host
        lines = ["%s %s HTTP/1.0" % (method, path)]
        if host:
            lines.append("Host: " + host)
        if body:
            lines += ["Content-Type: application/x-www-form-urlencoded", "Content-Length: %d" % len(body)]
        lines += list(headers)
        s.sendall(("\r\n".join(lines) + "\r\n\r\n").encode() + body)
        data = b""
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            data += chunk
        s.close()
        head, _, rest = data.partition(b"\r\n\r\n")
        status = int(head.split()[1])
        return status, head.decode("latin-1"), rest.decode("utf-8")

    def post(self, fields, **kw):
        return self.req("POST", "/seen", body=urlencode(fields).encode(), **kw)

    def test_binds_loopback_only(self):
        self.assertEqual(self.srv.server_address[0], "127.0.0.1")

    def test_host_header_checked(self):
        status, head, body = self.req(path="/?player=alpha&tab=holdings")
        self.assertEqual(status, 200)
        self.assertIn("股票600000", body)
        self.assertIn("Content-Security-Policy", head)
        self.assertEqual(self.req(host="localhost:%d" % self.port)[0], 200)
        for bad in ("evil.example", "evil.example:%d" % self.port, "127.0.0.1.evil.example", ""):
            self.assertEqual(self.req(host=bad)[0], 403, bad)

    def test_other_paths_404(self):
        for path in ("/favicon.ico", "/../accounts.json", "/static/x.js", "/received", "/seen"):
            self.assertEqual(self.req(path=path)[0], 404, path)

    def test_post_without_or_with_wrong_token_is_refused(self):
        self.assertEqual(self.post({"player": "alpha", "id": "1"})[0], 403)
        self.assertEqual(self.post({"player": "alpha", "id": "1", "token": "guess"})[0], 403)
        self.assertEqual(self.post({"player": "alpha", "id": "1", "token": self.srv.token},
                                   host="evil.example")[0], 403)
        self.assertFalse(notes()[0].get("seen"))
        # 以前的「收到了」入口没了，带着令牌也一样
        self.assertEqual(self.req("POST", "/received", body=urlencode(
            {"player": "alpha", "id": "1", "token": self.srv.token}).encode())[0], 404)
        self.assertFalse(notes()[0].get("seen"))

    def test_seen_with_token_equals_cli(self):
        status, head, _ = self.post({"player": "alpha", "id": "1", "token": self.srv.token, "tab": "orders"})
        self.assertEqual(status, 303)
        self.assertIn("Location: /?player=alpha&tab=orders", head)   # 回到刚才那个页签
        self.assertTrue(notes()[0]["seen"])
        self.assertIn("已经", human("看到了 1"))              # 跟命令行点的是同一件事
        self.assertNotIn("alpha", store.load_json("briefing_seen.json", {}))
        self.assertEqual([r.get("kind") for r in store.read_jsonl("allowance.jsonl")], ["sell"])   # 12-10 收盘结的一行
        _s, _h, body = self.req(path="/?player=alpha&view=notes")
        self.assertIn("周末一起看电影吧", body)
        self.assertIn("家里人看到了你的纸条", self.run_cmd("position"))

    def test_same_origin_referrer_so_browser_posts_carry_origin(self):
        """Referrer-Policy 是 no-referrer 时，浏览器提交表单带的是 Origin: null，会被 Origin 检查挡掉，
        按钮在真浏览器里点不动。改成 same-origin：本页提交带真 Origin，往外不带来源。"""
        _s, head, body = self.req(path="/?player=alpha&tab=holdings")
        self.assertIn("Referrer-Policy: same-origin", head)
        self.assertIn('<meta name="referrer" content="same-origin">', body)
        self.assertNotIn("no-referrer", head + body)
        fields = {"player": "alpha", "id": "1", "token": self.srv.token}
        self.assertEqual(self.post(fields, headers=["Origin: null"])[0], 403)              # null 照样不认
        self.assertEqual(self.post(fields, headers=["Origin: http://evil.example"])[0], 403)
        self.assertFalse(notes()[0].get("seen"))
        ok = self.post(fields, headers=["Origin: http://127.0.0.1:%d" % self.port])
        self.assertEqual(ok[0], 303)
        self.assertTrue(notes()[0]["seen"])

    def test_seen_post_bad_tab_goes_home(self):
        status, head, _ = self.post({"player": "alpha", "id": "1", "token": self.srv.token, "tab": "x"})
        self.assertEqual(status, 303)
        self.assertIn("Location: /?player=alpha&tab=holdings", head)
        self.assertEqual(self.post({"player": "alpha", "id": "x1", "token": self.srv.token})[0], 400)
        self.assertEqual(self.post({"player": "alpha", "id": "9", "token": self.srv.token})[0], 400)

    def test_seen_leaves_machine_notices_alone(self):
        self.at("2026-12-14 10:00")
        self.feed.set("600000", 11.0, prev_close=11.0)
        self.run_cmd("buy 600000 100 @10")                   # 当天没成交，明天作废，留一条提醒
        self.at("2026-12-15 10:00")
        self.post({"player": "alpha", "id": "1", "token": self.srv.token})
        self.assertTrue(notes()[0]["seen"])
        self.assertIn("已作废", self.run_cmd("orders"))     # 人点「看到了」不把机的提醒吃掉

    def rate_post(self, fields, **kw):
        return self.req("POST", "/allowance_rate", body=urlencode(fields).encode(), **kw)

    def cfg(self):
        p = os.path.join(self.home, "config.json")
        if not os.path.exists(p):
            return None
        with open(p, encoding="utf-8") as f:
            return json.load(f)

    def test_rate_form_shows_current_tier(self):
        _s, _h, body = self.req(path="/?player=alpha&tab=pocket")
        self.assertIn('<div class="sec"><b>钱包</b>每天收盘后结，卖出和T赚的 10% 进钱包，亏的也扣 10%</div>', body)
        self.assertIn('<form method="post" action="/allowance_rate" class="rates"', body)
        self.assertIn('name="token" value="%s"' % self.srv.token, body)
        self.assertEqual(re.findall(r'value="(\d+)" checked', body), ["10"])   # 只亮当前这一档
        for w in ("关闭", "5%", "10%", "20%", "保存"):
            self.assertIn(w, body)
        self.assertNotIn("它", body.split('class="panel"')[1])

    def test_rate_post_refused(self):
        ok = {"player": "alpha", "rate": "20", "token": self.srv.token}
        self.assertEqual(self.rate_post({"player": "alpha", "rate": "20"})[0], 403)          # 缺令牌
        self.assertEqual(self.rate_post(dict(ok, token="guess"))[0], 403)                   # 令牌错
        self.assertEqual(self.rate_post(ok, host="evil.example")[0], 403)                   # Host 不对
        self.assertEqual(self.rate_post(ok, headers=["Origin: http://evil.example"])[0], 403)
        for bad in ("15", "0.2", "20%", "-5", "１０", "", "100", "10 "):
            self.assertEqual(self.rate_post(dict(ok, rate=bad))[0], 400, bad)
        self.assertEqual(self.rate_post(dict(ok, player="a b"))[0], 400)
        big = urlencode(dict(ok, pad="x" * 5000)).encode()
        self.assertEqual(self.req("POST", "/allowance_rate", body=big)[0], 400)            # 超过 4KB
        self.assertIsNone(self.cfg())                                                       # 一个字没写
        self.assertEqual(config.get("allowance_rate"), 0.1)

    def test_rate_saved_to_config_and_shown(self):
        with open(os.path.join(self.home, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"commission_min": 5.0, "自己记的": "留着"}, f, ensure_ascii=False)
        status, head, _ = self.rate_post({"player": "alpha", "rate": "20", "token": self.srv.token})
        self.assertEqual(status, 303)
        self.assertIn("Location: /?player=alpha&tab=pocket", head)
        self.assertEqual(self.cfg(), {"commission_min": 5.0, "自己记的": "留着", "allowance_rate": 0.2})
        self.assertEqual(config.get("allowance_rate"), 0.2)
        _s, _h, body = self.req(path="/?player=alpha&tab=pocket")
        self.assertEqual(re.findall(r'value="(\d+)" checked', body), ["20"])
        self.assertEqual(self.rate_post({"player": "alpha", "rate": "0", "token": self.srv.token})[0], 303)
        self.assertEqual(self.cfg()["allowance_rate"], 0)
        _s, _h, body = self.req(path="/?player=alpha&tab=pocket")
        self.assertIn("钱包关着", body)
        self.assertNotIn("每天收盘后结", body)
        self.assertEqual(re.findall(r'value="(\d+)" checked', body), ["0"])

    def test_rate_change_does_not_redo_booked(self):
        book = lambda: [(r["date"], r["amount"], r["rate"]) for r in store.read_jsonl("allowance.jsonl")
                        if r.get("kind") == "sell"]                                          # noqa: E731
        self.assertEqual(book(), [("2026-12-10", 58.17, 0.1)])   # 12-10 两笔卖出收盘一起结：581.70 → 58.17
        self.at("2026-12-14 10:00")
        self.feed.set("600000", 11.0, prev_close=11.0)
        self.run_cmd("sell 600000 200 @12.5")                # 挂着，还没成交
        self.at("2026-12-14 10:30")
        self.feed.set("600000", 12.5, prev_close=11.0)       # 已经到价，还没人来撮合
        self.assertEqual(self.rate_post({"player": "alpha", "rate": "20", "token": self.srv.token})[0], 303)
        # 改之前到价的那张单按旧比例先成交（那一行记着 0.1），收盘后按它结；之前记过的不重算
        sell = [t for t in store.read_jsonl("trades.jsonl") if t["side"] == "sell"][-1]
        self.assertEqual((sell["date"], sell["wallet_rate"]), ("2026-12-14", 0.1))
        self.assertIn("钱包收盘后结", self.run_cmd("position"))   # 机下次来照样被告知成交了
        self.at("2026-12-14 15:30")
        self.run_cmd("position")
        # 200 × 2.5 − 卖出费 6.25 − 买入佣金 1.0 = 492.75 → 49.28
        self.assertEqual(book(), [("2026-12-10", 58.17, 0.1), ("2026-12-14", 49.28, 0.1)])
        self.assertEqual(store.load_json("allowance.json", {})["players"]["alpha"]["balance"], 107.45)   # 58.17 + 49.28
        _s, _h, body = self.req(path="/?player=alpha&tab=pocket")
        self.assertIn("赚的 20% 进钱包，亏的也扣 20%", body)

    def test_broken_config_is_not_overwritten(self):
        p = os.path.join(self.home, "config.json")
        with open(p, "w", encoding="utf-8") as f:
            f.write("{坏了")
        status, _h, body = self.rate_post({"player": "alpha", "rate": "20", "token": self.srv.token})
        self.assertEqual(status, 400)
        self.assertIn("没改", body)
        with open(p, encoding="utf-8") as f:
            self.assertEqual(f.read(), "{坏了")

    def test_token_is_random_per_start(self):
        other = board_server.make_server(0)
        try:
            self.assertNotEqual(other.token, self.srv.token)
            self.assertGreaterEqual(len(self.srv.token), 32)
        finally:
            other.server_close()


class TestRefresh(BoardCase):
    def test_refreshes_every_minute_only_during_trading(self):
        self.feed.set("600000", 10.0)
        self.at("2026-12-07 09:00")
        self.open()
        self.at("2026-12-07 10:15")
        self.assertIn('<meta http-equiv="refresh" content="60; url=/?player=alpha&amp;tab=holdings">', self.html())
        self.at("2026-12-07 13:45")
        self.assertIn('http-equiv="refresh"', self.html())
        for t in ("2026-12-07 12:00", "2026-12-07 15:30", "2026-12-07 08:30", "2026-12-12 10:00"):
            self.at(t)
            self.assertNotIn('http-equiv="refresh"', self.html(), t)


class TestHeroStats(BoardCase):
    def test_market_value_day_pnl_and_available_cash(self):
        self.feed.set("600000", 10.0)
        self.open()
        self.run_cmd("buy 600000 1000")
        self.run_cmd("buy 600000 100 @9.00")                  # 挂着的买单冻结 900，可用资金要扣掉
        h = self.html()
        self.assertIn('<span class="k">总市值</span>10,000.00', h)
        self.assertRegex(h, r'<span class="k">可用资金</span>39,0\d\d\.\d\d')
        self.assertIn('<span class="k">当日盈亏</span>', h)
        self.feed.set("600000", 11.0)                         # 成本 10000 + 佣金 5 = 10005
        self.assertIn('<td><span class="up">+995.00<span class="dp">（+9.9%）</span></span></td>', self.html())
        self.feed.set("600000", 9.0)                          # 到 9 元那张限价买单也成交：1100 股，成本 10005 + 905 = 10910
        self.assertIn('<td><span class="down">-1,010.00<span class="dp">（-9.3%）</span></span></td>', self.html())   # 9900 − 10910


class TestTabs(BoardCase):
    def test_overview_on_top_tabs_below(self):
        config.configure(allowance_rate=0.1)
        self.build_week()
        self.run_cmd("纸条 周末一起看电影吧")
        for tab in ("holdings", "orders", "pocket", "points"):
            h = board_server.page(token="t", tab=tab)[1]
            self.assertIn("总资产</div>", h)                          # 每个页签上面都是总览
            self.assertIn('class="tab on" href="/?player=alpha&amp;tab=%s"' % tab, h)
            self.assertLess(h.index("总资产</div>"), h.index('class="tabs"'))
        h = self.page()[1]
        self.assertIn('class="tab on" href="/?player=alpha&amp;tab=holdings"', h)   # 默认持仓
        self.assertIn('<span class="hlab">成本</span>', h)
        self.assertNotIn('<span class="dot"', h)                       # 纸条不让页签亮红点
        o = board_server.page(token="t", tab="orders")[1]
        self.assertIn("今日委托", o)
        self.assertIn("本周到现在", o)
        pocket = board_server.page(token="t", tab="pocket")[1].split('class="panel"')[1]
        self.assertNotIn("周末一起看电影吧", pocket)                     # 纸条不在钱包里
        self.assertNotIn("纸条", pocket)
        self.assertIn('tab=holdings" class', board_server.page(token="t", tab="乱写")[1].replace('class="tab on" href="/?player=alpha&amp;tab=holdings"', 'tab=holdings" class'))


class TestDots(BoardCase):
    def test_dot_lights_on_new_activity_and_goes_out_when_viewed(self):
        self.feed.set("600000", 10.0)
        self.open()
        p = lambda tab=None: board_server.page(token="t", tab=tab)[1]
        dot = lambda h, tab: re.search(r'tab=%s">[^<]+<span class="dot"' % tab, h) is not None
        h = p()                                                      # 第一次打开：全当看过，不亮
        self.assertFalse(any(dot(h, t) for t in ("holdings", "orders", "pocket")))
        self.run_cmd("buy 600000 100")                               # 有成交了
        h = p("pocket")
        self.assertTrue(dot(h, "orders"))
        self.assertTrue(dot(h, "holdings"))
        p("orders")                                                  # 看过交易
        h = p("pocket")
        self.assertFalse(dot(h, "orders"))
        self.assertTrue(dot(h, "holdings"))
        self.assertFalse(dot(p("holdings"), "holdings"))              # 正在看的那页不亮
        self.assertFalse(dot(p("pocket"), "holdings"))
        self.assertNotIn("alpha", store.load_json("briefing_seen.json", {}))


class TestRateOnlyForHumans(BoardCase):
    def test_machine_commands_cannot_change_rate(self):
        import mcp_server
        config.configure(allowance_rate=0.1)
        self.build_week()
        tries = ("allowance_rate 0.2", "allowance rate 20", "零花钱 20", "零花钱比例 20", "rate 20",
                 "config allowance_rate 0.2", "set allowance_rate 0.2", "钱包 20", "钱包 比例 20",
                 "wallet 20", "wallet rate 0.2", "钱包比例 20")
        for cmd in tries:
            commands.run("alpha", cmd, with_briefing=False)                    # 机走 trade（human=False）
            mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                               "params": {"name": "trade", "arguments": {"command": cmd}}}, "alpha")
        self.assertFalse(os.path.exists(os.path.join(self.home, "config.json")))
        self.assertEqual(config.get("allowance_rate"), 0.1)
        tools = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, "alpha")
        self.assertNotIn("allowance_rate", json.dumps(tools["result"], ensure_ascii=False))

    def test_turn_on_from_off_on_the_board(self):
        config.configure(allowance_rate=0)
        self.build_week()
        self.assertIn("钱包关着", board_server.page(token="t", tab="pocket")[1])
        self.assertEqual(board_server.set_allowance_rate("10", "alpha"), (True, ""))
        h = board_server.page(token="t", tab="pocket")[1]
        self.assertNotIn("钱包关着", h)
        self.assertEqual(re.findall(r'value="(\d+)" checked', h), ["10"])
        self.assertIn('<div class="wallet num">0.00</div>', h)   # 关着时卖的不补记
        self.assertIn("还没有卖出过", h)
        self.assertEqual(board_server.set_allowance_rate("7", "alpha")[0], False)
        self.assertEqual(config.get("allowance_rate"), 0.1)

    def test_config_file_change_is_picked_up_without_restart(self):
        self.assertEqual(config.get("allowance_rate"), 0.1)   # 默认 10%
        config.save_setting("allowance_rate", 0.05)
        self.assertEqual(config.get("allowance_rate"), 0.05)
        with open(os.path.join(self.home, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"allowance_rate": 0.2, "points_enabled": False}, f)   # 另一个进程 / 手改
        self.assertEqual((config.get("allowance_rate"), config.get("points_enabled")), (0.2, False))


class TestWallet(BoardCase):
    """钱包页签：一行规则、余额大数字、比例、进账记录（日期、名称、这笔盈亏、进钱包）。"""

    def panel(self):
        return board_server.page(token="t", tab="pocket")[1].split('class="panel"')[1]

    def test_wallet_card(self):
        self.build_week()                                     # 12-10：-1.00、+59.17
        self.at("2026-12-14 10:00")
        self.feed.set("600000", 10.0, prev_close=11.0)
        self.run_cmd("sell 600000 100")                       # 1000 − 1000 − 5.5 − 买入佣金 0.5 = −6.00 → −0.60
        self.at("2026-12-14 15:30")                            # 收盘后结
        panel = self.panel()
        self.assertIn('<div class="sec"><b>钱包</b>每天收盘后结，卖出和T赚的 10% 进钱包，亏的也扣 10%</div>', panel)
        self.assertIn('<div class="wallet num">57.57</div>', panel)
        self.assertLess(panel.index('class="wallet num"'), panel.index('class="ratebox"'))   # 比例在余额下面
        self.assertIn('<div class="sec"><b>进账记录</b></div>', panel)
        for col in ("日期", "名称", "这笔盈亏", "进钱包"):
            self.assertIn("<th>%s</th>" % col, panel)
        rows = re.findall(r"<tr><td>(\d\d-\d\d)</td><td>([^<]*)</td><td>(.*?)</td><td>(.*?)</td></tr>", panel)
        self.assertEqual(rows, [                               # 每天每只票一行；12-10 那两笔卖出合成一行 −10.00 + 591.70
            ("12-14", "股票600000 卖出", '<span class="down">-6.00</span>', '<span class="down">-0.60</span>'),
            ("12-10", "股票600000 卖出", '<span class="up">+581.70</span>', '<span class="up">+58.17</span>')])
        for gone in ("零花钱", "创新高", "送", "待收", "纸条", "它", "提醒"):
            self.assertNotIn(gone, panel, gone)

    def test_negative_balance_is_green(self):
        self.feed.set("600000", 10.0)
        self.open()
        self.run_cmd("buy 600000 1000")
        self.at("2026-12-08 10:00")
        self.feed.set("600000", 9.5, prev_close=10.0)
        self.run_cmd("sell 600000 1000")
        self.at("2026-12-08 15:30")
        self.assertIn('<div class="wallet num down">-51.48</div>', self.panel())   # (−500 − 9.75 − 5) × 10%

    def test_empty_and_off(self):
        self.feed.set("600000", 10.0)
        self.open()
        panel = self.panel()
        self.assertIn('<div class="wallet num">0.00</div>', panel)
        self.assertIn("还没有卖出过", panel)
        config.configure(allowance_rate=0)
        panel = self.panel()
        self.assertIn('<div class="wallet off">钱包关着</div>', panel)
        self.assertIn('<form method="post" action="/allowance_rate"', panel)   # 在这里打开
        self.assertNotIn("每天收盘后结", panel)
        self.assertNotIn("进账记录", panel)

    def test_old_rows_have_blank_name_and_pnl(self):
        self.build_week()
        old = [{"player": "alpha", "kind": "high", "date": "2026-12-08", "peak": 50995.0, "rate": 0.1,
                "amount": 99.5, "balance": 99.5, "time": "2026-12-09T09:00:00"},
               {"player": "alpha", "kind": "settle", "week": "2026-11-30", "change": 780.7, "rate": 0.1,
                "amount": 78.07, "balance": 78.07, "time": "2026-12-07T09:00:00"}]
        rows = old + store.read_jsonl("allowance.jsonl")
        os.remove(os.path.join(self.home, "allowance.jsonl"))
        for x in rows:
            store.append_jsonl("allowance.jsonl", x)
        panel = self.panel()
        self.assertIn('<tr><td>12-08</td><td></td><td></td><td><span class="up">+99.50</span></td></tr>', panel)
        self.assertIn('<tr><td>12-07</td><td></td><td></td><td><span class="up">+78.07</span></td></tr>', panel)
        self.assertNotIn("新高", panel)
        self.assertNotIn("旧规则", panel)

    def test_shows_recent_thirty(self):
        self.build_week()
        for i in range(40):
            store.append_jsonl("allowance.jsonl", {"player": "alpha", "kind": "sell", "date": "2026-12-11",
                                                   "code": "600000", "name": "示例%d" % i, "pnl": 1.0,
                                                   "rate": 0.1, "amount": 0.1, "balance": 1.0})
        panel = self.panel()
        self.assertEqual(board_server.PAY_SHOWN, 30)
        self.assertEqual(len(re.findall(r"<tr><td>\d\d-\d\d</td>", panel)), 30)
        self.assertLess(panel.index("示例39"), panel.index("示例38"))   # 新的在上面
        self.assertNotIn("示例9<", panel)

    def test_wallet_dot_on_new_sell(self):
        self.build_week()
        p = lambda tab: board_server.page(token="t", tab=tab)[1]          # noqa: E731
        dot = lambda h: re.search(r'tab=pocket">[^<]+<span class="dot"', h) is not None   # noqa: E731
        self.assertFalse(dot(p("holdings")))
        self.run_cmd("纸条 周末一起看电影吧")
        self.close_day("2026-12-14", 13.0, 11.0, 3000.0)      # 收盘创新高：钱包不动，不亮
        self.assertFalse(dot(p("holdings")))
        self.at("2026-12-15 10:00")
        self.feed.set("600000", 13.0, prev_close=13.0)
        self.run_cmd("sell 600000 100")                       # 卖了一笔：收盘前钱包没动，不亮
        self.assertFalse(dot(p("holdings")))
        self.at("2026-12-15 15:30")                            # 收盘结了：亮
        self.assertTrue(dot(p("holdings")))
        p("pocket")
        self.assertFalse(dot(p("holdings")))

    def test_no_old_name_anywhere_on_the_board(self):
        self.build_week()
        self.run_cmd("纸条 周末一起看电影吧")
        for rate in (0.1, 0):
            config.configure(allowance_rate=rate)
            h = self.html() + board_server.page(token="t", view="notes")[1]
            self.assertNotIn("零花钱", h)
            self.assertNotIn("pocket money", h.lower())


class TestOldNotes(BoardCase):
    def test_legacy_gift_notes_show_once_without_money(self):
        config.configure(allowance_rate=0)
        self.build_week()
        config.configure(allowance_rate=0.1)
        st = {"players": {"alpha": {"base": 50000.0, "peak": 50995.0, "upto": "2026-12-11", "raw": 99.5,
                                    "earned": 99.5, "spent": 40.0, "balance": 59.5}}}
        st["notes"] = [
            {"id": "1", "player": "alpha", "time": "2026-12-09T10:00:00", "item": "一本漫画",
             "amount": 30.0, "status": "待收", "received": None},
            {"id": "2", "player": "alpha", "time": "2026-12-08T10:00:00", "item": "一杯奶茶",
             "amount": 10.0, "status": "已收", "received": "2026-12-08T20:00:00", "told": True}]
        store.save_json("allowance.json", st)
        self.assertIn('<div class="wallet num">59.50</div>', board_server.page(token="t", tab="pocket")[1])   # 余额照旧
        self.assertIn("<i></i></a>", board_server.page(token="t")[1])                       # 待收的那张算没看过
        p = board_server.page(token="t", phone="1")[1].split('class="ph-tl"')[1].split("</div></div>")[0]
        self.assertLess(p.index("一杯奶茶"), p.index("一本漫画"))
        self.assertNotIn("元", p)
        self.assertNotIn("30", p)
        self.assertNotIn("<i></i></a>", board_server.page(token="t")[1])                    # 打开过就都看过了


class TestRateFolded(BoardCase):
    def test_rate_choices_folded_until_opened(self):
        config.configure(allowance_rate=0.1)
        self.feed.set("600000", 10.0)
        self.open()
        h = board_server.page(token="t", tab="pocket")[1]
        self.assertIn('<details class="ratebox"><summary>比例 10% · 改</summary>', h)   # 平时收着
        self.assertNotIn('<details class="ratebox" open', h)
        config.configure(allowance_rate=0)
        self.assertIn("<summary>打开</summary>", board_server.page(token="t", tab="pocket")[1])
