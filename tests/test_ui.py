# -*- coding: utf-8 -*-
"""看板的样式和小部件抽成 ashare_sim/ui.py 以后：
  - 本机看板渲出来的页面跟抽之前逐字节一样（tests/fixtures/board/ 是抽之前生成的基准）；
  - 整页渲染多了三个可选参数 base / csrf / local_only_badge，默认就是原样，给了只改该改的地方；
  - 一次性渲染入口 python3 -m ashare_sim.render 打出来的就是同一页，出错不把服务器路径写进页面。"""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

from ashare_sim import engine, pages, render, ui
from . import golden_board
from .golden_board import TOKEN, Golden

import board_server

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BADGE = '<span class="chip line">只在这台电脑上能打开</span>'


def fixtures():
    out = {}
    for n in sorted(os.listdir(golden_board.FIXTURES)):
        if n.endswith(".html"):
            with open(os.path.join(golden_board.FIXTURES, n), encoding="utf-8", newline="") as f:
                status, _, body = f.read().partition("\n")
            out[n[:-5]] = (int(status), body)
    return out


class GoldenCase(Golden):
    def check(self, render_fn, expect=lambda body: body):
        want = fixtures()
        self.assertGreaterEqual(len(want), 20)
        got = self.scenarios(render_fn)
        self.assertEqual(sorted(got), sorted(want))
        for name in sorted(want):
            self.assertEqual(got[name][0], want[name][0], name)
            if got[name][1] != expect(want[name][1]):
                a, b = got[name][1], expect(want[name][1])
                i = next((k for k in range(min(len(a), len(b))) if a[k] != b[k]), min(len(a), len(b)))
                self.fail("%s 在第 %d 个字符开始不一样：\n  现在 %r\n  基准 %r" % (name, i, a[i - 40:i + 80], b[i - 40:i + 80]))


class TestByteForByte(GoldenCase):
    def test_local_board_pages_unchanged(self):
        self.check(golden_board.board_render)

    def test_pages_page_with_explicit_defaults(self):
        def r(**kw):
            return pages.page(kw.pop("player", None), csrf=TOKEN, base="/", local_only_badge=True, **kw)
        self.check(r)

    def test_render_entry_prints_the_same_page(self):
        codes = {}

        def r(**kw):
            argv = ["--home", self.home, "--csrf", TOKEN]
            for k in ("player", "tab", "view", "days", "q"):
                if kw.get(k) is not None:
                    argv += ["--" + k, kw[k]]
            out = io.BytesIO()
            w = io.TextIOWrapper(out, encoding="utf-8")
            code = render.main(argv, stdout=w)
            body = out.getvalue().decode("utf-8")
            w.detach()
            codes[kw.get("player"), kw.get("tab"), kw.get("view")] = code
            return {0: 200, 4: 404}[code], body
        self.check(r)
        self.assertEqual(codes[("nobody", None, None)], 4)
        self.assertEqual(set(codes.values()), {0, 4})


class TestOptions(GoldenCase):
    def test_base_prefixes_every_link_and_action(self):
        def prefixed(body):
            for a, b in (('href="/?', 'href="/t/abc/?'), ('action="/phone"', 'action="/t/abc/phone"'),
                         ('action="/allowance_rate"', 'action="/t/abc/allowance_rate"'), ('action="/avatar"', 'action="/t/abc/avatar"'),
                         ('action="/"', 'action="/t/abc/"'), ('url=/?', 'url=/t/abc/?'), ('data-tab="/?', 'data-tab="/t/abc/?'), ('src="/board.js', 'src="/t/abc/board.js')):
                body = body.replace(a, b)
            return body
        self.check(lambda **kw: pages.page(kw.pop("player", None), csrf=TOKEN, base="/t/abc", **kw), prefixed)

    def test_no_root_links_left_with_base(self):
        got = self.scenarios(lambda **kw: pages.page(kw.pop("player", None), csrf=TOKEN, base="/t/abc/", **kw))
        for name, (_s, body) in got.items():
            for m in re.findall(r'(?:href|action)="([^"]*)"|url=([^"]*)"', body):
                link = m[0] or m[1]
                self.assertTrue(link.startswith("/t/abc/"), (name, link))

    def test_csrf_given_by_caller(self):
        got = self.scenarios(lambda **kw: pages.page(kw.pop("player", None), csrf="from-the-shell", **kw))
        forms = 0
        for name, (_s, body) in got.items():
            self.assertNotIn(TOKEN, body, name)
            forms += body.count('name="token" value="from-the-shell"')
        self.assertGreaterEqual(forms, 3)                    # 钱包比例两处、开着的小手机一处

    def test_local_only_badge_can_be_hidden(self):
        self.check(lambda **kw: pages.page(kw.pop("player", None), csrf=TOKEN, local_only_badge=False, **kw),
                   lambda body: body.replace(BADGE, ""))

    def test_bad_base_refused_before_touching_data(self):
        for bad in ("//evil.example/", "t/abc", "/a b/", '/a"b/', "/a?x", "/a#x", "/a<b/", "/a\\b/", "/a\nb/"):
            with self.assertRaises(ValueError, msg=bad):
                ui.norm_base(bad)
            with self.assertRaises(ValueError, msg=bad):
                pages.page(base=bad)
        self.assertEqual(ui.norm_base(""), "/")
        self.assertEqual(ui.norm_base("/t/abc"), "/t/abc/")
        self.assertFalse(os.path.exists(os.path.join(self.home, "board_seen.json")))


