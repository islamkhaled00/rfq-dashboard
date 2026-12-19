import { z } from 'zod'
import { fixtures, type Bilingual, type RfqRecord, type Role } from './model'
import { reportingMetadataSchema } from './reports/metadata'
import { editorDocumentSchema } from './request-document-schema'
import { requestTypes, type RequestType } from './request-type'

export const RECORDS_STORAGE_KEY = requestTypes.rfq.storageKey
/** Each register persists under its own key; RFQ keeps the original one. */
export const recordsStorageKey = (type: RequestType = 'rfq') =>
  requestTypes[type].storageKey
export type CollectionAction = 'archive' | 'delete' | 'restore'
const bilingual = z.object({
  ar: z.string().max(20000),
  en: z.string().max(20000),
})
const supplierDetails = z
  .object({
    company: z.string().max(20000).default(''),
    contactPerson: z.string().max(20000).default(''),
    email: z.string().max(320).default(''),
    phone: z.string().max(64).default(''),
    whatsapp: z.string().max(64).default(''),
    country: z.string().max(200).default(''),
    website: z.string().max(2048).default(''),
    products: z.string().max(20000).default(''),
    relatedRfq: z.string().max(256).default(''),
  })
  .optional()
const schema = z
  .array(
    z.object({
      id: z.string().regex(/^[A-Za-z0-9-]{1,64}$/),
      control: z
        .object({
          revision: z.number().int().positive(),
          status: z.enum(['pending_review', 'approved', 'rejected']),
          targets: z.array(z.string()).max(14),
          hash: z.string().regex(/^[a-f0-9]{64}$/),
        })
        .optional(),
      reporting: reportingMetadataSchema.optional(),
      reference: z.string().max(256).optional(),
      // Additive: a record without a type is an RFQ.
      request_type: z.enum(['rfq', 'supplier_request']).optional(),
      supplier: supplierDetails,
      // Supplier details as the MCP tools and the server store them: flat fields on the shared
      // skeleton. Dropping them here (the default for unknown keys) erased email/contact/…
      // from every server record the dashboard loaded, and a later save wrote that loss back.
      contact: bilingual.optional(),
      products: bilingual.optional(),
      email: z.string().max(320).optional(),
      phone: z.string().max(64).optional(),
      whatsapp: z.string().max(64).optional(),
      website: z.string().max(2048).optional(),
      related_rfq: z.string().max(256).optional(),
      source_platform: z.string().max(64).optional(),
      received_at: z.string().max(64).optional(),
      attachments: z
        .array(
          z
            .object({
              name: z.string().max(256),
              size: z.number().int().nonnegative(),
              type: z.string().max(128),
              sha256: z.string().max(128),
            })
            .passthrough()
        )
        .max(20)
        .optional(),
      documents: z
        .object({
          ar: editorDocumentSchema.optional(),
          en: editorDocumentSchema.optional(),
        })
        .optional(),
      title: bilingual,
      company: bilingual,
      sector: bilingual,
      description: bilingual,
      location: bilingual,
      platform: z.enum(['supply', 'build', 'industry']),
      status: z.enum(['draft', 'pending', 'approved', 'published', 'closed']),
      expiry: z.string().max(32),
      html: z.string().max(5_000_000).optional(),
      offers: z
        .array(
          z.object({
            id: z.string().max(128),
            company: bilingual,
            note: bilingual,
            html: z
              .object({ ar: z.string().max(60000), en: z.string().max(60000) })
              .optional(),
            collection: z.enum(['active', 'archived', 'deleted']).optional(),
          })
        )
        .max(500),
      activity: z.array(bilingual).max(2000),
      collection: z.enum(['active', 'archived', 'deleted']).optional(),
    })
  )
  .max(500)
  .refine(
    (records) => new Set(records.map((r) => r.id)).size === records.length,
    'Duplicate record IDs'
  )
export function parseStoredRecords(
  raw: string | null,
  type: RequestType = 'rfq'
): RfqRecord[] {
  // Only the RFQ register has synthetic fixtures; a supplier register starts empty, so an
  // empty result stays empty instead of rendering sample rows.
  if (raw === null) return type === 'rfq' ? fixtures : []
  if (raw.length > 6_000_000)
    throw new Error('Stored requests exceed the local prototype limit')
  return schema.parse(JSON.parse(raw))
}
export function loadLocalRecords(type: RequestType = 'rfq'): {
  records: RfqRecord[]
  canPersist: boolean
  error: Bilingual | null
} {
  try {
    return {
      records: parseStoredRecords(
        localStorage.getItem(recordsStorageKey(type)),
        type
      ),
      canPersist: true,
      error: null,
    }
  } catch {
    return {
      records: type === 'rfq' ? fixtures : [],
      canPersist: false,
      error: {
        ar: 'تعذر قراءة السجلات المحلية. لم نستبدل البيانات المخزنة. يمكنك متابعة بيانات التجربة أو إعادة ضبطها صراحة من الإعدادات.',
        en: 'Stored requests could not be read. Existing storage was not overwritten. Continue with fixtures or explicitly reset from settings.',
      },
    }
  }
}

export function moveRequest(
  records: RfqRecord[],
  id: string,
  action: CollectionAction,
  role: Role
): { ok: boolean; records: RfqRecord[]; message: Bilingual } {
  const record = records.find((r) => r.id === id)
  const fail = (ar: string, en: string) => ({
    ok: false,
    records,
    message: { ar, en },
  })
  if (!record) return fail('الطلب غير موجود.', 'Request not found.')
  const collection = record.collection ?? 'active'
  if (
    (action === 'delete' ||
      (action === 'restore' && collection === 'deleted')) &&
    role !== 'manager'
  )
    return fail(
      'النقل للمحذوفات واسترجاعها يتطلب دور المدير في هذه المحاكاة.',
      'Moving to or restoring from the recycle bin requires the manager role in this simulation.'
    )
  if (
    (action === 'archive' && collection !== 'active') ||
    (action === 'delete' && collection === 'deleted') ||
    (action === 'restore' && collection === 'active')
  )
    return fail(
      'الإجراء غير متاح لحالة الطلب الحالية.',
      'This action is unavailable for the current collection.'
    )
  const target =
    action === 'archive'
      ? 'archived'
      : action === 'delete'
        ? 'deleted'
        : 'active'
  const message = {
    ar:
      action === 'archive'
        ? 'أُرشف الطلب محليًا وأُلغي اعتماده المحاكى. لم تُرسل أوامر إلى منصة.'
        : action === 'delete'
          ? 'نُقل الطلب إلى المحذوفات المحلية؛ يمكن استرجاعه ولم تُحذف مستنداته.'
          : 'استُرجع الطلب محليًا كمسودة تحتاج مراجعة واعتمادًا جديدًا.',
    en:
      action === 'archive'
        ? 'Request archived locally and simulated approval revoked. No platform command was sent.'
        : action === 'delete'
          ? 'Request moved to the local recycle bin. Documents are retained for restoration.'
          : 'Request restored locally as a draft requiring fresh review and approval.',
  }
  return {
    ok: true,
    records: records.map((r) =>
      r.id === id
        ? {
            ...r,
            collection: target,
            status: 'draft',
            activity: [...r.activity, message],
          }
        : r
    ),
    message,
  }
}
