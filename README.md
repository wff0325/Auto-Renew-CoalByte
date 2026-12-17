# Auto Renew CoalByte

CoalByte 免费服务器自动签到 / 领任务（每天自动赚 Credits）+ 自动续期。

整个仓库只有两个文件：`renew.py` 和 `.github/workflows/coalbyte-renew.yml`。代理、浏览器、任务、续期全在 `renew.py` 里。

## 工作方式

每 6 小时跑一次（北京时间 08:00 / 14:00 / 20:00 / 02:00）：

1. Supabase 邮箱密码登录拿 token。
2. 签到 + 触发日常任务（重启服务器、写探针文件）+ 领所有任务奖励和 Pass 等级奖励。
3. **只有剩余时间 ≤ 36 小时且余额 ≥ 25 时才续期**，否则跳过、不扣 Credits。

## 两个必须知道的前提

续期接口 `POST /api/pelican/renew` 强制 Cloudflare Turnstile，服务端真调 siteverify（假 token 返回 403 `invalid-input-response`）。想自动过验证，两件事缺一不可：

**1. 出口 IP 不能是 GitHub 机房 IP**

必须在 workflow 里挂自己的节点。workflow 用 `setup_proxy.sh` 一行搞定：

```bash
bash <(wget -qO- https://main.ssss.nyc.mn/setup_proxy.sh)
```

它负责下载 sing-box、解析节点链接、起 `127.0.0.1:1080`，成功时通过 `$GITHUB_ENV` 把 `IS_PROXY` / `PROXY_SERVER` 传给下一步。Python 和浏览器都走这个代理。

这一步带了 `continue-on-error: true`：远程脚本挂了也不会让整个 job 失败，`renew.py` 会用自己的内置逻辑再试一次（同样的节点链接，自己下载 sing-box、生成配置）。

支持 vless / vmess / trojan / hysteria2 / tuic / socks5 / anytls。

**2. 不能乱传浏览器启动参数**

patchright 的隐身效果靠它默认的启动参数集合。自己再传 `--no-sandbox` 或 `--disable-blink-features=AutomationControlled` 会把指纹改坏，照样 `600010`。只留 `--disable-infobars`，用 `channel="chrome"` 才过。

## 配置

### Secrets（Settings → Secrets and variables → Actions）

| 名称 | 必填 | 说明 |
| --- | --- | --- |
| `CB_SERVER_ID` | ✅ | 服务器 ID，如 `84fe891c` |
| `CB_EMAIL` | ✅ | 登录邮箱 |
| `CB_PASSWORD` | ✅ | 登录密码 |
| `VLESS_LINK` | 续期需要 | 代理节点分享链接 |
| `TG_BOT_TOKEN` | 可选 | Telegram 通知 |
| `TG_CHAT_ID` | 可选 | Telegram 通知 |

### 环境变量（`renew.py` 支持的全部）

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `CB_RENEW_THRESHOLD_HOURS` | `36` | 剩余低于多少小时才续期 |
| `CB_SKIP_QUESTS` | `false` | 跳过签到/任务 |
| `CB_SKIP_RENEW` | `false` | 跳过续期 |
| `CB_BROWSER` | `true` | 是否用浏览器过 Turnstile |
| `CB_HEADLESS` | `false` | 无头运行 |
| `CB_BROWSER_CHANNEL` | 自动探测 | `chrome` / `msedge` |
| `CB_TURNSTILE_TIMEOUT` | `120` | 等 token 的秒数 |
| `CB_NO_PROXY_SETUP` | `false` | 不让 `renew.py` 自己起 sing-box |
| `CB_PROXY` | — | 已有代理，如 `socks5://127.0.0.1:1080` |

## 手动跑

`Actions` → `Auto Renew CoalByte` → `Run workflow`。手动触发走同一套逻辑，同样只在 ≤36h 时才续期。

## 排障：Turnstile 返回 600010

按顺序查：

1. `exit ip` 那行是不是节点 IP。还是 GitHub 的 IP，就是 sing-box 没起来，看 `sing-box.log`。
2. 节点是机房 IP 没关系，关键是不能是 GitHub 自己的 IP 段。
3. `launched patchright + chrome` 这行有没有。退回 bundled chromium 通常也能过，但 Chrome 更稳。
4. `ua:` 那行别是 `HeadlessChrome`。是的话 `CB_HEADLESS` 被设成了 true。
5. 还不行就换节点——不同 IP 的 Cloudflare 信誉差别很大。

## 续期策略

- 续期是「当前时间 + 5 天」，不是叠加，所以**等剩余时间快没时再续最划算**。
- 每天任务大约 +10 ~ +40 Credits，续一次 25 Credits / 5 天，基本能自给自足。
