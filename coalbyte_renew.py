#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
CoalByte (coalbyte.com) 免费游戏服务器自动续期

================ 站点机制（实测确认）================
* 后端 Supabase(qkizsksiasriyrifkimk.supabase.co)，登录态在 localStorage：
  key = sb-qkizsksiasriyrifkimk-auth-token → {access_token, refresh_token, ...}
* 服务器列表：GET /api/pelican/servers?email=<email>&username=<email>（免鉴权）
  servers[].renewal = {expiresAt, remainingSeconds, status, canRenew, exempt, isAdmin, server_type}
* 续期接口：POST /api/pelican/renew
    headers: Content-Type: application/json
             Authorization: Bearer <supabase access_token>
    body:    {"serverId": <identifier>, "email": <email>,
              "serverType": "generic", "turnstileToken": <cf-turnstile token>}
    成功 → {"success": true, ...}；失败 → {"error": "...", "error_en": "..."}
* serverId 用 identifier（如 84fe891c），不是数字 id
* 每次续期 +5 天（generic；部分类型 2/3 天）
* 弹窗内 Turnstile sitekey = 0x4AAAAAAGUbJl92hTCCKCV2，appearance=always

================ 反广告拦截墙（关键坑）================
站点靠广告盈利，检测到广告没加载就弹 #cb-anti-adblock-root 全屏墙 + 锁滚动。
自动化环境里广告必然加载不出来，墙会反复插回来，面板点不动。

尝试过但**无效**的做法：
  * ctx.add_init_script / page.add_init_script / CDP Page.addScriptToEvaluateOnNewDocument
    —— 在 patchright 下实测均不执行（而且 patchright 的 evaluate 跑在隔离世界，
    看不到页面世界的 window 变量，别用 window.xxx 判断注入是否成功）。
有效做法（本脚本采用）：
  * ctx.route 拦截广告域请求，**fulfill 成 200 + 空脚本/1px GIF**
    → 广告不显示，但站点检测到"加载成功"，不会触发反拦截墙。
    比"abort 掉请求"好得多：abort 会让站点判定 AdBlock，照样弹墙。

================ 环境变量 ================
  COALBYTE_EMAIL       登录邮箱（必填）
  COALBYTE_PASSWORD    登录密码（必填）
  COALBYTE_THRESHOLD   剩余天数低于该值才续期，默认 1
                       （站点上限是「现在+5天」，提前续只补到上限，等于白续，
                        所以默认只剩余不足 1 天才动手）
  COALBYTE_SLUGS       只处理指定服务器（identifier 或 name），逗号分隔
  COALBYTE_TS_TIMEOUT  等 Turnstile token 的秒数，默认 120
  COALBYTE_PROFILE     浏览器 profile 目录，默认 .coal_profile
  COALBYTE_BROWSER     浏览器可执行文件路径（默认自动找 Edge/Chrome）
  IS_PROXY / PROXY_SERVER   代理（可选），例 true / http://127.0.0.1:1081
  HEADLESS             是否无头，默认 false
  TG_BOT_TOKEN / TG_CHAT_ID  Telegram 通知（可选）

================ 用法 ================
  python coalbyte_renew.py            # 按阈值自动续期
  python coalbyte_renew.py --list     # 只看状态
  python coalbyte_renew.py --force    # 忽略阈值直接续
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request

SITE = "https://coalbyte.com"
API = SITE + "/api"
SUPABASE_KEY = "sb-qkizsksiasriyrifkimk-auth-token"

# Windows(尤其是 CI 的 Windows runner) 控制台默认 cp1252，打印中文会 UnicodeEncodeError
for _s in (sys.stdout, sys.stderr):
    try:
        if (_s.encoding or "").lower().replace("-", "") != "utf8":
            _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

