# -*- coding: utf-8 -*-
"""操盘手建档：第一次 open 先给开户指引、建档成功自动开户回档案卡；校验（名字、股龄、板块）和只改填错的；
只有机能建档、改档案、写宣言、换头像；老账户不拦交易、只提示、建档不动钱；板块改动留痕；
头像三种（默认、表情＋底色、12×12 自己画）存数据不存标记，看板上生成内联 SVG；档案页和成绩；
看好的板块按行业 ETF 当尺子对一句本周涨跌（尺子不露出来）。"""
import contextlib
import io
import re

from ashare_sim import briefing, commands, config, engine, profile, review, sector_ruler, store
from ashare_sim.feeds.base import INDEX_SH
from .fakes import on_screen
from .test_review import WeekData

import board_server
import cli
import mcp_server

AGES = ("今天刚开户", "一年新韭菜", "三年被套过", "十年老股民")
SECTORS = ("半导体", "人工智能", "算力", "机器人", "消费电子", "通信", "新能源车", "锂电", "光伏", "电力",
           "医药", "创新药", "白酒", "食品饮料", "银行", "券商", "保险", "房地产", "军工", "有色金属",
           "煤炭", "钢铁", "化工", "游戏传媒")
WARN = "入市有风险，投资需谨慎。"
HEART = "/".join(["............", "..44....44..", ".4444..4444.", "444444444444", "444444444444",
                  "444444444444", ".4444444444.", "..44444444..", "...444444...", "....4444....",
                  ".....44.....", "............"])


def human(command, player="alpha"):
    return commands.run(player, command, with_briefing=False, human=True)


def mcp_trade(command, player="alpha"):
    r = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": "trade", "arguments": {"command": command}}}, player)
    return r["result"]["content"][0]["text"]


def accounts():
    return store.load_json(engine.ACCOUNTS, {})


def prof(player="alpha"):
    return accounts()[player].get("profile") or {}


def no_six_digits(test, text):
    """程序里任何地方都不拿具体股票代码当例子。"""
    test.assertIsNone(re.search(r"(?<!\d)\d{6}(?!\d)", text), text)


class ProfileCase(WeekData):
    def make(self, cmd="建档 名字=青柠 股龄=3 板块=机器人,1,算力", player="alpha"):
        return self.run_cmd(cmd, player)

    def old_account(self, player="alpha"):
        """beta1 开的户：直接写账本，没有档案。"""
        accts = accounts()
        acct = accts[player] = engine.new_account(player)
        store.save_json(engine.ACCOUNTS, accts)
        review.start_row(acct)
        return acct


class TestGuide(ProfileCase):
    def test_first_open_is_a_guide_not_an_account(self):
        out = self.run_cmd("open")
        self.assertIn("欢迎来到机市", out)
        self.assertIn("建档", out)
        for word in AGES + SECTORS:
            self.assertIn(word, out)
        self.assertIn("最多三个", out)
        self.assertIn("建档 名字=", out)
        self.assertNotIn("alpha", accounts())                # 没开户
        self.assertEqual(store.read_jsonl("equity.jsonl"), [])
        no_six_digits(self, out)
        self.assertNotIn(WARN, out)

    def test_sector_order_is_fixed(self):
        self.assertEqual(tuple(profile.SECTORS), SECTORS)
        self.assertEqual(tuple(profile.AGES), AGES)
        out = self.run_cmd("open")
        pos = [out.index(s) for s in ("半导体", "人工智能", "算力", "机器人", "游戏传媒")]
        self.assertEqual(pos, sorted(pos))

    def test_open_again_after_account(self):
        self.make()
        self.assertIn("已经开过户", self.run_cmd("open"))


