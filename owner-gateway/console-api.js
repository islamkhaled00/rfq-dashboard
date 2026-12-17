/**
 * RC.2-D owner console modules — server side.
 *
 * Two panels live in the console page and nowhere else: the Backup & recovery center and the
 * Server management center. Both are control-plane surfaces, so this module keeps a hard rule:
 *
 *   the Worker never reads, stores or returns operational RFQ data.
 *
 * Backups are listed, created, cancelled, verified, downloaded and restored *at the engineer
 * bridge*. The Worker only proxies the call over HTTPS with the owner service credential and
 * normalises the answer. What D1 does hold is configuration state: registered replacement
 * origins, the configuration-change history, and a revocation list of credential fingerprints
 * (hashes only, never the secret).
 *
 * The origin checks are deliberately server-side. Client-side validation in the console is UX:
 * every route below re-validates, and an origin that is not HTTPS, carries credentials, or is a
 * loopback/private/reserved destination is refused here regardless of what the page sent.
 */

const JSON_HEADERS = { 'content-type': 'application/json', 'cache-control': 'no-store' };
const reply = (body, status = 200) => new Response(JSON.stringify(body), { status, headers: JSON_HEADERS });

const BACKUP_ID = /^[A-Za-z0-9_-]{6,64}$/;
const SERVER_ID = /^srv_[A-Za-z0-9_-]{6,64}$/;
const DATE = /^\d{4}-\d{2}-\d{2}$/;
const RANGE_PRESETS = ['today', '7d', '30d', 'current_month', 'previous_month', 'current_year', 'custom'];
const BACKUP_ACTIONS = ['cancel', 'verify', 'download', 'restore-preview', 'restore'];
export const CONSOLE_TIMEZONE = 'Africa/Cairo';
/** `/api/ai/status` from RC.1 onwards. Older bridges cannot be activated as a replacement. */
export const MIN_CENTRAL_API_VERSION = 19;

// ---------------------------------------------------------------------------------------------
// Origin validation — pure, so the rules can be tested without a network.
// ---------------------------------------------------------------------------------------------

const V4_PRIVATE = [
  ['0.0.0.0', 8], ['10.0.0.0', 8], ['100.64.0.0', 10], ['127.0.0.0', 8], ['169.254.0.0', 16],
  ['172.16.0.0', 12], ['192.0.0.0', 24], ['192.168.0.0', 16], ['198.18.0.0', 15],
  ['224.0.0.0', 4], ['240.0.0.0', 4],
];

function ipv4Number(host) {
  const parts = host.split('.');
  if (parts.length !== 4) return null;
  let value = 0;
  for (const part of parts) {
    if (!/^\d{1,3}$/.test(part)) return null;
    const octet = Number(part);
    if (octet > 255) return null;
    value = (value * 256) + octet;
  }
  return value;
}

/** True for loopback, RFC1918, link-local, CGNAT, multicast and the metadata range. */
export function isPrivateHost(host) {
  const name = String(host || '').toLowerCase().replace(/^\[|\]$/g, '');
  const v4 = ipv4Number(name);
  if (v4 !== null) {
    for (const [base, bits] of V4_PRIVATE) {
      const size = 2 ** (32 - bits);
      const start = ipv4Number(base);
      if (v4 >= start && v4 < start + size) return true;
    }
    return false;
  }
  if (!name.includes(':')) return false;
  // IPv6: loopback, unspecified, unique-local (fc00::/7), link-local (fe80::/10),
  // IPv4-mapped (::ffff:) and NAT64 (64:ff9b::/96) are all refused.
  if (name === '::1' || name === '::') return true;
  if (/^f[cd][0-9a-f]{0,2}:/.test(name)) return true;
  if (/^fe[89ab][0-9a-f]?:/.test(name)) return true;
  if (name.startsWith('::ffff:') || name.startsWith('64:ff9b::')) return true;
  return false;
}

const RESERVED_HOST = /^(localhost|.*\.localhost|.*\.local|.*\.internal|.*\.invalid|metadata\.google\.internal)$/i;

/**
 * One origin, exactly: scheme, host, optional port. No path, query, fragment or credentials.
 * Loopback is accepted only for the local harness, and only when the caller passes allowLoopback
 * (wired to an explicit Worker variable, never on by default).
 */
export function validateOrigin(raw, { allowLoopback = false } = {}) {
  if (typeof raw !== 'string' || !raw.trim() || raw.length > 300) {
    return { ok: false, error: 'origin_invalid', detail: 'origin must be a non-empty string under 300 characters' };
  }
  let url;
  try {
    url = new URL(raw.trim());
  } catch {
    return { ok: false, error: 'origin_invalid', detail: 'not an absolute URL' };
  }
  if (url.username || url.password) {
    return { ok: false, error: 'origin_has_credentials', detail: 'an origin must not embed credentials' };
  }
  if (url.search || url.hash) {
    return { ok: false, error: 'origin_has_query', detail: 'an origin must not carry a query or fragment' };
  }
  if (url.pathname !== '/' && url.pathname !== '') {
    return { ok: false, error: 'origin_has_path', detail: 'use an origin, not a path' };
  }
  const host = url.hostname.toLowerCase().replace(/^\[|\]$/g, '');
  if (!host) return { ok: false, error: 'origin_invalid_host', detail: 'missing host' };
  const loopback = host === '127.0.0.1' || host === '::1';
  if (url.protocol !== 'https:') {
    if (!(allowLoopback && loopback && url.protocol === 'http:' && url.port)) {
      return { ok: false, error: 'origin_not_https', detail: 'only an https origin can be registered' };
    }
  }
  const port = url.port ? Number(url.port) : 443;
  if (![443, 8443].includes(port) && !(allowLoopback && loopback && url.protocol === 'http:')) {
    return { ok: false, error: 'origin_port_not_allowed', detail: 'only 443 or 8443 are allowed' };
  }
  if (loopback && !allowLoopback) {
    return { ok: false, error: 'origin_private_address', detail: 'loopback is not a production backend' };
  }
  if (RESERVED_HOST.test(host)) {
    return { ok: false, error: 'origin_private_host', detail: 'reserved or private host name' };
  }
  if (isPrivateHost(host) && !(allowLoopback && loopback)) {
    return { ok: false, error: 'origin_private_address', detail: 'private or reserved address range' };
  }
  const isIp = ipv4Number(host) !== null || host.includes(':');
  if (!isIp) {
    if (!/^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$/.test(host)) {
      return { ok: false, error: 'origin_invalid_host', detail: 'invalid host name' };
    }
    if (host.endsWith('.') || host.includes('..')) {
      return { ok: false, error: 'origin_invalid_host', detail: 'invalid host name' };
    }
  }
  return { ok: true, origin: url.origin, host, port, loopback };
}

/** DNS-over-HTTPS check. A name that resolves into a private range is refused before probe. */
export async function resolvesToPrivate(host, { fetchImpl = fetch, resolver = 'https://cloudflare-dns.com/dns-query', timeoutMs = 4000 } = {}) {
  if (ipv4Number(host) !== null || host.includes(':')) return { verified: true, private: isPrivateHost(host) };
  const answers = [];
  for (const type of ['A', 'AAAA']) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const response = await fetchImpl(`${resolver}?name=${encodeURIComponent(host)}&type=${type}`, {
        headers: { accept: 'application/dns-json' }, redirect: 'manual', signal: controller.signal,
      });
      if (!response.ok) continue;
      const data = await response.json();
      for (const answer of data.Answer || []) if (answer && answer.data) answers.push(String(answer.data));
    } catch {
      // An unreachable resolver is not proof either way; the readiness probe still has to pass
      // (and workerd's own egress cannot reach a private address).
    } finally {
      clearTimeout(timer);
    }
  }
  if (!answers.length) return { verified: false, private: false };
  return { verified: true, private: answers.some((address) => isPrivateHost(address)), answers };
}

// ---------------------------------------------------------------------------------------------
// Africa/Cairo date handling. Display in Cairo, transport in explicit UTC instants.
// ---------------------------------------------------------------------------------------------

export function zoneOffsetMs(date, timeZone = CONSOLE_TIMEZONE) {
  const parts = new Intl.DateTimeFormat('en-US', {
    timeZone, hourCycle: 'h23', year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit',
  }).formatToParts(date).reduce((acc, part) => { acc[part.type] = part.value; return acc; }, {});
  const asUtc = Date.UTC(Number(parts.year), Number(parts.month) - 1, Number(parts.day),
    Number(parts.hour) % 24, Number(parts.minute), Number(parts.second));
  return asUtc - date.getTime();
}

/** Local midnight of y-m-d in timeZone, returned as a UTC instant (two-pass DST resolution). */
export function zonedMidnightUtc(y, m, d, timeZone = CONSOLE_TIMEZONE) {
  const guess = Date.UTC(y, m - 1, d, 0, 0, 0);
  const first = guess - zoneOffsetMs(new Date(guess), timeZone);
  return guess - zoneOffsetMs(new Date(first), timeZone);
}

export function zonedDateString(date = new Date(), timeZone = CONSOLE_TIMEZONE) {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone, year: 'numeric', month: '2-digit', day: '2-digit',
  }).formatToParts(date).reduce((acc, part) => { acc[part.type] = part.value; return acc; }, {});
  return `${parts.year}-${parts.month}-${parts.day}`;
}

function dateParts(text) {
  if (!DATE.test(String(text || ''))) return null;
  const [y, m, d] = text.split('-').map(Number);
  const check = new Date(Date.UTC(y, m - 1, d));
  if (check.getUTCFullYear() !== y || check.getUTCMonth() !== m - 1 || check.getUTCDate() !== d) return null;
  return { y, m, d };
}

function shiftDays(text, days) {
  const parts = dateParts(text);
  const moved = new Date(Date.UTC(parts.y, parts.m - 1, parts.d + days));
  return `${moved.getUTCFullYear()}-${String(moved.getUTCMonth() + 1).padStart(2, '0')}-${String(moved.getUTCDate()).padStart(2, '0')}`;
}

/**
 * Resolve a preset into concrete local dates plus the UTC half-open interval [from, to+1d).
 * The bridge receives both so the range cannot drift between the browser and the backend.
 */
export function rangeBounds(preset, from, to, now = new Date()) {
  if (!RANGE_PRESETS.includes(preset)) return { ok: false, error: 'unknown_range_preset' };
  const today = zonedDateString(now);
  let start = today;
  let end = today;
  if (preset === '7d') start = shiftDays(today, -6);
  else if (preset === '30d') start = shiftDays(today, -29);
  if (preset === 'current_month') {
    const parts = dateParts(today);
    start = `${parts.y}-${String(parts.m).padStart(2, '0')}-01`;
    end = shiftDays(`${parts.y}-${String(parts.m + 1).padStart(2, '0')}-01`, -1);
  } else if (preset === 'previous_month') {
    const parts = dateParts(today);
    const firstThis = `${parts.y}-${String(parts.m).padStart(2, '0')}-01`;
    end = shiftDays(firstThis, -1);
    start = end.slice(0, 8) + '01';
  } else if (preset === 'current_year') {
    start = today.slice(0, 4) + '-01-01';
    end = today.slice(0, 4) + '-12-31';
  } else if (preset === 'custom') {
    if (!dateParts(from) || !dateParts(to)) return { ok: false, error: 'range_dates_required' };
    if (from > to) return { ok: false, error: 'range_start_after_end' };
    const a = dateParts(from);
    const b = dateParts(to);
    const span = Date.UTC(b.y, b.m - 1, b.d) - Date.UTC(a.y, a.m - 1, a.d);
    if (span > 366 * 86400000) return { ok: false, error: 'range_too_wide', detail: 'at most 366 days' };
    start = from;
    end = to;
  }
  const startParts = dateParts(start);
  const endParts = dateParts(end);
  const endExclusive = shiftDays(end, 1);
  const endExclusiveParts = dateParts(endExclusive);
  return {
    ok: true,
    preset, timezone: CONSOLE_TIMEZONE, start_date: start, end_date: end,
    utc_from: new Date(zonedMidnightUtc(startParts.y, startParts.m, startParts.d)).toISOString(),
    utc_to: new Date(zonedMidnightUtc(endExclusiveParts.y, endExclusiveParts.m, endExclusiveParts.d)).toISOString(),
    local_label: `${start} → ${end} (Africa/Cairo)`,
  };
}

