// Real browser check for the Integrations screen: state machine from evidence only.
import { chromium } from 'playwright'
import { readFile, mkdir } from 'node:fs/promises'
import path from 'node:path'

const UI = process.env.RFQ_UI || 'http://127.0.0.1:8788'
const BRIDGE = process.env.RFQ_BRIDGE || 'http://127.0.0.1:8798'
const DATA = process.env.RFQ_TEST_DATA || 'E:/ux/ui/rfq-admin-test-data'
const results = []
const record = (name, ok, detail = '') => {
  results.push({ name, ok, detail })
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? ' — ' + detail : ''}`)
}
const html = await readFile(path.join(DATA, 'owner-access.html'), 'utf8')
const link = html.match(/href="([^"]*\/api\/ai\/bootstrap\?code=[^"]+)"/)?.[1]
if (!link) throw Error('owner-access.html has no bootstrap link (restart the bridge)')

const browser = await chromium.launch()
const context = await browser.newContext({ viewport: { width: 1440, height: 1100 } })
const page = await context.newPage()
const consoleErrors = []
page.on('console', (msg) => msg.type() === 'error' && consoleErrors.push(msg.text()))
page.on('pageerror', (error) => consoleErrors.push('pageerror: ' + error.message))
let failed = false
let createdId = ''
try {
  await page.goto(link.replace(/&amp;/g, '&'))
  await page.goto(`${UI}/rfq?view=admin&screen=integrations`)
  await page.locator('[data-testid=admin-integrations]').waitFor({ timeout: 20000 })
  record('integrations screen rendered behind owner session', true)

  const stateOf = async (kind) =>
    (await page.locator(`[data-testid=integration-state-${kind}]`).textContent()).trim()
  record('three integration surfaces listed', (await page.locator('[data-testid^=integration-card-]').count()) === 3)
  record('no client → disconnected', (await stateOf('hermes')) === 'غير متصل', await stateOf('hermes'))

  // Tool registry must match the server's own OpenAPI document.
  const spec = await (await context.request.get(`${BRIDGE}/api/ai/openapi`)).json()
  const declared = spec['x-mcp-tools'].length
  const rendered = await page.locator('[data-testid=integration-tool]').count()
  record(
    'tool registry loaded from /openapi',
    declared >= 30 && rendered === declared,
    `declared=${declared} rendered=${rendered}`
  )

  // A real Hermes client exists but has no successful request yet.
  const create = await context.request.post(`${BRIDGE}/api/ai/clients`, {
    headers: {
      'Content-Type': 'application/json',
      'X-RFQ-Review': '1',
      Origin: 'http://127.0.0.1:8788',
    },
    data: {
      name: `QA hermes ${Date.now()}`,
      scopes: ['mcp.access', 'rfq.read'],
      platforms: [],
      expires_in_hours: 2,
      kind: 'hermes',
      rate_limit: 60,
    },
  })
  const created = await create.json()
  createdId = created.id ?? ''
  record('hermes client created for state test', create.ok() && !!createdId, createdId)

  await page.locator('[data-testid=integrations-refresh]').click()
  await page.waitForFunction(
    () =>
      document.querySelector('[data-testid=integration-state-hermes]')?.textContent?.includes('بانتظار'),
    undefined,
    { timeout: 15000 }
  )
  record('client without evidence → authorization required', true, await stateOf('hermes'))
  record('other surfaces stay disconnected', (await stateOf('chatgpt')) === 'غير متصل')

  await mkdir('qa', { recursive: true })
  await page.screenshot({ path: 'qa/admin-integrations.png', fullPage: true })
  await page.locator('[data-testid=admin-integrations]').screenshot({ path: 'qa/admin-integrations-screen.png' })
  record('no console errors', consoleErrors.length === 0, consoleErrors.join(' | '))
} catch (error) {
  failed = true
  record('unhandled failure', false, error.message)
} finally {
  if (createdId) {
    await context.request
      .post(`${BRIDGE}/api/ai/clients/${createdId}/revoke`, {
        headers: {
          'Content-Type': 'application/json',
          'X-RFQ-Review': '1',
          Origin: 'http://127.0.0.1:8788',
        },
        data: {},
      })
      .catch(() => {})
  }
  await browser.close()
}

const ok = !failed && results.every((item) => item.ok)
console.log(JSON.stringify({ screen: 'integrations', ok, results }, null, 2))
process.exit(ok ? 0 : 1)
