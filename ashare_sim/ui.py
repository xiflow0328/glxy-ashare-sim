# -*- coding: utf-8 -*-
"""看板的样式和小部件：整段 CSS、整页骨架、顶栏、总资产卡、走势图、头像、页签、小节标题、
档案小票、钱包、积分、小手机……这些「拼 HTML 的函数」都在这里，本机看板（board_server.py）
和一次性渲染入口（python3 -m ashare_sim.render）共用一份。

只拼字符串，不取数、不读写文件（除了导入时读一次 board.js）、不碰锁：数据由 pages.gather() 备好（vm），这里只管画。
页面里所有数据都做 HTML 转义；不引任何外部资源，只有一个自己的静态脚本（board.js，SCRIPT 是它的内容），没有它页面照样能用。

整页 render() / plain() 有几个可选参数，默认值就是没配大厅的本机看板现在的样子：
  base              站内链接和表单 action 的前缀（默认 "/"：/?player=…、/phone、/allowance_rate）
  csrf              表单里隐藏令牌字段的值（本机看板是启动时随机生成的令牌）
  local_only_badge  顶栏那颗「只在这台电脑上能打开」的胶囊显不显示
  hall_link         大厅的地址（站内路径或 https 地址）：给了，页头右上角就出现「账户 ｜ 大厅」两格开关
"""
import hashlib
import html
import os
import re
from datetime import date, datetime, timedelta
from urllib.parse import quote, urlencode

from . import allowance, config, engine, notice, phone, points, profile, rules, tradecal

def e(x):
    return html.escape(str(x), quote=True)


def _m(x):
    return engine._m(x)


def _md(d):
    return d[5:] if d else ""



HIST_DAYS = (("7", "7天"), ("30", "30天"), ("all", "全部"))
HIST_DEFAULT = "30"
HIST_Q_MAX = 20
WEEKDAY = "一二三四五六日"
SESSION_WORD = {"pre": "开盘前", "am": "上午盘中", "noon": "午休", "pm": "下午盘中"}


def norm_base(base):
    """站内链接的前缀：以 / 开头、以 / 结尾；空的当 "/"。带空白、引号、尖括号、反斜杠、? #，
    或者 // 开头（会被浏览器当成别的网站）的，抛 ValueError。"""
    base = "/" if base is None or base == "" else base
    if (not isinstance(base, str) or not base.startswith("/") or base.startswith("//")
            or any(c.isspace() or c in "\"'<>\\?#" or ord(c) < 32 for c in base)):
        raise ValueError("base 要是 / 开头的站内路径，比如 /t/abc/")
    return base if base.endswith("/") else base + "/"


class Links:
    """站内链接。base 默认 "/"，拼出来跟本机看板一个字不差：/?player=…&tab=…、/phone、/allowance_rate。"""

    def __init__(self, base="/"):
        self.base = norm_base(base)

    def url(self, player, tab):
        return "%s?player=%s&tab=%s" % (self.base, quote(player, safe=""), tab)

    def profile(self, player):
        return "%s?player=%s&tab=profile" % (self.base, quote(player, safe=""))

    def here(self, player, tab, hist=None, flow=False):
        """这一页自己的地址：页签；历史成交带上它的筛选和页码，积分明细带 view=flow。"""
        if tab == "orders" and hist is not None:
            return self.hist(player, hist["days"], hist["q"], hist["page"])
        return self.url(player, tab) + ("&view=flow" if tab == "points" and flow else "")

    def hist(self, player, days=None, q="", page=None):
        """历史成交的地址。参数顺序固定：player, tab, view, days, q, page；默认值不写进去。"""
        u = self.url(player, "orders") + "&view=history"
        extra = []
        if days and days != HIST_DEFAULT:
            extra.append(("days", days))
        if q:
            extra.append(("q", q))
        if page and page > 1:
            extra.append(("page", str(page)))
        return u + ("&" + urlencode(extra) if extra else "")

    def avatar(self, player, sha):
        """图片头像的地址：看板自己的路由，带指纹前 16 位（换了图地址就变，浏览器可以一直存着）。"""
        return "%savatar?player=%s&v=%s" % (self.base, quote(player, safe=""), sha[:16])

    def action(self, name):
        """表单提交到哪：phone、allowance_rate；空的就是首页（历史成交的搜索框）。"""
        return self.base + name


ROOT = Links("/")


# ── 渲染 ──

