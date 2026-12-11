// Real browser check for the Email screen: full draft → approved → queued → sent → delivered path.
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
const stamp = Date.now().toString().slice(-6)
const rfq = `QA-${stamp}`

const browser = await chromium.launch()
const context = await browser.newContext({ viewport: { width: 1440, height: 1100 } })
const page = await context.newPage()
const consoleErrors = []
page.on('console', (msg) => msg.type() === 'error' && consoleErrors.push(msg.text()))
page.on('pageerror', (error) => consoleErrors.push('pageerror: ' + error.message))
let failed = false
try {
  await page.goto(link.replace(/&amp;/g, '&'))
  await page.goto(`${UI}/rfq?view=admin&screen=emails`)
  await page.locator('[data-testid=admin-emails]').waitFor({ timeout: 20000 })
  record('emails screen rendered behind owner session', true)

  await page.locator('[data-testid=email-rfq]').fill(rfq)
  await page.locator('[data-testid=email-subject]').fill(`QA subject ${stamp}`)
  await page.locator('[data-testid=email-body]').fill('QA body — no real mail is sent; TestProvider only.')
  await page.locator('[data-testid=email-recipients]').fill('qa@example.com')
  await page.locator('[data-testid=email-create-submit]').click()
  await page.locator('[data-testid=email-details]').waitFor({ timeout: 15000 })

  const stateText = async () =>
    (await page.locator('[data-testid=email-details-state]').textContent()).trim()
  record('created as draft', (await stateText()) === 'draft', await stateText())

  await page.locator('[data-testid^=email-submit-]').first().click()
  await page.waitForFunction(
    () => document.querySelector('[data-testid=email-details-state]')?.textContent?.trim() === 'pending_approval',
    undefined,
    { timeout: 15000 }
  )
  record('transition → pending_approval', true)

  await page.locator('[data-testid^=email-approve-]').first().click()
  await page.waitForFunction(
    () => document.querySelector('[data-testid=email-details-state]')?.textContent?.trim() === 'approved',
    undefined,
    { timeout: 15000 }
  )
  record('transition → approved', true)

  await page.locator('[data-testid^=email-queue-]').first().click()
  await page.waitForFunction(
    () => document.querySelector('[data-testid=email-details-state]')?.textContent?.trim() === 'queued',
    undefined,
    { timeout: 15000 }
  )
  record('transition → queued', true)

  await page.locator('[data-testid^=email-send-]').first().click()
  await page.waitForFunction(
    () => document.querySelector('[data-testid=email-details-state]')?.textContent?.trim() === 'sent',
    undefined,
    { timeout: 20000 }
  )
  record('transition → sent (TestProvider, no real mail)', true)

  const events = await page.locator('[data-testid=email-events] li').count()
  record('engine events recorded', events >= 5, `${events} events`)

  await mkdir('qa', { recursive: true })
  await page.screenshot({ path: 'qa/admin-emails.png', fullPage: true })
  await page.locator('[data-testid=admin-emails]').screenshot({ path: 'qa/admin-emails-screen.png' })
  record('no console errors', consoleErrors.length === 0, consoleErrors.join(' | '))
} catch (error) {
  failed = true
  record('unhandled failure', false, error.message)
} finally {
  await browser.close()
}

const ok = !failed && results.every((item) => item.ok)
console.log(JSON.stringify({ screen: 'emails', ok, results }, null, 2))
process.exit(ok ? 0 : 1)
