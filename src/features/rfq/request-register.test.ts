import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { RequestTable } from './index'
import { fixtures, type RfqRecord } from './model'
import { SupplierRequestForm } from './supplier-form'
import { EMPTY_SUPPLIER_DETAILS } from './supplier-request'

/**
 * Both registers are rendered by the same component instance: these tests render
 * `RequestTable` once with an RFQ and once with a supplier request and check that the
 * markup skeleton is identical while the reference comes from the record.
 */
const rowActions = {
  role: 'manager' as const,
  onPreview: () => undefined,
  onEdit: () => undefined,
  onMove: () => undefined,
}

const rfqRecord: RfqRecord = {
  ...structuredClone(fixtures[0]),
  id: 'RFQ-1',
  reference: 'RFQ-000123',
  title: { ar: 'طلب عرض سعر', en: 'RFQ request' },
}

const supplierRecord: RfqRecord = {
  ...structuredClone(fixtures[0]),
  id: 'SR-1',
  request_type: 'supplier_request',
  reference: 'SR-000123',
  title: { ar: 'طلب مورد', en: 'Supplier request' },
  supplier: {
    ...EMPTY_SUPPLIER_DETAILS,
    company: 'Nile Supply',
    contactPerson: 'Mona Adel',
    email: 'mona@nile.example',
    phone: '+20 100 000 0000',
    country: 'Egypt',
    products: 'Industrial pumps',
    relatedRfq: 'RFQ-000123',
  },
}

const render = (record: RfqRecord) =>
  renderToStaticMarkup(
    createElement(RequestTable, {
      records: [record],
      lang: 'en',
      open: () => undefined,
      rowActions,
    })
  )

describe('one request table renders both registers', () => {
  it('renders the RFQ record with its server reference', () => {
    const html = render(rfqRecord)
    expect(html).toContain('data-testid="request-row-RFQ-1"')
    expect(html).toContain('RFQ-000123')
    expect(html).toContain('RFQ request')
    expect(html).not.toContain('SR-000123')
  })

  it('renders the supplier request with the same structure and its SR reference', () => {
    const html = render(supplierRecord)
    expect(html).toContain('data-testid="request-row-SR-1"')
    expect(html).toContain('SR-000123')
    expect(html).toContain('Supplier request')
    expect(html).not.toContain('RFQ-000123')
  })

  it('produces an identical table skeleton for both types', () => {
    const rfq = render(rfqRecord)
    const supplier = render(supplierRecord)
    const count = (html: string, pattern: RegExp) =>
      (html.match(pattern) ?? []).length
    expect(count(supplier, /<th /g)).toBe(count(rfq, /<th /g))
    expect(count(supplier, /<td/g)).toBe(count(rfq, /<td/g))
    expect(supplier).toContain('rfq-table')
    expect(rfq).toContain('rfq-table')
    // Same columns, same order: both render the request/reference cell first.
    expect(supplier.indexOf('Supplier request')).toBeLessThan(
      supplier.indexOf('SR-000123')
    )
  })
})

describe('supplier request form', () => {
  const html = renderToStaticMarkup(
    createElement(SupplierRequestForm, {
      record: supplierRecord,
      lang: 'en',
      onSave: async () => ({ ok: true }),
    })
  )

  it('renders the RFQ form plus the nine supplier fields', () => {
    for (const field of [
      'company',
      'contactPerson',
      'email',
      'phone',
      'whatsapp',
      'country',
      'website',
      'products',
      'relatedRfq',
    ]) {
      expect(html).toContain(`data-testid="supplier-${field}"`)
    }
    expect(html).toContain('data-testid="supplier-form-SR-1"')
    expect(html).toContain('data-request-type="supplier_request"')
  })

  it('marks exactly the six required fields as required', () => {
    expect((html.match(/aria-required="true"/g) ?? []).length).toBe(6)
  })

  it('prefills from the stored supplier block, not from invented values', () => {
    expect(html).toContain('value="Nile Supply"')
    expect(html).toContain('value="mona@nile.example"')
    expect(html).toContain('value="RFQ-000123"')
    expect(html).not.toContain('Not provided')
  })

  it('never shows a server error before one arrives', () => {
    expect(html).not.toContain('data-testid="supplier-message"')
    expect(html).not.toContain('role="alert"')
  })
})
