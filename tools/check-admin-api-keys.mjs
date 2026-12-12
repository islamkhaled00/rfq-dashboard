// Real browser check for the owner API keys screen (live bridge on 8798).
import { chromium } from 'playwright'
import { readFile, mkdir } from 'node:fs/promises'
import path from 'node:path'

const UI = process.env.RFQ_UI || 'http://127.0.0.1:8788'
const BRIDGE = process.env.RFQ_BRIDGE || 'http://127.0.0.1:8798'
const DATA = process.env.RFQ_TEST_DATA || 'E:/ux/ui/rfq-admin-test-data'
const results = []
function record(name, ok, detail = '') {
  results.push({ name, ok, detail })
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? ' — ' + detail : ''}`)
}

async function bootstrapLink() {
  const html = await readFile(path.join(DATA, 'owner-access.html'), 'utf8')
  const match = html.match(/href="([^"]*\/api\/ai\/bootstrap\?code=[^"]+)"/)
  if (!match) throw Error('owner-access.html has no bootstrap link (restart the bridge)')
  return match[1].replace(/&amp;/g, '&')
}

const browser = await chromium.launch()
const context = await browser.newContext({ viewport: { width: 1440, height: 1100 } })
const page = await context.newPage()
const consoleErrors = []
page.on('console', (msg) => {
  if (msg.type() === 'error') consoleErrors.push(msg.text())
})
page.on('pageerror', (error) => consoleErrors.push('pageerror: ' + error.message))

const clients = async () => {
  const response = await context.request.get(`${BRIDGE}/api/ai/clients`)
  if (!response.ok()) throw Error('GET /clients ' + response.status())
  return (await response.json()).items
}

let failed = false
let createdId = ''
try {
  await page.goto(await bootstrapLink())
  await page.goto(`${UI}/rfq?view=admin&screen=api-keys`)
  await page.locator('[data-testid=admin-api-keys]').waitFor({ timeout: 20000 })
  record('api keys screen rendered behind owner session', true)

  // 1. Scopes come from the server, not a hardcoded list.
  await page.locator('[data-testid^=keys-scope-]').first().waitFor({ timeout: 15000 })
  const scopeCount = await page.locator('[data-testid^=keys-scope-]').count()
  record('scopes loaded from GET /clients', scopeCount >= 10, `${scopeCount} scopes`)

  // 2. Create a real client with the exact six-key payload the route requires.
  const name = `QA temp ${Date.now()}`
  await page.locator('[data-testid=keys-name]').fill(name)
  await page.locator('[data-testid=keys-expiry]').fill('2')
  await page.locator('[data-testid=keys-rate]').fill('60')
  await page.locator('[data-testid=keys-create-submit]').click()
  await page.locator('[data-testid=keys-secret]').waitFor({ timeout: 15000 })
  const firstToken = (await page.locator('[data-testid=keys-secret-value]').textContent()).trim()
  const list = await clients()
  const created = list.find((item) => item.name === name)
  createdId = created?.id ?? ''
  record(
    'client created with kind/limits/expiry',
    !!created &&
      created.kind === 'engineer' &&
      created.rate_limit === 60 &&
      created.enabled === true &&
      created.scopes.includes('mcp.access') &&
      !!created.expires_at,
    created ? `id=${created.id} kind=${created.kind} limit=${created.rate_limit}` : 'not found'
  )
  record('one-time secret shown after create', firstToken.length >= 32, `${firstToken.length} chars`)

  // 2b. Default-deny: the form's default mode is `none`, and the server stores it.
  record(
    'new client defaults to platform_mode=none',
    created?.platform_mode === 'none' && (created?.platforms ?? []).length === 0,
    `mode=${created?.platform_mode} platforms=${JSON.stringify(created?.platforms)}`
  )

  // 2c. The per-row editor is the owner-only grant path; `all` must persist.
  await page.locator(`[data-testid=keys-grant-${createdId}]`).click()
  await page.locator(`[data-testid=keys-grant-mode-all-${createdId}]`).check()
  await page.locator(`[data-testid=keys-grant-save-${createdId}]`).click()
  await page.waitForFunction(
    (id) =>
      document
        .querySelector(`[data-testid=keys-mode-badge-${id}]`)
        ?.textContent?.includes('all'),
    createdId,
    { timeout: 15000 }
  )
  const granted = (await clients()).find((item) => item.id === createdId)
  record(
    'per-row grant to all platforms persisted',
    granted?.platform_mode === 'all',
    `mode=${granted?.platform_mode}`
  )

  // 3. Rotate issues a different secret and marks the row.
  await page.locator(`[data-testid=keys-rotate-${createdId}]`).click()
  await page.locator('[data-testid=keys-secret]').waitFor({ timeout: 15000 })
  await page.waitForFunction(
    (previous) =>
      document.querySelector('[data-testid=keys-secret-value]')?.textContent?.trim() !== previous,
    firstToken,
    { timeout: 15000 }
  )
  const secondToken = (await page.locator('[data-testid=keys-secret-value]').textContent()).trim()
  const rotated = (await clients()).find((item) => item.id === createdId)
  record('rotate replaced the secret', secondToken !== firstToken && !!rotated?.rotated_at)

  // 4. Disable then enable through the real endpoints.
  await page.locator(`[data-testid=keys-row-${createdId}] button:has-text("إيقاف")`).click()
  await page.waitForFunction(
    (id) => document.querySelector(`[data-testid=keys-row-${id}]`)?.textContent?.includes('موقوف'),
    createdId,
    { timeout: 15000 }
  )
  record('disable persisted', (await clients()).find((item) => item.id === createdId)?.enabled === false)

  await page.locator(`[data-testid=keys-row-${createdId}] button:has-text("تمكين")`).click()
  await page.waitForFunction(
    (id) => document.querySelector(`[data-testid=keys-row-${id}]`)?.textContent?.includes('ممكن'),
    createdId,
    { timeout: 15000 }
  )
  record('enable persisted', (await clients()).find((item) => item.id === createdId)?.enabled === true)

  // 5. Revoke behind its confirmation dialog, then confirm on the server.
  await page.locator(`[data-testid=keys-revoke-${createdId}]`).click()
  await page.locator('[data-testid=keys-revoke-confirm]').click()
  await page.waitForFunction(
    (id) => document.querySelector(`[data-testid=keys-row-${id}]`)?.textContent?.includes('مُبطل'),
    createdId,
    { timeout: 15000 }
  )
  const revoked = (await clients()).find((item) => item.id === createdId)
  record('revoke persisted (soft, row kept)', revoked?.revoked === true)

  // 6. Usage card renders from GET /usage.
  record('usage panel present', (await page.locator('[data-testid=keys-usage]').count()) === 1)

  await mkdir('qa', { recursive: true })
  await page.screenshot({ path: 'qa/admin-api-keys.png', fullPage: true })
  await page
    .locator('[data-testid=admin-api-keys]')
    .screenshot({ path: 'qa/admin-api-keys-screen.png' })
  record('no console errors', consoleErrors.length === 0, consoleErrors.join(' | '))
} catch (error) {
  failed = true
  record('unhandled failure', false, error.message)
} finally {
  await browser.close()
}

const ok = !failed && results.every((item) => item.ok)
console.log(JSON.stringify({ screen: 'api-keys', ok, results }, null, 2))
process.exit(ok ? 0 : 1)
