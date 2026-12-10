import {chromium} from 'playwright'
import fs from 'node:fs'
import path from 'node:path'
import assert from 'node:assert/strict'
const root=path.resolve(import.meta.dirname,'..'),qa=path.join(root,'qa'),checks=[],errors=[]
const browser=await chromium.launch({headless:true,executablePath:path.join(process.env.LOCALAPPDATA,'ms-playwright/chromium-1234/chrome-win64/chrome.exe')})
const context=await browser.newContext({viewport:{width:1280,height:900}}),page=await context.newPage()
page.on('pageerror',e=>errors.push(e.message))
await context.addInitScript(()=>localStorage.setItem('rfq-prototype-record:BOUNDARY-QA',JSON.stringify({id:'BOUNDARY-QA',fields:{title:'Boundary fixture',expiry:'2099-12-20'},html:'<p>Fixture</p>',sectors:[],attachments:[]})))
async function source(html){await page.locator('#source-tab').click();await page.locator('#source').fill(html);await page.locator('#visual-tab').click()}
async function check(name,fn){try{await fn();checks.push({name,ok:true});console.log('PASS',name)}catch(error){checks.push({name,ok:false,error:error.message,diagnostic:await page.evaluate(()=>({editor:document.querySelector('#editor')?.innerHTML.slice(0,500),message:document.querySelector('#message')?.textContent,frameUrl:document.querySelector('#request-frame')?.src,preview:document.querySelector('#request-frame')?.contentDocument?.querySelector('.request-rich')?.innerHTML.slice(0,500),previewBody:document.querySelector('#request-frame')?.contentDocument?.body?.innerText.slice(0,500)}))});console.error('FAIL',name,error.message)}}
try{
 await page.goto((process.env.RFQ_QA_BASE||'http://127.0.0.1:8788')+'/rfq-module/editor.html?record=BOUNDARY-QA&lang=en');await page.waitForFunction(()=>window.__rfqAdvancedReady)
 await check('Rejected irregular-column operation leaves all content unchanged',async()=>{
  await source('<table><tbody><tr><td>A</td><td>B</td></tr><tr><td>C</td></tr></tbody></table><p>Tail</p>')
  const before=await page.locator('#editor').innerHTML();await page.locator('#editor td').nth(1).click();await page.locator('#rfq-menu-table').click();await page.locator('[data-action=col-remove]').click()
  assert.equal(await page.locator('#editor').innerHTML(),before)
 })
 for(const border of ['3','0'])await check('Table border '+border+' renders in editor and saved preview',async()=>{
  await source('<table><tbody><tr><td>A</td><td>B</td></tr></tbody></table><p>Tail</p>')
  await page.locator('#editor td').first().click();await page.locator('#rfq-menu-table').click();await page.locator('[data-action=table-properties]').click();await page.locator('#rfq-table-properties-border').fill(border);await page.locator('#rfq-dialog-apply').click()
  assert.equal(await page.locator('#editor td').first().evaluate(e=>getComputedStyle(e).borderTopWidth),border+'px')
  await page.locator('#save-draft').click();await page.locator('#preview').click();const frame=page.frameLocator('#request-frame');await frame.locator('[data-request-ready=true]').waitFor()
  assert.equal(await frame.locator('.request-rich td').first().evaluate(e=>getComputedStyle(e).borderTopWidth),border+'px')
  await page.locator('#close-preview').click()
 })
 await check('Rejected oversized table cannot reappear through undo',async()=>{
  const previous=await page.locator('#editor').innerHTML()
  await source('<p>'+('X'.repeat(59900))+'</p>')
  const before=await page.locator('#editor').innerHTML();await page.locator('#table').click();await page.locator('#rfq-table-rows').fill('12');await page.locator('#rfq-table-cols').fill('12');await page.locator('#rfq-dialog-apply').click()
  assert.equal(await page.locator('#editor').innerHTML(),before)
  await page.locator('#rfq-tool-undo').click()
  assert.equal(await page.locator('#editor').innerHTML(),previous)
  assert.ok((await page.locator('#editor').innerHTML()).length<=60000)
 })
 await check('Image dimensions render rather than only changing HTML attributes',async()=>{
  const raster=await page.evaluate(()=>{const c=document.createElement('canvas');c.width=2;c.height=2;c.getContext('2d').fillRect(0,0,2,2);return c.toDataURL('image/png')})
  await source('<p><img width="200" height="100" alt="Dimension fixture" src="'+raster+'"></p>')
  await page.locator('#editor img').evaluate(image=>image.decode())
  assert.equal(await page.locator('#editor img').evaluate(e=>e.getBoundingClientRect().width),200)
  assert.equal(await page.locator('#editor img').evaluate(e=>e.getBoundingClientRect().height),100)
  await page.locator('#save-draft').click();await page.locator('#preview').click();const frame=page.frameLocator('#request-frame');await frame.locator('[data-request-ready=true]').waitFor()
  assert.equal(await frame.locator('.request-rich img').evaluate(e=>e.getBoundingClientRect().width),200)
  await page.locator('#close-preview').click()
 })
 assert.deepEqual(errors,[])
}catch(error){checks.push({name:'harness completion',ok:false,error:error.stack})}
finally{const ok=checks.every(c=>c.ok)&&errors.length===0;fs.writeFileSync(path.join(qa,'editor-boundary-checks.json'),JSON.stringify({ok,checks,errors,scope:'Built local editor; no live backend'},null,2));await browser.close();if(!ok)process.exitCode=1}
