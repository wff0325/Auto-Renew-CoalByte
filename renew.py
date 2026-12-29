"""CoalByte 自动续期 + 自动签到/任务（邮箱密码登录，官方 API + SeleniumBase UC 过 Turnstile）。

流程：
  1. Supabase 邮箱密码登录拿 access_token（也支持 CB_REFRESH_TOKEN）。
  2. 自动任务：
       - 每日签到（/api/quests/claim action=checkin）
       - 触发 daily_console_pulse：重启服务器（/api/pelican/power signal=restart）
       - 触发 daily_file_work：写一个探针文件（/api/pelican/files action=write）
       - 领取所有可领的任务奖励与 CoalByte Pass 等级奖励
  3. 续期：到期剩余时间 <= 阈值（默认 36 小时）且余额 >= 25 时：
       - SeleniumBase UC（katabump-Renewal 同款逻辑）打开 coalbyte.com，渲染 Turnstile 拿 token；
         SeleniumBase 失败时回退 Patchright（原逻辑）
       - POST /api/pelican/renew 完成续期（+5 天，扣 25 Credits）
  4. Telegram 通知（可选）。

环境变量：
  CB_SERVER_ID / CB_EMAIL / CB_PASSWORD（必填；或用 CB_REFRESH_TOKEN）
  CB_RENEW_THRESHOLD_HOURS  剩余低于多少小时才续期（默认 36）
  CB_SKIP_QUESTS            true 时跳过任务（默认 false）
  CB_SKIP_RENEW             true 时跳过续期（默认 false）
  CB_BROWSER                false 时不用浏览器过 Turnstile（默认 true）
  CB_HEADLESS               true 时无头运行（默认 false，过盾建议保持 false）
  CB_BROWSER_CHANNEL        chrome / msedge，用系统浏览器过 Turnstile（默认自动探测）
  CB_SHIELD_ENGINE          过盾引擎：auto（默认，SeleniumBase UC 优先，失败回退 Patchright）
                            / seleniumbase / patchright
  CB_TURNSTILE_TIMEOUT      等待 Turnstile token 的秒数（默认 120）
  CB_TURNSTILE_SITEKEY      覆盖站点 sitekey（默认运行时从站点 bundle 抓）
  CB_SUPABASE_URL / CB_SUPABASE_KEY  覆盖自动发现的 Supabase 配置
  NODE_LINK / VLESS_LINK    代理分享链接（vless/vmess/trojan/hysteria2/tuic/socks5/http）。
                            设了就自动下载 sing-box、生成配置并起 127.0.0.1:1080
  IS_PROXY / PROXY_SERVER   已经起好的本地代理
  CB_PROXY                  直接指定代理，如 socks5://127.0.0.1:1080
  CB_NO_PROXY_SETUP         true 时不自动下载/启动 sing-box
  TG_BOT_TOKEN / TG_CHAT_ID Telegram 通知
"""

import base64
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, quote, unquote, urlparse

BASE = "https://coalbyte.com"
PAGE_PATH = "/en/dashboard/server"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:161.0) Gecko/20100101 Firefox/161.0"

SERVER_ID = (os.environ.get("CB_SERVER_ID") or "").strip()
EMAIL = (os.environ.get("CB_EMAIL") or "").strip()
PASSWORD = os.environ.get("CB_PASSWORD") or ""
REFRESH_TOKEN = os.environ.get("CB_REFRESH_TOKEN") or ""

SB_URL = (os.environ.get("CB_SUPABASE_URL") or "").strip().rstrip("/")
SB_KEY = (os.environ.get("CB_SUPABASE_KEY") or "").strip()

# 当前站点的默认值（discover 失败时兜底）
DEFAULT_SB_URL = "https://qkizsksiasriyrifkimk.supabase.co"
DEFAULT_SB_KEY = (
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
    "eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6InFraXpza3NpYXNyaXlyaWZraW1rIiwicm9sZSI6ImFub24iLCJpYXQiOjE3ODc1MDM3NjEsImV4cCI6MjEwMzA3OTc2MX0."
    "hJSzbl1YtMiaSQr0lKc5pS-ey6eomF9nirpPfZF9qLc"
)
DEFAULT_TURNSTILE_SITEKEY = "0x4AAAAAAGUbJl92hTccKCV2"

THRESHOLD_HOURS = float(os.environ.get("CB_RENEW_THRESHOLD_HOURS", "36"))
SKIP_QUESTS = (os.environ.get("CB_SKIP_QUESTS") or "false").lower() == "true"
SKIP_RENEW = (os.environ.get("CB_SKIP_RENEW") or "false").lower() == "true"
USE_BROWSER = (os.environ.get("CB_BROWSER") or "true").lower() != "false"
HEADLESS = (os.environ.get("CB_HEADLESS") or "false").lower() == "true"
# auto：SeleniumBase UC 优先，失败回退 Patchright；也可强制 seleniumbase / patchright
SHIELD_ENGINE = (os.environ.get("CB_SHIELD_ENGINE") or "auto").strip().lower()

IS_PROXY = (os.environ.get("IS_PROXY") or "false").lower() == "true"
PROXY_SERVER = (os.environ.get("CB_PROXY") or os.environ.get("PROXY_SERVER") or "").strip()
if PROXY_SERVER and not IS_PROXY:
    IS_PROXY = True

NODE_LINK = ""
for _k in ("NODE_LINK", "VLESS_LINK", "CB_VLESS", "PROXY_LINK"):
    _v = (os.environ.get(_k) or "").strip()
    if "://" in _v:
        NODE_LINK = _v
        break
NO_PROXY_SETUP = (os.environ.get("CB_NO_PROXY_SETUP") or "false").lower() == "true"
PROXY_PORT = int(os.environ.get("CB_PROXY_PORT") or "1080")

TG_TOKEN = os.environ.get("TG_BOT_TOKEN", "")
TG_CHAT = os.environ.get("TG_CHAT_ID", "")
BJ = timezone(timedelta(hours=8))


# --------------------------------------------------------------------------
# sing-box：节点链接 -> 本地 mixed 代理（默认 127.0.0.1:1080）
# --------------------------------------------------------------------------
SB_FALLBACK_VERSION = "1.14.9"


def _q1(q, *names, default=""):
    for n in names:
        if q.get(n):
            return q[n][0]
    return default


def _tls_cfg(q, default_sni=""):
    tls = {"enabled": True, "server_name": _q1(q, "sni", "peer", "host", default=default_sni)}
    fp = _q1(q, "fp")
    if fp:
        tls["utls"] = {"enabled": True, "fingerprint": fp}
    alpn = _q1(q, "alpn")
    if alpn:
        tls["alpn"] = alpn.split(",")
    if _q1(q, "security") == "reality":
        tls["reality"] = {"enabled": True,
                          "public_key": _q1(q, "pbk"),
                          "short_id": _q1(q, "sid")}
    if _q1(q, "allowInsecure", "insecure"):
        tls["insecure"] = True
    return tls


