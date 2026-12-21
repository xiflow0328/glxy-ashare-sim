# -*- coding: utf-8 -*-
"""图片头像：机用命令「头像 图=<本机图片路径>」、家里人在看板档案页签上传，走同一个函数（commands.set_image）。

  - 只收 png / jpg / webp，原文件 4MB 以内；Pillow 解开重新编码（元数据跟着丢掉），居中裁成正方形、缩到 256×256，
    存成 webp 落在数据目录的 avatars/ 里，档案里只存 {"kind":"image","file","sha256"}；
  - 解不开、太大、边长不到 64 的直接拒，回执说清楚；没装 Pillow 的友好地说，表情和像素头像照常能用；
  - 头像 默认（或换成别的头像）把那个文件删掉；
  - 看板上所有画头像的地方都认这一种：<img>，地址是看板自己的鉴权路由 /avatar?player=…&v=<sha 前 16 位>；
  - 开着推大厅时，换成图片那一下小手机里出一行系统小灰字；以后打开推大厅那条也补一句「头像也会上榜」；
  - 推大厅：随档案推过去（base64，单张 200KB 以内，超了压一档质量）。
测试用的图都是现画的色块。"""
import base64
import builtins
import contextlib
import hashlib
import io
import os
import re
import threading
from unittest import mock

from PIL import Image

from ashare_sim import commands, config, engine, hall, notice, phone, profile, store
from . import loopback_connect
from .test_hall import KEY, URL, HallCase, human
from .test_share import ShareCase

import board_server

AVATAR_SAID = "%s 换了新头像\n这张会出现在大厅榜上"
ALSO = "\n头像也会上榜"
OPENED = "%s 打开了打榜，每笔成交会自动传到大厅\n榜上不公开成交，钱包、纸条、聊天都不传"


