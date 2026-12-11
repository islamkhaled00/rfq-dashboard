// Accessibility pass for beta.1: axe-core (WCAG 2.1 A/AA) on every reachable surface, keyboard
// traversal of the sign-in card, focus visibility and reduced-motion behaviour.
//
//   QA_PASSWORD=... node tools/a11y-check.mjs
//
// Writes qa/beta1/a11y-report.json and prints a compact summary. No result is asserted green:
// violations are reported with their impact, selector and help URL.
import { chromium } from 'playwright'
import { readFile, writeFile, mkdir } from 'node:fs/promises'
import path from 'node:path'

const UI = process.env.RFQ_UI || 'http://127.0.0.1:8788'
const EMAIL = process.env.QA_EMAIL || 'qa.supervisor@example.invalid'
const PASSWORD = process.env.QA_PASSWORD
const OUT = path.join(process.cwd(), 'qa', 'beta1')
const AXE = await readFile(path.join(process.cwd(), 'tools', 'vendor', 'axe.min.js'), 'utf8')

const report = { pages: [], keyboard: {}, reducedMotion: {}, contrastSamples: [] }

async function runAxe(page, name) {
  await page.addScriptTag({ content: AXE })
  const result = await page.evaluate(async () => {
    // eslint-disable-next-line no-undef
    const outcome = await axe.run(document, {
      runOnly: {
        type: 'tag',
        values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'],
      },
      resultTypes: ['violations'],
    })
    return outcome.violations.map((violation) => ({
      id: violation.id,
      impact: violation.impact,
      help: violation.help,
      helpUrl: violation.helpUrl,
      nodes: violation.nodes.slice(0, 6).map((node) => ({
        target: node.target.join(' '),
        summary: node.failureSummary?.split('\n').slice(0, 3).join(' '),
      })),
      count: violation.nodes.length,
    }))
  })
  report.pages.push({ name, url: page.url(), violations: result })
  console.log(
    `${result.length ? 'FAIL' : 'PASS'}  axe ${name}: ${result.length} violation type(s)` +
      (result.length ? ' — ' + result.map((v) => `${v.id}(${v.count})`).join(', ') : '')
  )
  return result
}

async function measureContrast(page, samples) {
  const values = await page.evaluate((list) => {
    const luminance = (rgb) => {
      const [r, g, b] = rgb
        .map((v) => v / 255)
        .map((v) => (v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4)))
      return 0.2126 * r + 0.7152 * g + 0.0722 * b
    }
    const parse = (value) => (value.match(/[\d.]+/g) || []).slice(0, 3).map(Number)
    return list.map((selector) => {
      const element = document.querySelector(selector)
      if (!element) return { selector, missing: true }
      const style = getComputedStyle(element)
      const fg = parse(style.color)
      const bgElement = element.closest('.nm-kpi, [data-slot=card], body') || document.body
      const bg = parse(getComputedStyle(bgElement).backgroundColor)
      const l1 = luminance(fg)
      const l2 = luminance(bg)
      const ratio = (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05)
      return {
        selector,
        color: style.color,
        background: getComputedStyle(bgElement).backgroundColor,
        ratio: Math.round(ratio * 100) / 100,
        size: style.fontSize,
        weight: style.fontWeight,
      }
    })
  }, samples)
  report.contrastSamples.push(...values)
  return values
}

await mkdir(OUT, { recursive: true })
const browser = await chromium.launch()
const context = await browser.newContext({ viewport: { width: 1440, height: 900 } })
const page = await context.newPage()
const consoleErrors = []
page.on('pageerror', (error) => consoleErrors.push(error.message))