EMAIL = (os.environ.get("COALBYTE_EMAIL") or "").strip()
PASSWORD = os.environ.get("COALBYTE_PASSWORD") or ""
# 站点续期规则是「到期时间 = 现在 + 5 天」，不是「+5 天叠加」。
# 也就是说提前续期只补到"现在+5天"，剩余 4 天时续期等于只赚 1 天 → 白续。
# 所以阈值默认 1 天：剩余不足 24 小时才续，这样每次能实打实赚 4 天左右。
THRESHOLD_DAYS = float(os.environ.get("COALBYTE_THRESHOLD") or "1")
SLUGS = [s.strip() for s in (os.environ.get("COALBYTE_SLUGS") or "").split(",") if s.strip()]
TS_TIMEOUT = int(os.environ.get("COALBYTE_TS_TIMEOUT") or "120")
PROFILE_DIR = os.environ.get("COALBYTE_PROFILE") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), ".coal_profile")
IS_PROXY = (os.environ.get("IS_PROXY") or "false").lower() == "true"
PROXY_SERVER = (os.environ.get("PROXY_SERVER") or "http://127.0.0.1:1081").strip()
# 直通代理：配了就优先用它（住宅代理），不用 sing-box。
# 例: COALBYTE_PROXY=http://user:pass@1.2.3.4:8080
_DIRECT_PROXY = (os.environ.get("COALBYTE_PROXY") or "").strip()
if _DIRECT_PROXY:
    IS_PROXY = True
    PROXY_SERVER = _DIRECT_PROXY
HEADLESS = (os.environ.get("HEADLESS") or "false").lower() == "true"
TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN") or ""
TG_CHAT_ID = os.environ.get("TG_CHAT_ID") or ""

TS_SEL = 'input[name="cf-turnstile-response"]'

# 广告域名：命中就 fulfill 成空内容（不 abort，abort 会触发反拦截墙）
AD_RE = re.compile(
    r"googlesyndication|al5sm\.com|doubleclick|googleadservices|adservice\.google"
    r"|monetag|onclickalgo|libtl\.com|adsterra|popads|propellerads"
    r"|fuse-ad\.com|admaxtech|popcash|clickadu|adnium|hilltopads|juicyads|exoclick"
    r"|zedo|revcontent|mgid|taboola|outbrain", re.I)

# 1x1 透明 GIF
PIXEL_GIF = bytes.fromhex(
    "47494638396101000100800000ffffff00000021f90401000000002c00000000010001000002024401003b")

# 兜底：万一墙还是插进来了，把它挪走并解锁滚动（DOM 共享，evaluate 能操作）
KILL_WALL_JS = """() => {
    const w = document.getElementById('cb-anti-adblock-root');
    if (w && w.parentNode) w.parentNode.removeChild(w);
    try {
        if (document.body) document.body.style.setProperty('overflow', 'auto', 'important');
        document.documentElement.style.setProperty('overflow', 'auto', 'important');
    } catch (e) {}
    return true;
}"""


def log(msg):
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


# ==================== Telegram ====================
def notify(text):
    if not (TG_BOT_TOKEN and TG_CHAT_ID):
        return
    try:
        data = json.dumps({"chat_id": TG_CHAT_ID, "text": text}).encode()
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage",
            data=data, headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=15).read()
        log("Telegram 通知已发送")
    except Exception as e:
        log(f"Telegram 发送失败: {str(e)[:120]}")


def masked_email():
    if "@" not in EMAIL:
        return EMAIL[:2] + "****"
    name, domain = EMAIL.split("@", 1)
    return f"{name[:2]}****{name[-2:]}@{domain}" if len(name) > 4 else f"{name}@{domain}"


# ==================== 广告拦截（路由层伪造）====================
def install_ad_guard(ctx):
    stats = {"n": 0}

    def handler(route):
        url = route.request.url
        if not AD_RE.search(url):
            route.continue_()
            return
        stats["n"] += 1
        path = url.split("?")[0].lower()
        try:
            if path.endswith(".js"):
                route.fulfill(status=200, content_type="application/javascript",
                              body="/* coalbyte-noop */")
            elif path.endswith((".gif", ".png", ".jpg", ".jpeg", ".webp")):
                route.fulfill(status=200, content_type="image/gif", body=PIXEL_GIF)
            elif path.endswith(".css"):
                route.fulfill(status=200, content_type="text/css", body="/* noop */")
            else:
                route.fulfill(status=200, content_type="text/html",
                              body="<!DOCTYPE html><html><body></body></html>")
        except Exception:
            try:
                route.continue_()
            except Exception:
                pass

    ctx.route("**/*", handler)
    return stats


