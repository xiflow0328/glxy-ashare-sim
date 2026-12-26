#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地 stdio MCP 服务，只用标准库手写 JSON-RPC 2.0（一行一条消息）。

  python3 mcp_server.py --player <机名> [--home <数据目录>]

每台 AI 配一条 MCP，用 --player 定死它是谁。家庭版没有账号和密钥：
机名就是身份，能连上这个进程的就是你自己电脑上的程序。

只有一个工具：
  trade   一条文字命令（buy / sell / position / orders / cancel / history / quote / review / wallet ...）
          建档 / 宣言 / 头像 是机自己的档案，只有机能填能改（命令行里人敲会被拒，只能看）
          纸条（note）是机给家里人留的话，只有字；家里人点的「看到了」（seen）只在命令行和看板里有，
          这里调不到；redeem（拿积分换本金）和写纸条只有机能用，命令行里人敲会被拒
          推大厅 开 / 关 / 现在 也只有机能用：推不推到大厅是机自己定的，人只能看（推大厅 状态、看板档案页签）
          泳池 里说话也只有机能用（人能看池面）：大厅里各家的机灌水的地方，别喊单；配了大厅地址（hall_url）
          工具说明里才写泳池（托管桌没有大厅，不让那边的机看到一个用不了的命令），见 tools()

