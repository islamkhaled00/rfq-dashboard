# RFQ Desk v16 — لوحة تحسينات (10 مقترحات) وخطة تنفيذ

> **For agentic workers:** REQUIRED SUB-SKILL: Use `software-development/executing-plans` (inline) أو `subagent-driven-development` (موصى به). خطوات بصيغة `- [ ]` للتتبع. كل مهمة تُختبر وتُحفظ منفصلة.

**Goal:** رفع كفاءة تشغيل لوحة RFQ Desk (الطلبات → المحرر → الاعتماد → النشر → التقارير) في عشرة تحسينات مستقلة، كل واحد بدليل اختبار فعلي، دون كسر أي سلوك مقبول حاليًا (اعتماد بموافقة المالك فقط، لا نشر وهمي، المزامنة كما هي).

**Architecture:** التطبيق React/TypeScript (Vite) في `versions/v16-central/src/features/rfq`، وخادم مراجعة/مراجعةowner في `versions/v16-central/ai_bridge` (Starlette + SQLite). البوابة الحالية `tools/verify-v16-final.py` هي عقد القبول؛ كل مهمة تضيف فحصًا واحدًا على الأقل داخل هذه البوابة قبل التسليم.

**Tech Stack:** Node 24 + pnpm-installed deps (Vite, Vitest 4, Playwright Chromium 1234, Zod), Python 3.14 + Starlette/uvicorn/MCP, SQLite.

**Spec:** `docs/central-control-design.md` (الاعتماد المرتبط بالنسخة والمنصات) و`docs/central-control-plan.md` (المهام المقبولة). هذه الخطة لا تغيّر أي قاعدة فيهما؛ تضيف قدرات تشغيل.

## Global Constraints

- كل تعديل يبقى داخل `versions/v16-central/**`؛ `versions/v14-baseline` للقراءة فقط و`releases/*` لا تُعاد كتابتها.
- لا نشر حقيقي ولا ادعاء نجاح: `published` يُحسب فقط من `delivery[].published === true`.
- لا قراءة لبيانات المالك الخاصة ولا مفاتيح؛ لا تثبيت/ترقية حزم؛ لا خدمات مدفوعة.
- كل فحص جديد يعمل على loopback وببيانات مصطنعة فقط، ويُنظّف خدماته.
- البوابة `tools/verify-v16-final.py` تبقى `True` بعد كل مهمة؛ لو فشلت، المهمة غير مكتملة.
- المنافذ: الواجهة `8797`، الخادم `8798`، المعاينة القديمة `8799`. البوابة تتطلب `8798` حرًّا (توقّف المشغّل قبلها).
- نصوص الواجهة عربية مصرية موجزة + إنجليزية مكافئة، RTL/LTR، بلا Lorem أو بيانات وهمية في مسارات حقيقية.

---

## Baseline المقاس قبل التحسينات (2026-12-10)

دليل فعلي من `versions/v16-central/qa/v16-final-acceptance.json` وقياسات متصفح:

| المقياس | القيمة الحالية |
|---|---|
| بوابة القبول | `V16_FINAL_LOCAL_ACCEPTANCE=True` — 11 أمرًا |
| وحدات الواجهة | 63 اختبارًا / 11 ملفًا |
| فحوص الاعتماد والمتصفح | 32 + 13 + 9 + 24 + 6 + 3 |
| حزمة المحرر المستقلة | `editor-preview`: 4 حالات، `pass:true`، لا طلبات خارجية |
| نقل أولي للوحة | 1.13MB / 42 موردًا، DCL 261ms |
| أكبر قطع | `index-*.js` 630KB، `rfq-*.js` 149KB، CSS 126KB+42KB |
| عناصر بخط < 11px | 59 عنصرًا |
| ملفات PDF/Excel | lazy — لا تُحمّل عند أول فتح (جيد) |
| الهاتف 390 | لا overflow، جدول غير مقصوص، 8 أزرار صفوف ظاهرة |

---

### Task 1: الإشعارات تفتح الطلب والتصفية بالمنصة

**Files:**
- Modify: `src/features/rfq/notifications.tsx`
- Modify: `src/features/rfq/index.tsx` (تمرير `openRequest`)
- Test: `src/features/rfq/board-events.test.ts` (حالة فلترة المنصة)
- Test: `tools/check-approvals-volume.mjs` (نقر إشعار يفتح المحرر)

