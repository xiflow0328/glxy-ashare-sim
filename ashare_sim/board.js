// 看板的脚本：小手机开、关、换应用（主屏、信息、日历、通知）、发都不重新加载，日历翻月、点日子也不；机的新纸条、新海报自己冒出来；
// 换页签、面板里的链接、盘中每分钟自刷只换变了的那几块。
// 没有它（没加载、被禁、出错）页面照旧：图标、主屏上的应用、‹、×、遮罩是链接，表情和发是表单，自刷是 <noscript> 里那一行 meta。
// 小手机关着时跟着页面画好放在 <template id="cal"> 里（主屏、日历都在，信息的时间线留空）；时间线由服务端画好（phone.json 给的
// 那一段，跟整页里是同一个函数、同一套转义），这里用 DOMParser 拆开，只取时间线那个节点；只有信息一个应用（没有那个 template）时
// 整台手机从 phone.json 取。换页签和自刷取的是整页，也只取那几块。DOMParser 拆出来的脚本不会执行，页面的 CSP 也不许内联的脚本和事件属性。
// 家里人刚发的、服务端说的原因，只用 textContent 放。
(function () {
  "use strict";
  var me = document.currentScript;
  if (!me || !window.fetch || !window.DOMParser || !window.URLSearchParams || !history.pushState || !Element.prototype.closest
      || !document.querySelector("a.ph-i")) { return; }

  var OPEN = 10000, SHUT = 60000, SLOWEST = 300000;      // 手机开着、关着各隔多久问一次；出错以后最慢多久
  var DOWN = 240, AGAIN = 5000;                          // 滑下去的时长（同 ui.py 的 ph-down）；连点同一个算一次（同 phone.AGAIN）
  var DOC = String(Math.random()).slice(2);              // 认得出历史里哪几条是这一次加载压进去的

  function $(s) { return document.querySelector(s); }
  function parse(text) { return new DOMParser().parseFromString(text, "text/html"); }
  function el(tag, cls, text) {
    var x = document.createElement(tag);
    if (cls) { x.className = cls; }
    if (text) { x.textContent = text; }
    return x;
  }
  function bare(h) { return h.replace(/[?&](phone=(1|home|notice)|cal=[^&]*(&day=[^&]*)?)$/, ""); }

  var here = bare($("a.ph-i").getAttribute("href"));     // 现在这一页的地址，不带 phone=…、cal=…
  function asked() {                                     // 地址里说手机开着停在哪儿：home / msg / cal / notice；没开是 ""
    var q = location.search;
    return /[?&]phone=1(&|$)/.test(q) ? "msg" : /[?&]cal=/.test(q) ? "cal" : /[?&]phone=home(&|$)/.test(q) ? "home"
         : /[?&]phone=notice(&|$)/.test(q) ? "notice" : "";
  }

  // ── 手机：bg 遮罩、box 手机，关着的时候摘下来留着（没发出去的字还在框里）。app 是停在哪儿：home 主屏，或者一个应用的键 ──

  var bg = $("a.ph-bg"), box = $("section.ph"), up = !!box, off = null, app = "msg";
  var going = false, again = "";                         // 正在退回上一条历史；退的时候又点了图标（要去哪儿）
  var view = $('meta[name="viewport"]');

  function fromTemplate(doc) {                           // 关着的那台（主屏、日历都在里面，信息的时间线留空）
    var t = doc.querySelector("template#cal");
    return t && t.content.querySelector("section.ph") ? t.content : null;
  }
  if (!box && fromTemplate(document)) {
    bg = document.adoptNode(fromTemplate(document).querySelector("a.ph-bg"));
    box = document.adoptNode(fromTemplate(document).querySelector("section.ph"));
  }
  function home() { return box && box.querySelector(".ph-home"); }
  function pane(k) { return k === "home" ? home() : box.querySelector('.ph-app[data-app="' + k + '"]'); }
  function tile(k) { return home() && home().querySelector('a.ph-a[data-app="' + k + '"]'); }
  if (up) { app = home() && !home().hidden ? "home" : box.querySelector(".ph-app:not([hidden])").getAttribute("data-app"); }

  function addr(k) {                                     // 这个样子的地址：k 空的是关着
    var t = k && k !== "home" && k !== "msg" && tile(k);
    return k === "msg" ? here + "&phone=1" : k === "home" ? here + "&phone=home" : t ? here + "&" + t.getAttribute("href").split("&").pop()
         : here;
  }

  function cover(on) {                                   // 铺到屏幕边，安全区才报得出来：只在手机开着时
    var s = view.getAttribute("content").replace(/, viewport-fit=cover$/, "");
    view.setAttribute("content", on ? s + ", viewport-fit=cover" : s);
  }

  // 进一个应用时要做的事（没有的就什么都不做）。日历：回到这个月、哪天都没点
  var ENTER = {
    cal: function (p) {
      var now = p.querySelector(".ca-d.now");
      if (now) { cmonth(now.closest(".ca-mo").getAttribute("data-m")); }
    }
  };

  function screen(k) {                                   // 整台手机换成主屏或者某个应用
    var t, i;
    if (!pane(k)) { k = home() ? "home" : "msg"; }
    box.querySelectorAll(".ph-home, .ph-app").forEach(function (x) { x.hidden = x !== pane(k); });
    app = k;
    if (k === "msg") {
      tried = "";
      box.querySelector(".ph-l").scrollTop = 0;          // 时间线是倒着排的，0 就是最底
      later(0);                                          // 有没看过的：马上去说「看到了」
    } else if (k !== "home") {
      if (ENTER[k]) { ENTER[k](pane(k)); }
      t = tile(k);
      i = t && t.querySelector("i");
      if (i) {                                           // 打开了：小点灭，在后台取一次这个应用的那一页，服务端就记成看过
        i.remove();
        t.setAttribute("aria-label", t.querySelector("b").textContent);
        fetch(t.getAttribute("href"), { credentials: "same-origin", cache: "no-store" }).catch(function () {});
      }
    }
    if (box.contains(document.activeElement)) { document.activeElement.blur(); }
    dot();
  }

  function show(k) {
    up = true;
    clearTimeout(off);
    bg.className = "ph-bg ph-go";
    box.className = "ph ph-go";
    cover(true);
    document.body.appendChild(bg);
    document.body.appendChild(box);
    screen(k);
    later(0);
  }

  function hide() {
    var still = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;
    up = false;
    if (box.contains(document.activeElement)) { document.activeElement.blur(); }
    bg.className = "ph-bg ph-by";
    box.className = "ph ph-by";
    off = setTimeout(function () { bg.remove(); box.remove(); cover(false); }, still ? 0 : DOWN);
    dot();
    later(SHUT);
  }

  function open(k) {
    if (going) { again = k; return; }
    history.pushState({ ph: DOC }, "", addr(k));
    show(k);
  }

  function to(k) {                                       // 开着的时候换：不多压一条历史，后退还是关上
    history.replaceState(history.state, "", addr(k));
    screen(k);
  }

  function close() {
    if (!up) { return; }
    hide();
    if (history.state && history.state.ph === DOC) {     // 是这次点开压进去的那一条：退回去，不越堆越长
      going = true;
      history.back();
    } else {
      history.replaceState(null, "", addr(""));
    }
  }

  window.addEventListener("popstate", function () {
    var url = bare(location.pathname + location.search), k = asked();
    going = false;
    if (url !== here) { go(url, false); }
    if (k && !up) {
      if (box) { show(k); } else { location.reload(); }
    } else if (!k && up) {
      hide();
    } else if (k && up && k !== app) {
      screen(k);
    }
    if (again) { k = again; again = ""; open(k); }
  });

  // ── 日历：能翻的几个月都在里面，翻月、点日子只是露哪个、收哪几行 ──

  function cpick(mo, d) {                                // 这个月里只列 d 那天的；d 是空的就整个月
    mo.querySelectorAll(".ca-d.on").forEach(function (x) { x.classList.remove("on"); });
    mo.querySelectorAll(".ca-r").forEach(function (r) { r.hidden = !!d && r.getAttribute("data-d") !== d; });
    if (d) { mo.querySelector('.ca-d[data-d="' + d + '"]').classList.add("on"); }
  }

  function cmonth(m) {
    box.querySelectorAll(".ca-mo").forEach(function (x) {
      x.hidden = x.getAttribute("data-m") !== m;
      cpick(x, "");
    });
  }

  // ── 取：phone.json 只读；手机开着、有没看过的，改成发一个空的 POST，回来的这些就算看过 ──

  var v = "", tried = "";                                // 手里这份的指纹；哪一份已经说过「看到了」
  var news = !!(home() ? tile("msg").querySelector("i") : $("a.ph-i i"));      // 信息里有没有没看过的
  var timer = null, busy = false, dead = false, slow = 0, turn = 0, wanted = false;
  var odd = up && app === "msg" && news;                 // 开着信息进来、小点却还亮着：是别的网站带过来的，服务端没算看过，这里也不替他算

  function dot() {                                       // 信息那一格跟着 news；页头的小手机是各格合起来，开着时不亮
    var a = $("a.ph-i"), i = a.querySelector("i"), t = tile("msg"), ti = t && t.querySelector("i"), on;
    if (t && news && !ti) { t.querySelector("span").appendChild(el("i")); }
    if (t && !news && ti) { ti.remove(); }
    if (t) { t.setAttribute("aria-label", "信息" + (news ? "，有新的" : "")); }
    on = !up && (news || !!(home() && home().querySelector(".ph-a i")));
    if (on && !i) { a.appendChild(el("i")); }
    if (!on && i) { i.remove(); }
    a.setAttribute("aria-label", "小手机" + (on ? "，有新的" : ""));
  }

  function reply(res) {
    return res.json().catch(function () { return {}; }).then(function (d) {
      if (!res.ok || !d || !d.v) { throw { status: res.status, why: d && d.why }; }
      return d;
    });
  }

  function get() {
    var u = new URL(here, location.href);
    u.pathname += "phone.json";
    if (box && v) { u.searchParams.set("v", v); }
    return fetch(u.href, { credentials: "same-origin", cache: "no-store", headers: { "Accept": "application/json" } }).then(reply);
  }

  function post(emoji, text) {                           // 两样都空 = 看到了
    var f = box.querySelector("form"), b = new URLSearchParams();
    f.querySelectorAll('input[type="hidden"]').forEach(function (x) { b.append(x.name, x.value); });
    b.set("emoji", emoji);
    b.set("text", text);
    return fetch(f.getAttribute("action"), { method: "POST", credentials: "same-origin", cache: "no-store", keepalive: true,
                                             headers: { "Accept": "application/json" }, body: b }).then(reply);
  }

  function take(d) {
    var got, list, old, tl, high, low;
    if (d.same) { return; }
    v = d.v;
    news = d.new === true;
    got = parse(d.html);
    if (!got.querySelector("a.ph-bg") || !got.querySelector("section.ph .ph-tl")) { return; }
    if (!box) {
      bg = document.adoptNode(got.querySelector("a.ph-bg"));
      box = document.adoptNode(got.querySelector("section.ph"));
    } else {                                             // 只换时间线：输入框不动，字和键盘都还在
      list = box.querySelector(".ph-l");
      old = list.querySelector(".ph-tl");
      tl = document.adoptNode(got.querySelector(".ph-tl"));
      waiting.forEach(function (w) { tl.appendChild(w.node); });
      low = list.scrollTop > -8;
      high = list.scrollHeight + list.scrollTop;
      list.replaceChild(tl, old);
      list.scrollTop = low ? 0 : high - list.scrollHeight;       // 往上翻着看旧的：看到哪儿还在哪儿
    }
    dot();
  }

  function later(ms) {
    clearTimeout(timer);
    timer = setTimeout(poll, ms);
  }

  function poll() {
    var at = turn, mark = up && app === "msg" && news && v !== tried;
    if (busy || dead || document.hidden || waiting.length) { return; }     // 各自完了会再叫
    busy = true;
    (mark ? post("", "") : get()).then(function (d) {
      busy = false;
      slow = 0;
      if (at === turn && !waiting.length) {              // 问的时候又发了东西：这份旧了，不用
        take(d);
        if (mark || odd) { tried = v; odd = false; }
      }
      if (wanted) { wanted = false; open("msg"); return; }
      later(up && app === "msg" && news && v !== tried ? 0 : up ? OPEN : SHUT);
    }, function (err) {
      busy = false;
      if (wanted) { location.href = addr("msg"); return; }
      if (err.status === 401 || err.status === 403 || err.status === 404) {
        dead = true;                                     // 会话过期、换了链接、看板重启过：不再问，图标变回普通链接
        if (up) { say("页面过期了，刷新一下再看。"); }
        return;
      }
      slow = Math.min(Math.max(slow * 2, up ? OPEN : SHUT), SLOWEST);
      later(slow);
    });
  }

  // ── 发：先画进时间线，服务端回来的那一份再顶掉它；没发成的撤下来，字放回框里 ──

  var waiting = [], last = null;

  function say(text) {
    var p = box.querySelector(".ph-no"), f = box.querySelector("form");
    if (p) { p.remove(); }
    if (text) {
      p = el("p", "ph-no", text);
      p.setAttribute("role", "alert");
      f.parentNode.insertBefore(p, f);
    }
  }

  function send(emoji) {
    var input = box.querySelector('input[name="text"]'), text = input.value.trim(), w;
    if (!emoji && !text) { return; }
    if (!text && last && last.text && last.emoji === emoji && Date.now() - last.at < AGAIN) { return; }       // 带着话连点：第二下框里已经空了
    if (waiting.some(function (x) { return x.emoji === emoji && x.text === text; })) { return; }
    w = last = { emoji: emoji, text: text, at: Date.now(), node: el("div", "ph-me") };
    if (emoji) { w.node.appendChild(el("span", "", emoji)); }
    if (text) { w.node.appendChild(el("p", "", text)); }
    box.querySelector(".ph-tl").appendChild(w.node);
    box.querySelector(".ph-l").scrollTop = 0;
    input.value = "";
    say("");
    waiting.push(w);
    if (waiting.length === 1) { flush(); }
  }

  function flush() {
    var w = waiting[0], soon = false;
    turn++;
    post(w.emoji, w.text).then(function (d) {
      waiting.shift();
      w.node.remove();
      soon = d.same;                                     // 发出去了，时间线没跟着回来：马上去取
      take(d);
    }, function (err) {
      var input = box.querySelector('input[name="text"]');
      waiting.shift();
      w.node.remove();
      last = null;
      if (w.text) { input.value = w.text + (input.value ? " " + input.value : ""); }
      say(err.why || (err.status === 403 ? "页面过期了，刷新一下再点。" : "没发出去，过一会儿再试。"));
    }).then(function () {
      if (waiting.length) { flush(); } else { later(soon ? 0 : up ? OPEN : SHUT); }
    });
  }

  // ── 这一页：换页签先换上跟着页面一起画好的那一块，再照老样子取一次那一页（红点、新数、会话都跟以前打开那一页一样）；
  //    盘中每分钟自刷也是取这一页。变了的那几块才换上；手机不在这几块里，开着、打着字都不碍事 ──

  var HERO = "main>.hero", BAR = "main>.tabs", PANEL = "main>.panel", BLOCKS = ["header", "body>nav", HERO, BAR, PANEL];
  var served = {}, plain = {};                           // 服务端上次给的每一块；每个页签的面板 {地址: 节点}
  var every = +me.getAttribute("data-refresh"), tick = null, missed = false, trip = 0;
  BLOCKS.forEach(function (s) { served[s] = $(s) && $(s).outerHTML; });
  keep(document, here);

  function keep(doc, url) {
    var t = doc.querySelector("#rest"), on = doc.querySelector(BAR + " a.on");
    if (t) { t.content.querySelectorAll("[data-tab]").forEach(function (x) { plain[x.getAttribute("data-tab")] = x.firstElementChild; }); }
    if (on && on.getAttribute("href") === url) { plain[url] = doc.querySelector(PANEL).cloneNode(true); }
  }

  function hold(y) {                                     // 新的那一块矮：垫高一点，页面不往上跳
    var p = $(PANEL), page = document.documentElement, lack;
    p.style.minHeight = "";
    lack = y + window.innerHeight - page.scrollHeight;
    if (lack > 0) { p.style.minHeight = p.offsetHeight + lack + "px"; }
    if (window.pageYOffset !== y) { window.scrollTo(0, y); }
  }

  function put(url) {                                    // 手里有这个页签的面板：马上换上
    var y = window.pageYOffset, nw = plain[url] && plain[url].cloneNode(true), icon = $("a.ph-i");
    function esc(s) { return s.replace(/&/g, "&amp;"); }
    if (!nw) { return false; }
    served[PANEL] = nw.outerHTML;
    $(PANEL).replaceWith(nw);
    document.querySelectorAll(BAR + " a.tab").forEach(function (a) {
      var on = a.getAttribute("href") === url, d = a.querySelector(".dot");
      a.className = on ? "tab on" : "tab";
      if (on && d) { d.remove(); }
    });
    served[BAR] = $(BAR).outerHTML;
    served[HERO] = served[HERO].replace(esc(icon.getAttribute("href")), esc(url + "&phone=1"));
    icon.setAttribute("href", url + "&phone=1");         // 总资产那张卡只改这一处（小手机的地址），别的不动
    hold(y);
    return true;
  }

  function go(url, push) {
    var quick;
    if (push) { history.pushState(null, "", url); }
    here = url;
    quick = put(url);
    if (!quick) { $(PANEL).setAttribute("aria-busy", "true"); }
    clearTimeout(tick);
    trip++;
    tick = setTimeout(function () { fetchPage(quick); }, quick ? 400 : 0);       // 一路点过去的，只取停下来的那一页
  }

  function swap(doc, force) {
    var y = window.pageYOffset;
    keep(doc, here);
    BLOCKS.forEach(function (s) {
      var old = $(s), nw = doc.querySelector(s), now = document.activeElement;
      if (!old || !nw || nw.outerHTML === served[s]) { return; }
      if (!force && (old.contains(now) && now.tagName === "INPUT" || old.querySelector("details[open]"))) { return; }    // 正在搜、正在改比例：下一分钟再换
      served[s] = nw.outerHTML;
      old.replaceWith(document.adoptNode(nw));
    });
    hold(y);
    fresh(doc);
    dot();
  }

  function fresh(doc) {                                  // 主屏和信息以外的应用换成这一页带来的那份（机刚记的、红点都在里面）；
    var t = fromTemplate(doc), nb = t && t.querySelector("section.ph"), h = home();      // 正看着的那一块不动
    if (!nb || !h || !nb.querySelector(".ph-home")) { return; }
    if (!(up && app === "home")) {
      h.replaceWith(document.adoptNode(nb.querySelector(".ph-home")));
      if (up) { home().hidden = true; } else { news = !!tile("msg").querySelector("i"); }    // 关着：这一页说的就是现在的
    }
    nb.querySelectorAll('.ph-app:not([data-app="msg"])').forEach(function (x) {
      var k = x.getAttribute("data-app"), old = pane(k);
      if (old && !(up && app === k)) {
        x.hidden = old.hidden;
        old.replaceWith(document.adoptNode(x));
      }
    });
  }

  function fetchPage(shown) {                            // shown：屏幕上已经是这一页了，取不到就算了；不是的就老老实实打开它
    var mine = ++trip;
    fetch(here, { credentials: "same-origin", cache: "no-store" }).then(function (res) {
      if (res.redirected || res.status === 403) { throw { gone: true }; }
      return res.ok ? res.text() : "";
    }).then(function (text) {
      var doc = parse(text), js = doc.querySelector("script[data-refresh]");
      if (mine !== trip) { return; }
      if (!js) { throw {}; }
      if (js.getAttribute("src") !== me.getAttribute("src") && !up) { throw { gone: true }; }  // 看板升过级了
      every = +js.getAttribute("data-refresh");
      swap(doc, !shown);
    }).catch(function (err) {
      if (mine !== trip || up) { return; }
      if (!shown) { location.replace(here); } else if (err.gone) { location.reload(); }               // 让服务端的那一页自己说
    }).then(function () {
      if (mine !== trip) { return; }
      $(PANEL).removeAttribute("aria-busy");
      beat();
    });
  }

  function renew() {
    if (document.hidden) { missed = true; return; }      // 没人看：切回来再刷
    missed = false;
    fetchPage(true);
  }

  function beat() {
    clearTimeout(tick);
    if (every) { tick = setTimeout(renew, every * 1000); }
  }

  // ── 接上页面 ──

  document.addEventListener("click", function (ev) {
    var t = ev.target && ev.target.closest ? ev.target : null, b, k;
    if (!t || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) { return; }
    if (t.closest("a.ph-i")) {
      k = news || !home() ? "msg" : "home";              // 有新纸条直接进信息（最常用的），没有停在主屏
      if (dead || wanted || !box || k === "msg" && !v && !busy) { return; }      // 手里还没有：走链接
      ev.preventDefault();
      if (k === "msg" && !v) { wanted = true; } else { open(k); }
    } else if (t.closest("a.ph-bg, a.ph-x, section.ph a.ca-x")) {
      ev.preventDefault();
      close();
    } else if (t.closest("section.ph a.ph-a")) {
      ev.preventDefault();
      to(t.closest("a.ph-a").getAttribute("data-app"));
    } else if (t.closest("section.ph a.ph-bk")) {
      ev.preventDefault();
      to("home");
    } else if (t.closest("section.ph a.ca-a")) {
      ev.preventDefault();
      cmonth(t.closest("a.ca-a").getAttribute("data-m"));
    } else if (t.closest("section.ph a.ca-d")) {
      ev.preventDefault();
      b = t.closest("a.ca-d");
      cpick(b.closest(".ca-mo"), b.classList.contains("on") ? "" : b.getAttribute("data-d"));
    } else {
      b = t.closest(".ph-e button");
      if (b) { ev.preventDefault(); send(b.value); return; }
      b = t.closest("main a[href]");                     // 页签、面板里的链接、总资产卡上的名字：都是这台机的哪一页
      if (b && b.origin === location.origin && b.pathname === location.pathname) {
        ev.preventDefault();
        go(b.getAttribute("href"), b.getAttribute("href") !== here);
      }
    }
  });
  document.addEventListener("submit", function (ev) {
    var f = ev.target;
    if (f.closest(".ph")) {
      ev.preventDefault();
      send("");
    } else if (f.matches("main form.search")) {          // 历史成交的搜索框；改钱包比例照旧整页提交
      ev.preventDefault();
      go(f.getAttribute("action") + "?" + new URLSearchParams(new FormData(f)), true);
    }
  });
  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape" && up && !ev.isComposing) { ev.preventDefault(); close(); }
  });
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) { return; }
    later(0);
    if (missed) { renew(); }
  });

  history.replaceState(history.state, "", addr(up ? app : ""));     // 写全了（/ 是默认那台机的持仓页，老地址 ?view=notes 也开着手机），后退时才比得出来
  later(0);
  beat();
}());
/* 头像上传：选了图把文件名写到按钮上（没脚本也能用，只是按钮上一直写「选一张图」） */
document.addEventListener("change", function (ev) {
  var t = ev.target;
  if (!t || t.type !== "file" || !t.closest || !t.closest(".avf-pick")) return;
  var s = t.parentNode.querySelector("span");
  if (s) s.textContent = t.files && t.files.length ? t.files[0].name : "选一张图";
});
