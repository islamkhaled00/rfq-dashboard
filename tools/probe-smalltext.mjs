import { chromium } from 'playwright'
const b=await chromium.launch()
for (const [name,url] of [['rfq','http://127.0.0.1:8789/rfq'],['admin','http://127.0.0.1:8789/rfq?view=admin&screen=api-keys']]) {
  const c=await b.newContext({viewport:{width:390,height:844}}); const p=await c.newPage()
  await p.goto(url); await p.waitForTimeout(1600)
  console.log(name, await p.evaluate(()=>{
    const out=[]
    for (const el of document.querySelectorAll('body *')) {
      if (el.children.length || !el.textContent.trim()) continue
      const s=getComputedStyle(el); const size=parseFloat(s.fontSize)
      if (size<10 && s.display!=='none') out.push(`${el.tagName}.${String(el.className).slice(0,40)} ${size}px "${el.textContent.trim().slice(0,25)}"`)
    }
    return out.slice(0,8).join('\n')
  }))
  await c.close()
}
await b.close()
