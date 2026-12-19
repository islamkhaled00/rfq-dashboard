import type { Bilingual, Language, RfqRecord } from './model'
import type { RequestType, SupplierRequestDetails } from './request-type'

/**
 * The supplier block of a supplier request: field order, labels, client-side validation and
 * the error names the server uses.
 *
 * The bridge validates the same record and refuses with a named error code (for example
 * `company_required`). Validation here returns those exact codes, so the form highlights the
 * same field the server would have refused, and whatever text the server sends back is shown
 * verbatim instead of being re-worded in the UI.
 */

export const EMPTY_SUPPLIER_DETAILS: SupplierRequestDetails = {
  company: '',
  contactPerson: '',
  email: '',
  phone: '',
  whatsapp: '',
  country: '',
  website: '',
  products: '',
  relatedRfq: '',
}

export type SupplierField = keyof SupplierRequestDetails

export const supplierFieldLabels: Record<SupplierField, Bilingual> = {
  company: { ar: 'الشركة', en: 'Company' },
  contactPerson: { ar: 'مسؤول التواصل', en: 'Contact person' },
  email: { ar: 'البريد الإلكتروني', en: 'Email' },
  phone: { ar: 'الهاتف', en: 'Phone' },
  whatsapp: { ar: 'واتساب', en: 'WhatsApp' },
  country: { ar: 'الدولة', en: 'Country' },
  website: { ar: 'الموقع الإلكتروني', en: 'Website' },
  products: { ar: 'المنتجات / الخدمات', en: 'Products / services' },
  relatedRfq: { ar: 'مرجع طلب العرض المرتبط', en: 'Related RFQ reference' },
}

export const supplierFieldOrder: readonly SupplierField[] = [
  'company',
  'contactPerson',
  'email',
  'phone',
  'whatsapp',
  'country',
  'website',
  'products',
  'relatedRfq',
]

/** Which supplier fields the server refuses when empty, and the error name it uses. */
export const SUPPLIER_REQUIRED_ERRORS: Partial<Record<SupplierField, string>> =
  {
    company: 'company_required',
    contactPerson: 'contact_person_required',
    email: 'email_required',
    phone: 'phone_required',
    country: 'country_required',
    products: 'products_required',
  }

/**
 * Names of every supplier-request error the client can raise. The first six mirror the server's
 * required-field refusals; `email_invalid`, `phone_invalid` and `website_invalid` mirror its
 * format refusals, and `related_rfq_unknown` its lookup refusal.
 */
export const SUPPLIER_ERROR_TEXT: Record<string, Bilingual> = {
  company_required: {
    ar: 'اسم الشركة مطلوب.',
    en: 'Company name is required.',
  },
  contact_person_required: {
    ar: 'مسؤول التواصل مطلوب.',
    en: 'A contact person is required.',
  },
  email_required: {
    ar: 'البريد الإلكتروني مطلوب.',
    en: 'An email address is required.',
  },
  email_invalid: {
    ar: 'صيغة البريد الإلكتروني غير صحيحة.',
    en: 'That email address is not valid.',
  },
  phone_required: {
    ar: 'رقم الهاتف مطلوب.',
    en: 'A phone number is required.',
  },
  phone_invalid: {
    ar: 'صيغة رقم الهاتف غير صحيحة.',
    en: 'That phone number is not valid.',
  },
  country_required: {
    ar: 'الدولة مطلوبة.',
    en: 'A country is required.',
  },
  website_invalid: {
    ar: 'صيغة الموقع الإلكتروني غير صحيحة.',
    en: 'That website address is not valid.',
  },
  products_required: {
    ar: 'المنتجات أو الخدمات مطلوبة.',
    en: 'Products or services are required.',
  },
  related_rfq_unknown: {
    ar: 'مرجع طلب العرض المرتبط غير معروف.',
    en: 'The related RFQ reference is unknown.',
  },
}

const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/
const PHONE = /^\+?[0-9][0-9\s()-]{5,19}$/
const WEBSITE = /^(https?:\/\/)?([\w-]+\.)+[a-z]{2,}(\/\S*)?$/i

export type SupplierErrors = Partial<Record<SupplierField, string>>
export type SupplierValidation = { ok: boolean; errors: SupplierErrors }

const text = (value: unknown) => (typeof value === 'string' ? value.trim() : '')