class TestCreate(ProfileCase):
    def test_profile_opens_account_and_returns_card(self):
        out = self.make()
        a = accounts()["alpha"]
        self.assertEqual(a["cash"], 50000.0)
        self.assertEqual(a["created"], "2026-12-07")
        p = a["profile"]
        self.assertEqual((p["name"], p["age"], p["sectors"]), ("青柠", "三年被套过", ["机器人", "半导体", "算力"]))
        self.assertEqual([r["kind"] for r in store.read_jsonl("equity.jsonl")], ["open"])   # 复盘起点
        for word in ("开户成功", "青柠", "三年被套过", "机器人", "半导体", "算力", "2026-12-07", "50,000.00"):
            self.assertIn(word, out)
        lines = out.splitlines()
        i = lines.index(WARN)                                  # 单独一行
        self.assertIn("下一步", lines[i + 1])
        self.assertNotIn("名字", "\n".join(lines[i:]))          # 档案卡在它上面
        self.assertIn("佣金万 2.5", out)                         # 规则照旧给
        no_six_digits(self, out)

    def test_numbers_and_words_both_work(self):
        self.make("建档 名字=阿尔法 股龄=十年老股民 板块=24")
        p = prof()
        self.assertEqual((p["age"], p["sectors"]), ("十年老股民", ["游戏传媒"]))

    def test_name_cleaning_and_length(self):
        self.make("建档 名字=青​柠‮\u0007 股龄=1 板块=1")
        self.assertEqual(prof()["name"], "青柠")

    def test_profile_resend_is_not_a_second_account(self):
        first = mcp_trade("建档 名字=青柠 股龄=3 板块=1")
        again = mcp_trade("建档 名字=青柠 股龄=3 板块=1")
        self.assertIn("已经收到过", again)
        self.assertIn("开户成功", again)                        # 回的是上次那张卡
        self.assertIn("开户成功", first)
        self.assertEqual(len(store.read_jsonl("equity.jsonl")), 1)


class TestValidation(ProfileCase):
    def test_each_wrong_item_is_named(self):
        cases = {
            "建档 名字=一二三四五六七八九十一二三 股龄=1 板块=1": "名字",
            "建档 名字=​‍ 股龄=1 板块=1": "名字",
            "建档 名字=青柠 股龄=五年 板块=1": "股龄",
            "建档 名字=青柠 股龄=5 板块=1": "股龄",
            "建档 名字=青柠 股龄=1 板块=1,2,3,4": "最多三个",
            "建档 名字=青柠 股龄=1 板块=1,半导体": "重复",
            "建档 名字=青柠 股龄=1 板块=区块链": "区块链",
            "建档 名字=青柠 股龄=1 板块=25": "25",
            "建档 名字=青柠 股龄=1 板块=": "板块",
        }
        for cmd, word in cases.items():
            out = self.run_cmd(cmd)
            self.assertIn(word, out, cmd)
            self.assertNotIn("alpha", accounts(), cmd)
            self.assertNotIn("开户成功", out, cmd)
            no_six_digits(self, out)

    def test_twelve_chars_is_fine(self):
        self.make("建档 名字=一二三四五六七八九十一二 股龄=1 板块=1")
        self.assertEqual(prof()["name"], "一二三四五六七八九十一二")

    def test_good_items_are_kept_and_only_the_wrong_one_is_redone(self):
        out = self.run_cmd("建档 名字=青柠 股龄=五年 板块=机器人,算力")
        self.assertIn("股龄", out)
        self.assertIn("不用重填", out)
        self.assertNotIn("alpha", accounts())
        out = self.run_cmd("建档 股龄=2")
        self.assertIn("开户成功", out)
        p = prof()
        self.assertEqual((p["name"], p["age"], p["sectors"]), ("青柠", "一年新韭菜", ["机器人", "算力"]))

    def test_missing_items_are_listed(self):
        out = self.run_cmd("建档 名字=青柠")
        self.assertIn("还差", out)
        self.assertIn("股龄", out)
        self.assertIn("板块", out)
        self.assertNotIn("alpha", accounts())

    def test_garbage_without_keys(self):
        out = self.run_cmd("建档 青柠 3 机器人")
        self.assertIn("名字=", out)
        self.assertNotIn("alpha", accounts())


