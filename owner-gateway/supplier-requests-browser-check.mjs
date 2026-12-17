/**
 * RC.2.1 browser check — the supplier-request panel, in a real Chromium, against the real bridge.
 *
 * No Playwright and no wrangler: `worker.fetch` is served by a tiny Node adapter over the real
 * D1-shaped SQLite shim, and the backend is `python -m ai_bridge` on loopback with a throw-away
 * data directory. So the rows this script creates, edits and deletes are stored by the same
 * engine the production console talks to — including the mirrored `/api/ai/supplier-requests`
 * family RC.2.1 added and the supplier-request fields the bridge requires (`contact`,
 * `products`, `email`, `phone`, `whatsapp`, `source_platform`, `received_at`). What this proves
 * is that the panel administers that family over the wire, and says which family it used.
 *
 *   node supplier-requests-browser-check.mjs
 *
 * SHOT_DIR=<dir> writes screenshots; CHROME_PATH points at a Chromium binary.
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

const OWNER = 'own_sr_browser_credential';
const SERVICE = 'svc_sr_browser_credential_0123456789';
const SIGNING = 'signing-key-for-the-sr-browser-check';
const APPROVAL = 'approval_key_for_the_sr_browser_check';
const SHOT = process.env.SHOT_DIR || '';

process.on('uncaughtException', (error) => { console.error('FAIL:', (error && error.stack) || error); process.exit(1); });
process.on('unhandledRejection', (error) => { console.error('FAIL:', (error && error.stack) || error); process.exit(1); });

// ---------------------------------------------------------------------------------------------
// D1 shim (schema + migrations, exactly like a migrated deployment)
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

async function freePort() {
  return new Promise((resolve, reject) => {
    const probe = net.createServer();
    probe.once('error', reject);
    probe.listen(0, '127.0.0.1', () => {
      const port = probe.address().port;
      probe.close(() => resolve(port));
    });
  });
}

/** The real engineer bridge, loopback, throw-away data directory, one publication target. */
async function realBridge() {
  const port = await freePort();
  const dataDir = mkdtempSync(path.join(tmpdir(), 'rc21-bridge-'));
  const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
  const child = spawn(process.env.PYTHON || 'python',
    ['-m', 'ai_bridge', '--port', String(port), '--data-dir', dataDir, '--ui-origin', 'http://127.0.0.1:8788'],
    { cwd: root, env: { ...process.env, OWNER_SERVICE_KEY: SERVICE, OWNER_APPROVAL_KEY: APPROVAL,
      PYTHONPATH: root }, stdio: ['ignore', 'ignore', 'pipe'] });
  let stderr = '';
  child.stderr.on('data', (chunk) => { stderr += String(chunk); });
  const origin = 'http://127.0.0.1:' + port;
  let up = false;
  const started = Date.now();
  while (Date.now() - started < 120000) {
    if (child.exitCode !== null) break;
    try { if ((await fetch(origin + '/api/ai/status')).ok) { up = true; break; } } catch { /* not up yet */ }
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
  if (!up) throw new Error('the real bridge did not start: ' + stderr.slice(-800));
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

  // One ordinary RFQ, seeded through the service route the console itself uses, so the RFQ
  // panel has a real row to show next to the supplier-request panel.
  const seeded = await fetch(origin + '/api/ai/central/draft', { method: 'POST',
    headers: { 'x-owner-service-key': SERVICE, 'content-type': 'application/json' },
    body: JSON.stringify({ revision: 0, record: {
      id: 'RFQ-BROWSER-1',
      title: { ar: 'توريد تروس', en: 'Gearbox supply' },
      company: { ar: 'شركة النيل', en: 'Nile Materials' },
      sector: { ar: 'إنشاءات', en: 'Construction' },
      description: { ar: '<p>وصف</p>', en: '<p>Rich <b>text</b></p>' },
      location: { ar: 'مصر', en: 'Egypt' },
      platform: 'supply', status: 'draft', expiry: '2027-12-31', collection: 'active',
      reporting: { platformId: 'made-eg', reference: 'RFQ-BROWSER-1' },
      offers: [], activity: [] } }) });
  assert.equal(seeded.status, 201, 'the seed RFQ was accepted: ' + (await seeded.text()));
  return { origin, child, dataDir };
}

/** The Worker, over a real HTTP server, so the page talks to it exactly as it does in production. */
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
    const response2 = result.headers.get('set-cookie');
    if (!cookies.length && response2) out['set-cookie'] = response2;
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
  const profile = mkdtempSync(path.join(tmpdir(), 'rc21-chrome-'));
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

const steps = [];
let real = null;
let adapter = null;
let chrome = null;
let base = '';
try {
  real = await realBridge();
  const env = { DB: new D1(), OWNER_TOKEN: OWNER, SIGNING_KEY: SIGNING, TOKEN_TTL_SECONDS: '3600',
    BRIDGE_ORIGIN: real.origin, OWNER_SERVICE_KEY: SERVICE, ALLOW_DEVELOPMENT_ORIGINS: '1',
    OWNER_APPROVAL_KEY: APPROVAL };
  adapter = await workerServer(env);
  base = adapter.base;

  chrome = await launchChrome();
  const page = await pageSocket(chrome.port, base + '/owner');
  await page.send('Runtime.enable');
  await page.send('Page.enable');
  await page.send('Log.enable');
  await waitFor(page, 'document.readyState === "complete" && !!document.getElementById("owner-token")', 'the login form');
  steps.push('console page loads from the Worker');

  await evaluate(page, `(() => {
    document.getElementById('owner-token').value = ${JSON.stringify(OWNER)};
    document.getElementById('login-form').dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }));
    return true;
  })()`);
  await waitFor(page, 'document.getElementById("app") && !document.getElementById("app").classList.contains("hidden")',
    'the authenticated console');
  steps.push('owner signs in from the console form');

  // ---- both panels render, and the switch is what decides which one is on screen ----------
  await waitFor(page, 'document.querySelectorAll("#rfq-rows tr").length > 0', 'the RFQ rows');
  const panels = await evaluate(page, `(() => {
    const rfq = document.getElementById('rfq-panel');
    const sr = document.getElementById('sr-panel');
    return { rfq: !!rfq, sr: !!sr, rfqVisible: rfq && rfq.offsetHeight > 0,
      srHidden: sr && sr.classList.contains('hidden'),
      rfqTitle: rfq ? rfq.querySelector('h2').textContent : '',
      srTitle: sr ? sr.querySelector('h2').textContent : '',
      rows: document.querySelectorAll('#rfq-rows tr').length,
      note: document.getElementById('rfq-note').textContent };
  })()`);
  assert.equal(panels.rfq, true, 'the RFQ panel exists');
  assert.equal(panels.sr, true, 'the supplier-request panel exists');
  assert.equal(panels.rfqVisible, true, 'the RFQ panel renders');
  assert.equal(panels.srHidden, true, 'the supplier panel starts hidden behind the switch');
  assert.equal(panels.rfqTitle, 'RFQ administration');
  assert.equal(panels.srTitle, 'Supplier requests');
  assert.ok(/1 request\(s\)/.test(panels.note), 'the RFQ list is a real bridge listing: ' + panels.note);
  assert.ok(/0 supplier request\(s\) also stored/.test(panels.note),
    'and it reports the other type separately: ' + panels.note);
  steps.push('both request panels render; the RFQ panel lists one real bridge row and reports 0 supplier requests');

  // ---- the type switch -------------------------------------------------------------------
  await evaluate(page, 'document.getElementById("sr-show").click()');
  await waitFor(page, '!document.getElementById("sr-panel").classList.contains("hidden")', 'the supplier panel');
  await waitFor(page, '!document.getElementById("sr-note").textContent.startsWith("loading")', 'the supplier listing');
  const switched = await evaluate(page, `(() => ({
    rfqHidden: document.getElementById('rfq-panel').classList.contains('hidden'),
    srVisible: document.getElementById('sr-panel').offsetHeight > 0,
    note: document.getElementById('sr-note').textContent,
    counts: document.getElementById('request-switch-counts').textContent }))()`);
  assert.equal(switched.rfqHidden, true, 'the switch hides the RFQ list');
  assert.equal(switched.srVisible, true, 'and shows the supplier list');
  assert.ok(/0 supplier request\(s\)/.test(switched.note), 'the supplier list starts empty: ' + switched.note);
  assert.ok(/narrowed by the bridge/.test(switched.note),
    'the panel says which authority applied the type: ' + switched.note);
  assert.ok(/\/api\/ai\/supplier-requests/.test(switched.note) && /applied by the bridge/.test(switched.note),
    'and which family answered: ' + switched.note);
  assert.ok(/1 RFQ\(s\)/.test(switched.counts), 'the switch reports both totals: ' + switched.counts);
  steps.push('the type switch moves between the two lists and reports both totals');

  // ---- create through the SR panel --------------------------------------------------------
  await evaluate(page, `(() => {
    document.getElementById('sr-target').value = 'made-eg';
    document.getElementById('sr-kind').value = 'supply';
    document.getElementById('sr-expiry').value = '2027-06-30';
    document.getElementById('sr-title-ar').value = 'طلب توريد مضخات';
    document.getElementById('sr-title-en').value = 'Pump supply request';
    document.getElementById('sr-company-ar').value = 'الإسكندرية للمضخات';
    document.getElementById('sr-company-en').value = 'Alex Pumps';
    document.getElementById('sr-contact-ar').value = 'أحمد فتحي';
    document.getElementById('sr-contact-en').value = 'Ahmed Fathy';
    document.getElementById('sr-products-ar').value = 'مضخات مياه';
    document.getElementById('sr-products-en').value = 'Water pumps';
    document.getElementById('sr-email').value = 'ahmed@alexpumps.example';
    document.getElementById('sr-phone').value = '+20 100 123 4567';
    document.getElementById('sr-whatsapp').value = '+20 100 123 4567';
    document.getElementById('sr-website').value = 'https://alexpumps.example';
    document.getElementById('sr-source-platform').value = 'made-eg';
    document.getElementById('sr-received-at').value = '2026-12-01';
    document.getElementById('sr-sector-ar').value = 'مياه';
    document.getElementById('sr-sector-en').value = 'Water';
    document.getElementById('sr-location-ar').value = 'مصر';
    document.getElementById('sr-location-en').value = 'Egypt';
    document.getElementById('sr-desc-en').innerHTML = '<p>Please quote a <b>pump curve</b></p>';
    document.getElementById('sr-desc-ar').innerHTML = '<p>يرجى تقديم المنحنى</p>';
    document.getElementById('sr-form').dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }));
    return true;
  })()`);
  await waitFor(page, '/saved SR-[A-Z0-9]+/.test(document.getElementById("notice").textContent)', 'the created supplier request');
  const createdNotice = await evaluate(page, 'document.getElementById("notice").textContent');
  assert.match(createdNotice, /saved SR-[A-Z0-9]+ at revision 1 \(pending_review\)/, createdNotice);
  const createdId = /saved (SR-[A-Z0-9]+)/.exec(createdNotice)[1];
  steps.push('a supplier request is created from the panel (' + createdId + ')');

  await waitFor(page, 'document.querySelectorAll("#sr-rows tr").length > 0 && !/No supplier request/.test(document.getElementById("sr-rows").innerText)',
    'the supplier row');
  const srRows = await evaluate(page, 'document.getElementById("sr-rows").innerText');
  assert.ok(srRows.includes(createdId), 'the new row is listed: ' + srRows);
  assert.ok(srRows.includes('Alex Pumps'), 'with its company: ' + srRows);
  assert.ok(!/RFQ-BROWSER-1/.test(srRows), 'and never with the RFQ row');

  // The RFQ list still holds exactly its own row.
  await evaluate(page, 'document.getElementById("rfq-show").click()');
  await waitFor(page, '!document.getElementById("rfq-panel").classList.contains("hidden")', 'the RFQ panel again');
  await new Promise((resolve) => setTimeout(resolve, 800));
  const rfqRows = await evaluate(page, 'document.getElementById("rfq-rows").innerText');
  assert.ok(rfqRows.includes('RFQ-BROWSER-1'), 'the RFQ list keeps its row: ' + rfqRows);
  assert.ok(!rfqRows.includes(createdId), 'and never gains the supplier request');
  steps.push('the two lists stay separate in both directions');

  // ---- edit through the SR panel ----------------------------------------------------------
  await evaluate(page, 'document.getElementById("sr-show").click()');
  await waitFor(page, '!document.getElementById("sr-panel").classList.contains("hidden")', 'the supplier panel');
  await evaluate(page, `(() => {
    const row = [...document.querySelectorAll('#sr-rows tr')].find((entry) => entry.textContent.includes(${JSON.stringify(createdId)}));
    [...row.querySelectorAll('button')].find((button) => button.textContent === 'edit').click();
    return true;
  })()`);
  await waitFor(page, 'document.getElementById("sr-id").value === ' + JSON.stringify(createdId), 'the editor');
  await evaluate(page, `(() => {
    document.getElementById('sr-title-en').value = 'Edited pump request';
    document.getElementById('sr-form').dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }));
    return true;
  })()`);
  await waitFor(page, '/at revision 2/.test(document.getElementById("notice").textContent)', 'the edit');
  assert.match(await evaluate(page, 'document.getElementById("notice").textContent'), /at revision 2/);
  steps.push('the same supplier request is edited at the bridge (revision 2)');

  // ---- delete: typed phrase, then the owner approval ---------------------------------------
  await evaluate(page, `(() => {
    const row = [...document.querySelectorAll('#sr-rows tr')].find((entry) => entry.textContent.includes(${JSON.stringify(createdId)}));
    [...row.querySelectorAll('button')].find((button) => button.textContent === 'delete').click();
    return true;
  })()`);
  await waitFor(page, 'document.getElementById("sr-id").value === ' + JSON.stringify(createdId), 'the delete target');
  await evaluate(page, 'document.getElementById("sr-delete").click()');
  await waitFor(page, 'document.getElementById("notice").textContent.includes("type ")', 'the phrase refusal');
  const phraseRefusal = await evaluate(page, 'document.getElementById("notice").textContent');
  assert.ok(phraseRefusal.includes('DELETE ' + createdId), 'the phrase names the record: ' + phraseRefusal);
  steps.push('delete refuses without the typed phrase');

  await evaluate(page, `(() => {
    document.getElementById('sr-confirm').value = ${JSON.stringify('DELETE ' + createdId)};
    document.getElementById('sr-delete').click();
    return true;
  })()`);
  await waitFor(page, '!document.getElementById("sr-approval").classList.contains("hidden")', 'the approval panel');
  const approvalText = await evaluate(page, 'document.getElementById("sr-approval").innerText');
  assert.ok(/needs the owner.s approval/.test(approvalText), 'the approval panel: ' + approvalText);
  assert.ok(/supplier_request_delete/.test(approvalText),
    'the operation is named by the family that serves it: ' + approvalText);
  steps.push('the delete is refused 428 and the panel offers the exact approval');

  await evaluate(page, `(() => {
    const button = [...document.querySelectorAll('#sr-approval button')].find((entry) => entry.textContent === 'approve and retry');
    button.click();
    return true;
  })()`);
  await waitFor(page, 'document.getElementById("notice").textContent.includes("deleted ")', 'the deletion');
  const deletedNotice = await evaluate(page, 'document.getElementById("notice").textContent');
  assert.match(deletedNotice, new RegExp('deleted ' + createdId + ' · archived, still restorable'));
  await waitFor(page, '!document.getElementById("sr-rows").innerText.includes(' + JSON.stringify(createdId) + ')',
    'the row leaving the list');
  steps.push('approved in the page, the supplier request is archived and leaves the active list');

  // ---- the disconnected verifications ------------------------------------------------------
  const html = await evaluate(page, 'document.documentElement.outerHTML');
  assert.ok(!html.includes(OWNER), 'the owner master credential is not in the page');
  assert.ok(!html.includes(SERVICE), 'the service credential is not in the page');
  assert.ok(!/localStorage|sessionStorage/.test(html), 'no token storage in the live DOM');
  const storage = await evaluate(page, 'JSON.stringify({ local: Object.keys(localStorage), session: Object.keys(sessionStorage) })');
  assert.equal(storage, '{"local":[],"session":[]}', 'no token storage: ' + storage);

  // An unauthorized caller: no cookie at all, and a cookie without the CSRF header.
  const anonymous = await fetch(base + '/v1/owner/supplier-requests');
  assert.equal(anonymous.status, 401, 'no session is a 401');
  const login = await fetch(base + '/v1/owner/login', { method: 'POST',
    headers: { 'content-type': 'application/json' }, body: JSON.stringify({ token: OWNER }) });
  assert.equal(login.status, 200);
  const cookie = login.headers.getSetCookie().map((entry) => entry.split(';')[0]).join('; ');
  const noCsrf = await fetch(base + '/v1/owner/supplier-requests/SR-ANYTHING', { method: 'DELETE',
    headers: { cookie, 'content-type': 'application/json' }, body: JSON.stringify({ confirm: 'DELETE SR-ANYTHING' }) });
  assert.equal(noCsrf.status, 403, 'a session without its CSRF token is a 403');
  assert.equal((await noCsrf.json()).error, 'csrf_required');
  steps.push('an unauthorized session gets 401, a session without its CSRF token gets 403');

  const exceptions = page.events.filter((event) => event.method === 'Runtime.exceptionThrown');
  assert.equal(exceptions.length, 0, 'page exceptions: ' + JSON.stringify(exceptions).slice(0, 400));
  const entries = page.events.filter((event) => event.method === 'Log.entryAdded'
    && event.params && event.params.entry && event.params.entry.level === 'error')
    .map((event) => event.params.entry);
  const scriptErrors = entries.filter((entry) => entry.source !== 'network');
  assert.equal(scriptErrors.length, 0, 'console errors: ' + JSON.stringify(scriptErrors).slice(0, 400));
  // Chromium logs every non-2xx fetch at `log` level. The page displays these refusals instead of
  // throwing on them, so the only entries allowed here are the measured ones: the approval demand
  // (428) the panel handles with its approve-and-retry control. The family probe answers 200 on
  // this bridge, so a 404 would be a finding, not an expected entry.
  const network = entries.filter((entry) => entry.source === 'network');
  for (const entry of network) {
    assert.match(String(entry.text), /428/,
      'unexpected refused request: ' + String(entry.text) + ' ' + String(entry.url || ''));
  }
  steps.push('zero page exceptions, zero script errors; the only refused request is the 428 '
    + 'approval the page displays (' + network.length + ' entry/entries)');

  if (SHOT) {
    const srShot = await page.send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true });
    writeFileSync(path.join(SHOT, 'supplier-requests-panel.png'), Buffer.from(srShot.data, 'base64'));
  }
  page.close();
  console.log(JSON.stringify({ ok: true, steps, base, createdId, bridge: real.origin }));
  process.exitCode = 0;
} finally {
  if (chrome && chrome.child) chrome.child.kill();
  if (adapter) adapter.server.close();
  if (real) {
    real.child.kill();
    try { rmSync(real.dataDir, { recursive: true, force: true }); } catch { /* windows handle */ }
  }
}
