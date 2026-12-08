# CoalByte 自动续期（coalbyte.com）

这是独立于 bot-hosting 的另一套脚本，**不影响原来的 `app.py` / `renew.yml`**。

| 文件 | 作用 |
|---|---|
| `coalbyte_renew.py` | 主脚本 |
| `.github/workflows/coalbyte-renew.yml` | 定时工作流（每 6 小时） |

## Secrets

| Secret | 必填 | 说明 |
|---|---|---|
| `COALBYTE_EMAIL` | ✅ | CoalByte 登录邮箱 |
| `COALBYTE_PASSWORD` | ✅ | CoalByte 登录密码 |
| `COALBYTE_THRESHOLD` | ❌ | 剩余天数低于该值才续期，默认 `1` |
| `COALBYTE_SLUGS` | ❌ | 只处理指定服务器（identifier 或 name），逗号分隔 |
| `COALBYTE_PROXY` | ❌ | 住宅代理直通，格式 `http://user:pass@host:port`，配了就优先用它 |
| `TG_BOT_TOKEN` / `TG_CHAT_ID` | ❌ | Telegram 通知（与 bot-hosting 共用） |

## 站点机制（实测）

后端是 Supabase，登录态存在 localStorage 的 `sb-qkizsksiasriyrifkimk-auth-token`。

```
列表: GET /api/pelican/servers?email=<email>&username=<email>
续期: POST /api/pelican/renew
      {"serverId": "<identifier>", "email": "<email>",
       "serverType": "generic", "turnstileToken": "<token>"}
      Authorization: Bearer <supabase access_token>
```

- `serverId` 用服务器的 `identifier`（如 `84fe891c`），不是数字 id
- **续期规则是「到期时间 = 现在 + 5 天」，不是叠加**。
  剩余 4 天时续期只赚 1 小时，纯白续 → 所以阈值默认 1 天，剩余不足 24 小时才动手
- 详情页弹窗里有人机验证（Turnstile，sitekey `0x4AAAAAAGUbJl92hTCCKCV2`），脚本自动点
- 服务端严格校验 token，没有有效 token 直接 403（"Automated renewals via scripts are prohibited"）

## 反广告拦截墙

站点靠广告盈利，检测到广告没加载就弹 `#cb-anti-adblock-root` 全屏墙并锁滚动，
自动化环境里广告必然加载不出来 → 面板点不动。

脚本的做法：**在路由层把广告请求 fulfill 成 200 + 空脚本 / 1px GIF**。
广告不显示，但站点检测到"加载成功"，不会触发墙。

> 注意不能用 `abort` 掉请求 —— 那样站点会判定 AdBlock，墙照样弹。

## 本地运行

```bash
pip install patchright requests

export COALBYTE_EMAIL="你的邮箱"
export COALBYTE_PASSWORD="你的密码"

python coalbyte_renew.py --list     # 只看状态
python coalbyte_renew.py            # 按阈值自动续期
python coalbyte_renew.py --force    # 忽略阈值直接续
```

## 踩坑记录（重要）

1. **必须用 subprocess 起浏览器 + CDP 接管**，不能用 `launch_persistent_context`：
   Playwright 会自己加 `--disable-features=...`，同名的 flag 后者生效，
   把关闭跟踪防护的参数顶掉了，Edge 的 Tracking Prevention 会拦住
   `challenges.cloudflare.com` 的 storage → Turnstile 永远不出 token。
2. **Turnstile 复选框在跨域 iframe + shadow DOM 里**，
   `querySelectorAll('iframe')` 穿不透，鼠标坐标点击经常落空，
   要用 `page.frame_locator(...)` 点 `input[type=checkbox]` / `label`。
3. **patchright 的 `page.evaluate` 跑在隔离世界**，看不到页面 `window` 变量，
   别用 `window.xxx` 判断注入是否成功，要看 DOM 副作用。
4. **CI 缓存 profile 后 `SingletonLock` 会让 Chrome 拒绝启动**
   （表现为"调试端口未就绪"），启动前要清掉。
5. **Windows 控制台是 cp1252**，打印中文会 UnicodeEncodeError，需强制 UTF-8。
6. `secrets` 不能写在 workflow 的 `if` 条件里，否则工作流非法、dispatch 报 422。
