// Assert the neumorphic skin is actually live in the browser: tokens, shadows, fonts, accent.
// Prints JSON so CI or a human can see the real computed values instead of trusting the CSS file.
import { chromium } from 'playwright'
import { readFile } from 'node:fs/promises'

const UI = process.env.RFQ_UI || 'http://127.0.0.1:8788'
const DATA = process.env.RFQ_TEST_DATA || 'E:/ux/ui/rfq-admin-test-data'

const html = await readFile(`${DATA}/owner-access.html`, 'utf8')
const match = html.match(/href="([^"]*\/api\/ai\/bootstrap\?code=[^"]+)"/)
if (!match) throw Error('owner-access.html has no bootstrap link (restart the bridge)')
const link = match[1].replace(/&amp;/g, '&')

const browser = await chromium.launch()
const context = await browser.newContext({ viewport: { width: 1440, height: 900 } })
const page = await context.newPage()
await page.goto(link)
await page.goto(`${UI}/rfq`)
await page.waitForLoadState('domcontentloaded')
await page.waitForTimeout(600)

const report = await page.evaluate(() => {
  const style = (element) => (element ? getComputedStyle(element) : null)
  const body = style(document.body)
  const cards = [...document.querySelectorAll('[data-slot="card"], [class*="card"]')]
    .slice(0, 3)
    .map((element) => ({
      className: String(element.className).slice(0, 48),
      background: style(element).backgroundColor,
      radius: style(element).borderRadius,
      shadow: style(element).boxShadow.slice(0, 80),
    }))
  const accent = document.querySelector('.nm-hot, button[class*="bg-primary"]')
  return {
    dark: document.documentElement.classList.contains('dark'),
    bodyBackground: body.backgroundColor,
    bodyColor: body.color,
    bodyFont: body.fontFamily,
    cards,
    accent: accent
      ? {
          backgroundImage: style(accent).backgroundImage,
          backgroundColor: style(accent).backgroundColor,
          color: style(accent).color,
          radius: style(accent).borderRadius,
        }
      : null,
  }
})
console.log(JSON.stringify(report, null, 1))
await browser.close()
