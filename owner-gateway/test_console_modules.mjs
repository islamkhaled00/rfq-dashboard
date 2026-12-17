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
import net from 'node:net';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { existsSync, mkdtempSync, readFileSync, readdirSync, rmSync } from 'node:fs';
import { DatabaseSync } from 'node:sqlite';
import worker from './worker.js';
import { consoleHtml } from './owner-console.js';
import {
  validateOrigin, isPrivateHost, rangeBounds, zonedMidnightUtc, zonedDateString,
  versionCompatibility, safeDownloadUrl, safeBackup, safeSector, safeRfq, resolveBridgeOrigin,
  requestTypeOf, requestCensus, safeMail, supplierRequestFamily,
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

function draft(over = {}) {
  const id = over.id || 'RFQ-AUD-1';
  return {
    id, revision: over.revision || 1, status: over.status || 'pending_review',
    record: {
      id,
      title: { ar: 'عنوان ' + id, en: over.title || 'Egypt cement supply' },
      company: { ar: 'شركة', en: over.company || 'Nile Materials' },
      sector: { ar: 'قطاع', en: over.sector || 'Construction' },
      description: { ar: 'وصف', en: over.description || '<p>Rich <b>text</b> description</p>' },
      location: { ar: 'مصر', en: 'Egypt' },
      platform: 'supply', status: 'draft', expiry: over.expiry || '2027-12-31',
      collection: 'active',
      reporting: { platformId: over.target || 'made-eg', reference: over.reference || 'P-' + id },
      offers: [], activity: [],
      ...(over.request_type ? { request_type: over.request_type } : {}),
    },
    content_hash: 'e'.repeat(64), targets: [], approved_hash: null,
    updated_at: over.updated_at || '2026-12-15T10:00:00.000Z', actor: 'owner', delivery: [],
  };
}

/**
 * The stand-in bridge.
 *
 * `central` publishes the routes the RFC-2 bridge publishes, `supplierFamily` additionally
 * publishes the mirrored `/api/ai/supplier-requests…` family the RC.2.1 brief describes — used
 * only by the tests that prove the console adapts when it appears. Without it, a record carrying
 * `request_type` is refused with the real bridge's own `422 Invalid or active draft snapshot`,
 * which is what makes "the console omits the field on this bridge" a measurement rather than a
 * claim.
 */
function startBridge({ version = 19, downloadUrl, central = false, supplierFamily = false,
  familyProbe = 0 } = {}) {
  const requests = [];
  const drafts = central ? [draft({ id: 'RFQ-AUD-1', target: 'made-eg' }),
    draft({ id: 'RFQ-AUD-2', target: 'tenders-sa', title: 'Saudi valve tender', company: 'Jeddah Pipes',
      sector: 'Water' }),
    // One supplier request, stored exactly as the real bridge stores it: an RFQ record whose
    // reference starts with SR-. It must never show up in the RFQ list.
    draft({ id: 'SR-AUD-1', target: 'made-eg', title: 'Supplier clearance', company: 'Alex Pumps',
      sector: 'Water', reference: 'SR-AUD-1' })] : [];
  const mails = [];
  // The bridge's own SR- series: allocated when a create sends no reference.
  let srNumbers = 0;
  // The sectors the bridge "already stores", seeded from the drafts above - exactly what the
  // real bridge does on its first listing.
  const sectors = central ? [
    { id: 'sec-' + 'a'.repeat(16), ar: 'قطاع', en: 'Construction', requests: 1, source: 'seed',
      created_at: '2026-12-15T10:00:00Z', updated_at: '2026-12-15T10:00:00Z' },
    { id: 'sec-' + 'b'.repeat(16), ar: 'مياه', en: 'Water', requests: 1, source: 'seed',
      created_at: '2026-12-15T10:00:00Z', updated_at: '2026-12-15T10:00:00Z' },
  ] : [];
  // Operations the "owner" has approved, by tool+target. A real single-use approval lives at the
  // bridge; this stands in for it so the console's approve-and-retry loop can be measured.
  const approved = new Map();
  const server = http.createServer(async (request, response) => {
    const chunks = [];
    for await (const chunk of request) chunks.push(chunk);
    const raw = Buffer.concat(chunks).toString('utf8');
    let body = null;
    try { body = raw ? JSON.parse(raw) : null; } catch { body = raw; }
    requests.push({ method: request.method, path: request.url, body,
      serviceKey: request.headers['x-owner-service-key'] || '',
      approval: request.headers['x-owner-approval'] || '' });
    const send = (status, payload) => {
      response.writeHead(status, { 'content-type': 'application/json' });
      response.end(JSON.stringify(payload));
    };
    const url = new URL(request.url, 'http://127.0.0.1');
    const path = url.pathname;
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
    // `central: true` stands in for the routes the bridge publishes; without it this suite gets
    // the refusal the real bridge sends, so a wiring test can never pass against a bridge that
    // does not have the route.
    if (central && path === '/api/ai/central/requests' && request.method === 'GET') {
      // The real bridge narrows and pages before it slices; so does this stand-in, so an
      // assertion here measures the console's forwarding rather than a test-only filter.
      const q = (url.searchParams.get('q') || '').toLowerCase();
      const status = url.searchParams.get('status') || '';
      const platform = url.searchParams.get('platform') || '';
      const limit = Math.max(1, Math.min(Number(url.searchParams.get('limit')) || 100, 200));
      const offset = Math.max(0, Number(url.searchParams.get('offset')) || 0);
      const matched = drafts.filter((row) => {
        if (status && row.status !== status) return false;
        if (platform && row.record.reporting.platformId !== platform) return false;
        if (!q) return true;
        return [row.id, row.record.title.en, row.record.title.ar, row.record.company.en,
          row.record.company.ar, row.record.sector.en, row.record.sector.ar]
          .join('\n').toLowerCase().includes(q);
      });
      const window = matched.slice(offset, offset + limit);
      return send(200, { items: window, total: matched.length, count: window.length,
        scanned: drafts.length, limit, offset, page: Math.floor(offset / limit) + 1,
        has_more: offset + window.length < matched.length, q, platform, status,
        filtered_by: 'bridge' });
    }
    const detail = path.match(/^\/api\/ai\/central\/requests\/([^/]+)$/);
    if (central && detail && request.method === 'GET') {
      const row = drafts.find((entry) => entry.id === detail[1]);
      return row ? send(200, row) : send(404, { error: 'Draft not found' });
    }
    if (central && path === '/api/ai/central/draft' && request.method === 'POST') {
      const record = body.record || {};
      // ai_bridge/central.py:validate_record has a field whitelist and `request_type` is not in
      // it; the real bridge answers exactly this. A console that sent the field would fail here.
      if (record.request_type && !supplierFamily) {
        return send(422, { error: 'Invalid or active draft snapshot' });
      }
      const stored = {
        id: record.id, revision: (Number(body.revision) || 0) + 1, status: 'pending_review',
        record: { ...record, reporting: record.reporting || {} },
        content_hash: 'd'.repeat(64), targets: [], approved_hash: null,
        updated_at: new Date().toISOString(), actor: 'owner', delivery: [], collection: 'active',
        secret: 'must-not-leak',
      };
      const at = drafts.findIndex((entry) => entry.id === record.id);
      if (at === -1) drafts.unshift(stored); else drafts[at] = stored;
      return send(200, stored);
    }
    const lifecycle = path.match(/^\/api\/ai\/central\/([^/]+)(\/delete|\/restore)?$/);
    if (central && lifecycle && (request.method === 'DELETE'
      || (request.method === 'POST' && lifecycle[2]))) {
      const id = lifecycle[1];
      const tool = lifecycle[2] === '/restore' ? 'restore_rfq' : 'delete_rfq';
      const row = drafts.find((entry) => entry.id === id);
      if (!row) return send(404, { error: 'Draft not found' });
      if (!approved.has(tool + ':' + id)) {
        const params = { id };
        return send(428, {
          error: 'approval_required: ' + tool + ' on ' + id + ' needs an owner approval',
          approval_required: true, tool, target: id, scope: 'rfq.delete', params,
          params_digest: createHash('sha256').update(JSON.stringify({ tool, target: id, params })).digest('hex'),
          single_use: true, approvable_from_console: true, approve_via: 'POST /v1/owner/approvals',
        });
      }
      approved.delete(tool + ':' + id);
      row.record.collection = tool === 'delete_rfq' ? 'archived' : 'active';
      row.revision += 1;
      return send(200, row);
    }
    if (central && path === '/api/ai/owner/approvals' && request.method === 'POST') {
      // The real bridge refuses the service credential here and verifies a signed assertion.
      if (request.headers['x-owner-service-key']) {
        return send(403, { error: 'owner_approval_service_refused' });
      }
      const token = String(request.headers['x-owner-approval'] || '');
      if (!token.includes('.')) return send(403, { error: 'invalid_owner_approval' });
      let claims = null;
      try { claims = JSON.parse(Buffer.from(token.split('.')[0], 'base64url').toString('utf8')); }
      catch { return send(403, { error: 'invalid_owner_approval' }); }
      approved.set(claims.tool + ':' + claims.target, claims.decision);
      return send(201, { id: 'apr_' + approved.size, tool: claims.tool, target: claims.target,
        params: claims.params, params_digest: claims.params_digest, approved: true,
        approved_by: claims.via + ':' + claims.actor, expires_in: 900, single_use: true,
        authority: 'bridge' });
    }
    if (central && path === '/api/ai/sectors' && request.method === 'GET') {
      return send(200, { items: sectors, total: sectors.length, resource: 'sectors' });
    }
    if (central && path === '/api/ai/sectors' && request.method === 'POST') {
      const created = { id: 'sec-' + 'c'.repeat(16), ar: body.ar, en: body.en, requests: 0,
        source: 'owner', created_at: '2026-12-17T10:00:00Z', updated_at: '2026-12-17T10:00:00Z' };
      sectors.push(created);
      return send(201, created);
    }
    const sector = path.match(/^\/api\/ai\/sectors\/(sec-[a-f0-9]+)$/);
    if (central && sector) {
      const row = sectors.find((entry) => entry.id === sector[1]);
      if (!row) return send(404, { error: 'unknown_sector' });
      if (request.method === 'PATCH') {
        if (body.en !== undefined) row.en = body.en;
        if (body.ar !== undefined) row.ar = body.ar;
        return send(200, row);
      }
      if (request.method === 'DELETE') {
        if (row.requests > 0 && !body.reassign_to) {
          return send(409, { error: 'sector_in_use: 1 active request(s) still use ' + row.en });
        }
        sectors.splice(sectors.indexOf(row), 1);
        return send(200, { id: row.id, deleted: true, label: row.en,
          reassigned: body.reassign_to ? 1 : 0, reassigned_to: body.reassign_to || null,
          requests: [] });
      }
    }
    // ---- RC.2.1: the mirrored supplier-request family, when it is switched on ----------
    const typeOf = (entry) => {
      const declared = entry.record.request_type;
      if (declared === 'supplier_request' || declared === 'rfq') return declared;
      return String((entry.record.reporting || {}).reference || '').startsWith('SR-')
        ? 'supplier_request' : 'rfq';
    };
    const filterList = (list) => {
      const q = (url.searchParams.get('q') || '').toLowerCase();
      const status = url.searchParams.get('status') || '';
      const platform = url.searchParams.get('platform') || '';
      const limit = Math.max(1, Math.min(Number(url.searchParams.get('limit')) || 100, 200));
      const offset = Math.max(0, Number(url.searchParams.get('offset')) || 0);
      const matched = list.filter((row) => {
        if (status && row.status !== status) return false;
        if (platform && row.record.reporting.platformId !== platform) return false;
        if (!q) return true;
        return [row.id, row.record.title.en, row.record.title.ar, row.record.company.en,
          row.record.company.ar, row.record.sector.en, row.record.sector.ar]
          .join('\n').toLowerCase().includes(q);
      });
      const window = matched.slice(offset, offset + limit);
      return { items: window, total: matched.length, count: window.length,
        scanned: list.length, limit, offset, page: Math.floor(offset / limit) + 1,
        has_more: offset + window.length < matched.length, q, platform, status,
        filtered_by: 'bridge' };
    };
    if (supplierFamily && path === '/api/ai/supplier-requests' && request.method === 'GET') {
      // The real bridge pins the category on every answer (`server.py:service_supplier_request_list`).
      return send(200, { ...filterList(drafts.filter((row) => typeOf(row) === 'supplier_request')),
        request_type: 'supplier_request' });
    }
    // A bridge that answers the probe with something other than 2xx/404 is not a bridge without
    // the route: 401/403 (this Worker's credential), 422 or 5xx must reach the console as errors.
    if (familyProbe && path === '/api/ai/supplier-requests' && request.method === 'GET') {
      return send(familyProbe, { error: 'probe_refused: the service credential was not accepted' });
    }
    if (supplierFamily && path === '/api/ai/supplier-requests' && request.method === 'POST') {
      const record = body.record || {};
      if (record.request_type !== 'supplier_request') {
        return send(422, { error: 'invalid_request: the mirrored family stores supplier requests only' });
      }
      // The reference comes from the bridge's own SR- series when the caller sends none
      // (`ai_bridge/central.py:_numbered`); the console never invents one on this family.
      if (!record.reference) record.reference = 'SR-' + String(srNumbers += 1).padStart(6, '0');
      const stored = {
        id: record.id, revision: (Number(body.revision) || 0) + 1, status: 'pending_review',
        record: { ...record, reporting: record.reporting || {} },
        content_hash: 'd'.repeat(64), targets: [], approved_hash: null,
        updated_at: new Date().toISOString(), actor: 'owner', delivery: [], collection: 'active',
      };
      const at = drafts.findIndex((entry) => entry.id === record.id);
      if (at === -1) drafts.unshift(stored); else drafts[at] = stored;
      return send(at === -1 ? 201 : 200, stored);
    }
    const srOne = path.match(/^\/api\/ai\/supplier-requests\/([^/]+)(\/restore|\/publish|\/unpublish|\/review)?$/);
    if (supplierFamily && srOne) {
      const row = drafts.find((entry) => entry.id === srOne[1]);
      if (!row) return send(404, { error: 'Draft not found' });
      if (!srOne[2] && request.method === 'GET') return send(200, row);
      if (!srOne[2] || srOne[2] === '/restore') {
        // The real bridge names these tools after the family it serves
        // (`ai_bridge/backup_api.py:APPROVABLE_TOOLS`), not after their RFQ counterparts: an
        // approval is filed against one tool name, so the console must ask for the right one.
        const tool = srOne[2] === '/restore' ? 'supplier_request_restore' : 'supplier_request_delete';
        if (!approved.has(tool + ':' + row.id)) {
          return send(428, { error: 'approval_required: ' + tool + ' on ' + row.id,
            approval_required: true, tool, target: row.id, params: { id: row.id },
            params_digest: createHash('sha256').update(JSON.stringify({ tool, target: row.id,
              params: { id: row.id } })).digest('hex'), single_use: true,
            approvable_from_console: true, approve_via: 'POST /v1/owner/approvals' });
        }
        approved.delete(tool + ':' + row.id);
        row.record.collection = tool === 'supplier_request_delete' ? 'archived' : 'active';
        row.revision += 1;
        return send(200, row);
      }
      if (srOne[2] === '/review') return send(404, { error: 'not_found: no owner service route for ' + path });
      // Publication owes an approval the console is not allowed to file (the bridge's own
      // APPROVABLE_TOOLS names deletions only), so it is measured as 428 and stays refused.
      if (!approved.has('supplier_request_publish:' + row.id)) {
        return send(428, { error: 'approval_required: supplier_request_publish on ' + row.id,
          approval_required: true, tool: 'supplier_request_publish', target: row.id,
          params: { id: row.id }, single_use: true,
          params_digest: createHash('sha256').update(JSON.stringify({ tool: 'supplier_request_publish',
            target: row.id, params: { id: row.id } })).digest('hex'),
          approvable_from_console: false, approve_via: 'POST /v1/owner/approvals' });
      }
      return send(503, { error: 'integration_unavailable: no platform connector is registered' });
    }

    // ---- the email pipeline: compose, hold and send are three separate calls ------------
    if (path === '/api/ai/emails' && request.method === 'GET') {
      const rfq = url.searchParams.get('rfq') || '';
      const items = mails.filter((mail) => !rfq || mail.rfq_id === rfq);
      return send(200, { items, total: items.length, scanned: mails.length });
    }
    if (path === '/api/ai/emails' && request.method === 'POST') {
      // A new message is a `draft`, exactly like ai_bridge/mailer.py:create.
      const mail = { id: 'mail-' + (mails.length + 1), rfq_id: body.rfq_id, state: 'draft',
        subject: body.subject, recipients: body.recipients || [], created_at: new Date().toISOString() };
      mails.push(mail);
      return send(201, mail);
    }
    const mailOne = path.match(/^\/api\/ai\/emails\/([^/]+)(?:\/([a-z]+))?$/);
    if (mailOne) {
      const mail = mails.find((entry) => entry.id === mailOne[1]);
      if (!mail) return send(404, { error: 'unknown_email' });
      if (!mailOne[2] && request.method === 'GET') return send(200, mail);
      // The same state machine the real bridge uses (ai_bridge/mailer.py:ALLOWED).
      const allowed = { draft: ['pending_approval', 'cancelled'],
        pending_approval: ['approved', 'held', 'cancelled'],
        approved: ['queued', 'held', 'cancelled'], queued: ['sending', 'held', 'cancelled'],
        held: ['queued', 'cancelled'], failed: ['queued', 'cancelled'], sent: ['delivered'] };
      // `send` is the tool, not a bare transition: the real engine refuses anything that is not
      // `queued` and then drives queued -> sending -> sent itself (ai_bridge/mailer.py:331).
      if (mailOne[2] === 'send') {
        if (mail.state !== 'queued') {
          return send(409, { error: 'invalid_transition: ' + mail.state + ' -> sending' });
        }
        mail.state = 'sent';
        mail.sent_at = new Date().toISOString();
        return send(200, mail);
      }
      const target = { submit: 'pending_approval', approve: 'approved', hold: 'held',
        release: 'queued', cancel: 'cancelled' }[mailOne[2]];
      if (!target) return send(422, { error: 'unknown_email_action: ' + mailOne[2] });
      if (!(allowed[mail.state] || []).includes(target)) {
        return send(409, { error: 'invalid_transition: ' + mail.state + ' -> ' + target });
      }
      mail.state = target;
      return send(200, mail);
    }

    // ---- publishing: 428 first, then the bridge's honest 503 ---------------------------
    const publish = path.match(/^\/api\/ai\/rfqs\/([^/]+)\/(publish|unpublish)$/);
    if (central && publish) {
      const ident = publish[1];
      const tool = 'publish_rfq';
      if (!approved.has(tool + ':' + ident)) {
        return send(428, { error: 'approval_required: ' + tool + ' on ' + ident,
          approval_required: true, tool, target: ident, params: { id: ident },
          params_digest: createHash('sha256').update(JSON.stringify({ tool, target: ident,
            params: { id: ident } })).digest('hex'), single_use: true,
          approvable_from_console: true, approve_via: 'POST /v1/owner/approvals' });
      }
      approved.delete(tool + ':' + ident);
      return send(503, { error: 'integration_unavailable: no platform connector is registered' });
    }
    // The bridge's review route is owner-session only: a service call is not a route at all.
    if (central && path === '/api/ai/central/review') {
      return send(404, { error: 'not_found: no owner service route for ' + path });
    }
    return send(404, { error: 'not_found: no owner service route for ' + path });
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

// ---------------------------------------------------------------------------------------------
// RC.2-D completion — RFQ administration (relayed), approvals, kill switch, credential grants
// ---------------------------------------------------------------------------------------------
const VERIFY = 'verify_secret_for_the_console_module_tests';
const APPROVAL = 'approval_key_for_the_console_module_tests';
const RFQ_BODY = {
  title: { ar: 'توريد أسمنت', en: 'Cement supply' },
  company: { ar: 'شركة النيل', en: 'Nile Materials' },
  sector: { ar: 'إنشاءات', en: 'Construction' },
  description: { ar: '<p>وصف عربي</p>', en: '<p>Rich <b>text</b> description</p>' },
  location: { ar: 'مصر', en: 'Egypt' },
  kind: 'supply', expiry: '2027-12-31', target: 'made-eg',
};

test('the RFQ list is narrowed, paged and counted by the bridge', async () => {
  const bridge = await startBridge({ central: true });
  try {
    const env = makeEnv(bridge.origin);
    const all = await call(env, '/v1/owner/rfq?limit=20&offset=0', { headers: ownerHeaders });
    assert.equal(all.status, 200);
    const data = await all.json();
    assert.equal(data.items.length, 2);
    assert.equal(data.total, 2, 'the total is the bridge count of matches');
    assert.equal(data.filtered_by, 'bridge', 'the bridge narrows now, not the Worker');
    assert.equal(data.page, 1);
    assert.equal(data.has_more, false);
    assert.equal(data.items[0].secret, undefined, 'an unknown bridge field must not leak');
    assert.equal(data.items[0].title.en, 'Egypt cement supply');
    assert.equal(data.items[0].title.ar.startsWith('عنوان'), true, 'Arabic content is carried');
    assert.equal(data.items[0].platform, 'made-eg', 'the dashboard field name for the target');
    const sent = bridge.requests.find((entry) => entry.path.startsWith('/api/ai/central/requests?'));
    assert.ok(sent, 'the console must call the bridge with a query string');
    assert.equal(sent.serviceKey, SERVICE);
    // The request type is the one dimension the bridge cannot filter, so the console reads the
    // store in bridge pages of 200 and windows locally: the page size the owner asked for is
    // applied by the console and reported, not silently forwarded as if the bridge had honoured it.
    assert.ok(sent.path.includes('limit=200'), 'the type census scans in bridge pages: ' + sent.path);
    assert.ok(sent.path.includes('offset=0'));
    assert.equal(data.limit, 20, 'the page window is the one the owner asked for');
    assert.equal(data.type_filtered_by, 'console', 'the type dimension names its authority');

    const search = await (await call(env, '/v1/owner/rfq?q=jeddah', { headers: ownerHeaders })).json();
    assert.deepEqual(search.items.map((row) => row.id), ['RFQ-AUD-2']);
    assert.equal(search.total, 1, 'search narrows the total, not just the page');
    const target = await (await call(env, '/v1/owner/rfq?target=tenders-sa', { headers: ownerHeaders })).json();
    assert.deepEqual(target.items.map((row) => row.id), ['RFQ-AUD-2'], 'target stays an alias for platform');
    const platform = await (await call(env, '/v1/owner/rfq?platform=made-eg', { headers: ownerHeaders })).json();
    assert.deepEqual(platform.items.map((row) => row.id), ['RFQ-AUD-1']);
    const status = await (await call(env, '/v1/owner/rfq?status=approved', { headers: ownerHeaders })).json();
    assert.equal(status.total, 0, 'a status nothing matches reports zero, not the whole store');

    // Two pages of one row: no overlap, and both report the real total.
    const first = await (await call(env, '/v1/owner/rfq?limit=1&offset=0', { headers: ownerHeaders })).json();
    const second = await (await call(env, '/v1/owner/rfq?limit=1&offset=1', { headers: ownerHeaders })).json();
    assert.equal(first.total, 2);
    assert.equal(second.total, 2);
    assert.notEqual(first.items[0].id, second.items[0].id, 'pages must not overlap');
    assert.equal(first.has_more, true);
    assert.equal(second.has_more, false);

    // One row, opened by id.
    const detail = await (await call(env, '/v1/owner/rfq/RFQ-AUD-2', { headers: ownerHeaders })).json();
    assert.equal(detail.id, 'RFQ-AUD-2');
    assert.equal(detail.platform, 'tenders-sa');
    assert.equal(bridge.requests.find((entry) => entry.path === '/api/ai/central/requests/RFQ-AUD-2').serviceKey, SERVICE);
    const missing = await call(env, '/v1/owner/rfq/NOPE', { headers: ownerHeaders });
    assert.equal(missing.status, 404, 'the bridge refusal is relayed verbatim');
  } finally { bridge.server.close(); }
});

test('an RFQ is created and then edited at the bridge, with the platform from the registry', async () => {
  const bridge = await startBridge({ central: true });
  try {
    const env = makeEnv(bridge.origin);
    const created = await post(env, '/v1/owner/rfq', { ...RFQ_BODY, revision: 0 });
    const saved = await created.json();
    assert.equal(created.status, 201, JSON.stringify(saved));
    assert.equal(saved.revision, 1);
    assert.equal(saved.status, 'pending_review');
    assert.equal(saved.target, 'made-eg');
    assert.ok(saved.id.startsWith('RFQ-'), 'the Worker assigned an id: ' + saved.id);
    assert.match(saved.id, /^RFQ-[A-Z0-9]+$/, 'the id is in the bridge alphabet');

    const sent = bridge.requests.find((entry) => entry.method === 'POST' && entry.path === '/api/ai/central/draft');
    assert.equal(sent.serviceKey, SERVICE);
    assert.equal(sent.body.revision, 0);
    assert.equal(sent.body.record.reporting.platformId, 'made-eg', 'platform choice comes from the registry');
    assert.equal(sent.body.record.platform, 'supply');
    assert.equal(sent.body.record.status, 'draft');
    assert.deepEqual(sent.body.record.offers, []);
    assert.equal(sent.body.record.description.en, '<p>Rich <b>text</b> description</p>', 'rich text is carried');
    assert.ok(sent.body.record.title.ar.length > 0, 'Arabic content is carried');

    const edited = await post(env, '/v1/owner/rfq', { ...RFQ_BODY, id: saved.id, revision: 1 });
    assert.equal(edited.status, 200);
    assert.equal((await edited.json()).revision, 2);
    const last = bridge.requests.filter((entry) => entry.path === '/api/ai/central/draft').pop();
    assert.equal(last.body.revision, 1, 'the edit is a revision-checked update');

    const audit = await (await call(env, '/v1/audit', { headers: ownerHeaders })).json();
    assert.ok(audit.items.some((row) => row.action === 'rfq.create'), 'the mutation is in the audit trail');
    assert.ok(audit.items.some((row) => row.action === 'rfq.edit'));
  } finally { bridge.server.close(); }
});

test('an unknown platform or an active handler is refused before the bridge is contacted', async () => {
  const bridge = await startBridge({ central: true });
  try {
    const env = makeEnv(bridge.origin);
    const unknown = await post(env, '/v1/owner/rfq', { ...RFQ_BODY, target: 'made-zz', revision: 0 });
    assert.equal(unknown.status, 422);
    assert.equal((await unknown.json()).error, 'unknown_platform');

    const hostile = await post(env, '/v1/owner/rfq', {
      ...RFQ_BODY, revision: 0,
      description: { ar: 'نص', en: '<p onclick="steal()">x</p>' },
    });
    assert.equal(hostile.status, 422);
    assert.equal((await hostile.json()).error, 'active_html_refused');

    const missing = await post(env, '/v1/owner/rfq', { ...RFQ_BODY, revision: 0, title: { ar: '', en: 'x' } });
    assert.equal(missing.status, 422);
    assert.equal((await missing.json()).error, 'field_required');

    const badId = await post(env, '/v1/owner/rfq', { ...RFQ_BODY, revision: 0, id: 'bad_id!' });
    assert.equal(badId.status, 422);
    assert.equal((await badId.json()).error, 'invalid_rfq_id');

    const badRevision = await post(env, '/v1/owner/rfq', { ...RFQ_BODY, revision: -3 });
    assert.equal(badRevision.status, 422);
    assert.equal((await badRevision.json()).error, 'invalid_revision');

    assert.equal(bridge.requests.filter((entry) => entry.path === '/api/ai/central/draft').length, 0,
      'a refused body never reaches the bridge');
  } finally { bridge.server.close(); }
});

test('a bridge without the route is relayed verbatim, never reported as success', async () => {
  const bridge = await startBridge();
  try {
    const env = makeEnv(bridge.origin);
    const listed = await call(env, '/v1/owner/rfq', { headers: ownerHeaders });
    assert.equal(listed.status, 404);
    assert.match((await listed.json()).error,
      /not_found: no owner service route for \/api\/ai\/central\/requests/);

    const created = await post(env, '/v1/owner/rfq', { ...RFQ_BODY, revision: 0 });
    assert.equal(created.status, 404);
    assert.match((await created.json()).error,
      /not_found: no owner service route for \/api\/ai\/central\/draft/);
  } finally { bridge.server.close(); }
});

test('delete and restore are real bridge calls, each owing an owner approval', async () => {
  const bridge = await startBridge({ central: true });
  try {
    const env = makeEnv(bridge.origin, { OWNER_APPROVAL_KEY: APPROVAL });
    const refused = await call(env, '/v1/owner/rfq/RFQ-AUD-1', { method: 'DELETE', headers: ownerHeaders });
    assert.equal(refused.status, 428);
    const requirement = (await refused.json()).approval;
    assert.equal(requirement.tool, 'delete_rfq');
    assert.equal(requirement.target, 'RFQ-AUD-1');
    assert.equal(requirement.params.id, 'RFQ-AUD-1');
    assert.match(requirement.params_digest, /^[a-f0-9]{64}$/);
    assert.equal(requirement.single_use, true);
    assert.equal(bridge.requests.filter((entry) => entry.method === 'DELETE').length, 1,
      'the refusal cost one bridge call and deleted nothing');

    const filed = await post(env, '/v1/owner/approvals', { tool: 'delete_rfq', target: 'RFQ-AUD-1',
      params: requirement.params, params_digest: requirement.params_digest });
    assert.equal(filed.status, 201, JSON.stringify(await filed.clone().json()));
    const approval = await filed.json();
    assert.equal(approval.approved, true);
    assert.equal(approval.approved_by, 'owner-master:owner-master');
    // The assertion carried the approval header and never the service credential.
    const seeded = bridge.requests.find((entry) => entry.path === '/api/ai/owner/approvals');
    assert.ok(seeded, 'the bridge saw the approval');
    assert.equal(seeded.serviceKey, '', 'the service credential is refused on this route');
    assert.ok(seeded.approval.includes('.'), 'the assertion is signed');
    const claims = JSON.parse(Buffer.from(seeded.approval.split('.')[0], 'base64url').toString('utf8'));
    assert.equal(claims.tool, 'delete_rfq');
    assert.equal(claims.via, 'owner-master');
    assert.equal(claims.target, 'RFQ-AUD-1');

    const deleted = await call(env, '/v1/owner/rfq/RFQ-AUD-1', { method: 'DELETE', headers: ownerHeaders });
    assert.equal(deleted.status, 200);
    const gone = await deleted.json();
    assert.equal(gone.deleted, true);
    assert.equal(gone.collection, 'archived');
    assert.equal(gone.restorable, true);
    // A second delete would need a second approval: the bridge spent the first one.
    const again = await call(env, '/v1/owner/rfq/RFQ-AUD-1', { method: 'DELETE', headers: ownerHeaders });
    assert.equal(again.status, 428, 'one approval, one deletion');

    // The archived row is still readable, and restoring it owes its own approval.
    const archived = await (await call(env, '/v1/owner/rfq/RFQ-AUD-1', { headers: ownerHeaders })).json();
    assert.equal(archived.collection, 'archived');
    const restoreRefused = await post(env, '/v1/owner/rfq/RFQ-AUD-1/restore', undefined);
    assert.equal(restoreRefused.status, 428);
    const restoreRequirement = (await restoreRefused.json()).approval;
    assert.equal(restoreRequirement.tool, 'restore_rfq');
    const restoreFiled = await post(env, '/v1/owner/approvals', { tool: 'restore_rfq',
      target: 'RFQ-AUD-1', params: restoreRequirement.params });
    assert.equal(restoreFiled.status, 201);
    const restored = await post(env, '/v1/owner/rfq/RFQ-AUD-1/restore', {});
    assert.equal(restored.status, 200);
    const back = await restored.json();
    assert.equal(back.restored, true);
    assert.equal(back.collection, 'active');

    const audit = await (await call(env, '/v1/audit', { headers: ownerHeaders })).json();
    assert.ok(audit.items.some((row) => row.action === 'approval.file' && row.ok));
    assert.ok(audit.items.some((row) => row.action === 'rfq.delete' && row.ok));
    assert.ok(audit.items.some((row) => row.action === 'rfq.restore' && row.ok));
  } finally { bridge.server.close(); }
});

test('an approval is filed only for an operation the bridge can approve', async () => {
  const bridge = await startBridge({ central: true });
  try {
    const env = makeEnv(bridge.origin, { OWNER_APPROVAL_KEY: APPROVAL });
    const unknown = await post(env, '/v1/owner/approvals', { tool: 'send_email', target: 'X' });
    assert.equal(unknown.status, 422);
    assert.equal((await unknown.json()).error, 'not_approvable_from_console');
    const noTarget = await post(env, '/v1/owner/approvals', { tool: 'backup_create' });
    assert.equal(noTarget.status, 422);
    assert.equal(bridge.requests.filter((entry) => entry.path === '/api/ai/owner/approvals').length, 0,
      'a refused approval never reaches the bridge');

    // Without a signing secret the console refuses rather than filing an unsigned decision.
    const unconfigured = makeEnv(bridge.origin);
    const missing = await post(unconfigured, '/v1/owner/approvals',
      { tool: 'backup_create', target: 'database', params: { platforms: [] } });
    assert.equal(missing.status, 503);
    assert.equal((await missing.json()).error, 'owner_approval_key_missing');

    // And a key that is another credential is refused too.
    const reused = makeEnv(bridge.origin, { OWNER_APPROVAL_KEY: SERVICE });
    const clash = await post(reused, '/v1/owner/approvals',
      { tool: 'backup_create', target: 'database', params: { platforms: [] } });
    assert.equal(clash.status, 503);
    assert.equal((await clash.json()).error, 'owner_approval_key_must_be_distinct');

    // A bridge without the route answers with its own refusal, relayed and never converted.
    const bare = await startBridge();
    const routed = makeEnv(bare.origin, { OWNER_APPROVAL_KEY: APPROVAL });
    const relayed = await post(routed, '/v1/owner/approvals',
      { tool: 'backup_create', target: 'database', params: { platforms: [] } });
    assert.equal(relayed.status, 404, 'the bridge refusal is the answer');
    assert.match((await relayed.json()).error,
      /not_found: no owner service route for \/api\/ai\/owner\/approvals/);
    bare.server.close();
  } finally { bridge.server.close(); }
});

test('sectors are created, renamed and deleted at the bridge', async () => {
  const bridge = await startBridge({ central: true });
  try {
    const env = makeEnv(bridge.origin);
    const listed = await (await call(env, '/v1/owner/sectors', { headers: ownerHeaders })).json();
    assert.equal(listed.total, 2);
    assert.equal(listed.items[0].en, 'Construction');
    assert.equal(listed.items[0].requests, 1);
    assert.equal(listed.items[0].source, 'seed', 'the seeded rows are labelled as such');

    const created = await post(env, '/v1/owner/sectors', { en: 'Logistics', ar: 'لوجستيات' });
    assert.equal(created.status, 201);
    const row = await created.json();
    assert.equal(row.en, 'Logistics');
    assert.equal(row.source, 'owner');

    const blank = await post(env, '/v1/owner/sectors', { en: '  ' });
    assert.equal(blank.status, 422);
    assert.equal((await blank.json()).error, 'field_required');

    const renamed = await call(env, '/v1/owner/sectors/' + row.id,
      { method: 'PATCH', headers: { ...ownerHeaders, 'content-type': 'application/json' },
        body: JSON.stringify({ en: 'Logistics and freight' }) });
    assert.equal(renamed.status, 200);
    assert.equal((await renamed.json()).en, 'Logistics and freight');

    // A sector a live request still uses is refused by the bridge, verbatim.
    const inUse = await call(env, '/v1/owner/sectors/' + 'sec-' + 'a'.repeat(16),
      { method: 'DELETE', headers: ownerHeaders });
    assert.equal(inUse.status, 409);
    assert.match((await inUse.json()).error, /sector_in_use/);

    const removed = await call(env, '/v1/owner/sectors/' + row.id, { method: 'DELETE', headers: ownerHeaders });
    assert.equal(removed.status, 200);
    const gone = await removed.json();
    assert.equal(gone.deleted, true);
    assert.equal(gone.reassigned, 0);

    const after = await (await call(env, '/v1/owner/sectors', { headers: ownerHeaders })).json();
    assert.equal(after.total, 2, 'the unused sector is gone, the seeded ones remain');
    const audit = await (await call(env, '/v1/audit', { headers: ownerHeaders })).json();
    for (const action of ['sector.create', 'sector.update', 'sector.delete']) {
      assert.ok(audit.items.some((entry) => entry.action === action && entry.ok), action);
    }
    // The shape the page renders never carries a field the bridge did not report.
    const shaped = safeSector({ id: row.id, en: 'x', ar: 'ص', requests: '3', secret: 'no' });
    assert.equal(shaped.secret, undefined);
    assert.equal(shaped.requests, 3);
  } finally { bridge.server.close(); }
});

test('a sensitive operation is approved once and cannot be replayed', async () => {
  const bridge = await startBridge({ central: true });
  try {
    const env = makeEnv(bridge.origin, { VERIFY_SECRET: VERIFY });
    const service = { 'content-type': 'application/json', 'x-service-key': VERIFY };
    const client = await (await post(env, '/v1/clients',
      { name: 'rfq-backend', kind: 'engineer', scopes: ['send_email', 'mcp.access'] })).json();
    assert.ok(client.id);

    const ask = (target) => call(env, '/v1/approvals/request', { method: 'POST', headers: service,
      body: JSON.stringify({ client_id: client.id, tool: 'send_email', target,
        params_hash: 'f'.repeat(32), reason: 'send the RFQ email' }) });
    const first = await (await ask('RFQ-AUD-1')).json();
    const second = await (await ask('RFQ-AUD-2')).json();

    const pending = await (await call(env, '/v1/owner/approvals', { headers: ownerHeaders })).json();
    assert.equal(pending.items.length, 2);
    assert.ok(pending.items.every((row) => row.tool === 'send_email'));

    const approved = await post(env, '/v1/owner/approvals/decide', { id: first.id, decision: 'approve' });
    assert.equal(approved.status, 200);
    assert.equal((await approved.json()).decision, 'approved');
    const replay = await post(env, '/v1/owner/approvals/decide', { id: first.id, decision: 'reject' });
    assert.equal(replay.status, 409);
    assert.equal((await replay.json()).error, 'approval_already_decided');

    const rejected = await post(env, '/v1/owner/approvals/decide', { id: second.id, decision: 'reject' });
    assert.equal(rejected.status, 200);
    assert.equal((await rejected.json()).decision, 'rejected');

    const after = await (await call(env, '/v1/owner/approvals', { headers: ownerHeaders })).json();
    assert.equal(after.items.length, 0, 'decided approvals leave the queue');
    const audit = await (await call(env, '/v1/audit', { headers: ownerHeaders })).json();
    assert.ok(audit.items.some((row) => row.action === 'approval.decide' && row.scope === 'approved'));
    assert.ok(audit.items.some((row) => row.action === 'approval.decide' && row.scope === 'rejected'));
  } finally { bridge.server.close(); }
});

test('the kill switch refuses client operations and leaves the owner console reachable', async () => {
  const bridge = await startBridge({ central: true });
  try {
    const env = makeEnv(bridge.origin, { VERIFY_SECRET: VERIFY });
    const armed = await post(env, '/v1/controls', { key: 'kill_switch', value: true });
    assert.equal(armed.status, 200);
    assert.equal((await armed.json()).controls.kill_switch, true);

    const client = await call(env, '/v1/verify', { method: 'POST', headers: ownerHeaders,
      body: JSON.stringify({ token: 'anything' }) });
    assert.equal(client.status, 503);
    assert.equal((await client.json()).error, 'kill_switch_active');

    // The owner keeps control of his own gateway: the administration routes still answer.
    assert.equal((await call(env, '/v1/owner/approvals', { headers: ownerHeaders })).status, 200);
    assert.equal((await call(env, '/v1/owner/rfq', { headers: ownerHeaders })).status, 200);
    assert.equal((await call(env, '/health')).status, 200);
    // ...and only with owner authority: no session means 401, not a bypass.
    assert.equal((await call(env, '/v1/owner/approvals')).status, 401);

    const cleared = await post(env, '/v1/controls', { key: 'kill_switch', value: false });
    assert.equal((await cleared.json()).controls.kill_switch, false);
    assert.notEqual((await call(env, '/v1/verify', { method: 'POST', headers: ownerHeaders,
      body: JSON.stringify({ token: 'anything' }) })).status, 503);
  } finally { bridge.server.close(); }
});

test('a chatgpt credential takes its platform grant from the bridge registry', async () => {
  const bridge = await startBridge();
  try {
    const env = makeEnv(bridge.origin);
    const registry = await (await call(env, '/v1/owner/platforms', { headers: ownerHeaders })).json();
    const grant = registry.items.filter((row) => ['made-eg', 'tenders-sa'].includes(row.id)).map((row) => row.id);
    assert.deepEqual(grant, ['made-eg', 'tenders-sa']);

    const issued = await post(env, '/v1/clients', { name: 'Hermes agent', kind: 'hermes',
      scopes: ['mcp.access', 'rfq.read'], platforms: grant, platform_mode: 'selected',
      expires_in_hours: 24, rate_limit: 60 });
    const client = await issued.json();
    assert.equal(issued.status, 201, JSON.stringify(client));
    assert.ok(client.token.length > 20, 'the secret is returned once');

    const listed = await (await call(env, '/v1/clients', { headers: ownerHeaders })).json();
    const row = listed.items.find((entry) => entry.id === client.id);
    assert.equal(row.kind, 'hermes');
    assert.deepEqual(row.platforms, ['made-eg', 'tenders-sa']);
    assert.equal(row.platform_mode, 'selected');
    assert.ok(!JSON.stringify(listed).includes(client.token), 'the secret is never listed again');
  } finally { bridge.server.close(); }
});

test('every new console route refuses a caller with no owner session', async () => {
  const bridge = await startBridge({ central: true });
  try {
    const env = makeEnv(bridge.origin, { VERIFY_SECRET: VERIFY });
    const attempts = [
      ['GET', '/v1/owner/rfq', undefined],
      ['GET', '/v1/owner/approvals', undefined],
      ['POST', '/v1/owner/rfq', { ...RFQ_BODY, revision: 0 }],
      ['POST', '/v1/owner/approvals/decide', { id: 'x', decision: 'approve' }],
      ['DELETE', '/v1/owner/rfq/RFQ-AUD-1', undefined],
      ['POST', '/v1/controls', { key: 'kill_switch', value: true }],
      ['POST', '/v1/clients', { name: 'nobody', scopes: ['mcp.access'] }],
      ['GET', '/v1/clients', undefined],
    ];
    for (const [method, path, body] of attempts) {
      const response = await call(env, path, { method,
        headers: { 'content-type': 'application/json' },
        body: body === undefined ? undefined : JSON.stringify(body) });
      assert.equal(response.status, 401, method + ' ' + path + ' → ' + response.status);
    }
    // A wrong bearer is not a session either.
    const forged = await call(env, '/v1/owner/rfq', { headers: { authorization: 'Bearer not-the-owner' } });
    assert.equal(forged.status, 401);
    // And the bridge never saw a mutation attempt.
    assert.equal(bridge.requests.filter((entry) => entry.method === 'POST').length, 0);
  } finally { bridge.server.close(); }
});

// ---------------------------------------------------------------------------------------------
// RC.2.1 — supplier requests: the same panel, a separate list
// ---------------------------------------------------------------------------------------------
// A complete offer, as `ai_bridge/central.py:_validate_supplier_request` requires it: the bridge
// refuses a supplier request without a contact, what is offered, how to reach the supplier, the
// platform it arrived from and the date it was received.
const SR_BODY = {
  title: { ar: 'طلب توريد مضخات', en: 'Pump supply request' },
  company: { ar: 'الإسكندرية للمضخات', en: 'Alex Pumps' },
  contact: { ar: 'أحمد فتحي', en: 'Ahmed Fathy' },
  products: { ar: 'مضخات مياه', en: 'Water pumps' },
  sector: { ar: 'مياه', en: 'Water' },
  description: { ar: '<p>وصف عربي</p>', en: '<p>Supplier enquiry</p>' },
  location: { ar: 'مصر', en: 'Egypt' },
  email: 'ahmed@alexpumps.example', phone: '+20 100 123 4567', whatsapp: '+20 100 123 4567',
  website: 'https://alexpumps.example', source_platform: 'made-eg', received_at: '2026-12-01',
  kind: 'supply', expiry: '2027-06-30', target: 'made-eg',
};

test('a stored request is typed by its own record, never by the list it came from', () => {
  assert.deepEqual(requestTypeOf({ record: { request_type: 'supplier_request' } }),
    { type: 'supplier_request', source: 'request_type' });
  assert.deepEqual(requestTypeOf({ record: { reporting: { reference: 'SR-2026-1' } } }),
    { type: 'supplier_request', source: 'reference_prefix' });
  assert.deepEqual(requestTypeOf({ record: { reporting: { reference: 'P-RFQ-1' } } }),
    { type: 'rfq', source: 'no_discriminator' });
  // A declared type wins over the reference in both directions: a record is what it says it is.
  assert.equal(requestTypeOf({ record: { request_type: 'rfq', reporting: { reference: 'SR-9' } } }).type, 'rfq');
  // A kind this console does not administer is neither an RFQ nor a supplier request.
  assert.deepEqual(requestTypeOf({ record: { request_type: 'quotation_request' } }),
    { type: 'other', source: 'unrecognised_request_type' });
  assert.deepEqual(requestTypeOf(null), { type: 'rfq', source: 'no_discriminator' });
  assert.deepEqual(requestCensus([
    { record: { reporting: { reference: 'SR-1' } } },
    { record: {} },
    { record: { request_type: 'supplier_request' } },
    { record: { request_type: 'quotation_request' } },
  ]), { rfq: 1, supplier_request: 2, other: 1 });
  // The shaping function carries the type and its evidence; an unknown field still cannot leak.
  const shaped = safeRfq({ id: 'SR-1', record: { reporting: { reference: 'SR-1' }, secret: 'no' } });
  assert.equal(shaped.request_type, 'supplier_request');
  assert.equal(shaped.type_source, 'reference_prefix');
  assert.equal(shaped.secret, undefined);
});

test('the two request lists never mix and report their totals separately', async () => {
  // The bridge under test is the one this tree ships: `GET /api/ai/supplier-requests` answers
  // 200 with a valid service key, which the real-bridge test at the end of this file measures
  // again over the wire.
  const bridge = await startBridge({ central: true, supplierFamily: true });
  try {
    const env = makeEnv(bridge.origin);
    const rfq = await (await call(env, '/v1/owner/rfq?limit=20', { headers: ownerHeaders })).json();
    assert.deepEqual(rfq.items.map((row) => row.id).sort(), ['RFQ-AUD-1', 'RFQ-AUD-2'],
      'a supplier request is never listed as an RFQ');
    assert.equal(rfq.total, 2, 'the RFQ total counts RFQs only');
    assert.equal(rfq.totals.supplier_request, 1, 'and reports the other type separately');
    assert.equal(rfq.request_type, 'rfq');
    assert.equal(rfq.type_filtered_by, 'console', 'the type dimension says who applied it');
    assert.equal(rfq.bridge_family, 'shared',
      'an RFQ is stored on the shared register, whether or not the mirror exists');
    assert.equal(rfq.probe, null, 'the RFQ panel has no second family to probe');
    assert.equal(rfq.type_source, 'no_discriminator',
      'an RFQ row carries neither request_type nor an SR- reference');

    const sr = await (await call(env, '/v1/owner/supplier-requests?limit=20', { headers: ownerHeaders })).json();
    assert.equal(sr.status, undefined);
    assert.deepEqual(sr.items.map((row) => row.id), ['SR-AUD-1']);
    assert.equal(sr.total, 1);
    assert.equal(sr.request_type, 'supplier_request');
    assert.equal(sr.bridge_family, 'mirrored', 'the family this bridge actually serves');
    assert.equal(sr.bridge_route, 'GET /api/ai/supplier-requests');
    assert.equal(sr.probe.available, true);
    assert.equal(sr.probe.status, 200, 'the probe measured the route that answers');
    assert.equal(sr.probe.family, 'mirrored');
    assert.equal(sr.probe.probe_path, '/api/ai/supplier-requests?limit=1',
      'the exact call the probe made');
    assert.equal(sr.probe.request_type, 'supplier_request',
      'the bridge says which register it served');
    assert.equal(sr.type_filtered_by, 'bridge', 'the bridge applied the type itself');
    assert.equal(sr.foreign, 0, 'the mirrored register held no row of the other type');
    assert.equal(sr.totals.supplier_request, 1);
    assert.equal(sr.totals.rfq, null,
      'the mirrored register counts its own rows; the RFQ count stays on the RFQ panel');

    // Search narrows each list on its own rows.
    const srSearch = await (await call(env, '/v1/owner/supplier-requests?q=alex', { headers: ownerHeaders })).json();
    assert.deepEqual(srSearch.items.map((row) => row.id), ['SR-AUD-1']);
    const rfqSearch = await (await call(env, '/v1/owner/rfq?q=alex', { headers: ownerHeaders })).json();
    assert.equal(rfqSearch.total, 0, 'the same search finds nothing in the RFQ list');

    // The window is the bridge's on the mirrored list, and the console's typed window on the
    // shared one: either way pages neither overlap nor skip.
    const forwarded = bridge.requests.filter((entry) => entry.path.startsWith('/api/ai/supplier-requests?'));
    assert.ok(forwarded.some((entry) => entry.path.includes('limit=20')),
      'the supplier list forwards its window to the mirrored route');
    const first = await (await call(env, '/v1/owner/rfq?limit=1&offset=0', { headers: ownerHeaders })).json();
    const second = await (await call(env, '/v1/owner/rfq?limit=1&offset=1', { headers: ownerHeaders })).json();
    assert.equal(first.total, 2);
    assert.equal(second.total, 2);
    assert.notEqual(first.items[0].id, second.items[0].id);
    assert.equal(first.has_more, true);
    assert.equal(second.has_more, false);

    // The detail view refuses to open a row of the other type into this panel's editor.
    const foreign = await (await call(env, '/v1/owner/rfq/SR-AUD-1', { headers: ownerHeaders })).json();
    assert.equal(foreign.request_type, 'supplier_request', 'the row says what it is wherever it is read');
  } finally { bridge.server.close(); }
});

test('a bridge with no mirrored family answers 404 and the console falls back to the shared register', async () => {
  const bridge = await startBridge({ central: true });
  try {
    const env = makeEnv(bridge.origin);
    const rfq = await (await call(env, '/v1/owner/rfq?limit=20', { headers: ownerHeaders })).json();
    assert.deepEqual(rfq.items.map((row) => row.id).sort(), ['RFQ-AUD-1', 'RFQ-AUD-2'],
      'a supplier request is never listed as an RFQ');
    assert.equal(rfq.total, 2, 'the RFQ total counts RFQs only');
    assert.equal(rfq.totals.supplier_request, 1, 'and reports the other type separately');
    assert.equal(rfq.type_filtered_by, 'console', 'the type dimension says who applied it');

    const sr = await (await call(env, '/v1/owner/supplier-requests?limit=20', { headers: ownerHeaders })).json();
    assert.equal(sr.status, undefined);
    assert.deepEqual(sr.items.map((row) => row.id), ['SR-AUD-1']);
    assert.equal(sr.total, 1);
    assert.equal(sr.totals.rfq, 2, 'the supplier panel also reports the RFQ count, separately');
    assert.equal(sr.request_type, 'supplier_request');
    assert.equal(sr.bridge_family, 'shared', 'the mirrored family is genuinely not on this bridge');
    assert.equal(sr.probe.available, false);
    assert.equal(sr.probe.family, 'shared');
    assert.equal(sr.probe.status, 404, 'the probe measured the missing route');
    assert.equal(sr.probe.bridge_status, 404);
    assert.match(sr.probe.error, /supplier-requests/);
    assert.equal(sr.bridge_route, 'GET /api/ai/central/requests', 'the route the bridge does publish');
    assert.equal(sr.type_filtered_by, 'console', 'the console applied the type on the shared store');
    assert.equal(sr.type_source, 'reference_prefix', 'the SR- reference is the discriminator here');

    // Search narrows each list on its own rows.
    const srSearch = await (await call(env, '/v1/owner/supplier-requests?q=alex', { headers: ownerHeaders })).json();
    assert.deepEqual(srSearch.items.map((row) => row.id), ['SR-AUD-1']);
    const rfqSearch = await (await call(env, '/v1/owner/rfq?q=alex', { headers: ownerHeaders })).json();
    assert.equal(rfqSearch.total, 0, 'the same search finds nothing in the RFQ list');

    // Pagination is applied to the typed set, so pages neither overlap nor skip.
    const first = await (await call(env, '/v1/owner/rfq?limit=1&offset=0', { headers: ownerHeaders })).json();
    const second = await (await call(env, '/v1/owner/rfq?limit=1&offset=1', { headers: ownerHeaders })).json();
    assert.equal(first.total, 2);
    assert.equal(second.total, 2);
    assert.notEqual(first.items[0].id, second.items[0].id);
    assert.equal(first.has_more, true);
    assert.equal(second.has_more, false);

    // The detail view refuses to open a row of the other type into this panel's editor.
    const foreign = await (await call(env, '/v1/owner/rfq/SR-AUD-1', { headers: ownerHeaders })).json();
    assert.equal(foreign.request_type, 'supplier_request', 'the row says what it is wherever it is read');
  } finally { bridge.server.close(); }
});

test('a probe a bridge refuses is an error, never a silent fallback to the shared register', async () => {
  // 404 is the only answer that means "no such route". Everything else is a measurement that
  // could not be taken, and serving the shared register under a `shared` label after one of
  // these would report the wrong list with confidence.
  for (const answered of [401, 403, 422, 503]) {
    const bridge = await startBridge({ central: true, familyProbe: answered });
    try {
      const env = makeEnv(bridge.origin);
      const response = await call(env, '/v1/owner/supplier-requests', { headers: ownerHeaders });
      const body = await response.json();
      // 401/403 are this Worker's credential, so they stay a 502 upstream failure - with the
      // bridge's own number kept in the detail instead of being thrown away.
      const relayed = answered === 401 || answered === 403 ? 502 : answered;
      assert.equal(response.status, relayed, 'the bridge answered ' + answered);
      assert.equal(body.error, 'supplier_family_unavailable');
      assert.match(body.detail, new RegExp('answered ' + relayed));
      if (relayed !== answered) assert.match(body.detail, new RegExp('this bridge said ' + answered));
      assert.equal(body.bridge_family, undefined, 'no family is claimed');
      assert.ok(!bridge.requests.some((entry) => entry.path.startsWith('/api/ai/central/requests')),
        'a refused probe never falls back to the shared store');

      // And the refusal is not cached: the next call measures the bridge again.
      const before = bridge.requests.filter((entry) => entry.path.startsWith('/api/ai/supplier-requests')).length;
      await call(env, '/v1/owner/supplier-requests', { headers: ownerHeaders });
      const after = bridge.requests.filter((entry) => entry.path.startsWith('/api/ai/supplier-requests')).length;
      assert.equal(after, before + 1, 'a refused probe is re-measured, not remembered (' + answered + ')');
    } finally { bridge.server.close(); }
  }
});

test('a supplier request is created, edited, published, deleted and restored at the bridge', async () => {
  const bridge = await startBridge({ central: true, supplierFamily: true });
  try {
    const env = makeEnv(bridge.origin, { OWNER_APPROVAL_KEY: APPROVAL });
    const created = await post(env, '/v1/owner/supplier-requests', { ...SR_BODY, revision: 0 });
    const saved = await created.json();
    assert.equal(created.status, 201, JSON.stringify(saved));
    assert.match(saved.id, /^SR-[A-Z0-9]+$/, 'the id is an SR-… reference: ' + saved.id);
    assert.equal(saved.request_type, 'supplier_request');
    // On the mirrored family the type travels in the record itself, because that register
    // stores supplier requests only and says so.
    assert.equal(saved.type_source, 'request_type');
    // The bridge owns the numbering: the console sends none and reads the allocated one back.
    assert.match(saved.reference, /^SR-\d{6}$/, 'the bridge numbered it: ' + saved.reference);
    assert.notEqual(saved.reference, saved.id, 'the number belongs to the bridge series, not to the generated id');

    const sent = bridge.requests.find((entry) => entry.method === 'POST'
      && entry.path === '/api/ai/supplier-requests');
    assert.ok(sent, 'creation speaks the mirrored route the bridge publishes');
    assert.equal(sent.body.record.request_type, 'supplier_request',
      'the mirrored family requires the type in the record');
    assert.equal(sent.body.record.reporting.reference, undefined,
      'the bridge numbers a supplier request itself, so the console sends no reference');
    assert.equal(sent.body.record.reporting.platformId, 'made-eg', 'the platform came from the registry');

    // The new row is in the supplier list and nowhere else.
    const listed = await (await call(env, '/v1/owner/supplier-requests', { headers: ownerHeaders })).json();
    assert.equal(listed.total, 2);
    const rfq = await (await call(env, '/v1/owner/rfq?limit=50', { headers: ownerHeaders })).json();
    assert.ok(!rfq.items.some((row) => row.id === saved.id), 'the RFQ list must not grow an SR row');

    const edited = await post(env, '/v1/owner/supplier-requests',
      { ...SR_BODY, id: saved.id, revision: 1, title: { ar: 'عنوان محدث', en: 'Updated pump request' } });
    assert.equal(edited.status, 200);
    assert.equal((await edited.json()).revision, 2);

    // Publishing is the bridge's own route, and its answers are relayed whole. On the mirrored
    // family the publish owes `supplier_request_publish`, and neither side's approvable list
    // names it: the console says so with the bridge's own refusal instead of pretending to send.
    const publish = await post(env, '/v1/owner/supplier-requests/' + saved.id + '/publish', {});
    assert.equal(publish.status, 428, 'publish owes an owner approval');
    const requirement = (await publish.json()).approval;
    assert.equal(requirement.tool, 'supplier_request_publish');
    assert.equal(requirement.approvable_from_console, false,
      'the bridge itself says this one is not the console\'s to file');
    const filed = await post(env, '/v1/owner/approvals', { tool: requirement.tool, target: saved.id,
      params: requirement.params, params_digest: requirement.params_digest });
    assert.equal(filed.status, 422, 'the console may not pre-approve a publish');
    assert.equal((await filed.json()).error, 'not_approvable_from_console');
    const stillRefused = await post(env, '/v1/owner/supplier-requests/' + saved.id + '/publish', {});
    assert.equal(stillRefused.status, 428, 'and the publish stays refused rather than faked');
    const unpublish = await post(env, '/v1/owner/supplier-requests/' + saved.id + '/unpublish', {});
    assert.equal(unpublish.status, 428, 'unpublish reaches the bridge and relays its own demand');

    // Deletion: typed phrase first, then the bridge's single-use approval. The mirrored family
    // names it `supplier_request_delete`, so that is the approval the console must file - the
    // RFQ name would be a different tool and buy nothing.
    const noPhrase = await call(env, '/v1/owner/supplier-requests/' + saved.id,
      { method: 'DELETE', headers: ownerHeaders, body: JSON.stringify({ confirm: 'yes' }) });
    assert.equal(noPhrase.status, 422);
    assert.equal((await noPhrase.json()).error, 'confirmation_required');
    assert.equal(bridge.requests.filter((entry) => entry.method === 'DELETE').length, 0,
      'a wrong phrase never reaches the bridge');

    const refuseDelete = await call(env, '/v1/owner/supplier-requests/' + saved.id,
      { method: 'DELETE', headers: ownerHeaders, body: JSON.stringify({ confirm: 'DELETE ' + saved.id }) });
    assert.equal(refuseDelete.status, 428);
    const deleteRequirement = (await refuseDelete.json()).approval;
    assert.equal(deleteRequirement.tool, 'supplier_request_delete');
    const deleteFiled = await post(env, '/v1/owner/approvals', { tool: 'supplier_request_delete',
      target: saved.id, params: deleteRequirement.params,
      params_digest: deleteRequirement.params_digest });
    assert.equal(deleteFiled.status, 201, 'the console may file the deletion it is asked for');
    const deleted = await call(env, '/v1/owner/supplier-requests/' + saved.id,
      { method: 'DELETE', headers: ownerHeaders, body: JSON.stringify({ confirm: 'DELETE ' + saved.id }) });
    assert.equal(deleted.status, 200);
    const gone = await deleted.json();
    assert.equal(gone.deleted, true);
    assert.equal(gone.collection, 'archived');

    // Restore owes its own approval, and the phrase is checked before the bridge is called.
    const noRestorePhrase = await post(env, '/v1/owner/supplier-requests/' + saved.id + '/restore', {});
    assert.equal(noRestorePhrase.status, 422);
    const restoreRefused = await post(env, '/v1/owner/supplier-requests/' + saved.id + '/restore',
      { confirm: 'RESTORE ' + saved.id });
    assert.equal(restoreRefused.status, 428);
    const restoreRequirement = (await restoreRefused.json()).approval;
    assert.equal(restoreRequirement.tool, 'supplier_request_restore');
    const restoreFiled = await post(env, '/v1/owner/approvals', { tool: 'supplier_request_restore',
      target: saved.id, params: restoreRequirement.params,
      params_digest: restoreRequirement.params_digest });
    assert.equal(restoreFiled.status, 201);
    const restored = await post(env, '/v1/owner/supplier-requests/' + saved.id + '/restore',
      { confirm: 'RESTORE ' + saved.id });
    assert.equal(restored.status, 200);
    assert.equal((await restored.json()).collection, 'active');

    // Every step reached the mirrored route, not the shared one: the 428 attempt and the
    // approved retry are the two DELETE calls this panel made.
    assert.equal(bridge.requests.filter((entry) => entry.method === 'DELETE'
      && entry.path === '/api/ai/supplier-requests/' + saved.id).length, 2,
      'refused once, then deleted after the approval — both on the mirrored route');
    assert.ok(!bridge.requests.some((entry) => entry.method === 'DELETE'
      && entry.path.startsWith('/api/ai/central/')), 'the shared store was never deleted from');

    const audit = await (await call(env, '/v1/audit', { headers: ownerHeaders })).json();
    for (const action of ['supplier_request.create', 'supplier_request.edit',
      'supplier_request.delete', 'supplier_request.restore']) {
      assert.ok(audit.items.some((row) => row.action === action && row.ok), action);
    }
  } finally { bridge.server.close(); }
});

test('a supplier request on the shared register is created, edited, deleted and restored', async () => {
  // The same panel against a bridge that publishes no mirrored family: the `SR-…` reference is
  // the discriminator, and `request_type` is never sent because this family refuses it.
  const bridge = await startBridge({ central: true });
  try {
    const env = makeEnv(bridge.origin, { OWNER_APPROVAL_KEY: APPROVAL });
    const created = await post(env, '/v1/owner/supplier-requests', { ...SR_BODY, revision: 0 });
    const saved = await created.json();
    assert.equal(created.status, 201, JSON.stringify(saved));
    assert.equal(saved.type_source, 'reference_prefix');
    const sent = bridge.requests.find((entry) => entry.method === 'POST' && entry.path === '/api/ai/central/draft');
    assert.equal(sent.body.record.request_type, undefined,
      'this bridge refuses request_type, so the console must not send it');
    assert.match(sent.body.record.reporting.reference, /^SR-/);

    const refuseDelete = await call(env, '/v1/owner/supplier-requests/' + saved.id,
      { method: 'DELETE', headers: ownerHeaders, body: JSON.stringify({ confirm: 'DELETE ' + saved.id }) });
    assert.equal(refuseDelete.status, 428);
    const deleteRequirement = (await refuseDelete.json()).approval;
    assert.equal(deleteRequirement.tool, 'delete_rfq', 'the shared family names the RFQ tool');
    await post(env, '/v1/owner/approvals', { tool: 'delete_rfq', target: saved.id,
      params: deleteRequirement.params, params_digest: deleteRequirement.params_digest });
    const deleted = await call(env, '/v1/owner/supplier-requests/' + saved.id,
      { method: 'DELETE', headers: ownerHeaders, body: JSON.stringify({ confirm: 'DELETE ' + saved.id }) });
    assert.equal(deleted.status, 200);
    assert.equal((await deleted.json()).collection, 'archived');

    const restoreRefused = await post(env, '/v1/owner/supplier-requests/' + saved.id + '/restore',
      { confirm: 'RESTORE ' + saved.id });
    assert.equal(restoreRefused.status, 428);
    const restoreRequirement = (await restoreRefused.json()).approval;
    assert.equal(restoreRequirement.tool, 'restore_rfq');
    await post(env, '/v1/owner/approvals', { tool: 'restore_rfq', target: saved.id,
      params: restoreRequirement.params, params_digest: restoreRequirement.params_digest });
    const restored = await post(env, '/v1/owner/supplier-requests/' + saved.id + '/restore',
      { confirm: 'RESTORE ' + saved.id });
    assert.equal(restored.status, 200);
    assert.equal((await restored.json()).collection, 'active');
  } finally { bridge.server.close(); }
});

test('a supplier request email is composed, held and sent as separate decisions', async () => {
  const bridge = await startBridge({ central: true });
  try {
    const env = makeEnv(bridge.origin);
    // A message for the RFQ, to prove a request cannot drive another request's mail.
    const other = await post(env, '/v1/owner/rfq/RFQ-AUD-1/emails',
      { subject: 'RFQ mail', body: 'hello', recipients: ['buyer@example.com'], hold: false });
    assert.equal(other.status, 201);
    const otherMail = await other.json();
    assert.equal(otherMail.state, 'pending_approval', 'composing submits, it does not send');

    const composed = await post(env, '/v1/owner/supplier-requests/SR-AUD-1/emails',
      { subject: 'Clarification', body: 'Please confirm the pump curve.',
        recipients: ['supplier@example.com'], hold: true });
    const held = await composed.json();
    assert.equal(composed.status, 201, JSON.stringify(held));
    assert.equal(held.held, true, 'composing holds it, it does not send it');
    assert.equal(held.state, 'held');
    // Three bridge calls, in this order: create (draft), submit (pending_approval), hold.
    const calls = bridge.requests.filter((entry) => entry.path.startsWith('/api/ai/emails'));
    assert.ok(calls.some((entry) => entry.method === 'POST' && entry.path === '/api/ai/emails'));
    assert.ok(calls.some((entry) => entry.path === '/api/ai/emails/' + held.id + '/submit'));
    assert.ok(calls.some((entry) => entry.path === '/api/ai/emails/' + held.id + '/hold'));
    assert.ok(!calls.some((entry) => entry.path.endsWith('/send')), 'a hold is not a send');

    const listed = await (await call(env, '/v1/owner/supplier-requests/SR-AUD-1/emails',
      { headers: ownerHeaders })).json();
    assert.deepEqual(listed.items.map((row) => row.id), [held.id], 'only this request’s mail');
    assert.equal(listed.items[0].subject, 'Clarification');

    // Sending is its own decision, and the pipeline is explicit: a held message is released
    // first, and only a queued one can go out.
    const sendFromHold = await post(env, '/v1/owner/supplier-requests/SR-AUD-1/emails/' + held.id + '/send', {});
    assert.equal(sendFromHold.status, 409, 'a held message is not a sendable one');
    assert.match((await sendFromHold.json()).error, /invalid_transition: held -> sending/);
    const released = await post(env, '/v1/owner/supplier-requests/SR-AUD-1/emails/' + held.id + '/release', {});
    assert.equal(released.status, 200);
    assert.equal((await released.json()).state, 'queued');
    const sent = await post(env, '/v1/owner/supplier-requests/SR-AUD-1/emails/' + held.id + '/send', {});
    assert.equal(sent.status, 200);
    assert.equal((await sent.json()).state, 'sent');

    // The mail of another request cannot be driven from this one.
    const wrong = await post(env, '/v1/owner/supplier-requests/SR-AUD-1/emails/' + otherMail.id + '/hold', {});
    assert.equal(wrong.status, 409);
    assert.equal((await wrong.json()).error, 'mail_not_in_request');

    const unknown = await post(env, '/v1/owner/supplier-requests/SR-AUD-1/emails/' + held.id + '/launch', {});
    assert.equal(unknown.status, 422);
    assert.equal((await unknown.json()).error, 'unknown_mail_action');

    const empty = await post(env, '/v1/owner/supplier-requests/SR-AUD-1/emails',
      { subject: '', body: '', recipients: [] });
    assert.equal(empty.status, 422);
    assert.equal((await empty.json()).error, 'field_required');

    const audit = await (await call(env, '/v1/audit', { headers: ownerHeaders })).json();
    assert.ok(audit.items.some((row) => row.action === 'mail.send' && row.ok));
  } finally { bridge.server.close(); }
});

test('the record-level review control reports the bridge refusal verbatim', async () => {
  const bridge = await startBridge({ central: true });
  try {
    const env = makeEnv(bridge.origin);
    const response = await post(env, '/v1/owner/supplier-requests/SR-AUD-1/review', { decision: 'approve' });
    assert.equal(response.status, 404, 'no owner-service route for a review on this bridge');
    assert.match((await response.json()).error, /no owner service route for \/api\/ai\/central\/review/);
    const note = await (await call(env, '/v1/owner/supplier-requests', { headers: ownerHeaders })).json();
    assert.equal(note.capabilities.review, false, 'the panel says so instead of offering a dead button');
    assert.equal(note.capabilities.review_route, 'POST /api/ai/central/review');
  } finally { bridge.server.close(); }
});

test('when the bridge publishes the mirrored family the console uses it', async () => {
  const bridge = await startBridge({ central: true, supplierFamily: true });
  try {
    const env = makeEnv(bridge.origin);
    const listed = await (await call(env, '/v1/owner/supplier-requests?limit=20', { headers: ownerHeaders })).json();
    assert.equal(listed.bridge_family, 'mirrored');
    assert.equal(listed.bridge_route, 'GET /api/ai/supplier-requests');
    assert.equal(listed.probe.available, true);
    assert.equal(listed.type_filtered_by, 'bridge', 'the bridge applied the type itself');
    assert.deepEqual(listed.items.map((row) => row.id), ['SR-AUD-1']);
    assert.equal(listed.totals.supplier_request, 1);

    // Creation speaks the mirrored route and carries the type the family requires.
    const created = await post(env, '/v1/owner/supplier-requests', { ...SR_BODY, revision: 0 });
    assert.equal(created.status, 201, JSON.stringify(await created.clone().json()));
    const sent = bridge.requests.filter((entry) => entry.method === 'POST'
      && entry.path === '/api/ai/supplier-requests').pop();
    assert.ok(sent, 'the mirrored route was used');
    assert.equal(sent.body.record.request_type, 'supplier_request');
    assert.equal(sent.body.record.reporting.reference, undefined,
      'the number comes from the bridge\'s own SR- series, never from the console');

    // The RFQ panel keeps speaking the shared family, and still refuses to show an SR row.
    const rfq = await (await call(env, '/v1/owner/rfq', { headers: ownerHeaders })).json();
    assert.equal(rfq.bridge_family, 'shared');
    assert.ok(!rfq.items.some((row) => row.request_type === 'supplier_request'));
  } finally { bridge.server.close(); }
});

test('every supplier-request route needs an owner session and, on a session, its CSRF token', async () => {
  const bridge = await startBridge({ central: true });
  try {
    const env = makeEnv(bridge.origin, { OWNER_APPROVAL_KEY: APPROVAL });
    const attempts = [
      ['GET', '/v1/owner/supplier-requests', undefined],
      ['GET', '/v1/owner/supplier-requests/SR-AUD-1', undefined],
      ['POST', '/v1/owner/supplier-requests', { ...SR_BODY, revision: 0 }],
      ['DELETE', '/v1/owner/supplier-requests/SR-AUD-1', { confirm: 'DELETE SR-AUD-1' }],
      ['POST', '/v1/owner/supplier-requests/SR-AUD-1/restore', { confirm: 'RESTORE SR-AUD-1' }],
      ['POST', '/v1/owner/supplier-requests/SR-AUD-1/publish', {}],
      ['POST', '/v1/owner/supplier-requests/SR-AUD-1/emails', { subject: 'x', body: 'y', recipients: ['a@b.c'] }],
      ['GET', '/v1/owner/supplier-requests/SR-AUD-1/emails', undefined],
    ];
    for (const [method, path, body] of attempts) {
      const response = await call(env, path, { method,
        headers: { 'content-type': 'application/json' },
        body: body === undefined ? undefined : JSON.stringify(body) });
      assert.equal(response.status, 401, method + ' ' + path + ' → ' + response.status);
    }
    assert.equal(bridge.requests.length, 0, 'an unauthenticated call never reaches the bridge');

    // A real session cookie without the CSRF header is a 403, exactly like the RFQ routes.
    const login = await call(env, '/v1/owner/login', { method: 'POST',
      headers: { 'content-type': 'application/json' }, body: JSON.stringify({ token: OWNER }) });
    assert.equal(login.status, 200);
    const cookie = login.headers.getSetCookie().map((entry) => entry.split(';')[0]).join('; ');
    const { csrf } = await login.json();
    const noToken = await call(env, '/v1/owner/supplier-requests', { method: 'POST',
      headers: { cookie, 'content-type': 'application/json' },
      body: JSON.stringify({ ...SR_BODY, revision: 0 }) });
    assert.equal(noToken.status, 403);
    assert.equal((await noToken.json()).error, 'csrf_required');
    const withToken = await call(env, '/v1/owner/supplier-requests', { method: 'POST',
      headers: { cookie, 'x-csrf': csrf, 'content-type': 'application/json' },
      body: JSON.stringify({ ...SR_BODY, revision: 0 }) });
    assert.equal(withToken.status, 201, 'the same call with the session token succeeds');
  } finally { bridge.server.close(); }
});

// ---------------------------------------------------------------------------------------------
// The acceptance gap, end to end: the real ai_bridge, the real Worker code, a real archive.
// ---------------------------------------------------------------------------------------------
function freePort() {
  return new Promise((resolve, reject) => {
    const probe = net.createServer();
    probe.once('error', reject);
    probe.listen(0, '127.0.0.1', () => {
      const port = probe.address().port;
      probe.close(() => resolve(port));
    });
  });
}

/** The real engineer bridge, on loopback, in a throw-away data directory. */
async function startRealBridge(serviceKey, approvalKey) {
  const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
  const port = await freePort();
  const dataDir = mkdtempSync(path.join(process.env.TMPDIR || '.', 'rc2f-bridge-'));
  const child = spawn(process.env.PYTHON || 'python',
    ['-m', 'ai_bridge', '--port', String(port), '--data-dir', dataDir,
      '--ui-origin', 'http://127.0.0.1:8788'],
    { cwd: root, env: { ...process.env, OWNER_SERVICE_KEY: serviceKey,
      OWNER_APPROVAL_KEY: approvalKey, PYTHONPATH: root }, stdio: 'ignore' });
  const origin = 'http://127.0.0.1:' + port;
  const started = Date.now();
  while (Date.now() - started < 120000) {
    if (child.exitCode !== null) throw new Error('the real bridge exited before it was ready');
    try { if ((await fetch(origin + '/api/ai/status')).ok) break; } catch { /* not up yet */ }
    await new Promise((resolve) => setTimeout(resolve, 200));
  }
  const link = readFileSync(path.join(dataDir, 'owner-access.html'), 'utf8');
  const code = /code=([^"&]+)/.exec(link)[1];
  const boot = await fetch(origin + '/api/ai/bootstrap?code=' + encodeURIComponent(code),
    { redirect: 'manual' });
  const cookie = boot.headers.getSetCookie().map((entry) => entry.split(';')[0]).join('; ');
  const headers = { cookie, origin: 'http://127.0.0.1:8788', 'x-rfq-review': '1',
    'content-type': 'application/json' };
  const post = (pathname, body) => fetch(origin + pathname,
    { method: 'POST', redirect: 'manual', headers, body: JSON.stringify(body) });
  await post('/api/ai/config', { enabled: true });
  const platform = await post('/api/ai/platforms', { id: 'made-eg', name: 'Made in Egypt',
    api_base: 'https://made-eg.example/connector', auth_method: 'oauth2',
    // `supplier_requests` is what a supplier request needs to be publishable at all
    // (`ai_bridge/connectors.py`); without it the bridge refuses at the capability check and
    // never reaches the owner-approval gate this test is about.
    capabilities: ['list', 'read', 'publish', 'unpublish', 'supplier_requests'],
    site_url: 'https://made-eg.example' });
  assert.equal(platform.status, 200, 'the real bridge registered one platform');
  return { origin, child, dataDir, post };
}

test('end to end: the owner approves a full backup in the console and the archive verifies', async () => {
  let real = null;
  try {
    real = await startRealBridge(SERVICE, APPROVAL);
  } catch (error) {
    // No Python here: the rest of the suite still proves every console route against the
    // stand-in. Say so instead of passing silently.
    console.log('# real bridge unavailable: ' + String(error.message || error));
    return;
  }
  try {
    const record = {
      id: 'E2E-1', title: { ar: 'توريد أسمنت', en: 'Cement supply' },
      company: { ar: 'شركة النيل', en: 'Nile Materials' },
      sector: { ar: 'إنشاءات', en: 'Construction' },
      description: { ar: '<p>وصف</p>', en: '<p>Archive me</p>' },
      location: { ar: 'مصر', en: 'Egypt' }, platform: 'supply', status: 'draft',
      expiry: '2027-12-31', collection: 'active',
      reporting: { platformId: 'made-eg', reference: 'E2E' }, offers: [], activity: [],
    };
    const made = await real.post('/api/ai/central/draft', { record, revision: 0 });
    assert.equal(made.status, 200, await made.text());

    const env = makeEnv(real.origin, { OWNER_APPROVAL_KEY: APPROVAL });
    const create = () => post(env, '/v1/owner/backups',
      { kind: 'full', range: { preset: 'today' } });

    // 1. The console's service identity asks for a full copy and is refused with the exact
    //    requirement, not with a sentence it would have to parse.
    const refused = await create();
    const refusedText = await refused.text();
    assert.equal(refused.status, 428, 'a full copy is refused before approval: ' + refusedText);
    const required = JSON.parse(refusedText).approval;
    assert.equal(required.tool, 'backup_create');
    assert.equal(required.target, 'database');
    assert.equal(required.scope, 'backup.create');
    assert.equal(required.single_use, true);
    assert.match(required.params_digest, /^[a-f0-9]{64}$/);
    assert.equal(required.params.kind, 'full');

    // 2. Nothing exists to approve yet: the queue is empty, because the refusal was never filed.
    const queue = await (await call(env, '/v1/owner/approvals', { headers: ownerHeaders })).json();
    assert.equal(queue.items.length, 0);

    // 3. The owner approves it in the console. The Worker signs the decision; the bridge files
    //    the single-use approval and records which session granted it.
    const filed = await post(env, '/v1/owner/approvals', {
      tool: 'backup_create', target: 'database', params: required.params,
      params_digest: required.params_digest });
    const filedText = await filed.text();
    assert.equal(filed.status, 201, filedText);
    const approval = JSON.parse(filedText);
    assert.equal(approval.approved, true);
    assert.equal(approval.params_digest, required.params_digest,
      'the approval binds the digest the console was told');
    assert.equal(approval.approved_by, 'owner-master:owner-master');
    assert.equal(approval.single_use, true);

    // 4. The retry is the same request and now completes.
    const queued = await create();
    const queuedText = await queued.text();
    assert.equal(queued.status, 202, queuedText);
    const job = JSON.parse(queuedText);
    assert.ok(job.id, 'the job has an id');
    assert.equal(job.kind, 'full');

    // A third attempt needs a third approval: the first one was spent.
    assert.equal((await create()).status, 428, 'one approval buys one job');

    // 5. The job finishes at the bridge.
    let final = job;
    const started = Date.now();
    while (Date.now() - started < 180000) {
      const polled = await call(env, '/v1/owner/backups/' + encodeURIComponent(job.id),
        { headers: ownerHeaders });
      const polledText = await polled.text();
      assert.equal(polled.status, 200, polledText);
      final = JSON.parse(polledText);
      if (['completed', 'failed', 'cancelled'].includes(final.state)) break;
      await new Promise((resolve) => setTimeout(resolve, 500));
    }
    assert.equal(final.state, 'completed', 'the approved job completed: ' + JSON.stringify(final.progress));
    assert.ok(final.size_bytes > 0, 'the archive has bytes');
    assert.match(final.sha256, /^[a-f0-9]{64}$/);

    // 6. A signed, single-use download link, and the bytes match the digest the job recorded.
    const link = await post(env, '/v1/owner/backups/' + encodeURIComponent(job.id) + '/download', {});
    const linkText = await link.text();
    assert.equal(link.status, 200, linkText);
    const issued = JSON.parse(linkText);
    assert.ok(issued.url.startsWith(real.origin + '/backup/download?t='),
      'served by the bridge itself: ' + issued.url);
    const fetched = await fetch(issued.url);
    assert.equal(fetched.status, 200, 'the link downloads the archive');
    const bytes = Buffer.from(await fetched.arrayBuffer());
    assert.equal(bytes.length, final.size_bytes, 'the archive is the size the job recorded');
    assert.equal(createHash('sha256').update(bytes).digest('hex'), final.sha256,
      'the downloaded archive matches the recorded SHA-256');
    assert.equal(fetched.headers.get('x-rfq-sha256'), final.sha256);
    // The link works once: the second redemption is refused, and says so.
    const replay = await fetch(issued.url);
    assert.ok([410, 409].includes(replay.status), 'the signed link is single use: ' + replay.status);
  } finally {
    if (real) {
      real.child.kill();
      try { rmSync(real.dataDir, { recursive: true, force: true }); } catch { /* windows handle */ }
    }
  }
});

test('end to end: supplier requests are administered against the real bridge', async () => {
  let real = null;
  try {
    real = await startRealBridge(SERVICE, APPROVAL);
  } catch (error) {
    console.log('# real bridge unavailable: ' + String(error.message || error));
    return;
  }
  // Every call the console makes to the bridge is traced, so the family probe is measured
  // rather than assumed: the exact URL it asks for, the header it carries, what came back.
  const trace = [];
  const inherited = globalThis.fetch;
  globalThis.fetch = async (input, init = {}) => {
    const href = typeof input === 'string' ? input : String(input && input.url);
    const entry = { method: String(init.method || 'GET').toUpperCase(), href,
      headers: { ...(init.headers || {}) } };
    trace.push(entry);
    const response = await inherited(input, init);
    entry.status = response.status;
    try { entry.body = (await response.clone().text()).slice(0, 120); } catch { entry.body = ''; }
    return response;
  };
  try {
    const env = makeEnv(real.origin, { OWNER_APPROVAL_KEY: APPROVAL });
    const svc = { 'x-owner-service-key': SERVICE, 'content-type': 'application/json' };

    // ---- 1. the mirrored family, measured on this bridge -------------------------------
    const mirroredList = await fetch(real.origin + '/api/ai/supplier-requests?limit=1', { headers: svc });
    const mirroredBody = await mirroredList.text();
    console.log('# measured GET /api/ai/supplier-requests → ' + mirroredList.status + ' '
      + mirroredList.headers.get('content-type') + ' ' + JSON.stringify(mirroredBody.slice(0, 60)));
    assert.equal(mirroredList.status, 200, 'this bridge publishes the mirrored supplier-request family');
    assert.match(mirroredList.headers.get('content-type') || '', /application\/json/);
    assert.equal(JSON.parse(mirroredBody).request_type, 'supplier_request',
      'the family names the one register it serves');
    // The service key is what unlocks it: the same call without it is refused.
    const anonymous = await fetch(real.origin + '/api/ai/supplier-requests?limit=1');
    console.log('# measured GET /api/ai/supplier-requests without the key → ' + anonymous.status);
    assert.equal(anonymous.status, 401, 'the family belongs to the service credential');

    // ---- 2. the rfq-only save route is not a place to file a supplier request -----------
    const typed = await fetch(real.origin + '/api/ai/central/draft', { method: 'POST', headers: svc,
      body: JSON.stringify({ revision: 0, record: {
        id: 'SR-TYPE1', title: { ar: 'ع', en: 't' }, company: { ar: 'ش', en: 'c' },
        sector: { ar: 'ق', en: 's' }, description: { ar: '<p>و</p>', en: '<p>d</p>' },
        location: { ar: 'م', en: 'Egypt' }, platform: 'supply', status: 'draft',
        expiry: '2027-12-31', collection: 'active',
        reporting: { platformId: 'made-eg', reference: 'SR-TYPE1' },
        offers: [], activity: [], request_type: 'supplier_request' } }) });
    const typedBody = await typed.text();
    console.log('# measured POST /api/ai/central/draft with request_type → ' + typed.status + ' ' + typedBody.slice(0, 80));
    assert.equal(typed.status, 422, 'the rfq-only family refuses a supplier request');

    // ---- 3. the console administers one, and its own probe is measured -------------------
    const created = await post(env, '/v1/owner/supplier-requests', { ...SR_BODY, revision: 0 });
    const saved = await created.json();
    console.log('# measured POST /v1/owner/supplier-requests → ' + created.status + ' ' + saved.id);
    assert.equal(created.status, 201, JSON.stringify(saved));
    assert.match(saved.id, /^SR-[A-Z0-9]+$/);

    const probes = trace.filter((entry) => entry.href.endsWith('/api/ai/supplier-requests?limit=1'));
    const probe = probes.find((entry) => entry.headers['x-owner-service-key'] === SERVICE
      && entry.headers.accept === 'application/json');
    for (const entry of probes) {
      console.log('# console probe: ' + entry.method + ' ' + entry.href
        + ' headers=' + Object.keys(entry.headers).join(',')
        + ' key=' + (entry.headers['x-owner-service-key'] ? 'service' : 'none')
        + ' → ' + entry.status + ' ' + JSON.stringify(entry.body));
    }
    assert.ok(probe, 'the console probed the mirrored route itself, over the wire');
    assert.equal(probe.status, 200, 'the probe the console made measured the route');
    assert.equal(probe.headers.accept, 'application/json');
    assert.equal(probe.headers['x-owner-service-key'], SERVICE,
      'the probe carries the service key, not an owner token');
    assert.equal(probe.headers.authorization, undefined, 'no owner bearer goes to the bridge');

    assert.equal(saved.request_type, 'supplier_request');
    assert.equal(saved.type_source, 'request_type', 'the mirrored family stores the type');

    const srList = await (await call(env, '/v1/owner/supplier-requests', { headers: ownerHeaders })).json();
    const rfqList = await (await call(env, '/v1/owner/rfq?limit=50', { headers: ownerHeaders })).json();
    console.log('# measured lists: supplier ' + srList.total + ' (' + srList.bridge_family + '), rfq '
      + rfqList.total + ' (' + rfqList.bridge_family + '), probe ' + srList.probe.status);
    assert.deepEqual(srList.items.map((row) => row.id), [saved.id]);
    assert.equal(srList.total, 1);
    assert.equal(srList.bridge_family, 'mirrored', 'the family this bridge serves');
    assert.equal(srList.bridge_route, 'GET /api/ai/supplier-requests');
    assert.equal(srList.probe.available, true);
    assert.equal(srList.probe.status, 200, 'the panel reports the measured probe');
    assert.equal(rfqList.total, 0, 'the RFQ list is empty: the only stored request is a supplier request');
    assert.ok(!rfqList.items.some((row) => row.id === saved.id));

    // ---- 4. edit, then the destructive pair with its approval ---------------------------
    const edited = await post(env, '/v1/owner/supplier-requests', { ...SR_BODY, id: saved.id,
      revision: saved.revision, title: { ar: 'عنوان معدل', en: 'Edited pump request' } });
    const editedBody = await edited.json();
    console.log('# measured POST (edit) → ' + edited.status + ' r' + editedBody.revision);
    assert.equal(edited.status, 200);
    assert.ok(editedBody.revision > saved.revision);

    const noPhrase = await call(env, '/v1/owner/supplier-requests/' + saved.id,
      { method: 'DELETE', headers: ownerHeaders, body: JSON.stringify({}) });
    assert.equal(noPhrase.status, 422, 'the typed phrase is required');

    const deleteRefused = await call(env, '/v1/owner/supplier-requests/' + saved.id,
      { method: 'DELETE', headers: ownerHeaders, body: JSON.stringify({ confirm: 'DELETE ' + saved.id }) });
    const deleteRequirement = (await deleteRefused.json()).approval;
    console.log('# measured DELETE → ' + deleteRefused.status + ' tool=' + deleteRequirement.tool);
    assert.equal(deleteRefused.status, 428);
    // The mirrored family names its own deletion: filing `delete_rfq` would buy nothing.
    assert.equal(deleteRequirement.tool, 'supplier_request_delete');
    const approval = await post(env, '/v1/owner/approvals', { tool: deleteRequirement.tool,
      target: saved.id, params: deleteRequirement.params,
      params_digest: deleteRequirement.params_digest });
    assert.equal(approval.status, 201, JSON.stringify(await approval.clone().json()));
    const deleted = await call(env, '/v1/owner/supplier-requests/' + saved.id,
      { method: 'DELETE', headers: ownerHeaders, body: JSON.stringify({ confirm: 'DELETE ' + saved.id }) });
    const gone = await deleted.json();
    console.log('# measured DELETE after approval → ' + deleted.status + ' ' + gone.collection);
    assert.equal(deleted.status, 200);
    assert.equal(gone.collection, 'archived');
    // One approval, one deletion: the second attempt is refused again.
    const again = await call(env, '/v1/owner/supplier-requests/' + saved.id,
      { method: 'DELETE', headers: ownerHeaders, body: JSON.stringify({ confirm: 'DELETE ' + saved.id }) });
    assert.equal(again.status, 428, 'a single-use approval buys one deletion');

    const restoreRefused = await post(env, '/v1/owner/supplier-requests/' + saved.id + '/restore',
      { confirm: 'RESTORE ' + saved.id });
    const restoreRequirement = (await restoreRefused.json()).approval;
    console.log('# measured RESTORE → ' + restoreRefused.status + ' tool=' + restoreRequirement.tool);
    assert.equal(restoreRefused.status, 428);
    assert.equal(restoreRequirement.tool, 'supplier_request_restore');
    await post(env, '/v1/owner/approvals', { tool: restoreRequirement.tool, target: saved.id,
      params: restoreRequirement.params, params_digest: restoreRequirement.params_digest });
    const restored = await post(env, '/v1/owner/supplier-requests/' + saved.id + '/restore',
      { confirm: 'RESTORE ' + saved.id });
    console.log('# measured restore after approval → ' + restored.status);
    assert.equal(restored.status, 200);
    assert.equal((await restored.json()).collection, 'active');

    // ---- 5. publishing and reviewing, measured ----------------------------------------
    const publish = await post(env, '/v1/owner/supplier-requests/' + saved.id + '/publish', {});
    const publishBody = await publish.json();
    console.log('# measured publish → ' + publish.status + ' ' + JSON.stringify(publishBody).slice(0, 120));
    assert.equal(publish.status, 428, 'publish owes an owner approval on this bridge');

    const review = await post(env, '/v1/owner/supplier-requests/' + saved.id + '/review', { decision: 'approve' });
    console.log('# measured review → ' + review.status + ' ' + (await review.clone().text()).slice(0, 100));
    assert.equal(review.status, 404, 'a record-level review is not a service route on this bridge');

    // ---- 6. the reverse direction: an RFQ created here never lands in the supplier list --
    const rfqCreated = await post(env, '/v1/owner/rfq', { ...SR_BODY,
      title: { ar: 'طلب عرض سعر', en: 'Gearbox RFQ' }, revision: 0 });
    const rfqSaved = await rfqCreated.json();
    console.log('# measured POST /v1/owner/rfq → ' + rfqCreated.status + ' ' + rfqSaved.id);
    assert.equal(rfqCreated.status, 201, JSON.stringify(rfqSaved));
    assert.match(rfqSaved.id, /^RFQ-/);
    const afterRfq = await (await call(env, '/v1/owner/supplier-requests', { headers: ownerHeaders })).json();
    const afterRfqList = await (await call(env, '/v1/owner/rfq?limit=50', { headers: ownerHeaders })).json();
    console.log('# measured after RFQ create: supplier ' + afterRfq.total + ', rfq ' + afterRfqList.total);
    assert.equal(afterRfq.total, 1, 'the supplier list did not grow');
    assert.deepEqual(afterRfqList.items.map((row) => row.id), [rfqSaved.id]);

    // ---- 7. the email pipeline: compose, hold, release, then send ----------------------
    const composed = await post(env, '/v1/owner/supplier-requests/' + saved.id + '/emails',
      { subject: 'Clarification', body: 'Please confirm the pump curve.',
        recipients: ['supplier@example.com'], hold: true });
    const mail = await composed.json();
    console.log('# measured compose+hold → ' + composed.status + ' ' + mail.id + ' ' + mail.state);
    assert.equal(composed.status, 201, JSON.stringify(mail));
    assert.ok(mail.id, 'the bridge created a message');
    assert.equal(mail.state, 'held');
    const mailList = await (await call(env, '/v1/owner/supplier-requests/' + saved.id + '/emails',
      { headers: ownerHeaders })).json();
    assert.ok(mailList.items.some((row) => row.id === mail.id));
    assert.ok(!mailList.items.some((row) => String(row.rfq_id || '') !== saved.id),
      'the list is this request’s mail only');
    const released = await post(env, '/v1/owner/supplier-requests/' + saved.id + '/emails/' + mail.id + '/release', {});
    console.log('# measured release → ' + released.status + ' ' + (await released.clone().json()).state);
    assert.equal(released.status, 200);
    const sent = await post(env, '/v1/owner/supplier-requests/' + saved.id + '/emails/' + mail.id + '/send', {});
    const sentBody = await sent.clone().text();
    console.log('# measured send → ' + sent.status + ' ' + sentBody.slice(0, 140));
    // Sending is its own decision and it is the bridge's: the message leaves the hold, reaches
    // `queued`, and then the send itself owes an owner approval the console is not allowed to
    // file (APPROVABLE_TOOLS names the deletions only). The panel shows that sentence; it never
    // claims the mail went out.
    assert.equal(sent.status, 428, 'send owes an owner approval');
    assert.match(JSON.parse(sentBody).error, /approval_required: send_email/);
  } finally {
    globalThis.fetch = inherited;
    if (real) {
      real.child.kill();
      try { rmSync(real.dataDir, { recursive: true, force: true }); } catch { /* windows handle */ }
    }
  }
});

test('the completed page carries every panel and no inline handler or secret', () => {
  const html = consoleHtml('n0nce456');
  for (const id of ['rfq-panel', 'rfq-search', 'rfq-form', 'rfq-rows', 'rfq-delete', 'approvals',
    'approvals-note', 'killswitch-arm', 'killswitch-state', 'killswitch-phrase', 'aiaccess',
    'aiaccess-clients', 'create-platforms', 'rfq-desc-en', 'rfq-desc-ar', 'rfq-target',
    'rfq-filter-target']) {
    assert.ok(html.includes('id="' + id + '"'), 'missing #' + id);
  }
  assert.ok(html.includes('ARM KILL SWITCH'));
  assert.ok(html.includes('ChatGPT and Hermes access'));
  assert.ok(html.includes('Pending sensitive operations'));
  assert.ok(html.includes('RFQ administration'));
  assert.ok(!/\son(click|submit|change|input)\s*=/.test(html), 'no inline event handler');
  assert.ok(!/localStorage|sessionStorage/.test(html), 'no browser token storage');
  assert.ok(!html.includes(OWNER));
  assert.ok(!html.includes(SERVICE));
  assert.ok(html.includes('contenteditable="true"'), 'the rich-text fields exist');
});
