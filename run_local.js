#!/usr/bin/env node
/**
 * CoalByte 本机自动任务 + 自动续期（Windows / macOS / Linux 通用，Node 14+）
 *
 * 账号：读 config.local.json（{email,password,serverId}）或环境变量 CB_EMAIL / CB_PASSWORD / CB_SERVER_ID
 *
 * 为什么在本机跑：续期接口强制 Cloudflare Turnstile，GitHub Actions 的机房 IP
 * 会被判定为 bot（错误码 600010），家宽 IP 用 patchright 隐身浏览器可以正常过。
 *
 * 功能：
 *   1. 邮箱密码登录
 *   2. 每日签到 + 触发 daily_console_pulse / daily_file_work + 领取所有奖励
 *   3. 剩余时间 <= CB_RENEW_THRESHOLD_HOURS（默认 72 小时）且余额 >= 25 时，
 *      用 patchright 隐身 Chromium 过 Turnstile 并调用 /api/pelican/renew（+5 天 / 25 Credits）
 *   4. 日志写 logs/coalbyte-YYYY-MM-DD.log，可选 Telegram 通知
 *
 * 用法：
 *   node run_local.js               正常跑（剩余 <= 阈值才续期）
 *   node run_local.js --force       强制续期（测试用）
 *   node run_local.js --quests-only 只做任务，不续期
 *   node run_local.js --token-only  只测 Turnstile 能不能过
 *
 * 定时：双击 install_schedule.bat 注册 Windows 计划任务（每天 09:00），见 README。
 */
'use strict';

const fs = require('fs');
const path = require('path');
const https = require('https');
const { URL } = require('url');

const ROOT = __dirname;
const LOG_DIR = path.join(ROOT, 'logs');

// ======== 账号参数 ========
// 优先读环境变量，其次读同目录的 config.local.json（里面放账号密码，别提交到仓库）：
//   { "email": "xxx@xxx", "password": "xxx", "serverId": "84fe891c" }
let CONF = {};
try { CONF = JSON.parse(fs.readFileSync(path.join(__dirname, 'config.local.json'), 'utf8')); } catch (e) {}
const EMAIL = (process.env.CB_EMAIL || CONF.email || '').trim();
const PASSWORD = process.env.CB_PASSWORD || CONF.password || '';
const SERVER_ID = (process.env.CB_SERVER_ID || CONF.serverId || '').trim();
// =========================

const BASE = 'https://coalbyte.com';
const SB_URL = 'https://qkizsksiasriyrifkimk.supabase.co';
const SB_KEY = 'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6InFraXpza3NpYXNyaXlyaWZraW1rIiwicm9sZSI6ImFub24iLCJpYXQiOjE3ODc1MDM3NjEsImV4cCI6MjEwMzA3OTc2MX0.hJSzbl1YtMiaSQr0lKc5pS-ey6eomF9nirpPfZF9qLc';
const SITEKEY = (process.env.CB_TURNSTILE_SITEKEY || '0x4AAAAAAGUbJl92hTccKCV2').trim();
const THRESHOLD_HOURS = Number(process.env.CB_RENEW_THRESHOLD_HOURS || '72');
const TG_TOKEN = process.env.CB_TG_BOT_TOKEN || process.env.TG_BOT_TOKEN || '';
const TG_CHAT = process.env.CB_TG_CHAT_ID || process.env.TG_CHAT_ID || '';
const UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36';

const argv = process.argv.slice(2);
const FORCE = argv.includes('--force');
const QUESTS_ONLY = argv.includes('--quests-only');
const NO_BROWSER = argv.includes('--no-browser') || QUESTS_ONLY;
const TOKEN_ONLY = argv.includes('--token-only');

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ---------------- logging ----------------
function log(...args) {
  const line = '[' + new Date().toLocaleString('zh-CN', { hour12: false }) + '] ' + args.join(' ');
  console.log(line);
  try {
    if (!fs.existsSync(LOG_DIR)) fs.mkdirSync(LOG_DIR, { recursive: true });
    const d = new Date();
    const name = 'coalbyte-' + d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0') + '.log';
    fs.appendFileSync(path.join(LOG_DIR, name), line + '\n', 'utf8');
  } catch (e) {}
}

