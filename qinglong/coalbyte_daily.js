#!/usr/bin/env node
/**
 * CoalByte 每日任务 - 青龙面板脚本（Node.js，纯内置模块，无第三方依赖，Node 14+ 可用）
 *
 * 功能：
 *   1. 邮箱密码登录（Supabase）
 *   2. 每日签到（/api/quests/claim action=checkin）
 *   3. 触发 daily_console_pulse：重启服务器（/api/pelican/power signal=restart）
 *   4. 触发 daily_file_work：写探针文件（/api/pelican/files action=write）
 *   5. 领取所有可领的任务奖励 + CoalByte Pass 等级奖励
 *   6. 输出余额与到期时间；快到期时提醒去网页手动点续期（Turnstile 需真人，脚本不碰）
 *   7. 可选 Telegram 通知
 *
 * 青龙环境变量（面板 -> 环境变量）：
 *   CB_EMAIL          必填，CoalByte 登录邮箱
 *   CB_PASSWORD       必填，CoalByte 登录密码
 *   CB_SERVER_ID      必填，服务器标识（例如 84fe891c，后台 URL 里的 server id）
 *   CB_SKIP_RESTART   可选，true 时不重启服务器（跳过 daily_console_pulse）
 *   CB_SKIP_FILE      可选，true 时不写探针文件（跳过 daily_file_work）
 *   CB_REMIND_HOURS   可选，剩余时间低于多少小时在通知里提醒续期，默认 36
 *   CB_TG_BOT_TOKEN   可选，Telegram 机器人 token（也认 TG_BOT_TOKEN）
 *   CB_TG_CHAT_ID     可选，Telegram chat id（也认 TG_CHAT_ID）
 *   CB_SUPABASE_URL / CB_SUPABASE_KEY  可选，覆盖默认 Supabase 配置
 *
 * 青龙定时规则建议：15 8 * * *（每天北京时间 08:15，UTC 00:15，任务已重置）
 */
'use strict';

const https = require('https');
const { URL } = require('url');

const BASE = 'https://coalbyte.com';
const UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:161.0) Gecko/20100101 Firefox/161.0';

const DEFAULT_SB_URL = 'https://qkizsksiasriyrifkimk.supabase.co';
const DEFAULT_SB_KEY = 'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6InFraXpza3NpYXNyaXlyaWZraW1rIiwicm9sZSI6ImFub24iLCJpYXQiOjE3ODc1MDM3NjEsImV4cCI6MjEwMzA3OTc2MX0.hJSzbl1YtMiaSQr0lKc5pS-ey6eomF9nirpPfZF9qLc';

const EMAIL = (process.env.CB_EMAIL || '').trim();
const PASSWORD = process.env.CB_PASSWORD || '';
const SERVER_ID = (process.env.CB_SERVER_ID || '').trim();
const SB_URL = (process.env.CB_SUPABASE_URL || '').trim().replace(/\/+$/, '') || DEFAULT_SB_URL;
const SB_KEY = (process.env.CB_SUPABASE_KEY || '').trim() || DEFAULT_SB_KEY;

const SKIP_RESTART = String(process.env.CB_SKIP_RESTART || 'false').toLowerCase() === 'true';
const SKIP_FILE = String(process.env.CB_SKIP_FILE || 'false').toLowerCase() === 'true';
const REMIND_HOURS = Number(process.env.CB_REMIND_HOURS || '36');

