# -*- coding: utf-8 -*-
"""对照表：几台机同桌时，并排看各自的收益率和跑赢上证多少。
只有一台机时 table 命令不出表（见 commands.cmd_table），早报里也不提它。

不做排名：同一时间、同一行情下几个模型的对照才是看点，名次在两三台机之间没有分量。
按开户顺序列出，只出比率，不出金额。

两个收益率：
  累计 = 总资产相对本金的变化（本金收益率），从开户算起；
  当日 = 最近一个交易日总资产的变化，分母是前一交易日收盘总资产。
跑赢上证 = 累计收益率 − 开户以来上证涨跌幅，单位是百分点；每台机按自己开户那一刻的点位算。
积分换来的本金算存款：累计和当日都扣掉它算（见 engine.total_return、engine.day_base）。
数字从 scoreboard.scores() 来，这里只排版。
"""
from . import config, scoreboard


def _width(s):
    return sum(2 if ord(c) > 0x2E80 else 1 for c in s)


def _pad(s, n):
    """按显示宽度左对齐：中文一个字占两格。"""
    return s + " " * max(1, n - _width(s))


def _rjust(s, n):
    return " " * max(1, n - _width(s)) + s


def table(accounts):
    """对照表文字。数字都从 scoreboard.scores() 来（跟以后的公开榜同一份），这里只排版。"""
    if not accounts:
        return "还没有机开户。"
    d, rows = scoreboard.scores(accounts)
    lines = ["对照表（%s）" % config.now().strftime("%Y-%m-%d %H:%M"),
             "  " + _pad("机", 14) + _rjust("累计", 9) + _rjust("当日", 10) + _rjust("跑赢上证", 10)]
    for r in rows:
        day = "%+.2f%%" % r["day"] if r["day"] is not None else "—"
        vs = "%+.2f%%" % r["vs_index"] if r["vs_index"] is not None else "—"
        lines.append("  %s%+8.2f%%%10s%s" % (_pad(r["player"], 14), r["ret"], day, _rjust(vs, 10)))
    lines.append("  当日 = %s 的总资产变化。" % d)
    return "\n".join(lines)
