/**
 * RC.2-D headless checks: the two new console modules, with no wrangler and no mocks of the
 * code under test.
 *
 * The Worker module is imported and `worker.fetch` is called with a real Request and a real
 * SQLite D1 shim (schema.sql plus the versioned migrations, exactly like a migrated deployment).
 * The engineer bridge is a real HTTP server on 127.0.0.1, so the service credential, the
 * redirect policy and the origin checks are exercised over the wire.
 *
 *   node --test test_console_modules.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import { DatabaseSync } from 'node:sqlite';
import { readFileSync, readdirSync } from 'node:fs';
import worker from './worker.js';
import { consoleHtml } from './owner-console.js';
import {
  validateOrigin, isPrivateHost, rangeBounds, zonedMidnightUtc, zonedDateString,
  versionCompatibility, safeDownloadUrl, safeBackup, resolveBridgeOrigin,
} from './console-api.js';

// ---------------------------------------------------------------------------------------------
// Real local D1-shaped database
// ---------------------------------------------------------------------------------------------
class D1 {
  constructor() {
    this.db = new DatabaseSync(':memory:');
    this.db.exec(readFileSync(new URL('./schema.sql', import.meta.url), 'utf8'));
    for (const file of readdirSync(new URL('./migrations', import.meta.url)).sort()) {
      if (!file.endsWith('.sql')) continue;
      this.db.exec(readFileSync(new URL('./migrations/' + file, import.meta.url), 'utf8'));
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

// ---------------------------------------------------------------------------------------------
// Real local bridge: records every request, including whether the service credential was sent
// ---------------------------------------------------------------------------------------------
function platform(id, name) {
  return { id, name, site_url: null, api_base: 'https://' + id + '.example/connector', auth_method: 'oauth2',
    capabilities: ['list', 'read'], enabled: true, status: 'never_tested' };
}
const PLATFORMS = [
  platform('made-eg', 'Made in Egypt'), platform('made-sa', 'Made in Saudi'),
  platform('made-ae', 'Made in UAE'), platform('made-qa', 'Made in Qatar'),
  platform('made-bh', 'Made in Bahrain'), platform('made-kw', 'Made in Kuwait'),
  platform('made-om', 'Made in Oman'), platform('tenders-eg', 'Tenders Egypt'),
  platform('tenders-sa', 'Tenders Saudi'), platform('tenders-ae', 'Tenders UAE'),
  platform('tenders-qa', 'Tenders Qatar'), platform('tenders-bh', 'Tenders Bahrain'),
  platform('tenders-kw', 'Tenders Kuwait'), platform('tenders-om', 'Tenders Oman'),
  platform('tenders-jo', 'Tenders Jordan'),
];

function startBridge({ version = 19, downloadUrl } = {}) {
  const requests = [];
  const server = http.createServer(async (request, response) => {
    const chunks = [];
    for await (const chunk of request) chunks.push(chunk);
    const raw = Buffer.concat(chunks).toString('utf8');
    let body = null;
    try { body = raw ? JSON.parse(raw) : null; } catch { body = raw; }
    requests.push({ method: request.method, path: request.url, body,
      serviceKey: request.headers['x-owner-service-key'] || '' });
    const send = (status, payload) => {
      response.writeHead(status, { 'content-type': 'application/json' });
      response.end(JSON.stringify(payload));
    };
    const path = request.url.split('?')[0];
    if (path === '/api/ai/status') {
      return send(200, { service: 'rfq-ai-bridge', enabled: true, authenticated: true,
        central_api_version: version, kill_switch: false });
    }
    if (path === '/api/ai/platforms' && request.method === 'GET') return send(200, { items: PLATFORMS });
    if (path === '/api/ai/backups' && request.method === 'GET') {
      return send(200, { items: [{
        id: 'bkp_alpha1', state: 'completed', kind: 'selective', platforms: ['made-eg'],
        range: { start_date: '2026-12-01', end_date: '2026-12-15', timezone: 'Africa/Cairo',
          utc_from: '2026-11-30T22:00:00.000Z', utc_to: '2026-12-15T22:00:00.000Z' },
        size_bytes: 5242880, sha256: 'a'.repeat(64), verified: true,
        expires_at: Date.now() + 86400000, created_at: '2026-12-15T10:00:00.000Z',
        progress: { percent: 100, phase: 'done', message: 'ok' },
        secret: 'must-not-leak',
      }] });
    }
    if (path === '/api/ai/backups' && request.method === 'POST') {
      return send(202, { id: 'bkp_new001', state: 'queued', kind: body.kind, platforms: body.platforms,
        range: body.range, progress: { percent: 0, phase: 'queued', message: 'accepted' } });
    }
    const match = path.match(/^\/api\/ai\/backups\/([^/]+)\/(.+)$/);
    if (match) {
      const id = match[1];
      const action = match[2];
      if (action === 'cancel') return send(200, { id, state: 'cancelled' });
      if (action === 'verify') return send(200, { id, verified: true, sha256: 'b'.repeat(64) });
      if (action === 'download') {
        const port = server.address().port;
        return send(200, { id, url: downloadUrl || ('http://127.0.0.1:' + port + '/api/ai/backups/' + id + '/blob?t=sig'),
          expires_at: Date.now() + 120000 });
      }
      if (action === 'restore/preview') {
        return send(200, { id, plan: { summary: 'overwrite 2 platform shards', platforms: ['made-eg'] }, conflicts: [] });
      }
      if (action === 'restore') return send(202, { id, job_id: 'job_1', state: 'queued' });
    }
    const single = path.match(/^\/api\/ai\/backups\/([^/]+)$/);
    if (single && request.method === 'GET') {
      return send(200, { id: single[1], state: 'running', kind: 'full', platforms: [],
        range: {}, size_bytes: 0, sha256: '', expires_at: null, created_at: '',
        progress: { percent: 42, phase: 'copying', message: 'half way' } });
    }
    return send(404, { error: 'not_found' });
  });
  return new Promise((resolve) => {
    server.listen(0, '127.0.0.1', () => resolve({ server, requests, port: server.address().port,
      origin: 'http://127.0.0.1:' + server.address().port }));
  });
}

const OWNER = 'own_console_test_credential';
const SERVICE = 'svc_console_module_credential_0123456789';
const SIGNING = 'signing-key-for-the-console-module-tests';

function makeEnv(origin, overrides = {}) {
  return { DB: new D1(), OWNER_TOKEN: OWNER, SIGNING_KEY: SIGNING, TOKEN_TTL_SECONDS: '3600',
    BRIDGE_ORIGIN: origin, OWNER_SERVICE_KEY: SERVICE, ALLOW_DEVELOPMENT_ORIGINS: '1', ...overrides };
}
const ownerHeaders = { authorization: 'Bearer ' + OWNER, 'content-type': 'application/json' };
const call = (env, path, init = {}) => worker.fetch(new Request('https://gw.test' + path, init), env);
const post = (env, path, body, headers = ownerHeaders) => call(env, path, {
  method: 'POST', headers, body: JSON.stringify(body === undefined ? {} : body) });

// ---------------------------------------------------------------------------------------------
// Pure origin rules
// ---------------------------------------------------------------------------------------------
test('a non-https origin is refused', () => {
  const result = validateOrigin('http://rfq.example.com');
  assert.equal(result.ok, false);
  assert.equal(result.error, 'origin_not_https');
});

test('origins with embedded credentials, paths, queries or odd ports are refused', () => {
  assert.equal(validateOrigin('https://user:pass@example.com').error, 'origin_has_credentials');
  assert.equal(validateOrigin('https://example.com/admin').error, 'origin_has_path');
  assert.equal(validateOrigin('https://example.com/?x=1').error, 'origin_has_query');
  assert.equal(validateOrigin('https://example.com:8444').error, 'origin_port_not_allowed');
  assert.equal(validateOrigin('not a url').error, 'origin_invalid');
  assert.equal(validateOrigin('https://exa mple.com').ok, false);
});

test('loopback, private ranges and reserved names are refused', () => {
  for (const bad of ['https://127.0.0.1', 'https://[::1]', 'https://10.0.0.5',
    'https://192.168.1.10', 'https://172.20.0.1', 'https://169.254.169.254',
    'https://localhost', 'https://db.internal', 'https://printer.local']) {
    const result = validateOrigin(bad);
    assert.equal(result.ok, false, bad + ' must be refused');
  }
  assert.equal(isPrivateHost('100.64.1.1'), true);
  assert.equal(isPrivateHost('93.184.216.34'), false);
  const good = validateOrigin('https://rfq.example.com');
  assert.equal(good.ok, true);
  assert.equal(good.origin, 'https://rfq.example.com');
});

test('loopback is accepted only when development origins are explicitly enabled', () => {
  assert.equal(validateOrigin('http://127.0.0.1:8788').ok, false);
  const dev = validateOrigin('http://127.0.0.1:8788', { allowLoopback: true });
  assert.equal(dev.ok, true);
  assert.equal(dev.origin, 'http://127.0.0.1:8788');
  assert.equal(validateOrigin('http://10.0.0.1:8788', { allowLoopback: true }).ok, false);
});

test('download links must stay on the bridge origin', () => {
  assert.equal(safeDownloadUrl('https://evil.example/api/ai/backups/x/blob', 'https://rfq.example.com'), null);
  assert.equal(safeDownloadUrl('https://user:pass@rfq.example.com/api/ai/x', 'https://rfq.example.com'), null);
  assert.equal(safeDownloadUrl('https://rfq.example.com/elsewhere/x', 'https://rfq.example.com'), null);
  assert.ok(safeDownloadUrl('https://rfq.example.com/api/ai/backups/x/blob?sig=1', 'https://rfq.example.com'));
});

// ---------------------------------------------------------------------------------------------
// Africa/Cairo ranges
// ---------------------------------------------------------------------------------------------
test('date presets resolve in Africa/Cairo and carry explicit UTC instants', () => {
  const july = new Date('2026-07-15T12:00:00Z');
  const january = new Date('2026-01-15T12:00:00Z');
  assert.equal(zonedDateString(july), '2026-07-15');
  const summer = rangeBounds('today', null, null, july);
  const winter = rangeBounds('today', null, null, january);
  assert.equal(summer.start_date, '2026-07-15');
  // Cairo is UTC+3 in July and UTC+2 in January: the midnight instant must move, not the date.
  assert.equal(summer.utc_from, '2026-07-14T21:00:00.000Z');
  assert.equal(winter.utc_from, '2026-01-14T22:00:00.000Z');
  const month = rangeBounds('previous_month', null, null, july);
  assert.deepEqual([month.start_date, month.end_date], ['2026-06-01', '2026-06-30']);
  const year = rangeBounds('current_year', null, null, july);
  assert.deepEqual([year.start_date, year.end_date], ['2026-01-01', '2026-12-31']);
  assert.equal(zonedMidnightUtc(2026, 7, 15), Date.UTC(2026, 6, 14, 21));
});

test('custom ranges are validated server-side', () => {
  assert.equal(rangeBounds('custom', '2026-02-30', '2026-03-01').error, 'range_dates_required');
  assert.equal(rangeBounds('custom', '2026-03-02', '2026-03-01').error, 'range_start_after_end');
  assert.equal(rangeBounds('custom', '2024-01-01', '2026-01-01').error, 'range_too_wide');
  assert.equal(rangeBounds('nonsense').error, 'unknown_range_preset');
  assert.equal(rangeBounds('custom', '2026-03-01', '2026-03-02').ok, true);
});

test('version compatibility is explicit', () => {
  assert.equal(versionCompatibility(19, 19), 'match');
  assert.equal(versionCompatibility(20, 19), 'newer');
  assert.equal(versionCompatibility(19, 20), 'older');
  assert.equal(versionCompatibility(18, 19), 'unsupported');
  assert.equal(versionCompatibility(null, 19), 'unsupported');
  assert.equal(versionCompatibility(19, null), 'unknown');
});

// ---------------------------------------------------------------------------------------------
// Platform registry and backups through the real Worker
// ---------------------------------------------------------------------------------------------
test('the platform picker is populated from the bridge registry, never hardcoded', async () => {
  const bridge = await startBridge();
  try {
    const env = makeEnv(bridge.origin);
    const response = await call(env, '/v1/owner/platforms', { headers: ownerHeaders });
    assert.equal(response.status, 200);
    const data = await response.json();
    assert.equal(data.items.length, 15);
    assert.equal(data.source, 'bridge');
    assert.ok(data.items.some((row) => row.id === 'tenders-jo'));
    // The registry call carried the owner service credential and no owner token.
    const sent = bridge.requests.find((entry) => entry.path === '/api/ai/platforms');
    assert.equal(sent.serviceKey, SERVICE);
    // The page must not contain a hardcoded platform list.
    const html = consoleHtml('n0nce');
    const picker = html.slice(html.indexOf('id="backup-platforms"'));
    assert.ok(!/made-eg|tenders-sa/.test(picker.slice(0, 200)), 'the picker must start empty');
  } finally { bridge.server.close(); }
});

test('backups are listed from the bridge with only whitelisted fields', async () => {
  const bridge = await startBridge();
  try {
    const env = makeEnv(bridge.origin);
    const response = await call(env, '/v1/owner/backups', { headers: ownerHeaders });
    assert.equal(response.status, 200);
    const data = await response.json();
    assert.equal(data.items.length, 1);
    assert.equal(data.items[0].id, 'bkp_alpha1');
    assert.equal(data.items[0].state, 'completed');
    assert.equal(data.items[0].sha256, 'a'.repeat(64));
    assert.equal(data.items[0].size_bytes, 5242880);
    assert.equal(data.items[0].secret, undefined, 'an unknown bridge field must not leak');
  } finally { bridge.server.close(); }
});

test('a full backup forwards explicit UTC bounds', async () => {
  const bridge = await startBridge();
  try {
    const env = makeEnv(bridge.origin);
    const response = await post(env, '/v1/owner/backups', { kind: 'full', range: { preset: 'today' } });
    assert.equal(response.status, 202);
    const data = await response.json();
    assert.equal(data.id, 'bkp_new001');
    assert.ok(data.range.utc_from.endsWith('Z'));
    const sent = bridge.requests.find((entry) => entry.method === 'POST' && entry.path === '/api/ai/backups');
    assert.equal(sent.body.kind, 'full');
    assert.equal(sent.body.range.timezone, 'Africa/Cairo');
    assert.equal(sent.body.range.preset, 'today');
    assert.ok(sent.body.range.utc_from);
    assert.ok(sent.body.range.utc_to);
  } finally { bridge.server.close(); }
});

test('a selective backup accepts only platforms the bridge reports', async () => {
  const bridge = await startBridge();
  try {
    const env = makeEnv(bridge.origin);
    const ok = await post(env, '/v1/owner/backups',
      { kind: 'selective', platforms: ['made-eg', 'tenders-jo'], range: { preset: '7d' } });
    assert.equal(ok.status, 202);
    assert.deepEqual((await ok.json()).platforms, ['made-eg', 'tenders-jo']);

    const empty = await post(env, '/v1/owner/backups', { kind: 'selective', platforms: [], range: { preset: '7d' } });
    assert.equal(empty.status, 422);
    assert.equal((await empty.json()).error, 'platforms_required');

    const unknown = await post(env, '/v1/owner/backups',
      { kind: 'selective', platforms: ['made-zz'], range: { preset: '7d' } });
    assert.equal(unknown.status, 422);
    assert.equal((await unknown.json()).error, 'unknown_platform');

    const badRange = await post(env, '/v1/owner/backups',
      { kind: 'full', range: { preset: 'custom', from: '2026-02-01', to: '2026-01-01' } });
    assert.equal(badRange.status, 422);
  } finally { bridge.server.close(); }
});

test('cancel and restore need the exact typed confirmation', async () => {
  const bridge = await startBridge();
  try {
    const env = makeEnv(bridge.origin);
    for (const action of ['cancel', 'restore']) {
      const missing = await post(env, '/v1/owner/backups/bkp_alpha1/' + action, { confirm: 'yes' });
      assert.equal(missing.status, 422, action + ' without the phrase');
      assert.equal((await missing.json()).error, 'confirmation_required');
    }
    const phrase = 'CANCEL bkp_alpha1';
    const cancelled = await post(env, '/v1/owner/backups/bkp_alpha1/cancel', { confirm: phrase });
    assert.equal(cancelled.status, 200);
    assert.equal((await cancelled.json()).state, 'cancelled');
    const restored = await post(env, '/v1/owner/backups/bkp_alpha1/restore', { confirm: 'RESTORE bkp_alpha1' });
    assert.equal(restored.status, 202);
    // The bridge never saw a restore while the phrase was wrong.
    assert.equal(bridge.requests.filter((entry) => entry.path.endsWith('/restore')).length, 1);
  } finally { bridge.server.close(); }
});

test('restore preview is separate from the restore itself', async () => {
  const bridge = await startBridge();
  try {
    const env = makeEnv(bridge.origin);
    const preview = await post(env, '/v1/owner/backups/bkp_alpha1/restore-preview', {});
    assert.equal(preview.status, 200);
    assert.equal((await preview.json()).plan.summary, 'overwrite 2 platform shards');
    const sent = bridge.requests.find((entry) => entry.path.endsWith('/restore/preview'));
    assert.equal(sent.body.platforms.length, 0);
    assert.equal(bridge.requests.filter((entry) => entry.path.endsWith('/restore')).length, 0);
  } finally { bridge.server.close(); }
});

test('a download link is short-lived and must point at the bridge origin', async () => {
  const good = await startBridge();
  try {
    const env = makeEnv(good.origin);
    const response = await post(env, '/v1/owner/backups/bkp_alpha1/download', {});
    assert.equal(response.status, 200);
    const data = await response.json();
    assert.ok(data.url.startsWith(good.origin + '/api/ai/backups/'));
    assert.ok(data.remaining_seconds > 0);
  } finally { good.server.close(); }

  const hostile = await startBridge({ downloadUrl: 'https://elsewhere.example/api/ai/backups/x/blob' });
  try {
    const env = makeEnv(hostile.origin);
    const response = await post(env, '/v1/owner/backups/bkp_alpha1/download', {});
    assert.equal(response.status, 502);
    assert.equal((await response.json()).error, 'download_link_refused');
  } finally { hostile.server.close(); }
});

// ---------------------------------------------------------------------------------------------
// Server management
// ---------------------------------------------------------------------------------------------
test('server registry, probe, switch preview and confirmed activation', async () => {
  const active = await startBridge();
  const candidate = await startBridge();
  try {
    const env = makeEnv(active.origin);
    const before = candidate.requests.length;

    // SSRF-shaped registrations are refused without ever reaching the candidate.
    for (const bad of ['http://rfq.example.com', 'https://10.0.0.7', 'https://user:pass@rfq.example.com',
      'https://localhost', 'https://190.1.2.3@evil.example.com']) {
      const refused = await post(env, '/v1/owner/servers', { origin: bad });
      assert.equal(refused.status, 422, bad + ' must be refused: ' + (await refused.text()));
    }
    assert.equal(candidate.requests.length, before, 'a refused origin must never be contacted');

    const registered = await post(env, '/v1/owner/servers', { origin: candidate.origin, label: 'rc2 standby' });
    const server = await registered.json();
    assert.equal(registered.status, 201, JSON.stringify(server));
    assert.equal(server.state, 'candidate');
    assert.equal(candidate.requests.length, before, 'registering must not send the credential or probe');

    const duplicate = await post(env, '/v1/owner/servers', { origin: candidate.origin });
    assert.equal(duplicate.status, 409);

    const probed = await post(env, '/v1/owner/servers/' + server.id + '/probe', {});
    assert.equal(probed.status, 200);
    const probe = await probed.json();
    assert.equal(probe.reachable, true);
    assert.equal(probe.version, 19);
    assert.equal(probe.compatibility, 'match');
    const probeRequest = candidate.requests.find((entry) => entry.path === '/api/ai/status');
    assert.equal(probeRequest.serviceKey, '', 'a probe must not carry the owner service credential');

    const preview = await post(env, '/v1/owner/servers/' + server.id + '/switch-preview', {});
    assert.equal(preview.status, 200);
    const plan = await preview.json();
    assert.equal(plan.ready, true);
    assert.deepEqual(plan.blockers, []);
    assert.equal(plan.confirmation_phrase, 'SWITCH TO 127.0.0.1:' + candidate.port);

    const wrong = await post(env, '/v1/owner/servers/' + server.id + '/switch', { confirm: 'switch' });
    assert.equal(wrong.status, 422);
    assert.equal((await wrong.json()).error, 'confirmation_required');

    const switched = await post(env, '/v1/owner/servers/' + server.id + '/switch',
      { confirm: plan.confirmation_phrase });
    const done = await switched.json();
    assert.equal(switched.status, 200, JSON.stringify(done));
    assert.equal(done.active_origin, candidate.origin);
    assert.equal(done.previous_origin, active.origin);

    // The switch is persisted, not just echoed: the next bridge call goes to the new origin.
    assert.equal(await resolveBridgeOrigin(env), candidate.origin);
    const listed = await call(env, '/v1/owner/servers', { headers: ownerHeaders });
    const registry = await listed.json();
    assert.equal(registry.active_origin, candidate.origin);
    assert.equal(registry.source, 'registry');
    assert.equal(registry.credentials.filter((row) => row.state === 'revoked').length, 1);
    assert.ok(registry.credentials.some((row) => row.origin === candidate.origin && row.state === 'active'));
    assert.ok(registry.history.some((row) => row.action === 'switch' && row.ok));
    assert.ok(!JSON.stringify(registry).includes(SERVICE), 'the credential never appears in the view');
  } finally { active.server.close(); candidate.server.close(); }
});

test('a candidate whose version is older cannot be activated', async () => {
  const active = await startBridge({ version: 19 });
  const old = await startBridge({ version: 17 });
  try {
    const env = makeEnv(active.origin);
    const registered = await (await post(env, '/v1/owner/servers', { origin: old.origin })).json();
    const probed = await post(env, '/v1/owner/servers/' + registered.id + '/probe', {});
    assert.equal((await probed.json()).compatibility, 'unsupported');
    const preview = await (await post(env, '/v1/owner/servers/' + registered.id + '/switch-preview', {})).json();
    assert.equal(preview.ready, false);
    assert.ok(preview.blockers.some((entry) => entry.startsWith('version_incompatible')));
    const blocked = await post(env, '/v1/owner/servers/' + registered.id + '/switch',
      { confirm: preview.confirmation_phrase });
    assert.equal(blocked.status, 409);
    assert.equal((await blocked.json()).error, 'activation_checks_failed');
  } finally { active.server.close(); old.server.close(); }
});

test('the active credential cannot be revoked from the console', async () => {
  const active = await startBridge();
  try {
    const env = makeEnv(active.origin);
    const response = await post(env, '/v1/owner/servers/current/revoke-credential', { confirm: 'REVOKE x' });
    assert.equal(response.status, 409);
    assert.equal((await response.json()).error, 'cannot_revoke_active_credential');
  } finally { active.server.close(); }
});

test('the console module routes still require owner authentication', async () => {
  const bridge = await startBridge();
  try {
    const env = makeEnv(bridge.origin);
    for (const path of ['/v1/owner/platforms', '/v1/owner/backups', '/v1/owner/servers']) {
      assert.equal((await call(env, path)).status, 401, path);
    }
    assert.equal((await post(env, '/v1/owner/servers', { origin: 'https://rfq.example.com' },
      { 'content-type': 'application/json' })).status, 401);
  } finally { bridge.server.close(); }
});

// ---------------------------------------------------------------------------------------------
// The page itself
// ---------------------------------------------------------------------------------------------
test('the page carries both panels, no token storage and no external script', () => {
  const html = consoleHtml('n0nce123');
  for (const id of ['backup-panel', 'server-panel', 'backup-platforms', 'backup-form',
    'server-register', 'server-readiness', 'credentials', 'config-history', 'restore-preview',
    'switch-preview']) {
    assert.ok(html.includes('id="' + id + '"'), 'missing #' + id);
  }
  assert.ok(html.includes('Backup &amp; recovery center'));
  assert.ok(html.includes('Server management center'));
  assert.ok(html.includes('Africa/Cairo'));
  assert.ok(html.includes('UTC'));
  assert.ok(!/localStorage|sessionStorage/.test(html), 'no browser token storage');
  assert.ok(!html.includes('src="http'));
  assert.ok(!html.includes(OWNER));
  assert.ok(!html.includes(SERVICE));
  assert.ok(html.includes('<script nonce="n0nce123">'));
});

test('the inline script parses and has no leftover escape damage', async () => {
  const html = consoleHtml('n0nce123');
  const script = html.match(/<script nonce="n0nce123">([\s\S]*)<\/script>/)[1];
  assert.ok(script.includes('/^\\d{4}-\\d{2}-\\d{2}$/'), 'date regex must be a single-escape regex');
  assert.ok(!script.includes('\\\\d{4}'), 'no double-escaped regex');
  assert.doesNotThrow(() => new Function(script));
});

test('an unknown owner module path still answers 404', async () => {
  const bridge = await startBridge();
  try {
    const env = makeEnv(bridge.origin);
    const response = await call(env, '/v1/owner/nothing-here', { headers: ownerHeaders });
    assert.equal(response.status, 404);
  } finally { bridge.server.close(); }
});