class TestOnlyMachine(ProfileCase):
    def test_human_cannot_write_profile_motto_or_avatar(self):
        for cmd in ("建档 名字=青柠 股龄=1 板块=1", "profile name=x age=1 sectors=1"):
            self.assertIn("机自己", human(cmd), cmd)
        self.assertNotIn("alpha", accounts())
        self.make()
        for cmd in ("建档 板块=2", "宣言 替它写一句", "motto hi", "头像 表情=🐟 底色=蓝", "avatar 默认",
                    "头像 画=" + HEART, "档案 名字=别人"):
            self.assertIn("机自己", human(cmd), cmd)
        p = prof()
        self.assertEqual(p["sectors"], ["机器人", "半导体", "算力"])
        self.assertNotIn("motto", p)
        self.assertNotIn("avatar", p)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli.main(["alpha", "宣言", "替它写"])
        self.assertIn("机自己", buf.getvalue())

    def test_human_can_look(self):
        self.make()
        self.assertIn("青柠", human("档案"))
        self.assertIn("墨", human("头像 调色板"))


class TestOldAccount(ProfileCase):
    def test_old_account_trades_and_gets_a_light_hint_until_profiled(self):
        self.feed.set("600000", 10.0)
        self.old_account()
        self.assertIn("成交", self.run_cmd("buy 600000 100"))   # 不拦交易
        pos = self.run_cmd("position")
        self.assertIn("你还没有建档", pos.splitlines()[-1])
        b = briefing.briefing("alpha", mark=False)
        self.assertIn("你还没有建档", b.splitlines()[-1])
        before = accounts()["alpha"]
        rows = len(store.read_jsonl("equity.jsonl"))
        self.at("2026-12-09 10:00")
        out = self.run_cmd("建档 名字=老户 股龄=4 板块=5,6")
        self.assertNotIn("开户成功", out)
        self.assertIn(WARN, out)
        self.assertIn("2026-12-07", out)                         # 开户日期用原来的
        after = accounts()["alpha"]
        for k in ("cash", "positions", "created", "initial_cash", "index_base"):
            self.assertEqual(after[k], before[k], k)
        self.assertEqual(len([r for r in store.read_jsonl("equity.jsonl") if r.get("kind") == "open"]), 1)
        self.assertGreaterEqual(len(store.read_jsonl("equity.jsonl")), rows)
        self.assertNotIn("还没有建档", self.run_cmd("position"))
        self.assertNotIn("还没有建档", briefing.briefing("alpha", mark=False))

    def test_briefing_does_not_repeat_profile_every_day(self):
        self.make()
        b = briefing.briefing("alpha", mark=False)
        for word in ("青柠", "三年被套过", "机器人", WARN):
            self.assertNotIn(word, b)


class TestMotto(ProfileCase):
    def test_motto_set_change_and_limits(self):
        self.make()
        self.assertIn("宣言", self.run_cmd("宣言 不追高 不割肉"))
        self.assertEqual(prof()["motto"], "不追高 不割肉")
        self.run_cmd("motto 慢慢来​\u0000")
        self.assertEqual(prof()["motto"], "慢慢来")
        out = self.run_cmd("宣言 " + "字" * 31)
        self.assertIn("30", out)
        self.assertEqual(prof()["motto"], "慢慢来")
        self.run_cmd("宣言 " + "字" * 30)
        self.assertEqual(prof()["motto"], "字" * 30)
        self.assertIn("一句话", self.run_cmd("宣言 ​"))

    def test_motto_resend_and_change_back(self):
        self.make()
        self.run_cmd("宣言 甲")
        self.run_cmd("宣言 乙")
        self.run_cmd("宣言 甲")                                  # 改回去，不能被当成重发吃掉
        self.assertEqual(prof()["motto"], "甲")

    def test_motto_only_shown_when_written(self):
        self.make()
        h = board_server.page("alpha", token="t", view="profile")[1]
        self.assertNotIn('class="motto', h)
        self.assertNotIn("暂无", h)
        self.run_cmd("宣言 <b>慢慢来</b>")
        h = board_server.page("alpha", token="t", view="profile")[1]
        self.assertIn('class="motto', h)
        self.assertIn("&lt;b&gt;慢慢来&lt;/b&gt;", h)
        self.assertNotIn("<b>慢慢来", h)


