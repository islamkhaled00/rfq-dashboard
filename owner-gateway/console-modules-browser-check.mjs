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
import net from 'node:net';
import { spawn } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { DatabaseSync } from 'node:sqlite';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import worker from './worker.js';

const OWNER = 'own_browser_check_credential';
const SERVICE = 'svc_browser_check_credential_0123456789';
const SIGNING = 'signing-key-for-the-browser-check';
const VERIFY = 'verify_secret_for_the_browser_check';
const APPROVAL = 'approval_key_for_the_browser_check';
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
  // A full backup answers 428 until the owner approves it - the real bridge's own behaviour,
  // which is what the page's "requires approval" control exists for.
  const approved = new Set();
  const server = http.createServer((request, response) => {
    const send = (status, payload) => { response.writeHead(status, { 'content-type': 'application/json' }); response.end(JSON.stringify(payload)); };
    const url = new URL(request.url, 'http://127.0.0.1');
    if (url.pathname === '/api/ai/status') return send(200, { service: 'rfq-ai-bridge', central_api_version: 19, authenticated: true });
    if (url.pathname === '/api/ai/platforms') return send(200, { items: PLATFORMS });
    if (url.pathname === '/api/ai/sectors' && request.method === 'GET') return send(200, {
      items: [{ id: 'sec-' + 'a'.repeat(16), ar: 'إنشاءات', en: 'Construction', requests: 2,
        source: 'seed', created_at: '2026-12-15T10:00:00Z', updated_at: '2026-12-15T10:00:00Z' }],
      total: 1, resource: 'sectors' });
    if (url.pathname === '/api/ai/owner/approvals' && request.method === 'POST') {
      if (request.headers['x-owner-service-key']) return send(403, { error: 'owner_approval_service_refused' });
      approved.add('backup_create');
      return send(201, { id: 'apr_1', tool: 'backup_create', target: 'database', approved: true,
        approved_by: 'owner-master:owner-master', params_digest: 'b'.repeat(64),
        expires_in: 900, single_use: true, authority: 'bridge' });
    }
    if (url.pathname === '/api/ai/backups' && request.method === 'POST') {
      if (!approved.has('backup_create')) {
        return send(428, { error: 'approval_required: backup_create on database needs an owner approval',
          approval_required: true, tool: 'backup_create', target: 'database',
          scope: 'backup.create', params: { kind: 'full', platforms: [], attachments: true },
          params_digest: 'b'.repeat(64), single_use: true, approvable_from_console: true,
          approve_via: 'POST /v1/owner/approvals' });
      }
      approved.delete('backup_create');
      return send(202, { id: 'bkp_browser2', state: 'queued', kind: 'full', platforms: [],
        range: {}, progress: { percent: 0, phase: 'queued', message: 'accepted' } });
    }
    if (url.pathname === '/api/ai/backups') return send(200, { items: [{
      id: 'bkp_browser1', state: 'completed', kind: 'selective', platforms: ['made-eg'],
      range: { start_date: '2026-12-01', end_date: '2026-12-15', timezone: 'Africa/Cairo' },
      size_bytes: 1048576, sha256: 'c'.repeat(64), verified: true,
      expires_at: Date.now() + 3600000, created_at: '2026-12-15T09:00:00.000Z',
      progress: { percent: 100, phase: 'done', message: 'ok' },
    }] });
    // The real bridge's answer to a service call on a route it does not publish
    // (ai_bridge/server.py:1766-1769); the console must show this text, not a success state.
    return send(404, { error: 'not_found: no owner service route for ' + url.pathname });
  });
  return new Promise((resolve) => server.listen(0, '127.0.0.1', () => resolve({ server,
    origin: 'http://127.0.0.1:' + server.address().port })));
}

/**
 * The real engineer bridge, loopback only, with a throw-away data directory and one registered
 * publication target. Used with REAL_BRIDGE=1 so the page can be driven against ai_bridge itself
 * instead of a stand-in.
 */
