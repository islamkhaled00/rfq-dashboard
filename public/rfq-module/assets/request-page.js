import {openLocalStorage} from './storage.js';
import {cleanMarkup} from './safe-markup.js';
import {sectorLabel} from './language.js';

const params = new URLSearchParams(location.search);
const draft = params.has('draft');
const key = draft ? params.get('draft') : params.get('request');
const isEn = () => document.documentElement.lang === 'en';
const L = (ar, enText) => isEn() ? enText : ar;
const node = (tag, cls, text) => {const n=document.createElement(tag); if(cls)n.className=cls; if(text!=null)n.textContent=text; return n;};
const labelled = (n, ar, enText) => {n.dataset.supplierMessage = ar; n.textContent = L(ar,enText); return n;};
const today = () => new Intl.DateTimeFormat('en-CA',{timeZone:'Africa/Cairo',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date());
let sync = () => {};
document.addEventListener('stitch-supplier-language', () => sync());

if (draft || params.has('request')) {
  const main = document.querySelector('main');
  const hero = main.querySelector(':scope > section');
  const specs = main.querySelector('article');
  const aside = main.querySelector('aside');
  const quoteLinks = [...document.querySelectorAll('a[href="#submit-bid"]')];
  const quoteSection = document.querySelector('#submit-bid');
  main.hidden = true;

  const statusBadge = hero.querySelector('.bg-emerald-50');
  const sectorBadge = hero.querySelector('.bg-slate-100');
  const dateLine = hero.querySelector('.font-mono');
  const heading = hero.querySelector('h1');
  const description = hero.querySelector('p');
  const metricBoxes = [...hero.querySelectorAll('.grid > div')];

  const content = node('div', 'space-y-3.5 text-sm request-rich');
  content.id = 'request-content'; content.dir = 'auto';
  const delivery = node('div', 'request-delivery');
  delivery.id = 'request-delivery';
  const specHead = specs.firstElementChild;
  if (specHead) specHead.querySelector('p')?.remove();
  specs.replaceChildren(specHead, content, delivery);

  const filesCard = aside.children[1];
  const filesHead = filesCard.firstElementChild;
  const filesList = node('div', 'space-y-2.5');
  const filesEmpty = node('p', 'text-xs text-slate-500');
  filesCard.replaceChildren(filesHead, filesList, filesEmpty);
  const infoCard = aside.children[0];
  const infoTitle = infoCard.firstElementChild?.querySelector('h3');
  if (infoTitle) infoTitle.dataset.supplierMessage = 'بيانات الجهة الطالبة';
  const infoBody = node('div', 'space-y-2 text-xs text-slate-600');
  infoCard.replaceChildren(infoCard.firstElementChild, infoBody);
  const verifyCard = aside.children[2] || null;
  if(params.get('review')==='1')verifyCard?.remove();
  const crumb = document.querySelector('.no-print.border-b');
  const crumbRef = crumb?.querySelector('span.font-semibold');
  const crumbSector = crumb?.querySelectorAll('a')[2];
  if (window.parent !== window) for (const link of document.querySelectorAll('header a[href="#"]')) link.remove();

  const metricMeta = [['رقم الطلب','RFQ ID'],['القطاع','Sector'],['المرفقات','Attachments'],['آخر موعد للتقديم','Deadline']];

  (async () => {
    try {
      if (!key || !/^[A-Za-z0-9-]{1,64}$/.test(key)) throw Error('invalid reference');
      const store = await openLocalStorage();
      const item = draft ? await store.readPreview() : await store.readEntry(key);
      if (!item || (!draft && String(item.id) !== String(key))) throw Error('request missing');
      const f = item.fields || {};
      const files = (item.attachments || []).filter(file => file instanceof File || (file && file.name && file.url));
      const sectors = (item.sectors || []).map(name => sectorLabel(name));
      const closed = f.status === 'closed' || Boolean(f.expiry && f.expiry < today());
      const pending = f.publication === 'pending';
      const workflowLabel=()=>{if(draft)return L('مسودة','Draft');const labels={draft:L('مسودة','Draft'),pending:L('بانتظار الاعتماد','Awaiting approval'),approved:L('معتمد محليًا','Locally approved'),published:L('نشر محاكى','Simulated publication'),closed:L('مغلق','Closed')};return labels[f.hostStatus]||(pending?L('للمراجعة','For review'):closed?L('مغلق','Closed'):L('منشور','Published'))};

      content.replaceChildren(cleanMarkup(item.html || '').content);
      for (const link of quoteLinks) link.hidden = Boolean(draft || pending || closed);
      if (quoteSection) quoteSection.hidden = true;

      const rows = [];
      const addRow = (labelAr, labelEn, value) => {
        const line = node('div', 'flex flex-col sm:flex-row sm:items-baseline gap-1 sm:gap-4 py-2 border-b border-slate-100');
        const label = node('span', 'w-40 shrink-0 font-bold text-xs');
        const text = node('span', 'text-slate-700', value); text.dir = 'auto';
        line.append(label, text); delivery.append(line); rows.push([label, labelAr, labelEn]);
      };
      if (f['delivery-location']) addRow('مكان التسليم', 'Delivery location', f['delivery-location']);
      if (f['delivery-terms']) addRow('شروط التسليم', 'Delivery terms', f['delivery-terms']);
      if (f.expiry) addRow('آخر موعد للتقديم', 'Submission deadline', f.expiry);

      const infoRows = [];
      const addInfo = (labelAr, labelEn, value) => {
        const line = node('div', 'flex items-start justify-between gap-3 py-1 border-b border-slate-100');
        const label = node('span', 'text-slate-500');
        const text = node('span', 'font-medium text-slate-800 text-right', value); text.dir = 'auto';
        line.append(label, text); infoBody.append(line); infoRows.push([label, labelAr, labelEn]);
      };
      addInfo('اسم الجهة', 'Company', f.company || L('غير محدد','Not specified'));
      addInfo('الهاتف', 'Phone', f.phone || L('غير محدد','Not specified'));
      addInfo('البريد الإلكتروني', 'Email', f.email || L('غير محدد','Not specified'));
      addInfo('القطاع', 'Sector', sectors.join(isEn() ? ', ' : '، ') || L('غير محدد','Not specified'));
      addInfo('عدد المرفقات', 'Attachments', String(files.length));
      if (verifyCard) {
        const code = (item.id.replace(/-/g, '') + '0000').slice(0, 12).toUpperCase().match(/.{4}/g).join('-');
        const head = verifyCard.firstElementChild;
        const note = null;
        const holder = node('div', 'space-y-2 text-xs text-slate-600');
        for (const [ar, enText, value] of [
          ['الرقم المرجعي', 'Reference number', f.reference || item.id.slice(0, 8).toUpperCase()],
          ['كود التحقق الرقمي', 'Verification code', code],
          ['المنصة المصدرة', 'Issuing platform', L('RFQ Desk', 'RFQ Desk')]
        ]) {
          const line = node('div', 'flex justify-between gap-3 py-1 border-b border-slate-100');
          const label = node('span', 'text-slate-500');
          const text = node('span', 'font-mono font-semibold text-slate-800 text-left', value); text.dir = 'ltr';
          line.append(label, text); holder.append(line); infoRows.push([label, ar, enText]);
        }
        verifyCard.replaceChildren(head, holder, ...(note ? [note] : []));
      }
      if (f.phone || f.email) {
        const actions = node('div', 'mt-3 pt-2 border-t border-slate-100 grid gap-2');
        if (f.phone) {
          const call = node('a', 'w-full inline-flex items-center justify-center py-2 px-3 rounded-lg border border-slate-200 bg-slate-50 text-xs font-semibold');
          call.href = 'tel:' + f.phone.replace(/[^+\d]/g, ''); labelled(call, 'اتصال مباشر بصاحب الطلب', 'Call the requester');
          actions.append(call);
        }
        if (f.email) {
          const mail = node('a', 'w-full inline-flex items-center justify-center py-2 px-3 rounded-lg border border-slate-200 bg-slate-50 text-xs font-semibold');
          mail.href = 'mailto:' + f.email; mail.dir = 'ltr'; labelled(mail, 'إرسال إيميل لصاحب الطلب', 'Email the requester');
          actions.append(mail);
        }
        infoCard.append(actions);
      }

      addInfo('الحالة','Status',workflowLabel()); const workflowInfoValue=infoBody.lastElementChild?.lastElementChild;

      filesList.replaceChildren(...files.map(file => {
        const remote = !(file instanceof File) && file.url;
        const item = node(remote ? 'a' : 'button', 'flex w-full items-center justify-between gap-2 p-2.5 rounded-lg border border-slate-200 text-xs');
        item.dir = 'auto';
        if (remote) {
          item.href = file.url;
          item.target = '_blank';
          item.rel = 'noopener';
          item.setAttribute('download', file.name);
        } else {
          item.type = 'button';
        }
        item.append(node('span', 'truncate', file.name), node('span', 'font-mono text-[10px] text-slate-400', Math.max(1, Math.round(file.size / 1024)) + ' KB'));
        if (!remote) item.addEventListener('click', () => {
          const url = URL.createObjectURL(file), link = node('a');
          link.href = url; link.download = file.name; document.body.append(link); link.click(); link.remove();
          setTimeout(() => URL.revokeObjectURL(url), 30000);
        });
        return item;
      }));

      sync = () => {
        const title = f.title || L('طلب من غير عنوان','Untitled request');
        heading.textContent = title; heading.dir = 'auto'; document.title = title;
        if (infoTitle) infoTitle.textContent = L('بيانات الجهة الطالبة','Requesting company');
        if (statusBadge) { const label=workflowLabel(); if(workflowInfoValue)workflowInfoValue.textContent=label; const tail = statusBadge.lastChild; if (tail && tail.nodeType === 3) tail.textContent = ' ' + label; else statusBadge.append(statusBadge.querySelector('span')?.cloneNode(true) || '', ' ' + label); }
        if (sectorBadge) sectorBadge.textContent = sectors[0] || L('طلب تسعير','Request for quotation');
        if (dateLine) dateLine.textContent = L('تاريخ التسجيل: ','Record date: ') + (f.created || '');
        if (crumbRef) crumbRef.textContent = f.reference || item.id.slice(0, 8).toUpperCase();
        if (crumbSector) crumbSector.textContent = sectors[0] || L('طلب تسعير','Request for quotation');
        if (description) description.hidden = true;
        metricBoxes.forEach((box, index) => {
          const label = box.querySelector('div'), value = box.children[1];
          if (!label || !value) return;
          labelled(label, metricMeta[index][0], metricMeta[index][1]);
          value.textContent = [f.reference || '—', sectors[0] || '—', String(files.length), f.expiry || '—'][index];
          value.dir = 'auto';
        });
        for (const [label, ar, enText] of rows) labelled(label, ar + ':', enText + ':');
        for (const [label, ar, enText] of infoRows) labelled(label, ar + ':', enText + ':');
        filesEmpty.textContent = L('لا توجد مرفقات.','No attachments.');
        filesEmpty.hidden = files.length > 0;
        if (!content.textContent.trim() && !content.querySelector('img,table,hr')) content.textContent = L('لم تُكتب تفاصيل الطلب بعد.','No request details yet.');
      };
      sync();
      main.hidden = false;
      document.documentElement.dataset.requestReady = 'true';
    } catch {
      const warning = node('p', 'bg-white border border-slate-200 rounded-xl p-6', '');
      warning.setAttribute('role','status');
      sync = () => { warning.textContent = L('المعاينة غير متاحة. افتحها من محرر الطلب على نفس المتصفح.','Preview unavailable. Reopen it from the editor in the same browser.'); };
      main.replaceChildren(warning); sync(); main.hidden = false;
    }
  })();
}
