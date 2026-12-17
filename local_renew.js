// 本地真实续期：登录 -> Turnstile(patchright) -> POST /api/pelican/renew
// 账号读 config.local.json 或 CB_EMAIL / CB_PASSWORD / CB_SERVER_ID
const fs = require('fs');
const path = require('path');
const { chromium } = require('patchright');
const BASE = 'https://coalbyte.com';
const SB = 'https://qkizsksiasriyrifkimk.supabase.co';
const KEY = 'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6InFraXpza3NpYXNyaXlyaWZraW1rIiwicm9sZSI6ImFub24iLCJpYXQiOjE3ODc1MDM3NjEsImV4cCI6MjEwMzA3OTc2MX0.hJSzbl1YtMiaSQr0lKc5pS-ey6eomF9nirpPfZF9qLc';
let CONF = {};
try { CONF = JSON.parse(fs.readFileSync(path.join(__dirname, 'config.local.json'), 'utf8')); } catch (e) {}
const EMAIL = (process.env.CB_EMAIL || CONF.email || '').trim();
const PASSWORD = process.env.CB_PASSWORD || CONF.password || '';
const SID = (process.env.CB_SERVER_ID || CONF.serverId || '').trim();
if (!EMAIL || !PASSWORD || !SID) { console.error('缺少账号配置：config.local.json 或 CB_EMAIL/CB_PASSWORD/CB_SERVER_ID'); process.exit(2); }
const SITEKEY = '0x4AAAAAAGUbJl92hTccKCV2';
const DRY = process.env.DRY === '1';

const JS = (sitekey) => {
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

async function login() {
  const r = await fetch(`${SB}/auth/v1/token?grant_type=password`, { method: 'POST', headers: { apikey: KEY, 'Content-Type': 'application/json' }, body: JSON.stringify({ email: EMAIL, password: PASSWORD }) });
  const j = await r.json();
  if (!j.access_token) throw new Error('login failed ' + JSON.stringify(j).slice(0, 200));
  console.log('login ok');
  return j.access_token;
}

async function getToken() {
  const browser = await chromium.launch({ headless: false, args: ['--disable-dev-shm-usage', '--window-size=1366,850'] });
  const ctx = await browser.newContext({ locale: 'en-US', viewport: { width: 1366, height: 850 } });
  const page = await ctx.newPage();
  await page.goto(BASE + '/en', { waitUntil: 'domcontentloaded', timeout: 60000 });
  await page.waitForTimeout(2000);
  await page.evaluate(JS, SITEKEY);
  const read = () => page.evaluate(() => { const g = (id) => { const e = document.getElementById(id); return e ? (e.textContent || '') : ''; }; return { token: g('cb-ts-token'), err: g('cb-ts-err'), st: g('cb-ts-state') }; });
  const deadline = Date.now() + 90000;
  let lastClick = 0, lastSt = '';
  while (Date.now() < deadline) {
    const s = await read();
    if (s.st !== lastSt) { console.log('state:', s.st, s.err || ''); lastSt = s.st; }
    if (s.token) { console.log('token ok len=' + s.token.length); await browser.close(); return s.token; }
    if (s.err) break;
    if (Date.now() - lastClick > 5000) {
      lastClick = Date.now();
      const box = await page.locator('#cb-ts-host').boundingBox();
      if (box && box.width > 0) {
        const cx = box.x + 30, cy = box.y + box.height / 2;
        await page.mouse.move(cx - 35, cy - 12); await page.waitForTimeout(150);
        await page.mouse.move(cx, cy, { steps: 8 }); await page.waitForTimeout(150);
        await page.mouse.click(cx, cy);
        console.log('clicked', Math.round(cx), Math.round(cy));
      }
    }
    await page.waitForTimeout(1000);
  }
  await page.screenshot({ path: 'D:/xiangmu/pwtest/renew_failed.png' });
  await browser.close();
  throw new Error('no turnstile token');
}

(async () => {
  const tok = await login();
  const auth = { Authorization: 'Bearer ' + tok, 'X-CoalByte-Lang': 'en', 'Content-Type': 'application/json' };
  const st0 = await (await fetch(`${BASE}/api/pelican/renew?serverId=${SID}&email=${encodeURIComponent(EMAIL)}`)).json();
  console.log('before:', st0.remainingSeconds, 's expires=' + st0.expiresAt, 'cost=' + st0.renewCostCredits);
  if (DRY) { console.log('DRY run, no renewal'); return; }
  const ts = await getToken();
  const r = await fetch(`${BASE}/api/pelican/renew`, { method: 'POST', headers: auth, body: JSON.stringify({ serverId: SID, email: EMAIL, serverType: 'generic', turnstileToken: ts }) });
  console.log('renew ->', r.status, (await r.text()).slice(0, 300));
  const st1 = await (await fetch(`${BASE}/api/pelican/renew?serverId=${SID}&email=${encodeURIComponent(EMAIL)}`)).json();
  console.log('after:', st1.remainingSeconds, 's expires=' + st1.expiresAt);
})().catch(e => { console.error('FATAL', e.message); process.exit(1); });
