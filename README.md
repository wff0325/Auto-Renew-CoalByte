# Auto Renew CoalByte

CoalByte 免费服务器自动签到 / 领任务（每天自动赚 Credits）+ 续期。

## 结论先说（2026-12 实测）

- 现在续期只能走官方接口 `POST /api/pelican/renew`：**每次扣 25 Credits，把到期时间设为「当前时间 + 5 天」**（不是叠加），并且**强制 Cloudflare Turnstile 人机校验**（服务端调用 siteverify，假 token 返回 403 `invalid-input-response`）。
- 旧版直写 Supabase 表的路子已彻底失效：表改名为 `server_renewals_2`，而且站点接口不读这张表，写进去到期时间也不变。
- Turnstile 能不能过**取决于出口 IP**：GitHub Actions / 数据中心 IP 一律 `600010`；**本机家宽 IP + Patchright 隐身 Chromium 实测可以过并成功续期**。所以自动续期放在本机跑（见下一节）。

## 推荐：本机运行（任务 + 自动续期，全自动）

续期接口强制 Cloudflare Turnstile：**GitHub Actions 的机房 IP 会被判 bot（600010）**，本机家宽 IP + `patchright` 隐身浏览器可以正常过（已实测续期成功：`+5 天 / 25 Credits`）。

### 一键配置（Windows）

```powershell
cd D:\xiangmu\Auto-Renew-CoalByte
npm install patchright
npx patchright install chromium
node run_local.js --quests-only     # 先测任务（不动续期）
node run_local.js --token-only      # 测 Turnstile 能不能过
node run_local.js --force           # 测真续期（会扣 25 Credits）
install_schedule.bat                # 注册每天 09:00 自动跑（建议管理员运行）
```

`run_local.js` 会：登录 → 签到 → 重启服务器触发 `daily_console_pulse` → 写探针文件触发 `daily_file_work` → 领所有奖励 → 剩余 ≤ `CB_RENEW_THRESHOLD_HOURS`（默认 **72** 小时）且余额 ≥ 25 时自动过 Turnstile 续期 +5 天。日志在 `logs/coalbyte-YYYY-MM-DD.log`。

可用环境变量：`CB_EMAIL`、`CB_PASSWORD`、`CB_SERVER_ID`、`CB_RENEW_THRESHOLD_HOURS`、`CB_TG_BOT_TOKEN` / `CB_TG_CHAT_ID`（Telegram 通知）。

注意：到阈值时若机器关着/睡着的，续期会顺延到下次开机运行；阈值 72h 给了 3 天缓冲，正常每天开一次机就够。

## 青龙面板脚本（只做任务，不续期）

青龙脚本（Node.js，纯内置模块，无第三方依赖，账号参数已内置在脚本里），单独提供给用户，未放在仓库中。

每天自动完成：

1. 邮箱密码登录（Supabase `token?grant_type=password`）
2. 每日签到 `POST /api/quests/claim {"action":"checkin"}`（7 天循环，第 7 天 +20）
3. `daily_console_pulse`：`POST /api/pelican/power {"signal":"restart"}` 重启服务器触发（+3，服务器会离线约 30–60 秒后自动恢复）
4. `daily_file_work`：`POST /api/pelican/files` 写探针文件 `/.coalbyte_quest_probe.txt` 触发（+3）
5. 领取所有 `claimable` 任务奖励（含 `daily_ad_combo` +5、`daily_super_bonus` +8，在 Telegram 里看完广告后下次运行自动领）
6. 领取 CoalByte Pass 所有可领等级奖励（+10 / +12 等）
7. 查询续期状态：剩余 ≤ 36 小时时在日志 / Telegram 里提醒你「去网页手动续期」

### 青龙配置

脚本里已填好 `EMAIL / PASSWORD / SERVER_ID`，复制到青龙即可直接运行，不需要配环境变量。以下为可选覆盖项：

| 变量 | 必填 | 说明 |
|---|---|---|
| `CB_EMAIL` / `CB_PASSWORD` / `CB_SERVER_ID` | — | 覆盖脚本内置的账号参数（服务器 ID 即 `84fe891c`，后台 URL `?id=` 后面那串） |
| `CB_SKIP_RESTART` | — | `true` 时不重启服务器（跳过 `daily_console_pulse`，少拿 3 Credits） |
| `CB_SKIP_FILE` | — | `true` 时不写探针文件 |
| `CB_REMIND_HOURS` | — | 剩余低于多少小时提醒续期，默认 `36` |
| `CB_TG_BOT_TOKEN` / `CB_TG_CHAT_ID` | — | 可选，Telegram 通知（也认 `TG_BOT_TOKEN` / `TG_CHAT_ID`） |

青龙 `定时任务` 新建：

- 名称：`CoalByte 每日任务`
- 命令/脚本：把 `coalbyte_daily.js` 放到青龙 `scripts` 目录下，任务填 `task coalbyte_daily.js` 或直接 `node /ql/scripts/coalbyte_daily.js`（视青龙版本）
- 定时规则：`15 8 * * *`（每天北京时间 08:15，UTC 00:15，每日任务已重置）

## GitHub Actions（原方案，仍在仓库里）

- 定时每 6 小时跑一次 `renew.py`：只做签到/任务（`CB_SKIP_RENEW=true`，不碰 Turnstile）。
- 手动 `Run workflow` 勾选 `force_renew` 才会尝试续期；Cloudflare 对 GitHub 机房 IP 一律判 bot（600010），**这条路走不通**，续期请用上面的本机方案。
- Turnstile 渲染逻辑已修好（Patchright 隔离世界里 `window.turnstile` 不可见，改为用真实 `<script>` 注入主世界 + DOM 传 token），换到能过验证的 IP 后同一份代码就能用。
- 需要的 Secrets：`CB_SERVER_ID`、`CB_EMAIL`、`CB_PASSWORD`、可选 `TG_BOT_TOKEN`、`TG_CHAT_ID`、`NODE_LINK`。

## 续期策略（为什么手动点一下就够）

- 续期是「当前时间 + 5 天」，所以**等剩余时间快没时再续**最划算（默认提醒阈值 36 小时）。
- 余额很经花：每天任务大约 +10 ~ +40 Credits（签到 + 三个日常 + Pass 等级奖励 + 广告），而续一次只要 25 Credits / 5 天，基本能自给自足。
- 步骤：收到提醒（或打开 `https://coalbyte.com/en/dashboard/server`）→ 点 Renew → 过一下 Turnstile → 确认扣 25 Credits，到期时间变成此刻 +5 天。
