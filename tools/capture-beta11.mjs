// Beta.1.1 visual acceptance: 5 viewports x light/dark x Arabic/English, RFQ + seven owner
// screens, plus mobile interaction checks. Outputs to qa/beta1/beta11/.
//
// Needs a fresh bridge for the owner session:
//   python -m ai_bridge --port 8798 --ui-origin http://127.0.0.1:8788 --data-dir E:/ux/ui/beta11-admin
import { chromium } from 'playwright'
import { readFile, writeFile, mkdir } from 'node:fs/promises'
import path from 'node:path'

const UI = process.env.RFQ_UI || 'http://127.0.0.1:8788'
const DATA = process.env.RFQ_TEST_DATA || 'E:/ux/ui/beta11-admin'
const OUT = path.join(process.cwd(), 'qa', 'beta1', 'beta11')
const EMAIL = process.env.QA_EMAIL || 'qa.supervisor@example.invalid'
const PASSWORD = process.env.QA_PASSWORD || 'demo1234'
const VIEWPORTS = [[1920,1080],[1440,900],[1280,800],[768,1024],[390,844]]
const ADMIN = ['control-center','api-keys','integrations','platforms','emails','suppliers','quotations']

await mkdir(OUT, { recursive: true })
const findings = []
const shots = []

async function bootstrap() {
  const html = await readFile(path.join(DATA, 'owner-access.html'), 'utf8')
  const m = html.match(/href="([^"]*\/api\/ai\/bootstrap\?code=[^"]+)"/)
  if (!m) throw Error('no bootstrap link')
  return m[1].replace(/&amp;/g, '&')
}

async function measure(page, name) {
  const m = await page.evaluate(() => {
    const vw = document.documentElement.clientWidth
    const small = [...document.querySelectorAll('main *')].filter((el) => {
      if (el.children.length || !el.textContent.trim()) return false
      const s = getComputedStyle(el)
      if (s.display === 'none' || s.visibility === 'hidden') return false
      if (String(el.className).includes('sr-only')) return false
      return parseFloat(s.fontSize) < 10
    }).length
    const clipped = [...document.querySelectorAll('h1,h2,h3,p,span,strong,small,td,th,label')].filter((el) => {
      const s = getComputedStyle(el)
      return !el.children.length && el.clientWidth > 2 && el.scrollWidth > el.clientWidth + 2 &&
        s.overflow !== 'visible' && s.textOverflow !== 'ellipsis' && !String(el.className).includes('sr-only')
    }).length
    const targets = [...document.querySelectorAll('.rfq-row-action,.rfq-nav-item,[data-testid^=admin-tab-]')]
      .filter((el) => { const r = el.getBoundingClientRect(); return r.width > 2 && r.height > 2 })
      .map((el) => {
        const r = el.getBoundingClientRect()
        return Math.round(Math.min(r.width, r.height))
      })
    return {
      overflow: document.documentElement.scrollWidth - vw,
      small, clipped,
      minTarget: targets.length ? Math.min(...targets) : null,
      dir: document.documentElement.dir,
    }
  })
  const narrow = await page.evaluate(() => window.innerWidth <= 640)
  if (m.overflow > 0 || m.small > 0 || m.clipped > 0 || (narrow && m.minTarget !== null && m.minTarget < 40)) {
    findings.push({ name, ...m })
    console.log('FAIL ', name, JSON.stringify(m))
  }
  return m
}

async function setLang(page, lang) {
  const rtl = await page.evaluate(() => document.documentElement.dir === 'rtl')
  if ((lang === 'en' && rtl) || (lang === 'ar' && !rtl)) {
    const toggle = page.getByTestId('language-toggle')
    if (await toggle.count()) { await toggle.click(); await page.waitForTimeout(400) }
  }
}

const browser = await chromium.launch()
const context = await browser.newContext({ viewport: { width: 1440, height: 900 } })
const page = await context.newPage()
const errors = []
page.on('pageerror', (e) => errors.push(`${page.url()} ${e.message}`))

