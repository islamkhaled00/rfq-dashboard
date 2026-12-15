/**
 * RC.2-D browser check — the two new panels, in a real Chromium, against the real Worker code.
 *
 * No Playwright and no wrangler: the Worker module is served by a tiny Node adapter that calls
 * `worker.fetch` with a real SQLite D1 shim, and the engineer bridge is a real HTTP server. The
 * browser is driven over the Chrome DevTools Protocol, so whatever this prints was rendered by
 * an actual engine under the page's own CSP.
 *
 * With a running `wrangler dev`, set GATEWAY_BASE and GATEWAY_OWNER_TOKEN and the script targets
 * it instead of the adapter (tests 27/29 do the same for the original console check).
 *
 *   node console-modules-browser-check.mjs
 */
import assert from 'node:assert/strict';
import http from 'node:http';
import { spawn } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, readdirSync, writeFileSync } from 'node:fs';
import { DatabaseSync } from 'node:sqlite';
import { tmpdir } from 'node:os';
import path from 'node:path';
import worker from './worker.js';

const OWNER = 'own_browser_check_credential';
const SERVICE = 'svc_browser_check_credential_0123456789';
const SIGNING = 'signing-key-for-the-browser-check';
const SHOT = process.env.SHOT_DIR || '';
const EXTERNAL = process.env.GATEWAY_BASE || '';

process.on('uncaughtException', (error) => { console.error('FAIL:', (error && error.stack) || error); process.exit(1); });
process.on('unhandledRejection', (error) => { console.error('FAIL:', (error && error.stack) || error); process.exit(1); });

// ---------------------------------------------------------------------------------------------
// D1 shim (schema + migrations) and the local bridge
// ---------------------------------------------------------------------------------------------
class D1 {
  constructor() {
    this.db = new DatabaseSync(':memory:');
    this.db.exec(readFileSync(new URL('./schema.sql', import.meta.url), 'utf8'));
    for (const file of readdirSync(new URL('./migrations', import.meta.url)).sort()) {
      if (file.endsWith('.sql')) this.db.exec(readFileSync(new URL('./migrations/' + file, import.meta.url), 'utf8'));
    }
  }
  prepare(sql) {
    const db = this.db;
    const wrap = (args) => ({
      first: async () => db.prepare(sql).get(...args),
      all: async () => ({ results: db.prepare(sql).all(...args) }),
      run: async () => { const info = db.prepare(sql).run(...args); return { success: true, meta: { changes: Number(info.changes) } }; },
    });
    return { bind: (...args) => wrap(args), ...wrap([]) };
  }
}

const PLATFORMS = ['made-eg', 'made-sa', 'made-ae', 'made-qa', 'made-bh', 'made-kw', 'made-om',
  'tenders-eg', 'tenders-sa', 'tenders-ae', 'tenders-qa', 'tenders-bh', 'tenders-kw', 'tenders-om',
  'tenders-jo'].map((id) => ({ id, name: id.replace(/-/g, ' '), enabled: true, status: 'never_tested',
    capabilities: ['list', 'read'] }));

function bridgeServer() {
  const server = http.createServer((request, response) => {
    const send = (status, payload) => { response.writeHead(status, { 'content-type': 'application/json' }); response.end(JSON.stringify(payload)); };
    const url = new URL(request.url, 'http://127.0.0.1');
    if (url.pathname === '/api/ai/status') return send(200, { service: 'rfq-ai-bridge', central_api_version: 19, authenticated: true });
    if (url.pathname === '/api/ai/platforms') return send(200, { items: PLATFORMS });
    if (url.pathname === '/api/ai/backups') return send(200, { items: [{
      id: 'bkp_browser1', state: 'completed', kind: 'selective', platforms: ['made-eg'],
      range: { start_date: '2026-12-01', end_date: '2026-12-15', timezone: 'Africa/Cairo' },
      size_bytes: 1048576, sha256: 'c'.repeat(64), verified: true,
      expires_at: Date.now() + 3600000, created_at: '2026-12-15T09:00:00.000Z',
      progress: { percent: 100, phase: 'done', message: 'ok' },
    }] });
    return send(404, { error: 'not_found' });
  });
  return new Promise((resolve) => server.listen(0, '127.0.0.1', () => resolve({ server,
    origin: 'http://127.0.0.1:' + server.address().port })));
}