def kill_wall(page):
    try:
        page.evaluate(KILL_WALL_JS)
    except Exception:
        pass


# ==================== 浏览器 ====================
def detect_browser():
    cands = [
        os.environ.get("COALBYTE_BROWSER") or "",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        "/usr/bin/google-chrome", "/usr/bin/google-chrome-stable",
        "/usr/bin/chromium", "/usr/bin/chromium-browser",
        "/usr/bin/microsoft-edge", "/opt/google/chrome/chrome",
    ]
    for c in cands:
        if c and os.path.exists(c):
            return c
    # Linux CI 上 patchright 会把 chrome 装在 ms-playwright 缓存里，用 glob 兜底
    import glob
    patterns = [
        os.path.expanduser("~/.cache/ms-playwright/chrome-linux*/chrome"),
        os.path.expanduser("~/.cache/ms-playwright/chromium-*/chrome-linux/chrome"),
        "/root/.cache/ms-playwright/chrome-linux*/chrome",
        "/root/.cache/ms-playwright/chromium-*/chrome-linux/chrome",
        "/ms-playwright/chrome-linux*/chrome",
        "/ms-playwright/chromium-*/chrome-linux/chrome",
    ]
    for pat in patterns:
        for f in sorted(glob.glob(pat), reverse=True):
            if os.path.exists(f):
                return f
    return None


def launch(pw):
    """subprocess 起真实浏览器 + CDP 接管。

    ⭐ 为什么不用 launch_persistent_context:
      Playwright 默认会自己加 `--disable-features=...`，同名的 flag 后者生效，
      把我们要的 `--disable-features=TrackingPrevention,...` 顶掉了，
      结果 Edge 的跟踪防护仍在拦 challenges.cloudflare.com 的 storage,
      Turnstile 挑战永远出不来 token（实测）。
      自己起进程能把参数完整传进去，CDP 接管后登录态也能留在 profile 里。
    """
    exe = detect_browser()
    if not exe:
        raise RuntimeError("找不到 Edge/Chrome，可用 COALBYTE_BROWSER 指定路径")

    os.makedirs(PROFILE_DIR, exist_ok=True)

    # ⭐ CI 上 profile 是从 cache 恢复的, 里面残留的 SingletonLock 指向上一台机器,
    # Chrome 会直接拒绝启动(表现为调试端口永远不就绪)。启动前必须清掉。
    for name in ("SingletonLock", "SingletonSocket", "SingletonCookie",
                 "lockfile", "DevToolsActivePort"):
        p = os.path.join(PROFILE_DIR, name)
        try:
            if os.path.islink(p) or os.path.exists(p):
                os.remove(p)
        except Exception:
            pass

    port = int(os.environ.get("COALBYTE_DEBUG_PORT") or "9333")
    args = [
        exe,
        f"--remote-debugging-port={port}",
        f"--user-data-dir={PROFILE_DIR}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-sync",
        "--disable-background-networking",
        "--disable-dev-shm-usage",
        # 关键: 关掉跟踪防护, 否则 Turnstile 拿不到 storage, 永远不出 token
        "--disable-features=TrackingPrevention,msEdgeTrackingPrevention,msEdgeThirdPartyStoragePartitioning",
        "--window-size=1440,900",
    ]
    if HEADLESS:
        args.append("--headless=new")
    if IS_PROXY:
        args.append(f"--proxy-server={PROXY_SERVER}")
    if sys.platform != "win32" and hasattr(os, "geteuid") and os.geteuid() == 0:
        args.append("--no-sandbox")
    args.append("about:blank")

    log(f"启动浏览器: {os.path.basename(exe)} (CDP :{port})"
        f"{' | 代理 ' + PROXY_SERVER if IS_PROXY else ''}")
    # 把浏览器的 stderr 留下来，起不来时能直接看到原因
    errlog = os.path.join(os.path.dirname(os.path.abspath(__file__)), "coal_browser.log")
    ferr = open(errlog, "wb")
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=ferr)

    cdp = f"http://127.0.0.1:{port}"
    for _ in range(45):
        time.sleep(1)
        if proc.poll() is not None:
            log(f"浏览器进程提前退出（code={proc.returncode}）")
            break
        try:
            urllib.request.urlopen(cdp + "/json/version", timeout=2).read()
            break
        except Exception:
            continue
    else:
        try:
            proc.terminate()
        except Exception:
            pass
        raise RuntimeError("浏览器调试端口未就绪")

    if proc.poll() is not None:
        try:
            ferr.flush()
            tail = open(errlog, "rb").read()[-1200:].decode("utf-8", "ignore")
            log(f"浏览器错误输出:\n{tail}")
        except Exception:
            pass
        raise RuntimeError(f"浏览器启动失败（exit={proc.returncode}）")

    browser = pw.chromium.connect_over_cdp(cdp)
    ctx = browser.contexts[0] if browser.contexts else browser.new_context()
    ctx.set_default_timeout(60000)
    return proc, browser, ctx


