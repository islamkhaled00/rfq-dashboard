// Real browser checks for the Suppliers and Quotations screens (one live bridge run).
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
const supplierId = `supplier-qa-${stamp}`
const rfq = `QA-DIR-${stamp}`
const browser = await chromium.launch()
const context = await browser.newContext({ viewport: { width: 1440, height: 1100 } })
const page = await context.newPage()
const consoleErrors = []
page.on('console', (msg) => msg.type() === 'error' && consoleErrors.push(msg.text()))
page.on('pageerror', (error) => consoleErrors.push('pageerror: ' + error.message))
let failed = false
try {
  await page.goto(link.replace(/&amp;/g, '&'))

  // ---------- Suppliers ----------
  await page.goto(`${UI}/rfq?view=admin&screen=suppliers`)
  await page.locator('[data-testid=admin-suppliers]').waitFor({ timeout: 20000 })
  record('suppliers screen rendered behind owner session', true)

  await page.locator('[data-testid=supplier-id]').fill(supplierId)
  await page.locator('[data-testid=supplier-name]').fill('QA Supplier')
  await page.locator('[data-testid=supplier-country]').fill('EG')
  await page.locator('[data-testid=supplier-sectors]').fill('hvac, energy')
  await page.locator('[data-testid=supplier-create-submit]').click()
  await page.locator(`[data-testid=supplier-row-${supplierId}]`).waitFor({ timeout: 15000 })
  record('supplier created', true)

  await page.locator(`[data-testid=supplier-contact-${supplierId}]`).click()
  await page.locator('[data-testid=contact-email]').fill(`qa-${stamp}@example.com`)
  await page.locator('[data-testid=contact-name]').fill('QA Contact')
  await page.locator('[data-testid=contact-submit]').click()
  await page.locator('[data-testid=suppliers-notice]').waitFor({ timeout: 15000 })
  record(
    'contact added and shown on the row',
    (await page.locator(`[data-testid=supplier-row-${supplierId}]`).textContent()).includes(`qa-${stamp}@example.com`)
  )

  await page.locator(`[data-testid=supplier-pick-${supplierId}]`).click()
  await page.locator('[data-testid=dispatch-rfq]').fill(rfq)
  await page.locator('[data-testid=dispatch-submit]').click()
  await page.locator('[data-testid=suppliers-counts]').waitFor({ timeout: 15000 })
  const counts = (await page.locator('[data-testid=suppliers-counts]').textContent()).trim()
  record('dispatch recorded with real counts', /suppliers=1/.test(counts), counts)

  await page.locator('[data-testid=suppliers-search]').fill('QA Supplier')
  await page.waitForTimeout(600)
  record('search finds the supplier', (await page.locator(`[data-testid=supplier-row-${supplierId}]`).count()) === 1)

  // ---------- Quotations ----------
  await page.goto(`${UI}/rfq?view=admin&screen=quotations`)
  await page.locator('[data-testid=admin-quotations]').waitFor({ timeout: 20000 })
  record('quotations screen rendered behind owner session', true)
  record('no RFQ → explicit hint instead of a fake empty list', (await page.locator('[data-testid=quotations-empty]').count()) === 1)

  await page.locator('[data-testid=quotations-rfq]').fill(rfq)
  await page.locator('[data-testid=quotations-counts]').waitFor({ timeout: 15000 })
  const price = async (qid, amount, currency) => {
    await page.locator('[data-testid=quotation-id]').fill(qid)
    await page.locator('[data-testid=quotation-supplier]').fill(supplierId)
    await page.locator('[data-testid=quotation-amount]').fill(String(amount))
    await page.locator('[data-testid=quotation-currency]').fill(currency)
    await page.locator('[data-testid=quotation-create-submit]').click()
    await page.locator(`[data-testid=quotation-row-${qid}]`).waitFor({ timeout: 15000 })
  }
  await price(`q-${stamp}-a`, 100, 'EGP')
  record('first quotation recorded', true)
  await price(`q-${stamp}-b`, 150, 'EGP')
  record('second quotation recorded', true)

  await page.locator('[data-testid=quotations-comparison]').waitFor({ timeout: 15000 })
  const comparison = (await page.locator('[data-testid=quotations-comparison]').textContent()).trim()
  record('comparison shows lowest and spread', /spread = 50/.test(comparison), comparison.replace(/\s+/g, ' ').slice(0, 120))
  record('lowest badge on the cheaper quotation', (await page.locator(`[data-testid=quotation-row-q-${stamp}-a]`).textContent()).includes('الأقل'))

  await mkdir('qa', { recursive: true })
  await page.locator('[data-testid=admin-quotations]').screenshot({ path: 'qa/admin-quotations-screen.png' })
  await page.goto(`${UI}/rfq?view=admin&screen=suppliers`)
  await page.locator('[data-testid=admin-suppliers]').waitFor({ timeout: 20000 })
  await page.locator('[data-testid=admin-suppliers]').screenshot({ path: 'qa/admin-suppliers-screen.png' })
  record('no console errors', consoleErrors.length === 0, consoleErrors.join(' | '))
} catch (error) {
  failed = true
  record('unhandled failure', false, error.message)
} finally {
  await browser.close()
}

const ok = !failed && results.every((item) => item.ok)
console.log(JSON.stringify({ screen: 'suppliers+quotations', ok, results }, null, 2))
process.exit(ok ? 0 : 1)