function workerServer(env) {
  const server = http.createServer(async (request, response) => {
    const chunks = [];
    for await (const chunk of request) chunks.push(chunk);
    const body = chunks.length ? Buffer.concat(chunks) : undefined;
    const headers = new Headers();
    for (const [key, value] of Object.entries(request.headers)) {
      if (Array.isArray(value)) value.forEach((entry) => headers.append(key, entry));
      else if (value !== undefined) headers.set(key, value);
    }
    const result = await worker.fetch(new Request('http://127.0.0.1' + request.url,
      { method: request.method, headers, body }), env);
    const out = { 'content-type': result.headers.get('content-type') || 'text/plain' };
    for (const name of ['content-security-policy', 'x-frame-options', 'referrer-policy',
      'x-content-type-options', 'cache-control', 'permissions-policy']) {
      const value = result.headers.get(name);
      if (value) out[name] = value;
    }
    const cookies = typeof result.headers.getSetCookie === 'function' ? result.headers.getSetCookie() : [];
    if (cookies.length) out['set-cookie'] = cookies;
    else {
      const cookie = result.headers.get('set-cookie');
      if (cookie) out['set-cookie'] = cookie;
    }
    response.writeHead(result.status, out);
    response.end(Buffer.from(await result.arrayBuffer()));
  });
  return new Promise((resolve) => server.listen(0, '127.0.0.1', () => resolve({ server,
    base: 'http://127.0.0.1:' + server.address().port })));
}

// ---------------------------------------------------------------------------------------------
// Minimal CDP client (no dependency)
// ---------------------------------------------------------------------------------------------
function chromeBinary() {
  const candidates = [process.env.CHROME_PATH,
    'C:/Program Files/Google/Chrome/Application/chrome.exe',
    'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe',
    'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
    '/usr/bin/google-chrome', '/usr/bin/chromium', '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'];
  return candidates.find((entry) => entry && existsSync(entry));
}

async function launchChrome() {
  const binary = chromeBinary();
  if (!binary) throw new Error('no Chromium binary found; set CHROME_PATH');
  const profile = mkdtempSync(path.join(tmpdir(), 'rc2d-chrome-'));
  const child = spawn(binary, ['--headless=new', '--remote-debugging-port=0',
    '--user-data-dir=' + profile, '--no-first-run', '--no-default-browser-check',
    '--disable-gpu', '--disable-extensions', '--disable-background-networking',
    '--disable-sync', '--hide-scrollbars', 'about:blank'], { stdio: 'ignore' });
  const portFile = path.join(profile, 'DevToolsActivePort');
  let port = null;
  for (let i = 0; i < 100 && !port; i += 1) {
    await new Promise((resolve) => setTimeout(resolve, 100));
    if (existsSync(portFile)) {
      const text = readFileSync(portFile, 'utf8').split('\n');
      if (text[0] && /^\d+$/.test(text[0].trim())) port = Number(text[0].trim());
    }
  }
  if (!port) { child.kill(); throw new Error('Chromium did not open a DevTools port'); }
  return { child, port };
}

async function pageSocket(port, url) {
  const created = await fetch(`http://127.0.0.1:${port}/json/new?${encodeURIComponent(url)}`, { method: 'PUT' })
    .then((response) => (response.ok ? response.json() : null))
    .catch(() => null);
  let target = created;
  if (!target) {
    const list = await fetch(`http://127.0.0.1:${port}/json/list`).then((response) => response.json());
    target = list.find((entry) => entry.type === 'page');
    if (!target) throw new Error('no page target');
    await new Promise((resolve) => setTimeout(resolve, 200));
  }
  const socket = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = reject; });
  let nextId = 0;
  const pending = new Map();
  const events = [];
  socket.onmessage = (message) => {
    const data = JSON.parse(message.data);
    if (data.id && pending.has(data.id)) {
      const { resolve, reject } = pending.get(data.id);
      pending.delete(data.id);
      if (data.error) reject(new Error(data.error.message)); else resolve(data.result);
    } else if (data.method) events.push(data);
  };
  const send = (method, params = {}) => new Promise((resolve, reject) => {
    const id = ++nextId;
    pending.set(id, { resolve, reject });
    socket.send(JSON.stringify({ id, method, params }));
    setTimeout(() => { if (pending.has(id)) { pending.delete(id); reject(new Error('CDP timeout: ' + method)); } }, 30000);
  });
  return { send, events, close: () => socket.close(), target };
}

async function evaluate(page, expression) {
  const result = await page.send('Runtime.evaluate', {
    expression, awaitPromise: true, returnByValue: true, userGesture: true,
  });
  if (result.exceptionDetails) {
    throw new Error('page exception: ' + (result.exceptionDetails.exception
      ? result.exceptionDetails.exception.description : result.exceptionDetails.text));
  }
  return result.result.value;
}

async function waitFor(page, expression, label, timeoutMs = 30000) {
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    if (await evaluate(page, 'Boolean(' + expression + ')')) return true;
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
  throw new Error('timeout waiting for ' + label);
}

