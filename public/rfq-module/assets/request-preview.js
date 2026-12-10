import {openLocalStorage} from './storage.js';
import {cleanMarkup} from './safe-markup.js';

const params = new URLSearchParams(location.search);
const draft = params.has('draft');
const key = draft ? params.get('draft') : params.get('request');
const localized = (ar,en) => document.documentElement.lang === 'en' ? en : ar;
const node = (tag,text) => {const el=document.createElement(tag);el.textContent=text;return el;};
let sync = () => {};
document.addEventListener('stitch-supplier-language', () => sync());

if (draft || params.has('request')) {
  const main = document.querySelector('main');
  main.hidden = true;
  const heading = main.querySelector('h1');
  const intro = heading.parentElement;
  const specs = main.querySelector('article');
  const aside = main.querySelector('aside');
  const attachmentCard = aside.children[1];
  const quoteLinks = document.querySelectorAll('a[href="#submit-bid"]');
  const crumb = main.previousElementSibling;
  if (crumb) crumb.hidden = true;
  for(const link of quoteLinks) link.hidden=true;
  if(window.parent!==window) document.querySelector('header a:has(svg)').hidden=true;
  (async()=>{
    try {
      if (!key || !/^[a-f\d-]{36}$/i.test(key)) throw Error('Invalid request reference');
      const store = await openLocalStorage();
      const item = draft ? await store.readPreview() : await store.readEntry(key);
      if (item?.id !== key) throw Error('Request not found');
      const f = item.fields;
      const overview = intro.firstElementChild;
      intro.querySelector('p').hidden = true;
      heading.textContent = f.title || localized('طلب من غير عنوان','Untitled request'); heading.dir='auto';
      const metrics = main.querySelector('section').lastElementChild;
      metrics.children[0].lastElementChild.textContent=f.reference || '—';
      metrics.children[1].hidden=metrics.children[2].hidden=true;
      metrics.children[3].lastElementChild.textContent=f.expiry || '—';
      const specHeading=specs.firstElementChild;
      specHeading.querySelector('p').hidden=true;
      const body=node('div','');body.className='space-y-3.5 text-sm request-rich';body.id='request-content';body.dir='auto';
      body.append(cleanMarkup(item.html).content);
      const delivery=node('dl','');delivery.className='mt-6 pt-5 border-t border-slate-100 space-y-3';delivery.id='request-delivery';
      const deliveryLabels=[];
      for (const [id,ar,en] of [['delivery-location','مكان التسليم','Delivery location'],['delivery-terms','شروط التسليم','Delivery terms']]) {
        if(!f[id])continue;
        const row=node('div','');const label=node('dt',''); label.className='font-bold';
        const value=node('dd',f[id]);value.dir='auto';value.style.whiteSpace='pre-wrap';
        row.append(label,value);delivery.append(row);deliveryLabels.push([label,ar,en]);
      }
      specs.replaceChildren(specHeading,body,delivery);
      aside.replaceChildren(attachmentCard);
      const files=attachmentCard.lastElementChild;
      const attachments=(item.attachments||[]).filter(file=>file instanceof File);
      const empty=node('p','');
      files.replaceChildren(...(attachments.length?attachments.map(file=>{
        const button=node('button',file.name); button.type='button'; button.className='block w-full border border-slate-200 rounded-lg p-2';button.dir='auto';
        button.addEventListener('click',()=>{const url=URL.createObjectURL(file);const a=node('a','');a.href=url;a.download=file.name;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),30000);});
        return button;
      }):[empty]));
      const closed = f.status==='closed' || (f.expiry && f.expiry < new Intl.DateTimeFormat('en-CA',{timeZone:'Africa/Cairo',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date()));
      const pending = f.publication==='pending';
      for(const link of quoteLinks)link.hidden=Boolean(draft || pending || closed);
      sync = () => {
        const title=f.title || localized('طلب من غير عنوان','Untitled request');
        heading.textContent=title;document.title=title;
        overview.textContent = draft ? localized('معاينة مسودة','Draft preview') : pending ? localized('للمراجعة محليًا','For local review') : closed ? localized('الطلب مغلق','Request closed') : localized('طلب محفوظ محليًا','Locally saved request');
        if(!body.textContent.trim()) body.textContent=localized('لم تُكتب تفاصيل الطلب بعد.','No request details yet.');
        empty.textContent=localized('لا توجد مرفقات.','No attachments.');
        for(const [label,ar,en] of deliveryLabels)label.textContent=localized(ar,en)+':';
      };
      sync();
      main.hidden=false; document.documentElement.dataset.requestReady='true';
    } catch {
      const warning=node('p',''); warning.className='bg-white border border-slate-200 rounded-xl p-6';
      warning.setAttribute('role','status');
      sync=()=>warning.textContent=localized('المعاينة غير متاحة. افتحها مرة أخرى من محرر الطلب على نفس المتصفح.','Preview unavailable. Reopen it from the editor in the same browser.');
      main.replaceChildren(warning);sync();main.hidden=false;
    }
  })();
}
