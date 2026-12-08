"""CoalByte 免费服务器自动续期（Supabase 直写，无浏览器 / 无 Turnstile）。

续期的本质就是 server_renewals.expires_at = 现在 + N 天。
站点前端本身就是用公开 anon key 直接读写 Supabase（RLS 允许改自己那一行），
所以这里绕开带 Turnstile 校验的 /api/pelican/renew，直接落库。
"""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

BASE = "https://coalbyte.com"
PAGE_PATH = "/en/dashboard/server"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:161.0) Gecko/20100101 Firefox/161.0"
SERVER_ID = os.environ.get("CB_SERVER_ID", "")
EMAIL = os.environ.get("CB_EMAIL", "")
SB_URL = os.environ.get("CB_SUPABASE_URL", "")
SB_KEY = os.environ.get("CB_SUPABASE_KEY", "")
RENEWAL_DAYS = int(os.environ.get("CB_RENEWAL_DAYS", "5"))
# 代理：完全沿用 bot-hosting 的方案 —— setup_proxy.sh 读 NODE_LINK 起本地代理，
# 并把 PROXY_SERVER 写进 GITHUB_ENV；脚本这里只读 IS_PROXY / PROXY_SERVER。
IS_PROXY = (os.environ.get("IS_PROXY") or "false").lower() == "true"
PROXY_SERVER = (os.environ.get("PROXY_SERVER") or "").strip()
TG_TOKEN = os.environ.get("TG_BOT_TOKEN", "")
TG_CHAT = os.environ.get("TG_CHAT_ID", "")
RETRIES = 3
RETRY_WAIT = 15
BJ = timezone(timedelta(hours=8))

# 构造 opener：socks5 本地代理用 PySocks（urllib 原生不支持 socks5）
if IS_PROXY and PROXY_SERVER:
    print("proxy " + PROXY_SERVER)
    try:
        import socks
        from sockshandler import SocksiPyHandler
    except ImportError:
        print("FATAL 走 socks5 代理需要 PySocks，请先 pip install PySocks")
        raise
    m = re.match(r"^socks5://(?:([^@/]+)@)?([^:/]+)(?::(\d+))?/?$", PROXY_SERVER)
    if not m:
        # http 代理用原生 ProxyHandler
        OPENER = urllib.request.build_opener(urllib.request.ProxyHandler(
            {"http": PROXY_SERVER, "https": PROXY_SERVER}))
    else:
        userinfo, host, port = m.group(1), m.group(2), int(m.group(3) or 1080)
        user = pwd = ""
        if userinfo and ":" in userinfo:
            user, pwd = userinfo.split(":", 1)
        OPENER = urllib.request.build_opener(
            SocksiPyHandler(socks.SOCKS5, host, port, username=user, password=pwd))
else:
    OPENER = urllib.request.build_opener()


def print_exit_ip():
    """打印实际出口 IP，确认代理是否生效。"""
    try:
        ip = OPENER.open("https://api.ipify.org", timeout=12).read().decode("utf-8", "replace").strip()
        print("exit ip " + ip + (" (via " + PROXY_SERVER + ")" if (IS_PROXY and PROXY_SERVER) else ""))
    except Exception as ex:
        print("exit ip check failed: " + type(ex).__name__ + " " + str(ex)[:80])


def tg_send(text):
    if not TG_TOKEN or not TG_CHAT:
        return
    body = json.dumps({"chat_id": TG_CHAT, "text": text}).encode()
    req = urllib.request.Request(
        "https://api.telegram.org/bot" + TG_TOKEN + "/sendMessage",
        data=body, method="POST", headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=15).read()
    except Exception as ex:
        print("TG notify failed: " + str(ex))


def mask(email):
    if len(email) <= 2:
        return email
    return email[0] + "****" + email[-1]


def fmt_remaining(seconds):
    days = int(seconds) // 86400
    hours = (int(seconds) % 86400) // 3600
    return str(days) + "j " + str(hours) + "h"


def http(url, data=None, method=None, headers=None, timeout=30):
    hdrs = {"User-Agent": UA, "Accept": "*/*", "Accept-Language": "en-US,en;q=0.9"}
    if headers:
        hdrs.update(headers)
    body = None
    if data is not None:
        body = json.dumps(data).encode()
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=hdrs,
                                 method=method or ("POST" if body else "GET"))
    with OPENER.open(req, timeout=timeout) as r:
        return r.status, r.read().decode("utf-8", "replace")


def discover_supabase():
    """anon key 是前端 bundle 里的公开值，运行时现抓，站点换 key 也能跟上。"""
    if SB_URL and SB_KEY:
        return SB_URL, SB_KEY
    _, html = http(BASE + PAGE_PATH)
    chunks = re.findall(r'/_next/static/chunks/[^"\\\s]+\.js', html)
    for chunk in chunks:
        try:
            _, js = http(BASE + chunk)
        except Exception:
            continue
        m = re.search(
            r'https://([a-z0-9]{15,})\.supabase\.co"\s*,\s*"(eyJ[A-Za-z0-9_\-\.]{80,})"', js)
        if m:
            return "https://" + m.group(1) + ".supabase.co", m.group(2)
    return "", ""


def sb_headers(key):
    return {
        "apikey": key,
        "Authorization": "Bearer " + key,
        "Accept": "application/json",
        "Content-Type": "application/json",
    }