// ---------------------------------------------------------------------------------------------
// Run
// ---------------------------------------------------------------------------------------------
const steps = [];
let bridge = null;
let adapter = null;
let chrome = null;
let base = EXTERNAL;
try {
  if (!base) {
    bridge = await bridgeServer();
    const env = { DB: new D1(), OWNER_TOKEN: OWNER, SIGNING_KEY: SIGNING, TOKEN_TTL_SECONDS: '3600',
      BRIDGE_ORIGIN: bridge.origin, OWNER_SERVICE_KEY: SERVICE, ALLOW_DEVELOPMENT_ORIGINS: '1' };
    adapter = await workerServer(env);
    base = adapter.base;
  }
  chrome = await launchChrome();
  const page = await pageSocket(chrome.port, base + '/owner');
  await page.send('Runtime.enable');
  await page.send('Page.enable');
  await page.send('Log.enable');
  await waitFor(page, 'document.readyState === "complete" && !!document.getElementById("owner-token")', 'the login form');
  steps.push('console page loads');

  // Sign in through the page's own form, exactly as the owner does.
  await evaluate(page, `(() => {
    const input = document.getElementById('owner-token');
    input.value = ${JSON.stringify(process.env.GATEWAY_OWNER_TOKEN || OWNER)};
    document.getElementById('login-form').dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }));
    return true;
  })()`);
  await waitFor(page, 'document.getElementById("app") && !document.getElementById("app").classList.contains("hidden")', 'the authenticated console');
  steps.push('owner signs in from the console form');

  await waitFor(page, 'document.querySelectorAll("#backup-platforms option").length > 0', 'the platform picker');
  const platforms = await evaluate(page, 'document.querySelectorAll("#backup-platforms option").length');
  assert.equal(platforms, PLATFORMS.length, 'platform options');
  const platformText = await evaluate(page, 'document.getElementById("backup-note").textContent');
  assert.ok(/loaded from the bridge registry/.test(platformText), 'platform source note: ' + platformText);
  steps.push('platform picker populated from the bridge registry (' + platforms + ' rows)');

  const panels = await evaluate(page, `(() => {
    const backup = document.getElementById('backup-panel');
    const server = document.getElementById('server-panel');
    return { backup: !!backup && backup.offsetHeight > 0, server: !!server && server.offsetHeight > 0,
      backupTitle: backup ? backup.querySelector('h2').textContent : '',
      serverTitle: server ? server.querySelector('h2').textContent : '' };
  })()`);
  assert.equal(panels.backup, true, 'backup panel rendered');
  assert.equal(panels.server, true, 'server panel rendered');
  assert.equal(panels.backupTitle, 'Backup & recovery center');
  assert.equal(panels.serverTitle, 'Server management center');
  steps.push('both new panels render');

  await waitFor(page, 'document.querySelectorAll("#backups tr").length > 0', 'the backup rows');
  const backupRow = await evaluate(page, 'document.getElementById("backups").innerText');
  assert.ok(/bkp_browser1/.test(backupRow), 'backup row: ' + backupRow);
  assert.ok(/completed/.test(backupRow), 'backup state: ' + backupRow);
  steps.push('backup list rendered from the bridge');

  const rangeText = await evaluate(page, `(() => {
    const preset = document.getElementById('backup-preset');
    preset.value = 'current_month';
    preset.dispatchEvent(new Event('change', { bubbles: true }));
    return document.getElementById('backup-range').textContent;
  })()`);
  assert.ok(/Africa\/Cairo/.test(rangeText) && /UTC note/.test(rangeText), 'range note: ' + rangeText);
  steps.push('range preset shows Africa/Cairo and an explicit UTC note');

  // Server-side refusal of a non-https origin, surfaced in the page.
  const before = await evaluate(page, 'document.querySelectorAll("#servers tr").length');
  await evaluate(page, `(() => {
    const form = document.getElementById('server-register');
    form.querySelector('[name=origin]').value = 'http://rfw.example.com';
    form.querySelector('[name=label]').value = 'bad';
    form.dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }));
    return true;
  })()`);
  await new Promise((resolve) => setTimeout(resolve, 1200));
  const notice = await evaluate(page, 'document.getElementById("notice").textContent');
  assert.ok(/origin_not_https/.test(notice), 'non-https origin refusal: ' + notice);
  const after = await evaluate(page, 'document.querySelectorAll("#servers tr").length');
  assert.equal(after, before, 'a refused origin must not add a row');
  steps.push('a non-https origin is refused by the Worker');

  const storage = await evaluate(page, 'JSON.stringify({ local: Object.keys(localStorage), session: Object.keys(sessionStorage) })');
  assert.equal(storage, '{"local":[],"session":[]}', 'no token storage: ' + storage);

  const current = await evaluate(page, 'document.getElementById("server-current").textContent');
  assert.ok(current.startsWith('http'), 'current origin shown: ' + current);

  const exceptions = page.events.filter((event) => event.method === 'Runtime.exceptionThrown');
  assert.equal(exceptions.length, 0, 'page exceptions: ' + JSON.stringify(exceptions).slice(0, 400));

  if (SHOT) {
    const shot = await page.send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true });
    writeFileSync(path.join(SHOT, 'owner-console-modules.png'), Buffer.from(shot.data, 'base64'));
  }
  page.close();
  console.log(JSON.stringify({ ok: true, steps, base, platforms }));
  process.exitCode = 0;
} finally {
  if (chrome && chrome.child) chrome.child.kill();
  if (adapter) adapter.server.close();
  if (bridge) bridge.server.close();
}
