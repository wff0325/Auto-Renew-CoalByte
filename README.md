# Auto Renew CoalByte

CoalByte 服务器自动续期脚本。独立于 bot-hosting 项目。

## 文件
- `coalbyte_renew.py` — 主脚本（登录 / 读服务器 / 反广告墙 / Turnstile / 续期）
- `ci_proxy.py` — 把 `COALBYTE_VMESS` 转成 sing-box 本地代理配置（CI 用）
- `.github/workflows/coalbyte-renew.yml` — GitHub Actions（每 6 小时 + 手动触发）
- `COALBYTE.md` — 机制说明与踩坑记录

## Secrets
| Secret | 说明 |
|---|---|
| `COALBYTE_EMAIL` / `COALBYTE_PASSWORD` | 账号 |
| `COALBYTE_VMESS` | vmess 节点（本地能过 Turnstile 的那个出口） |
| `COALBYTE_THRESHOLD` | 剩余天数阈值，默认 1（站点规则是「现在+5天」，别设太大） |
| `COALBYTE_SLUGS` | 只处理指定服务器，逗号分隔，留空=全部 |
| `TG_BOT_TOKEN` / `TG_CHAT_ID` | Telegram 通知（可选） |

## 运行
手动：Actions → `Auto Renew CoalByte` → `Run workflow`（可勾 force 强制续期）。
本地：`python coalbyte_renew.py`（需先配好上面的环境变量）。

> 站点续期规则是「到期 = 现在 + 5 天」，不是叠加，所以提前续等于白续。
