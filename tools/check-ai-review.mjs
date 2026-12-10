// End-to-end UI check against the REAL temporary MCP service. No mocked API.
import {chromium} from 'playwright';
import fs from 'node:fs/promises';
import path from 'node:path';
import assert from 'node:assert/strict';
const state=JSON.parse(await fs.readFile(process.env.RFQ_AI_QA_STATE,'utf8'));
const checks=[],errors=[],external=[];
const UI=process.env.RFQ_AI_QA_UI||'http://127.0.0.1:8788';
const browser=await chromium.launch({headless:true,executablePath:path.join(process.env.LOCALAPPDATA,'ms-playwright/chromium-1234/chrome-win64/chrome.exe')});
const context=await browser.newContext({viewport:{width:1440,height:1000},colorScheme:'light'});
const check=async(name,fn)=>{await fn();checks.push({name,ok:true});console.log('PASS '+name)};
try{
 await context.addCookies(state.cookies);
 await context.route('**/*',route=>{const url=new URL(route.request().url());if(!['127.0.0.1','localhost'].includes(url.hostname)){external.push(url.origin);return route.abort();}return route.continue();});
 const page=await context.newPage();page.on('pageerror',e=>errors.push(e.message));
 await page.goto(UI+'/rfq?view=ai');await page.getByTestId('ai-authenticated').waitFor();
 const get=async(id)=>{const r=await context.request.get(`http://127.0.0.1:8791/api/ai/proposals/${id}`,{headers:{Origin:UI}});assert.equal(r.status(),200);return r.json()};
 const first=state.proposals[0],second=state.proposals[1];
 const delayedWrite=async(method, pathSuffix, trigger)=>{
  let release, reached, finished, routeError;
  const done=new Promise(resolve=>{finished=resolve});
  let started=false;
  const gate=new Promise(resolve=>{release=resolve});
  const ready=new Promise(resolve=>{reached=resolve});
  const url=`http://127.0.0.1:8791/api/ai/proposals/${first.id}${pathSuffix}`;
  const handler=async route=>{
   if(route.request().method()!==method)return route.continue();
   started=true;
   try{const response=await route.fetch();assert.equal(response.status(),200,'Real gated write HTTP status');reached();await gate;await route.fulfill({response});}
   catch(error){routeError=error;reached();await route.abort().catch(()=>{});}
   finally{finished();}
  };
  await page.route(url,handler);
  try{
   await trigger();
   await Promise.race([ready,new Promise((_,reject)=>{const timer=setTimeout(()=>reject(new Error('Real response gate timeout')),10000);timer.unref();})]);
   if(routeError)throw routeError;
   const detail=page.getByTestId('ai-detail');
   const before=await detail.locator('input,textarea,select').evaluateAll(nodes=>nodes.map(n=>n.value));
   const heading=await detail.locator('[data-slot="card-title"]').innerText();
   for(const control of await detail.locator('fieldset input,fieldset textarea,fieldset select').all()){
    assert.equal(await control.isDisabled(),true);
   }
   const title=page.getByTestId('ai-edit-title-ar'), reason=page.getByTestId('ai-review-reason');
   for(const field of [title,reason]){
    await assert.rejects(field.fill('must not replace draft',{timeout:150}));
    await field.evaluate(el=>el.focus());await page.keyboard.type('blocked typing');
   }
   const other=page.getByTestId('ai-proposal-'+second.id);
   assert.equal(await other.isDisabled(),true);
   await assert.rejects(other.click({timeout:150}));await other.evaluate(el=>el.click());
   assert.deepEqual(await detail.locator('input,textarea,select').evaluateAll(nodes=>nodes.map(n=>n.value)),before);
   assert.equal(await detail.locator('[data-slot="card-title"]').innerText(),heading);
   // Keep the gate through a complete poll interval: dirty drafts must survive polling.
   await page.waitForTimeout(3100);
   assert.deepEqual(await detail.locator('input,textarea,select').evaluateAll(nodes=>nodes.map(n=>n.value)),before);
  }finally{release();if(started)await done;await page.unroute(url,handler);}
  if(routeError)throw routeError;
  checks.push({name:`Delayed real ${method} locks fields, reason and proposal selection across polling`,ok:true});
 };

 await check('Real MCP submissions appear in owner review inbox',async()=>{await page.getByTestId('ai-proposal-'+first.id).waitFor();await page.getByTestId('ai-proposal-'+second.id).waitFor();assert.match(await page.getByTestId('ai-proposal-'+first.id).innerText(),/طلب اختبار MCP/);});
 await page.getByTestId('ai-proposal-'+first.id).click();
 await check('Original preview renders escaped untrusted text without fabricated contacts or verification',async()=>{
  await page.getByTestId('ai-preview').click();const frame=page.frameLocator('[data-testid=ai-preview-frame]');await frame.locator('[data-request-ready=true]').waitFor();
  assert.equal(await frame.locator('.request-rich script').count(),0);assert.equal(await frame.locator('.request-rich img').count(),0);assert.match(await frame.locator('.request-rich').innerText(),/window.__AI_XSS/);
  assert.equal(await frame.locator('body').evaluate(()=>Boolean(window.__AI_XSS)),false);
  const body=await frame.locator('body').innerText();assert.ok(!body.includes('@fixture.invalid'));assert.ok(!body.includes('+000'));assert.ok(!body.includes('موثق'));
  await page.getByTestId('ai-preview').click();
 });
 await check('Owner edit persists on server with a new revision',async()=>{
  await page.getByTestId('ai-edit-title-ar').fill('طلب اختبار MCP — تعديل المراجع');await page.getByTestId('ai-save-edit').click();await page.getByRole('status').filter({hasText:'حُفظ التعديل على الخادم'}).waitFor();
  const p=await get(first.id);assert.equal(p.data.title.ar,'طلب اختبار MCP — تعديل المراجع');assert.equal(p.status,'pending_review');assert.ok(p.revision>first.revision);
 });
 await check('Human approval is server-persisted without publication',async()=>{
  await delayedWrite('POST','/review',()=>page.getByTestId('ai-approve').click());await page.getByTestId('ai-detail-status').filter({hasText:'وافقت'}).waitFor();await page.waitForFunction(()=>!document.querySelector('[data-testid=ai-review-reason]').matches(':disabled'));const p=await get(first.id);assert.equal(p.status,'approved');assert.ok(p.reviewed_at);
 });
 await check('Editing an approved document requires fresh approval',async()=>{
  await page.getByTestId('ai-edit-title-en').fill('Revised after owner approval');await delayedWrite('PATCH','',()=>page.getByTestId('ai-save-edit').click());await page.getByTestId('ai-detail-status').filter({hasText:'بانتظار'}).waitFor();const invalidated=await get(first.id);assert.equal(invalidated.status,'pending_review');assert.equal(invalidated.reviewed_at,null);assert.equal(invalidated.review_note,'');assert.equal(invalidated.data.title.en,'Revised after owner approval');await page.waitForFunction(()=>!document.querySelector('[data-testid=ai-edit-title-en]').matches(':disabled'));await page.getByTestId('ai-edit-title-en').fill('Discard this local edit');page.once('dialog',dialog=>dialog.accept());await page.getByRole('button',{name:'إعادة تحميل المحفوظ',exact:true}).click();await page.waitForFunction(()=>document.querySelector('[data-testid=ai-edit-title-en]').value==='Revised after owner approval');await page.getByTestId('ai-approve').click();await page.getByTestId('ai-detail-status').filter({hasText:'وافقت'}).waitFor();
 });
 await check('Rejection requires a reason and persists on server',async()=>{
  await page.getByTestId('ai-proposal-'+second.id).click();assert.equal(await page.getByTestId('ai-reject').isDisabled(),true);await page.getByTestId('ai-review-reason').fill('بيانات غير كافية — اختبار اصطناعي');await page.getByTestId('ai-reject').click();await page.getByTestId('ai-detail-status').filter({hasText:'مرفوض'}).waitFor();const p=await get(second.id);assert.equal(p.status,'rejected');assert.equal(p.review_note,'بيانات غير كافية — اختبار اصطناعي');
 });
 await check('Reload preserves reviewed server states',async()=>{await page.reload();await page.getByTestId('ai-authenticated').waitFor();assert.match(await page.getByTestId('ai-proposal-'+first.id).innerText(),/وافقت/);assert.match(await page.getByTestId('ai-proposal-'+second.id).innerText(),/مرفوض/);});
 await page.screenshot({path:'qa/ai-inbox-desktop.png',animations:'disabled',fullPage:true});
 await check('Arabic and English review page fits mobile viewport',async()=>{await page.setViewportSize({width:390,height:844});assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));await page.getByTestId('language-toggle').click();await page.locator('html[lang=en]').waitFor();await page.getByTestId('ai-authenticated').filter({hasText:'Server-authenticated'}).waitFor();assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));});
 await page.screenshot({path:'qa/ai-inbox-mobile.png',animations:'disabled',fullPage:true});
 await check('Intake toggle changes real server configuration',async()=>{await page.getByTestId('ai-intake-toggle').click();await page.getByTestId('ai-intake-toggle').filter({hasText:'Enable'}).waitFor();const r=await context.request.get('http://127.0.0.1:8791/api/ai/status');assert.equal((await r.json()).enabled,false);});
 await check('Demo manager role without owner cookie cannot read the server inbox',async()=>{
  const guest=await browser.newContext();try{const p=await guest.newPage();await p.goto(UI+'/rfq?view=ai');await p.getByTestId('ai-owner-setup').waitFor();assert.equal(await p.getByTestId('ai-authenticated').count(),0);const denied=await guest.request.get('http://127.0.0.1:8791/api/ai/proposals',{headers:{Origin:UI}});assert.equal(denied.status(),401);}finally{await guest.close();}
 });
 assert.deepEqual(errors,[]);assert.deepEqual(external,[]);
}catch(e){checks.push({name:'Integrated AI UI failure',ok:false,error:e.stack});console.error(e.stack);process.exitCode=1;}
finally{await browser.close();}
const report={ok:checks.length===12&&checks.every(c=>c.ok)&&!errors.length&&!external.length,scope:'Actual local MCP bridge and original preview; synthetic submissions; no ChatGPT account or platform publication',checks,errors,external};await fs.writeFile('qa/ai-ui-checks.json',JSON.stringify(report,null,2));if(!report.ok)process.exitCode=1;
