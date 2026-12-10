import type { Bilingual, RfqRecord, Status } from '../model'
import { reportPlatforms } from './metadata'

export { reportPlatforms, reportCountries } from './metadata'
export const reportSectors = [
  {
    id: 'electrical',
    name: { ar: 'الكهرباء', en: 'Electrical' },
    aliases: 'كهربائي الكهربائي كهرباء الكهرباء electrical',
  },
  {
    id: 'construction',
    name: { ar: 'الإنشاءات', en: 'Construction' },
    aliases: 'بناء إنشاءات construction',
  },
  {
    id: 'food',
    name: { ar: 'الأغذية', en: 'Food' },
    aliases: 'أغذية غذائي food',
  },
]
export type Temporal =
  | 'current'
  | 'expired'
  | 'closed'
  | 'unknown'
  | 'unpublished'
export const temporalLabels: Record<Temporal, Bilingual> = {
  current: { ar: 'ساري', en: 'Current' },
  expired: { ar: 'منتهي', en: 'Expired' },
  closed: { ar: 'مغلق', en: 'Closed' },
  unknown: { ar: 'موعد غير محدد', en: 'Unknown deadline' },
  unpublished: { ar: 'غير منشور', en: 'Unpublished' },
}
export type ReportFilters = {
  search: string
  country: string
  kind: string
  platform: string
  sector: string
  temporal: string
  status: string
  basis: 'published' | 'expiry'
  period: 'month' | 'range' | 'all'
  month: string
  from: string
  to: string
}
export type ReportRow = {
  id: string
  reference: string
  record: RfqRecord
  platform: (typeof reportPlatforms)[number] | undefined
  sector: string
  sectorName: Bilingual
  sectorAliases: string
  published: Date | null
  expiry: Date | null
  temporal: Temporal
}
export const dayKey = (date: Date) =>
  `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`
export function defaultReportFilters(now: Date): ReportFilters {
  return {
    search: '',
    country: 'all',
    kind: 'all',
    platform: 'all',
    sector: 'all',
    temporal: 'all',
    status: 'all',
    basis: 'published',
    period: 'month',
    month: dayKey(now).slice(0, 7),
    from: '',
    to: '',
  }
}
export function parseReportDate(
  raw: string | undefined,
  end: boolean
): Date | null {
  if (!raw) return null
  const day = /^(\d{4})-(\d{2})-(\d{2})/.exec(raw)
  if (!day) return null
  const [year, month, date] = day.slice(1).map(Number),
    probe = new Date(Date.UTC(year, month - 1, date))
  if (
    probe.getUTCFullYear() !== year ||
    probe.getUTCMonth() !== month - 1 ||
    probe.getUTCDate() !== date
  )
    return null
  let result: Date
  if (/^\d{4}-\d{2}-\d{2}$/.test(raw))
    result = new Date(
      year,
      month - 1,
      date,
      end ? 23 : 0,
      end ? 59 : 0,
      end ? 59 : 0,
      end ? 999 : 0
    )
  else if (/^\d{4}-\d{2}-\d{2}T.+(?:Z|[+-]\d{2}:\d{2})$/.test(raw))
    result = new Date(raw)
  else return null
  return Number.isFinite(result.getTime()) ? result : null
}
export const normalizeReportText = (value: string) =>
  value
    .normalize('NFKC')
    .toLowerCase()
    .replace(/[\u064b-\u065f\u0670]/g, '')
    .replace(/[أإآ]/g, 'ا')
    .trim()
export function toReportRows(records: RfqRecord[], now: Date): ReportRow[] {
  return records
    .filter((r) => !r.collection || r.collection === 'active')
    .map((record) => {
      const meta = record.reporting,
        platform = reportPlatforms.find((p) => p.id === meta?.platformId),
        known = reportSectors.find((s) => s.id === meta?.sectorId)
      const published = parseReportDate(meta?.publishedAt, false),
        expiry = parseReportDate(meta?.expiresAt ?? record.expiry, true)
      const temporal: Temporal =
        record.status === 'closed'
          ? 'closed'
          : record.status !== 'published'
            ? 'unpublished'
            : !expiry
              ? 'unknown'
              : expiry.getTime() < now.getTime()
                ? 'expired'
                : 'current'
      return {
        id: record.id,
        reference: meta?.reference ?? record.reference ?? '',
        record,
        platform,
        sector:
          known?.id ??
          meta?.sectorId ??
          `legacy:${normalizeReportText(record.sector.ar || record.sector.en)}`,
        sectorName: known?.name ?? record.sector,
        sectorAliases: known?.aliases ?? '',
        published,
        expiry,
        temporal,
      }
    })
}
export function queryReports(rows: ReportRow[], f: ReportFilters): ReportRow[] {
  const search = normalizeReportText(f.search)
  return rows
    .filter((row) => {
      if (f.country !== 'all' && row.platform?.country !== f.country)
        return false
      if (f.kind !== 'all' && row.platform?.type !== f.kind) return false
      if (
        f.platform !== 'all' &&
        (f.platform === 'unmapped'
          ? !!row.platform
          : row.platform?.id !== f.platform)
      )
        return false
      if (f.sector !== 'all' && row.sector !== f.sector) return false
      if (f.temporal !== 'all' && row.temporal !== f.temporal) return false
      if (f.status !== 'all' && row.record.status !== (f.status as Status))
        return false
      if (
        search &&
        !normalizeReportText(
          [
            row.id,
            row.reference,
            row.record.title.ar,
            row.record.title.en,
            row.sectorName.ar,
            row.sectorName.en,
            row.sectorAliases,
          ].join(' ')
        ).includes(search)
      )
        return false
      const date = f.basis === 'published' ? row.published : row.expiry
      if (f.period !== 'all') {
        if (!date) return false
        const key = dayKey(date)
        if (
          f.period === 'month' &&
          (!/^\d{4}-\d{2}$/.test(f.month) || key.slice(0, 7) !== f.month)
        )
          return false
        if (
          f.period === 'range' &&
          ((f.from && (!parseReportDate(f.from, false) || key < f.from)) ||
            (f.to && (!parseReportDate(f.to, true) || key > f.to)) ||
            (f.from && f.to && f.from > f.to))
        )
          return false
      }
      return true
    })
    .sort(
      (a, b) =>
        (b.published?.getTime() ?? 0) - (a.published?.getTime() ?? 0) ||
        a.id.localeCompare(b.id)
    )
}
export function summarizeReports(rows: ReportRow[]) {
  return rows.reduce(
    (out, row) => {
      out.total++
      out[row.temporal]++
      return out
    },
    { total: 0, current: 0, expired: 0, closed: 0, unknown: 0, unpublished: 0 }
  )
}

export type PublishOutcome = {
  platformId: string
  published: number
  blocked: number
}
/**
 * Publication results per platform, taken only from recorded delivery attempts.
 * A record that was never dispatched contributes nothing.
 */
export function publishOutcomes(
  deliveries: { platformId: string; published: boolean }[]
): PublishOutcome[] {
  const map = new Map<string, PublishOutcome>()
  for (const item of deliveries) {
    const row = map.get(item.platformId) ?? {
      platformId: item.platformId,
      published: 0,
      blocked: 0,
    }
    if (item.published) row.published += 1
    else row.blocked += 1
    map.set(item.platformId, row)
  }
  return [...map.values()].sort((a, b) =>
    a.platformId.localeCompare(b.platformId)
  )
}
