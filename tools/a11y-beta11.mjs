// Beta.1.1 accessibility extension: mobile (390x844) and dark-mode owner screens, which the
// beta.1 pass did not cover. axe-core 4.10.2, WCAG 2.1 A/AA, real browser.
import { chromium } from 'playwright'
import { readFile } from 'node:fs/promises'
import path from 'node:path'

const UI = process.env.RFQ_UI || 'http://127.0.0.1:8788'
const DATA = process.env.RFQ_TEST_DATA || 'E:/ux/ui/beta11-admin'
const AXE = await readFile(path.join(process.cwd(), 'tools', 'vendor', 'axe.min.js'), 'utf8')
const results = []
const record = (name, violations) => {
  results.push({ name, violations })
  console.log(`${violations.length ? 'FAIL' : 'PASS'}  ${name}: ${violations.length ? violations.map((v) => `${v.id}(${v.nodes.length})`).join(',') : '0 violations'}`)
}
async function axe(page) {
  await page.addScriptTag({ content: AXE })
  return page.evaluate(async () => {
    const out = await axe.run(document, {
      runOnly: { type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'] },
      resultTypes: ['violations'],
    })
    return out.violations.map((v) => ({ id: v.id, nodes: v.nodes, impact: v.impact }))
  })
}
async function bootstrap() {
  const html = await readFile(path.join(DATA, 'owner-access.html'), 'utf8')
  const m = html.match(/href="([^"]*\/api\/ai\/bootstrap\?code=[^"]+)"/)
  if (!m) throw Error('no bootstrap link')
  return m[1].replace(/&amp;/g, '&')
}

const browser = await chromium.launch()
const context = await browser.newContext({ viewport: { width: 390, height: 844 } })
const page = await context.newPage()
try {
  // Public login, both themes.
  for (const theme of ['light', 'dark']) {
    await context.addCookies([{ name: 'vite-ui-theme', value: theme, url: UI }])
    await page.goto(UI + '/sign-in')
    await page.waitForSelector('input[name=email]')
    await page.waitForTimeout(400)
    record(`sign-in 390 ${theme}`, await axe(page))
  }

  await context.addCookies([{ name: 'vite-ui-theme', value: 'light', url: UI }])
  await page.goto(UI + '/sign-in')
  await page.fill('input[name=email]', process.env.QA_EMAIL || 'qa.supervisor@example.invalid')
  await page.fill('input[name=password]', process.env.QA_PASSWORD || 'demo1234')
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.waitForURL((u) => !u.pathname.includes('sign-in'))

  for (const [name, url] of [
    ['dashboard 390', '/'],
    ['rfq-register 390 ar', '/rfq'],
  ]) {
    await page.goto(UI + url)
    await page.waitForTimeout(1200)
    record(name, await axe(page))
  }
  // English + dark register
  await page.goto(UI + '/rfq')
  await page.getByTestId('rfq-app').waitFor()
  const rtl = await page.evaluate(() => document.documentElement.dir === 'rtl')
  if (rtl) await page.getByTestId('language-toggle').click()
  await context.addCookies([{ name: 'vite-ui-theme', value: 'dark', url: UI }])
  await page.reload()
  await page.waitForTimeout(1000)
  record('rfq-register 390 en dark', await axe(page))

  // Owner screens at 390, dark.
  await page.goto(await bootstrap())
  await page.waitForLoadState('domcontentloaded')
  await context.addCookies([{ name: 'vite-ui-theme', value: 'dark', url: UI }])
  for (const screen of ['control-center', 'api-keys', 'integrations', 'platforms', 'emails', 'suppliers', 'quotations']) {
    await page.goto(`${UI}/rfq?view=admin&screen=${screen}`)
    await page.waitForTimeout(1400)
    record(`admin/${screen} 390 dark`, await axe(page))
  }
} catch (error) {
  console.log('FAIL  run —', error.message)
  results.push({ name: 'run', error: error.message })
} finally {
  await browser.close()
}
const failed = results.filter((r) => r.violations && r.violations.length)
console.log(`=== surfaces=${results.length} failing=${failed.length}`)
process.exit(failed.length ? 1 : 0)
