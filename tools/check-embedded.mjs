import {chromium} from 'playwright'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
const root=path.resolve(import.meta.dirname,'..'),output=path.join(root,'qa'),base=process.env.RFQ_QA_BASE||'http://127.0.0.1:8788'
fs.mkdirSync(output,{recursive:true})
const browserPath=path.join(process.env.LOCALAPPDATA,'ms-playwright/chromium-1234/chrome-win64/chrome.exe')
const browser=await chromium.launch({headless:true,executablePath:browserPath})
const context=await browser.newContext({viewport:{width:1280,height:1000}})
const errors=[],external=[]
const page=await context.newPage()
page.on('pageerror',e=>errors.push(e.message))
await context.route('**/*',route=>{const u=new URL(route.request().url());if(!['127.0.0.1','localhost'].includes(u.hostname)){external.push(u.origin);return route.abort()}return route.continue()})
const fixture={id:'H104',fields:{title:'طلب اختبار لتوريد مواد التعبئة',company:'شركة تجريبية',email:'buyer@fixture.invalid',phone:'+20000000000',reference:'RFQ-H104',expiry:'2099-12-20',status:'active',publication:'publish','delivery-location':'القاهرة — بيانات تجريبية'},html:'<h2 dir="auto">Fixture specifications</h2><p dir="auto">مواصفات طلب تجريبي فقط، غير متصل بأي منصة.</p>',sectors:['التعبئة والتغليف'],attachments:[]}
await context.addInitScript(record=>localStorage.setItem('rfq-prototype-record:H104',JSON.stringify(record)),fixture)
try{
 await page.goto(base+'/rfq-module/editor.html?record=H104')
 await page.waitForFunction(()=>!!document.querySelector('#rfq fieldset')&&!document.querySelector('#rfq fieldset').disabled)
 assert.equal(await page.locator('#title').inputValue(),fixture.fields.title)
 await page.locator('#preview').click()
 const frame=page.frameLocator('#request-frame')
 await frame.locator('[data-request-ready=true]').waitFor({timeout:10000})
 assert.equal(await frame.locator('a[href="mailto:buyer@fixture.invalid"]').count(),1)
 await page.screenshot({path:path.join(output,'supplied-editor.png'),fullPage:false})
 await page.goto(base+'/rfq-module/preview.html?request=H104&audience=guest')
 await page.locator('[data-request-ready=true]').waitFor()
 assert.equal(await page.locator('a[href^="mailto:"]').count(),0)
 assert.ok(!(await page.locator('main').innerText()).includes('buyer@fixture.invalid'))
 await page.goto(base+'/rfq-module/preview.html?request=H104&audience=member')
 await page.locator('[data-request-ready=true]').waitFor()
 assert.equal(await page.locator('a[href="mailto:buyer@fixture.invalid"]').count(),1)
 assert.equal(await page.locator('#submit-bid').isHidden(),true)
 await page.screenshot({path:path.join(output,'supplied-preview.png'),fullPage:false})
 assert.deepEqual(errors,[])
 assert.deepEqual(external,[])
 fs.writeFileSync(path.join(output,'embedded-checks.json'),JSON.stringify({ok:true,scope:'original editor/preview with local fixture adapter; guest projection demonstration, not authorization',checks:['editor loaded fixture','nested original preview','guest fixture projection','member contact links','quote form collapsed','zero page errors','zero external requests']},null,2))
 console.log('PASS embedded editor/preview: fixture load, nested preview, guest/member projection, collapsed form, no errors/network')
}finally{await context.close();await browser.close()}