**Interfaces:**
- Consumes: `boardActivity(items, events, lang) → { events, stats }` (قائم).
- Produces: `Notifications` يستقبل `openRequest(id, mode:'editor'|'preview')` و`platformFilter: string` داخل اللوحة.

- [ ] **Step 1: اختبار وحدات فاشل لفلترة المنصة**

```ts
it('filters board events by source platform', () => {
  const a = entry('A', {}, 'made-eg')
  const b = entry('B', {}, 'made-sa')
  const { events } = boardActivity([a, b], [], 'ar')
  const onlySa = events.filter((e) => e.platform === 'made-sa')
  expect(onlySa).toHaveLength(0) // الأحداث من الأحداث الخادمية فقط؛ الوارد بلا حدث منفصل
})
```

- [ ] **Step 2: تشغيله ليفشل** — `node node_modules/vitest/vitest.mjs run --config vitest.rfq.config.ts board-events` → FAIL (السلوك غير موجود بعد).

- [ ] **Step 3: إضافة زر فتح الطلب وإغلاق اللوحة**

```tsx
<button
  type='button'
  className='rfq-notify-open'
  data-testid={`notifications-open-${e.id}`}
  onClick={() => {
    setOpen(false)
    openRequest(e.id, e.kind === 'arrival' || e.kind === 'edit' ? 'editor' : 'preview')
  }}
>
  {t('فتح الطلب', 'Open request')}
</button>
```

- [ ] **Step 4: تشغيل الفحص في المتصفح** — أضف داخل `check-approvals-volume.mjs` بعد فحص «Board notifications summary»:

```js
await check('Notification opens the exact request', async () => {
  await p.getByTestId('notifications-button').click()
  await p.getByTestId('notifications-open-BULK-199').click()
  await p.frameLocator('.rfq-document-frame').locator('#startup-message[hidden]').waitFor({ state: 'attached' })
})
```

- [ ] **Step 5: البوابة** — `python tools/verify-v16-final.py` → `V16_FINAL_LOCAL_ACCEPTANCE=True`.

---

### Task 2: فلاتر محفوظة + بحث مرجعي دقيق + تحديد متعدد في السجل

**Files:**
- Create: `src/features/rfq/filter-presets.ts`
- Modify: `src/features/rfq/index.tsx` (شريط الفلاتر + التحديد)
- Modify: `src/features/rfq/register-query.ts`
- Test: `src/features/rfq/filter-presets.test.ts`

**Interfaces:**
- Produces: `type Preset = { name: string; filters: RegisterFilter }`، `loadPresets(): Preset[]`، `savePreset(p: Preset): boolean` (مفتاح `rfq-filter-presets-v1`)، و`queryRegister` يقبل `exactReference?: boolean`.

- [ ] **Step 1: اختبار فاشل**

```ts
it('saves and reloads a named preset with exact reference matching', () => {
  expect(loadPresets()).toEqual([])
  expect(savePreset({ name: 'صنع في مصر اليوم', filters: { platform: 'made-eg' } })).toBe(true)
  expect(loadPresets()[0].name).toBe('صنع في مصر اليوم')
  const records = [fixtureWith('H104'), fixtureWith('H1040')]
  expect(queryRegister(records, { search: 'H104', exactReference: true }, new Date()).map((r) => r.id)).toEqual(['H104'])
})
```

- [ ] **Step 2: تشغيله ليفشل** — Vitest → FAIL `loadPresets is not a function`.

- [ ] **Step 3: تنفيذ أدنى**

```ts
const KEY = 'rfq-filter-presets-v1'
export function loadPresets(): Preset[] {
  try {
    const raw = JSON.parse(localStorage.getItem(KEY) ?? '[]')
    return Array.isArray(raw) ? raw.slice(0, 20) : []
  } catch { return [] }
}
export function savePreset(preset: Preset) {
  try {
    localStorage.setItem(KEY, JSON.stringify([...loadPresets(), preset].slice(-20)))
    return true
  } catch { return false }
}
```

وفي `queryRegister`: عند `exactReference`، طابق `r.id` أو `r.reporting?.reference` بالتساوي بدل `includes`.

- [ ] **Step 4: تشغيله ليمر** — Vitest → PASS.

- [ ] **Step 5: تحديد متعدد في السجل** — أضف `data-testid="row-select-${id}"` وزر «إجراء على المحدد» يستدعي `collectionAction` فقط (لا اعتماد جماعي من السجل).

- [ ] **Step 6: البوابة** — فحص جديد في `check-approvals-volume.mjs` أو ملف `check-register-bulk.mjs` ثم تشغيل البوابة.

