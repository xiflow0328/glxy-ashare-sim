# -*- coding: utf-8 -*-
"""打榜告知：机开、关「推大厅」，家里人的小手机里自动多一条系统消息（不是机说的话）。12/17 起在小手机的「通知」里
（notice.py），信息时间线里不再出现。

  - 真的从关变成开、从开变成关的那一次才出；又敲一遍不出；
  - 真的会开始传才说会传：没配好地址或钥匙的，等第一次真推成功再出，一次开只出一条；
  - 升级前就开着的（hall.json 里没有 told），第一次真推成功时补一条；
  - 通知图标亮红点，打开通知就算看过；不占纸条、不进给机看的提醒、不算家里人发的条数、不出海报。
大厅是假的，股票代码是编的。"""
import contextlib
import io
import json
import os
import re
import threading
from unittest import mock

from ashare_sim import allowance, hall, notice, pages, phone, store
from .test_hall import A, KEY, URL, HallCase, human

import board_server

NOT_SENT = "\n榜上不公开成交，钱包、纸条、聊天都不传"
OPENED = "%s 打开了打榜，每笔成交会自动传到大厅" + NOT_SENT
BEEN_ON = "%s 开着打榜，每笔成交会自动传到大厅" + NOT_SENT
CLOSED = "%s 关了打榜，之后的成交不再上传"
LAST = "家里人会在小手机里看到这件事。"


class TellCase(HallCase):
    def setUp(self):
        super().setUp()
        self.open()

    def ready(self):
        self.cfg(hall_url=URL, hall_key=KEY)

    def lines(self, player="alpha"):
        hall.wait()
        return [x["text"] for x in reversed(notice.view(player)["items"]) if x["kind"] == "hall"]     # 12/17 起在通知里，旧的在前

    def page(self, player="alpha", **kw):
        status, html = board_server.page(player, token="tok", **kw)
        self.assertEqual(status, 200)
        return html

    def old_state(self, **kw):
        """升级前的 hall.json：没有 told 这一项。"""
        store.save_json(hall.STATE, {"alpha": dict({"on": True}, **kw)})


class TestSwitch(TellCase):
    def test_open_and_close_each_say_it_once(self):
        self.ready()
        self.assertEqual(self.lines(), [])
        self.run_cmd("推大厅 开")
        self.assertEqual(self.lines(), [OPENED % "alpha"])
        self.run_cmd("推大厅 开")                                  # 已经开着又敲一遍
        self.run_cmd("hall on")
        self.assertEqual(self.lines(), [OPENED % "alpha"])
        self.run_cmd("推大厅 关")
        self.run_cmd("推大厅 关")
        self.assertEqual(self.lines(), [OPENED % "alpha", CLOSED % "alpha"])
        self.run_cmd("推大厅 开")                                  # 又一次真的开
        self.assertEqual(self.lines(), [OPENED % "alpha", CLOSED % "alpha", OPENED % "alpha"])

    def test_pushes_after_that_say_nothing_more(self):
        self.ready()
        self.run_cmd("推大厅 开")
        self.run_cmd("buy %s 100" % A)
        self.at("2026-12-07 15:30")
        self.run_cmd("position")
        self.run_cmd("推大厅 现在")
        self.assertGreaterEqual(self.push_count(), 2)
        self.assertEqual(self.lines(), [OPENED % "alpha"])

    def test_close_when_never_open_says_nothing(self):
        self.ready()
        self.run_cmd("推大厅 关")
        self.run_cmd("推大厅 状态")
        self.assertEqual(self.lines(), [])

    def test_uses_its_own_name(self):
        self.ready()
        self.run_cmd("建档 名字=溪")
        self.run_cmd("推大厅 开")
        self.run_cmd("推大厅 关")
        self.assertEqual(self.lines(), [OPENED % "溪", CLOSED % "溪"])

    def test_each_machine_its_own(self):
        self.open("beta")
        self.cfg(hall_url=URL, hall_key={"alpha": KEY})             # beta 没有钥匙
        self.run_cmd("推大厅 开")
        self.run_cmd("推大厅 开", "beta")
        self.assertEqual(self.lines(), [OPENED % "alpha"])
        self.assertEqual(self.lines("beta"), [])

    def test_receipt_ends_with_it(self):
        self.assertTrue(self.run_cmd("推大厅 开").endswith(LAST))
        self.run_cmd("推大厅 关")
        self.ready()
        self.assertTrue(self.run_cmd("推大厅 开").endswith(LAST))
        self.assertNotIn(LAST, self.run_cmd("推大厅 关"))


