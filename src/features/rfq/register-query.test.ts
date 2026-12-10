import { describe, it, expect } from 'vitest'
import { fixtures } from './model'
import {
  queryRegister,
  deadlineState,
  registerPlatformName,
} from './register-query'

const base = () => structuredClone(fixtures[0]),
  now = new Date(2026, 11, 8, 12)
describe('request register platform and deadline filters', () => {
  it('uses canonical metadata rather than inventing a mapping from legacy portal', () => {
    const r = { ...base(), reporting: { platformId: 'made-sa' } }
    expect(queryRegister([r], { platform: 'made-sa' }, now)).toHaveLength(1)
    expect(queryRegister([r], { platform: 'supply' }, now)).toHaveLength(0)
    expect(queryRegister([base()], { platform: 'made-sa' }, now)).toHaveLength(
      0
    )
    expect(registerPlatformName(r, 'ar')).toBe('صنع في السعودية')
  })
  it('keeps date validity separate from draft/approval status with inclusive local day', () => {
    const r = { ...base(), status: 'draft' as const, expiry: '2026-12-08' }
    expect(deadlineState(r, now)).toBe('current')
    expect(deadlineState(r, new Date(2026, 11, 8, 23, 59, 59, 999))).toBe(
      'current'
    )
    expect(deadlineState(r, new Date(2026, 11, 9, 0, 0, 0))).toBe('expired')
  })
  it('uses explicit metadata deadline and never guesses invalid or missing deadlines', () => {
    const r = {
      ...base(),
      expiry: '2099-01-01',
      reporting: { platformId: 'made-sa', expiresAt: '2020-01-01' },
    }
    expect(deadlineState(r, now)).toBe('expired')
    r.reporting.expiresAt = 'invalid'
    expect(deadlineState(r, now)).toBe('unknown')
    expect(deadlineState({ ...base(), expiry: '' }, now)).toBe('unknown')
    expect(deadlineState({ ...base(), expiry: '2026-02-30' }, now)).toBe(
      'unknown'
    )
  })
  it('combines reference search, platform, workflow, collection and date', () => {
    const r = {
      ...base(),
      status: 'pending' as const,
      reporting: { platformId: 'made-sa', reference: 'REF-77' },
      expiry: '2099-01-01',
    }
    expect(
      queryRegister(
        [r],
        {
          platform: 'made-sa',
          status: 'pending',
          temporal: 'current',
          search: 'REF-77',
        },
        now
      )
    ).toHaveLength(1)
    expect(queryRegister([r], { temporal: 'expired' }, now)).toHaveLength(0)
    expect(
      queryRegister([{ ...r, collection: 'archived' }], {}, now)
    ).toHaveLength(0)
    expect(
      queryRegister(
        [{ ...r, collection: 'archived' }],
        { collection: 'archived' },
        now
      )
    ).toHaveLength(1)
  })
})
