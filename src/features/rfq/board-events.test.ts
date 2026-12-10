import { describe, expect, it } from 'vitest'
import { boardActivity } from './board-events'
import type { CentralEntry, CentralEvent } from './central-api'
import { fixtures, type RfqRecord } from './model'

const record = (id: string, platform = 'made-eg'): RfqRecord => ({
  ...structuredClone(fixtures[0]),
  id,
  reporting: { platformId: platform },
})
const entry = (
  id: string,
  over: Partial<CentralEntry> = {},
  platform = 'made-eg'
): CentralEntry => ({
  id,
  revision: 1,
  status: 'pending_review',
  record: record(id, platform),
  content_hash: 'a'.repeat(64),
  approved_hash: null,
  targets: [],
  actor: 'agent',
  updated_at: '2026-12-08T10:00:00Z',
  delivery: [],
  ...over,
})

describe('board-wide activity', () => {
  it('counts arrivals, review state and the platform they came from', () => {
    const { stats } = boardActivity(
      [entry('A'), entry('B'), entry('C', { status: 'approved' }, 'made-sa')],
      [],
      'ar'
    )
    expect(stats.arrivals).toBe(3)
    expect(stats.pending).toBe(2)
    expect(stats.approved).toBe(1)
    expect(stats.platforms).toEqual([
      { id: 'made-eg', count: 2 },
      { id: 'made-sa', count: 1 },
    ])
  })

  it('never reports a publication that did not happen', () => {
    const item = entry('A', {
      status: 'approved',
      targets: ['made-eg'],
      delivery: [
        { platformId: 'made-eg', status: 'not_connected', published: false },
      ],
    })
    const { stats, events } = boardActivity(
      [item],
      [
        {
          id: 'A',
          action: 'distribution_blocked_unconnected',
          revision: 1,
          actor: 'owner',
          at: '2026-12-08T11:00:00Z',
        },
      ],
      'ar'
    )
    expect(stats.published).toBe(0)
    expect(stats.blocked).toBeGreaterThan(0)
    expect(events.some((e) => e.kind === 'published')).toBe(false)
    expect(events.filter((e) => e.kind === 'blocked').length).toBeGreaterThan(0)
  })

  it('counts a real publication only when delivery says published', () => {
    const item = entry('A', {
      status: 'approved',
      delivery: [
        { platformId: 'made-eg', status: 'published', published: true },
        { platformId: 'tenders-sa', status: 'not_connected', published: false },
      ],
    })
    const { stats, events } = boardActivity([item], [], 'ar')
    expect(stats.published).toBe(1)
    expect(stats.blocked).toBe(1)
    expect(events.filter((e) => e.kind === 'published')[0].platform).toBe(
      'made-eg'
    )
  })

  it('maps review events to board events and keeps newest first', () => {
    const events: CentralEvent[] = [
      {
        id: 'A',
        action: 'approve',
        revision: 2,
        actor: 'owner',
        at: '2026-12-08T12:00:00Z',
      },
      {
        id: 'A',
        action: 'submitted',
        revision: 1,
        actor: 'agent',
        at: '2026-12-08T09:00:00Z',
      },
      {
        id: 'A',
        action: 'edited_approval_revoked',
        revision: 3,
        actor: 'agent',
        at: '2026-12-08T13:00:00Z',
      },
    ]
    const { events: board } = boardActivity([entry('A')], events, 'en')
    expect(board.map((e) => e.kind)).toEqual(['edit', 'approval', 'arrival'])
  })

  it('counts bin moves so deletions are visible board-wide', () => {
    const item = entry('A', {
      record: { ...record('A'), collection: 'deleted' },
    })
    expect(boardActivity([item], [], 'ar').stats.deleted).toBe(1)
  })
})