/** Client-side validation using the server's named errors. */
export function validateSupplierRequest(
  details: Partial<SupplierRequestDetails>
): SupplierValidation {
  const errors: SupplierErrors = {}
  for (const [field, code] of Object.entries(SUPPLIER_REQUIRED_ERRORS)) {
    if (!text(details[field as SupplierField]))
      errors[field as SupplierField] = code
  }
  const email = text(details.email)
  if (email && !EMAIL.test(email)) errors.email = 'email_invalid'
  const phone = text(details.phone)
  if (phone && !PHONE.test(phone)) errors.phone = 'phone_invalid'
  const website = text(details.website)
  if (website && !WEBSITE.test(website)) errors.website = 'website_invalid'
  return { ok: Object.keys(errors).length === 0, errors }
}

/**
 * Display text for an error code. Unknown codes (including a whole server message) are
 * returned verbatim so the server's own words are never replaced.
 */
export function supplierErrorText(code: string, lang: Language): string {
  return SUPPLIER_ERROR_TEXT[code]?.[lang] ?? code
}

const pairText = (value: Bilingual | null | undefined): string =>
  text(value?.en) || text(value?.ar)

/** A stored supplier string kept verbatim when it carries text; blank means absent. */
const filled = (value: unknown): string =>
  typeof value === 'string' && value.trim() ? value : ''

/**
 * A record that may carry supplier details in either of the two shapes the bridge accepts:
 *
 * - the nested `supplier` block written by the UI form;
 * - the flat top-level fields written by the MCP `supplier_request_create` tool, where
 *   `contact`, `location` and `products` are bilingual pairs and the rest are plain strings.
 *
 * Top-level `company` is the bilingual supplier name on both shapes, never the RFQ company.
 */
export type SupplierDetailsRecord = {
  id?: string
  supplier?: Partial<SupplierRequestDetails> | null
  company?: Bilingual
  reference?: string
  request_type?: RequestType
  contact?: Bilingual | null
  location?: Bilingual | null
  products?: Bilingual | null
  email?: string | null
  phone?: string | null
  whatsapp?: string | null
  website?: string | null
  related_rfq?: string | null
}

/**
 * Supplier details of a record, defaulting every absent field to an empty string.
 *
 * Each detail is read from the nested `supplier` block first and then from the flat
 * MCP record fields, so UI-created and MCP-created records resolve the same way.
 */
export function supplierDetailsOf(
  record: SupplierDetailsRecord
): SupplierRequestDetails {
  const stored = record.supplier
  const fallbackCompany = text(record.company?.en) || text(record.company?.ar)
  return {
    ...EMPTY_SUPPLIER_DETAILS,
    company: text(stored?.company) || fallbackCompany,
    contactPerson:
      filled(stored?.contactPerson) || pairText(record.contact),
    email: filled(stored?.email) || text(record.email),
    phone: filled(stored?.phone) || text(record.phone),
    whatsapp: filled(stored?.whatsapp) || text(record.whatsapp),
    country: filled(stored?.country) || pairText(record.location),
    website: filled(stored?.website) || text(record.website),
    products: filled(stored?.products) || pairText(record.products),
    relatedRfq: filled(stored?.relatedRfq) || text(record.related_rfq),
  }
}

/** True when a supplier record carries at least one filled supplier field. */
export function hasSupplierDetails(
  record: Pick<RfqRecord, 'supplier'>
): boolean {
  return Object.values(record.supplier ?? {}).some(
    (value) => typeof value === 'string' && value.trim() !== ''
  )
}

/**
 * Reference prefix check used by the filters. A supplier request always carries an `SR-`
 * reference from the server; a local draft keeps its `LOCAL-` id.
 */
export function isSupplierReference(reference: string): boolean {
  return /^SR-\d{6}$/.test(reference)
}

/** A blank supplier request record used by the create flow (never rendered as a row). */
export function supplierRequestDraft(
  id: string,
  platform: string,
  type: RequestType
): RfqRecord {
  return {
    id,
    request_type: type,
    title: { ar: 'طلب مورد جديد', en: 'New Supplier Request' },
    company: { ar: '', en: '' },
    sector: { ar: '', en: '' },
    description: { ar: '', en: '' },
    location: { ar: '', en: '' },
    platform,
    status: 'draft',
    expiry: '',
    offers: [],
    supplier: { ...EMPTY_SUPPLIER_DETAILS },
    activity: [
      {
        ar: 'أُنشئت مسودة محلية لطلب مورد في هذه الجلسة؛ ليست طلبًا حقيقيًا.',
        en: 'A local supplier-request draft was created in this session; not a real order.',
      },
    ],
  }
}
