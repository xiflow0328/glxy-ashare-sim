// 看板的脚本：小手机开、关、发都不重新加载；日历开、关、翻月、点日子也不重新加载；机的新纸条、新海报自己冒出来；换页签、面板里的链接、盘中每分钟自刷只换变了的
// 那几块。
// 没有它（没加载、被禁、出错）页面照旧：图标、×、遮罩是链接，表情和发是表单，自刷是 <noscript> 里那一行 meta。
// 手机里的东西由服务端画好（phone.json 给的那一段，跟整页里是同一个函数、同一套转义），这里用 DOMParser 拆开，只取手机
// 那两个节点；换页签和自刷取的是整页，也只取那几块。DOMParser 拆出来的脚本不会执行，页面的 CSP 也不许内联的脚本和事件属性。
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
  function bare(h) { return h.replace(/[?&](phone=1|cal=[^&]*(&day=[^&]*)?)$/, ""); }

  var here = bare($("a.ph-i").getAttribute("href"));     // 现在这一页的地址，不带 phone=1、cal=…
  function addr(open) { return here + (open ? "&phone=1" : cup ? "&cal=1" : ""); }
  function asked() { return /[?&]phone=1(&|$)/.test(location.search); }
  function calAsked() { return /[?&]cal=/.test(location.search); }

  // ── 手机：bg 遮罩、box 手机，关着的时候摘下来留着（没发出去的字还在框里）──

  var bg = $("a.ph-bg"), box = $("section.ph"), up = !!box, off = null;
  var cbg = $("a.ca-bg"), cbox = $("section.ca"), cup = !!cbox, cagain = false;      // 日历：遮罩、盒子、开着没有
  var going = false, again = false;                      // 正在退回上一条历史；退的时候又点了图标
  var view = $('meta[name="viewport"]');

  function cover(on) {                                   // 铺到屏幕边，安全区才报得出来：只在手机开着时
    var s = view.getAttribute("content").replace(/, viewport-fit=cover$/, "");
    view.setAttribute("content", on ? s + ", viewport-fit=cover" : s);
  }

  function show() {
    up = true;
    tried = "";
    clearTimeout(off);
    bg.className = "ph-bg ph-go";
    box.className = "ph ph-go";
    cover(true);
    document.body.appendChild(bg);
    document.body.appendChild(box);
    box.querySelector(".ph-l").scrollTop = 0;            // 时间线是倒着排的，0 就是最底
    dot();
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

  function open() {
    if (going) { again = true; return; }
    history.pushState({ ph: DOC }, "", addr(true));
    show();
  }

  function close() {
    if (!up) { return; }
    hide();
    if (history.state && history.state.ph === DOC) {     // 是这次点开压进去的那一条：退回去，不越堆越长
      going = true;
      history.back();
    } else {
      history.replaceState(null, "", addr(false));
    }
  }

  window.addEventListener("popstate", function () {
    var url = bare(location.pathname + location.search);
    going = false;
    if (url !== here) { go(url, false); }
    if (asked() && !up) {
      if (box) { show(); } else { location.reload(); }
    } else if (!asked() && up) {
      hide();
    }
    if (calAsked() && !cup) {
      if (cbox) { cshow(); } else { location.reload(); }
    } else if (!calAsked() && cup) {
      chide();
    }
    if (again) { again = false; open(); }
    if (cagain) { cagain = false; copen(); }
  });

  // ── 日历：关着的时候跟着页面画好、放在 <template id="cal"> 里（每次换上新的那一页也换一份）；盒子和过场跟小手机一样。
  //    能翻的几个月都在里面，翻月、点日子只是露哪个、收哪几行；打开时在后台取一次带 cal=1 的这一页，服务端就记成看过 ──

  function calFrom(doc) {
    var t = doc.querySelector("template#cal"), b, x;
    if (!t) { return; }
    b = t.content.querySelector("a.ca-bg");
    x = t.content.querySelector("section.ca");
    if (b && x) { cbg = document.adoptNode(b); cbox = document.adoptNode(x); }
  }
  if (!cbox) { calFrom(document); }

  function cdot() {                                       // 打开了：小点灭，告诉服务端看过了
    var a = $("a.ca-i"), i = a && a.querySelector("i");
    if (!i) { return; }
    i.remove();
    a.setAttribute("aria-label", "日历");
    fetch(here + "&cal=1", { credentials: "same-origin", cache: "no-store" }).catch(function () {});
  }

  function cshow() {
    cup = true;
    cbg.className = "ca-bg ph-go";
    cbox.className = "ca ph-go";
    cover(true);
    document.body.appendChild(cbg);
    document.body.appendChild(cbox);
    cdot();
  }

  function chide() {
    var still = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches, b = cbg, x = cbox;
    cup = false;
    if (x.contains(document.activeElement)) { document.activeElement.blur(); }
    b.className = "ca-bg ph-by";
    x.className = "ca ph-by";
    setTimeout(function () { b.remove(); x.remove(); if (!up && !cup) { cover(false); } }, still ? 0 : DOWN);
  }

  function copen() {
    var now = cbox.querySelector(".ca-d.now");
    if (going) { cagain = true; return; }
    if (up || cup) { return; }
    if (now) { cmonth(now.closest(".ca-mo").getAttribute("data-m")); }      // 再打开回到这个月
    history.pushState({ ca: DOC }, "", here + "&cal=1");
    cshow();
  }

  function cclose() {
    if (!cup) { return; }
    chide();
    if (history.state && history.state.ca === DOC) {
      going = true;
      history.back();
    } else {
      history.replaceState(null, "", addr(false));
    }
  }

  function cpick(mo, d) {                                // 这个月里只列 d 那天的；d 是空的就整个月
    mo.querySelectorAll(".ca-d.on").forEach(function (x) { x.classList.remove("on"); });
    mo.querySelectorAll(".ca-r").forEach(function (r) { r.hidden = !!d && r.getAttribute("data-d") !== d; });
    if (d) { mo.querySelector('.ca-d[data-d="' + d + '"]').classList.add("on"); }
  }

  function cmonth(m) {
    cbox.querySelectorAll(".ca-mo").forEach(function (x) {
      x.hidden = x.getAttribute("data-m") !== m;
      cpick(x, "");
    });
  }

  // ── 取：phone.json 只读；手机开着、有没看过的，改成发一个空的 POST，回来的这些就算看过 ──

  var v = "", news = !!$("a.ph-i i"), tried = "";        // 手里这份的指纹；有没有没看过的；哪一份已经说过「看到了」
  var timer = null, busy = false, dead = false, slow = 0, turn = 0, wanted = false;
  var odd = up && news;                                  // 开着手机进来、小点却还亮着：是别的网站带过来的，服务端没算看过，这里也不替他算

  function dot() {
    var a = $("a.ph-i"), i = a.querySelector("i"), on = news && !up;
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
    var at = turn, mark = up && news && v !== tried;
    if (busy || dead || document.hidden || waiting.length) { return; }     // 各自完了会再叫
    busy = true;
    (mark ? post("", "") : get()).then(function (d) {
      busy = false;
      slow = 0;
      if (at === turn && !waiting.length) {              // 问的时候又发了东西：这份旧了，不用
        take(d);
        if (mark || odd) { tried = v; odd = false; }
      }
      if (wanted) { wanted = false; open(); return; }
      later(up && news && v !== tried ? 0 : up ? OPEN : SHUT);
    }, function (err) {
      busy = false;
      if (wanted) { location.href = addr(true); return; }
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
    var p = box.querySelector(".ph-no");
    if (p) { p.remove(); }
    if (text) {
      p = el("p", "ph-no", text);
      p.setAttribute("role", "alert");
      box.insertBefore(p, box.querySelector("form"));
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
    var y = window.pageYOffset, nw = plain[url] && plain[url].cloneNode(true), icon = $("a.ph-i"), ci = $("a.ca-i");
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
    icon.setAttribute("href", url + "&phone=1");         // 总资产那张卡只改这两处（小手机、日历的地址），别的不动
    if (ci) {
      served[HERO] = served[HERO].replace(esc(ci.getAttribute("href")), esc(url + "&cal=1"));
      ci.setAttribute("href", url + "&cal=1");
    }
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
    news = !!$("a.ph-i i");
    dot();
    if (!cup) { calFrom(doc); }                         // 日历换成这一页带来的那份（机刚记的也在里面）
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
      if (js.getAttribute("src") !== me.getAttribute("src") && !up && !cup) { throw { gone: true }; }  // 看板升过级了
      every = +js.getAttribute("data-refresh");
      swap(doc, !shown);
    }).catch(function (err) {
      if (mine !== trip || up || cup) { return; }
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
    var t = ev.target && ev.target.closest ? ev.target : null, b;
    if (!t || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) { return; }
    if (t.closest("a.ca-i")) {
      if (!cbox) { return; }                             // 手里没有日历：走链接
      ev.preventDefault();
      copen();
    } else if (t.closest("a.ca-bg, a.ca-x")) {
      ev.preventDefault();
      cclose();
    } else if (t.closest("section.ca a.ca-a")) {
      ev.preventDefault();
      cmonth(t.closest("a.ca-a").getAttribute("data-m"));
    } else if (t.closest("section.ca a.ca-d")) {
      ev.preventDefault();
      b = t.closest("a.ca-d");
      cpick(b.closest(".ca-mo"), b.classList.contains("on") ? "" : b.getAttribute("data-d"));
    } else if (t.closest("a.ph-i")) {
      if (dead || wanted || !box && !busy) { return; }   // 手里还没有手机：走链接
      ev.preventDefault();
      if (box) { open(); } else { wanted = true; }
    } else if (t.closest("a.ph-bg, a.ph-x")) {
      ev.preventDefault();
      close();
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
    if (ev.key === "Escape" && cup && !ev.isComposing) { ev.preventDefault(); cclose(); }
  });
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) { return; }
    later(0);
    if (missed) { renew(); }
  });

  history.replaceState(history.state, "", addr(up));     // 写全了（/ 是默认那台机的持仓页，老地址 ?view=notes 也开着手机），后退时才比得出来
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
