import type { ReportingMetadata } from './reports/metadata'
import type { EditorDocument } from './request-document-schema'
import type { RequestType, SupplierRequestDetails } from './request-type'

export type Language = 'ar' | 'en'
export type Bilingual = { ar: string; en: string }
export type Status = 'draft' | 'pending' | 'approved' | 'published' | 'closed'
export type Role = 'manager' | 'staff'
export type RequestAction = 'submit' | 'approve' | 'publish'
export type SupplierOffer = {
  html?: Bilingual
  id: string
  company: Bilingual
  note: Bilingual
  collection?: 'active' | 'archived' | 'deleted'
}
export type RfqRecord = {
  control?: {
    revision: number
    status: 'pending_review' | 'approved' | 'rejected'
    targets: string[]
    hash: string
  }
  documents?: Partial<Record<Language, EditorDocument>>
  reference?: string
  reporting?: ReportingMetadata
  /** Omitted on plain RFQs; `'supplier_request'` marks a supplier request. */
  request_type?: RequestType
  /** Supplier block, present on supplier requests. */
  supplier?: SupplierRequestDetails
  id: string
  title: Bilingual
  company: Bilingual
  sector: Bilingual
  description: Bilingual
  location: Bilingual
  platform: string
  status: Status
  collection?: 'active' | 'archived' | 'deleted'
  expiry: string
  html?: string
  offers: SupplierOffer[]
  activity: Bilingual[]
}
export function activeOffers(record: RfqRecord) {
  return record.offers.filter(
    (offer) => !offer.collection || offer.collection === 'active'
  )
}
export const platforms = [
  {
    id: 'supply',
    name: { ar: 'بوابة التوريد التجريبية', en: 'Supply demo portal' },
    readonly: false,
  },
  {
    id: 'build',
    name: { ar: 'بوابة البناء التجريبية', en: 'Construction demo portal' },
    readonly: false,
  },
  {
    id: 'industry',
    name: { ar: 'دليل الصناعة التجريبي', en: 'Industry demo directory' },
    readonly: true,
  },
]
export const statusLabels: Record<Status, Bilingual> = {
  draft: { ar: 'مسودة', en: 'Draft' },
  pending: { ar: 'بانتظار الاعتماد', en: 'Awaiting approval' },
  approved: { ar: 'معتمد محلياً', en: 'Locally approved' },
  published: { ar: 'نشر محاكى', en: 'Simulated publication' },
  closed: { ar: 'مغلق تجريبياً', en: 'Demo closed' },
}
const pair = (ar: string, en: string): Bilingual => ({ ar, en })
const seeds: {
  id: string
  title: Bilingual
  platform: string
  status: Status
  sector: Bilingual
  offers: number
}[] = [
  {
    id: 'H104',
    title: pair('توريد مضخات مياه صناعية', 'Industrial water pumps'),
    platform: 'supply',
    status: 'pending',
    sector: pair('المعدات الصناعية', 'Industrial equipment'),
    offers: 2,
  },
  {
    id: 'H103',
    title: pair(
      'معدات سلامة لموقع إنشاءات',
      'Construction site safety equipment'
    ),
    platform: 'build',
    status: 'published',
    sector: pair('البناء والتشييد', 'Construction'),
    offers: 3,
  },
  {
    id: 'H102',
    title: pair(
      'تجهيزات مكتبية لمقر إداري',
      'Office furniture for an administrative building'
    ),
    platform: 'supply',
    status: 'draft',
    sector: pair('التجهيزات المكتبية', 'Office supplies'),
    offers: 0,
  },
  {
    id: 'H101',
    title: pair('خدمات صيانة خطوط الإنتاج', 'Production line maintenance'),
    platform: 'industry',
    status: 'approved',
    sector: pair('الخدمات الصناعية', 'Industrial services'),
    offers: 0,
  },
  {
    id: 'H100',
    title: pair('توريد لوحات توزيع كهربائية', 'Electrical distribution panels'),
    platform: 'build',
    status: 'pending',
    sector: pair('الكهرباء والطاقة', 'Electrical and energy'),
    offers: 0,
  },
  {
    id: 'H099',
    title: pair('مواد تعبئة وتغليف', 'Packaging materials'),
    platform: 'supply',
    status: 'published',
    sector: pair('التعبئة والتغليف', 'Packaging'),
    offers: 1,
  },
  {
    id: 'H098',
    title: pair('معدات مناولة للمستودع', 'Warehouse handling equipment'),
    platform: 'industry',
    status: 'closed',
    sector: pair('الخدمات اللوجستية', 'Logistics'),
    offers: 1,
  },
  {
    id: 'H097',
    title: pair('أعمال تهيئة مستودع', 'Warehouse fit-out works'),
    platform: 'build',
    status: 'draft',
    sector: pair('البناء والتشييد', 'Construction'),
    offers: 0,
  },
]
export const fixtures: RfqRecord[] = seeds.map((seed, index) => ({
  ...seed,
  company: pair(
    `منشأة تجريبية ${index + 1}`,
    `Sample organization ${index + 1}`
  ),
  description: pair(
    'طلب تجريبي للمراجعة البصرية. يشمل التوريد والفحص والتسليم وفق المواصفات المتفق عليها. جميع الأسماء والمعلومات هنا مصطنعة ولا تمثل طلباً تجارياً حقيقياً.',
    'A synthetic request for visual review. Scope includes supply, inspection and delivery against agreed specifications. All organizations and information are fictitious; this is not a real commercial request.'
  ),
  location: pair('القاهرة — موقع تجريبي', 'Cairo — sample location'),
  expiry: '2026-12-20',
  offers: Array.from({ length: seed.offers }, (_, i) => ({
    id: `${seed.id}-Q${i + 1}`,
    company: pair(`مورد تجريبي ${i + 1}`, `Sample supplier ${i + 1}`),
    note: pair(
      'عرض مصطنع للمراجعة فقط، بلا سعر أو التزام تجاري.',
      'Synthetic offer for review only; no price or commercial commitment.'
    ),
  })),
  activity: [
    pair(
      '06 ديسمبر 2026، 09:00 — أضيف السجل إلى مجموعة البيانات التجريبية (وقت عينة ثابت).',
      '6 December 2026, 09:00 — added to synthetic fixtures (fixed sample time).'
    ),
  ],
}))
export function summarize(records: RfqRecord[]) {
  const archived = records.filter((r) => r.collection === 'archived').length
  const deleted = records.filter((r) => r.collection === 'deleted').length
  records = records.filter((r) => !r.collection || r.collection === 'active')
  return {
    archived,
    deleted,
    total: records.length,
    pending: records.filter((r) => r.status === 'pending').length,
    published: records.filter((r) => r.status === 'published').length,
    drafts: records.filter((r) => r.status === 'draft').length,
    offers: records.reduce((sum, r) => sum + activeOffers(r).length, 0),
  }
}
export function filterRequests(
  records: RfqRecord[],
  filters: {
    search?: string
    status?: string
    platform?: string
    collection?: 'active' | 'archived' | 'deleted'
  }
) {
  const query = (filters.search ?? '').trim().toLocaleLowerCase()
  return records.filter(
    (r) =>
      (r.collection ?? 'active') === (filters.collection ?? 'active') &&
      (!filters.platform ||
        filters.platform === 'all' ||
        r.platform === filters.platform) &&
      (!filters.status ||
        filters.status === 'all' ||
        r.status === filters.status) &&
      [
        r.id,
        r.title.ar,
        r.title.en,
        r.company.ar,
        r.company.en,
        r.sector.ar,
        r.sector.en,
      ]
        .join(' ')
        .toLocaleLowerCase()
        .includes(query)
  )
}
export function transitionRequest(
  record: RfqRecord,
  action: RequestAction,
  role: Role
): { ok: boolean; record: RfqRecord; message: Bilingual } {
  const fail = (message: Bilingual) => ({ ok: false, record, message })
  if (record.collection && record.collection !== 'active')
    return fail(
      pair(
        'استرجع الطلب أولًا؛ الأرشيف والمحذوفات للقراءة فقط.',
        'Restore the request first; archive and bin are read-only.'
      )
    )
  if (action !== 'submit' && role !== 'manager')
    return fail(
      pair(
        'هذه المحاكاة تتطلب دور المدير. غيّر الدور التجريبي في الإعدادات.',
        'This simulation requires the manager role. Change the demo role in settings.'
      )
    )
  if (
    action === 'publish' &&
    platforms.find((p) => p.id === record.platform)?.readonly
  )
    return fail(
      pair(
        'هذه المنصة للقراءة فقط؛ محاكاة النشر غير متاحة.',
        'This platform is read-only; publication simulation is unavailable.'
      )
    )
  const required: Record<RequestAction, Status> = {
    submit: 'draft',
    approve: 'pending',
    publish: 'approved',
  }
  if (record.status !== required[action])
    return fail(
      pair(
        'ترتيب المحاكاة: مسودة، ثم مراجعة، ثم اعتماد مدير، ثم نشر محلي.',
        'Simulation order: draft, review, manager approval, then local publication.'
      )
    )
  const next: Record<RequestAction, Status> = {
    submit: 'pending',
    approve: 'approved',
    publish: 'published',
  }
  const message = pair(
    action === 'publish'
      ? 'سُجلت محاكاة نشر محلية فقط. لم يتم إرسال أي بيانات إلى منصة.'
      : action === 'approve'
        ? 'سُجل اعتماد المدير محلياً في هذا المتصفح فقط.'
        : 'نُقلت المسودة إلى المراجعة محلياً فقط.',
    action === 'publish'
      ? 'Local publication simulation recorded. No data was sent to any platform.'
      : action === 'approve'
        ? 'Manager approval recorded locally in this browser only.'
        : 'Draft moved to local review only.'
  )
  return {
    ok: true,
    record: {
      ...record,
      status: next[action],
      activity: [...record.activity, message],
    },
    message,
  }
}
export function exportRecord(
  record: RfqRecord,
  lang: Language = 'ar'
): {
  id: string
  fields: EditorDocument['fields'] & { hostStatus?: Status }
  html: string
  sectors: string[]
  attachments: unknown[]
} {
  const saved = record.documents?.[lang]
  const escape = (text: string) =>
    text.replace(
      /[&<>"']/g,
      (c) =>
        ({
          '&': '&amp;',
          '<': '&lt;',
          '>': '&gt;',
          '"': '&quot;',
          "'": '&#39;',
        })[c]!
    )
  const rawExpiry = record.reporting?.expiresAt ?? record.expiry
  const expiry = /^\d{4}-\d{2}-\d{2}/.test(rawExpiry)
    ? rawExpiry.slice(0, 10)
    : rawExpiry
  const sectors =
    saved?.sectors.join('، ') === record.sector[lang]
      ? saved.sectors
      : [record.sector[lang]]
  return {
    id: record.id,
    fields: {
      title: record.title[lang],
      company: record.company[lang],
      phone: saved?.fields.phone ?? '+000 000 000 000',
      email:
        saved?.fields.email ?? `${record.id.toLowerCase()}@fixture.invalid`,
      expiry,
      reference:
        record.reporting?.reference ??
        record.reference ??
        saved?.fields.reference ??
        record.id,
      status: record.status === 'closed' ? 'closed' : 'active',
      publication: record.status === 'published' ? 'publish' : 'pending',
      hostStatus: record.status,
      'delivery-location': record.location[lang],
      'delivery-terms':
        saved?.fields['delivery-terms'] ??
        (lang === 'ar'
          ? 'تسليم وفحص في الموقع التجريبي؛ شروط مصطنعة للمراجعة فقط.'
          : 'Delivery and inspection at the sample site; synthetic review terms only.'),
    },
    html:
      saved?.html ??
      (record.documents
        ? `<p dir="auto">${escape(record.description[lang])}</p>`
        : (record.html ??
          `<p dir="auto">${escape(record.description[lang])}</p>`)),
    sectors,
    attachments: [],
  }
}
