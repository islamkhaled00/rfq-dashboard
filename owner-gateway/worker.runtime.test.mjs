/**
 * Runtime checks against a live `wrangler dev` D1-backed Worker.
 * The in-process unit test (worker.test.mjs) cannot prove the deployed runtime binds D1,
 * so this suite talks HTTP to the real local runtime and never mocks the binding.
 *
 *   OWNER_TOKEN=... SIGNING_KEY=... node --test worker.runtime.test.mjs [BASE]
 */
import test from 'node:test'
import assert from 'node:assert/strict'

const BASE = process.env.RFQ_WORKER_BASE || process.argv[2] || 'http://127.0.0.1:8799'
const OWNER = process.env.OWNER_TOKEN || ''
const OWNER_HEADERS = { authorization: `Bearer ${OWNER}`, 'content-type': 'application/json' }

async function call(path, { method = 'GET', body, headers = {}, token } = {}) {
  const auth = token ? { authorization: `Bearer ${token}` } : headers
  const response = await fetch(BASE + path, {
    method,
    headers: { 'content-type': 'application/json', ...auth },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const text = await response.text()
  let json = null
  try { json = JSON.parse(text) } catch { /* non-json */ }
  return { status: response.status, json, text }
}

test('runtime is reachable and reports real controls from D1', async () => {
  const health = await call('/health')
  assert.equal(health.status, 200)
  assert.equal(health.json.service, 'rfq-owner-gateway')
  assert.equal(typeof health.json.controls.kill_switch, 'boolean')
  assert.equal(health.json.controls.kill_switch, false)
})

test('owner authentication fails closed', async () => {
  assert.equal((await call('/v1/clients')).status, 401)
  assert.equal((await call('/v1/clients', { headers: { authorization: 'Bearer wrong' } })).status, 401)
  assert.equal((await call('/v1/controls', { headers: { authorization: OWNER } })).status, 401)
  const owner = await call('/v1/clients', { headers: OWNER_HEADERS })
  assert.equal(owner.status, 200)
  assert.ok(Array.isArray(owner.json.items))
})

test('issued credentials verify, enforce scopes, and stop after revoke', async () => {
  const created = await call('/v1/clients', {
    method: 'POST', headers: OWNER_HEADERS,
    body: { name: 'runtime probe', kind: 'chatgpt', scopes: ['rfq.read'], platforms: [] },
  })
  assert.equal(created.status, 201)
  const { id, token } = created.json
  assert.equal(typeof token, 'string')

  const ok = await call('/v1/verify', { method: 'POST', body: { token, scope: 'rfq.read' } })
  assert.equal(ok.status, 200)
  assert.equal(ok.json.ok, true)
  assert.equal(ok.json.client.id, id)

  const denied = await call('/v1/verify', { method: 'POST', body: { token, scope: 'rfq.delete' } })
  assert.equal(denied.status, 403)
  assert.equal(denied.json.error, 'missing_scope')

  const forged = await call('/v1/verify', { method: 'POST', body: { token: token.replace(/\.[^.]+$/, '.AAAA') } })
  assert.equal(forged.status, 401)
  assert.equal(forged.json.error, 'invalid_token')

  const revoked = await call(`/v1/clients/${id}/revoke`, { method: 'POST', headers: OWNER_HEADERS })
  assert.equal(revoked.status, 200)
  const after = await call('/v1/verify', { method: 'POST', body: { token } })
  assert.equal(after.status, 401)
  assert.equal(after.json.error, 'revoked_or_disabled')
})

test('kill switch blocks the data plane, keeps health, and recovery restores it', async () => {
  const issued = await call('/v1/recovery', { method: 'POST', headers: OWNER_HEADERS })
  assert.equal(issued.status, 200)
  const code = issued.json.code
  assert.match(code, /^rec_/)

  const on = await call('/v1/controls', { method: 'POST', headers: OWNER_HEADERS, body: { key: 'kill_switch', value: true } })
  assert.equal(on.status, 200)
  assert.equal(on.json.controls.kill_switch, true)

  const blocked = await call('/v1/verify', { method: 'POST', body: { token: 'x.y.z' } })
  assert.equal(blocked.status, 503)
  assert.equal(blocked.json.error, 'kill_switch_active')
  // The owner keeps control of his own gateway: /v1/clients* is part of the owner surface, so
  // the console can still list and revoke clients while the switch is on (README "Kill switch";
  // test_28 drives the same sequence through the console). The switch stops ordinary client
  // operations, not owner administration.
  assert.equal((await call('/v1/clients', { headers: OWNER_HEADERS })).status, 200)
  assert.equal((await call('/health')).status, 200)

  const recovered = await call('/v1/recover', { method: 'POST', body: { code } })
  assert.equal(recovered.status, 200)
  assert.equal(recovered.json.recovered, true)
  assert.equal(recovered.json.controls.kill_switch, false)
  const replay = await call('/v1/recover', { method: 'POST', body: { code } })
  assert.equal(replay.status, 401)
  assert.equal(replay.json.error, 'invalid_recovery_code')
})

test('every decision is audited in D1', async () => {
  const audit = await call('/v1/audit', { headers: OWNER_HEADERS })
  assert.equal(audit.status, 200)
  const actions = new Set(audit.json.items.map((row) => row.action))
  for (const action of ['client.create', 'verify', 'client.revoke', 'control', 'recovery.create', 'recovery.redeem']) {
    assert.ok(actions.has(action), `missing audit action ${action}: ${[...actions].join(',')}`)
  }
  const denied = audit.json.items.find((row) => row.action === 'verify' && row.ok === 0)
  assert.ok(denied, 'the missing_scope refusal was not audited')
})