def _transport_cfg(q, net):
    if net == "ws":
        path = _q1(q, "path", default="/")
        max_early = 0
        if "ed=" in path:
            path, _, ed = path.partition("ed=")
            path = path.rstrip("?&")
            try:
                max_early = int(ed.split("&")[0] or 0)
            except ValueError:
                max_early = 0
        ws = {"type": "ws", "path": path or "/"}
        host = _q1(q, "host")
        if host:
            ws["headers"] = {"Host": host}
        if max_early:
            ws["max_early_data"] = max_early
            ws["early_data_header_name"] = "Sec-WebSocket-Protocol"
        return ws
    if net == "grpc":
        return {"type": "grpc", "service_name": _q1(q, "serviceName")}
    if net in ("httpupgrade", "http-upgrade"):
        t = {"type": "httpupgrade", "path": _q1(q, "path", default="/")}
        host = _q1(q, "host")
        if host:
            t["host"] = host
        return t
    if net == "http":
        return {"type": "http", "path": _q1(q, "path", default="/")}
    if net in ("", "tcp", "none"):
        return None
    raise RuntimeError("不支持的传输类型: " + net)


def node_to_outbound(link, tag="proxy"):
    """把代理分享链接转成 sing-box outbound 字典。"""
    scheme = link.split("://", 1)[0].lower()
    body = link.split("://", 1)[1]

    if scheme == "vmess":
        raw = body.split("#")[0]
        raw += "=" * (-len(raw) % 4)
        try:
            info = json.loads(base64.b64decode(raw).decode("utf-8"))
        except Exception as ex:
            raise RuntimeError("vmess 链接解析失败: " + str(ex))
        ob = {"type": "vmess", "tag": tag,
              "server": info.get("add", ""),
              "server_port": int(info.get("port") or 443),
              "uuid": info.get("id", ""),
              "security": info.get("scy") or "auto",
              "alter_id": int(info.get("aid") or 0)}
        if str(info.get("tls", "")).lower() in ("tls", "reality"):
            ob["tls"] = {"enabled": True,
                         "server_name": info.get("sni") or info.get("host") or info.get("add")}
        net = (info.get("net") or "").lower()
        if net == "ws":
            ws = {"type": "ws", "path": info.get("path") or "/"}
            if info.get("host"):
                ws["headers"] = {"Host": info["host"]}
            ob["transport"] = ws
        elif net == "grpc":
            ob["transport"] = {"type": "grpc", "service_name": info.get("path") or ""}
        return ob

    u = urlparse(link)
    q = parse_qs(u.query, keep_blank_values=True)
    net = _q1(q, "type", "obfs", default="tcp")
    host = u.hostname or ""
    port = u.port or 443

    if scheme == "vless":
        ob = {"type": "vless", "tag": tag, "server": host, "server_port": port,
              "uuid": unquote(u.username or "")}
        flow = _q1(q, "flow")
        if flow:
            ob["flow"] = flow
        if _q1(q, "security") in ("tls", "reality") or _q1(q, "sni"):
            ob["tls"] = _tls_cfg(q, host)
        tr = _transport_cfg(q, net)
        if tr:
            ob["transport"] = tr
        return ob

    if scheme == "trojan":
        ob = {"type": "trojan", "tag": tag, "server": host, "server_port": port,
              "password": unquote(u.username or "")}
        if _q1(q, "security", default="tls") in ("tls", "reality"):
            ob["tls"] = _tls_cfg(q, host)
        tr = _transport_cfg(q, net)
        if tr:
            ob["transport"] = tr
        return ob

    if scheme in ("hysteria2", "hy2"):
        password = unquote(u.username or "")
        if u.password:
            password += ":" + unquote(u.password)
        tls = _tls_cfg(q, _q1(q, "sni", default=host))
        tls["enabled"] = True
        if not tls.get("server_name"):
            tls["server_name"] = host
        tls.pop("utls", None)
        tls.pop("reality", None)
        ob = {"type": "hysteria2", "tag": tag, "server": host, "server_port": port,
              "password": password, "tls": tls}
        if _q1(q, "obfs"):
            ob["obfs"] = {"type": _q1(q, "obfs"),
                          "password": _q1(q, "obfs-password", "obfs_password")}
        return ob

    if scheme == "tuic":
        ob = {"type": "tuic", "tag": tag, "server": host, "server_port": port,
              "uuid": unquote(u.username or ""),
              "password": unquote(u.password or ""),
              "tls": {"enabled": True,
                      "server_name": _q1(q, "sni", default=host),
                      "alpn": (_q1(q, "alpn", default="h3") or "h3").split(",")}}
        if _q1(q, "allowInsecure", "insecure"):
            ob["tls"]["insecure"] = True
        return ob

    if scheme == "anytls":
        ob = {"type": "anytls", "tag": tag, "server": host, "server_port": port,
              "password": unquote(u.username or ""),
              "tls": {"enabled": True,
                      "server_name": _q1(q, "sni", default=host),
                      "insecure": bool(_q1(q, "insecure", "allowInsecure"))}}
        fp = _q1(q, "fp")
        if fp:
            ob["tls"]["utls"] = {"enabled": True, "fingerprint": fp}
        return ob

    if scheme in ("socks5", "socks", "socks5h"):
        return {"type": "socks", "tag": tag, "server": host, "server_port": port,
                "version": "5",
                "username": unquote(u.username or ""),
                "password": unquote(u.password or "")}

    if scheme in ("http", "https"):
        return {"type": "http", "tag": tag, "server": host, "server_port": port,
                "username": unquote(u.username or ""),
                "password": unquote(u.password or "")}

    raise RuntimeError("不支持的协议: " + scheme)