// ---------------- http ----------------
function request(url, opts = {}) {
  const { method = 'GET', headers = {}, body = null, timeout = 30000 } = opts;
  return new Promise((resolve, reject) => {
    let u;
    try { u = new URL(url); } catch (e) { return reject(e); }
    const data = body == null ? null : Buffer.from(typeof body === 'string' ? body : JSON.stringify(body));
    const req = https.request({
      protocol: u.protocol, hostname: u.hostname, port: u.port || 443,
      path: u.pathname + u.search, method,
      headers: {
        'User-Agent': UA, Accept: '*/*', 'Accept-Language': 'en-US,en;q=0.9',
        ...(data ? { 'Content-Type': 'application/json', 'Content-Length': data.length } : {}),
        ...headers,
      },
    }, (res) => {
      const chunks = [];
      res.on('data', (c) => chunks.push(c));
      res.on('end', () => {
        const text = Buffer.concat(chunks).toString('utf8');
        let json = null;
        try { json = text ? JSON.parse(text) : {}; } catch (e) {}
        resolve({ status: res.statusCode, json, text });
      });
    });
    req.setTimeout(timeout, () => req.destroy(new Error('timeout')));
    req.on('error', reject);
    if (data) req.write(data);
    req.end();
  });
}

const authHeaders = (tok) => ({ Authorization: 'Bearer ' + tok, 'X-CoalByte-Lang': 'en' });

async function login() {
  const r = await request(SB_URL + '/auth/v1/token?grant_type=password', {
    method: 'POST', headers: { apikey: SB_KEY, Authorization: 'Bearer ' + SB_KEY },
    body: { email: EMAIL, password: PASSWORD },
  });
  if (r.status !== 200 || !r.json || !r.json.access_token) throw new Error('登录失败 HTTP ' + r.status + ' ' + r.text.slice(0, 200));
  log('login ok user=' + ((r.json.user || {}).id || ''));
  return r.json.access_token;
}

async function getQuests(tok) {
  const r = await request(BASE + '/api/quests/status', { headers: authHeaders(tok) });
  if (r.status !== 200 || !r.json || !r.json.success) throw new Error('查询任务失败 HTTP ' + r.status + ' ' + r.text.slice(0, 200));
  return r.json;
}

async function claim(tok, action, id) {
  const body = { action };
  if (id != null) body.id = id;
  const r = await request(BASE + '/api/quests/claim', { method: 'POST', headers: authHeaders(tok), body });
  return { ok: r.status === 200 && r.json && r.json.success, status: r.status, j: r.json };
}

async function renewStatus() {
  const r = await request(BASE + '/api/pelican/renew?serverId=' + encodeURIComponent(SERVER_ID) + '&email=' + encodeURIComponent(EMAIL));
  return (r.status === 200 && r.json) ? r.json : {};
}

async function serverStatus() {
  const r = await request(BASE + '/api/pelican/server?id=' + encodeURIComponent(SERVER_ID));
  return (r.status === 200 && r.json && r.json.server && r.json.server.status) || 'unknown';
}

async function tgSend(text) {
  if (!TG_TOKEN || !TG_CHAT) return;
  try { await request('https://api.telegram.org/bot' + TG_TOKEN + '/sendMessage', { method: 'POST', body: { chat_id: TG_CHAT, text, disable_web_page_preview: true }, timeout: 20000 }); }
  catch (e) { log('tg send failed: ' + e.message); }
}

function fmtBj(iso) {
  try { return new Date(iso).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false }); }
  catch (e) { return String(iso || ''); }
}