# ==================== 页面内 API（evaluate 跑在隔离世界，但 DOM/localStorage 共享）====================
def api_get(page, path):
    return page.evaluate(
        """async ([url]) => {
            try {
                const r = await fetch(url, {headers: {'Accept': 'application/json'},
                                            credentials: 'include'});
                const t = await r.text();
                let j = null; try { j = JSON.parse(t); } catch (e) {}
                return {status: r.status, json: j, text: t.slice(0, 300)};
            } catch (e) { return {error: String(e)}; }
        }""", [API + path])


def supabase_token(page):
    try:
        raw = page.evaluate("(k) => localStorage.getItem(k)", SUPABASE_KEY)
        if not raw:
            return ""
        return (json.loads(raw) or {}).get("access_token") or ""
    except Exception:
        return ""


def goto(page, url, tries=3):
    """导航，容忍反拦截墙/重定向导致的 context destroyed。"""
    last = None
    for i in range(tries):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=90000)
            page.wait_for_timeout(1200)
            kill_wall(page)
            return True
        except Exception as e:
            last = e
            log(f"  导航重试 {i + 1}/{tries}: {str(e)[:100]}")
            page.wait_for_timeout(1500)
    log(f"  导航失败: {str(last)[:150]}")
    return False


def login(page):
    log("打开登录页…")
    if not goto(page, f"{SITE}/en/login"):
        return False
    page.wait_for_timeout(2500)
    if supabase_token(page):
        log("已是登录态，跳过登录")
        return True

    try:
        page.fill("#login-email", EMAIL)
        page.fill("#login-password", PASSWORD)
        page.wait_for_timeout(300)
        log("提交登录…")
        page.click('button[type="submit"]')
    except Exception as e:
        log(f"填写登录表单失败: {str(e)[:150]}")
        return False

    for i in range(30):
        page.wait_for_timeout(1000)
        if supabase_token(page):
            log(f"登录成功（{i + 1}s）")
            return True
    log("登录失败：没拿到 Supabase token")
    return False


def list_servers(page):
    q = (f"/pelican/servers?email={urllib.parse.quote(EMAIL)}"
         f"&username={urllib.parse.quote(EMAIL)}")
    r = api_get(page, q)
    d = r.get("json") or {}
    if not d.get("success"):
        log(f"拉取服务器列表失败: {json.dumps(r, ensure_ascii=False)[:220]}")
        return []
    return d.get("servers") or []


