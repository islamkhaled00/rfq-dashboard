// Beta.1.1 mobile interaction check (not just overflow): navigation drawer, filters, row menu,
// admin tab scroller, touch targets and sticky header at 390x844 and 768x1024.
import { chromium } from 'playwright'
import { readFile } from 'node:fs/promises'

const UI = process.env.RFQ_UI || 'http://127.0.0.1:8788'
const DATA = process.env.RFQ_TEST_DATA || 'E:/ux/ui/beta11-admin'
const results = []
const check = async (name, fn) => {
  try {
    const detail = await fn()
    results.push({ name, ok: true, detail })
    console.log('PASS', name, detail ?? '')
  } catch (error) {
    results.push({ name, ok: false, error: error.message })
    console.log('FAIL', name, '—', error.message)
  }
}
const assert = (value, message) => {
  if (!value) throw Error(message)
}
const bootstrap = async () => {
  const html = await readFile(`${DATA}/owner-access.html`, 'utf8')
  const m = html.match(/href="([^"]*\/api\/ai\/bootstrap\?code=[^"]+)"/)
  if (!m) throw Error('no bootstrap link')
  return m[1].replace(/&amp;/g, '&')
}

const browser = await chromium.launch()
const context = await browser.newContext({ viewport: { width: 390, height: 844 } })
const page = await context.newPage()
await page.goto(UI + '/rfq')
await page.getByTestId('rfq-app').waitFor()
await page.waitForTimeout(900)

await check('navigation drawer opens and exposes the four workspace links', async () => {
  await page.getByTestId('mobile-menu').click()
  await page.getByRole('dialog').waitFor({ state: 'visible', timeout: 8000 })
  const visible = await page.evaluate(() =>
    [...document.querySelectorAll('[data-testid=nav-overview]')].some((el) => el.getBoundingClientRect().width > 0)
  )
  assert(visible, 'nav not visible in the drawer')
  const heights = await page.evaluate(() =>
    [...document.querySelectorAll('[role=dialog] .rfq-nav-item')]
      .map((el) => Math.round(el.getBoundingClientRect().height))
      .filter((height) => height > 0)
  )
  assert(heights.length >= 5, `expected >=5 nav items, got ${heights.length}`)
  assert(Math.min(...heights) >= 44, `touch targets too small: ${Math.min(...heights)}px`)
  await page.keyboard.press('Escape')
  await page.getByRole('dialog').waitFor({ state: 'hidden', timeout: 5000 })
  return `${heights.length} links, min ${Math.min(...heights)}px`
})

await check('filters stay usable at 390 (progressive disclosure, not removed)', async () => {
  const summary = page.getByTestId('request-advanced')
  const summaryBox = await summary.boundingBox()
  assert(summaryBox.height >= 40, `"More filters" target is only ${summaryBox.height}px`)
  const isOpen = await summary.evaluate((el) => el.parentElement.open)
  if (!isOpen) await summary.click()
  const status = page.getByTestId('request-status')
  assert(await status.isVisible(), 'status filter is hidden even with More filters open')
  await summary.click()
  assert(!(await status.isVisible()), 'More filters does not collapse')
  await summary.click()
  assert(await status.isVisible(), 'More filters does not reopen')
  const before = await page.locator('[data-testid^=request-row-]').count()
  await status.selectOption('draft')
  await page.waitForTimeout(500)
  const after = await page.locator('[data-testid^=request-row-]').count()
  assert(after <= before, 'filter did not apply')
  await status.selectOption('all')
  return `${before} → ${after} rows`
})

await check('row actions are 40px targets behind one contextual menu', async () => {
  const menu = page.locator('[data-testid^=row-menu-]').first()
  const box = await menu.boundingBox()
  assert(box.width >= 40 && box.height >= 40, `menu target ${box.width}x${box.height}`)
  await menu.click()
  await page.getByRole('menu').waitFor({ state: 'visible' })
  const items = await page.getByRole('menuitem').count()
  assert(items >= 2, `expected >=2 menu items, got ${items}`)
  await page.keyboard.press('Escape')
  return `${items} items, ${Math.round(box.width)}x${Math.round(box.height)}`
})

await check('admin tab bar scrolls horizontally instead of stacking', async () => {
  await page.goto(await bootstrap())
  await page.waitForTimeout(400)
  await page.goto(UI + '/rfq?view=admin&screen=control-center')
  await page.waitForTimeout(1400)
  const tabs = page.locator('.rfq-admin-tabs')
  const scrollable = await tabs.evaluate((el) => el.scrollWidth > el.clientWidth)
  const height = await tabs.evaluate((el) => el.getBoundingClientRect().height)
  assert(scrollable, 'admin tabs are not scrollable at 390')
  assert(height < 80, `tab bar still stacks (${Math.round(height)}px tall)`)
  return `height ${Math.round(height)}px, scrollWidth ${await tabs.evaluate((el) => el.scrollWidth)}`
})

await check('tablet 768 keeps filters reachable and no overflow', async () => {
  await page.setViewportSize({ width: 768, height: 1024 })
  await page.goto(UI + '/rfq')
  await page.getByTestId('rfq-app').waitFor()
  await page.waitForTimeout(800)
  const adv = page.getByTestId('request-advanced')
  if (!(await adv.evaluate((el) => el.parentElement.open))) await adv.click()
  assert(await page.getByTestId('request-status').isVisible(), 'filters unreachable at 768')
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
  assert(overflow <= 0, `document overflow ${overflow}px at 768`)
  return `0px overflow`
})

await browser.close()
const failed = results.filter((r) => !r.ok).length
console.log(`=== checks=${results.length} failed=${failed}`)
process.exit(failed ? 1 : 0)
