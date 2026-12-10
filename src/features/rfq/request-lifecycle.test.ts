import { describe, expect, it } from 'vitest'
import { fixtures, filterRequests, summarize, transitionRequest } from './model'
import { moveRequest, parseStoredRecords } from './request-lifecycle'

describe('local request archive and recycle bin', () => {
  it('archives without destroying content and excludes archived records from active counts', () => {
    const original = { ...fixtures[0], html: '<p>Keep document</p>' }
    const result = moveRequest([original], original.id, 'archive', 'manager')
    expect(result.ok).toBe(true)
    expect(result.records[0].collection).toBe('archived')
    expect(result.records[0].html).toBe(original.html)
    expect(original.collection).toBeUndefined()
    expect(filterRequests(result.records, {})).toEqual([])
    expect(
      filterRequests(result.records, { collection: 'archived' })
    ).toHaveLength(1)
    expect(summarize(result.records)).toMatchObject({
      total: 0,
      pending: 0,
      archived: 1,
      deleted: 0,
    })
  })
  it('uses a recoverable bin rather than removing a deleted record', () => {
    const result = moveRequest(fixtures, 'H103', 'delete', 'manager')
    expect(result.records).toHaveLength(fixtures.length)
    expect(result.records.find((r) => r.id === 'H103')?.collection).toBe(
      'deleted'
    )
    expect(
      filterRequests(result.records, { collection: 'deleted' }).map((r) => r.id)
    ).toEqual(['H103'])
    expect(fixtures.find((r) => r.id === 'H103')?.collection).toBeUndefined()
  })
  it('restores as a draft, not a previously approved publication', () => {
    const removed = moveRequest(fixtures, 'H103', 'delete', 'manager')
    const restored = moveRequest(removed.records, 'H103', 'restore', 'manager')
    expect(restored.ok).toBe(true)
    expect(restored.records.find((r) => r.id === 'H103')).toMatchObject({
      collection: 'active',
      status: 'draft',
    })
  })
  it('prevents lifecycle bypasses and restricts bin operations to the manager', () => {
    expect(moveRequest(fixtures, 'H104', 'delete', 'staff').ok).toBe(false)
    const archived = moveRequest(fixtures, 'H104', 'archive', 'staff')
    expect(archived.ok).toBe(true)
    expect(
      transitionRequest(archived.records[0], 'approve', 'manager').ok
    ).toBe(false)
    expect(moveRequest(archived.records, 'H104', 'restore', 'staff').ok).toBe(
      true
    )
    const deleted = moveRequest(fixtures, 'H104', 'delete', 'manager')
    expect(moveRequest(deleted.records, 'H104', 'restore', 'staff').ok).toBe(
      false
    )
    expect(moveRequest(deleted.records, 'H104', 'archive', 'manager').ok).toBe(
      false
    )
  })
  it('rejects unknown records without modifying the input', () => {
    const result = moveRequest(fixtures, 'missing', 'delete', 'manager')
    expect(result.ok).toBe(false)
    expect(result.records).toBe(fixtures)
  })
  it('round-trips archived and deleted state for reload persistence', () => {
    const archived = moveRequest(fixtures, 'H104', 'archive', 'manager')
    const deleted = moveRequest(archived.records, 'H103', 'delete', 'manager')
    expect(parseStoredRecords(JSON.stringify(deleted.records))).toEqual(
      deleted.records
    )
  })
  it('rejects corrupt or unrecognized persisted records', () => {
    expect(() => parseStoredRecords('{broken')).toThrow()
    expect(() => parseStoredRecords(JSON.stringify([{ id: 'H104' }]))).toThrow()
    expect(() =>
      parseStoredRecords(
        JSON.stringify([{ ...fixtures[0], status: 'approved-by-browser' }])
      )
    ).toThrow()
    expect(() =>
      parseStoredRecords(JSON.stringify([fixtures[0], fixtures[0]]))
    ).toThrow()
  })
  it('initializes an absent store with fixtures and accepts an empty valid store', () => {
    expect(parseStoredRecords(null)).toEqual(fixtures)
    expect(parseStoredRecords('[]')).toEqual([])
  })
})
