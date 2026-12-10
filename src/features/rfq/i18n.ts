import type { Language } from './model'

/**
 * Shared board vocabulary. Only the review/notification surface is migrated;
 * other screens still carry inline pairs and can follow key by key.
 */
export const strings = {
  ar: {
    approve: 'اعتمادك للنسخة والمنصات',
    reject: 'رفضك للنسخة',
    arrivalAgent: 'وصل طلب جديد من الذكاء الاصطناعي',
    arrivalOwner: 'حفظ المالك نسخة جديدة',
    edit: 'تعديل جديد — أُلغي الاعتماد السابق',
    blocked: 'نشر موقوف — لا موصل مربوط',
    published: 'تم النشر بنجاح',
    deleted: 'نقل إلى المحذوفات',
    restored: 'استرجاع من المحذوفات',
    openRequest: 'فتح الطلب',
    auditExport: 'تصدير سجل الاعتماد',
    compare: 'مقارنة نسختين',
    undo: 'رجّع الطلب',
    savedPreset: 'حفظ الفلتر الحالي',
    presets: 'الفلاتر المحفوظة',
  },
  en: {
    approve: 'You approved version and targets',
    reject: 'You rejected the revision',
    arrivalAgent: 'New AI-submitted draft',
    arrivalOwner: 'Owner saved a revision',
    edit: 'New edit — previous approval revoked',
    blocked: 'Publication blocked — no connector',
    published: 'Published successfully',
    deleted: 'Moved to bin',
    restored: 'Restored from bin',
    openRequest: 'Open request',
    auditExport: 'Export audit log',
    compare: 'Compare versions',
    undo: 'Undo',
    savedPreset: 'Save current filter',
    presets: 'Saved filters',
  },
} as const

export type StringKey = keyof typeof strings.ar
export function useStrings(lang: Language) {
  return (key: StringKey) => strings[lang][key]
}
