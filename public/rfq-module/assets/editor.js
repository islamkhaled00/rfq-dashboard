import { cleanMarkup, safeLink, directionBlocks } from './safe-markup.js';
import { openLocalStorage } from './storage.js';
import { initLanguage, translate as t, sectorLabel, defaultDeadline } from './language.js';

const $ = id => document.getElementById(id);
const editor = $('editor');
const source = $('source');
const form = $('rfq');
const fieldset = form.querySelector('fieldset');
const fields = ['title', 'company', 'phone', 'email', 'expiry', 'reference', 'status', 'publication', 'delivery-location', 'delivery-terms'];
const initialSectors = ['الصناعات الهندسية', 'التعبئة والتغليف', 'الصناعات الغذائية', 'الكيماويات الصناعية'];
const themes = ['system', 'light', 'dark'];
const maxHtml = 60000;
const maxFile = 10 * 1024 * 1024;
const arabicTemplate = `<h2>تفاصيل طلب التسعير</h2><ul><li>المنتج والمواصفات: </li><li>إجمالي الكمية: </li><li>مكان وموعد التسليم: </li><li>شروط تقديم العرض: </li></ul>
<h3>جدول البنود</h3><table><thead><tr><th>البند</th><th>المواصفات</th><th>الكمية</th></tr></thead><tbody><tr><td>١</td><td> </td><td> </td></tr></tbody></table><p><br></p>`;

const englishTemplate = `<h2>Request details</h2><ul><li>Product and specifications: </li><li>Total quantity: </li><li>Delivery location and date: </li><li>Quote requirements: </li></ul><h3>Items</h3><table><thead><tr><th>Item</th><th>Specifications</th><th>Quantity</th></tr></thead><tbody><tr><td>1</td><td> </td><td> </td></tr></tbody></table><p><br></p>`;
const setLanguage = initLanguage();
let language = 'ar';
let messageKey = '';
let sectorNoteKey = '';
let records = [];
let previewItem;
let storage;
let mode = 'visual';
let sectors = initialSectors;
let attachments = [null, null, null];
let draftId;
let bookmark;
let busy = false;
let timer;
let draftQueue = Promise.resolve();

function message(text, tone = '') {
  messageKey = text;
  $('message').textContent = text.split('\n').map(t).join(' ');
  $('message').dataset.tone = tone;
}

function preference(key, value) {
  try { if (value === undefined) return localStorage.getItem(key); localStorage.setItem(key, value); } catch { /* Use current session only. */ }
}
function applyLanguage(value) {
  language = value === 'en' ? 'en' : 'ar';
  setLanguage(language);
  const label = $('language-toggle').firstElementChild;
  label.textContent = language === 'ar' ? 'EN' : 'العربية';
  label.lang = language === 'ar' ? 'en' : 'ar';
  updateAction();
  drawSectors(selectedSectors());
  drawFiles();
  renderRecords();
  message(messageKey, $('message').dataset.tone);
  sectorNote(sectorNoteKey);

}
$('language-toggle').addEventListener('click', () => {
  applyLanguage(language === 'en' ? 'ar' : 'en');
  preference('rfq-language', language);
});

function setMode(next) {
  if (next === mode) return;
  if (next === 'source') source.value = cleanMarkup(editor.innerHTML).innerHTML;
  else {
    editor.replaceChildren(cleanMarkup(source.value).content);
    bookmark = null;
    scheduleDraft();
  }
  mode = next;
  const visual = mode === 'visual';
  $('visual-tab').setAttribute('aria-pressed', visual);
  $('source-tab').setAttribute('aria-pressed', !visual);
  editor.hidden = $('toolbar').hidden = !visual;
  source.hidden = visual;
  (visual ? editor : source).focus();
}
$('visual-tab').addEventListener('click', () => setMode('visual'));
$('source-tab').addEventListener('click', () => setMode('source'));

document.addEventListener('selectionchange', () => {
  const selection = getSelection();
  if (!selection.rangeCount) return;
  const range = selection.getRangeAt(0);
  if (editor.contains(range.commonAncestorContainer)) bookmark = range.cloneRange();
});
$('toolbar').addEventListener('mousedown', event => {
  if (event.target.closest('button')) event.preventDefault();
});

function restoreSelection() {
  editor.focus();
  const range = bookmark && editor.contains(bookmark.commonAncestorContainer) ? bookmark : document.createRange();
  if (range !== bookmark) {
    range.selectNodeContents(editor);
    range.collapse(false);
  }
  const selection = getSelection();
  selection.removeAllRanges();
  selection.addRange(range);
}

function edit(command, value = null) {
  if (mode !== 'visual' || busy) return;
  restoreSelection();
  // Compatibility path for native undo in the local classic editor.
  document.execCommand(command, false, value);
  applyEditorDirection();
  scheduleDraft();
}
$('toolbar').addEventListener('click', event => {
  const button = event.target.closest('button[data-cmd]');
  if (button) edit(button.dataset.cmd, button.dataset.value);
});
$('table').addEventListener('click', () => {
  const sample = cleanMarkup(language === 'en' ? englishTemplate : arabicTemplate).content.querySelector('table');
  sample.tBodies[0].append(sample.tBodies[0].rows[0].cloneNode(true));
  edit('insertHTML', sample.outerHTML + '<p><br></p>');
});
$('link').addEventListener('click', () => {
  const value = window.prompt(t('أدخل رابطًا يبدأ بـ https:// أو http://'));
  if (value === null) return;
  const href = safeLink(value);
  if (!href) return message('اكتب رابطًا صحيحًا يبدأ بـ https:// أو http://.', 'error');
  restoreSelection();
  if (!getSelection().isCollapsed) edit('createLink', href);
  else {
    const link = document.createElement('a');
    link.href = href;
    link.textContent = href;
    edit('insertHTML', link.outerHTML);
  }
});
editor.addEventListener('paste', event => {
  event.preventDefault();
  const html = event.clipboardData.getData('text/html');
  const text = event.clipboardData.getData('text/plain').slice(0, maxHtml);
  if (html) edit('insertHTML', cleanMarkup(html).innerHTML);
  else if (text) edit('insertText', text);
});
function applyEditorDirection() {
  for (const block of editor.querySelectorAll([...directionBlocks].join(','))) {
    if (!['auto','rtl','ltr'].includes(block.getAttribute('dir'))) block.dir = 'auto';
  }
}
editor.addEventListener('input', applyEditorDirection);
editor.addEventListener('drop', event => event.preventDefault());
editor.addEventListener('beforeinput', event => { if (busy) event.preventDefault(); });

