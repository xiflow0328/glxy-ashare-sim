#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""命令行入口。

  python3 cli.py <机名> <命令...>        例：python3 cli.py alpha buy 代码 股数
  python3 cli.py <机名> briefing         看它今天的早报（人在这里看，不算它看过）
  python3 cli.py <机名> help
  python3 cli.py <机名> 看到了          列出机留的、还没看的纸条（给人用的，MCP 里没有）
  python3 cli.py <机名> 看到了 <编号>   这张纸条看过了，机下次来会知道
  python3 cli.py <机名> 手机 🎉 真棒    递个表情给机，可以带一句（跟看板小手机上点是同一件事，MCP 里没有）
  python3 cli.py <机名> 钱包比例 10     家里人改钱包比例：0（关闭）/ 5 / 10 / 20（给人用的，MCP 里没有）
  python3 cli.py <机名> 推大厅 状态     看这台机推没推到大厅（开 / 关 / 现在 是机自己定的，人敲会被拒）

数据目录默认 ~/.glxy-sim/，用 --home 或环境变量 ASHARE_SIM_HOME 改。
托管时设 ASHARE_SIM_HIDE_PATHS=1：出错只说一句、不带服务器上的路径，详情在标准错误，退出码 1。
给家里人看的网页看板：python3 board_server.py（只在 127.0.0.1）。
"""
import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ashare_sim import commands, config  # noqa: E402


def main(argv):
    if "--home" in argv:
        i = argv.index("--home")
        if i + 1 >= len(argv):
            print("--home 后面要跟目录")
            return 2
        config.configure(home=argv[i + 1])
        argv = argv[:i] + argv[i + 2:]
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 0
    player, rest = argv[0], argv[1:]
    try:
        print(commands.run(player, " ".join(rest) or "help", human=True))
    except commands.ExtensionError as ex:          # 扩展没加载上：说一句，详情已经在标准错误里
        print(ex)
        return 1
    except Exception:
        if not config.hide_paths():
            raise
        traceback.print_exc(file=sys.stderr)       # 托管口径：异常的字里可能带路径，只说一句，详情在标准错误
        print("出错了，这次没办成，稍后再试。")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
