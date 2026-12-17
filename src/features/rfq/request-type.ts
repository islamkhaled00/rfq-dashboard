import type { Bilingual, RfqRecord } from './model'

/**
 * Two registers share one UI: RFQ requests and supplier requests.
 *
 * The server stores both as RFQ records; a supplier request is an RFQ record whose
 * `request_type` is `'supplier_request'` and whose reference looks like `SR-000123`.
 * Everything that changes per register (labels, storage key, API segment, tool names)
 * lives here so the components, filters, form and export centre stay single-sourced.
 */
export type RequestType = 'rfq' | 'supplier_request'

export const REQUEST_TYPES: readonly RequestType[] = ['rfq', 'supplier_request']

/** Supplier details carried on a supplier request; absent on a plain RFQ. */
export type SupplierRequestDetails = {
  /** Registered company name. Required. */
  company: string
  /** Named contact who owns the request. Required. */
  contactPerson: string
  /** Contact email. Required. */
  email: string
  /** Contact phone. Required. */
  phone: string
  /** WhatsApp number when it differs from the phone. Optional. */
  whatsapp: string
  /** Country of the supplier. Required. */
  country: string
  /** Website URL. Optional. */
  website: string
  /** Products / services the supplier offers. Required. */
  products: string
  /** Reference of the RFQ this supplier request answers. Optional. */
  relatedRfq: string
}

export type RequestTypeMeta = {
  id: RequestType
  /** Navigation and register heading. */
  label: Bilingual
  /** Compact label for report/filter controls. */
  short: Bilingual
  /** Create button. */
  create: Bilingual
  /** Reference prefix the server uses for this register. */
  referencePrefix: string
  /** Each register keeps its own local storage key. */
  storageKey: string
  /**
   * Segment appended to `/api/ai/central` for this register. RFQ keeps the existing
   * paths; supplier requests mirror them under `central/supplier/...`.
   */
  apiSegment: string
  /**
   * MCP tool names this register's calls map to. The supplier tools mirror the RFQ
   * ones one-for-one, and the bridge service routes delegate to them.
   */
  tools: {
    list: string
    search: string
    create: string
    update: string
  }
  /** Top-level route that renders this register. */
  route: string
}

export const requestTypes: Record<RequestType, RequestTypeMeta> = {
  rfq: {
    id: 'rfq',
    label: { ar: 'طلبات عروض الأسعار', en: 'RFQ Requests' },
    short: { ar: 'طلب عرض سعر', en: 'RFQ' },
    create: { ar: 'طلب RFQ جديد', en: 'New RFQ' },
    referencePrefix: 'RFQ',
    storageKey: 'rfq-prototype-requests-v1',
    apiSegment: '',
    tools: {
      list: 'list_rfqs',
      search: 'search_rfqs',
      create: 'create_rfq',
      update: 'update_rfq',
    },
    route: '/rfq',
  },
  supplier_request: {
    id: 'supplier_request',
    label: { ar: 'طلبات الموردين', en: 'Supplier Requests' },
    short: { ar: 'طلب مورد', en: 'Supplier request' },
    create: { ar: 'طلب مورد جديد', en: 'New Supplier Request' },
    referencePrefix: 'SR',
    storageKey: 'rfq-prototype-supplier-requests-v1',
    apiSegment: 'supplier',
    tools: {
      list: 'supplier_request_list',
      search: 'supplier_request_search',
      create: 'supplier_request_create',
      update: 'supplier_request_update',
    },
    route: '/supplier-requests',
  },
}

/** A record without `request_type` is an RFQ: the field is additive on existing rows. */
export function requestTypeOf(record: {
  request_type?: RequestType | string | null
}): RequestType {
  return record.request_type === 'supplier_request' ? 'supplier_request' : 'rfq'
}

export function filterByRequestType<T extends { request_type?: string | null }>(
  records: readonly T[],
  type: RequestType
): T[] {
  return records.filter((record) => requestTypeOf(record) === type)
}

/** Server-shaped reference, e.g. `SR-000123`, from a numeric serial. */
export function formatReference(type: RequestType, serial: number): string {
  return `${requestTypes[type].referencePrefix}-${String(serial).padStart(6, '0')}`
}

/**
 * The reference a record renders everywhere: the server reference first, then the stored
 * reference, then the id. Never invents a value.
 */
export function recordReference(
  record: Pick<RfqRecord, 'id' | 'reference' | 'reporting'>
): string {
  return record.reporting?.reference || record.reference || record.id
}

/** Central API path for a register; the RFQ paths are returned unchanged. */
export function centralPath(type: RequestType, path: string): string {
  const segment = requestTypes[type].apiSegment
  return segment ? `${segment}/${path}` : path
}

/**
 * An empty selection sentinel for a register with no records yet. It is never rendered as
 * a row: it only keeps the detail/editor views type-safe before the first record exists.
 */
export function emptyRequestRecord(type: RequestType): RfqRecord {
  const blank: Bilingual = { ar: '', en: '' }
  return {
    id: '',
    request_type: type,
    title: blank,
    company: blank,
    sector: blank,
    description: blank,
    location: blank,
    platform: 'supply',
    status: 'draft',
    expiry: '',
    offers: [],
    activity: [],
  }
}
