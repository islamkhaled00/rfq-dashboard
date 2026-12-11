// Authenticated shell capture + measurement for the beta.1 neumorphic redesign (module A).
// Signs in through the real /sign-in form with a synthetic local QA identity (the app's own
// mechanism; nothing is bypassed), then visits every protected route.
//
//   node tools/capture-auth-shell.mjs
//
// Env: RFQ_UI (8788), RFQ_TEST_DATA (owner-access.html location), QA_EMAIL, QA_PASSWORD.
// Screenshots land in qa/beta1/ (gitignored). Never prints the password.
import { chromium } from 'playwright'
import { readFile, mkdir } from 'node:fs/promises'
import path from 'node:path'

const UI = process.env.RFQ_UI || 'http://127.0.0.1:8788'
const DATA = process.env.RFQ_TEST_DATA || 'E:/ux/ui/rfq-admin-test-data'
const OUT = path.join(process.cwd(), 'qa', 'beta1')
const EMAIL = process.env.QA_EMAIL || 'qa.supervisor@example.invalid'
const PASSWORD = process.env.QA_PASSWORD

const ROUTES = [
  { id: 'dashboard', url: '/' },
  { id: 'users', url: '/users' },
  { id: 'tasks', url: '/tasks' },
  { id: 'chats', url: '/chats' },
  { id: 'apps', url: '/apps' },
  { id: 'settings', url: '/settings' },
  { id: 'settings-account', url: '/settings/account' },
  { id: 'settings-appearance', url: '/settings/appearance' },
]

const ADMIN_SCREENS = [
  'control-center',
  'api-keys',
  'integrations',
  'platforms',
  'emails',
  'suppliers',
  'quotations',
]