export function versionCompatibility(candidate, current) {
  const a = Number(candidate);
  const b = Number(current);
  if (candidate === null || candidate === undefined || !Number.isInteger(a) || a < MIN_CENTRAL_API_VERSION) return 'unsupported';
  if (current === null || current === undefined || !Number.isInteger(b) || b <= 0) return 'unknown';
  if (a === b) return 'match';
  return a > b ? 'newer' : 'older';
}

/** Only a link that stays on the active bridge origin can ever be shown as a download. */
export function safeDownloadUrl(raw, origin) {
  if (typeof raw !== 'string' || !raw || raw.length > 2048) return null;
  let url;
  try { url = new URL(raw); } catch { return null; }
  if (url.username || url.password) return null;
  if (!String(origin || '') || url.origin !== origin) return null;
  // Two shapes only, both on the active bridge origin: an /api/... path, or the bridge's own
  // signed download route. The bytes are served by the engineer server, so accepting only its
  // signed path keeps the link where the archive actually is instead of forcing the bridge to
  // expose a second, streaming API.
  const signed = url.pathname === '/backup/download' && url.searchParams.has('t');
  if (!url.pathname.startsWith('/api/ai/') && !signed) return null;
  if (url.protocol !== 'https:' && !(url.protocol === 'http:' && url.hostname === '127.0.0.1')) return null;
  return url.toString();
}

// ---------------------------------------------------------------------------------------------
// D1: configuration state only (no operational data).
// ---------------------------------------------------------------------------------------------

const READY = new WeakSet();

export async function ensureModuleTables(env) {
  if (!env || !env.DB) return;
  if (READY.has(env.DB)) return;
  await env.DB.prepare(
    'CREATE TABLE IF NOT EXISTS bridge_servers (' +
    'id TEXT PRIMARY KEY, origin TEXT NOT NULL UNIQUE, label TEXT, state TEXT NOT NULL, ' +
    'version INTEGER, platform_count INTEGER, last_probe_at TEXT, last_probe_ok INTEGER, ' +
    'last_probe_detail TEXT, dns TEXT, registered_at TEXT NOT NULL, activated_at TEXT)').run();
  await env.DB.prepare(
    'CREATE TABLE IF NOT EXISTS bridge_config_history (' +
    'id TEXT PRIMARY KEY, at TEXT NOT NULL, action TEXT NOT NULL, from_origin TEXT, ' +
    'to_origin TEXT, actor TEXT, ok INTEGER NOT NULL, detail TEXT)').run();
  await env.DB.prepare(
    'CREATE TABLE IF NOT EXISTS bridge_credentials (' +
    'id TEXT PRIMARY KEY, origin TEXT NOT NULL, fingerprint TEXT NOT NULL, label TEXT, ' +
    'created_at TEXT NOT NULL, revoked_at TEXT, reason TEXT)').run();
  READY.add(env.DB);
}

async function auditEvent(env, action, ok, detail = '') {
  try {
    await env.DB.prepare('INSERT INTO audit (at,client,action,scope,ok,detail) VALUES (?,?,?,?,?,?)')
      .bind(new Date().toISOString(), 'owner', action, 'console', ok ? 1 : 0, String(detail).slice(0, 300)).run();
  } catch { /* the audit table is created by schema.sql; a missing row must not hide the action */ }
}

async function history(env, action, fromOrigin, toOrigin, ok, detail = '') {
  await ensureModuleTables(env);
  await env.DB.prepare('INSERT INTO bridge_config_history (id,at,action,from_origin,to_origin,actor,ok,detail) VALUES (?,?,?,?,?,?,?,?)')
    .bind('cfg_' + randomId(), new Date().toISOString(), action, fromOrigin || '', toOrigin || '', 'owner', ok ? 1 : 0, detail)
    .run();
}

export async function resolveBridgeOrigin(env) {
  try {
    const row = await env.DB.prepare("SELECT value FROM settings WHERE key='bridge_origin'").bind().first();
    if (row && row.value) return String(row.value).replace(/\/+$/, '');
  } catch { /* pre-migration database: fall back to the deployed variable */ }
  return String(env.BRIDGE_ORIGIN || '').replace(/\/+$/, '');
}

function allowLoopback(env) {
  return String(env.ALLOW_DEVELOPMENT_ORIGINS || '') === '1';
}

function randomId(bytes = 9) {
  const buffer = crypto.getRandomValues(new Uint8Array(bytes));
  return btoa(String.fromCharCode(...buffer)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

/** A new RFQ id in the bridge's own alphabet (`[A-Za-z0-9-]`, central.validate_record). */
function rfqId() {
  const bytes = crypto.getRandomValues(new Uint8Array(8));
  return 'RFQ-' + [...bytes].map((byte) => (byte % 36).toString(36)).join('').toUpperCase();
}

async function fingerprint(secret) {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(String(secret)));
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, '0')).join('');
}

// ---------------------------------------------------------------------------------------------
// Bridge transport. Two credentials, two surfaces: the service key never travels on the
// owner-approval route (the bridge refuses it there) and an owner assertion never travels
// anywhere else.
// ---------------------------------------------------------------------------------------------

class ModuleError extends Error {
  constructor(status, error, detail = '', payload = null) {
    super(error); this.status = status; this.error = error; this.detail = detail;
    // The bridge's own body survives the trip, so a 428 can carry the structured approval the
    // page needs instead of a sentence it would have to parse.
    this.payload = payload;
  }
}

function serviceCredential(env) {
  const key = String(env.OWNER_SERVICE_KEY || '');
  if (!key || key.length < 24) throw new ModuleError(503, 'owner_service_credential_missing');
  if (key === env.OWNER_TOKEN || key === env.VERIFY_SECRET) {
    throw new ModuleError(503, 'owner_service_credential_must_be_distinct');
  }
  return key;
}

// ---------------------------------------------------------------------------------------------
// Owner-session approvals: the one thing the console must not be able to do for itself.
//
// A full database copy (and a deletion, and a restore) needs an approval bound to the exact
// operation. The service credential can *request* such an operation but can never grant it, so
// the decision is taken here, in a request the Worker has already authenticated as the owner,
// and signed with a secret that is neither the service key nor the Owner Master token. The
// bridge verifies the signature, the freshness, the single use and the digest before it files
// anything, and refuses a request that carries the service key outright.
// ---------------------------------------------------------------------------------------------

/** The approval signing secret. Distinct from every other credential in this Worker. */
function approvalCredential(env) {
  const key = String(env.OWNER_APPROVAL_KEY || '');
  if (key.length < 24) {
    throw new ModuleError(503, 'owner_approval_key_missing',
      'set OWNER_APPROVAL_KEY (>= 24 characters) on both the Worker and the bridge');
  }
  if (key === env.OWNER_SERVICE_KEY || key === env.OWNER_TOKEN || key === env.VERIFY_SECRET) {
    throw new ModuleError(503, 'owner_approval_key_must_be_distinct');
  }
  return key;
}

function base64url(bytes) {
  let binary = '';
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

async function signText(key, text) {
  const imported = await crypto.subtle.importKey('raw', new TextEncoder().encode(key),
    { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const signature = await crypto.subtle.sign('HMAC', imported, new TextEncoder().encode(text));
  return base64url(new Uint8Array(signature));
}

/**
 * Who is approving, in a form the bridge can record.
 *
 * `adminAuth` admits exactly two owner authorities: the Owner Master bearer, or a session cookie
 * it verified against D1. A request with no bearer therefore arrived with a session, and the
 * id is a keyed digest of that session's own token - enough to name the session in the approval
 * and audit rows, useless as a credential.
 */
async function approvalActor(env, request) {
  if (request.headers.get('authorization')) return { via: 'owner-master', actor: 'owner-master' };
  const cookie = String(request.headers.get('cookie') || '');
  const match = /(?:^|;\s*)rfq_owner_admin=([^;]+)/.exec(cookie);
  if (!match) {
    // adminAuth cannot have succeeded without one of the two; refuse rather than invent an id.
    throw new ModuleError(503, 'owner_session_unattributed',
      'the request carries no owner session this Worker can name');
  }
  const digest = await signText(String(env.SIGNING_KEY || ''), 'approval-actor:' + match[1]);
  return { via: 'owner-session', actor: 'session-' + digest.slice(0, 16) };
}

/** One signed decision: the whole request travels inside the signature. */
async function mintApproval(env, claims) {
  const key = approvalCredential(env);
  const nonce = [...crypto.getRandomValues(new Uint8Array(8))]
    .map((byte) => byte.toString(16).padStart(2, '0')).join('');
  const body = { issued_at: Math.floor(Date.now() / 1000), nonce, ...claims };
  const encoded = base64url(new TextEncoder().encode(JSON.stringify(body)));
  return encoded + '.' + await signText(key, encoded);
}

/**
 * A refusal that is not JSON still has to reach the page as itself.
 *
 * A Starlette route that was never registered answers `404 Not Found` in `text/plain`
 * (`ai_bridge/server.py` builds the app from an explicit route list). Turning that into
 * `bridge_invalid_response` would replace a measured fact — "this bridge has no such route" —
 * with a sentence about parsing, so the body is parsed when it can be and quoted when it cannot.
 */
function refusalOf(response, text) {
  const raw = String(text || '').trim();
  let data = null;
  if (raw) {
    try { data = JSON.parse(raw); } catch { data = null; }
  }
  const message = (data && (data.error || data.detail))
    || (raw ? raw.slice(0, 160) : 'bridge_refused')
    || ('HTTP ' + response.status);
  // 401/403 from the bridge is about *this Worker's* credential, not the owner's: it stays a
  // 502 upstream failure, exactly as it did before this change. The bridge's own number is kept
  // alongside it so a probe can report what actually came back.
  const status = response.status === 401 || response.status === 403 ? 502 : response.status;
  const error = new ModuleError(status, String(message).slice(0, 160),
    String((data && (data.detail || '')) || '').slice(0, 160), data);
  error.bridgeStatus = response.status;
  return error;
}

/**
 * One server-to-server call to the bridge.
 *
 * redirect:'manual' is not decoration: a 30x from the bridge would otherwise let it forward the
 * owner service credential to whatever host it named.
 */
export async function bridgeCall(env, path, { method = 'GET', body, timeoutMs = 8000, origin, credential } = {}) {
  const base = origin || await resolveBridgeOrigin(env);
  if (!base) throw new ModuleError(503, 'bridge_not_configured');
  if (!path.startsWith('/api/ai/')) throw new ModuleError(500, 'bridge_path_not_allowed');
  // Two credentials, two routes. The approval assertion is signed by the owner session and is
  // only ever sent to the owner-approval path; the service credential is refused there.
  const assertion = credential === 'owner-approval';
  if (assertion && !path.startsWith('/api/ai/owner/approvals')) {
    throw new ModuleError(500, 'approval_path_not_allowed');
  }
  const key = assertion ? '' : serviceCredential(env);
  if (assertion) approvalCredential(env);   // fails closed when the secret is absent or reused
  await assertCredentialUsable(env, base);
  const headers = { accept: 'application/json' };
  if (assertion) headers['x-owner-approval'] = String(body && body.assertion ? body.assertion : '');
  else headers['x-owner-service-key'] = key;
  if (body !== undefined) headers['content-type'] = 'application/json';
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), Math.max(1000, Math.min(Number(timeoutMs) || 8000, 15000)));
  let response;
  try {
    response = await fetch(base + path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      redirect: 'manual',
      signal: controller.signal,
    });
  } catch (error) {
    throw new ModuleError(504, 'bridge_unreachable', String(error && error.message || error).slice(0, 120));
  } finally {
    clearTimeout(timer);
  }
  const text = await response.text();
  if (text.length > 262144) throw new ModuleError(502, 'bridge_response_too_large');
  if (!response.ok) throw refusalOf(response, text);
  try { return text ? JSON.parse(text) : {}; } catch { throw new ModuleError(502, 'bridge_invalid_response'); }
}

