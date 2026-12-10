(() => {
  const card = document.querySelector('#submit-bid');
  const form = document.querySelector('#supplier-form');
  const file = document.querySelector('#fileUploadRFQ');
  const submit = form.querySelector('[type=submit]');
  const triggers = [...document.querySelectorAll('a[href="#submit-bid"]')];
  const status = document.createElement('p');
  status.setAttribute('role','status');
  status.className='text-sm mt-3';
  card.after(status);
  let origin;
  function message(node, text) {
    node.dataset.supplierMessage = text;
    node.textContent = window.stitchSupplierText?.(text) ?? text;
  }
  function show(open) {
    card.hidden = !open;
    for(const trigger of triggers) trigger.setAttribute('aria-expanded',String(open));
    if(open){card.scrollIntoView({block:'start'});form.querySelector('input').focus({preventScroll:true});}
    else origin?.focus();
  }
  for(const trigger of triggers){
    trigger.setAttribute('aria-controls',card.id);trigger.setAttribute('aria-expanded','false');
    trigger.addEventListener('click',event=>{event.preventDefault();origin=trigger;message(status,'');show(true);});
  }
  form.querySelector('button[type=button]').addEventListener('click',()=>show(false));

  card.addEventListener('keydown',event=>{if(event.key==='Escape'&&!submit.disabled)show(false);});
  const fields=[...form.querySelectorAll('input:not([type=file]),select,textarea')];
  for(const [i,field] of fields.entries()){
    const label=field.parentElement.querySelector('label');
    if(label && !field.id){field.id=`supplier-field-${i+1}`;label.htmlFor=field.id;}
  }
  const fileLabel=form.querySelector('label[for=fileUploadRFQ]');
  const fileStatus=document.createElement('small'); fileStatus.setAttribute('role','status');fileLabel?.after(fileStatus);
  file.accept='.pdf,.xlsx,.xls,.zip';
  file.addEventListener('change',()=>{fileStatus.textContent=[...file.files].map(f=>f.name).join('، ');});
  const note=form.querySelector('div.leading-relaxed');
  if(note)note.textContent='هذه نسخة محلية للتجربة. الحفظ على هذا المتصفح فقط، ولا يرسل عرضًا أو طلبًا للموقع.';
  submit.querySelector('span') ? submit.querySelector('span').textContent='حفظ محلي' : submit.lastChild.textContent=' حفظ محلي ';
  function save(entry) {
    return new Promise((resolve,reject)=>{
      const req=indexedDB.open('stitch-rfq-supplier-local',1);
      req.onupgradeneeded=()=>req.result.createObjectStore('forms',{autoIncrement:true});
      req.onerror=req.onblocked=()=>reject(new Error('Storage unavailable'));
      req.onsuccess=()=>{
        const db=req.result;
        const tx=db.transaction('forms','readwrite');tx.objectStore('forms').add(entry);
        tx.oncomplete=()=>{db.close();resolve();};
        tx.onabort=()=>{db.close();reject(tx.error);};
      };
    });
  }
  form.addEventListener('submit',async event=>{
    event.preventDefault();
    if(submit.disabled)return;
    const values=fields.map(field=>({label:field.parentElement.querySelector('label')?.textContent.trim()||'',value:field.value.trim()}));
    const files=[...file.files];
    if(fields.some((f,i)=>f.required&&!values[i].value)){message(fileStatus,'املأ الحقول المطلوبة.');return;}
    if(files.length>3||files.some(f=>!f.size||f.size>10*1024*1024||!/\.(pdf|xlsx?|zip)$/i.test(f.name))){message(fileStatus,'اختر حتى ٣ ملفات PDF أو Excel أو ZIP، بحد ١٠ ميجابايت للملف.');return;}
    submit.disabled=true;
    try {await save({values,files,savedAt:new Date().toISOString()});form.reset();message(fileStatus,'');message(status,'تم الحفظ على هذا المتصفح فقط. لم يُرسل شيء للموقع.');show(false);status.scrollIntoView({block:'nearest'});}
    catch {message(fileStatus,'تعذّر الحفظ في المتصفح. بياناتك ما زالت في النموذج.');}
    finally{submit.disabled=false;}
  });
  const edit=document.querySelector('header a:has(svg)');
  if(edit)edit.hidden=true;
  for(const link of document.querySelectorAll('a[download][href="#"]')){
    link.addEventListener('click',event=>{
      event.preventDefault();
      if(link.closest('main > section'))window.print();
      else { const notice=document.createElement('small');notice.setAttribute('role','status');notice.className='block mt-2';notice.textContent='ملف المثال غير مرفق مع تصدير Stitch.';if(!link.nextElementSibling?.matches('[role=status]'))link.after(notice); }
    });
  }
})();