try {
  if (!PASSWORD) throw Error('QA_PASSWORD is required')

  // Public pages.
  await page.goto(`${UI}/sign-in`)
  await page.waitForSelector('input[name=email]')
  await runAxe(page, 'sign-in')

  // Keyboard: every control reachable, visible focus ring, flip control operable by keyboard.
  const focusRing = []
  for (let step = 0; step < 14; step += 1) {
    await page.keyboard.press('Tab')
    const state = await page.evaluate(() => {
      const element = document.activeElement
      if (!element || element === document.body) return null
      const style = getComputedStyle(element)
      return {
        tag: element.tagName,
        label:
          element.getAttribute('aria-label') ||
          element.getAttribute('name') ||
          element.textContent?.trim().slice(0, 40),
        outline: `${style.outlineStyle} ${style.outlineWidth} ${style.outlineColor}`,
        offset: style.outlineOffset,
      }
    })
    if (state) focusRing.push(state)
  }
  report.keyboard.signInTabOrder = focusRing
  const visibleRing = focusRing.filter(
    (state) => state.outline.startsWith('solid') && parseFloat(state.outline.split(' ')[1]) >= 2
  ).length
  console.log(
    `${visibleRing >= Math.min(6, focusRing.length) ? 'PASS' : 'FAIL'}  keyboard: ${focusRing.length} focusable stops, ${visibleRing} with a >=2px outline`
  )

  // Flip control by keyboard.
  const flip = page.getByRole('button', { name: /forgot|recover|lost/i }).first()
  await flip.focus()
  await page.keyboard.press('Enter')
  await page.waitForTimeout(400)
  const flipped = await page.evaluate(
    () => !!document.querySelector('.nm-login__form.is-flipped')
  )
  console.log(`${flipped ? 'PASS' : 'FAIL'}  login flip card responds to Enter`)
  report.keyboard.flipByKeyboard = flipped
  await page.getByRole('button', { name: /back to sign in/i }).click()
  await page.waitForTimeout(400)

  // Sign in and audit the app surfaces.
  await page.fill('input[name=email]', EMAIL)
  await page.fill('input[name=password]', PASSWORD)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.waitForURL((url) => !url.pathname.includes('sign-in'))
  await page.waitForTimeout(800)

  for (const [name, route] of [
    ['dashboard', '/'],
    ['users', '/users'],
    ['settings', '/settings'],
    ['rfq-register', '/rfq'],
  ]) {
    await page.goto(`${UI}${route}`)
    await page.waitForTimeout(1200)
    await runAxe(page, name)
    if (name === 'dashboard') {
      const samples = await measureContrast(page, [
        '.nm-kpi__label',
        '.nm-kpi__value',
        '.nm-kpi__note',
        '[data-slot=sidebar-menu-button][data-active=true]',
      ])
      console.log('contrast samples', JSON.stringify(samples))
    }
  }

  // RFQ overview KPI cards.
  await page.goto(`${UI}/rfq`)
  await page.waitForTimeout(800)
  await page.evaluate(() => {
    const button = [...document.querySelectorAll('button')].find(
      (element) => element.textContent.trim() === 'نظرة عامة'
    )
    button && button.click()
  })
  await page.waitForTimeout(900)
  await runAxe(page, 'rfq-overview')
  report.contrastSamples.push(
    ...(await measureContrast(page, ['.nm-kpi__label', '.nm-kpi__value', '.nm-kpi__note', '.rfq-small']))
  )

  // Owner screens, when a fresh single-use bootstrap link is available.
  try {
    const ownerHtml = await readFile(
      path.join(process.env.RFQ_TEST_DATA || 'E:/ux/ui/rfq-admin-test-data', 'owner-access.html'),
      'utf8'
    )
    const ownerLink = ownerHtml.match(/href="([^"]*\/api\/ai\/bootstrap\?code=[^"]+)"/)?.[1]
    if (ownerLink) {
      await page.goto(ownerLink.replace(/&amp;/g, '&'))
      await page.waitForLoadState('domcontentloaded')
      for (const screen of ['control-center', 'api-keys', 'integrations', 'platforms', 'emails', 'suppliers', 'quotations']) {
        await page.goto(`${UI}/rfq?view=admin&screen=${screen}`)
        await page.waitForTimeout(1600)
        const gate = await page.locator('[data-testid=admin-gate]').count()
        if (gate) {
          console.log(`SKIP  axe admin/${screen}: owner session not available`)
          continue
        }
        await runAxe(page, `admin/${screen}`)
      }
    }
  } catch (error) {
    console.log('SKIP  owner screens —', error.message)
  }

  // Reduced motion: no transitions left on the press/raise controls.
  const motionContext = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    reducedMotion: 'reduce',
  })
  const motionPage = await motionContext.newPage()
  await motionPage.goto(`${UI}/sign-in`)
  await motionPage.waitForSelector('input[name=email]')
  const motion = await motionPage.evaluate(() => ({
    mediaMatches: matchMedia('(prefers-reduced-motion: reduce)').matches,
    cardTransition: getComputedStyle(document.querySelector('.nm-login__form')).transition,
    submitTransition: getComputedStyle(document.querySelector('.nm-submit')).transitionDuration,
  }))
  report.reducedMotion = motion
  console.log(
    `${motion.mediaMatches && (motion.cardTransition === 'none' || motion.cardTransition.startsWith('all 0s')) ? 'PASS' : 'FAIL'}  reduced motion: ${JSON.stringify(motion)}`
  )
  await motionContext.close()
} catch (error) {
  report.error = error.message
  console.log('FAIL  a11y run —', error.message)
} finally {
  await browser.close()
}

report.consoleErrors = consoleErrors
await writeFile(path.join(OUT, 'a11y-report.json'), JSON.stringify(report, null, 2))
const total = report.pages.reduce((sum, entry) => sum + entry.violations.length, 0)
console.log(`=== axe violation types across ${report.pages.length} pages: ${total}`)
console.log(`report: qa/beta1/a11y-report.json`)
