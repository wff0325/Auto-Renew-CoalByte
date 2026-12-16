# Auto Renew CoalByte

CoalByte 免费服务器自动续期 + 自动签到 / 领任务。

## 为什么旧版失效了

1. 旧版直写 Supabase 表 `server_renewals`，站点已改表（`server_renewals` → `server_renewals_2`），旧表直接 `404`。
2. 更关键：现在续期走官方接口 `POST /api/pelican/renew`，每次 **+5 天、扣 25 Credits**，并强制 **Cloudflare Turnstile** 人机校验。
   实测直写 `server_renewals_2` 虽然返回 200，但站点接口 `/api/pelican/server`、`/api/pelican/renew` 读到的到期时间不变，**直写数据库已无法真正续期**。

## 现在的方案

`renew.py` 用**邮箱 + 密码**登录 Supabase（拿到 `access_token`），全程走官方 API：

### 1) 自动签到 / 任务（每次运行都做）

- 每日签到：`POST /api/quests/claim {"action":"checkin"}`（7 天循环，第 7 天 +20）
- `daily_console_pulse`：`POST /api/pelican/power {"signal":"restart"}` 重启服务器触发，然后领取 +3
- `daily_file_work`：`POST /api/pelican/files` 写探针文件 `/.coalbyte_quest_probe.txt` 触发，然后领取 +3
- 领取所有 `claimable` 的任务奖励（含 Telegram 广告任务 `daily_ad_combo` +5、`daily_super_bonus` +8，你在 TG Mini App 看完广告后脚本会自动领）
- 自动领取 CoalByte Pass 所有可领等级奖励（XP 来自签到 + 任务）

### 2) 续期（剩余时间 ≤ 阈值且余额 ≥ 25 时）

- 默认阈值 `CB_RENEW_THRESHOLD_HOURS=36`（剩余 36 小时内才续，避免提前续期浪费剩余天数）
- 用 **Patchright**（隐身 Chromium，`xvfb-run` 有头模式）打开 `coalbyte.com`，渲染站点同款 Turnstile（sitekey 运行时从站点 bundle 抓取），拿到 token
- `POST /api/pelican/renew` 带上 `Authorization: Bearer <access_token>` + `turnstileToken` 完成续期（+5 天 / 25 Credits）
- 续期后再次查询 `/api/pelican/renew` 确认到期时间

### 3) Telegram 通知（可选）

每次运行把「签到/任务收益、余额、续期结果、到期时间」发到 TG。

## 配置

在 `Settings → Secrets and variables → Actions` 添加：

| Secret | 值 |
|---|---|
| `CB_SERVER_ID` | 详情页 `coalbyte.com/en/dashboard/server?id=` 后面那 8 位，如 `84fe891c` |
| `CB_EMAIL` | 注册邮箱 |
| `CB_PASSWORD` | 账号密码 |
| `TG_BOT_TOKEN` | Telegram Bot Token（可选，留空不发通知） |
| `TG_CHAT_ID` | Telegram Chat ID（可选） |
| `NODE_LINK` | 可选节点（bot-hosting 同款），setup_proxy.sh 起本地代理；不填则直连 |

可选变量（`Settings → Variables` 或环境变量）：

| 变量 | 默认 | 说明 |
|---|---|---|
| `CB_RENEW_THRESHOLD_HOURS` | `36` | 剩余低于多少小时才续期 |
| `CB_SKIP_QUESTS` | `false` | 跳过任务 |
| `CB_SKIP_RENEW` | `false` | 跳过续期 |
| `CB_BROWSER` | `true` | `false` 时不启动浏览器（无法过 Turnstile） |
| `CB_HEADLESS` | `false` | `true` 时无头运行（建议配合 xvfb 保持 `false`） |
| `CB_TURNSTILE_SITEKEY` | 自动抓取 | 覆盖 Turnstile sitekey |
| `CB_SUPABASE_URL` / `CB_SUPABASE_KEY` | 自动抓取 | 覆盖 Supabase 配置 |
| `CB_REFRESH_TOKEN` | — | 不想用密码时可填 Supabase refresh token 代替 `CB_PASSWORD` |

## 运行

- 自动：每 6 小时一次（UTC 0/6/12/18 点）
- 手动：Actions → `Auto Renew CoalByte` → `Run workflow`

本地：

```bash
CB_SERVER_ID=84fe891c CB_EMAIL=xxx CB_PASSWORD=xxx python renew.py
```

依赖：`PySocks`、`patchright`（`python -m patchright install chromium`）。没有浏览器环境时加 `CB_SKIP_RENEW=true` 只跑签到任务。
