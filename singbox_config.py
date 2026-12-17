#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把代理分享链接转成 sing-box 配置，本机起 mixed 代理 127.0.0.1:1080（socks5 + http）。

用法：
  python singbox_config.py [输出路径，默认 config.json]
链接来源：环境变量 VLESS_LINK（也认 CB_VLESS / NODE_LINK）

支持协议：vless / vmess / trojan / hysteria2 / tuic / socks5 / http
支持的传输：tcp / ws / grpc / httpupgrade（vless、vmess、trojan）
"""
import base64
import json
import os
import sys
from urllib.parse import parse_qs, unquote, urlparse

TAG = "proxy"


def get_link():
    for k in ("VLESS_LINK", "CB_VLESS", "NODE_LINK", "PROXY_LINK"):
        v = (os.environ.get(k) or "").strip()
        if "://" in v:
            return v
    raise SystemExit("没有找到代理链接，请设置环境变量 VLESS_LINK（或 NODE_LINK）")


def q1(q, *names, default=""):
    for n in names:
        if q.get(n):
            return q[n][0]
    return default


def _truthy(v):
    return str(v).lower() in ("1", "true", "yes", "")


def _tls_from_query(q, default_sni=""):
    tls = {"enabled": True, "server_name": q1(q, "sni", "peer", "host", default=default_sni)}
    fp = q1(q, "fp")
    if fp:
        tls["utls"] = {"enabled": True, "fingerprint": fp}
    alpn = q1(q, "alpn")
    if alpn:
        tls["alpn"] = alpn.split(",")
    if q1(q, "security") == "reality":
        tls["reality"] = {
            "enabled": True,
            "public_key": q1(q, "pbk"),
            "short_id": q1(q, "sid"),
        }
    if q1(q, "allowInsecure", "insecure"):
        tls["insecure"] = True
    return tls


def _transport_from_query(q, net):
    if net == "ws":
        path = q1(q, "path", default="/")
        max_early = 0
        if "ed=" in path:
            path, _, ed = path.partition("ed=")
            path = path.rstrip("?&")
            try:
                max_early = int(ed.split("&")[0] or 0)
            except ValueError:
                max_early = 0
        ws = {"type": "ws", "path": path or "/"}
        hdrs = {}
        host = q1(q, "host")
        if host:
            hdrs["Host"] = host
        if hdrs:
            ws["headers"] = hdrs
        if max_early:
            ws["max_early_data"] = max_early
            ws["early_data_header_name"] = "Sec-WebSocket-Protocol"
        return ws
    if net == "grpc":
        return {"type": "grpc", "service_name": q1(q, "serviceName")}
    if net in ("httpupgrade", "http-upgrade"):
        t = {"type": "httpupgrade", "path": q1(q, "path", default="/")}
        host = q1(q, "host")
        if host:
            t["host"] = host
        return t
    if net == "http":
        return {"type": "http", "path": q1(q, "path", default="/")}
    if net in ("", "tcp", "none"):
        return None
    raise SystemExit("暂不支持的传输类型：" + net)


def build_outbound(link):
    scheme = link.split("://", 1)[0].lower()
    body = link.split("://", 1)[1]

    # vmess://base64(json)
    if scheme == "vmess":
        raw = body.split("#")[0]
        pad = "=" * (-len(raw) % 4)
        try:
            info = json.loads(base64.b64decode(raw + pad).decode("utf-8"))
        except Exception as ex:
            raise SystemExit("vmess 链接解析失败：" + str(ex))
        ob = {
            "type": "vmess", "tag": TAG,
            "server": info.get("add", ""), "server_port": int(info.get("port", 443)),
            "uuid": info.get("id", ""),
            "security": info.get("scy") or "auto",
            "alter_id": int(info.get("aid") or 0),
        }
        if str(info.get("tls", "")).lower() in ("tls", "reality"):
            ob["tls"] = {"enabled": True, "server_name": info.get("sni") or info.get("host") or info.get("add")}
        tr = _transport_from_dict(info)
        if tr:
            ob["transport"] = tr
        return ob

    u = urlparse(link)
    q = {k: v for k, v in parse_qs(u.query, keep_blank_values=True).items()}
    net = q1(q, "type", "obfs", default="tcp")
    host = u.hostname or ""
    port = u.port or 443

    if scheme == "vless":
        ob = {"type": "vless", "tag": TAG, "server": host, "server_port": port, "uuid": unquote(u.username or "")}
        flow = q1(q, "flow")
        if flow:
            ob["flow"] = flow
        if q1(q, "security") in ("tls", "reality") or q1(q, "sni"):
            ob["tls"] = _tls_from_query(q, host)
        tr = _transport_from_query(q, net)
        if tr:
            ob["transport"] = tr
        return ob

    if scheme == "trojan":
        ob = {"type": "trojan", "tag": TAG, "server": host, "server_port": port, "password": unquote(u.username or "")}
        if q1(q, "security", default="tls") in ("tls", "reality"):
            ob["tls"] = _tls_from_query(q, host)
        tr = _transport_from_query(q, net)
        if tr:
            ob["transport"] = tr
        return ob

    if scheme in ("hysteria2", "hy2"):
        password = unquote(u.username or "")
        if u.password:
            password += ":" + unquote(u.password)
        ob = {
            "type": "hysteria2", "tag": TAG, "server": host, "server_port": port,
            "password": password,
            "tls": _tls_from_query(q, q1(q, "sni", default=host)),
        }
        ob["tls"]["enabled"] = True
        if not ob["tls"].get("server_name"):
            ob["tls"]["server_name"] = host
        ob["tls"].pop("utls", None)
        ob["tls"].pop("reality", None)
        if q1(q, "obfs"):
            ob["obfs"] = {"type": q1(q, "obfs"), "password": q1(q, "obfs-password", "obfs_password")}
        return ob

    if scheme == "tuic":
        ob = {
            "type": "tuic", "tag": TAG, "server": host, "server_port": port,
            "uuid": unquote(u.username or ""), "password": unquote(u.password or ""),
            "tls": {"enabled": True, "server_name": q1(q, "sni", default=host),
                    "alpn": (q1(q, "alpn", default="h3") or "h3").split(",")},
        }
        if q1(q, "allowInsecure", "insecure"):
            ob["tls"]["insecure"] = True
        return ob

    if scheme in ("socks5", "socks", "socks5h"):
        return {"type": "socks", "tag": TAG, "server": host, "server_port": port,
                "version": "5", "username": unquote(u.username or ""), "password": unquote(u.password or "")}

    if scheme in ("http", "https"):
        return {"type": "http", "tag": TAG, "server": host, "server_port": port,
                "username": unquote(u.username or ""), "password": unquote(u.password or "")}

    raise SystemExit("暂不支持的协议：" + scheme)


def _transport_from_dict(info):
    net = (info.get("net") or "").lower()
    if net == "ws":
        ws = {"type": "ws", "path": info.get("path") or "/"}
        if info.get("host"):
            ws["headers"] = {"Host": info["host"]}
        return ws
    if net == "grpc":
        return {"type": "grpc", "service_name": info.get("path") or ""}
    return None


def build_config(link):
    ob = build_outbound(link)
    # 去掉空的可选字段，避免 sing-box 报错
    for k in ("username", "password"):
        if k in ob and not ob[k]:
            ob.pop(k)
    return {
        "log": {"level": "info", "timestamp": True},
        "inbounds": [
            {"type": "mixed", "tag": "mixed-in", "listen": "127.0.0.1", "listen_port": 1080},
        ],
        "outbounds": [ob, {"type": "direct", "tag": "direct"}],
        "route": {"final": TAG},
    }


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else "config.json"
    cfg = build_config(get_link())
    with open(out, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    ob = cfg["outbounds"][0]
    extra = ""
    if ob.get("transport"):
        extra = " transport=" + str(ob["transport"].get("type")) + " " + str(ob["transport"].get("path", ""))
    if ob.get("tls"):
        extra += " sni=" + str(ob["tls"].get("server_name"))
    print("sing-box config -> %s | %s %s:%s%s" % (out, ob["type"], ob["server"], ob["server_port"], extra))


if __name__ == "__main__":
    main()