async function assertCredentialUsable(env, origin) {
  try {
    const row = await env.DB.prepare('SELECT revoked_at FROM bridge_credentials WHERE origin=? ORDER BY created_at DESC LIMIT 1')
      .bind(origin).first();
    if (row && row.revoked_at) throw new ModuleError(409, 'bridge_credential_revoked');
  } catch (error) {
    if (error instanceof ModuleError) throw error;
  }
}

async function probe(origin, { timeoutMs = 6000 } = {}) {
  const started = Date.now();
  const allow = origin.startsWith('http://127.0.0.1');
  if (!allow && !origin.startsWith('https://')) {
    return { reachable: false, tls: false, error: 'origin_not_https' };
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(origin + '/api/ai/status', {
      headers: { accept: 'application/json' }, redirect: 'manual', signal: controller.signal,
    });
    let data = {};
    try { data = await response.json(); } catch { data = {}; }
    return {
      reachable: response.ok,
      tls: origin.startsWith('https://'),
      status: response.status,
      service: data.service || null,
      version: Number.isInteger(Number(data.central_api_version)) ? Number(data.central_api_version) : null,
      platform_count: null,
      latency_ms: Date.now() - started,
    };
  } catch (error) {
    return { reachable: false, tls: origin.startsWith('https://'), status: 0,
      latency_ms: Date.now() - started, error: String(error && error.message || error).slice(0, 120) };
  } finally {
    clearTimeout(timer);
  }
}

// ---------------------------------------------------------------------------------------------
// Request helpers
// ---------------------------------------------------------------------------------------------

async function requestBody(request) {
  try { return await request.json(); } catch { return {}; }
}

function requireConfirm(value, phrase) {
  if (String(value || '') !== phrase) throw new ModuleError(422, 'confirmation_required', `type "${phrase}" to continue`);
}

function platformListFrom(payload) {
  const items = Array.isArray(payload) ? payload : (payload && Array.isArray(payload.items) ? payload.items : []);
  return items.filter((row) => row && typeof row.id === 'string').map((row) => ({
    id: row.id, name: typeof row.name === 'string' ? row.name : row.id,
    enabled: row.enabled !== false, status: typeof row.status === 'string' ? row.status : 'unknown',
    capabilities: Array.isArray(row.capabilities) ? row.capabilities.filter((c) => typeof c === 'string') : [],
  }));
}

/** Platform ids are taken from the bridge registry, never from a hardcoded list. */
async function knownPlatforms(env) {
  const data = await bridgeCall(env, '/api/ai/platforms');
  return platformListFrom(data);
}

// ---------------------------------------------------------------------------------------------
// Routes
// ---------------------------------------------------------------------------------------------

