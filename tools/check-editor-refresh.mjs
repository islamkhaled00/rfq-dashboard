import {chromium} from 'playwright'
import fs from 'node:fs'
import path from 'node:path'
import assert from 'node:assert/strict'
const root=path.resolve(import.meta.dirname,'..'),qa=path.join(root,'qa')
const browser=await chromium.launch({headless:true,executablePath:path.join(process.env.LOCALAPPDATA,'ms-playwright/chromium-1234/chrome-win64/chrome.exe')})
const checks=[],errors=[]
const base=process.env.RFQ_QA_BASE||'http://127.0.0.1:8788'
async function check(name,fn){await fn();checks.push({name,ok:true});console.log('PASS',name)}
let page
try{
 for(const viewport of [{width:1440,height:1000},{width:390,height:844}]){
  const context=await browser.newContext({viewport});page=await context.newPage();page.on('pageerror',e=>errors.push(e.message))
  await page.goto(base+'/rfq');await page.getByTestId('rfq-app').waitFor()
  if(viewport.width<900){await page.getByTestId('mobile-menu').click();await page.getByRole('dialog').getByTestId('nav-workspace').click({timeout:3000})}
  else await page.getByTestId('nav-workspace').click({timeout:3000})
  await check('Direct sidebar editor opens full page '+viewport.width,async()=>{
   assert.equal(await page.getByTestId('rfq-app').getAttribute('data-editor-focus'),'true')
   assert.equal(await page.locator('.rfq-sidebar').isVisible(),false)
   const rect=await page.locator('.rfq-document-frame').boundingBox();assert.ok(rect.width>=viewport.width-4,JSON.stringify(rect));assert.ok(rect.height>=viewport.height*.60,JSON.stringify(rect))
  })
  let frame=page.frameLocator('.rfq-document-frame');await frame.locator('#startup-message[hidden]').waitFor({state:'attached'})
  await check('Generic branding and navy palette '+viewport.width,async()=>{
   const body=await frame.locator('body').innerText();assert.ok(!/صنع في مصر|Made in Egypt/i.test(body));assert.ok((await frame.locator('title').textContent()).includes('RFQ Desk'))
   assert.equal(await frame.locator('img[src*="logo-site"]').count(),0)
   assert.equal(await frame.locator('.primary').first().evaluate(e=>getComputedStyle(e).backgroundColor),'rgb(16, 43, 78)')
  })
  if(viewport.width===1440){
   await page.screenshot({path:path.join(qa,'rfq-editor-fullpage-light.png'),fullPage:false})
   await page.getByTestId('focus-theme-toggle').click()
   await frame.locator('html[data-theme=dark]').waitFor()
   await check('Dark palette matches shell',async()=>assert.equal(await frame.locator('body').evaluate(e=>getComputedStyle(e).backgroundColor),'rgb(13, 20, 32)'))
   await page.evaluate(()=>Promise.all(document.getAnimations().map(a=>a.finished.catch(()=>{}))))
   await frame.locator('body').evaluate(()=>Promise.all(document.getAnimations().map(a=>a.finished.catch(()=>{}))))
   await page.screenshot({path:path.join(qa,'rfq-editor-fullpage-dark.png'),fullPage:false})
   await page.getByTestId('focus-theme-toggle').click()
   await page.getByTestId('workspace-preview').click();frame=page.frameLocator('.rfq-document-frame');await frame.locator('[data-request-ready=true]').waitFor()
   await check('Preview branding removed in Arabic and English',async()=>{
    assert.ok(!/صنع في مصر|Made in Egypt/i.test(await frame.locator('body').innerText()))
    assert.equal(await frame.locator('img[src*="logo-site"]').count(),0)
    await page.getByTestId('focus-language-toggle').click();frame=page.frameLocator('.rfq-document-frame');await frame.locator('html[lang=en]').waitFor();await frame.locator('[data-request-ready=true]').waitFor();assert.ok(!/Made in Egypt/i.test(await frame.locator('body').innerText()))
   })
   await page.getByTestId('focus-language-toggle').click()
  }else await page.screenshot({path:path.join(qa,'rfq-editor-fullpage-mobile.png'),fullPage:false})
  await page.getByTestId('editor-back').click()
  await check('Return to dashboard '+viewport.width,async()=>assert.equal(await page.getByTestId('rfq-app').getAttribute('data-editor-focus'),'false'))
  await context.close()
 }
 assert.deepEqual(errors,[])
 fs.writeFileSync(path.join(qa,'editor-refresh-checks.json'),JSON.stringify({ok:true,checks,errors},null,2))
}catch(e){fs.writeFileSync(path.join(qa,'editor-refresh-checks.json'),JSON.stringify({ok:false,checks,error:e.stack,errors},null,2));console.error(e);process.exitCode=1}
finally{await browser.close()}