CSS = """
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:#F4F3EE;color:#1F1E1D;font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Microsoft YaHei","Noto Sans CJK SC","Source Han Sans SC","Segoe UI",sans-serif}
.serif{font-family:'Songti SC','Noto Serif SC','Source Han Serif SC',serif;font-weight:900}
header{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px;padding:14px 32px;border-bottom:1.5px solid #1F1E1D}
.brand{display:flex;align-items:center;gap:12px}
.logo{width:34px;height:34px;border-radius:8px;background:#1F1E1D;display:flex;align-items:center;justify-content:center;flex:none}
h1{margin:0;font-size:22px}
h2{margin:0 0 12px;font-size:17px}
h2.next{margin-top:18px}
.sub,.label{font-size:12px;color:#6B6A66}
.label{font-size:13px}
.chips{display:flex;flex-wrap:wrap;gap:8px;font-size:13px;color:#4A4945}
.chip{padding:6px 12px;border-radius:999px;background:#ECEAE2}
.chip.line{background:#FFFFFF;border:1px solid #1F1E1D}
nav{max-width:1180px;margin:0 auto;padding:18px 24px 0;display:flex;flex-wrap:wrap;gap:8px}
nav a{padding:6px 14px;border-radius:999px;border:1px solid #1F1E1D;background:#FFFFFF;color:#1F1E1D;text-decoration:none;font-size:14px}
nav a.on{background:#1F1E1D;color:#FFFFFF}
main{max-width:920px;margin:0 auto;padding:24px 24px 40px}
.tabs{display:flex;align-items:flex-end;gap:6px;padding-left:16px;margin-bottom:-1.5px;position:relative;z-index:1}
.tab{font-family:'Songti SC','Noto Serif SC','Source Han Serif SC',serif;font-weight:700;font-size:16px;color:#6B6A66;background:#ECEAE2;border:1.5px solid #1F1E1D;border-bottom:none;border-radius:12px 12px 0 0;padding:7px 18px;margin-bottom:1.5px;text-decoration:none}
.tab.on{color:#1F1E1D;background:#FFFFFF;border-bottom:1.5px solid #FFFFFF;margin-bottom:0;padding-bottom:8.5px}
.tab .dot{display:inline-block;width:7px;height:7px;border-radius:50%;background:#D9483B;margin-left:6px;vertical-align:middle}
.panel{background:#FFFFFF;border:1.5px solid #1F1E1D;border-radius:14px;padding:26px 28px;display:flex;flex-direction:column;gap:30px}
.panel .card{border:none;border-radius:0;padding:0;background:none}
.card{background:#FFFFFF;border:1.5px solid #1F1E1D;border-radius:14px;padding:22px 24px}
.hero{padding:26px 28px}
main>.hero{margin-bottom:22px}
.top{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:stretch;gap:16px 40px}
.bigline{display:flex;flex-wrap:wrap;align-items:center;gap:12px;margin-top:4px}
.big{font-size:46px;line-height:1.15}
.badge{display:inline-flex;align-items:center;gap:6px;padding:6px 12px;border-radius:999px;background:#1F1E1D;color:#FFFFFF;font-size:13px;font-weight:600}
.ret{margin-top:8px;font-size:14px;color:#4A4945}
.ret .up,.ret .down{font-weight:600}
.fam{white-space:nowrap}
@media (max-width:480px){.fam{display:block}.fam .sep{display:none}}
.kv{display:grid;grid-template-rows:auto auto;grid-auto-flow:column;grid-auto-columns:max-content;gap:6px 36px;margin-top:14px;font-size:13px;font-weight:600;color:#1F1E1D;font-variant-numeric:tabular-nums}
.kv .k{font-weight:400;color:#6B6A66;margin-right:8px}
@media (min-width:860px){.kv{display:flex;flex-wrap:wrap;gap:6px 30px}.kv>span{white-space:nowrap}.kv .idx{display:none}}
@media (max-width:859px){.kv .k{display:inline-block;min-width:5.4em}}
@media (max-width:640px){.kv{grid-auto-flow:row;grid-template-rows:none;grid-template-columns:max-content max-content;gap:6px 20px}}
@media (max-width:380px){.kv{gap:6px 14px;font-size:12px}}
.up{color:#C8463D}
.down{color:#2F8A5B}
.chart{display:block;width:100%;height:120px;margin-top:18px;overflow:visible}
.legend{display:flex;gap:18px;font-size:12px;color:#6B6A66}
.key{display:inline-block;width:14px;height:3px;border-radius:2px;vertical-align:middle;margin-right:4px}
.empty{margin:18px 0 0;font-size:13px;color:#6B6A66}
.tw{overflow-x:auto}table{width:100%;border-collapse:collapse;font-size:14px;font-variant-numeric:tabular-nums}
th{font-weight:400;font-size:12.5px;color:#6B6A66;text-align:right;padding:8px 0 8px 14px;border-top:1px solid #E4E1D8;white-space:nowrap}
td{text-align:right;padding:11px 0 11px 14px;border-top:1px solid #E4E1D8;white-space:nowrap}
th:first-child,td:first-child{text-align:left;padding-left:0}
.row{display:flex;justify-content:space-between;gap:12px;padding:12px 0;border-top:1px solid #E4E1D8;font-size:14px}
.act{padding:12px 0;border-top:1px solid #E4E1D8;font-size:14px;color:#4A4945}
.muted{color:#6B6A66}
.hcol{display:inline-grid;justify-items:center}.hcol>span{grid-area:1/1}
.hgh{visibility:hidden;height:0;overflow:hidden;font-size:14px}.hgh.hgl{font-size:12.5px}
.compact table{font-size:13px}
.compact th,.compact td{padding-left:10px}
.compact th{font-size:12px}\n.compact th:first-child,.compact td:first-child{padding-left:0}
.h2row{display:flex;justify-content:space-between;align-items:baseline;gap:12px;margin:0 0 12px}
.h2row h2{margin:0}
.h2row.next{margin-top:18px}
.more{font-size:13px;color:#4A4945;text-decoration:none;white-space:nowrap}
.more:hover{text-decoration:underline}
.filters{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px 16px;margin-bottom:12px}
.seg{display:inline-flex;gap:4px}
.seg a{padding:4px 12px;border-radius:999px;border:1px solid #D6D3C8;color:#4A4945;text-decoration:none;font-size:13px}
.seg a.on{background:#1F1E1D;border-color:#1F1E1D;color:#FFFFFF}
form.search{margin:0;display:flex;gap:6px}
.search input{width:150px;height:32px;padding:0 12px;border:1px solid #D6D3C8;border-radius:999px;background:#FFFFFF;font:inherit;font-size:13px;color:#1F1E1D}
.search button{min-height:32px;padding:0 14px;font-size:13px}
.sum{font-size:13px;color:#4A4945;margin-bottom:6px}
.hist th:nth-child(-n+3),.hist td:nth-child(-n+3){text-align:left}
.compact .hist th:nth-child(2),.compact .hist td:nth-child(2),.compact .hist th:nth-child(3),.compact .hist td:nth-child(3){padding-left:18px}
.pager{display:flex;justify-content:center;gap:18px;margin-top:14px;font-size:13px}
.hhead{display:flex;justify-content:space-between;align-items:baseline;gap:12px}
.hhead a{color:#1F1E1D}
.pager a{color:#1F1E1D;text-decoration:none;font-weight:600}
.tag{display:inline-block;width:15px;height:15px;line-height:15px;margin-right:6px;border-radius:4px;font-size:9.5px;font-family:-apple-system,"Segoe UI",sans-serif;font-weight:600;text-align:center;vertical-align:1px}
.tag.buy{color:#C8463D;background:#F7E3E0}
.tag.sell{color:#2F8A5B;background:#E0EFE6}
.wallet{margin-top:8px;color:#C4623F}
.wallet.num{font-size:42px}
.wallet.down{color:#2F8A5B}
.wallet.off{margin-top:0;font-family:'Songti SC','Noto Serif SC','Source Han Serif SC',serif;font-weight:900;font-size:24px;color:#6B6A66}
form.rates{margin:12px 0 0;display:flex;flex-wrap:wrap;align-items:center;gap:8px 10px}
.ratebox{margin-top:10px}
.ratebox summary{display:inline-block;list-style:none;cursor:pointer;font-size:13px;color:#4A4945;padding:4px 12px;border:1px solid #D6D3C8;border-radius:999px}
.ratebox summary::-webkit-details-marker{display:none}
.ratebox[open] summary{border-color:#1F1E1D;color:#1F1E1D}
.ratebox .rates{margin-top:10px}
.rates label{position:relative;cursor:pointer}
.rates input{position:absolute;opacity:0;width:1px;height:1px;margin:0}
.rates label span{display:inline-block;padding:4px 12px;border-radius:999px;border:1px solid #D6D3C8;color:#4A4945;font-size:13px}
.rates input:checked+span{background:#1F1E1D;border-color:#1F1E1D;color:#FFFFFF}
.rates input:focus-visible+span{outline:2px solid #DA7756;outline-offset:2px}
.rates button{min-height:30px;padding:0 14px;font-size:13px}
.rates .muted{font-size:12px}
.gain{margin-top:6px;font-size:13px;font-weight:600}
.points{font-size:36px;margin-top:4px;color:#1F1E1D}
.sec{font-size:13px;color:#6B6A66;margin:0 0 10px}
.sec b{font-family:'Songti SC','Noto Serif SC','Source Han Serif SC',serif;font-size:17px;font-weight:900;color:#1F1E1D;margin-right:8px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:10px}
.gitem{display:flex;flex-direction:column;gap:2px;padding:10px 12px;border:1.5px solid #E4E1D8;border-radius:12px;font-size:14px}
.gitem.ok{border-color:#1F1E1D}
.gitem b{font-size:15px}
.gitem small{font-size:12px;color:#6B6A66}
.flow th:nth-child(2),.flow td:nth-child(2){text-align:left}
.rule{margin-top:10px;font-size:12px;color:#6B6A66;line-height:1.6}
.pay td{vertical-align:baseline}
.pay th:nth-child(2),.pay td:nth-child(2){text-align:left;white-space:normal;overflow-wrap:anywhere}
form{margin:16px 0 0}
button{min-height:44px;padding:0 20px;border:0;border-radius:999px;background:#1F1E1D;color:#FFFFFF;font-size:15px;font-weight:600;cursor:pointer;font-family:inherit}
.small{padding:18px 24px;font-size:13px;color:#4A4945;line-height:1.7}
footer{max-width:1180px;margin:0 auto;padding:0 24px 32px;font-size:12px;color:#6B6A66;text-align:center}
.who{display:inline-flex;align-items:center;gap:12px;margin-bottom:16px;color:#1F1E1D;text-decoration:none;max-width:100%}
.who .nm{display:flex;align-items:baseline;gap:8px;min-width:0}
.who b{font-size:17px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.who .sub{white-space:nowrap}
.who:hover b{text-decoration:underline}
.av{display:inline-flex;align-items:center;justify-content:center;flex:none;overflow:hidden;line-height:1}
.av svg{display:block;width:100%;height:100%}
.av img{display:block;width:100%;height:100%;object-fit:cover}
.avf .row{align-items:center;flex-wrap:wrap}
.avf-in{display:flex;align-items:center;gap:8px;min-width:0}
.avf input[type=file]{min-width:0;max-width:210px;font:inherit;font-size:12.5px;color:#6B6A66}
.avf input[type=file]::file-selector-button{margin-right:8px;padding:4px 12px;border:1px solid #D6D3C8;border-radius:999px;background:#FFFFFF;color:#4A4945;font:inherit;font-size:13px;cursor:pointer}
.avf button{min-height:30px;padding:0 14px;font-size:13px}
.avf .muted{margin-top:-4px;font-size:12px}
.av.s{width:42px;height:42px;border-radius:10px;font-size:21px}
.av.l{width:98px;height:98px;border-radius:20px;font-size:48px}
.av .ch{font-family:'Songti SC','Noto Serif SC','Source Han Serif SC',serif;font-weight:900}
.av .em{font-family:"Apple Color Emoji","Segoe UI Emoji","Noto Color Emoji",sans-serif;font-size:1.12em}
.tk{position:relative;max-width:440px;margin:0 auto 26px;padding:22px 24px 20px;background:#FFFFFF;border:0;border-radius:4px 4px 0 0;box-shadow:0 14px 34px rgba(31,30,29,.09),0 1px 0 rgba(31,30,29,.05)}
.panel>.tk{margin:0 auto;padding:4px 0 2px;box-shadow:none;border-radius:0;background:none}
.panel>.tk::after{display:none}
@media (min-width:900px){
 .panel>.tk{max-width:820px}
 .panel>.tk .tk-cols{display:grid;grid-template-columns:1fr 1fr;align-items:start}
 .panel>.tk .tk-l{padding-right:44px}
 .panel>.tk .tk-r{padding-left:44px;border-left:1.5px dashed #CFCBBF;align-self:stretch}
 .panel>.tk .tear-mid{display:none}
 .panel>.tk .tk-id{margin-top:14px}
 .panel>.tk .tk-r .tk-lab{margin-top:18px}
 .panel>.tk .tk-r .rows{gap:18px}
}
.panel>.tk .tear{margin-left:0;margin-right:0}
.tk::after{content:"";position:absolute;left:0;right:0;bottom:-10px;height:10px;background:linear-gradient(-45deg,transparent 7px,#FFFFFF 0) 0 0/14px 10px repeat-x,linear-gradient(45deg,transparent 7px,#FFFFFF 0) 0 0/14px 10px repeat-x}
.mono,.tk-top,.tk-lab,.trow .k,.tkchip,.ptag,.plog,.pwarn{font-family:ui-monospace,"SF Mono",Menlo,Consolas,"PingFang SC","Hiragino Sans GB","Microsoft YaHei",monospace}
.tk-top{display:flex;justify-content:space-between;align-items:baseline;gap:12px;white-space:nowrap;font-size:11.5px;letter-spacing:.14em;color:#6B6A66}
.tk-top a{color:#6B6A66;letter-spacing:0;text-decoration:none;border-bottom:1px solid #CFCBBF}
.tk-id{position:relative;display:flex;align-items:center;gap:18px;margin:20px 0 22px}
.tk-who{display:flex;flex-direction:column;align-items:flex-start;gap:10px;min-width:0}
.tk-name{font-size:34px;line-height:1.05;letter-spacing:.02em;overflow-wrap:anywhere}
.tkchip{display:inline-block;padding:3px 9px 4px;background:#1F1E1D;color:#FFFFFF;font-size:12px;letter-spacing:.08em;border-radius:3px}
.tk-nm{display:flex;flex-wrap:wrap;align-items:center;gap:6px 14px;padding-right:92px}.stamp{position:absolute;top:-6px;right:2px;flex:none;padding:3px 10px 4px;border:2px solid #C4623D;border-radius:5px;color:#C4623D;font-family:'Songti SC','Noto Serif SC','Source Han Serif SC',serif;font-weight:900;font-size:15px;letter-spacing:.22em;text-indent:.22em;transform:rotate(9deg);opacity:.9}.avf-pick{position:relative;display:inline-flex;align-items:center;max-width:220px;padding:6px 14px;border:1px solid #CFCBBF;border-radius:999px;font-size:13px;color:#1F1E1D;cursor:pointer;background:#FFFEFA}.avf-pick span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.avf-pick input{position:absolute;inset:0;opacity:0;cursor:pointer;width:100%}
.rows{display:flex;flex-direction:column;gap:13px}
.trow{display:flex;align-items:baseline;gap:8px;min-width:0}
.trow .k{flex:none;font-size:12.5px;color:#6B6A66;letter-spacing:.06em}
.trow .dots{flex:1;min-width:14px;border-bottom:2px dotted #D3CFC3;transform:translateY(-4px)}
.trow .v{flex:none;max-width:72%;text-align:right;font-size:14px;color:#1F1E1D}
.ptag{font-size:13px;letter-spacing:.04em}
.ptag+.ptag::before{content:" / ";color:#B9B5A8}
.num{font-family:"DIN Alternate","DIN Condensed","Bahnschrift","Roboto Condensed",ui-monospace,"SF Mono",Menlo,monospace;font-size:21px;font-weight:700;letter-spacing:.01em;font-variant-numeric:tabular-nums;line-height:1}
.num.sm{font-size:15px;font-weight:600}
.num.nil{font-size:15px;font-weight:400;color:#B9B5A8}
.trow .u{margin-left:3px;font-size:11.5px;color:#6B6A66}
.tk-lab{margin:0 0 12px;font-size:11.5px;letter-spacing:.3em;color:#1F1E1D}
.tk-lab::before{content:"";display:inline-block;width:7px;height:7px;margin-right:8px;background:#C4623D;border-radius:1px;vertical-align:1px}
.motto{margin:0;font-size:21px;line-height:1.5;font-weight:900;font-family:'Songti SC','Noto Serif SC','Source Han Serif SC',serif;overflow-wrap:anywhere}
.plogs{margin-top:12px}
.plog{font-size:11px;color:#8A877E;line-height:1.7}
.tear{height:0;margin:22px -24px;border-top:1.5px dashed #CFCBBF}
.tk-foot{display:flex;flex-direction:column;align-items:center;gap:10px}
.bars{width:190px;height:30px;background:repeating-linear-gradient(90deg,#1F1E1D 0 2px,transparent 2px 5px,#1F1E1D 5px 6px,transparent 6px 8px,#1F1E1D 8px 11px,transparent 11px 13px,#1F1E1D 13px 14px,transparent 14px 18px)}
.pwarn{font-size:11.5px;letter-spacing:.12em;color:#6B6A66;text-align:center}
@media (max-width:640px){
 header{padding:12px 16px}
 nav{padding:14px 12px 0}
 main{padding:16px 12px 28px}
 .tabs{gap:4px;padding-left:8px;padding-right:8px}
 .tab{flex:1;min-width:0;padding:7px 2px;font-size:14px;white-space:nowrap;text-align:center}
 .tab.on{padding-bottom:8.5px}
 .panel{padding:20px 18px;gap:24px}
 .card{padding:18px 18px}
 .hero{padding:20px 18px}
 main>.hero{margin-bottom:16px}
 .chart{height:80px}
 .big{font-size:38px}
 .filters{flex-wrap:nowrap;gap:8px}
 .seg{flex:none;gap:3px}
 .seg a{display:inline-flex;align-items:center;height:32px;padding:0 11px;white-space:nowrap}
 form.search{flex:1;min-width:0;gap:5px}
 .search input{flex:1;min-width:0;width:auto;padding:0 10px}
 .search button{flex:none;height:32px;min-height:32px;padding:0 13px;font-weight:400}
 .compact .hist{font-size:12px}
 .compact .hist th:nth-child(n+2),.compact .hist td:nth-child(n+2){padding-left:7px}
 .compact .hist td:nth-child(3){white-space:normal;word-break:break-all;min-width:3em}
 .hist .tag{margin-right:3px}
 .hist th:nth-child(7),.hist td:nth-child(7),.hist th:nth-child(9),.hist td:nth-child(9){display:none}
 .av.l{width:84px;height:84px;border-radius:18px;font-size:40px}
 .tk{padding:20px 20px 18px}
 .panel>.tk{padding:2px 0 0}
 .tear{margin:20px -20px}
 .tk-name{font-size:30px}
}
@media (max-width:430px){.hold .dp,.hold th:nth-child(3),.hold td:nth-child(3),.hold th:nth-child(6),.hold td:nth-child(6){display:none}.hold table{font-size:12.5px}.hold th{font-size:12px}.hold th,.hold td{padding-left:8px}.hold th:first-child,.hold td:first-child{padding-left:0}.hold td:first-child{max-width:4.5em;overflow:hidden;text-overflow:ellipsis}.hold .hgh{font-size:12.5px}.hold .hgh.hgl{font-size:12px}}
"""