function selectedSectors() {
  return [...$('sectors').querySelectorAll(':checked')].map(item => item.value);
}
function drawSectors(selected = []) {
  $('sectors').replaceChildren(...sectors.map(name => {
    const label = document.createElement('label');
    const input = document.createElement('input');
    input.type = 'checkbox';
    input.value = name;
    input.checked = selected.includes(name);
    label.append(input, document.createTextNode(sectorLabel(name)));
    return label;
  }));
}
function sectorNote(key) {
  sectorNoteKey = key;
  $('sector-note').textContent = t(key);
}
const splitSector = value => {
  const parts = String(value).split('|').map(part => part.trim()).filter(Boolean);
  return parts.length === 2 ? parts : [String(value).trim()];
};
$('add-sector').addEventListener('click', async () => {
  const input = $('sector-name');
  const enInput = $('sector-en');
  const ar = input.value.trim();
  const en = enInput.value.trim();
  const value = ar && en ? `${ar}|${en}` : (ar || en);
  const taken = sectors.some(name => splitSector(name).some(part => [ar, en].filter(Boolean).some(text => part.toLowerCase() === text.toLowerCase())));
  if ((!ar && !en) || taken || sectors.length >= 100) {
    sectorNote(!ar && !en ? 'اكتب اسم القطاع أولًا.' : taken ? 'القطاع موجود بالفعل.' : 'وصلت للحد الأقصى للقطاعات المحلية.');
    return;
  }
  const button = $('add-sector');
  button.disabled = true;
  try {
    const updated = [...sectors, value];
    await storage.writeSectors(updated);
    sectors = updated;
    drawSectors([...selectedSectors(), value]);
    input.value = ''; enInput.value = '';
    sectorNote('تمت إضافة القطاع محليًا.');
    scheduleDraft();
  } catch { sectorNote('تعذر حفظ القطاع.'); }
  finally { button.disabled = false; }
});

function drawFiles() {
  for (const [index, file] of attachments.entries()) {
    $(`file-${index + 1}`).textContent = file?.name || t('لم يتم اختيار ملف');
    form.querySelector(`[data-remove="${index}"]`).hidden = !file;
  }
}
for (const index of [0, 1, 2]) {
  const input = $(`attachment-${index + 1}`);
  input.addEventListener('change', () => {
    const file = input.files[0];
    input.value = '';
    if (!file) return;
    if (!/\.(pdf|xlsx|jpe?g|png|zip)$/i.test(file.name) || file.size === 0 || file.size > maxFile) {
      message('اختر ملف PDF أو JPG أو PNG أو ZIP غير فارغ وبحجم لا يتجاوز ١٠ م.ب.', 'error');
      return;
    }
    attachments[index] = file;
    drawFiles();
    scheduleDraft();
  });
  form.querySelector(`[data-remove="${index}"]`).addEventListener('click', () => {
    attachments[index] = null;
    drawFiles();
    scheduleDraft();
  });
}

function snapshot() {
  const current = mode === 'visual' ? editor.innerHTML : source.value;
  return {
    id: draftId, fields: Object.fromEntries(fields.map(id => [id, $(id).value.trim()])),
    html: cleanMarkup(current).innerHTML, sectors: selectedSectors(), attachments: [...attachments], updatedAt: Date.now()
  };
}
function scheduleDraft() {
  if (!storage || busy) return;
  clearTimeout(timer);
  timer = setTimeout(() => void saveDraft(false), 800);
}
function saveDraft(explicit) {
  if (!storage || busy) return Promise.resolve();
  clearTimeout(timer);
  const item = snapshot();
  draftQueue = draftQueue.then(async () => {
    try {
      if (explicit && new URLSearchParams(location.search).get('workspace') === 'offer') {
        if (typeof window.rfqOfferSaveToHost !== 'function') throw new Error('Offer host unavailable');
        await window.rfqOfferSaveToHost(item);
      } else if (explicit && new URLSearchParams(location.search).get('workspace') === 'request') {
        if (typeof window.rfqRequestSaveToHost !== 'function') throw new Error('Request host unavailable');
        await window.rfqRequestSaveToHost(item);
      }
      await storage.writeDraft(item);
      if (explicit && window.parent !== window && !['offer','request'].includes(new URLSearchParams(location.search).get('workspace'))) {
        const hostId = new URLSearchParams(location.search).get('record');
        if (hostId) window.parent.postMessage({type:'rfq-prototype-saved', id:hostId, record:{...item,id:hostId}},location.origin);
      }
      if (!busy && item.id === draftId && (explicit || $('message').dataset.tone !== 'error')) {
        message(explicit ? 'تم حفظ المسودة على هذا المتصفح.' : 'تم الحفظ التلقائي محليًا.', 'success');
      }
    } catch { if (!busy) message('تعذر حفظ المسودة. تحقق من مساحة التخزين في المتصفح.', 'error'); }
  });
  return draftQueue;
}
form.addEventListener('input', event => { if (event.target.id !== 'sector-name' && event.target.type !== 'file') scheduleDraft(); });
$('save-draft').addEventListener('click', () => void saveDraft(true));

function restore(item) {
  draftId = item?.id || crypto.randomUUID();
  for (const id of fields) {
    const input = $(id);
    input.value = item?.fields?.[id] ?? (input instanceof HTMLSelectElement ? input.options[0].value : '');
  }
  if (!$('expiry').value) $('expiry').value = defaultDeadline();
  source.value = '';
  mode = 'source';
  source.value = item?.html || '';
  editor.replaceChildren(cleanMarkup(source.value).content);
  mode = 'visual';
  bookmark = null;
  editor.hidden = $('toolbar').hidden = false;
  source.hidden = true;
  $('visual-tab').setAttribute('aria-pressed', 'true');
  $('source-tab').setAttribute('aria-pressed', 'false');
  attachments = [0, 1, 2].map(index => { const file = item?.attachments?.[index]; return file instanceof Blob || (file && file.name) ? file : null; });
  drawSectors(item?.sectors || []);
  drawFiles();
  updateAction();
}

function updateAction() {
  $('publish').textContent = t($('publication').value === 'pending' ? 'إرسال للمراجعة محليًا' : 'نشر محليًا');
}
$('publication').addEventListener('change', updateAction);
$('reset-expiry').addEventListener('click', () => { $('expiry').value = defaultDeadline(); scheduleDraft(); });

let openingPreview = false;
async function showPreview(item, published = false) {
  if (openingPreview) return;
  openingPreview = true;
  try {
    if (!published) {
      const {title, expiry, reference, status, company, phone, email, 'delivery-location': deliveryLocation, 'delivery-terms': deliveryTerms} = item.fields;
      await storage.writePreview({...item, fields:{title, expiry, reference, status, company, phone, email, 'delivery-location':deliveryLocation, 'delivery-terms':deliveryTerms}});
    }
    const url = new URL(window.RFQ_PREVIEW_PATH || 'preview.html', location.href);
    url.searchParams.set('lang', language);
    url.searchParams.set(published ? 'request' : 'draft', item.id);
    const frame = $('request-frame');
    frame.title = t('معاينة الطلب');
    frame.src = url.href;
    if (!$('preview-dialog').open) $('preview-dialog').showModal();
  } catch {
    message('تعذر فتح معاينة الطلب.', 'error');
  } finally { openingPreview = false; }
}
$('preview').addEventListener('click', () => void showPreview(snapshot()));
$('close-preview').addEventListener('click', () => $('preview-dialog').close());
$('preview-dialog').addEventListener('close', () => {
  queueMicrotask(() => { if (!$('preview-dialog').open) $('request-frame').src = 'about:blank'; });
});