export async function handleConsoleModules(env, request, url) {
  const path = url.pathname;
  const method = request.method;
  try {
    if (path === '/v1/owner/platforms' && method === 'GET') {
      const items = await knownPlatforms(env);
      return reply({ items, source: 'bridge', origin: await resolveBridgeOrigin(env), count: items.length });
    }

    // ---- request administration: RFQs and supplier requests, one implementation ----------
    // Both panels are this same code with a different `type`. A supplier request is an RFQ
    // record whose own `request_type` (or, on a bridge that stores no such field, its `SR-…`
    // reference) says what it is, so the type travels with the row and not with the URL it was
    // listed from: a supplier request can never be shown in the RFQ list, or the reverse.
    const requestMatch = path.match(/^\/v1\/owner\/(rfq|supplier-requests)(\/.*)?$/);
    if (requestMatch) {
      return await handleRequestRoutes(env, request, url,
        requestMatch[1] === 'rfq' ? 'rfq' : 'supplier_request', requestMatch[2] || '');
    }

    if (path === '/v1/owner/backups' && method === 'GET') {
      const data = await bridgeCall(env, '/api/ai/backups');
      return reply({ items: (data.items || []).map(safeBackup), origin: await resolveBridgeOrigin(env) });
    }

    if (path === '/v1/owner/backups' && method === 'POST') {
      await ensureModuleTables(env);
      const body = await requestBody(request);
      const kind = String(body.kind || 'full');
      if (!['full', 'selective'].includes(kind)) return reply({ error: 'unknown_backup_kind' }, 422);
      const range = body.range || {};
      const bounds = rangeBounds(String(range.preset || 'today'), range.from, range.to);
      if (!bounds.ok) return reply({ error: bounds.error, detail: bounds.detail || '' }, 422);
      let platforms = [];
      if (kind === 'selective') {
        const requested = Array.isArray(body.platforms) ? body.platforms.filter((p) => typeof p === 'string') : [];
        const known = new Set((await knownPlatforms(env)).map((row) => row.id));
        platforms = [...new Set(requested.map((p) => p.trim()).filter(Boolean))];
        if (!platforms.length) return reply({ error: 'platforms_required' }, 422);
        const unknown = platforms.filter((p) => !known.has(p));
        if (unknown.length) return reply({ error: 'unknown_platform', platforms: unknown }, 422);
      }
      const created = await bridgeCall(env, '/api/ai/backups', {
        method: 'POST',
        body: { kind, platforms, range: {
          preset: bounds.preset, start_date: bounds.start_date, end_date: bounds.end_date,
          timezone: bounds.timezone, utc_from: bounds.utc_from, utc_to: bounds.utc_to,
        } },
      });
      await auditEvent(env, 'backup.create', true, `${kind} ${bounds.start_date}..${bounds.end_date} platforms=${platforms.length}`);
      const queued = created.state === 'queued' || created.status === 'queued';
      return reply({ ...created, range: bounds }, queued ? 202 : 200);
    }

    const backupMatch = path.match(/^\/v1\/owner\/backups\/([^/]+)(?:\/([a-z-]+))?$/);
    if (backupMatch) {
      const id = backupMatch[1];
      const action = backupMatch[2] || '';
      if (!BACKUP_ID.test(id)) return reply({ error: 'invalid_backup_id' }, 422);
      if (!action && method === 'GET') {
        return reply(safeBackup(await bridgeCall(env, '/api/ai/backups/' + id)));
      }
      if (action && method === 'POST') {
        if (!BACKUP_ACTIONS.includes(action)) return reply({ error: 'unknown_backup_action' }, 404);
        const body = await requestBody(request);
        if (action === 'cancel') requireConfirm(body.confirm, 'CANCEL ' + id);
        if (action === 'restore') requireConfirm(body.confirm, 'RESTORE ' + id);
        const target = action === 'restore-preview' ? 'restore/preview' : action;
        const payload = action === 'restore-preview' || action === 'restore'
          ? { platforms: Array.isArray(body.platforms) ? body.platforms.filter((p) => typeof p === 'string') : [] }
          : {};
        const data = await bridgeCall(env, `/api/ai/backups/${id}/${target}`, { method: 'POST', body: payload });
        if (action === 'download') {
          const origin = await resolveBridgeOrigin(env);
          const safe = safeDownloadUrl(data.url, origin);
          if (!safe) return reply({ error: 'download_link_refused', detail: 'the bridge returned a link outside its own origin' }, 502);
          const expires = Number(data.expires_at);
          if (!Number.isFinite(expires) || expires < Date.now()) return reply({ error: 'download_link_expired' }, 502);
          await auditEvent(env, 'backup.download', true, id);
          return reply({ id, url: safe, expires_at: expires, remaining_seconds: Math.max(0, Math.round((expires - Date.now()) / 1000)) });
        }
        await auditEvent(env, 'backup.' + action, true, id);
        const queued = data.state === 'queued' || data.status === 'queued';
        return reply({ ...data, id: data.id || id }, queued ? 202 : 200);
      }
    }

    // ---- sectors: a real resource at the bridge ------------------------------------------
    // `GET /api/ai/sectors` is a stored table seeded from the requests that already carry a
    // label; POST/PATCH/DELETE are real writes at the bridge under `sectors.write`. Nothing is
    // kept here: a sector the bridge does not have does not exist for this console either.
    if (path === '/v1/owner/sectors' && method === 'GET') {
      const data = await bridgeCall(env, '/api/ai/sectors');
      const rows = (data && Array.isArray(data.items) ? data.items : []).map(safeSector);
      return reply({ items: rows, total: rows.length, bridge_route: 'GET /api/ai/sectors' });
    }
    if (path === '/v1/owner/sectors' && method === 'POST') {
      const body = await requestBody(request);
      const ar = plain(body.ar, 200).trim();
      const en = plain(body.en, 200).trim();
      if (!ar || !en) return reply({ error: 'field_required', detail: 'both labels are required' }, 422);
      const created = await bridgeCall(env, '/api/ai/sectors', { method: 'POST', body: { ar, en } });
      await auditEvent(env, 'sector.create', true, `${created.id} ${en}`);
      return reply(safeSector(created), 201);
    }
    const sectorMatch = path.match(/^\/v1\/owner\/sectors\/([^/]+)$/);
    if (sectorMatch) {
      const id = sectorMatch[1];
      if (!SECTOR_ID.test(id)) return reply({ error: 'invalid_sector_id' }, 422);
      if (method === 'PATCH') {
        const body = await requestBody(request);
        const patch = {};
        for (const field of ['ar', 'en']) {
          if (body[field] !== undefined) {
            const value = plain(body[field], 200).trim();
            if (!value) return reply({ error: 'field_required', detail: field }, 422);
            patch[field] = value;
          }
        }
        if (!Object.keys(patch).length) return reply({ error: 'field_required', detail: 'ar or en' }, 422);
        const renamed = await bridgeCall(env, '/api/ai/sectors/' + id, { method: 'PATCH', body: patch });
        await auditEvent(env, 'sector.update', true, `${id} ${renamed.en}`);
        return reply(safeSector(renamed));
      }
      if (method === 'DELETE') {
        const body = await requestBody(request);
        // `reassign_to` is the explicit alternative to the bridge's refusal: the requests that
        // still use the sector are rewritten to the target before the row goes away.
        const payload = body && typeof body.reassign_to === 'string' && body.reassign_to
          ? { reassign_to: body.reassign_to } : {};
        if (payload.reassign_to && !SECTOR_ID.test(payload.reassign_to)) {
          return reply({ error: 'invalid_sector_id', detail: 'reassign_to' }, 422);
        }
        const removed = await bridgeCall(env, '/api/ai/sectors/' + id, { method: 'DELETE', body: payload });
        await auditEvent(env, 'sector.delete', true, `${id} reassigned=${removed.reassigned || 0}`);
        return reply({ ...removed, bridge_route: 'DELETE /api/ai/sectors/{id}' });
      }
    }

    // ---- owner-session approvals ---------------------------------------------------------
    // The dashboard's "requires approval" control. `adminAuth` has already proved the caller is
    // the owner; this route signs that decision for the bridge, which files the single-use,
    // digest-bound approval for the console's own service identity.
    if (path === '/v1/owner/approvals' && method === 'POST') {
      const body = await requestBody(request);
      const tool = plain(body.tool, 64);
      if (!APPROVABLE.includes(tool)) {
        return reply({ error: 'not_approvable_from_console', detail: tool.slice(0, 64),
          allowed: APPROVABLE }, 422);
      }
      const target = plain(body.target, 128);
      if (!target) return reply({ error: 'target_required' }, 422);
      const decision = body.decision === 'reject' ? 'reject' : 'approve';
      const params = body.params && typeof body.params === 'object' && !Array.isArray(body.params)
        ? body.params : {};
      const authority = await approvalActor(env, request);
      const assertion = await mintApproval(env, {
        client_id: 'owner-service', tool, target, params, decision,
        params_digest: plain(body.params_digest, 64),
        via: authority.via, actor: authority.actor,
      });
      const filed = await bridgeCall(env, '/api/ai/owner/approvals',
        { method: 'POST', body: { assertion }, credential: 'owner-approval' });
      await auditEvent(env, 'approval.file', true,
        `${tool} ${target} ${decision} digest=${String(filed.params_digest || '').slice(0, 12)}`);
      return reply({ id: filed.id, tool: filed.tool, target: filed.target,
        params_digest: filed.params_digest, approved: Boolean(filed.approved),
        approved_by: filed.approved_by || authority.via, expires_in: filed.expires_in,
        single_use: true, authority: filed.authority || 'bridge',
        bridge_route: 'POST /api/ai/owner/approvals' }, 201);
    }

    if (path === '/v1/owner/servers' && method === 'GET') {
      await ensureModuleTables(env);
      const active = await resolveBridgeOrigin(env);
      const rows = await env.DB.prepare('SELECT * FROM bridge_servers ORDER BY registered_at DESC').all();
      const credentials = await env.DB.prepare('SELECT * FROM bridge_credentials ORDER BY created_at DESC LIMIT 50').all();
      const historyRows = await env.DB.prepare('SELECT * FROM bridge_config_history ORDER BY at DESC LIMIT 50').all();
      return reply({
        active_origin: active,
        source: active && active === String(env.BRIDGE_ORIGIN || '').replace(/\/+$/, '') ? 'environment' : 'registry',
        servers: (rows.results || []).map(serverView),
        credentials: (credentials.results || []).map(credentialView),
        history: (historyRows.results || []).map(historyView),
      });
    }

    if (path === '/v1/owner/servers' && method === 'POST') {
      await ensureModuleTables(env);
      const body = await requestBody(request);
      const checked = validateOrigin(body.origin, { allowLoopback: allowLoopback(env) });
      if (!checked.ok) {
        await auditEvent(env, 'server.register', false, checked.error);
        return reply({ error: checked.error, detail: checked.detail }, 422);
      }
      const active = await resolveBridgeOrigin(env);
      if (active && checked.origin === active) return reply({ error: 'origin_is_active' }, 409);
      const existing = await env.DB.prepare('SELECT id FROM bridge_servers WHERE origin=?').bind(checked.origin).first();
      if (existing) return reply({ error: 'server_already_registered', id: existing.id }, 409);
      const dns = await resolvesToPrivate(checked.host, { fetchImpl: fetch });
      if (dns.private && !(checked.loopback && allowLoopback(env))) {
        await auditEvent(env, 'server.register', false, 'dns_private:' + checked.host);
        return reply({ error: 'origin_resolves_to_private', detail: 'the name resolves into a loopback or private range' }, 422);
      }
      const id = 'srv_' + randomId();
      const now = new Date().toISOString();
      await env.DB.prepare('INSERT INTO bridge_servers (id,origin,label,state,version,platform_count,last_probe_at,last_probe_ok,last_probe_detail,dns,registered_at,activated_at) ' +
        'VALUES (?,?,?,?,?,?,?,?,?,?,?,?)')
        .bind(id, checked.origin, String(body.label || '').slice(0, 80), 'candidate', null, null, null, 0,
          '', dns.verified ? 'verified' : 'unverified', now, null).run();
      await history(env, 'register', active, checked.origin, true, 'candidate registered; credential not sent');
      await auditEvent(env, 'server.register', true, checked.origin);
      // Nothing is sent to the new origin here: no credential, no probe, no request.
      return reply({ id, origin: checked.origin, state: 'candidate', dns: dns.verified ? 'verified' : 'unverified' }, 201);
    }

    if (path === '/v1/owner/servers/readiness' && method === 'GET') {
      await ensureModuleTables(env);
      const active = await resolveBridgeOrigin(env);
      const rows = await env.DB.prepare('SELECT * FROM bridge_servers').all();
      const candidates = (rows.results || []).map(serverView);
      const activeProbe = active ? await probe(active) : { reachable: false };
      let platforms = [];
      try { platforms = await knownPlatforms(env); } catch { platforms = []; }
      const activeVersion = activeProbe.version;
      const comparable = candidates.map((row) => ({
        origin: row.origin, label: row.label, state: row.state,
        compatibility: versionCompatibility(row.version, activeVersion),
      }));
      return reply({
        active: { origin: active, ...activeProbe, platform_count: platforms.length,
          compatibility: 'current' },
        candidates: comparable,
        columns: ['origin', 'state', 'tls', 'reachable', 'version', 'compatibility', 'latency_ms', 'platform_count'],
      });
    }

    const serverMatch = path.match(/^\/v1\/owner\/servers\/([^/]+)\/(probe|switch-preview|switch|revoke-credential)$/);
    if (serverMatch) {
      await ensureModuleTables(env);
      const ident = serverMatch[1];
      const action = serverMatch[2];
      const active = await resolveBridgeOrigin(env);
      const isCurrent = ident === 'current';
      if (!isCurrent && !SERVER_ID.test(ident)) return reply({ error: 'invalid_server_id' }, 422);
      let row = null;
      if (!isCurrent) {
        row = await env.DB.prepare('SELECT * FROM bridge_servers WHERE id=?').bind(ident).first();
        if (!row) return reply({ error: 'unknown_server' }, 404);
      }
      const targetOrigin = isCurrent ? active : row.origin;

      if (action === 'probe' && method === 'POST') {
        const result = await probe(targetOrigin);
        const activeProbe = isCurrent ? null : (active ? await probe(active) : null);
        const compatibility = isCurrent ? 'current'
          : versionCompatibility(result.version, activeProbe ? activeProbe.version : null);
        if (!isCurrent) {
          await env.DB.prepare('UPDATE bridge_servers SET last_probe_at=?, last_probe_ok=?, last_probe_detail=?, version=?, platform_count=? WHERE id=?')
            .bind(new Date().toISOString(), result.reachable ? 1 : 0,
              String(result.error || (result.reachable ? 'ok' : 'unreachable')).slice(0, 200),
              result.version === null ? null : result.version, result.platform_count, ident).run();
        }
        await auditEvent(env, 'server.probe', result.reachable, `${targetOrigin} ${result.status}`);
        return reply({
          origin: targetOrigin,
          tls: result.tls, reachable: result.reachable, status: result.status,
          service: result.service, version: result.version,
          compatibility,
          latency_ms: result.latency_ms, error: result.error || '',
          checked_at: new Date().toISOString(),
        });
      }

      if (action === 'switch-preview' && method === 'POST') {
        if (isCurrent) return reply({ error: 'server_is_active' }, 409);
        const result = await probe(targetOrigin);
        const activeProbe = active ? await probe(active) : { reachable: false };
        const compatibility = versionCompatibility(result.version, activeProbe.version);
        // The local harness talks to a loopback http origin on purpose; production does not.
        const secure = result.tls || (allowLoopback(env) && /^http:\/\/127\.0\.0\.1:\d+$/.test(targetOrigin));
        const blockers = [];
        if (!secure) blockers.push('origin_is_not_https');
        if (!result.reachable) blockers.push('probe_failed');
        if (result.service !== 'rfq-ai-bridge') blockers.push('service_identity_mismatch');
        if (compatibility === 'older' || compatibility === 'unsupported') blockers.push('version_incompatible:' + compatibility);
        if (result.version === null) blockers.push('version_unreported');
        return reply({
          from_origin: active, to_origin: targetOrigin, id: ident,
          checks: { tls: result.tls, reachable: result.reachable, status: result.status,
            service: result.service, version: result.version, compatibility,
            active_version: activeProbe.version, latency_ms: result.latency_ms },
          blockers, ready: blockers.length === 0,
          confirmation_phrase: 'SWITCH TO ' + new URL(targetOrigin).host,
          note: 'The current service credential is not sent to this origin before activation.',
        });
      }

      if (action === 'switch' && method === 'POST') {
        if (isCurrent) return reply({ error: 'server_is_active' }, 409);
        const body = await requestBody(request);
        const host = new URL(targetOrigin).host;
        requireConfirm(body.confirm, 'SWITCH TO ' + host);
        const checked = validateOrigin(targetOrigin, { allowLoopback: allowLoopback(env) });
        if (!checked.ok) return reply({ error: checked.error, detail: checked.detail }, 422);
        const result = await probe(targetOrigin);
        const activeProbe = active ? await probe(active) : { reachable: false };
        const compatibility = versionCompatibility(result.version, activeProbe.version);
        const secure = result.tls || (allowLoopback(env) && /^http:\/\/127\.0\.0\.1:\d+$/.test(targetOrigin));
        if (!result.reachable || !secure || result.service !== 'rfq-ai-bridge' ||
            compatibility === 'older' || compatibility === 'unsupported') {
          await history(env, 'switch', active, targetOrigin, false, 'activation checks failed');
          return reply({ error: 'activation_checks_failed', blockers: [
            !secure && 'origin_is_not_https', !result.reachable && 'probe_failed',
            result.service !== 'rfq-ai-bridge' && 'service_identity_mismatch',
            (compatibility === 'older' || compatibility === 'unsupported') && 'version_incompatible:' + compatibility,
          ].filter(Boolean) }, 409);
        }
        const now = new Date().toISOString();
        // The old origin is retired and its credential entry revoked *before* the new origin is
        // made active, so a half-applied switch can never leave two live authorities.
        await env.DB.prepare("UPDATE bridge_servers SET state='retired' WHERE state='active'").run();
        await env.DB.prepare("UPDATE bridge_servers SET state='active', activated_at=?, version=? WHERE id=?")
          .bind(now, result.version, ident).run();
        if (active) {
          let key = '';
          try { key = serviceCredential(env); } catch { key = ''; }
          const existing = await env.DB.prepare('SELECT id FROM bridge_credentials WHERE origin=? LIMIT 1')
            .bind(active).first();
          if (existing) {
            await env.DB.prepare('UPDATE bridge_credentials SET revoked_at=?, reason=? WHERE origin=? AND revoked_at IS NULL')
              .bind(now, 'origin switched', active).run();
          } else if (key) {
            // No row existed for the origin the Worker was deployed with: record the credential
            // that was in use and revoke it, so the old authority is provably dead in the list.
            await env.DB.prepare('INSERT INTO bridge_credentials (id,origin,fingerprint,label,created_at,revoked_at,reason) VALUES (?,?,?,?,?,?,?)')
              .bind('cred_' + randomId(), active, (await fingerprint(key)).slice(0, 32), 'previous active origin', now, now, 'origin switched').run();
          }
        }
        let key = '';
        try { key = serviceCredential(env); } catch { key = ''; }
        if (key) {
          await env.DB.prepare('INSERT INTO bridge_credentials (id,origin,fingerprint,label,created_at,revoked_at,reason) VALUES (?,?,?,?,?,?,?)')
            .bind('cred_' + randomId(), targetOrigin, (await fingerprint(key)).slice(0, 32), String(row.label || '').slice(0, 80), now, null, '').run();
        }
        await env.DB.prepare("INSERT INTO settings (key,value) VALUES ('bridge_origin',?) " +
          'ON CONFLICT(key) DO UPDATE SET value=excluded.value').bind(targetOrigin).run();
        await history(env, 'switch', active, targetOrigin, true, `version=${result.version} compatibility=${compatibility}`);
        await auditEvent(env, 'server.switch', true, `${active} -> ${targetOrigin}`);
        return reply({ active_origin: targetOrigin, previous_origin: active, version: result.version, activated_at: now });
      }

      if (action === 'revoke-credential' && method === 'POST') {
        if (isCurrent) return reply({ error: 'cannot_revoke_active_credential' }, 409);
        const body = await requestBody(request);
        requireConfirm(body.confirm, 'REVOKE ' + new URL(targetOrigin).host);
        const now = new Date().toISOString();
        const changed = await env.DB.prepare('UPDATE bridge_credentials SET revoked_at=?, reason=? WHERE origin=? AND revoked_at IS NULL')
          .bind(now, String(body.reason || 'revoked by owner').slice(0, 120), targetOrigin).run();
        await history(env, 'revoke-credential', targetOrigin, '', true, 'credential revoked');
        await auditEvent(env, 'server.revoke_credential', true, targetOrigin);
        return reply({ origin: targetOrigin, revoked_at: now, changed: Boolean(changed && changed.success !== false) });
      }
    }

    if (path === '/v1/owner/config-history' && method === 'GET') {
      await ensureModuleTables(env);
      const rows = await env.DB.prepare('SELECT * FROM bridge_config_history ORDER BY at DESC LIMIT 100').all();
      return reply({ items: (rows.results || []).map(historyView) });
    }

    if (path === '/v1/owner/credentials' && method === 'GET') {
      await ensureModuleTables(env);
      const rows = await env.DB.prepare('SELECT * FROM bridge_credentials ORDER BY created_at DESC LIMIT 100').all();
      return reply({ items: (rows.results || []).map(credentialView) });
    }

    return null;
  } catch (error) {
    if (error instanceof ModuleError) {
      await auditEvent(env, 'console.module', false, error.error);
      // A refusal that names the approval it needs travels whole: the page can offer the exact
      // control instead of parsing a sentence, and nothing about it is guessed here.
      const requirement = error.payload && error.payload.approval_required ? error.payload : null;
      return reply({
        error: error.error, detail: error.detail || '',
        ...(requirement ? { approval_required: true, approval: requirement } : {}),
      }, error.status);
    }
    return reply({ error: 'console_module_error', detail: String(error && error.message || error).slice(0, 160) }, 500);
  }
}

