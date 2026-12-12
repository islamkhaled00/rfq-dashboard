/**
 * Owner-controlled gateway (Cloudflare Worker + D1).
 * Control plane only: credentials, scopes, activation, kill switch, audit.
 * Commercial records stay on the engineer's server; this Worker stores no RFQ data.
 */
const enc = new TextEncoder()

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

export async function signToken(signingKey, clientId, ttlSeconds, now = Math.floor(Date.now() / 1000)) {
  const exp = now + ttlSeconds
  return `${clientId}.${exp}.${await hmac(signingKey, `${clientId}.${exp}`)}`
}

export async function verifyToken(signingKey, token, now = Math.floor(Date.now() / 1000)) {
  const parts = String(token || '').split('.')
  if (parts.length !== 3) return null
  const [clientId, exp, sig] = parts
  if (!clientId || !Number.isFinite(Number(exp)) || Number(exp) <= now) return null
  const expected = await hmac(signingKey, `${clientId}.${exp}`)
  return expected === sig ? { clientId, exp: Number(exp) } : null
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

export function modeOf(row) {
  if (['none', 'selected', 'all'].includes(row.platform_mode)) return row.platform_mode
  let declared = []
  try { declared = JSON.parse(row.platforms || '[]') } catch { declared = [] }
  return Array.isArray(declared) && declared.length ? 'selected' : 'none'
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
  const scopes = JSON.parse(row.scopes)
  return {
    id: row.id, kind: row.kind, scopes,
    platforms: JSON.parse(row.platforms || '[]'), platform_mode: modeOf(row),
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
  if (!Number.isFinite(issuedAt) || Math.abs(now - issuedAt) > 30) {
    return json({ ok: false, error: 'stale_request' }, 401)
  }
  const claims = await verifyToken(env.SIGNING_KEY, String(body.token || ''))
  if (!claims) return json({ ok: false, error: 'invalid_token' }, 401)
  const row = await env.DB.prepare('SELECT * FROM clients WHERE id=? AND revoked=0 AND enabled=1').bind(claims.clientId).first()
  if (!row) {
    await audit(env, claims.clientId, operation, scope, false, 'revoked_or_disabled')
    return json({ ok: false, error: 'revoked_or_disabled' }, 403)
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
  const token = await signToken(env.SIGNING_KEY, id, Number(env.TOKEN_TTL_SECONDS || 3600))
  const expires = expires_in_hours ? Date.now() + expires_in_hours * 3600 * 1000 : null
  await env.DB.prepare('INSERT INTO clients (id,name,kind,scopes,platforms,created_at,expires_at,revoked,enabled,last_used,request_count,error_count,platform_mode) VALUES (?,?,?,?,?,?,?,0,1,NULL,0,0,?)')
    .bind(id, name.slice(0, 60), kind, JSON.stringify(scopesList), JSON.stringify(grants), new Date().toISOString(), expires, mode).run()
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
  if (!/^[A-Za-z0-9_-]{8,64}$/.test(clientId)) return json({ error: 'invalid_client_id' }, 422)
  if (!scopes.length) return json({ error: 'scopes_required' }, 422)
  const existing = await env.DB.prepare('SELECT id FROM clients WHERE id=?').bind(clientId).first()
  if (existing) return json({ error: 'client_exists' }, 409)
  await env.DB.prepare(
    'INSERT INTO clients (id,name,kind,scopes,platforms,created_at,expires_at,revoked,enabled,last_used,request_count,error_count,platform_mode) ' +
    'VALUES (?,?,?,?,?,?,NULL,0,0,NULL,0,0,?)')
    .bind(clientId, name, 'oauth', JSON.stringify(scopes), '[]', new Date().toISOString(), 'none').run()
  await audit(env, clientId, 'oauth.register', '', true, 'inactive until the owner enables it')
  return json({ client_id: clientId, enabled: false, platform_mode: 'none',
    note: 'owner activation required' }, 201)
}

async function oauthIssue(env, body) {
  const clientId = String(body.client_id || '')
  const requested = Array.isArray(body.requested_scopes) ? body.requested_scopes : []
  const row = await env.DB.prepare('SELECT * FROM clients WHERE id=? AND revoked=0').bind(clientId).first()
  if (!row) return json({ error: 'unknown_client' }, 401)
  if (!row.enabled) {
    await audit(env, clientId, 'oauth.issue', '', false, 'oauth_client_not_activated')
    return json({ error: 'oauth_client_not_activated' }, 403)
  }
  if (row.expires_at && Number(row.expires_at) < Date.now()) return json({ error: 'client_expired' }, 403)
  const scopes = JSON.parse(row.scopes)
  if (!scopes.includes('mcp.access')) return json({ error: 'missing_scope', scope: 'mcp.access' }, 403)
  const wider = requested.filter((scope) => !scopes.includes(scope))
  if (wider.length) {
    await audit(env, clientId, 'oauth.issue', '', false, 'scope_escalation:' + wider.join(','))
    return json({ error: 'scope_escalation', scopes: wider }, 403)
  }
  const ceiling = Number(env.TOKEN_TTL_SECONDS || 3600)
  const ttl = Math.max(60, Math.min(Number(body.ttl || ceiling) || ceiling, ceiling))
  const token = await signToken(env.SIGNING_KEY, row.id, ttl)
  await audit(env, row.id, 'oauth.issue', '', true, `ttl=${ttl} scopes=${requested.join(' ')}`)
  return json({ access_token: token, token_type: 'Bearer', expires_in: ttl,
    client_id: row.id, platform_mode: modeOf(row) })
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url)
    const path = url.pathname
    const method = request.method
    try {
      if (env.OWNER_TOKEN && (await setting(env, 'kill_switch')) === '1' && !path.startsWith('/v1/owner') && !path.startsWith('/v1/recover') && !path.startsWith('/v1/recovery') && path !== '/health') {
        return json({ error: 'kill_switch_active' }, 503)
      }
      if (path === '/health') {
        return json({ ok: true, service: 'rfq-owner-gateway', controls: await controlRow(env) })
      }
      if (path === '/v1/verify' && method === 'POST') {
        const { token, scope } = await bodyOf(request)
        const claims = await verifyToken(env.SIGNING_KEY, token)
        if (!claims) return json({ ok: false, error: 'invalid_token' }, 401)
        const row = await env.DB.prepare('SELECT * FROM clients WHERE id=? AND revoked=0 AND enabled=1').bind(claims.clientId).first()
        if (!row) return json({ ok: false, error: 'revoked_or_disabled' }, 401)
        const scopes = JSON.parse(row.scopes)
        if (scope && !scopes.includes(scope)) {
          await audit(env, claims.clientId, 'verify', scope, false, 'missing scope')
          return json({ ok: false, error: 'missing_scope', scope }, 403)
        }
        await env.DB.prepare('UPDATE clients SET last_used=? WHERE id=?').bind(new Date().toISOString(), claims.clientId).run()
        await audit(env, claims.clientId, 'verify', scope || '', true, 'ok')
        return json({ ok: true, client: { id: row.id, kind: row.kind, scopes, platforms: JSON.parse(row.platforms) }, exp: claims.exp })
      }
      if ((path === '/v1/oauth/register' || path === '/v1/oauth/issue') && method === 'POST') {
        if (!(await serviceKeyOk(env, request))) {
          await audit(env, 'service', path, '', false, 'service_authentication_failed')
          return json({ error: 'service_authentication_required' }, 401)
        }
        const payload = await bodyOf(request)
        return path === '/v1/oauth/register'
          ? oauthRegister(env, payload)
          : oauthIssue(env, payload)
      }
      if (path === '/v1/authorize' && method === 'POST') {
        if (!(await serviceKeyOk(env, request))) {
          await audit(env, 'service', 'authorize', '', false, 'service_authentication_failed')
          return json({ error: 'service_authentication_required' }, 401)
        }
        return authorize(env, await bodyOf(request))
      }
      if (!owner(env, request) && path !== '/v1/recover') return json({ error: 'owner_authentication_required' }, 401)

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
        return json({ items: rows.results })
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
