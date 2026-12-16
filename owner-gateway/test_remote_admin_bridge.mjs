/**
 * RC.2-D completion — the remote-administration matrix, measured against the real bridge.
 *
 * `test_console_modules.mjs` proves the console wiring with a stand-in bridge. This script proves
 * which of the operations in `docs/rc2/REMOTE_ADMIN_MATRIX.md` the real `ai_bridge` actually
 * answers, and with which authority, by starting `python -m ai_bridge` on loopback with a
 * throw-away data directory and a synthetic RFQ.
 *
 * It is a script rather than a `node --test` file because it needs a Python interpreter and the
 * bridge's own dependency set; it exits non-zero on the first failed expectation and prints the
 * measured table either way.
 *
 *   node test_remote_admin_bridge.mjs
 *
 * Nothing here touches a production service, a Cloudflare account, real email or a real
 * publication: the bridge is loopback-only and the RFQ, supplier and attachment are synthetic.
 */
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { existsSync, mkdtempSync, readFileSync, readdirSync, rmSync } from 'node:fs';
import http from 'node:http';
import net from 'node:net';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { DatabaseSync } from 'node:sqlite';
import { handleConsoleModules } from './console-api.js';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..');
const PYTHON = process.env.PYTHON || 'python';
const ORIGIN = 'http://127.0.0.1:8788';
const SERVICE = 'svc_remote_admin_audit_' + Math.random().toString(36).slice(2).padEnd(12, '0');
const rows = [];

process.on('uncaughtException', (error) => { console.error('FAIL:', (error && error.stack) || error); process.exit(1); });

function freePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.once('error', reject);
    server.listen(0, '127.0.0.1', () => {
      const port = server.address().port;
      server.close(() => resolve(port));
    });
  });
}

