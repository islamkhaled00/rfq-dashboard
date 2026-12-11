// Neumorphic re-skin harness — captures the export centre + reports surface
// at 1440x900 and 390x844, light/dark, AR/EN, and dumps computed styles.
// Usage: node qa/beta1/nm-capture.mjs <label>   (label: before|after)
import { chromium } from 'playwright'
import fs from 'node:fs'

const label = process.argv[2] || 'run'
const BASE = 'http://127.0.0.1:8788'
const OUT = 'qa/beta1'
const viewports = [
  { w: 1440, h: 900 },
  { w: 390, h: 844 },
]
const themes = ['light', 'dark']
const langs = ['ar', 'en']

const collect = () => {
  const read = (sel, props) => {
    const el = document.querySelector(sel)
    if (!el) return { missing: sel }
    const s = getComputedStyle(el)
    const out = {}
    for (const p of props) out[p] = s[p]
    const r = el.getBoundingClientRect()
    out.rect = { w: Math.round(r.width), h: Math.round(r.height) }
    return out
  }
  return {
  html: document.documentElement.className,
  dir: getComputedStyle(document.documentElement).direction,
  doc: {
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
    bodyScrollWidth: document.body.scrollWidth,
    overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  },
  cards: {
    exportCenter: read('.rfq-export-center', [
      'backgroundColor',
      'borderRadius',
      'boxShadow',
      'borderTopWidth',
      'borderTopStyle',
      'padding',
    ]),
    exportHead: read('.rfq-export-head', ['backgroundColor', 'boxShadow']),
    rpPanel: read('.rp-panel', ['backgroundColor', 'borderRadius', 'boxShadow', 'borderTopWidth']),
    rpMetric: read('.rp-metric', ['backgroundColor', 'borderRadius', 'boxShadow', 'borderTopWidth']),
  },
  recessed: {
    select: read('[data-testid="export-platform"]', [
      'backgroundColor',
      'borderRadius',
      'boxShadow',
      'borderTopWidth',
      'height',
    ]),
    reportSearch: read('[data-testid="report-search"]', [
      'backgroundColor',
      'borderRadius',
      'boxShadow',
      'height',
    ]),
    reportSelect: read('[data-testid="report-country"]', [
      'backgroundColor',
      'borderRadius',
      'boxShadow',
      'height',
    ]),
    tableWell: read('.rp-scroll', [
      'backgroundColor',
      'borderRadius',
      'boxShadow',
      'borderTopWidth',
      'overflowX',
    ]),
  },
  accent: {
    exportXlsx: read('[data-testid="export-xlsx"]', [
      'backgroundColor',
      'backgroundImage',
      'color',
      'borderRadius',
      'boxShadow',
      'fontWeight',
      'height',
    ]),
    reportExcel: read('[data-testid="report-export-excel"]', [
      'backgroundColor',
      'backgroundImage',
      'color',
      'borderRadius',
      'boxShadow',
    ]),
    secondaryCsv: read('[data-testid="export-csv"]', [
      'backgroundColor',
      'backgroundImage',
      'color',
      'borderRadius',
      'boxShadow',
    ]),
  },
  chips: {
    count: read('[data-testid="export-count"]', [
      'backgroundColor',
      'color',
      'borderRadius',
      'boxShadow',
    ]),
    state: read('.rp-state', ['backgroundColor', 'color', 'borderRadius', 'boxShadow']),
  },
  exportButtons: Array.from(
    document.querySelectorAll('[data-testid="export-center"] button')
  ).map((b) => ({
    testid: b.getAttribute('data-testid'),
    text: b.innerText.trim(),
    variant: b.getAttribute('data-variant'),
  })),
  exportControls: Array.from(
    document.querySelectorAll('[data-testid="export-center"] select, [data-testid="export-center"] [data-testid="export-count"]')
  ).map((e) => e.getAttribute('data-testid')),
  reportButtons: Array.from(
    document.querySelectorAll('[data-testid="reports-view"] [data-testid]')
  )
    .map((e) => e.getAttribute('data-testid'))
    .filter((id) => /^report-(export|prev|next|reset)/.test(id)),
  }
}

const openReports = async (page) => {
  const visible = () => page.locator('[data-testid="nav-reports"]:visible')
  if ((await visible().count()) === 0) {
    await page.locator('[data-testid="mobile-menu"]:visible').first().click()
    await page.waitForTimeout(700)
  }
  await visible().first().click()
  await page.waitForTimeout(500)
}

const browser = await chromium.launch({ headless: true })
const results = []
for (const vp of viewports) {
  for (const theme of themes) {
    for (const lang of langs) {
      const ctx = await browser.newContext({
        viewport: { width: vp.w, height: vp.h },
        deviceScaleFactor: 1,
      })
      await ctx.addCookies([
        { name: 'vite-ui-theme', value: theme, url: BASE },
      ])
      const page = await ctx.newPage()
      await page.goto(BASE + '/rfq', { waitUntil: 'networkidle' })
      if (lang === 'en') {
        await page.click('[data-testid="language-toggle"]')
        await page.waitForTimeout(250)
      }
      await openReports(page)
      await page.waitForTimeout(600)
      const tag = `${lang}-${theme}-${vp.w}x${vp.h}`
      const data = await page.evaluate(collect)
      // full page + element crops
      await page.screenshot({ path: `${OUT}/export-${tag}-${label}.png`, fullPage: true })
      const centre = page.locator('[data-testid="export-center"]')
      await centre.screenshot({ path: `${OUT}/export-center-${tag}-${label}.png` })
      // mobile: make sure a deep scroll does not widen the document
      if (vp.w === 390) {
        await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight))
        await page.waitForTimeout(150)
        data.docAfterScroll = await page.evaluate(() => ({
          scrollWidth: document.documentElement.scrollWidth,
          clientWidth: document.documentElement.clientWidth,
        }))
      }
      results.push({ tag, ...data })
      await ctx.close()
    }
  }
}

// behaviour probe: the CSV export still downloads, once, per click
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
await ctx.addCookies([{ name: 'vite-ui-theme', value: 'light', url: BASE }])
const page = await ctx.newPage()
await page.goto(BASE + '/rfq', { waitUntil: 'networkidle' })
await openReports(page)
await page.waitForTimeout(500)
const countText = await page.textContent('[data-testid="export-count"]')
const before = await page.$$eval('[data-testid="export-center"] button', (b) => b.map((x) => x.getAttribute('data-testid')).join(','))
const [download] = await Promise.all([
  page.waitForEvent('download', { timeout: 15000 }),
  page.click('[data-testid="export-csv"]'),
])
const dlPath = await download.path()
const dlName = download.suggestedFilename()
const size = dlPath ? fs.statSync(dlPath).size : 0
const message = await page.textContent('[data-testid="export-message"]').catch(() => null)
const after = await page.$$eval('[data-testid="export-center"] button', (b) => b.map((x) => x.getAttribute('data-testid')).join(','))
const csvHead = dlPath ? fs.readFileSync(dlPath, 'utf8').slice(0, 120) : ''
const behaviour = { countText, download: dlName, bytes: size, csvHead, message, buttonsBefore: before, buttonsAfter: after }

fs.writeFileSync(`${OUT}/nm-${label}.json`, JSON.stringify({ label, results, behaviour }, null, 2))
console.log(JSON.stringify({ label, count: results.length, behaviour }, null, 2))
await browser.close()