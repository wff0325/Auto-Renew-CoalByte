# -*- coding: utf-8 -*-
"""把 COALBYTE_VMESS (vmess://...) 转成 sing-box 配置，供 CI 起本地代理。

只在 GitHub Actions 里用；不改动原有 bot-hosting 的任何文件。
"""
import base64
import json
import os
import sys

# Windows runner 控制台是 cp1252，中文日志会直接崩 → 强制 UTF-8
for _s in (sys.stdout, sys.stderr):
    try:
        if (_s.encoding or "").lower().replace("-", "") != "utf8":
            _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def main():
    link = (os.environ.get("COALBYTE_VMESS") or "").strip()
    if not link.startswith("vmess://"):
        print("COALBYTE_VMESS 未配置或不是 vmess 链接")
        return 1

    b64 = link.split("//", 1)[1]
    b64 += "=" * (-len(b64) % 4)
    n = json.loads(base64.b64decode(b64).decode("utf-8"))

    host = n.get("host") or n.get("add")
    cfg = {
        "log": {"level": "warn"},
        "inbounds": [{
            "type": "mixed",
            "tag": "mixed-in",
            "listen": "127.0.0.1",
            "listen_port": 1080,
            "tcp": True,
            "udp": True,
        }],
        # sing-box 1.13+ 把 sniff 从 inbound 字段挪到 route action
        "route": {
            "rules": [{"inbound": "mixed-in", "action": "sniff"}],
        },
        "outbounds": [{
            "type": "vmess",
            "tag": "proxy",
            "server": n["add"],
            "server_port": int(n["port"]),
            "uuid": n["id"],
            "alter_id": int(n.get("aid") or 0),
            "security": n.get("scy") or "auto",
            "transport": {
                "type": "ws",
                "path": n.get("path") or "/",
                "headers": {"Host": host},
            },
            "tls": {
                "enabled": True,
                "server_name": n.get("sni") or host,
            },
        }],
    }
    with open("sing-box-config.json", "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    print("sing-box 配置已生成: %s:%s (sni=%s)" %
          (n["add"], n["port"], n.get("sni") or host))
    return 0


if __name__ == "__main__":
    sys.exit(main())
