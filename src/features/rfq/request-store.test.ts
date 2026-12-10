import { describe, it, expect } from 'vitest'
import { exportRecord, fixtures, transitionRequest } from './model'
import { updateRequestDocument } from './request-document'
import { parseStoredRecords } from './request-lifecycle'
import { makeLocalDraft, persistRequestRecords } from './request-store'

describe('full review canonical request guards', () => {
  it('rejects 2001 activity events before persistence without trimming history', () => {
    const r = {
      ...structuredClone(fixtures[2]),
      activity: Array.from({ length: 2000 }, () => ({
        ar: 'حدث',
        en: 'event',
      })),
    }
    const changed = transitionRequest(r, 'submit', 'manager')
    expect(changed.ok).toBe(true)
    let writes = 0
    expect(
      persistRequestRecords([changed.record], true, () => ({
        setItem: () => {
          writes++
        },
      }))
    ).toBe(false)
    expect(writes).toBe(0)
    expect(r.activity).toHaveLength(2000)
  })
  it('maps selected canonical platform to metadata and avoids duplicate local IDs', () => {
    const rows = [fixtures[0], { ...fixtures[1], id: 'LOCAL-003' }]
    const created = makeLocalDraft(rows, 'made-sa')
    expect(created.id).toBe('LOCAL-004')
    expect(created.platform).toBe('supply')
    expect(created.reporting?.platformId).toBe('made-sa')
    expect(parseStoredRecords(JSON.stringify([...rows, created]))).toHaveLength(
      3
    )
    expect(makeLocalDraft(rows, 'unmapped').platform).toBe('supply')
  })
  it('preserves the other document language and synchronizes summary, expiry and reference', () => {
    const r = {
      ...structuredClone(fixtures[0]),
      reporting: {
        platformId: 'made-sa',
        expiresAt: '2026-12-20T23:00:00Z',
        reference: 'BEFORE',
      },
    }
    const seed = exportRecord(r, 'en')
    const doc = {
      ...seed,
      fields: {
        ...seed.fields,
        title: 'Edited English',
        company: 'Company EN',
        expiry: '2099-12-20',
        reference: 'REF-AFTER',
      },
      html: '<p><strong>Updated content</strong></p>',
    }
    const next = updateRequestDocument(
      [r],
      r.id,
      'en',
      doc,
      'Updated content'
    )[0]
    expect(next.title.ar).toBe(r.title.ar)
    expect(next.title.en).toBe('Edited English')
    expect(next.description.en).toBe('Updated content')
    expect(next.reporting?.expiresAt).toBe('2099-12-20')
    expect(next.reporting?.reference).toBe('REF-AFTER')
    expect(next.status).toBe('draft')
    expect(exportRecord(next, 'ar').fields.title).toBe(r.title.ar)
    expect(exportRecord(next, 'ar').html).not.toContain('Updated content')
    expect(
      parseStoredRecords(JSON.stringify([next]))[0].documents?.en?.html
    ).toContain('<strong>')
  })
  it('does not silently discard timestamp precision when the date was not edited', () => {
    const r = {
      ...structuredClone(fixtures[0]),
      reporting: { platformId: 'made-sa', expiresAt: '2099-12-20T17:30:00Z' },
    }
    const seed = exportRecord(r, 'ar')
    const next = updateRequestDocument([r], r.id, 'ar', seed, 'Summary')[0]
    expect(next.reporting?.expiresAt).toBe(r.reporting.expiresAt)
  })
  it('maps preview workflow without promoting drafts and escapes seed-only plain text', () => {
    expect(
      exportRecord({ ...fixtures[0], status: 'draft' }).fields.publication
    ).toBe('pending')
    expect(
      exportRecord({ ...fixtures[0], status: 'closed' }).fields.status
    ).toBe('closed')
    expect(
      exportRecord(
        {
          ...fixtures[0],
          description: { ar: '<img src=x onerror=1>', en: 'safe' },
        },
        'ar'
      ).html
    ).not.toContain('<img')
    expect(exportRecord(fixtures[0], 'en').fields.title).toBe(
      fixtures[0].title.en
    )
  })
  it('refuses unavailable storage or invalid candidate before publishing visible state', () => {
    expect(
      persistRequestRecords(fixtures, false, () => {
        throw new Error('must not access storage')
      })
    ).toBe(false)
    expect(
      persistRequestRecords(fixtures, true, () => ({
        setItem: () => {
          throw new Error('quota')
        },
      }))
    ).toBe(false)
  })
})
