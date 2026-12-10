import {chromium} from 'playwright'
import assert from 'node:assert/strict'
import path from 'node:path'
import fs from 'node:fs'
const root=path.resolve(import.meta.dirname,'..'),qa=path.join(root,'qa'),checks=[],errors=[]
const browser=await chromium.launch({headless:true,executablePath:path.join(process.env.LOCALAPPDATA,'ms-playwright/chromium-1234/chrome-win64/chrome.exe')})
try{
 const context=await browser.newContext();const page=await context.newPage();page.on('pageerror',e=>errors.push(e.message))
 await context.route('**/*',r=>{const u=new URL(r.request().url());return ['127.0.0.1','localhost'].includes(u.hostname)?r.continue():r.abort()})
 await page.goto((process.env.RFQ_QA_BASE||'http://127.0.0.1:8788')+'/rfq-module/editor.html?record=SAFETY-FIXTURE')
 const result=await page.evaluate(async()=>{
  const {cleanMarkup}=await import('/rfq-module/assets/safe-markup.js')
  const raw='<p dir="rtl" style="text-align:right;position:fixed;background-image:url(https://unsafe.fixture.invalid/a)">H<sub>2</sub>O x<sup>2</sup> <s>old</s></p><pre><code>const fixture = 1;</code></pre><hr><table style="width:60%"><caption>Fixture table</caption><tbody><tr><td rowspan="2" colspan="2" dir="ltr" style="text-align:center;vertical-align:middle">Cell</td></tr><tr></tr></tbody></table>'
  const html=cleanMarkup(raw).innerHTML,template=document.createElement('template');template.innerHTML=html
  const p=template.content.querySelector('p'),cell=template.content.querySelector('td')
  const hostile='<script>window.__rfqUnsafe=true</script><iframe srcdoc="unsafe"></iframe><style>body{display:none}</style><img src="data:image/svg+xml;base64,PHN2Zy8+" onerror="window.__rfqUnsafe=true"><a href="javascript:window.__rfqUnsafe=true" onclick="window.__rfqUnsafe=true">unsafe link</a><div style="position:fixed;behavior:url(test);background:url(test)">text</div><table><tr><td rowspan="20000" colspan="20000">x</td></tr></table>'
  const cleaned=cleanMarkup(hostile).innerHTML
  const raster='data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jF1sAAAAASUVORK5CYII='
  const image=cleanMarkup('<p><img alt="fixture image" src="'+raster+'"></p>').content.querySelector('img')
  return {html,sup:template.content.querySelector('sup')?.textContent,sub:template.content.querySelector('sub')?.textContent,code:template.content.querySelector('pre code')?.textContent,hr:!!template.content.querySelector('hr'),direction:p?.dir,align:p?.style.textAlign,cellDirection:cell?.dir,cellAlign:cell?.style.textAlign,vertical:cell?.style.verticalAlign,span:cell?.getAttribute('colspan'),cleaned,rasterPreserved:image?.getAttribute('src')===raster,imageAlt:image?.alt,idempotent:cleanMarkup(html).innerHTML===html,executed:!!window.__rfqUnsafe}
 })
 const check=(name,fn)=>{fn();checks.push({name,ok:true});console.log('PASS',name)}
 check('Superscript/subscript and code semantics survive cleanup',()=>{assert.equal(result.sup,'2');assert.equal(result.sub,'2');assert.equal(result.code,'const fixture = 1;');assert.equal(result.hr,true)})
 check('Explicit direction and alignment survive save normalization',()=>{assert.equal(result.direction,'rtl');assert.equal(result.align,'right');assert.equal(result.cellDirection,'ltr');assert.equal(result.cellAlign,'center');assert.equal(result.vertical,'middle');assert.equal(result.span,'2')})
 check('Unsafe markup, CSS and oversized spans are discarded',()=>{assert.ok(!/script|iframe|onerror|onclick|javascript:|svg\+xml|position:|background|behavior|20000/i.test(result.cleaned));assert.equal(result.executed,false)})
 check('Bounded raster image and alt text survive normalization',()=>{assert.equal(result.rasterPreserved,true);assert.equal(result.imageAlt,'fixture image')})
 check('Sanitization is idempotent',()=>assert.equal(result.idempotent,true))
 assert.deepEqual(errors,[])
 fs.writeFileSync(path.join(qa,'richtext-safety-checks.json'),JSON.stringify({ok:true,checks,errors,scope:'Shared client-side sanitizer only; not server hardening'},null,2))
 await context.close()
}catch(error){fs.writeFileSync(path.join(qa,'richtext-safety-checks.json'),JSON.stringify({ok:false,checks,error:error.stack,errors},null,2));console.error(error);process.exitCode=1}
finally{await browser.close()}
