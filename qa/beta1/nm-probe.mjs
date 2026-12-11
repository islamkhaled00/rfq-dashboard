import { chromium } from 'playwright'
const BASE = 'http://127.0.0.1:8788'
const b = await chromium.launch({ headless: true })
for (const w of [1440, 390]) {
  const ctx = await b.newContext({ viewport: { width: w, height: 900 } })
  const p = await ctx.newPage()
  await p.goto(BASE + '/rfq', { waitUntil: 'networkidle' })
  const info = await p.evaluate(() => {
    const navs = Array.from(document.querySelectorAll('[data-testid="nav-reports"]')).map((e) => {
      const r = e.getBoundingClientRect()
      const s = getComputedStyle(e)
      return { w: Math.round(r.width), h: Math.round(r.height), vis: s.visibility, disp: s.display, parentCls: e.parentElement?.className, grandCls: e.parentElement?.parentElement?.className }
    })
    const menu = Array.from(document.querySelectorAll('[data-testid="mobile-menu"]')).map((e) => {
      const r = e.getBoundingClientRect()
      return { w: Math.round(r.width), h: Math.round(r.height), disp: getComputedStyle(e).display }
    })
    return { navs, menu, appCls: document.querySelector('.rfq-app')?.className }
  })
  console.log(JSON.stringify({ w, info }))
  await ctx.close()
}
await b.close()