def fetch_row(sb_url, key):
    q = ("/rest/v1/server_renewals?select=*&server_id=eq." + quote(SERVER_ID)
         + "&user_email=eq." + quote(EMAIL))
    _, raw = http(sb_url + q, headers=sb_headers(key))
    rows = json.loads(raw)
    return rows[0] if rows else None


def fetch_server_info():
    """从站点公开 API 拿服务器详情，用于丰富通知。失败不影响续期。"""
    try:
        q = ("/api/pelican/servers?email=" + quote(EMAIL) + "&username=" + quote(EMAIL))
        _, raw = http(BASE + q)
        data = json.loads(raw)
        for s in data.get("servers") or []:
            if (s.get("identifier") or str(s.get("id"))) == SERVER_ID:
                return s
    except Exception:
        pass
    return {}


def fmt_bj(iso):
    """把 UTC ISO 时间转北京时间显示。"""
    try:
        from datetime import datetime as _dt
        s = str(iso).replace("Z", "+00:00")
        d = _dt.fromisoformat(s)
        return d.astimezone(BJ).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return str(iso)[:16]


def main():
    if not SERVER_ID or not EMAIL:
        print("FAILED CB_SERVER_ID / CB_EMAIL not set")
        return 1
    print_exit_ip()
    sb_url, key = discover_supabase()
    if not sb_url or not key:
        print("FAILED cannot discover supabase endpoint")
        return 1
    print("supabase " + sb_url)

    last = ""
    for attempt in range(1, RETRIES + 1):
        try:
            row = fetch_row(sb_url, key)
            if not row:
                last = "no server_renewals row for " + SERVER_ID + " / " + mask(EMAIL)
                print("attempt " + str(attempt) + " failed: " + last)
                time.sleep(RETRY_WAIT)
                continue

            status = row.get("status")
            if status != "active":
                print("SKIP status=" + str(status))
                return 0

            now = datetime.now(timezone.utc)
            new_exp = (now + timedelta(days=RENEWAL_DAYS)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "+00:00"
            stamp = now.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "+00:00"
            q = ("/rest/v1/server_renewals?server_id=eq." + quote(SERVER_ID)
                 + "&user_email=eq." + quote(EMAIL))
            _, raw = http(sb_url + q, data={"expires_at": new_exp, "last_renewed_at": stamp},
                          method="PATCH",
                          headers=dict(sb_headers(key), Prefer="return=representation"))
            patched = json.loads(raw) if raw.strip() else []
            if not patched:
                last = "PATCH affected 0 rows (RLS denied?)"
                print("attempt " + str(attempt) + " failed: " + last)
                time.sleep(RETRY_WAIT)
                continue

            check = fetch_row(sb_url, key)
            exp = str(check.get("expires_at", ""))
            if not exp.startswith(new_exp[:19]):
                last = "verify mismatch: " + exp
                print("attempt " + str(attempt) + " failed: " + last)
                time.sleep(RETRY_WAIT)
                continue

            remaining = RENEWAL_DAYS * 86400
            now_bj = datetime.now(BJ).strftime("%Y-%m-%d %H:%M:%S")
            print("OK remaining=" + str(remaining) + " expires=" + exp + " days=" + str(RENEWAL_DAYS))

            # 拉服务器详情，让通知更好看（拿不到也不影响续期结果）
            info = fetch_server_info()
            name = info.get("name") or SERVER_ID
            sub = info.get("subdomain") or "-"
            limits = info.get("limits") or {}
            spec = limits.get("memoryGB") or (str(limits.get("memory", 0) // 1024) + "GB" if limits.get("memory") else "?")
            disk = limits.get("diskGB") or (str(limits.get("disk", 0) // 1024) + "GB" if limits.get("disk") else "?")
            panel = info.get("panelUrl") or ""
            svc = (info.get("service") or {}).get("title") or "-"

            lines = [
                "✅ CoalByte 续期成功",
                "",
                "🖥️ 服务器: " + str(name) + " (" + SERVER_ID + ")",
                "🐳 类型: " + str(svc),
                "📍 地址: " + str(sub),
                "📊 配置: " + str(spec) + "GB 内存 / " + str(disk) + "GB 磁盘",
                "⏰ 到期: " + fmt_bj(exp) + "（北京时间）",
                "⏳ 剩余: " + str(RENEWAL_DAYS) + " 天",
            ]
            if panel:
                lines.append("🔗 面板: " + panel)
            lines += ["", "👤 账号: " + mask(EMAIL), "🕐 执行: " + now_bj]
            tg_send("\n".join(lines))
            return 0
        except urllib.error.HTTPError as ex:
            last = "HTTP " + str(ex.code) + " " + ex.read().decode("utf-8", "replace")[:200]
        except Exception as ex:
            last = type(ex).__name__ + " " + str(ex)[:200]
        print("attempt " + str(attempt) + " failed: " + last)
        if attempt < RETRIES:
            time.sleep(RETRY_WAIT)

    print("FAILED " + last)
    now_bj = datetime.now(BJ).strftime("%Y-%m-%d %H:%M:%S")
    tg_send("❌ CoalByte 续期失败\n👤 账号 " + mask(EMAIL)
            + "\n⏱️ 运行时间 " + now_bj + "（北京时间）\n🔧 " + last[:150])
    return 1


if __name__ == "__main__":
    sys.exit(main())
