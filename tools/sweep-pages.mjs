// Global visual sweep: every reachable page must share the neumorphic identity with no
// horizontal overflow. Prints one compact line per (route, theme) plus a JSON summary.
//   bash tools/sweep-pages.sh
import { chromium } from 'playwright'
import { mkdir, readFile } from 'node:fs/promises'
import path from 'node:path'

const UI = process.env.RFQ_UI || 'http://127.0.0.1:8788'
const DATA = process.env.RFQ_TEST_DATA || 'E:/ux/ui/rfq-admin-test-data'
const OUT = process.env.RFQ_SHOTS || 'qa/beta1'

const PAGES = [
  ['sign-in', '/sign-in', false],
  ['sign-up', '/sign-up', false],
  ['forgot-password', '/forgot-password', false],
  ['rfq-dashboard', '/rfq', true],
  ['admin-control-center', '/rfq?view=admin&screen=control-center', true],
  ['admin-api-keys', '/rfq?view=admin&screen=api-keys', true],
  ['admin-integrations', '/rfq?view=admin&screen=integrations', true],
]

async function bootstrap() {
  const html = await readFile(path.join(DATA, 'owner-access.html'), 'utf8')
  const match = html.match(/href="([^"]*\/api\/ai\/bootstrap\?code=[^"]+)"/)
  if (!match) throw Error('owner-access.html has no bootstrap link (restart the bridge)')
  return match[1].replace(/&amp;/g, '&')
}

const browser = await chromium.launch()
const context = await browser.newContext({ viewport: { width: 1440, height: 900 } })
const page = await context.newPage()
await mkdir(OUT, { recursive: true })

await page.goto(await bootstrap())
await page.waitForLoadState('domcontentloaded')

const summary = []
for (const theme of ['light', 'dark']) {
  for (const [name, route, needsOwner] of PAGES) {
    if (needsOwner) await page.evaluate(() => {})
    await page.goto(UI + route)
    await page.evaluate((value) => {
      document.documentElement.classList.toggle('dark', value === 'dark')
      localStorage.setItem('theme', value)
    }, theme)
    await page.waitForLoadState('networkidle').catch(() => {})
    await page.waitForTimeout(300)

    const measured = await page.evaluate(() => {
      const doc = document.documentElement
      const overflow = Math.max(0, doc.scrollWidth - doc.clientWidth)
      // legacy look = a card/input still painting a flat panel with no depth
      const flat = [...document.querySelectorAll('[data-slot="card"], [data-slot="input"], [data-slot="button"]')]
        .filter((element) => {
          const shadow = getComputedStyle(element).boxShadow
          return !shadow || shadow === 'none'
        }).length
      const bodyFont = getComputedStyle(document.body).fontFamily
      return { overflow, flat, neumorphicFont: /IBM Plex Sans Arabic/.test(bodyFont) }
    })

    const file = path.join(OUT, `${name}-1440x900-${theme}.png`)
    await page.screenshot({ path: file })
    summary.push({ page: name, theme, ...measured, file })
    console.log(
      `${measured.overflow === 0 && measured.neumorphicFont ? 'OK  ' : 'WARN'} ${name.padEnd(22)} ${theme.padEnd(5)} overflow=${measured.overflow}px flat-surfaces=${measured.flat} font=${measured.neumorphicFont ? 'plex' : 'other'}`
    )
  }
}

const bad = summary.filter((entry) => entry.overflow > 0 || !entry.neumorphicFont)
console.log(JSON.stringify({ pages: summary.length, warnings: bad.length, detail: bad }, null, 1))
await browser.close()
