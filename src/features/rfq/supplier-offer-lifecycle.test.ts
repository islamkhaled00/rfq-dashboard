import { describe, it, expect } from 'vitest'
import { activeOffers, fixtures, summarize, type RfqRecord } from './model'
import { parseStoredRecords } from './request-lifecycle'
import {
  editSupplierOffer,
  serializeSupplierOfferRecords,
  moveSupplierOffer,
  type OfferTarget,
} from './supplier-offer-lifecycle'

const pair = (value: string) => ({ ar: value, en: value })
const sample = (): RfqRecord[] => [
  {
    ...structuredClone(fixtures[0]),
    id: 'REQ-A',
    status: 'approved' as const,
    offers: [
      { id: 'SAME', company: pair('Supplier A'), note: pair('Details A') },
      { id: 'OTHER', company: pair('Other'), note: pair('Other note') },
    ],
  },
  {
    ...structuredClone(fixtures[1]),
    id: 'REQ-B',
    offers: [
      { id: 'SAME', company: pair('Supplier B'), note: pair('Details B') },
    ],
  },
]
const target: OfferTarget = { requestId: 'REQ-A', offerId: 'SAME', index: 0 }
describe('supplier offer lifecycle', () => {
  it('refuses offer writes which would exceed the real reload parser limit', () => {
    const records = sample()
    records[0].html = 'a'.repeat(2_990_000)
    records[1].html = 'b'.repeat(2_990_000)
    records[0].html += 'c'.repeat(5_999_000 - JSON.stringify(records).length)
    expect(serializeSupplierOfferRecords(records).length).toBe(5_999_000)
    const edited = editSupplierOffer(
      records,
      target,
      {
        company: records[0].offers[0].company,
        note: {
          ...records[0].offers[0].note,
          ar: records[0].offers[0].note.ar + 'n'.repeat(2000),
        },
      },
      'manager'
    )
    expect(edited.ok).toBe(true)
    expect(JSON.stringify(edited.records).length).toBeGreaterThan(6_000_000)
    expect(() => serializeSupplierOfferRecords(edited.records)).toThrow(/limit/)
    expect(serializeSupplierOfferRecords(records).length).toBe(5_999_000)
  })

  it('edits only the chosen composite identity, not the parent or other offers', () => {
    const records = sample(),
      before = structuredClone(records)
    const result = editSupplierOffer(
      records,
      target,
      { company: pair('Edited'), note: pair('New note') },
      'staff'
    )
    expect(result.ok).toBe(true)
    expect(records).toEqual(before)
    expect(result.records[1]).toEqual(before[1])
    expect(result.records[0].offers[1]).toEqual(before[0].offers[1])
    expect({ ...result.records[0], offers: [] }).toEqual({
      ...before[0],
      offers: [],
    })
    expect(result.records[0].offers[0].id).toBe('SAME')
  })
  it('rejects invalid/stale identities without changing input', () => {
    for (const bad of [
      { ...target, index: -1 },
      { ...target, index: 0.5 },
      { ...target, offerId: 'WRONG' },
      { ...target, requestId: 'UNKNOWN' },
    ]) {
      const records = sample()
      expect(moveSupplierOffer(records, bad, 'delete', 'manager').records).toBe(
        records
      )
      expect(
        editSupplierOffer(
          records,
          bad,
          { company: pair('x'), note: pair('y') },
          'manager'
        ).ok
      ).toBe(false)
    }
  })
  it('archive/restore updates active counts and survives the real stored parser', () => {
    let records = sample()
    records = moveSupplierOffer(records, target, 'archive', 'staff').records
    expect(summarize(records).offers).toBe(2)
    records = parseStoredRecords(JSON.stringify(records)) as typeof records
    expect(records[0].offers[0].collection).toBe('archived')
    expect(activeOffers(records[0])).toHaveLength(1)
    records = moveSupplierOffer(records, target, 'restore', 'staff').records
    expect(summarize(records).offers).toBe(3)
  })
  it('only manager can delete or restore a deleted offer', () => {
    const records = sample()
    expect(moveSupplierOffer(records, target, 'delete', 'staff').ok).toBe(false)
    const deleted = moveSupplierOffer(
      records,
      target,
      'delete',
      'manager'
    ).records
    expect(deleted[0].offers[0].collection).toBe('deleted')
    expect(moveSupplierOffer(deleted, target, 'restore', 'staff').ok).toBe(
      false
    )
    expect(moveSupplierOffer(deleted, target, 'restore', 'manager').ok).toBe(
      true
    )
    expect(
      parseStoredRecords(JSON.stringify(deleted))[0].offers[0].collection
    ).toBe('deleted')
  })
  it('blocks inactive parents and inactive-offer edits', () => {
    const records = sample()
    records[0].collection = 'archived'
    expect(
      editSupplierOffer(
        records,
        target,
        { company: pair('x'), note: pair('y') },
        'manager'
      ).ok
    ).toBe(false)
    expect(moveSupplierOffer(records, target, 'delete', 'manager').ok).toBe(
      false
    )
    const archived = moveSupplierOffer(
      sample(),
      target,
      'archive',
      'manager'
    ).records
    expect(
      editSupplierOffer(
        archived,
        target,
        { company: pair('x'), note: pair('y') },
        'staff'
      ).ok
    ).toBe(false)
  })
  it('rejects identifier/status injection, empty supplier and oversized data', () => {
    for (const data of [
      { company: pair(''), note: pair('x') },
      { company: pair('x'.repeat(20001)), note: pair('y') },
      { company: pair('x'), note: pair('y'), id: 'REPLACED' },
      { company: pair('x'), note: pair('y'), collection: 'deleted' },
    ])
      expect(editSupplierOffer(sample(), target, data, 'manager').ok).toBe(
        false
      )
  })
  it('retains old records unchanged and refuses malformed collection data', () => {
    const records = sample()
    expect(parseStoredRecords(JSON.stringify(records))).toEqual(records)
    const invalid = structuredClone(records)
    Object.assign(invalid[0].offers[0], { collection: 'unexpected' })
    expect(() => parseStoredRecords(JSON.stringify(invalid))).toThrow()
  })
})
