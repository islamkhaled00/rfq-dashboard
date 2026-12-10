import { chromium } from 'playwright'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
const root = path.resolve(import.meta.dirname, '..')
const qa = path.join(root, 'qa')
const base = process.env.RFQ_QA_BASE || 'http://127.0.0.1:8788'
fs.mkdirSync(qa, { recursive: true })
const executablePath = path.join(process.env.LOCALAPPDATA, 'ms-playwright/chromium-1234/chrome-win64/chrome.exe')
const browser = await chromium.launch({ headless: true, executablePath })
const checks = [], errors = [], external = []
let page
async function check(name, fn) { await fn(); checks.push({ name, ok: true }); console.log('PASS', name) }
async function createContext(viewport) {
  const context = await browser.newContext({ viewport })
  await context.route('**/*', route => {
    const url = new URL(route.request().url())
    if (!['127.0.0.1', 'localhost'].includes(url.hostname)) { external.push(url.origin); return route.abort() }
    return route.continue()
  })
  const p = await context.newPage()
  p.on('pageerror', error => errors.push(error.message))
  return { context, p }
}
try {
  const desktop = await createContext({ width: 1440, height: 1000 })
  page = desktop.p
  await page.goto(base+'/rfq')
  await page.getByTestId('rfq-app').waitFor()
  await check('Arabic RTL and persistent prototype disclosure', async () => {
    await page.waitForFunction(() => document.documentElement.dir === 'rtl')
    assert.ok((await page.locator('.rfq-prototype-banner').innerText()).includes('بيانات تجريبية'))
    assert.equal(await page.locator('.rfq-stat').count(), 4)
  })
  if (await page.locator('html').evaluate(e => e.classList.contains('dark'))) await page.getByTestId('theme-toggle').click()
  await page.screenshot({ path: path.join(qa, 'rfq-overview-desktop.png'), fullPage: true })
  await page.getByTestId('nav-requests').click()
  await check('Request search and platform/status filters', async () => {
    await page.getByTestId('request-search').fill('H104')
    assert.equal(await page.locator('[data-testid^="request-row-"]').count(), 1)
    await page.getByTestId('request-search').fill('')
    await page.getByLabel('تصفية المنصة').selectOption('industry')
    assert.equal(await page.locator('[data-testid^="request-row-"]').count(), 2)
    await page.getByLabel('تصفية الحالة').selectOption('approved')
    assert.equal(await page.getByTestId('request-row-H101').count(), 1)
  })
  await page.getByTestId('request-row-H101').locator('button').first().click()
  await check('Read-only platform publication simulation is disabled', async () => {
    assert.equal(await page.getByRole('button', { name: 'محاكاة نشر محلي', exact: true }).isDisabled(), true)
  })
  await page.getByTestId('nav-settings').click()
  await page.locator('#rfq-role').selectOption('staff')
  await page.getByTestId('nav-requests').click()
  await page.getByLabel('تصفية المنصة').selectOption('all')
  await page.getByLabel('تصفية الحالة').selectOption('all')
  await page.getByTestId('request-search').fill('H104')
  await page.getByTestId('request-row-H104').locator('button').first().click()
  await check('Staff cannot simulate manager approval', async () => {
    assert.equal(await page.getByRole('button', { name: 'محاكاة اعتماد المدير', exact: true }).isDisabled(), true)
  })
  await page.getByTestId('nav-settings').click()
  await page.locator('#rfq-role').selectOption('manager')
  await page.getByTestId('nav-requests').click()
  await page.getByTestId('request-row-H104').locator('button').first().click()
  await page.getByRole('button', { name: 'محاكاة اعتماد المدير', exact: true }).click()
  await page.getByRole('button', { name: 'محاكاة نشر محلي', exact: true }).click()
  await check('Manager workflow explicitly remains a local simulation', async () => {
    assert.match(await page.locator('.rfq-feedback').innerText(), /لم يتم إرسال أي بيانات/)
  })
  await page.screenshot({ path: path.join(qa, 'rfq-request-desktop.png'), fullPage: true })
  await page.getByRole('button', { name: 'فتح مساحة الطلب', exact: true }).click()
  let frame = page.frameLocator('.rfq-document-frame')
  await frame.locator('#startup-message[hidden]').waitFor({ state: 'attached' })
  await check('Supplied original editor is mounted in the dashboard', async () => {
    assert.equal(await frame.locator('#title').inputValue(), 'توريد مضخات مياه صناعية')
  })
  await frame.locator('#title').fill('توريد مضخات — تعديل تجريبي')
  assert.equal(await frame.locator('#publish').isVisible(),false,'Host workflow owns publishing; no second embedded publishing path')
  assert.equal(await frame.locator('#preview').isVisible(),false,'Use the one primary preview')
  await frame.locator('#save-draft').click()
  await check('Local editor save updates shell and revokes simulated approval', async () => {
    await page.getByRole('heading', { name: 'توريد مضخات — تعديل تجريبي', exact: true }).waitFor({ timeout: 10000 })
    assert.match(await page.locator('.rfq-feedback').innerText(), /أُلغي الاعتماد/)
  })
  await page.getByTestId('workspace-preview').click()
  frame = page.frameLocator('.rfq-document-frame')
  await frame.locator('[data-request-ready=true]').waitFor()
  await check('Guest fixture projection hides contact links', async () => {
    assert.equal(await frame.locator('a[href^="mailto:"]').count(), 0)
  })
  await page.locator('.rfq-workspace-tools select').selectOption('member')
  frame = page.frameLocator('.rfq-document-frame')
  await frame.locator('[data-request-ready=true]').waitFor()
  await check('Member fixture projection displays contact links', async () => {
    assert.equal(await frame.locator('a[href="mailto:h104@fixture.invalid"]').count(), 1)
  })
  await page.screenshot({ path: path.join(qa, 'rfq-workspace-desktop.png'), fullPage: false })
  await page.getByTestId('editor-back').click()
  for (const nav of ['platforms', 'approvals', 'sends', 'settings']) {
    await page.getByTestId('nav-' + nav).click()
    await check('Navigation view: ' + nav, async () => assert.ok((await page.locator('#rfq-content h1').innerText()).length > 0))
  }
  await page.getByTestId('nav-overview').click()
  await page.getByTestId('language-toggle').click()
  await check('English LTR toggle', async () => {
    await page.waitForFunction(() => document.documentElement.dir === 'ltr' && document.documentElement.lang === 'en')
    assert.match(await page.locator('h1').innerText(), /Every request/)
  })
  await page.getByTestId('theme-toggle').click()
  await check('Dark theme toggle', async () => {
    await page.waitForFunction(() => document.documentElement.classList.contains('dark'))
  })
  await page.screenshot({ path: path.join(qa, 'rfq-overview-dark-en.png'), fullPage: true })
  await desktop.context.close()
  const mobile = await createContext({ width: 390, height: 844 })
  page = mobile.p
  await page.goto(base+'/rfq')
  await page.getByTestId('rfq-app').waitFor()
  await page.getByTestId('mobile-menu').click()
  await page.getByRole('dialog').getByTestId('nav-requests').click()
  await check('Mobile navigation and viewport containment', async () => {
    await page.getByRole('dialog').waitFor({ state: 'hidden' })
    assert.equal(await page.getByRole('dialog').count(), 0)
    await page.getByTestId('request-search').fill('H104')
    assert.equal(await page.getByTestId('request-row-H104').count(), 1)
    const bounds = await page.evaluate(() => ({ inner: innerWidth, content: document.documentElement.scrollWidth }))
    assert.ok(bounds.content <= bounds.inner, JSON.stringify(bounds))
  })
  await page.screenshot({ path: path.join(qa, 'rfq-mobile.png'), fullPage: true })
  await mobile.context.close()
  assert.deepEqual(errors, [])
  assert.deepEqual(external, [])
  checks.push({ name: 'No browser page errors or external requests', ok: true })
  fs.writeFileSync(path.join(qa, 'dashboard-checks.json'), JSON.stringify({ ok: true, scope: 'Synthetic local prototype; no production backend or entitlement proof', checks, errors, external }, null, 2))
} catch (error) {
  if (page && !page.isClosed()) await page.screenshot({ path: path.join(qa, 'dashboard-failure.png'), fullPage: true }).catch(() => {})
  fs.writeFileSync(path.join(qa, 'dashboard-checks.json'), JSON.stringify({ ok: false, checks, error: error.stack, errors, external }, null, 2))
  console.error(error)
  process.exitCode = 1
} finally { await browser.close() }
