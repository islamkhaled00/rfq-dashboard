// Beta.2.1 P2 visual evidence: the localised sign-in faces and the mobile-density layout,
// captured from the real dev server so the screenshots match the shipped code.
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const OUT = path.join(__dirname, '..', 'qa', 'beta2.1-evidence');
const BASE = process.env.BASE || 'http://127.0.0.1:8788';

(async () => {
  fs.mkdirSync(OUT, { recursive: true });
  const browser = await chromium.launch();
  const shots = [];
  async function shot(name, url, viewport) {
    const page = await browser.newPage({ viewport });
    await page.goto(url, { waitUntil: 'networkidle' });
    await page.waitForTimeout(400);
    const file = path.join(OUT, name);
    await page.screenshot({ path: file, fullPage: true });
    shots.push({ name, lang: await page.getAttribute('html', 'lang'), width: viewport.width });
    await page.close();
  }
  await shot('sign-in-ar-desktop.png', `${BASE}/sign-in`, { width: 1280, height: 900 });
  await shot('sign-in-en-desktop.png', `${BASE}/sign-in?lang=en`, { width: 1280, height: 900 });
  await shot('sign-in-ar-mobile.png', `${BASE}/sign-in`, { width: 390, height: 844 });
  await shot('sign-in-en-mobile.png', `${BASE}/sign-in?lang=en`, { width: 390, height: 844 });
  await shot('editor-mobile.png', `${BASE}/rfq-module/editor.html`, { width: 390, height: 844 });
  await browser.close();
  fs.writeFileSync(path.join(OUT, 'capture.json'), JSON.stringify({ base: BASE, shots }, null, 2));
  console.log(JSON.stringify(shots));
})().catch((error) => { console.error(error); process.exit(1); });
