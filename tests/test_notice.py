# -*- coding: utf-8 -*-
"""小手机的第三个应用「通知」（项目主人 12/17）：放系统自己说的话，不是机写的。项目主人只要这几样，别多放：
  - 推到大厅打开 / 关上（原来夹在「信息」时间线里的小灰字，挪过来，信息里不再出现）；
  - 机换了头像（机敲 头像、家里人在档案页签上传图片），带小小的新头像，不带图片路径；
  - 有新版本：自己装、开了推大厅的，大厅收推送的回包里带 latest；比自己的版本新才记，同一个版本只记一次；
    托管桌由管理员（大厅 admin.py notice-all）往每张桌写一条。
成交、日历当天的事、结算一律不放。存在数据目录的 notice.json，一台机最多留 notice.KEEP 条；不进推大厅的包、不进导出。
大厅是假的，股票代码是编的。"""
import io
import json
import os
import re

from ashare_sim import RELEASE, commands, hall, notice, pages, phone, render, store, ui
from .test_hall import A, KEY, URL, HallCase
from .test_avatar_image import picture
from .fakes import on_screen

import board_server

OPENED = "alpha 打开了打榜，每笔成交会自动传到大厅\n榜上不公开成交，钱包、纸条、聊天都不传"
CLOSED = "alpha 关了打榜，之后的成交不再上传"


def pane(html, app):
    m = re.search(r'<div class="ph-app" data-app="%s"[^>]*>(.*?)\n</div>(?=\n<div class="ph-app"|\n</section>)' % app,
                  html, re.S)
    return m.group(0) if m else None


def tile(html, app):
    m = re.search(r'<a class="ph-a"[^>]*data-app="%s"[^>]*>.*?</a>' % app, html, re.S)
    return m.group(0) if m else None


def reply(**latest):
    return (200, json.dumps({"ok": True, "rank": 3, "latest": latest}).encode("utf-8"))


class NoticeCase(HallCase):
    def setUp(self):
        super().setUp()
        self.open()

    def ready(self):
        self.cfg(hall_url=URL, hall_key=KEY)

    def items(self, player="alpha"):
        hall.wait()
        return notice.view(player)["items"]

    def texts(self, player="alpha"):
        return [x["text"] for x in self.items(player)]

    def page(self, player="alpha", **kw):
        status, html = board_server.page(player, token="tok", **kw)
        self.assertEqual(status, 200)
        return html

    def raw(self):
        with open(os.path.join(self.home, notice.FILE), encoding="utf-8") as f:
            return f.read()


class TestApp(NoticeCase):
    def test_third_app(self):
        self.assertEqual([a[0] for a in ui.APPS], ["msg", "cal", "notice"])
        self.assertEqual([a[1] for a in ui.APPS], ["信息", "日历", "通知"])
        self.assertEqual(ui.APPS[2][3], "phone=notice")
        h = self.page("alpha", phone="home")
        t = tile(h, "notice")
        self.assertIn("<b>通知</b>", t)
        self.assertIn("<svg", t)
        self.assertIn('href="/?player=alpha&amp;tab=holdings&amp;phone=notice"', t)
        self.assertIn(".ph-a[data-app=notice] span{background:#F5EDD6;border-color:#F5EDD6}", h)
        for other in ("#E2ECF4", "#E4ECE1"):
            self.assertNotIn("F5EDD6", other)

    def test_empty(self):
        h = self.page(phone="notice")
        p = pane(h, "notice")
        self.assertNotIn("hidden", p.split(">", 1)[0])
        self.assertIn("还没有通知", p)
        self.assertIn('<a class="ph-bk"', p)
        self.assertIn("hidden", pane(h, "msg").split(">", 1)[0])

    def test_render_entry_and_template(self):
        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        self.assertEqual(render.main(["--home", self.home, "--player", "alpha", "--phone=notice"], stdout=out), 0)
        h = out.buffer.getvalue().decode("utf-8")
        self.assertNotIn("hidden", pane(h, "notice").split(">", 1)[0])
        h = self.page()                                        # 关着：跟着页面画好放在 template 里，通知那块也在
        self.assertIn('data-app="notice"', h[h.index('<template id="cal">'):])

    def test_newest_first_one_row_each_time_on_the_left(self):
        notice.add("alpha", "admin", "第一句")
        self.at("2026-12-07 10:05")
        notice.add("alpha", "admin", "第二句")
        p = pane(self.page(phone="notice"), "notice")
        self.assertLess(p.index("第二句"), p.index("第一句"))
        self.assertRegex(p, r'<li class="nt-r"><time>10:05</time>')
        self.at("2026-12-09 10:00")
        p = pane(self.page(phone="notice"), "notice")
        self.assertIn("<time>12-07</time>", p)                 # 不是今天的：写日子

    def test_escaped(self):
        notice.add("alpha", "admin", "<b>升级</b>")
        p = pane(self.page(phone="notice"), "notice")
        self.assertIn("&lt;b&gt;升级&lt;/b&gt;", p)
        self.assertNotIn("<b>升级", p)

    def test_keeps_at_most_keep(self):
        for i in range(notice.KEEP + 30):
            notice.add("alpha", "admin", "第%d句" % i)
        got = self.texts()
        self.assertEqual(len(got), notice.KEEP)
        self.assertEqual(got[0], "第%d句" % (notice.KEEP + 29))


