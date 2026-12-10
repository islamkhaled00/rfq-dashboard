import type { RfqRecord } from './model'

export function localPlatformSnapshot(
  records: RfqRecord[],
  platformId: string
) {
  const mapped = records.filter(
    (record) => record.reporting?.platformId === platformId
  )
  return {
    known: mapped.length > 0,
    active: mapped.filter(
      (record) => !record.collection || record.collection === 'active'
    ).length,
  }
}