def fmt_remaining(sec):
    if sec is None:
        return "?"
    sec = max(0, int(sec))
    d, rem = divmod(sec, 86400)
    h, rem = divmod(rem, 3600)
    return f"{d}d {h}h {rem // 60}m" if d else f"{h}h {rem // 60}m"


# ==================== Turnstile ====================
def click_turnstile(page):
    """点 Turnstile 的复选框。

    坑: 控件在跨域 iframe 里, 而且 Turnstile 用 shadow DOM 包裹,
    外层 `querySelectorAll('iframe')` 穿不透 → 之前的鼠标点击全落空。
    必须用 locator/frame_locator(能穿透 open shadow root)点进 iframe 内部。
    """
    try:
        fl = page.frame_locator('iframe[src*="challenges.cloudflare.com"]').first
        for sel in ('input[type="checkbox"]', '#checkbox', 'label'):
            try:
                loc = fl.locator(sel).first
                if loc.count():
                    loc.click(timeout=6000, force=True)
                    log(f"  已点击 Turnstile 复选框（{sel}）")
                    return True
            except Exception:
                continue
    except Exception:
        pass

    # 兜底: 按 iframe 位置点左上角(复选框所在区域)
    try:
        fr = page.locator('iframe[src*="challenges.cloudflare.com"]').first
        box = fr.bounding_box()
        if box and box["width"] > 0:
            page.mouse.click(box["x"] + 28, box["y"] + box["height"] / 2)
            log("  已点击 Turnstile 复选框（坐标兜底）")
            return True
    except Exception:
        pass
    return False


def wait_turnstile(page, timeout=TS_TIMEOUT, tag="Turnstile"):
    """等弹窗里的 Turnstile token（读 DOM 隐藏域），必要时点一下复选框。"""
    deadline = time.time() + timeout
    clicked = 0
    last_log = -20
    while time.time() < deadline:
        kill_wall(page)
        try:
            tok = page.evaluate(
                """(sel) => {
                    const els = document.querySelectorAll(sel);
                    for (const el of els) { if (el.value) return el.value; }
                    return '';
                }""", TS_SEL)
        except Exception:
            tok = ""
        if tok:
            log(f"  {tag} token 已获取 (len={len(tok)})")
            return tok

        elapsed = int(timeout - (deadline - time.time()))
        if elapsed - last_log >= 20:
            log(f"  等待 {tag} token… ({elapsed}s)")
            last_log = elapsed

        # 6s 后还空着就点一次；之后每 20s 补一次（偶尔第一下没点中）
        if clicked == 0 and elapsed >= 6:
            clicked = 1
            click_turnstile(page)
        elif clicked and elapsed >= 20 * (clicked + 1):
            clicked += 1
            click_turnstile(page)
        page.wait_for_timeout(1000)
    log(f"  ✗ {timeout}s 内没拿到 {tag} token")
    # 留点现场信息：区分"iframe 根本没渲染"（网络/代理问题）和"渲染了但不出 token"（IP 信誉）
    n = -1
    try:
        n = page.locator('iframe[src*="challenges.cloudflare.com"]').count()
    except Exception as e:
        log(f"    统计 iframe 失败: {str(e)[:80]}")
    box = None
    try:
        box = page.locator(".turnstile-container").bounding_box()
    except Exception:
        pass
    log(f"    现场: turnstile iframe={n} 个, 容器={box}")
    if n == 0:
        log("    → iframe 没渲染：代理/网络把 challenges.cloudflare.com 断了")
    elif n > 0:
        log("    → iframe 有了但没出 token：挑战未通过（出口 IP 信誉 或 浏览器指纹被判为自动化）")
    return ""


