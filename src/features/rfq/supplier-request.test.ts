import { describe, expect, it } from 'vitest'
import { fixtures } from './model'
import { parseStoredRecords } from './request-lifecycle'
import { makeLocalDraft } from './request-store'
import {
  EMPTY_SUPPLIER_DETAILS,
  SUPPLIER_ERROR_TEXT,
  SUPPLIER_REQUIRED_ERRORS,
  isSupplierReference,
  supplierDetailsOf,
  supplierErrorText,
  supplierFieldOrder,
  supplierRequestDraft,
  validateSupplierRequest,
} from './supplier-request'

const valid = {
  company: 'شركة النيل للتوريد',
  contactPerson: 'Mona Adel',
  email: 'mona@nile.example',
  phone: '+20 100 000 0000',
  whatsapp: '',
  country: 'Egypt',
  website: 'https://nile.example',
  products: 'Industrial pumps and spare parts',
  relatedRfq: 'RFQ-000123',
}

describe('supplier request form validation', () => {
  it('accepts a complete supplier block', () => {
    expect(validateSupplierRequest(valid)).toEqual({ ok: true, errors: {} })
  })

  it('uses the server’s named errors for every required field', () => {
    const result = validateSupplierRequest({})
    expect(result.ok).toBe(false)
    expect(result.errors).toEqual({
      company: 'company_required',
      contactPerson: 'contact_person_required',
      email: 'email_required',
      phone: 'phone_required',
      country: 'country_required',
      products: 'products_required',
    })
  })

  it('reports only the fields that are actually missing', () => {
    const result = validateSupplierRequest({ ...valid, email: '  ' })
    expect(result.errors).toEqual({ email: 'email_required' })
    expect(validateSupplierRequest({ ...valid, country: '' }).errors).toEqual({
      country: 'country_required',
    })
  })

  it('flags malformed contact details with the same names the server uses', () => {
    expect(
      validateSupplierRequest({ ...valid, email: 'not-an-email' }).errors.email
    ).toBe('email_invalid')
    expect(
      validateSupplierRequest({ ...valid, phone: 'abc' }).errors.phone
    ).toBe('phone_invalid')
    expect(
      validateSupplierRequest({ ...valid, website: 'not a url' }).errors.website
    ).toBe('website_invalid')
  })

  it('does not require the optional fields', () => {
    const optionalOnly = { ...valid, whatsapp: '', website: '', relatedRfq: '' }
    expect(validateSupplierRequest(optionalOnly).ok).toBe(true)
  })

  it('publishes an error name for every required field and labels for its text', () => {
    for (const code of Object.values(SUPPLIER_REQUIRED_ERRORS)) {
      expect(SUPPLIER_ERROR_TEXT[code]).toBeDefined()
      expect(supplierErrorText(code, 'en')).not.toBe(code)
      expect(supplierErrorText(code, 'ar')).not.toBe(code)
    }
  })

  it('returns an unknown server code verbatim instead of re-wording it', () => {
    const serverText = 'invalid_request: supplier block refused by the bridge'
    expect(supplierErrorText(serverText, 'en')).toBe(serverText)
  })

  it('keeps the nine supplier fields in one order for form and report', () => {
    expect(supplierFieldOrder).toEqual([
      'company',
      'contactPerson',
      'email',
      'phone',
      'whatsapp',
      'country',
      'website',
      'products',
      'relatedRfq',
    ])
    expect(Object.keys(EMPTY_SUPPLIER_DETAILS).sort()).toEqual(
      [...supplierFieldOrder].sort()
    )
  })
})

