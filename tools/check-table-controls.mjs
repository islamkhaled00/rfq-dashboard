// Module C browser check: sorting, column visibility, pagination and the data columns, against
// the real app with its real stored records. No bridge and no mocks.
import { chromium } from 'playwright'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'

const base = process.env.RFQ_QA_BASE || 'http://127.0.0.1:8788'
const key = 'rfq-prototype-requests-v1'
const results = []
const check = async (name, fn) => {
  await fn()
  results.push({ name, ok: true })
  console.log('PASS ', name)
}

const browser = await chromium.launch({ headless: true })
let failed = false
try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } })
  const page = await context.newPage()
  const errors = []
  page.on('pageerror', (error) => errors.push(error.message))
  await page.goto(`${base}/rfq`)
  await page.getByTestId('rfq-app').waitFor()

  const rows = () => page.locator('[data-testid^=request-row-]').count()
  const firstId = () =>
    page.locator('[data-testid^=request-row-]').first().getAttribute('data-testid')

  await check('default register keeps the stored order and every row', async () => {
    assert.equal(await rows(), 8)
    assert.equal(
      await page.locator('th[aria-sort=none]').count() >= 5,
      true,
      'sortable headers expose aria-sort=none'
    )
  })

  await check('sorting quotations is asc, desc, then back to the stored order', async () => {
    const original = await firstId()
    await page.getByTestId('sort-quotations').click()
    assert.equal(await page.locator('th[aria-sort=ascending]').count(), 1)
    const asc = await page.$$eval('[data-testid^=request-row-]', (nodes) =>
      nodes.map((n) => n.getAttribute('data-testid'))
    )
    await page.getByTestId('sort-quotations').click()
    assert.equal(await page.locator('th[aria-sort=descending]').count(), 1)
    const desc = await page.$$eval('[data-testid^=request-row-]', (nodes) =>
      nodes.map((n) => n.getAttribute('data-testid'))
    )
    const quotationOf = async (list) => {
      const values = []
      for (const testId of list) {
        const id = testId.replace('request-row-', '')
        values.push(Number(await page.getByTestId(`quotations-${id}`).innerText()))
      }
      return values
    }
    const ascValues = await quotationOf(asc)
    const descValues = await quotationOf(desc)
    assert.deepEqual(ascValues, [...ascValues].sort((a, b) => a - b))
    assert.deepEqual(descValues, [...descValues].sort((a, b) => b - a))
    await page.getByTestId('sort-quotations').click()
    assert.equal(await firstId(), original)
  })

  await check('column visibility hides and restores a real column', async () => {
    const openMenu = async () => {
      await page.getByTestId('column-menu').click()
      await page.getByRole('menu').waitFor({ state: 'visible' })
      await page.waitForTimeout(200)
    }
    await openMenu()
    await page.getByTestId('column-platform').click({ timeout: 8000 })
    await page.getByRole('menu').waitFor({ state: 'detached' }).catch(() => {})
    await page.waitForTimeout(400)
    assert.equal(await page.locator('th', { hasText: 'المنصة' }).count(), 0)
    await openMenu()
    await page.getByTestId('column-platform').click({ timeout: 8000 })
    await page.getByRole('menu').waitFor({ state: 'detached' }).catch(() => {})
    assert.equal(await page.locator('th', { hasText: 'المنصة' }).count(), 1)
  })

  await check('supplier, quotation and attachment columns show stored numbers', async () => {
    const id = (await firstId()).replace('request-row-', '')
    const quotations = Number(await page.getByTestId(`quotations-${id}`).innerText())
    assert.equal(Number.isInteger(quotations), true)
    const suppliers = Number(await page.getByTestId(`suppliers-${id}`).innerText())
    assert.equal(suppliers <= quotations, true)
    const attachments = await page.getByTestId(`attachments-${id}`).innerText()
    assert.match(attachments.trim(), /^\d+$/)
  })

  await check('search still filters the table and resets paging', async () => {
    await page.getByTestId('request-search').fill('H104')
    assert.equal(await rows(), 1)
    await page.getByTestId('request-search').fill('')
    assert.equal(await rows(), 8)
  })

  // Grow the stored set to exercise pagination with real records (clones keep real field shapes).
  const seeded = await page.evaluate((storageKey) => {
    const stored = JSON.parse(localStorage.getItem(storageKey) || 'null')
    const source = stored?.records || stored
    if (!Array.isArray(source) || !source.length) return 0
    const clones = []
    for (let index = 0; index < 15; index += 1) {
      const base = structuredClone(source[index % source.length])
      base.id = `PAGE-${String(index + 1).padStart(2, '0')}`
      base.title = { ar: `طلب صفحة ${index + 1}`, en: `Paged request ${index + 1}` }
      base.offers = (base.offers || []).map((offer, position) => ({
        ...offer,
        id: `${base.id}-OFFER-${position}`,
      }))
      clones.push(base)
    }
    if (stored?.records) localStorage.setItem(storageKey, JSON.stringify({ ...stored, records: clones }))
    else localStorage.setItem(storageKey, JSON.stringify(clones))
    return clones.length
  }, key)

  if (seeded) {
    await page.reload()
    await page.getByTestId('rfq-app').waitFor()
    await check('pagination pages real records ten at a time', async () => {
      assert.equal(await rows(), 10)
      assert.equal((await page.getByTestId('table-range').innerText()).trim(), '1–10 / 15')
      assert.equal(await page.getByTestId('page-prev').isDisabled(), true)
      await page.getByTestId('page-next').click()
      assert.equal(await rows(), 5)
      assert.equal((await page.getByTestId('table-range').innerText()).trim(), '11–15 / 15')
      assert.equal(await page.getByTestId('page-position').innerText(), '2 / 2')
      assert.equal(await page.getByTestId('page-next').isDisabled(), true)
      await page.getByTestId('page-prev').click()
      assert.equal(await rows(), 10)
    })
    await check('page size changes the window without losing records', async () => {
      await page.getByTestId('page-size').selectOption('25')
      assert.equal(await rows(), 15)
      assert.equal((await page.getByTestId('table-range').innerText()).trim(), '1–15 / 15')
      assert.equal(await page.getByTestId('page-position').count(), 0)
    })
    await page.evaluate((storageKey) => localStorage.removeItem(storageKey), key)
  }

  await check('no page errors', async () => {
    assert.deepEqual(errors, [])
  })

  fs.mkdirSync(path.join(process.cwd(), 'qa'), { recursive: true })
  await page.screenshot({
    path: path.join(process.cwd(), 'qa', 'beta1', 'table-controls-1440x1000.png'),
  })
  await context.close()
} catch (error) {
  failed = true
  console.log('FAIL ', error.message)
} finally {
  await browser.close()
}

const pass = results.filter((result) => result.ok).length
console.log(`=== pass=${pass} fail=${results.length - pass + (failed ? 1 : 0)}`)
process.exit(failed ? 1 : 0)