// ---------------------------------------------------------------------------------------------
// RC.2-D completion — RFQ administration.
//
// The bridge owns every RFQ row. This module only relays a request to the route the bridge
// already publishes and normalises the answer, exactly like the backup proxy above. Two rules
// are load-bearing:
//
//   * nothing is invented. A bridge route that does not exist answers with the bridge's own
//     refusal (404 `not_found: no owner service route for ...`), never with a local guess;
//   * a record leaves this Worker only in the shape the bridge itself validates
//     (ai_bridge/central.py:validate_record), so the console cannot widen the schema.
// ---------------------------------------------------------------------------------------------

const RFQ_ID = /^[A-Za-z0-9-]{1,64}$/;
const SECTOR_ID = /^sec-[a-f0-9]{8,32}$/;
const RFQ_KINDS = ['supply', 'build', 'industry'];
const RFQ_FILTER_STATUS = ['draft', 'pending_review', 'pending', 'approved', 'rejected', 'published', 'closed', 'archived'];
/**
 * What an owner session may approve from the console: the operations the bridge names.
 *
 * Kept in step with `ai_bridge.backup_api.APPROVABLE_TOOLS` by name, because an approval is
 * filed against - and spent by - one tool name. The mirrored `/api/ai/supplier-requests` family
 * names its destructive pair `supplier_request_delete` / `supplier_request_restore`, so a
 * console that only knows `delete_rfq` shows the requirement and then refuses to fill it.
 * Publication stays out of both lists on purpose: the console decides deletions, not dispatches.
 */
const APPROVABLE = ['backup_create', 'delete_rfq', 'restore_rfq',
  'supplier_request_delete', 'supplier_request_restore'];
/** The query parameters the bridge's own listing understands. `target` stays as an alias. */
const RFQ_QUERY_KEYS = ['q', 'status', 'platform', 'sector', 'from', 'to', 'collection', 'limit', 'offset'];
const RFQ_COLLECTIONS = ['active', 'archived', 'deleted', 'any'];

/** The bridge's own query string, built from the console's. Nothing is filtered here. */
function rfqQuery(params, overrides = {}) {
  const out = new URLSearchParams();
  for (const key of RFQ_QUERY_KEYS) {
    let value = plain(params.get(key), key === 'q' ? 120 : 64).trim();
    if (key === 'platform' && !value) value = plain(params.get('target'), 64).trim();
    if (!value) continue;
    if ((key === 'limit' || key === 'offset') && !/^\d{1,4}$/.test(value)) continue;
    if ((key === 'from' || key === 'to') && !DATE.test(value)) continue;
    if (key === 'collection' && !RFQ_COLLECTIONS.includes(value)) continue;
    out.set(key, value);
  }
  // The census replaces the page window with its own; everything else travels untouched.
  for (const [key, value] of Object.entries(overrides)) {
    if (value === null || value === undefined) out.delete(key);
    else out.set(key, String(value));
  }
  return out.toString();
}

/** No active content reaches the bridge from this console; the bridge re-checks on its own. */
const ACTIVE_HTML = /<\s*(script|iframe|object|embed|svg|math|form|input|button|style|link|meta|base)\b|on[a-z]+\s*=|javascript:|vbscript:/i;

function bilingual(value, limit = 20000) {
  const source = value && typeof value === 'object' ? value : {};
  const one = (text) => (typeof text === 'string' ? text.slice(0, limit) : '');
  return { ar: one(source.ar), en: one(source.en) };
}

function plain(value, limit = 512) {
  return typeof value === 'string' ? value.slice(0, limit) : '';
}

/** One draft as the console may see it: whitelisted, bounded, no unknown bridge field. */
export function safeRfq(row) {
  const source = row && typeof row === 'object' ? row : {};
  const record = source.record && typeof source.record === 'object' ? source.record : {};
  const reporting = record.reporting && typeof record.reporting === 'object' ? record.reporting : {};
  const revision = Number(source.revision);
  const typed = requestTypeOf(source);
  return {
    id: plain(record.id || source.id, 64),
    // What the row is, and the field that said so: `request_type` when the bridge carries it,
    // otherwise the `SR-…` reference it does store. The panels never guess from the list.
    request_type: typed.type,
    type_source: typed.source,
    revision: Number.isInteger(revision) && revision >= 0 ? revision : 0,
    status: plain(source.status, 32) || 'unknown',
    title: bilingual(record.title),
    company: bilingual(record.company),
    sector: bilingual(record.sector),
    description: bilingual(record.description),
    location: bilingual(record.location),
    kind: RFQ_KINDS.includes(record.platform) ? record.platform : 'supply',
    record_status: plain(record.status, 16) || 'draft',
    collection: ['active', 'archived', 'deleted'].includes(record.collection) ? record.collection : 'active',
    expiry: plain(record.expiry, 32),
    // The offer's own fields: an RFQ row simply carries empty ones.
    contact: bilingual(record.contact),
    products: bilingual(record.products),
    email: plain(record.email, 300),
    phone: plain(record.phone, 40),
    whatsapp: plain(record.whatsapp, 40),
    website: plain(record.website, 300),
    source_platform: plain(record.source_platform, 128),
    received_at: plain(record.received_at, 32),
    target: plain(reporting.platformId, 64),
    // The dashboard's own field name for the same value: one row carries one platform.
    platform: plain(reporting.platformId, 64),
    // A supplier request's number is the record's own `reference` on the mirrored family the
    // bridge numbers (`central.py:_numbered`); the RFQ side carries it in `reporting`.
    reference: plain(reporting.reference, 256) || plain(record.reference, 256),
    targets: Array.isArray(source.targets) ? source.targets.filter((t) => typeof t === 'string').slice(0, 40) : [],
    approved: Boolean(source.approved_hash),
    offers: Array.isArray(record.offers) ? record.offers.length : 0,
    content_hash: plain(source.content_hash, 16),
    updated_at: plain(source.updated_at, 40),
    actor: plain(source.actor, 16),
    delivery: Array.isArray(source.delivery) ? source.delivery.slice(0, 40).map((entry) => ({
      platformId: plain(entry && entry.platformId, 64),
      status: plain(entry && entry.status, 32),
      published: Boolean(entry && entry.published),
    })) : [],
  };
}

// ---------------------------------------------------------------------------------------------
// RC.2.1 — supplier requests
//
// The RC.2.1 brief says supplier requests are RFQ records carrying `request_type:
// 'supplier_request'` and `SR-…` references, served by routes that mirror the RFQ ones under
// `/api/ai/supplier-requests…`. Two of those three claims are measurable in this tree, and both
// measurements shaped the code below (re-measured in docs/rc2/REMOTE_ADMIN_MATRIX.md §7):
//
//   * `GET /api/ai/supplier-requests` → `404 Not Found` in `text/plain`: the path is not in
//     `ai_bridge/server.py`'s explicit route list. The mirrored family is therefore *probed*
//     once per operation and used only when it answers; otherwise the console speaks the route
//     family the bridge does publish (`/api/ai/central/…`), which stores the same records.
//   * `POST /api/ai/central/draft` with `request_type` in the record → `422 Invalid or active
//     draft snapshot`: `ai_bridge/central.py:validate_record` whitelists the record's fields. So
//     `request_type` is only sent to a bridge that accepts it, and a row is otherwise typed from
//     its `SR-…` reference — the field that bridge *does* store — with the evidence reported per
//     row (`type_source`) and per answer.
//
// Neither fallback is a guess about intent: both are read off the record the bridge returns, and
// the console says which one it used instead of pretending the other one exists.
// ---------------------------------------------------------------------------------------------