describe('supplier request records', () => {
  it('keeps the nested supplier shape unchanged', () => {
    expect(supplierDetailsOf({ id: 'SR-000001', supplier: valid })).toEqual(
      valid
    )
    expect(
      supplierDetailsOf({
        id: 'SR-000001',
        supplier: { ...valid, whatsapp: '', website: '', relatedRfq: '' },
      })
    ).toEqual({ ...valid, whatsapp: '', website: '', relatedRfq: '' })
  })

  it('fills all nine details from the flat MCP record shape', () => {
    const flat = {
      id: 'SR-000007',
      request_type: 'supplier_request' as const,
      company: { ar: 'شركة النيل للتوريد', en: 'Nile Supply' },
      contact: { ar: 'منى عادل', en: 'Mona Adel' },
      location: { ar: 'مصر', en: 'Egypt' },
      products: { ar: 'مضخات صناعية', en: 'Industrial pumps' },
      email: 'mona@nile.example',
      phone: '+20 100 000 0000',
      whatsapp: '+20 100 000 0001',
      website: 'https://nile.example',
      related_rfq: 'RFQ-000123',
      source_platform: 'made-eg',
      received_at: '2026-05-01',
    }
    expect(supplierDetailsOf(flat)).toEqual({
      company: 'Nile Supply',
      contactPerson: 'Mona Adel',
      email: 'mona@nile.example',
      phone: '+20 100 000 0000',
      whatsapp: '+20 100 000 0001',
      country: 'Egypt',
      website: 'https://nile.example',
      products: 'Industrial pumps',
      relatedRfq: 'RFQ-000123',
    })
  })

  it('prefers the English bilingual value on flat records and falls back to Arabic', () => {
    expect(
      supplierDetailsOf({
        id: 'SR-000008',
        contact: { ar: 'منى عادل', en: '' },
        location: { ar: 'مصر', en: '' },
        products: { ar: 'مضخات صناعية', en: '' },
      })
    ).toMatchObject({
      contactPerson: 'منى عادل',
      country: 'مصر',
      products: 'مضخات صناعية',
    })
  })

  it('lets a nested value win over the flat field, and leaves absent flat fields empty', () => {
    const details = supplierDetailsOf({
      id: 'SR-000009',
      supplier: { ...EMPTY_SUPPLIER_DETAILS, company: 'Nested Co', email: 'nested@x.example' },
      company: { ar: '', en: 'Flat Co' },
      contact: { ar: '', en: 'Flat Person' },
      email: 'flat@x.example',
      phone: '+20 100 000 0000',
    })
    expect(details.company).toBe('Nested Co')
    expect(details.email).toBe('nested@x.example')
    expect(details.contactPerson).toBe('Flat Person')
    expect(details.phone).toBe('+20 100 000 0000')
    expect(details.whatsapp).toBe('')
    expect(details.country).toBe('')
    expect(details.website).toBe('')
    expect(details.products).toBe('')
    expect(details.relatedRfq).toBe('')
  })

  it('reads stored supplier details and falls back to the record company', () => {
    expect(supplierDetailsOf({ id: 'SR-000001' })).toEqual(
      EMPTY_SUPPLIER_DETAILS
    )
    expect(
      supplierDetailsOf({
        id: 'SR-000001',
        company: { ar: 'شركة', en: 'Company' },
        supplier: { ...valid, company: '' },
      }).company
    ).toBe('Company')
    expect(
      supplierDetailsOf({ id: 'SR-000001', supplier: valid }).products
    ).toBe(valid.products)
  })

  it('parses a stored supplier register without dropping the supplier block', () => {
    const draft = supplierRequestDraft(
      'LOCAL-001',
      'supply',
      'supplier_request'
    )
    const record = { ...draft, reference: 'SR-000123', supplier: valid }
    const parsed = parseStoredRecords(JSON.stringify([record]))
    expect(parsed[0].request_type).toBe('supplier_request')
    expect(parsed[0].reference).toBe('SR-000123')
    expect(parsed[0].supplier).toEqual(valid)
  })

  it('keeps the flat MCP supplier fields through parseStoredRecords', () => {
    // The server stores supplier requests with flat fields (the MCP contract); the dashboard
    // loads every server record through parseStoredRecords. An unknown-key strip here erased
    // email/contact/phone/… and a save wrote that loss back.
    const draft = supplierRequestDraft('LOCAL-002', 'supply', 'supplier_request')
    const flat = {
      ...draft,
      contact: { ar: '', en: 'Flat Person' },
      email: 'flat@x.example',
      phone: '+20 100 000 0000',
      whatsapp: '+20 100 000 0001',
      website: 'https://flat.example',
      products: { ar: '', en: 'Pumps' },
      related_rfq: 'RFQ-000123',
      source_platform: 'made-eg',
      received_at: '2026-12-18',
      attachments: [
        { name: 'a.txt', size: 3, type: 'text/plain', sha256: 'a'.repeat(64) },
      ],
    }
    const parsed = parseStoredRecords(JSON.stringify([flat]))
    const record = parsed[0] as unknown as Record<string, unknown>
    expect(record.contact).toEqual({ ar: '', en: 'Flat Person' })
    expect(record.email).toBe('flat@x.example')
    expect(record.phone).toBe('+20 100 000 0000')
    expect(record.attachments).toEqual(flat.attachments)
    expect(supplierDetailsOf(parsed[0] as never)).toMatchObject({
      contactPerson: 'Flat Person',
      email: 'flat@x.example',
      phone: '+20 100 000 0000',
      whatsapp: '+20 100 000 0001',
      website: 'https://flat.example',
      products: 'Pumps',
      relatedRfq: 'RFQ-000123',
    })
  })

  it('starts an empty supplier register instead of copying the RFQ fixtures', () => {
    expect(parseStoredRecords(null, 'supplier_request')).toEqual([])
    expect(parseStoredRecords(null, 'rfq')).toEqual(fixtures)
  })

  it('creates a supplier draft, not an RFQ fixture clone', () => {
    const draft = makeLocalDraft([], 'supply', 'supplier_request')
    expect(draft.request_type).toBe('supplier_request')
    expect(draft.title.en).toBe('New Supplier Request')
    expect(draft.supplier).toEqual(EMPTY_SUPPLIER_DETAILS)
    expect(draft.offers).toEqual([])
    // RFQ drafts are unchanged.
    expect(makeLocalDraft([], 'supply').request_type).toBeUndefined()
    expect(makeLocalDraft([], 'supply').title.en).toBe('New RFQ')
  })

  it('recognises the server reference shape only', () => {
    expect(isSupplierReference('SR-000123')).toBe(true)
    expect(isSupplierReference('SR-123')).toBe(false)
    expect(isSupplierReference('RFQ-000123')).toBe(false)
    expect(isSupplierReference('LOCAL-001')).toBe(false)
  })
})
