// Semantics pass on the Chromium accessibility tree (not a screen-reader session): landmarks,
// headings, accessible names and table structure on the surfaces a keyboard/SR user meets.
//
//   QA_PASSWORD=... node tools/ax-tree-check.mjs
import { chromium } from 'playwright'

const UI = process.env.RFQ_UI || 'http://127.0.0.1:8789'
const EMAIL = process.env.QA_EMAIL || 'qa.supervisor@example.invalid'
const PASSWORD = process.env.QA_PASSWORD
const results = []
const record = (name, ok, detail = '') => {
  results.push({ name, ok, detail })
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? ' — ' + detail : ''}`)
}

const browser = await chromium.launch()
const context = await browser.newContext({ viewport: { width: 1440, height: 900 } })
const page = await context.newPage()
const cdp = await context.newCDPSession(page)

async function tree() {
  const { nodes } = await cdp.send('Accessibility.getFullAXTree')
  return nodes
    .filter((node) => !node.ignored && node.role?.value !== 'none')
    .map((node) => ({
      role: node.role?.value,
      name: (node.name?.value || '').trim().slice(0, 60),
      level: node.properties?.find((property) => property.name === 'level')?.value?.value,
    }))
}

async function audit(name, expectations = {}) {
  const nodes = await tree()
  record(`${name}: has a main landmark`, nodes.some((node) => node.role === 'main'))
  if (expectations.nav !== false) {
    record(`${name}: has a navigation landmark`, nodes.some((node) => node.role === 'navigation'))
  }
  record(`${name}: has a level-1 heading`, nodes.some((node) => node.role === 'heading' && node.level === 1))
  const namelessButtons = nodes.filter((node) => node.role === 'button' && !node.name)
  record(`${name}: every button has an accessible name`, namelessButtons.length === 0, `${namelessButtons.length} nameless`)
  const namelessFields = nodes.filter(
    (node) => ['textbox', 'combobox', 'checkbox'].includes(node.role) && !node.name
  )
  record(`${name}: every field has an accessible name`, namelessFields.length === 0, `${namelessFields.length} nameless`)
  if (expectations?.table) {
    const headers = nodes.filter((node) => node.role === 'columnheader')
    record(`${name}: table exposes column headers`, headers.length >= 4, `${headers.length} headers`)
  }
}

try {
  if (!PASSWORD) throw Error('QA_PASSWORD is required')
  await page.goto(`${UI}/sign-in`)
  await page.waitForSelector('input[name=email]')
  await audit('sign-in', { nav: false })

  await page.fill('input[name=email]', EMAIL)
  await page.fill('input[name=password]', PASSWORD)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.waitForURL((url) => !url.pathname.includes('sign-in'))

  await page.goto(`${UI}/rfq`)
  await page.getByTestId('rfq-app').waitFor()
  await page.waitForTimeout(1200)
  await audit('rfq-register', { table: true })

  await page.evaluate(() => {
    const button = [...document.querySelectorAll('button')].find((element) => element.textContent.trim() === 'نظرة عامة')
    button && button.click()
  })
  await page.waitForTimeout(900)
  await audit('rfq-overview')
} catch (error) {
  record('run completed', false, error.message)
} finally {
  await browser.close()
}

const pass = results.filter((item) => item.ok).length
console.log(`=== pass=${pass} fail=${results.length - pass}`)
process.exit(pass === results.length ? 0 : 1)