/** The two kinds of stored request this console administers. */
const REQUEST_TITLES = { rfq: 'RFQ', supplier_request: 'supplier request' };
/** The bridge's id alphabet (`central.validate_record`): `[A-Za-z0-9-]{1,64}`. */
const REQUEST_ID = /^[A-Za-z0-9-]{1,64}$/;
/** How a supplier request identifies itself on a bridge that stores no `request_type`. */
const SUPPLIER_REFERENCE = /^SR-/i;
/** The type census scans the shared store in bridge pages of this size (the bridge caps at 200). */
const SCAN_PAGE = 200;
const SCAN_MAX_ROWS = 4000;
const SCAN_MAX_CALLS = Math.ceil(SCAN_MAX_ROWS / SCAN_PAGE);
const FAMILY_TTL_MS = 30000;
/**
 * The route a *record-level* approve/reject would need. It is owner-session only on the bridge:
 * a service call on it is refused, which is why the panels' review control is disabled and says
 * so instead of posting into a wall.
 */
const REVIEW_ROUTE = 'POST /api/ai/central/review';

/**
 * What a stored row is, and the evidence for it — never inferred from the list it came from.
 *
 * `request_type` wins when the bridge carries it (the shape the RC.2.1 brief describes). Failing
 * that, the `SR-…` reference the bridge does store decides. A row that declares a type this
 * console does not administer is `other`: it appears in neither panel, so a future third kind of
 * request cannot leak into the RFQ list the way an untyped default would let it.
 */
export function requestTypeOf(row) {
  const source = row && typeof row === 'object' ? row : {};
  const record = source.record && typeof source.record === 'object' ? source.record : {};
  const declared = typeof record.request_type === 'string' ? record.request_type
    : (typeof source.request_type === 'string' ? source.request_type : '');
  if (declared === 'rfq' || declared === 'supplier_request') {
    return { type: declared, source: 'request_type' };
  }
  const reporting = record.reporting && typeof record.reporting === 'object' ? record.reporting : {};
  const reference = typeof reporting.reference === 'string' ? reporting.reference
    : (typeof record.reference === 'string' ? record.reference : '');
  if (SUPPLIER_REFERENCE.test(reference)) {
    return { type: 'supplier_request', source: 'reference_prefix' };
  }
  if (declared) return { type: 'other', source: 'unrecognised_request_type' };
  return { type: 'rfq', source: 'no_discriminator' };
}

/** A new supplier-request id, in the bridge's own alphabet. */
function supplierRequestId() {
  const bytes = crypto.getRandomValues(new Uint8Array(8));
  return 'SR-' + [...bytes].map((byte) => (byte % 36).toString(36)).join('').toUpperCase();
}

/**
 * The bridge's own status, when it differs from the one this Worker relays.
 *
 * `refusalOf` renames a 401/403 into a 502, because a credential problem is this Worker's
 * upstream failure and not the owner's request being wrong. The probe still reports what the
 * bridge said, so "the service key was refused" is never confused with "the route is absent".
 */
function upstreamStatusOf(error) {
  const upstream = Number(error && error.bridgeStatus);
  return Number.isFinite(upstream) && upstream ? upstream : 0;
}

/**
 * Does this bridge publish the mirrored `/api/ai/supplier-requests…` family?
 *
 * One measured call, cached briefly per origin: the answer is a property of the bridge
 * revision, not of the request, and a panel that probed on every keystroke would be a load
 * generator. The probe result travels back to the page verbatim, so a 404 is visible as such.
 *
 * Exactly one status means "this bridge has no such route": `404 Not Found`, which a Starlette
 * app answers in `text/plain` for a path it never registered. Every other non-2xx is a
 * *measurement that could not be taken* — a refused service key (401/403), a malformed query
 * (422), a broken bridge (5xx), an unreachable host (504) — and falling back on those would
 * administer the shared register while claiming the mirrored one is absent. Those are carried
 * as `family: 'unknown', fatal: true` and the callers refuse instead of guessing.
 */
const FAMILY_CACHE = new Map();

export async function supplierRequestFamily(env, { refresh = false } = {}) {
  const origin = await resolveBridgeOrigin(env);
  const key = 'supplier-requests@' + origin;
  const cached = FAMILY_CACHE.get(key);
  if (!refresh && cached && Date.now() - cached.at < FAMILY_TTL_MS) return cached.value;
  const route = 'GET /api/ai/supplier-requests';
  const probePath = '/api/ai/supplier-requests?limit=1';
  let value;
  try {
    const data = await bridgeCall(env, probePath, { origin });
    value = { available: true, family: 'mirrored', route, probe_path: probePath,
      // The status the probe actually received, not the status it hoped for.
      status: 200, bridge_status: 200, error: '', total: Number(data && data.total) || 0,
      request_type: plain(data && data.request_type, 32) };
  } catch (error) {
    const status = Number(error && error.status) || 502;
    const message = String((error && (error.detail || error.message || error)) || 'unreachable').slice(0, 160);
    if (status === 404) {
      value = { available: false, family: 'shared', route, probe_path: probePath,
        status, bridge_status: 404, error: message || 'Not Found', total: 0, request_type: '' };
    } else {
      value = { available: false, family: 'unknown', fatal: true, route, probe_path: probePath,
        status, bridge_status: upstreamStatusOf(error) || status,
        error: message || ('the probe answered ' + status), total: 0, request_type: '' };
    }
  }
  // Only a settled answer is worth caching. A refused or unreachable bridge is re-probed on the
  // next call: an error that ends up cached for a TTL is how a console keeps reporting a stale
  // made-up family long after the bridge changed its mind.
  if (value.fatal) FAMILY_CACHE.delete(key);
  else FAMILY_CACHE.set(key, { at: Date.now(), value });
  return value;
}

/**
 * The family one request type is administered on, or a refusal.
 *
 * RFQs live on the shared family and need no probe. A supplier request does, and a probe that
 * could not be taken is an error rather than a fallback: the shared register is a different
 * list with different rows, so serving it under a `shared` label after a 401 would be a
 * confident lie about which bridge this console is talking to.
 */
async function requestFamily(env, type) {
  if (type !== 'supplier_request') return null;
  const family = await supplierRequestFamily(env);
  if (family.fatal) {
    throw new ModuleError(family.status, 'supplier_family_unavailable',
      `${family.route} answered ${family.status}`
      + (family.bridge_status && family.bridge_status !== family.status
        ? ' (this bridge said ' + family.bridge_status + ')' : '')
      + ': ' + family.error
      + ' — a probe that did not answer is not a bridge without the route');
  }
  return family;
}

/** The bridge routes one type is administered through, on the family that actually answered. */
function requestPaths(type, mirrored) {
  if (type === 'supplier_request' && mirrored) {
    const base = '/api/ai/supplier-requests';
    const one = (ident, action) => base + '/' + encodeURIComponent(ident) + (action ? '/' + action : '');
    return { list: base, draft: base, detail: (ident) => one(ident), item: (ident) => one(ident),
      restore: (ident) => one(ident, 'restore'), publish: (ident) => one(ident, 'publish'),
      unpublish: (ident) => one(ident, 'unpublish'), review: (ident) => one(ident, 'review') };
  }
  return {
    list: '/api/ai/central/requests', draft: '/api/ai/central/draft',
    // The bridge publishes two shapes for one id: the detail view is a child of the collection
    // (`GET /api/ai/central/requests/{id}`) and the delete is not (`DELETE /api/ai/central/{id}`,
    // `ai_bridge/backup_api.py:114-121`). Keeping them apart is what stops a GET from being
    // answered by a route that only exists for DELETE.
    detail: (ident) => '/api/ai/central/requests/' + encodeURIComponent(ident),
    item: (ident) => '/api/ai/central/' + encodeURIComponent(ident),
    restore: (ident) => '/api/ai/central/' + encodeURIComponent(ident) + '/restore',
    // Publishing is a property of the stored record, not of its type: the bridge publishes one
    // route for both, and it re-reads the platform from the record it already holds.
    publish: (ident) => '/api/ai/rfqs/' + encodeURIComponent(ident) + '/publish',
    unpublish: (ident) => '/api/ai/rfqs/' + encodeURIComponent(ident) + '/unpublish',
    review: () => REVIEW_ROUTE.replace('POST ', ''),
  };
}

/** What each panel may do, from the family that answered — not from a wish list. */
function requestCapabilities(type, mirrored) {
  return {
    list: true, search: true, create: true, edit: true, delete: true, restore: true,
    approvals: true, publish: true, unpublish: true, email: true, attachments: false,
    export: false,
    // There is no service route for a record-level approve/reject on this bridge revision; the
    // console's approve/reject control is the owner-approval gate on the destructive calls.
    review: false, review_route: REVIEW_ROUTE,
    review_blocker: 'the bridge publishes no owner-service route for a request review; '
      + 'review decisions stay owner-session only',
    family: mirrored ? 'mirrored /api/ai/supplier-requests' : 'shared /api/ai/central',
    // Kept for the panels that have been reading these names since RC.2-D.
    capabilities_note: type === 'supplier_request'
      ? 'supplier requests are stored records, exactly like an RFQ: same guardrails, separate list'
      : 'RFQ records only; a supplier request is never listed here',
  };
}

function pageBounds(params) {
  const rawLimit = Number(plain(params.get('limit'), 8)) || 20;
  const rawOffset = plain(params.get('offset'), 8);
  return {
    limit: Math.max(1, Math.min(rawLimit, 200)),
    offset: /^\d{1,6}$/.test(rawOffset) ? Number(rawOffset) : 0,
  };
}

/**
 * One bounded pass over the shared store, in bridge pages of 200.
 *
 * The type dimension is the one filter the bridge does not apply, so a typed list cannot be built
 * from a single untargeted page: page 1 of the bridge may be entirely the other type. The scan is
 * capped (`SCAN_MAX_ROWS`) and the answer says whether it was complete, so a large installation
 * gets "at least this many" instead of a silent lie.
 */
async function requestIndex(env, list, params) {
  const rows = [];
  let offset = 0;
  let calls = 0;
  let complete = false;
  while (calls < SCAN_MAX_CALLS) {
    const query = rfqQuery(params, { limit: String(SCAN_PAGE), offset: String(offset) });
    const data = await bridgeCall(env, list + (query ? '?' + query : ''));
    calls += 1;
    const items = Array.isArray(data) ? data
      : (data && Array.isArray(data.items) ? data.items : []);
    rows.push(...items);
    offset += items.length;
    if (!data || data.has_more !== true || !items.length) { complete = true; break; }
    if (offset >= SCAN_MAX_ROWS) break;
  }
  return { rows, scanned: offset, complete, calls };
}

/** How many rows of each type a scanned set holds — the separate totals the panels report. */
export function requestCensus(rows) {
  const counts = { rfq: 0, supplier_request: 0, other: 0 };
  for (const row of rows || []) {
    const { type } = requestTypeOf(row);
    counts[type] = (counts[type] || 0) + 1;
  }
  return counts;
}