const TG_TOKEN = process.env.CB_TG_BOT_TOKEN || process.env.TG_BOT_TOKEN || '';
const TG_CHAT = process.env.CB_TG_CHAT_ID || process.env.TG_CHAT_ID || '';

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function request(url, opts = {}) {
  const { method = 'GET', headers = {}, body = null, timeout = 30000 } = opts;
  return new Promise((resolve, reject) => {
    let u;
    try { u = new URL(url); } catch (e) { return reject(e); }
    const data = body == null ? null : Buffer.from(JSON.stringify(body));
    const hdrs = {
      'User-Agent': UA,
      Accept: '*/*',
      'Accept-Language': 'en-US,en;q=0.9',
      ...(data ? { 'Content-Type': 'application/json', 'Content-Length': data.length } : {}),
      ...headers,
    };
    const req = https.request({
      protocol: u.protocol, hostname: u.hostname, port: u.port || 443,
      path: u.pathname + u.search, method, headers: hdrs,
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
    req.setTimeout(timeout, () => req.destroy(new Error('request timeout')));
    req.on('error', reject);
    if (data) req.write(data);
    req.end();
  });
}

function authHeaders(token) {
  return { Authorization: 'Bearer ' + token, 'X-CoalByte-Lang': 'en' };
}

async function login() {
  const r = await request(SB_URL + '/auth/v1/token?grant_type=password', {
    method: 'POST',
    headers: { apikey: SB_KEY, Authorization: 'Bearer ' + SB_KEY },
    body: { email: EMAIL, password: PASSWORD },
  });
  if (r.status !== 200 || !r.json || !r.json.access_token) {
    throw new Error('登录失败 HTTP ' + r.status + ' ' + r.text.slice(0, 200));
  }
  console.log('login ok user=' + ((r.json.user || {}).id || ''));
  return r.json.access_token;
}

async function getQuests(token) {
  const r = await request(BASE + '/api/quests/status', { headers: authHeaders(token) });
  if (r.status !== 200 || !r.json || !r.json.success) {
    throw new Error('查询任务状态失败 HTTP ' + r.status + ' ' + r.text.slice(0, 200));
  }
  return r.json;
}

async function claim(token, action, id) {
  const body = { action };
  if (id !== undefined && id !== null) body.id = id;
  const r = await request(BASE + '/api/quests/claim', { method: 'POST', headers: authHeaders(token), body });
  const ok = r.status === 200 && r.json && r.json.success;
  return { ok, status: r.status, j: r.json || r.text.slice(0, 200) };
}

async function serverInfo() {
  const r = await request(BASE + '/api/pelican/server?id=' + encodeURIComponent(SERVER_ID));
  return (r.status === 200 && r.json && r.json.server) || {};
}

async function triggerConsolePulse() {
  const url = BASE + '/api/pelican/power?email=' + encodeURIComponent(EMAIL);
  const r = await request(url, { method: 'POST', headers: { 'X-CoalByte-Lang': 'en' }, body: { id: SERVER_ID, signal: 'restart' } });
  console.log('  power restart -> HTTP ' + r.status + ' ' + r.text.slice(0, 160));
  if (r.status !== 200 || !(r.json && r.json.success)) return false;
  for (let i = 0; i < 12; i++) {
    await sleep(5000);
    const info = await serverInfo();
    if (info.status === 'online') { console.log('  server back online'); return true; }
    console.log('  waiting server online (' + info.status + ')');
  }
  return true;
}

async function triggerFileWork() {
  const body = {
    id: SERVER_ID,
    action: 'write',
    file: '/.coalbyte_quest_probe.txt',
    content: 'probe ' + new Date().toISOString() + '\n',
  };
  const r = await request(BASE + '/api/pelican/files', { method: 'POST', headers: { 'X-CoalByte-Lang': 'en' }, body });
  console.log('  file write -> HTTP ' + r.status + ' ' + r.text.slice(0, 160));
  return r.status === 200 && r.json && r.json.success;
}

async function renewStatus() {
  if (!SERVER_ID) return {};
  const url = BASE + '/api/pelican/renew?serverId=' + encodeURIComponent(SERVER_ID) + '&email=' + encodeURIComponent(EMAIL);
  const r = await request(url);
  return (r.status === 200 && r.json) ? r.json : {};
}

function fmtBj(iso) {
  try {
    const d = new Date(String(iso));
    if (isNaN(d.getTime())) return String(iso || '').slice(0, 16);
    const bj = new Date(d.getTime() + 8 * 3600 * 1000);
    const p = (n) => String(n).padStart(2, '0');
    return bj.getUTCFullYear() + '-' + p(bj.getUTCMonth() + 1) + '-' + p(bj.getUTCDate()) + ' ' + p(bj.getUTCHours()) + ':' + p(bj.getUTCMinutes());
  } catch (e) { return String(iso || '').slice(0, 16); }
}

async function tgSend(text) {
  if (!TG_TOKEN || !TG_CHAT) return;
  try {
    const r = await request('https://api.telegram.org/bot' + TG_TOKEN + '/sendMessage', {
      method: 'POST', timeout: 20000,
      body: { chat_id: TG_CHAT, text, disable_web_page_preview: true },
    });
    if (r.status !== 200) console.log('tg send failed HTTP ' + r.status);
  } catch (e) { console.log('tg send failed: ' + String(e).slice(0, 120)); }
}

async function runQuests(token) {
  const summary = { checkin: null, claimed: [], gained: 0, errors: [], balanceBefore: 0, balanceAfter: 0 };
  let st = await getQuests(token);
  summary.balanceBefore = Number(st.balance || 0);
  console.log('quests: balance=' + st.balance + ' xp=' + ((st.battlepass || {}).xp));

  // 1) 每日签到
  const checkin = st.checkin || {};
  if (!checkin.checked_in_today) {
    const r = await claim(token, 'checkin');
    if (r.ok) {
      const got = Number(r.j.credits_awarded || 0);
      summary.checkin = got;
      summary.gained += got;
      console.log('  checkin ok +' + got + ' credits (streak ' + r.j.streak + ')');
    } else {
      summary.errors.push('checkin HTTP ' + r.status + ' ' + JSON.stringify(r.j).slice(0, 120));
      console.log('  checkin failed HTTP ' + r.status + ' ' + JSON.stringify(r.j).slice(0, 160));
    }
  } else {
    console.log('  checkin: already checked in today (streak ' + checkin.current_streak + ')');
  }

  // 2) 触发需要操作的任务
  const qmap = {};
  for (const q of st.quests || []) qmap[q.id] = q;
  const pulse = qmap.daily_console_pulse;
  if (pulse && !pulse.claimed && !pulse.completed) {
    if (SKIP_RESTART) console.log('  daily_console_pulse: skipped (CB_SKIP_RESTART=true)');
    else {
      console.log('  trigger daily_console_pulse (restart server, 会短暂离线约 30-60 秒)');
      await triggerConsolePulse();
    }
  }
  const fw = qmap.daily_file_work;
  if (fw && !fw.claimed && !fw.completed) {
    if (SKIP_FILE) console.log('  daily_file_work: skipped (CB_SKIP_FILE=true)');
    else {
      console.log('  trigger daily_file_work (write probe file)');
      await triggerFileWork();
    }
  }

  // 3) 领取所有可领的任务 / Battlepass 等级（领完 XP 可能解锁新等级，循环几次）
  for (let round = 0; round < 5; round++) {
    st = await getQuests(token);
    const quests = (st.quests || []).filter((q) => q.claimable);
    const tiers = ((st.battlepass || {}).tiers || []).filter((t) => t.claimable);
    if (!quests.length && !tiers.length) break;
    for (const q of quests) {
      const r = await claim(token, 'quest', q.id);
      if (r.ok) {
        const got = Number(r.j.credits_awarded || 0);
        summary.claimed.push('quest:' + q.id + ' +' + got);
        summary.gained += got;
        console.log('  claim quest ' + q.id + ' +' + got + ' credits (+' + (r.j.xp_awarded || 0) + ' xp)');
      } else {
        console.log('  claim quest ' + q.id + ' failed HTTP ' + r.status + ' ' + JSON.stringify(r.j).slice(0, 120));
      }
    }
    for (const t of tiers) {
      const r = await claim(token, 'tier', String(t.tier));
      if (r.ok) {
        const got = Number(r.j.credits_awarded || 0);
        summary.claimed.push('tier:' + t.tier + ' +' + got);
        summary.gained += got;
        console.log('  claim pass tier ' + t.tier + ' +' + got + ' credits');
      } else {
        console.log('  claim pass tier ' + t.tier + ' failed HTTP ' + r.status + ' ' + JSON.stringify(r.j).slice(0, 120));
      }
    }
  }

  st = await getQuests(token);
  summary.balanceAfter = Number(st.balance || 0);
  const remaining = (st.quests || []).filter((q) => !q.claimed)
    .map((q) => q.id + '(' + q.progress + '/' + q.target + ')');
  if (remaining.length) console.log('  unclaimed quests: ' + remaining.join(', '));
  console.log('quests done: +' + summary.gained + ' credits, balance ' + summary.balanceBefore + ' -> ' + summary.balanceAfter);
  return summary;
}

function nowBj() {
  const bj = new Date(Date.now() + 8 * 3600 * 1000);
  const p = (n) => String(n).padStart(2, '0');
  return bj.getUTCFullYear() + '-' + p(bj.getUTCMonth() + 1) + '-' + p(bj.getUTCDate()) + ' ' + p(bj.getUTCHours()) + ':' + p(bj.getUTCMinutes());
}

async function main() {
  if (!EMAIL || !PASSWORD) {
    console.log('FATAL: 请在青龙环境变量里设置 CB_EMAIL 和 CB_PASSWORD');
    return 1;
  }
  const token = await login();
  const summary = await runQuests(token);

  const rs = await renewStatus();
  let remainingHours = 0;
  let renewLine = '未知';
  let needManual = false;
  if (rs && rs.remainingSeconds != null) {
    remainingHours = Number(rs.remainingSeconds) / 3600;
    renewLine = '剩余 ' + remainingHours.toFixed(1) + ' 小时（到期 ' + fmtBj(rs.expiresAt) + ' 北京时间），续期 ' + (rs.renewCostCredits || 25) + ' Credits 换 5 天';
    console.log('renew: ' + renewLine);
    needManual = remainingHours <= REMIND_HOURS;
    if (needManual) {
      console.log('⚠️ 剩余时间低于 ' + REMIND_HOURS + ' 小时，请到 https://coalbyte.com/en/dashboard/server 手动点一次续期（Turnstile 需真人）');
    }
  }

  const lines = [
    '✅ CoalByte 每日任务 ' + nowBj(),
    '💰 余额: ' + summary.balanceBefore + ' -> ' + summary.balanceAfter + '（本次 +' + summary.gained + '）',
    '🎯 明细: ' + (summary.claimed.length ? summary.claimed.join('；') : (summary.checkin != null ? '签到 +' + summary.checkin : '无新增领取')),
    '🖥 续期: ' + renewLine,
  ];
  if (needManual) lines.push('⚠️ 快到期了，请去网页手动续期一次（约 2 秒）');
  if (summary.errors.length) lines.push('❌ 错误: ' + summary.errors.join('；'));
  const text = lines.join('\n');
  console.log('\n' + text);
  await tgSend(text);
  return summary.errors.length ? 1 : 0;
}

main().then((code) => process.exit(code)).catch(async (e) => {
  const msg = '❌ CoalByte 每日任务失败: ' + (e && e.stack ? e.stack.slice(0, 500) : String(e));
  console.error(msg);
  await tgSend(msg);
  process.exit(1);
});
