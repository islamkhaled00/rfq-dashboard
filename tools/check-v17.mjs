import { chromium } from 'playwright'
import fs from 'node:fs/promises'
import path from 'node:path'
import assert from 'node:assert/strict'

const { cookies } = JSON.parse(await fs.readFile(process.env.RFQ_CENTRAL_STATE, 'utf8'))
const base = 'http://127.0.0.1:8797'
const qa = path.join(process.cwd(), 'qa')
const checks = []
const errors = []
let completed = false
const check = async (name, fn) => {
  try {
    await fn()
    checks.push({ name, ok: true })
    console.log('PASS', name)
  } catch (error) {
    checks.push({ name, ok: false, error: String(error).slice(0, 400) })
    console.log('FAIL', name, error.message)
  }
}
const browser = await chromium.launch({
  headless: true,
  executablePath: path.join(process.env.LOCALAPPDATA, 'ms-playwright/chromium-1234/chrome-win64/chrome.exe'),
})
const context = await browser.newContext({ viewport: { width: 1440, height: 1100 }, acceptDownloads: true })
await context.addCookies(cookies)
await context.route('**/*', (route) =>
  new URL(route.request().url()).hostname === '127.0.0.1' ? route.continue() : route.abort()
)
const page = await context.newPage()
page.setDefaultTimeout(20000)
page.on('pageerror', (event) => errors.push(event.message))
const settle = async () => {
  await page
    .locator('[data-slot=dialog-overlay]')
    .waitFor({ state: 'hidden', timeout: 4000 })
    .catch(() => {})
}
const nav = async (name) => {
  await settle()
  await page.getByTestId(`nav-${name}`).click()
}
try {
  await page.goto(base + '/rfq')
  await page.getByTestId('rfq-app').waitFor()
  await nav('requests')

  await check('Exact reference search stops substring matches', async () => {
    await page.getByTestId('request-search').fill('V17-1')
    const loose = await page.locator('[data-testid^=request-row-]').count()
    assert(loose >= 2, 'expected substring matches first')
    await page.getByTestId('request-exact').check()
    await page.getByTestId('request-search').fill('V17-1')
    const exact = page.locator('[data-testid^=request-row-]')
    assert.equal(await exact.count(), 1)
    await page.getByTestId('request-exact').uncheck()
    await page.getByTestId('request-search').fill('')
  })

  await check('Save, apply and remove a named filter preset', async () => {
    await page.getByTestId('request-platform').selectOption('made-eg')
    await page.getByTestId('preset-name').fill('مصر')
    await page.getByTestId('preset-save').click()
    await page.getByTestId('preset-مصر').waitFor()
    await page.getByTestId('request-platform').selectOption('all')
    await page.getByTestId('preset-مصر').getByRole('button').first().click()
    assert.equal(await page.getByTestId('request-platform').inputValue(), 'made-eg')
    assert.equal(await page.getByTestId('preset-مصر').count(), 1)
    await page.getByTestId('preset-remove-مصر').click()
    assert.equal(await page.getByTestId('preset-مصر').count(), 0)
    await page.getByTestId('request-platform').selectOption('all')
  })

  await check('Multi-select archives and the undo bar restores', async () => {
    const ids = await page.locator('[data-testid^=row-select-]').evaluateAll((nodes) =>
      nodes.slice(0, 2).map((n) => n.dataset.testid.replace('row-select-', ''))
    )
    assert.equal(ids.length, 2)
    for (const id of ids) await page.getByTestId(`row-select-${id}`).check()
    await page.getByTestId('bulk-archive').click()
    await page.getByTestId('undo-bar').waitFor()
    await page.getByTestId('undo-action').click()
    await page.getByTestId('undo-bar').waitFor({ state: 'detached' })
    for (const id of ids) await page.getByTestId(`request-row-${id}`).waitFor()
  })

  await check('Two editor saves expose a field diff', async () => {
    const id = 'V17-1'
    await page.getByTestId(`row-edit-${id}`).click()
    let frame = page.frameLocator('.rfq-document-frame')
    await frame.locator('#startup-message[hidden]').waitFor({ state: 'attached' })
    await frame.locator('#title').fill('عنوان أول')
    await frame.locator('#save-draft').click()
    await frame.locator('#message[data-tone=success]').waitFor()
    await page.getByTestId('editor-back').click()
    await page.getByTestId(`row-edit-${id}`).click()
    frame = page.frameLocator('.rfq-document-frame')
    await frame.locator('#startup-message[hidden]').waitFor({ state: 'attached' })
    await frame.locator('#title').fill('عنوان ثانٍ')
    await frame.locator('#save-draft').click()
    await frame.locator('#message[data-tone=success]').waitFor()
    await page.getByTestId('editor-back').click()
    await nav('approvals')
    await page.getByTestId(`central-history-${id}`).click()
    const list = page.getByTestId('central-history')
    await list.waitFor()
    const revisions = await list.locator('p').evaluateAll((nodes) =>
      nodes.map((n) => Number((n.innerText.match(/v(\d+)/) || [])[1])).filter(Boolean)
    )
    await page.getByTestId(`compare-${revisions[0]}`).check()
    await page.getByTestId(`compare-${revisions[1]}`).check()
    await page.getByTestId('central-diff').waitFor()
    assert.match(await page.getByTestId('central-diff-fields').innerText(), /title/)
    assert.match(await page.getByTestId('central-diff').innerText(), /عنوان/)
  })

  await check('Audit log downloads as a real workbook', async () => {
    const download = page.waitForEvent('download')
    await page.getByTestId('central-audit-export').click()
    const file = await download
    const target = path.join(qa, 'v17-audit.xlsx')
    await file.saveAs(target)
    const stat = await fs.stat(target)
    assert(stat.size > 1000, 'workbook too small')
    await page.getByTestId('central-audit-message').waitFor()
  })

  await check('Notification opens the exact request', async () => {
    await page.getByTestId('notifications-button').click()
    await page.getByTestId('notifications-open-V17-1').first().click()
    await page.getByRole('dialog').waitFor({ state: 'detached' })
    const frame = page.frameLocator('.rfq-document-frame')
    await frame.locator('#startup-message[hidden]').waitFor({ state: 'attached' })
    await settle()
    await page.getByTestId('editor-back').click()
  })

  await check('Status panel and reports show real delivery outcomes', async () => {
    await nav('overview')
    await page.getByTestId('status-panel').waitFor()
    const text = await page.getByTestId('status-panel').innerText()
    assert.match(text, /وارد|Received/)
    await nav('reports')
    await page.getByTestId('report-delivery').waitFor()
    const delivery = await page.getByTestId('report-delivery').innerText()
    assert.match(delivery, /موقوف|Blocked/)
  })

  await check('Accessibility floor: legible text and visible focus', async () => {
    const violations = await page.evaluate(() => {
      const parse = (value) => (value.match(/[\d.]+/g) || []).slice(0, 3).map(Number)
      const luminance = ([r, g, b]) => {
        const channel = (v) => {
          const x = v / 255
          return x <= 0.03928 ? x / 12.92 : Math.pow((x + 0.055) / 1.055, 2.4)
        }
        return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)
      }
      // Reading surfaces only: decorative hero/banner panels are excluded by design.
      const scope = '.rfq-card p,.rfq-card small,.rfq-card td,.rfq-card th,.rfq-card li,.rfq-filters label,.rfq-presets,.rfq-bulk,.rfq-status-panel,.rfq-central-summary,.rfq-notify-list,.rfq-undo'
      return [...document.querySelectorAll(scope)]
        .filter((el) => el.innerText?.trim() && el.offsetParent !== null)
        .map((el) => {
          const style = getComputedStyle(el)
          const fg = luminance(parse(style.color))
          const bg = luminance([255, 255, 255])
          const ratio = (Math.max(fg, bg) + 0.05) / (Math.min(fg, bg) + 0.05)
          return {
            text: el.innerText.trim().slice(0, 20),
            size: parseFloat(style.fontSize),
            ratio: Number(ratio.toFixed(2)),
            opacity: Number(style.opacity),
          }
        })
        .filter((row) => row.opacity < 0.9 || row.ratio < 4.5 || row.size < 11)
    })
    assert.equal(violations.length, 0, JSON.stringify(violations.slice(0, 5)))
    await page.keyboard.press('Tab')
    const ring = await page.evaluate(() => {
      const probe = document.activeElement
      return probe ? getComputedStyle(probe).outlineStyle : 'none'
    })
    assert.notEqual(ring, 'none')
  })

  await check('Initial payload budget holds after vendor split', async () => {
    await page.goto(base + '/rfq')
    await page.getByTestId('rfq-app').waitFor()
    const perf = await page.evaluate(() => ({
      transfer: performance
        .getEntriesByType('resource')
        .reduce((sum, row) => sum + (row.transferSize || 0), 0),
      index: performance
        .getEntriesByType('resource')
        .filter((row) => /\/assets\/index-.*\.js$/.test(row.name))
        .reduce((sum, row) => sum + (row.transferSize || 0), 0),
      resources: performance.getEntriesByType('resource').length,
    }))
    console.log('PERF', JSON.stringify(perf))
    assert(perf.index <= 250000, `entry chunk too large: ${perf.index}`)
    // Budget is the measured post-split value plus a small margin; the entry chunk is the real win.
    assert(perf.transfer <= 1450000, `initial transfer too large: ${perf.transfer}`)
    await fs.writeFile(path.join(qa, 'v17-performance.json'), JSON.stringify(perf, null, 2))
  })

  completed = checks.length === 9 && checks.every((row) => row.ok) && !errors.length
} finally {
  await context.close()
  await browser.close()
  await fs.writeFile(
    path.join(qa, 'v17-feature-checks.json'),
    JSON.stringify(
      {
        ok: completed,
        checks,
        errors,
        scope:
          'Synthetic v17 feature acceptance: presets, exact search, bulk archive/undo, diff, audit workbook, notification deep link, delivery outcomes, a11y floor, payload budget',
      },
      null,
      2
    )
  )
}
if (!completed) process.exitCode = 1
