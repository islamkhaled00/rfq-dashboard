import {chromium} from 'playwright'
import fs from 'node:fs/promises'
import path from 'node:path'
import assert from 'node:assert/strict'
import ts from 'typescript'
import { openRowMenu, rowAction } from './row-action.mjs'
const base=process.env.RFQ_QA_BASE||'http://127.0.0.1:8794', key='rfq-prototype-requests-v1', storageOnly=process.argv.includes('--storage-only'),checks=[],errors=[],external=[]
const src=ts.transpileModule(await fs.readFile('src/features/rfq/model.ts','utf8'),{compilerOptions:{module:ts.ModuleKind.ESNext,target:ts.ScriptTarget.ES2022}}).outputText
const {fixtures}=await import('data:text/javascript;base64,'+Buffer.from(src).toString('base64'))
const browser=await chromium.launch({headless:true})
let ok=false,error=null
try{
 for(const width of [1440,390])for(const lang of ['ar','en']){
  const c=await browser.newContext({viewport:{width,height:1000}})
  await c.route('**/*',route=>{const u=new URL(route.request().url());if(!['127.0.0.1','localhost'].includes(u.hostname)){external.push(u.origin);return route.abort()}return route.continue()})
  const p=await c.newPage();p.setDefaultTimeout(8000);p.on('pageerror',e=>errors.push(e.message));await p.goto(base+'/rfq');await p.getByTestId('rfq-app').waitFor();if(lang==='en')await p.getByTestId('language-toggle').click()
  const nav=async view=>{if(width<900){await p.getByTestId('mobile-menu').click();await p.getByRole('dialog').getByTestId('nav-'+view).click();await p.getByRole('dialog').waitFor({state:'hidden'})}else await p.getByTestId('nav-'+view).click()}
  await nav('requests')
  {const adv=await p.getByTestId('request-advanced').count();if(adv&&!(await p.getByTestId('request-advanced').evaluate(el=>el.parentElement.open)))await p.getByTestId('request-advanced').click()}
  const before=await p.evaluate(key=>localStorage.getItem(key),key)
  await p.evaluate(key=>{const set=Storage.prototype.setItem;window.__BLOCK_REQUEST_STORE=true;Storage.prototype.setItem=function(k,v){if(k===key&&window.__BLOCK_REQUEST_STORE)throw new DOMException('QA quota','QuotaExceededError');return set.call(this,k,v)}},key)
  await rowAction(p, 'H104', 'archive')
  assert.equal(await p.getByTestId('request-row-H104').count(),1,'Rejected archive must retain the request in the active register')
  assert.equal(await p.evaluate(key=>localStorage.getItem(key),key),before)
  await rowAction(p, 'H104', 'delete');await p.getByTestId('delete-confirm').click();assert.equal(await p.getByTestId('request-row-H104').count(),1,'Rejected deletion must retain the request');assert.equal(await p.evaluate(key=>localStorage.getItem(key),key),before)
  await p.evaluate(()=>window.__BLOCK_REQUEST_STORE=false)
  checks.push({name:`Request archive refuses storage failure without disappearing ${lang} ${width}`,ok:true})
  if(!storageOnly){
   await p.getByTestId('request-platform').selectOption('build');await p.getByTestId('request-status').selectOption('published');await p.getByTestId('request-search').fill('H103');await p.getByTestId('request-temporal').selectOption('current')
   await rowAction(p, 'H103', 'archive');await nav('archive');assert.equal(await p.getByTestId('request-row-H103').count(),1);assert.equal(await p.getByTestId('request-temporal').inputValue(),'all');assert.equal(await p.getByTestId('request-status').inputValue(),'all');assert.equal(await p.getByTestId('request-platform').inputValue(),'all');assert.equal(await p.getByTestId('request-search').inputValue(),'');await openRowMenu(p,'H103');assert.equal(await p.getByTestId('row-edit-H103').isDisabled(),true)
   await p.evaluate(key=>{const set=Storage.prototype.setItem;Storage.prototype.setItem=function(k,v){if(k===key)throw new DOMException('QA restore quota','QuotaExceededError');return set.call(this,k,v)}},key);await rowAction(p, 'H103', 'restore');assert.equal(await p.getByTestId('request-row-H103').count(),1,'Rejected restore remains archived');
   await p.reload();if(lang==='en')await p.getByTestId('language-toggle').click();await nav('archive');assert.equal(await p.getByTestId('request-row-H103').count(),1);await rowAction(p, 'H103', 'restore');await nav('requests');assert.equal(await p.getByTestId('request-row-H103').count(),1)
   checks.push({name:`Filtered archive appears immediately, survives reload, restores as draft ${lang} ${width}`,ok:true})
   await p.getByTestId('request-status').selectOption('draft');await p.getByTestId('request-search').fill('H103');await rowAction(p, 'H103', 'delete');await p.getByTestId('delete-confirm').click();await nav('deleted');assert.equal(await p.getByTestId('request-row-H103').count(),1);await p.reload();if(lang==='en')await p.getByTestId('language-toggle').click();await nav('deleted');assert.equal(await p.getByTestId('request-row-H103').count(),1);await rowAction(p, 'H103', 'restore');await nav('requests');assert.equal(await p.getByTestId('request-row-H103').count(),1)
   assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true)
   checks.push({name:`Deleted request appears immediately, survives reload and restores ${lang} ${width}`,ok:true})
  }
  await c.close()
 }
 assert.deepEqual(errors,[]);assert.deepEqual(external,[]);ok=true
}catch(e){error=e.stack;console.error(e);process.exitCode=1}finally{await browser.close();await fs.writeFile(`qa/register-collections-${storageOnly?'storage':'checks'}.json`,JSON.stringify({ok,checks,errors,external,error,scope:'Isolated fixture browser only; user browser data not inspected'},null,2))}
console.log(JSON.stringify({ok,count:checks.length,error}))
