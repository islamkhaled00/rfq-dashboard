const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch(); const p = await b.newPage({ viewport: { width: 1280, height: 900 } });
  for (const url of ['http://127.0.0.1:8788/sign-in', 'http://127.0.0.1:8788/sign-in?lang=en']) {
    await p.goto(url, { waitUntil: 'networkidle' }); await p.waitForTimeout(500);
    const text = (await p.innerText('body')).replace(/\s+/g, ' ').slice(0, 300);
    console.log(url, '| html lang:', await p.getAttribute('html', 'lang'), '|', text);
  }
  await b.close();
})();
