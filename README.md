# Auto Renew CoalByte

CoalByte 免费服务器自动续期。纯 HTTP 方案，**无浏览器 / 无 Turnstile / 无代理**。

## 原理

续期的本质是 `server_renewals.expires_at = 现在 + 5 天`。站点前端本身就是用公开的
Supabase anon key 直接读写这张表（RLS 允许改自己那一行），所以本方案绕开带
Cloudflare Turnstile 校验的 `/api/pelican/renew`，直接落库——不需要过盾、不需要浏览器、
不需要代理，GitHub Actions 里直连即可。

anon key 和 Supabase 地址是运行时从站点前端 JS bundle 里现抓的，站点更换也无需改代码。
（可用 `CB_SUPABASE_URL` / `CB_SUPABASE_KEY` 覆盖。）

## 配置

在 `Settings → Secrets and variables → Actions` 添加：

| Secret | 值 |
|---|---|
| `CB_SERVER_ID` | 详情页 `coalbyte.com/en/dashboard/server?id=` 后面那 8 位，如 `84fe891c` |
| `CB_EMAIL` | 注册邮箱 |
| `TG_BOT_TOKEN` | Telegram Bot Token（可选，留空不发通知） |
| `TG_CHAT_ID` | Telegram Chat ID（可选） |
| `CB_PROXY` | 可选代理，如 `http://host:port` 或 `socks5://host:port`；不填则直连 |

`GITHUB_TOKEN` 由 Actions 自动提供。可选兜底：`CB_SUPABASE_URL`、`CB_SUPABASE_KEY`、`CB_RENEWAL_DAYS`（默认 5）。

## 运行

- 自动：每 3 天 UTC 0 点（北京时间 8 点）
- 手动：Actions → `Auto Renew CoalByte` → `Run workflow`

本地：`CB_SERVER_ID=xxx CB_EMAIL=xxx python renew.py`（仅依赖标准库，Python 3.9+）

> 续期走直写数据库，会把到期时间直接设为「现在 + 5 天」。原 `/api/pelican/renew`
> 接口被 Cloudflare Turnstile 挡住，自动化无法稳定通过，故采用此等价方案。