class TestBoardServerIsThin(Golden):
    def test_board_server_keeps_only_http(self):
        for name in ("CSS", "gather", "render", "_hero", "_chart", "_table", "_doc", "_header"):
            self.assertFalse(hasattr(board_server, name), name)
        for name in ("CSS", "doc", "header", "hero", "chart", "table", "avatar", "tab_bar", "sec", "ticket",
                     "pocket", "points_panel", "phone_icon", "phone_panel", "poster", "render", "plain"):
            self.assertTrue(callable(getattr(ui, name)) or name == "CSS", name)


FEED = """
from ashare_sim.feeds.base import QuoteSource, make_quote

class Feed(QuoteSource):
    def quotes(self, codes):
        return {c: make_quote(c, "示例" + c[-2:], 10.0, 10.0, open=10.0, high=10.0, low=10.0,
                              limit_up=11.0, limit_down=9.0, time="2026-12-11 15:00:00") for c in codes}

    def indices(self):
        return {k: {"name": k, "price": 3000.0, "prev_close": 3000.0, "change_pct": 0.0,
                    "time": "2026-12-11 15:00:00"} for k in ("sh000001", "sz399006")}
"""


class TestRenderProcess(Golden):
    """真的起一个子进程跑 python3 -m ashare_sim.render（行情用数据目录里配的假行情源，不出门）。"""

    def setUp(self):
        super().setUp()
        self.d = tempfile.mkdtemp(prefix="ashare-sim-test-render-")
        self.addCleanup(shutil.rmtree, self.d, True)
        feed = os.path.join(self.d, "feed.py")
        with open(feed, "w", encoding="utf-8") as f:
            f.write(FEED)
        with open(os.path.join(self.home, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"feed": feed + ":Feed"}, f)

    def proc(self, *args):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        env.pop("ASHARE_SIM_HOME", None)
        r = subprocess.run([sys.executable, "-m", "ashare_sim.render", "--home", self.home] + list(args),
                           cwd=REPO, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        return r.returncode, r.stdout.decode("utf-8"), r.stderr.decode("utf-8", "replace")

    def test_empty_table(self):
        code, out, _err = self.proc()
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("<!DOCTYPE html>"))
        self.assertIn("还没有机开户", out)
        self.assertIn(BADGE, out)
        code, out, _err = self.proc("--no-local-badge")
        self.assertNotIn(BADGE, out)

    def test_page_with_options_and_exit_codes(self):
        self.feed.set("600000", 10.0)
        self.open()
        self.run_cmd("纸条 周末一起看电影吧")
        code, out, _err = self.proc("--player", "alpha", "--tab", "pocket", "--base", "/t/abc/", "--csrf", "c-1")
        self.assertEqual(code, 0)
        self.assertIn('href="/t/abc/?player=alpha&amp;tab=orders"', out)
        self.assertIn('href="/t/abc/?player=alpha&amp;tab=pocket&amp;phone=1"', out)
        self.assertIn('action="/t/abc/allowance_rate"', out)
        self.assertIn('name="token" value="c-1"', out)
        self.assertEqual(self.proc("--player", "nobody")[0], 4)
        code, out, err = self.proc("--base", "//evil.example/")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("base", err)

    def test_errors_do_not_print_server_paths(self):
        self.feed.set("600000", 10.0)
        self.open()
        with open(os.path.join(self.home, engine.ACCOUNTS), "w", encoding="utf-8") as f:
            f.write("{坏了")
        code, out, err = self.proc("--player", "alpha")
        self.assertEqual(code, 1)
        self.assertIn("<!DOCTYPE html>", out)
        self.assertNotIn(self.home, out)
        self.assertNotIn(os.path.basename(self.home), out)
        self.assertIn(engine.ACCOUNTS, err)                   # 详情在标准错误
        # 本机看板照旧把坏文件的位置告诉家里人（只在自己电脑上）
        self.assertIn(engine.ACCOUNTS, board_server.page("alpha", token="t")[1])
