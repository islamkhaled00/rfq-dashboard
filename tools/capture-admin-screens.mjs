// Module E — seven administrative screens, measured against real local data.
// Requires a FRESH bridge (the owner bootstrap link is single-use):
//   python -m ai_bridge --port 8798 --ui-origin http://127.0.0.1:8788 --data-dir E:/ux/ui/rfq-admin-test-data
//
//   RFQ_TEST_DATA=E:/ux/ui/rfq-admin-test-data node tools/capture-admin-screens.mjs
import { chromium } from 'playwright'
import { readFile, mkdir } from 'node:fs/promises'
import path from 'node:path'

const UI = process.env.RFQ_UI || 'http://127.0.0.1:8788'
const DATA = process.env.RFQ_TEST_DATA || 'E:/ux/ui/rfq-admin-test-data'
const OUT = path.join(process.cwd(), 'qa', 'beta1')
const SCREENS = [
  'control-center',
  'api-keys',
  'integrations',
  'platforms',
  'emails',
  'suppliers',
  'quotations',
]
const VIEWPORTS = [
  [1440, 900],
  [390, 844],
]

const results = []
const record = (name, ok, detail = '') => {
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
let failed = false
try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } })
  const page = await context.newPage()
  const errors = []
  page.on('pageerror', (error) => errors.push(error.message))
  await page.goto(await bootstrapLink())
  await page.waitForLoadState('domcontentloaded')
  const cookies = await context.cookies()
  record('owner session issued', cookies.some((cookie) => cookie.name === 'rfq_owner'))

  for (const screen of SCREENS) {
    for (const [width, height] of VIEWPORTS) {
      for (const theme of ['light', 'dark']) {
        await context.addCookies([{ name: 'vite-ui-theme', value: theme, url: UI }])
        await page.setViewportSize({ width, height })
        await page.goto(`${UI}/rfq?view=admin&screen=${screen}`)
        await page.waitForTimeout(1600)
        const gate = await page.locator('[data-testid=admin-gate]').count()
        const measure = await page.evaluate(() => {
          const raised = [...document.querySelectorAll('[data-slot=card]')].filter((el) => {
            const style = getComputedStyle(el)
            return style.boxShadow !== 'none' && parseFloat(style.borderRadius) >= 12
          }).length
          const switches = [...document.querySelectorAll('[data-slot=switch]')].length
          const borderedOnly = [...document.querySelectorAll('[data-slot=card]')].filter((el) => {
            const style = getComputedStyle(el)
            return style.boxShadow === 'none' && parseFloat(style.borderTopWidth) > 0
          }).length
          return {
            overflow:
              document.documentElement.scrollWidth - document.documentElement.clientWidth,
            cards: document.querySelectorAll('[data-slot=card]').length,
            raised,
            switches,
            borderedOnly,
            font: getComputedStyle(document.body).fontFamily,
          }
        })
        const label = `${screen} ${width}x${height} ${theme}`
        record(`${label}: rendered, no gate`, gate === 0)
        record(`${label}: no horizontal overflow`, measure.overflow <= 0, `${measure.overflow}px`)
        record(
          `${label}: cards are raised, not bordered`,
          measure.cards === 0 || (measure.raised === measure.cards && measure.borderedOnly === 0),
          `${measure.raised}/${measure.cards} raised, ${measure.borderedOnly} bordered-only`
        )
        await page.screenshot({ path: path.join(OUT, `admin-${screen}-${width}x${height}-${theme}.png`) })
      }
    }
  }

  // One screen's dialog + switch interaction, to prove the controls are real.
  await page.setViewportSize({ width: 1440, height: 900 })
  await context.addCookies([{ name: 'vite-ui-theme', value: 'light', url: UI }])
  await page.goto(`${UI}/rfq?view=admin&screen=control-center`)
  await page.waitForTimeout(1500)
  const switchBox = page.locator('[data-slot=switch][data-testid^=control-switch-]').first()
  if (await switchBox.count()) {
    const before = await switchBox.getAttribute('data-state')
    record('control switch exposes a state', !!before, String(before))
    await switchBox.click()
    await page.waitForTimeout(900)
    record(
      'control switch toggles against the server',
      (await switchBox.getAttribute('data-state')) !== before,
      `${before} -> ${await switchBox.getAttribute('data-state')}`
    )
    await switchBox.click()
    await page.waitForTimeout(600)
  } else {
    record('control switch found', false)
  }

  record('no page errors', errors.length === 0, errors.slice(0, 2).join(' | '))
  await context.close()
} catch (error) {
  failed = true
  record('script completed', false, error.message)
} finally {
  await browser.close()
}

const pass = results.filter((item) => item.ok).length
console.log(`=== TOTAL pass=${pass} fail=${results.length - pass}`)
process.exit(failed || pass !== results.length ? 1 : 0)
