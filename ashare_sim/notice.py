# -*- coding: utf-8 -*-
"""小手机里的「通知」（项目主人 12/17）：系统自己说的话，不是机写的。只放这几样（成交、日历当天的事、结算一律不放——
「交易里看到的信息已经很完整了，日历上的事也一样」）：

  kind = "hall"     推到大厅打开 / 关上 / 关着时传了一次（hall._tell）。12/17 以前这几行夹在「信息」时间线里
                    （phone.json 的 system），那些老的照旧留在 phone.json，这里读出来一起排，打开也记成看过
         "avatar"   机换了头像（机敲 头像；家里人在看板档案页签上传图片，见 commands）。存的是那一刻头像的样子
                    （profile.avatar 给的那几样：表情和底色、画的格子、名字的第一个字；图片只有指纹），不存图片路径
         "version"  有新版本：自己装、开了推大厅的，大厅收推送的回包里带 latest（见 hall.send），比自己的 RELEASE 新才记，
                    同一个版本只记一次（latest 里记着这台机说过的最新的那个，回头的、一样的都不再记）。不为这个另连任何地址
         "admin"    托管桌的管理员升级时说的一句（大厅 admin.py notice-all → python3 -m ashare_sim.notice <一句话>）
家里人看：看板小手机里的「通知」，新的在上，一条一行，左边小灰时间；有没看过的亮红点，打开才灭（opened）。
机那边不提醒，不占纸条，不进推大厅的包、不进泳池、不进导出。

数据：notice.json（数据目录里，写的时候在那把大锁里）
  {"players": {机名: [{time, kind, text, seen: 家里人看过的时刻或 None, av?: 头像样子, v?: 版本, url?: 去哪下}]},
   "latest": {机名: 说过的最新版本}}
  一台机最多留 KEEP 条，旧的从前面丢。
"""
import argparse
import re
import sys

from . import RELEASE, config, profile, store

FILE = "notice.json"
KEEP = 100
TEXT_MAX = 120                  # 管理员一句话最多几个字
URL_MAX = 200
VERSION_RE = re.compile(r"^beta([0-9]{1,4})$")
URL_RE = re.compile(r"^https://[A-Za-z0-9.-]+(?::[0-9]{1,5})?(?:/[A-Za-z0-9._~%/?&=+#-]*)?$")
SAY_AVATAR = "%s 换了新头像"
SAY_AVATAR_HALL = "\n这张会出现在大厅榜上"           # 开着推大厅时换成图片头像
SAY_VERSION = "有新版本 %s"
KINDS = ("hall", "avatar", "version", "admin")


def _now():
    return config.now().isoformat(timespec="seconds")


def _peek(name):
    try:
        return store.load_ledger(name, {})
    except store.CorruptFile as ex:
        print(str(ex), file=sys.stderr)
        return {}


def add(player, kind, text, **extra):
    """记一条。在数据目录的锁里调。"""
    st = store.load_ledger(FILE, {})
    mine = st.setdefault("players", {}).setdefault(player, [])
    mine.append(dict({"time": _now(), "kind": kind, "text": text, "seen": None}, **extra))
    del mine[:-KEEP]
    store.save_json(FILE, st)


def _legacy(player):
    """12/17 以前夹在信息里的系统消息（phone.json 的 system）。"""
    from . import phone                       # phone 要用 hall，hall 要用这里：放在这里导入免得互相导入
    return [dict(m, kind="hall", old=True) for m in _peek(phone.FILE).get("system", {}).get(player, [])]


def view(player):
    """{items: 新的在前（最多 KEEP 条）, new: 有没有没看过的}。只读。"""
    items = _legacy(player) + [dict(m) for m in _peek(FILE).get("players", {}).get(player, [])]
    order = sorted(range(len(items)), key=lambda i: (str(items[i].get("time") or "")[:19], i), reverse=True)
    items = [items[i] for i in order[:KEEP]]          # 同一秒里的：后写的在上
    return {"items": items, "new": any(not x.get("seen") for x in items)}