class TestDots(NoticeCase):
    def hero(self, h):
        return "<i></i>" in re.search(r'<a class="ph-i".*?</a>', h).group(0)

    def test_dot_until_opened(self):
        self.page()
        self.assertNotIn("<i></i>", tile(self.page(), "notice"))
        notice.add("alpha", "admin", "有新版本")
        h = self.page()
        self.assertTrue(self.hero(h))
        self.assertIn("<i></i>", tile(h, "notice"))
        self.assertIn('aria-label="通知，有新的"', tile(h, "notice"))
        self.assertNotIn("<i></i>", tile(h, "msg"))
        self.page(phone="1")                                   # 看了信息不算看过通知
        self.page(phone="home")
        self.page(phone="notice", seen=False)                  # 别的网站带过来的不算
        self.assertIn("<i></i>", tile(self.page(), "notice"))
        self.page(phone="notice")
        h = self.page()
        self.assertNotIn("<i></i>", tile(h, "notice"))
        self.assertFalse(self.hero(h))


class TestHallSwitch(NoticeCase):
    def test_moved_out_of_messages(self):
        self.ready()
        self.run_cmd("推大厅 开")
        self.assertEqual(self.texts(), [OPENED])
        self.assertEqual([x for x in phone.view("alpha")["items"] if x["k"] not in ("note", "me", "t", "out")], [])
        h = self.page(phone="1")
        self.assertNotIn("打开了打榜", pane(h, "msg"))
        self.assertNotIn('class="ph-s"', pane(h, "msg"))
        self.assertIn("打开了打榜", pane(self.page(phone="notice"), "notice"))
        self.run_cmd("推大厅 关")
        self.assertEqual(self.texts(), [CLOSED, OPENED])

    def test_old_lines_in_phone_json_show_up_here(self):
        store.save_json(phone.FILE, {"system": {"alpha": [{"time": "2026-12-06T09:00:00", "text": "旧的一行",
                                                           "seen": None}]}})
        self.assertEqual(self.texts(), ["旧的一行"])
        self.assertEqual(phone.view("alpha")["items"], [])
        self.assertTrue(notice.view("alpha")["new"])
        self.page(phone="notice")
        self.assertFalse(notice.view("alpha")["new"])


class TestAvatar(NoticeCase):
    def test_command_emoji_and_default(self):
        self.run_cmd("头像 表情=🐟 底色=蓝")
        it = self.items()
        self.assertEqual([x["kind"] for x in it], ["avatar"])
        self.assertIn("换了新头像", it[0]["text"])
        p = pane(self.page(phone="notice"), "notice")
        self.assertRegex(p, r'<span class="av s"[^>]*><span class="em">🐟</span></span>')
        self.at("2026-12-07 10:05")
        self.run_cmd("头像 表情=🐟 底色=蓝")                      # 跟原来一样：不算换
        self.assertEqual(len(self.items()), 1)
        self.run_cmd("头像 默认")
        self.assertEqual(len(self.items()), 2)
        self.run_cmd("头像 表情=xx")                              # 没换成
        self.assertEqual(len(self.items()), 2)

    def test_image_by_machine_and_by_family_no_path(self):
        self.run_cmd("头像 图=%s" % picture(os.path.join(self.home, "a.png")))
        with open(picture(os.path.join(self.home, "b.png"), split=False), "rb") as f:
            ok, _out = commands.upload_avatar("alpha", f.read())          # 家里人在档案页签上传
        self.assertTrue(ok)
        self.assertEqual([x["kind"] for x in self.items()], ["avatar", "avatar"])
        raw = self.raw()
        self.assertNotIn("avatars/", raw)
        self.assertNotIn(".webp", raw)
        self.assertNotIn(self.home, raw)
        p = pane(self.page(phone="notice"), "notice")
        self.assertEqual(len(re.findall(r'<img src="/avatar\?', p)), 1)    # 现在这张照图画；换掉的那张画名字的第一个字

    def test_hall_on_image_line_is_one_line_here(self):
        self.ready()
        self.run_cmd("推大厅 开")
        self.run_cmd("头像 图=%s" % picture(os.path.join(self.home, "a.png")))
        t = self.texts()
        self.assertEqual(len(t), 2)
        self.assertIn("换了新头像", t[0])
        self.assertIn("大厅榜上", t[0])