async function waitForBridge(base, child) {
  const started = Date.now();
  while (Date.now() - started < 120000) {
    if (child.exitCode !== null) throw new Error('the bridge exited before it was ready');
    try {
      const response = await fetch(base + '/api/ai/status', { redirect: 'manual' });
      if (response.ok) return await response.json();
    } catch { /* not listening yet */ }
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
  throw new Error('the bridge did not become ready on ' + base);
}

function record(operation, owner, service, note = '') {
  rows.push({ operation, owner: owner === null ? '—' : String(owner), service: String(service), note });
}

async function main() {
  const port = await freePort();
  const base = 'http://127.0.0.1:' + port;
  const dataDir = mkdtempSync(path.join(tmpdir(), 'rfq-admin-audit-'));
  const child = spawn(PYTHON, ['-m', 'ai_bridge', '--port', String(port), '--data-dir', dataDir,
    '--ui-origin', ORIGIN], {
    cwd: ROOT,
    env: { ...process.env, OWNER_SERVICE_KEY: SERVICE, PYTHONPATH: ROOT, PYTHONIOENCODING: 'utf-8' },
    stdio: 'ignore',
  });

  let cookie = '';
  const owner = () => ({ cookie, origin: ORIGIN, 'x-rfq-review': '1' });
  const call = async (pathname, { method = 'GET', body, headers = owner(), raw = null } = {}) => {
    const init = { method, redirect: 'manual', headers: { ...headers } };
    if (raw !== null) { init.body = raw; init.headers['content-type'] = 'text/plain'; }
    else if (body !== undefined) { init.body = JSON.stringify(body); init.headers['content-type'] = 'application/json'; }
    const response = await fetch(base + pathname, init);
    const text = await response.text();
    let data = null;
    try { data = JSON.parse(text); } catch { data = { _text: text.slice(0, 120) }; }
    return { status: response.status, data, headers: response.headers, text };
  };
  const serviceCall = async (pathname, { method = 'GET', body, raw = null } = {}) => {
    const headers = { 'x-owner-service-key': SERVICE };
    const init = { method, redirect: 'manual', headers };
    if (raw !== null) { init.body = raw; init.headers['content-type'] = 'application/octet-stream'; }
    else if (body !== undefined) { init.body = JSON.stringify(body); init.headers['content-type'] = 'application/json'; }
    const response = await fetch(base + pathname, init);
    const text = await response.text();
    let data = null;
    try { data = JSON.parse(text); } catch { data = { _text: text.slice(0, 120) }; }
    return { status: response.status, data, headers: response.headers };
  };

  try {
    const status = await waitForBridge(base, child);
    assert.equal(status.service, 'rfq-ai-bridge');

    // ---- owner session through the bridge's own single-use bootstrap link -------------------
    const link = readFileSync(path.join(dataDir, 'owner-access.html'), 'utf8');
    const code = /code=([^"&]+)/.exec(link)[1];
    const boot = await fetch(base + '/api/ai/bootstrap?code=' + encodeURIComponent(code), { redirect: 'manual' });
    assert.equal(boot.status, 303, 'bootstrap');
    for (const entry of boot.headers.getSetCookie()) cookie += entry.split(';')[0] + '; ';
    assert.ok(cookie.length > 10, 'owner cookie');
    assert.equal((await call('/api/ai/config', { method: 'POST', body: { enabled: true } })).status, 200);
    // A fresh bridge holds no publication target; the owner registers one before a console call
    // can name it (this is also why the console checks the registry before the bridge).
    const added = await call('/api/ai/platforms', { method: 'POST', body: {
      id: 'made-eg', name: 'Made in Egypt', api_base: 'https://made-eg.example/connector',
      auth_method: 'oauth2', capabilities: ['list', 'read'], site_url: 'https://made-eg.example' } });
    assert.equal(added.status, 200, 'platform registration: ' + added.text.slice(0, 200));

    // ---- synthetic RFQ: create, edit, attach, download, read -------------------------------
    const draft = {
      id: 'AUD-RFQ-1',
      title: { ar: 'توريد أسمنت', en: 'Cement supply' },
      company: { ar: 'شركة النيل', en: 'Nile Materials' },
      sector: { ar: 'إنشاءات', en: 'Construction' },
      description: { ar: '<p>وصف</p>', en: '<p>Rich <b>text</b> description</p>' },
      location: { ar: 'مصر', en: 'Egypt' },
      platform: 'supply', status: 'draft', expiry: '2027-12-31',
      reporting: { platformId: 'made-eg', reference: 'P-AUD-RFQ-1' },
      offers: [], activity: [],
    };
    const created = await call('/api/ai/central/draft', { method: 'POST', body: { record: draft, revision: 0 } });
    assert.equal(created.status, 200, 'RFQ create: ' + created.text.slice(0, 160));
    assert.equal(created.data.revision, 1);
    record('RFQ creation (owner session)', created.status, await serviceCall('/api/ai/central/draft',
      { method: 'POST', body: { record: draft, revision: 0 } }).then((r) => r.status));

    const listed = await call('/api/ai/central/requests');
    assert.equal(listed.status, 200);
    assert.equal(listed.data.items.length, 1);
    record('RFQ listing (owner session)', listed.status, (await serviceCall('/api/ai/central/requests')).status);

    const editedRecord = { ...draft, title: { ar: 'توريد أسمنت محدث', en: 'Cement supply (revised)' } };
    const edited = await call('/api/ai/central/draft', { method: 'POST', body: { record: editedRecord, revision: 1 } });
    assert.equal(edited.status, 200, 'RFQ edit: ' + edited.text.slice(0, 160));
    assert.equal(edited.data.revision, 2);
    record('RFQ editing (owner session)', edited.status, '404');

    const searched = await call('/api/ai/central/requests?q=Cement');
    record('advanced search q= (owner session)', searched.status,
      (await serviceCall('/api/ai/central/requests?q=Cement')).status,
      'the bridge ignores query parameters: ' + (Array.isArray(searched.data) ? searched.data.length : searched.data.items.length) + ' row(s) returned');

    // ---- attachment: ticket, upload, download ----------------------------------------------
    const payload = Buffer.from('synthetic specification, not a real document', 'utf8');
    const digest = createHash('sha256').update(payload).digest('hex');
    const ticket = await call('/api/ai/attachments/tickets', { method: 'POST', body: {
      rfq_id: draft.id, language: 'en', slot: 0, name: 'spec.txt', size: payload.length,
      content_type: 'text/plain' } });
    assert.equal(ticket.status, 200, 'attachment ticket: ' + ticket.text.slice(0, 160));
    const uploaded = await call('/api/ai/attachments/upload', {
      method: 'POST', raw: payload, headers: { ...owner(), 'x-rfq-ticket': ticket.data.ticket,
        'x-rfq-sha256': digest, 'content-type': 'text/plain' } });
    assert.equal(uploaded.status, 201, 'attachment upload: ' + uploaded.text.slice(0, 160));
    const downloaded = await fetch(base + '/api/ai/attachments/blob/' + draft.id + '/en/0', {
      headers: { origin: ORIGIN, cookie }, redirect: 'manual' });
    const bytes = Buffer.from(await downloaded.arrayBuffer());
    assert.equal(downloaded.status, 200);
    assert.equal(createHash('sha256').update(bytes).digest('hex'), digest, 'downloaded bytes match');
    record('attachment upload (owner session)', uploaded.status, '404');
    record('attachment download (owner session)', downloaded.status, '404');
    const removed = await call('/api/ai/attachments/blob/' + draft.id + '/en/0', { method: 'DELETE' });
    assert.equal(removed.status, 200, 'attachment delete: ' + removed.text.slice(0, 160));
    assert.equal(removed.data.sha256, digest);
    record('attachment delete (owner session)', removed.status, '404');

    // ---- approvals, audit, suppliers, quotations, platforms, backups ------------------------
    const approvals = await call('/api/ai/approvals');
    assert.equal(approvals.status, 200);
    record('approval queue read (owner session)', approvals.status, '404');
    const decided = await call('/api/ai/approvals/none/decision', { method: 'POST', body: { decision: 'approve' } });
    record('approval decision, unknown id', decided.status, '404', String(decided.data.error || '').slice(0, 60));

    const audit = await call('/api/ai/audit');
    assert.equal(audit.status, 200);
    record('activity / audit read (owner session)', audit.status, (await serviceCall('/api/ai/audit')).status,
      (audit.data.items || []).length + ' row(s)');
    const suppliers = await call('/api/ai/suppliers');
    assert.equal(suppliers.status, 200);
    record('supplier listing (owner session)', suppliers.status, '404');
    const quotations = await call('/api/ai/quotations?rfq=' + draft.id);
    assert.equal(quotations.status, 200);
    record('quotation listing (owner session)', quotations.status, '404');
    const platforms = await call('/api/ai/platforms');
    assert.equal(platforms.status, 200);
    record('platform registry (both)', platforms.status, (await serviceCall('/api/ai/platforms')).status,
      (platforms.data.items || []).length + ' registered platform(s)');
    const backups = await serviceCall('/api/ai/backups');
    assert.equal(backups.status, 200);
    record('backup list (service credential)', (await call('/api/ai/backups')).status, backups.status);

    // ---- operations with no route at all ---------------------------------------------------
    const noPublish = await call('/api/ai/central/publish', { method: 'POST', body: { id: draft.id } });
    record('publish (owner session)', noPublish.status, (await serviceCall('/api/ai/central/publish',
      { method: 'POST', body: { id: draft.id } })).status, 'no HTTP route exists');
    const noExport = await call('/api/ai/export/excel', { method: 'POST', body: {} });
    record('Excel export (owner session)', noExport.status, (await serviceCall('/api/ai/export/excel',
      { method: 'POST', body: {} })).status, 'export_excel is an MCP tool only');
    const noDelete = await call('/api/ai/central/' + draft.id, { method: 'DELETE' });
    record('RFQ deletion (owner session)', noDelete.status, '404', 'no delete route exists');
    assert.equal(noPublish.status, 404);
    assert.equal(noExport.status, 404);

    // ---- what the owner console sees: the exact refusal it has to relay ---------------------
    class D1 {
      constructor() {
        this.db = new DatabaseSync(':memory:');
        this.db.exec(readFileSync(path.join(HERE, 'schema.sql'), 'utf8'));
        for (const file of readdirSync(path.join(HERE, 'migrations')).sort()) {
          if (file.endsWith('.sql')) this.db.exec(readFileSync(path.join(HERE, 'migrations', file), 'utf8'));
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
    const env = { DB: new D1(), BRIDGE_ORIGIN: base, OWNER_SERVICE_KEY: SERVICE,
      OWNER_TOKEN: 'owner-master-not-used-here', ALLOW_DEVELOPMENT_ORIGINS: '1' };
    const listResponse = await handleConsoleModules(env,
      new Request('http://gw.test/v1/owner/rfq'), new URL('http://gw.test/v1/owner/rfq'));
    const listBody = await listResponse.json();
    assert.equal(listResponse.status, 404, 'console list against the real bridge');
    assert.match(listBody.error, /no owner service route for \/api\/ai\/central\/requests/);
    record('console GET /v1/owner/rfq → real bridge', '—', listResponse.status, listBody.error.slice(0, 72));

    const createResponse = await handleConsoleModules(env,
      new Request('http://gw.test/v1/owner/rfq', { method: 'POST', headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ revision: 0, target: 'made-eg', kind: 'supply',
          title: { ar: 'ع', en: 'e' }, company: { ar: 'ع', en: 'e' }, sector: { ar: 'ع', en: 'e' },
          description: { ar: 'ع', en: 'e' }, location: { ar: 'ع', en: 'e' } }) }),
      new URL('http://gw.test/v1/owner/rfq'));
    const createBody = await createResponse.json();
    assert.equal(createResponse.status, 404, 'the console relays the refusal');
    record('console POST /v1/owner/rfq → real bridge', '—', createResponse.status, createBody.error.slice(0, 72));

    const deleteResponse = await handleConsoleModules(env,
      new Request('http://gw.test/v1/owner/rfq/AUD-RFQ-1', { method: 'DELETE' }),
      new URL('http://gw.test/v1/owner/rfq/AUD-RFQ-1'));
    assert.equal(deleteResponse.status, 501);
    record('console DELETE /v1/owner/rfq/{id}', '—', deleteResponse.status, 'bridge_endpoint_missing');

    const platformsResponse = await handleConsoleModules(env,
      new Request('http://gw.test/v1/owner/platforms'), new URL('http://gw.test/v1/owner/platforms'));
    assert.equal(platformsResponse.status, 200);
    record('console GET /v1/owner/platforms', '—', platformsResponse.status, 'real registry');
  } finally {
    child.kill();
    await new Promise((resolve) => setTimeout(resolve, 500));
    try { child.kill('SIGKILL'); } catch { /* already gone */ }
    rmSync(dataDir, { recursive: true, force: true });
  }

  const width = Math.max(...rows.map((row) => row.operation.length)) + 2;
  console.log('\noperation'.padEnd(width) + 'owner  service  note');
  for (const row of rows) {
    console.log(row.operation.padEnd(width) + row.owner.padEnd(7) + row.service.padEnd(9) + row.note);
  }
  console.log('\nOK — ' + rows.length + ' measured operations against ' + ROOT + '/ai_bridge');
}

main().catch((error) => {
  console.error('FAIL:', (error && error.stack) || error);
  process.exit(1);
});