def opened(player, v):
    """家里人打开了通知：view() 给出来的都算看过。"""
    if not v["new"]:
        return
    from . import phone
    shown = {(x["time"], x["text"]) for x in v["items"] if not x.get("seen")}
    with store.FileLock():
        for name, key in ((FILE, "players"), (phone.FILE, "system")):
            st = store.load_ledger(name, {})
            hit = False
            for m in st.get(key, {}).get(player, []):
                if not m.get("seen") and (m.get("time"), m.get("text")) in shown:
                    m["seen"] = _now()
                    hit = True
            if hit:
                store.save_json(name, st)


# ── 换头像 ──

def avatar_look(acct, player):
    """头像那一刻的样子（profile.avatar 校验过的那几样，列表）。图片只留指纹，不留路径。"""
    return list(profile.avatar(acct, player))


def avatar_changed(player, acct, before, hall_on=False):
    """头像真的换了（跟 before 不一样）就记一条。在数据目录的锁里调；出了错不挡换头像。"""
    try:
        if (profile.get(acct).get("avatar") or None) == (before or None):
            return
        look = avatar_look(acct, player)
        text = SAY_AVATAR % profile.display_name(acct, player)
        if look[0] == "image" and hall_on:
            text += SAY_AVATAR_HALL
        add(player, "avatar", text, av=look)
    except Exception as ex:
        print("[notice] 换头像没记上：%s" % type(ex).__name__, file=sys.stderr)


# ── 新版本 ──

def number(v):
    m = VERSION_RE.match(v) if isinstance(v, str) else None
    return int(m.group(1)) if m else None


def latest_of(obj):
    """大厅回包里的 latest → {"v": "beta8", "url": 只认 https 的地址或没有} 或 None（看不懂、不比自己新）。"""
    if not isinstance(obj, dict):
        return None
    v = obj.get("version")
    n = number(v)
    if n is None or n <= (number(RELEASE) or 0):
        return None
    out = {"v": v}
    url = obj.get("url")
    if isinstance(url, str) and len(url) <= URL_MAX and URL_RE.match(url):
        out["url"] = url
    return out


def got_latest(player, info):
    """推大厅回包里说有新版本（latest_of 给的）：这台机没说过这个版本、也没说过更新的，记一条。在数据目录的锁里调。"""
    st = store.load_ledger(FILE, {})
    told = number(st.get("latest", {}).get(player)) or 0
    if number(info["v"]) <= told:
        return
    st.setdefault("latest", {})[player] = info["v"]
    store.save_json(FILE, st)
    extra = {"v": info["v"]}
    if info.get("url"):
        extra["url"] = info["url"]
    add(player, "version", SAY_VERSION % info["v"], **extra)


# ── 托管桌：管理员说一句 ──

def say_all(text):
    """给这个数据目录里每台机的通知都写一条（管理员升级时用）。自己拿锁。返回写了几台。"""
    from . import engine
    with store.FileLock():
        players = list(store.load_ledger(engine.ACCOUNTS, {}))
        for p in players:
            add(p, "admin", text)
    return len(players)


def main(argv=None, stderr=None, stdout=None):
    """python3 -m ashare_sim.notice [--home 数据目录] <一句话>：给这张桌每台机的通知写一条。
    退出码：0 写好了；2 参数不对（没写话、太长）；1 出错了。"""
    stderr, stdout = stderr or sys.stderr, stdout or sys.stdout
    ap = argparse.ArgumentParser(prog="python3 -m ashare_sim.notice", allow_abbrev=False)
    ap.add_argument("--home")
    ap.add_argument("words", nargs="*")
    try:
        a = ap.parse_args(sys.argv[1:] if argv is None else argv)
    except SystemExit:
        return 2
    text = profile.clean(" ".join(a.words))
    if not text or len(text) > TEXT_MAX:
        print("要写一句话（%d 个字以内）。" % TEXT_MAX, file=stderr)
        return 2
    if a.home:
        config.configure(home=a.home)
    try:
        n = say_all(text)
    except store.CorruptFile as ex:
        print(str(ex), file=stderr)
        return 1
    print("写了 %d 台" % n, file=stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