class TestNotReady(TellCase):
    def fill(self):
        self.run_cmd("buy %s 100" % A)
        hall.wait()

    def test_waits_for_the_first_real_push(self):
        self.run_cmd("推大厅 开")                                  # 地址、钥匙都没配
        self.fill()
        self.assertEqual(self.lines(), [])
        self.cfg(hall_url=URL)                                       # 只有地址
        self.at("2026-12-07 10:05")
        self.fill()
        self.assertEqual(self.lines(), [])
        self.ready()
        self.run_cmd("推大厅 开")                                  # 配好了又敲一遍：还没真推，先不说
        self.assertEqual(self.lines(), [])
        self.fake.fail = OSError("down")                             # 推了没推上去：也不说
        self.at("2026-12-07 10:10")
        with contextlib.redirect_stderr(io.StringIO()):
            self.fill()
        self.assertEqual(self.push_count(), 1)
        self.assertEqual(self.lines(), [])
        self.fake.fail = None
        self.at("2026-12-07 10:20")
        self.fill()
        self.assertEqual(self.push_count(), 2)
        self.assertEqual(self.lines(), [OPENED % "alpha"])
        self.at("2026-12-07 10:30")
        self.fill()
        self.assertEqual(self.push_count(), 3)
        self.assertEqual(self.lines(), [OPENED % "alpha"])

    def test_rejected_is_not_a_success(self):
        self.run_cmd("推大厅 开")
        self.ready()
        self.fake.reply = (422, json.dumps({"ok": False, "error": "第 1 笔不对"}).encode())
        self.fill()
        self.assertEqual(self.push_count(), 1)
        self.assertEqual(self.lines(), [])

    def test_bad_proxy_setting_is_not_ready(self):
        self.cfg(hall_url=URL, hall_key=KEY, hall_proxy="socks5://x")   # 每次都推不出去
        self.run_cmd("推大厅 开")
        self.assertEqual(self.lines(), [])

    def test_push_now_counts_only_while_on(self):
        self.ready()
        self.assertIn("推上去了", self.run_cmd("推大厅 现在"))          # 关着手动推一次：不是打开，可也传出去了，照样告诉家里人
        once = "alpha 往大厅传了一次成交\n榜上不公开成交"
        self.assertEqual(self.lines(), [once])
        self.cfg()
        self.run_cmd("推大厅 开")
        self.ready()
        self.assertIn("推上去了", self.run_cmd("推大厅 现在"))
        self.assertEqual(self.lines(), [once, OPENED % "alpha"])

    def test_closed_before_anyone_heard_says_nothing(self):
        """开了没配好、一次都没传过就关了：家里人没听说开，也就不说关。"""
        self.run_cmd("推大厅 开")
        self.run_cmd("推大厅 关")
        self.assertEqual(self.lines(), [])


class TestUpgrade(TellCase):
    def test_already_on_says_it_at_the_first_push_once(self):
        self.ready()
        self.old_state(day="2026-12-04", sent=hall.fingerprint(self.payload()), pushed=1)
        self.run_cmd("position")
        self.assertEqual(self.lines(), [])                           # 还没推，不说
        self.run_cmd("推大厅 开")                                  # 本来就开着
        self.assertEqual(self.lines(), [])
        self.run_cmd("buy %s 100" % A)
        self.assertEqual(self.lines(), [BEEN_ON % "alpha"])
        self.at("2026-12-07 15:30")
        self.run_cmd("position")
        self.assertEqual(self.push_count(), 2)
        self.assertEqual(self.lines(), [BEEN_ON % "alpha"])
        self.run_cmd("推大厅 关")
        self.run_cmd("推大厅 开")
        self.assertEqual(self.lines(), [BEEN_ON % "alpha", CLOSED % "alpha", OPENED % "alpha"])

    def test_already_on_then_closed_before_a_push(self):
        self.ready()
        self.old_state(day="2026-12-04", sent="x", pushed=1)         # 升级前传过：关了要说
        self.run_cmd("推大厅 关")
        self.assertEqual(self.lines(), [CLOSED % "alpha"])

    def test_already_on_but_never_pushed_then_closed(self):
        self.old_state()
        self.run_cmd("推大厅 关")
        self.assertEqual(self.lines(), [])