async function listRequestPage(env, url, type) {
  const params = url.searchParams;
  const { limit, offset } = pageBounds(params);
  const family = await requestFamily(env, type);
  const mirrored = Boolean(family && family.available);
  const paths = requestPaths(type, mirrored);
  const filters = {
    q: plain(params.get('q'), 120), platform: plain(params.get('platform') || params.get('target'), 64),
    status: plain(params.get('status'), 32), sector: plain(params.get('sector'), 64),
    from: plain(params.get('from'), 10), to: plain(params.get('to'), 10),
    collection: plain(params.get('collection'), 16),
  };
  const base = {
    request_type: type, type_title: REQUEST_TITLES[type],
    filters, statuses: RFQ_FILTER_STATUS, kinds: RFQ_KINDS,
    capabilities: requestCapabilities(type, mirrored),
    bridge_family: mirrored ? 'mirrored' : 'shared',
    bridge_route: 'GET ' + paths.list,
    probe: family,
  };

  if (mirrored) {
    // The bridge filters by type itself, so its window and its total are the answer. The rows are
    // still checked: a bridge that returned a row of the other type would be reported, not shown.
    const query = rfqQuery(params);
    const data = await bridgeCall(env, paths.list + (query ? '?' + query : ''));
    const rows = (Array.isArray(data) ? data : (data && data.items) || []).map(safeRfq);
    const typed = rows.filter((row) => row.request_type === type);
    const total = Number(data.total);
    return {
      ...base, items: typed, total: Number.isFinite(total) ? total : typed.length,
      count: typed.length, foreign: rows.length - typed.length, scanned: rows.length,
      census_complete: true, census_calls: 1,
      limit: Number(data.limit) || limit, offset: Number(data.offset) || offset,
      page: Number(data.page) || Math.floor(offset / limit) + 1,
      has_more: Boolean(data.has_more),
      filtered_by: data.filtered_by || 'bridge', type_filtered_by: 'bridge',
      type_source: 'request_type',
      totals: { rfq: type === 'rfq' ? (Number.isFinite(total) ? total : typed.length) : null,
        supplier_request: type === 'supplier_request' ? (Number.isFinite(total) ? total : typed.length) : null,
        other: 0 },
    };
  }

  const index = await requestIndex(env, paths.list, params);
  const rows = index.rows.map(safeRfq);
  const census = requestCensus(index.rows);
  const typed = rows.filter((row) => row.request_type === type);
  const window = typed.slice(offset, offset + limit);
  const sources = [...new Set(typed.map((row) => row.type_source))];
  return {
    ...base, items: window, total: typed.length, count: window.length,
    foreign: rows.length - typed.length, scanned: index.scanned,
    census_complete: index.complete, census_calls: index.calls,
    limit, offset, page: Math.floor(offset / limit) + 1,
    has_more: offset + window.length < typed.length,
    // `filtered_by` is about the bridge's own filters (q, status, platform, dates, collection);
    // the type dimension is the one this Worker applies, and it says so instead of claiming it
    // came from the bridge.
    filtered_by: 'bridge', type_filtered_by: 'console',
    type_source: sources.length === 1 ? sources[0] : (sources.length ? 'mixed' : 'none'),
    totals: { ...census, all: census.rfq + census.supplier_request + census.other },
  };
}

async function saveRequest(env, request, type) {
  const body = await requestBody(request);
  const fields = rfqRecordFrom(body, type);
  const revision = Number(body.revision);
  if (!Number.isInteger(revision) || revision < 0) {
    return reply({ error: 'invalid_revision', detail: 'revision must be a nonnegative integer' }, 422);
  }
  // Platform selection is checked against the bridge registry, never a local list.
  const known = new Set((await knownPlatforms(env)).map((row) => row.id));
  const target = plain(body.target, 64);
  if (!known.has(target)) {
    return reply({ error: 'unknown_platform',
      detail: 'choose a publishing platform from the bridge registry', platforms: [target] }, 422);
  }
  const family = await requestFamily(env, type);
  const mirrored = Boolean(family && family.available);
  const paths = requestPaths(type, mirrored);
  const id = fields.id || (type === 'supplier_request' ? supplierRequestId() : rfqId());
  // A supplier request carries its own reference. On a bridge without `request_type` that
  // `SR-…` string is the only thing that keeps the row out of the RFQ list, so it is never
  // blank there. On the mirrored family the bridge owns the `SR-000001` series
  // (`central.py:_numbered`) and refuses any other shape, so the console sends none and the
  // number the bridge allocates is the one the page shows.
  const reference = fields.reference
    || (type === 'supplier_request' && !mirrored ? id : '');
  const record = {
    id,
    title: fields.title, company: fields.company, sector: fields.sector,
    description: fields.description, location: fields.location,
    platform: fields.kind, status: 'draft', expiry: fields.expiry,
    collection: 'active',
    reporting: { platformId: target, ...(reference ? { reference } : {}) },
    offers: [], activity: [],
  };
  if (type === 'supplier_request') {
    // The offer's own fields travel with the record on either family: the shared one stores
    // them, the mirrored one requires them.
    for (const field of ['contact', 'products', 'email', 'phone', 'whatsapp', 'website',
      'source_platform', 'received_at', 'attachments']) {
      if (fields[field] !== undefined) record[field] = fields[field];
    }
  }
  if (type === 'supplier_request' && mirrored) record.request_type = 'supplier_request';
  const saved = await bridgeCall(env, paths.draft, { method: 'POST', body: { record, revision } });
  const view = safeRfq(saved);
  const action = type === 'rfq' ? 'rfq' : 'supplier_request';
  await auditEvent(env, action + (revision === 0 ? '.create' : '.edit'), true,
    `${view.id} r${revision}->r${view.revision} ${target}`);
  return reply({ ...view, bridge_route: 'POST ' + paths.draft,
    request_type: type, type_source: requestTypeOf(saved).source }, revision === 0 ? 201 : 200);
}

/** The email pipeline of one request: list, compose (optionally held), and act on one message. */
async function requestEmails(env, request, ident, type, parts) {
  const method = request.method;
  const mailId = parts[2] ? decodeURIComponent(parts[2]) : '';
  const mailAction = parts[3] || '';
  if (!mailId && method === 'GET') {
    const data = await bridgeCall(env, '/api/ai/emails?rfq=' + encodeURIComponent(ident));
    return reply({ request_type: type, id: ident, items: (data.items || []).map(safeMail),
      total: Number(data.total) || (data.items || []).length,
      bridge_route: 'GET /api/ai/emails?rfq={id}' });
  }
  if (!mailId && method === 'POST') {
    const body = await requestBody(request);
    const subject = plain(body.subject, 200).trim();
    const content = plain(body.body, 20000);
    const recipients = Array.isArray(body.recipients)
      ? body.recipients.filter((value) => typeof value === 'string' && value.includes('@')).slice(0, 50) : [];
    if (!subject || !content.trim() || !recipients.length) {
      return reply({ error: 'field_required', detail: 'subject, body and at least one recipient' }, 422);
    }
    const created = await bridgeCall(env, '/api/ai/emails', { method: 'POST', body: {
      rfq_id: ident, subject, body: content, recipients,
      cc: Array.isArray(body.cc) ? body.cc.filter((v) => typeof v === 'string').slice(0, 50) : [],
      bcc: Array.isArray(body.bcc) ? body.bcc.filter((v) => typeof v === 'string').slice(0, 50) : [],
    } });
    // The bridge's pipeline is explicit (ai_bridge/mailer.py:ALLOWED): a new message is a
    // `draft`, only a `pending_approval` row can be held, and a held row must be released before
    // it can be queued. So composing is `create` then `submit`, and holding is a third, separate
    // call. None of them sends anything.
    const submitted = await bridgeCall(env,
      '/api/ai/emails/' + encodeURIComponent(created.id) + '/submit', { method: 'POST', body: {} });
    const held = body.hold === true
      ? await bridgeCall(env, '/api/ai/emails/' + encodeURIComponent(created.id) + '/hold',
        { method: 'POST', body: {} })
      : submitted;
    await auditEvent(env, 'mail.create', true, `${held.id} for ${ident} (${held.state || 'created'})`);
    return reply({ ...safeMail(held), held: held.state === 'held' || body.hold === true,
      bridge_route: 'POST /api/ai/emails' }, 201);
  }
  if (mailId && method === 'POST') {
    if (!['submit', 'hold', 'release', 'approve', 'send', 'cancel'].includes(mailAction)) {
      return reply({ error: 'unknown_mail_action', detail: String(mailAction).slice(0, 32),
        allowed: ['submit', 'hold', 'release', 'approve', 'send', 'cancel'] }, 422);
    }
    // A message is only driven from the request that owns it: the bridge stores `rfq_id`, so the
    // console checks it rather than trusting the URL the page was looking at.
    const current = await bridgeCall(env, '/api/ai/emails/' + encodeURIComponent(mailId));
    if (String(current.rfq_id || '') !== ident) {
      return reply({ error: 'mail_not_in_request',
        detail: `${mailId} belongs to ${String(current.rfq_id || 'no request').slice(0, 64)}` }, 409);
    }
    const updated = await bridgeCall(env,
      '/api/ai/emails/' + encodeURIComponent(mailId) + '/' + mailAction, { method: 'POST', body: {} });
    await auditEvent(env, 'mail.' + mailAction, true, `${mailId} -> ${updated.state || 'unknown'}`);
    return reply({ ...safeMail(updated), bridge_route: 'POST /api/ai/emails/{id}/' + mailAction });
  }
  return reply({ error: 'method_not_allowed', detail: `${method} is not an email route` }, 405);
}