// ---------------- quests ----------------
async function runQuests(tok) {
  const out = { checkin: null, claimed: [], gained: 0, before: 0, after: 0, errors: [] };
  let st = await getQuests(tok);
  out.before = Number(st.balance || 0);
  log('quests: balance=' + st.balance + ' xp=' + ((st.battlepass || {}).xp));

  if (!(st.checkin || {}).checked_in_today) {
    const r = await claim(tok, 'checkin');
    if (r.ok) { const g = Number(r.j.credits_awarded || 0); out.checkin = g; out.gained += g; log('  checkin +' + g + ' (streak ' + r.j.streak + ')'); }
    else { out.errors.push('checkin HTTP ' + r.status); log('  checkin failed HTTP ' + r.status); }
  } else log('  checkin: 今日已签 (streak ' + (st.checkin || {}).current_streak + ')');

  const q = {};
  for (const x of st.quests || []) q[x.id] = x;

  if (q.daily_console_pulse && !q.daily_console_pulse.claimed && !q.daily_console_pulse.completed) {
    log('  restart server (daily_console_pulse, 会短暂离线 30-60 秒)');
    const r = await request(BASE + '/api/pelican/power?email=' + encodeURIComponent(EMAIL), { method: 'POST', headers: { 'X-CoalByte-Lang': 'en' }, body: { id: SERVER_ID, signal: 'restart' } });
    log('  restart -> ' + r.status + ' ' + r.text.slice(0, 120));
    for (let i = 0; i < 12; i++) { await sleep(5000); if ((await serverStatus()) === 'online') { log('  server online'); break; } }
  }

  if (q.daily_file_work && !q.daily_file_work.claimed && !q.daily_file_work.completed) {
    const r = await request(BASE + '/api/pelican/files', {
      method: 'POST', headers: { 'X-CoalByte-Lang': 'en' },
      body: { id: SERVER_ID, action: 'write', file: '/.coalbyte_quest_probe.txt', content: 'probe ' + new Date().toISOString() + '\n' },
    });
    log('  file write -> ' + r.status + ' ' + r.text.slice(0, 100));
  }

  if (q.weekly_logs_share && !q.weekly_logs_share.claimed && !q.weekly_logs_share.completed) {
    const r = await request(BASE + '/api/logs/mclogs', { method: 'POST', headers: authHeaders(tok), body: { content: 'coalbyte log share ' + new Date().toISOString() + '\n' } });
    log('  log share -> ' + r.status + ' (站点接口未开放则忽略)');
  }

  for (let round = 0; round < 5; round++) {
    st = await getQuests(tok);
    const qs = (st.quests || []).filter((x) => x.claimable);
    const ts = ((st.battlepass || {}).tiers || []).filter((t) => t.claimable);
    if (!qs.length && !ts.length) break;
    for (const x of qs) {
      const r = await claim(tok, 'quest', x.id);
      if (r.ok) { const g = Number(r.j.credits_awarded || 0); out.claimed.push(x.id + ' +' + g); out.gained += g; log('  claim ' + x.id + ' +' + g); }
      else log('  claim ' + x.id + ' failed HTTP ' + r.status);
    }
    for (const t of ts) {
      const r = await claim(tok, 'tier', String(t.tier));
      if (r.ok) { const g = Number(r.j.credits_awarded || 0); out.claimed.push('pass tier ' + t.tier + ' +' + g); out.gained += g; log('  claim pass tier ' + t.tier + ' +' + g); }
      else log('  claim pass tier ' + t.tier + ' failed HTTP ' + r.status);
    }
  }

  st = await getQuests(tok);
  out.after = Number(st.balance || 0);
  const left = (st.quests || []).filter((x) => !x.claimed).map((x) => x.id + '(' + x.progress + '/' + x.target + ')');
  if (left.length) log('  未完成任务: ' + left.join(', '));
  log('quests done: +' + out.gained + '，余额 ' + out.before + ' -> ' + out.after);
  return out;
}

