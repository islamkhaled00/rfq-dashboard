import { chromium } from 'playwright'

const BASE = 'http://127.0.0.1:8788'
const theme = process.argv[2] || 'light'
const page = process.argv[3] || 'editor'
const w = Number(process.argv[4] || 1440)
const h = Number(process.argv[5] || 900)
const tag = process.argv[6] || 'probe'

const browser = await chromium.launch({ headless: true })
const ctx = await browser.newContext({ viewport: { width: w, height: h } })
await ctx.addInitScript((t) => {
  try { localStorage.setItem('stitch-rfq-appearance', t) } catch {}
}, theme)
const p = await ctx.newPage()
const errors = []
p.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()) })
p.on('pageerror', (e) => errors.push('pageerror: ' + e.message))
await p.goto(`${BASE}/rfq-module/${page}.html`, { waitUntil: 'networkidle' })
await p.evaluate((t) => { document.documentElement.dataset.theme = t }, theme)
await p.waitForTimeout(600)

const dump = await p.evaluate(() => {
  const pick = (sel) => {
    const el = document.querySelector(sel)
    if (!el) return { sel, missing: true }
    const cs = getComputedStyle(el)
    return {
      sel,
      bg: cs.backgroundColor,
      color: cs.color,
      radius: cs.borderTopLeftRadius,
      shadow: cs.boxShadow,
      border: `${cs.borderTopWidth} ${cs.borderTopStyle} ${cs.borderTopColor}`,
      font: cs.fontFamily,
      rect: [Math.round(el.getBoundingClientRect().width), Math.round(el.getBoundingClientRect().height)],
    }
  }
  const de = document.documentElement
  return {
    theme: de.dataset.theme,
    screen: de.dataset.stitchScreen,
    dir: de.getAttribute('dir'),
    scrollW: de.scrollWidth,
    clientW: de.clientWidth,
    bodyScrollW: document.body.scrollWidth,
    docOverflow: de.scrollWidth - de.clientWidth,
    bodyBg: getComputedStyle(document.body).backgroundColor,
    bodyFont: getComputedStyle(document.body).fontFamily,
    probes: ['.toolbar', '.toolbar button', '#editor', '#title', 'select', '.paper', '.primary', '.mode', '.file', '.action-pair button', 'label', 'body > header', '.section-head', '.hint', '.intro h1', '.rfq-prototype-notice'].map(pick),
  }
})
console.log(JSON.stringify(dump, null, 2))
await p.screenshot({ path: `qa/beta1/tmp-${tag}-${page}-${theme}-${w}.png`, fullPage: true })
console.log('errors:', JSON.stringify(errors))
await browser.close()