try {
  await page.goto(UI + '/sign-in')
  await page.waitForSelector('input[name=email]')
  await page.fill('input[name=email]', EMAIL)
  await page.fill('input[name=password]', PASSWORD)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.waitForURL((u) => !u.pathname.includes('sign-in'))

  // RFQ register + overview, Arabic and English.
  for (const [w, h] of VIEWPORTS) {
    await page.setViewportSize({ width: w, height: h })
    for (const theme of ['light', 'dark']) {
      await context.addCookies([{ name: 'vite-ui-theme', value: theme, url: UI }])
      for (const lang of ['ar', 'en']) {
        await page.goto(UI + '/rfq')
        await page.getByTestId('rfq-app').waitFor()
        await page.waitForTimeout(900)
        await setLang(page, lang)
        let id = `rfq-register-${w}x${h}-${lang}-${theme}`
        await page.screenshot({ path: path.join(OUT, id + '.png') })
        shots.push(id)
        await measure(page, id)
        await page.evaluate(() => {
          const b = [...document.querySelectorAll('button')].find((x) => ['نظرة عامة', 'Overview'].includes(x.textContent.trim()))
          b && b.click()
        })
        await page.waitForTimeout(700)
        id = `rfq-overview-${w}x${h}-${lang}-${theme}`
        await page.screenshot({ path: path.join(OUT, id + '.png') })
        shots.push(id)
        await measure(page, id)
      }
    }
  }

  // Dashboard (English-only shell surface).
  for (const [w, h] of VIEWPORTS) {
    await page.setViewportSize({ width: w, height: h })
    await page.goto(UI + '/')
    await page.waitForTimeout(900)
    const id = `dashboard-${w}x${h}-light`
    await page.screenshot({ path: path.join(OUT, id + '.png') })
    shots.push(id)
    await measure(page, id)
  }

  // Owner screens, both languages.
  await page.goto(await bootstrap())
  await page.waitForLoadState('domcontentloaded')
  for (const [w, h] of VIEWPORTS) {
    await page.setViewportSize({ width: w, height: h })
    for (const theme of ['light', 'dark']) {
      await context.addCookies([{ name: 'vite-ui-theme', value: theme, url: UI }])
      for (const lang of ['ar', 'en']) {
        for (const screen of ADMIN) {
          await page.goto(`${UI}/rfq?view=admin&screen=${screen}`)
          await page.waitForTimeout(1100)
          await setLang(page, lang)
          const id = `admin-${screen}-${w}x${h}-${lang}-${theme}`
          await page.screenshot({ path: path.join(OUT, id + '.png') })
          shots.push(id)
          const m = await measure(page, id)
          if (m.dir !== (lang === 'ar' ? 'rtl' : 'ltr')) findings.push({ name: id, dirWrong: m.dir })
        }
      }
    }
  }

  // Mobile interaction pass at 390x844.
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto(UI + '/rfq')
  await page.getByTestId('rfq-app').waitFor()
  await page.waitForTimeout(800)
  const filtersVisible = await page.evaluate(() => !!document.querySelector('[data-testid=request-status]')?.getBoundingClientRect().width)
  await page.getByTestId('mobile-menu').click()
  await page.getByRole('dialog').waitFor({ state: 'visible', timeout: 8000 })
  await page.waitForTimeout(400)
  const mobile = await page.evaluate((filtersVisible) => ({
    navVisible: [...document.querySelectorAll('[data-testid=nav-overview]')].some((el) => el.getBoundingClientRect().width > 0),
    filtersVisible,
    rowAction: (() => { const el = document.querySelector('.rfq-row-action'); const r = el?.getBoundingClientRect(); return r ? [Math.round(r.width), Math.round(r.height)] : null })(),
  }), filtersVisible)
  await page.keyboard.press('Escape')
  const menuId = await page.locator('[data-testid^=row-menu-]').first().getAttribute('data-testid')
  await page.getByTestId(menuId).click()
  await page.waitForTimeout(400)
  const menuItems = await page.getByRole('menuitem').count()
  await page.keyboard.press('Escape')
  const adminTabScroll = await (async () => {
    await page.goto(UI + '/rfq?view=admin&screen=control-center')
    await page.waitForTimeout(1200)
    return page.evaluate(() => {
      const tabs = document.querySelector('.rfq-admin-tabs')
      if (!tabs) return null
      return { scrollable: tabs.scrollWidth > tabs.clientWidth, height: Math.round(tabs.getBoundingClientRect().height) }
    })
  })()
  const interaction = { mobile, menuItems, adminTabScroll }
  console.log('interaction', JSON.stringify(interaction))
  if (!mobile.navVisible || !mobile.filtersVisible || menuItems < 2) findings.push({ interaction })
  await page.screenshot({ path: path.join(OUT, 'mobile-interaction.png') })
} catch (error) {
  findings.push({ scriptError: error.message })
  console.log('FAIL  run —', error.message)
} finally {
  await browser.close()
}

await writeFile(path.join(OUT, 'matrix.json'), JSON.stringify({ captured: shots.length, findings, pageErrors: errors.slice(0, 20) }, null, 2))
console.log(`=== captured ${shots.length}; findings ${findings.length}; pageErrors ${errors.length}`)
