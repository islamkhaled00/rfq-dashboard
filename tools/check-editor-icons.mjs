import {chromium} from 'playwright';
import fs from 'node:fs/promises';
import path from 'node:path';
import assert from 'node:assert/strict';
const base=process.env.RFQ_QA_BASE||'http://127.0.0.1:8788',checks=[],errors=[],external=[];
const ids=Object.keys(JSON.parse(await fs.readFile('tools/editor-icons.json','utf8'))).filter(id=>!id.endsWith('-exit')&&!id.startsWith('legacy-'));
const browser=await chromium.launch({headless:true,executablePath:path.join(process.env.LOCALAPPDATA,'ms-playwright/chromium-1234/chrome-win64/chrome.exe')});
try{
 for(const width of [1440,390]){
  const context=await browser.newContext({viewport:{width,height:1000}});
  await context.route('**/*',route=>{const url=new URL(route.request().url());if(!['127.0.0.1','localhost'].includes(url.hostname)){external.push(url.origin);return route.abort();}return route.continue();});
  const page=await context.newPage();page.on('pageerror',e=>errors.push(e.message));
  await page.goto(base+'/rfq-module/editor.html?lang=ar');await page.waitForFunction(()=>window.__rfqAdvancedReady===true);
  for(const lang of ['ar','en']){
   if(lang==='en'){await page.locator('#language-toggle').click();await page.locator('html[lang=en]').waitFor();}
   if(await page.locator('#rfq-more-tools').getAttribute('aria-expanded')!=='true')await page.locator('#rfq-more-tools').click();
   for(const id of ids){
    const details=await page.locator('#'+id).evaluate(el=>({text:el.textContent.trim(),icons:el.querySelectorAll('svg').length,title:el.title,label:el.getAttribute('aria-label'),width:el.getBoundingClientRect().width,height:el.getBoundingClientRect().height}));
    assert.equal(details.icons,1,id);assert.equal(details.text,'',id);assert.ok(details.title&&details.title===details.label,id);assert.ok(details.width>=32&&details.height>=32,id);
   }
   const legacy=await page.locator('#toolbar > button').evaluateAll(buttons=>buttons.length===11&&buttons.every(el=>el.querySelectorAll('svg').length===1&&!el.textContent.trim()&&el.title===el.getAttribute('aria-label')&&el.title));assert.equal(legacy,true,'Original toolbar must also be icon-only');
   checks.push({name:`Icon-only tools and accessible tooltips ${lang} ${width}`,ok:true});
   await page.locator('#rfq-menu-format').click();await page.locator('#rfq-menu-format-items').waitFor();assert.ok((await page.locator('#rfq-menu-format-items').innerText()).trim());await page.keyboard.press('Escape');
   await page.locator('#rfq-tool-focus').click();assert.equal(await page.locator('#rfq-editor-area').getAttribute('data-expanded'),'true');assert.ok(await page.locator('#rfq-tool-focus').getAttribute('aria-label'));await page.keyboard.press('Escape');assert.equal(await page.locator('#rfq-editor-area').getAttribute('data-expanded'),'false');
   assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
   checks.push({name:`Menu and focus actions retain behavior ${lang} ${width}`,ok:true});
  }
  await context.close();
 }
 assert.deepEqual(errors,[]);assert.deepEqual(external,[]);
}catch(e){checks.push({name:'Icon acceptance failure',ok:false,error:e.message});process.exitCode=1;}
finally{await browser.close();}
const report={ok:checks.length===8&&checks.every(c=>c.ok)&&!errors.length&&!external.length,checks,errors,external};
await fs.writeFile('qa/editor-icon-checks.json',JSON.stringify(report,null,2));console.log(JSON.stringify(report,null,2));if(!report.ok)process.exitCode=1;