class TestSectorLog(ProfileCase):
    def test_sector_changes_are_logged_name_and_age_are_not(self):
        self.make()
        self.at("2026-12-08 10:00")
        self.run_cmd("建档 板块=4,3")
        self.run_cmd("建档 名字=阿岳 股龄=4")
        self.at("2026-12-09 10:00")
        self.run_cmd("建档 板块=4,3")                            # 没变：不记
        p = prof()
        self.assertEqual((p["name"], p["age"], p["sectors"]), ("阿岳", "十年老股民", ["机器人", "算力"]))
        self.assertEqual(p["sector_log"], [{"date": "2026-12-08", "from": ["机器人", "半导体", "算力"],
                                            "to": ["机器人", "算力"]}])

    def test_page_shows_last_three(self):
        self.make()
        for i, s in enumerate(("1", "2", "3", "4", "5")):
            self.at("2026-12-%02d 10:00" % (8 + i))
            self.run_cmd("建档 板块=%s" % s)
        self.assertEqual(len(prof()["sector_log"]), 5)
        h = board_server.page("alpha", token="t", view="profile")[1]
        logs = re.findall(r'<div class="plog">(.*?)</div>', h)
        self.assertEqual([x[:5] for x in logs], ["12-12", "12-11", "12-10"])     # 新的在上面，最多 3 条
        self.assertIn("算力 → 机器人", logs[1])


