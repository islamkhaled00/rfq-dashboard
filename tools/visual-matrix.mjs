// Visual matrix for beta.1: five reference viewports x light/dark x the product's real languages.
// Screens are split by what actually supports Arabic: the shadcn shell screens are English-only
// template surfaces, the RFQ app has a real AR/EN switch. Add --admin to include the seven owner
// screens (needs a fresh bridge, single-use bootstrap).
//
//   QA_PASSWORD=... node tools/visual-matrix.mjs [--admin]
import { chromium } from 'playwright'
import { readFile, writeFile, mkdir } from 'node:fs/promises'
import path from 'node:path'

const UI = process.env.RFQ_UI || 'http://127.0.0.1:8788'
const DATA = process.env.RFQ_TEST_DATA || 'E:/ux/ui/rfq-admin-test-data'
const EMAIL = process.env.QA_EMAIL || 'qa.supervisor@example.invalid'
const PASSWORD = process.env.QA_PASSWORD
const OUT = path.join(process.cwd(), 'qa', 'beta1', 'matrix')
const INCLUDE_ADMIN = process.argv.includes('--admin')

const VIEWPORTS = [
  [1920, 1080],
  [1440, 900],
  [1280, 800],
  [768, 1024],
  [390, 844],
]
const SHELL = [
  ['shell-dashboard', '/'],
  ['shell-users', '/users'],
  ['shell-tasks', '/tasks'],
  ['shell-chats', '/chats'],
  ['shell-settings', '/settings'],
  ['shell-apps', '/apps'],
]
const ADMIN = [
  'control-center',
  'api-keys',
  'integrations',
  'platforms',
  'emails',
  'suppliers',
  'quotations',
]

const findings = []
const shots = []
await mkdir(OUT, { recursive: true })

async function bootstrapLink() {
  const html = await readFile(path.join(DATA, 'owner-access.html'), 'utf8')
  const match = html.match(/href="([^"]*\/api\/ai\/bootstrap\?code=[^"]+)"/)
  if (!match) throw Error('owner-access.html has no bootstrap link (restart the bridge)')
  return match[1].replace(/&amp;/g, '&')
}

async function inspect(page, name) {
  const metrics = await page.evaluate(() => {
    const viewportWidth = document.documentElement.clientWidth
    const overflowing = [...document.querySelectorAll('body *')]
      .filter((el) => {
        const rect = el.getBoundingClientRect()
        const style = getComputedStyle(el)
        if (style.position === 'fixed' || style.visibility === 'hidden' || !rect.width) return false
        if (rect.width < 2 || rect.height < 2) return false
        if (el.closest('svg') || el.closest('[data-slot=sidebar]')) return false
        if (String(el.className).includes('sr-only') || style.opacity === '0') return false
        return rect.right > viewportWidth + 1 || rect.left < -1
      })
      .slice(0, 5)
      .map((el) => `${el.tagName.toLowerCase()}.${String(el.className).split(' ')[0]}`)
    const clipped = [...document.querySelectorAll('h1,h2,h3,p,span,strong,small,td,th,label')]
      .filter((el) => {
        const style = getComputedStyle(el)
        return (
          !el.children.length &&
          el.clientWidth > 2 &&
          el.scrollWidth > el.clientWidth + 2 &&
          style.overflow !== 'visible' &&
          style.textOverflow !== 'ellipsis' &&
          !String(el.className).includes('sr-only')
        )
      })
      .slice(0, 5)
      .map((el) => `${el.tagName.toLowerCase()}: ${el.textContent.trim().slice(0, 30)}`)
    const unreadable = [...document.querySelectorAll('body *')].filter((el) => {
      const style = getComputedStyle(el)
      const size = parseFloat(style.fontSize)
      return !el.children.length && el.textContent.trim() && size < 10 && style.display !== 'none'
    }).length
    return {
      overflow: document.documentElement.scrollWidth - viewportWidth,
      overflowing,
      clipped,
      unreadable,
      dir: document.documentElement.dir,
    }
  })
  // Elements inside a horizontal scroll container are expected to exceed the viewport; only a
  // document-level overflow, clipped text or sub-10px text is treated as a finding.
  if (metrics.overflow > 0 || metrics.clipped.length || metrics.unreadable > 0) {
    findings.push({ name, ...metrics })
    console.log(`FAIL  ${name}: overflow=${metrics.overflow} ${JSON.stringify(metrics)}`)
  }
  return metrics
}