async function drawRecords() {
  records = (await storage.listEntries()).sort((a, b) => b.updatedAt - a.updatedAt);
  renderRecords();
}
function renderRecords() {
  const items = records;
  $('empty-records').hidden = items.length > 0;
  $('records').replaceChildren(...items.map(item => {
    const row = document.createElement('li');
    const button = document.createElement('button');
    button.type = 'button';
    const fields = item.fields || {};    const state = fields.publication === 'pending' ? 'للمراجعة' : 'منشور محليًا';
    button.textContent = `${fields.title || t('طلب')} — ${t(state)}`;
    button.addEventListener('click', () => showPreview(item, true));
    row.append(button);
    return row;
  }));
}

form.addEventListener('submit', async event => {
  event.preventDefault();
  if (!storage || busy) return;
  const item = snapshot();
  if (!item.fields.title) { $('title').focus(); return message('اكتب عنوان الطلب أولًا.', 'error'); }
  if ($('email').validity.typeMismatch) { $('email').focus(); return message('راجع صيغة البريد الإلكتروني.', 'error'); }
  if (!cleanMarkup(item.html).content.textContent.trim()) {
    (mode === 'visual' ? editor : source).focus();
    return message('اكتب تفاصيل أو مواصفات الطلب قبل الإرسال.', 'error');
  }
  busy = true;
  clearTimeout(timer);
  fieldset.disabled = true;
  editor.contentEditable = 'false';
  message('جاري الحفظ المحلي…');
  try {
    await draftQueue;
    const saved = await storage.publish(item);
    const record = saved && saved.id ? {...item, id: String(saved.id)} : item;
    restore();
    const remote = Boolean(window.RFQ_API_BASE);
    const text = remote ? 'تم حفظ الطلب على المنصة.' : item.fields.publication === 'pending' ? 'تم حفظ الطلب للمراجعة محليًا.' : 'تم نشر الطلب في سجل التجربة فقط.';
    try { await drawRecords(); message(text, 'success'); }
    catch { message(`${text}\nحدّث الصفحة لعرض السجل.`, 'success'); }
    void showPreview(record, true);
  } catch {
    message('تعذر الإرسال المحلي. لم تُمسح بيانات الطلب؛ جرّب مرة تانية.', 'error');
  } finally {
    busy = false;
    fieldset.disabled = false;
    editor.contentEditable = 'true';
  }
});

async function start() {
  try {
    storage = await openLocalStorage();
    const savedSectors = await storage.readSectors();
    if (Array.isArray(savedSectors)) sectors = savedSectors;
    applyLanguage(new URLSearchParams(location.search).get('lang') || preference('rfq-language'));
    restore(await storage.readDraft());
    await drawRecords();
    fieldset.disabled = false;
    $('startup-message').hidden = true;
  } catch (error) { console.error('RFQ start failed', error); $('startup-message').textContent = t('تعذر فتح مساحة العمل. افتح الصفحة من رابط التشغيل المحلي، وتأكد إن المتصفح يسمح بتخزين البيانات.'); }
}
void start();

$('image').addEventListener('click', () => $('image-file').click());
$('image-file').addEventListener('change', event => {
  const file = event.target.files[0];
  event.target.value = '';
  if (!file) return;
  if (!/image\/(png|jpe?g|webp)/.test(file.type) || file.size > 5 * 1024 * 1024) return message('اختر صورة PNG أو JPG أو WebP بحجم لا يتجاوز ٥ م.ب.', 'error');
  const reader = new FileReader();
  reader.onerror = () => message('تعذر قراءة الصورة.', 'error');
  reader.onload = () => {
    const image = new Image();
    image.onerror = () => message('تعذر قراءة الصورة.', 'error');
    image.onload = () => {
      const scale = Math.min(1, 1400 / Math.max(image.width, image.height));
      const canvas = document.createElement('canvas');
      canvas.width = Math.round(image.width * scale); canvas.height = Math.round(image.height * scale);
      canvas.getContext('2d').drawImage(image, 0, 0, canvas.width, canvas.height);
      const picture = document.createElement('img');
      picture.src = canvas.toDataURL(file.type === 'image/png' ? 'image/png' : 'image/jpeg', 0.85);
      picture.alt = file.name.replace(/\.[^.]+$/, ''); picture.loading = 'lazy';
      edit('insertHTML', picture.outerHTML);
    };
    image.src = reader.result;
  };
  reader.readAsDataURL(file);
});

if (window.RFQ_API_BASE) {
  (async () => {
    const {uploadFile} = await import('./api-storage.js');
    for (let index = 0; index < 3; index += 1) {
      const input = document.querySelector(`#attachment-${index + 1}`);
      input.addEventListener('change', async () => {
        const file = input.files[0];
        if (!file) return;
        const label = document.querySelector(`#file-${index + 1}`);
        label.textContent = 'جاري الرفع…';
        try {
          const stored = await uploadFile(file);
          attachments[index] = stored;
          label.textContent = stored.name;
          message('تم رفع المرفق على المنصة.', 'success');
        } catch {
          message('تعذر رفع المرفق. جرّب ملفًا أصغر.', 'error');
          input.value = '';
        }
      });
    }
  })();
}

