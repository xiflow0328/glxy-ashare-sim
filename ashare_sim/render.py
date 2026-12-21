# -*- coding: utf-8 -*-
"""一次性渲染看板的一页，整页 HTML 打到标准输出。给外面的服务用子进程调：

  python3 -m ashare_sim.render --home 数据目录 [--player 机名] [--tab 页签] [--view 视图]
                               [--days 7|30|all] [--q 搜索词] [--page 页码]
                               [--base /站内前缀/] [--csrf 令牌] [--no-local-badge]
                               [--hall-link /hall/] [--phone[=home|=notice] [--not-seen]] [--cal 1|2027-01 [--day 2026-12-24]]

跟打开本机看板一样：先撮合到期挂单、补记收盘日线（任何一次调用都会做），然后只读；
页签红点照样记在数据目录的 board_seen.json。不算机看过早报，挂单提醒也留给机自己看。

  --tab     holdings / orders / pocket / points / profile（不认识的回持仓）
  --view    history（交易页签里的历史成交）、flow（积分明细）、notes（老地址：等于 --phone）
  --phone   小手机开着、进的是信息（页面地址里 phone=1 的时候给）；打开就算家里人看过了纸条
            --phone=home 是停在主屏（页面地址里 phone=home），什么都不算看过
            --phone=notice 是进通知（页面地址里 phone=notice），打开就算看过通知（--not-seen 不算）
  --phone-json   不画整页，只打一行 JSON：开着的小手机那一段（pages.phone_part），给页面上的脚本用；不撮合、不取行情
  --cal     小手机开着、进的是日历（页面地址里 cal= 的时候给；1 是这个月，2027-01 是看哪个月），--day 是点了哪天；打开就算看过（--not-seen 不算）
  --not-seen   手机照样开着，但不算看过：浏览器说这次请求是别的网站发起的（Sec-Fetch-Site 不是 same-origin / none）时给
  --base    页面里站内链接和表单 action 的前缀，默认 "/"
  --csrf    表单里隐藏令牌字段的值，默认空；校验是调用方的事
  --no-local-badge   顶栏不显示「只在这台电脑上能打开」
  --hall-link   页头右上角「账户 ｜ 大厅」开关里「大厅」指到哪：站内路径或 https 地址；不给就看设置里的大厅地址
              （hall_url，没配就没有开关），给空的就是不要开关

退出码：0 画好了；4 没有这台机（页面照样打出来）；1 出错了（打出来的是一句话的出错页，
不带服务器上的路径，详情在标准错误里）；2 参数不对（什么都不打到标准输出）。
"""
import argparse
import json
import sys
import traceback

from . import config, pages, ui

EXIT = {200: 0, 404: 4}


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        print("参数不对：%s" % message, file=sys.stderr)
        sys.exit(2)


def _args(argv):
    ap = _Parser(prog="python3 -m ashare_sim.render", description="一次性渲染看板的一页，HTML 打到标准输出",
                 allow_abbrev=False)
    ap.add_argument("--home", help="数据目录，默认 ~/.glxy-sim/ 或环境变量 ASHARE_SIM_HOME")
    ap.add_argument("--player")
    ap.add_argument("--tab")
    ap.add_argument("--view")
    ap.add_argument("--days")
    ap.add_argument("--q")
    ap.add_argument("--page")
    ap.add_argument("--base", default="/")
    ap.add_argument("--csrf", default="")
    ap.add_argument("--no-local-badge", dest="badge", action="store_false")
    ap.add_argument("--hall-link")
    ap.add_argument("--phone", nargs="?", const="1", choices=("1", "home", "notice"))
    ap.add_argument("--phone-json", action="store_true")
    ap.add_argument("--not-seen", dest="seen", action="store_false")
    ap.add_argument("--cal")
    ap.add_argument("--day")
    return ap.parse_args(argv)


def _write(out, text):
    data = text.encode("utf-8")
    buf = getattr(out, "buffer", None)
    if buf is not None:
        buf.write(data)
        buf.flush()
    else:
        out.write(text)
        out.flush()


def main(argv=None, stdout=None):
    """返回退出码。stdout 不给就是 sys.stdout（按字节写 UTF-8）。"""
    a = _args(sys.argv[1:] if argv is None else argv)
    stdout = sys.stdout if stdout is None else stdout
    try:
        ui.norm_base(a.base)
        ui.norm_hall_link(a.hall_link)
    except ValueError as ex:
        print("参数不对：%s" % ex, file=sys.stderr)
        return 2
    if a.home:
        config.configure(home=a.home)
    try:
        if a.phone_json:
            status, d = pages.phone_part(a.player, a.csrf, a.tab, a.view, a.days, a.q, a.page, a.base, a.seen)
            _write(stdout, json.dumps(d, ensure_ascii=False) + "\n")
            return EXIT.get(status, 1)
        status, body = pages.page(a.player, a.csrf, a.tab, a.view, a.days, a.q, a.page,
                                  base=a.base, local_only_badge=a.badge, error_detail=False,
                                  hall_link=a.hall_link, phone=a.phone, seen=a.seen,
                                  cal=a.cal, day=a.day)
    except Exception:
        traceback.print_exc(file=sys.stderr)
        status = 500
        if a.phone_json:
            return 1
        try:
            body = ui.plain("看板", "看板这次没生成出来。", a.badge)
        except Exception:
            traceback.print_exc(file=sys.stderr)
            body = ui.doc("看板", "<main>看板这次没生成出来。</main>")
    _write(stdout, body)
    return EXIT.get(status, 1)


if __name__ == "__main__":
    sys.exit(main())
