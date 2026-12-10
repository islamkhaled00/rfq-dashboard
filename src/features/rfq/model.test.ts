import { describe, expect, it } from 'vitest'
import {
  fixtures,
  platforms,
  summarize,
  filterRequests,
  transitionRequest,
  exportRecord,
} from './model'

describe('local RFQ prototype model', () => {
  it('derives all overview counts from fixture records', () => {
    const counts = summarize(fixtures)
    expect(counts.total).toBe(fixtures.length)
    expect(counts.pending).toBe(
      fixtures.filter((r) => r.status === 'pending').length
    )
    expect(counts.published).toBe(
      fixtures.filter((r) => r.status === 'published').length
    )
    expect(counts.offers).toBe(
      fixtures.reduce((sum, r) => sum + r.offers.length, 0)
    )
  })
  it('combines search, status and platform and supports Arabic and English', () => {
    expect(
      filterRequests(fixtures, {
        search: 'H104',
        platform: 'supply',
        status: 'pending',
      }).map((r) => r.id)
    ).toEqual(['H104'])
    expect(
      filterRequests(fixtures, { search: 'مضخات' }).map((r) => r.id)
    ).toEqual(['H104'])
    expect(
      filterRequests(fixtures, { search: 'PUMPS' }).map((r) => r.id)
    ).toEqual(['H104'])
    expect(
      filterRequests(fixtures, { platform: 'industry', status: 'pending' })
    ).toEqual([])
  })
  it('never permits staff approval or publish even by direct handler invocation', () => {
    const pending = fixtures.find((r) => r.id === 'H104')!
    expect(transitionRequest(pending, 'approve', 'staff').ok).toBe(false)
    expect(
      transitionRequest({ ...pending, status: 'approved' }, 'publish', 'staff')
        .ok
    ).toBe(false)
    expect(pending.status).toBe('pending')
  })
  it('requires approval before publishing and does not mutate the source', () => {
    const pending = fixtures.find((r) => r.id === 'H104')!
    expect(transitionRequest(pending, 'publish', 'manager').ok).toBe(false)
    const approved = transitionRequest(pending, 'approve', 'manager')
    expect(approved.ok).toBe(true)
    expect(approved.record.status).toBe('approved')
    expect(
      transitionRequest(approved.record, 'publish', 'manager').record.status
    ).toBe('published')
    expect(pending.status).toBe('pending')
  })
  it('keeps read-only platforms read-only in the simulation', () => {
    const readonly = platforms.find((p) => p.readonly)!
    const record = {
      ...fixtures[0],
      platform: readonly.id,
      status: 'approved' as const,
    }
    expect(transitionRequest(record, 'publish', 'manager').ok).toBe(false)
    expect(record.status).toBe('approved')
  })
  it('exports the original document record contract with synthetic contacts', () => {
    const record = exportRecord(fixtures[0])
    expect(record.id).toBe('H104')
    expect(record.fields.status).toBe('active')
    expect(record.fields.publication).toBe('pending')
    expect(record.fields.email).toMatch(/@fixture\.invalid$/)
    expect(record.fields['delivery-location']).toBeTruthy()
    expect(record.fields['delivery-terms']).toBeTruthy()
    expect(record.sectors).toEqual(['المعدات الصناعية'])
    expect(record.attachments).toEqual([])
  })
})
