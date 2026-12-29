# Auto Renew CoalByte

CoalByte 免费服务器自动签到 / 领任务（每天自动赚 Credits）+ 自动续期。

仓库文件：`renew.py`（任务 + 续期 + 过盾）、`setup_proxy.ps1`（本地 sing-box 代理）、`.github/workflows/coalbyte-renew.yml`（Actions 流程）。

## 工作方式

每 6 小时跑一次（北京时间 08:00 / 14:00 / 20:00 / 02:00）：

1. Supabase 邮箱密码登录拿 token。
2. 签到 + 触发日常任务（重启服务器、写探针文件）+ 领所有任务奖励和 Pass 等级奖励。
3. **只有剩余时间 ≤ 36 小时且余额 ≥ 25 时才续期**，否则跳过、不扣 Credits。

## 过盾逻辑（Turnstile）

续期接口 `POST /api/pelican/renew` 强制 Cloudflare Turnstile，服务端真调 siteverify（假 token 返回 403 `invalid-input-response`）。过盾沿用 [katabump-Renewal](https://github.com/wff0325/katabump-Renewal) 的做法，主引擎是 **SeleniumBase UC**，Patchright 保留为兜底：

1. **出口 IP 不能是 GitHub 机房 IP**：workflow 先跑本地 `setup_proxy.ps1`（不再从远程 `wget | bash` 拉脚本），它下载 sing-box、解析节点链接、起 `127.0.0.1:1080`，并通过 `$GITHUB_ENV` 把 `IS_PROXY` / `PROXY_SERVER` 传给 `renew.py`。Python API 和浏览器都走这个代理。
2. **SeleniumBase UC 过盾**（`get_turnstile_token_sb`）：
   - `SB(uc=True, headless=False, proxy=...)` 启动真 Chrome；
   - `uc_open_with_reconnect(BASE + "/en", reconnect_time=8)`：页面加载期间断开 chromedriver 的 CDP 连接，避开 Cloudflare 的自动化检测；
   - 等页面盾放行（标题/正文不再是 `Just a moment`，期间会尝试 `uc_gui_click_captcha`）；
   - 在主世界用站点同款 sitekey（`0x4AAAAAAGUbJl92hTccKCV2`，运行时从 bundle 自动抓）渲染独立 Turnstile 组件，回调把 token 写进 DOM；
   - 展开被 `overflow:hidden` 裁剪的 iframe，用 `uc_gui_click_x_y` 走 pyautogui **物理鼠标点击**复选框（失败再试 `uc_gui_click_captcha`）；
   - 轮询 token，3 轮重试，每轮截图 `turnstile_failed.png`。
3. **Patchright 兜底**（`get_turnstile_token_patchright`）：原逻辑保留。`CB_SHIELD_ENGINE=auto` 时 SeleniumBase 失败自动回退；也可以强制 `seleniumbase` 或 `patchright`。Patchright 不能乱传启动参数：只留 `--disable-infobars`，多传 `--no-sandbox` / `--disable-blink-features=AutomationControlled` 会把指纹改坏照样 `600010`。

## 配置

### Secrets（Settings → Secrets and variables → Actions）

| 名称 | 必填 | 说明 |
| --- | --- | --- |
| `CB_SERVER_ID` | ✅ | 服务器 ID |
| `CB_EMAIL` | ✅ | 登录邮箱 |
| `CB_PASSWORD` | ✅ | 登录密码 |
| `NODE_LINK`（或 `VLESS_LINK`） | 续期需要 | 代理节点分享链接，两个名字任配一个 |
| `TG_BOT_TOKEN` | 可选 | Telegram 通知 |
| `TG_CHAT_ID` | 可选 | Telegram 通知 |

### 环境变量（`renew.py` 支持的全部）

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `CB_RENEW_THRESHOLD_HOURS` | `36` | 剩余低于多少小时才续期 |
| `CB_SKIP_QUESTS` | `false` | 跳过签到/任务 |
| `CB_SKIP_RENEW` | `false` | 跳过续期 |
| `CB_BROWSER` | `true` | 是否用浏览器过 Turnstile |
| `CB_HEADLESS` | `false` | 无头运行（过盾建议保持 false） |
| `CB_BROWSER_CHANNEL` | 自动探测 | Patchright 用的浏览器：`chrome` / `msedge` |
| `CB_SHIELD_ENGINE` | `auto` | 过盾引擎：`auto`（SeleniumBase 优先，失败回退 Patchright）/ `seleniumbase` / `patchright` |
| `CB_TURNSTILE_TIMEOUT` | `120` | 等 token 的秒数（workflow 里设 180） |
| `CB_TURNSTILE_SITEKEY` | 自动抓取 | 覆盖站点 sitekey |
| `CB_NO_PROXY_SETUP` | `false` | 不让 `renew.py` 自己起 sing-box |
| `CB_PROXY` | — | 已有代理，如 `socks5://127.0.0.1:1080` |

代理节点支持 vless / vmess / trojan / hysteria2 / tuic / socks5 / anytls，`setup_proxy.ps1` 和 `renew.py` 内置逻辑都认。

## 手动跑

`Actions` → `Auto Renew CoalByte` → `Run workflow`。手动触发走同一套逻辑，同样只在 ≤36h 时才续期。

## 排障

1. `exit ip` 那行是不是节点 IP。还是 GitHub 的 IP，就是 sing-box 没起来，看 `sing-box.log`。
2. 日志里 `shield=seleniumbase` 有没有出现。没有就是 seleniumbase 没装上，回退了 `shield=patchright`。
3. `ua:` 那行别是 `HeadlessChrome`。是的话 `CB_HEADLESS` 被设成了 true。
4. `turnstile state:` 显示 `err` 看后面的错误码：`600010` 基本是 IP 信誉或自动化环境问题，换节点或确认 `CB_HEADLESS=false`。
5. SeleniumBase 三轮都失败会自动回退 Patchright；想只跑一种就设 `CB_SHIELD_ENGINE=seleniumbase` 或 `patchright`。
6. 还不行就换节点——不同 IP 的 Cloudflare 信誉差别很大。

## 续期策略

- 续期是「当前时间 + 5 天」，不是叠加，所以**等剩余时间快没时再续最划算**。
- 每天任务大约 +10 ~ +40 Credits，续一次 25 Credits / 5 天，基本能自给自足。
