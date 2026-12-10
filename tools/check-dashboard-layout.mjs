import {chromium} from 'playwright'
import fs from 'node:fs/promises'
import path from 'node:path'
import assert from 'node:assert/strict'
import {fixtures,summarize} from '../src/features/rfq/model.ts'
const base=process.env.RFQ_LAYOUT_QA_BASE||'http://127.0.0.1:8788'
const checks=[],errors=[],external=[]
const records=Array.from({length:8},(_,i)=>({...structuredClone(fixtures[i%fixtures.length]),id:`LAYOUT-${i}`,status:'pending',title:{ar:`طلب اختبار واجهة ${i}`,en:`Layout QA request ${i}`},offers:i===0?[{id:'LAYOUT-OFFER',company:{ar:'مورد اختبار <img src=x onerror=alert(1)>',en:'QA supplier <img src=x onerror=alert(1)>'},note:{ar:'عرض اصطناعي لاختبار الربط',en:'Synthetic offer for navigation QA'}}]:[]}))
records.push({...structuredClone(records[0]),id:'LAYOUT-ARCHIVED',collection:'archived'}, {...structuredClone(records[0]),id:'LAYOUT-DELETED',collection:'deleted'})
const counts=summarize(records)
const browser=await chromium.launch({headless:true,executablePath:path.join(process.env.LOCALAPPDATA,'ms-playwright/chromium-1234/chrome-win64/chrome.exe')})
async function check(name,fn){await fn();checks.push({name,ok:true});console.log('PASS',name)}
try{
 for(const width of [1440,1100,390,1800]){
  const c=await browser.newContext({viewport:{width,height:1000},colorScheme:'dark'})
  await c.addInitScript(data=>localStorage.setItem('rfq-prototype-requests-v1',JSON.stringify(data)),records)
  await c.route('**/*',route=>{const url=new URL(route.request().url());if(!['127.0.0.1','localhost'].includes(url.hostname)){external.push(url.origin);return route.abort()}return route.continue()})
  const p=await c.newPage();p.on('pageerror',e=>errors.push(e.message))
  for(const lang of ['ar','en']){
   await p.goto(base+'/rfq');await p.getByTestId('rfq-app').waitFor()
   if(lang==='en')await p.getByTestId('language-toggle').click()
   const tag=`${lang} ${width}`
   await check('Statistics preserve both cards with distinct destinations '+tag,async()=>{
    assert.equal(await p.locator('.rfq-stat').count(),4)
    const number=new Intl.NumberFormat(lang==='ar'?'ar-EG':'en-US');assert.equal((await p.locator('.rfq-stat').first().locator('strong').innerText()).trim(),number.format(counts.total));assert.equal((await p.locator('.rfq-stat').last().locator('strong').innerText()).trim(),number.format(counts.offers))
    await p.locator('.rfq-stat').last().click()
    assert.equal(await p.getByTestId('offers-view').count(),1)
    assert.equal(await p.locator('[data-testid^="supplier-offer-"]').count(),counts.offers)
    assert.match(await p.getByTestId('offers-view').innerText(),/LAYOUT-OFFER/)
    assert.match(await p.getByTestId('offers-view').innerText(),/<img src=x onerror=alert\(1\)>/)
    assert.equal(await p.getByTestId('offers-view').locator('img').count(),0)
   })
   await check('Offer uses primary offer preview and icon back returns to offers '+tag,async()=>{
    await p.getByTestId('offer-preview-LAYOUT-0-0').click();await p.frameLocator('.rfq-document-frame').locator('[data-request-ready=true]').waitFor({state:'attached'})
    const back=p.getByTestId('editor-back');assert.equal((await back.innerText()).trim(),'');assert.ok(await back.getAttribute('aria-label'))
    assert.ok((await p.locator('.rfq-document-frame').getAttribute('src')).includes('workspace=offer'));assert.equal(await p.getByRole('dialog').count(),0)
    await back.hover();await p.getByRole('tooltip').waitFor();await back.click();await p.getByTestId('offers-view').waitFor()
   })
   const nav=async(id)=>{if(width<=900){await p.getByTestId('mobile-menu').click();await p.getByRole('dialog').getByTestId(id).click()}else await p.getByTestId(id).click()}
   await nav('nav-overview')
   await check('Full-width inline approvals include all pending records '+tag,async()=>{
    const requests=p.getByTestId('overview-requests'),approvals=p.getByTestId('overview-approvals')
    assert.equal(await approvals.isVisible(),true)
    const a=await approvals.boundingBox(),r=await requests.boundingBox()
    assert.ok(a.y>=r.y+r.height-1);assert.ok(Math.abs(a.x-r.x)<2);assert.ok(Math.abs(a.width-r.width)<2)
    assert.equal(await approvals.locator('[data-testid^="request-row-"]').count(),counts.pending)
    assert.equal(await approvals.getByTestId('request-row-LAYOUT-ARCHIVED').count(),0)
    assert.equal(await approvals.getByTestId('request-row-LAYOUT-DELETED').count(),0)
    assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth))
   })
   await check('Sync is icon only, tooltip works and dialog remains truthful '+tag,async()=>{
    const sync=p.getByTestId('sync-button');assert.equal((await sync.innerText()).trim(),'');await sync.hover();await p.getByRole('tooltip').waitFor();await sync.click()
    const dialog=p.getByRole('dialog');await dialog.waitFor();assert.match(await dialog.innerText(),/API/);await p.keyboard.press('Escape');await dialog.waitFor({state:'hidden'})
   })
   await check('Total requests opens the request register '+tag,async()=>{
    await p.locator('.rfq-stat').first().click();assert.equal(await p.getByTestId('offers-view').count(),0);assert.equal(await p.locator('[data-testid^="request-row-"]').count(),counts.total)
   })
  }
  await c.close()
 }
 for(const lang of ['ar','en']){const c=await browser.newContext({viewport:{width:390,height:844}});await c.addInitScript(()=>localStorage.setItem('rfq-prototype-requests-v1','[]'));const p=await c.newPage();p.on('pageerror',e=>errors.push(e.message));await p.goto(base+'/rfq');await p.getByTestId('rfq-app').waitFor();if(lang==='en')await p.getByTestId('language-toggle').click();await check('Empty data stays empty, without invented offers/approvals '+lang,async()=>{assert.equal(await p.getByTestId('overview-approvals-empty').isVisible(),true);await p.locator('.rfq-stat').last().click();assert.equal(await p.getByTestId('offers-empty').isVisible(),true);assert.equal(await p.locator('[data-testid^=supplier-offer-]').count(),0)});await c.close()}
 assert.deepEqual(errors,[]);assert.deepEqual(external,[])
}catch(e){checks.push({name:'Layout acceptance failure',ok:false,error:e.message});console.error(e);process.exitCode=1}
finally{await browser.close()}
const report={ok:checks.length===42&&checks.every(c=>c.ok)&&!errors.length&&!external.length,scope:'Isolated synthetic browser records; dashboard layout only, no user profile or live MCP store writes',checks,errors,external}
await fs.writeFile('qa/dashboard-layout-checks.json',JSON.stringify(report,null,2));if(!report.ok)process.exitCode=1
