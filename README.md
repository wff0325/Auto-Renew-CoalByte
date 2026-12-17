# Auto Renew CoalByte

CoalByte 免费服务器自动签到 / 领任务（每天自动赚 Credits）+ 续期。

## 结论先说（2026-12 实测）

- 现在续期只能走官方接口 `POST /api/pelican/renew`：**每次扣 25 Credits，把到期时间设为「当前时间 + 5 天」**（不是叠加），并且**强制 Cloudflare Turnstile 人机校验**（服务端调用 siteverify，假 token 返回 403 `invalid-input-response`）。
- 旧版直写 Supabase 表的路子已彻底失效：表改名为 `server_renewals_2`，而且站点接口不读这张表，写进去到期时间也不变。
- Turnstile 是给「真人点按钮」用的：自动化浏览器（含 Patchright / 指纹浏览器）实测报 `600010`。**所以推荐方案是：脚本每天自动做任务攒 Credits，到期前脚本提醒，你自己到网页点一下续期（约 2 秒）。**

## 推荐：青龙面板脚本（每天自动做任务）

脚本：[`qinglong/coalbyte_daily.js`](qinglong/coalbyte_daily.js)（Node.js，纯内置模块，无第三方依赖）

每天自动完成：

1. 邮箱密码登录（Supabase `token?grant_type=password`）
2. 每日签到 `POST /api/quests/claim {"action":"checkin"}`（7 天循环，第 7 天 +20）
3. `daily_console_pulse`：`POST /api/pelican/power {"signal":"restart"}` 重启服务器触发（+3，服务器会离线约 30–60 秒后自动恢复）
4. `daily_file_work`：`POST /api/pelican/files` 写探针文件 `/.coalbyte_quest_probe.txt` 触发（+3）
5. 领取所有 `claimable` 任务奖励（含 `daily_ad_combo` +5、`daily_super_bonus` +8，在 Telegram 里看完广告后下次运行自动领）
6. 领取 CoalByte Pass 所有可领等级奖励（+10 / +12 等）
7. 查询续期状态：剩余 ≤ 36 小时时在日志 / Telegram 里提醒你「去网页手动续期」

### 青龙配置

在青龙面板 `环境变量` 添加：

| 变量 | 必填 | 说明 |
|---|---|---|
| `CB_EMAIL` | ✅ | CoalByte 登录邮箱 |
| `CB_PASSWORD` | ✅ | CoalByte 登录密码 |
| `CB_SERVER_ID` | ✅ | 服务器标识，如 `84fe891c`（后台 URL `?id=` 后面那串） |
| `CB_SKIP_RESTART` | — | `true` 时不重启服务器（跳过 `daily_console_pulse`，少拿 3 Credits） |
| `CB_SKIP_FILE` | — | `true` 时不写探针文件 |
| `CB_REMIND_HOURS` | — | 剩余低于多少小时提醒续期，默认 `36` |
| `CB_TG_BOT_TOKEN` / `CB_TG_CHAT_ID` | — | 可选，Telegram 通知（也认 `TG_BOT_TOKEN` / `TG_CHAT_ID`） |

青龙 `定时任务` 新建：

- 名称：`CoalByte 每日任务`
- 命令/脚本：把 `coalbyte_daily.js` 放到青龙 `scripts` 目录下，任务填 `task coalbyte_daily.js` 或直接 `node /ql/scripts/coalbyte_daily.js`（视青龙版本）
- 定时规则：`15 8 * * *`（每天北京时间 08:15，UTC 00:15，每日任务已重置）

本地测试：

```bash
CB_EMAIL=you@example.com CB_PASSWORD=xxx CB_SERVER_ID=84fe891c node qinglong/coalbyte_daily.js
```

## GitHub Actions（原方案，仍在仓库里）

- 定时每 6 小时跑一次 `renew.py`：只做签到/任务（`CB_SKIP_RENEW=true`，不碰 Turnstile）。
- 手动 `Run workflow` 勾选 `force_renew` 才会尝试 Patchright 过 Turnstile 续期；Cloudflare 对数据中心 IP / 自动化浏览器基本都会拦（600010），失败会在日志与 TG 里提示。
- 需要的 Secrets：`CB_SERVER_ID`、`CB_EMAIL`、`CB_PASSWORD`、可选 `TG_BOT_TOKEN`、`TG_CHAT_ID`、`NODE_LINK`。

## 续期策略（为什么手动点一下就够）

- 续期是「当前时间 + 5 天」，所以**等剩余时间快没时再续**最划算（默认提醒阈值 36 小时）。
- 余额很经花：每天任务大约 +10 ~ +40 Credits（签到 + 三个日常 + Pass 等级奖励 + 广告），而续一次只要 25 Credits / 5 天，基本能自给自足。
- 步骤：收到提醒（或打开 `https://coalbyte.com/en/dashboard/server`）→ 点 Renew → 过一下 Turnstile → 确认扣 25 Credits，到期时间变成此刻 +5 天。
