import { describe, it, expect } from 'vitest'
import {
  controlledRecord,
  mergeAcknowledgedRecord,
  isolateCentralEntries,
  type CentralEntry,
} from './central-api'
import { fixtures, exportRecord } from './model'
import { updateRequestDocument } from './request-document'
import { parseStoredRecords } from './request-lifecycle'
import { makeLocalDraft } from './request-store'

const record = () => structuredClone(fixtures[0])
const entry = (): CentralEntry => ({
  id: record().id,
  revision: 2,
  status: 'approved',
  record: record(),
  content_hash: 'a'.repeat(64),
  approved_hash: 'a'.repeat(64),
  targets: ['made-eg'],
  actor: 'owner',
  updated_at: '2026-12-08T10:00:00Z',
  delivery: [],
})
describe('central record projection', () => {
  it('roundtrips authenticated revision metadata with actual parser', () => {
    const r = controlledRecord(entry())
    expect(r.status).toBe('approved')
    expect(parseStoredRecords(JSON.stringify([r]))[0].control?.revision).toBe(2)
  })
  it('pending and rejected never become published', () => {
    expect(
      controlledRecord({ ...entry(), status: 'pending_review' }).status
    ).toBe('pending')
    expect(controlledRecord({ ...entry(), status: 'rejected' }).status).toBe(
      'draft'
    )
  })
  it('local edits invalidate displayed approval and preserve the exact version baseline for optimistic checks', () => {
    const r = controlledRecord(entry()),
      doc = exportRecord(r, 'ar')
    doc.fields.title = 'Changed'
    const next = updateRequestDocument([r], r.id, 'ar', doc, 'New content')[0]
    expect(next.status).toBe('draft')
    expect(next.control?.revision).toBe(2)
  })
  it('attachment hashes are language-shared and reload-valid', () => {
    const r = record(),
      doc = {
        ...exportRecord(r, 'ar'),
        attachmentManifest: [
          {
            slot: 1,
            name: 'slot2.zip',
            size: 19,
            type: 'application/zip',
            sha256: 'b'.repeat(64),
          },
        ],
      }
    const next = updateRequestDocument([r], r.id, 'ar', doc, 'x')
    expect(next[0].documents?.en?.attachmentManifest).toEqual(
      doc.attachmentManifest
    )
    expect(
      parseStoredRecords(JSON.stringify(next))[0].documents?.ar
        ?.attachmentManifest?.[0].slot
    ).toBe(1)
  })
  it('new manual requests do not inherit a sample organization or date', () => {
    const r = makeLocalDraft([], 'made-eg')
    expect(r.company).toEqual({ ar: '', en: '' })
    expect(r.expiry).toBe('')
    expect(r.offers).toEqual([])
  })
})

describe('review fixes', () => {
  it('preserves unrelated request created while the server ACK is pending', () => {
    const captured = record(),
      other = { ...record(), id: 'LOCAL-999' },
      ack = { ...captured, title: { ar: 'new', en: 'new' } }
    expect(mergeAcknowledgedRecord([captured, other], captured, ack)).toEqual([
      ack,
      other,
    ])
  })
  it('refuses to overwrite a concurrent change to the same request', () => {
    const captured = record(),
      changed = { ...captured, title: { ar: 'other', en: 'other' } }
    expect(() =>
      mergeAcknowledgedRecord([changed], captured, record())
    ).toThrow(/changed/)
  })
  it('accepts a polling mirror already identical to the ACK', () => {
    const captured = record(),
      ack = { ...captured, title: { ar: 'new', en: 'new' } }
    expect(mergeAcknowledgedRecord([ack], captured, ack)).toEqual([ack])
  })
  it('isolates incompatible server document without dropping valid entries', () => {
    const good = entry(),
      bad = entry(),
      doc = exportRecord(bad.record, 'en')
    bad.id = 'BAD-001'
    bad.record = {
      ...bad.record,
      id: bad.id,
      documents: {
        en: { ...doc, fields: { ...doc.fields, status: 'x'.repeat(33) } },
      },
    }
    const result = isolateCentralEntries([bad, good])
    expect(result.rejected).toEqual(['BAD-001'])
    expect(result.valid.map((x) => x.entry.id)).toEqual([good.id])
  })
})