async function realBridge() {
  const port = await new Promise((resolve, reject) => {
    const probe = net.createServer();
    probe.once('error', reject);
    probe.listen(0, '127.0.0.1', () => { const found = probe.address().port; probe.close(() => resolve(found)); });
  });
  const dataDir = mkdtempSync(path.join(tmpdir(), 'rc2d-real-bridge-'));
  const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
  const child = spawn(process.env.PYTHON || 'python',
    ['-m', 'ai_bridge', '--port', String(port), '--data-dir', dataDir, '--ui-origin', 'http://127.0.0.1:8788'],
    { cwd: root, env: { ...process.env, OWNER_SERVICE_KEY: SERVICE, PYTHONPATH: root }, stdio: 'ignore' });
  const origin = 'http://127.0.0.1:' + port;
  const started = Date.now();
  while (Date.now() - started < 120000) {
    if (child.exitCode !== null) throw new Error('the real bridge exited before it was ready');
    try { if ((await fetch(origin + '/api/ai/status')).ok) break; } catch { /* not up yet */ }
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
  // Owner session, then one publication target, so the page has a registry to render.
  const link = readFileSync(path.join(dataDir, 'owner-access.html'), 'utf8');
  const code = /code=([^"&]+)/.exec(link)[1];
  const boot = await fetch(origin + '/api/ai/bootstrap?code=' + encodeURIComponent(code), { redirect: 'manual' });
  const cookie = boot.headers.getSetCookie().map((entry) => entry.split(';')[0]).join('; ');
  const post = (pathname, body) => fetch(origin + pathname, { method: 'POST', redirect: 'manual',
    headers: { cookie, origin: 'http://127.0.0.1:8788', 'x-rfq-review': '1', 'content-type': 'application/json' },
    body: JSON.stringify(body) });
  await post('/api/ai/config', { enabled: true });
  const added = await post('/api/ai/platforms', { id: 'made-eg', name: 'Made in Egypt',
    api_base: 'https://made-eg.example/connector', auth_method: 'oauth2',
    capabilities: ['list', 'read'], site_url: 'https://made-eg.example' });
  assert.equal(added.status, 200, 'the real bridge registered one platform');
  return { origin, child, dataDir };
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
const REAL = process.env.REAL_BRIDGE === '1';
let bridge = null;
let real = null;
let adapter = null;
let chrome = null;
let base = EXTERNAL;
const expectedPlatforms = REAL ? 1 : PLATFORMS.length;
try {
  if (!base) {
    real = REAL ? await realBridge() : null;
    bridge = REAL ? null : await bridgeServer();
    const origin = REAL ? real.origin : bridge.origin;
    const env = { DB: new D1(), OWNER_TOKEN: OWNER, SIGNING_KEY: SIGNING, TOKEN_TTL_SECONDS: '3600',
      BRIDGE_ORIGIN: origin, OWNER_SERVICE_KEY: SERVICE, ALLOW_DEVELOPMENT_ORIGINS: '1',
      VERIFY_SECRET: VERIFY, OWNER_APPROVAL_KEY: APPROVAL };
    // A backend asks for a sensitive operation before the browser opens: the page has to show it.
    const asOwner = (path, payload) => worker.fetch(new Request('http://local' + path, {
      method: 'POST', headers: { authorization: 'Bearer ' + OWNER, 'content-type': 'application/json' },
      body: JSON.stringify(payload) }), env);
    const backend = await (await asOwner('/v1/clients',
      { name: 'rfq-backend', kind: 'engineer', scopes: ['send_email', 'mcp.access'] })).json();
    const seeded = await worker.fetch(new Request('http://local/v1/approvals/request', {
      method: 'POST', headers: { 'content-type': 'application/json', 'x-service-key': VERIFY },
      body: JSON.stringify({ client_id: backend.id, tool: 'send_email', target: 'RFQ-BROWSER-1',
        params_hash: 'a'.repeat(32), reason: 'send the RFQ email to three suppliers' }) }), env);
    assert.equal(seeded.status, 200, 'the approval was seeded');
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
  assert.equal(platforms, expectedPlatforms, 'platform options');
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
  if (!REAL) {
    const backupRow = await evaluate(page, 'document.getElementById("backups").innerText');
    assert.ok(/bkp_browser1/.test(backupRow), 'backup row: ' + backupRow);
    assert.ok(/completed/.test(backupRow), 'backup state: ' + backupRow);
    steps.push('backup list rendered from the bridge');
  } else {
    steps.push('backup panel answered by the real bridge (no synthetic archive on a fresh store)');
  }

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

  // ---- the pending sensitive operation, decided in the page -------------------------------
  await waitFor(page, 'document.querySelectorAll("#approvals tr").length > 0', 'the approval row');
  const approvalRow = await evaluate(page, 'document.getElementById("approvals").innerText');
  assert.ok(/send_email/.test(approvalRow), 'approval row: ' + approvalRow);
  assert.ok(/RFQ-BROWSER-1/.test(approvalRow), 'approval target: ' + approvalRow);
  steps.push('the pending sensitive operation is listed with its tool and target');

  await evaluate(page, `(() => {
    const row = document.querySelector('#approvals tr');
    const button = [...row.querySelectorAll('button')].find((entry) => entry.textContent === 'approve');
    button.click();
    return true;
  })()`);
  await new Promise((resolve) => setTimeout(resolve, 1800));
  const approvalNotice = await evaluate(page, 'document.getElementById("notice").textContent');
  assert.ok(/approved/.test(approvalNotice), 'approval notice: ' + approvalNotice);
  const approvalAfter = await evaluate(page, 'document.getElementById("approvals").innerText');
  assert.ok(/No pending approval/.test(approvalAfter), 'the queue emptied: ' + approvalAfter);
  steps.push('approving in the page records the decision and empties the queue');

  // ---- kill switch: typed phrase, armed state, disarm --------------------------------------
  await evaluate(page, `(() => {
    document.getElementById('killswitch-phrase').value = 'arm';
    document.getElementById('killswitch-arm').click();
    return true;
  })()`);
  await new Promise((resolve) => setTimeout(resolve, 600));
  const phraseRefusal = await evaluate(page, 'document.getElementById("notice").textContent');
  assert.ok(/ARM KILL SWITCH/.test(phraseRefusal), 'phrase refusal: ' + phraseRefusal);

  await evaluate(page, `(() => {
    document.getElementById('killswitch-phrase').value = 'ARM KILL SWITCH';
    document.getElementById('killswitch-arm').click();
    return true;
  })()`);
  await waitFor(page, 'document.getElementById("killswitch-state").textContent.includes("ARMED")', 'the armed state');
  const armedHealth = await fetch(base + '/health').then((response) => response.json());
  assert.equal(armedHealth.controls.kill_switch, true, 'the switch is really on in the Worker');
  const armedRefusal = await fetch(base + '/v1/verify', { method: 'POST',
    headers: { 'content-type': 'application/json' }, body: JSON.stringify({ token: 'x' }) });
  assert.equal(armedRefusal.status, 503, 'a client operation is refused while armed');
  steps.push('the kill switch arms only with the typed phrase and refuses client operations (503)');

  await evaluate(page, 'document.getElementById("killswitch-arm").click()');
  await waitFor(page, 'document.getElementById("killswitch-state").textContent.includes("DISARMED")', 'the disarmed state');
  steps.push('the kill switch disarms from the same page while armed');

  // ---- a credential created, edited and revoked in the page --------------------------------
  await evaluate(page, `(() => {
    const form = document.getElementById('create-form');
    form.querySelector('[name=name]').value = 'ChatGPT connector';
    form.querySelector('[name=kind]').value = 'chatgpt';
    form.querySelector('[name=scopes]').value = 'mcp.access rfq.read';
    form.querySelector('[name=platform_mode]').value = 'selected';
    const select = document.getElementById('create-platforms');
    for (const option of select.options) option.selected = ['made-eg', 'tenders-sa'].includes(option.value);
    form.dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }));
    return true;
  })()`);
  await waitFor(page, 'document.querySelector("#secret code") && document.querySelector("#secret code").textContent.length > 20',
    'the once-only secret');
  const issuedToken = await evaluate(page, 'document.querySelector("#secret code").textContent');
  const createOptions = await evaluate(page, 'document.querySelectorAll("#create-platforms option").length');
  assert.equal(createOptions, expectedPlatforms, 'the grant picker is filled from the bridge registry');
  steps.push('a credential is issued with a platform grant chosen from the bridge registry (' + createOptions + ' options)');

  await waitFor(page, '[...document.querySelectorAll("#clients tr")].some((row) => row.textContent.includes("ChatGPT connector"))',
    'the new client row');
  await evaluate(page, `(() => {
    const row = [...document.querySelectorAll('#clients tr')].find((entry) => entry.textContent.includes('ChatGPT connector'));
    row.querySelector('select').value = 'all';
    [...row.querySelectorAll('button')].find((button) => button.textContent === 'save grant').click();
    return true;
  })()`);
  await new Promise((resolve) => setTimeout(resolve, 1500));
  const grantNotice = await evaluate(page, 'document.getElementById("notice").textContent');
  assert.ok(/grant updated/.test(grantNotice), 'grant notice: ' + grantNotice);
  steps.push('the same credential is edited in place (platform grant saved)');

  await evaluate(page, 'window.confirm = () => true');
  await evaluate(page, `(() => {
    const row = [...document.querySelectorAll('#clients tr')].find((entry) => entry.textContent.includes('ChatGPT connector'));
    [...row.querySelectorAll('button')].find((button) => button.textContent === 'revoke').click();
    return true;
  })()`);
  await waitFor(page, `(() => {
    const row = [...document.querySelectorAll('#clients tr')].find((entry) => entry.textContent.includes('ChatGPT connector'));
    return row && /revoked/.test(row.innerText);
  })()`, 'the revoked state');
  steps.push('the credential is revoked, closing the create → edit → revoke cycle');

  // ---- the RFQ panel tells the truth about the bridge it is talking to ---------------------
  await waitFor(page, '/refused by the bridge/.test(document.getElementById("rfq-note").textContent)',
    'the RFQ panel');
  const rfqNote = await evaluate(page, 'document.getElementById("rfq-note").textContent');
  assert.ok(/no owner service route for \/api\/ai\/central\/requests/.test(rfqNote),
    'the bridge text is relayed: ' + rfqNote);
  const deleteDisabled = await evaluate(page, 'document.getElementById("rfq-delete").disabled');
  assert.equal(deleteDisabled, true, 'delete is disabled until a row is opened');
  const deleteTitle = await evaluate(page, 'document.getElementById("rfq-delete").title');
  assert.ok(/Open a request/.test(deleteTitle), 'delete reason: ' + deleteTitle);
  steps.push('the RFQ panel shows the bridge refusal verbatim and holds delete until a row is open');

  // ---- sector administration, from the bridge's own rows ----------------------------------
  await waitFor(page, 'document.querySelectorAll("#sector-rows tr").length > 0', 'the sector rows');
  const sectorNote = await evaluate(page, 'document.getElementById("sector-note").textContent');
  assert.ok(/1 sector\(s\) on the bridge/.test(sectorNote), 'sector note: ' + sectorNote);
  const sectorRow = await evaluate(page, 'document.getElementById("sector-rows").innerText');
  assert.ok(/Construction/.test(sectorRow), 'sector row: ' + sectorRow);
  steps.push('the sector panel lists the bridge sectors with their request counts');

  // ---- a full backup: 428 in the page, approved in the page, then queued -------------------
  await evaluate(page, `(() => {
    const form = document.getElementById('backup-form');
    form.querySelector('[name=kind]').value = 'full';
    form.querySelector('[name=preset]').value = 'today';
    form.dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }));
    return true;
  })()`);
  await waitFor(page, '!document.getElementById("backup-approval").classList.contains("hidden")',
    'the approval panel');
  const approvalText = await evaluate(page, 'document.getElementById("backup-approval").innerText');
  assert.ok(/needs the owner.s approval/.test(approvalText), 'approval panel: ' + approvalText);
  assert.ok(/backup_create/.test(approvalText), 'the operation is named: ' + approvalText);
  assert.ok(/approve and retry/.test(approvalText), 'the control exists: ' + approvalText);
  steps.push('a full backup is refused 428 and the page offers the exact approval');

  await evaluate(page, `(() => {
    const button = [...document.querySelectorAll('#backup-approval button')]
      .find((entry) => entry.textContent === 'approve and retry');
    button.click();
    return true;
  })()`);
  await waitFor(page, '/completed after approval/.test(document.getElementById("notice").textContent)',
    'the approved backup');
  const approvedNotice = await evaluate(page, 'document.getElementById("notice").textContent');
  assert.ok(/full backup completed after approval/.test(approvedNotice),
    'approval notice: ' + approvedNotice);
  const jobPanel = await evaluate(page, 'document.getElementById("backup-job").innerText');
  assert.ok(/bkp_browser2|queued|0%/.test(jobPanel), 'the queued job is shown: ' + jobPanel);
  const approvalHidden = await evaluate(page, 'document.getElementById("backup-approval").classList.contains("hidden")');
  assert.equal(approvalHidden, true, 'the approval control goes away once it is spent');
  steps.push('approving in the page files the approval and the identical request is queued');

  const html = await evaluate(page, 'document.documentElement.outerHTML');
  assert.ok(!/localStorage|sessionStorage/.test(html), 'no token storage in the live DOM');
  assert.ok(!html.includes(OWNER), 'the owner master credential is not in the page');
  assert.ok(!html.includes(SERVICE), 'the service credential is not in the page');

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
  if (real) {
    real.child.kill();
    try { rmSync(real.dataDir, { recursive: true, force: true }); } catch { /* windows handle */ }
  }
}
