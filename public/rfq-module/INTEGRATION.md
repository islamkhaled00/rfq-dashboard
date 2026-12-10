# محرر ومعاينة طلبات التسعير (RFQ) — دليل الربط

## الملفات

| الملف | الدور |
|---|---|
| `editor.html` | محرر الطلب (نموذج + محتوى مرئي/HTML + قطاعات + مرفقات) |
| `preview.html` | قالب المعاينة/النشر — **ملف واحد** للمسودة (+`?draft=1`) والطلب المنشور (`?request=<id>`) |
| `assets/editor.js` | منطق المحرر |
| `assets/request-page.js` | تعبئة صفحة المعاينة من بيانات الطلب |
| `assets/storage.js` | طبقة البيانات: IndexedDB افتراضيًا، أو REST عند تعريف `window.RFQ_API_BASE` |
| `assets/api-storage.js` | مُهيّئ REST — عدّل المسارات لو مختلفة |
| `assets/i18n` (`language.js`, `supplier-language.js`) | الترجمة الكاملة AR/EN |
| `assets/safe-markup.js` | تنقية HTML (نص/جداول/روابط/صور `data:` فقط) |
| `assets/theme.*` | الوضع الداكن/الفاتح |
| `assets/supplier.js` | نموذج عرض السعر (مخفي حتى الضغط على «تقديم عرض سعر») |

لا توجد كلمات مرور أو مفاتيح في الحزمة.

## تفعيل الربط

```html
<script>window.RFQ_API_BASE = '/api/rfq';</script>
```

قبل تحميل سكربتات الصفحة. عند وجود المتغير يتحول `storage.js` تلقائيًا إلى REST بنفس الواجهة.

المسارات المطلوبة (JSON):

| Method | المسار | الوظيفة |
|---|---|---|
| GET/PUT | `/drafts/current` | المسودة |
| GET/PUT | `/requests/preview` | معاينة المحرر |
| GET | `/requests` | الطلبات |
| POST | `/requests` | نشر (JSON) |
| GET | `/requests/{id}` | طلب للمورّد |
| POST | `/media` | رفع ملف: `{name,type,size,data(base64)}` → `{url,name,size}` |
| GET/PUT | `/sectors` | القطاعات |

المرفقات: ترفع أولًا إلى `/media` ثم تُضمّن في `attachments` قبل النشر.

## نموذج السجل

```json
{
  "id": "uuid أو رقم",
  "title": "عنوان الطلب",
  "html": "<h2>المواصفات</h2><p>…</p>",
  "fields": {"reference":"RFQ-…","expiry":"2026-12-14","status":"active",
             "company":"…","phone":"…","email":"…",
             "delivery-location":"…","delivery-terms":"…"},
  "sectors": ["الكيماويات الصناعية"],
  "attachments": [{"name":"specs.pdf","size":1234,"url":"https://…"}]
}
```

## ملاحظات

- صفحة المورّد: `preview.html?request=<id>&lang=ar|en`.
- «تقديم عرض سعر» يفتح نموذج العرض فقط بالضغط (مخفي افتراضيًا) — ربط إرساله بجدول العروض نقطة واحدة في `supplier.js`.
- الصور داخل المحتوى: تُدرج بـ`data:` وتُعرض بعرض أقصى 320px.

## أمان (اقرأ قبل الرفع)

- الواجهة ترسل `X-RFQ-Token` تلقائيًا إذا عُرّف `window.RFQ_API_TOKEN`، و`X-WP-Nonce` إذا عُرّف `window.RFQ_API_NONCE`.
- السيرفر المرفق يرفض كل كتابة بدون توكن عند ضبط `RFQ_TOKEN`، ويعقّم `html` (حذف script/iframe/on*/javascript:) قبل التخزين.
- لا تضع أي مفتاح داخل الملفات نفسها — مرّره من البيئة أو من البروكسي.