async function handleRequestRoutes(env, request, url, type, rest) {
  const method = request.method;
  if (!rest) {
    if (method === 'GET') return reply(await listRequestPage(env, url, type));
    if (method === 'POST') return await saveRequest(env, request, type);
    return reply({ error: 'method_not_allowed', detail: `${method} on a request collection` }, 405);
  }
  const parts = rest.split('/').filter(Boolean);
  const ident = parts[0] ? decodeURIComponent(parts[0]) : '';
  if (!REQUEST_ID.test(ident)) {
    return reply({ error: 'invalid_request_id', detail: String(ident).slice(0, 64) }, 422);
  }
  const action = parts[1] || '';
  const family = await requestFamily(env, type);
  const mirrored = Boolean(family && family.available);
  const paths = requestPaths(type, mirrored);

  if (!action && method === 'GET') {
    const data = await bridgeCall(env, paths.detail(ident));
    return reply({ ...safeRfq(data), bridge_route: 'GET ' + paths.detail('{id}') });
  }
  if (!action && method === 'DELETE') {
    // Destructive, so the operator types what is about to happen. The RFQ route keeps the
    // contract it shipped with (owner approval + the page's two-step); the supplier-request
    // route is new surface, so it also carries the phrase. Both owe the same `delete_rfq`
    // approval at the bridge.
    if (type === 'supplier_request') {
      requireConfirm((await requestBody(request)).confirm, 'DELETE ' + ident);
    }
    const data = await bridgeCall(env, paths.item(ident), { method: 'DELETE' });
    await auditEvent(env, (type === 'rfq' ? 'rfq' : 'supplier_request') + '.delete', true,
      `${ident} -> ${data.collection || 'archived'}`);
    return reply({ ...safeRfq(data), deleted: true, restorable: true,
      bridge_route: 'DELETE ' + paths.item('{id}') });
  }
  if (action === 'restore' && method === 'POST') {
    if (type === 'supplier_request') {
      requireConfirm((await requestBody(request)).confirm, 'RESTORE ' + ident);
    }
    const data = await bridgeCall(env, paths.restore(ident), { method: 'POST', body: {} });
    await auditEvent(env, (type === 'rfq' ? 'rfq' : 'supplier_request') + '.restore', true,
      `${ident} -> ${data.collection || 'active'}`);
    return reply({ ...safeRfq(data), restored: true,
      bridge_route: 'POST ' + paths.restore('{id}') });
  }
  if ((action === 'publish' || action === 'unpublish') && method === 'POST') {
    // Real publication, through the bridge's own route: it executes the stored revision and
    // refuses with its own words when the record is not approved or no connector is registered.
    const data = await bridgeCall(env, paths[action](ident), { method: 'POST', body: {} });
    await auditEvent(env, (type === 'rfq' ? 'rfq' : 'supplier_request') + '.' + action, true,
      `${ident} ${data.outcome || ''} ${data.platform || ''}`.trim());
    return reply({ ...data, request_type: type, bridge_route: 'POST ' + paths[action]('{id}') });
  }
  if (action === 'review' && method === 'POST') {
    // Measured, not assumed: `REVIEW_ROUTE` is owner-session only, so this is the bridge's own
    // refusal rather than a fabricated success. Kept as a route (rather than absent) so the
    // panel's disabled control has a real status to show.
    const body = await requestBody(request);
    const decision = body.decision === 'reject' ? 'reject' : 'approve';
    const data = await bridgeCall(env, paths.review(ident) + (mirrored ? '' : '?id=' + encodeURIComponent(ident)),
      { method: 'POST', body: { id: ident, decision } });
    return reply({ ...data, request_type: type, decision,
      bridge_route: 'POST ' + paths.review('{id}') });
  }
  if (action === 'emails') return await requestEmails(env, request, ident, type, parts);
  return reply({ error: 'unknown_request_action', detail: String(action).slice(0, 32) }, 404);
}

/** One queued or held message, whitelisted: nothing the bridge did not report reaches the page. */
export function safeMail(row) {
  const source = row && typeof row === 'object' ? row : {};
  return {
    id: plain(source.id, 64), rfq_id: plain(source.rfq_id, 64),
    state: plain(source.state, 32), subject: plain(source.subject, 200),
    recipients: Array.isArray(source.recipients)
      ? source.recipients.filter((v) => typeof v === 'string').slice(0, 50) : [],
    created_at: plain(source.created_at, 40), sent_at: plain(source.sent_at, 40),
    held_at: plain(source.held_at, 40),
  };
}

// ---------------------------------------------------------------------------------------------
// Search and filtering happen at the bridge now.
//
// RC.2-D measured that `GET /api/ai/central/requests?q=Cement` returned every row, so this
// module filtered in the Worker and said `filtered_by: 'worker'`. RC.2-E made the bridge apply
// the filter, and RC.2-F added the page window (`offset`, an honest `total`, `has_more`), so
// there is nothing left to filter here - and no second implementation that could disagree with
// the bridge's. `GET /v1/owner/rfq` forwards the query string and reports `filtered_by: bridge`.
// ---------------------------------------------------------------------------------------------

/**
 * The fields a supplier request carries and an RFQ does not.
 *
 * `ai_bridge/central.py:_validate_supplier_request` is the contract the serving bridge enforces
 * on this family, field by field: an offer has a contact person, what is offered, how to reach
 * the supplier, which platform it arrived from and when. The console refuses a blank one here,
 * by name, rather than letting the bridge say `supplier_request_contact_required` after a round
 * trip — and it never fills a placeholder, because a made-up phone number is not a measurement.
 */
const SUPPLIER_PAIRS = ['contact', 'products'];
const SUPPLIER_SCALARS = ['email', 'phone', 'whatsapp', 'website', 'source_platform', 'received_at'];
const EMAIL_SHAPE = /^[^@\s]{1,64}@[^@\s.]+\.[^@\s.]+$/;

/** The supplier-request half of a record, validated by its own field names. */
function supplierFieldsFrom(source) {
  const fields = {};
  for (const field of SUPPLIER_PAIRS) {
    const value = source[field];
    if (!value || typeof value !== 'object') throw new ModuleError(422, 'field_required', field);
    for (const language of ['ar', 'en']) {
      const text = value[language];
      if (typeof text !== 'string' || !text.trim()) {
        throw new ModuleError(422, 'field_required', field + '.' + language);
      }
      if (text.length > 20000) throw new ModuleError(422, 'field_too_long', field + '.' + language);
    }
    fields[field] = bilingual(value);
  }
  for (const field of SUPPLIER_SCALARS) {
    const text = plain(source[field], field === 'received_at' ? 32 : 300).trim();
    // A website is the one optional contact field on the bridge's own contract.
    if (!text && field === 'website') { fields.website = ''; continue; }
    if (!text) throw new ModuleError(422, 'field_required', field);
    fields[field] = text;
  }
  if (!EMAIL_SHAPE.test(fields.email)) throw new ModuleError(422, 'invalid_email', fields.email.slice(0, 64));
  for (const field of ['phone', 'whatsapp']) {
    if ((fields[field].match(/\d/g) || []).length < 4) {
      throw new ModuleError(422, 'invalid_' + field, fields[field].slice(0, 40));
    }
  }
  if (fields.website && !/^https?:\/\/\S{3,290}$/.test(fields.website)) {
    throw new ModuleError(422, 'invalid_website', fields.website.slice(0, 64));
  }
  if (!DATE.test(fields.received_at.slice(0, 10))) {
    throw new ModuleError(422, 'invalid_received_at', 'use YYYY-MM-DD');
  }
  // Nothing is attached from this page; the bridge stores the shape, not an omission.
  fields.attachments = [];
  return fields;
}

/** The record the bridge accepts, built only from the fields this console offers. */
function rfqRecordFrom(body, type = 'rfq') {
  const source = body && typeof body === 'object' ? body : {};
  for (const field of ['title', 'company', 'sector', 'description', 'location']) {
    const value = source[field];
    if (!value || typeof value !== 'object') throw new ModuleError(422, 'field_required', field);
    for (const language of ['ar', 'en']) {
      const text = value[language];
      if (typeof text !== 'string' || !text.trim()) throw new ModuleError(422, 'field_required', field + '.' + language);
      if (text.length > 20000) throw new ModuleError(422, 'field_too_long', field + '.' + language);
      if (ACTIVE_HTML.test(text)) throw new ModuleError(422, 'active_html_refused', field + '.' + language);
    }
  }
  const kind = plain(source.kind, 16) || 'supply';
  if (!RFQ_KINDS.includes(kind)) throw new ModuleError(422, 'unknown_rfq_kind', kind);
  const expiry = plain(source.expiry, 32);
  if (expiry && !DATE.test(expiry)) throw new ModuleError(422, 'invalid_expiry', 'use YYYY-MM-DD');
  const reference = plain(source.reference, 256);
  const id = plain(source.id, 64);
  if (id && !RFQ_ID.test(id)) throw new ModuleError(422, 'invalid_rfq_id', id);
  return {
    id,
    title: bilingual(source.title), company: bilingual(source.company), sector: bilingual(source.sector),
    description: bilingual(source.description), location: bilingual(source.location),
    kind, expiry, reference,
    ...(type === 'supplier_request' ? supplierFieldsFrom(source) : {}),
  };
}

// ---------------------------------------------------------------------------------------------
// Views — whitelisted fields only, so a bridge field can never leak into the page by accident.
// ---------------------------------------------------------------------------------------------

const BACKUP_STATES = ['queued', 'running', 'completed', 'failed', 'cancelled', 'verifying', 'verified'];

export function safeBackup(row) {
  const source = row && typeof row === 'object' ? row : {};
  const range = source.range && typeof source.range === 'object' ? source.range : {};
  return {
    id: typeof source.id === 'string' ? source.id : '',
    state: BACKUP_STATES.includes(source.state) ? source.state : 'unknown',
    kind: source.kind === 'selective' ? 'selective' : 'full',
    platforms: Array.isArray(source.platforms) ? source.platforms.filter((p) => typeof p === 'string').slice(0, 50) : [],
    range: {
      start_date: typeof range.start_date === 'string' ? range.start_date : '',
      end_date: typeof range.end_date === 'string' ? range.end_date : '',
      timezone: typeof range.timezone === 'string' ? range.timezone : CONSOLE_TIMEZONE,
      utc_from: typeof range.utc_from === 'string' ? range.utc_from : '',
      utc_to: typeof range.utc_to === 'string' ? range.utc_to : '',
    },
    size_bytes: Number.isFinite(Number(source.size_bytes)) ? Number(source.size_bytes) : null,
    sha256: typeof source.sha256 === 'string' ? source.sha256.slice(0, 64) : '',
    verified: source.verified === true,
    expires_at: Number.isFinite(Number(source.expires_at)) ? Number(source.expires_at) : null,
    created_at: typeof source.created_at === 'string' ? source.created_at : '',
    progress: progressView(source.progress),
    error: typeof source.error === 'string' ? source.error.slice(0, 200) : '',
  };
}

function progressView(progress) {
  const value = progress && typeof progress === 'object' ? progress : {};
  const percent = Number(value.percent);
  return {
    percent: Number.isFinite(percent) ? Math.max(0, Math.min(100, percent)) : 0,
    phase: typeof value.phase === 'string' ? value.phase.slice(0, 60) : '',
    message: typeof value.message === 'string' ? value.message.slice(0, 160) : '',
  };
}

/** One sector as the console manages it. Nothing the bridge does not report is invented. */
export function safeSector(row) {
  const source = row && typeof row === 'object' ? row : {};
  return {
    id: plain(source.id, 32),
    ar: plain(source.ar, 200),
    en: plain(source.en, 200),
    label: plain(source.label, 200),
    requests: Number.isFinite(Number(source.requests)) ? Number(source.requests) : 0,
    source: source.source === 'owner' ? 'owner' : 'seed',
    created_at: plain(source.created_at, 40),
    updated_at: plain(source.updated_at, 40),
  };
}

function serverView(row) {
  return {
    id: row.id, origin: row.origin, label: row.label || '', state: row.state,
    version: Number.isFinite(Number(row.version)) && row.version !== null ? Number(row.version) : null,
    platform_count: Number.isFinite(Number(row.platform_count)) ? Number(row.platform_count) : null,
    last_probe_at: row.last_probe_at || '', last_probe_ok: Boolean(row.last_probe_ok),
    last_probe_detail: row.last_probe_detail || '', dns: row.dns || 'unverified',
    registered_at: row.registered_at, activated_at: row.activated_at || null,
  };
}

function credentialView(row) {
  return {
    id: row.id, origin: row.origin, fingerprint: row.fingerprint,
    label: row.label || '', created_at: row.created_at,
    revoked_at: row.revoked_at || null, reason: row.reason || '',
    state: row.revoked_at ? 'revoked' : 'active',
  };
}

function historyView(row) {
  return {
    at: row.at, action: row.action, from_origin: row.from_origin || '',
    to_origin: row.to_origin || '', ok: Boolean(row.ok), detail: row.detail || '',
  };
}