class TestVersion(NoticeCase):
    def setUp(self):
        super().setUp()
        self.ready()
        self.run_cmd("推大厅 开")

    def push(self, latest, at):
        self.fake.reply = reply(**latest)
        self.at(at)
        self.run_cmd("推大厅 现在")
        hall.wait()

    def versions(self):
        return [x for x in self.items() if x["kind"] == "version"]

    def test_newer_once(self):
        self.assertRegex(RELEASE, r"^beta[0-9]+$")
        self.push({"version": "beta99", "url": "https://example.org/dl"}, "2026-12-07 10:01")
        self.push({"version": "beta99", "url": "https://example.org/dl"}, "2026-12-07 10:03")
        v = self.versions()
        self.assertEqual(len(v), 1)
        self.assertIn("有新版本 beta99", v[0]["text"])
        p = pane(self.page(phone="notice"), "notice")
        self.assertIn('href="https://example.org/dl"', p)
        self.push({"version": "beta100"}, "2026-12-07 10:05")
        self.assertEqual(len(self.versions()), 2)
        self.push({"version": "beta99"}, "2026-12-07 10:07")      # 回头了：不记
        self.assertEqual(len(self.versions()), 2)

    def test_not_newer_or_odd(self):
        n = int(RELEASE[4:])
        for i, lv in enumerate([{"version": RELEASE}, {"version": "beta%d" % (n - 1)}, {"version": "<b>beta999"},
                                {"version": 999}, {"url": "https://example.org"}, "beta999"]):
            self.fake.reply = (200, json.dumps({"ok": True, "rank": 3, "latest": lv}).encode("utf-8"))
            self.at("2026-12-07 10:%02d" % (i * 2 + 1))
            self.run_cmd("推大厅 现在")
            hall.wait()
        self.assertEqual(self.versions(), [])

    def test_bad_url_dropped(self):
        self.push({"version": "beta99", "url": "javascript:alert(1)"}, "2026-12-07 10:01")
        self.assertEqual(len(self.versions()), 1)
        p = pane(self.page(phone="notice"), "notice")
        self.assertNotIn("javascript", p)

    def test_auto_push_too(self):
        self.fake.reply = reply(version="beta99")
        self.run_cmd("buy %s 100" % A)
        hall.wait()
        self.assertEqual(len(self.versions()), 1)

    def test_rejected_reply_says_nothing(self):
        self.fake.reply = (422, json.dumps({"ok": False, "error": "不对", "latest": {"version": "beta99"}}).encode())
        self.at("2026-12-07 10:01")
        self.run_cmd("推大厅 现在")
        self.assertEqual(self.versions(), [])


class TestAdmin(NoticeCase):
    def test_say_all(self):
        self.open("beta")
        notice.say_all("机市升级到新版本了")
        self.assertEqual(self.texts("alpha"), ["机市升级到新版本了"])
        self.assertEqual(self.texts("beta"), ["机市升级到新版本了"])
        self.assertEqual(self.items()[0]["kind"], "admin")

    def test_entry(self):
        err = io.StringIO()
        self.assertEqual(notice.main(["--home", self.home, "升级", "了"], stderr=err, stdout=io.StringIO()), 0)
        self.assertEqual(self.texts(), ["升级 了"])
        self.assertEqual(notice.main(["--home", self.home], stderr=err), 2)
        self.assertEqual(notice.main(["--home", self.home, "x" * (notice.TEXT_MAX + 1)], stderr=err), 2)


class TestStaysHome(NoticeCase):
    def test_not_in_export_and_not_told_to_machine(self):
        self.ready()
        self.run_cmd("推大厅 开")
        self.run_cmd("头像 表情=🐟 底色=蓝")
        notice.add("alpha", "admin", "管理员的话")
        dump = json.dumps(self.payload(), ensure_ascii=False)
        for w in ("换了新头像", "管理员的话", "打榜"):
            self.assertNotIn(w, dump)
        self.assertNotIn("管理员的话", self.run_cmd("position"))
        self.assertNotIn("换了新头像", self.run_cmd("position"))

    def test_readme_says_where_versions_come_from(self):
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "使用手册.md"),
                  encoding="utf-8") as f:
            text = f.read()
        sec = text[text.index("## 连哪些域名"):]
        sec = sec[:sec.index("\n## ", 5)]
        self.assertIn("latest", sec)
        self.assertIn("不另连", sec)

    def test_on_screen_only_once(self):
        notice.add("alpha", "admin", "梧桐叶")
        self.assertEqual(on_screen(self.page(phone="notice")).count("梧桐叶"), 1)
