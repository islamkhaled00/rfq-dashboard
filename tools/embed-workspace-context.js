// Context adapter only. The existing editor and preview remain the renderer.
const params=new URLSearchParams(location.search);
if(params.get('workspace')==='request'){
 const id=params.get('record')||params.get('request');
 window.rfqRequestSaveToHost=item=>new Promise((resolve,reject)=>{
  if(window.parent===window)return reject(new Error('Request host unavailable'));
  const token=crypto.randomUUID();let timer;
  const done=event=>{if(event.origin!==location.origin||event.source!==window.parent||event.data?.type!=='rfq-request-save-result'||event.data.id!==id||event.data.token!==token)return;clearTimeout(timer);window.removeEventListener('message',done);event.data.ok===true?resolve():reject(new Error('Request was not saved to the dashboard'))};
  window.addEventListener('message',done);timer=setTimeout(()=>{window.removeEventListener('message',done);reject(new Error('Request save acknowledgement timed out'))},10000);
  window.parent.postMessage({type:'rfq-request-save',id,token,record:{...item,id}},location.origin);
 });
 const style=document.createElement('style');style.textContent='#publish,#preview{display:none!important}';document.head.append(style);
 const syncRequest=()=>{const ar=document.documentElement.lang!=='en';for(const selector of ['#status','#publication']){const el=document.querySelector(selector);if(el){el.disabled=true;el.title=ar?'حالة الاعتماد والنشر تدار من اللوحة':'Workflow is controlled by the dashboard'}}const hint=document.querySelector('.publishing .hint');if(hint)hint.textContent=ar?'احفظ المسودة لتحديث سجل اللوحة قبل المعاينة أو الرجوع. الاعتماد ومحاكاة النشر من لوحة الطلب.':'Save the draft to update the dashboard before preview or return. Approval and publication simulation are controlled by the dashboard.'};syncRequest();new MutationObserver(syncRequest).observe(document.documentElement,{attributes:true,attributeFilter:['lang']});
 window.addEventListener('rfq-draft-conflict',event=>{
  const ar=document.documentElement.lang!=='en',panel=document.createElement('section');panel.id='draft-conflict';panel.setAttribute('role','alert');panel.style.cssText='padding:16px;margin:16px 0;border:2px solid #d59b36;border-radius:10px;background:#fff8e7;color:#172537';
  const note=document.createElement('p');note.textContent=ar?'توجد مسودة محلية مختلفة عن سجل اللوحة الأحدث. اختر النسخة التي تريد فتحها؛ لن نحذف المسودة القديمة تلقائيًا.':'A local draft differs from the newer dashboard record. Choose which to open; the old draft is not discarded automatically.';panel.append(note);
  for(const [choice,id,label]of [['canonical','draft-use-canonical',ar?'فتح محفوظ اللوحة':'Open dashboard version'],['draft','draft-restore',ar?'استعادة المسودة المحلية':'Restore local draft']]){const button=document.createElement('button');button.id=id;button.type='button';button.textContent=label;button.style.cssText='padding:10px;margin:5px;border:1px solid #172537;border-radius:6px';button.onclick=()=>{panel.remove();event.detail.resolve(choice)};panel.append(button)}
  const form=document.querySelector('form');if(form)form.before(panel);else document.body.prepend(panel);
 });
}
if(params.get('workspace')==='offer'){
 const id=params.get('record')||params.get('request');
 window.rfqOfferSaveToHost=item=>new Promise((resolve,reject)=>{
  if(window.parent===window)return reject(new Error('Offer workspace host unavailable'));
  const token=crypto.randomUUID();let timer;
  const done=event=>{if(event.origin!==location.origin||event.source!==window.parent||event.data?.type!=='rfq-offer-save-result'||event.data.id!==id||event.data.token!==token)return;clearTimeout(timer);window.removeEventListener('message',done);event.data.ok===true?resolve():reject(new Error(event.data.message||'Offer was not saved'))};
  window.addEventListener('message',done);timer=setTimeout(()=>{window.removeEventListener('message',done);reject(new Error('Offer save acknowledgement timed out'))},10000);
  window.parent.postMessage({type:'rfq-offer-save',id,token,record:{...item,id}},location.origin);
 });
 const style=document.createElement('style');style.textContent=`#details-title,#files-title,#sectors-title,#records-title{display:none}section[aria-labelledby="details-title"],section[aria-labelledby="files-title"],section[aria-labelledby="sectors-title"],section[aria-labelledby="records-title"],#publish,#preview,#publication,label[for="publication"],.intro>p{display:none!important}#request-page aside{display:none!important}`;document.head.append(style);
 if(params.has('request')){style.textContent+='main aside,#submit-bid,a[href="#submit-bid"]{display:none!important} main article{grid-column:1 / -1!important}';const badge=document.querySelector('main > section .bg-emerald-50');if(badge)badge.style.display='none'};
 const sync=()=>{const ar=document.documentElement.lang!=='en';for(const [selector,text] of [['.intro h1',ar?'تحرير عرض المورد':'Supplier offer editor'],['#compose-title',ar?'تفاصيل عرض المورد':'Supplier offer content'],['label[for="title"]',ar?'اسم المورد':'Supplier name'],['#publish-title',ar?'حفظ العرض محليًا':'Save offer locally']]){const element=document.querySelector(selector);if(element&&element.textContent!==text)element.textContent=text}
  const hint=document.querySelector('.publishing .hint');if(hint)hint.textContent=ar?'احفظ المسودة قبل المعاينة أو الرجوع أو تغيير لغة المحتوى. الحفظ يخص العرض فقط ولا يغيّر الطلب أو اعتماده.':'Save the draft before preview, return or changing content language. Only this offer is saved; the parent and approval do not change.';
 };
 sync();new MutationObserver(sync).observe(document.documentElement,{attributes:true,attributeFilter:['lang']});
 document.querySelector('form')?.addEventListener('submit',event=>{event.preventDefault();event.stopImmediatePropagation()},true);
}
