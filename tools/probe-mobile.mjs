import { chromium } from 'playwright'
const b=await chromium.launch(); const c=await b.newContext({viewport:{width:390,height:844}})
await c.addCookies([{name:'vite-ui-theme',value:'dark',url:'http://127.0.0.1:8788'}])
const p=await c.newPage()
await p.goto('http://127.0.0.1:8788/rfq'); await p.getByTestId('rfq-app').waitFor(); await p.waitForTimeout(900)
const rtl=await p.evaluate(()=>document.documentElement.dir==='rtl'); if(rtl){await p.getByTestId('language-toggle').click();await p.waitForTimeout(400)}
await p.getByTestId('mobile-menu').click(); await p.waitForTimeout(600)
console.log(await p.evaluate(()=>({navs:[...document.querySelectorAll('[data-testid=nav-overview]')].map(e=>Math.round(e.getBoundingClientRect().width)), dialog:!!document.querySelector('[role=dialog]'), triggers:document.querySelectorAll('[data-testid=mobile-menu]').length})))
await p.screenshot({path:'qa/beta1/beta11/mobile-menu-en.png'})
await b.close()
