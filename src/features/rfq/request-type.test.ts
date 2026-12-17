import { describe, expect, it } from 'vitest'
import { fixtures } from './model'
import {
  centralPath,
  emptyRequestRecord,
  filterByRequestType,
  formatReference,
  recordReference,
  requestTypeOf,
  requestTypes,
  REQUEST_TYPES,
} from './request-type'

describe('request type switch', () => {
  it('treats an untyped record as an RFQ, so existing rows keep working', () => {
    expect(requestTypeOf({})).toBe('rfq')
    expect(requestTypeOf({ request_type: 'rfq' })).toBe('rfq')
    expect(requestTypeOf({ request_type: 'supplier_request' })).toBe(
      'supplier_request'
    )
  })

  it('splits one register into the two request types without losing rows', () => {
    const supplier = {
      ...fixtures[0],
      request_type: 'supplier_request' as const,
    }
    const mixed = [...fixtures, supplier]
    expect(filterByRequestType(mixed, 'rfq')).toHaveLength(fixtures.length)
    expect(filterByRequestType(mixed, 'supplier_request')).toEqual([supplier])
    expect(
      filterByRequestType(mixed, 'rfq').length +
        filterByRequestType(mixed, 'supplier_request').length
    ).toBe(mixed.length)
  })

  it('gives each register its own labels, reference prefix, storage key and tools', () => {
    expect(REQUEST_TYPES).toEqual(['rfq', 'supplier_request'])
    const rfq = requestTypes.rfq
    const supplier = requestTypes.supplier_request
    expect(supplier.label.en).toBe('Supplier Requests')
    expect(supplier.label.en).not.toBe(rfq.label.en)
    expect(supplier.referencePrefix).toBe('SR')
    expect(rfq.referencePrefix).toBe('RFQ')
    expect(supplier.storageKey).not.toBe(rfq.storageKey)
    expect(supplier.tools).toEqual({
      list: 'supplier_request_list',
      search: 'supplier_request_search',
      create: 'supplier_request_create',
      update: 'supplier_request_update',
    })
    expect(rfq.tools).toEqual({
      list: 'list_rfqs',
      search: 'search_rfqs',
      create: 'create_rfq',
      update: 'update_rfq',
    })
  })

  it('keeps the RFQ API paths byte-identical and mirrors the supplier ones', () => {
    expect(centralPath('rfq', 'requests')).toBe('requests')
    expect(centralPath('rfq', 'draft')).toBe('draft')
    expect(centralPath('rfq', '123/delete')).toBe('123/delete')
    expect(centralPath('supplier_request', 'requests')).toBe(
      'supplier/requests'
    )
    expect(centralPath('supplier_request', 'draft')).toBe('supplier/draft')
  })

  it('formats server-shaped references per register', () => {
    expect(formatReference('rfq', 123)).toBe('RFQ-000123')
    expect(formatReference('supplier_request', 123)).toBe('SR-000123')
    expect(formatReference('supplier_request', 7)).toBe('SR-000007')
  })

  it('renders the server reference first and never invents one', () => {
    expect(
      recordReference({
        id: 'LOCAL-001',
        reference: 'SR-000123',
        reporting: { platformId: 'made-eg', reference: 'SR-000999' },
      })
    ).toBe('SR-000999')
    expect(recordReference({ id: 'LOCAL-001', reference: 'SR-000123' })).toBe(
      'SR-000123'
    )
    expect(recordReference({ id: 'LOCAL-001' })).toBe('LOCAL-001')
  })

  it('hands the empty selection an empty record of the same type, not a fixture', () => {
    const empty = emptyRequestRecord('supplier_request')
    expect(empty.request_type).toBe('supplier_request')
    expect(empty.id).toBe('')
    expect(empty.title.en).toBe('')
  })
})