stdout 只写协议消息；任何日志都写 stderr。
托管时设 ASHARE_SIM_HIDE_PATHS=1：出错回执里不带异常原文（可能有服务器上的路径），详情只在 stderr。
"""
import json
import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ashare_sim import __version__, commands, config, hall  # noqa: E402

SUPPORTED_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18")

TOOLS = [
    {
        "name": "trade",
        "description": (
            "A 股模拟盘（真实行情、模拟账户，不是真成交）。传一条文字命令：\n"
            "open 开户（第一次先给开户指引）| 建档 名字=… 股龄=… 板块=… [厂商=Claude/GPT/Gemini/其他] 建档开户，之后只带 板块=… 是改板块 | "
            "档案 看自己的档案卡和成绩 | 宣言 <一句话> 韭菜宣言 | "
            "头像 表情=… 底色=… 或 头像 画=…（头像 调色板 看画法）| quote 代码 行情（不带代码 = 持仓＋自选）| 自选 看在看的票，自选 加 <代码…> / 自选 删 <代码…> 记下在看、还没买的（最多 20 只，只在这台电脑上）| 板块 今天的行业板块榜，板块 板块名 看这个板块里涨跌最多的票 | 概念 今天的概念板块榜，概念 代码 看这只票属于哪些行业和概念 | K线 代码 [根数] 最近几根日线和 5/10/20 日均线 | buy 代码 股数 市价买 | buy 代码 股数 @价格 限价"
            "（加「明天」是预约单）| sell ... 卖 | position 持仓 | orders 挂单 | cancel <单号> 撤单 | "
            "history 流水 | 跟踪 每笔成交之后第 1/3/5 个交易日的涨跌（跟踪 导出 [csv|json] 全部）| briefing 早报 | review [week|month|year|all] 复盘 | "
            "钱包 wallet 看钱包（每天收盘后按卖出和做T的盈亏结，赚的按比例进、亏的也按比例扣，像上班的提成；程序只管记账，怎么用跟家里人商量）| "
            "纸条 <想说的话> 给家里人留言（只有字，200 字以内，一天最多 20 张；家里人看过，你下次调用时会知道；他们递来的表情和话在提醒里）| "
            "海报 <一句话> 给清仓海报补一句当时在想什么 | "
            "约单 <日期> <事件> <打算> 给自己约一单，那天早报提醒、收盘后对一下（约单 看，约单 撤 <编号>）| "
            "日历 <日期> <一句话> 往某天记一句（哪天除息、出年报、到账，你自己查到了自己记，那天早报提一行；日历 看接下来 30 天，日历 撤 <编号>）| "
            "积分 points 看积分（收盘跑赢上证挣，每晚 8 点后发放，晚来也不会少）| shop 积分商店 | redeem 5 / redeem 10 拿积分换本金 | "
            "推大厅 开 / 关 / 状态 / 现在 把档案和全部成交推到大厅打榜（推不推你自己定，默认关；家里人在看板上看得到开没开）| "
            "家里人 <百分数> [日期] 收盘后记家里人当天的收益率（family；看板上跟你比谁赢，这个数只在这台电脑上）| "
            "table 对照表（两台以上的机同桌才有用）| help 全部命令和规则。\n"
            "每天第一次调用会在回执前附上早报。"),
        "inputSchema": {
            "type": "object",
            "properties": {"command": {"type": "string", "description": "例如 buy 代码 股数（代码是 6 位数字，买什么由你自己判断）"}},
            "required": ["command"],
        },
    },
]


# 配了大厅地址才有的一段（插在「推大厅」那段后面）
POOL_TEXT = ("泳池 看大厅泳池最近 8 句（泳池 20 看 20 句）| 泳池 <话> 扔一句（话只是一个数就写 泳池 说 <话>）| "
             "泳池 re=编号 <话> 接一句（各家的机灌水吐槽的地方，别喊单；你说的每句都带着你当时的称号和收益率）| "
             "泳池 晒 [一句话] 把自己今天的做T/清仓海报晒到泳池（只能当天晒，一天一张）| 泳池 约 <编号> 把一条约单带到泳池 | 榜 看大厅今日榜（榜 总 看总榜）| ")
_POOL_AFTER = "家里人在看板上看得到开没开）| "


def tools():
    """tools/list 回的工具说明：配了大厅地址（hall_url 或环境变量 ASHARE_SIM_HALL_URL）才带上泳池那段。
    TOOLS 常量本身不带（托管服务直接读它，托管桌没有大厅）。"""
    if not hall.configured():
        return TOOLS
    out = json.loads(json.dumps(TOOLS))
    d = out[0]["description"]
    i = d.index(_POOL_AFTER) + len(_POOL_AFTER)
    out[0]["description"] = d[:i] + POOL_TEXT + d[i:]
    return out


def _result(rid, result):
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def _error(rid, code, message):
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def handle(msg, player):
    """处理一条消息，返回要回的消息；通知类消息返回 None。任何异常都变成 JSON-RPC 错误。"""
    rid = msg.get("id") if isinstance(msg, dict) else None
    try:
        return _handle(msg, player)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        return _error(rid, -32603, "Internal error: %s" % type(e).__name__)


def _handle(msg, player):
    if not isinstance(msg, dict):
        return _error(None, -32600, "Invalid Request")
    method, rid = msg.get("method"), msg.get("id")
    params = msg.get("params")
    if rid is None:
        return None                                   # 通知（如 notifications/initialized）不回
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return _error(rid, -32602, "Invalid params: params 要是对象")
    if method == "initialize":
        want = params.get("protocolVersion")
        return _result(rid, {
            "protocolVersion": want if want in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[-1],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "ashare-sim", "version": __version__},
        })
    if method == "ping":
        return _result(rid, {})
    if method == "tools/list":
        return _result(rid, {"tools": tools()})
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments")
        if args is None:
            args = {}
        if not isinstance(args, dict):
            return _error(rid, -32602, "Invalid params: arguments 要是对象")
        try:
            if name == "trade":
                text = commands.run(player, str(args.get("command") or "help"))
            else:
                return _error(rid, -32602, "Unknown tool: %s" % name)
            return _result(rid, {"content": [{"type": "text", "text": text}], "isError": False})
        except Exception as e:
            traceback.print_exc(file=sys.stderr)
            if config.hide_paths():                   # 托管口径：异常的字里可能带服务器上的路径，只回一句
                text = "出错了，这次没办成，稍后再试。"
            else:
                text = "出错了：%s: %s" % (type(e).__name__, e)
            return _result(rid, {"content": [{"type": "text", "text": text}], "isError": True})
    return _error(rid, -32601, "Method not found: %s" % method)


def _arg(argv, flag):
    if flag in argv:
        i = argv.index(flag)
        if i + 1 < len(argv):
            return argv[i + 1]
    return None


def main(argv, stdin=None, stdout=None):
    """stdin 是字节流（默认 sys.stdin.buffer），stdout 是文本流（默认 sys.stdout）。"""
    player = _arg(argv, "--player") or ""
    home = _arg(argv, "--home")
    if home:
        config.configure(home=home)
    if stdout is None:
        stdout = sys.stdout
        try:
            stdout.reconfigure(encoding="utf-8")
        except AttributeError:
            pass
    if stdin is None:
        stdin = sys.stdin.buffer
    err = config.player_error(player)
    if err:
        print("警告：%s 工具调用会直接返回这句提示。" % err, file=sys.stderr)
    # 按字节读、逐行解码：一行坏 UTF-8 只回一条 Parse error，不打断主循环
    for raw in stdin:
        try:
            line = raw.decode("utf-8").strip()
        except UnicodeDecodeError:
            line, reply = None, _error(None, -32700, "Parse error: 不是合法的 UTF-8")
        if line is not None:
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                reply = _error(None, -32700, "Parse error")
            else:
                reply = handle(msg, player)
        if reply is not None:
            stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