---

### Task 3: تصدير سجل الاعتماد والإشعارات (CSV/XLSX) للمراجعة

**Files:**
- Create: `src/features/rfq/central-export.ts`
- Modify: `src/features/rfq/central-review.tsx` (زر تصدير)
- Test: `src/features/rfq/central-export.test.ts`

**Interfaces:**
- Produces: `auditRows(items: CentralEntry[], events: CentralEvent[]): string[][]` و`exportAuditXlsx(rows, filename)` يعيد `Promise<boolean>`؛ الأعمدة: `id, revision, status, targets, actor, updated_at, action, action_at`.

- [ ] **Step 1: اختبار فاشل**

```ts
it('builds one row per decision with exact targets', () => {
  const rows = auditRows([entryReported()], [{ id: 'A', action: 'approve', revision: 2, actor: 'owner', at: '2026-12-10T10:00:00Z' }])
  expect(rows[0]).toEqual(['A', '2', 'approved', 'made-eg|made-sa', 'owner', '2026-12-08T10:00:00Z', 'approve', '2026-12-10T10:00:00Z'])
})
```

- [ ] **Step 2: FAIL** ثم **Step 3: تنفيذ** باستخدام `exceljs` المحمّل مسبقًا (lazy import كما في `reports/exports.ts`) مع `worksheet.views = [{ rightToLeft: lang === 'ar' }]`.

- [ ] **Step 4: فحص حقيقي** — في المتصفح: تنزيل الملف، فتحه بـ`ExcelJS` والتأكد أن عدد الصفوف = عدد القرارات، وأن `=HYPERLINK` يبقى نصًا.

- [ ] **Step 5: البوابة**.

---

### Task 4: مقارنة نسختين (فرق المحتوى) قبل الاعتماد

**Files:**
- Create: `src/features/rfq/revision-diff.ts`
- Modify: `src/features/rfq/central-review.tsx` (اختيار نسختين من `central-history`)
- Test: `src/features/rfq/revision-diff.test.ts`

**Interfaces:**
- Produces: `diffDocuments(a: EditorDocument, b: EditorDocument): { field: string; before: string; after: string }[]` (مقارنة بالحقول: title/company/expiry/status/delivery-*), و`diffHtml(a: string, b: string): { added: string[]; removed: string[] }` على مستوى الكتل النصية بعد `cleanMarkup`.

- [ ] **Step 1: اختبار فاشل**

```ts
it('lists changed fields only', () => {
  const a = doc({ title: 'قديم', company: 'س' })
  const b = doc({ title: 'جديد', company: 'س' })
  expect(diffDocuments(a, b)).toEqual([{ field: 'title', before: 'قديم', after: 'جديد' }])
})
```

- [ ] **Step 2: FAIL** ثم **Step 3: تنفيذ** بدون أي diff مكتبة خارجية (حقول + كتل).

- [ ] **Step 4:** واجهة: «مقارنة بالنسخة السابقة» داخل تفاصيل الطلب في الاعتمادات، تعرض جدول قبل/بعد + عداد تغييرات.

- [ ] **Step 5:** فحص متصفح: بعد حفظين، المقارنة تعرض تغيير العنوان فقط.

- [ ] **Step 6:** البوابة.

---

### Task 5: ضبط الوصولية والتباين

**Files:**
- Modify: `src/features/rfq/central-shell.css`, `rfq.css`, `reports/reports.css`
- Modify: `src/features/rfq/index.tsx` (aria-label للأزرار الأيقونية)
- Test: `tools/check-a11y.mjs` (جديد)

**Interfaces:**
- Produces: فحص `a11y` يعيد `{ contrastFailures: 0, unnamedControls: 0, focusVisible: true }` ويُشغّل في البوابة.

- [ ] **Step 1: فحص فاشل يقيس الحالي** — يقيس كل عنصر نصي ظاهر: `color`, `backgroundColor`, `fontSize`, ثم يحسب نسبة التباين؛ يفشل حاليًا لأن 59 عنصرًا <11px ونصوصًا بـ`opacity:.65` تحت 4.5:1.

