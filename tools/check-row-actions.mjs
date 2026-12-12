import {chromium} from 'playwright'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { openRowMenu, rowAction } from './row-action.mjs'
const root=path.resolve(import.meta.dirname,'..'),qa=path.join(root,'qa'),checks=[],errors=[],external=[]
const browser=await chromium.launch({headless:true})
let page
async function check(name,fn){await fn();checks.push({name,ok:true});console.log('PASS',name)}
async function setup(viewport){const context=await browser.newContext({viewport});await context.route('**/*',r=>{const u=new URL(r.request().url());if(!['127.0.0.1','localhost'].includes(u.hostname)){external.push(u.origin);return r.abort()}return r.continue()});const p=await context.newPage();p.on('pageerror',e=>errors.push(e.message));await p.goto((process.env.RFQ_QA_BASE||'http://127.0.0.1:8788')+'/rfq');await p.getByTestId('rfq-app').waitFor();return {context,p}}
async function persisted(id,collection){await page.waitForFunction(({id,collection})=>JSON.parse(localStorage.getItem('rfq-prototype-requests-v1')||'[]').some(r=>r.id===id&&r.collection===collection),{id,collection})}
try{
 const desktop=await setup({width:1440,height:1000});page=desktop.p
 await check('Overview rows expose a preview action and one contextual menu',async()=>{const rows=page.locator('[data-testid^="request-row-"]');for(let i=0;i<await rows.count();i++){const row=rows.nth(i);assert.equal(await row.locator('[data-testid^="row-preview-"]').count(),1);assert.equal(await row.locator('[data-testid^="row-menu-"]').count(),1);assert.equal(await row.locator('[data-testid^="row-edit-"]').count(),0,'secondary actions live in the menu, not the row')}await openRowMenu(page,'H104');for(const action of ['edit','archive','delete'])assert.equal(await page.getByTestId(`row-${action}-H104`).count(),1);await page.keyboard.press('Escape')})
 await page.getByTestId('nav-requests').click()
 await page.getByTestId('row-preview-H104').click()
 await check('Row preview opens the correct document directly',async()=>{assert.match(await page.locator('.rfq-document-frame').getAttribute('src'),/preview.html\?request=H104/);await page.frameLocator('.rfq-document-frame').locator('[data-request-ready=true]').waitFor()})
 await page.getByTestId('editor-back').click()
 await rowAction(page, 'H104', 'edit')
 let frame=page.frameLocator('.rfq-document-frame');await frame.locator('#startup-message[hidden]').waitFor({state:'attached'})
 await frame.locator('#title').fill('طلب معدل من أيقونة التعديل')
 await frame.locator('#save-draft').click()
 await check('Explicit draft save updates request metadata without publishing',async()=>{await page.getByRole('heading',{name:'طلب معدل من أيقونة التعديل',exact:true}).waitFor();assert.match(await page.locator('.rfq-feedback').innerText(),/لم يُنشر/);assert.equal(JSON.parse(await page.evaluate(()=>localStorage.getItem('rfq-prototype-requests-v1'))).find(r=>r.id==='H104').status,'draft')})
 await page.getByTestId('editor-back').click();await page.getByTestId('request-search').fill('H104')
 await rowAction(page, 'H104', 'archive')
 await check('Archive removes the row from active requests',async()=>{assert.equal(await page.getByTestId('request-row-H104').count(),0);await persisted('H104','archived')})
 await page.reload();await page.getByTestId('nav-archive').click()
 await check('Archive survives reload and remains read-only until restoration',async()=>{assert.equal(await page.getByTestId('request-row-H104').count(),1);await openRowMenu(page,'H104');assert.equal(await page.getByTestId('row-edit-H104').isDisabled(),true)})
 await page.screenshot({path:path.join(qa,'rfq-archive-v3.png'),fullPage:true})
 await rowAction(page, 'H104', 'restore');await page.getByTestId('nav-requests').click();await page.getByTestId('request-search').fill('H104')
 await check('Archive restoration retains the edited title as a draft',async()=>{assert.match(await page.getByTestId('request-row-H104').innerText(),/طلب معدل من أيقونة التعديل/);assert.match(await page.getByTestId('request-row-H104').innerText(),/مسودة/)})
 await rowAction(page, 'H104', 'delete');await page.getByTestId('delete-cancel').click()
 await check('Delete cancellation leaves the request untouched',async()=>assert.equal(await page.getByTestId('request-row-H104').count(),1))
 await rowAction(page, 'H104', 'delete');await page.getByTestId('delete-confirm').click();await persisted('H104','deleted')
 await page.getByTestId('nav-deleted').click();await page.getByTestId('row-preview-H104').click()
 await check('Recycle-bin preview is retained but cannot enter edit mode',async()=>{await page.frameLocator('.rfq-document-frame').locator('[data-request-ready=true]').waitFor();assert.equal(await page.getByTestId('workspace-editor').isDisabled(),true)})
 await page.getByTestId('editor-back').click();await page.reload();await page.getByTestId('nav-deleted').click()
 await check('Recycle bin survives reload without destroying the document',async()=>{assert.equal(await page.getByTestId('request-row-H104').count(),1);assert.equal(await page.getByTestId('row-delete-H104').count(),0)})
 await rowAction(page, 'H104', 'restore');await page.getByTestId('nav-requests').click();await page.getByTestId('request-search').fill('H104')
 await check('Deleted request can be restored as an unapproved draft',async()=>{assert.match(await page.getByTestId('request-row-H104').innerText(),/مسودة/);await persisted('H104','active')})
 await page.getByTestId('nav-settings').click();await page.locator('#rfq-role').selectOption('staff');await page.getByTestId('nav-requests').click()
 await check('Staff cannot move a request to the bin',async()=>{await openRowMenu(page,'H104');assert.equal(await page.getByTestId('row-delete-H104').isDisabled(),true)})
 await page.getByTestId('nav-settings').click();await page.locator('#rfq-role').selectOption('manager');await page.getByTestId('nav-requests').click();await page.getByTestId('request-search').fill('')
 await page.getByTestId('sync-button').click()
 await check('Sync reports disconnected APIs instead of a fabricated success',async()=>{const dialog=page.getByRole('dialog');assert.match(await dialog.innerText(),/لم يُربط/);assert.equal(await dialog.getByText('API غير مربوط',{exact:true}).count(),3)})
 await page.screenshot({path:path.join(qa,'rfq-sync-v3.png'),fullPage:false})
 await page.getByTestId('sync-local-refresh').click()
 await check('Local refresh preserves records and clearly distinguishes platform sync',async()=>{await page.getByRole('dialog').waitFor({state:'hidden'});assert.match(await page.locator('.rfq-feedback').innerText(),/لم تحدث مزامنة/);assert.equal(await page.getByTestId('request-row-H104').count(),1)})
 await page.screenshot({path:path.join(qa,'rfq-row-actions-v3.png'),fullPage:true});await desktop.context.close()
 const mobile=await setup({width:390,height:844});page=mobile.p;await page.getByTestId('mobile-menu').click();await page.getByRole('dialog').getByTestId('nav-requests').click();await page.getByRole('dialog').waitFor({state:'hidden'})
 await page.getByTestId('row-preview-H104').click()
 await check('Mobile row shortcuts open the selected preview',async()=>{await page.frameLocator('.rfq-document-frame').locator('[data-request-ready=true]').waitFor();assert.equal(await page.getByTestId('rfq-app').getAttribute('data-editor-focus'),'true')})
 await page.getByTestId('editor-back').click();await rowAction(page, 'H104', 'delete');await page.getByRole('alertdialog').waitFor();await page.getByTestId('delete-cancel').click()
 await check('Mobile delete dialog cancels safely without viewport overflow',async()=>{await page.getByRole('alertdialog').waitFor({state:'hidden'});const b=await page.evaluate(()=>({width:innerWidth,scroll:document.documentElement.scrollWidth}));assert.ok(b.scroll<=b.width,JSON.stringify(b));assert.equal(await page.getByTestId('request-row-H104').count(),1);const row=page.getByTestId('request-row-H104');const title=await row.locator('.rfq-request-link').boundingBox(),actions=await row.locator('.rfq-row-actions').boundingBox();assert.ok(actions.y>=title.y+title.height,'mobile actions must not overlay request title')})
 await page.screenshot({path:path.join(qa,'rfq-row-actions-mobile-v3.png'),fullPage:true});await mobile.context.close()
 assert.deepEqual(errors,[]);assert.deepEqual(external,[])
 fs.writeFileSync(path.join(qa,'row-actions-checks.json'),JSON.stringify({ok:true,checks,errors,external,scope:'local prototype, no real platform synchronization'},null,2))
}catch(e){if(page&&!page.isClosed())await page.screenshot({path:path.join(qa,'row-actions-failure.png'),fullPage:true}).catch(()=>{});fs.writeFileSync(path.join(qa,'row-actions-checks.json'),JSON.stringify({ok:false,checks,error:e.stack,errors,external},null,2));console.error(e);process.exitCode=1}
finally{await browser.close()}