class TestAvatar(ProfileCase):
    def test_emoji_accepts_one_emoji_in_its_many_shapes(self):
        self.make()
        for em in ("🐟", "❤️", "👍🏽", "👨‍👩‍👧", "🇨🇳", "1️⃣", "🏳️‍🌈", "🧑🏻‍🚀"):
            out = self.run_cmd("头像 表情=%s 底色=蓝" % em)
            self.assertEqual(prof()["avatar"], {"kind": "emoji", "emoji": em, "bg": "蓝"}, em)
            self.assertNotIn("不", out.split("\n")[0], em)

    def test_emoji_rejects_text_and_two(self):
        self.make()
        self.run_cmd("头像 表情=🐟 底色=蓝")
        for bad in ("🐟🐟", "鱼", "ab", "🐟a", "<b>", "‍", "🇨🇳🇺🇸", "1", "🏻", "🐟‍", "a⃣"):
            out = self.run_cmd("头像 表情=%s 底色=蓝" % bad)
            self.assertIn("表情", out, bad)
            self.assertEqual(prof()["avatar"]["emoji"], "🐟", bad)
        out = self.run_cmd("头像 表情=🐟 底色=紫")
        self.assertIn("底色", out)
        for w in ("赭", "红", "绿", "蓝", "黄", "灰"):
            self.assertIn(w, out)

    def test_drawing_with_slashes_or_newlines(self):
        self.make()
        out = self.run_cmd("头像 画=" + HEART)
        av = prof()["avatar"]
        self.assertEqual(av["kind"], "pixel")
        self.assertEqual(av["cells"], HEART.replace("/", ""))
        self.assertEqual(len(av["cells"]), 144)
        self.run_cmd("头像 默认")
        self.assertNotIn("avatar", prof())
        self.run_cmd("头像 画=\n" + HEART.replace("/", "\n"))
        self.assertEqual(prof()["avatar"]["cells"], HEART.replace("/", ""))
        self.assertNotIn("<", out)

    def test_drawing_errors_say_which_row(self):
        self.make()
        rows = HEART.split("/")
        bad_rows = rows[:11]
        self.assertIn("11 行", self.run_cmd("头像 画=" + "/".join(bad_rows)))
        short = list(rows)
        short[2] = short[2][:11]
        out = self.run_cmd("头像 画=" + "/".join(short))
        self.assertIn("第 3 行", out)
        self.assertIn("11", out)
        wrong = list(rows)
        wrong[4] = wrong[4][:6] + "x" + wrong[4][7:]
        out = self.run_cmd("头像 画=" + "/".join(wrong))
        self.assertIn("第 5 行", out)
        self.assertIn("第 7 个", out)
        nine = list(rows)
        nine[0] = "9" + nine[0][1:]
        self.assertIn("第 1 行", self.run_cmd("头像 画=" + "/".join(nine)))
        self.assertIn("一个格子", self.run_cmd("头像 画=" + "/".join(["." * 12] * 12)))
        self.assertNotIn("avatar", prof())

    def test_palette(self):
        out = self.run_cmd("头像 调色板")
        self.assertEqual(out, self.run_cmd("avatar palette"))
        for i, w in enumerate(("墨", "白", "赭", "红", "绿", "蓝", "黄", "灰"), 1):
            self.assertIn("%d %s" % (i, w), out)
        grid = [ln.strip() for ln in out.splitlines() if re.fullmatch(r"\s*[.1-8]{12}", ln)]
        self.assertEqual(len(grid), 12)
        self.assertEqual(profile.parse_cells("/".join(grid))[1], None)          # 示例照着发就能用
        no_six_digits(self, re.sub(r"[.1-8]{12}", "", out))                       # 画的格子不算

    def test_pixel_avatar_renders_as_inline_svg_rects(self):
        self.make()
        self.run_cmd("头像 画=" + HEART)
        h = board_server.page("alpha", token="t", view="profile")[1]
        svg = re.search(r'<svg[^>]*crispEdges[^>]*>(.*?)</svg>', h, re.S)
        self.assertIsNotNone(svg)
        filled = sum(1 for c in HEART if c not in "./")
        self.assertEqual(svg.group(1).count("<rect"), filled)
        self.assertEqual(set(re.findall(r'fill="([^"]+)"', svg.group(1))), {profile.PALETTE[3][2]})

    def test_tampered_avatar_data_cannot_inject(self):
        self.make()
        accts = accounts()
        accts["alpha"]["profile"]["avatar"] = {"kind": "pixel", "cells": '"><script>x</script>' + "." * 124}
        store.save_json(engine.ACCOUNTS, accts)
        h = board_server.page("alpha", token="t", view="profile")[1] + board_server.page("alpha", token="t")[1]
        self.assertEqual(h.count("<script"), h.count("<html"))       # 一页只有自己那个静态文件
        accts["alpha"]["profile"]["avatar"] = {"kind": "emoji", "emoji": "<img src=x>", "bg": '"><i id=x'}
        store.save_json(engine.ACCOUNTS, accts)
        h = board_server.page("alpha", token="t", view="profile")[1] + board_server.page("alpha", token="t")[1]
        self.assertNotIn("<img", h)
        self.assertNotIn('<i id=x', h)

    def test_default_avatar_is_first_char_with_stable_color(self):
        self.make()
        h1 = board_server.page("alpha", token="t")[1]
        h2 = board_server.page("alpha", token="t")[1]
        m = re.search(r'<span class="av s"[^>]*>.*?</span></span>', h1)
        self.assertIsNotNone(m)
        self.assertIn(">青<", m.group(0))
        self.assertIn(m.group(0), h2)