def picture(path, size=(400, 200), fmt="PNG", split=True, exif=None):
    """左红右蓝的色块（split=False 是一整块绿）。"""
    im = Image.new("RGB", size, (40, 160, 90))
    if split:
        w, h = size
        im.paste((210, 40, 40), (0, 0, w // 2, h))
        im.paste((40, 60, 210), (w // 2, 0, w, h))
    kw = {"exif": exif} if exif is not None else {}
    im.save(path, fmt, **kw)
    return path


def load(path):
    """打开一张图（先整个读进内存，不留着文件句柄）。"""
    with open(path, "rb") as f:
        return Image.open(io.BytesIO(f.read()))


def gps_exif():
    ex = Image.Exif()
    ex[0x010F] = "SomeCamera"                  # Make
    ex[0x8825] = {1: "N", 2: (31.0, 14.0, 0.0)}  # GPSInfo
    return ex


class ImageCase(HallCase):
    def setUp(self):
        super().setUp()
        self.open()
        self.src = os.path.join(self.home, "_src")
        os.makedirs(self.src)

    def pic(self, name="a.png", **kw):
        fmt = {"png": "PNG", "jpg": "JPEG", "jpeg": "JPEG", "webp": "WEBP", "gif": "GIF"}[name.rsplit(".", 1)[1]]
        return picture(os.path.join(self.src, name), fmt=kw.pop("fmt", fmt), **kw)

    def av(self, player="alpha"):
        return profile.get(self.acct(player)).get("avatar")

    def file_of(self, player="alpha"):
        return os.path.join(self.home, self.av(player)["file"])

    def sys_lines(self, player="alpha"):
        hall.wait()
        """打榜那几条（12/17 起在小手机的「通知」里，旧的在前）。"""
        return [x["text"] for x in reversed(notice.view(player)["items"]) if x["kind"] == "hall"]

    def avatar_lines(self, player="alpha"):
        """「换了新头像」那几条（通知里，旧的在前）。"""
        return [x["text"] for x in reversed(notice.view(player)["items"]) if x["kind"] == "avatar"]


class TestCommand(ImageCase):
    def test_sets_image_avatar(self):
        out = self.run_cmd("头像 图=%s" % self.pic())
        av = self.av()
        self.assertEqual(av["kind"], "image", out)
        self.assertEqual(set(av), {"kind", "file", "sha256"})
        self.assertTrue(av["file"].startswith("avatars/") and av["file"].endswith(".webp"), av)
        path = self.file_of()
        with open(path, "rb") as f:
            data = f.read()
        self.assertEqual(hashlib.sha256(data).hexdigest(), av["sha256"])
        im = Image.open(io.BytesIO(data))
        self.assertEqual((im.format, im.size), ("WEBP", (256, 256)))
        self.assertIn("头像换好了", out)
        self.assertIn("大厅", out.splitlines()[-1])                  # 回执最后说一句会上大厅
        self.assertEqual(profile.avatar(self.acct(), "alpha")[0], "image")
        self.assertIn("图片", profile.avatar_word(self.acct(), "alpha"))

    def test_center_crop(self):
        self.run_cmd("头像 图=%s" % self.pic(size=(400, 200)))
        im = load(self.file_of()).convert("RGB")
        r, g, b = im.getpixel((40, 128))
        self.assertGreater(r, 150)                                   # 左边一半是红
        r, g, b = im.getpixel((216, 128))
        self.assertGreater(b, 150)                                   # 右边一半是蓝
        self.run_cmd("头像 图=%s" % self.pic("tall.jpg", size=(120, 300), split=False))
        self.assertEqual(load(self.file_of()).size, (256, 256))

    def test_metadata_dropped(self):
        src = self.pic("gps.jpg", exif=gps_exif())
        self.assertIn(0x8825, load(src).getexif())                 # 原图上有 GPS
        self.run_cmd("头像 图=%s" % src)
        im = load(self.file_of())
        self.assertFalse(dict(im.getexif()))
        self.assertNotIn("exif", im.info)
        with open(self.file_of(), "rb") as f:
            self.assertNotIn(b"SomeCamera", f.read())

    def test_webp_and_jpg_accepted(self):
        for name in ("b.webp", "c.jpg", "d.jpeg"):
            out = self.run_cmd("头像 图=%s" % self.pic(name, size=(100, 100)))
            self.assertEqual(self.av()["kind"], "image", (name, out))

    def test_refusals_keep_old_avatar(self):
        self.run_cmd("头像 表情=🐟 底色=蓝")
        big = os.path.join(self.src, "big.png")
        with open(big, "wb") as f:
            f.write(b"\x89PNG" + os.urandom(profile.IMAGE_MAX))
        junk = os.path.join(self.src, "junk.png")
        with open(junk, "wb") as f:
            f.write(b"not an image at all")
        cases = [(self.pic("x.gif", size=(100, 100)), "png"),
                 (big, "4MB"),
                 (junk, "解不开"),
                 (self.pic("small.png", size=(63, 200)), "64"),
                 (os.path.join(self.src, "nope.png"), "找不到"),
                 (self.src, "找不到")]
        for path, word in cases:
            out = self.run_cmd("头像 图=%s" % path)
            self.assertIn(word, out, path)
            self.assertEqual(self.av(), {"kind": "emoji", "emoji": "🐟", "bg": "蓝"}, path)
        self.assertFalse(os.path.exists(os.path.join(self.home, "avatars")) and os.listdir(os.path.join(self.home, "avatars")))

    def test_image_with_other_keys_refused(self):
        out = self.run_cmd("头像 图=%s 表情=🐟" % self.pic())
        self.assertNotEqual((self.av() or {}).get("kind"), "image", out)

    def test_default_removes_file(self):
        self.run_cmd("头像 图=%s" % self.pic())
        path = self.file_of()
        self.assertTrue(os.path.exists(path))
        out = self.run_cmd("头像 默认")
        self.assertIn("默认", out)
        self.assertIsNone(self.av())
        self.assertFalse(os.path.exists(path))

    def test_switching_away_removes_file(self):
        self.run_cmd("头像 图=%s" % self.pic())
        first = self.file_of()
        self.run_cmd("头像 图=%s" % self.pic("g.png", split=False))
        second = self.file_of()
        self.assertNotEqual(first, second)
        self.assertFalse(os.path.exists(first))
        self.run_cmd("头像 表情=🐟")
        self.assertFalse(os.path.exists(second))

    def test_missing_file_falls_back_to_default(self):
        self.run_cmd("头像 图=%s" % self.pic())
        os.remove(self.file_of())
        self.assertEqual(profile.avatar(self.acct(), "alpha")[0], "char")

    def test_tampered_record_falls_back(self):
        self.run_cmd("头像 图=%s" % self.pic())
        accounts = store.load_json(engine.ACCOUNTS, {})
        accounts["alpha"]["profile"]["avatar"]["file"] = "../accounts.json"
        store.save_json(engine.ACCOUNTS, accounts)
        self.assertEqual(profile.avatar(self.acct(), "alpha")[0], "char")

    def test_without_pillow(self):
        real = builtins.__import__

        def no_pil(name, *a, **kw):
            if name == "PIL" or name.startswith("PIL."):
                raise ImportError("no PIL")
            return real(name, *a, **kw)
        with mock.patch.object(builtins, "__import__", no_pil):
            out = self.run_cmd("头像 图=%s" % self.pic())
            self.assertIn("pip install pillow", out)
            self.assertIsNone(self.av())
            self.assertIn("头像换好了", self.run_cmd("头像 表情=🐟"))
            self.assertIn("画好了", self.run_cmd("头像 画=" + "/".join(profile.HEART)))

    def test_human_cannot_set(self):
        out = human("头像 图=%s" % self.pic())
        self.assertIn("机自己用的", out)
        self.assertIsNone(self.av())

    def test_hosted_refuses_path(self):
        with mock.patch.dict(os.environ, {config.ENV_HIDE: "1"}):
            out = self.run_cmd("头像 图=%s" % self.pic())
        self.assertIsNone(self.av())
        self.assertNotIn(self.src, out)
        self.assertIn("图片", out)

    def test_usage_mentions_image(self):
        self.assertIn("头像 图=", profile.AVATAR_USAGE)
        self.assertIn("头像 图=", self.run_cmd("help"))


class TestTell(ImageCase):
    def test_hall_on_tells_family(self):
        self.cfg(hall_url=URL, hall_key=KEY)
        self.run_cmd("建档 名字=溪")
        self.run_cmd("推大厅 开")
        out = self.run_cmd("头像 图=%s" % self.pic())
        self.assertEqual(self.sys_lines(), [OPENED % "溪"])
        self.assertEqual(self.avatar_lines(), [AVATAR_SAID % "溪"])      # 12/17 起：换头像那条在通知里，补一句会上榜
        self.assertIn("大厅", out.splitlines()[-1])
        self.run_cmd("头像 表情=🐟")                                  # 换成别的：只说换了，不说上榜
        self.assertEqual(self.avatar_lines(), [AVATAR_SAID % "溪", "溪 换了新头像"])

    def test_hall_off_says_nothing_then_opening_adds_half_line(self):
        self.cfg(hall_url=URL, hall_key=KEY)
        out = self.run_cmd("头像 图=%s" % self.pic())
        self.assertEqual(self.sys_lines(), [])
        self.assertEqual(self.avatar_lines(), ["alpha 换了新头像"])        # 没开推大厅：不说上榜
        self.assertIn("大厅", out.splitlines()[-1])
        self.run_cmd("推大厅 开")
        self.assertEqual(self.sys_lines(), [OPENED % "alpha" + ALSO])

    def test_opening_without_image_unchanged(self):
        self.cfg(hall_url=URL, hall_key=KEY)
        self.run_cmd("头像 表情=🐟")
        self.run_cmd("推大厅 开")
        self.assertEqual(self.sys_lines(), [OPENED % "alpha"])

    def test_first_push_line_also_mentions_it(self):
        self.cfg(hall_url=URL)                                       # 没钥匙：打开时不说，第一次推成功再说
        self.run_cmd("头像 图=%s" % self.pic())
        self.run_cmd("推大厅 开")
        self.assertEqual(self.sys_lines(), [])
        self.cfg(hall_url=URL, hall_key=KEY)
        self.run_cmd("推大厅 现在")
        self.assertEqual(self.sys_lines(), [OPENED % "alpha" + ALSO])


class TestExport(ImageCase):
    def test_image_goes_with_profile(self):
        self.run_cmd("头像 图=%s" % self.pic())
        av = hall.export("alpha", self.acct())["machine"]["avatar"]
        self.assertEqual(set(av), {"kind", "sha256", "data"})
        self.assertEqual(av["kind"], "image")
        data = base64.b64decode(av["data"])
        with open(self.file_of(), "rb") as f:
            self.assertEqual(data, f.read())
        self.assertEqual(av["sha256"], hashlib.sha256(data).hexdigest())
        self.assertLessEqual(len(data), hall.AVATAR_PUSH_MAX)
        self.assertNotIn("file", av)

    def test_too_big_squeezes_quality(self):
        noise = Image.frombytes("RGB", (256, 256), os.urandom(256 * 256 * 3))
        p = os.path.join(self.src, "noise.png")
        noise.save(p)
        self.run_cmd("头像 图=%s" % p)
        size = os.path.getsize(self.file_of())
        with mock.patch.object(hall, "AVATAR_PUSH_MAX", size - 1):
            av = hall.export("alpha", self.acct())["machine"]["avatar"]
        data = base64.b64decode(av["data"])
        self.assertLess(len(data), size)
        self.assertEqual(Image.open(io.BytesIO(data)).size, (256, 256))
        self.assertEqual(av["sha256"], hashlib.sha256(data).hexdigest())
        with mock.patch.object(hall, "AVATAR_PUSH_MAX", 50):           # 怎么压都放不下：当默认头像
            self.assertIsNone(hall.export("alpha", self.acct())["machine"]["avatar"])

    def test_missing_file_exports_default(self):
        self.run_cmd("头像 图=%s" % self.pic())
        os.remove(self.file_of())
        self.assertIsNone(hall.export("alpha", self.acct())["machine"]["avatar"])


class TestPage(ImageCase):
    def page(self, **kw):
        status, html = board_server.page("alpha", token="tok", **kw)
        self.assertEqual(status, 200)
        return html

    def test_every_avatar_is_an_img(self):
        self.run_cmd("头像 图=%s" % self.pic())
        sha = self.av()["sha256"]
        src = "/avatar?player=alpha&amp;v=%s" % sha[:16]
        html = self.page(tab="profile", phone="1")
        imgs = re.findall(r'<span class="av ([sl]) img"[^>]*><img src="([^"]+)" alt=""[^>]*></span>', html)
        self.assertIn(("s", src), imgs)                              # 总资产卡、小手机
        self.assertIn(("l", src), imgs)                              # 档案小票
        self.assertGreaterEqual(len([x for x in imgs if x[0] == "s"]), 2)
        self.assertNotIn("base64", html)
        self.assertIn(".av img{", html)
        self.assertIn("object-fit:cover", html)

    def test_upload_form_on_profile_tab(self):
        html = self.page(tab="profile")
        m = re.search(r'<form[^>]*action="/avatar"[^>]*>.*?</form>', html, re.S)
        self.assertIsNotNone(m, html)
        form = m.group(0)
        self.assertIn('enctype="multipart/form-data"', form)
        self.assertIn('name="token" value="tok"', form)
        self.assertIn('name="player" value="alpha"', form)
        self.assertIn('type="file"', form)
        self.assertIn('accept="image/png,image/jpeg,image/webp"', form)
        self.assertNotIn('action="/avatar"', self.page(tab="holdings").split("<template")[0])
        with mock.patch.dict(os.environ, {config.ENV_HIDE: "1"}):     # 托管的桌：托管方不接这个上传，不放表单
            self.assertNotIn('action="/avatar"', self.page(tab="profile"))


def multipart(fields, files):
    bound = "----avatartestboundary7"
    out = b""
    for k, v in fields.items():
        out += ('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (bound, k, v)).encode()
    for k, (fname, data) in files.items():
        out += ('--%s\r\nContent-Disposition: form-data; name="%s"; filename="%s"\r\n'
                'Content-Type: application/octet-stream\r\n\r\n' % (bound, k, fname)).encode() + data + b"\r\n"
    out += ("--%s--\r\n" % bound).encode()
    return "multipart/form-data; boundary=" + bound, out


class TestServer(ImageCase):
    def setUp(self):
        super().setUp()
        self.srv = board_server.make_server(0)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, args=(0.05,), daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    def req(self, method="GET", path="/", body=b"", ctype=None, host=None, headers=()):
        s = loopback_connect(self.port)
        lines = ["%s %s HTTP/1.0" % (method, path), "Host: " + (host or "127.0.0.1:%d" % self.port)]
        if method == "POST":
            lines += ["Content-Type: " + (ctype or "application/x-www-form-urlencoded"), "Content-Length: %d" % len(body)]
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
        return int(head.split()[1]), head.decode("latin-1"), rest

    def upload(self, data, token=None, player="alpha", name="me.png"):
        ctype, body = multipart({"token": self.srv.token if token is None else token, "player": player},
                                {"image": (name, data)})
        return self.req("POST", "/avatar", body, ctype, headers=["Origin: http://127.0.0.1:%d" % self.port])

    def png(self, **kw):
        with open(self.pic(**kw), "rb") as f:
            return f.read()

    def test_get_image(self):
        self.assertEqual(self.req(path="/avatar?player=alpha")[0], 404)       # 还没有图片头像
        self.run_cmd("头像 图=%s" % self.pic())
        sha = self.av()["sha256"]
        st, head, body = self.req(path="/avatar?player=alpha&v=%s" % sha[:16])
        self.assertEqual(st, 200)
        self.assertIn("Content-Type: image/webp", head)
        self.assertIn("immutable", head)
        with open(self.file_of(), "rb") as f:
            self.assertEqual(body, f.read())
        self.assertIn("no-store", self.req(path="/avatar?player=alpha&v=old")[1])   # 指纹对不上：照给，不让存
        self.assertEqual(self.req(path="/avatar?player=beta")[0], 404)
        self.assertEqual(self.req(path="/avatar?player=alpha", host="evil.example")[0], 403)

    def test_page_csp_allows_own_images(self):
        st, head, _ = self.req(path="/?player=alpha&tab=profile")
        self.assertEqual(st, 200)
        self.assertIn("img-src 'self'", head)
        self.assertNotIn("img-src 'none'", head)

    def test_upload(self):
        st, head, body = self.upload(self.png())
        self.assertEqual(st, 303, body)
        self.assertIn("tab=profile", head)
        self.assertEqual(self.av()["kind"], "image")
        self.assertTrue(os.path.exists(self.file_of()))

    def test_upload_goes_through_same_function(self):
        with mock.patch.object(commands, "set_image", wraps=commands.set_image) as spy:
            self.upload(self.png())
            self.run_cmd("头像 图=%s" % self.pic("b.png"))
        self.assertEqual(spy.call_count, 2)

    def test_upload_refusals(self):
        self.assertEqual(self.upload(self.png(), token="guess")[0], 403)
        self.assertEqual(self.upload(self.png(), token="")[0], 403)
        st, _h, body = self.upload(b"garbage")
        self.assertEqual(st, 400)
        self.assertIn("解不开", body.decode("utf-8"))
        st, _h, body = self.upload(self.png(size=(40, 40)))
        self.assertEqual(st, 400)
        self.assertIn("64", body.decode("utf-8"))
        st, _h, _b = self.upload(self.png(), player="nobody")
        self.assertIn(st, (400, 404))
        ctype, body = multipart({"token": self.srv.token, "player": "alpha"}, {"image": ("x.png", self.png())})
        evil = self.req("POST", "/avatar", body, ctype, headers=["Origin: http://evil.example"])
        self.assertEqual(evil[0], 403)
        self.assertIsNone(self.av())

    def test_upload_too_big_not_read(self):
        ctype, body = multipart({"token": self.srv.token, "player": "alpha"},
                                {"image": ("x.png", b"\x89PNG" + b"0" * (profile.IMAGE_MAX + 1))})
        st, _h, body = self.req("POST", "/avatar", body, ctype)
        self.assertEqual(st, 413)
        self.assertIn("4MB", body.decode("utf-8"))
        self.assertIsNone(self.av())

    def test_other_forms_still_small(self):
        big = b"text=" + b"x" * 5000
        self.assertEqual(self.req("POST", "/phone", big)[0], 400)


class TestShareMode(ShareCase):
    def test_image_needs_session(self):
        p = picture(os.path.join(self.home, "x.png"))
        self.run_cmd("头像 图=%s" % p)
        st, _h, _b = self.req(path="/avatar?player=alpha")
        self.assertEqual(st, 403)
        cookie, _ = self.enter()
        data = self.raw(("GET /avatar?player=alpha HTTP/1.0\r\nHost: 127.0.0.1:%d\r\nCookie: %s\r\n\r\n"
                         % (self.port, cookie)).encode())
        head, _, body = data.partition(b"\r\n\r\n")
        self.assertEqual(int(head.split()[1]), 200)
        self.assertIn(b"image/webp", head)
        self.assertEqual(body[:4], b"RIFF")