// ---------------- turnstile + renew ----------------
const TURNSTILE_JS = (sitekey) => {
  const mk = (id) => { let e = document.getElementById(id); if (!e) { e = document.createElement('div'); e.id = id; e.style.display = 'none'; document.body.appendChild(e); } return e; };
  mk('cb-ts-token'); mk('cb-ts-err'); mk('cb-ts-state');
  let host = document.getElementById('cb-ts-host');
  if (!host) { host = document.createElement('div'); host.id = 'cb-ts-host'; host.style.cssText = 'position:fixed;left:24px;bottom:24px;z-index:2147483647;'; document.body.appendChild(host); }
  const code = '(function(){'
    + "function set(id,v){var e=document.getElementById(id);if(e)e.textContent=String(v);}"
    + "function boot(){try{window.turnstile.render('#cb-ts-host',{sitekey:" + JSON.stringify(sitekey) + ",appearance:'always',theme:'dark',"
    + "callback:function(t){set('cb-ts-token',t);set('cb-ts-state','ok');},"
    + "'error-callback':function(e){set('cb-ts-err',e);set('cb-ts-state','err');},"
    + "'expired-callback':function(){set('cb-ts-token','');set('cb-ts-state','expired');}});set('cb-ts-state','rendered');}"
    + "catch(e){set('cb-ts-err',String(e));set('cb-ts-state','throw');}}"
    + "function waitApi(n){if(window.turnstile&&window.turnstile.render)return boot();if(n>200){set('cb-ts-err','api not ready');set('cb-ts-state','err');return;}setTimeout(function(){waitApi(n+1);},100);}"
    + "var s=document.createElement('script');s.src='https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit';"
    + "s.onload=function(){waitApi(0);};s.onerror=function(){set('cb-ts-err','script load failed');set('cb-ts-state','err');};"
    + "document.head.appendChild(s);})();";
  const sc = document.createElement('script'); sc.textContent = code; document.head.appendChild(sc);
};

async function getTurnstileToken(attempts = 3) {
  let chromium;
  try { ({ chromium } = require('patchright')); }
  catch (e) { throw new Error('未安装 patchright，请先在脚本目录执行：npm install patchright && npx patchright install chromium'); }

  let lastErr = '';
  for (let attempt = 1; attempt <= attempts; attempt++) {
    log('turnstile attempt ' + attempt + '/' + attempts);
    // 只留最小参数：patchright 的隐身效果靠它默认参数集合，
    // 自己再加 --no-sandbox / --disable-blink-features=AutomationControlled 会被 Turnstile 判成自动化（600010）。
    const browser = await chromium.launch({ headless: process.env.CB_HEADLESS === 'true', args: ['--disable-infobars'] });
    const ctx = await browser.newContext();
    const page = await ctx.newPage();
    try {
      await page.goto(BASE + '/en', { waitUntil: 'domcontentloaded', timeout: 60000 });
      await page.waitForTimeout(2000);
      await page.evaluate(TURNSTILE_JS, SITEKEY);
      const read = () => page.evaluate(() => { const g = (id) => { const e = document.getElementById(id); return e ? (e.textContent || '') : ''; }; return { token: g('cb-ts-token'), err: g('cb-ts-err'), st: g('cb-ts-state') }; });
      const deadline = Date.now() + 90000;
      let lastClick = 0, lastSt = '';
      while (Date.now() < deadline) {
        const s = await read();
        if (s.st && s.st !== lastSt) { log('  turnstile state: ' + s.st); lastSt = s.st; }
        if (s.token) { log('  token ok len=' + s.token.length); await browser.close(); return s.token; }
        if (s.err) { lastErr = 'turnstile error ' + s.err; log('  ' + lastErr); break; }
        if (Date.now() - lastClick > 5000) {
          lastClick = Date.now();
          try {
            const box = await page.locator('#cb-ts-host').boundingBox();
            if (box && box.width > 0) {
              const cx = box.x + 30, cy = box.y + box.height / 2;
              await page.mouse.move(cx - 35, cy - 12); await page.waitForTimeout(150);
              await page.mouse.move(cx, cy, { steps: 8 }); await page.waitForTimeout(150);
              await page.mouse.click(cx, cy);
              log('  clicked checkbox');
            }
          } catch (e) {}
        }
        await page.waitForTimeout(1000);
      }
      try { if (!fs.existsSync(LOG_DIR)) fs.mkdirSync(LOG_DIR, { recursive: true }); await page.screenshot({ path: path.join(LOG_DIR, 'turnstile_failed.png') }); } catch (e) {}
    } catch (e) {
      lastErr = e.message.slice(0, 160); log('  attempt failed: ' + lastErr);
    } finally {
      try { await browser.close(); } catch (e) {}
    }
    if (attempt < attempts) await sleep(5000);
  }
  throw new Error('Turnstile 获取失败: ' + (lastErr || 'no token'));
}

