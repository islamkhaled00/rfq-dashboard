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

async function issue(env, payload) {
  const { name, kind = 'chatgpt', scopes = [], platforms = [], expires_in_hours = null, rate_limit = 120 } = payload
  const scopesList = Array.isArray(scopes) ? scopes : []
  if (!name || typeof name !== 'string' || !scopesList.length) return json({ error: 'name and scopes are required' }, 422)
  if (!Array.isArray(platforms)) return json({ error: 'platforms must be an array' }, 422)
  const id = 'cli_' + b64url(crypto.getRandomValues(new Uint8Array(9)))
  const token = await signToken(env.SIGNING_KEY, id, Number(env.TOKEN_TTL_SECONDS || 3600))
  const expires = expires_in_hours ? Date.now() + expires_in_hours * 3600 * 1000 : null
  await env.DB.prepare('INSERT INTO clients VALUES (?,?,?,?,?,?,?,0,1,NULL,0,0)')
    .bind(id, name.slice(0, 60), kind, JSON.stringify(scopesList), JSON.stringify(platforms), new Date().toISOString(), expires).run()
  await audit(env, id, 'client.create', '', true, kind)
  return json({ id, token, token_type: 'Bearer', kind, scopes: scopesList, platforms, expires_at: expires, rate_limit }, 201)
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
