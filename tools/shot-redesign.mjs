// Capture the redesigned shell at the five reference viewports, light and dark.
// Needs a live bridge (owner bootstrap is single-use -> restart the bridge per run) and vite.
//   bash tools/shot-redesign.sh
import { chromium } from 'playwright'
import { readFile, mkdir } from 'node:fs/promises'
import path from 'node:path'

const UI = process.env.RFQ_UI || 'http://127.0.0.1:8788'
const DATA = process.env.RFQ_TEST_DATA || 'E:/ux/ui/rfq-admin-test-data'
const OUT = process.env.RFQ_SHOTS || 'qa/redesign'

async function bootstrap() {
  const html = await readFile(path.join(DATA, 'owner-access.html'), 'utf8')
  const match = html.match(/href="([^"]*\/api\/ai\/bootstrap\?code=[^"]+)"/)
  if (!match) throw Error('owner-access.html has no bootstrap link (restart the bridge)')
  return match[1].replace(/&amp;/g, '&')
}

const shots = [
  ['desktop-1920x1080', 1920, 1080],
  ['desktop-1440x900', 1440, 900],
  ['laptop-1280x800', 1280, 800],
  ['tablet-768x1024', 768, 1024],
  ['mobile-390x844', 390, 844],
]

const browser = await chromium.launch()
const context = await browser.newContext({ viewport: { width: 1440, height: 900 } })
const page = await context.newPage()
await mkdir(OUT, { recursive: true })

await page.goto(await bootstrap())
await page.waitForLoadState('domcontentloaded')

for (const theme of ['light', 'dark']) {
  for (const [name, width, height] of shots) {
    await page.setViewportSize({ width, height })
    await page.goto(`${UI}/rfq`)
    await page.evaluate((value) => {
      document.documentElement.classList.toggle('dark', value === 'dark')
      localStorage.setItem('theme', value)
    }, theme)
    await page.waitForLoadState('networkidle').catch(() => {})
    await page.waitForTimeout(350)
    await page.screenshot({ path: path.join(OUT, `${name}-${theme}.png`) })
    console.log(`shot ${name}-${theme}.png`)
  }
}

// One admin screen too: the redesign must reach the control center, not only the dashboard.
for (const theme of ['light', 'dark']) {
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto(`${UI}/rfq?view=admin&screen=control-center`)
  await page.evaluate((value) => {
    document.documentElement.classList.toggle('dark', value === 'dark')
  }, theme)
  await page.waitForLoadState('networkidle').catch(() => {})
  await page.waitForTimeout(400)
  await page.screenshot({ path: path.join(OUT, `admin-control-center-1440x900-${theme}.png`) })
  console.log(`shot admin-control-center-1440x900-${theme}.png`)
}

await browser.close()
console.log(`screenshots written to ${OUT}`)
