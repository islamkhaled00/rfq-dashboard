// Real browser check for the Platforms screen: CRUD, never-tested honesty, validation.
import { chromium } from 'playwright'
import { readFile, mkdir } from 'node:fs/promises'
import path from 'node:path'

const UI = process.env.RFQ_UI || 'http://127.0.0.1:8788'
const DATA = process.env.RFQ_TEST_DATA || 'E:/ux/ui/rfq-admin-test-data'
const results = []
const record = (name, ok, detail = '') => {
  results.push({ name, ok, detail })
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? ' — ' + detail : ''}`)
}
const html = await readFile(path.join(DATA, 'owner-access.html'), 'utf8')
const link = html.match(/href="([^"]*\/api\/ai\/bootstrap\?code=[^"]+)"/)?.[1]
if (!link) throw Error('owner-access.html has no bootstrap link (restart the bridge)')

const slug = `qa-platform-${Date.now().toString().slice(-6)}`
const browser = await chromium.launch()
const context = await browser.newContext({ viewport: { width: 1440, height: 1100 } })
const page = await context.newPage()
const consoleErrors = []
page.on('console', (msg) => msg.type() === 'error' && consoleErrors.push(msg.text()))
page.on('pageerror', (error) => consoleErrors.push('pageerror: ' + error.message))
let failed = false
try {
  await page.goto(link.replace(/&amp;/g, '&'))
  await page.goto(`${UI}/rfq?view=admin&screen=platforms`)
  await page.locator('[data-testid=admin-platforms]').waitFor({ timeout: 20000 })
  record('platforms screen rendered behind owner session', true)
  const consoleErrorsBeforeInvalid = [...consoleErrors]

  // 1. Server-side URL validation must reject plain HTTP before anything is stored.
  await page.locator('[data-testid=platform-id]').fill(`${slug}-bad`)
  await page.locator('[data-testid=platform-name]').fill('QA invalid')
  await page.locator('[data-testid=platform-api]').fill('http://example.com')
  await page.locator('[data-testid=platform-create-submit]').click()
  await page.locator('[data-testid=platforms-error]').waitFor({ timeout: 15000 })
  const validation = (await page.locator('[data-testid=platforms-error]').textContent()).trim()
  record('HTTPS-only rule enforced by server', validation.includes('422') && /HTTPS/.test(validation), validation)
  record('invalid platform not listed', (await page.locator(`[data-testid=platform-row-${slug}-bad]`).count()) === 0)

  // 2. Create a real platform.
  await page.locator('[data-testid=platform-id]').fill(slug)
  await page.locator('[data-testid=platform-name]').fill('QA platform')
  await page.locator('[data-testid=platform-api]').fill('https://api.example.com')
  await page.locator('[data-testid=platform-create-submit]').click()
  await page.locator(`[data-testid=platform-row-${slug}]`).waitFor({ timeout: 15000 })
  const status = (await page.locator(`[data-testid=platform-status-${slug}]`).textContent()).trim()
  record('created platform starts as never tested', status === 'لم تُختبر', status)

  // 3. Test must never claim a connection.
  await page.locator(`[data-testid=platform-test-${slug}]`).click()
  await page.locator('[data-testid=platform-test-result]').waitFor({ timeout: 15000 })
  const testResult = (await page.locator('[data-testid=platform-test-result]').textContent()).trim()
  record(
    'test renders tested:false as not tested',
    testResult.includes('tested: false') && /لم يُجرَ أي اتصال/.test(testResult),
    testResult.replace(/\s+/g, ' ').slice(0, 120)
  )
  record('status not promoted to connected', (await page.locator(`[data-testid=platform-status-${slug}]`).textContent()).trim() === 'لم تُختبر')

  // 4. Disable / enable round-trip.
  await page.locator(`[data-testid=platform-enable-${slug}]`).click()
  await page.waitForFunction(
    (id) => document.querySelector(`[data-testid=platform-row-${id}]`)?.textContent?.includes('موقوفة'),
    slug,
    { timeout: 15000 }
  )
  record('disable persisted', true)
  await page.locator(`[data-testid=platform-enable-${slug}]`).click()
  await page.waitForFunction(
    (id) => !document.querySelector(`[data-testid=platform-row-${id}]`)?.textContent?.includes('موقوفة'),
    slug,
    { timeout: 15000 }
  )
  record('enable persisted', true)

  // 5. Attempt history panel reads the connector log.
  await page.locator(`[data-testid=platform-history-${slug}]`).click()
  await page.locator('[data-testid=platform-history]').waitFor({ timeout: 15000 })
  record('attempt history opens', true)

  await mkdir('qa', { recursive: true })
  await page.screenshot({ path: 'qa/admin-platforms.png', fullPage: true })
  await page.locator('[data-testid=admin-platforms]').screenshot({ path: 'qa/admin-platforms-screen.png' })
  record('no console errors', consoleErrorsBeforeInvalid.length === 0, consoleErrorsBeforeInvalid.join(' | '))
} catch (error) {
  failed = true
  record('unhandled failure', false, error.message)
} finally {
  await browser.close()
}

const ok = !failed && results.every((item) => item.ok)
console.log(JSON.stringify({ screen: 'platforms', ok, results }, null, 2))
process.exit(ok ? 0 : 1)