class TestOnThePhone(TellCase):
    def setUp(self):
        super().setUp()
        self.ready()

    def test_in_notice_not_a_bubble_and_escaped(self):
        with mock.patch.object(phone.profile, "display_name", lambda a, p: "<b>溪"):
            self.run_cmd("推大厅 开")
        p = self.page(phone="notice").split('<div class="ph-app" data-app="notice">')[1].split("</section>")[0]
        self.assertIn('<li class="nt-r"><time>10:00</time><span class="nt-tx">&lt;b&gt;溪 打开了打榜，', p)
        self.assertNotIn('class="ph-m"', p)
        self.assertNotIn('class="pb"', p)
        self.assertNotIn("<form", p)
        m = self.page(phone="1").split('<div class="ph-app" data-app="msg">')[1].split('<div class="ph-app"')[0]
        self.assertNotIn("打榜", m)                                   # 信息里不再出现

    def test_dot_until_opened(self):
        dot = lambda h: "<i></i></a>" in h                           # noqa: E731
        self.assertFalse(dot(self.page()))
        self.run_cmd("推大厅 开")
        self.assertTrue(dot(self.page()))
        self.assertFalse(pages.phone_part("alpha")[1]["new"])       # 信息里没有新的
        pages.page("alpha", "tok", phone="notice", seen=False)       # 别的网站带过来的：不算看过
        self.assertTrue(dot(self.page()))
        self.assertTrue(dot(self.page(phone="1")))                   # 看了信息不算看过通知
        self.assertFalse(dot(self.page(phone="notice")))
        self.assertFalse(dot(self.page()))
        self.run_cmd("推大厅 关")
        self.assertTrue(dot(self.page()))

    def test_opening_one_phone_leaves_the_other(self):
        self.open("beta")
        self.run_cmd("推大厅 开")
        self.run_cmd("推大厅 开", "beta")
        self.page(phone="notice")
        self.assertFalse(notice.view("alpha")["new"])
        self.assertTrue(notice.view("beta")["new"])

    def test_messages_untouched(self):
        self.run_cmd("纸条 甲")
        self.at("2026-12-07 10:01")
        self.run_cmd("推大厅 开")
        self.at("2026-12-07 10:02")
        human("手机 🎉 加油")
        self.assertEqual([x["k"] for x in phone.view("alpha")["items"]], ["note", "me"])

    def test_not_a_note_not_a_notice_not_a_poster(self):
        self.run_cmd("推大厅 开")
        self.assertEqual(allowance.notes("alpha"), [])
        out = self.run_cmd("position")
        self.assertNotIn("打榜", out)
        self.assertNotIn("手机：", out)
        self.page(phone="1")
        self.assertNotIn("打榜", self.run_cmd("position"))           # 看过了也不回告诉机
        self.assertNotIn("打榜", human("看到了"))
        for i in range(12):                                          # 一分钟 12 个的额度是家里人的，不被它占
            human("手机 👍 %d" % i)
        self.assertEqual(sum(1 for x in phone.view("alpha")["items"] if x["k"] == "me"), 12)
        self.assertEqual(store.load_json(phone.POSTERS, {}).get("list", []), [])

    def test_not_in_the_export(self):
        self.run_cmd("推大厅 开")
        self.assertNotIn("打榜", json.dumps(self.payload(), ensure_ascii=False))


class TestTrouble(TellCase):
    def test_broken_phone_file_does_not_stop_the_switch_and_is_made_up(self):
        self.ready()
        path = os.path.join(self.home, notice.FILE)
        with open(path, "w") as f:
            f.write("{坏")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertTrue(self.run_cmd("推大厅 开").startswith(hall.ON_OK))
            self.assertTrue(self.state()["on"])
            self.run_cmd("buy %s 100" % A)
            self.assertEqual(self.push_count(), 1)                   # 推照推
        self.assertIn("notice.json", err.getvalue())
        for n in os.listdir(self.home):
            if n.startswith(notice.FILE):
                os.remove(os.path.join(self.home, n))
        self.at("2026-12-07 15:30")
        self.run_cmd("position")
        self.assertEqual(self.lines(), [OPENED % "alpha"])           # 文件好了，下一次推成时补上

    def test_a_push_that_lands_after_closing_says_nothing(self):
        self.run_cmd("推大厅 开")
        self.ready()
        self.fake.gate = threading.Event()
        self.run_cmd("buy %s 100" % A)                               # 在路上
        self.run_cmd("推大厅 关")
        self.fake.gate.set()
        self.assertEqual(self.push_count(), 1)
        self.assertEqual(self.lines(), [])

    def test_home_switched_while_pushing(self):
        """推送在路上进程换了数据目录：不往别的桌写。"""
        self.run_cmd("推大厅 开")
        with mock.patch.object(notice, "add") as say:
            hall._told("/somewhere/else", "alpha", "alpha")
        say.assert_not_called()
