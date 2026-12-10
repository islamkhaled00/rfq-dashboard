import {
  filterRequests,
  platforms,
  type RfqRecord,
  type Language,
} from './model'
import { reportPlatforms } from './reports/metadata'
import { parseReportDate, normalizeReportText } from './reports/query'

export type DeadlineState = 'current' | 'expired' | 'unknown'
export const deadlineLabels = {
  current: { ar: 'ساري', en: 'Current' },
  expired: { ar: 'منتهي', en: 'Expired' },
  unknown: { ar: 'غير محدد', en: 'Unknown' },
}
export const registerSectorKey = (r: RfqRecord) =>
  r.reporting?.sectorId ??
  'legacy:' + normalizeReportText(r.sector.ar || r.sector.en)
const canonicalPlatform = (r: RfqRecord) =>
  reportPlatforms.find((p) => p.id === r.reporting?.platformId)
export function registerPlatformName(record: RfqRecord, lang: Language) {
  return (
    canonicalPlatform(record)?.name[lang] ??
    platforms.find((p) => p.id === record.platform)?.name[lang] ??
    (lang === 'ar' ? 'منصة غير محددة' : 'Unknown platform')
  )
}
export function deadlineState(record: RfqRecord, now: Date): DeadlineState {
  const expiry = parseReportDate(
    record.reporting?.expiresAt ?? record.expiry,
    true
  )
  return !expiry
    ? 'unknown'
    : expiry.getTime() < now.getTime()
      ? 'expired'
      : 'current'
}
export function queryRegister(
  records: RfqRecord[],
  filters: {
    search?: string
    status?: string
    platform?: string
    collection?: 'active' | 'archived' | 'deleted'
    temporal?: string
    sector?: string
    exactReference?: boolean
  },
  now: Date
) {
  const q = normalizeReportText(filters.search ?? '')
  return filterRequests(records, {
    status: filters.status,
    collection: filters.collection,
  }).filter((r) => {
    const canonical = canonicalPlatform(r)
    if (
      filters.sector &&
      filters.sector !== 'all' &&
      registerSectorKey(r) !== filters.sector
    )
      return false
    if (
      filters.platform &&
      filters.platform !== 'all' &&
      (filters.platform === 'unmapped'
        ? !!canonical
        : (canonical?.id ?? r.platform) !== filters.platform)
    )
      return false
    if (
      filters.temporal &&
      filters.temporal !== 'all' &&
      deadlineState(r, now) !== filters.temporal
    )
      return false
    if (filters.exactReference && filters.search?.trim()) {
      const exact = filters.search.trim().toLocaleUpperCase()
      const ids = [r.id, r.reporting?.reference, r.reference]
        .filter((v): v is string => !!v)
        .map((v) => v.toLocaleUpperCase())
      return ids.includes(exact)
    }
    return (
      !q ||
      normalizeReportText(
        [
          r.id,
          r.reporting?.reference,
          r.reference,
          r.title.ar,
          r.title.en,
          r.company.ar,
          r.company.en,
          r.sector.ar,
          r.sector.en,
        ].join(' ')
      ).includes(q)
    )
  })
}