def _http_get(url, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def ensure_singbox():
    """下载 sing-box 到当前目录（已存在就复用）。返回可执行文件路径。"""
    is_win = sys.platform == "win32"
    exe = os.path.join(os.getcwd(), "sing-box.exe" if is_win else "sing-box")
    if os.path.exists(exe) and (is_win or os.access(exe, os.X_OK)):
        return exe

    arch = {"x86_64": "amd64", "AMD64": "amd64", "aarch64": "arm64",
            "arm64": "arm64", "i386": "386", "i686": "386"}.get(platform.machine(), "amd64")
    # 版本探测失败（GitHub API 限流）就用兜底版本，别让整个流程挂掉
    ver = ""
    try:
        j = json.loads(_http_get(
            "https://api.github.com/repos/SagerNet/sing-box/releases/latest", timeout=30))
        ver = str(j.get("tag_name") or "").lstrip("v")
    except Exception as ex:
        print("sing-box 版本探测失败: " + str(ex)[:80])
    if not re.match(r"^\d+\.\d+\.\d+$", ver):
        ver = SB_FALLBACK_VERSION
        print("sing-box 用兜底版本 v" + ver)

    if is_win:
        name = "sing-box-" + ver + "-windows-" + arch
        url = "https://github.com/SagerNet/sing-box/releases/download/v" + ver + "/" + name + ".zip"
        tmp = os.path.join(os.getcwd(), "sing-box.zip")
        for try_no in range(1, 4):
            try:
                print("下载 sing-box v" + ver + " (第 " + str(try_no) + " 次)")
                with open(tmp, "wb") as f:
                    f.write(_http_get(url, timeout=180))
                if zipfile.is_zipfile(tmp):
                    break
                print("  不是有效压缩包，重试")
            except Exception as ex:
                print("  下载失败: " + str(ex)[:120])
            time.sleep(3)
        else:
            raise RuntimeError("sing-box 下载失败，无法获取代理")

        with zipfile.ZipFile(tmp) as zf:
            member = next((n for n in zf.namelist()
                           if n.endswith("/sing-box.exe") or n == "sing-box.exe"), None)
            if member is None:
                raise RuntimeError("压缩包里没有 sing-box.exe")
            with zf.open(member) as src, open(exe, "wb") as f:
                shutil.copyfileobj(src, f)
        os.remove(tmp)
        return exe

    name = "sing-box-" + ver + "-linux-" + arch
    url = "https://github.com/SagerNet/sing-box/releases/download/v" + ver + "/" + name + ".tar.gz"
    tmp = os.path.join(os.getcwd(), "sing-box.tar.gz")
    for try_no in range(1, 4):
        try:
            print("下载 sing-box v" + ver + " (第 " + str(try_no) + " 次)")
            with open(tmp, "wb") as f:
                f.write(_http_get(url, timeout=180))
            if tarfile.is_tarfile(tmp):
                break
            print("  不是有效压缩包，重试")
        except Exception as ex:
            print("  下载失败: " + str(ex)[:120])
        time.sleep(3)
    else:
        raise RuntimeError("sing-box 下载失败，无法获取代理")

    with tarfile.open(tmp, "r:gz") as tf:
        member = next((m for m in tf.getmembers()
                       if m.name.endswith("/sing-box") or m.name == "sing-box"), None)
        if member is None:
            raise RuntimeError("压缩包里没有 sing-box")
        src = tf.extractfile(member)
        with open(exe, "wb") as f:
            shutil.copyfileobj(src, f)
    os.chmod(exe, 0o755)
    os.remove(tmp)
    return exe


def setup_proxy_from_node():
    """用 NODE_LINK 起本地 sing-box，成功后设置 IS_PROXY / PROXY_SERVER。"""
    global IS_PROXY, PROXY_SERVER
    if IS_PROXY and PROXY_SERVER:
        return True
    if not NODE_LINK or NO_PROXY_SETUP:
        return False

    try:
        ob = node_to_outbound(NODE_LINK)
        for k in ("username", "password"):
            if k in ob and not ob[k]:
                ob.pop(k)
        cfg = {
            "log": {"level": "warn"},
            "inbounds": [{"type": "mixed", "tag": "mixed-in",
                          "listen": "127.0.0.1", "listen_port": PROXY_PORT}],
            "outbounds": [ob, {"type": "direct", "tag": "direct"}],
            "route": {"final": ob["tag"]},
        }
        cfg_path = os.path.join(os.getcwd(), "sing-box-config.json")
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        print("节点: " + ob["type"] + " " + str(ob.get("server")) + ":" + str(ob.get("server_port")))

        exe = ensure_singbox()
        log_path = os.path.join(os.getcwd(), "sing-box.log")
        log_f = open(log_path, "wb")
        proc = subprocess.Popen([exe, "run", "-c", cfg_path],
                                stdout=log_f, stderr=subprocess.STDOUT)
        PROXY_SERVER = "socks5://127.0.0.1:" + str(PROXY_PORT)
        for i in range(1, 16):
            time.sleep(1)
            try:
                s = socket.create_connection(("127.0.0.1", PROXY_PORT), timeout=2)
                s.close()
                IS_PROXY = True
                print("代理已就绪 " + PROXY_SERVER + " (pid " + str(proc.pid) + ")")
                return True
            except OSError:
                if proc.poll() is not None:
                    break
        print("sing-box 启动失败，日志：")
        try:
            with open(log_path, "r", encoding="utf-8", errors="replace") as f:
                print(f.read()[-1500:])
        except Exception:
            pass
        try:
            proc.kill()
        except Exception:
            pass
    except Exception as ex:
        print("代理设置失败: " + type(ex).__name__ + " " + str(ex)[:200])
    return False


# --------------------------------------------------------------------------
# HTTP / proxy
# --------------------------------------------------------------------------
def _parse_proxy(url):
    """返回 (scheme, host, port, user, pwd)。"""
    m = re.match(r"^(socks5|socks5h|http|https)://(?:([^@/]+)@)?([^:/]+)(?::(\d+))?/?$", url)
    if not m:
        return None
    scheme, userinfo, host, port = m.group(1), m.group(2), m.group(3), m.group(4)
    user = pwd = ""
    if userinfo and ":" in userinfo:
        user, pwd = userinfo.split(":", 1)
    default_port = {"socks5": 1080, "socks5h": 1080, "http": 8080, "https": 443}[scheme]
    return scheme, host, int(port or default_port), user, pwd


def build_opener():
    if IS_PROXY and PROXY_SERVER:
        print("proxy " + PROXY_SERVER)
        parsed = _parse_proxy(PROXY_SERVER)
        if parsed and parsed[0] in ("socks5", "socks5h"):
            try:
                import socks
                from sockshandler import SocksiPyHandler
            except ImportError:
                print("FATAL 走 socks5 代理需要 PySocks，请先 pip install PySocks")
                raise
            _, host, port, user, pwd = parsed
            return urllib.request.build_opener(
                SocksiPyHandler(socks.SOCKS5, host, port, username=user, password=pwd))
        return urllib.request.build_opener(urllib.request.ProxyHandler(
            {"http": PROXY_SERVER, "https": PROXY_SERVER}))
    return urllib.request.build_opener()


OPENER = build_opener()


def print_exit_ip():
    try:
        ip = OPENER.open("https://api.ipify.org", timeout=12).read().decode("utf-8", "replace").strip()
        print("exit ip " + ip + (" (via " + PROXY_SERVER + ")" if (IS_PROXY and PROXY_SERVER) else ""))
    except Exception as ex:
        print("exit ip check failed: " + type(ex).__name__ + " " + str(ex)[:80])


def http(url, data=None, method=None, headers=None, timeout=30):
    hdrs = {"User-Agent": UA, "Accept": "*/*", "Accept-Language": "en-US,en;q=0.9"}
    if headers:
        hdrs.update(headers)
    body = None
    if data is not None:
        body = json.dumps(data).encode()
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=hdrs,
                                 method=method or ("POST" if body is not None else "GET"))
    with OPENER.open(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8", "replace")
        return r.status, raw


def http_json(url, data=None, method=None, headers=None, timeout=30):
    """返回 (status, obj_or_text)；HTTP 错误也尽量解析 JSON 返回。"""
    try:
        st, raw = http(url, data=data, method=method, headers=headers, timeout=timeout)
    except urllib.error.HTTPError as ex:
        raw = ex.read().decode("utf-8", "replace")
        st = ex.code
    try:
        return st, json.loads(raw) if raw.strip() else {}
    except Exception:
        return st, raw


# --------------------------------------------------------------------------
# Supabase
# --------------------------------------------------------------------------
def discover_supabase():
    if SB_URL and SB_KEY:
        return SB_URL, SB_KEY
    try:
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
    except Exception as ex:
        print("discover supabase failed: " + type(ex).__name__ + " " + str(ex)[:100])
    return "", ""


def login(sb_url, sb_key):
    """邮箱密码（或 refresh_token）登录，返回 session dict。"""
    if REFRESH_TOKEN and not PASSWORD:
        url = sb_url + "/auth/v1/token?grant_type=refresh_token"
        body = {"refresh_token": REFRESH_TOKEN}
    else:
        url = sb_url + "/auth/v1/token?grant_type=password"
        body = {"email": EMAIL, "password": PASSWORD}
    st, j = http_json(url, data=body, method="POST",
                      headers={"apikey": sb_key, "Authorization": "Bearer " + sb_key})
    if st != 200 or not isinstance(j, dict) or not j.get("access_token"):
        raise RuntimeError("登录失败 HTTP " + str(st) + " " + str(j)[:200])
    print("login ok user=" + str((j.get("user") or {}).get("id")) + " expires_in=" + str(j.get("expires_in")))
    return j


def auth_headers(token):
    return {"Authorization": "Bearer " + token, "X-CoalByte-Lang": "en"}


# --------------------------------------------------------------------------
# 站点 API
# --------------------------------------------------------------------------
def get_renew_status(token):
    q = "/api/pelican/renew?serverId=" + quote(SERVER_ID) + "&email=" + quote(EMAIL)
    st, j = http_json(BASE + q, headers=auth_headers(token))
    if st != 200 or not isinstance(j, dict):
        raise RuntimeError("查询续期状态失败 HTTP " + str(st) + " " + str(j)[:200])
    return j


def get_server_info(token):
    st, j = http_json(BASE + "/api/pelican/server?id=" + quote(SERVER_ID), headers=auth_headers(token))
    if st == 200 and isinstance(j, dict) and j.get("server"):
        return j["server"]
    return {}


def get_balance(token):
    st, j = http_json(BASE + "/api/credits/balance", headers=auth_headers(token))
    if st == 200 and isinstance(j, dict) and isinstance(j.get("balance"), (int, float)):
        return int(j["balance"])
    return None


def get_quests(token):
    st, j = http_json(BASE + "/api/quests/status", headers=auth_headers(token))
    if st != 200 or not isinstance(j, dict) or not j.get("success"):
        raise RuntimeError("查询任务状态失败 HTTP " + str(st) + " " + str(j)[:200])
    return j


def claim(token, action, item_id=None):
    body = {"action": action}
    if item_id is not None:
        body["id"] = item_id
    st, j = http_json(BASE + "/api/quests/claim", data=body, method="POST",
                      headers=auth_headers(token))
    ok = st == 200 and isinstance(j, dict) and j.get("success")
    return ok, st, j


def trigger_console_pulse(token):
    """重启服务器触发 daily_console_pulse。接口现在要 Authorization token，失败自动重试。"""
    q = "/api/pelican/power?email=" + quote(EMAIL)
    for attempt in range(1, 4):
        st, j = http_json(BASE + q, data={"id": SERVER_ID, "signal": "restart"}, method="POST",
                          headers=auth_headers(token))
        if st == 200 and isinstance(j, dict) and j.get("success"):
            print("  power restart ok: " + str(j.get("message") or j)[:160])
            break
        print("  power restart 第 " + str(attempt) + " 次失败: HTTP " + str(st) + " " + str(j)[:600])
        if attempt == 3:
            return False
        time.sleep(10)

    # 等服务器重启完成
    for _ in range(12):
        time.sleep(5)
        info = get_server_info(token)
        if info.get("status") == "online":
            print("  server back online")
            break

    # 确认任务真的记上了（重启成功但进度没更新的情况也遇到过）
    for _ in range(3):
        try:
            qs = {x["id"]: x for x in get_quests(token).get("quests") or []}.get("daily_console_pulse") or {}
            if qs.get("completed") or qs.get("claimable"):
                print("  daily_console_pulse 进度 " + str(qs.get("progress")) + "/" + str(qs.get("target")))
                return True
        except Exception as ex:
            print("  quest check failed: " + str(ex)[:100])
        time.sleep(5)
    print("  daily_console_pulse 进度未更新")
    return False


def trigger_file_work(token):
    """写探针文件触发 daily_file_work。接口现在要 Authorization token。"""
    body = {
        "id": SERVER_ID,
        "action": "write",
        "file": "/.coalbyte_quest_probe.txt",
        "content": "probe " + datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") + "\n",
    }
    st, j = http_json(BASE + "/api/pelican/files", data=body, method="POST",
                      headers=auth_headers(token))
    print("  file write -> HTTP " + str(st) + " " + str(j)[:160])
    return st == 200 and isinstance(j, dict) and j.get("success")


def run_quests(token):
    """自动签到 + 触发任务 + 领取所有奖励。返回摘要 dict。"""
    summary = {"checkin": None, "claimed": [], "credits_gained": 0,
               "balance_before": None, "balance_after": None, "errors": []}
    st = get_quests(token)
    summary["balance_before"] = int(st.get("balance") or 0)
    print("quests: balance=" + str(st.get("balance")) + " xp=" + str((st.get("battlepass") or {}).get("xp")))

    # 1) 每日签到
    checkin = st.get("checkin") or {}
    if not checkin.get("checked_in_today"):
        ok, code, j = claim(token, "checkin")
        if ok:
            got = int(j.get("credits_awarded") or 0)
            summary["checkin"] = got
            summary["credits_gained"] += got
            print("  checkin ok +" + str(got) + " credits")
        else:
            summary["errors"].append("checkin HTTP " + str(code) + " " + str(j)[:120])
            print("  checkin failed HTTP " + str(code) + " " + str(j)[:160])
    else:
        print("  checkin: already checked in today (streak " + str(checkin.get("current_streak")) + ")")

    # 2) 触发需要操作的任务
    qmap = {q["id"]: q for q in st.get("quests") or []}
    q = qmap.get("daily_console_pulse")
    if q and not q.get("claimed") and not q.get("completed"):
        print("  trigger daily_console_pulse (restart server)")
        trigger_console_pulse(token)
    q = qmap.get("daily_file_work")
    if q and not q.get("claimed") and not q.get("completed"):
        print("  trigger daily_file_work (write probe file)")
        trigger_file_work(token)

    # 3) 领取所有可领的任务 / Battlepass 等级（领完 XP 可能解锁新等级，循环几次）
    for _ in range(5):
        st = get_quests(token)
        quests = [q for q in (st.get("quests") or []) if q.get("claimable")]
        tiers = [t for t in ((st.get("battlepass") or {}).get("tiers") or []) if t.get("claimable")]
        if not quests and not tiers:
            break
        for q in quests:
            ok, code, j = claim(token, "quest", q["id"])
            if ok:
                got = int(j.get("credits_awarded") or 0)
                summary["claimed"].append("quest:" + q["id"] + " +" + str(got))
                summary["credits_gained"] += got
                print("  claim quest " + q["id"] + " +" + str(got) + " credits (+" + str(j.get("xp_awarded") or 0) + " xp)")
            else:
                print("  claim quest " + q["id"] + " failed HTTP " + str(code) + " " + str(j)[:120])
        for t in tiers:
            ok, code, j = claim(token, "tier", str(t["tier"]))
            if ok:
                got = int(j.get("credits_awarded") or 0)
                summary["claimed"].append("tier:" + str(t["tier"]) + " +" + str(got))
                summary["credits_gained"] += got
                print("  claim pass tier " + str(t["tier"]) + " +" + str(got) + " credits")
            else:
                print("  claim pass tier " + str(t["tier"]) + " failed HTTP " + str(code) + " " + str(j)[:120])

    st = get_quests(token)
    summary["balance_after"] = int(st.get("balance") or 0)
    remaining = [q["id"] + "(" + str(q.get("progress")) + "/" + str(q.get("target")) + ")"
                 for q in (st.get("quests") or []) if not q.get("claimed")]
    if remaining:
        print("  unclaimed quests: " + ", ".join(remaining))
    print("quests done: +" + str(summary["credits_gained"]) + " credits, balance " +
          str(summary["balance_before"]) + " -> " + str(summary["balance_after"]))
    return summary


# --------------------------------------------------------------------------
# Turnstile（过盾）
#   主引擎：SeleniumBase UC（移植自 katabump-Renewal）
#     - uc_open_with_reconnect：页面加载期间断开 chromedriver 的 CDP 连接，避开自动化检测
#     - execute_script 在主世界渲染独立 Turnstile 组件（sitekey 与站点一致）
#     - 展开被 overflow:hidden 裁剪的 iframe，再用 uc_gui_click_x_y / uc_gui_click_captcha
#       走 pyautogui 物理鼠标点击（不是 CDP 合成点击）
#     - 轮询回调写入的 token，多轮重试
#   备引擎：Patchright（原逻辑，保留兜底）
# --------------------------------------------------------------------------
def discover_sitekey():
    env_key = (os.environ.get("CB_TURNSTILE_SITEKEY") or "").strip()
    if env_key:
        return env_key
    try:
        _, html = http(BASE + PAGE_PATH)
        chunks = re.findall(r'/_next/static/chunks/app/[^"\\\s]+\.js', html)
        for chunk in chunks:
            try:
                _, js = http(BASE + chunk)
            except Exception:
                continue
            m = re.search(r'0x4AAAAAA[A-Za-z0-9_\-]{10,}', js)
            if m:
                return m.group(0)
    except Exception as ex:
        print("discover sitekey failed: " + type(ex).__name__ + " " + str(ex)[:100])
    return DEFAULT_TURNSTILE_SITEKEY


TURNSTILE_JS = """
(sitekey) => {
  // Patchright runs page.evaluate in an isolated world, so window.turnstile set
  // by the real script is invisible there. Create the widget from a real
  // <script> tag (main world) and exchange token/error through shared DOM.
  const mk = (id) => {
    let e = document.getElementById(id);
    if (!e) { e = document.createElement('div'); e.id = id; e.style.display = 'none'; document.body.appendChild(e); }
    return e;
  };
  mk('cb-ts-token'); mk('cb-ts-err'); mk('cb-ts-state');
  let host = document.getElementById('cb-ts-host');
  if (!host) {
    host = document.createElement('div');
    host.id = 'cb-ts-host';
    host.style.cssText = 'position:fixed;left:24px;bottom:24px;z-index:2147483647;';
    document.body.appendChild(host);
  }
  const code = "(function(){"
    + "function set(id,v){var e=document.getElementById(id);if(e)e.textContent=String(v);}"
    + "function boot(){try{window.turnstile.render('#cb-ts-host',{"
    + "sitekey:" + JSON.stringify(sitekey) + ","
    + "appearance:'always',theme:'dark',"
    + "callback:function(t){set('cb-ts-token',t);set('cb-ts-state','ok');},"
    + "'error-callback':function(e){set('cb-ts-err',e);set('cb-ts-state','err');},"
    + "'expired-callback':function(){set('cb-ts-token','');set('cb-ts-state','expired');}"
    + "});set('cb-ts-state','rendered');}catch(e){set('cb-ts-err',String(e));set('cb-ts-state','throw');}}"
    + "function waitApi(n){if(window.turnstile&&window.turnstile.render)return boot();"
    + "if(n>200){set('cb-ts-err','api not ready');set('cb-ts-state','err');return;}"
    + "setTimeout(function(){waitApi(n+1);},100);}"
    + "var s=document.createElement('script');"
    + "s.src='https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit';"
    + "s.onload=function(){waitApi(0);};"
    + "s.onerror=function(){set('cb-ts-err','script load failed');set('cb-ts-state','err');};"
    + "document.head.appendChild(s);"
    + "})();";
  const sc = document.createElement('script');
  sc.textContent = code;
  document.head.appendChild(sc);
  return true;
}
"""


def _turnstile_proxy_cfg():
    if not (IS_PROXY and PROXY_SERVER):
        return None
    parsed = _parse_proxy(PROXY_SERVER)
    if not parsed:
        return None
    scheme, host, port, user, pwd = parsed
    scheme = "socks5" if scheme == "socks5h" else scheme
    cfg = {"server": scheme + "://" + host + ":" + str(port)}
    if user:
        cfg["username"] = user
        cfg["password"] = pwd
    return cfg


def _probe_turnstile_api(page, label):
    """Diagnostic: see whether the browser can load Cloudflare's script at all."""
    try:
        r = page.evaluate("""async () => {
          try {
            const resp = await fetch('https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit', {cache:'no-store'});
            return {ok: resp.ok, status: resp.status, len: (await resp.text()).length};
          } catch (e) { return {error: String(e)}; }
        }""")
        print("  " + label + " script fetch: " + str(r)[:200])
    except Exception as ex:
        print("  " + label + " script fetch err: " + str(ex)[:120])


def _detect_channel():
    """优先用系统装的 Chrome / Edge（patchright + 真 Chrome 指纹最容易过 Turnstile）。"""
    ch = (os.environ.get("CB_BROWSER_CHANNEL") or "").strip()
    if ch:
        return ch
    import shutil
    if sys.platform == "win32":
        for name, paths in (
            ("msedge", [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"]),
            ("chrome", [r"C:\Program Files\Google\Chrome\Application\chrome.exe"]),
        ):
            if any(os.path.exists(pth) for pth in paths):
                return name
        return None
    if shutil.which("google-chrome") or shutil.which("google-chrome-stable"):
        return "chrome"
    if shutil.which("microsoft-edge"):
        return "msedge"
    return "chrome"


# ---- SeleniumBase UC 引擎（katabump-Renewal 同款过盾逻辑） ----
# 注意：SeleniumBase 的 execute_script 直接交给 WebDriver / CDP 执行，脚本必须写成
# 单行 "return (function(){...})()"，这样 WebDriver 和 UC 的 CDP 通道都能拿到返回值。
_SB_RENDER_JS = (
    "return (function(){"
    "var sitekey=__SITEKEY__;"
    "function mk(id){var e=document.getElementById(id);if(!e){e=document.createElement('div');"
    "e.id=id;e.style.display='none';document.body.appendChild(e);}return e;}"
    "function set(id,v){var e=document.getElementById(id);if(e)e.textContent=String(v);}"
    "mk('cb-ts-token');mk('cb-ts-err');mk('cb-ts-state');"
    "var host=document.getElementById('cb-ts-host');"
    "if(!host){host=document.createElement('div');host.id='cb-ts-host';"
    "host.style.cssText='position:fixed;left:24px;bottom:24px;z-index:2147483647;background:#111;padding:4px;';"
    "document.body.appendChild(host);}"
    "function boot(){"
    "try{"
    "if(host.getAttribute('data-rendered')==='1')return;"
    "host.setAttribute('data-rendered','1');"
    "window.turnstile.render(host,{sitekey:sitekey,theme:'dark',appearance:'always',"
    "callback:function(t){set('cb-ts-token',t);set('cb-ts-state','ok');},"
    "'error-callback':function(e){set('cb-ts-err',e);set('cb-ts-state','err');},"
    "'expired-callback':function(){set('cb-ts-token','');set('cb-ts-state','expired');}});"
    "set('cb-ts-state','rendered');"
    "}catch(e){set('cb-ts-err',String(e));set('cb-ts-state','throw');}"
    "}"
    "if(window.turnstile&&window.turnstile.render){boot();return 'rendered';}"
    "var s=document.getElementById('cf-turnstile-script');"
    "if(!s){s=document.createElement('script');s.id='cf-turnstile-script';"
    "s.src='https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit';"
    "s.async=true;s.defer=true;"
    "s.onerror=function(){set('cb-ts-err','script load failed');set('cb-ts-state','err');};"
    "document.head.appendChild(s);}"
    "var n=0;(function waitApi(){if(window.turnstile&&window.turnstile.render){boot();return;}"
    "if(++n>200){set('cb-ts-err','api not ready');set('cb-ts-state','err');return;}"
    "setTimeout(waitApi,100);})();"
    "return 'loading';"
    "})()"
)

_SB_STATE_JS = (
    "return (function(){"
    "var g=function(id){var e=document.getElementById(id);return e?(e.textContent||''):'';};"
    "return {token:g('cb-ts-token'),err:g('cb-ts-err'),st:g('cb-ts-state')};"
    "})()"
)

_SB_PAGE_INFO_JS = (
    "return (function(){"
    "return {title:document.title||'',ready:document.readyState,ua:navigator.userAgent||'',"
    "body:((document.body&&document.body.innerText)||'').slice(0,400)};"
    "})()"
)

_SB_EXPAND_JS = (
    "return (function(){"
    "var host=document.getElementById('cb-ts-host');if(!host)return null;"
    "var el=host;for(var i=0;i<20&&el;i++){el.style.overflow='visible';el.style.minWidth='max-content';el=el.parentElement;}"
    "var frames=host.querySelectorAll('iframe');if(!frames.length)return null;"
    "var f=frames[0];f.style.width='300px';f.style.height='65px';f.style.minWidth='300px';"
    "f.style.visibility='visible';f.style.opacity='1';"
    "var r=f.getBoundingClientRect();"
    "return {x:r.x,y:r.y,w:r.width,h:r.height,cx:Math.round(r.x+30),cy:Math.round(r.y+r.height/2)};"
    "})()"
)


def _activate_window():
    """Linux 下把浏览器窗口激活到前台，保证 pyautogui 物理点击落在页面上。"""
    if sys.platform != "linux":
        return
    for cls in ["chrome", "chromium", "Chromium", "Chrome", "google-chrome"]:
        try:
            r = subprocess.run(["xdotool", "search", "--onlyvisible", "--class", cls],
                               capture_output=True, text=True, timeout=3)
            wids = [w for w in r.stdout.strip().split("\n") if w.strip()]
            if wids:
                subprocess.run(["xdotool", "windowactivate", "--sync", wids[0]],
                               timeout=3, stderr=subprocess.DEVNULL)
                time.sleep(0.2)
                return
        except Exception:
            pass
    try:
        subprocess.run(["xdotool", "getactivewindow", "windowactivate"],
                       timeout=3, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def _sb_state(sb):
    try:
        return sb.execute_script(_SB_STATE_JS) or {}
    except Exception:
        return {}


def _sb_wait_shield(sb, timeout=45):
    """等站点 Cloudflare 页面盾放行（标题/正文不再是 Just a moment）。"""
    deadline = time.time() + timeout
    last_try = time.time()
    while time.time() < deadline:
        info = {}
        try:
            info = sb.execute_script(_SB_PAGE_INFO_JS) or {}
        except Exception:
            pass
        title = (info.get("title") or "").lower()
        body = (info.get("body") or "").lower()
        challenge_page = (
            "just a moment" in title
            or "attention required" in title
            or (len(body) < 500 and ("checking your browser" in body
                                     or "verify you are human" in body
                                     or "just a moment" in body))
        )
        if info.get("ready") == "complete" and not challenge_page:
            return True
        now = time.time()
        if now - last_try >= 8:
            last_try = now
            _activate_window()
            try:
                sb.uc_gui_click_captcha()
            except Exception:
                pass
        time.sleep(1)
    return False


def _sb_click_widget(sb):
    """展开组件 iframe，用物理鼠标点复选框（uc_gui_click_x_y 优先，uc_gui_click_captcha 兜底）。"""
    try:
        box = sb.execute_script(_SB_EXPAND_JS)
    except Exception:
        box = None
    if not box or not box.get("w"):
        print("  widget iframe not ready")
        return
    _activate_window()
    cx, cy = int(box.get("cx") or 0), int(box.get("cy") or 0)
    try:
        sb.uc_gui_click_x_y(cx, cy)
        print("  clicked turnstile checkbox at " + str(cx) + "," + str(cy))
        return
    except Exception as ex:
        print("  uc_gui_click_x_y err: " + str(ex)[:100])
    try:
        sb.uc_gui_click_captcha()
        print("  uc_gui_click_captcha called")
    except Exception as ex:
        print("  uc_gui_click_captcha err: " + str(ex)[:100])


def get_turnstile_token_sb(sitekey, wait_sec, attempts=3):
    """SeleniumBase UC 模式过 Turnstile（katabump-Renewal 同款逻辑）。"""
    try:
        from seleniumbase import SB
    except ImportError as ex:
        raise RuntimeError("seleniumbase 未安装: " + str(ex))

    sb_kwargs = {"uc": True, "headless": HEADLESS}
    if IS_PROXY and PROXY_SERVER:
        sb_kwargs["proxy"] = PROXY_SERVER.strip()
    print("shield=seleniumbase headless=" + str(HEADLESS) + " wait=" + str(wait_sec) + "s proxy=" + str(sb_kwargs.get("proxy")))
    render_js = _SB_RENDER_JS.replace("__SITEKEY__", json.dumps(sitekey))
    last_err = ""
    with SB(**sb_kwargs) as sb:
        for attempt in range(1, attempts + 1):
            print("turnstile(sb) attempt " + str(attempt) + "/" + str(attempts))
            try:
                sb.uc_open_with_reconnect(BASE + "/en", reconnect_time=8)
            except Exception as ex:
                last_err = "open failed: " + type(ex).__name__ + " " + str(ex)[:120]
                print("  " + last_err)
                if attempt < attempts:
                    time.sleep(3)
                continue

            if not _sb_wait_shield(sb, 45):
                print("  shield wait timeout, continue anyway")
            try:
                ua = sb.execute_script("return navigator.userAgent")
                print("  ua: " + str(ua)[:160])
            except Exception:
                pass
            try:
                sb.execute_script(render_js)
            except Exception as ex:
                last_err = "render failed: " + type(ex).__name__ + " " + str(ex)[:120]
                print("  " + last_err)
                if attempt < attempts:
                    time.sleep(3)
                continue

            deadline = time.time() + wait_sec
            last_click = 0.0
            last_state = ""
            while time.time() < deadline:
                state = _sb_state(sb)
                token = state.get("token") or ""
                st = state.get("st") or ""
                if st and st != last_state:
                    print("  turnstile state: " + st)
                    last_state = st
                if token and len(token) > 20:
                    print("turnstile(sb) token ok len=" + str(len(token)))
                    return token
                err = str(state.get("err") or "")
                if err:
                    last_err = "turnstile error " + err
                    print("  " + last_err)
                    break
                now = time.time()
                if now - last_click >= 5:
                    last_click = now
                    _sb_click_widget(sb)
                time.sleep(1)
            try:
                sb.save_screenshot("turnstile_failed.png")
            except Exception:
                pass
            if attempt < attempts:
                time.sleep(3)
    raise RuntimeError("Turnstile 获取失败(seleniumbase): " + (last_err or "no token"))


def get_turnstile_token_patchright(sitekey, wait_sec, attempts=3):
    """用 Patchright 打开 coalbyte.com 渲染 Turnstile 拿到 token（备引擎，带重试）。"""
    try:
        from patchright.sync_api import sync_playwright
    except ImportError as ex:
        raise RuntimeError("patchright 未安装: " + str(ex))

    proxy_cfg = _turnstile_proxy_cfg()
    channel = _detect_channel()
    print("shield=patchright browser channel=" + str(channel) + " wait=" + str(wait_sec) + "s proxy=" + str(proxy_cfg))
    # 关键：patchright 自带的反检测靠它默认的参数集合，手动加 --no-sandbox /
    # --disable-blink-features=AutomationControlled 反而会让 Turnstile 判成自动化环境（600010）。
    # 所以这里只保留最小参数，跟 katabump-Renewal 一致。
    args = ["--disable-infobars"]
    last_err = ""
    for attempt in range(1, attempts + 1):
        print("turnstile attempt " + str(attempt) + "/" + str(attempts) + " headless=" + str(HEADLESS))
        with sync_playwright() as p:
            browser = None
            if channel:
                try:
                    browser = p.chromium.launch(channel=channel, headless=HEADLESS,
                                                args=args, proxy=proxy_cfg)
                    print("  launched patchright + " + channel)
                except Exception as ex:
                    print("  launch channel=" + channel + " failed: " + str(ex)[:120])
                    browser = None
            if browser is None:
                browser = p.chromium.launch(headless=HEADLESS, args=args, proxy=proxy_cfg)
                print("  launched bundled chromium")
            ctx = browser.new_context(proxy=proxy_cfg)
            page = ctx.new_page()
            try:
                page.goto(BASE + "/en", wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(3000)
                _probe_turnstile_api(page, "before render")
                try:
                    ua = page.evaluate("() => navigator.userAgent")
                    print("  ua: " + str(ua)[:160])
                except Exception:
                    pass
                page.evaluate(TURNSTILE_JS, sitekey)

                deadline = time.time() + wait_sec
                last_click = 0
                token = ""
                last_state = ""
                while time.time() < deadline:
                    state = page.evaluate(
                        "() => { const g = (id) => { const e = document.getElementById(id);"
                        " return e ? (e.textContent || '') : ''; };"
                        " return { token: g('cb-ts-token'), err: g('cb-ts-err'), st: g('cb-ts-state') }; }")
                    token = state.get("token") or ""
                    st = state.get("st") or ""
                    if st and st != last_state:
                        print("  turnstile state: " + st)
                        last_state = st
                    if token:
                        break
                    err = str(state.get("err") or "")
                    if err:
                        last_err = "turnstile error " + err
                        print("  " + last_err)
                        break
                    now = time.time()
                    if now - last_click >= 5:
                        last_click = now
                        try:
                            box = page.locator('#cb-ts-host').bounding_box(timeout=2000)
                            if box and box.get("width", 0) > 0:
                                cx = box["x"] + 30
                                cy = box["y"] + box["height"] / 2
                                page.mouse.move(cx - 35, cy - 12)
                                page.wait_for_timeout(150)
                                page.mouse.move(cx, cy, steps=8)
                                page.wait_for_timeout(150)
                                page.mouse.click(cx, cy)
                                print("  clicked turnstile checkbox at " + str(int(cx)) + "," + str(int(cy)))
                        except Exception as ex:
                            print("  click err: " + str(ex)[:80])
                    page.wait_for_timeout(1000)
                if token:
                    print("turnstile token ok len=" + str(len(token)))
                    return token
                _probe_turnstile_api(page, "after render")
                try:
                    page.screenshot(path="turnstile_failed.png")
                except Exception:
                    pass
            except Exception as ex:
                last_err = type(ex).__name__ + " " + str(ex)[:160]
                print("  attempt failed: " + last_err)
            finally:
                try:
                    ctx.close()
                    browser.close()
                except Exception:
                    pass
            if attempt < attempts:
                time.sleep(5)
    raise RuntimeError("Turnstile 获取失败(patchright): " + (last_err or "no token"))


def get_turnstile_token(attempts=3):
    """按 CB_SHIELD_ENGINE 选择过盾引擎：auto 时 SeleniumBase UC 优先，失败回退 Patchright。"""
    sitekey = discover_sitekey()
    print("turnstile sitekey " + sitekey)
    wait_sec = int(os.environ.get("CB_TURNSTILE_TIMEOUT") or 120)
    engine = SHIELD_ENGINE
    if engine in ("auto", "sb", "seleniumbase", "uc"):
        try:
            return get_turnstile_token_sb(sitekey, wait_sec, attempts)
        except Exception as ex:
            msg = type(ex).__name__ + " " + str(ex)[:160]
            if engine != "auto":
                raise RuntimeError("过盾失败(seleniumbase): " + msg)
            print("seleniumbase 过盾失败: " + msg + "，回退 patchright")
            # 回退时缩短等待，避免整个 job 超时
            return get_turnstile_token_patchright(sitekey, min(wait_sec, 120), min(attempts, 2))
    return get_turnstile_token_patchright(sitekey, wait_sec, attempts)


# --------------------------------------------------------------------------
# 续期
# --------------------------------------------------------------------------
def do_renew(token, turnstile_token):
    info = get_server_info(token)
    server_type = info.get("service_type") or info.get("server_type") or "generic"
    body = {
        "serverId": SERVER_ID,
        "email": EMAIL,
        "serverType": server_type,
        "turnstileToken": turnstile_token,
    }
    st, j = http_json(BASE + "/api/pelican/renew", data=body, method="POST",
                      headers=auth_headers(token), timeout=60)
    print("renew api -> HTTP " + str(st) + " " + str(j)[:300])
    return st == 200 and isinstance(j, dict) and j.get("success"), j


def fmt_bj(iso):
    try:
        s = str(iso).replace("Z", "+00:00")
        d = datetime.fromisoformat(s)
        return d.astimezone(BJ).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return str(iso)[:16]


def mask(email):
    if len(email) <= 2:
        return email
    return email[0] + "****" + email[-1]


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


def main():
    global OPENER
    if not SERVER_ID or not EMAIL:
        print("FAILED CB_SERVER_ID / CB_EMAIL not set")
        return 1
    if not PASSWORD and not REFRESH_TOKEN:
        print("FAILED CB_PASSWORD (or CB_REFRESH_TOKEN) not set")
        return 1
    # 有节点链接就先起本地 sing-box，再重建 OPENER 走代理
    if setup_proxy_from_node():
        OPENER = build_opener()
    print_exit_ip()

    sb_url, sb_key = discover_supabase()
    if not sb_url or not sb_key:
        sb_url, sb_key = DEFAULT_SB_URL, DEFAULT_SB_KEY
    print("supabase " + sb_url)

    lines = ["✅ CoalByte 自动任务", ""]
    errors = []
    quest_summary = None
    renew_result = "skip"
    renew_detail = ""
    expires_at = ""

    try:
        session = login(sb_url, sb_key)
        token = session["access_token"]
    except Exception as ex:
        msg = type(ex).__name__ + " " + str(ex)[:200]
        print("FAILED login: " + msg)
        tg_send("❌ CoalByte 登录失败\n👤 " + mask(EMAIL) + "\n🔧 " + msg[:150])
        return 1

    # 1) 任务
    if not SKIP_QUESTS:
        try:
            quest_summary = run_quests(token)
            lines.append("🎯 任务: 签到" + ("+" + str(quest_summary["checkin"]) if quest_summary["checkin"] is not None else "已签") +
                         "，共 +" + str(quest_summary["credits_gained"]) + " Credits")
            if quest_summary["claimed"]:
                lines.append("   " + ", ".join(quest_summary["claimed"]))
            lines.append("💰 余额: " + str(quest_summary["balance_after"]))
            if quest_summary["errors"]:
                errors += quest_summary["errors"]
        except Exception as ex:
            msg = type(ex).__name__ + " " + str(ex)[:200]
            print("quests failed: " + msg)
            errors.append("quests: " + msg)

    # 2) 续期
    try:
        status = get_renew_status(token)
        remaining = int(status.get("remainingSeconds") or 0)
        cost = int(status.get("renewCostCredits") or 25)
        expires_at = status.get("expiresAt") or ""
        balance = get_balance(token)
        print("renew status: remaining=" + str(remaining) + "s cost=" + str(cost) + " balance=" + str(balance) + " expires=" + expires_at)
        if SKIP_RENEW:
            renew_result = "skip"
            renew_detail = "CB_SKIP_RENEW=true"
        elif remaining > THRESHOLD_HOURS * 3600:
            renew_result = "skip"
            renew_detail = "剩余 " + str(round(remaining / 3600, 1)) + "h > 阈值 " + str(THRESHOLD_HOURS) + "h"
        elif balance is not None and balance < cost:
            renew_result = "fail"
            renew_detail = "余额不足: " + str(balance) + " < " + str(cost)
            errors.append(renew_detail)
        else:
            if not USE_BROWSER:
                raise RuntimeError("需要浏览器过 Turnstile，但 CB_BROWSER=false")
            print("renew: 需要续期，开始获取 Turnstile token ...")
            ts_token = get_turnstile_token()
            ok, j = do_renew(token, ts_token)
            if not ok:
                renew_result = "fail"
                renew_detail = "续期接口失败: " + str(j)[:160]
                errors.append(renew_detail)
            else:
                renew_result = "ok"
                check = get_renew_status(token)
                expires_at = check.get("expiresAt") or expires_at
                renew_detail = "余额 " + str(j.get("new_balance")) + "，到期 " + fmt_bj(expires_at)
                print("renew OK: " + renew_detail)
    except Exception as ex:
        msg = type(ex).__name__ + " " + str(ex)[:200]
        print("renew failed: " + msg)
        renew_result = "fail"
        renew_detail = msg
        errors.append("renew: " + msg)

    # 3) 通知
    if not quest_summary:
        lines.append("🎯 任务: 已跳过")
    if renew_result == "ok":
        lines.append("🔄 续期: 成功 ✅ " + renew_detail)
    elif renew_result == "skip":
        lines.append("🔄 续期: 跳过 (" + renew_detail + ")" + ("，到期 " + fmt_bj(expires_at) if expires_at else ""))
    else:
        lines.append("🔄 续期: 失败 ❌ " + renew_detail)
    lines += ["", "👤 账号: " + mask(EMAIL), "🕐 执行: " + datetime.now(BJ).strftime("%Y-%m-%d %H:%M:%S") + " (北京时间)"]
    if errors:
        lines.append("⚠️ " + "; ".join(errors)[:300])
    text = "\n".join(lines)
    print("\n" + text)
    tg_send(text)

    if renew_result == "fail":
        return 1
    if errors and renew_result != "ok":
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