;
const RFQ_EDITOR_ICONS={"legacy-bold": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-bold\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M6 12h9a4 4 0 0 1 0 8H7a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1h7a4 4 0 0 1 0 8\"></path></svg>", "legacy-italic": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-italic\" aria-hidden=\"true\" focusable=\"false\"><line x1=\"19\" x2=\"10\" y1=\"4\" y2=\"4\"></line><line x1=\"14\" x2=\"5\" y1=\"20\" y2=\"20\"></line><line x1=\"15\" x2=\"9\" y1=\"4\" y2=\"20\"></line></svg>", "legacy-underline": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-underline\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M6 4v6a6 6 0 0 0 12 0V4\"></path><line x1=\"4\" x2=\"20\" y1=\"20\" y2=\"20\"></line></svg>", "legacy-heading": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-heading2 lucide-heading-2\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M4 12h8\"></path><path d=\"M4 18V6\"></path><path d=\"M12 18V6\"></path><path d=\"M21 18h-4c0-4 4-3 4-6 0-1.5-2-2.5-4-1\"></path></svg>", "legacy-paragraph": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-pilcrow\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M13 4v16\"></path><path d=\"M17 4v16\"></path><path d=\"M19 4H9.5a4.5 4.5 0 0 0 0 9H13\"></path></svg>", "legacy-list": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-list\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M3 5h.01\"></path><path d=\"M3 12h.01\"></path><path d=\"M3 19h.01\"></path><path d=\"M8 5h13\"></path><path d=\"M8 12h13\"></path><path d=\"M8 19h13\"></path></svg>", "legacy-ordered": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-list-ordered\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M11 5h10\"></path><path d=\"M11 12h10\"></path><path d=\"M11 19h10\"></path><path d=\"M4 4h1v5\"></path><path d=\"M4 9h2\"></path><path d=\"M6.5 20H3.4c0-1 2.6-1.925 2.6-3.5a1.5 1.5 0 0 0-2.6-1.02\"></path></svg>", "legacy-link": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-link\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71\"></path><path d=\"M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71\"></path></svg>", "legacy-image": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-image\" aria-hidden=\"true\" focusable=\"false\"><rect width=\"18\" height=\"18\" x=\"3\" y=\"3\" rx=\"2\" ry=\"2\"></rect><circle cx=\"9\" cy=\"9\" r=\"2\"></circle><path d=\"m21 15-3.086-3.086a2 2 0 0 0-2.828 0L6 21\"></path></svg>", "legacy-table": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-table2 lucide-table-2\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M9 3H5a2 2 0 0 0-2 2v4m6-6h10a2 2 0 0 1 2 2v4M9 3v18m0 0h10a2 2 0 0 0 2-2V9M9 21H5a2 2 0 0 1-2-2V9m0 0h18\"></path></svg>", "legacy-clear": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-remove-formatting\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M4 7V4h16v3\"></path><path d=\"M5 20h6\"></path><path d=\"M13 4 8 20\"></path><path d=\"m15 15 5 5\"></path><path d=\"m20 15-5 5\"></path></svg>", "rfq-tool-undo": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-undo2 lucide-undo-2\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M9 14 4 9l5-5\"></path><path d=\"M4 9h10.5a5.5 5.5 0 0 1 5.5 5.5a5.5 5.5 0 0 1-5.5 5.5H11\"></path></svg>", "rfq-tool-redo": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-redo2 lucide-redo-2\" aria-hidden=\"true\" focusable=\"false\"><path d=\"m15 14 5-5-5-5\"></path><path d=\"M20 9H9.5A5.5 5.5 0 0 0 4 14.5A5.5 5.5 0 0 0 9.5 20H13\"></path></svg>", "rfq-more-tools": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-ellipsis\" aria-hidden=\"true\" focusable=\"false\"><circle cx=\"12\" cy=\"12\" r=\"1\"></circle><circle cx=\"19\" cy=\"12\" r=\"1\"></circle><circle cx=\"5\" cy=\"12\" r=\"1\"></circle></svg>", "rfq-tool-strike": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-strikethrough\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M16 4H9a3 3 0 0 0-2.83 4\"></path><path d=\"M14 12a4 4 0 0 1 0 8H6\"></path><line x1=\"4\" x2=\"20\" y1=\"12\" y2=\"12\"></line></svg>", "rfq-tool-sup": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-superscript\" aria-hidden=\"true\" focusable=\"false\"><path d=\"m4 19 8-8\"></path><path d=\"m12 19-8-8\"></path><path d=\"M20 12h-4c0-1.5.442-2 1.5-2.5S20 8.334 20 7.002c0-.472-.17-.93-.484-1.29a2.105 2.105 0 0 0-2.617-.436c-.42.239-.738.614-.899 1.06\"></path></svg>", "rfq-tool-sub": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-subscript\" aria-hidden=\"true\" focusable=\"false\"><path d=\"m4 5 8 8\"></path><path d=\"m12 5-8 8\"></path><path d=\"M20 19h-4c0-1.5.44-2 1.5-2.5S20 15.33 20 14c0-.47-.17-.93-.48-1.29a2.11 2.11 0 0 0-2.62-.44c-.42.24-.74.62-.9 1.07\"></path></svg>", "rfq-tool-align-left": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-text-align-start\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M21 5H3\"></path><path d=\"M15 12H3\"></path><path d=\"M17 19H3\"></path></svg>", "rfq-tool-align-center": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-text-align-center\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M21 5H3\"></path><path d=\"M17 12H7\"></path><path d=\"M19 19H5\"></path></svg>", "rfq-tool-align-right": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-text-align-end\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M21 5H3\"></path><path d=\"M21 12H9\"></path><path d=\"M21 19H7\"></path></svg>", "rfq-tool-justify": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-text-align-justify\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M3 5h18\"></path><path d=\"M3 12h18\"></path><path d=\"M3 19h18\"></path></svg>", "rfq-tool-rtl": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-pilcrow-right\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M10 3v11\"></path><path d=\"M10 9H7a1 1 0 0 1 0-6h8\"></path><path d=\"M14 3v11\"></path><path d=\"m18 14 4 4H2\"></path><path d=\"m22 18-4 4\"></path></svg>", "rfq-tool-ltr": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-pilcrow-left\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M14 3v11\"></path><path d=\"M14 9h-3a3 3 0 0 1 0-6h9\"></path><path d=\"M18 3v11\"></path><path d=\"M22 18H2l4-4\"></path><path d=\"m6 22-4-4\"></path></svg>", "rfq-tool-indent": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-list-indent-increase\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M21 5H11\"></path><path d=\"M21 12H11\"></path><path d=\"M21 19H11\"></path><path d=\"m3 8 4 4-4 4\"></path></svg>", "rfq-tool-outdent": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-list-indent-decrease\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M21 5H11\"></path><path d=\"M21 12H11\"></path><path d=\"M21 19H11\"></path><path d=\"m7 8-4 4 4 4\"></path></svg>", "rfq-tool-code": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-code-xml\" aria-hidden=\"true\" focusable=\"false\"><path d=\"m18 16 4-4-4-4\"></path><path d=\"m6 8-4 4 4 4\"></path><path d=\"m14.5 4-5 16\"></path></svg>", "rfq-tool-pre": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-square-code\" aria-hidden=\"true\" focusable=\"false\"><path d=\"m10 9-3 3 3 3\"></path><path d=\"m14 15 3-3-3-3\"></path><rect x=\"3\" y=\"3\" width=\"18\" height=\"18\" rx=\"2\"></rect></svg>", "rfq-tool-hr": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-minus\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M5 12h14\"></path></svg>", "rfq-tool-focus": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-maximize2 lucide-maximize-2\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M15 3h6v6\"></path><path d=\"m21 3-7 7\"></path><path d=\"m3 21 7-7\"></path><path d=\"M9 21H3v-6\"></path></svg>", "rfq-tool-focus-exit": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-minimize2 lucide-minimize-2\" aria-hidden=\"true\" focusable=\"false\"><path d=\"m14 10 7-7\"></path><path d=\"M20 10h-6V4\"></path><path d=\"m3 21 7-7\"></path><path d=\"M4 14h6v6\"></path></svg>", "rfq-menu-edit": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-square-pen\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M12 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7\"></path><path d=\"M18.375 2.625a1 1 0 0 1 3 3l-9.013 9.014a2 2 0 0 1-.853.505l-2.873.84a.5.5 0 0 1-.62-.62l.84-2.873a2 2 0 0 1 .506-.852z\"></path></svg>", "rfq-menu-insert": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-circle-plus\" aria-hidden=\"true\" focusable=\"false\"><circle cx=\"12\" cy=\"12\" r=\"10\"></circle><path d=\"M8 12h8\"></path><path d=\"M12 8v8\"></path></svg>", "rfq-menu-format": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-type\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M12 4v16\"></path><path d=\"M4 7V5a1 1 0 0 1 1-1h14a1 1 0 0 1 1 1v2\"></path><path d=\"M9 20h6\"></path></svg>", "rfq-menu-table": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"18\" height=\"18\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.8\" stroke-linecap=\"round\" stroke-linejoin=\"round\" class=\"lucide lucide-table2 lucide-table-2\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M9 3H5a2 2 0 0 0-2 2v4m6-6h10a2 2 0 0 1 2 2v4M9 3v18m0 0h10a2 2 0 0 0 2-2V9M9 21H5a2 2 0 0 1-2-2V9m0 0h18\"></path></svg>"};
// Append verbatim to generated assets/editor.js, after all original handlers.
(() => {
  'use strict';
  if (document.querySelector('#rfq-extended-toolbar')) return;
  const toolbar=$('toolbar'), area=document.createElement('div');
  area.id='rfq-editor-area';area.dataset.expanded='false';
  toolbar.before(area);area.append(toolbar,editor,source);
  const extra=document.createElement('div');extra.id='rfq-extended-toolbar';toolbar.append(extra);
  const tr=(en,ar)=>document.documentElement.lang==='ar'?ar:en;
  const labels=[];
  function paintLabel(el,en,ar){
    let text=tr(en,ar),iconKey=el.dataset.rfqIcon||el.id;
    if(el.id==='rfq-tool-focus'&&el.getAttribute('aria-pressed')==='true'){iconKey='rfq-tool-focus-exit';text=tr('Exit expanded editor','إنهاء توسيع المحرر');}
    const svg=typeof RFQ_EDITOR_ICONS==='undefined'?null:RFQ_EDITOR_ICONS[iconKey];
    if(svg&&el.localName==='button'){
      const template=document.createElement('template');template.innerHTML=svg;
      el.replaceChildren(template.content.cloneNode(true));el.classList.add('rfq-icon-button');el.setAttribute('aria-label',text);el.title=text;
    }else el.textContent=text;
    return el;
  }
  function label(el,en,ar){labels.push([el,en,ar]);return paintLabel(el,en,ar);}
  function button(id,en,ar,fn,parent=extra){const b=document.createElement('button');b.type='button';b.id=id;label(b,en,ar);b.addEventListener('click',()=>{if(!busy&&mode==='visual'&&!fieldset.disabled)fn();});parent.append(b);return b;}
  for(const [selector,key,en,ar] of [
    ['[data-cmd=bold]','bold','Bold','خط عريض'],['[data-cmd=italic]','italic','Italic','خط مائل'],['[data-cmd=underline]','underline','Underline','تسطير'],
    ['[data-cmd=formatBlock][data-value=h2]','heading','Heading','عنوان'],['[data-cmd=formatBlock][data-value=p]','paragraph','Paragraph','فقرة'],
    ['[data-cmd=insertUnorderedList]','list','Bullet list','قائمة نقطية'],['[data-cmd=insertOrderedList]','ordered','Numbered list','قائمة مرقمة'],
    ['#link','link','Link','رابط'],['#image','image','Image','صورة'],['#table','table','Table','جدول'],['[data-cmd=removeFormat]','clear','Clear formatting','مسح التنسيق']
  ]){const el=toolbar.querySelector(':scope > '+selector);if(el){el.dataset.rfqIcon='legacy-'+key;label(el,en,ar);}}
  function remember(){const s=getSelection();if(s?.rangeCount&&editor.contains(s.getRangeAt(0).commonAncestorContainer))bookmark=s.getRangeAt(0).cloneRange();}
  function path(node){const p=[];while(node&&node!==editor){if(!node.parentNode)return null;p.unshift([...node.parentNode.childNodes].indexOf(node));node=node.parentNode;}return node===editor?p:null;}
  function caret(){const s=getSelection();if(!s?.rangeCount)return null;const r=s.getRangeAt(0),a=path(r.startContainer),b=path(r.endContainer);return a&&b?{a,b,x:r.startOffset,y:r.endOffset}:null;}
  function resetCaret(saved){try{const resolve=p=>p.reduce((n,i)=>n.childNodes[i],editor);const r=document.createRange();r.setStart(resolve(saved.a),saved.x);r.setEnd(resolve(saved.b),saved.y);bookmark=r;restoreSelection();}catch{bookmark=null;restoreSelection();}}
  let history=[],index=-1,applying=false,ready=false;
  function syncHistory(){if(!ready||applying)return;const html=editor.innerHTML,c=caret();if(history[index]?.html===html){if(c)history[index].caret=c;return;}history.splice(index+1);history.push({html,caret:c});if(history.length>60)history.shift();index=history.length-1;updateHistory();}
  function updateHistory(){undo.disabled=index<=0;redo.disabled=index>=history.length-1;}
  function travel(delta){if(!ready)return;syncHistory();const next=index+delta;if(next<0||next>=history.length)return;index=next;applying=true;editor.innerHTML=history[index].html;cell=null;selectedImage=null;resetCaret(history[index].caret);applying=false;updateHistory();scheduleDraft();}
  const undo=button('rfq-tool-undo','Undo','تراجع',()=>travel(-1));
  const redo=button('rfq-tool-redo','Redo','إعادة',()=>travel(1));
  function transact(fn){if(busy||mode!=='visual'||fieldset.disabled)return;document.querySelector('.rfq-tools-dialog[open]')?.close();restoreSelection();syncHistory();const before=editor.innerHTML,saved=caret(),beforeHistory=history.slice(),beforeIndex=index;applying=true;try{fn();if(editor.innerHTML.length>60000){editor.innerHTML=before;resetCaret(saved);throw new Error(tr('Content exceeds the 60,000 character limit. Remove content first.','المحتوى يتجاوز حد ٦٠ ألف حرف. احذف جزءًا أولًا.'));}applying=false;remember();syncHistory();scheduleDraft();}catch(e){applying=true;history=beforeHistory;index=beforeIndex;editor.innerHTML=before;cell=null;selectedImage=null;resetCaret(saved);applying=false;updateHistory();message(e.message,'error');}}
  const command=(cmd,value)=>transact(()=>edit(cmd,value));
  const format=document.createElement('select');format.id='rfq-block-format';format.setAttribute('aria-label',tr('Block format','تنسيق الفقرة'));
  [['p','Paragraph','فقرة'],['h2','Heading 2','عنوان ٢'],['h3','Heading 3','عنوان ٣'],['h4','Heading 4','عنوان ٤']].forEach(([value,en,ar])=>{const o=document.createElement('option');o.value=value;label(o,en,ar);format.append(o);});
  format.addEventListener('pointerdown',remember);format.addEventListener('change',()=>command('formatBlock',format.value));extra.append(format);
  const more=button('rfq-more-tools','More tools','أدوات إضافية',()=>{details.hidden=!details.hidden;more.setAttribute('aria-expanded',String(!details.hidden));});more.setAttribute('aria-expanded','false');more.setAttribute('aria-controls','rfq-extra-buttons');
  const details=document.createElement('div');details.id='rfq-extra-buttons';details.hidden=true;extra.append(details);
  const specs=[['strike','Strike','شطب','strikeThrough'],['sup','Superscript','مرتفع','superscript'],['sub','Subscript','منخفض','subscript'],['align-left','Left','يسار','justifyLeft'],['align-center','Center','وسط','justifyCenter'],['align-right','Right','يمين','justifyRight'],['justify','Justify','ضبط','justifyFull']];
  specs.forEach(([id,en,ar,cmd])=>button('rfq-tool-'+id,en,ar,()=>command(cmd),details));
  function currentBlock(){restoreSelection();let node=getSelection().anchorNode;if(node?.nodeType===3)node=node.parentElement;return node?.closest('p,h2,h3,h4,li,blockquote,pre,td,th')||null;}
  for(const dir of ['rtl','ltr'])button('rfq-tool-'+dir,dir.toUpperCase(),dir==='rtl'?'يمين لليسار':'يسار لليمين',()=>transact(()=>{let block=currentBlock();if(!block){edit('formatBlock','p');block=currentBlock();}if(block&&editor.contains(block))block.dir=dir;}),details);
  for(const [id,en,ar,step] of [['indent','Indent','زيادة المسافة',24],['outdent','Outdent','تقليل المسافة',-24]])button('rfq-tool-'+id,en,ar,()=>transact(()=>{const b=currentBlock();if(b?.localName==='li'){edit(step>0?'indent':'outdent');}else if(b)b.style.marginInlineStart=Math.max(0,Math.min(192,(parseFloat(b.style.marginInlineStart)||0)+step))+'px';}),details);
  button('rfq-tool-code','Inline code','كود ضمني',()=>transact(()=>{const s=getSelection(),r=s.getRangeAt(0),c=document.createElement('code');c.append(r.extractContents());if(!c.textContent)c.textContent='code';r.insertNode(c);r.selectNodeContents(c);bookmark=r;}),details);
  button('rfq-tool-pre','Preformatted','نص منسق مسبقًا',()=>command('formatBlock','pre'),details);
  button('rfq-tool-hr','Horizontal line','خط أفقي',()=>command('insertHorizontalRule'),details);
  const focus=button('rfq-tool-focus','Expand editor','توسيع المحرر',()=>{const expanded=area.dataset.expanded!=='true';area.dataset.expanded=String(expanded);focus.setAttribute('aria-pressed',String(expanded));paintLabel(focus,'Expand editor','توسيع المحرر');if(expanded)editor.focus();},extra);focus.setAttribute('aria-pressed','false');
  let cell=null,selectedImage=null,openMenu=null;
  editor.addEventListener('click',e=>{cell=e.target.closest('td,th');selectedImage=e.target.closest('img');remember();});
  function activeCell(){if(cell&&editor.contains(cell))return cell;const n=bookmark?.startContainer;const candidate=(n?.nodeType===3?n.parentElement:n)?.closest?.('td,th');return candidate&&editor.contains(candidate)?candidate:null;}
  function closeMenus(returnFocus=false){if(openMenu){const {panel,trigger}=openMenu;panel.hidden=true;trigger.setAttribute('aria-expanded','false');openMenu=null;if(returnFocus)trigger.focus();}}
  function positionMenu(panel,trigger){
    panel.removeAttribute('style');
    if(innerWidth<=600)return;
    panel.style.position='fixed';panel.style.insetInlineStart='auto';panel.style.maxHeight=Math.min(340,Math.max(80,innerHeight-24))+'px';
    const r=trigger.getBoundingClientRect(),w=panel.offsetWidth,h=panel.offsetHeight;
    const left=getComputedStyle(trigger).direction==='rtl'?r.right-w:r.left;
    panel.style.left=Math.max(12,Math.min(left,innerWidth-w-12))+'px';
    const top=r.bottom+4+h<=innerHeight-12?r.bottom+4:r.top-h-4;
    panel.style.top=Math.max(12,Math.min(top,innerHeight-h-12))+'px';
  }
  window.addEventListener('resize',()=>closeMenus());
  function menu(id,en,ar,items){const wrap=document.createElement('span');wrap.className='rfq-tool-menu';extra.append(wrap);const panel=document.createElement('div');panel.className='rfq-menu-panel';panel.id=id+'-items';panel.role='menu';panel.hidden=true;
    const trigger=button(id,en,ar,()=>{const was=openMenu?.panel===panel;closeMenus();if(!was){for(const b of panel.querySelectorAll('button'))b.disabled=b.dataset.context==='cell'&&!activeCell();panel.hidden=false;positionMenu(panel,trigger);trigger.setAttribute('aria-expanded','true');openMenu={panel,trigger};panel.querySelector('button:not(:disabled)')?.focus();}},wrap);
    trigger.setAttribute('aria-haspopup','menu');trigger.setAttribute('aria-expanded','false');trigger.setAttribute('aria-controls',panel.id);wrap.append(panel);
    for(const [action,enLabel,arLabel,fn,context] of items){const b=button('',enLabel,arLabel,()=>{closeMenus();fn();},panel);b.role='menuitem';b.dataset.action=action;if(context)b.dataset.context=context;}
    panel.addEventListener('keydown',e=>{const items=[...panel.querySelectorAll('button:not(:disabled)')];let i=items.indexOf(document.activeElement);if(['ArrowDown','ArrowUp','Home','End'].includes(e.key)){e.preventDefault();i=e.key==='Home'?0:e.key==='End'?items.length-1:(i+(e.key==='ArrowDown'?1:-1)+items.length)%items.length;items[i]?.focus();}if(e.key==='Escape'){e.preventDefault();closeMenus(true);}if(e.key==='Tab')closeMenus();});
  }
  document.addEventListener('pointerdown',e=>{if(!e.target.closest('.rfq-tool-menu'))closeMenus();});
  function dialog(kind,en,ar,fields,apply,remove){remember();closeMenus();const saved=bookmark?.cloneRange();const d=document.createElement('dialog');d.id='rfq-'+kind+'-dialog';d.className='rfq-tools-dialog';const title=document.createElement('h2');title.id=d.id+'-title';title.textContent=tr(en,ar);d.setAttribute('aria-labelledby',title.id);d.append(title);const f=document.createElement('form');f.noValidate=false;d.append(f);const inputs={};
    for(const spec of fields){const [key,enLabel,arLabel,type='text',value='',options]=spec;const l=document.createElement('label');l.textContent=tr(enLabel,arLabel);const input=document.createElement(type==='select'?'select':'input');input.id='rfq-'+kind+'-'+key;input.name=key;if(type==='select'){for(const option of options){const o=document.createElement('option');o.value=option[0];o.textContent=tr(option[1],option[2]);input.append(o);}}else input.type=type;
      if(type==='number'){input.min='1';input.max=kind==='table'?'12':key==='width'?'320':'220';input.required=true;}if(type==='file')input.accept='image/png,image/jpeg,image/webp';if(key==='border'){input.min='0';input.max='8';}input.value=type==='file'?'':value;l.append(input);f.append(l);inputs[key]=input;
    }
    const error=document.createElement('p');error.id='rfq-dialog-error';error.role='alert';f.append(error);const actions=document.createElement('div');actions.className='rfq-dialog-actions';f.append(actions);
    const cancel=document.createElement('button');cancel.type='button';cancel.id='rfq-dialog-cancel';cancel.textContent=tr('Cancel','إلغاء');cancel.onclick=()=>{d.close();d.remove();bookmark=saved;restoreSelection();};actions.append(cancel);
    if(remove){const b=document.createElement('button');b.type='button';b.id='rfq-dialog-remove';b.textContent=tr('Remove','إزالة');b.onclick=()=>{bookmark=saved;transact(remove);d.close();};actions.append(b);}
    const ok=document.createElement('button');ok.type='submit';ok.id='rfq-dialog-apply';ok.textContent=tr('Apply','تطبيق');actions.append(ok);
    f.addEventListener('submit',async e=>{e.preventDefault();if(!f.reportValidity())return;ok.disabled=true;try{bookmark=saved;await apply(inputs);d.close();d.remove();}catch(ex){error.textContent=ex.message;}finally{ok.disabled=false;}});
    d.addEventListener('cancel',e=>{e.preventDefault();d.close();d.remove();bookmark=saved;restoreSelection();});d.addEventListener('close',()=>d.remove());document.body.append(d);d.showModal();return inputs;
  }
  function linkDialog(){restoreSelection();const n=getSelection().anchorNode,link=(n?.nodeType===3?n.parentElement:n)?.closest?.('a');dialog('link','Insert / edit link','إدراج / تعديل رابط',[['url','HTTP(S) URL','رابط HTTP(S)','url',link?.getAttribute('href')||'']],inputs=>{const href=safeLink(inputs.url.value);if(!href)throw new Error(tr('Use an http:// or https:// URL.','استخدم رابط http:// أو https://.'));transact(()=>{if(link&&editor.contains(link))link.href=href;else if(!getSelection().isCollapsed)edit('createLink',href);else{const a=document.createElement('a');a.href=href;a.textContent=href;edit('insertHTML',a.outerHTML);}});},link?()=>link.replaceWith(...link.childNodes):null);}
  async function raster(file){if(!/^image\/(png|jpeg|webp)$/.test(file.type)||!file.size||file.size>5*1024*1024)throw new Error(tr('Choose PNG, JPEG or WebP up to 5 MB.','اختر PNG أو JPEG أو WebP حتى ٥ م.ب.'));const url=URL.createObjectURL(file);try{const image=new Image();image.src=url;await image.decode();const scale=Math.min(1,320/image.width,220/image.height);const canvas=document.createElement('canvas');canvas.width=Math.max(1,Math.round(image.width*scale));canvas.height=Math.max(1,Math.round(image.height*scale));canvas.getContext('2d').drawImage(image,0,0,canvas.width,canvas.height);let src=canvas.toDataURL('image/webp',0.8);if(src.length>22000)src=canvas.toDataURL('image/jpeg',0.55);return {src,width:canvas.width,height:canvas.height};}finally{URL.revokeObjectURL(url);}}
  function imageDialog(){const image=selectedImage&&editor.contains(selectedImage)?selectedImage:null;dialog('image','Insert / edit image (medium)','إدراج / تعديل صورة (متوسطة)',[['file','Local raster image','صورة محلية','file'],['alt','Alternative text','النص البديل','text',image?.alt||''],['width','Width (1–320)','العرض (١–٣٢٠)','number',image?.width||320],['height','Height (1–220)','الارتفاع (١–٢٢٠)','number',image?.height||220]],async inputs=>{let data;if(inputs.file.files[0])data=await raster(inputs.file.files[0]);else if(!image)throw new Error(tr('Choose a local image first.','اختر صورة محلية أولًا.'));const img=image?.cloneNode()||document.createElement('img');if(data)img.src=data.src;img.alt=inputs.alt.value.slice(0,200);img.width=Math.min(Number(inputs.width.value),data?.width||320);img.height=Math.min(Number(inputs.height.value),data?.height||220);img.loading='lazy';img.style.width=img.getAttribute('width')+'px';img.style.height=img.getAttribute('height')+'px';if(editor.innerHTML.length-(image?.outerHTML.length||0)+img.outerHTML.length+100>60000)throw new Error(tr('Image exceeds remaining content budget. Remove content or use a smaller image.','الصورة تتجاوز المساحة المتاحة. احذف محتوى أو استخدم صورة أصغر.'));transact(()=>{if(image)image.replaceWith(img);else edit('insertHTML',img.outerHTML);});selectedImage=img;},image?()=>image.remove():null);}
  function insertTable(){dialog('table','Insert table','إدراج جدول',[['rows','Rows (1–12)','الصفوف (١–١٢)','number',2],['cols','Columns (1–12)','الأعمدة (١–١٢)','number',3]],inputs=>{const table=document.createElement('table');table.border='1';const body=table.createTBody();for(let r=0;r<+inputs.rows.value;r++){const row=body.insertRow();for(let c=0;c<+inputs.cols.value;c++)row.insertCell().append(document.createElement('br'));}command('insertHTML',table.outerHTML+'<p><br></p>');});}
  function tableAction(action){const c=activeCell();if(!c)return;const t=c.closest('table');
    if(action==='cell-properties'){dialog('cell','Cell properties','خصائص الخلية',[['align','Horizontal alignment','المحاذاة الأفقية','select',c.style.textAlign||'start',[['start','Start','بداية'],['left','Left','يسار'],['center','Center','وسط'],['right','Right','يمين'],['justify','Justify','ضبط']]],['vertical','Vertical alignment','المحاذاة الرأسية','select',c.style.verticalAlign||'top',[['top','Top','أعلى'],['middle','Middle','وسط'],['bottom','Bottom','أسفل']]],['header','Cell type','نوع الخلية','select',c.tagName==='TH'?'th':'td',[['td','Data','بيانات'],['th','Header','عنوان']]]],i=>transact(()=>{let target=c;if(c.localName!==i.header.value){target=document.createElement(i.header.value);for(const a of c.attributes)target.setAttribute(a.name,a.value);target.append(...c.childNodes);c.replaceWith(target);cell=target;}target.style.textAlign=i.align.value;target.style.verticalAlign=i.vertical.value;}));return;}
    if(action==='table-properties'){dialog('table-properties','Table properties','خصائص الجدول',[['caption','Caption','عنوان الجدول','text',t.caption?.textContent||''],['width','Width (1–100 %)','العرض (١–١٠٠٪)','number',parseFloat(t.style.width)||100],['border','Border (0–8)','الحدود (٠–٨)','number',t.getAttribute('border')||1]],i=>{if(+i.width.value>100)throw new Error(tr('Table width must be 1–100%.','عرض الجدول بين ١ و١٠٠٪.'));transact(()=>{if(i.caption.value)t.createCaption().textContent=i.caption.value;else t.caption?.remove();t.style.width=i.width.value+'%';t.setAttribute('border',i.border.value);});});return;}
    transact(()=>{
      const rows=[...t.rows],r=rows.indexOf(c.parentElement),ci=c.cellIndex;
      if(action==='table-delete'){t.remove();cell=null;return;}
      const hasSpans=[...t.querySelectorAll('td,th')].some(x=>x.colSpan>1||x.rowSpan>1);
      if(['row-add','row-remove','col-add','col-remove'].includes(action)&&hasSpans)throw new Error(tr('Split merged cells before adding or removing rows / columns.','قسّم الخلايا المدمجة قبل تعديل الصفوف أو الأعمدة.'));
      if(action==='row-add'){const row=t.insertRow(r+1);for(let i=0;i<c.parentElement.cells.length;i++)row.insertCell().append(document.createElement('br'));}
      if(action==='row-remove'){if(rows.length===1){t.remove();cell=null;}else{c.parentElement.remove();cell=rows[r===0?1:r-1].cells[Math.min(ci,rows[r===0?1:r-1].cells.length-1)];}}
      if(['col-add','col-remove'].includes(action)&&!rows.every(row=>row.cells.length===rows[0].cells.length))throw new Error(tr('Rows have different column counts. Rebuild a rectangular table before changing columns.','عدد الأعمدة غير متساوٍ بين الصفوف. أنشئ جدولًا منتظمًا قبل تعديل الأعمدة.'));
      if(action==='col-add')rows.forEach(row=>row.insertCell(ci+1).append(document.createElement('br')));
      if(action==='col-remove'){if(c.parentElement.cells.length===1){t.remove();cell=null;}else{rows.forEach(row=>row.deleteCell(ci));cell=rows[r].cells[Math.max(0,ci-1)];}}
      if(action==='merge-right'){const next=c.nextElementSibling;if(!next||c.rowSpan!==next.rowSpan||c.colSpan+next.colSpan>12)throw new Error(tr('No compatible cell on the right.','لا توجد خلية متوافقة يمينًا.'));c.append(document.createElement('br'),...next.childNodes);c.colSpan+=next.colSpan;next.remove();}
      if(action==='merge-down'){const grid=tableGrid(t),pos=findCell(grid,c),next=grid[pos.r+c.rowSpan]?.[pos.c];if(!next||next===c||next.parentElement.parentElement!==c.parentElement.parentElement||next.colSpan!==c.colSpan||c.rowSpan+next.rowSpan>12||findCell(grid,next).c!==pos.c)throw new Error(tr('No compatible cell below.','لا توجد خلية متوافقة أسفل.'));c.append(document.createElement('br'),...next.childNodes);c.rowSpan+=next.rowSpan;next.remove();}
      if(action==='split'){const grid=tableGrid(t),pos=findCell(grid,c),rs=c.rowSpan,cs=c.colSpan;for(let y=0;y<rs;y++){for(let x=0;x<cs;x++){if(x===0&&y===0)continue;const row=t.rows[pos.r+y];if(!row)continue;const n=c.cloneNode(false);n.removeAttribute('colspan');n.removeAttribute('rowspan');n.append(document.createElement('br'));const anchor=[...row.cells].find(el=>el!==c&&grid.some(line=>line.includes(el))&&findCell(grid,el).c>pos.c+x);row.insertBefore(n,anchor||null);}}c.removeAttribute('colspan');c.removeAttribute('rowspan');}
      cell=editor.contains(c)?c:cell;
    });
  }
  function tableGrid(t){const grid=[];[...t.rows].forEach((row,r)=>{grid[r]||=[];let col=0;for(const c of row.cells){while(grid[r][col])col++;for(let y=0;y<c.rowSpan;y++){grid[r+y]||=[];for(let x=0;x<c.colSpan;x++)grid[r+y][col+x]=c;}col+=c.colSpan;}});return grid;}
  function findCell(grid,c){for(let r=0;r<grid.length;r++){const col=grid[r].indexOf(c);if(col>=0)return {r,c:col};}throw new Error('Cell not found');}
  menu('rfq-menu-edit','Edit','تحرير',[['undo','Undo (Ctrl+Z)','تراجع (Ctrl+Z)',()=>travel(-1)],['redo','Redo (Ctrl+Y)','إعادة (Ctrl+Y)',()=>travel(1)],['select-all','Select all','تحديد الكل',()=>{restoreSelection();document.execCommand('selectAll');remember();}]]);
  menu('rfq-menu-insert','Insert','إدراج',[['link','Link (Ctrl+K)','رابط (Ctrl+K)',linkDialog],['image','Image','صورة',imageDialog],['table','Table','جدول',insertTable],['hr','Horizontal line','خط أفقي',()=>command('insertHorizontalRule')]]);
  menu('rfq-menu-format','Format','تنسيق',[['bold','Bold','عريض',()=>command('bold')],['italic','Italic','مائل',()=>command('italic')],['underline','Underline','تسطير',()=>command('underline')],['strike','Strikethrough','شطب',()=>command('strikeThrough')],['sup','Superscript','نص مرتفع',()=>command('superscript')],['sub','Subscript','نص منخفض',()=>command('subscript')],['code','Inline code','كود ضمني',()=>document.getElementById('rfq-tool-code').click()],['paragraph','Paragraph','فقرة',()=>command('formatBlock','p')],...['h2','h3','h4'].map((v,i)=>[v,'Heading '+(i+2),'عنوان '+(i+2),()=>command('formatBlock',v)]),['pre','Preformatted','نص منسق مسبقًا',()=>command('formatBlock','pre')],['clear','Clear formatting','مسح التنسيق',()=>command('removeFormat')]]);
  const tableItems=[['row-add','Add row below','إضافة صف أسفل'],['row-remove','Remove row','حذف الصف'],['col-add','Add column after','إضافة عمود بعد'],['col-remove','Remove column','حذف العمود'],['merge-right','Merge with next cell','دمج مع الخلية التالية'],['merge-down','Merge with cell below','دمج مع الخلية أسفل'],['split','Split merged cell','تقسيم الخلية المدمجة'],['cell-properties','Cell properties','خصائص الخلية'],['table-properties','Table properties','خصائص الجدول'],['table-delete','Delete table','حذف الجدول']];
  menu('rfq-menu-table','Table','جدول',[['table-insert','Insert table','إدراج جدول',insertTable],...tableItems.map(([id,en,ar])=>[id,en,ar,()=>tableAction(id),'cell'])]);
  for(const [id,fn] of [['link',linkDialog],['image',imageDialog],['table',insertTable]])$(id).addEventListener('click',e=>{e.preventDefault();e.stopImmediatePropagation();if(!busy&&mode==='visual')fn();},true);
  toolbar.addEventListener('pointerdown',e=>{remember();if(e.target.closest('button'))e.preventDefault();},true);
  toolbar.addEventListener('click',()=>{if(ready)queueMicrotask(syncHistory);},true);
  editor.addEventListener('beforeinput',e=>{if(e.inputType==='historyUndo'||e.inputType==='historyRedo'){e.preventDefault();travel(e.inputType==='historyUndo'?-1:1);}else syncHistory();});
  editor.addEventListener('input',syncHistory);
  $('visual-tab').addEventListener('click',()=>queueMicrotask(syncHistory));
  editor.addEventListener('keydown',e=>{if((e.ctrlKey||e.metaKey)&&!e.altKey){const key=e.key.toLowerCase();if(['z','y','k'].includes(key)){e.preventDefault();e.stopImmediatePropagation();if(key==='k')linkDialog();else travel(key==='y'||e.shiftKey?1:-1);}}},true);
  document.addEventListener('keydown',e=>{if(e.key==='Escape'){if(openMenu){e.preventDefault();closeMenus(true);}else if(!document.querySelector('.rfq-tools-dialog[open]')&&area.dataset.expanded==='true'){area.dataset.expanded='false';focus.setAttribute('aria-pressed','false');paintLabel(focus,'Expand editor','توسيع المحرر');focus.focus();}}});
  document.addEventListener('selectionchange',()=>{if(!editor.contains(getSelection()?.anchorNode))return;const n=getSelection().anchorNode,b=(n?.nodeType===3?n.parentElement:n)?.closest?.('p,h2,h3,h4');if(b)format.value=b.localName;});
  new MutationObserver(()=>{for(const [el,en,ar]of labels)paintLabel(el,en,ar);format.setAttribute('aria-label',tr('Block format','تنسيق الفقرة'));}).observe(document.documentElement,{attributes:true,attributeFilter:['lang']});
  extra.append(details);
  function initialize(){if(ready||fieldset.disabled)return;ready=true;syncHistory();area.dataset.rfqToolsReady='true';window.__rfqAdvancedReady=true;}
  const observer=new MutationObserver(initialize);observer.observe(fieldset,{attributes:true,attributeFilter:['disabled']});initialize();
})();