async function doRenew(tok) {
  const ts = await getTurnstileToken();
  const r = await request(BASE + '/api/pelican/renew', {
    method: 'POST', headers: authHeaders(tok), timeout: 60000,
    body: { serverId: SERVER_ID, email: EMAIL, serverType: 'generic', turnstileToken: ts },
  });
  log('renew -> HTTP ' + r.status + ' ' + r.text.slice(0, 240));
  return { ok: r.status === 200 && r.json && r.json.success, j: r.json || {} };
}

// ---------------- main ----------------
(async () => {
  if (!EMAIL || !PASSWORD || !SERVER_ID) {
    log('缺少账号配置：请创建 config.local.json 或设置 CB_EMAIL / CB_PASSWORD / CB_SERVER_ID');
    return process.exit(2);
  }
  if (TOKEN_ONLY) {
    const ts = await getTurnstileToken();
    log('token-only ok len=' + ts.length);
    return process.exit(0);
  }
  const lines = ['✅ CoalByte 本机任务 ' + new Date().toLocaleString('zh-CN', { hour12: false })];
  let code = 0;
  const tok = await login();

  let qs = null;
  try {
    qs = await runQuests(tok);
    lines.push('💰 余额 ' + qs.before + ' -> ' + qs.after + '（+' + qs.gained + '）');
    if (qs.claimed.length) lines.push('🎯 ' + qs.claimed.join('；'));
  } catch (e) {
    log('quests failed: ' + e.message); lines.push('❌ 任务失败: ' + e.message.slice(0, 120)); code = 1;
  }

  const st = await renewStatus();
  const hours = Number(st.remainingSeconds || 0) / 3600;
  log('renew status: 剩余 ' + hours.toFixed(1) + 'h，到期 ' + fmtBj(st.expiresAt) + '，费用 ' + st.renewCostCredits + '，余额 ' + (qs ? qs.after : '?'));

  if (NO_BROWSER) {
    log('跳过续期（--no-browser / --quests-only）');
    lines.push('🖥 续期: 跳过（剩余 ' + hours.toFixed(1) + 'h）');
  } else if (!FORCE && hours > THRESHOLD_HOURS) {
    log('剩余 ' + hours.toFixed(1) + 'h > 阈值 ' + THRESHOLD_HOURS + 'h，暂不续期');
    lines.push('🖥 续期: 跳过，剩余 ' + hours.toFixed(1) + 'h，到期 ' + fmtBj(st.expiresAt));
  } else {
    try {
      log((FORCE ? '强制' : '到阈值') + '续期，开始过 Turnstile ...');
      const r = await doRenew(tok);
      if (r.ok) {
        const after = await renewStatus();
        log('续期成功：到期 ' + fmtBj(after.expiresAt) + '，余额 ' + r.j.new_balance);
        lines.push('🖥 续期成功 ✅ 到期 ' + fmtBj(after.expiresAt) + '，余额 ' + r.j.new_balance);
      } else {
        code = 1;
        lines.push('🖥 续期失败 ❌ ' + (r.j.error || r.j.message || '').toString().slice(0, 120));
      }
    } catch (e) {
      code = 1;
      log('renew failed: ' + e.message);
      lines.push('🖥 续期失败 ❌ ' + e.message.slice(0, 140));
    }
  }

  const text = lines.join('\n');
  log('\n' + text);
  await tgSend(text);
  process.exit(code);
})().catch(async (e) => {
  log('FATAL ' + (e && e.stack ? e.stack : e));
  await tgSend('❌ CoalByte 本机任务失败: ' + String(e && e.message || e).slice(0, 200));
  process.exit(1);
});
