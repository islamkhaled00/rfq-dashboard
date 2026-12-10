import type { CentralEntry, CentralEvent } from './central-api'
import type { Language } from './model'

export type BoardEventKind =
  | 'arrival'
  | 'edit'
  | 'approval'
  | 'rejection'
  | 'published'
  | 'blocked'
  | 'deleted'
  | 'restored'

export type BoardEvent = {
  key: string
  id: string
  kind: BoardEventKind
  at: string
  revision?: number
  actor?: string
  platform?: string
  detail?: string
}

export type BoardStats = {
  arrivals: number
  pending: number
  approved: number
  published: number
  blocked: number
  deleted: number
  platforms: { id: string; count: number }[]
}

const eventKind = (action: string): BoardEventKind | null =>
  action === 'submitted'
    ? 'arrival'
    : action === 'edited_approval_revoked'
      ? 'edit'
      : action === 'approve'
        ? 'approval'
        : action === 'reject'
          ? 'rejection'
          : null

/**
 * Board-wide picture: arrivals, review state, publication outcomes and bin moves.
 * Publication numbers come only from recorded delivery attempts; with no connector
 * every attempt is `published:false`, so "published" stays 0 instead of being guessed.
 */
export function boardActivity(
  items: CentralEntry[],
  events: CentralEvent[],
  lang: Language
): { events: BoardEvent[]; stats: BoardStats } {
  const platforms = new Map<string, number>()
  let published = 0
  let blocked = 0
  let pending = 0
  let approved = 0
  let deleted = 0
  const outcome: BoardEvent[] = []
  for (const item of items) {
    const platform = item.record.reporting?.platformId ?? 'unassigned'
    platforms.set(platform, (platforms.get(platform) ?? 0) + 1)
    if (item.record.collection === 'deleted') deleted++
    if (item.status === 'pending_review') pending++
    if (item.status === 'approved') approved++
    for (const d of item.delivery ?? []) {
      if (d.published) {
        published++
        outcome.push({
          key: `${item.id}-${d.platformId}-ok`,
          id: item.id,
          kind: 'published',
          at: item.updated_at,
          platform: d.platformId,
          detail:
            lang === 'ar' ? 'نُشرت نسخة على المنصة' : 'Published to platform',
        })
      } else {
        blocked++
        outcome.push({
          key: `${item.id}-${d.platformId}-blocked`,
          id: item.id,
          kind: 'blocked',
          at: item.updated_at,
          platform: d.platformId,
          detail:
            d.error ?? (lang === 'ar' ? 'موصل غير مربوط' : 'No connector'),
        })
      }
    }
  }
  const timeline: BoardEvent[] = []
  for (const [i, e] of events.entries()) {
    const kind = eventKind(e.action)
    if (kind)
      timeline.push({
        key: `${e.id}-${e.revision}-${e.action}-${i}`,
        id: e.id,
        kind,
        at: e.at,
        revision: e.revision,
        actor: e.actor,
      })
    if (e.action === 'distribution_blocked_unconnected')
      timeline.push({
        key: `${e.id}-${e.revision}-blocked-${i}`,
        id: e.id,
        kind: 'blocked',
        at: e.at,
        revision: e.revision,
      })
  }
  timeline.push(...outcome)
  timeline.sort((a, b) => (a.at < b.at ? 1 : a.at > b.at ? -1 : 0))
  return {
    events: timeline,
    stats: {
      arrivals: items.length,
      pending,
      approved,
      published,
      blocked,
      deleted,
      platforms: [...platforms.entries()]
        .map(([id, count]) => ({ id, count }))
        .sort((a, b) => b.count - a.count),
    },
  }
}