class TestBoard(ProfileCase):
    def test_hero_has_avatar_name_and_age_linking_to_profile(self):
        self.make()
        h = board_server.page("alpha", token="t")[1]
        hero = h.split('class="card hero"')[1].split('class="tabs"')[0]
        self.assertIn('href="/?player=alpha&amp;tab=profile"', hero)
        self.assertIn("青柠", hero)
        self.assertIn("三年被套过", hero)
        self.assertLess(hero.index("青柠"), hero.index("总资产"))
        self.assertIn("Content-Security-Policy", str(board_server.HEADERS))
        self.assertIn("img-src 'none'", board_server.HEADERS["Content-Security-Policy"])
        self.assertNotIn("script-src", board_server.HEADERS["Content-Security-Policy"])

    def test_old_account_hero_uses_player_name(self):
        self.old_account()
        h = board_server.page("alpha", token="t")[1]
        hero = h.split('class="card hero"')[1]
        self.assertIn('tab=profile', hero)
        self.assertNotIn("建档", h)                                # 看板上不加提醒

    def test_profile_page(self):
        self.make("建档 名字=青柠 股龄=3 板块=机器人,1,算力")
        self.run_cmd("宣言 慢慢来，比较快")
        self.run_cmd("头像 表情=🐟 底色=蓝")
        h = board_server.page("alpha", token="t", view="profile")[1]
        main = on_screen(h).split("<main>")[1]
        for w in ("青柠", "三年被套过", "机器人", "半导体", "算力", "慢慢来，比较快", "2026-12-07", "🐟", WARN,
                  "成绩", "档案"):
            self.assertIn(w, main)
        self.assertEqual(main.count('class="ptag"'), 3)
        self.assertIn("还没有成交", main)
        self.assertEqual(re.findall(r'<form[^>]*action="([^"]*)"', main), ["/avatar"])   # 只有换图片头像那一个
        self.assertLess(main.index("慢慢来"), main.index("成绩"))
        self.assertLess(main.index("成绩"), main.index(WARN))      # 那句话印在小票最底下
        for w in ("提醒", "暂无", "建档"):
            self.assertNotIn(w, main)

    def test_profile_scores_match_review(self):
        self.build_week()
        self.at("2026-12-11 15:40")
        h = board_server.page("alpha", token="t", view="profile")[1]
        main = h.split("<main>")[1]
        allrev = self.run_cmd("review all")
        self.assertIn("最大回撤 0.98%", allrev)
        self.assertIn('<b class="num">0.98</b><span class="u">%</span>', main)
        self.assertIn('<b class="num up">+1.56</b><span class="u">%</span>', main)   # 50780.7 / 50000，赚红
        self.assertIn('<b class="num">2</b><span class="u">笔</span>', main)          # 卖出
        self.assertIn('<b class="num">1</b><span class="u">笔</span>', main)          # 赚钱
        self.assertIn('<b class="num">50</b><span class="u">%</span>', main)          # 胜率
        self.assertNotIn("还没有成交", main)
        out = self.run_cmd("档案")
        for w in ("+1.56%", "卖出 2 笔", "赚钱 1 笔", "胜率 50%", "最大回撤 0.98%", WARN):
            self.assertIn(w, out)

    def test_profile_score_ignores_redeemed_principal(self):
        self.build_week()
        self.at("2026-12-14 10:00")
        self.feed.set("600000", 11.0, prev_close=11.0)
        st = store.load_json("points.json", {})
        st.setdefault("players", {})["alpha"] = {"upto": "2026-12-11", "balance": 5, "earned": 5, "spent": 0, "streak": 0}
        store.save_json("points.json", st)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            before = board_server.page("alpha", token="t", view="profile")[1]
            self.run_cmd("redeem 5")
            after = board_server.page("alpha", token="t", view="profile")[1]
        self.assertEqual(err.getvalue(), "")                  # 结积分那几步也没出错
        ret = lambda s: re.search(r'开户以来</span>.*?<b class="num[^"]*">([^<]+)<', s).group(1)   # noqa: E731
        self.assertEqual(ret(before), ret(after))

    def test_text_profile(self):
        self.make()
        out = self.run_cmd("档案")
        self.assertEqual(out, self.run_cmd("profile"))
        for w in ("青柠", "三年被套过", "机器人", "2026-12-07", "还没有成交", WARN):
            self.assertIn(w, out)
        no_six_digits(self, out)

    def test_help_and_mcp_tool_mention_profile(self):
        hlp = self.run_cmd("help")
        tools = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, "alpha")
        text = str(tools["result"])
        for w in ("建档", "档案", "宣言", "头像"):
            self.assertIn(w, hlp)
            self.assertIn(w, text)
        no_six_digits(self, hlp)