def open_renew_modal(page, ident):
    """进服务器详情页 → 点开续期弹窗。"""
    if not goto(page, f"{SITE}/en/dashboard/server?id={ident}"):
        return False, "打开详情页失败"

    # 等续期按钮出现（墙会反复插回来，每轮清一次）
    for _ in range(25):
        page.wait_for_timeout(1500)
        kill_wall(page)
        try:
            ready = page.evaluate(
                """() => !!Array.from(document.querySelectorAll('button'))
                    .find(b => /Renew Server/i.test(b.innerText || ''))""")
        except Exception:
            ready = False
        if ready:
            break
    else:
        return False, "详情页没出现续期按钮"

    # 点开弹窗。CI 上 React hydration 可能比本地慢，按钮在 DOM 里但 onClick 还没挂上，
    # 会出现"点了没反应" —— 所以没等到 .turnstile-container 就再点一次。
    for attempt in range(1, 4):
        try:
            clicked = page.evaluate(
                """() => {
                    const b = Array.from(document.querySelectorAll('button'))
                        .find(x => /Renew Server/i.test(x.innerText || ''));
                    if (!b) return false;
                    b.click();
                    return true;
                }""")
        except Exception as e:
            return False, f"点击续期按钮异常: {str(e)[:100]}"
        if not clicked:
            return False, "点击续期按钮失败"

        # 等弹窗里的 Turnstile 容器出现
        for _ in range(10):
            page.wait_for_timeout(1000)
            kill_wall(page)
            try:
                has = page.evaluate("() => !!document.querySelector('.turnstile-container')")
            except Exception:
                has = False
            if has:
                log(f"  续期弹窗已打开（第 {attempt} 次点击）")
                return True, ""
        log(f"  点了续期但弹窗没出现（第 {attempt} 次），重试…")
        # 顺手关掉可能挡住按钮的"开发中"提示
        try:
            page.evaluate(
                """() => {
                    const b = Array.from(document.querySelectorAll('button'))
                        .find(x => /GOT IT|CONTINUE/i.test(x.innerText || ''));
                    if (b) b.click();
                }""")
        except Exception:
            pass
        page.wait_for_timeout(2500)

    return False, "点了 3 次续期按钮，弹窗都没出现"


# ==================== 续期 ====================
def renew_one(page, srv, force=False):
    ident = srv.get("identifier") or str(srv.get("id"))
    name = srv.get("name") or ident
    ren = srv.get("renewal") or {}
    before = ren.get("expiresAt") or ren.get("expires_at")
    remain = ren.get("remainingSeconds", ren.get("remaining_seconds"))
    stype = ren.get("server_type") or srv.get("server_type") or "generic"

    log(f"--- {name} ({ident}) 剩余 {fmt_remaining(remain)} | 到期 {before} | 状态 {ren.get('status')}")

    if ren.get("exempt") or ren.get("isAdmin"):
        log("  免续期账号，跳过")
        return False, "免续期", before, before
    if not force and remain is not None and remain > THRESHOLD_DAYS * 86400:
        log(f"  剩余 {fmt_remaining(remain)} > 阈值 {THRESHOLD_DAYS} 天，本轮不续")
        return False, "未到续期阈值", before, before
    if ren.get("canRenew") is False:
        log("  当前不可续期（canRenew=false），跳过")
        return False, "不可续期", before, before

    ok, err = open_renew_modal(page, ident)
    if not ok:
        log(f"  ✗ {err}")
        return False, err, before, before

    token = wait_turnstile(page)
    if not token:
        try:
            page.screenshot(path="coal_turnstile_fail.png", timeout=15000, animations="disabled")
        except Exception:
            pass
        return False, "Turnstile 未通过", before, before

    res = page.evaluate(
        """async ([url, payload, token]) => {
            try {
                const r = await fetch(url, {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json',
                              'Authorization': 'Bearer ' + token},
                    body: JSON.stringify(payload)
                });
                const t = await r.text();
                let j = null; try { j = JSON.parse(t); } catch (e) {}
                return {status: r.status, json: j, text: t.slice(0, 400)};
            } catch (e) { return {error: String(e)}; }
        }""",
        [f"{API}/pelican/renew",
         {"serverId": ident, "email": EMAIL, "serverType": stype,
          "turnstileToken": token},
         supabase_token(page)])

    data = res.get("json") or {}
    if res.get("status") == 200 and data.get("success"):
        page.wait_for_timeout(2500)
        after = before
        for s in list_servers(page):
            if (s.get("identifier") or str(s.get("id"))) == ident:
                r2 = s.get("renewal") or {}
                after = r2.get("expiresAt") or r2.get("expires_at") or before
                break
        log(f"  ✓ 续期成功  {before} -> {after}")
        return True, data.get("message") or "续期成功", before, after

    reason = (data.get("error_en") or data.get("error")
              or res.get("text") or res.get("error") or "未知错误")
    log(f"  ✗ 续期失败: {str(reason)[:200]}")
    return False, str(reason)[:200], before, before