const browser = await chromium.launch()
const context = await browser.newContext({ viewport: { width: 1440, height: 900 } })
const page = await context.newPage()
const errors = []
page.on('pageerror', (error) => errors.push(`${page.url()} ${error.message}`))

try {
  if (!PASSWORD) throw Error('QA_PASSWORD is required')
  await page.goto(`${UI}/sign-in`)
  await page.waitForSelector('input[name=email]')
  await page.fill('input[name=email]', EMAIL)
  await page.fill('input[name=password]', PASSWORD)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.waitForURL((url) => !url.pathname.includes('sign-in'))

  for (const [width, height] of VIEWPORTS) {
    await page.setViewportSize({ width, height })
    for (const theme of ['light', 'dark']) {
      await context.addCookies([{ name: 'vite-ui-theme', value: theme, url: UI }])
      for (const [name, route] of SHELL) {
        await page.goto(`${UI}${route}`)
        await page.waitForTimeout(900)
        const id = `${name}-${width}x${height}-en-${theme}`
        await page.screenshot({ path: path.join(OUT, `${id}.png`) })
        shots.push(id)
        await inspect(page, id)
      }
    }
  }

  // RFQ surfaces, both languages.
  for (const [width, height] of VIEWPORTS) {
    await page.setViewportSize({ width, height })
    for (const theme of ['light', 'dark']) {
      await context.addCookies([{ name: 'vite-ui-theme', value: theme, url: UI }])
      for (const lang of ['ar', 'en']) {
        await page.goto(`${UI}/rfq`)
        await page.getByTestId('rfq-app').waitFor()
        await page.waitForTimeout(1200)
        const isRtl = await page.evaluate(() => document.documentElement.dir === 'rtl')
        if ((lang === 'en' && isRtl) || (lang === 'ar' && !isRtl)) {
          const toggle = page.getByTestId('language-toggle')
          if (await toggle.count()) {
            await toggle.click()
            await page.waitForTimeout(600)
          }
        }
        const register = `rfq-register-${width}x${height}-${lang}-${theme}`
        await page.screenshot({ path: path.join(OUT, `${register}.png`) })
        shots.push(register)
        await inspect(page, register)

        await page.evaluate(() => {
          const button = [...document.querySelectorAll('button')].find((element) =>
            ['نظرة عامة', 'Overview'].includes(element.textContent.trim())
          )
          button && button.click()
        })
        await page.waitForTimeout(900)
        const overview = `rfq-overview-${width}x${height}-${lang}-${theme}`
        await page.screenshot({ path: path.join(OUT, `${overview}.png`) })
        shots.push(overview)
        await inspect(page, overview)
      }
    }
  }

  if (INCLUDE_ADMIN) {
    await page.goto(await bootstrapLink())
    await page.waitForLoadState('domcontentloaded')
    for (const [width, height] of VIEWPORTS) {
      await page.setViewportSize({ width, height })
      for (const theme of ['light', 'dark']) {
        await context.addCookies([{ name: 'vite-ui-theme', value: theme, url: UI }])
        for (const screen of ADMIN) {
          await page.goto(`${UI}/rfq?view=admin&screen=${screen}`)
          await page.waitForTimeout(1500)
          const id = `admin-${screen}-${width}x${height}-ar-${theme}`
          await page.screenshot({ path: path.join(OUT, `${id}.png`) })
          shots.push(id)
          await inspect(page, id)
        }
      }
    }
  }

  await context.close()
} catch (error) {
  findings.push({ scriptError: error.message })
  console.log('FAIL  matrix run —', error.message)
} finally {
  await browser.close()
}

await writeFile(
  path.join(OUT, 'matrix.json'),
  JSON.stringify({ captured: shots.length, findings, pageErrors: errors.slice(0, 20) }, null, 2)
)
console.log(`=== captured ${shots.length} screenshots; ${findings.length} findings`)
console.log('report: qa/beta1/matrix/matrix.json')
