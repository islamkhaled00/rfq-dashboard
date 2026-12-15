import test from 'node:test'
import assert from 'node:assert/strict'
import { DatabaseSync } from 'node:sqlite'
import worker, { signToken, verifyToken } from './worker.js'
import { readFileSync, readdirSync } from 'node:fs'

class D1 {
  constructor() {
    this.db = new DatabaseSync(':memory:')
    this.db.exec(readFileSync(new URL('./schema.sql', import.meta.url), 'utf8'))
    // A deployed database is schema.sql plus the versioned migrations; without this the shim
    // misses columns (token_jti) that every real installation has.
    for (const file of readdirSync(new URL('./migrations', import.meta.url)).sort()) {
      if (file.endsWith('.sql')) this.db.exec(readFileSync(new URL('./migrations/' + file, import.meta.url), 'utf8'))
    }
  }
  prepare(sql) {
    const db = this.db
    const wrap = (args) => ({
      first: async () => db.prepare(sql).get(...args),
      all: async () => ({ results: db.prepare(sql).all(...args) }),
      run: async () => { db.prepare(sql).run(...args); return { success: true } },
    })
    return { bind: (...args) => wrap(args), ...wrap([]) }
  }
}

const env = () => ({ DB: new D1(), OWNER_TOKEN: 'owner-secret', SIGNING_KEY: 'signing-key', TOKEN_TTL_SECONDS: '60' })
const call = (e, path, init = {}) => worker.fetch(new Request('https://gw.test' + path, init), e)
const owner = { authorization: 'Bearer owner-secret', 'content-type': 'application/json' }

test('health and owner authentication', async () => {
  const e = env()
  assert.equal((await call(e, '/health')).status, 200)
  assert.equal((await call(e, '/v1/clients')).status, 401)
})

test('issue, verify, scope enforcement, revoke', async () => {
  const e = env()
  const issued = await call(e, '/v1/clients', { method: 'POST', headers: owner, body: JSON.stringify({ name: 'chatgpt', scopes: ['rfq.read'], kind: 'chatgpt' }) })
  assert.equal(issued.status, 201)
  const { id, token } = await issued.json()
  assert.ok(await verifyToken('signing-key', token))
  const ok = await call(e, '/v1/verify', { method: 'POST', body: JSON.stringify({ token, scope: 'rfq.read' }) })
  assert.equal(ok.status, 200)
  const denied = await call(e, '/v1/verify', { method: 'POST', body: JSON.stringify({ token, scope: 'rfq.publish' }) })
  assert.equal(denied.status, 403)
  await call(e, `/v1/clients/${id}/revoke`, { method: 'POST', headers: owner, body: '{}' })
  const after = await call(e, '/v1/verify', { method: 'POST', body: JSON.stringify({ token, scope: 'rfq.read' }) })
  assert.equal(after.status, 401)
})

test('kill switch blocks the data plane but not owner recovery', async () => {
  const e = env()
  const issued = await (await call(e, '/v1/clients', { method: 'POST', headers: owner, body: JSON.stringify({ name: 'hermes', scopes: ['rfq.read'], kind: 'hermes' }) })).json()
  await call(e, '/v1/controls', { method: 'POST', headers: owner, body: JSON.stringify({ key: 'kill_switch', value: true }) })
  const blocked = await call(e, '/v1/verify', { method: 'POST', body: JSON.stringify({ token: issued.token, scope: 'rfq.read' }) })
  assert.equal(blocked.status, 503)
  const created = await call(e, '/v1/recovery', { method: 'POST', headers: owner, body: '{}' })
  assert.equal(created.status, 200, await created.clone().text())
  const code = (await created.json()).code
  const recovered = await call(e, '/v1/recover', { method: 'POST', body: JSON.stringify({ code }) })
  assert.equal(recovered.status, 200)
  assert.equal((await recovered.json()).controls.kill_switch, false)
  const again = await call(e, '/v1/recover', { method: 'POST', body: JSON.stringify({ code }) })
  assert.equal(again.status, 401)
  const fresh = await (await call(e, '/v1/clients', { method: 'POST', headers: owner, body: JSON.stringify({ name: 'hermes2', scopes: ['rfq.read'], kind: 'hermes' }) })).json()
  const allowed = await call(e, '/v1/verify', { method: 'POST', body: JSON.stringify({ token: fresh.token, scope: 'rfq.read' }) })
  assert.equal(allowed.status, 200)
})

test('tokens expire and signatures are checked', async () => {
  const expired = await signToken('signing-key', 'cli_x', -1)
  assert.equal(await verifyToken('signing-key', expired), null)
  const good = await signToken('signing-key', 'cli_x', 60)
  assert.equal(await verifyToken('other-key', good), null)
  assert.ok(await verifyToken('signing-key', good))
})
