/**
 * Owner-controlled gateway (Cloudflare Worker + D1).
 * Control plane only: credentials, scopes, activation, kill switch, audit.
 * Commercial records stay on the engineer's server; this Worker stores no RFQ data.
 */
import { consoleHtml, consoleHeaders, consentHtml } from './owner-console.js'
import { handleConsoleModules, resolveBridgeOrigin } from './console-api.js'
import { OPERATION_POLICY } from './operation-policy.js'

const enc = new TextEncoder()
const ADMIN_TTL_MS = 15 * 60 * 1000
const ADMIN_COOKIE = 'rfq_owner_admin'

export function b64url(bytes) {
  let s = ''
  for (const b of new Uint8Array(bytes)) s += String.fromCharCode(b)
  return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
}

export async function hmac(key, message) {
  const k = await crypto.subtle.importKey('raw', enc.encode(key), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign', 'verify'])
  return b64url(await crypto.subtle.sign('HMAC', k, enc.encode(message)))
}

export async function sha256(value) {
  return b64url(await crypto.subtle.digest('SHA-256', enc.encode(value)))
}

/**
 * Tokens carry a token id (jti) and a family id (fam) so a single access token, a whole
 * refresh family, or an entire client can be revoked authoritatively. Format:
 *   clientId.exp.jti.fam.signature      (signature covers clientId.exp.jti.fam)
 * `fam` is the OAuth grant id for delegated tokens and 'api' for directly issued keys.
 */
export async function signToken(signingKey, clientId, ttlSeconds, now = Math.floor(Date.now() / 1000), extra = {}) {
  const exp = now + ttlSeconds
  const jti = extra.jti || ('j_' + b64url(crypto.getRandomValues(new Uint8Array(9))))
  const fam = extra.fam || 'api'
  const payload = `${clientId}.${exp}.${jti}.${fam}`
  return `${payload}.${await hmac(signingKey, payload)}`
}

export async function verifyToken(signingKey, token, now = Math.floor(Date.now() / 1000)) {
  const parts = String(token || '').split('.')
  if (parts.length !== 5) return null
  const [clientId, exp, jti, fam, sig] = parts
  if (!clientId || !jti || !fam) return null
  if (!Number.isFinite(Number(exp)) || Number(exp) <= now) return null
  const expected = await hmac(signingKey, `${clientId}.${exp}.${jti}.${fam}`)
  return expected === sig ? { clientId, exp: Number(exp), jti, fam } : null
}

/**
 * One credential validator, used by /v1/verify and /v1/authorize.
 *
 * Family is not optional: a token that does not declare a known family is refused, so a credential
 * can never reach the API by *omitting* its classification. Two families exist:
 *
 *   api     a directly issued key. It must match the jti stored on its client row - a null stored
 *           jti can never match anything, which is what retires credentials issued before RC.1.
 *   oauth   an access token minted for an owner-approved grant, so its family is the grant id the
 *           Worker itself issued (`g_...`). It keeps its own lifecycle (grant at issuance,
 *           family revocation below) and is not judged by the API generation rule.
 *
 * Anything else - an invented family, a hand-written token, a missing field - has no family.
 */
export const CREDENTIAL_FAMILIES = new Set(['api', 'oauth'])
const GRANT_FAMILY = /^g_[A-Za-z0-9_-]{8,64}$/

export function credentialFamily(claims) {
  const fam = String((claims && claims.fam) || '')
  if (CREDENTIAL_FAMILIES.has(fam)) return fam
  return GRANT_FAMILY.test(fam) ? 'oauth' : null
}

export async function credentialProblem(env, row, claims) {
  // A family the Worker did not issue proves nothing; a grant id is an OAuth family and must be a
  // live grant issued to this very client before it can stand for anything.
  const raw = String((claims && claims.fam) || '')
  if (!raw) return 'unknown_credential_family'
  if (raw === 'api') {
    const stored = String((row && row.token_jti) || '')
    if (!stored) return 'superseded_token'
    return stored === claims.jti ? null : 'superseded_token'
  }
  const grant = await env.DB.prepare(
    'SELECT id, expires_at FROM oauth_grants WHERE id=? AND client_id=?').bind(raw, row.id).first()
  if (!grant) return 'unknown_credential_family'
  if (Number(grant.expires_at) < Date.now()) return 'grant_expired'
  return null
}

async function tokenDead(env, claims, now) {
  const revoked = await env.DB.prepare('SELECT 1 AS hit FROM revoked_tokens WHERE jti=?').bind(claims.jti).first()
  if (revoked) return 'token_revoked'
  if (claims.fam && claims.fam !== 'api') {
    const family = await env.DB.prepare('SELECT 1 AS hit FROM revoked_families WHERE fam=?').bind(claims.fam).first()
    if (family) return 'token_family_revoked'
  }
  return null
}

const json = (body, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json', 'cache-control': 'no-store' } })

async function setting(env, key) {
  const row = await env.DB.prepare('SELECT value FROM settings WHERE key=?').bind(key).first()
  return row ? row.value : null
}

async function audit(env, client, action, scope, ok, detail = '') {
  await env.DB.prepare('INSERT INTO audit (at,client,action,scope,ok,detail) VALUES (?,?,?,?,?,?)')
    .bind(new Date().toISOString(), client || null, action, scope || '', ok ? 1 : 0, String(detail).slice(0, 300)).run()
}

async function controlRow(env) {
  const rows = await env.DB.prepare('SELECT key, value FROM settings').all()
  const out = {}
  for (const row of rows.results || []) out[row.key] = row.value === '1'
  return out
}

function owner(env, request) {
  const auth = request.headers.get('authorization') || ''
  return Boolean(env.OWNER_TOKEN) && auth === `Bearer ${env.OWNER_TOKEN}`
}

async function bodyOf(request) {
  try { return await request.json() } catch { return {} }
}

// Publication-target namespace, mirrored from ai_bridge/authz.py. A grant that cannot be
// canonicalised can never be stored, so the Worker and the bridge cannot disagree about
// what "made-in-egypt" means.
const COUNTRIES = {
  egypt: 'eg', eg: 'eg', saudi: 'sa', 'saudi-arabia': 'sa', ksa: 'sa', sa: 'sa',
  uae: 'ae', emirates: 'ae', 'united-arab-emirates': 'ae', ae: 'ae',
  qatar: 'qa', qa: 'qa', bahrain: 'bh', bh: 'bh', kuwait: 'kw', kw: 'kw', oman: 'om', om: 'om',
}
export function canonicalTarget(value) {
  if (typeof value !== 'string') return null
  const text = value.trim().toLowerCase().replace(/[_\s]+/g, '-').replace(/-+/g, '-')
  const direct = ['made', 'tenders'].flatMap((kind) => Object.values(COUNTRIES).filter((code, i, all) => all.indexOf(code) === i).map((code) => `${kind}-${code}`))
  if (direct.includes(text)) return text
  for (const prefix of ['made-in-', 'made-', 'tenders-', 'tender-']) {
    if (!text.startsWith(prefix)) continue
    const kind = prefix.startsWith('tenders') || prefix.startsWith('tender') ? 'tenders' : 'made'
    const country = COUNTRIES[text.slice(prefix.length)]
    if (!country) return null
    const candidate = `${kind}-${country}`
    return direct.includes(candidate) ? candidate : null
  }
  return null
}

/**
 * Read a list column that D1 stores as TEXT into a validated array of strings.
 *
 * The schema stores `scopes` and `platforms` as JSON text, but a row can hold anything: NULL, a
 * truncated value, a legacy value or a bare string. Anything that is not a JSON array of strings
 * becomes an empty list, so a malformed record can never be read as granting access.
 */
export function readList(value) {
  let parsed = value
  if (typeof parsed === 'string') {
    const text = parsed.trim()
    if (!text || text[0] !== '[') return []
    try { parsed = JSON.parse(text) } catch { return [] }
  }
  if (!Array.isArray(parsed)) return []
  return parsed
    .filter((entry) => typeof entry === 'string')
    .map((entry) => entry.trim())
    .filter(Boolean)
}

/** Platforms of a row, canonicalised; unknown targets are dropped (default deny). */
export function readPlatforms(row) {
  const out = []
  for (const entry of readList(row && row.platforms)) {
    const target = canonicalTarget(entry)
    if (target && !out.includes(target)) out.push(target)
  }
  return out.sort()
}

export function modeOf(row) {
  if (['none', 'selected', 'all'].includes(row.platform_mode)) return row.platform_mode
  return readPlatforms(row).length ? 'selected' : 'none'
}

async function serviceKeyOk(env, request) {
  const expected = env.VERIFY_SECRET
  if (!expected || expected === env.OWNER_TOKEN) return false
  const provided = request.headers.get('x-service-key') || ''
  if (provided.length !== expected.length) return false
  let diff = 0
  for (let i = 0; i < expected.length; i++) diff |= provided.charCodeAt(i) ^ expected.charCodeAt(i)
  return diff === 0
}

function clientView(row) {
  return {
    id: row.id, kind: row.kind, scopes: readList(row.scopes),
    platforms: readPlatforms(row), platform_mode: modeOf(row),
  }
}

/**
 * One client row as the owner console receives it: arrays, never the raw TEXT columns, and never
 * the credential material (the token is only returned at issuance).
 */
export function clientSummary(row) {
  return {
    id: row.id, name: row.name, kind: row.kind,
    scopes: readList(row.scopes), platforms: readPlatforms(row),
    platform_mode: modeOf(row), revoked: Boolean(row.revoked), enabled: Boolean(row.enabled),
    created_at: row.created_at, expires_at: row.expires_at, last_used: row.last_used,
    request_count: row.request_count, error_count: row.error_count,
  }
}

/**
 * Authoritative, per-request authorization decision.
 * Every protected bridge call posts here with the service credential; nothing is cached.
 */
async function authorize(env, body) {
  const now = Math.floor(Date.now() / 1000)
  const requestId = String(body.request_id || '')
  const nonce = String(body.nonce || '')
  const issuedAt = Number(body.issued_at || 0)
  const operation = String(body.operation || '')
  const scope = body.scope ? String(body.scope) : ''
  const audience = String(body.audience || '')
  const platform = body.platform ? canonicalTarget(body.platform) : ''
  const record = body.record ? String(body.record) : ''
  if (!/^[A-Za-z0-9_-]{16,64}$/.test(requestId) || !/^[A-Za-z0-9_-]{16,64}$/.test(nonce)) {
    return json({ ok: false, error: 'invalid_request_identity' }, 422)
  }
  if (!operation || operation.length > 80 || !audience) return json({ ok: false, error: 'invalid_request' }, 422)
  if (body.platform && !platform) return json({ ok: false, error: 'invalid_platform' }, 422)
  // The operation decides what context is mandatory; the caller cannot omit its way to a wider
  // decision, and an unknown operation is refused instead of falling through.
  const policy = OPERATION_POLICY[operation]
  if (!policy) {
    await audit(env, 'service', operation, scope, false, 'unknown_operation')
    return json({ ok: false, error: 'unknown_operation', operation }, 403)
  }
  if (!scope) return json({ ok: false, error: 'scope_required', operation }, 403)
  if (scope !== policy.scope) {
    await audit(env, 'service', operation, scope, false, `scope_mismatch:${policy.scope}`)
    return json({ ok: false, error: 'scope_mismatch', expected: policy.scope }, 403)
  }
  if (policy.platform === 'required' && !platform) {
    await audit(env, 'service', operation, scope, false, 'platform_required')
    return json({ ok: false, error: 'platform_required', operation }, 403)
  }
  if (policy.record === 'required' && !record) {
    await audit(env, 'service', operation, scope, false, 'record_required')
    return json({ ok: false, error: 'record_required', operation }, 403)
  }
  if (!Number.isFinite(issuedAt) || Math.abs(now - issuedAt) > 30) {
    return json({ ok: false, error: 'stale_request' }, 401)
  }
  const claims = await verifyToken(env.SIGNING_KEY, String(body.token || ''))
  if (!claims) return json({ ok: false, error: 'invalid_token' }, 401)
  const dead = await tokenDead(env, claims, now)
  if (dead) {
    // Same condition, same status as /v1/verify: a revoked credential is an authentication
    // failure, not a permission decision, and both endpoints must agree.
    await audit(env, claims.clientId, operation, scope, false, dead)
    return json({ ok: false, error: dead }, 401)
  }
  const row = await env.DB.prepare('SELECT * FROM clients WHERE id=? AND revoked=0 AND enabled=1').bind(claims.clientId).first()
  if (!row) {
    // Same condition, same status as /v1/verify: a dead credential is an authentication failure.
    await audit(env, claims.clientId, operation, scope, false, 'revoked_or_disabled')
    return json({ ok: false, error: 'revoked_or_disabled' }, 401)
  }
  // A client row can carry its own expiry. It is authority like revoked/enabled: an expired
  // credential is refused before any scope or platform grant is consulted.
  if (row.expires_at && Number(row.expires_at) < Date.now()) {
    await audit(env, row.id, operation, scope, false, 'client_expired')
    return json({ ok: false, error: 'client_expired' }, 401)
  }
  // Rotation issues a new jti and stores it on the row; any earlier API token is superseded even
  // though its signature is still valid. OAuth access tokens carry their own family and are
  // validated against oauth_tokens instead.
  const credential = await credentialProblem(env, row, claims)
  if (credential) {
    await audit(env, row.id, operation, scope, false, credential)
    return json({ ok: false, error: credential }, 401)
  }
  const client = clientView(row)
  if (!client.scopes.includes('mcp.access')) {
    await audit(env, row.id, operation, 'mcp.access', false, 'missing scope')
    return json({ ok: false, error: 'missing_scope', scope: 'mcp.access' }, 403)
  }
  if (scope && !client.scopes.includes(scope)) {
    await audit(env, row.id, operation, scope, false, 'missing scope')
    return json({ ok: false, error: 'missing_scope', scope }, 403)
  }
  // Platform authority is decided here, from the stored grant, never from the caller.
  if (platform) {
    if (client.platform_mode === 'none') {
      await audit(env, row.id, operation, scope, false, `platform_access_denied none:${platform}`)
      return json({ ok: false, error: 'platform_access_denied', platform }, 403)
    }
    if (client.platform_mode === 'selected' && !client.platforms.includes(platform)) {
      await audit(env, row.id, operation, scope, false, `platform_access_denied selected:${platform}`)
      return json({ ok: false, error: 'platform_access_denied', platform }, 403)
    }
  }
  try {
    await env.DB.prepare('INSERT INTO authorizations (request_id,client_id,operation,audience,at) VALUES (?,?,?,?,?)')
      .bind(requestId, row.id, operation, audience, new Date().toISOString()).run()
  } catch {
    await audit(env, row.id, operation, scope, false, 'replayed_request')
    return json({ ok: false, error: 'replayed_request' }, 409)
  }
  await env.DB.prepare('DELETE FROM authorizations WHERE at < ?')
    .bind(new Date(Date.now() - 86400000).toISOString()).run()
  await env.DB.prepare('UPDATE clients SET last_used=? WHERE id=?').bind(new Date().toISOString(), row.id).run()
  await audit(env, row.id, operation, scope, true,
    `mode=${client.platform_mode} platform=${platform || '-'} record=${record || '-'} audience=${audience}`)
  return json({
    ok: true,
    decision: {
      request_id: requestId, nonce, audience, operation, scope,
      platform, record, client_id: row.id, kind: row.kind,
      scopes: client.scopes, platforms: client.platforms, platform_mode: client.platform_mode,
      issued_at: issuedAt, expires_at: now + 15,
    },
  })
}

function cookieOf(request, name) {
  const raw = request.headers.get('cookie') || ''
  for (const part of raw.split(';')) {
    const index = part.indexOf('=')
    if (index < 0) continue
    if (part.slice(0, index).trim() === name) return part.slice(index + 1).trim()
  }
  return ''
}

function sameSecret(a, b) {
  if (!a || !b || a.length !== b.length) return false
  let diff = 0
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i)
  return diff === 0
}

/** Cookie-bound admin session for the independent owner console. */
async function adminSession(env, request) {
  const token = cookieOf(request, ADMIN_COOKIE)
  if (!token) return null
  const row = await env.DB.prepare(
    'SELECT expires_at, revoked FROM admin_sessions WHERE token_hash=?').bind(await sha256(token)).first()
  if (!row || row.revoked || Number(row.expires_at) < Date.now()) return null
  return { token, csrf: await hmac(env.SIGNING_KEY, 'csrf:' + token), expires_at: Number(row.expires_at) }
}

/**
 * A Worker can be deployed before its migration has run. In that state the clients table has no
 * token_jti column, and silently treating every token as superseded would look like a credential
 * problem instead of an unmigrated database. Probe once per isolate and refuse with a message
 * that names the real cause.
 */
let TOKEN_JTI_READY = null
async function tokenJtiReady(env) {
  if (TOKEN_JTI_READY !== null) return TOKEN_JTI_READY
  try {
    await env.DB.prepare('SELECT token_jti FROM clients LIMIT 1').first()
    TOKEN_JTI_READY = true
  } catch {
    TOKEN_JTI_READY = false
  }
  return TOKEN_JTI_READY
}

const SCHEMA_REQUIRED = () => json({ ok: false, error: 'schema_migration_required' }, 503)

/**
 * What the global kill switch still allows.
 *
 * The switch exists to stop every ordinary client operation, not to lock the owner out of his own
 * console: he must be able to see the state and turn the switch back off. So the owner
 * administration surface stays reachable, and every one of those routes still proves independent
 * owner authentication here - the paths themselves are never an exemption.
 *
 * Entry points carry no privilege: the console page, the login route, the session probe (which
 * answers `authenticated: false` without a cookie), consent and recovery (which needs the owner's
 * own recovery code). Everything else needs a live admin session.
 */
const OWNER_SURFACE = [/^\/owner$/, /^\/owner\/consent$/, /^\/v1\/owner\//, /^\/v1\/clients(\/|$)/,
  /^\/v1\/controls$/, /^\/v1\/audit(\/|$)/, /^\/v1\/recovery$/,
  /^\/v1\/recover(\/|$)/, /^\/health$/]
const OWNER_SURFACE_ENTRY = new Set(['/owner', '/owner/consent', '/v1/owner/login',
  '/v1/owner/session', '/v1/recover', '/health'])

async function killSwitchVerdict(env, request) {
  const path = new URL(request.url).pathname
  if (!OWNER_SURFACE.some((pattern) => pattern.test(path))) {
    return { ok: false, status: 503, error: 'kill_switch_active' }
  }
  if (OWNER_SURFACE_ENTRY.has(path)) return { ok: true }
  // Owner authority, exactly as the routes themselves check it: the Owner Master credential or a
  // live admin session cookie. Nothing else reaches the console surface while the switch is on.
  if (owner(env, request)) return { ok: true }
  const session = await adminSession(env, request)
  if (!session) return { ok: false, status: 401, error: 'owner_authentication_required' }
  return { ok: true }
}

/** Owner authority: Owner Master bearer, or an independently authenticated admin session. */
async function adminAuth(env, request) {
  if (owner(env, request)) return { ok: true, via: 'master' }
  const session = await adminSession(env, request)
  if (!session) return { ok: false, status: 401, error: 'owner_authentication_required' }
  if (request.method !== 'GET' && !sameSecret(session.csrf, request.headers.get('x-csrf') || '')) {
    return { ok: false, status: 403, error: 'csrf_required' }
  }
  return { ok: true, via: 'session', session }
}

async function loginThrottle(env, request, failed) {
  const key = 'owner:' + (request.headers.get('cf-connecting-ip') || 'local')
  const now = Date.now()
  if (!failed) {
    await env.DB.prepare('DELETE FROM owner_login WHERE key=?').bind(key).run()
    return { key, locked: 0 }
  }
  const row = await env.DB.prepare('SELECT failed, first_at FROM owner_login WHERE key=?').bind(key).first()
  const windowStart = row && now - Number(row.first_at) < ADMIN_TTL_MS ? Number(row.first_at) : now
  const count = (row && windowStart === Number(row.first_at) ? Number(row.failed) : 0) + 1
  const locked = count >= 5 ? now + ADMIN_TTL_MS : 0
  await env.DB.prepare('INSERT INTO owner_login (key,failed,first_at,locked_until) VALUES (?,?,?,?) ' +
    'ON CONFLICT(key) DO UPDATE SET failed=excluded.failed, first_at=excluded.first_at, locked_until=excluded.locked_until')
    .bind(key, count, windowStart, locked).run()
  return { key, locked }
}

async function ownerLogin(env, request) {
  const body = await bodyOf(request)
  const presented = String(body.token || '')
  const key = 'owner:' + (request.headers.get('cf-connecting-ip') || 'local')
  const now = Date.now()
  const row = await env.DB.prepare('SELECT locked_until FROM owner_login WHERE key=?').bind(key).first()
  if (row && Number(row.locked_until) > now) {
    return json({ error: 'locked', retry_in: Math.ceil((Number(row.locked_until) - now) / 1000) }, 429)
  }
  if (!env.OWNER_TOKEN || !sameSecret(presented, env.OWNER_TOKEN)) {
    await loginThrottle(env, request, true)
    await audit(env, 'owner', 'owner.login', '', false, 'invalid credential')
    return json({ error: 'invalid_credential' }, 401)
  }
  await loginThrottle(env, request, false)
  const raw = b64url(crypto.getRandomValues(new Uint8Array(32)))
  const csrf = await hmac(env.SIGNING_KEY, 'csrf:' + raw)
  const expires = now + ADMIN_TTL_MS
  await env.DB.prepare('INSERT INTO admin_sessions (token_hash,csrf_hash,ip,created_at,expires_at,revoked) ' +
    'VALUES (?,?,?,?,?,0)')
    .bind(await sha256(raw), await sha256(csrf), key, now, expires).run()
  await env.DB.prepare('DELETE FROM admin_sessions WHERE expires_at < ?').bind(now).run()
  await audit(env, 'owner', 'owner.login', '', true, 'admin session issued')
  const secure = new URL(request.url).protocol === 'https:' ? '; Secure' : ''
  return new Response(JSON.stringify({ authenticated: true, csrf, expires_at: Math.floor(expires / 1000) }), {
    status: 200,
    headers: {
      'content-type': 'application/json', 'cache-control': 'no-store',
      'set-cookie': ADMIN_COOKIE + '=' + raw + '; HttpOnly; SameSite=Strict; Path=/; Max-Age=900' + secure,
    },
  })
}

async function issue(env, payload) {
  const { name, kind = 'chatgpt', scopes = [], platforms = [], expires_in_hours = null, rate_limit = 120,
    platform_mode = null } = payload
  const scopesList = Array.isArray(scopes) ? scopes : []
  if (!name || typeof name !== 'string' || !scopesList.length) return json({ error: 'name and scopes are required' }, 422)
  if (!Array.isArray(platforms)) return json({ error: 'platforms must be an array' }, 422)
  const mode = platform_mode === null ? (platforms.length ? 'selected' : 'none') : String(platform_mode)
  if (!['none', 'selected', 'all'].includes(mode)) return json({ error: 'unknown_platform_mode' }, 422)
  let grants = []
  for (const entry of platforms) {
    const target = canonicalTarget(entry)
    if (!target) return json({ error: `unknown_platform:${entry}` }, 422)
    if (!grants.includes(target)) grants.push(target)
  }
  grants = grants.sort()
  if (mode === 'selected' && !grants.length) return json({ error: 'selected mode needs at least one platform' }, 422)
  if (mode !== 'selected') grants = []
  const id = 'cli_' + b64url(crypto.getRandomValues(new Uint8Array(9)))
  const jti = 'j_' + b64url(crypto.getRandomValues(new Uint8Array(9)))
  const token = await signToken(env.SIGNING_KEY, id, Number(env.TOKEN_TTL_SECONDS || 3600),
                                undefined, { jti })
  const expires = expires_in_hours ? Date.now() + expires_in_hours * 3600 * 1000 : null
  await env.DB.prepare('INSERT INTO clients (id,name,kind,scopes,platforms,created_at,expires_at,revoked,enabled,last_used,request_count,error_count,platform_mode,token_jti) VALUES (?,?,?,?,?,?,?,0,1,NULL,0,0,?,?)')
    .bind(id, name.slice(0, 60), kind, JSON.stringify(scopesList), JSON.stringify(grants), new Date().toISOString(), expires, mode, jti).run()
  await audit(env, id, 'client.create', '', true, `kind=${kind} mode=${mode}`)
  return json({ id, token, token_type: 'Bearer', kind, scopes: scopesList, platforms: grants,
    platform_mode: mode, expires_at: expires, rate_limit }, 201)
}

/**
 * OAuth clients are created *inactive* by the bridge and only issue tokens after the owner
 * enables them. The bridge can request a token, never a grant: scopes come from the stored
 * row and a request for anything wider is refused.
 */
async function oauthRegister(env, body) {
  const clientId = String(body.client_id || '')
  const name = String(body.name || 'MCP client').slice(0, 60)
  const scopes = Array.isArray(body.scopes) ? body.scopes.filter((item) => typeof item === 'string') : []
  const uris = Array.isArray(body.redirect_uris) ? body.redirect_uris : []
  if (!/^[A-Za-z0-9_-]{8,64}$/.test(clientId)) return json({ error: 'invalid_client_id' }, 422)
  if (!scopes.length) return json({ error: 'scopes_required' }, 422)
  if (!uris.length || uris.length > 5) return json({ error: 'redirect_uris_required' }, 422)
  for (const uri of uris) {
    let parsed
    try { parsed = new URL(String(uri)) } catch { return json({ error: 'invalid_redirect_uri' }, 422) }
    if (!['https:', 'http:'].includes(parsed.protocol)) return json({ error: 'invalid_redirect_uri' }, 422)
    if (parsed.username || parsed.password || parsed.hash) return json({ error: 'invalid_redirect_uri' }, 422)
    if (parsed.protocol === 'http:' && !['127.0.0.1', 'localhost'].includes(parsed.hostname)) {
      return json({ error: 'invalid_redirect_uri' }, 422)
    }
  }
  const existing = await env.DB.prepare('SELECT id FROM clients WHERE id=?').bind(clientId).first()
  if (existing) return json({ error: 'client_exists' }, 409)
  await env.DB.prepare(
    'INSERT INTO clients (id,name,kind,scopes,platforms,created_at,expires_at,revoked,enabled,last_used,request_count,error_count,platform_mode) ' +
    'VALUES (?,?,?,?,?,?,NULL,0,0,NULL,0,0,?)')
    .bind(clientId, name, 'oauth', JSON.stringify(scopes), '[]', new Date().toISOString(), 'none').run()
  for (const uri of uris) {
    await env.DB.prepare('INSERT INTO oauth_redirects (client_id,uri) VALUES (?,?)').bind(clientId, String(uri)).run()
  }
  await audit(env, clientId, 'oauth.register', '', true, 'inactive until the owner enables it')
  return json({ client_id: clientId, enabled: false, platform_mode: 'none',
    note: 'owner activation required' }, 201)
}

/**
 * Independent consent. The backend cannot create a grant: only this Worker can, and only
 * after an owner authenticated here approved a transaction whose every field it re-validated
 * against its own registry.
 */
async function consentTransaction(env, params) {
  const clientId = String(params.get('client_id') || '')
  const redirect = String(params.get('redirect_uri') || '')
  const audience = String(params.get('audience') || '')
  const challenge = String(params.get('challenge') || '')
  const tx = String(params.get('tx') || '')
  const state = String(params.get('state') || '')
  const requested = String(params.get('scopes') || '').split(/\s+/).filter(Boolean)
  if (!/^[A-Za-z0-9_-]{8,64}$/.test(clientId)) return { error: 'invalid_client' }
  if (!/^[A-Za-z0-9_-]{16,64}$/.test(tx)) return { error: 'invalid_transaction' }
  if (!/^[A-Za-z0-9_-]{43,128}$/.test(challenge)) return { error: 'invalid_challenge' }
  if (!audience) return { error: 'audience_required' }
  if (state && !/^[A-Za-z0-9_.~-]{0,128}$/.test(state)) return { error: 'invalid_state' }
  const row = await env.DB.prepare('SELECT * FROM clients WHERE id=? AND revoked=0').bind(clientId).first()
  if (!row) return { error: 'unknown_client' }
  if (!row.enabled) return { error: 'oauth_client_not_activated' }
  const known = await env.DB.prepare('SELECT 1 AS hit FROM oauth_redirects WHERE client_id=? AND uri=?')
    .bind(clientId, redirect).first()
  if (!known) return { error: 'redirect_uri_mismatch' }
  const allowed = readList(row.scopes)
  if (!requested.length) return { error: 'scopes_required' }
  if (requested.some((scope) => !allowed.includes(scope))) return { error: 'scope_escalation' }
  const sensitive = requested.filter((scope) => SENSITIVE_SCOPES.includes(scope))
  return {
    transaction: {
      client_id: clientId, client_name: row.name, kind: row.kind,
      platform_mode: modeOf(row), platforms: readPlatforms(row),
      enabled: Boolean(row.enabled), redirect_uri: redirect, audience,
      challenge, tx, state, scopes: requested, sensitive,
      offline: true,
    },
  }
}

const SENSITIVE_SCOPES = ['backup.download', 'mail.send', 'data.export', 'rfq.delete',
  'rfq.publish', 'platforms.sync', 'audit.read']

function pageResponse(html, nonce, request) {
  const https = new URL(request.url).protocol === 'https:'
  return new Response(html, { status: 200, headers: consoleHeaders(nonce, https) })
}

async function consentPage(env, request) {
  const nonce = b64url(crypto.getRandomValues(new Uint8Array(16)))
  const result = await consentTransaction(env, new URL(request.url).searchParams)
  const session = await adminSession(env, request)
  return pageResponse(consentHtml(nonce, {
    authenticated: Boolean(session), csrf: session ? session.csrf : '',
    transaction: result.transaction || null, error: result.error || '',
  }), nonce, request)
}

async function formOf(request) {
  const raw = await request.text()
  return new URLSearchParams(raw || '')
}

async function ownerConsent(env, request) {
  const session = await adminSession(env, request)
  if (!session) return json({ error: 'owner_authentication_required' }, 401)
  const form = await formOf(request)
  if (!sameSecret(session.csrf, String(form.get('csrf') || ''))) {
    await audit(env, 'owner', 'oauth.consent', String(form.get('client_id') || ''), false, 'csrf_required')
    return json({ error: 'csrf_required' }, 403)
  }
  const bridge = await resolveBridgeOrigin(env)
  if (!bridge) return json({ error: 'bridge_not_configured' }, 503)
  const result = await consentTransaction(env, form)
  if (result.error) {
    await audit(env, 'owner', 'oauth.consent', String(form.get('client_id') || ''), false, result.error)
    return json({ error: result.error }, 400)
  }
  const t = result.transaction
  const decision = String(form.get('action') || '')
  if (!['approve', 'reject'].includes(decision)) return json({ error: 'invalid_decision' }, 422)
  const back = new URL(bridge + '/api/ai/oauth/consent-callback')
  back.searchParams.set('tx', t.tx)
  // The bridge checks this against the transaction it recorded, so a tampered client_id
  // cannot turn a consent for one client into a code for another.
  back.searchParams.set('client', t.client_id)
  if (t.state) back.searchParams.set('state', t.state)
  if (decision === 'reject') {
    back.searchParams.set('error', 'access_denied')
    await audit(env, 'owner', 'oauth.consent', t.client_id, true, `rejected tx=${t.tx}`)
    return Response.redirect(back.toString(), 303)
  }
  const grantId = 'g_' + b64url(crypto.getRandomValues(new Uint8Array(12)))
  const ttl = Math.max(60, Math.min(Number(env.GRANT_TTL_SECONDS || 120) || 120, 600))
  try {
    await env.DB.prepare(
      'INSERT INTO oauth_grants (id,client_id,scopes,audience,redirect_uri,challenge,tx,expires_at,used,minted,last_mint) ' +
      'VALUES (?,?,?,?,?,?,?,?,0,0,0)')
      .bind(grantId, t.client_id, JSON.stringify(t.scopes), t.audience, t.redirect_uri,
        t.challenge, t.tx, Date.now() + ttl * 1000).run()
  } catch {
    await audit(env, 'owner', 'oauth.consent', t.client_id, false, `transaction_already_decided tx=${t.tx}`)
    return json({ error: 'transaction_already_decided' }, 409)
  }
  await audit(env, 'owner', 'oauth.consent', t.client_id, true,
    `approved tx=${t.tx} scopes=${t.scopes.join(' ')} grant=${grantId}`)
  back.searchParams.set('grant', grantId)
  return Response.redirect(back.toString(), 303)
}

async function oauthIssue(env, body) {
  const clientId = String(body.client_id || '')
  const grantId = String(body.grant_id || '')
  const requested = Array.isArray(body.requested_scopes) ? body.requested_scopes : []
  if (!grantId) return json({ error: 'grant_required' }, 403)
  const row = await env.DB.prepare('SELECT * FROM clients WHERE id=? AND revoked=0').bind(clientId).first()
  if (!row) return json({ error: 'unknown_client' }, 401)
  if (!row.enabled) return json({ error: 'oauth_client_not_activated' }, 403)
  // A client that has outlived its expires_at is a dead credential, not a policy denial: 401 here
  // and on /v1/authorize, so one condition never answers two different statuses.
  if (row.expires_at && Number(row.expires_at) < Date.now()) return json({ error: 'client_expired' }, 401)
  const grant = await env.DB.prepare('SELECT * FROM oauth_grants WHERE id=? AND client_id=?').bind(grantId, clientId).first()
  if (!grant) return json({ error: 'unknown_grant' }, 403)
  if (Number(grant.expires_at) < Date.now()) return json({ error: 'grant_expired' }, 403)
  const granted = JSON.parse(grant.scopes)
  const wider = requested.filter((scope) => !granted.includes(scope))
  if (wider.length) {
    await audit(env, clientId, 'oauth.issue', '', false, 'scope_escalation:' + wider.join(','))
    return json({ error: 'scope_escalation', scopes: wider }, 403)
  }
  const claimed = await env.DB.prepare('UPDATE oauth_grants SET used=1, minted=minted+1, last_mint=? WHERE id=? AND used=0')
    .bind(Date.now(), grantId).run()
  if (!claimed.meta || claimed.meta.changes !== 1) {
    await audit(env, clientId, 'oauth.issue', '', false, 'grant_already_used')
    return json({ error: 'grant_already_used' }, 403)
  }
  const ceiling = Number(env.TOKEN_TTL_SECONDS || 3600)
  const ttl = Math.max(60, Math.min(Number(body.ttl || ceiling) || ceiling, ceiling))
  const token = await signToken(env.SIGNING_KEY, row.id, ttl, undefined, { fam: grantId })
  await audit(env, row.id, 'oauth.issue', '', true, `ttl=${ttl} fam=${grantId}`)
  return json({ access_token: token, token_type: 'Bearer', expires_in: ttl,
    client_id: row.id, platform_mode: modeOf(row) })
}

/** Refresh issuance stays inside a spent grant (family), with a hard mint budget. */
async function oauthRefresh(env, body) {
  const clientId = String(body.client_id || '')
  const fam = String(body.fam || '')
  const row = await env.DB.prepare('SELECT * FROM clients WHERE id=? AND revoked=0').bind(clientId).first()
  if (!row) return json({ error: 'unknown_client' }, 401)
  if (!row.enabled) return json({ error: 'oauth_client_not_activated' }, 403)
  const grant = await env.DB.prepare('SELECT * FROM oauth_grants WHERE id=? AND client_id=?').bind(fam, clientId).first()
  if (!grant) return json({ error: 'unknown_grant' }, 403)
  if (!grant.used) return json({ error: 'grant_not_spent' }, 403)
  const dead = await env.DB.prepare('SELECT 1 AS hit FROM revoked_families WHERE fam=?').bind(fam).first()
  if (dead) return json({ error: 'token_family_revoked' }, 403)
  // A bound on how many tokens one authorized family may ever mint: a leaked service
  // credential with a known family id cannot mint without limit, and legitimate rotation is
  // never throttled into failure.
  if (Number(grant.minted) >= 500) return json({ error: 'family_mint_limit' }, 403)
  await env.DB.prepare('UPDATE oauth_grants SET minted=minted+1, last_mint=? WHERE id=?').bind(Date.now(), fam).run()
  const ceiling = Number(env.TOKEN_TTL_SECONDS || 3600)
  const ttl = Math.max(60, Math.min(Number(body.ttl || ceiling) || ceiling, ceiling))
  const token = await signToken(env.SIGNING_KEY, row.id, ttl, undefined, { fam })
  await audit(env, row.id, 'oauth.refresh', '', true, `fam=${fam}`)
  return json({ access_token: token, token_type: 'Bearer', expires_in: ttl, client_id: row.id })
}

/** RFC 7009-shaped revocation. Always answers 200 so it never becomes a token oracle. */
async function oauthRevoke(env, body) {
  const now = Math.floor(Date.now() / 1000)
  const token = String(body.token || '')
  const fam = String(body.fam || '')
  const claims = token ? await verifyToken(env.SIGNING_KEY, token, now) : null
  if (claims) {
    await env.DB.prepare('INSERT OR REPLACE INTO revoked_tokens (jti,client_id,fam,expires_at,at) VALUES (?,?,?,?,?)')
      .bind(claims.jti, claims.clientId, claims.fam, Number(claims.exp) * 1000, new Date().toISOString()).run()
    if (body.include_family && claims.fam && claims.fam !== 'api') {
      await env.DB.prepare('INSERT OR REPLACE INTO revoked_families (fam,expires_at,at) VALUES (?,?,?)')
        .bind(claims.fam, Date.now() + 30 * 86400000, new Date().toISOString()).run()
    }
    await audit(env, claims.clientId, 'oauth.revoke', '', true,
      `jti=${claims.jti} fam=${claims.fam} family=${Boolean(body.include_family)}`)
  } else if (fam) {
    await env.DB.prepare('INSERT OR REPLACE INTO revoked_families (fam,expires_at,at) VALUES (?,?,?)')
      .bind(fam, Date.now() + 30 * 86400000, new Date().toISOString()).run()
    await audit(env, 'service', 'oauth.revoke', '', true, `fam=${fam}`)
  }
  await env.DB.prepare('DELETE FROM revoked_tokens WHERE expires_at < ?').bind(Date.now()).run()
  return json({ revoked: Boolean(claims || fam) })
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url)
    const path = url.pathname
    const method = request.method
    try {
      if (env.OWNER_TOKEN && (await setting(env, 'kill_switch')) === '1') {
        const verdict = await killSwitchVerdict(env, request)
        if (!verdict.ok) return json({ error: verdict.error }, verdict.status)
      }
      if (path === '/owner' && method === 'GET') {
        const nonce = b64url(crypto.getRandomValues(new Uint8Array(16)))
        const https = new URL(request.url).protocol === 'https:'
        return new Response(consoleHtml(nonce), { status: 200, headers: consoleHeaders(nonce, https) })
      }
      if (path === '/owner/consent' && method === 'GET') return consentPage(env, request)
      if (path === '/v1/owner/consent' && method === 'POST') return ownerConsent(env, request)
      if (path === '/v1/owner/login' && method === 'POST') return ownerLogin(env, request)
      if (path === '/v1/owner/session' && method === 'GET') {
        const session = await adminSession(env, request)
        if (!session) return json({ authenticated: false }, 200)
        return json({ authenticated: true, csrf: session.csrf,
          expires_at: Math.floor(session.expires_at / 1000) })
      }
      if (path === '/v1/owner/logout' && method === 'POST') {
        const token = cookieOf(request, ADMIN_COOKIE)
        if (token) {
          await env.DB.prepare('UPDATE admin_sessions SET revoked=1 WHERE token_hash=?')
            .bind(await sha256(token)).run()
        }
        return new Response(JSON.stringify({ signed_out: true }), {
          status: 200,
          headers: { 'content-type': 'application/json', 'cache-control': 'no-store',
            'set-cookie': ADMIN_COOKIE + '=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0' },
        })
      }
      if (path === '/health') {
        return json({ ok: true, service: 'rfq-owner-gateway', controls: await controlRow(env) })
      }
      if (path === '/v1/verify' && method === 'POST') {
        if (!(await tokenJtiReady(env))) return SCHEMA_REQUIRED()
        const { token, scope } = await bodyOf(request)
        const claims = await verifyToken(env.SIGNING_KEY, token)
        if (!claims) return json({ ok: false, error: 'invalid_token' }, 401)
        // Token- and family-level revocation is checked here exactly as in /v1/authorize: a live
        // grant must never paper over a revoked token or a revoked OAuth family.
        const dead = await tokenDead(env, claims, Math.floor(Date.now() / 1000))
        if (dead) {
          await audit(env, claims.clientId, 'verify', scope || '', false, dead)
          return json({ ok: false, error: dead }, 401)
        }
        const row = await env.DB.prepare('SELECT * FROM clients WHERE id=? AND revoked=0 AND enabled=1').bind(claims.clientId).first()
        if (!row) return json({ ok: false, error: 'revoked_or_disabled' }, 401)
        // Same authority order as /v1/authorize: an expired row is refused before its grants
        // are read, so a credential issued with expires_in_hours stops working on its own.
        if (row.expires_at && Number(row.expires_at) < Date.now()) {
          await audit(env, row.id, 'verify', scope || '', false, 'client_expired')
          return json({ ok: false, error: 'client_expired' }, 401)
        }
        const credential = await credentialProblem(env, row, claims)
        if (credential) {
          await audit(env, claims.clientId, 'verify', scope || '', false, credential)
          return json({ ok: false, error: credential }, 401)
        }
        const scopes = readList(row.scopes)
        if (scope && !scopes.includes(scope)) {
          await audit(env, claims.clientId, 'verify', scope, false, 'missing scope')
          return json({ ok: false, error: 'missing_scope', scope }, 403)
        }
        await env.DB.prepare('UPDATE clients SET last_used=? WHERE id=?').bind(new Date().toISOString(), claims.clientId).run()
        await audit(env, claims.clientId, 'verify', scope || '', true, 'ok')
        return json({ ok: true, client: { id: row.id, kind: row.kind, scopes,
          platforms: readPlatforms(row) }, exp: claims.exp })
      }
      // ---- independent sensitive-operation approvals -------------------------------
      // The backend may only *request*; the decision needs an owner session on this origin,
      // and consumption is a single UPDATE that can succeed exactly once.
      if (path === '/v1/approvals/request' && method === 'POST') {
        if (!(await serviceKeyOk(env, request))) {
          await audit(env, 'service', '/v1/approvals/request', '', false, 'service_authentication_failed')
          return json({ error: 'service_authentication_required' }, 401)
        }
        const payload = await bodyOf(request)
        const tool = String(payload.tool || '')
        const allowedTools = ['delete_rfq', 'restore_rfq', 'send_email', 'send_rfq_email',
                              'resume_email_sending', 'download_backup', 'delete_attachment',
                              'publish_rfq', 'unpublish_rfq', 'export_sensitive']
        if (!allowedTools.includes(tool)) return json({ error: 'not_a_sensitive_operation' }, 422)
        const clientId = String(payload.client_id || '')
        const row = await env.DB.prepare('SELECT id, enabled, revoked FROM clients WHERE id=?').bind(clientId).first()
        if (!row || row.revoked || !row.enabled) return json({ error: 'revoked_or_disabled' }, 403)
        const id = crypto.randomUUID()
        const ttl = Math.max(1, Math.min(Number(payload.ttl) || 900, 3600))
        const now = Date.now()
        await env.DB.prepare('INSERT INTO approvals (id, client_id, tool, target, params_hash, platform, reason, created, expires) VALUES (?,?,?,?,?,?,?,?,?)')
          .bind(id, clientId, tool, String(payload.target || ''), String(payload.params_hash || ''),
                String(payload.platform || ''), String(payload.reason || '').slice(0, 500), now, now + ttl * 1000).run()
        await audit(env, clientId, 'approval.request', tool, true, String(payload.target || ''))
        return json({ id, status: 'pending', expires_in: ttl })
      }
      if (path === '/v1/owner/approvals' && method === 'GET') {
        const auth = await adminAuth(env, request)
        if (!auth.ok) return json({ error: auth.error }, auth.status)
        const rows = await env.DB.prepare('SELECT id, client_id, tool, target, params_hash, platform, reason, created, expires, decision FROM approvals WHERE consumed=0 AND decision IS NULL ORDER BY created DESC LIMIT 50').all()
        return json({ csrf: auth.session ? auth.session.csrf : '', items: rows.results || [] })
      }
      if (path === '/v1/owner/approvals/decide' && method === 'POST') {
        const auth = await adminAuth(env, request)
        if (!auth.ok) return json({ error: auth.error }, auth.status)
        const payload = await bodyOf(request)
        const decision = String(payload.decision || '')
        if (!['approve', 'reject'].includes(decision)) return json({ error: 'decision must be approve or reject' }, 422)
        const row = await env.DB.prepare('SELECT id, expires, decision, consumed FROM approvals WHERE id=?').bind(String(payload.id || '')).first()
        if (!row) return json({ error: 'unknown_approval' }, 404)
        if (row.consumed) return json({ error: 'approval_already_consumed' }, 409)
        if (row.decision) return json({ error: 'approval_already_decided' }, 409)
        if (Number(row.expires) < Date.now()) return json({ error: 'approval_expired' }, 410)
        // Store the state the verifier checks, not the form word: 'approve' -> 'approved'.
        const stored = decision === 'approve' ? 'approved' : 'rejected'
        await env.DB.prepare('UPDATE approvals SET decision=?, decided_at=? WHERE id=? AND decision IS NULL')
          .bind(stored, Date.now(), row.id).run()
        await audit(env, 'owner', 'approval.decide', stored, true, row.id)
        return json({ id: row.id, decision: stored })
      }
      if (path === '/v1/approvals/check' && method === 'POST') {
        // Same checks as verify, without consuming: a path that cannot complete (no transport
        // yet) must not burn an approval the owner granted.
        if (!(await serviceKeyOk(env, request))) return json({ error: 'service_authentication_required' }, 401)
        const payload = await bodyOf(request)
        const row = await env.DB.prepare('SELECT * FROM approvals WHERE client_id=? AND tool=? AND target=? AND params_hash=? AND decision=? AND consumed=0 ORDER BY created LIMIT 1')
          .bind(String(payload.client_id || ''), String(payload.tool || ''), String(payload.target || ''),
                String(payload.params_hash || ''), 'approved').first()
        if (!row) return json({ allowed: false, error: 'unknown_approval' }, 403)
        if (Number(row.expires) < Date.now()) return json({ allowed: false, error: 'approval_expired' }, 410)
        const client = await env.DB.prepare('SELECT enabled, revoked FROM clients WHERE id=?').bind(row.client_id).first()
        if (!client || client.revoked || !client.enabled) return json({ allowed: false, error: 'revoked_or_disabled' }, 403)
        if (String(await setting(env, 'kill_switch')) === '1') return json({ allowed: false, error: 'kill_switch' }, 503)
        return json({ allowed: true, id: row.id })
      }
      if (path === '/v1/approvals/verify' && method === 'POST') {
        if (!(await serviceKeyOk(env, request))) return json({ error: 'service_authentication_required' }, 401)
        const payload = await bodyOf(request)
        const id = String(payload.id || '')
        // Either an explicit id, or the exact binding the operation presents. The second form
        // keeps approval ids out of tool arguments: the match is on client/tool/target/digest.
        let row = null
        if (id) {
          row = await env.DB.prepare('SELECT * FROM approvals WHERE id=?').bind(id).first()
        } else {
          row = await env.DB.prepare('SELECT * FROM approvals WHERE client_id=? AND tool=? AND target=? AND params_hash=? AND decision=? AND consumed=0 ORDER BY created LIMIT 1')
            .bind(String(payload.client_id || ''), String(payload.tool || ''), String(payload.target || ''),
                  String(payload.params_hash || ''), 'approved').first()
        }
        if (!row) return json({ allowed: false, error: 'unknown_approval' }, 403)
        if (row.decision !== 'approved') return json({ allowed: false, error: 'approval_not_granted' }, 403)
        if (Number(row.expires) < Date.now()) return json({ allowed: false, error: 'approval_expired' }, 410)
        if (row.consumed) return json({ allowed: false, error: 'approval_already_consumed' }, 409)
        if (row.client_id !== String(payload.client_id || '')) return json({ allowed: false, error: 'client_mismatch' }, 403)
        if (row.tool !== String(payload.tool || '')) return json({ allowed: false, error: 'operation_mismatch' }, 403)
        if (row.target !== String(payload.target || '')) return json({ allowed: false, error: 'target_mismatch' }, 403)
        if (row.params_hash !== String(payload.params_hash || '')) return json({ allowed: false, error: 'params_mismatch' }, 403)
        // Authority is re-read at execution: a client disabled or a kill switch armed after the
        // owner approved still blocks the operation.
        const client = await env.DB.prepare('SELECT enabled, revoked FROM clients WHERE id=?').bind(row.client_id).first()
        if (!client || client.revoked || !client.enabled) return json({ allowed: false, error: 'revoked_or_disabled' }, 403)
        if (String(await setting(env, 'kill_switch')) === '1') return json({ allowed: false, error: 'kill_switch' }, 503)
        const update = await env.DB.prepare('UPDATE approvals SET consumed=1, consumed_at=? WHERE id=? AND consumed=0').bind(Date.now(), row.id).run()
        if (!update.meta || update.meta.changes !== 1) return json({ allowed: false, error: 'approval_already_consumed' }, 409)
        await audit(env, row.client_id, 'approval.consume', row.tool, true, row.target)
        return json({ allowed: true, id })
      }
      if (path === '/v1/ratelimit' && method === 'POST') {
        if (!(await serviceKeyOk(env, request))) {
          await audit(env, 'service', '/v1/ratelimit', '', false, 'service_authentication_failed')
          return json({ error: 'service_authentication_required' }, 401)
        }
        const payload = await bodyOf(request)
        const key = String(payload.key || '').slice(0, 200)
        if (!key) return json({ error: 'key_required' }, 422)
        const win = Math.max(1, Math.min(Number(payload.window) || 60, 3600))
        const cap = Math.max(1, Math.min(Number(payload.limit) || 60, 100000))
        const now = Math.floor(Date.now() / 1000)
        const bucket = Math.floor(now / win)
        // One row per bucket, incremented atomically; the previous bucket counts at half
        // weight, which is the same sliding-window rule the backend applies locally.
        await env.DB.prepare('CREATE TABLE IF NOT EXISTS rate_limits (k TEXT NOT NULL, bucket INTEGER NOT NULL, count INTEGER NOT NULL, PRIMARY KEY (k, bucket))').run()
        await env.DB.prepare('INSERT INTO rate_limits (k, bucket, count) VALUES (?,?,1) ON CONFLICT(k,bucket) DO UPDATE SET count = count + 1').bind(key, bucket).run()
        const current = await env.DB.prepare('SELECT count FROM rate_limits WHERE k=? AND bucket=?').bind(key, bucket).first()
        const previous = await env.DB.prepare('SELECT count FROM rate_limits WHERE k=? AND bucket=?').bind(key, bucket - 1).first()
        const used = ((previous ? previous.count : 0) / 2) + (current ? current.count : 1)
        const retry = Math.max(1, win - (now % win))
        const allowed = used <= cap
        if (!allowed) await audit(env, key, '/v1/ratelimit', 'ratelimit', false, 'throttled')
        return json({ allowed, used: Math.ceil(used), limit: cap, window: win, retry_after: retry })
      }
      if (path.startsWith('/v1/oauth/') && method === 'POST' &&
          ['/v1/oauth/register', '/v1/oauth/issue', '/v1/oauth/refresh', '/v1/oauth/revoke'].includes(path)) {
        if (!(await serviceKeyOk(env, request))) {
          await audit(env, 'service', path, '', false, 'service_authentication_failed')
          return json({ error: 'service_authentication_required' }, 401)
        }
        const payload = await bodyOf(request)
        if (path === '/v1/oauth/register') return oauthRegister(env, payload)
        if (path === '/v1/oauth/issue') return oauthIssue(env, payload)
        if (path === '/v1/oauth/refresh') return oauthRefresh(env, payload)
        return oauthRevoke(env, payload)
      }
      if (path === '/v1/authorize' && method === 'POST') {
        if (!(await tokenJtiReady(env))) return SCHEMA_REQUIRED()
        if (!(await serviceKeyOk(env, request))) {
          await audit(env, 'service', 'authorize', '', false, 'service_authentication_failed')
          return json({ error: 'service_authentication_required' }, 401)
        }
        return authorize(env, await bodyOf(request))
      }
      if (path !== '/v1/recover') {
        const auth = await adminAuth(env, request)
        if (!auth.ok) return json({ error: auth.error }, auth.status)
      }

      // RC.2-D console modules (backup & recovery, server management). Every route is under
      // /v1/owner/, so it has already passed adminAuth above; the dispatcher answers null for
      // anything it does not own and the existing route table stays authoritative.
      if (path.startsWith('/v1/owner/')) {
        const handled = await handleConsoleModules(env, request, url)
        if (handled) return handled
      }

      if (path === '/v1/controls' && method === 'GET') return json({ controls: await controlRow(env) })
      if (path === '/v1/controls' && method === 'POST') {
        const { key, value } = await bodyOf(request)
        const allowed = ['kill_switch','enable_gateway','enable_mcp','enable_chatgpt','enable_hermes','enable_platforms']
        if (!allowed.includes(key) || typeof value !== 'boolean') return json({ error: 'invalid_control' }, 422)
        await env.DB.prepare('UPDATE settings SET value=? WHERE key=?').bind(value ? '1' : '0', key).run()
        await audit(env, 'owner', 'control', key, true, String(value))
        return json({ controls: await controlRow(env) })
      }
      if (path === '/v1/clients' && method === 'GET') {
        const rows = await env.DB.prepare('SELECT * FROM clients ORDER BY created_at DESC').all()
        // D1 hands back the TEXT columns verbatim; the console needs arrays.
        return json({ items: (rows.results || []).map(clientSummary) })
      }
      if (path === '/v1/clients' && method === 'POST') return issue(env, await bodyOf(request))
      if (path.startsWith('/v1/clients/') && (path.endsWith('/revoke') || path.endsWith('/enable'))) {
        const id = path.split('/')[3]
        if (path.endsWith('/revoke')) {
          const changed = await env.DB.prepare('UPDATE clients SET revoked=1 WHERE id=?').bind(id).run()
          await audit(env, 'owner', 'client.revoke', '', changed.success !== false, id)
          return json({ id, revoked: true })
        }
        const { enabled } = await bodyOf(request)
        if (typeof enabled !== 'boolean') return json({ error: 'enabled must be boolean' }, 422)
        await env.DB.prepare('UPDATE clients SET enabled=? WHERE id=?').bind(enabled ? 1 : 0, id).run()
        await audit(env, 'owner', 'client.enable', '', true, String(enabled))
        return json({ id, enabled })
      }
      if (path.startsWith('/v1/clients/') && path.endsWith('/platforms') && method === 'POST') {
        const id = path.split('/')[3]
        const { platform_mode = 'none', platforms = [] } = await bodyOf(request)
        if (!['none', 'selected', 'all'].includes(platform_mode)) return json({ error: 'unknown_platform_mode' }, 422)
        let grants = []
        for (const entry of Array.isArray(platforms) ? platforms : []) {
          const target = canonicalTarget(entry)
          if (!target) return json({ error: `unknown_platform:${entry}` }, 422)
          if (!grants.includes(target)) grants.push(target)
        }
        grants = platform_mode === 'selected' ? grants.sort() : []
        if (platform_mode === 'selected' && !grants.length) return json({ error: 'selected mode needs at least one platform' }, 422)
        const row = await env.DB.prepare('SELECT platforms, platform_mode FROM clients WHERE id=?').bind(id).first()
        if (!row) return json({ error: 'not_found' }, 404)
        await env.DB.prepare('UPDATE clients SET platforms=?, platform_mode=? WHERE id=?')
          .bind(JSON.stringify(grants), platform_mode, id).run()
        await audit(env, 'owner', 'client.platforms', '', true,
          `${id} before=${modeOf(row)}:${row.platforms} after=${platform_mode}:${JSON.stringify(grants)}`)
        return json({ id, platform_mode, platforms: grants })
      }
      if (path.startsWith('/v1/clients/') && path.endsWith('/rotate') && method === 'POST') {
        const id = path.split('/')[3]
        const row = await env.DB.prepare('SELECT id FROM clients WHERE id=? AND revoked=0').bind(id).first()
        if (!row) return json({ error: 'not_found' }, 404)
        // Rotation replaces the credential: the previous token stops working the moment the new
        // jti is stored, because /v1/verify and /v1/authorize compare the presented jti to it.
        const jti = 'j_' + b64url(crypto.getRandomValues(new Uint8Array(9)))
        await env.DB.prepare('UPDATE clients SET token_jti=? WHERE id=?').bind(jti, id).run()
        const token = await signToken(env.SIGNING_KEY, id, Number(env.TOKEN_TTL_SECONDS || 3600),
                                      undefined, { jti })
        await audit(env, 'owner', 'client.rotate', '', true, id)
        return json({ id, token, token_type: 'Bearer' })
      }
      if (path === '/v1/audit' && method === 'GET') {
        const rows = await env.DB.prepare('SELECT * FROM audit ORDER BY id DESC LIMIT 200').all()
        return json({ items: rows.results })
      }
      if (path === '/v1/recovery' && method === 'POST') {
        const code = 'rec_' + b64url(crypto.getRandomValues(new Uint8Array(18)))
        const hash = await sha256(code)
        await env.DB.prepare('INSERT INTO recovery (hash,expires_at,used) VALUES (?,?,0)').bind(hash, Date.now() + 900000).run()
        await audit(env, 'owner', 'recovery.create', '', true)
        return json({ code, expires_in_seconds: 900 })
      }
      if (path === '/v1/recover' && method === 'POST') {
        const { code } = await bodyOf(request)
        const hash = await sha256(String(code || ''))
        const row = await env.DB.prepare('SELECT * FROM recovery WHERE hash=? AND used=0').bind(hash).first()
        if (!row || row.expires_at < Date.now()) return json({ error: 'invalid_recovery_code' }, 401)
        await env.DB.prepare('UPDATE recovery SET used=1 WHERE hash=?').bind(hash).run()
        await env.DB.prepare("UPDATE settings SET value='0' WHERE key='kill_switch'").run()
        await env.DB.prepare("UPDATE settings SET value='1' WHERE key IN ('enable_gateway','enable_mcp')").run()
        await audit(env, 'owner', 'recovery.redeem', '', true)
        return json({ recovered: true, controls: await controlRow(env) })
      }
      return json({ error: 'not_found' }, 404)
    } catch (error) {
      return json({ error: 'gateway_error', detail: String(error).slice(0, 200) }, 500)
    }
  },
}
