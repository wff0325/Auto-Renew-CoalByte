#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 vless:// 链接转成 sing-box 配置，本机起 socks5 + http 代理（127.0.0.1:1080 / 1081）。

用法：
  python singbox_from_vless.py [输出路径，默认 config.json]
链接来源：环境变量 VLESS_LINK（也认 CB_VLESS / NODE_LINK）

支持：vless + tls + ws（含 ?ed= 早期数据），其他类型会直接报错。
"""
import json
import os
import sys
from urllib.parse import unquote, urlparse, parse_qs


def get_link():
    for k in ("VLESS_LINK", "CB_VLESS", "NODE_LINK"):
        v = (os.environ.get(k) or "").strip()
        if v.startswith("vless://"):
            return v
    raise SystemExit("没有找到 vless:// 链接，请设置环境变量 VLESS_LINK")


def build_config(link):
    u = urlparse(link)
    if not u.netloc or "@" not in u.netloc:
        raise SystemExit("链接格式不对：缺少 uuid@host:port")
    uuid, hostport = u.netloc.rsplit("@", 1)
    host, _, port = hostport.rpartition(":")
    q = {k: v[0] for k, v in parse_qs(u.query, keep_blank_values=True).items()}
    net = q.get("type") or "tcp"
    security = q.get("security") or "none"

    outbound = {
        "type": "vless",
        "tag": "proxy",
        "server": host,
        "server_port": int(port or 443),
        "uuid": unquote(uuid),
    }
    flow = q.get("flow")
    if flow:
        outbound["flow"] = flow

    if security in ("tls", "reality"):
        tls = {"enabled": True, "server_name": q.get("sni") or q.get("host") or host}
        fp = q.get("fp")
        if fp:
            tls["utls"] = {"enabled": True, "fingerprint": fp}
        if q.get("alpn"):
            tls["alpn"] = q["alpn"].split(",")
        if security == "reality":
            tls["reality"] = {"enabled": True, "public_key": q.get("pbk", ""), "short_id": q.get("sid", "")}
        outbound["tls"] = tls

    if net == "ws":
        path = q.get("path") or "/"
        max_early = 0
        if "ed=" in path:
            path, _, ed = path.partition("ed=")
            path = path.rstrip("?&")
            max_early = int(ed.split("&")[0] or 0)
        elif "ed=" in (u.query or ""):
            max_early = int(q.get("ed") or 0)
        ws = {"type": "ws", "path": path or "/"}
        hdrs = {}
        if q.get("host"):
            hdrs["Host"] = q["host"]
        if hdrs:
            ws["headers"] = hdrs
        if max_early:
            ws["max_early_data"] = max_early
            ws["early_data_header_name"] = "Sec-WebSocket-Protocol"
        outbound["transport"] = ws
    elif net == "grpc":
        outbound["transport"] = {"type": "grpc", "service_name": q.get("serviceName", "")}
    elif net not in ("tcp", ""):
        raise SystemExit("暂不支持传输类型：" + net)

    return {
        "log": {"level": "info", "timestamp": True},
        "inbounds": [
            {"type": "mixed", "tag": "mixed-in", "listen": "127.0.0.1", "listen_port": 1080},
        ],
        "outbounds": [outbound, {"type": "direct", "tag": "direct"}],
        "route": {"final": "proxy"},
    }


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else "config.json"
    cfg = build_config(get_link())
    with open(out, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    ob = cfg["outbounds"][0]
    print("sing-box config -> " + out + " | " + ob["server"] + ":" + str(ob["server_port"]) +
          " ws=" + str((ob.get("transport") or {}).get("path")) + " sni=" + str((ob.get("tls") or {}).get("server_name")))


if __name__ == "__main__":
    main()
