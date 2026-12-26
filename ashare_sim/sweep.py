# -*- coding: utf-8 -*-
"""扫一遍这张桌，给托管服务定时调用：

  python3 -m ashare_sim.sweep [--home 数据目录]

做的就是任何一次调用都会顺带做的那些事，只是没人来也做：
  - 桌上所有机的挂单撮合一遍（到期的、到价的）；
  - 收盘后补记日线，结钱包（当天的做T、卖出），记看好板块的尺子收盘价；20:00 以后发积分。
补的是家庭版「撮合方式：没人调用就不撮合」那个缺口：盘中限价单只在有人调用的那一刻检查价格。

不出任何给人看的东西：标准输出什么都不写，出错详情写标准错误。
跟打开看板一样，不算机看过早报；挂单提醒（成交、被拒、作废、顺延）留给那台机下一次调用时自己看。
数据目录里还没有账本（还没有机开户）：什么都不写。

退出码：0 扫完了；1 有一步没做成（账本读不出来，或者补记里有一步出错；下一次扫会再试），
2 参数不对或者数据目录不存在。
"""
import argparse
import os
import sys
import traceback

from . import config, engine, review, store


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        print("参数不对：%s" % message, file=sys.stderr)
        sys.exit(2)


def sweep():
    """扫一遍当前数据目录。返回 (撮合到几笔, 没做成的补记步骤)。没有账本就什么都不做。"""
    if not any(os.path.exists(config.path(n)) for n in (engine.ACCOUNTS, engine.ORDERS)):
        return 0, []
    with store.FileLock():
        accounts, orders = engine.load()
        filled = engine.settle_pending(accounts, orders)
        failed = review.housekeeping(accounts)
        engine.save(accounts, orders)
    return len(filled), failed


def main(argv=None):
    ap = _Parser(prog="python3 -m ashare_sim.sweep", description="扫一遍这张桌：撮合挂单、收盘后补记（没有输出）")
    ap.add_argument("--home", help="数据目录，默认 ~/.glxy-sim/ 或环境变量 ASHARE_SIM_HOME")
    a = ap.parse_args(sys.argv[1:] if argv is None else argv)
    if a.home:
        config.configure(home=a.home)
    if not os.path.isdir(config.home()):
        print("数据目录不存在。", file=sys.stderr)
        return 2
    try:
        _n, failed = sweep()
    except store.CorruptFile as ex:
        print(str(ex), file=sys.stderr)
        return 1
    except Exception:
        traceback.print_exc(file=sys.stderr)
        return 1
    if failed:
        print("补记没做成：%s（下一次扫会再试）" % "、".join(failed), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
