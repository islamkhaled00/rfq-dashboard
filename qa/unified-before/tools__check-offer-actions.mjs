import {chromium} from 'playwright'
import fs from 'node:fs/promises'
import path from 'node:path'
import assert from 'node:assert/strict'
import {fixtures} from '../src/features/rfq/model.ts'
const base=process.env.RFQ_QA_BASE||'http://127.0.0.1:8788',key='rfq-prototype-requests-v1'
const offer=(id)=>({id,company:{ar:'مورد اختبار',en:'QA supplier'},note:{ar:'تفاصيل اختبار <img src=x onerror=window.__OFFER_XSS=1>',en:'Synthetic offer details'}})
const records=[{...structuredClone(fixtures[0]),id:'OFFER-A',status:'approved',offers:[offer('SHARED'),offer('OTHER')]},{...structuredClone(fixtures[1]),id:'OFFER-B',offers:[offer('SHARED')]}]
const original=structuredClone(records),checks=[],errors=[];let completed=false
const b=await chromium.launch({headless:true,executablePath:path.join(process.env.LOCALAPPDATA,'ms-playwright/chromium-1234/chrome-win64/chrome.exe')})
const check=async(name,fn)=>{await fn();checks.push({name,ok:true});console.log('PASS',name)}
try{
 for(const width of [1440,390])for(const lang of ['ar','en']){
  const c=await b.newContext({viewport:{width,height:1000},colorScheme:'dark'})
  await c.addInitScript(({records,key})=>{if(localStorage.getItem(key)===null)localStorage.setItem(key,JSON.stringify(records))},{records,key})
  await c.route('**/*',r=>['127.0.0.1','localhost'].includes(new URL(r.request().url()).hostname)?r.continue():r.abort())
  const p=await c.newPage();p.on('pageerror',e=>errors.push(e.message));await p.goto(base+'/rfq');await p.getByTestId('rfq-app').waitFor();if(lang==='en')await p.getByTestId('language-toggle').click()
  const nav=async(id)=>{if(width<=900){await p.getByTestId('mobile-menu').click();await p.getByRole('dialog').getByTestId('nav-'+id).click();await p.getByRole('dialog').waitFor({state:'hidden'})}else await p.getByTestId('nav-'+id).click()}
  const reload=async()=>{await p.reload();await p.getByTestId('rfq-app').waitFor();if(lang==='en')await p.getByTestId('language-toggle').click();await nav('offers')}
  const read=()=>p.evaluate(key=>JSON.parse(localStorage.getItem(key)),key)
  await nav('offers');const tag=`${lang} ${width}`
  await check('Offer preview is offer-specific, safe and tooltip-backed '+tag,async()=>{
   await p.getByTestId('offer-preview-OFFER-A-0').click();assert.equal(await p.getByRole('dialog').count(),1)
   const dialog=p.getByRole('dialog');assert.match(await dialog.innerText(),/SHARED/);assert.match(await dialog.innerText(),/OFFER-A/);assert.equal(await dialog.locator('img').count(),0);await p.getByTestId('offer-dialog-close').click()
   await p.getByTestId('offer-edit-OFFER-A-0').hover();await p.getByRole('tooltip').waitFor();await p.keyboard.press('Escape')
  })
  await check('Offer edit persists both languages across reload '+tag,async()=>{
   await p.getByTestId('offer-edit-OFFER-A-0').click();for(const [field,value]of Object.entries({'company-ar':'مورد معدل','company-en':'Edited supplier','note-ar':'تفاصيل عرض معدلة','note-en':'Edited offer details'}))await p.getByTestId('offer-'+field).fill(value)
   await p.getByTestId('offer-edit-save').click();await p.getByRole('dialog').waitFor({state:'hidden'});await reload();assert.match(await p.getByTestId('supplier-offer-OFFER-A-0').innerText(),lang==='ar'?/مورد معدل/:/Edited supplier/)
   const data=await read();assert.equal(data[0].offers[0].company.en,'Edited supplier');assert.deepEqual(data[1],original[1]);assert.deepEqual(data[0].offers[1],original[0].offers[1])
  })
  await check('Offer archive hides it, survives reload and updates active counter '+tag,async()=>{
   await p.getByTestId('offer-archive-OFFER-A-0').click();assert.equal(await p.getByTestId('supplier-offer-OFFER-A-0').count(),0);await reload();assert.equal(await p.getByTestId('supplier-offer-OFFER-A-0').count(),0)
   await nav('overview');assert.equal((await p.locator('.rfq-stat').last().locator('strong').innerText()).trim(),new Intl.NumberFormat(lang==='ar'?'ar-EG':'en-US').format(2));await nav('offers');await p.getByTestId('offers-collection-archived').click();await p.getByTestId('offer-restore-OFFER-A-0').click();await p.getByTestId('offers-collection-active').click();await p.getByTestId('supplier-offer-OFFER-A-0').waitFor()
  })
  await check('Deletion requires confirmation and is recoverable after reload '+tag,async()=>{
   await p.getByTestId('offer-delete-OFFER-A-0').click();await p.getByTestId('offer-delete-cancel').click();await p.getByRole('alertdialog').waitFor({state:'hidden'});assert.equal((await read())[0].offers[0].collection,'active')
   await p.getByTestId('offer-delete-OFFER-A-0').click();await p.getByTestId('offer-delete-confirm').click();await p.getByRole('alertdialog').waitFor({state:'hidden'});await reload();await p.getByTestId('offers-collection-deleted').click();await p.getByTestId('supplier-offer-OFFER-A-0').waitFor()
  })
  await check('Staff cannot delete or restore deleted offers '+tag,async()=>{
   await nav('settings');await p.locator('#rfq-role').selectOption('staff');await nav('offers');assert.equal(await p.getByTestId('offer-delete-OFFER-B-0').isDisabled(),true);assert.equal(await p.getByTestId('offer-edit-OFFER-B-0').isDisabled(),false);await p.getByTestId('offers-collection-deleted').click();assert.equal(await p.getByTestId('offer-restore-OFFER-A-0').isDisabled(),true)
   await nav('settings');await p.locator('#rfq-role').selectOption('manager');await nav('offers');await p.getByTestId('offers-collection-deleted').click();await p.getByTestId('offer-restore-OFFER-A-0').click();await p.getByTestId('offers-collection-active').click()
  })
  await check('Parent request and other offers are unchanged, responsive actions fit '+tag,async()=>{
   const data=await read();for(let i=0;i<data.length;i++){const {offers:ignoreA,...a}=data[i],{offers:ignoreB,...o}=original[i];assert.deepEqual(a,o)}assert.deepEqual(data[1].offers,original[1].offers);assert.deepEqual(data[0].offers[1],original[0].offers[1]);assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));assert.equal(await p.getByTestId('supplier-offer-OFFER-A-0').locator('[data-offer-actions] button').count(),4)
  })
  if(lang==='ar')await p.screenshot({path:`qa/offer-actions-${width}.png`,fullPage:true,animations:'disabled'})
  await c.close()
 }
 for(const scenario of ['corrupt','quota','corrupt-refresh']){
  const c=await b.newContext({viewport:{width:1440,height:1000}})
  await c.addInitScript(({records,key,scenario})=>{if(localStorage.getItem(key)===null)localStorage.setItem(key,scenario==='corrupt'?'{broken':JSON.stringify(records))},{records,key,scenario})
  const p=await c.newPage();p.on('pageerror',e=>errors.push(e.message));await p.goto(base+'/rfq');await p.getByTestId('rfq-app').waitFor();await p.getByTestId('nav-offers').click()
  await check('Storage failure is fail-closed: '+scenario,async()=>{
   if(scenario==='corrupt'){assert.equal(await p.getByTestId('offer-edit-H104-0').isDisabled(),true);assert.equal(await p.getByTestId('offer-archive-H104-0').isDisabled(),true);assert.equal(await p.evaluate(key=>localStorage.getItem(key),key),'{broken')}
   else if(scenario==='corrupt-refresh'){
    await p.evaluate(key=>localStorage.setItem(key,'{broken-after-boot'),key)
    await p.getByTestId('sync-button').click();await p.getByTestId('sync-local-refresh').click();await p.keyboard.press('Escape');await p.getByRole('dialog').waitFor({state:'hidden'})
    assert.equal(await p.getByTestId('offer-archive-OFFER-A-0').isDisabled(),true);assert.equal(await p.getByTestId('offer-edit-OFFER-A-0').isDisabled(),true);assert.equal(await p.evaluate(key=>localStorage.getItem(key),key),'{broken-after-boot')
    await p.evaluate(({key,records})=>localStorage.setItem(key,JSON.stringify(records)),{key,records});await p.getByTestId('sync-button').click();await p.getByTestId('sync-local-refresh').click();await p.getByRole('dialog').waitFor({state:'hidden'});assert.equal(await p.getByTestId('offer-archive-OFFER-A-0').isDisabled(),false);await p.getByTestId('offer-archive-OFFER-A-0').click();assert.equal((await p.evaluate(key=>JSON.parse(localStorage.getItem(key)),key))[0].offers[0].collection,'archived')
   }
   else{
    const before=await p.evaluate(key=>localStorage.getItem(key),key)
    await p.evaluate(key=>{const real=Storage.prototype.setItem;window.__FAIL_OFFER_WRITE=true;Storage.prototype.setItem=function(k,v){if(k===key&&window.__FAIL_OFFER_WRITE)throw new DOMException('Synthetic quota','QuotaExceededError');return real.call(this,k,v)}},key)
    await p.getByTestId('offer-edit-OFFER-A-0').click();await p.getByTestId('offer-company-ar').fill('محاولة لا تُحفظ');await p.getByTestId('offer-edit-save').click();assert.equal(await p.getByRole('dialog').isVisible(),true);assert.equal(await p.evaluate(key=>localStorage.getItem(key),key),before)
    await p.evaluate(()=>window.__FAIL_OFFER_WRITE=false);await p.getByTestId('offer-edit-save').click();await p.getByRole('dialog').waitFor({state:'hidden'});assert.equal((await p.evaluate(key=>JSON.parse(localStorage.getItem(key)),key))[0].offers[0].company.ar,'محاولة لا تُحفظ')
   }
  });await c.close()
 }
 assert.deepEqual(errors,[]);completed=true
}catch(e){checks.push({name:'Offer lifecycle UI failure',ok:false,error:e.message});console.error(e);process.exitCode=1}
finally{await b.close()}
const report={ok:completed&&checks.every(c=>c.ok),scope:'Synthetic isolated local offers; no real profile, parent request changes or MCP writes',checks,errors};await fs.writeFile('qa/offer-actions-checks.json',JSON.stringify(report,null,2));if(!report.ok)process.exitCode=1
