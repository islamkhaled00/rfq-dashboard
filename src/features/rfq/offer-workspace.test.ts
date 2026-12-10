import { describe, it, expect } from 'vitest'
import { fixtures, type RfqRecord } from './model'
import {
  offerWorkspaceDocument,
  saveSanitizedOfferDocument,
} from './offer-workspace'
import { parseStoredRecords } from './request-lifecycle'

const target = { requestId: 'A', offerId: 'SAME', index: 0 }
const sample = (): RfqRecord[] => [
  {
    ...structuredClone(fixtures[0]),
    id: 'A',
    status: 'approved',
    offers: [
      {
        id: 'SAME',
        company: { ar: 'عربي', en: 'English' },
        note: { ar: '<img src=x onerror=alert(1)>', en: 'English note' },
      },
    ],
  },
  {
    ...structuredClone(fixtures[1]),
    id: 'B',
    offers: [
      {
        id: 'SAME',
        company: { ar: 'آخر', en: 'Other' },
        note: { ar: 'يبقى', en: 'Retained' },
      },
    ],
  },
]
describe('primary offer workspace adapter', () => {
  it('seeds only the selected supplier with inert legacy text, never buyer contact fields', () => {
    const records = sample(),
      doc = offerWorkspaceDocument(records, target, 'ar', 'session')!
    expect(doc.seed.fields.title).toBe('عربي')
    expect(doc.seed.fields.company).toBe('')
    expect(doc.seed.fields.phone).toBe('')
    expect(doc.seed.fields.email).toBe('')
    expect(doc.seed.fields.reference).toBe('SAME')
    expect(doc.record.html).toContain('&lt;img')
    expect(doc.record.html).not.toContain('<img')
    expect(doc.record.offers).toEqual([])
  })
  it('stores rich content and only the selected language, retaining all parent and sibling data', () => {
    const records = sample(),
      before = structuredClone(records)
    const result = saveSanitizedOfferDocument(
      records,
      target,
      'en',
      'Edited',
      '<p><strong>Rich</strong></p>',
      'Rich',
      'staff'
    )
    expect(result.ok).toBe(true)
    expect({ ...result.records[0], offers: [] }).toEqual({
      ...before[0],
      offers: [],
    })
    expect(result.records[1]).toEqual(before[1])
    expect(result.records[0].offers[0].company.ar).toBe('عربي')
    expect(result.records[0].offers[0].html?.en).toContain('<strong>')
    expect(records).toEqual(before)
    expect(parseStoredRecords(JSON.stringify(result.records))).toEqual(
      result.records
    )
  })
  it('rejects stale targets, inactive offers and oversized documents without mutation', () => {
    const records = sample()
    expect(
      offerWorkspaceDocument(
        records,
        { ...target, offerId: 'WRONG' },
        'ar',
        's'
      )
    ).toBeNull()
    expect(
      saveSanitizedOfferDocument(
        records,
        target,
        'ar',
        'x',
        'x'.repeat(60001),
        'x',
        'manager'
      ).ok
    ).toBe(false)
    records[0].offers[0].collection = 'archived'
    expect(offerWorkspaceDocument(records, target, 'ar', 's')!.readOnly).toBe(
      true
    )
    expect(
      saveSanitizedOfferDocument(
        records,
        target,
        'ar',
        'x',
        '<p>x</p>',
        'x',
        'manager'
      ).ok
    ).toBe(false)
  })
})
