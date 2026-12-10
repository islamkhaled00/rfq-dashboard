import { describe, it, expect } from 'vitest'
import { fixtures, type RfqRecord } from '../model'
import { parseStoredRecords } from '../request-lifecycle'
import {
  reportPlatforms,
  defaultReportFilters,
  toReportRows,
  queryReports,
  summarizeReports,
  parseReportDate,
} from './query'

const now = new Date('2026-12-07T10:00:00Z')
const sample = (id: string, overrides: Partial<RfqRecord> = {}): RfqRecord => ({
  ...structuredClone(fixtures[0]),
  id,
  status: 'published',
  expiry: '2026-12-20',
  reporting: {
    platformId: 'made-sa',
    reference: 'SA-ELEC-42',
    publishedAt: '2026-12-01',
    expiresAt: '2026-12-20',
    sectorId: 'electrical',
  },
  ...overrides,
})
const filters = () => ({ ...defaultReportFilters(now), period: 'all' as const })
describe('platform report contract', () => {
  it('declares fourteen distinct platform identities', () => {
    expect(reportPlatforms).toHaveLength(14)
    expect(new Set(reportPlatforms.map((p) => p.id)).size).toBe(14)
  })
  it('composes Saudi/electrical/current filters without altering parents', () => {
    const records = [
      sample('A'),
      sample('B', {
        reporting: { platformId: 'made-qa', sectorId: 'electrical' },
      }),
      sample('C', {
        expiry: '2026-11-20',
        reporting: {
          platformId: 'made-sa',
          sectorId: 'electrical',
          expiresAt: '2026-11-20',
        },
      }),
    ]
    const before = JSON.stringify(records)
    const rows = queryReports(toReportRows(records, now), {
      ...filters(),
      platform: 'made-sa',
      sector: 'electrical',
      temporal: 'current',
    })
    expect(rows.map((r) => r.id)).toEqual(['A'])
    expect(JSON.stringify(records)).toBe(before)
  })
  it('keeps absent references/platforms/publication dates unknown', () => {
    const r = sample('OLD')
    delete r.reporting
    const row = toReportRows([r], now)[0]
    expect(row.reference).toBe('')
    expect(row.platform).toBeUndefined()
    expect(row.published).toBeNull()
    expect(queryReports([row], { ...defaultReportFilters(now) })).toHaveLength(
      0
    )
  })
  it('searches the original reference and explicit sector aliases', () => {
    const rows = toReportRows([sample('A')], now)
    expect(
      queryReports(rows, { ...filters(), search: 'sa-elec-42' })
    ).toHaveLength(1)
    expect(
      queryReports(rows, { ...filters(), search: 'كهربائي' })
    ).toHaveLength(1)
  })
  it('uses publication or expiry month independently', () => {
    const rows = toReportRows(
      [
        sample('A', {
          reporting: {
            platformId: 'made-sa',
            publishedAt: '2026-11-01',
            expiresAt: '2026-12-20',
          },
        }),
      ],
      now
    )
    expect(
      queryReports(rows, { ...defaultReportFilters(now), basis: 'published' })
    ).toHaveLength(0)
    expect(
      queryReports(rows, { ...defaultReportFilters(now), basis: 'expiry' })
    ).toHaveLength(1)
  })
  it('handles explicit closure, unpublished and unknown deadlines separately', () => {
    const rows = toReportRows(
      [
        sample('A', { status: 'closed' }),
        sample('B', { status: 'draft' }),
        sample('C', {
          expiry: 'invalid',
          reporting: { platformId: 'made-sa' },
        }),
      ],
      now
    )
    expect(rows.map((r) => r.temporal)).toEqual([
      'closed',
      'unpublished',
      'unknown',
    ])
    expect(summarizeReports(rows).current).toBe(0)
  })
  it('excludes archived/deleted requests and rejects invalid calendar dates', () => {
    expect(
      toReportRows(
        [
          sample('A', { collection: 'archived' }),
          sample('B', { collection: 'deleted' }),
        ],
        now
      )
    ).toHaveLength(0)
    expect(parseReportDate('2026-02-30', true)).toBeNull()
    expect(parseReportDate('garbage', false)).toBeNull()
    expect(parseReportDate('2026-12-07', true)!.getHours()).toBe(23)
  })
  it('round-trips old and extended records with the real storage parser', () => {
    const old = structuredClone(fixtures)
    expect(parseStoredRecords(JSON.stringify(old))).toEqual(old)
    const record = sample('A')
    expect(parseStoredRecords(JSON.stringify([record]))).toEqual([record])
    expect(() =>
      parseStoredRecords(
        JSON.stringify([
          sample('A', { reporting: { platformId: 'not-a-platform' } }),
        ])
      )
    ).toThrow()
  })
  it('filters date ranges inclusively and rejects reversed ranges', () => {
    const rows = toReportRows([sample('A')], now)
    expect(
      queryReports(rows, {
        ...filters(),
        period: 'range',
        from: '2026-12-01',
        to: '2026-12-01',
      })
    ).toHaveLength(1)
    expect(
      queryReports(rows, {
        ...filters(),
        period: 'range',
        from: '2026-12-02',
        to: '2026-12-01',
      })
    ).toHaveLength(0)
  })
})