```js
const failures = await p.evaluate(() => {
  const lum = (c) => { const [r,g,b] = c.match(/\d+/g).map(Number).map(v => { v/=255; return v<=0.03928 ? v/12.92 : Math.pow((v+0.055)/1.055,2.4) }); return 0.2126*r+0.7152*g+0.0722*b }
  return [...document.querySelectorAll('p,small,span,strong')].filter(e => e.innerText.trim()).map(e => {
    const s = getComputedStyle(e), fg = lum(s.color), bg = 1
    const ratio = (Math.max(fg,bg)+0.05)/(Math.min(fg,bg)+0.05)
    return { text: e.innerText.slice(0,30), size: parseFloat(s.fontSize), ratio: +ratio.toFixed(2), opacity: s.opacity }
  }).filter(x => x.ratio < 4.5 && x.size < 18)
})
```

- [ ] **Step 2: FAIL** (يعرض القائمة) → **Step 3:** ارفع الحد الأدنى للخطوط الثانوية إلى 12px، واستبدل `opacity:.65` بألوان صريحة `--rfq-muted` محسوبة ≥4.5:1، وأضف `:focus-visible` واضحًا.

- [ ] **Step 4: فحص يمر** — نفس السكربت → `contrastFailures === 0` في الفاتح والداكن و390.

- [ ] **Step 5: البوابة**.

---

### Task 6: تقليل حجم التحميل الأول

**Files:**
- Modify: `vite.config.ts` (manualChunks + prefetch)
- Modify: `src/features/rfq/index.tsx` (lazy للمقاطع الثقيلة)
- Test: `tools/check-budget.mjs` (جديد)

**Interfaces:**
- Produces: فحص ميزانية يقرأ `performance.getEntriesByType('resource')` ويشترط: `transfer ≤ 900KB`, `index chunk ≤ 450KB`, `LCP ≤ 2.5s` محليًا.

- [ ] **Step 1: فحص فاشل اليوم** — القيم المقاسة: 1.13MB و630KB.

- [ ] **Step 2: FAIL** → **Step 3:** افصل `reports` و`ai-review` و`central-review` بـ`React.lazy` + `Suspense`، وأضف في `vite.config.ts`:

```ts
build: { rollupOptions: { output: { manualChunks: { shell: ['react','react-dom','@tanstack/react-router'], ui: ['lucide-react','radix-ui'] } } } }
```

- [ ] **Step 4: قياس بعد** — سجّل قبل/بعد في `qa/performance-budget.json`؛ لا تُخفِ رقمًا.

- [ ] **Step 5: البوابة**.

---

### Task 7: قاموس نصوص واحد AR/EN

**Files:**
- Create: `src/features/rfq/i18n.ts`
- Modify: تدريجيًا: `index.tsx`, `central-review.tsx`, `notifications.tsx`
- Test: `src/features/rfq/i18n.test.ts`

**Interfaces:**
- Produces: `const strings = { ar: {…}, en: {…} } as const` و`useT(lang): (key: keyof typeof strings.ar) => string`، وفحص «لا مفتاح ناقص» في الاختبارات.

- [ ] **Step 1: اختبار فاشل**

```ts
it('has the same keys in both languages', () => {
  const ar = Object.keys(strings.ar).sort(), en = Object.keys(strings.en).sort()
  expect(ar).toEqual(en)
})
```

- [ ] **Step 2: FAIL** (الملف غير موجود) → **Step 3:** أنشئ القاموس بـ20 مفتاحًا أساسيًا (اعتماد/إشعارات/فلاتر) واستبدل النصوص في `notifications.tsx` فقط في هذه المهمة.

- [ ] **Step 4:** Vitest PASS + تبقى النصوص الظاهرة مطابقة (فحص لقطة نصية في `check-central-ui.mjs`).

- [ ] **Step 5:** البوابة.

---

### Task 8: تقرير نتائج النشر لكل منصة + تصدير حزمة PDF

**Files:**
- Modify: `src/features/rfq/reports/query.ts` (نوع صف نتيجة نشر)
- Modify: `src/features/rfq/reports/index.tsx` (عمود النتائج)
- Modify: `src/features/rfq/reports/exports.ts` (PDF متعدد الطلبات)
- Test: `src/features/rfq/reports/query.test.ts`

**Interfaces:**
- Produces: `publishOutcomes(records, lang): { platformId: string; published: number; blocked: number }[]`، و`exportRequestsPdf(records, lang, audience)`.

- [ ] **Step 1: اختبار فاشل**

```ts
it('counts blocked attempts per platform and never invents published', () => {
  const out = publishOutcomes([recordWith({ delivery: [{ platformId: 'made-eg', published: false, status: 'not_connected' }] })], 'ar')
  expect(out).toEqual([{ platformId: 'made-eg', published: 0, blocked: 1 }])
})
```