# ==================== 主流程 ====================
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true", help="只列服务器状态")
    ap.add_argument("--force", action="store_true", help="忽略阈值直接续期")
    args = ap.parse_args()
    # 也支持环境变量（CI 里用 workflow_dispatch 的输入开关）
    if (os.environ.get("COALBYTE_FORCE") or "").lower() in ("1", "true", "yes"):
        args.force = True

    if not (EMAIL and PASSWORD):
        log("缺少 COALBYTE_EMAIL / COALBYTE_PASSWORD")
        return 1

    from patchright.sync_api import sync_playwright

    ctx = pw = proc = None
    exit_code = 0
    summary = []
    try:
        pw = sync_playwright().start()
        proc, _browser, ctx = launch(pw)
        install_ad_guard(ctx)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.set_default_timeout(60000)

        if not login(page):
            notify(f"❌ CoalByte 续期\n登录失败\n👤 {masked_email()}")
            return 1

        servers = list_servers(page)
        log(f"账号下共 {len(servers)} 台服务器")

        if args.list:
            for s in servers:
                ren = s.get("renewal") or {}
                log(f"  {s.get('name'):<20} {s.get('identifier')}  "
                    f"剩余 {fmt_remaining(ren.get('remainingSeconds'))}  "
                    f"{ren.get('status')}  canRenew={ren.get('canRenew')}  "
                    f"到期 {ren.get('expiresAt')}")
            return 0

        targets = servers
        if SLUGS:
            targets = [s for s in servers
                       if s.get("identifier") in SLUGS or s.get("name") in SLUGS]
            if not targets:
                log(f"没匹配到服务器: {SLUGS}")
                return 1

        if not targets:
            log("账号下没有服务器")
            return 0

        for srv in targets:
            try:
                ok, msg, before, after = renew_one(page, srv, force=args.force)
            except Exception as e:
                ok, msg, before, after = False, f"异常: {str(e)[:150]}", None, None
                log(f"  ✗ 异常: {str(e)[:200]}")
            summary.append((srv.get("name"), ok, msg, before, after))
            if not ok and msg not in ("未到续期阈值", "免续期", "不可续期"):
                exit_code = 1

        lines = ["🪨 CoalByte 续期结果", ""]
        for name, ok, msg, before, after in summary:
            if ok:
                lines.append(f"✅ {name}: {before} → {after}")
            else:
                lines.append(f"{'⏳' if msg == '未到续期阈值' else '❌'} {name}: {msg}")
        lines += ["", f"👤 {masked_email()}",
                  f"⏱️ {time.strftime('%Y-%m-%d %H:%M:%S')}"]
        text = "\n".join(lines)
        log("\n" + text)
        notify(text)

    except Exception as e:
        log(f"运行异常: {e}")
        notify(f"❌ CoalByte 续期异常\n{str(e)[:300]}")
        exit_code = 1
    finally:
        try:
            if ctx:
                ctx.close()
        except Exception:
            pass
        try:
            if pw:
                pw.stop()
        except Exception:
            pass
        try:
            if proc:
                proc.terminate()
        except Exception:
            pass

    log("任务结束")
    return exit_code


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    sys.stderr.flush()
    # 直接退出：patchright 关闭时 asyncio 会刷一堆 socket.send 噪音，没意义
    os._exit(code)