LOGO = ('<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#FFFFFF" stroke-width="2" '
        'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        '<path d="M3 17l6-6 4 4 8-8"></path><path d="M15 7h6v6"></path></svg>')
STAR = ('<svg width="14" height="14" viewBox="0 0 24 24" fill="#DA7756" aria-hidden="true">'
        '<path d="M12 2l2.9 6.3 6.9.8-5.1 4.7 1.4 6.8L12 17.3 5.9 20.6l1.4-6.8L2.2 9.1l6.9-.8z"></path></svg>')
FOOT = "模拟盘，不连真账户；这是模拟成绩，不是投资建议。"


REFRESH_SECONDS = 60      # 盘中开着页面，每分钟自己刷新一次（脚本来；没有脚本时是一行 meta）


# 页头右上角的「账户 ｜ 大厅」两格开关。大厅那头（托管服务）的页头用的是同一段 CSS 和同一个函数，两边的开关才落在同一个位置上。
SWITCH_CSS = """
.sw{display:inline-flex;padding:3px;border-radius:999px;background:#ECEAE2}
.sw a{display:block;padding:5px 16px;border-radius:999px;font-size:14px;line-height:20px;color:#6B6A66;text-decoration:none;white-space:nowrap}
.sw a.on{background:#1F1E1D;color:#FFFFFF;font-weight:600}
header .chips{align-items:center;gap:12px}
@media (max-width:640px){header{flex-wrap:nowrap;gap:8px}header .chips{flex-wrap:nowrap}header .chips .chip{display:none}
 header .brand{min-width:0;gap:10px}header h1{font-size:19px;white-space:nowrap}.sw a{padding:5px 13px;font-size:13px}}
"""


# 「大厅」那格是表单按钮时（对外看板，见 board_server.py 的 /to_hall）多带的几条：把页面上 button 的通用样子全盖掉，量出来跟链接一样大。
SWITCH_FORM_CSS = """
.sw form{display:block;margin:0}
.sw button{display:block;min-height:0;margin:0;padding:5px 16px;border-radius:999px;background:none;font-size:14px;font-weight:400;line-height:20px;color:#6B6A66;white-space:nowrap}
@media (max-width:640px){.sw button{padding:5px 13px;font-size:13px}}
"""


def norm_hall_link(link):
    """「大厅」那一格指到哪：站内路径（/hall/）或者 https 地址；空的（None、""）= 没有大厅、不出现开关。别的抛 ValueError。"""
    if link is None or link == "":
        return ""
    if (not isinstance(link, str) or any(c.isspace() or c in "\"'<>\\" or ord(c) < 32 for c in link)
            or not (link.startswith("/") and not link.startswith("//")
                    or re.match(r"https://[^/?#@]+(?:[/?#]|$)", link))):
        raise ValueError("hall-link 要是 / 开头的站内路径或者 https:// 的地址，比如 /hall/")
    return link


def hall_switch(account, hall, on, form=None):
    """两格开关。account、hall 是两格的地址，on 是当前页那一格（"account" / "hall"）。指到别的站点的那格不带来源。
    form 给了 (提交到哪, 机名, 令牌)：「大厅」那格不是链接，是一个只有这一个按钮的表单（样式另加 SWITCH_FORM_CSS）。"""
    if on not in ("account", "hall"):
        raise ValueError("on 要是 account 或 hall")
    cells = ['<a%s href="%s"%s>%s</a>' % (' class="on"' if k == on else "", e(href),
                                          "" if href.startswith("/") else ' rel="noreferrer noopener"', name)
             for k, href, name in (("account", account, "账户"), ("hall", hall, "大厅"))]
    if form:
        cells[1] = ('<form method="post" action="%s"><input type="hidden" name="player" value="%s">'
                    '<input type="hidden" name="token" value="%s"><button type="submit">大厅</button></form>'
                    % tuple(e(x) for x in form))
    return '<span class="sw">%s</span>' % "".join(cells)


def doc(title, body, refresh_to=None, css="", cover=False, script=""):
    """cover：铺到屏幕边（iPhone 的底部安全区只在这时候才报得出来），只给开着小手机的那一页用。"""
    meta = ('<noscript><meta http-equiv="refresh" content="%d; url=%s"></noscript>\n' % (REFRESH_SECONDS, e(refresh_to))
            if refresh_to else "")
    return ('<!DOCTYPE html>\n<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1%s">\n'
            '<meta name="referrer" content="same-origin">\n%s'
            '<title>%s</title>\n<style>%s</style>\n%s</head>\n<body>\n%s\n</body>\n</html>\n'
            % (", viewport-fit=cover" if cover else "", meta, e(title), CSS + css, script, body))


LOCAL_BADGE = '<span class="chip line">只在这台电脑上能打开</span>'


BRAND = "GLXY AI 模拟盘"


def header(vm_title, now, session, trading_day, local_only_badge=True, switch=""):
    """页头。switch 是画好的「账户 ｜ 大厅」开关（hall_switch）：给了就放在最右边，标题下面那行小字去掉。"""
    word = SESSION_WORD.get(session) or ("收盘后" if trading_day else "休市")
    when = "%d 月 %d 日 周%s · %s" % (now.month, now.day, WEEKDAY[now.weekday()], word)
    return ('<header>\n<div class="brand"><div class="logo">%s</div><div>'
            '<h1 class="serif">%s</h1>%s</div></div>\n'
            '<div class="chips"><span class="chip">%s</span>'
            '%s%s</div>\n</header>'
            % (LOGO, e(BRAND), "" if switch else '<div class="sub">%s · 不连真账户</div>' % e(vm_title), e(when),
               LOCAL_BADGE if local_only_badge else "", switch))


def _signed(x, digits=2):
    return ("+" if x >= 0 else "-") + ("{:,.%df}" % digits).format(abs(x))


RIVAL_COLOR = "#3F6FA0"     # 家里人那条线：调色板里的蓝，跟机的墨色、上证的灰分得开，不碰红绿（那是涨跌色）


def chart(rows, name, rival=None):
    """走势图 + 图例。rival = 家里人那一份（rival.board）：线有两个点以上才多画一条、图例多一项。"""
    if len(rows) < 2:
        return '<p class="empty">行情拿到以后这里会有一条线。</p>'
    base = rows[0]["total"] or 1.0
    acc = [r["total"] / base for r in rows]
    ix = [(i, r["index"]) for i, r in enumerate(rows)
          if isinstance(r.get("index"), (int, float)) and r["index"] > 0]
    idx = [(i, v / ix[0][1]) for i, v in ix] if len(ix) >= 2 else []
    fam = [(i, v) for i, v in (rival or {}).get("line") or () if 0 <= i < len(rows)]
    fam = fam if len(fam) >= 2 else []
    vals = acc + [v for _i, v in idx] + [v for _i, v in fam]
    lo, hi = min(vals), max(vals)
    if hi - lo < 0.02:                              # 至少留 2% 的高度，零点几个点的差别不画成悬崖
        mid = (hi + lo) / 2
        lo, hi = mid - 0.01, mid + 0.01
    w, h, pad, n = 600.0, 120.0, 10.0, len(rows)

    def xy(i, v):
        # 横轴先留出 20 个交易日的位置：线从左边起头，右边空着等它长；超过 20 天再铺满
        return "%.1f %.1f" % (i * w / max(n - 1, 20), h - pad - (v - lo) / (hi - lo) * (h - 2 * pad))

    def path(pts):
        return "M" + " L".join(xy(i, v) for i, v in pts)

    acc_pts = list(enumerate(acc))
    label = "开户以来走势：%s %+.2f%%" % (name, (acc[-1] - 1) * 100)
    if idx:
        label += "，上证 %+.2f%%" % ((idx[-1][1] - 1) * 100)
    if fam:
        label += "，%s %+.2f%%（从 %s 收盘起）" % (rival["nick"], (fam[-1][1] - 1) * 100, _md(rows[fam[0][0]]["date"]))
    parts = ['<svg class="chart" viewBox="0 0 600 120" preserveAspectRatio="none" role="img" aria-label="%s">'
             % e(label)]
    if idx:
        parts.append('<path d="%s" fill="none" stroke="#B9B6AC" stroke-width="2" stroke-linecap="round" '
                     'stroke-linejoin="round" vector-effect="non-scaling-stroke"></path>' % path(idx))
    if fam:
        parts.append('<path d="%s" fill="none" stroke="%s" stroke-width="2" stroke-linecap="round" '
                     'stroke-linejoin="round" vector-effect="non-scaling-stroke"></path>' % (path(fam), RIVAL_COLOR))
    parts.append('<path d="%s" fill="none" stroke="#1F1E1D" stroke-width="2.5" stroke-linecap="round" '
                 'stroke-linejoin="round" vector-effect="non-scaling-stroke"></path>' % path(acc_pts))
    # 末尾的点：零长度线段加圆头，配 non-scaling-stroke，拉伸也还是圆的
    parts.append('<path d="M%s l0 0" stroke="#DA7756" stroke-width="10" stroke-linecap="round" '
                 'vector-effect="non-scaling-stroke"></path>' % xy(n - 1, acc[-1]))
    parts.append("</svg>")
    legend = ('<div class="legend"><span><span class="key" style="background:#1F1E1D"></span>%s</span>'
              % e(name))
    if idx:
        legend += '<span><span class="key" style="background:#B9B6AC"></span>上证</span>'
    if fam:
        legend += '<span><span class="key" style="background:%s"></span>%s</span>' % (RIVAL_COLOR, e(rival["nick"]))
    return "".join(parts) + legend + "</div>"


# 「今天谁赢」那一小块的样子：只在有这一块时跟着总资产卡一起出（放在卡里面，脚本只换总资产卡时也带得上），
# 没有这一块的页面一个字节都不多。电脑上在走势图右边，上边跟图对齐、右边跟卡片内容对齐；手机上落到图例下面、那排小字上面。
def chart_block(vm):
    """总资产卡中间那一段：走势图（家里人有数时多一条线，见 chart）。"""
    return chart(vm["rows"], vm["name"], vm.get("rival"))


def rival_gap(vm):
    """跟家里人比：从家里人第一个有数的交易日前一天收盘起，机这一段的收益减家里人这一段的（百分点）；没得比给 None。"""
    rv, rows = vm.get("rival"), vm["rows"]
    line = [(i, v) for i, v in (rv or {}).get("line") or () if 0 <= i < len(rows)]
    if len(line) < 2:
        return None
    (i0, _), (j, fam) = line[0], line[-1]
    mine = rows[j]["total"] / (rows[i0]["total"] or 1.0)
    return round((mine - fam) * 100, 2) + 0.0


def _pn(x, text):
    """盈亏数字上色：赚红亏绿（A 股习惯），零不上色。"""
    if x is None or round(x, 2) == 0:
        return text
    return '<span class="%s">%s</span>' % ("up" if x > 0 else "down", text)


def hero(vm, ln=None, icon=""):
    """总资产卡。icon 是右上角的小手机（phone_icon）。"""
    badge = ""
    if vm["high"]:
        word = "今天创了新高" if vm["high_day"] == "今天" else "%s创了新高" % vm["high_day"]
        badge = '<span class="badge">%s%s</span>' % (STAR, e(word))
    tint = lambda v: '<span class="%s">%+.2f%%</span>' % (_cls(v).strip(), v) if _cls(v) else "%+.2f%%" % v    # noqa: E731
    ret = "开户以来 " + tint(vm["ret"])
    if vm["gap"] is not None:
        ret += " · %s上证 %s" % ("跑赢" if vm["gap"] >= 0 else "跑输", tint(vm["gap"]))
    fam_gap = rival_gap(vm)
    if fam_gap is not None:                             # 「跑赢上证」后面接一句跟家里人比的，写法一样
        ret += ('<span class="fam"><span class="sep"> · </span>%s%s %s</span>'   # 手机上这半句自己一行，不留小圆点
                % ("跑赢" if fam_gap >= 0 else "跑输", e(vm["rival"]["nick"]), tint(fam_gap)))
    if vm.get("deposited"):
        ret += "；含积分换来的本金 %s，不算赚的" % _m(vm["deposited"])
    pnl, shp = vm["day_pnl"], vm["sh_pct"]
    day = "当日盈亏" if vm["day"] == "今天" else "%s盈亏" % vm["day"].replace("那天", "")
    sh = "上证今天" if vm["day"] == "今天" else "上证 %s" % vm["day"].replace("那天", "")
    # 卡片最底下一排小字：都在一行，不另起卡、不加线
    allp = vm.get("all_pnl")
    rows = vm.get("rows") or []
    dret = None                                         # 当日收益：走势图最后一个点比前一个点（百分数）
    if pnl is not None and len(rows) >= 2 and rows[-2].get("total"):
        dret = round((rows[-1]["total"] / rows[-2]["total"] - 1) * 100, 2) + 0.0
    kv = [(day, "—" if pnl is None else _pn(pnl, _signed(pnl))),
          *([("累计盈亏", _pn(allp, _signed(allp)))] if allp is not None else []), ("总市值", _m(vm["mv"])),
          ("可用资金", _m(vm["avail"])),
          *([(day.replace("盈亏", "收益"), _pn(dret, "%+.2f%%" % dret))] if dret is not None else []),   # 跟「上证今天」凑一对
          (sh, "—" if shp is None else _pn(shp, "%+.2f%%" % shp))]
    # 最后一项（上证今天）只在手机和窄窗上出现，凑齐两列三行；电脑上图里有线、上头有「跑赢上证」，不再写
    foot = "".join('<span%s><span class="k">%s</span>%s</span>' % (' class="idx"' if i == len(kv) - 1 else "", e(k), v)
                   for i, (k, v) in enumerate(kv))
    return ('<div class="card hero">\n%s%s<div class="label">总资产</div>'
            '<div class="bigline"><span class="big serif">%s</span>%s</div>'
            '<div class="ret">%s</div>\n%s\n<div class="kv">%s</div>\n</div>'
            % (who(vm, ln), icon, _m(vm["total"]), badge, ret, chart_block(vm), foot))


def avatar(av, size, name, src=None):
    """头像。av 是 profile.avatar() 校验过的数据；size = "s"（总资产卡，42px）或 "l"（档案页，98px）。
    自己画的：内联 SVG，每格一个 rect；表情和默认：底色方块上一个字。颜色都来自固定的调色板。
    图片：src 是它的地址（看板自己的鉴权路由，见 Links.avatar），同一个圆角方块里一张 object-fit:cover 的 <img>；
    没给 src 的照默认头像画（名字的第一个字）。"""
    label = ' role="img" aria-label="%s"' % e("%s的头像" % name)
    if av[0] == "image":
        if src:
            return '<span class="av %s img"%s><img src="%s" alt="" decoding="async"></span>' % (size, label, e(src))
        av = ("char", av[4], av[2], av[3])
    if av[0] == "pixel":
        g = profile.GRID
        rects = "".join('<rect x="%d" y="%d" width="1" height="1" fill="%s"></rect>'
                        % (i % g, i // g, profile.PIXEL_COLOR[c]) for i, c in enumerate(av[1]) if c != ".")
        return ('<span class="av %s" style="background:%s"%s><svg viewBox="0 0 %d %d" '
                'shape-rendering="crispEdges" aria-hidden="true">%s</svg></span>'
                % (size, profile.BACKDROP, label, g, g, rects))
    cls = "em" if av[0] == "emoji" else "ch"
    return ('<span class="av %s" style="background:%s;color:%s"%s><span class="%s">%s</span></span>'
            % (size, av[2], av[3], label, cls, e(av[1])))


def my_avatar(vm, size, ln=None):
    """这一页这台机的头像。图片头像的地址按这一页的前缀拼（ln）。"""
    av = vm["avatar"]
    return avatar(av, size, vm["name"], (ln or ROOT).avatar(vm["player"], av[1]) if av[0] == "image" else None)


def who(vm, ln=None):
    """总资产卡左上角：头像 + 名字 + 小灰字股龄，点进去是档案页。"""
    age = '<span class="sub">%s</span>' % e(vm["age"]) if vm.get("age") else ""
    return ('<a class="who" href="%s">%s<span class="nm"><b class="serif">%s</b>%s</span></a>\n'
            % (e((ln or ROOT).profile(vm["player"])), my_avatar(vm, "s", ln), e(vm["name"]), age))


def _row(k, v):
    """小票上的一行：栏名 ······ 内容（靠右）。"""
    return '<div class="trow"><span class="k">%s</span><i class="dots"></i><span class="v">%s</span></div>' % (e(k), v)


def employer_value(emp):
    """档案小票上东家那一行：代码　现价　涨跌幅（红涨绿跌）。就这一行，不再另起小字写公司名和哪天收盘。"""
    return ('<b class="num sm">%s</b> <b class="num sm">%.2f</b> <b class="num sm%s">%+.2f%%</b>'
            % (e(emp["ticker"]), emp["price"], _cls(emp["pct"]), emp["pct"]))


def _num(text, unit="", cls="", small=False):
    u = '<span class="u">%s</span>' % e(unit) if unit else ""
    return '<b class="num%s%s">%s</b>%s' % (" sm" if small else "", cls, e(text), u)


def ticket(vm, ln=None):
    """档案页：一张小票。上半截是档案，撕线下面是成绩，最底下条码和那句话。只读。"""
    acct, p = vm["acct"], profile.get(vm["acct"])
    created = acct["created"]
    out = ['<div class="card tk">',
           '<div class="tk-top"><span>机市 · 操盘手档案</span><span class="mono">%s</span></div>'
           % e(profile.number(acct)),
           '<div class="tk-cols"><div class="tk-l">',
           '<div class="tk-id">%s<div class="tk-who"><span class="tk-nm"><span class="tk-name serif">%s</span><span class="stamp">已开户</span></span>'
           % (my_avatar(vm, "l", ln), e(vm["name"]))]
    if p.get("age"):
        out.append('<span class="tkchip">%s</span>' % e(profile.age_text(acct)))
    out.append('</div></div>')
    rows = [_row("开户", _num(created, small=True))]
    tags = "".join('<span class="ptag">%s</span>' % e(x) for x in p.get("sectors") or [])
    if tags:
        rows.append(_row("关注", tags))
    emp = vm.get("employer")
    if emp:
        rows.append(_row("厂牌", employer_value(emp)))
    out.append('<div class="rows">%s</div>' % "".join(rows))
    logs = profile.recent_log(acct)
    if logs:
        out.append('<div class="plogs">%s</div>' % "".join('<div class="plog">%s</div>' % e(profile.log_line(x))
                                                          for x in logs))
    if p.get("motto"):
        out += ['<div class="tear"></div>', '<div class="tk-lab">韭菜宣言</div>',
                '<p class="motto">「%s」</p>' % e(p["motto"])]
    sc = profile.score(acct, vm["ret"], vm["gap"])
    out += ['</div><div class="tk-r">', '<div class="tear tear-mid"></div>', '<div class="tk-lab">成绩</div>']
    if not sc["trades"]:
        out.append('<div class="act">还没有成交</div>')
    else:
        g = sc["gap"]
        dash = '<b class="num nil">—</b>'
        rows = [_row("开户以来", _num("%+.2f" % sc["ret"], "%", _cls(sc["ret"]))),
                _row("跑赢上证", dash if g is None else _num("%+.2f" % g, "%", _cls(g))),
                _row("卖出", _num("%d" % sc["sells"], "笔")),
                _row("赚钱", _num("%d" % sc["wins"], "笔")),
                _row("胜率", dash if sc["rate"] is None else _num("%.0f" % sc["rate"], "%")),
                _row("最大回撤", dash if sc["dd"] is None else _num("%.2f" % sc["dd"], "%"))]
        out.append('<div class="rows">%s</div>' % "".join(rows))
    out += ['</div></div>', '<div class="tear"></div>',
            '<div class="tk-foot"><div class="bars"></div><div class="pwarn">%s</div></div>' % e(profile.WARN),
            '</div>']
    return "\n".join(out)


def _cls(x):
    """赚红亏绿的 class（拼在 class="serif 后面），零不上色。"""
    if x is None or round(x, 2) == 0:
        return ""
    return " up" if x > 0 else " down"


def table(head, rows, empty, cls="", head_html=None):
    """head_html：给了的话，对应位置不是 None 的表头直接用这段 HTML（已经转义好）。"""
    if not rows:
        return '<div class="act">%s</div>' % e(empty)
    th = "".join("<th>%s</th>" % (head_html[i] if head_html and head_html[i] is not None else e(h))
                 for i, h in enumerate(head))
    tr = "".join("<tr>%s</tr>" % "".join("<td>%s</td>" % c for c in r) for r in rows)
    return '<div class="tw%s"><table><thead><tr>%s</tr></thead><tbody>%s</tbody></table></div>' % (
        " " + cls if cls else "", th, tr)


def _today(t):
    """持仓表「今日」那一格：金额（百分比），赚红亏绿、零灰；百分比包在 .dp 里，窄屏只留金额。算不出来「—」。"""
    if t is None:
        return "—"
    x, pct = t
    x = round(x, 2) + 0.0                           # -0.001 不写成「-0.00」
    text = "%s%s" % ("+" if x >= 0 else "-", _m(abs(x)))
    if pct is not None:
        text += '<span class="dp">（%+.1f%%）</span>' % pct
    if round(x, 2) == 0:
        return '<span class="muted">%s</span>' % text
    return _pn(x, text)


def _over(label, cells):
    """持仓表数字列的表头：一个 inline-grid，这一列每格内容的隐形副本（.hgh，只占宽不占高）和标签叠在同一格里，
    宽度就是这一列最宽那格的文字块；th 靠右，它就正好盖在右对齐的那一列数字上，标签在它正中。"""
    ghosts = "".join('<span class="hgh" aria-hidden="true">%s</span>' % c for c in dict.fromkeys(cells))
    return '<span class="hcol"><span class="hlab">%s</span>%s</span>' % (e(label), ghosts)   # 标签在前：这一格的基线跟着它，跟「名称」齐


def _nil(label, cells):
    """持仓表里没有数的那一格：跟表头同一个 inline-grid，再叠一份表头标签的隐形副本（.hgl，表头的字号），
    宽度跟这一列表头那一格一样，「—」落在正中，也就是表头文字正下方。"""
    ghosts = "".join('<span class="hgh" aria-hidden="true">%s</span>' % c for c in dict.fromkeys(cells))
    return '<span class="hcol"><span class="hnil">—</span>%s<span class="hgh hgl" aria-hidden="true">%s</span></span>' % (
        ghosts, e(label))


def holdings(vm):
    out = ['<div class="card">']                    # 页签上已经写着「持仓」，卡里不再重复标题
    rows = []
    for hd in vm["holdings"]:
        name = "<strong>%s</strong>" % e(hd["name"])
        p = lambda v: rules.px(hd.get("code"), v)          # noqa: E731  ETF 三位小数，股票两位（成本也是价格）
        if hd["vs_cost"] is None:
            rows.append([name, "%d" % hd["shares"], p(hd["avg"]) if hd.get("avg") else "—", "—", "—", "—", "—"])
        else:
            rows.append([name, "%d" % hd["shares"], p(hd["avg"]), p(hd["price"]), _today(hd.get("today")),
                         _m(hd["value"]),
                         _pn(hd["gain"], '%s%s<span class="dp">（%+.1f%%）</span>'
                             % ("+" if hd["gain"] >= 0 else "-", _m(abs(hd["gain"])), hd["vs_cost"]))])
    head = ["名称", "持仓", "成本", "现价", "今日", "市值", "盈亏"]
    tops = [None] + [_over(h, [r[i] for r in rows]) for i, h in enumerate(head) if i]
    for i, h in enumerate(head[1:], 1):             # 没有数的「—」：居中在这一列表头文字正下方，不顶着右缘
        cells = [r[i] for r in rows]
        for r in rows:
            if r[i] == "—":
                r[i] = _nil(h, cells)
    out.append(table(head, rows, "空仓", "hold", tops))
    if vm.get("watch"):                             # 在看：机的自选里没持仓的那几只；没有就整块不出现
        out.append('<h2 class="serif next">在看</h2>')
        out.append(table(["名称", "代码", "现价", "今日涨跌"],
                         [["<strong>%s</strong>" % e(w["name"]), e(w["code"]),
                           "—" if w["price"] is None else rules.px(w["code"], w["price"]),
                           "—" if w["pct"] is None else _pn(w["pct"], "%+.2f%%" % w["pct"])] for w in vm["watch"]], ""))
    out.append("</div>")
    return "\n".join(out)


def _tag(side, t):
    """时间格最前面的 B / S 小色块。"""
    b = side == "buy"
    return '<span class="tag %s" title="%s">%s</span>%s' % ("buy" if b else "sell", "买入" if b else "卖出",
                                                        "B" if b else "S", e(t) or "—")


def _px(price, code=""):
    return rules.px(code, price) if price else "市价"


def orders(vm, ln=None):
    """交易页签：今日委托 + 今日成交（旁边一个「历史成交 →」）。约单 12/16 起挪进了日历（右上角小手机旁边）。"""
    out = ['<div class="card compact">', '<h2 class="serif">今日委托</h2>']
    out.append(table(["时间", "名称", "价格", "数量", "状态"],
                      [[_tag(o["side"], o["t"]), e(o["name"]), _px(o["limit"], o.get("code")), "%d" % o["shares"], e(o["state"])]
                       for o in vm["pend"]], "没有挂着的单"))
    out.append('<div class="h2row next"><h2 class="serif">今日成交</h2><a class="more" href="%s">历史成交 →</a></div>'
               % e((ln or ROOT).hist(vm["player"])))
    out.append(table(["时间", "名称", "价格", "数量", "盈亏"],
                      [[_tag(f["side"], f["t"]), e(f["name"]), _px(f["price"], f.get("code")), "%d" % f["shares"],
                        "—" if f["pnl"] is None else _pn(f["pnl"][0], e(f["pnl"][1]))] for f in vm["fills"]],
                      "今天没有成交"))
    out.append("</div>")
    return "\n".join(out)


def history(vm, h, ln=None):
    """历史成交：时间范围三个小链接 + 搜索框（GET 表单）+ 小计 + 表 + 翻页。"""
    ln = ln or ROOT
    p = vm["player"]
    out = ['<div class="card compact">',
           '<div class="h2row"><h2 class="serif">历史成交</h2><a class="more" href="%s">← 回到今天</a></div>'
           % e(ln.url(p, "orders"))]
    seg = "".join('<a%s href="%s">%s</a>' % (' class="on"' if k == h["days"] else "", e(ln.hist(p, k, h["q"])), e(w))
                  for k, w in HIST_DAYS)
    hidden = "".join('<input type="hidden" name="%s" value="%s">' % (k, e(v))
                     for k, v in (("player", p), ("tab", "orders"), ("view", "history"), ("days", h["days"])))
    out.append('<div class="filters"><span class="seg">%s</span>'
               '<form method="get" action="%s" class="search">%s'
               '<input type="search" name="q" value="%s" maxlength="%d" placeholder="名称或代码" aria-label="按名称或代码搜">'
               '<button type="submit">搜</button></form></div>' % (seg, e(ln.action("")), hidden, e(h["q"]), HIST_Q_MAX))
    out.append('<div class="sum">这段时间成交 %d 笔，卖出 %d 笔%s，其中赚钱 %d 笔，合计盈亏 %s</div>'
               % (h["n"], h["sells"], "（含T %d 笔）" % h["tees"] if h.get("tees") else "", h["wins"],
                  _pn(h["pnl"], _signed(h["pnl"]))))
    if not h["rows"]:
        word = "没有找到「%s」的成交" % h["q"] if h["q"] else "这段时间没有成交"
        out.append('<div class="act">%s</div>' % e(word))
    else:
        th = "".join("<th>%s</th>" % c for c in ("日期", "时间", "名称", "价格", "数量", "盈亏", "1日", "3日", "5日"))
        tr = "".join("<tr>%s</tr>" % "".join("<td>%s</td>" % c for c in (
            e(r["date"]), _tag(r["side"], r["t"]), e(r["name"]), rules.px(r.get("code"), r["price"]), "%d" % r["shares"],
            "—" if r["pnl"] is None else _pn(r["pnl"][0], e(r["pnl"][1])))
            + tuple("—" if x is None else _pn(x, "%+.2f%%" % x) for x in r.get("later") or (None,) * 3))
            for r in h["rows"])
        out.append('<div class="tw"><table class="hist"><thead><tr>%s</tr></thead><tbody>%s</tbody></table></div>'
                   % (th, tr))
    if h["pages"] > 1:
        prev = ('<a href="%s">← 上一页</a>' % e(ln.hist(p, h["days"], h["q"], h["page"] - 1))
                if h["page"] > 1 else '<span class="muted">← 上一页</span>')
        nxt = ('<a href="%s">下一页 →</a>' % e(ln.hist(p, h["days"], h["q"], h["page"] + 1))
               if h["page"] < h["pages"] else '<span class="muted">下一页 →</span>')
        out.append('<div class="pager">%s<span class="muted">第 %d / %d 页</span>%s</div>'
                   % (prev, h["page"], h["pages"], nxt))
    out.append("</div>")
    return "\n".join(out)


def sec(title, note=""):
    """分区标题：粗体名字 + 一行灰字说明（照经纪公司道具商店的 .sec）。"""
    return '<div class="sec"><b>%s</b>%s</div>' % (e(title), e(note))


RATE_CHOICES = (("0", 0, "关闭"), ("5", 0.05, "5%"), ("10", 0.1, "10%"), ("20", 0.2, "20%"))   # 表单值, 比例, 字


def rate_form(vm, token, ln=None):
    """钱包比例的几档（选中的黑底白字）+ 保存。没有脚本：单选框藏起来，选中样式靠 CSS。"""
    p = vm["pocket"]
    cur = p["rate"]
    opts = "".join('<label><input type="radio" name="rate" value="%s"%s><span>%s</span></label>'
                   % (v, " checked" if abs(cur - x) < 1e-9 else "", e(w)) for v, x, w in RATE_CHOICES)
    extra = ""
    if p.get("bad"):
        extra = '<span class="muted">config.json 里的比例写得不对，先按关着算</span>'
    elif not any(abs(cur - x) < 1e-9 for _v, x, _w in RATE_CHOICES):
        extra = '<span class="muted">现在是 %s（config.json 里写的）</span>' % e("%g%%" % (cur * 100))
    # 平时收着，只露一行「比例 10% · 改」；点开才是几档和保存（<details>，不用脚本）。保存后页面重载，自然又收起来
    now = "打开" if not cur else "比例 %s · 改" % allowance.pct(cur)
    return ('<details class="ratebox"><summary>%s</summary>'
            '<form method="post" action="%s" class="rates" aria-label="钱包比例">'
            '<input type="hidden" name="token" value="%s"><input type="hidden" name="player" value="%s">'
            '<span class="seg">%s</span><button type="submit">保存</button>%s</form></details>'
            % (e(now), e((ln or ROOT).action("allowance_rate")), e(token), e(vm["player"]), opts, extra))


def avatar_form(vm, token, ln=None):
    """档案页签：家里人给机换一张图片头像（POST <base>avatar，multipart，带页面令牌）。只收 png / jpg / webp，4MB 以内。
    没有脚本也能用：选好图点「换上」。托管的桌没有这个表单（托管方的服务不接这个上传）。"""
    if config.hide_paths():
        return ""
    return ('<form method="post" action="%s" enctype="multipart/form-data" class="card compact avf">'
            '<input type="hidden" name="token" value="%s"><input type="hidden" name="player" value="%s">'
            '<div class="row"><span>换一张图片头像</span><span class="avf-in">'
            '<label class="avf-pick"><input type="file" name="image" accept="image/png,image/jpeg,image/webp" aria-label="选一张图片" required><span>选一张图</span></label>'
            '<button type="submit">换上</button></span></div>'
            '<div class="muted">png / jpg / webp，4MB 以内，边长至少 64；裁成正方形</div></form>'
            % (e((ln or ROOT).action("avatar")), e(token), e(vm["player"])))


def hall_line(vm):
    """档案页签最底下一行：推到大厅　开着 / 关着，开着的话后面跟上次推的结果。只读：推不推是机自己定的。
    配了大厅地址才有（vm["hall"]["shown"]）；旁边不放说明，怎么回事看 推大厅 状态 或 README。"""
    h = vm.get("hall") or {}
    if not h.get("shown"):
        return ""
    now = "开着" if h.get("on") else "关着"
    if h.get("on") and h.get("last"):
        now += " · " + h["last"]
    return '<div class="card compact"><div class="row"><span>推到大厅</span><span>%s</span></div></div>' % e(now)


def pocket(vm, token="", ln=None):
    """钱包页签：小标题后面一行就是规则；余额大数字（负数用「亏」的绿）；比例；进账记录。"""
    p = vm["pocket"]
    if not p["rate"]:
        return "\n".join(['<div class="card">', '<div class="wallet off">钱包关着</div>',   # 关着：不再叠一个「钱包」小标题
                          rate_form(vm, token, ln), "</div>"])
    bal = p["balance"]
    out = ['<div class="card">', sec("钱包", allowance.rule(p["rate"])),
           '<div class="wallet num%s">%s</div>' % (" down" if round(bal, 2) < 0 else "", _signed_m(bal)),
           rate_form(vm, token, ln), "</div>",
           '<div class="card compact">', sec("进账记录")]
    rows = []
    for f in p["pays"]:
        amt = f.get("amount", 0.0)
        if f.get("kind") in allowance.KIND_WORD:          # 名称后面标出是T 还是卖出
            name = e("%s %s" % (f.get("name") or f.get("code") or "", allowance.KIND_WORD[f["kind"]]))
            pnl = _pn(f.get("pnl"), "%+.2f" % f.get("pnl", 0.0))
        else:                                       # 以前的记法（创新高进账、按周结算）：没有哪只、这笔盈亏
            name, pnl = "", ""
        rows.append([e(_md(allowance.flow_date(f))), name, pnl, _pn(amt, "%+.2f" % amt)])
    out.append(table(["日期", "名称", "这笔盈亏", "进钱包"], rows, "还没有卖出过")
               .replace("<table>", '<table class="pay">', 1))
    out.append("</div>")
    return "\n".join(out)


def _signed_m(x):
    """余额：千分位，负数带减号，不带单位。"""
    return ("-" if round(x, 2) < 0 else "") + _m(abs(x))


def points_panel(vm):
    """积分页签上半：现在几分、本周跑赢几天；下面一格格商店（只展示，换是机自己的事）。"""
    s = vm["points"]
    if not s:
        return '<div class="card small">积分没开：在 config.json 里把 points_enabled 设成 true。</div>'
    out = ['<div class="card">', sec("积分", points.RULE + "；" + points.WHEN),
           '<div class="points serif">%d</div>' % s["balance"],
           '<div class="gain">本周跑赢 %d 天 · 再连赢 %d 天多拿 %d 分</div>' % (s["week"], s["to_bonus"], points.BONUS),
           '</div>', '<div class="card">', sec("商店", "攒够了机自己换；换来的本金算存进去的钱，不算赚的"),
           '<div class="grid">']
    out[4:4] = ['<div class="gain">%s</div>' % e(s[k])      # 今天的收盘价还没到；在等八点、等上证点位；哪天没算
                for k in ("waiting", "pending", "skipped") if s.get(k)]
    for n, x in points.SHOP:
        ok = s["balance"] >= n
        out.append('<div class="gitem%s"><b>%d 分</b><span>换 %g 万本金</span><small>%s</small></div>'
                   % (" ok" if ok else "", n, x / 10000, "够了，等机自己换" if ok else "还差 %d 分" % (n - s["balance"])))
    out.append("</div></div>")
    return "\n".join(out)


def points_flow(vm, ln=None):
    """最近的积分流水（挣分、兑换），新的在上面。"""
    s = vm["points"]
    if not s or not s["flows"]:
        return ""
    out = ['<div class="card compact">', sec("积分流水")]
    out.append(table(["日期", "事", "积分", "余下"], _flow_rows(s["flows"]), "")
               .replace("<table>", '<table class="flow">', 1))
    if s.get("total", 0) > len(s["flows"]):
        out.append('<div class="pager"><a href="%s">最近 %d 条 →</a></div>'
                   % (e((ln or ROOT).url(vm["player"], "points") + "&view=flow"), min(s["total"], FLOW_RECENT)))
    out.append("</div>")
    return "\n".join(out)


FLOW_RECENT = 30          # 点进去的明细页只给最近这么多条，不翻页


def _flow_rows(flows):
    rows = []
    for f in flows:
        word = ("跑赢上证" + ("，连赢 %d 天" % f.get("streak", 0) if f.get("bonus") else "")
                if f.get("kind") == "earn" else "重新比过，" + points.fix_word(f)
                if f.get("kind") == "fix" else "换了 %g 万本金" % (f.get("amount", 0) / 10000))
        rows.append([e(_md(f.get("date") or (f.get("time") or "")[:10])), e(word),
                     "%+d" % f.get("points", 0), "%d" % f.get("balance", 0)])
    return rows


def flow_all(vm, flows, ln=None):
    p = vm["player"]
    out = ['<div class="card compact">',
           '<div class="hhead">%s<a href="%s">← 回到积分</a></div>' % (sec("积分流水", "最近 %d 条" % len(flows)),
                                                                    e((ln or ROOT).url(p, "points")))]
    out.append(table(["日期", "事", "积分", "余下"], _flow_rows(flows), "还没有积分流水")
               .replace("<table>", '<table class="flow">', 1))
    out.append("</div>")
    return "\n".join(out)


# ── 小手机 ──

# 样子照项目主人点过头的样稿；button、form 在页面上有通用样子（最小高度、内外边距），这里一条条盖掉。
# 时间线外面一层是 column-reverse、里面一整块照常排：没有脚本，打开时滚动条也停在最底下；东西少的时候靠上（margin-bottom:auto）。
# 输入框真字号是 16px（再小 iPhone 一点就把整页放大），整个缩到 13/16 看着就是 13px。
ICON_CSS = """
.hero{position:relative}
.who{max-width:calc(100% - 48px)}
.ph-i{position:absolute;right:26px;top:29px;width:36px;height:36px;border-radius:11px;background:#F4F3EE;display:flex;align-items:center;justify-content:center}
.ph-i svg{width:20px;height:20px}
.ph-i i{position:absolute;right:6px;top:5px;width:7px;height:7px;border-radius:50%;background:#DA7756;border:1.5px solid #F4F3EE;box-sizing:content-box}
@media (max-width:640px){.ph-i{right:18px;top:21px}}
@view-transition{navigation:auto}
::view-transition-group(root),::view-transition-old(root),::view-transition-new(root){animation:none}
::view-transition-old(root){display:none}
::view-transition-group(phone),::view-transition-group(phone-bg){animation-duration:.01s}
::view-transition-old(phone),::view-transition-new(phone),::view-transition-old(phone-bg),::view-transition-new(phone-bg){animation:none}
::view-transition-old(phone):not(:only-child),::view-transition-old(phone-bg):not(:only-child){display:none}
::view-transition-new(phone):only-child{animation:ph-up .42s cubic-bezier(.22,1,.36,1) both}
::view-transition-old(phone):only-child{animation:ph-down .24s cubic-bezier(.5,0,.8,.4) both}
::view-transition-new(phone-bg):only-child{animation:ph-in .3s ease-out both}
::view-transition-old(phone-bg):only-child{animation:ph-in .24s ease-in reverse both}
@keyframes ph-up{from{transform:translateY(calc(100% + 60px))}}
@keyframes ph-down{to{transform:translateY(calc(100% + 60px))}}
@keyframes ph-in{from{opacity:0}}
.ph.ph-go{animation:ph-up .42s cubic-bezier(.22,1,.36,1)}
.ph.ph-by{animation:ph-down .24s cubic-bezier(.5,0,.8,.4) both}
.ph-bg.ph-go{animation:ph-in .3s ease-out}
.ph-bg.ph-by{animation:ph-in .24s ease-in reverse both}
@media (prefers-reduced-motion:reduce){.ph,.ph-bg,::view-transition-group(*),::view-transition-old(*),::view-transition-new(*){animation:none!important}}
"""
# 海报（做T、清仓）：小手机里的和大厅泳池里晒出来的是同一张，样式就这一份（大厅直接拿去用）
POSTER_CSS = """.pb{align-self:flex-start;width:222px;background:#FFFFFF;border-radius:4px 14px 14px 14px;padding:10px 13px 11px}
.pb-h{display:flex;justify-content:space-between;align-items:baseline;gap:8px;margin-bottom:8px}
.pb-h b{font-size:13px}
.pb-h span{font-size:10.5px;color:#9A988F;white-space:nowrap}
.pb svg{overflow:visible}
.pb>svg{display:block;width:100%}
.pb-r{display:flex;justify-content:space-between;font-size:12px;line-height:19px;font-variant-numeric:tabular-nums}
.pb-r span{color:#9A988F}
.pb-n{display:flex;justify-content:space-between;align-items:center;gap:8px;margin-top:8px}
.pb-w{display:flex;align-items:center;gap:6px;min-width:0;font-size:12.5px;color:#1F1E1D}
.pb-w .av{width:18px;height:18px;border-radius:5px;font-size:9px}
.pb-w b{min-width:0;font-weight:400;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.pb-n strong{font-size:20px;line-height:1.2;font-weight:700;font-variant-numeric:tabular-nums;letter-spacing:-.01em;white-space:nowrap}
.pb-n strong.up{color:#C0452F}
.pb-n strong.down{color:#2F8F5B}
.pb-n small{margin-right:5px;font-size:12px;font-weight:600;letter-spacing:0}
.pb-q{margin-top:5px;text-indent:-.45em;font-family:"Songti SC","Noto Serif SC",serif;font-size:12px;color:#6B6A66;overflow-wrap:anywhere}
"""

PHONE_CSS = """
.ph-bg{position:fixed;inset:0;z-index:8;background:rgba(31,30,29,.28);view-transition-name:phone-bg}
.ph{position:fixed;z-index:9;right:calc(24px + env(safe-area-inset-right));bottom:calc(24px + env(safe-area-inset-bottom));aspect-ratio:9/16;height:min(544px,calc(100vh - 100px));height:min(544px,calc(100dvh - 100px));background:#F4F3EE;border-radius:30px;box-shadow:0 18px 50px rgba(31,30,29,.2),0 2px 8px rgba(31,30,29,.08);view-transition-name:phone;display:flex;flex-direction:column;overflow:hidden}
.ph-home,.ph-app{flex:1;min-height:0;display:flex;flex-direction:column}
.ph-home[hidden],.ph-app[hidden]{display:none}
.ph-t{display:flex;align-items:center;gap:8px;padding:12px 16px 10px;border-bottom:1px solid #E4E1D8}
.ph-bk{position:relative;flex:none;display:flex;align-items:center;justify-content:center;width:24px;height:24px;margin:0 -2px 0 -8px;border-radius:8px}
.ph-bk::after{content:"";position:absolute;inset:-10px -6px}
.ph-bk svg{width:17px;height:17px}
.ph-ap{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:16px 4px;padding:22px 10px;align-content:start}
.ph-a{display:flex;flex-direction:column;align-items:center;gap:6px;min-width:0;color:#1F1E1D;text-decoration:none}
.ph-a span{position:relative;display:flex;align-items:center;justify-content:center;width:50px;height:50px;border-radius:14px;background:#FFFFFF;border:1px solid #E4E1D8;box-sizing:border-box}
.ph-a svg{width:25px;height:25px}
.ph-a[data-app=msg] span{background:#E2ECF4;border-color:#E2ECF4}
.ph-a[data-app=cal] span{background:#E4ECE1;border-color:#E4ECE1}
.ph-a[data-app=notice] span{background:#F5EDD6;border-color:#F5EDD6}
.ph-a i{position:absolute;right:-4px;top:-4px;width:9px;height:9px;border-radius:50%;background:#DA7756;border:2px solid #F4F3EE;box-sizing:content-box}
.ph-a b{max-width:100%;font-size:11.5px;font-weight:500;line-height:1.3;color:#4A4945;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ph-t .av{width:24px;height:24px;border-radius:7px;font-size:12px}
.ph-t b{flex:1;min-width:0;font-size:15px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ph-x{position:relative;display:flex}
.ph-x::after{content:"";position:absolute;inset:-14px}
.ph-x svg{width:15px;height:15px}
.ph-l{flex:1;min-height:0;overflow:auto;overscroll-behavior:contain;display:flex;flex-direction:column-reverse}
.ph-tl{flex:none;margin-bottom:auto;padding:10px 14px;display:flex;flex-direction:column;gap:8px}
.ph-tl time{align-self:center;font-size:10.5px;color:#9A988F;font-variant-numeric:tabular-nums}
.ph-m{align-self:flex-start;max-width:80%;background:#FFFFFF;border-radius:4px 14px 14px 14px;padding:7px 11px;font-size:13px;line-height:1.6;overflow-wrap:anywhere}
.ph-me{align-self:flex-end;max-width:80%;text-align:right;overflow-wrap:anywhere}
.ph-me span{display:block;font-size:26px;line-height:1.1}
.ph-me p{display:inline-block;margin:0;background:#1F1E1D;color:#FFFFFF;border-radius:14px 4px 14px 14px;padding:7px 11px;font-size:13px;line-height:1.6;text-align:left}
.ph-me span+p{margin-top:4px}
"""+POSTER_CSS+""".panel{transition:opacity .2s .15s}
.panel[aria-busy]{opacity:.5}
.ph-no{margin:0;padding:7px 16px;font-size:12px;line-height:1.5;color:#C0452F}
.ph-f{display:flex;flex-direction:column;margin:0}
.ph-e{order:1;display:grid;grid-template-columns:repeat(5,1fr);padding:6px 12px 0;border-top:1px solid #E4E1D8}
.ph-e button{min-height:0;height:36px;padding:0;border-radius:10px;background:none;color:#1F1E1D;font-size:20px;font-weight:400;line-height:1}
.ph-in{order:2;display:flex;align-items:center;gap:7px;padding:5px 14px 14px}
.ph-w{position:relative;flex:1;height:32px;border:1px solid #D8D5CB;border-radius:16px;background:#FFFFFF;overflow:hidden}
.ph-w:focus-within{border-color:#1F1E1D}
.ph-w input{position:absolute;left:0;top:0;width:calc(100% * 16 / 13);height:calc(100% * 16 / 13);transform:scale(.8125);transform-origin:0 0;margin:0;padding:0 14.8px;border:0;outline:0;background:none;color:#1F1E1D;font:inherit;font-size:16px}
.ph-w input::placeholder{color:#9A988F;opacity:1}
.ph-in button{flex:none;display:flex;align-items:center;justify-content:center;width:32px;height:32px;min-height:0;padding:0;border-radius:50%}
.ph-in svg{width:14px;height:14px}
@media (max-width:640px){.ph{right:calc(12px + env(safe-area-inset-right));bottom:calc(12px + env(safe-area-inset-bottom))}}
"""

# 日历：小手机里的一个应用（12/17 起），盒子、遮罩、过场都是小手机的；这里只有里面的东西。
# 七列 minmax(0,1fr) 等宽；每格的数字都在同一个 24px 的圆里，今天那个圆描一圈赭色（全页就这一处）；休市的数字淡灰。
# 小点两种：实心是日历条目、空心是约单；下面清单每行前面是同样的点，不另写图例。
CAL_CSS = """
.ca{flex:1;min-height:0;display:flex;flex-direction:column}
.ca-mo{flex:1;min-height:0;display:flex;flex-direction:column}
.ca-mo[hidden],.ca-r[hidden]{display:none}
.ca-t{display:flex;align-items:center;gap:4px;padding:12px 16px 10px;border-bottom:1px solid #E4E1D8}
.ca-t b{flex:1;min-width:0;font-size:15px;white-space:nowrap}
.ca-a{display:flex;align-items:center;justify-content:center;width:26px;height:26px;border-radius:8px}
.ca-a svg{width:14px;height:14px}
span.ca-a{opacity:.25}
.ca-x{position:relative;display:flex;margin-left:8px}
.ca-x::after{content:"";position:absolute;inset:-14px}
.ca-x svg{width:15px;height:15px}
.ca-c{flex:1;min-height:0;overflow:auto;overscroll-behavior:contain;padding:12px 12px 14px;display:flex;flex-direction:column;gap:10px}
.ca-g{flex:none;background:#FFFFFF;border:1px solid #E4E1D8;border-radius:14px;padding:6px 6px 4px}
.ca-w,.ca-ds{display:grid;grid-template-columns:repeat(7,minmax(0,1fr))}
.ca-w span{text-align:center;font-size:11px;line-height:22px;color:#9A988F}
.ca-d{display:flex;flex-direction:column;align-items:center;gap:3px;height:38px;padding-top:3px;border-radius:10px;color:#1F1E1D;text-decoration:none}
.ca-d b{display:flex;align-items:center;justify-content:center;width:24px;height:24px;border-radius:50%;font-family:"DIN Alternate","DIN Condensed","Bahnschrift","Roboto Condensed",ui-monospace,"SF Mono",Menlo,monospace;font-size:13.5px;font-weight:600;font-variant-numeric:tabular-nums;line-height:1}
.ca-d.off b{color:#B9B5A8}
.ca-d.now b{box-shadow:inset 0 0 0 1.5px #DA7756}
.ca-d.on{background:#F4F3EE}
.ca-p{display:flex;gap:3px;height:5px}
.ca-e,.ca-o{display:block;flex:none;width:5px;height:5px;border-radius:50%;box-sizing:border-box}
.ca-e{background:#1F1E1D}
.ca-o{border:1.2px solid #1F1E1D}
.ca-l{flex:none;background:#FFFFFF;border:1px solid #E4E1D8;border-radius:14px;padding:3px 14px}
div.ca-r,.ca-r summary{display:grid;grid-template-columns:5px 38px minmax(0,1fr) auto;align-items:center;column-gap:10px;padding:8px 0;font-size:13px;line-height:1.5}
.ca-r summary{list-style:none;cursor:pointer}
.ca-r summary::-webkit-details-marker{display:none}
.ca-dt{font-family:"DIN Alternate","DIN Condensed","Bahnschrift","Roboto Condensed",ui-monospace,"SF Mono",Menlo,monospace;font-size:13px;font-variant-numeric:tabular-nums;color:#6B6A66;white-space:nowrap}
.ca-tx{overflow-wrap:anywhere}
.ca-r em{font-style:normal;font-size:11.5px;color:#9A988F;white-space:nowrap}
.ca-pd{padding:0 0 9px 63px}
.ca-pd p{margin:0;font-size:13px;line-height:1.6;overflow-wrap:anywhere}
.ca-pd .ca-pr{margin-top:2px;font-size:12px;color:#6B6A66}
"""

# 通知：小手机里的一个应用（12/17 起），系统自己说的话（notice.py）。新的在上，一条一行：左边小灰时间，右边那句；
# 换头像的那条句子前面带一个小头像，新版本那条下面是去哪下的链接。整块白卡片跟日历下面的清单一个做法。
NOTICE_CSS = """
.nt-c{flex:1;min-height:0;overflow:auto;overscroll-behavior:contain;padding:12px 12px 14px}
.nt-l{margin:0;padding:3px 14px;list-style:none;background:#FFFFFF;border:1px solid #E4E1D8;border-radius:14px}
.nt-r{display:grid;grid-template-columns:38px minmax(0,1fr);align-items:baseline;column-gap:10px;padding:9px 0;font-size:13px;line-height:1.55}
.nt-r+.nt-r{border-top:1px solid #EFEDE6}
.nt-r time{font-family:"DIN Alternate","DIN Condensed","Bahnschrift","Roboto Condensed",ui-monospace,"SF Mono",Menlo,monospace;font-size:11.5px;font-variant-numeric:tabular-nums;color:#9A988F;white-space:nowrap}
.nt-tx{white-space:pre-line;overflow-wrap:anywhere}
.nt-tx .av{width:18px;height:18px;border-radius:5px;font-size:9px;margin-right:6px;vertical-align:-4px}
.nt-tx a{display:block;font-size:12px;color:#6B6A66;text-decoration:underline;text-underline-offset:2px;white-space:normal}
.nt-0{margin:0;padding:40px 0;text-align:center;font-size:12.5px;color:#9A988F}
"""

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "board.js"), "rb") as _f:
    SCRIPT = _f.read()
SCRIPT_V = hashlib.sha256(SCRIPT + (CSS + ICON_CSS + PHONE_CSS + CAL_CSS + NOTICE_CSS).encode("utf-8")).hexdigest()[:12]     # 样式变了也算新版


def script_tag(ln, refresh):
    """页面上唯一的脚本。地址带指纹，可以一直存着；refresh：盘中每几秒自刷，0 是不刷。"""
    return '<script src="%s?v=%s" data-refresh="%d" defer></script>\n' % (e(ln.action("board.js")), SCRIPT_V, refresh)


PH_ICON = ('<svg viewBox="0 0 24 24" fill="none" stroke="#1F1E1D" stroke-width="1.7" stroke-linecap="round" '
           'stroke-linejoin="round" aria-hidden="true"><rect x="6.5" y="2.5" width="11" height="19" rx="2.6"></rect>'
           '<path d="M10.6 18.6h2.8"></path></svg>')
PH_CLOSE = ('<svg viewBox="0 0 24 24" fill="none" stroke="#1F1E1D" stroke-width="1.8" stroke-linecap="round" '
            'aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"></path></svg>')
PH_SEND = ('<svg viewBox="0 0 24 24" fill="none" stroke="#FFFFFF" stroke-width="2.4" stroke-linecap="round" '
           'stroke-linejoin="round" aria-hidden="true"><path d="M12 19V5M6 11l6-6 6 6"></path></svg>')
PH_GAP = 30 * 60          # 离上一个时间标签这么久了，才再标一次
PH_W, PH_H = 196, 58      # 海报上分时图的大小
PH_SIDE = {"buy": ("买", "#C0452F"), "sell": ("卖", "#2F8F5B")}


CA_ICON = ('<svg viewBox="0 0 24 24" fill="none" stroke="#1F1E1D" stroke-width="1.7" stroke-linecap="round" '
           'stroke-linejoin="round" aria-hidden="true"><rect x="3.5" y="5" width="17" height="15.5" rx="2.6"></rect>'
           '<path d="M3.5 10h17M8.5 3v4M15.5 3v4"></path></svg>')
CA_PREV = ('<svg viewBox="0 0 24 24" fill="none" stroke="#1F1E1D" stroke-width="2" stroke-linecap="round" '
           'stroke-linejoin="round" aria-hidden="true"><path d="M15 5l-7 7 7 7"></path></svg>')
CA_NEXT = CA_PREV.replace("M15 5l-7 7 7 7", "M9 5l7 7-7 7")


def _ca_arrow(here, ym, word, svg):
    if not ym:
        return '<span class="ca-a" aria-hidden="true">%s</span>' % svg
    m = "%04d-%02d" % ym
    return '<a class="ca-a" href="%s" data-m="%s" aria-label="%s">%s</a>' % (e("%s&cal=%s" % (here, m)), m, word, svg)


def _ca_row(x, day):
    """清单里的一行：日历条目一行字；约单点开（<details>）是打算和收盘后对上的成交。"""
    hid = " hidden" if day and x["date"] != day else ""
    dt = '<span class="ca-dt">%s</span>' % e(x["date"][5:])
    if x["k"] != "p":
        return ('<div class="ca-r" data-d="%s"%s><i class="ca-e"></i>%s<span class="ca-tx">%s</span></div>'
                % (e(x["date"]), hid, dt, e(x["text"])))
    more = "<p>%s</p>" % e(x["plan"]) + ('<p class="ca-pr">%s</p>' % e(x["detail"]) if x["detail"] else "")
    return ('<details class="ca-r ca-pl" data-d="%s"%s><summary><i class="ca-o"></i>%s<span class="ca-tx">%s</span>'
            '<em>%s</em></summary><div class="ca-pd">%s</div></details>'
            % (e(x["date"]), hid, dt, e(x["event"]), e(x["short"]), more))


def _app_cal(vm, here, x):
    """日历这个应用：能翻的几个月都画好，只露一个（其余 hidden），脚本翻月不用再取；
    没有脚本时箭头和日子是链接（cal=2027-01、day=2026-12-24），× 回 here。日历和约单都关着就没有这个应用（None）。"""
    c = vm.get("cal")
    if not c:
        return None
    by = {}
    for it in c["items"]:
        by.setdefault(it["date"], []).append(it)
    blocks = []
    for i, (y, m) in enumerate(c["months"]):
        ym = "%04d-%02d" % (y, m)
        cells = ['<span class="ca-d ca-n"></span>'] * date(y, m, 1).weekday()
        d = date(y, m, 1)
        while d.month == m:
            iso, its = d.isoformat(), by.get(d.isoformat(), [])
            cls = "ca-d" + "".join(" " + k for k, on in (("off", iso in c["off"]), ("now", iso == c["today"]),
                                                          ("on", iso == c["day"])) if on)
            dots = ('<i class="ca-o"></i>' if any(it["k"] == "p" for it in its) else "") + \
                   ('<i class="ca-e"></i>' if any(it["k"] != "p" for it in its) else "")
            inner = '<b>%d</b><span class="ca-p">%s</span>' % (d.day, dots)
            if its:
                cells.append('<a class="%s" href="%s" data-d="%s">%s</a>'
                             % (cls, e("%s&cal=%s&day=%s" % (here, ym, iso)), iso, inner))
            else:
                cells.append('<span class="%s" data-d="%s">%s</span>' % (cls, iso, inner))
            d += timedelta(days=1)
        rows = [_ca_row(it, c["day"]) for it in c["items"] if it["date"][:7] == ym]
        blocks.append(
            '<div class="ca-mo" data-m="%s"%s>\n<div class="ca-t">%s<b class="serif">%d 年 %d 月</b>%s%s'
            '<a class="ca-x" href="%s" aria-label="关上">%s</a></div>\n<div class="ca-c"><div class="ca-g">'
            '<div class="ca-w">%s</div><div class="ca-ds">%s</div></div>%s</div>\n</div>'
            % (ym, "" if (y, m) == tuple(c["month"]) else " hidden", x["back"], y, m,
               _ca_arrow(here, c["months"][i - 1] if i else None, "上个月", CA_PREV),
               _ca_arrow(here, c["months"][i + 1] if i + 1 < len(c["months"]) else None, "下个月", CA_NEXT),
               e(here), PH_CLOSE, "".join("<span>%s</span>" % w for w in WEEKDAY), "".join(cells),
               '<div class="ca-l">%s</div>' % "".join(rows) if rows else ""))
    return '<section class="ca" aria-label="日历">\n%s\n</section>' % "\n".join(blocks)


def phone_icon(vm, here):
    """总资产卡右上角的小手机，哪个应用有没看过的新东西都亮一个小点（各应用的红点合起来）。
    没有脚本时点它进信息（phone=1，大厅托管桌只转这个值）；有脚本时有新纸条进信息，没有停在主屏（board.js）。"""
    new = any(a[5](vm) for a in APPS)
    return ('<a class="ph-i" href="%s&amp;phone=1" aria-label="小手机%s">%s%s</a>\n'
            % (e(here), "，有新的" if new else "", PH_ICON, "<i></i>" if new else ""))


def _ph_date(d, today):
    return ("%d 年 " % int(d[:4]) if d[:4] != today[:4] else "") + "%d 月 %d 日" % (int(d[5:7]), int(d[8:10]))


def phone_fields(tab, hist=None, flow=False):
    """发完要回到哪一页：表单里的隐藏字段。"""
    if tab == "orders" and hist is not None:
        return [("tab", tab), ("view", "history"), ("days", hist["days"]), ("q", hist["q"]), ("page", hist["page"])]
    return [("tab", tab)] + ([("view", "flow")] if flow else [])


def _app_msg(vm, here, x):
    """信息这个应用：机的纸条、家里人点的表情、海报，按时间排；下面是递话的框和表情。x["shell"]：时间线留空
    （关着时跟着页面画好的那台，纸条等脚本去取，打开才算看过）。
    输入框和黑圆键排在表情前面（样子上用 order 摆回下面）：在框里敲回车等于点表单里第一个按钮，要的是「只发这句话」。"""
    ln = x["ln"]
    today, rows, last = vm["today"], [], None
    for it in ([] if x["shell"] else vm["phone"]["items"]):
        at = it["time"][:19]
        t = datetime.fromisoformat(at) if len(at) == 19 else None
        if t and (last is None or t.date() != last.date() or (t - last).total_seconds() >= PH_GAP):
            rows.append("<time>%s%s</time>" % ("" if at[:10] == today else _ph_date(at, today) + " ", at[11:16]))
            last = t
        if it["k"] == "note":
            rows.append('<div class="ph-m">%s</div>' % e(it["text"]))
        elif it["k"] == "me":
            rows.append('<div class="ph-me">%s%s</div>' % ("<span>%s</span>" % e(it["emoji"]) if it["emoji"] else "",
                                                           "<p>%s</p>" % e(it["text"]) if it["text"] else ""))
        else:
            rows.append(poster(vm, it, ln))
    hidden = "".join('<input type="hidden" name="%s" value="%s">' % (k, e(v))
                     for k, v in [("token", x["token"]), ("player", vm["player"])] + list(x["fields"]))
    return ('<div class="ph-t">%s%s<b class="serif">%s</b><a class="ph-x" href="%s" aria-label="关上">%s</a></div>\n'
            '<div class="ph-l"><div class="ph-tl">\n%s\n</div></div>\n'
            '<form method="post" action="%s" class="ph-f">%s\n<div class="ph-in"><span class="ph-w">'
            '<input type="text" name="text" maxlength="%d" placeholder="带一句" aria-label="带一句" autocomplete="off" '
            'enterkeyhint="send"></span><button type="submit" aria-label="发">%s</button></div>\n'
            '<div class="ph-e">%s</div></form>'
            % (x["back"], my_avatar(vm, "s", ln), e(vm["name"]), e(here), PH_CLOSE, "\n".join(rows),
               e(ln.action("phone")), hidden, phone.TEXT_MAX, PH_SEND,
               "".join('<button type="submit" name="emoji" value="%s">%s</button>' % (k, k) for k in phone.EMOJI)))


NT_ICON = ('<svg viewBox="0 0 24 24" fill="none" stroke="#1F1E1D" stroke-width="1.7" stroke-linecap="round" '
           'stroke-linejoin="round" aria-hidden="true"><path d="M5.5 17.5h13l-1.6-2.3V11a4.9 4.9 0 0 0-9.8 0v4.2z"></path>'
           '<path d="M10.1 20.2a2 2 0 0 0 3.8 0M12 4.3v1.8"></path></svg>')
_FACE_COLORS = None


def _nt_face(vm, av, ln):
    """换头像那条前面的小头像：notice 记下的那一刻的样子，读的时候再校验一遍（颜色只认调色板里的）。
    图片：还是现在这张的照图画，换掉了的画名字的第一个字；校验不过的不画。"""
    global _FACE_COLORS
    if _FACE_COLORS is None:
        _FACE_COLORS = {c for pair in profile.BG.values() for c in pair}
    try:
        av = tuple(av)
        if av[0] == "pixel" and len(av) == 2 and profile.cells_ok(av[1]):
            return avatar(av, "s", vm["name"])
        if av[0] == "image" and len(av) == 5:
            if vm["avatar"][0] == "image" and vm["avatar"][1] == av[1]:
                return my_avatar(vm, "s", ln)
            av = ("char", av[4], av[2], av[3])
        if av[0] in ("emoji", "char") and len(av) == 4 and av[2] in _FACE_COLORS and av[3] in _FACE_COLORS \
                and isinstance(av[1], str) and (profile.emoji_ok(av[1]) if av[0] == "emoji" else len(av[1]) == 1):
            return avatar(av, "s", vm["name"])
    except (TypeError, IndexError, ValueError):
        pass
    return ""


def _nt_time(at, today):
    return at[11:16] if at[:10] == today else at[5:10]


def _app_notice(vm, here, x):
    """通知这个应用：系统自己说的话（notice.view），新的在上，一条一行。空着写一句「还没有通知」。"""
    ln, today, rows = x["ln"], vm["today"], []
    for it in vm["notice"]["items"]:
        face = _nt_face(vm, it["av"], ln) if it.get("kind") == "avatar" and it.get("av") else ""
        link = ('<a href="%s" target="_blank" rel="noopener noreferrer">%s</a>'
                % (e(it["url"]), e(it["url"].split("://", 1)[1])) if it.get("kind") == "version" and it.get("url")
                and notice.URL_RE.match(it["url"]) else "")
        rows.append('<li class="nt-r"><time>%s</time><span class="nt-tx">%s%s%s</span></li>'
                    % (e(_nt_time(it.get("time") or "", today)), face, e(it.get("text") or ""), link))
    body = '<ul class="nt-l">\n%s\n</ul>' % "\n".join(rows) if rows else '<p class="nt-0">还没有通知</p>'
    return ('<div class="ph-t">%s<b class="serif">通知</b><a class="ph-x" href="%s" aria-label="关上">%s</a></div>\n'
            '<div class="nt-c">%s</div>' % (x["back"], e(here), PH_CLOSE, body))


AP_MSG = ('<svg viewBox="0 0 24 24" fill="none" stroke="#1F1E1D" stroke-width="1.7" stroke-linecap="round" '
          'stroke-linejoin="round" aria-hidden="true"><path d="M6 4.5h12a3 3 0 0 1 3 3v7a3 3 0 0 1-3 3h-6.5L7 21v-3.5H6'
          'a3 3 0 0 1-3-3v-7a3 3 0 0 1 3-3z"></path></svg>')

# 小手机里的应用，主屏上按这个顺序一格一格排。一行一个：
#   (键, 名字, 主屏上的图标, 没有脚本时点进去的参数, 里面画什么, 红点)
#   里面画什么：(vm, here, x) → 那个应用整块的 HTML，x 里有 back（左上角「‹」回主屏）、token、ln、fields、shell；
#              这台机用不上它（比如日历和约单都关着）回 None，主屏上就没有这一格。
#   红点：(vm) → 有没有没看过的。打开那个应用才灭（没有脚本是打开那一页时服务端记的；脚本在后台取一次那个参数的页）。
# 加一个应用只加一行（再给它一个画里面的函数）；信息是活的那一个（脚本轮询 phone.json 换时间线），别的跟着页面画好。
APPS = [
    ("msg", "信息", AP_MSG, "phone=1", _app_msg, lambda vm: bool(vm["phone"]["new"])),
    ("cal", "日历", CA_ICON, "cal=1", _app_cal, lambda vm: bool(vm.get("cal") and vm["cal"]["new"])),
    ("notice", "通知", NT_ICON, "phone=notice", _app_notice, lambda vm: bool(vm.get("notice") and vm["notice"]["new"])),
]


def phone_panel(vm, token, here, ln, fields, app="msg", shell=False):
    """小手机：遮罩 + 一台手机。here 是这一页自己的地址（关上、点遮罩回这里）；fields 是发完要回到哪一页的隐藏字段。
    app：露哪一块——"home" 主屏（一格一格的应用），或者 APPS 里的一个键；别的都藏着（hidden），脚本换的时候不用再取。
    只有一个应用（日历和约单都关着）就没有主屏、没有「‹」，跟以前一样只有信息。
    shell=True：关着时跟着页面画好的那台（停在主屏，信息的时间线留空）；只有一个应用时不用画，回 ""（脚本从 phone.json 取）。"""
    x = {"token": token, "ln": ln, "fields": fields, "shell": shell,
         "back": '<a class="ph-bk" href="%s" aria-label="回主屏">%s</a>' % (e(here + "&phone=home"), CA_PREV)}
    apps = [(a, a[4](vm, here, x)) for a in APPS]
    apps = [(a, inner) for a, inner in apps if inner is not None]
    if len(apps) < 2:
        if shell:
            return ""
        x["back"] = ""
        apps = [(a, a[4](vm, here, x)) for a, _inner in apps]
        app = apps[0][0][0]
    elif app not in [a[0] for a, _inner in apps]:
        app = "home"
    parts = []
    if len(apps) > 1:
        tiles = []
        for a, _inner in apps:
            new = a[5](vm)
            tiles.append('<a class="ph-a" href="%s" data-app="%s" aria-label="%s%s"><span>%s%s</span><b>%s</b></a>'
                         % (e("%s&%s" % (here, a[3])), a[0], a[1], "，有新的" if new else "", a[2],
                            "<i></i>" if new else "", a[1]))
        parts.append('<div class="ph-home"%s>\n<div class="ph-t">%s<b class="serif">%s</b>'
                     '<a class="ph-x" href="%s" aria-label="关上">%s</a></div>\n<div class="ph-ap">%s</div>\n</div>'
                     % ("" if app == "home" else " hidden", my_avatar(vm, "s", ln), e(vm["name"]), e(here), PH_CLOSE,
                        "".join(tiles)))
    for a, inner in apps:
        parts.append('<div class="ph-app" data-app="%s"%s>\n%s\n</div>' % (a[0], "" if app == a[0] else " hidden", inner))
    return ('<a class="ph-bg" href="%s" aria-label="关上"></a>\n<section class="ph" aria-label="小手机">\n%s\n</section>'
            % (e(here), "\n".join(parts)))


def poster(vm, p, ln=None, face=None):
    """一张海报：做T（当天的分时线和买卖点，没有线就写均价）或清仓（均价、拿了几天，落袋 / 认赔）。
    face：左下角的头像（画好的）；不给就是这一页这台机的头像。大厅泳池里晒出来的那张也是这个函数画的（数、线、名字大厅自己出）。"""
    avg = [('<div class="pb-r"><span>%s</span><b>%s</b></div>' % (k, rules.px(p["code"], v)))
           for k, v in (("买入均价", p["buy"]), ("卖出均价", p["sell"]))]
    if p["kind"] == "out":
        body = "".join(avg) + '<div class="pb-r"><span>拿了</span><b>%d 天</b></div>' % p["days"]
        word, quote_ = "<small>%s</small>" % phone.out_word(p["pnl"]), p.get("words")
    else:
        body = ph_chart(p) if p.get("line") else "".join(avg)
        word, quote_ = "", p.get("motto")
    return ('<div class="pb"><div class="pb-h"><b>%s</b><span>%s</span></div>\n%s\n'
            '<div class="pb-n"><span class="pb-w">%s<b>%s</b></span><strong class="%s">%s%s</strong></div>%s</div>'
            % (e(p["name"]), _ph_date(p["date"], vm["today"]), body, face or my_avatar(vm, "s", ln),
               e(vm["name"]), _cls(p["pnl"]).strip(), word, _signed(p["pnl"]),
               '<div class="pb-q">「%s」</div>' % e(quote_) if quote_ else ""))


def ph_text_box(x, y, anchor, text):
    """标字占的地方 (左, 上, 右, 下)：9.5px 的半粗字，汉字一个字宽，数字按宽的算。"""
    w = sum(9.5 if ord(c) > 0x2E80 else 2.8 if c in " ." else 6.4 for c in text)
    left = x - (w if anchor == "end" else w / 2 if anchor == "middle" else 0)
    return left, y - 8.2, left + w, y + 1.2


def ph_chart(p):
    """分时线和买卖点。每个标字先试点子旁边那几个位置（卖的偏上、买的偏下），压着线、压着别的字、出了界就换一个；
    都不行就满图找最近的空地——线最高只到 6、最低只到 52，上下各留着一行字的高度，总找得到。
    同一边第一笔一定标字，后面几笔标不到跟前就只画点。"""
    line, code = p["line"], p["code"]
    have = [(i, v) for i, v in enumerate(line) if v is not None]
    vals = [v for _i, v in have] + [f[2] for f in p["fills"]]
    lo, hi = min(vals), max(vals)
    X = lambda i: i / phone.DAY_MINUTES * PH_W                                                  # noqa: E731
    Y = lambda v: PH_H / 2 if hi - lo < 1e-9 else 6 + (hi - v) / (hi - lo) * (PH_H - 12)      # noqa: E731
    pts = [(X(i), Y(v)) for i, v in have]
    # 沿着线每半格取一个点，连同线本身的粗细，当成标字不能碰的地方
    solid = []
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        n = int(max(abs(x1 - x0), abs(y1 - y0)) / 0.5) + 1
        solid += [(x0 + (x1 - x0) * k / n, y0 + (y1 - y0) * k / n) for k in range(n + 1)]

    def spot(i, v):
        """成交落在线上哪儿。那一分钟的线够不着这个价（开盘前排的单、没人来时漏掉的价，事后才撮合到）：
        往前找最早到过这个价的那一分钟。"""
        near = [(j, x) for j, x in have if i - 1 <= j <= i + 1]
        tol = max((hi - lo) * 0.06, 1e-9)
        if near and min(x for _j, x in near) - tol <= v <= max(x for _j, x in near) + tol:
            return i
        past = [(j, x) for j, x in have if j <= i] or have
        for k, (j, x) in enumerate(past):
            if abs(x - v) < 1e-9 or (k and (past[k - 1][1] - v) * (x - v) < 0):
                return j
        return min(past, key=lambda q: abs(q[1] - v))[0]

    dots = [(side, X(spot(i, v)), Y(v), "%s %s" % (PH_SIDE[side][0], rules.px(code, v))) for side, i, v in p["fills"]]
    taken = []

    def free(x, y, an, text):
        l, t, r, b = ph_text_box(x, y, an, text)
        return (l >= -3 and r <= PH_W + 3 and t >= -7.5 and b <= PH_H + 7.5
                and not any(l - 0.8 < a < r + 0.8 and t - 0.8 < c < b + 0.8 for a, c in solid)
                and not any(l - 3.2 < a < r + 3.2 and t - 3.2 < c < b + 3.2 for _s, a, c, _t in dots)
                and not any(l < q[2] + 2 and q[0] < r + 2 and t < q[3] and q[1] < b for q in taken))

    up = [(-7, -3, "end"), (0, -7, "middle"), (7, -3, "start")]
    down = [(0, 14, "middle"), (7, 9, "start"), (-7, 9, "end")]
    anywhere = [(x / 2, y / 2) for x in range(0, PH_W * 2, 5) for y in range(0, (PH_H + 16) * 2, 2)]
    marks, first = {}, set()
    order = sorted(range(len(dots)), key=lambda k: (dots[k][0] in {q[0] for q in dots[:k]}, k))      # 两边各自的第一笔先挑位置
    for k in order:
        side, x, y, text = dots[k]
        if any(dots[j][3] == text and abs(dots[j][1] - x) < 24 for j in marks):
            continue                                        # 同一个价连着成交几笔：标一次
        tries = [(x + dx, y + dy, an) for dx, dy, an in (up + down if side == "sell" else down + up)]
        if side not in first:
            # 越近越好；贴到卡片标题底下的那一行留到最后
            tries += sorted(((a, c - 7, "start") for a, c in anywhere),
                            key=lambda q: abs(q[0] + 20 - x) + 2 * abs(q[1] - 4 - y) + (20 if q[1] < 5 else 0))
        hit = next((q for q in tries if free(q[0], q[1], q[2], text)), None)
        if hit:
            first.add(side)
            marks[k] = hit
            taken.append(ph_text_box(hit[0], hit[1], hit[2], text))
    out = ['<svg viewBox="0 0 %d %d" role="img" aria-label="%s"><path d="M%s" fill="none" stroke="#1F1E1D" stroke-width="1.4" '
           'stroke-linejoin="round"></path>'
           % (PH_W, PH_H, e("当天走势，" + "，".join(q[3] for q in dots)), " L".join("%.1f %.1f" % q for q in pts))]
    for k, (side, x, y, text) in enumerate(dots):
        color = PH_SIDE[side][1]
        out.append('<circle cx="%.1f" cy="%.1f" r="2.9" fill="%s" stroke="#FFFFFF" stroke-width="1.5"></circle>' % (x, y, color))
        if k in marks:
            out.append('<text x="%.1f" y="%.1f" font-size="9.5" font-weight="600" fill="%s" text-anchor="%s">%s</text>'
                       % (marks[k][0], marks[k][1], color, marks[k][2], text))
    return "".join(out) + "</svg>"


def week_card(vm):
    w = vm["week"]
    if not w:
        return ('<div class="card small"><strong>本周到现在</strong><br>'
                '这周还没收过盘，收盘以后这里会有数。</div>')
    s = "%+.2f%%" % w["pct"]
    if w["gap"] is not None:
        s += "，%s上证 %.2f%%" % ("跑赢" if w["gap"] >= 0 else "跑输", abs(w["gap"]))
    look = ""
    if w.get("sectors"):
        look = "<br>关注的板块这周：%s" % "，".join("%s %s" % (e(n), _pn(x, "%+.2f%%" % x)) for n, x in w["sectors"])
    return ('<div class="card small"><strong>本周到现在</strong><br>%s<br>做了 %d 笔，赚钱的 %d 笔%s'
            '<br><span class="muted">算到 %s</span></div>' % (e(s), w["trades"], w["wins"], look, e(w["upto"])))


TABS = (("holdings", "持仓"), ("orders", "交易"), ("pocket", "钱包"), ("points", "积分"), ("profile", "档案"))


def panel(*parts):
    return '<div class="panel">\n%s\n</div>' % "\n".join(x for x in parts if x)


def tab_panel(vm, tab, token, ln):
    """一个页签底下那一整块。"""
    if tab == "holdings":
        return panel(holdings(vm))
    if tab == "orders":
        return panel(orders(vm, ln), week_card(vm))
    if tab == "points":
        return panel(points_panel(vm), points_flow(vm, ln))
    if tab == "profile":
        return panel(ticket(vm, ln), avatar_form(vm, token, ln), hall_line(vm))
    return panel(pocket(vm, token, ln))


def rest(vm, tab, token, ln):
    """别的页签的面板，跟着这一页一起画好（数都取过了，不多费什么），脚本点了就换；放在 <template> 里，没脚本时等于没有。"""
    return '<template id="rest">\n%s\n</template>' % "\n".join(
        '<div data-tab="%s">%s</div>' % (e(ln.url(vm["player"], k)), tab_panel(vm, k, token, ln))
        for k, _n in shown_tabs(vm) if k != tab)


def shown_tabs(vm):
    return [(k, n) for k, n in TABS if k != "points" or vm.get("points")]   # 积分关了就不出这个页签


def tab_bar(vm, tab, dots=(), ln=None):
    """页签一排：当前这个黑字白底，有动向的带小红点；积分关了就不出积分页签。"""
    ln = ln or ROOT
    return "".join('<a class="tab%s" href="%s">%s%s</a>'
                   % (" on" if k == tab else "", e(ln.url(vm["player"], k)), e(name),
                      '<span class="dot" title="有新动向"></span>' if k in dots else "")
                   for k, name in shown_tabs(vm))


def render(vm, csrf="", tab=None, dots=(), hist=None, flow=None, base="/", local_only_badge=True,
           hall_link="", hall_post=False):
    """把 pages.gather() 的结果拼成整页 HTML。tab = 哪一页签；
    hist = gather_history() 的结果（交易页签里的历史成交），给了就画历史页；
    flow = 最近 30 条积分流水（积分页签里点进去的明细），给了就画明细页；
    档案是第五个页签（tab=profile）；vm["phone"]["app"] 不空：小手机开着（停在主屏或者哪个应用），叠在这一页上面。
    csrf = 表单里隐藏令牌的值；base = 站内链接和表单 action 的前缀；local_only_badge = 顶栏要不要
    「只在这台电脑上能打开」；hall_link = 大厅的地址，给了页头右上角就有「账户 ｜ 大厅」开关（账户那格指回这台机）；
    hall_post = 「大厅」那格提交到 <base>to_hall（带 csrf），由看板的服务端带着条子送过去，不直接链到大厅。
    都不给就是没配大厅的本机看板现在的样子。"""
    ln = Links(base)
    hall_link = norm_hall_link(hall_link)
    token = csrf
    keys = [k for k, _ in TABS]
    if tab not in keys:
        tab = "holdings"
    form = (ln.action("to_hall"), vm["player"], token) if hall_post else None
    switch = hall_switch(ln.url(vm["player"], "holdings"), hall_link, "account", form) if hall_link else ""
    css = SWITCH_CSS + (SWITCH_FORM_CSS if form else "") if switch else ""
    body = [header("%s 的牌桌" % vm["player"], vm["now"], vm["session"], vm["trading_day"], local_only_badge, switch)]
    if len(vm["players"]) > 1:
        body.append('<nav aria-label="切换">%s</nav>' % "".join(
            '<a href="%s"%s>%s</a>' % (e(ln.url(p, tab)), ' class="on"' if p == vm["player"] else "", e(p))
            for p in vm["players"]))
    inner = (history(vm, hist, ln) if tab == "orders" and hist is not None
             else flow_all(vm, flow, ln) if tab == "points" and flow is not None else None)        # 页签里再点进去的那一层
    here = ln.here(vm["player"], tab, hist, flow is not None)
    top = [hero(vm, ln, phone_icon(vm, here))]        # 总览置顶，下面是页签；右上角小手机（信息、日历都在里面）
    tabs = tab_bar(vm, tab, dots, ln)
    body.append('<main>\n%s\n<div class="tabs" role="tablist">%s</div>\n%s\n</main>'
                % ("\n".join(top), tabs, panel(inner) if inner else tab_panel(vm, tab, token, ln)))
    body.append("<footer>%s</footer>" % FOOT)
    body.append(rest(vm, None if inner else tab, token, ln))
    app = vm["phone"].get("app")                    # 小手机开着停在哪儿：home 主屏、msg 信息、cal 日历；None 关着
    fields = phone_fields(tab, hist, tab == "points" and flow is not None)
    if app:
        body.append(phone_panel(vm, token, here, ln, fields, app))
    else:                                           # 关着：主屏和日历跟着页面画好，脚本点图标就弹出来；没有脚本时等于没有
        shell = phone_panel(vm, token, here, ln, fields, "home", shell=True)
        if shell:                                   # id 还叫 cal：日历单独弹出那时候起的名，大厅那头认它（关着的那份不算开着）
            body.append('<template id="cal">\n%s\n</template>' % shell)
    is_open = bool(app)
    # 盘中自己刷新（停在同一页签）。没有脚本时小手机开着就不刷，不然正在打的字会被冲掉、日历会被关上；脚本只换变了的几块，开着也照刷
    live = vm["session"] in ("am", "pm")
    refresh = here if live and not is_open else None
    return doc("%s 的牌桌" % vm["player"], "\n".join(body), refresh,
               css + ICON_CSS + PHONE_CSS + CAL_CSS + NOTICE_CSS, cover=is_open, script=script_tag(ln, REFRESH_SECONDS if live else 0))


def plain(title, text, local_only_badge=True, base="/", hall_link=""):
    """只有一句话的整页（空桌、没有这台机、出错）。base、hall_link 同 render()，账户那格指回首页。"""
    hall_link = norm_hall_link(hall_link)
    switch = hall_switch(norm_base(base), hall_link, "account") if hall_link else ""
    return doc(title, '%s\n<main><div class="card" style="flex:1">%s</div></main>\n<footer>%s</footer>'
                % (header(title, config.now(), tradecal.session_state(), tradecal.is_trading_day(), local_only_badge,
                          switch), e(text), FOOT), css=SWITCH_CSS if switch else "")