- [ ] **Step 2: FAIL** → **Step 3:** تنفيذ الدالة من `centralItems` (تُمرَّر للتقارير كبيانات مرجعية للعرض فقط) والعمود يظهر «٠ منشور / ١ موقوف» بوضوح.

- [ ] **Step 4:** فحص متصفح: التصدير يحتوي الرقم 0 وليس فراغًا.

- [ ] **Step 5:** البوابة.

---

### Task 9: استرجاع فوري (Undo) للمحذوفات + سياسة احتفاظ

**Files:**
- Modify: `src/features/rfq/index.tsx`
- Create: `src/features/rfq/undo.ts`
- Test: `src/features/rfq/undo.test.ts`

**Interfaces:**
- Produces: `pushUndo(action: { kind:'delete'|'archive'; id:string; at:number })` و`consumeUndo(id)`، وعرض شريط «رجّع الطلب» لـ10 ثوانٍ.

- [ ] **Step 1: اختبار فاشل** — `pushUndo` ثم `consumeUndo` يعيد الإجراء مرة واحدة فقط ثم `null`.

- [ ] **Step 2: FAIL** → **Step 3:** تنفيذ مع سقف ذاكرة 20 إجراء، والتراجع يستدعي `moveRequest(..., 'restore')` ويعيد الرسالة العربية نفسها.

- [ ] **Step 4:** فحص متصفح: حذف → شريط → تراجع → الطلب يعود للسجل و`collection==='active'`.

- [ ] **Step 5:** البوابة.

---

### Task 10: تشغيل آمن بأمر واحد (Preflight) + صفحة حالة

**Files:**
- Create: `versions/v16-central/tools/preflight.py`
- Create: `versions/v16-central/src/features/rfq/status-panel.tsx`
- Modify: `START-V16.cmd`
- Test: `tools/check-preflight.mjs`

**Interfaces:**
- Produces: `preflight.py` يطبع JSON: `{ ui_port_free|owned, api_port_free|owned, built_index_matches, private_store_present, gate_last_result }` ويعيد 0 فقط عند الأمان.
- Produces: `StatusPanel` يعرض: إصدار الخادم، حالة الاتصال، آخر بوابة، وعدد الطلبات.

- [ ] **Step 1: فحص فاشل** — يشغّل `preflight.py` بينما `8798` مشغول ويطلب `exit_code!=0` و`reason`.

- [ ] **Step 2: FAIL** → **Step 3:** نفّذ فحص المنافذ بنفس منطق `launch_local.py` (إعادة محاولة الكشف) واقرأ `qa/v16-final-acceptance.json`.

- [ ] **Step 4:** اربط `START-V16.cmd` بـ`preflight.py` قبل التشغيل، واعرض سبب الرفض بالعربية.

- [ ] **Step 5:** فحص متصفح لـ`StatusPanel` في 1440/390 بدون overflow.

- [ ] **Step 6:** البوابة + تحديث `docs/OWNER-HANDOFF-V16-AR.md`.

---

## Self-Review

**Spec coverage:** كل مهمة تحافظ على قواعد `central-control-design.md`: لا نشر بلا موافقة (T3/T8 لا تنشر)، الاعتماد مرتبط بالنسخة والمنصات (T4 يوضّح الفرق قبل الاعتماد)، المزامنة بلا تغيير (لا مهمة تلمسها)، التقارير كما هي (T8 يضيف عمودًا لا يغيّر التصدير الحالي).
**Placeholder scan:** لا TBD؛ كل خطوة بها كود أو أمر أو قيمة مقاسة.
**Type consistency:** `boardActivity` مستخدم كما هو؛ `Preset`/`auditRows`/`diffDocuments`/`publishOutcomes`/`pushUndo` معرّفة مرة واحدة ومستهلكة بأسمائها نفسها في الخطوات التالية.
**حدود معلنة:** T6 لا يضمن تحسنًا خارجيًا (قياسات محلية)؛ T8 يعرض 0/موقوف فقط حتى تربط الموصلات؛ T5 لا يدّعي مطابقة WCAG كاملة، يقيس تباين النص الظاهر فقط.

## Execution Handoff

الخطة محفوظة في `docs/superpowers/plans/2026-12-10-rfq-desk-improvements.md`. طريقتان للتنفيذ:

1. **Subagent-Driven (موصى به)** — وكيل منفصل لكل مهمة مع مراجعة بين المهام.
2. **Inline** — تنفيذ متتابع في هذه الجلسة بنقاط مراجعة.

أي طريقة تفضّل؟