ETF_SECTORS = ("机器人", "半导体", "保险")


class TestSectorRuler(ProfileCase):
    def test_rulers_are_etfs_and_cover_most_sectors(self):
        from ashare_sim import rules
        for s, code in sector_ruler.RULER.items():
            self.assertIn(s, SECTORS)
            self.assertTrue(rules.is_supported(code) and rules.is_etf(code), s)
        self.assertGreaterEqual(len(sector_ruler.RULER), 20)

    def ruler_prices(self, day, robot, chip, prev=None):
        self.feed.set(sector_ruler.RULER["机器人"], robot, prev_close=prev or robot, name="尺子甲")
        self.feed.set(sector_ruler.RULER["半导体"], chip, prev_close=prev or chip, name="尺子乙")

    def week_with_sectors(self, chip=None):
        self.feed.set("600000", 10.0)
        self.make("建档 名字=青柠 股龄=3 板块=机器人,半导体,保险")
        self.run_cmd("buy 600000 1000")
        self.ruler_prices("2026-12-11", 1.0, 2.0)
        self.close_day("2026-12-11", 10.0, 10.0, 3000.0)        # 上周五收盘：尺子起点
        self.ruler_prices("2026-12-14", 1.05, chip or 2.0)
        self.close_day("2026-12-14", 10.1, 10.0, 3000.0)

    def test_records_only_chosen_sectors_once_a_day(self):
        self.at("2026-12-11 10:00")
        self.week_with_sectors()
        self.run_cmd("position")
        rows = store.read_jsonl(sector_ruler.FILE)
        self.assertEqual(sorted((r["date"], r["sector"]) for r in rows if r.get("close")),
                         [("2026-12-11", "半导体"), ("2026-12-11", "机器人"),
                          ("2026-12-14", "半导体"), ("2026-12-14", "机器人")])
        self.assertFalse([r for r in rows if r["sector"] == "保险" and r.get("close")])

    def test_week_line_in_review_and_board_without_showing_the_ruler(self):
        self.at("2026-12-11 10:00")
        self.week_with_sectors(chip=1.9)
        out = self.run_cmd("review")
        self.assertIn("机器人 +5.00%", out)
        self.assertIn("半导体 -5.00%", out)
        self.assertNotIn("保险", out)                             # 没有尺子的板块不出这一行
        h = board_server.page("alpha", token="t", tab="orders")[1]
        self.assertIn("机器人", h)
        self.assertIn("+5.00%", h)
        for code in sector_ruler.RULER.values():
            self.assertNotIn(code, out + h)
        for name in ("尺子甲", "尺子乙", "ETF"):
            self.assertNotIn(name, out + h + self.run_cmd("档案") + self.run_cmd("position"))

    def test_no_line_without_prices(self):
        self.at("2026-12-11 10:00")
        self.feed.set("600000", 10.0)
        self.make("建档 名字=青柠 股龄=3 板块=机器人")
        self.close_day("2026-12-11", 10.0, 10.0, 3000.0)
        self.close_day("2026-12-14", 10.0, 10.0, 3000.0)
        out = self.run_cmd("review")
        self.assertNotIn("看好", out)
        self.assertNotIn("机器人", board_server.page("alpha", token="t", tab="orders")[1].split('class="panel"')[1])
