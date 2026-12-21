#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""浏览器真走一遍看板的脚本（board.js）：playwright 自带的 headless chromium，全新的临时配置；看板在 127.0.0.1 的临时端口，
假时钟、假行情、临时数据目录，不出门。平时的 unittest 不跑它（要装 playwright）：

  python3 -m tests.e2e_board [--shots 截图目录]
"""
import argparse
import os
import sys
import threading
import time

from playwright.sync_api import sync_playwright

from . import _REAL_CONNECT
import socket
socket.socket.connect = _REAL_CONNECT            # playwright 自己要连本机

from ashare_sim import allowance, commands, store  # noqa: E402
from .test_review import WeekData  # noqa: E402

import board_server  # noqa: E402

PHONE = dict(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True, has_touch=True)
DESK = dict(viewport={"width": 1280, "height": 860})
bad = []


def check(name, ok, why=""):
    print("%s %s %s" % ("ok  " if ok else "FAIL", name, "" if ok else why))
    if not ok:
        bad.append(name)


class Table(WeekData):
    def runTest(self):
        pass


def until(fn, secs=5):
    end = time.time() + secs
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.03)
    return False


def notes_seen():
    return [bool(n["seen"]) for n in allowance.notes("alpha")]


def msgs():
    return [(m["emoji"], m["text"]) for m in store.load_json("phone.json", {}).get("players", {}).get("alpha", [])]


def human(c):
    return commands.run("alpha", c, with_briefing=False, human=True)


class Page:
    """一个标签页：记下整页加载了几次、控制台有没有报错。脚本里的间隔改短，免得等一分钟。"""

    def __init__(self, browser, base, path="/", **ctx):
        self.ctx = browser.new_context(locale="zh-CN", **ctx)
        self.pg, self.base = self.ctx.new_page(), base
        self.loads, self.errors, self.reqs = 0, [], []
        self.pg.on("request", self._req)
        self.pg.on("console", lambda m: self.errors.append(m.text) if m.type == "error" else None)
        self.pg.on("pageerror", lambda ex: self.errors.append(str(ex)))
        self.ctx.route("**/board.js*", self._fast)
        self.pg.goto(base + path)
        self.pg.wait_for_timeout(250)

    def _fast(self, route):
        r = route.fetch()
        js = r.text().replace("OPEN = 10000, SHUT = 60000", "OPEN = 300, SHUT = 500").replace("every * 1000", "every * 10")
        route.fulfill(response=r, body=js)

    def _req(self, r):
        self.reqs.append((r.method, r.url[len(self.base):], r.resource_type))
        if r.resource_type == "document":
            self.loads += 1

    def open(self):
        return self.pg.locator("section.ph").count() == 1 and "ph-by" not in self.pg.locator("section.ph").get_attribute("class")

    def url(self):
        return self.pg.url[len(self.base):]

    def text(self):
        return self.pg.locator(".ph-tl").inner_text()

    def bottom(self):
        return abs(self.pg.evaluate("document.querySelector('.ph-l').scrollTop")) < 2


def phone(b, base, shots):
    human("手机 👍 早")
    commands.run("alpha", "纸条 开着看", with_briefing=False)
    p = Page(b, base, "/?player=alpha&tab=orders", **DESK)
    check("关着：小点亮", p.pg.locator("a.ph-i i").count() == 1)
    check("关着：看看不算看过", False in notes_seen())
    p.pg.click("a.ph-i")
    check("开：立刻有手机", p.open())
    an = p.pg.evaluate("""() => [".ph", ".ph-bg"].map(s => { const c = getComputedStyle(document.querySelector(s));
      return [c.animationName, c.animationDuration, c.animationTimingFunction]; })""")
    check("开：过场跟跨页那套一样", an == [["ph-up", "0.42s", "cubic-bezier(0.22, 1, 0.36, 1)"], ["ph-in", "0.3s", "ease-out"]], an)
    check("开：地址栏跟着变", p.url() == "/?player=alpha&tab=orders&phone=1", p.url())
    check("开：停在最底", p.bottom())
    check("开：小点灭", p.pg.locator("a.ph-i i").count() == 0)
    check("开：算看过", until(lambda: False not in notes_seen()))
    if shots:
        p.pg.wait_for_timeout(500)
        p.pg.screenshot(path=os.path.join(shots, "开着_1280.png"))
    p.pg.keyboard.press("Escape")
    check("Esc：滑下去", "ph-by" in (p.pg.locator("section.ph").get_attribute("class") or ""))
    p.pg.wait_for_timeout(350)
    check("Esc：关上了、地址回来", p.pg.locator(".ph, .ph-bg").count() == 0 and p.url() == "/?player=alpha&tab=orders", p.url())
    for how in ("a.ph-x:visible", "a.ph-bg"):
        p.pg.click("a.ph-i")
        p.pg.wait_for_timeout(450)
        p.pg.click(how, position={"x": 5, "y": 5})
        p.pg.wait_for_timeout(350)
        check("点 %s 关上" % how, p.pg.locator(".ph").count() == 0 and "phone=1" not in p.url())
    n = p.pg.evaluate("history.length")
    for _ in range(3):
        p.pg.click("a.ph-i")
        p.pg.keyboard.press("Escape")
    p.pg.wait_for_timeout(400)
    check("连着开关：历史不越堆越长", p.pg.evaluate("history.length") == n and not p.pg.locator(".ph").count())
    p.pg.click("a.ph-i")
    p.pg.go_back()
    p.pg.wait_for_timeout(350)
    check("返回键：关上", p.pg.locator(".ph").count() == 0 and "phone=1" not in p.url())
    p.pg.go_forward()
    check("前进：又开了", p.open())
    check("没有新的：停在主屏", p.pg.locator(".ph-home").is_visible() and "phone=home" in p.url(), p.url())
    p.pg.click("a.ph-a[data-app='msg']")

    # 发
    p.pg.fill(".ph-w input", "真抠门")
    p.pg.dblclick(".ph-e button[value='🤦']")
    check("发：立刻在时间线最底", p.text().rstrip().endswith("真抠门") and p.bottom(), p.text()[-40:])
    check("发：框清空", p.pg.input_value(".ph-w input") == "")
    check("连点两下只算一次", until(lambda: msgs()[-1] == ("🤦", "真抠门")) and not p.pg.wait_for_timeout(400) and len(msgs()) == 2, msgs())
    p.pg.fill(".ph-w input", "回车发")
    p.pg.press(".ph-w input", "Enter")
    check("回车：只发话", until(lambda: msgs()[-1] == ("", "回车发")), msgs())
    check("回车以后焦点还在框里", p.pg.evaluate("document.activeElement.name") == "text")
    p.pg.wait_for_timeout(300)
    check("时间线里各一条", p.text().count("真抠门") == 1 and p.text().count("回车发") == 1)
    p.pg.evaluate("document.querySelector('.ph-w input').removeAttribute('maxlength')")
    p.pg.fill(".ph-w input", "字" * 41)
    p.pg.click(".ph-in button")
    p.pg.wait_for_selector(".ph-no")
    check("发失败：服务端那句话在手机里", "40 个字以内" in p.pg.inner_text(".ph-no"), p.pg.inner_text(".ph-no"))
    check("发失败：字还在框里、时间线撤下来", p.pg.input_value(".ph-w input") == "字" * 41 and "字字字" not in p.text())
    if shots:
        p.pg.screenshot(path=os.path.join(shots, "发失败_1280.png"))
    p.ctx.route("**/phone", lambda r: r.abort())
    p.pg.fill(".ph-w input", "<b>断网</b>")
    p.pg.click(".ph-e button[value='👍']")
    p.pg.locator(".ph-no", has_text="没发出去").wait_for()
    check("断网：说没发出去、字还在", p.pg.input_value(".ph-w input") == "<b>断网</b>")
    p.ctx.unroute("**/phone")

    # 机写了新纸条
    commands.run("alpha", "纸条 <i>自己</i>冒出来的", with_briefing=False)
    check("开着：新纸条自己冒出来", until(lambda: "<i>自己</i>冒出来的" in p.text()) or p.pg.wait_for_timeout(1), p.text()[-60:])
    check("开着：算看过", until(lambda: False not in notes_seen()))
    check("冒出来时框里的字没动", p.pg.input_value(".ph-w input") == "<b>断网</b>")
    p.pg.evaluate("document.querySelector('.ph-w input').setAttribute('maxlength', '40')")
    p.pg.keyboard.press("Escape")
    p.pg.wait_for_timeout(350)
    commands.run("alpha", "纸条 关着时来的", with_briefing=False)
    p.pg.wait_for_selector("a.ph-i i", state="attached", timeout=4000)
    check("关着：小点自己亮、不算看过", False in notes_seen())
    p.pg.click("a.ph-i")
    check("再开：没发出去的字还在、新的也在", p.pg.input_value(".ph-w input") == "<b>断网</b>" and "关着时来的" in p.text())
    check("全程没重新加载", p.loads == 1, p.loads)
    p.pg.reload()
    p.pg.wait_for_timeout(300)
    check("刷新：还开着", p.open() and "phone=1" in p.url())
    p.pg.click("a.ph-x:visible")
    p.pg.wait_for_timeout(350)
    check("刷新后再关：地址去掉 phone", not p.pg.locator(".ph").count() and "phone=1" not in p.url())
    check("控制台干净", not [x for x in p.errors if "400" not in x and "ERR_FAILED" not in x], p.errors)
    p.ctx.close()


SHOT = """() => { const r = s => { const x = document.querySelector(s).getBoundingClientRect(); return [x.x, x.y, x.width, x.height]; };
  return {hero: r('main>.hero'), bar: r('main>.tabs'), y: scrollY}; }"""


def tabs(b, base, shots, name, **ctx):
    """换页签、面板里的链接：不重新加载，总资产那张卡同一个节点、一像素不动。"""
    p = Page(b, base, "/?player=alpha&tab=holdings", **ctx)
    pg = p.pg
    on = lambda: pg.inner_text(".tabs a.on").strip()                                            # noqa: E731
    body = lambda: pg.inner_text("main>.panel")                                                 # noqa: E731
    pg.evaluate("document.querySelector('main>.hero').mine = 1; scrollTo(0, 260)")
    was = pg.evaluate(SHOT)
    words = {"交易": "今日委托", "钱包": "进账记录", "积分": "商店", "档案": "操盘手档案", "持仓": "示例"}
    for tab, key in (("orders", "交易"), ("pocket", "钱包"), ("points", "积分"), ("profile", "档案"), ("orders", "交易")):
        # 点下去的同一刻就看：不等网络
        got = pg.evaluate("""(t) => { const a = [...document.querySelectorAll('.tabs a')].find(x => x.href.endsWith('tab=' + t)); a.click();
          return [document.querySelector('main>.panel').innerText, document.querySelector('.tabs a.on').innerText, location.search]; }""", tab)
        check("%s：点「%s」当场就换、地址跟着变" % (name, key), words[key] in got[0] and key in got[1] and got[2].endswith("tab=" + tab), got[1:])
        now = pg.evaluate(SHOT)
        check("%s：「%s」滚动、总资产卡、页签条一像素不动" % (name, key), now == was, (was, now))
    icon = pg.get_attribute("a.ph-i", "href")
    check(name + "：图标的链接指向当前页签", icon == "/?player=alpha&tab=orders&phone=1", icon)
    n = len([r for r in p.reqs if r[1].startswith("/?")])
    check(name + "：一路点过去只取停下来那一页", until(lambda: not pg.wait_for_timeout(50) and any("tab=orders" in r[1] for r in p.reqs[1:]))
          and not any("tab=pocket" in r[1] or "tab=points" in r[1] for r in p.reqs), p.reqs)
    check(name + "：取回来以后卡还是那一张", pg.evaluate("document.querySelector('main>.hero').mine") == 1 and pg.evaluate(SHOT) == was, n)
    pg.go_back()
    check(name + "：返回退到上一个页签", on() == "档案" and "操盘手档案" in body(), on())
    pg.go_back()
    pg.go_back()
    check(name + "：再退两下", on() == "钱包" and p.url().endswith("tab=pocket"), on())
    pg.go_forward()
    check(name + "：前进", on().startswith("积分"), on())
    pg.click(".tabs a:has-text('交易')")
    pg.click("a.ph-i")
    check(name + "：换了页签再开手机，地址对（没有新的停在主屏）", p.open() and p.url() == "/?player=alpha&tab=orders&phone=home",
          p.url())
    pg.go_back()
    pg.wait_for_timeout(350)
    check(name + "：关上手机还在这个页签", on() == "交易" and not pg.locator(".ph").count())
    # 面板里的链接
    pg.click("a:has-text('历史成交 →')")
    pg.wait_for_selector("form.search")
    check(name + "：历史成交", "view=history" in p.url())
    pg.click(".seg a:has-text('全部')")
    pg.wait_for_selector(".seg a.on:has-text('全部')")
    pg.fill(".search input[type=search]", "没有这只")
    pg.click(".search button")
    pg.wait_for_selector(".act")
    check(name + "：搜索", "没有找到" in body() and "q=%E6%B2%A1" in p.url(), p.url())
    pg.go_back()
    pg.wait_for_selector("table.hist")
    check(name + "：退回没搜的那一页", "days=all" in p.url() and "q=" not in p.url())
    pg.click("a:has-text('← 回到今天')")
    check(name + "：回到今天", "今日委托" in body())
    pg.click("a.who")
    check(name + "：点名字到档案", on() == "档案")
    if shots:
        pg.wait_for_timeout(600)
        pg.screenshot(path=os.path.join(shots, "档案_%s.png" % name))
    check(name + "：全程没重新加载", p.loads == 1, p.loads)
    pg.wait_for_timeout(900)
    check(name + "：自刷不把页签弄回去", on() == "档案" and p.url().endswith("tab=profile"))
    pg.reload()
    check(name + "：刷新停在当前页签", on() == "档案")
    pg.click(".tabs a:has-text('钱包')")
    pg.click(".ratebox summary")
    pg.click(".rates label:has-text('20%')")
    pg.wait_for_timeout(700)
    check(name + "：正在改比例，自刷不收起来", pg.locator(".ratebox[open]").count() == 1 and pg.is_checked(".rates input[value='20']"))
    pg.click(".rates button")
    pg.wait_for_timeout(300)
    check(name + "：比例照旧整页提交", "比例 20%" in body() and p.loads == 4, p.loads)               # 刷新、提交、跳回来
    check(name + "：控制台干净", not p.errors, p.errors)
    human("钱包比例 10%")
    p.ctx.close()


def tabs_fail(b, base):
    """点过去那一页没取到：页签照样换了；没有现成面板的（历史成交）老老实实打开它。"""
    p = Page(b, base, "/?player=alpha&tab=orders", **DESK)
    p.ctx.route("**/?player=*", lambda r: r.abort() if r.request.resource_type == "fetch" else r.fallback())
    p.pg.click(".tabs a:has-text('档案')")
    p.pg.wait_for_timeout(600)
    check("取不到：页签照样换", "操盘手档案" in p.pg.inner_text("main>.panel") and p.loads == 1)
    p.pg.click(".tabs a:has-text('交易')")
    p.pg.click("a:has-text('历史成交 →')")
    p.pg.wait_for_selector("form.search")
    check("取不到：历史成交退回整页打开", p.loads == 2, p.loads)
    p.ctx.close()


def refresh(b, base, t):
    """盘中自刷（改成 0.6 秒一次）：开着手机、打着字，别的照换。"""
    p = Page(b, base, "/?player=alpha&tab=holdings", **DESK)
    p.pg.click("a.ph-i")
    p.pg.click("a.ph-a[data-app='msg']")
    p.pg.fill(".ph-w input", "打到一半")
    was = p.pg.inner_text("main>.hero .big")
    t.feed.set("600000", 12.5, prev_close=11.0)
    check("自刷：数变了", until(lambda: not p.pg.wait_for_timeout(50) and p.pg.inner_text("main>.hero .big") != was), was)
    check("自刷：手机、字、地址都在", p.open() and p.pg.input_value(".ph-w input") == "打到一半" and "phone=1" in p.url())
    check("自刷：没重新加载", p.loads == 1, p.loads)
    p.pg.evaluate("Object.defineProperty(document, 'hidden', {value: true, configurable: true})")
    p.pg.wait_for_timeout(700)
    n = len(p.reqs)
    p.pg.wait_for_timeout(1500)
    check("页面不可见：不问", len(p.reqs) == n, p.reqs[n:])
    p.pg.evaluate("delete document.hidden; document.dispatchEvent(new Event('visibilitychange'))")
    check("切回来：马上问", until(lambda: not p.pg.wait_for_timeout(50) and len(p.reqs) > n))
    p.ctx.close()
    t.feed.set("600000", 11.0, prev_close=11.0)


def still(b, base):
    p = Page(b, base, reduced_motion="reduce", **DESK)
    p.pg.click("a.ph-i")
    check("减少动画：不滑", p.pg.evaluate("getComputedStyle(document.querySelector('.ph')).animationName") == "none")
    p.pg.keyboard.press("Escape")
    p.pg.wait_for_timeout(60)
    check("减少动画：马上关", p.pg.locator(".ph").count() == 0)
    p.ctx.close()


def mobile(b, base, shots):
    p = Page(b, base, "/?player=alpha&tab=pocket", **PHONE)
    p.pg.tap("a.ph-i")
    p.pg.wait_for_timeout(500)
    box = p.pg.locator("section.ph").bounding_box()
    check("手机上：在屏幕里", box["x"] >= 0 and box["x"] + box["width"] <= 390 and box["y"] + box["height"] <= 844, box)
    check("手机上：安全区报得出来", "viewport-fit=cover" in p.pg.get_attribute("meta[name=viewport]", "content"))
    if shots:
        p.pg.screenshot(path=os.path.join(shots, "开着_390.png"))
    p.pg.go_back()
    p.pg.wait_for_timeout(350)
    check("手机上：返回关上", p.pg.locator(".ph").count() == 0)
    check("手机上：viewport 还原", "cover" not in p.pg.get_attribute("meta[name=viewport]", "content"))
    p.ctx.close()


SHOT_NAME = "截图_1217_小手机分组_%s.png"
VIS = ".ph-app:not([hidden]) .ca-mo:not([hidden])"         # 露着的那个月


def calendar(b, base, t, shots):
    """小手机的主屏和应用（12/17）：页头只有小手机；点开是主屏（信息、日历两格），点进去整台手机换成那个应用，「‹」回主屏。
    日历：本月两条日历（一条过去的直接写进数据）、一条以后的约单、一条已经对过成交的约单；跨元旦那个月看休市变灰。
    开、关、换应用、翻月、点日子都不重新加载；换应用手机一样大；七列等宽、每格数字的位置一样；手机 390 / 360 不横滑；没脚本也能用。"""
    from ashare_sim import datebook, plans
    Page(b, base, "/?player=alpha&tab=orders&phone=1", **DESK).ctx.close()      # 前面几节留下的纸条看过；日历第一次打开不亮
    t.run_cmd("约单 12-18 美光财报后 高开不追，回踩接 200 股")
    t.run_cmd("日历 12-24 长江电力除息")
    t.run_cmd("日历 1-15 澜起年报预告")
    st = store.load_json(plans.FILE, {})
    st["list"].append({"id": str(st["next"]), "player": "alpha", "date": "2026-12-10", "due": "2026-12-10",
                       "event": "周四缩量", "plan": "放量跌破就减一半", "made": "2026-12-09T20:00:00+08:00", "status": "open",
                       "checked": True, "facts": ["当天：卖 示例甲(600000) 100 股"], "told": True, "words": "减了，比想的早"})
    st["next"] += 1
    store.save_json(plans.FILE, st)
    st = store.load_json(datebook.FILE, {})
    st["list"].append({"id": str(st["next"]), "player": "alpha", "date": "2026-12-03", "text": "工商银行分红到账",
                       "made": "2026-12-01T10:00:00+08:00", "status": "open"})
    st["next"] += 1
    store.save_json(datebook.FILE, st)
    size = """() => { const r = document.querySelector("section.ph").getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; }"""

    p = Page(b, base, "/?player=alpha&tab=orders", **DESK)
    main = p.pg.inner_text("main")
    check("日历：交易页没有约单了", "约单" not in main and "美光财报后" not in main and "今日委托" in main)
    check("页头只有小手机", p.pg.locator("main a.ca-i").count() == 0 and p.pg.locator("main a.ph-i").count() == 1)
    check("只有日历有新的：页头小手机亮小点", p.pg.locator("a.ph-i i").count() == 1)
    loads = p.loads
    p.pg.click("a.ph-i")
    p.pg.wait_for_timeout(500)
    check("没有新纸条：停在主屏", p.pg.locator(".ph-home").is_visible() and p.url().endswith("&phone=home"), p.url())
    an = p.pg.evaluate("""() => [".ph", ".ph-bg"].map(s => { const c = getComputedStyle(document.querySelector(s));
                           return [c.animationName, c.animationDuration]; })""")
    check("主屏：过场照旧", an == [["ph-up", "0.42s"], ["ph-in", "0.3s"]], an)
    apps = p.pg.evaluate("""() => [...document.querySelectorAll(".ph-home a.ph-a")].map(a => [a.dataset.app, a.innerText.trim(),
                           !!a.querySelector("i"), a.getBoundingClientRect().width])""")
    print("    主屏：%s" % apps)
    check("主屏：信息、日历、通知三格，日历亮小点",
          [x[:3] for x in apps] == [["msg", "信息", False], ["cal", "日历", True], ["notice", "通知", False]], apps)
    grid = p.pg.evaluate("""() => getComputedStyle(document.querySelector(".ph-ap")).gridTemplateColumns""")
    check("主屏：四列（留着以后加的位置）", len(grid.split()) == 4, grid)
    s0 = p.pg.evaluate(size)
    check("盒子跟原来的小手机一个尺寸", s0[2:] == [306, 544], s0)
    if shots:
        p.pg.screenshot(path=os.path.join(shots, SHOT_NAME % "电脑_主屏"))
    p.pg.click("a.ph-a[data-app='cal']")
    p.pg.wait_for_timeout(300)
    check("进日历：没重新加载、地址跟着变", p.pg.locator(".ph-app[data-app='cal']").is_visible() and p.loads == loads
          and p.url().endswith("&cal=1") and not p.pg.locator(".ph-home").is_visible(), (p.loads, p.url()))
    check("进日历：一样大", p.pg.evaluate(size) == s0, p.pg.evaluate(size))
    check("进日历：日历那格小点灭、页头也不亮", p.pg.locator(".ph-a[data-app='cal'] i").count() == 0)
    check("进日历：服务端记成看过", until(lambda: store.load_json("board_seen.json", {}).get("alpha", {}).get("cal")
                                           == list(datebook.last_ids("alpha"))))
    m = p.pg.evaluate("""(vis) => { const mo = document.querySelector(vis),
          cells = [...mo.querySelectorAll(".ca-ds > *")], heads = [...mo.querySelectorAll(".ca-w span")];
          const w = x => Math.round(x.getBoundingClientRect().width * 100) / 100;
          const off = [...mo.querySelectorAll(".ca-d b")].map(b => { const r = b.getBoundingClientRect(),
                c = b.parentNode.getBoundingClientRect(); return [Math.round((r.left + r.width / 2 - c.left - c.width / 2) * 100) / 100,
                Math.round((r.top - c.top) * 100) / 100]; });
          const rows = [...mo.querySelectorAll(".ca-l .ca-dt")].map(x => Math.round(x.getBoundingClientRect().left * 100) / 100);
          return {cells: [...new Set(cells.map(w))], heads: [...new Set(heads.map(w))], off: [...new Set(off.map(String))],
                  rows: [...new Set(rows)], n: cells.length, title: mo.querySelector(".ca-t b").textContent}; }""", VIS)
    print("    七列宽 %s（表头 %s），数字偏移 %s，清单日期左边 %s，%s" % (m["cells"], m["heads"], m["off"], m["rows"], m["title"]))
    near = lambda xs: max(xs) - min(xs) < 0.1                                        # noqa: E731  排版的最小单位是 1/64px
    check("日历：七列等宽、跟表头一样", near(m["cells"] + m["heads"]), m)
    check("日历：每格数字的位置一样", near([float(x.split(",")[0]) for x in m["off"]])
          and len({x.split(",")[1] for x in m["off"]}) == 1, m["off"])
    check("日历：清单左边对齐", len(m["rows"]) == 1, m["rows"])
    lst = p.pg.inner_text(VIS + " .ca-l")
    check("日历：本月有事的按日子列出来", [lst.index(x) for x in ("工商银行分红到账", "周四缩量", "美光财报后", "长江电力除息")]
          == sorted(lst.index(x) for x in ("工商银行分红到账", "周四缩量", "美光财报后", "长江电力除息")), lst)
    p.pg.click(VIS + " details.ca-pl:has-text('周四缩量') summary")
    p.pg.wait_for_timeout(150)
    check("日历：约单点开是打算和对上的成交", p.pg.locator(VIS + " details[open]").inner_text().count("放量跌破就减一半") == 1
          and "当天：卖 示例甲(600000) 100 股" in p.pg.locator(VIS + " details[open]").inner_text())
    if shots:
        p.pg.screenshot(path=os.path.join(shots, SHOT_NAME % "电脑_日历"))
    p.pg.click(VIS + " a.ca-d[data-d='2026-12-24']")
    vis = p.pg.evaluate("(v) => [...document.querySelectorAll(v + ' .ca-r')].filter(r => !r.hidden).map(r => r.dataset.d)", VIS)
    check("日历：点哪天只列哪天", vis == ["2026-12-24"], vis)
    p.pg.click(VIS + " a.ca-d[data-d='2026-12-24']")
    vis = p.pg.evaluate("(v) => [...document.querySelectorAll(v + ' .ca-r')].filter(r => !r.hidden).length", VIS)
    check("日历：再点一下回到整个月", vis == 4, vis)
    p.pg.click(VIS + " a.ca-a[aria-label='下个月']")
    gray = p.pg.evaluate("""() => ["2027-01-01", "2027-01-02", "2027-01-04"].map(d =>
          getComputedStyle(document.querySelector('.ca-d[data-d="' + d + '"] b')).color)""")
    check("日历：翻到 1 月、元旦和周末淡灰", p.pg.inner_text(VIS + " .ca-t b") == "2027 年 1 月"
          and gray[0] == gray[1] == "rgb(185, 181, 168)" and gray[2] == "rgb(31, 30, 29)", gray)
    for _ in range(2):
        p.pg.click(VIS + " a.ca-a[aria-label='下个月']")
    check("日历：后三个月到头", p.pg.inner_text(VIS + " .ca-t b") == "2027 年 3 月"
          and p.pg.locator(VIS + " a.ca-a[aria-label='下个月']").count() == 0)
    for _ in range(4):
        p.pg.click(VIS + " a.ca-a[aria-label='上个月']")
    check("日历：上个月到头", p.pg.inner_text(VIS + " .ca-t b") == "2026 年 11 月"
          and p.pg.locator(VIS + " a.ca-a[aria-label='上个月']").count() == 0 and p.loads == loads)
    p.pg.click(VIS + " a.ph-bk")
    p.pg.wait_for_timeout(200)
    check("‹：回主屏、一样大", p.pg.locator(".ph-home").is_visible() and p.url().endswith("&phone=home")
          and p.pg.evaluate(size) == s0, p.url())
    p.pg.click("a.ph-a[data-app='msg']")
    p.pg.wait_for_timeout(300)
    check("进信息：一样大、能递话", p.pg.locator(".ph-w input").is_visible() and p.url().endswith("&phone=1")
          and p.pg.evaluate(size) == s0, p.url())
    p.pg.click(".ph-app[data-app='msg'] a.ph-bk")
    p.pg.click("a.ph-a[data-app='cal']")
    check("再进日历：回到这个月", p.pg.inner_text(VIS + " .ca-t b") == "2026 年 12 月")
    p.pg.keyboard.press("Escape")
    p.pg.wait_for_timeout(400)
    check("Esc 关上、地址回来", p.pg.locator("section.ph").count() == 0 and p.url() == "/?player=alpha&tab=orders", p.url())
    n = p.pg.evaluate("history.length")
    p.pg.click("a.ph-i")
    p.pg.wait_for_timeout(450)
    p.pg.click("a.ph-a[data-app='cal']")
    p.pg.click(VIS + " a.ph-bk")
    p.pg.go_back()
    p.pg.wait_for_timeout(400)
    check("换了几个应用，返回键一下就关上", p.pg.locator("section.ph").count() == 0 and p.pg.evaluate("history.length") == n,
          (p.pg.locator("section.ph").count(), p.pg.evaluate("history.length"), n, p.url()))
    p.pg.click("a.tab[href$='tab=holdings']")
    p.pg.wait_for_timeout(600)
    p.pg.click("a.ph-i")
    p.pg.wait_for_timeout(450)
    p.pg.click("a.ph-a[data-app='cal']")
    check("换了页签照样开", p.pg.locator(".ph-app[data-app='cal']").is_visible() and p.url() == "/?player=alpha&tab=holdings&cal=1",
          p.url())
    p.pg.click(VIS + " a.ca-x")
    p.pg.wait_for_timeout(400)
    t.run_cmd("日历 12-28 关着时记的")
    p.pg.evaluate("() => document.querySelector('a.tab[href$=\"tab=orders\"]').click()")
    p.pg.wait_for_selector("a.ph-i i", state="attached", timeout=4000)
    p.pg.click("a.ph-i")
    p.pg.wait_for_timeout(450)
    check("换页签带来的新日历：主屏那格亮、里面有", p.pg.locator(".ph-a[data-app='cal'] i").count() == 1
          and p.pg.evaluate("() => document.querySelector('.ph-app[data-app=\"cal\"]').textContent.includes('关着时记的')"))
    p.pg.keyboard.press("Escape")
    p.pg.wait_for_timeout(400)
    commands.run("alpha", "纸条 有新纸条直接进信息", with_briefing=False)
    p.pg.wait_for_timeout(1500)                                          # 关着时轮询（改快了）取到新纸条
    p.pg.click("a.ph-i")
    p.pg.wait_for_timeout(450)
    check("有新纸条：直接进信息", p.pg.locator(".ph-app[data-app='msg']").is_visible() and "有新纸条直接进信息" in p.text()
          and p.url().endswith("&phone=1"), p.url())
    check("没报错", not p.errors, p.errors)
    p.ctx.close()
    p = Page(b, base, "/?player=alpha&tab=orders", **DESK)
    check("刷新：没进去看的日历还亮着（信息看过了）", p.pg.locator("a.ph-i i").count() == 1 and False not in notes_seen())
    p.ctx.close()

    for w, h in ((390, 844), (360, 740)):
        p = Page(b, base, "/?player=alpha&tab=holdings", **dict(PHONE, viewport={"width": w, "height": h}))
        p.pg.tap("a.ph-i")
        p.pg.wait_for_timeout(550)
        if p.pg.locator(".ph-app[data-app='msg']").is_visible():
            p.pg.tap("a.ph-bk:visible")
            p.pg.wait_for_timeout(200)
        sizes, wides = [], []
        for k in ("home", "msg", "cal"):
            if k != "home":
                p.pg.tap("a.ph-a[data-app='%s']" % k)
                p.pg.wait_for_timeout(250)
            if shots and w == 390 and k in ("home", "msg"):
                p.pg.screenshot(path=os.path.join(shots, SHOT_NAME % ("手机390_" + ("主屏" if k == "home" else "信息"))))
            sizes.append(p.pg.evaluate(size))
            wides.append(p.pg.evaluate("""() => [document.documentElement.scrollWidth, document.documentElement.clientWidth,
                  ...[...document.querySelectorAll("section.ph, section.ph *")].filter(x => x.offsetParent !== null
                     && /auto|scroll/.test(getComputedStyle(x).overflowX) || x.matches("section.ph"))
                  .filter(x => x.scrollWidth > x.clientWidth).map(x => x.className + " " + (x.scrollWidth - x.clientWidth))]"""))
            if k == "cal":
                m = p.pg.evaluate("""() => { const mo = document.querySelector(".ph-app[data-app='cal'] .ca-mo:not([hidden])");
                      return [...new Set([...mo.querySelectorAll(".ca-ds > *, .ca-w span")].map(x =>
                             Math.round(x.getBoundingClientRect().width * 100) / 100))]; }""")
            if k != "home":
                p.pg.tap("a.ph-bk:visible")
                p.pg.wait_for_timeout(250)
        print("    %d 宽：主屏/信息/日历 盒子 %s，页面和里面多出来的 %s，七列 %s" % (w, sizes, wides, m))
        check("%d：三屏一样大、在屏幕里" % w, sizes[0] == sizes[1] == sizes[2] and sizes[0][0] >= 0
              and sizes[0][0] + sizes[0][2] <= w and sizes[0][1] + sizes[0][3] <= h, sizes)
        check("%d：不横滑（页面和手机里面）" % w, all(x[0] <= x[1] and not x[2:] for x in wides), wides)
        check("%d：日历七列等宽" % w, len(m) == 1 or max(m) - min(m) < 0.1, m)
        p.ctx.close()

    for name, kw in (("没脚本", {"java_script_enabled": False}), ("脚本取不到", {})):
        ctx = b.new_context(locale="zh-CN", **DESK, **kw)
        if not kw:
            ctx.route("**/board.js*", lambda r: r.abort())
        pg = ctx.new_page()
        pg.goto(base + "/?player=alpha&tab=orders")
        pg.click("a.ph-i")
        pg.wait_for_timeout(900)
        check(name + "：图标是链接，进信息", "phone=1" in pg.url and pg.locator(".ph-app[data-app='msg']").is_visible())
        pg.click(".ph-app[data-app='msg'] a.ph-bk")
        pg.wait_for_timeout(900)
        check(name + "：‹ 是链接，回主屏", "phone=home" in pg.url and pg.locator(".ph-home").is_visible())
        pg.click("a.ph-a[data-app='cal']")
        pg.wait_for_timeout(900)
        check(name + "：主屏的日历是链接", "cal=1" in pg.url and pg.locator(".ph-app[data-app='cal']").is_visible())
        pg.click(VIS + " a.ca-a[aria-label='下个月']")
        pg.wait_for_timeout(900)
        check(name + "：翻月", "cal=2027-01" in pg.url and pg.inner_text(VIS + " .ca-t b") == "2027 年 1 月")
        pg.click(VIS + " a.ca-d[data-d='2027-01-15']")
        pg.wait_for_timeout(900)
        check(name + "：点日子", "day=2027-01-15" in pg.url and pg.locator(".ca-d.on").count() == 1)
        pg.click(VIS + " a.ca-x")
        pg.wait_for_timeout(900)
        check(name + "：链接关上", "cal=" not in pg.url and pg.locator("section.ph").count() == 0)
        ctx.close()


def old_way(b, base, name, **kw):
    """整套老路：禁用脚本，或者脚本取不到。"""
    ctx = b.new_context(locale="zh-CN", **DESK, **kw)
    if not kw:
        ctx.route("**/board.js*", lambda r: r.abort())
    pg = ctx.new_page()
    pg.goto(base + "/?player=alpha&tab=orders")
    pg.click("a.ph-i")
    pg.wait_for_timeout(900)                                  # 跨页过场走完（走到一半时 playwright 点不准）
    check(name + "：链接打开", "phone=1" in pg.url and pg.locator("section.ph").count() == 1)
    pg.fill(".ph-w input", name)
    pg.click(".ph-e button[value='🎉']")
    pg.wait_for_timeout(900)
    check(name + "：表单发出去、回到开着的手机", "phone=1" in pg.url and name in pg.inner_text(".ph-tl") and msgs()[-1] == ("🎉", name))
    pg.click("a.ph-x:visible")
    pg.wait_for_timeout(900)
    check(name + "：链接关上", "phone=1" not in pg.url and pg.locator("section.ph").count() == 0)
    ctx.close()


def into_msg(p):
    """点了页头的小手机：没有新纸条时停在主屏，再点「信息」那格。"""
    p.pg.wait_for_timeout(300)
    if p.pg.locator(".ph-home").is_visible():
        p.pg.click("a.ph-a[data-app='msg']")


def gone(b, base, srv):
    """看板重启过（令牌换了）：说一句，不死循环。"""
    p = Page(b, base, "/?player=alpha&tab=orders", **DESK)
    p.pg.click("a.ph-i")
    into_msg(p)
    p.pg.wait_for_timeout(400)
    old, srv.token = srv.token, "another-token"
    p.pg.fill(".ph-w input", "重启以后")
    p.pg.click(".ph-in button")
    p.pg.wait_for_selector(".ph-no")
    check("令牌旧了：说页面过期、字还在", "页面过期了" in p.pg.inner_text(".ph-no") and p.pg.input_value(".ph-w input") == "重启以后")
    commands.run("alpha", "纸条 重启以后来的", with_briefing=False)
    p.pg.wait_for_timeout(900)
    n = len([r for r in p.reqs if "phone" in r[1]])
    p.pg.wait_for_timeout(1500)
    check("令牌旧了：不死循环", len([r for r in p.reqs if "phone" in r[1]]) == n)
    srv.token = old
    p.ctx.close()


def crowded(b, base):
    """轮询回 503（托管那头忙）：越问越慢，不当成会话过期，忙完接着来。"""
    p = Page(b, base, "/?player=alpha&tab=orders", **DESK)
    p.pg.click("a.ph-i")
    into_msg(p)
    p.pg.wait_for_timeout(400)
    p.ctx.route("**/phone.json?*", lambda r: r.fulfill(status=503, content_type="application/json", body='{"why": "这会儿忙"}'))
    n = len(p.reqs)
    p.pg.wait_for_timeout(2500)
    asks = len([r for r in p.reqs[n:] if "phone.json" in r[1]])
    check("忙：放慢了还在问", 2 <= asks <= 4, asks)
    check("忙：不说页面过期", p.pg.locator(".ph-no").count() == 0)
    p.ctx.unroute("**/phone.json?*")
    commands.run("alpha", "纸条 忙完以后来的", with_briefing=False)
    check("忙完：接着冒出来", until(lambda: not p.pg.wait_for_timeout(50) and "忙完以后来的" in p.text()))
    p.ctx.close()


def notices(b, base, shots):
    """通知（12/17）：主屏第三格，有没看过的亮小点；点进去整台手机换成通知、新的在上，不重新加载，后台取一次那一页算看过；
    后退关上、前进又开在通知（地址里的 phone=notice 认得），「‹」回主屏。"""
    from ashare_sim import notice
    with store.FileLock():
        notice.add("alpha", "hall", "alpha 打开了打榜，每笔成交会自动传到大厅")
        notice.add("alpha", "admin", "第二条")
    p = Page(b, base, "/?player=alpha&tab=orders", **DESK)
    loads = p.loads
    check("通知：页头小手机亮", p.pg.locator("a.ph-i i").count() == 1)
    p.pg.click("a.ph-i")
    p.pg.wait_for_timeout(450)
    check("通知：主屏上通知亮小点", p.pg.locator('.ph-home a.ph-a[data-app="notice"] i').count() == 1)
    p.pg.click('.ph-home a.ph-a[data-app="notice"]')
    p.pg.wait_for_timeout(300)
    pane = p.pg.locator('.ph-app[data-app="notice"]')
    rows = p.pg.evaluate("""() => [...document.querySelectorAll('.ph-app[data-app="notice"] li.nt-r')].map(r => r.innerText)""")
    check("通知：进去了、地址跟着变", pane.is_visible() and p.url().endswith("&phone=notice"), p.url())
    check("通知：新的在上", len(rows) == 2 and "第二条" in rows[0], rows)
    check("通知：算看过", until(lambda: not notice.view("alpha")["new"]))
    check("通知：主屏小点灭", p.pg.locator('.ph-home a.ph-a[data-app="notice"] i').count() == 0)
    p.pg.go_back()                                       # 换应用不多压历史：后退就是关上
    p.pg.wait_for_timeout(400)
    check("通知：后退关上", not p.open() and p.url() == "/?player=alpha&tab=orders", p.url())
    p.pg.go_forward()
    p.pg.wait_for_timeout(400)
    check("通知：前进又开在通知", p.open() and pane.is_visible() and p.url().endswith("&phone=notice"), p.url())
    p.pg.click('.ph-app[data-app="notice"] a.ph-bk')
    p.pg.wait_for_timeout(200)
    check("通知：‹ 回主屏", p.pg.locator(".ph-home").is_visible() and p.url().endswith("&phone=home"), p.url())
    check("通知：一次都没重新加载", p.loads == loads, (loads, p.loads))
    check("通知：控制台干净", not p.errors, p.errors)
    p.ctx.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots")
    a = ap.parse_args()
    if a.shots:
        os.makedirs(a.shots, exist_ok=True)
    t = Table()
    t.setUp()
    srv = None
    try:
        t.build_week()
        t.at("2026-12-14 10:00")
        t.feed.set("600000", 11.0, prev_close=11.0)
        t.run_cmd("宣言 慢慢来比较快")
        srv = board_server.make_server(0)
        threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
        base = "http://127.0.0.1:%d" % srv.server_address[1]
        with sync_playwright() as pw:
            b = pw.chromium.launch()
            phone(b, base, a.shots)
            tabs(b, base, a.shots, "电脑", **DESK)
            tabs(b, base, a.shots, "手机", **PHONE)
            tabs_fail(b, base)
            refresh(b, base, t)
            still(b, base)
            mobile(b, base, a.shots)
            old_way(b, base, "禁用脚本", java_script_enabled=False)
            old_way(b, base, "脚本取不到")
            crowded(b, base)
            calendar(b, base, t, a.shots)
            notices(b, base, a.shots)
            gone(b, base, srv)
            b.close()
    finally:
        if srv:
            srv.shutdown()
            srv.server_close()
        t.tearDown()
    print("%d 处不对" % len(bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
