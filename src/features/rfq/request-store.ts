import { fixtures, platforms, type RfqRecord } from './model'
import { reportPlatforms } from './reports/metadata'
import { parseStoredRecords, RECORDS_STORAGE_KEY } from './request-lifecycle'

export function persistRequestRecords(
  records: RfqRecord[],
  canPersist: boolean,
  getStorage: () => Pick<Storage, 'setItem'>
) {
  if (!canPersist) return false
  try {
    const raw = JSON.stringify(records)
    parseStoredRecords(raw)
    getStorage().setItem(RECORDS_STORAGE_KEY, raw)
    return true
  } catch {
    return false
  }
}
export function makeLocalDraft(
  records: RfqRecord[],
  filter: string
): RfqRecord {
  let serial = records.length + 1
  const identity = () => `LOCAL-${String(serial).padStart(3, '0')}`
  while (records.some((r) => r.id === identity())) serial++
  const mapped = reportPlatforms.find((p) => p.id === filter)
  return {
    ...fixtures[2],
    id: identity(),
    platform: platforms.some((p) => p.id === filter) ? filter : 'supply',
    ...(mapped ? { reporting: { platformId: mapped.id } } : {}),
    title: { ar: 'طلب جديد', en: 'New RFQ' },
    company: { ar: '', en: '' },
    description: { ar: '', en: '' },
    sector: { ar: '', en: '' },
    location: { ar: '', en: '' },
    expiry: '',
    html: '',
    status: 'draft',
    offers: [],
    activity: [
      {
        ar: 'أُنشئت مسودة محلية في هذه الجلسة؛ ليست طلبًا حقيقيًا.',
        en: 'A local sample draft was created; not a real order.',
      },
    ],
  }
}
