// Real browser check for the owner Control Center screen.
// Runs against a live bridge (8798) and a live UI (8788); no mocks.
import { chromium } from 'playwright'
import { readFile, mkdir } from 'node:fs/promises'
import path from 'node:path'

const UI = process.env.RFQ_UI || 'http://127.0.0.1:8788'
const BRIDGE = process.env.RFQ_BRIDGE || 'http://127.0.0.1:8798'
const DATA = process.env.RFQ_TEST_DATA || 'E:/ux/ui/rfq-admin-test-data'
const CONTROLS = [
  'kill_switch',
  'enable_crm',
  'enable_gateway',
  'enable_mcp',
  'enable_publish',
  'enable_create',
  'enable_edit',
  'enable_delete',
  'enable_email',
  'enable_sync',
  'enable_platforms',
  'enable_chatgpt',
  'enable_hermes',
]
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
const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } })
const page = await context.newPage()
const consoleErrors = []
page.on('console', (msg) => {
  if (msg.type() === 'error') consoleErrors.push(msg.text())
})
page.on('pageerror', (error) => consoleErrors.push('pageerror: ' + error.message))

let failed = false
try {
  // 1. Real owner session through the single-use bootstrap link.
  await page.goto(await bootstrapLink())
  await page.waitForLoadState('domcontentloaded')
  const cookies = await context.cookies()
  record(
    'owner cookie issued by bootstrap',
    cookies.some((cookie) => cookie.name === 'rfq_owner' && cookie.path === '/api/ai'),
    cookies.map((cookie) => `${cookie.name}@${cookie.path}`).join(',')
  )

  // 2. Admin screen loads behind the owner session.
  await page.goto(`${UI}/rfq?view=admin&screen=control-center`)
  const gate = page.locator('[data-testid=admin-gate]')
  await page.locator('[data-testid=admin-control-center]').waitFor({ timeout: 20000 })
  record('admin console rendered (no gate)', !(await gate.count()))

  // 3. All thirteen real keys are present.
  const rows = page.locator('[data-testid^=control-row-]')
  await rows.first().waitFor({ timeout: 10000 })
  const ids = await page.$$eval('[data-testid^=control-row-]', (nodes) =>
    nodes.map((node) => node.getAttribute('data-testid').replace('control-row-', ''))
  )
  const missing = CONTROLS.filter((key) => !ids.includes(key))
  record('all 13 controls listed', missing.length === 0, missing.length ? 'missing: ' + missing.join(',') : `${ids.length} rows`)

  // 4. Server truth is what the screen shows (no optimistic UI).
  const apiState = async () => {
    const response = await context.request.get(`${BRIDGE}/api/ai/controls`)
    if (!response.ok()) throw Error('GET /controls ' + response.status())
    return (await response.json()).controls
  }
  const before = await apiState()
  const stateText = page.locator('[data-testid=control-state-enable_crm]')
  const shownBefore = (await stateText.textContent()).trim()
  const expectedBefore = before.enable_crm ? 'مفعّل' : 'موقوف'
  record('screen matches server for enable_crm', shownBefore === expectedBefore, `screen="${shownBefore}" server=${before.enable_crm}`)

  const uiStates = await page.$$eval('[data-testid^=control-state-]', (nodes) =>
    Object.fromEntries(
      nodes.map((node) => [
        node.getAttribute('data-testid').replace('control-state-', ''),
        node.textContent.trim(),
      ])
    )
  )
  const rendered = await apiState()
  const mismatched = CONTROLS.filter(
    (key) => (rendered[key] ? 'مفعّل' : 'موقوف') !== uiStates[key]
  )
  record(
    'all 13 rendered states match server',
    mismatched.length === 0,
    mismatched.length ? JSON.stringify(uiStates) : 'all true/false labels match'
  )

  // 5. Write a real toggle, then prove persistence with a full reload.
  await page.locator('[data-testid=control-switch-enable_crm]').click()
  await page.locator('[data-testid=control-notice]').waitFor({ timeout: 15000 })
  const afterWrite = await apiState()
  record('POST /controls persisted enable_crm=' + String(!before.enable_crm), afterWrite.enable_crm === !before.enable_crm)

  await page.reload()
  await page.locator('[data-testid=admin-control-center]').waitFor({ timeout: 20000 })
  const afterReload = (await stateText.textContent()).trim()
  record('toggle survives reload', afterReload !== shownBefore, `now="${afterReload}"`)

  // 6. Kill switch banner reflects real state, and is restored.
  await page.locator('[data-testid=control-switch-kill_switch]').click()
  await page.locator('[data-testid=control-kill-banner]').waitFor({ timeout: 15000 })
  record('kill switch banner appears when on', true)
  await page.locator('[data-testid=control-switch-kill_switch]').click()
  await page.locator('[data-testid=control-kill-banner]').waitFor({ state: 'detached', timeout: 15000 })
  const restored = await apiState()
  record('kill switch restored off', restored.kill_switch === false)

  // 7. Restore the control we flipped first.
  if ((await apiState()).enable_crm !== before.enable_crm) {
    await page.locator('[data-testid=control-switch-enable_crm]').click()
    await page.locator('[data-testid=control-notice]').waitFor({ timeout: 15000 })
  }
  record('enable_crm restored to original', (await apiState()).enable_crm === before.enable_crm)

  // 8. Failure surface: a broken service must show a real error, not a silent pass.
  const consoleErrorsBeforeFailure = [...consoleErrors]
  await page.route('**/api/ai/controls', (route) =>
    route.fulfill({ status: 503, contentType: 'application/json', body: '{"error":"forced failure"}' })
  )
  await page.locator('[data-testid=control-refresh]').click()
  await page.locator('[data-testid=control-error]').waitFor({ timeout: 15000 })
  const errorText = (await page.locator('[data-testid=control-error]').textContent()).trim()
  record('server error shown verbatim', errorText.includes('503') && errorText.includes('forced failure'), errorText)
  await page.unroute('**/api/ai/controls')

  await mkdir('qa', { recursive: true })
  await page.unrouteAll({ behavior: 'ignoreErrors' })
  await page.reload()
  await page.locator('[data-testid=admin-control-center]').waitFor({ timeout: 20000 })
  await page.screenshot({ path: 'qa/admin-control-center.png', fullPage: true })
  await page
    .locator('[data-testid=admin-control-center]')
    .screenshot({ path: 'qa/admin-control-center-screen.png' })
  record('no console errors', consoleErrorsBeforeFailure.length === 0, consoleErrorsBeforeFailure.join(' | '))
} catch (error) {
  failed = true
  record('unhandled failure', false, error.message)
} finally {
  await browser.close()
}

const ok = !failed && results.every((item) => item.ok)
console.log(JSON.stringify({ screen: 'control-center', ok, results }, null, 2))
process.exit(ok ? 0 : 1)