const results = []
const record = (name, ok, detail = '') => {
  results.push({ name, ok, detail })
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? ' — ' + detail : ''}`)
}

async function bootstrapLink() {
  const html = await readFile(path.join(DATA, 'owner-access.html'), 'utf8')
  const m = html.match(/href="([^"]*\/api\/ai\/bootstrap\?code=[^"]+)"/)
  if (!m) throw Error('owner-access.html has no bootstrap link (restart the bridge)')
  return m[1].replace(/&amp;/g, '&')
}

const measure = () =>
  page.evaluate(() => {
    const cs = (el) => (el ? getComputedStyle(el) : null)
    const box = (el) => {
      if (!el) return null
      const r = el.getBoundingClientRect()
      return { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height) }
    }
    const sidebar = document.querySelector('[data-slot=sidebar]')
    const inner = document.querySelector('[data-slot=sidebar-inner]')
    const inset = document.querySelector('[data-slot=sidebar-inset]')
    const active = document.querySelector('[data-slot=sidebar-menu-button][data-active=true]')
    const header = inset ? inset.querySelector(':scope > header') : null
    const flat = [...document.querySelectorAll('main *, [data-slot=sidebar-inner] *')].filter((el) => {
      const s = getComputedStyle(el)
      return (
        s.display !== 'none' &&
        el.getBoundingClientRect().width > 120 &&
        el.getBoundingClientRect().height > 60 &&
        s.boxShadow === 'none' &&
        s.borderTopWidth === '0px' &&
        s.backgroundColor !== 'rgba(0, 0, 0, 0)' &&
        !el.closest('[data-slot=sidebar-menu]')
      )
    }).length
    return {
      variant: sidebar?.getAttribute('data-variant'),
      collapsible: sidebar?.getAttribute('data-collapsible'),
      bodyFont: cs(document.body)?.fontFamily,
      bodyBg: cs(document.body)?.backgroundColor,
      htmlClass: document.documentElement.className,
      dir: document.documentElement.dir || 'ltr',
      overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      sidebar: box(sidebar),
      innerBox: box(inner),
      innerStyle: inner
        ? { radius: cs(inner).borderRadius, shadow: cs(inner).boxShadow.slice(0, 60), border: cs(inner).borderTopWidth }
        : null,
      activeStyle: active
        ? { text: active.textContent.trim().slice(0, 40), shadow: cs(active).boxShadow.slice(0, 60), bg: cs(active).backgroundColor }
        : null,
      headerBox: box(header),
      headerStyle: header ? { radius: cs(header).borderRadius, shadow: cs(header).boxShadow.slice(0, 60) } : null,
      layeredSeconds: performance.getEntriesByType('navigation')[0]?.domContentLoadedEventEnd ?? null,
      flatSurfaces: flat,
    }
  })

await mkdir(OUT, { recursive: true })

const browser = await chromium.launch()
const context = await browser.newContext({ viewport: { width: 1440, height: 900 } })
const page = await context.newPage()
const consoleErrors = []
page.on('console', (m) => m.type() === 'error' && consoleErrors.push(m.text()))
page.on('pageerror', (e) => consoleErrors.push('pageerror: ' + e.message))

let failed = false
try {
  if (!PASSWORD) throw Error('QA_PASSWORD is required (generate one; never commit it)')

  // 1. Real sign-in through the rendered form.
  await page.goto(`${UI}/sign-in`)
  await page.waitForSelector('input[name=email]', { timeout: 20000 })
  await page.fill('input[name=email]', EMAIL)
  await page.fill('input[name=password]', PASSWORD)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.waitForURL((u) => !u.pathname.includes('sign-in'), { timeout: 25000 })
  const cookies = await context.cookies()
  record('sign-in sets the session cookie', cookies.some((c) => c.name === 'thisisjustarandomstring'))

  // 2. Protected routes.
  for (const route of ROUTES) {
    await page.goto(`${UI}${route.url}`)
    await page.waitForLoadState('networkidle').catch(() => {})
    await page.waitForTimeout(600)
    const m = await measure()
    record(`${route.id}: no gate/redirect`, !/sign-in/.test(new URL(page.url()).pathname), page.url())
    record(`${route.id}: no horizontal overflow`, m.overflowX <= 0, `${m.overflowX}px`)
    record(`${route.id}: sidebar is a raised rounded pillar`, !!m.innerStyle && m.innerStyle.radius !== '0px' && m.innerStyle.shadow !== 'none', JSON.stringify(m.innerStyle))
    record(`${route.id}: active nav item is recessed`, !m.activeStyle || m.activeStyle.shadow.includes('inset'), m.activeStyle ? m.activeStyle.text : 'no active item')
    record(`${route.id}: header is a raised bar`, !m.headerStyle || m.headerStyle.shadow !== 'none', JSON.stringify(m.headerStyle))
    await page.screenshot({ path: path.join(OUT, `auth-${route.id}-1440x900-light.png`), fullPage: false })

    // dark
    await context.addCookies([{ name: 'vite-ui-theme', value: 'dark', url: UI }])
    await page.reload()
    await page.waitForTimeout(700)
    const d = await measure()
    record(`${route.id}: dark theme applied`, d.htmlClass.includes('dark'), d.htmlClass)
    record(`${route.id}: dark no horizontal overflow`, d.overflowX <= 0, `${d.overflowX}px`)
    await page.screenshot({ path: path.join(OUT, `auth-${route.id}-1440x900-dark.png`), fullPage: false })
    await context.addCookies([{ name: 'vite-ui-theme', value: 'light', url: UI }])
    await page.reload()
    await page.waitForTimeout(400)
  }

  // 3. Admin screens behind the real owner bootstrap session.
  await page.goto(await bootstrapLink())
  await page.waitForLoadState('domcontentloaded')
  for (const screen of ADMIN_SCREENS) {
    await page.goto(`${UI}/rfq?view=admin&screen=${screen}`)
    await page.waitForTimeout(1500)
    const gate = await page.locator('[data-testid=admin-gate]').count()
    record(`admin/${screen}: no owner gate`, gate === 0)
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth
    )
    record(`admin/${screen}: no horizontal overflow`, overflow <= 0, `${overflow}px`)
    await page.screenshot({ path: path.join(OUT, `auth-admin-${screen}-1440x900-light.png`), fullPage: false })
  }

  record('no console errors', consoleErrors.length === 0, consoleErrors.slice(0, 3).join(' | '))
} catch (error) {
  failed = true
  record('script completed', false, error.message)
} finally {
  await browser.close()
}

const pass = results.filter((r) => r.ok).length
const fail = results.length - pass
console.log(`=== TOTAL pass=${pass} fail=${fail}`)
process.exit(failed || fail ? 1 : 0)
