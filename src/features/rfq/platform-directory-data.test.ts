import { describe, it, expect } from 'vitest'
import { fixtures } from './model'
import { localPlatformSnapshot } from './platform-directory-data'
import { reportPlatforms } from './reports/metadata'

describe('shared platform directory counts', () => {
  it('does not attribute legacy portal fixtures to any real platform', () => {
    for (const p of reportPlatforms)
      expect(localPlatformSnapshot(fixtures, p.id)).toEqual({
        known: false,
        active: 0,
      })
  })
  it('counts only explicitly mapped active records without changing requests', () => {
    const mapped = {
      ...structuredClone(fixtures[0]),
      reporting: { platformId: 'made-sa' },
    }
    const records = [
      mapped,
      { ...mapped, id: 'ARCH', collection: 'archived' as const },
      { ...mapped, id: 'DEL', collection: 'deleted' as const },
      { ...mapped, id: 'QA', reporting: { platformId: 'made-qa' } },
    ]
    const before = JSON.stringify(records)
    expect(localPlatformSnapshot(records, 'made-sa')).toEqual({
      known: true,
      active: 1,
    })
    expect(localPlatformSnapshot(records, 'made-qa')).toEqual({
      known: true,
      active: 1,
    })
    expect(JSON.stringify(records)).toBe(before)
  })
  it('distinguishes confirmed zero active local records from unknown source data', () => {
    const archived = {
      ...structuredClone(fixtures[0]),
      collection: 'archived' as const,
      reporting: { platformId: 'tenders-kw' },
    }
    expect(localPlatformSnapshot([archived], 'tenders-kw')).toEqual({
      known: true,
      active: 0,
    })
    expect(localPlatformSnapshot([archived], 'tenders-om')).toEqual({
      known: false,
      active: 0,
    })
  })
})
